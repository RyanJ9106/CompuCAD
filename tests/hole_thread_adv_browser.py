"""Browser test for the Stage 2E Hole / Thread / Coil inputs (roadmap Stage 2 / 2E).

    FORGE_URL=http://127.0.0.1:9109/ FORGE_CDP=10110 .venv/Scripts/python tests/hole_thread_adv_browser.py [out_dir]

Needs a running CompuCAD server (FORGE_URL) and Edge. Opens a scratch project written to a temp dir (the user's
projects are not touched) and checks with real CDP mouse input:
  - Tapped hole: Tap type Tapped + M5, Modeled on cuts the thread groove (less material than the 4.2 tap drill);
    Modeled off = tap drill only + a cosmetic thread drawn by the viewer, kept after OK.
  - Concentric snap: clicking the circular edge of an existing hole puts the centre on its axis; a counterbore
    there previews ok.
  - Reference edges: two straight edges of the face store the current distances; typing a distance moves the
    hole; dragging a reference arrow writes the distance; the depth arrow and the diameter knob (Simple).
  - From sketch: clicking one sketch point picks just that point (one hole), with a depth arrow.
  - To face: ✕ clears the To-face selection (no reset to the XY plane) -> "Select the face" banner.
  - Thread: Modeled off = no material removed + cosmetic thread; Full length off shows offset / length arrows,
    dragging the length arrow writes `length`.
  - Coil: Spiral type has only the diameter knob; a picked base plane (top face) puts the coil on it.
Screenshots go to out_dir (default: a temp dir). Exit code 0 when every check passes.
"""
import asyncio
import json
import os
import subprocess
import sys
import tempfile
import time
import urllib.request

import websockets

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from manip_browser import CDP, EDGE, SCR, URL, Browser  # noqa: E402

PROJECT = {
    "format": "cadproj", "version": 1, "name": "2E hole thread test", "units": "mm", "material": "PLA", "parameters": {},
    "features": [
        {"id": "bx", "type": "box", "size": [40, 30, 10], "operation": "new"},
        {"id": "cy", "type": "cylinder", "diameter": 8, "height": 16, "position": [40, 0, 0]},
        {"id": "nb", "type": "box", "size": [16, 16, 10], "position": [0, 40, 0], "operation": "new"},
        {"id": "ho", "type": "hole", "placement": "face", "face": {"ref": "face", "point": [0, 40, 10], "normal": [0, 0, 1], "body": "nb"},
         "points3d": [[0, 40, 10]], "tapType": "simple", "diameter": 6.8, "extent": "all"},
        {"id": "sb", "type": "box", "size": [30, 20, 10], "position": [0, -50, 0], "operation": "new"},
        {"id": "sk", "type": "sketch", "plane": {"ref": "XY", "offset": "10"}, "visible": True,
         "points": {"p1": [-8, -50], "p2": [8, -50]},
         "entities": [{"id": "e1", "type": "point", "p": "p1"}, {"id": "e2", "type": "point", "p": "p2"}],
         "constraints": [{"type": "fix", "a": "p1"}, {"type": "fix", "a": "p2"}]},
    ],
    "bodies": {}, "rollback": None,
}

FAILS = []


def check(name, cond, got=None):
    print(("ok   " if cond else "FAIL ") + name + ("" if cond else f"   got: {got}"))
    if not cond:
        FAILS.append(name)


# status of the edited feature + body volumes of the model *with* it (what OK commits)
STATE = """(async () => { const d = app.dialog, f = d ? d.f : app.project.features[app.project.features.length - 1];
  const r = await fetch('/api/rebuild', { method: 'POST', headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ project: app.project, have: [...app.viewer.meshCache.keys()] }) });
  const p = await r.json();
  const st = p.features.find((s) => s.id === f.id) || {};
  const vol = {}; for (const b of p.bodies) vol[b.id] = +b.stats.volume.toFixed(2);
  return {f: JSON.parse(JSON.stringify(f)), status: st.status, message: st.message || '', st, vol,
          banner: d ? d.errEl.textContent : null, bannerCls: d ? d.errEl.className : null,
          okDisabled: d ? d.el.querySelector('[data-a=ok]').disabled : null, dialog: d && d.type,
          handles: app.viewer.getHandles(), cosmetic: app.viewer.getCosmeticThreads()}; })()"""

# grab point of the handle `key` (40 px past its knob along the arrow) and its screen direction
ARROWK = """((key) => { const V = app.viewer, m = V.manip; if (!m) return null; const h = m.handles.find((w) => w.key === key); if (!h) return null;
  const p = h.origin.clone().addScaledVector(h.dir, h.value), s = V._wpp(p), r = V.canvas.getBoundingClientRect();
  const off = h.kind === 'radial' ? 30 : 40;   // radial: its arrow head (the ball sits inside other arrows' hit zones)
  const a = V.toScreen(p.clone().addScaledVector(h.dir, off * s)), b = V.toScreen(p.clone().addScaledVector(h.dir, off * s + 10));
  const n = Math.hypot(b.x - a.x, b.y - a.y);
  return {x: a.x + r.left, y: a.y + r.top, ux: (b.x - a.x) / n, uy: (b.y - a.y) / n}; })"""


async def wait_preview(b, s=2.5):
    await asyncio.sleep(s)


async def click_world(b, x, y, z):
    await b.click(*await b.js(f"{SCR}({x}, {y}, {z})"))


async def seg(b, label, row=None):
    ok = await b.js(f"""(() => {{ const rows = [...document.querySelectorAll('#dialog .dlg-body .field')]
        .filter((r) => {json.dumps(row)} === null || (r.querySelector('label') || {{}}).textContent === {json.dumps(row)});
      for (const r of rows) {{ const bt = [...r.querySelectorAll('.seg button')].find((x) => x.textContent === {json.dumps(label)});
        if (bt) {{ bt.click(); return true; }} }}
      return false; }})()""")
    check(f"seg button '{label}' exists", ok)


async def checkbox(b, label, want):
    return await b.js(f"""(() => {{ const r = [...document.querySelectorAll('#dialog .dlg-body .field')].find((x) => (x.querySelector('label') || {{}}).textContent === {json.dumps(label)});
      const cb = r && r.querySelector('input[type=checkbox]'); if (!cb) return false;
      if (cb.checked !== {json.dumps(want)}) cb.click(); return true; }})()""")


async def activate(b, key):
    return await b.js(f"(() => {{ const box = document.querySelector('#dialog .selbox[data-key={key}]'); if (!box) return false; box.click(); return true; }})()")


async def select_value(b, role, value):
    return await b.js(f"""(() => {{ const s = document.querySelector('#dialog select[data-role={role}]'); if (!s) return false;
      s.value = {json.dumps(value)}; s.onchange(); return s.value === {json.dumps(value)}; }})()""")


async def test_tapped(b, out):
    await b.js("app.openFeatureDialog('hole', null, {placement: 'face'}, {noSwing: true})")
    await asyncio.sleep(1.5)
    await click_world(b, 6, 5, 10)
    await wait_preview(b)
    await seg(b, "Distance", "Extents")
    await seg(b, "Tapped", "Tap type")
    await wait_preview(b)
    shown = await b.js("[...document.querySelectorAll('#dialog .dlg-body .field label')].map((l) => l.textContent)")
    check("tapped shows Thread / Modeled / Full tap depth, hides the clearance Size", all(x in shown for x in ("Thread", "Modeled", "Full tap depth")) and "Size" not in shown, shown)
    check("tapped thread size defaults to the clearance size (M3)", await b.js("app.dialog.f.threadSize") == "M3", await b.js("app.dialog.f.threadSize"))
    check("select M5", await select_value(b, "size", "M5"))
    await wait_preview(b, 4)
    s = await b.js(STATE)
    v_mod = s["vol"].get("bx")
    check("tapped M5 modeled: ok, thread 'M5', drill 4.2", s["status"] == "ok" and s["st"].get("thread") == "M5" and abs(s["st"].get("holeDiameter", 0) - 4.2) < 1e-6, (s["status"], s["message"], s["st"].get("thread"), s["st"].get("holeDiameter")))
    await b.shot(os.path.join(out, "hole_tapped_modeled.png"))
    check("Modeled checkbox found", await checkbox(b, "Modeled", False))
    await wait_preview(b, 3)
    s = await b.js(STATE)
    v_cos = s["vol"].get("bx")
    check("modeled thread removes more material than the cosmetic tap drill", v_mod is not None and v_cos is not None and v_mod < v_cos - 1, (v_mod, v_cos))
    check("cosmetic: status lists the thread, the viewer draws it", s["status"] == "ok" and len(s["st"].get("cosmetic") or []) == 1
          and len(s["cosmetic"]) == 1 and s["cosmetic"][0]["designation"] == "M5", (s["st"].get("cosmetic"), s["cosmetic"]))
    await b.js("app.viewer.fitTo ? app.viewer.fitTo([[-20, -15, 0], [20, 15, 10]]) : null")
    await b.shot(os.path.join(out, "hole_tapped_cosmetic.png"))
    await b.js("app.closeDialog(true)")
    await asyncio.sleep(3)
    s = await b.js(STATE)
    check("OK commits; the cosmetic thread stays drawn", s["dialog"] is None and s["status"] == "ok" and len(s["cosmetic"]) == 1, (s["status"], s["cosmetic"]))
    # remove it again so the later hole tests see the plain box
    await b.js("(() => { app.project.features.pop(); app.rebuild(); })()")
    await asyncio.sleep(3)
    check("cosmetic thread gone with its feature", await b.js("app.viewer.getCosmeticThreads().length") == 0)


async def test_concentric(b, out):
    await b.js("app.openFeatureDialog('hole', null, {placement: 'face', tapType: 'simple', diameter: '6.8', holeType: 'counterbore', cbDiameter: '11', cbDepth: '3'}, {noSwing: true})")
    await asyncio.sleep(1.5)
    f = {}
    # the rim of the existing Ø6.8 hole in nb (top face z=10): a point on the circle, or near its centre
    for (x, y, z) in [(3.4, 40, 10), (0, 36.6, 10), (-3.4, 40, 10), (0, 43.4, 10), (0, 40, 10)]:
        await click_world(b, x, y, z)
        await wait_preview(b, 2)
        f = await b.js("JSON.parse(JSON.stringify(app.dialog.f))")
        if f.get("points3d"):
            break
    p = [float(v) for v in (f.get("points3d") or [[None] * 3])[0]] if f.get("points3d") else None
    check("click on the hole rim -> concentric centre (0, 40, 10)", p is not None and all(abs(a - c) < 1e-3 for a, c in zip(p, (0, 40, 10))), f.get("points3d"))
    s = await b.js(STATE)
    check("counterbore on the existing hole: ok, removes material", s["status"] == "ok" and s["vol"]["nb"] < 16 * 16 * 10 - 363 - 100, (s["status"], s["message"], s["vol"].get("nb")))
    await b.shot(os.path.join(out, "hole_concentric.png"))
    await b.js("app.closeDialog(false)")
    await asyncio.sleep(2)


async def test_refs(b, out):
    await b.js("app.openFeatureDialog('hole', null, {placement: 'face', tapType: 'simple', diameter: '5', extent: 'distance', depth: '6'}, {noSwing: true})")
    await asyncio.sleep(1.5)
    await click_world(b, 6, 5, 10)
    await wait_preview(b)
    check("References field shown after placing", await activate(b, "refs"))
    await asyncio.sleep(1)
    await click_world(b, 0, -15, 10)       # front top edge (y = -15): distance 20
    await asyncio.sleep(1)
    await click_world(b, -20, 0, 10)       # left top edge (x = -20): distance 26
    await wait_preview(b, 3)
    s = await b.js(STATE)
    refs = s["f"].get("refs") or []
    dists = sorted(float(r["distance"]) for r in refs)
    check("two reference edges with the current distances (20, 26)", len(refs) == 2 and dists == [20.0, 26.0], refs)
    check("hole unchanged by picking the references (centre 6, 5)", s["status"] == "ok" and s["st"].get("holePoints") and
          abs(s["st"]["holePoints"][0][0] - 6) < 1e-6 and abs(s["st"]["holePoints"][0][1] - 5) < 1e-6, (s["status"], s["message"], s["st"].get("holePoints")))
    keys = [h["key"] for h in s["handles"]]
    check("handles: depth arrow, diameter knob, two reference arrows", keys == ["depth", "diameter", "ref1", "ref2"], keys)
    await b.shot(os.path.join(out, "hole_refs.png"))
    # type 10 into the first reference row (the y = -15 edge) -> the hole moves to y = -5
    i_front = next(i for i, r in enumerate(refs) if abs(float(r["distance"]) - 20) < 1e-6)
    await b.js(f"""(() => {{ const row = document.querySelectorAll('#dialog [data-role=ref]')[{i_front}]; const inp = row.querySelector('input');
      inp.value = '10'; inp.dispatchEvent(new KeyboardEvent('keydown', {{key: 'Enter'}})); }})()""")
    await wait_preview(b, 3)
    s = await b.js(STATE)
    hp = (s["st"].get("holePoints") or [[None, None]])[0]
    check("typed reference distance 10 moves the hole to y = -5", s["status"] == "ok" and hp[1] is not None and abs(hp[1] + 5) < 1e-6 and abs(hp[0] - 6) < 1e-6, (s["status"], s["message"], hp))
    # drag the other reference arrow (left edge) outward -> larger distance
    key = f"ref{2 - i_front}"
    a = await b.js(f"{ARROWK}('{key}')")
    if a:
        await b.drag(a["x"], a["y"], a["x"] + a["ux"] * 30, a["y"] + a["uy"] * 30)
        await wait_preview(b, 3)
    s = await b.js(STATE)
    other = s["f"]["refs"][1 - i_front]
    check("dragging a reference arrow writes a larger distance", a and float(other["distance"]) > 26, other.get("distance"))
    # diameter knob: drag outward -> larger diameter
    a = await b.js(f"{ARROWK}('diameter')")
    if a:
        await b.drag(a["x"], a["y"], a["x"] + a["ux"] * 25, a["y"] + a["uy"] * 25)
        await wait_preview(b, 3)
    s = await b.js(STATE)
    check("dragging the diameter knob writes a larger diameter", a and float(s["f"]["diameter"]) > 5, s["f"].get("diameter"))
    await b.shot(os.path.join(out, "hole_refs_moved.png"))
    # ✕ on the To face selection clears it (Stage 1 bug: it reset to the XY plane)
    await seg(b, "To", "Extents")
    await asyncio.sleep(1)
    await b.js("(() => { const box = document.querySelector('#dialog .selbox[data-key=toFace]'); box.querySelector('.clr').click(); })()")
    await wait_preview(b, 3)
    s = await b.js(STATE)
    summ = await b.js("(document.querySelector('#dialog .selbox[data-key=toFace]') || {}).textContent")
    check("✕ clears To face (null, 'Select plane'), banner asks for the face", s["f"].get("toFace") is None and "Select plane" in (summ or "")
          and s["status"] == "error" and "face the hole goes to" in (s["banner"] or ""), (s["f"].get("toFace"), summ, s["banner"]))
    await b.js("app.closeDialog(false)")
    await asyncio.sleep(2)


async def test_sketch_points(b, out):
    await b.js("app.openFeatureDialog('hole', null, {placement: 'sketch', sketch: 'sk', points: 'all', tapType: 'simple', diameter: '4', extent: 'distance', depth: '5'}, {noSwing: true})")
    await asyncio.sleep(2.5)
    s = await b.js(STATE)
    check("all sketch points -> two holes", s["status"] == "ok" and len(s["st"].get("holePoints") or []) == 2, (s["status"], s["message"], s["st"].get("holePoints")))
    keys = [h["key"] for h in s["handles"]]
    check("sketch-point hole shows the depth arrow (+ diameter knob)", keys[:1] == ["depth"] and abs(s["handles"][0]["value"] - 5) < 1e-9, s["handles"])
    check("Points field active", await activate(b, "points"))
    await asyncio.sleep(1)
    await click_world(b, 8, -50, 10)
    await wait_preview(b, 3)
    s = await b.js(STATE)
    check("clicking one sketch point picks just it", s["f"].get("points") == ["p2"] and len(s["st"].get("holePoints") or []) == 1
          and abs(s["st"]["holePoints"][0][0] - 8) < 1e-6, (s["f"].get("points"), s["st"].get("holePoints"), s["message"]))
    await b.shot(os.path.join(out, "hole_sketch_point.png"))
    a = await b.js(f"{ARROWK}('depth')")
    if a:
        await b.drag(a["x"], a["y"], a["x"] + a["ux"] * 30, a["y"] + a["uy"] * 30)
        await wait_preview(b, 3)
    s = await b.js(STATE)
    check("dragging the sketch hole's depth arrow writes a larger depth", a and float(s["f"]["depth"]) > 5, s["f"].get("depth"))
    await b.js("app.closeDialog(true)")
    await asyncio.sleep(3)
    s = await b.js(STATE)
    check("OK commits the sketch-point hole", s["dialog"] is None and s["status"] == "ok", (s["status"], s["message"]))


async def test_thread(b, out):
    await b.js("app.openFeatureDialog('thread', null, {}, {noSwing: true})")
    await asyncio.sleep(1.5)
    s = await b.js(STATE)
    v0 = s["vol"]["cy"]
    await click_world(b, 44, 0, 8)
    await wait_preview(b, 4)
    check("Modeled checkbox (on by default) can be turned off", await checkbox(b, "Modeled", False))
    for _ in range(20):   # the preview rebuild of a modelled -> cosmetic thread can take a few seconds
        await wait_preview(b, 1)
        s = await b.js(STATE)
        if s["cosmetic"]:
            break
    check("cosmetic thread: ok, no material removed, drawn by the viewer", s["status"] == "ok" and abs(s["vol"]["cy"] - v0) < 1e-6
          and len(s["cosmetic"]) == 1 and s["cosmetic"][0]["designation"] == "M8" and not s["cosmetic"][0]["internal"], (s["status"], s["message"], s["vol"]["cy"], v0, s["cosmetic"]))
    await b.shot(os.path.join(out, "thread_cosmetic.png"))
    check("Full length can be turned off", await checkbox(b, "Full length", False))
    await wait_preview(b, 3)
    s = await b.js(STATE)
    keys = [h["key"] for h in s["handles"]]
    check("offset + length arrows", keys == ["offset", "length"] and abs(s["handles"][1]["value"] - 10) < 1e-9, s["handles"])
    a = await b.js(f"{ARROWK}('length')")
    if a:
        await b.drag(a["x"], a["y"], a["x"] - a["ux"] * 30, a["y"] - a["uy"] * 30)
        await wait_preview(b, 3)
    s = await b.js(STATE)
    check("dragging the length arrow writes a shorter length", a and 0 < float(s["f"]["length"]) < 10 and s["status"] == "ok", (s["f"].get("length"), s["status"], s["message"]))
    check("cosmetic thread follows the length", s["cosmetic"] and abs(s["cosmetic"][0]["length"] - float(s["f"]["length"])) < 1e-6, s["cosmetic"])
    await b.shot(os.path.join(out, "thread_length_arrow.png"))
    await b.js("app.closeDialog(false)")
    await asyncio.sleep(2)


async def test_coil(b, out):
    await b.js("app.openFeatureDialog('coil', null, {position: ['0', '-90', '0']}, {noSwing: true})")
    await asyncio.sleep(3)
    await seg(b, "Spiral", "Type")
    await wait_preview(b, 4)
    s = await b.js(STATE)
    check("spiral coil: ok, only the diameter knob", s["status"] == "ok" and [h["key"] for h in s["handles"]] == ["diameter"], (s["status"], s["message"], s["handles"]))
    await b.shot(os.path.join(out, "coil_spiral.png"))
    await seg(b, "Rev + P", "Type")
    await asyncio.sleep(0.5)
    check("base plane field", await activate(b, "plane"))
    await asyncio.sleep(1)
    await click_world(b, 10, -50, 10)   # top face of sb (z = 10)
    await wait_preview(b, 4)
    s = await b.js(STATE)
    vol_ok = s["status"] == "ok"
    check("coil on the picked top face: ok, height arrow starts on the face", vol_ok and s["f"].get("plane", {}).get("ref") == "face"
          and [h["key"] for h in s["handles"]] == ["height", "diameter"], (s["status"], s["message"], s["f"].get("plane"), s["handles"]))
    zmin = await b.js("(() => { const st = app.payload.preview; return st && st.handles ? st.handles.origin[2] : null; })()")
    check("coil base on z = 10", zmin is not None and abs(zmin - 10) < 1e-6, zmin)
    await b.shot(os.path.join(out, "coil_on_face.png"))
    await b.js("app.closeDialog(false)")
    await asyncio.sleep(2)


async def main(out):
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(errors="replace")
    tmp = tempfile.mkdtemp()
    out = out or tmp
    os.makedirs(out, exist_ok=True)
    proj = os.path.join(tmp, "2e_hole_thread.cadproj.json")
    with open(proj, "w", encoding="utf-8") as fh:
        json.dump(PROJECT, fh)
    prof = tempfile.mkdtemp()
    proc = subprocess.Popen([EDGE, "--headless=new", f"--remote-debugging-port={CDP}", f"--user-data-dir={prof}", "--window-size=1500,900",
                             "--use-angle=swiftshader", "--enable-unsafe-swiftshader", "--no-first-run", "about:blank"],
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        page = None
        for _ in range(100):
            try:
                tabs = json.loads(urllib.request.urlopen(f"http://127.0.0.1:{CDP}/json").read())
                page = next(t for t in tabs if t["type"] == "page")
                break
            except Exception:
                time.sleep(0.3)
        async with websockets.connect(page["webSocketDebuggerUrl"], max_size=50_000_000) as ws:
            b = Browser(ws)
            asyncio.create_task(b.reader())
            await b.call("Runtime.enable"); await b.call("Page.enable")
            await b.call("Emulation.setDeviceMetricsOverride", width=1500, height=900, deviceScaleFactor=1, mobile=False)
            await b.call("Page.navigate", url=URL); await asyncio.sleep(4)
            for k in range(60):   # a cold headless Edge / a server still starting can take a while
                if await b.js("typeof app === 'object' && typeof app.open === 'function'"):
                    break
                if k % 20 == 19:
                    await b.call("Page.navigate", url=URL)
                await asyncio.sleep(0.5)
            # the app restores the server's current project on load: let that finish, then open ours and check it stuck
            for _ in range(40):
                if await b.js("!!(app.project && app.payload)"):
                    break
                await asyncio.sleep(0.5)
            for _ in range(5):
                await b.js(f"app.open({json.dumps(proj)})"); await asyncio.sleep(3)
                if await b.js(f"app.project && app.project.name === {json.dumps(PROJECT['name'])}"):
                    break
            only = os.environ.get("ONLY")
            for name, fn in [("tapped", test_tapped), ("concentric", test_concentric), ("refs", test_refs),
                             ("sketch", test_sketch_points), ("thread", test_thread), ("coil", test_coil)]:
                if not only or name in only.split(","):
                    await fn(b, out)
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
