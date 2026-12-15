"""Browser test for Quick Drawing, sheets and flat DXF export (Stage 6D: web/js/drawing/sheets.js, flatdxf.js).
    FORGE_URL=http://127.0.0.1:9214/ FORGE_CDP=9314 .venv/Scripts/python tests/drawing_quick_browser.py [out_dir]
Needs a running CompuCAD server (FORGE_URL; refuses the user's port 8765) and Edge. Opens a scratch copy of
tests/drawing_bracket.cadproj.json (no drawing) in a temp dir and, with real clicks:
  Quick Drawing button -> a dimensioned A4 drawing; "+" adds a second sheet; right-click a view -> Move to Sheet 2; tabs switch
  sheets; sheet size change keeps the views; PDF export of the sheet / of all sheets (2 pages); Print opens the PDF;
  right-click a flat face in the 3D view -> Export Face as DXF (outline + hole circle); sketch row menu -> Export Sketch as DXF.
Screenshots go to out_dir (default: the temp dir). Exit code 0 when every check passes.
"""
import asyncio
import io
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
ROOT = os.path.dirname(HERE)
FAILS = []
try:
    sys.stdout.reconfigure(errors="replace")
except Exception:  # noqa: BLE001
    pass
if ":8765" in URL:
    sys.exit("refusing to run against the user's server on port 8765: set FORGE_URL to your test server")


def check(name, cond, got=None):
    print(("ok    " if cond else "FAIL  ") + name + ("" if got is None else f"   [{json.dumps(got, ensure_ascii=True)[:400]}]"))
    if not cond:
        FAILS.append(name)


async def wait_idle(b, t=40):
    for _ in range(int(t / 0.25)):
        if await b.js("app.drawing.active ? (app.drawing.busy.size === 0 && !app._rbBusy && !app.drawing._pvBusy && !!app.drawing.frame) : !app._rbBusy"):
            await asyncio.sleep(0.6)
            return True
        await asyncio.sleep(0.25)
    return False


async def tool_px(b, name):
    return await b.js(f"""(() => {{ const e = document.querySelector('.tbtn[data-tool="{name}"]'); if (!e) return null; const r = e.getBoundingClientRect(); return [r.left + r.width / 2, r.top + r.height / 2]; }})()""")


async def right_click(b, x, y):
    await b.mouse("mouseMoved", x, y)
    await asyncio.sleep(0.1)
    await b.mouse("mousePressed", x, y, button="right", buttons=2)
    await b.mouse("mouseReleased", x, y, button="right", buttons=0)
    await asyncio.sleep(0.4)


async def menu_items(b):
    return await b.js("[...document.querySelectorAll('#ctx-menu button')].filter((x) => x.offsetParent).map((x) => x.textContent)")


async def menu(b, prefix):
    return await b.js(f"""(() => {{ const e = [...document.querySelectorAll('#ctx-menu button')].find((x) => x.offsetParent && x.textContent.startsWith({json.dumps(prefix)}));
      if (!e) return false; e.click(); return true; }})()""")


STATE = """(() => { const D = app.drawing; const d = D.drawing(); const a = D.ann || { annotations: {}, auto: [] };
  return { tab: app.tab, active: D.active, did: D.cur && D.cur.did, sid: D.cur && D.cur.sid, ndraw: D.drawings().length,
    sheets: d ? d.sheets.map((s) => ({ id: s.id, name: s.name || null, size: s.size, orientation: s.orientation, views: s.views.length, anns: (s.annotations || []).length })) : [],
    tabs: [...document.querySelectorAll('#dw-tabs .dw-tab[data-sid]')].map((x) => ({ sid: x.dataset.sid, text: x.textContent, on: x.classList.contains('on') })),
    res: Object.fromEntries(Object.entries(a.annotations).map(([k, v]) => [k, { kind: v.kind, status: v.status, value: v.value == null ? null : Math.round(v.value * 1000) / 1000, text: v.text }])),
    auto: (a.auto || []).length, vres: Object.fromEntries(Object.entries(D.res).map(([k, v]) => [k, v.bbox || null])),
    dimsSvg: document.querySelectorAll('#dw-svg g.dann').length, undo: app.undoStack.length, rebuilds: (app.timings || []).length }; })()"""


async def run(b, out, proj_dir):
    await b.js("window.open = (u) => { window.__opened = u; return {}; }; 1")
    # ---------------------------------------------------------------- Quick Drawing from the SOLID tab (MAKE group)
    st = await b.js(STATE)
    check("start: SOLID tab, no drawing", st["tab"] != "drawing" and st["ndraw"] == 0, st["tab"])
    p = await tool_px(b, "drawing_quick")
    if p is None:   # the MAKE group may be folded away: run the command like the palette does
        await b.js("app.runTool('drawing_quick'); 1")
    else:
        await b.click(*p)
    await asyncio.sleep(3)
    await wait_idle(b)
    st = await b.js(STATE)
    s1 = st["sheets"][0] if st["sheets"] else {}
    check("Quick Drawing: DRAWING tab opens with one drawing on an A4 sheet with 4 views", st["tab"] == "drawing" and st["ndraw"] == 1 and s1.get("size") == "A4" and s1.get("views") == 4, st["sheets"])
    kinds = sorted((v["kind"], v["status"]) for v in st["res"].values())
    dim_vals = sorted(v["value"] for v in st["res"].values() if v["kind"] == "dim")
    check("overall dimensions 40 / 40 / 60 and hole callouts, nothing orphaned", dim_vals == [40.0, 40.0, 60.0] and sum(1 for k, _s in kinds if k == "callout") == 2 and all(s == "ok" for _k, s in kinds), [dim_vals, kinds])
    check("centre marks are drawn (automatic)", st["auto"] >= 4, st["auto"])
    check("tabs: one sheet tab (on) and +", len(st["tabs"]) == 1 and st["tabs"][0]["on"] and st["tabs"][0]["text"] == "Sheet 1", st["tabs"])
    await b.shot(os.path.join(out, "quick_1_drawing.png"))
    n_undo, rb = st["undo"], st["rebuilds"]
    vb = st["vres"]
    boxes = list(vb.values())
    ov = [(i, j) for i in range(len(boxes)) for j in range(i + 1, len(boxes)) if boxes[i] and boxes[j] and boxes[i][0] < boxes[j][2] and boxes[j][0] < boxes[i][2] and boxes[i][1] < boxes[j][3] and boxes[j][1] < boxes[i][3]]
    check("no view boxes overlap on the sheet", not ov, ov)

    # ---------------------------------------------------------------- add a second sheet with the + tab
    pl = await b.js("(() => { const e = document.querySelector('#dw-tabs .dw-tab.add'); const r = e.getBoundingClientRect(); return [r.left + r.width / 2, r.top + r.height / 2]; })()")
    await b.click(*pl)
    await asyncio.sleep(1.2)
    await wait_idle(b)
    st = await b.js(STATE)
    check("+ adds Sheet 2 (empty, same size) and switches to it", len(st["sheets"]) == 2 and st["sid"] == "s2" and st["sheets"][1]["views"] == 0 and st["sheets"][1]["size"] == "A4"
          and [t["on"] for t in st["tabs"]] == [False, True], [st["sheets"], st["tabs"]])
    check("one undo step per edit (the quick drawing, the new sheet)", st["undo"] == n_undo + 1, [n_undo, st["undo"]])
    await b.shot(os.path.join(out, "quick_2_sheet2.png"))

    # ---------------------------------------------------------------- switch back with a real click on tab 1
    t1 = await b.js("(() => { const e = document.querySelector('#dw-tabs .dw-tab[data-sid=s1]'); const r = e.getBoundingClientRect(); return [r.left + r.width / 2, r.top + r.height / 2]; })()")
    await b.click(*t1)
    await asyncio.sleep(1)
    await wait_idle(b)
    st = await b.js(STATE)
    check("click on tab 1 shows sheet 1 again (4 views, dimensions)", st["sid"] == "s1" and len(st["vres"]) == 4 and st["dimsSvg"] >= 5, [st["sid"], len(st["vres"]), st["dimsSvg"]])

    # ---------------------------------------------------------------- right-click a view -> Move to Sheet 2 (the whole family goes)
    bb = st["vres"]["v1"]
    px = await b.js(f"""(() => {{ const s = document.querySelector('#dw-svg'); const H = app.drawing.sheetSize()[1]; const pt = s.createSVGPoint(); pt.x = {(bb[0] + bb[2]) / 2 - 12}; pt.y = H - {bb[1] + 8}; const q = pt.matrixTransform(s.getScreenCTM()); return [q.x, q.y]; }})()""")
    await right_click(b, *px)
    items = await menu_items(b)
    check("view menu offers Move / Copy to the other sheet", any(i.startswith("Move to Sheet 2") for i in items) and any(i.startswith("Copy to Sheet 2") for i in items) and "Move to a new sheet" in items, items)
    await menu(b, "Copy to Sheet 2")
    await asyncio.sleep(1)
    st = await b.js(STATE)
    check("Copy: sheet 2 now has the 4 views and the annotations, sheet 1 keeps them", st["sheets"][0]["views"] == 4 and st["sheets"][1]["views"] == 4 and st["sheets"][1]["anns"] == st["sheets"][0]["anns"] > 0, st["sheets"])
    await right_click(b, *px)
    await menu(b, "Move to Sheet 2")
    await asyncio.sleep(1)
    await wait_idle(b)
    st = await b.js(STATE)
    check("Move: sheet 1 is empty, sheet 2 has 8 views (the copy plus the moved family, ids renumbered)", st["sheets"][0]["views"] == 0 and st["sheets"][1]["views"] == 8, st["sheets"])
    t2 = await b.js("(() => { const e = document.querySelector('#dw-tabs .dw-tab[data-sid=s2]'); const r = e.getBoundingClientRect(); return [r.left + r.width / 2, r.top + r.height / 2]; })()")
    await b.click(*t2)
    await asyncio.sleep(1)
    await wait_idle(b)
    st = await b.js(STATE)
    check("tab 2: 8 views computed, annotations resolve", st["sid"] == "s2" and len(st["vres"]) == 8 and all(v["status"] == "ok" for v in st["res"].values()) and len(st["res"]) >= 10, [len(st["vres"]), len(st["res"])])
    # sheet 2 is the working sheet now: undo the second move so both sheets are in use for the exports
    await b.js("app.undo(); 1")
    await asyncio.sleep(1.2)
    await wait_idle(b)
    st = await b.js(STATE)
    check("Undo takes the move back (one step)", st["sheets"][0]["views"] == 4 and st["sheets"][1]["views"] == 4, st["sheets"])
    check("no model rebuild for any sheet edit", st["rebuilds"] == rb, [rb, st["rebuilds"]])

    # ---------------------------------------------------------------- sheet size change keeps the views
    await b.click(*t1)
    await asyncio.sleep(1)
    await wait_idle(b)
    before = await b.js("app.drawing.views().map((v) => [v.id, v.at])")
    await b.js("app.drawing.run('drawing_props'); 1")
    await asyncio.sleep(0.6)
    await b.js("(() => { const m = document.querySelector('#modal'); const sel = m.querySelector('[data-k=size]'); sel.value = 'A3'; sel.dispatchEvent(new Event('change')); return 1; })()")
    await b.js("[...document.querySelectorAll('#modal .btn')].find((x) => x.textContent === 'Save').click(); 1")
    await asyncio.sleep(1.5)
    await wait_idle(b)
    st = await b.js(STATE)
    after = await b.js("app.drawing.views().map((v) => [v.id, v.at])")
    check("A4 -> A3: sheet is A3, the views stay where they are", st["sheets"][0]["size"] == "A3" and before == after, [before, after])
    await b.js("app.drawing.run('drawing_props'); 1")
    await asyncio.sleep(0.6)
    await b.js("(() => { const m = document.querySelector('#modal'); const sel = m.querySelector('[data-k=size]'); sel.value = 'A4'; const o = m.querySelector('[data-k=orientation]'); o.value = 'portrait'; return 1; })()")
    await b.js("[...document.querySelectorAll('#modal .btn')].find((x) => x.textContent === 'Save').click(); 1")
    await asyncio.sleep(1.5)
    await wait_idle(b)
    st = await b.js(STATE)
    inside = await b.js("""(() => { const s = app.drawing.sheet(); const w = app.drawing.frame.w, h = app.drawing.frame.h; const f = app.drawing.frame.frame;
       return Object.values(app.drawing.res).every((r) => r.bbox[0] >= f[0] - 0.01 && r.bbox[1] >= f[1] - 0.01 && r.bbox[2] <= f[2] + 0.01 && r.bbox[3] <= f[3] + 0.01); })()""")
    check("A3 -> A4 portrait: views clamped into the frame", st["sheets"][0]["orientation"] == "portrait" and inside, st["sheets"][0])
    await b.shot(os.path.join(out, "quick_3_portrait.png"))
    await b.js("app.undo(); 1")
    await asyncio.sleep(1)
    await b.js("app.undo(); 1")
    await asyncio.sleep(1.2)
    await wait_idle(b)

    # ---------------------------------------------------------------- export: sheet PDF, all sheets PDF, print
    p = await tool_px(b, "drawing_pdf")
    await b.click(*p)
    await asyncio.sleep(3)
    ex = await b.js("app.drawing.lastExport")
    check("EXPORT > PDF exports the current sheet", ex and ex["fmt"] == "pdf" and ex["size"] > 5000 and "s1" in ex["name"], ex)
    res = await b.js("""(async () => { const r = await app.drawing.fetchExport('pdf', 'all'); const t = await r.blob.text();
       return { pages: (t.match(/\\/Type\\s*\\/Page\\b/g) || []).length, name: r.name, size: r.blob.size, saved: r.saved }; })()""")
    check("all sheets -> one PDF with 2 pages", res["pages"] == 2 and res["name"].endswith(".pdf"), res)
    p = await tool_px(b, "drawing_print")
    if p:
        await b.click(*p)
    else:
        await b.js("app.drawing.run('drawing_print'); 1")
    await asyncio.sleep(3)
    op = await b.js("window.__opened || null")
    check("Print opens the sheet's PDF in a new tab", isinstance(op, str) and op.startswith("blob:"), op)
    await b.shot(os.path.join(out, "quick_4_after_export.png"))

    # ---------------------------------------------------------------- Export Face as DXF from the 3D viewport
    await b.js("app.setTab('solid'); 1")
    await asyncio.sleep(1)
    await b.js("(() => { const V = app.viewer; const V3 = V.dir.constructor; V.setView(new V3(0, -1, 0), new V3(0, 0, 1)); V.fit(); return 1; })()")
    await asyncio.sleep(1.2)
    pt = await b.js("""(() => { const V = app.viewer, r = V.canvas.getBoundingClientRect(); const p = V.dir.clone().set(10, 0, 30); const s = V.toScreen(p); return [s.x + r.left, s.y + r.top]; })()""")
    await right_click(b, *pt)
    items = await menu_items(b)
    check("3D context menu on a flat face has Export Face as DXF", "Export Face as DXF" in items, items)
    await menu(b, "Export Face as DXF")
    await asyncio.sleep(2.5)
    fx = await b.js("app.lastFlatDxf || null")
    check("face DXF exported and saved under exports/dxf", fx and fx["name"].endswith(".dxf") and fx["size"] > 500 and fx["saved"].startswith("exports/dxf/"), fx)
    if fx:
        import ezdxf
        doc = ezdxf.readfile(os.path.join(ROOT, fx["saved"]))
        ents = list(doc.modelspace())
        kinds = sorted(e.dxftype() for e in ents)
        check("the DXF has the outline (4 lines) and the hole as a real CIRCLE r 4", kinds == ["CIRCLE", "LINE", "LINE", "LINE", "LINE"] and abs([e for e in ents if e.dxftype() == "CIRCLE"][0].dxf.radius - 4) < 1e-6, kinds)
        os.remove(os.path.join(ROOT, fx["saved"]))
    # sketch row menu
    await b.js("app.setTab('solid'); app.renderBrowser(); 1")
    row = await b.js("""(() => { const e = [...document.querySelectorAll('#browser .tnode')].find((x) => x.textContent.includes('Base holes') && x.querySelector('.ticon.sk')); if (!e) return null; const r = e.getBoundingClientRect(); return [r.left + 60, r.top + r.height / 2]; })()""")
    check("sketch row found in the browser", row is not None, row)
    if row:
        await right_click(b, *row)
        items = await menu_items(b)
        check("sketch row menu has Export Sketch as DXF", "Export Sketch as DXF" in items, items)
        await menu(b, "Export Sketch as DXF")
        await asyncio.sleep(2)
        fx = await b.js("app.lastFlatDxf || null")
        check("sketch DXF exported", fx and fx["what"] == "sketch" and fx["name"].endswith(".dxf"), fx)
        if fx:
            import ezdxf
            doc = ezdxf.readfile(os.path.join(ROOT, fx["saved"]))
            check("sketch DXF: 2 circles", sorted(e.dxftype() for e in doc.modelspace()) == ["CIRCLE", "CIRCLE"])
            os.remove(os.path.join(ROOT, fx["saved"]))
    errs = await b.js("window.__errs")
    check("no script errors", not errs, errs)


def make_project(tmp):
    with open(os.path.join(HERE, "drawing_bracket.cadproj.json"), encoding="utf-8") as fh:
        p = json.load(fh)
    p["name"] = "quick drawing ui test"
    path = os.path.join(tmp, "quick_ui.cadproj.json")
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(p, fh)
    return path


async def main(out):
    tmp = tempfile.mkdtemp()
    out = out or tmp
    os.makedirs(out, exist_ok=True)
    proj = make_project(tmp)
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
            await run(b, out, tmp)
    finally:
        subprocess.run(["taskkill", "/F", "/T", "/PID", str(proc.pid)], capture_output=True)
    print("PASSED" if not FAILS else f"FAILED: {len(FAILS)} check(s)")
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main(sys.argv[1] if len(sys.argv) > 1 else None)))
