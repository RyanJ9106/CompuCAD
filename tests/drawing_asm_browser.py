"""Browser test for assembly drawings (Stage 6C, web/js/drawing/asm.js): parts list from the toolbar, manual balloons with
real mouse picks (component, then place), auto-balloon, dragging a balloon, hiding a component in a view (orphaned balloon),
the drawing of one component from the component's row menu, PDF export.
    FORGE_URL=http://127.0.0.1:9213/ FORGE_CDP=9313 .venv/Scripts/python tests/drawing_asm_browser.py [out_dir]
Needs a running CompuCAD server (FORGE_URL) and Edge. Opens a scratch copy of tests/regress/library_hinge_box.cadproj.json
(front + right + iso views) in a temp dir. Exit code 0 when every check passes.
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
try:
    sys.stdout.reconfigure(errors="replace")
except Exception:  # noqa: BLE001
    pass
SCR = """((x, y) => { const s = document.querySelector('#dw-svg'); const H = app.drawing.sheetSize()[1];
  const pt = s.createSVGPoint(); pt.x = x; pt.y = H - y; const q = pt.matrixTransform(s.getScreenCTM()); return [q.x, q.y]; })"""
# a projected line of a view by its names: {p, g}
LINE = """((vid, names, round) => { const r = app.drawing.res[vid]; if (!r) return null;
  for (const k of ['visible', 'hidden']) for (const ln of r[k] || []) {
    const nm = [...(ln.ft || []), ...(ln.tag ? [ln.tag] : [])];
    const isR = !!(ln.g && (ln.g.t === 'circle' || ln.g.t === 'arc'));
    if (isR === !!round && names.every((n) => nm.some((x) => x === n || x.startsWith(n)))) return { p: ln.p, g: ln.g };
  } return null; })"""
ANN = """(() => { const D = app.drawing; const a = D.ann || { annotations: {}, auto: [] };
  return { list: D.annotations().map((x) => ({ id: x.id, kind: x.kind, type: x.type || null, view: x.view, off: x.off || null, at: x.at || null, tol: x.tol || null })),
    res: Object.fromEntries(Object.entries(a.annotations).map(([k, v]) => [k, { status: v.status, value: v.value, text: v.text, msg: v.msg || null, lines: v.lines || null }])),
    auto: (a.auto || []).length, tool: D.tool, rebuilds: (app.timings || []).length, undo: app.undoStack.length,
    orphSvg: document.querySelectorAll('#dw-svg g.dann.orph').length }; })()"""


def check(name, cond, got=None):
    print(("ok    " if cond else "FAIL  ") + name + ("" if got is None else f"   [{json.dumps(got, ensure_ascii=True)[:400]}]"))
    if not cond:
        FAILS.append(name)


async def wait_idle(b, t=30):
    for _ in range(int(t / 0.25)):
        if await b.js("app.drawing.busy.size === 0 && !app._rbBusy && !app.drawing._pvBusy"):
            await asyncio.sleep(0.5)
            return True
        await asyncio.sleep(0.25)
    return False


async def scr(b, x, y):
    return await b.js(f"({SCR})({x}, {y})")


async def line(b, vid, names, rnd=False):
    return await b.js(f"({LINE})({json.dumps(vid)}, {json.dumps(names)}, {json.dumps(rnd)})")


async def along(b, vid, names, t=0.4):
    ln = await line(b, vid, names)
    a, e = ln["p"][0], ln["p"][-1]
    return await scr(b, a[0] + (e[0] - a[0]) * t, a[1] + (e[1] - a[1]) * t)


async def move_to(b, p, q, n=10):
    for k in range(1, n + 1):
        await b.mouse("mouseMoved", p[0] + (q[0] - p[0]) * k / n, p[1] + (q[1] - p[1]) * k / n)
        await asyncio.sleep(0.04)
    await asyncio.sleep(0.4)


async def tool(b, name):
    p = await b.js(f"""(() => {{ const e = document.querySelector('.tbtn[data-tool="{name}"]'); if (!e) return null; const r = e.getBoundingClientRect(); return [r.left + r.width / 2, r.top + r.height / 2]; }})()""")
    if p is None:   # in a ▾ menu: run the command directly
        await b.js(f"app.runTool ? app.runTool('{name}') : app.drawing.run('{name}'); 1")
    else:
        await b.click(*p)
    await asyncio.sleep(0.3)


async def new_ids(b, before):
    st = await b.js(ANN)
    return [a for a in st["list"] if a["id"] not in before], st


async def right_click(b, x, y):
    await b.mouse("mouseMoved", x, y)
    await asyncio.sleep(0.1)
    await b.mouse("mousePressed", x, y, button="right", buttons=2)
    await b.mouse("mouseReleased", x, y, button="right", buttons=0)
    await asyncio.sleep(0.4)


async def menu(b, prefix):
    return await b.js(f"""(() => {{ const e = [...document.querySelectorAll('#ctx-menu button')].find((x) => x.offsetParent && x.textContent.startsWith({json.dumps(prefix)}));
      if (!e) return false; e.click(); return true; }})()""")


async def label_px(b, aid):
    """Client px of the middle of an annotation's text."""
    return await b.js(f"""(() => {{ const g = document.querySelector('#dw-svg g.dann[data-aid="{aid}"] text'); if (!g) return null;
      const r = g.getBoundingClientRect(); return [r.left + r.width / 2, r.top + r.height / 2]; }})()""")


ST = """(() => { const D = app.drawing; const a = D.ann || { annotations: {}, auto: [], asm: null };
  return { list: D.annotations().map((x) => ({ id: x.id, kind: x.kind, target: x.target || null, off: x.off || null, at: x.at || null, view: x.view })),
    res: Object.fromEntries(Object.entries(a.annotations).map(([k, v]) => [k, { status: v.status, text: v.text, msg: v.msg || null, bbox: v.bbox, kind: v.kind }])),
    asm: a.asm ? { rows: a.asm.rows.map((r) => [r.item, r.name, r.qty]), items: a.asm.items } : null,
    tool: D.tool, undo: app.undoStack.length, drawings: (app.project.drawings || []).length, cur: D.cur && D.cur.did, tab: app.tab }; })()"""
# a point on the longest visible line of a component's body (px)
COMPPT = """((vid, body) => { const D = app.drawing, r = D.res[vid], occ = D.ann.asm.occ; let best = null, bl = 0;
  for (const ln of r.visible) { if (occ[ln.b] !== body || ln.p.length !== 2) continue; const L = Math.hypot(ln.p[1][0] - ln.p[0][0], ln.p[1][1] - ln.p[0][1]); if (L > bl) { bl = L; best = ln; } }
  return best ? [(best.p[0][0] * 0.7 + best.p[1][0] * 0.3), (best.p[0][1] * 0.7 + best.p[1][1] * 0.3)] : null; })"""


async def comp_px(b, vid, key):
    pt = await b.js(f"({COMPPT})({json.dumps(vid)}, {json.dumps(key)})")
    return await scr(b, pt[0], pt[1]) if pt else None


async def run(b, out):
    await b.js("app.setTab('drawing'); 1")
    await asyncio.sleep(1.5)
    await wait_idle(b)
    st = await b.js(ST)
    check("drawing open, no annotations, project has components", st["tab"] == "drawing" and not st["list"], st)

    # ---------------------------------------------------------------- parts list from the toolbar
    await tool(b, "drawing_partslist")
    await wait_idle(b)
    st = await b.js(ST)
    pl = [a for a in st["list"] if a["kind"] == "partslist"]
    check("Parts List adds the table", len(pl) == 1 and st["res"][pl[0]["id"]]["status"] == "ok", st)
    check("table has the 2 rows Box / Lid", st["asm"] and [r[1] for r in st["asm"]["rows"]] == ["Box", "Lid"], st["asm"])
    await b.shot(os.path.join(out, "asm_1_partslist.png"))
    u0 = st["undo"]
    await tool(b, "drawing_partslist")
    st = await b.js(ST)
    check("a second Parts List does not add another", len([a for a in st["list"] if a["kind"] == "partslist"]) == 1)

    # ---------------------------------------------------------------- manual balloons with real picks
    await tool(b, "drawing_balloon")
    check("Balloon tool active", (await b.js(ST))["tool"] == "balloon")
    await wait_idle(b)
    for key, dx, dy in (("c1", -40, 30), ("c2", 40, -30)):
        p = await comp_px(b, "v1", key)
        check(f"found a point on {key} in the view", p is not None)
        await b.click(*p)
        await move_to(b, p, [p[0] + dx, p[1] + dy])
        pv = await b.js("app.drawing.annPv && app.drawing.annPv.text")
        check(f"preview shows the item number of {key}", pv == {"c1": "1", "c2": "2"}[key], pv)
        await b.click(p[0] + dx, p[1] + dy)
        await wait_idle(b)
    st = await b.js(ST)
    bl = [a for a in st["list"] if a["kind"] == "balloon"]
    check("two balloons stored with component targets", sorted(a["target"]["component"] for a in bl) == ["c1", "c2"] and all(a["off"] for a in bl), bl)
    check("balloon numbers follow the list (1 = Box, 2 = Lid)", all(st["res"][a["id"]]["text"] == {"c1": "1", "c2": "2"}[a["target"]["component"]] and st["res"][a["id"]]["status"] == "ok" for a in bl), st["res"])
    await b.key("Escape")
    await b.key("Escape")
    await b.shot(os.path.join(out, "asm_2_balloons.png"))

    # ---------------------------------------------------------------- drag a balloon
    bid = next(a["id"] for a in bl if a["target"]["component"] == "c1")
    off0 = next(a["off"] for a in bl if a["id"] == bid)
    pos = await b.js(f"""(() => {{ const e = document.querySelector('#dw-svg g.dann[data-aid="{bid}"] circle'); const r = e.getBoundingClientRect(); return [r.left + r.width / 2, r.top + r.height / 2]; }})()""")
    u1 = (await b.js(ST))["undo"]
    await b.mouse("mouseMoved", *pos)
    await b.mouse("mousePressed", *pos, button="left", buttons=1)
    await move_to(b, pos, [pos[0] + 60, pos[1] + 20], 8)
    await b.mouse("mouseReleased", pos[0] + 60, pos[1] + 20, button="left", buttons=0)
    await wait_idle(b)
    st = await b.js(ST)
    a1 = next(a for a in st["list"] if a["id"] == bid)
    check("dragging a balloon changes its offset (leader dot stays), one undo step", a1["off"] and a1["off"] != off0 and not a1["at"] and st["undo"] == u1 + 1, [off0, a1["off"], u1, st["undo"]])

    # ---------------------------------------------------------------- auto balloon replaces the manual ones
    await b.js("(() => { const s = app.drawing.sheet(); s.annotations = s.annotations.filter((a) => a.kind !== 'balloon'); app.drawing.requestAnnots(); })()")
    await wait_idle(b)
    await b.js("app.drawing.sel = 'v1'; 1")
    await tool(b, "drawing_autoballoon")
    await asyncio.sleep(2.5)
    await wait_idle(b)
    st = await b.js(ST)
    bl = [a for a in st["list"] if a["kind"] == "balloon"]
    check("Auto Balloon: one balloon per component in the view", sorted(a["target"]["component"] for a in bl) == ["c1", "c2"] and all(st["res"][a["id"]]["status"] == "ok" for a in bl), bl)
    await b.shot(os.path.join(out, "asm_3_auto.png"))
    await tool(b, "drawing_autoballoon")
    await asyncio.sleep(1.5)
    st = await b.js(ST)
    check("Auto Balloon again adds nothing", len([a for a in st["list"] if a["kind"] == "balloon"]) == 2)

    # ---------------------------------------------------------------- hide the lid in the view -> its balloon is orphaned
    await b.js("""(() => { const D = app.drawing; D.edit(() => { D.view('v1').source = { bodies: null, components: null, hideComponents: ['c2'] }; }, ['v1', 'v2']); })()""")
    await wait_idle(b)
    await asyncio.sleep(1)
    st = await b.js(ST)
    orph = [k for k, v in st["res"].items() if v["status"] == "orphaned"]
    check("hiding the lid orphans its balloon only", len(orph) == 1 and "not shown" in (st["res"][orph[0]]["msg"] or ""), st["res"])
    await b.shot(os.path.join(out, "asm_4_hidden.png"))
    await b.js("""(() => { const D = app.drawing; D.edit(() => { D.view('v1').source = { bodies: null, components: null }; }, ['v1', 'v2']); })()""")
    await wait_idle(b)
    await asyncio.sleep(1)
    st = await b.js(ST)
    check("showing it again heals the balloon", not [k for k, v in st["res"].items() if v["status"] == "orphaned"], st["res"])

    # ---------------------------------------------------------------- Components dialog on a view
    await b.js("app.drawing.componentsDialog('v1'); 1")
    await asyncio.sleep(0.5)
    n = await b.js("document.querySelectorAll('#modal [data-c]').length")
    check("View Components dialog lists both components", n == 2, n)
    await b.js("[...document.querySelectorAll('#modal button')].find((x) => x.textContent === 'Cancel').click(); 1")

    # ---------------------------------------------------------------- drawing of one component from the row menu
    await b.js("app.setTab('solid'); 1")
    await asyncio.sleep(1)
    await b.js("app.renderBrowser(); 1")
    row = await b.js("""(() => { const e = [...document.querySelectorAll('#browser .row, #browser .tree-row, #browser [data-comp]')].find((x) => x.textContent.includes('Lid')); if (!e) return null; const r = e.getBoundingClientRect(); return [r.left + 30, r.top + r.height / 2]; })()""")
    if row is None:
        row = await b.js("""(() => { const e = [...document.querySelectorAll('#browser *')].filter((x) => x.children.length === 0 && x.textContent.trim() === 'Lid')[0]; if (!e) return null; const r = e.getBoundingClientRect(); return [r.left + 5, r.top + 5]; })()""")
    check("found the Lid row in the browser", row is not None)
    d0 = (await b.js(ST))["drawings"]
    await right_click(b, *row)
    okm = await menu(b, "Drawing of this Component")
    check("row menu: Drawing of this Component", okm)
    await asyncio.sleep(2)
    await wait_idle(b, 60)
    st = await b.js(ST)
    check("a new drawing was made and opened in the DRAWING tab", st["drawings"] == d0 + 1 and st["tab"] == "drawing" and st["cur"] != "d1", st)
    info = await b.js("""(() => { const s = app.drawing.sheet(); const r = app.drawing.res; return { views: s.views.map((v) => v.id), source: s.views[0].source, title: s.title.title,
      bodies: [...new Set(Object.values(r).flatMap((x) => (x.visible || []).map((l) => l.b)))] }; })()""")
    check("component drawing: front / right / top of the lid alone, unplaced", info["views"] == ["v1", "v2", "v3"] and info["source"] == {"components": ["c2"], "unplaced": True} and info["bodies"] == ["b2"] and info["title"] == "Lid", info)
    await b.shot(os.path.join(out, "asm_5_component_drawing.png"))

    # ---------------------------------------------------------------- export of the assembly drawing
    await b.js("app.drawing.open('d1'); 1")
    await asyncio.sleep(2)
    await wait_idle(b)
    r = await b.js("""(async () => { const r = await fetch('/api/drawing/export', { method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ project: app.project, drawing: 'd1', format: 'svg' }) }); const t = await r.text(); return { ok: r.ok, t: t.length, mat: t.includes('MATERIAL'), circ: (t.match(/<circle/g) || []).length }; })()""")
    check("export (SVG) contains the table and the balloons", r["ok"] and r["mat"] and r["circ"] >= 4, r)
    errs = await b.js("window.__errs")
    check("no script errors", not errs, errs)
    await b.shot(os.path.join(out, "asm_6_final.png"))


def make_project(tmp):
    sys.path.insert(0, os.path.dirname(HERE))
    from cad import service
    with open(os.path.join(HERE, "regress", "library_hinge_box.cadproj.json"), encoding="utf-8") as fh:
        p = json.load(fh)
    p.pop("expect", None)
    p["name"] = "drawing asm ui test"
    d = service.drawing_new(p, "A3", "landscape", "front")["drawing"]
    s = d["sheets"][0]
    a = s["views"][0]["at"]
    s["views"][0]["at"] = [a[0], 200]
    s["views"][0]["scale"] = "2:1"
    s["views"].append({"id": "v2", "kind": "projected", "parent": "v1", "side": "right", "at": [a[0] + 140, 0]})
    p["drawings"] = [d]
    proj = os.path.join(tmp, "drawing_asm_ui.cadproj.json")
    with open(proj, "w", encoding="utf-8") as fh:
        json.dump(p, fh)
    return proj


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
            await run(b, out)
    finally:
        subprocess.run(["taskkill", "/F", "/T", "/PID", str(proc.pid)], capture_output=True)
    print("PASSED" if not FAILS else f"FAILED: {len(FAILS)} check(s)")
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main(sys.argv[1] if len(sys.argv) > 1 else None)))
