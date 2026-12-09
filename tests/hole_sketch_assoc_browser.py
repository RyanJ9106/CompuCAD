"""Browser test for Stage 3 / 3D: holes and sketches on faces follow their face when the part moves.

    FORGE_URL=http://127.0.0.1:9217/ FORGE_CDP=10217 .venv/Scripts/python tests/hole_sketch_assoc_browser.py [out_dir]

Needs a running CompuCAD server (FORGE_URL) and Edge (started headless on FORGE_CDP, killed on exit). Opens a
scratch project (a 60 x 40 x 10 box b1 moved by a Move feature with translate X, rotate about Z by A) and checks
with real CDP mouse input:
  - Hole: clicking the top face stores a face plane spec with the face name b1/top and the follow anchor (area a,
    perimeter per = 200, boundary edge xe with its two face names); OK commits it;
  - To face: picking a face for "To face" and clicking its clear (x) leaves it empty ("Select plane", the banner
    asks for the face) instead of resetting it to the XY plane;
  - clicking a straight edge of the top face (concentric / edge placement) also stores the face name + anchor;
  - Create sketch on this face (right-click) stores the same anchor; a boss is extruded from a circle in it;
  - X = 0 -> 100 and A = 0 -> 90 (the Move translates / turns the body): every feature still builds, the hole
    centre moves with the face and the boss stays joined to the body (one body).
Screenshots go to out_dir. Exit code 0 when every check passes.
"""
import asyncio
import json
import math
import os
import subprocess
import sys
import tempfile
import time
import urllib.request

import websockets

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from manip_browser import EDGE, SCR, Browser  # noqa: E402

URL = os.environ.get("FORGE_URL", "http://127.0.0.1:8765/")
CDP = int(os.environ.get("FORGE_CDP", "9333"))

PROJECT = {"format": "cadproj", "version": 1, "name": "3D hole sketch assoc test", "units": "mm", "material": "PLA",
           "parameters": {"X": {"expr": "0"}, "A": {"expr": "0"}},
           "features": [{"id": "b1", "type": "box", "size": [60, 40, 10], "position": [0, 0, 0], "centered": True,
                         "operation": "new"},
                        {"id": "mv", "type": "move", "bodies": ["b1"], "moveType": "free", "translate": ["X", 0, 0],
                         "angles": [0, 0, "A"], "pivot": "point", "pivotPoint": [0, 0, 0]}],
           "bodies": {}, "rollback": None}

FAILS = []


def check(name, cond, got=None):
    got = None if got is None else str(got).encode("ascii", "replace").decode()
    print(("ok    " if cond else "FAIL  ") + name + ("" if got is None else f"   [{got}]"))
    if not cond:
        FAILS.append(name)


HOOK = """(() => { if (app._testHook) return; app._testHook = true; app._pend = 0; app._pvPending = false;
  const rb = app.rebuild.bind(app), pf = app.previewFeature.bind(app);
  app.rebuild = async (...a) => { app._pvPending = false; app._pend++; try { return await rb(...a); } finally { app._pend--; } };
  app.previewFeature = (...a) => { app._pvPending = true; return pf(...a); }; })()"""

STATE = """(async () => { const r = await fetch('/api/rebuild', { method: 'POST', headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ project: app.project, have: [] }) });
  const p = await r.json(); return {features: p.features.map((s) => [s.id, s.status, s.message || '', s.holePoints || null]),
    bodies: p.bodies.map((b) => [b.id, +b.stats.volume.toFixed(3), b.stats.size.map((x) => +x.toFixed(3))])}; })()"""

DLG = """(() => { const d = app.dialog; if (!d) return null; const st = document.querySelector('#dialog .dlg-status');
  const ok = document.querySelector('#dialog [data-a=ok]'); const pv = app.payload && app.payload.preview;
  const sel = {}; document.querySelectorAll('#dialog .selbox').forEach((b) => { sel[b.dataset.key] = b.textContent; });
  return {type: d.type, f: JSON.parse(JSON.stringify(d.f)), status: st.className, msg: st.textContent, okDisabled: ok.disabled,
          pvStatus: pv && pv.status, sel}; })()"""


async def settle(b, t=2.5):
    await asyncio.sleep(min(t, 1.0))
    t0 = time.monotonic()
    while time.monotonic() - t0 < 90:
        if not await b.js("!!(window.app && (app._pend > 0 || app._pvPending))"):
            break
        await asyncio.sleep(0.3)
    await asyncio.sleep(max(0.0, t - 1.0) if t > 1.0 else 0.2)


async def click_world(b, x, y, z):
    await b.click(*await b.js(f"{SCR}({x}, {y}, {z})"))
    await settle(b)


def anchored(spec, tag="b1/top", per=200.0, area=2400.0):
    xe = (spec or {}).get("xe") or {}
    return (spec.get("tag") == tag and abs(float(spec.get("per", -1)) - per) < 1e-3 and tag in (xe.get("ft") or [])
            and len(xe.get("ft") or []) == 2 and isinstance(xe.get("m"), list) and spec.get("a") and abs(spec["a"] - area) < 1)


async def seg(b, label):
    return await b.js(f"""(() => {{ const bt = [...document.querySelectorAll('#dialog .seg button')].find((x) => x.textContent === {json.dumps(label)});
      if (!bt) return false; bt.click(); return true; }})()""")


async def run(b, path, out):
    await b.js(f"app.open({json.dumps(path)})")
    await settle(b, 2)
    await b.js("(() => { const V = app.viewer; const T = V.target.constructor; V.animateTo(new T(1, -1.2, 0.9).normalize(), new T(0, 0, 1)); })()")
    await settle(b, 1.5)

    # --- hole on the top face
    await b.js("app.openFeatureDialog('hole', null, {placement: 'face', extent: 'distance', depth: '5', tapType: 'simple', diameter: '6', drillPoint: 'flat'}, {noSwing: true})")
    await settle(b, 1.5)
    await click_world(b, -20, 5, 10)
    s = await b.js(DLG)
    face = s["f"].get("face") or {}
    check("hole: top face click stores b1/top + follow anchor (a, per, xe)", anchored(face), face)
    check("hole preview ok", s["pvStatus"] == "ok", (s["pvStatus"], s["msg"]))

    # --- To face: pick, then clear with the x
    await seg(b, "To")
    await settle(b, 1.5)
    await b.js("(() => { const bx = document.querySelector('#dialog .selbox[data-key=toFace]'); bx && bx.click(); })()")
    await settle(b, 0.8)
    await click_world(b, 30, 0, 5)       # right side face
    s = await b.js(DLG)
    tf = s["f"].get("toFace")
    check("To face: picking the right face stores a face plane spec", isinstance(tf, dict) and tf.get("ref") == "face" and tf.get("tag") == "b1/right", tf)
    await b.shot(os.path.join(out, "assoc_toface_picked.png"))
    await b.js("(() => { const bx = document.querySelector('#dialog .selbox[data-key=toFace] .clr'); bx.click(); })()")
    await settle(b, 1.5)
    s = await b.js(DLG)
    check("To face: the clear (x) empties the field (null), not XY", s["f"].get("toFace") is None, s["f"].get("toFace"))
    check("To face: the field reads 'Select plane'", "Select plane" in (s["sel"].get("toFace") or ""), s["sel"].get("toFace"))
    check("To face cleared: the banner asks for the face, OK disabled", "err" in s["status"] and "face the hole goes to" in s["msg"] and s["okDisabled"],
          (s["status"], s["msg"], s["okDisabled"]))
    await b.shot(os.path.join(out, "assoc_toface_cleared.png"))
    await seg(b, "Distance")
    await settle(b, 1.5)
    s = await b.js(DLG)
    check("back to Distance: preview ok", s["pvStatus"] == "ok" and not s["okDisabled"], (s["pvStatus"], s["msg"]))
    await b.js("document.querySelector('#dialog [data-a=ok]').click()")
    await settle(b)

    # --- editing an existing hole with a To face: the clear (x) empties it; Cancel keeps the saved one
    await b.js("""(() => { app.project.features.push({id: 'ht', type: 'hole', placement: 'face', face: {ref: 'face', point: [0, 0, 10], normal: [0, 0, 1], tag: 'b1/top', body: 'b1'},
        points3d: [[20, -10, 10]], holeType: 'simple', tapType: 'simple', diameter: '4', extent: 'to', drillPoint: 'flat',
        toFace: {ref: 'face', point: [0, 0, 0], normal: [0, 0, -1], tag: 'b1/bottom', body: 'b1'}, toOffset: '4'}); app.rebuild(); })()""")
    await settle(b, 2)
    await b.js("app.editFeature(app.project.features.find((f) => f.id === 'ht'))")
    await settle(b, 2)
    s = await b.js(DLG)
    check("edit hole with To face: field shows the face", "Face of" in (s["sel"].get("toFace") or "") and s["pvStatus"] in (None, "ok"), (s["sel"].get("toFace"), s["pvStatus"], s["msg"]))
    await b.js("(() => { const bx = document.querySelector('#dialog .selbox[data-key=toFace] .clr'); bx.click(); })()")
    await settle(b, 1.5)
    s = await b.js(DLG)
    check("edit hole: the clear (x) empties To face (null, 'Select plane'), not XY", s["f"].get("toFace") is None and "Select plane" in (s["sel"].get("toFace") or ""),
          (s["f"].get("toFace"), s["sel"].get("toFace")))
    await b.js("app.closeDialog(false)")
    await settle(b, 1.5)
    kept = await b.js("JSON.parse(JSON.stringify(app.project.features.find((f) => f.id === 'ht').toFace))")
    check("Cancel keeps the saved To face", isinstance(kept, dict) and kept.get("tag") == "b1/bottom", kept)
    await b.js("app.project.features = app.project.features.filter((f) => f.id !== 'ht'); app.rebuild()")
    await settle(b, 2)

    # --- edge placement: click the top-back edge of the top face (a straight edge)
    await b.js("app.openFeatureDialog('hole', null, {placement: 'face', extent: 'distance', depth: '3', tapType: 'simple', diameter: '3', drillPoint: 'flat'}, {noSwing: true})")
    await settle(b, 1.5)
    await click_world(b, 10, -20, 10)    # top-front edge
    s = await b.js(DLG)
    face = s["f"].get("face") or {}
    tg = face.get("tag")
    check("hole: clicking a straight edge stores the face name + anchor", tg in ("b1/top", "b1/front") and
          abs(float(face.get("per", 0)) - (200.0 if tg == "b1/top" else 140.0)) < 1e-3 and tg in ((face.get("xe") or {}).get("ft") or []), face)
    await b.js("app.closeDialog(false)")
    await settle(b, 1)

    # --- sketch on the top face
    x, y = await b.js(f"{SCR}(12, 6, 10)")
    await b.mouse("mouseMoved", x, y)
    await b.mouse("mousePressed", x, y, button="right", buttons=2)
    await b.mouse("mouseReleased", x, y, button="right", buttons=0)
    await asyncio.sleep(1.0)
    clicked = await b.js("""(() => { const it = [...document.querySelectorAll('button, div')].find((x) => x.textContent === 'Create sketch on this face' && x.offsetParent);
        if (!it) return false; it.click(); return true; })()""")
    await settle(b, 2)
    sk = await b.js("app.sketchFeature ? JSON.parse(JSON.stringify(app.sketchFeature.plane)) : null")
    # the top face now has the 6 mm hole: perimeter 200 + 6 pi, area 2400 - 9 pi
    check("Create sketch on this face stores b1/top + follow anchor", clicked and sk and anchored(sk, per=200 + 6 * math.pi, area=2400 - 9 * math.pi), sk)
    if sk:
        await b.js("""(() => { const f = app.sketchFeature; f.points = Object.assign(f.points || {}, {c9: [22, 0]});
            f.entities = (f.entities || []).concat([{id: 'cc', type: 'circle', c: 'c9', r: 4}]);
            f.constraints = (f.constraints || []).concat([{type: 'fix', p: 'c9'}, {type: 'radius', e: 'cc', value: 4}]); })()""")
        await b.js("app.finishSketch()")
        await settle(b, 2)
        await b.js("app.project.features.push({id: 'boss', type: 'extrude', sketch: app.project.features[app.project.features.length - 1].id, profiles: 'auto', extent: 'distance', distance: 3, operation: 'join'}); app.rebuild()")
        await settle(b, 2)
    s0 = await b.js(STATE)
    check("recorded model: all ok, one body", all(f[1] in ("ok", "warning") for f in s0["features"]) and len(s0["bodies"]) == 1, s0)
    h0 = next((f[3] for f in s0["features"] if f[3]), None)
    await b.shot(os.path.join(out, "assoc_recorded.png"))

    # --- move the body: translate 100, then also turn it 90 degrees about Z
    for X, A in (("100", "0"), ("100", "90")):
        await b.js(f"app.project.parameters.X.expr = '{X}'; app.project.parameters.A.expr = '{A}'; app.rebuild()")
        await settle(b, 3)
        s1 = await b.js(STATE)
        bad = [f for f in s1["features"] if f[1] not in ("ok",) and f[0] != "mv"]
        check(f"X={X} A={A}: every feature ok", not bad, bad)
        check(f"X={X} A={A}: the boss stays joined (one body, volume unchanged)", len(s1["bodies"]) == 1 and abs(s1["bodies"][0][1] - s0["bodies"][0][1]) < 0.01,
              s1["bodies"])
        h1 = next((f[3] for f in s1["features"] if f[3]), None)
        a = math.radians(float(A))
        exp = [h0[0][0] * math.cos(a) - h0[0][1] * math.sin(a) + float(X), h0[0][0] * math.sin(a) + h0[0][1] * math.cos(a), h0[0][2]] if h0 else None
        check(f"X={X} A={A}: the hole centre moved with the face", h1 and exp and max(abs(p - q) for p, q in zip(h1[0], exp)) < 1e-3, (h0, h1, exp))
        await b.js("app.viewer.fit && app.viewer.fit()")
        await settle(b, 1)
        await b.shot(os.path.join(out, f"assoc_X{X}_A{A}.png"))


async def main(out):
    tmp = tempfile.mkdtemp()
    out = out or tmp
    os.makedirs(out, exist_ok=True)
    path = os.path.join(tmp, "assoc.cadproj.json")
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(PROJECT, fh)
    prof = tempfile.mkdtemp()
    proc = subprocess.Popen([EDGE, "--headless=new", f"--remote-debugging-port={CDP}", f"--user-data-dir={prof}", "--window-size=1500,900",
                             "--use-angle=swiftshader", "--enable-unsafe-swiftshader", "--no-first-run", "about:blank"],
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        page = None
        for _ in range(50):
            try:
                tabs = json.loads(urllib.request.urlopen(f"http://127.0.0.1:{CDP}/json").read())
                page = next(t for t in tabs if t["type"] == "page")
                break
            except Exception:  # noqa: BLE001
                time.sleep(0.2)
        async with websockets.connect(page["webSocketDebuggerUrl"], max_size=50_000_000) as ws:
            b = Browser(ws)
            asyncio.create_task(b.reader())
            await b.call("Runtime.enable"); await b.call("Page.enable")
            await b.call("Emulation.setDeviceMetricsOverride", width=1500, height=900, deviceScaleFactor=1, mobile=False)
            await b.call("Page.navigate", url=URL); await asyncio.sleep(4)
            for _ in range(120):
                if await b.js("!!(window.app && typeof app.rebuild === 'function')"):
                    break
                await asyncio.sleep(0.5)
            await b.js(HOOK)
            await run(b, path, out)
            for line in b.logs:
                print(line)
            check("no JS exceptions", not b.logs, len(b.logs))
    finally:
        subprocess.run(["taskkill", "/T", "/F", "/PID", str(proc.pid)], capture_output=True)
        proc.kill()
        subprocess.run(["powershell", "-NoProfile", "-Command", "Get-CimInstance Win32_Process -Filter \"Name='msedge.exe'\" | Where-Object { $_.CommandLine -like "
                        f"'*{prof}*' }} | ForEach-Object {{ Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }}"], capture_output=True)
    print(f"screenshots: {out}")
    print("PASSED" if not FAILS else f"FAILED: {len(FAILS)} check(s)")
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main(sys.argv[1] if len(sys.argv) > 1 else None)))
