"""Browser test for the DRAWING tab (web/js/drawing/mode.js): New Drawing from the MAKE group, a projected view placed
with a real mouse move (click the base view, move right, click; then below), drag a view (projected views stay aligned,
no model rebuild), edit a title block field, export PDF / DXF from the toolbar, a parameter change updates the views,
undo of a drawing edit without a rebuild, leaving the tab returns to the 3D view unchanged.
    FORGE_URL=http://127.0.0.1:9210/ FORGE_CDP=9310 .venv/Scripts/python tests/drawing_browser.py [out_dir]
Needs a running CompuCAD server (FORGE_URL) and Edge. Opens a scratch copy of tests/drawing_bracket.cadproj.json in a
temp dir (the user's projects are not touched). Exit code 0 when every check passes.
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
from manip_browser import CDP, EDGE, URL, Browser  # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))
FAILS = []
# sheet mm (y up) -> client px
SCR = """((x, y) => { const s = document.querySelector('#dw-svg'); const H = app.drawing.sheetSize()[1];
  const pt = s.createSVGPoint(); pt.x = x; pt.y = H - y; const q = pt.matrixTransform(s.getScreenCTM()); return [q.x, q.y]; })"""
STATE = """(() => { const D = app.drawing; const r = D.res || {};
  return { tab: app.tab, active: D.active, host: !!document.querySelector('#drawing-host'), cur: D.cur,
    drawings: (app.project.drawings || []).length, views: D.views().map((v) => ({id: v.id, kind: v.kind, side: v.side || null, parent: v.parent || null, at: v.at})),
    res: Object.fromEntries(Object.entries(r).map(([k, v]) => [k, {bbox: v.bbox, n: (v.visible || []).length, h: (v.hidden || []).length, err: v.error || null, approx: !!v.approx, scale: v.scaleText}])),
    busy: D.busy.size, tool: D.tool, sel: D.sel, undo: app.undoStack.length, rebuilds: (app.timings || []).length,
    feats: app.project.features.length, browser: [...document.querySelectorAll('[data-drawing]')].map((e) => e.dataset.drawing),
    svgLines: document.querySelectorAll('#dw-svg .dview polyline, #dw-svg .dview circle, #dw-svg .dview path').length,
    title: app.drawing.frame && app.drawing.frame.title }; })()"""


def check(name, cond, got=None):
    print(("ok    " if cond else "FAIL  ") + name + ("" if got is None else f"   [{json.dumps(got)[:400]}]"))
    if not cond:
        FAILS.append(name)


async def click_sel(b, sel, wait=1.0):
    p = await b.js(f"""(() => {{ const e = document.querySelector({json.dumps(sel)}); if (!e) return null; const r = e.getBoundingClientRect();
      return [r.left + r.width / 2, r.top + r.height / 2]; }})()""")
    if not p:
        check(f"element {sel} exists", False)
        return False
    await b.click(*p)
    await asyncio.sleep(wait)
    return True


async def wait_idle(b, t=30):
    for _ in range(int(t / 0.25)):
        if await b.js("app.drawing.busy.size === 0 && !app._rbBusy"):
            return True
        await asyncio.sleep(0.25)
    return False


async def scr(b, x, y):
    return await b.js(f"({SCR})({x}, {y})")


async def run(b, out):
    cam0 = await b.js("app.viewer.camera.position.toArray().map((x) => +x.toFixed(6))")
    st = await b.js(STATE)
    check("start: solid tab, no drawings", st["tab"] == "solid" and st["drawings"] == 0 and not st["host"], st)

    # ---------------------------------------------------------------- New Drawing from the MAKE group
    await click_sel(b, '.tbtn[data-tool="drawing_new"]', 0.8)
    check("New Drawing dialog opens", await b.js("!document.querySelector('#modal-wrap').classList.contains('hidden') && !!document.querySelector('#dn-size')"))
    await b.js("document.querySelector('#dn-size').value = 'A3'; document.querySelector('#dn-view').value = 'front'; 1")
    await b.js("[...document.querySelectorAll('#modal-wrap button')].find((x) => x.textContent === 'Create').click(); 1")
    await asyncio.sleep(1.0)
    await wait_idle(b)
    await asyncio.sleep(0.5)
    st = await b.js(STATE)
    check("drawing created: DRAWING tab, one drawing, base view v1", st["tab"] == "drawing" and st["host"] and st["drawings"] == 1 and [v["id"] for v in st["views"]] == ["v1"], st)
    check("base view computed (exact)", st["res"].get("v1", {}).get("n", 0) > 0 and not st["res"]["v1"]["approx"] and not st["res"]["v1"]["err"], st["res"])
    check("browser: Drawings folder lists it", st["browser"] == ["d1"], st["browser"])
    check("title block filled (name, material, scale, sheet)", st["title"] and st["title"]["title"] == "drawing ui test" and st["title"]["material"] == "PLA"
          and st["title"]["scale"] == st["res"]["v1"]["scale"] and st["title"]["sheet"] == "1 / 1", st["title"])
    check("toolbar: DRAWING groups", await b.js("[...document.querySelectorAll('.tlabel')].map((e) => e.textContent).join(',')") == "SHEET,VIEWS,ANNOTATE,EXPORT")
    rb0 = st["rebuilds"]
    await b.shot(os.path.join(out, "drawing_new.png"))

    # ---------------------------------------------------------------- projected views by a real mouse move
    bb = st["res"]["v1"]["bbox"]
    cx, cy = (bb[0] + bb[2]) / 2, (bb[1] + bb[3]) / 2
    await click_sel(b, '.tbtn[data-tool="drawing_projected"]', 0.3)
    p = await scr(b, cx, cy)
    await b.click(*p)
    st = await b.js(STATE)
    check("projected tool: base view picked as parent", st["tool"] == "projected" and await b.js("app.drawing.toolState && app.drawing.toolState.parent") == "v1", st["tool"])
    # move to the right in steps (real pointer moves), the ghost follows
    tx, ty = bb[2] + 60, cy + 6
    q = await scr(b, tx, ty)
    for k in range(1, 13):
        await b.mouse("mouseMoved", p[0] + (q[0] - p[0]) * k / 12, p[1] + (q[1] - p[1]) * k / 12)
        await asyncio.sleep(0.03)
    side = await b.js("document.querySelector('#dw-ghost').dataset.side")
    check("ghost shows the side under the mouse (right)", side == "right", side)
    await b.shot(os.path.join(out, "drawing_ghost.png"))
    await b.click(*q)
    await asyncio.sleep(0.3)
    # then below the base view (first angle: the view from above)
    q2 = await scr(b, cx - 4, bb[1] - 58)
    for k in range(1, 13):
        await b.mouse("mouseMoved", q[0] + (q2[0] - q[0]) * k / 12, q[1] + (q2[1] - q[1]) * k / 12)
        await asyncio.sleep(0.03)
    await b.click(*q2)
    await asyncio.sleep(0.3)
    await b.key("Escape")
    await wait_idle(b)
    await asyncio.sleep(0.5)
    st = await b.js(STATE)
    vs = {v["id"]: v for v in st["views"]}
    check("two projected views: right and bottom of v1", vs.get("v2", {}).get("side") == "right" and vs.get("v3", {}).get("side") == "bottom"
          and vs["v2"]["parent"] == "v1", st["views"])
    r1, r2, r3 = st["res"].get("v1"), st["res"].get("v2"), st["res"].get("v3")
    check("projected views computed", r2 and r3 and r2["n"] > 0 and r3["n"] > 0, st["res"])
    if r2 and r3:
        check("right view aligned with the base view (y within 0.01 mm)", abs(r2["bbox"][1] - r1["bbox"][1]) < 0.01 and abs(r2["bbox"][3] - r1["bbox"][3]) < 0.01, [r1["bbox"], r2["bbox"]])
        check("bottom view aligned with the base view (x within 0.01 mm)", abs(r3["bbox"][0] - r1["bbox"][0]) < 0.01, [r1["bbox"], r3["bbox"]])
        check("right view (first angle, seen from the left) is the L profile: 40 deep x 40 high at scale", abs((r2["bbox"][3] - r2["bbox"][1]) - (r1["bbox"][3] - r1["bbox"][1])) < 0.01)
    check("tool ended with Esc", st["tool"] is None)
    check("placing views never rebuilt the model", st["rebuilds"] == rb0, [rb0, st["rebuilds"]])

    # ---------------------------------------------------------------- drag the base view (children follow)
    u0 = st["undo"]
    p = await scr(b, cx, cy + 5)
    q = await scr(b, cx + 12, cy + 5 - 8)
    await b.drag(p[0], p[1], q[0], q[1], n=14)
    await wait_idle(b)
    await asyncio.sleep(0.4)
    st = await b.js(STATE)
    nb = st["res"]["v1"]["bbox"]
    check("drag: base view moved by ~(12, -8) mm", abs((nb[0] - bb[0]) - 12) < 1.0 and abs((nb[1] - bb[1]) + 8) < 1.0, [bb, nb])
    check("drag: right view follows in y, bottom view in x", abs(st["res"]["v2"]["bbox"][1] - nb[1]) < 0.01 and abs(st["res"]["v3"]["bbox"][0] - nb[0]) < 0.01)
    check("drag: one undo step, no rebuild, features untouched", st["undo"] == u0 + 1 and st["rebuilds"] == rb0 and st["feats"] == 7, [st["undo"], u0, st["rebuilds"], rb0])
    # drag the right view up: it only moves sideways (stays aligned)
    b2 = st["res"]["v2"]["bbox"]
    p = await scr(b, (b2[0] + b2[2]) / 2, (b2[1] + b2[3]) / 2)
    q = await scr(b, (b2[0] + b2[2]) / 2 + 10, (b2[1] + b2[3]) / 2 + 20)
    await b.drag(p[0], p[1], q[0], q[1], n=10)
    await wait_idle(b)
    await asyncio.sleep(0.4)
    st = await b.js(STATE)
    c2 = st["res"]["v2"]["bbox"]
    check("drag of a projected view: moves along x only, stays aligned", abs((c2[0] - b2[0]) - 10) < 1.0 and abs(c2[1] - st["res"]["v1"]["bbox"][1]) < 0.01, [b2, c2])
    await b.shot(os.path.join(out, "drawing_views.png"))

    # ---------------------------------------------------------------- undo of a drawing edit: no rebuild
    await b.js("app.undo(); 1")
    await wait_idle(b)
    await asyncio.sleep(0.3)
    st = await b.js(STATE)
    check("undo: right view back, no rebuild", abs(st["res"]["v2"]["bbox"][0] - b2[0]) < 0.01 and st["rebuilds"] == rb0, [st["res"]["v2"]["bbox"], b2])

    # ---------------------------------------------------------------- title block field
    await b.js("window.prompt = () => 'BRK-001'; 1")
    ok = await b.js("""(() => { const e = document.querySelector('#dw-svg .dw-fieldhit[data-field="partNo"]'); return !!e; })()""")
    check("title block: part no. field is clickable", ok)
    if ok:
        await click_sel(b, '#dw-svg .dw-fieldhit[data-field="partNo"]', 1.0)
        st = await b.js(STATE)
        check("title block: part no. edited", st["title"]["partNo"] == "BRK-001" and await b.js("app.project.drawings[0].sheets[0].title.partNo") == "BRK-001", st["title"])

    # ---------------------------------------------------------------- exports
    for fmt in ("pdf", "dxf"):
        await b.js("app.drawing.lastExport = null; 1")
        await click_sel(b, f'.tbtn[data-tool="drawing_{fmt}"]', 0.2)
        le = None
        for _ in range(60):
            le = await b.js("app.drawing.lastExport")
            if le:
                break
            await asyncio.sleep(0.25)
        check(f"export {fmt.upper()} from the toolbar", le and le["fmt"] == fmt and le["size"] > 2000 and le["name"].endswith("." + fmt), le)
    r = await b.js("""fetch('/api/drawing/export', {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify({project: app.project, format: 'pdf'})})
      .then(async (r) => { const t = new TextDecoder('latin1').decode(await r.arrayBuffer()); const m = t.match(/MediaBox\\s*\\[\\s*0\\s+0\\s+([\\d.]+)\\s+([\\d.]+)/); return [r.status, m && +m[1], m && +m[2]]; })""")
    check("PDF page = A3 (1190.55 x 841.89 pt)", r[0] == 200 and abs(r[1] - 1190.551) < 0.02 and abs(r[2] - 841.89) < 0.02, r)

    # ---------------------------------------------------------------- parameter change -> views follow
    w0 = st["res"]["v1"]["bbox"]
    await b.js("app.pushUndo(); app.project.parameters.w.expr = '80'; app.rebuild(); 1")
    await asyncio.sleep(1.0)
    await wait_idle(b)
    await asyncio.sleep(0.6)
    await wait_idle(b)
    st = await b.js(STATE)
    w1 = st["res"]["v1"]["bbox"]
    sc = await b.js("app.drawing.res.v1.scale")
    check("width 60 -> 80: base view grows by 20 x scale", abs((w1[2] - w1[0]) - (w0[2] - w0[0]) - 20 * sc) < 0.05, [w0, w1, sc])
    check("width change: bottom view follows", abs((st["res"]["v3"]["bbox"][2] - st["res"]["v3"]["bbox"][0]) - (w1[2] - w1[0])) < 0.05)
    await b.shot(os.path.join(out, "drawing_param.png"))

    # ---------------------------------------------------------------- delete a view
    await b.js("app.drawing.sel = 'v3'; 1")
    await b.call("Input.dispatchKeyEvent", type="keyDown", key="Delete", code="Delete", windowsVirtualKeyCode=46)
    await b.call("Input.dispatchKeyEvent", type="keyUp", key="Delete", code="Delete", windowsVirtualKeyCode=46)
    await asyncio.sleep(0.5)
    st = await b.js(STATE)
    check("Delete removes the selected view", [v["id"] for v in st["views"]] == ["v1", "v2"], st["views"])

    # ---------------------------------------------------------------- leave the tab
    await click_sel(b, '.tab[data-tab="solid"]', 1.0)
    st = await b.js(STATE)
    cam1 = await b.js("app.viewer.camera.position.toArray().map((x) => +x.toFixed(6))")
    check("back to SOLID: sheet gone, 3D view unchanged", st["tab"] == "solid" and not st["host"] and not st["active"] and cam0 == cam1, [cam0, cam1])
    check("drawing kept in the project", st["drawings"] == 1 and len(st["views"]) == 2)
    await b.shot(os.path.join(out, "drawing_back3d.png"))
    # browser row reopens it
    await click_sel(b, '[data-drawing="d1"]', 1.0)
    await wait_idle(b)
    st = await b.js(STATE)
    check("browser row opens the drawing again", st["tab"] == "drawing" and st["host"] and st["res"].get("v1", {}).get("n", 0) > 0, st["tab"])
    await b.js("app.drawing.fit(); 1")
    await asyncio.sleep(0.3)
    await b.shot(os.path.join(out, "drawing_final.png"))
    await click_sel(b, '.tab[data-tab="solid"]', 0.5)
    errs = await b.js("JSON.stringify(window.__errs || [])")
    check("no JS exceptions", errs == "[]", errs)


async def main(out):
    tmp = tempfile.mkdtemp()
    out = out or tmp
    os.makedirs(out, exist_ok=True)
    with open(os.path.join(HERE, "drawing_bracket.cadproj.json"), encoding="utf-8") as fh:
        p = json.load(fh)
    p["name"] = "drawing ui test"
    proj = os.path.join(tmp, "drawing_ui.cadproj.json")
    with open(proj, "w", encoding="utf-8") as fh:
        json.dump(p, fh)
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
            await asyncio.sleep(5)
            await run(b, out)
    finally:
        subprocess.run(["taskkill", "/F", "/T", "/PID", str(proc.pid)], capture_output=True)
    print("PASSED" if not FAILS else f"FAILED: {len(FAILS)} check(s)")
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main(sys.argv[1] if len(sys.argv) > 1 else None)))
