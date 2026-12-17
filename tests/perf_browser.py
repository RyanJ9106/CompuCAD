"""Browser performance / leak checks (Stage 8C): render on demand, GPU resources freed, instant dialog preview.

    FORGE_URL=http://127.0.0.1:9250/ FORGE_CDP=9350 .venv/Scripts/python tests/perf_browser.py [out_dir]

Needs a running server (FORGE_URL) and Edge. Works on a scratch copy of tests/regress/base_preview_perf_part20.cadproj.json.
Limits are generous so a loaded machine does not flake; they still separate "flat" from "grows with every action".
  - idle: no frames are drawn while nothing happens (render on demand); orbit / a rebuild do draw frames
  - the GPU geometry count stays flat over repeated rebuilds, hovers and sketch drags
  - the first preview request of a dialog leaves at once (no fixed 120 ms debounce) while typing stays debounced
  - the mesh cache is capped; a canvas capture still works without preserveDrawingBuffer
  - web/index.html's modulepreload block matches the import graph (tools/gen_preload.py --check)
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
from manip_browser import EDGE, URL, CDP, Browser, check, FAILS  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PART = os.path.join(ROOT, "tests", "regress", "base_preview_perf_part20.cadproj.json")
GEOMS = "app.viewer.renderer.info.memory.geometries"


async def main(out):
    tmp = tempfile.mkdtemp()
    out = out or tmp
    os.makedirs(out, exist_ok=True)
    part = json.load(open(PART, encoding="utf-8"))
    part.pop("expect", None)
    path = os.path.join(tmp, "perf8c.cadproj.json")
    json.dump(part, open(path, "w", encoding="utf-8"))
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
                time.sleep(0.2)
        async with websockets.connect(page["webSocketDebuggerUrl"], max_size=50_000_000) as ws:
            b = Browser(ws)
            asyncio.create_task(b.reader())
            await b.call("Runtime.enable"); await b.call("Page.enable")
            await b.call("Emulation.setDeviceMetricsOverride", width=1500, height=900, deviceScaleFactor=1, mobile=False)
            await b.call("Page.navigate", url=URL)
            for _ in range(80):
                await asyncio.sleep(0.5)
                if await b.js("typeof app !== 'undefined' && !!app.open && !!app.payload"):
                    break
            await b.js(f"app.open({json.dumps(path)})"); await asyncio.sleep(3)

            # ---- idle: no frames
            await asyncio.sleep(1.0)
            f0 = await b.js("app.viewer._frames"); await asyncio.sleep(2.5); f1 = await b.js("app.viewer._frames")
            check("idle view draws no frames", f1 - f0 <= 1, f1 - f0)
            await b.js("app.viewer.orbit(40, 10)"); await asyncio.sleep(0.3)
            check("a camera move draws a frame", await b.js("app.viewer._frames") > f1)
            f2 = await b.js("app.viewer._frames")
            await b.js("app.viewer.animateTo(new (app.viewer.target.constructor)(0, -1, 0.3), new (app.viewer.target.constructor)(0, 0, 1))"); await asyncio.sleep(0.8)
            check("a view animation draws frames", await b.js("app.viewer._frames") - f2 >= 5, await b.js("app.viewer._frames") - f2)
            await asyncio.sleep(0.5); f3 = await b.js("app.viewer._frames"); await asyncio.sleep(1.5)
            check("and stops when it ends", await b.js("app.viewer._frames") - f3 <= 1)

            # ---- capture works without preserveDrawingBuffer
            n = await b.js("app.viewer.screenshot().length")
            check("canvas capture returns an image", n > 20000, n)
            check("renderer keeps no drawing buffer", await b.js("app.viewer.renderer.getContextAttributes().preserveDrawingBuffer") is False)

            # ---- rebuild leak: 15 parameter changes
            g0 = await b.js(GEOMS)
            for i in range(15):
                await b.js(f"(async () => {{ app.project.parameters.L.expr = '{80 + (i % 5)}'; await app.rebuild(); }})()")
                await asyncio.sleep(0.15)
            await asyncio.sleep(1.0)
            g1 = await b.js(GEOMS)
            check("GPU geometry count flat over 15 rebuilds", g1 - g0 <= 6, (g0, g1))

            # ---- hover leak: 300 moves with faces + edges pickable
            await b.js("app.viewer.setPickMode({faces: true, edges: true})")
            g0 = await b.js(GEOMS)
            for i in range(300):
                await b.mouse("mouseMoved", 330 + (i * 7) % 850, 250 + (i * 13) % 450)
                if i % 50 == 0:
                    await asyncio.sleep(0.05)
            await asyncio.sleep(0.5)
            g1 = await b.js(GEOMS)
            check("GPU geometry count flat over 300 hovers", g1 - g0 <= 6, (g0, g1))
            await b.js("app.viewer.setPickMode({faces: true})")

            # ---- sketch drag leak
            skid = await b.js("(app.project.features.filter(f => f.type === 'sketch' && Object.keys(f.points||{}).length > 2).pop() || {}).id")
            await b.js(f"app.enterSketch(app.project.features.find(f => f.id === '{skid}'))"); await asyncio.sleep(1.2)
            pt = await b.js("""(() => { const sk = app.sketcher, f = sk.f; const fixed = new Set((f.constraints||[]).filter(c => c.type === 'fix').map(c => c.p || c.a));
               const r = app.viewer.canvas.getBoundingClientRect();
               for (const [id, p] of Object.entries(f.points)) { if (fixed.has(id)) continue; const q = sk.screenOf(p[0], p[1]); const x = q.x + r.left, y = q.y + r.top;
                 if (x > r.left + 20 && x < r.right - 80 && y > r.top + 20 && y < r.bottom - 80) return {id, x, y}; } return null; })()""")
            check("found a draggable sketch point", pt is not None)
            if pt:
                g0 = await b.js(GEOMS)
                x, y = pt["x"], pt["y"]
                await b.mouse("mouseMoved", x, y)
                await b.mouse("mousePressed", x, y, "left", 1)
                for i in range(80):
                    await b.mouse("mouseMoved", x + (i % 30), y + (i % 30) * 0.5, "left", 1)
                    await asyncio.sleep(0.01)
                await b.mouse("mouseReleased", x, y, "left", 0)
                await asyncio.sleep(1.5)
                g1 = await b.js(GEOMS)
                check("GPU geometry count flat over 80 sketch drag steps", g1 - g0 <= 12, (g0, g1))
            await b.js("app.finishSketch()"); await asyncio.sleep(1.0)

            # ---- dialog open: first preview leaves at once
            await b.js("""(() => { window._rqT = []; const o = app.api.rebuild; app.api.rebuild = (...a) => { window._rqT.push(performance.now()); return o.apply(app.api, a); }; })()""")
            await b.js("window._rqT.length = 0; window._t0 = performance.now(); app.editFeature(app.project.features.find(f => f.type === 'fillet'))")
            await asyncio.sleep(1.5)
            d = await b.js("window._rqT.length ? window._rqT[0] - window._t0 : null")
            check("first preview request leaves without the debounce delay", d is not None and d < 60, d)
            await b.js("window._rqT.length = 0; window._t0 = performance.now(); app.dialog.f.radius = '1.1'; app.dialog.change(false)")
            await asyncio.sleep(1.0)
            d = await b.js("window._rqT.length ? window._rqT[0] - window._t0 : null")
            check("typing in a dialog is still debounced", d is not None and d >= 80, d)
            await b.js("app.closeDialog(false)"); await asyncio.sleep(0.8)

            # ---- mesh cache cap
            mb = await b.js("(app.viewer._meshBytes || 0) / 1048576")
            check("mesh cache stays under its byte cap", mb <= 200, round(mb, 1))
            check("mesh cache holds decoded arrays", await b.js("[...app.viewer.meshCache.values()].every(d => d.pos instanceof Float32Array)"))
            await b.shot(os.path.join(out, "perf_8c.png"))
            check("no page errors", not [l for l in b.logs if "EXCEPTION" in l or "Object3D" in l], b.logs[:3])
    finally:
        subprocess.run(["taskkill", "/PID", str(proc.pid), "/T", "/F"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    r = subprocess.run([sys.executable, os.path.join(ROOT, "tools", "gen_preload.py"), "--check"])
    check("index.html modulepreload block is up to date", r.returncode == 0)
    print("\n%s" % ("ALL PASS" if not FAILS else "FAILED: %d" % len(FAILS)))
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main(sys.argv[1] if len(sys.argv) > 1 else None)))
