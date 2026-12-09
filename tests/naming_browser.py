"""Browser test for Stage 3 / 3.0 persistent face names (picked references carry face tags).

    FORGE_URL=http://127.0.0.1:9201/ FORGE_CDP=10201 .venv/Scripts/python tests/naming_browser.py [out_dir]

Needs a running CompuCAD server (FORGE_URL) and Edge (started headless on FORGE_CDP, killed on exit). Opens a
scratch project (a box with a height parameter H) and checks with real CDP mouse input:
  - Press Pull: clicking the top face stores a face item with tag "b1/top" next to its geometric signature;
    the preview is ok and OK commits it;
  - Fillet: clicking the top-front edge stores ft = the names of its two faces (b1/top, b1/front);
  - Create sketch on this face (right-click menu) stores a face plane spec with the tag;
  - after H = 10 -> 60 (the top moves 50 mm, far beyond the geometric tolerance) every feature still builds
    on the right faces: 40 x 30 x 65 box, the fillet and the sketch on the moved top; the press pull status says
    the reference followed its face by name (blue note in the dialog, timeline tooltip).
Screenshots go to out_dir. Exit code 0 when every check passes.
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
from manip_browser import EDGE, SCR, Browser  # noqa: E402

URL = os.environ.get("FORGE_URL", "http://127.0.0.1:8765/")
CDP = int(os.environ.get("FORGE_CDP", "9333"))

PROJECT = {"format": "cadproj", "version": 1, "name": "3.0 naming test", "units": "mm", "material": "PLA",
           "parameters": {"H": {"expr": "10"}},
           "features": [{"id": "b1", "type": "box", "size": [40, 30, "H"], "position": [0, 0, 0], "centered": True,
                         "operation": "new"}],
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
  const p = await r.json(); return {features: p.features.map((s) => [s.id, s.status, s.message || '', s.info || '', s.refound || null]),
    bodies: p.bodies.map((b) => [b.id, +b.stats.volume.toFixed(3), b.stats.size.map((x) => +x.toFixed(3))])}; })()"""

DLG = """(() => { const d = app.dialog; if (!d) return null; const st = document.querySelector('#dialog .dlg-status');
  const ok = document.querySelector('#dialog [data-a=ok]'); const pv = app.payload && app.payload.preview;
  return {type: d.type, f: JSON.parse(JSON.stringify(d.f)), status: st.className, msg: st.textContent, okDisabled: ok.disabled,
          pvStatus: pv && pv.status}; })()"""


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


async def run(b, path, out):
    await b.js(f"app.open({json.dumps(path)})")
    await settle(b, 2)
    await b.js("(() => { const V = app.viewer; const T = V.target.constructor; V.animateTo(new T(1, -1.2, 0.9).normalize(), new T(0, 0, 1)); })()")
    await settle(b, 1.5)
    tags = await b.js("app.payload.bodies[0].mesh.faces.map((f) => f.tag)")
    check("payload faces carry tags (box roles)", sorted(tags) == sorted(["b1/top", "b1/bottom", "b1/left", "b1/right", "b1/front", "b1/back"]), tags)

    # --- press pull the top face
    await b.js("app.openFeatureDialog('press_pull', null, {}, {noSwing: true})")
    await settle(b, 1.5)
    await click_world(b, 6, 4, 10)
    s = await b.js(DLG)
    it = (s["f"].get("faces") or {}).get("items") or [{}]
    check("top face pick stores tag b1/top + signature (p, q, n, t, a, body)",
          it[0].get("tag") == "b1/top" and all(k in it[0] for k in ("p", "q", "n", "t", "a", "body")), it[0])
    # 3A: a new press pull defaults to Automatic (box top -> Modify the box height); this test is about a press
    # pull feature that follows its face by name, so pick New offset
    await b.js("""(() => { const row = [...document.querySelectorAll('#dialog .field')].find((r) => r.querySelector('label').textContent === 'Offset type');
        const s = row.querySelector('select'); s.value = 'offset'; s.dispatchEvent(new Event('change')); })()""")
    await settle(b, 1)
    await b.js("""(() => { const row = [...document.querySelectorAll('#dialog .field')].find((r) => r.querySelector('label').textContent === 'Distance');
        const i = row.querySelector('input'); i.focus(); i.select(); })()""")
    await b.call("Input.insertText", text="5")
    await b.key("Enter")
    await settle(b)
    s = await b.js(DLG)
    check("press pull preview ok, no banner", s["pvStatus"] == "ok" and "hidden" in s["status"], (s["pvStatus"], s["status"]))
    await b.shot(os.path.join(out, "naming_pp_pick.png"))
    await b.js("document.querySelector('#dialog [data-a=ok]').click()")
    await settle(b)

    # --- fillet the top-front edge
    await b.js("app.openFeatureDialog('fillet', null, {radius: '2'}, {noSwing: true})")
    await settle(b, 1.5)
    await click_world(b, 4, -15, 15)
    s = await b.js(DLG)
    items = s["f"]["edges"]["items"]
    ft = items[0].get("ft") if items else None
    check("edge pick stores ft = names of its two faces (b1/top, b1/front)", ft and sorted(ft) == ["b1/front", "b1/top"], items)
    check("fillet preview ok", s["pvStatus"] == "ok", s["pvStatus"])
    await b.shot(os.path.join(out, "naming_fillet_pick.png"))
    await b.js("document.querySelector('#dialog [data-a=ok]').click()")
    await settle(b)

    # --- sketch on the top face from the right-click menu
    x, y = await b.js(f"{SCR}(-12, 6, 15)")
    await b.mouse("mouseMoved", x, y)
    await b.mouse("mousePressed", x, y, button="right", buttons=2)
    await b.mouse("mouseReleased", x, y, button="right", buttons=0)
    await asyncio.sleep(1.0)
    menu = await b.js("[...document.querySelectorAll('.menu button, .popmenu button, .ctx-menu button, .menu div, .popmenu div')].map((x) => x.textContent)")
    clicked = await b.js("""(() => { const it = [...document.querySelectorAll('button, div')].find((x) => x.textContent === 'Create sketch on this face' && x.offsetParent);
        if (!it) return false; it.click(); return true; })()""")
    await settle(b, 2)
    sk = await b.js("app.sketchFeature ? JSON.parse(JSON.stringify(app.sketchFeature.plane)) : null")
    check("Create sketch on this face stores a face plane spec with tag b1/top", clicked and sk and sk.get("tag") == "b1/top", (clicked, sk, menu))
    if sk:
        # a circle in the sketch (solver data written directly), then finish
        await b.js("""(() => { const f = app.sketchFeature; f.points = Object.assign(f.points || {}, {c9: [-10, 5]});
            f.entities = (f.entities || []).concat([{id: 'cc', type: 'circle', c: 'c9', r: 4}]);
            f.constraints = (f.constraints || []).concat([{type: 'fix', p: 'c9'}, {type: 'radius', e: 'cc', value: 4}]); })()""")
        await b.js("app.finishSketch()")
        await settle(b, 2)
        await b.js("app.project.features.push({id: 'boss', type: 'extrude', sketch: app.project.features[app.project.features.length - 1].id, profiles: 'auto', extent: 'distance', distance: 3, operation: 'join'}); app.rebuild()")
        await settle(b, 2)
    s0 = await b.js(STATE)
    check("model at H=10: all ok", all(f[1] == "ok" for f in s0["features"]), s0["features"])

    # --- move the top face far away
    await b.js("app.project.parameters.H.expr = '60'; app.rebuild()")
    await settle(b, 3)
    s1 = await b.js(STATE)
    st = {f[0]: f for f in s1["features"]}
    check("H=60: every feature ok", all(f[1] == "ok" for f in s1["features"]), s1["features"])
    body = s1["bodies"][0]
    check("H=60: the press pull still pulls the top (40 x 30 x 65 + boss 3 = 68 tall)", body[2] == [40, 30, 68] if sk else body[2][2] == 65, body)
    pp = next(f for f in s1["features"] if f[0].startswith("pp") or f[0].startswith("press"))
    check("the press pull status says the reference followed its face by name", "by name" in pp[3] and pp[4] == {"faces": [0]}, pp)
    await b.shot(os.path.join(out, "naming_H60.png"))
    tip = await b.js("[...document.querySelectorAll('.tl-item')].map((x) => x.title).find((t) => t.includes('by name')) || ''")
    check("timeline tooltip shows the info note", "by name" in tip, tip)
    await b.js(f"app.editFeature(app.project.features.find((f) => f.id === {json.dumps(pp[0])}))")
    await settle(b, 2)
    s = await b.js(DLG)
    check("editing the press pull shows the blue info note (OK enabled)", s and "info" in s["status"] and "by name" in s["msg"] and not s["okDisabled"],
          s and (s["status"], s["msg"]))
    await b.shot(os.path.join(out, "naming_info_note.png"))
    await b.js("app.closeDialog(false)")
    await settle(b, 1)


async def main(out):
    tmp = tempfile.mkdtemp()
    out = out or tmp
    os.makedirs(out, exist_ok=True)
    path = os.path.join(tmp, "naming.cadproj.json")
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
