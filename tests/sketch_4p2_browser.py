"""Browser test for Stage 4 polish 4P2 (live linked geometry + exact spline trim), real mouse / key input:
- (a) project a box face edge, draw a line dimensioned to it and keep the sketch open; change the driving parameter
  mid-sketch -> the projected lines move, the dimension stays satisfied, the active tool / selection survive and no undo
  step is added; undo of the parameter change moves them back
- (b) trim a spline between two lines: both kept pieces follow the original curve (max deviation within
  max(0.01 mm, 0.1 % of the length)); the same for an ellipse trimmed to a spline
    FORGE_URL=http://127.0.0.1:9182/ FORGE_CDP=10182 .venv/Scripts/python tests/sketch_4p2_browser.py [out_dir]
Needs a running CompuCAD server (FORGE_URL) and Edge. Opens a scratch project in a temp dir. Exit code 0 on pass.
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
from manip_browser import CDP, EDGE, URL, Browser  # noqa: E402
from sketch_browser import FAILS, SK, check, click_uv, press, settle  # noqa: E402

PROJECT = {"format": "cadproj", "version": 1, "name": "sketch 4p2 test", "units": "mm", "material": "PLA",
           "parameters": {"W": {"expr": "60"}, "D": {"expr": "40"}, "H": {"expr": "10"}},
           "features": [{"id": "b1", "type": "box", "name": "Box", "size": ["W", "D", "H"], "position": [0, 0, 0],
                         "centered": True, "operation": "new"}],
           "bodies": {}, "rollback": None}


def projected(sk):
    return [e for e in sk["entities"] if e.get("projected")]


async def wait_rebuild(b):
    await asyncio.sleep(3)
    await settle(b)


async def t_live_link(b, out):
    await b.js("app.createSketchOn({ref: 'face', tag: 'b1/top', point: [0, 0, 10], normal: [0, 0, 1], body: 'b1'}); 1")
    await asyncio.sleep(2.5)
    await settle(b)
    await b.js("app.sketcher.setTool('project'); 1")
    await click_uv(b, 12, 6, 1.5)
    await settle(b)
    await press(b, "Escape")
    await b.js("app.sketcher.setTool('line'); 1")
    await click_uv(b, -18, -12)
    await click_uv(b, -18, 12)
    await press(b, "Escape")
    await settle(b)
    sk = await b.js(SK)
    pl = [e for e in projected(sk) if e["type"] == "line"]
    mine = [e for e in sk["entities"] if e["type"] == "line" and not e.get("projected")]
    left = next((e for e in pl if all(abs(sk["points"][p][0] + 30) < 1e-3 for p in (e["p1"], e["p2"]))), None)
    check("setup: 4 projected lines, one drawn line, left projected edge found", len(pl) == 4 and len(mine) == 1 and left is not None, [len(pl), len(mine)])
    await b.js("app.sketcher.setTool('dimension'); 1")
    await click_uv(b, -18, 0)
    await click_uv(b, -30, 3)
    await click_uv(b, -24, 8, 0.6)
    await b.js("(() => { const i = document.getElementById('typein-input'); i.value = '10'; return 1; })()")
    await press(b, "Enter")
    await b.js("app.sketcher.cancelTool(); 1")
    await settle(b)
    sk = await b.js(SK)
    mx = sk["points"][mine[0]["p1"]][0]
    check("setup: dimension holds the line at x = -20", abs(mx + 20) < 1e-3, mx)
    # active tool + selection must survive the rebuild
    await b.js("app.sketcher.setTool('line'); 1")
    await b.js(f"app.sketcher.sel = [{{kind: 'entity', id: {json.dumps(mine[0]['id'])}}}]; 1")
    sel0 = await b.js("JSON.stringify(app.sketcher.sel)")
    u0 = await b.js("app.undoStack.length")
    await b.js("app.pushUndo(); app.project.parameters.W.expr = '100'; app.rebuild(); 1")
    u1 = await b.js("app.undoStack.length")
    await wait_rebuild(b)
    sk = await b.js(SK)
    xs = sorted({round(sk["points"][p][0], 3) for e in projected(sk) if e["type"] == "line" for p in (e["p1"], e["p2"])})
    check("W=100 mid-sketch: the projected points moved to x = -50 / 50 without leaving the sketch", xs == [-50, 50], xs)
    mx = [sk["points"][mine[0]["p1"]][0], sk["points"][mine[0]["p2"]][0]]
    check("W=100 mid-sketch: the dimensioned line follows (x = -40)", all(abs(x + 40) < 1e-3 for x in mx), mx)
    i = await b.js("({ok: app.sketcher.info && app.sketcher.info.ok, dof: app.sketcher.info && app.sketcher.info.dof})")
    check("W=100 mid-sketch: the sketch solves ok", i["ok"], i)
    check("W=100 mid-sketch: active tool and selection kept", await b.js("app.sketcher.tool") == "line" and await b.js("JSON.stringify(app.sketcher.sel)") == sel0)
    check("W=100 mid-sketch: the rebuild added no undo step (only the explicit one)", u1 == u0 + 1 and await b.js("app.undoStack.length") == u1, [u0, u1])
    await b.shot(os.path.join(out, "4p2_live.png"))
    await b.js("app.undo(); 1")
    await wait_rebuild(b)
    sk = await b.js(SK)
    xs = sorted({round(sk["points"][p][0], 3) for e in projected(sk) if e["type"] == "line" for p in (e["p1"], e["p2"])})
    check("undo of the parameter change mid-sketch: projected points back at x = -30 / 30", xs == [-30, 30], xs)
    mx = sk["points"][mine[0]["p1"]][0]
    check("undo: the dimensioned line is back at x = -20", abs(mx + 20) < 1e-3, mx)
    await b.js("app.sketcher.cancelTool(); app.finishSketch(); 1")
    await asyncio.sleep(2.5)


DEV_JS = """(() => {
  const S = app.sketcher;
  const dense = (cp, t0, t1, n) => { const o = []; for (let k = 0; k <= n; k++) o.push(cp.at(t0 + (t1 - t0) * k / n)); return o; };
  window.__ref = (id) => { const e = S.E(id); const cp = S._cparam(e); window['__o_' + id] = dense(cp, 0, cp.span, 4000); return cp.span; };
  window.__dev = (id, ref) => {
    const o = window['__o_' + (ref || id)]; const e = S.E(id); const cp = S._cparam(e);
    let worst = 0, len = 0, prev = null;
    for (const p of dense(cp, 0, cp.span, 400)) {
      let d = 1e9;
      for (let k = 0; k + 1 < o.length; k++) {
        const a = o[k], b = o[k + 1], dx = b[0] - a[0], dy = b[1] - a[1], l2 = dx * dx + dy * dy || 1e-18;
        const u = Math.max(0, Math.min(1, ((p[0] - a[0]) * dx + (p[1] - a[1]) * dy) / l2));
        d = Math.min(d, Math.hypot(p[0] - a[0] - dx * u, p[1] - a[1] - dy * u));
      }
      worst = Math.max(worst, d); if (prev) len += Math.hypot(p[0] - prev[0], p[1] - prev[1]); prev = p;
    }
    return [worst, len, e.pts.length];
  };
  return 1; })()"""


async def t_spline_trim(b, out):
    await b.js("app.createSketchOn('XY'); 1")
    await asyncio.sleep(2.5)
    await settle(b)
    await b.js(DEV_JS)
    await b.js("app.sketcher.setTool('spline'); 1")
    for p in [(-35, -20), (-25, 4), (-12, -24), (2, 6), (14, -22), (24, 2)]:
        await click_uv(b, *p)
    await press(b, "Enter")
    await settle(b, 0.4)
    await b.js("app.sketcher.cancelTool(); 1")
    for a, c in [((-14, -30), (-14, 16)), ((6, -30), (6, 16))]:
        await b.js("app.sketcher.setTool('line'); 1")
        await click_uv(b, *a)
        await click_uv(b, *c)
        await press(b, "Escape")
        await b.js("app.sketcher.cancelTool(); 1")
        await settle(b, 0.4)
    sk = await b.js(SK)
    spl = [e for e in sk["entities"] if e["type"] == "spline"]
    if len(spl) != 1:
        check("spline drawn", False, spl)
        return
    sid = spl[0]["id"]
    await b.js(f"window.__ref('{sid}')")
    await b.js("app.sketcher.setTool('trim'); 1")
    mid = await b.js(f"app.sketcher._cparam(app.sketcher.E('{sid}')).at(2.5)")   # between the two lines
    await click_uv(b, *mid)
    await settle(b)
    sk2 = await b.js(SK)
    pieces = [e for e in sk2["entities"] if e["type"] == "spline"]
    check("trim spline between two lines: two pieces remain", len(pieces) == 2, len(pieces))
    for pc in pieces:
        w, ln, n = await b.js(f"window.__dev('{pc['id']}', '{sid}')")
        tol = max(0.01, 0.001 * ln)
        check(f"trim spline: piece {pc['id']} follows the original (max deviation {w:.4f} mm, {n} fit points, tol {tol:.3f})", w < tol, [w, tol])
    i = await b.js("({ok: app.sketcher.info && app.sketcher.info.ok})")
    check("trim spline: sketch solves", i["ok"], i)
    await b.js("app.sketcher.cancelTool(); 1")
    await b.shot(os.path.join(out, "4p2_spline.png"))
    # ellipse -> spline
    await b.js("app.sketcher.setTool('ellipse'); 1")
    await click_uv(b, -10, -42)
    await click_uv(b, 5, -42)
    await click_uv(b, -10, -37)
    await settle(b, 0.4)
    await b.js("app.sketcher.cancelTool(); 1")
    sk = await b.js(SK)
    el = [e for e in sk["entities"] if e["type"] == "ellipse"]
    if not el:
        check("ellipse drawn", False)
        return
    eid = el[0]["id"]
    await b.js(f"window.__ref('{eid}')")
    await b.js("app.sketcher.setTool('line'); 1")
    await click_uv(b, -20, -39)
    await click_uv(b, 12, -39)
    await press(b, "Escape")
    await b.js("app.sketcher.cancelTool(); app.sketcher.setTool('trim'); 1")
    await settle(b, 0.4)
    await click_uv(b, -10, -37)
    await settle(b)
    sk2 = await b.js(SK)
    e2 = next((e for e in sk2["entities"] if e["id"] == eid), None)
    check("trim ellipse: became a spline", bool(e2) and e2["type"] == "spline", e2 and e2["type"])
    if e2 and e2["type"] == "spline":
        w, ln, n = await b.js(f"window.__dev('{eid}')")
        tol = max(0.01, 0.001 * ln)
        check(f"trim ellipse: the spline follows the ellipse (max deviation {w:.4f} mm, {n} fit points)", w < tol, [w, tol])
    await b.js("app.sketcher.cancelTool(); 1")
    await b.js("app.finishSketch(); 1")
    await asyncio.sleep(2.5)
    errs = await b.js("JSON.stringify(window.__errs || [])")
    check("no JS exceptions", errs == "[]", errs)


async def run(b, out):
    await t_live_link(b, out)
    await t_spline_trim(b, out)


async def main(out):
    tmp = tempfile.mkdtemp()
    out = out or tmp
    os.makedirs(out, exist_ok=True)
    proj = os.path.join(tmp, "sketch_4p2.cadproj.json")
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
                page = next(t for t in json.loads(urllib.request.urlopen(f"http://127.0.0.1:{CDP}/json").read()) if t["type"] == "page")
                break
            except Exception:  # noqa: BLE001
                time.sleep(0.2)
        async with websockets.connect(page["webSocketDebuggerUrl"], max_size=50_000_000) as ws:
            b = Browser(ws)
            asyncio.create_task(b.reader())
            await b.call("Runtime.enable")
            await b.call("Page.enable")
            await b.call("Emulation.setDeviceMetricsOverride", width=1500, height=900, deviceScaleFactor=1, mobile=False)
            await b.call("Page.navigate", url=URL)
            await asyncio.sleep(2)
            for _ in range(120):
                if await b.js("typeof window.app === 'object' && !!window.app && typeof window.app.open === 'function'"):
                    break
                await asyncio.sleep(0.5)
            await b.js("window.__errs = []; window.addEventListener('error', (e) => window.__errs.push(String(e.message)));"
                       " window.addEventListener('unhandledrejection', (e) => window.__errs.push(String(e.reason))); 1")
            await b.js(f"app.open({json.dumps(proj)})")
            await asyncio.sleep(4)
            await run(b, out)
    finally:
        subprocess.run(["taskkill", "/F", "/T", "/PID", str(proc.pid)], capture_output=True)
    print("PASSED" if not FAILS else f"FAILED: {len(FAILS)} check(s)")
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main(sys.argv[1] if len(sys.argv) > 1 else None)))
