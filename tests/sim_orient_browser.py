"""Browser test for web/js/sim/orient.js (strength check 7B "Try orientations"): opens a scratch L hook with a load case,
calls tryOrientations(app, simId), reads the list, clicks the best row and checks print.bodies[id].rot, one undo step.
    FORGE_URL=http://127.0.0.1:9217/ FORGE_CDP=9317 .venv/Scripts/python tests/sim_orient_browser.py
Needs a running server (FORGE_URL) and Edge. Scratch project only (nothing under projects/ is touched).
"""
import asyncio
import json
import os
import subprocess
import sys
import time
import urllib.request
import tempfile

import websockets

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from manip_browser import CDP, EDGE, URL, Browser  # noqa: E402

FAILS = []


def check(name, cond, got=None):
    print(("ok    " if cond else "FAIL  ") + name + ("" if got is None else f"   [{str(got)[:200]}]"))
    if not cond:
        FAILS.append(name)


PROJECT = {
    "format": "cadproj", "version": 1, "name": "orient ui test", "units": "mm", "material": "PLA", "parameters": {},
    "features": [{"id": "b1", "type": "box", "size": [6, 10, 40], "centered": False, "position": [0, -5, 0]},
                 {"id": "b2", "type": "box", "size": [30, 10, 6], "centered": False, "position": [0, -5, 0], "operation": "join"}],
    "bodies": {}, "print": {"printer": {"bed": [256, 256, 256]}},
    "simulations": [{"id": "s", "bodies": ["b1"], "material": "PLA", "print": {"layerDir": "print"},
                     "supports": [{"id": "fx", "kind": "fixed", "faces": {"items": [{"p": [3, 0, 40], "n": [0, 0, 1]}]}}],
                     "loads": [{"id": "f", "kind": "force", "value": "3 N", "dir": "-Z", "faces": {"items": [{"p": [30, 0, 3], "n": [1, 0, 0]}]}}],
                     "mesh": {"level": "draft"}}],
}


async def main():
    prof = tempfile.mkdtemp()
    tmp = tempfile.mkdtemp()
    path = os.path.join(tmp, "orient_ui.cadproj.json")
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(PROJECT, fh)
    proc = subprocess.Popen([EDGE, "--headless=new", f"--remote-debugging-port={CDP}", f"--user-data-dir={prof}", "--window-size=1500,900",
                             "--use-angle=swiftshader", "--enable-unsafe-swiftshader", "--no-first-run", "about:blank"],
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        page = None
        for _ in range(100):
            try:
                page = next(t for t in json.loads(urllib.request.urlopen(f"http://127.0.0.1:{CDP}/json").read()) if t["type"] == "page")
                break
            except Exception:  # noqa: BLE001
                time.sleep(0.2)
        async with websockets.connect(page["webSocketDebuggerUrl"], max_size=50_000_000) as ws:
            b = Browser(ws)
            asyncio.create_task(b.reader())
            await b.call("Runtime.enable")
            await b.call("Page.enable")
            await b.call("Page.navigate", url=URL)
            await asyncio.sleep(2)
            for _ in range(120):
                if await b.js("typeof window.app === 'object' && !!window.app && typeof window.app.open === 'function'"):
                    break
                await asyncio.sleep(0.5)
            await b.js("window.__errs = []; window.addEventListener('error', (e) => window.__errs.push(String(e.message)));"
                       " window.addEventListener('unhandledrejection', (e) => window.__errs.push(String(e.reason))); 1")
            await b.js(f"app.open({json.dumps(path)})")
            await asyncio.sleep(4)
            # the SIMULATE tab (7A) owns project.simulations in the app; here the load case is put in by hand
            await b.js(f"app.project.simulations = {json.dumps(PROJECT['simulations'])}; 1")
            await b.js("window.__r = null; import('/js/sim/orient.js').then(m => m.tryOrientations(app, 's').then(r => { window.__r = r || 'none'; })); 1")
            for _ in range(120):
                if await b.js("!!window.__r"):
                    break
                await asyncio.sleep(0.5)
            rows = await b.js("document.querySelectorAll('.orient-row').length")
            check("list shows the candidate orientations", rows >= 3, rows)
            top = await b.js("document.querySelector('.orient-row').textContent")
            check("best row: layers normal to Y, no support", "normal to Y" in top and "no support" in top, top)
            before = await b.js("JSON.stringify(((app.project.print||{}).bodies||{}).b1 || null)")
            await b.js("document.querySelector('.orient-row').click(); 1")
            await asyncio.sleep(0.5)
            rot = json.loads(await b.js("JSON.stringify(app.project.print.bodies.b1.rot)"))
            check("click writes print.bodies[id].rot (rotation matrix)", len(rot) == 9, rot)
            check("layer direction (R^T z) is Y", abs(abs(rot[7]) - 1) < 1e-6 or abs(abs(rot[5]) - 1) < 1e-6, rot)
            await b.js("app.undo(); 1")
            await asyncio.sleep(0.5)
            after = await b.js("JSON.stringify(((app.project.print||{}).bodies||{}).b1 || null)")
            check("one undo step restores the orientation", after == before, [before, after])
            errs = await b.js("JSON.stringify(window.__errs || [])")
            check("no page errors", errs == "[]", errs)
    finally:
        subprocess.run(["taskkill", "/F", "/T", "/PID", str(proc.pid)], capture_output=True)
    print("PASSED" if not FAILS else f"FAILED: {len(FAILS)} check(s)")
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
