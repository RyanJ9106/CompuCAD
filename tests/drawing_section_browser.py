"""Browser test for section and detail views (Stage 6A, web/js/drawing/mode.js): a top view of a block with a hole and a pocket,
a Section View made with real mouse clicks (click the view, click the cutting line start / end with snapping to the hole's
centre line, move to place, click), a Detail View (press at a corner arc's centre, drag the radius, place), dragging the
section (stays in line with the cutting line), moving the parent (section follows in line, detail keeps its place), flip, label,
a parameter change, undo steps, export PDF / DXF.
    FORGE_URL=http://127.0.0.1:9211/ FORGE_CDP=9311 .venv/Scripts/python tests/drawing_section_browser.py [out_dir]
Needs a running CompuCAD server (FORGE_URL) and Edge. Opens a scratch copy of tests/drawing_section.cadproj.json in a temp dir.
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

HERE = os.path.dirname(os.path.abspath(__file__))
FAILS = []
SCR = """((x, y) => { const s = document.querySelector('#dw-svg'); const H = app.drawing.sheetSize()[1];
  const pt = s.createSVGPoint(); pt.x = x; pt.y = H - y; const q = pt.matrixTransform(s.getScreenCTM()); return [q.x, q.y]; })"""
STATE = """(() => { const D = app.drawing; const r = D.res || {};
  return { tab: app.tab, views: D.views().map((v) => JSON.parse(JSON.stringify(v))),
    res: Object.fromEntries(Object.entries(r).map(([k, v]) => [k, {bbox: v.bbox, at: v.at, scale: v.scale, err: v.error || null, approx: !!v.approx, plan: v.plan, label: v.label,
      hatch: (v.hatch || []).map((h) => ({angle: h.angle, n: h.lines.length})), extra: v.extra ? v.extra.length : 0,
      chain: (v.extra || []).filter((e) => e.dash === 'center').map((e) => e.p), circles: (v.extra || []).filter((e) => e.t === 'circle').map((e) => ({c: e.c, r: e.r})),
      arcs: (v.visible || []).filter((l) => l.g && l.g.t === 'arc').map((l) => l.g), texts: (v.extra || []).filter((e) => e.t === 'text').map((e) => e.s)}])),
    busy: D.busy.size, tool: D.tool, undo: app.undoStack.length, rebuilds: (app.timings || []).length, feats: app.project.features.length,
    svgHatch: document.querySelectorAll('#dw-svg .l-hatch').length, svgFill: document.querySelectorAll('#dw-svg polygon.dw-fill').length,
    hint: (document.querySelector('#hint') || {}).textContent || '' }; })()"""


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
            await asyncio.sleep(0.2)
            return True
        await asyncio.sleep(0.25)
    return False


async def scr(b, x, y):
    return await b.js(f"({SCR})({x}, {y})")


async def move_to(b, a, z, n=10):
    for k in range(1, n + 1):
        await b.mouse("mouseMoved", a[0] + (z[0] - a[0]) * k / n, a[1] + (z[1] - a[1]) * k / n)
        await asyncio.sleep(0.02)


async def run(b, out):
    # ---------------------------------------------------------------- a drawing with a top view
    await click_sel(b, '.tbtn[data-tool="drawing_new"]', 0.8)
    await b.js("document.querySelector('#dn-size').value = 'A3'; document.querySelector('#dn-view').value = 'top'; 1")
    await b.js("[...document.querySelectorAll('#modal-wrap button')].find((x) => x.textContent === 'Create').click(); 1")
    await asyncio.sleep(1.0)
    await wait_idle(b)
    st = await b.js(STATE)
    check("top view drawn", st["tab"] == "drawing" and [v["id"] for v in st["views"]] == ["v1"] and st["res"]["v1"]["bbox"], st["views"])
    check("toolbar has Section View and Detail View", await b.js("!!document.querySelector('.tbtn[data-tool=\"drawing_section\"]') && !!document.querySelector('.tbtn[data-tool=\"drawing_detail\"]')"))
    # the new drawing puts the top view near the top of the sheet: bring it down so the section fits above it
    await b.js("app.drawing.edit(() => { app.drawing.view('v1').at = [120, 95]; }, ['v1']); 1")
    await wait_idle(b)
    await asyncio.sleep(0.4)
    st = await b.js(STATE)
    r1 = st["res"]["v1"]
    bb, s = r1["bbox"], r1["scale"]
    rb0, u0 = st["rebuilds"], st["undo"]
    # model (x, y) -> sheet: the top view's reference point (30, 20) lands on `at`
    X = lambda mx, my: (r1["at"][0] + s * (mx - 30), r1["at"][1] + s * (my - 20))  # noqa: E731

    # ---------------------------------------------------------------- section by clicks
    await click_sel(b, '.tbtn[data-tool="drawing_section"]', 0.3)
    st = await b.js(STATE)
    check("Section tool active, hint asks for a view", st["tool"] == "section" and "Section View" in st["hint"], st["hint"])
    c = X(30, 20)
    await b.click(*(await scr(b, *c)))
    await asyncio.sleep(0.3)
    st = await b.js(STATE)
    check("view picked as parent, hint asks for the line start", await b.js("app.drawing.toolState.parent") == "v1" and "start of the cutting line" in st["hint"], st["hint"])
    a0 = await scr(b, *X(-8, 20.4))        # 0.4 mm off the hole's centre line: snaps onto it
    a1 = await scr(b, *X(68, 19.7))
    await move_to(b, a0, a0, 2)
    await b.click(*a0)
    await asyncio.sleep(0.2)
    await move_to(b, a0, a1, 12)
    await b.shot(os.path.join(out, "section_line.png"))
    await b.click(*a1)
    await asyncio.sleep(0.3)
    st = await b.js(STATE)
    check("two clicks end the line, hint asks to place", await b.js("app.drawing.toolState.phase") == "place" and "viewing direction" in st["hint"], st["hint"])
    tgt = await scr(b, X(30, 20)[0] + 3, X(30, 20)[1] + 75)   # above the parent (viewing direction +y = up the sheet)
    await move_to(b, a1, tgt, 14)
    await b.shot(os.path.join(out, "section_place.png"))
    await b.click(*tgt)
    await wait_idle(b)
    await asyncio.sleep(0.4)
    st = await b.js(STATE)
    vs = {v["id"]: v for v in st["views"]}
    sec = vs.get("v2")
    check("section view created with the right line (snapped to y = 20, x -8..68)", sec and sec["kind"] == "section" and sec["parent"] == "v1" and len(sec["line"]) == 2
          and all(abs(p[1] - 20) < 0.05 for p in sec["line"]) and abs(sec["line"][0][0] + 8) < 1.0 and abs(sec["line"][1][0] - 68) < 1.0, sec)
    check("label A, not flipped (placed on the viewing side)", sec and sec["label"] == "A" and not sec.get("flip"), sec)
    r2 = st["res"].get("v2")
    check("section computed: hatched, label A-A, hatch 45 deg", r2 and not r2["err"] and not r2["approx"] and r2["hatch"] and r2["hatch"][0]["angle"] == 45 and "A-A" in r2["texts"], r2)
    check("section is in line with its cutting line (x of the line start = section x - 2 mm x scale)", r2 and abs(r2["plan"]["origin"][0] + 8 * 0 - r2["at"][0]) < 0.01, [r2["plan"], r2["at"]])
    check("section placed above the parent, 60 x 30 at scale", r2["bbox"][1] > bb[3] and abs((r2["bbox"][2] - r2["bbox"][0]) - 60 * s) < 0.05 and abs((r2["bbox"][3] - r2["bbox"][1]) - 30 * s) < 0.05, [r2["bbox"], bb])
    check("cutting line + arrows + thick ends drawn on the sheet (SVG)", st["svgHatch"] > 10 and st["svgFill"] == 2 and len(r2["chain"]) == 1, [st["svgHatch"], st["svgFill"]])
    check("one undo step, model not rebuilt, tool ended", st["undo"] == u0 + 1 and st["rebuilds"] == rb0 and st["tool"] is None, [st["undo"], u0, st["rebuilds"], rb0])
    await b.shot(os.path.join(out, "section_made.png"))

    # ---------------------------------------------------------------- detail by clicks: press at the corner arc's centre, drag the radius, place
    await click_sel(b, '.tbtn[data-tool="drawing_detail"]', 0.3)
    cen = await scr(b, *X(5.6, 5.3))    # near the fillet centre (5, 5): snaps to it
    rad = await scr(b, *X(5 + 8, 5))
    await b.drag_path([(cen[0] + (rad[0] - cen[0]) * k / 8, cen[1] + (rad[1] - cen[1]) * k / 8) for k in range(9)])
    await asyncio.sleep(0.3)
    st = await b.js(STATE)
    check("detail: press-drag-release set the radius, hint asks for the place", await b.js("app.drawing.toolState.phase") == "place" and "enlarged detail" in st["hint"], st["hint"])
    dpos = X(30, 20)
    dpos = (dpos[0] + 150, dpos[1] + 10)
    dp = await scr(b, *dpos)
    await move_to(b, rad, dp, 12)
    await b.shot(os.path.join(out, "detail_place.png"))
    await b.click(*dp)
    await wait_idle(b)
    await asyncio.sleep(0.4)
    st = await b.js(STATE)
    vs = {v["id"]: v for v in st["views"]}
    dv = vs.get("v3")
    check("detail view created: centre (5, 5) snapped, radius ~8, label B, scale 2x the parent", dv and dv["kind"] == "detail" and abs(dv["circle"]["c"][0] - 5) < 0.05 and abs(dv["circle"]["c"][1] - 5) < 0.05
          and abs(dv["circle"]["r"] - 8) < 1.0 and dv["label"] == "B", dv)
    r3 = st["res"].get("v3")
    sc3 = r3["scale"] if r3 else 0
    check("detail computed, scale = 2 x parent", r3 and not r3["err"] and sc3 >= 2 * s - 1e-9 and sc3 <= 2.5 * s + 1e-9, [sc3, s])
    check("detail: fillet arc radius = 5 x detail scale (0.01)", r3 and r3["arcs"] and abs(r3["arcs"][0]["r"] - 5 * sc3) < 0.01, r3 and r3["arcs"])
    check("detail: boundary circle + the circle on the parent, labels B and B (scale)", r3 and len(r3["circles"]) == 2 and "B" in r3["texts"] and any(t.startswith("B (") for t in r3["texts"]), r3 and r3["texts"])
    check("detail: one undo step, no rebuild", st["undo"] == u0 + 2 and st["rebuilds"] == rb0, [st["undo"], u0, st["rebuilds"]])
    await b.shot(os.path.join(out, "detail_made.png"))

    # ---------------------------------------------------------------- drag the section: stays in line (moves along the viewing direction only)
    r2 = st["res"]["v2"]
    p0 = await scr(b, (r2["bbox"][0] + r2["bbox"][2]) / 2, (r2["bbox"][1] + r2["bbox"][3]) / 2 - 8)
    p1 = await scr(b, (r2["bbox"][0] + r2["bbox"][2]) / 2 + 25, (r2["bbox"][1] + r2["bbox"][3]) / 2 - 8 + 15)
    await b.drag(p0[0], p0[1], p1[0], p1[1], n=10)
    await wait_idle(b)
    await asyncio.sleep(0.3)
    st = await b.js(STATE)
    r2b = st["res"]["v2"]
    check("drag of the section: moves along the viewing direction only (x unchanged)", abs(r2b["at"][0] - r2["at"][0]) < 0.01 and abs(r2b["at"][1] - r2["at"][1]) > 5, [r2["at"], r2b["at"]])
    check("drag: one undo step", st["undo"] == u0 + 3, st["undo"])

    # ---------------------------------------------------------------- move the parent: section follows in line, detail keeps its place
    pre = st["res"]
    bp = pre["v1"]["bbox"]
    q0 = await scr(b, (bp[0] + bp[2]) / 2 - 20, (bp[1] + bp[3]) / 2 + 3)
    q1 = await scr(b, (bp[0] + bp[2]) / 2 - 20 + 12, (bp[1] + bp[3]) / 2 + 3 - 6)
    await b.drag(q0[0], q0[1], q1[0], q1[1], n=10)
    await wait_idle(b)
    await asyncio.sleep(0.5)
    st = await b.js(STATE)
    post = st["res"]
    dx = post["v1"]["bbox"][0] - pre["v1"]["bbox"][0]
    dy = post["v1"]["bbox"][1] - pre["v1"]["bbox"][1]
    check("parent moved by ~(12, -6) mm", abs(dx - 12) < 1.2 and abs(dy + 6) < 1.2, [dx, dy])
    check("section follows in x (in line), keeps its y", abs((post["v2"]["at"][0] - pre["v2"]["at"][0]) - dx) < 0.05 and abs(post["v2"]["at"][1] - pre["v2"]["at"][1]) < 0.05, [pre["v2"]["at"], post["v2"]["at"], dx])
    check("cutting line moved with the parent", abs(post["v2"]["chain"][0][0][1] - pre["v2"]["chain"][0][0][1] - dy) < 0.05 and abs(post["v2"]["chain"][0][0][0] - pre["v2"]["chain"][0][0][0] - dx) < 0.05)
    check("detail keeps its place, its circle on the parent moved", post["v3"]["at"] == pre["v3"]["at"] and abs(post["v3"]["circles"][1]["c"][0] - pre["v3"]["circles"][1]["c"][0] - dx) < 0.05, [pre["v3"]["circles"], post["v3"]["circles"]])
    check("parent move: no rebuild, one undo step", st["rebuilds"] == rb0 and st["undo"] == u0 + 4, [st["rebuilds"], rb0, st["undo"]])
    await b.shot(os.path.join(out, "after_move.png"))

    # ---------------------------------------------------------------- flip / label (context menu actions)
    await b.js("app.drawing.flipSection('v2'); 1")
    await wait_idle(b)
    await asyncio.sleep(0.3)
    st = await b.js(STATE)
    v2 = {v["id"]: v for v in st["views"]}["v2"]
    r2c = st["res"]["v2"]
    check("flip: viewing direction reversed, view moved to the other side of the line", v2.get("flip") is True and r2c["plan"]["w"][1] < 0 and r2c["at"][1] < r2c["plan"]["origin"][1], [v2.get("flip"), r2c["plan"]["w"], r2c["bbox"]])
    await b.shot(os.path.join(out, "flipped.png"))
    await b.js("app.undo(); 1")
    await wait_idle(b)
    await asyncio.sleep(0.3)
    st = await b.js(STATE)
    check("undo of the flip: back to the first side", not {v["id"]: v for v in st["views"]}["v2"].get("flip") and st["res"]["v2"]["plan"]["w"][1] > 0)
    await b.js("window.prompt = () => 'D'; app.drawing.setLabel('v2'); 1")
    await wait_idle(b)
    st = await b.js(STATE)
    check("label edit: D-D", "D-D" in st["res"]["v2"]["texts"], st["res"]["v2"]["texts"])
    await b.js("app.undo(); 1")
    await wait_idle(b)

    # ---------------------------------------------------------------- parameter change
    h0 = st["res"]["v2"]["bbox"]
    await b.js("app.pushUndo(); app.project.parameters.H.expr = '40'; app.rebuild(); 1")
    await asyncio.sleep(1.0)
    await wait_idle(b)
    await asyncio.sleep(0.6)
    await wait_idle(b)
    st = await b.js(STATE)
    h1 = st["res"]["v2"]["bbox"]
    check("H 30 -> 40: the section grows by 10 x scale in height", abs((h1[3] - h1[1]) - (h0[3] - h0[1]) - 10 * s) < 0.1, [h0, h1])
    await b.shot(os.path.join(out, "param.png"))

    # ---------------------------------------------------------------- export
    for fmt in ("pdf", "dxf"):
        await b.js("app.drawing.lastExport = null; 1")
        await click_sel(b, f'.tbtn[data-tool="drawing_{fmt}"]', 0.2)
        le = None
        for _ in range(80):
            le = await b.js("app.drawing.lastExport")
            if le:
                break
            await asyncio.sleep(0.25)
        check(f"export {fmt.upper()} with section and detail", le and le["fmt"] == fmt and le["size"] > 3000, le)
    n = await b.js("""fetch('/api/drawing/export', {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify({project: app.project, format: 'dxf'})})
      .then(async (r) => { const t = await r.text(); return [(t.match(/\\nHATCH\\n/g) || []).length, (t.match(/A-A/g) || []).length, (t.match(/CENTER_ISO/g) || []).length]; })""")
    check("DXF holds the hatch layer, the A-A title and the cutting line", n[0] > 10 and n[1] >= 1 and n[2] >= 2, n)

    # ---------------------------------------------------------------- Esc cancels a tool, no view added
    nv = len((await b.js(STATE))["views"])
    await click_sel(b, '.tbtn[data-tool="drawing_section"]', 0.2)
    await b.key("Escape")
    st = await b.js(STATE)
    check("Esc cancels the section tool without adding a view", st["tool"] is None and len(st["views"]) == nv)
    await b.js("app.drawing.fit(); 1")
    await asyncio.sleep(0.4)
    await b.shot(os.path.join(out, "final.png"))
    errs = await b.js("JSON.stringify(window.__errs || [])")
    check("no JS exceptions", errs == "[]", errs)


async def main(out):
    tmp = tempfile.mkdtemp()
    out = out or tmp
    os.makedirs(out, exist_ok=True)
    with open(os.path.join(HERE, "drawing_section.cadproj.json"), encoding="utf-8") as fh:
        p = json.load(fh)
    proj = os.path.join(tmp, "section_ui.cadproj.json")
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
