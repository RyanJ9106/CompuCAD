"""Browser test for Stage 4D (linked Project / Intersect, web/js/sketcher/project.js + cad/features/sketch_link.py),
driven with real mouse / key input:
- project the top face of a box into a sketch on that face (4 linked lines), draw a line and dimension it to a
  projected line; change the box width -> the projected lines follow, the dimension stays satisfied, the sketch is ok,
  and re-entering the sketch shows the moved geometry
- "Break link" from the sketch context menu turns a linked line into a static copy (own colour)
- Intersect: clicking a cylinder's side face in a sketch on a plane through its axis gives two linked lines that
  follow the diameter
- deleting the box: a sketch (on an offset plane) that projected its edges gets a warning, not an error / crash
    FORGE_URL=http://127.0.0.1:9144/ FORGE_CDP=10144 .venv/Scripts/python tests/sketch_4d_browser.py [out_dir]
Needs a running CompuCAD server (FORGE_URL) and Edge. Opens a scratch project in a temp dir. Exit code 0 on pass.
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
from sketch_browser import FAILS, SK, check, click_uv, press, settle, uv  # noqa: E402

PROJECT = {"format": "cadproj", "version": 1, "name": "sketch 4d test", "units": "mm", "material": "PLA",
           "parameters": {"W": {"expr": "60"}, "D": {"expr": "40"}, "H": {"expr": "10"}, "Dc": {"expr": "20"}},
           "features": [{"id": "b1", "type": "box", "name": "Box", "size": ["W", "D", "H"], "position": [0, 0, 0],
                         "centered": True, "operation": "new"}],
           "bodies": {}, "rollback": None}
LINKED, UNLINKED, LOST = 0xc58ae0, 0x8c84a8, 0xff6b6b


def near(a, b, tol=1e-3):
    return a is not None and b is not None and all(abs(x - y) < tol for x, y in zip(a, b))


async def set_param(b, name, expr):
    await b.js(f"app.project.parameters[{json.dumps(name)}].expr = {json.dumps(expr)}; app.rebuild(); 1")
    await asyncio.sleep(2.5)


async def status(b, fid):
    return await b.js(f"(() => {{ const s = app.payload.features.find((x) => x.id === {json.dumps(fid)}); return s ? [s.status, s.message || ''] : null; }})()")


async def enter(b, fid):
    await b.js(f"app.enterSketch(app.project.features.find((x) => x.id === {json.dumps(fid)})); 1")
    await asyncio.sleep(2.5)
    await settle(b)


async def finish(b):
    await b.js("app.finishSketch(); 1")
    await asyncio.sleep(2.5)


def projected(sk):
    return [e for e in sk["entities"] if e.get("projected")]


async def t_project_box(b, out):
    await b.js("app.createSketchOn({ref: 'face', tag: 'b1/top', point: [0, 0, 10], normal: [0, 0, 1], body: 'b1'}); 1")
    await asyncio.sleep(2.5)
    await settle(b)
    sid = await b.js("app.sketchFeature.id")
    await b.js("app.sketcher.setTool('project'); 1")
    await click_uv(b, 12, 6, 1.5)            # the top face: its four edges
    await settle(b)
    sk = await b.js(SK)
    pl = [e for e in projected(sk) if e["type"] == "line"]
    check("project: clicking the top face gives 4 linked lines", len(pl) == 4 and all("edge" in (e.get("ref") or {}) for e in pl), pl)
    check("project: edge refs carry face names (ft)", all("b1/top" in (e["ref"]["edge"].get("ft") or []) for e in pl),
          [e.get("ref") for e in pl])
    xs = sorted({round(sk["points"][p][0], 3) for e in pl for p in (e["p1"], e["p2"])})
    check("project: the lines sit on the box top edges (x = -30 / 30)", xs == [-30, 30], xs)
    fixed = {c["p"] for c in sk["constraints"] if c["type"] == "fix"}
    check("project: projected points are fixed and shared (4 corners)",
          len({p for e in pl for p in (e["p1"], e["p2"])}) == 4 and all(p in fixed for e in pl for p in (e["p1"], e["p2"])))
    # the same face again: nothing new
    await click_uv(b, -8, 4, 1.2)
    sk2 = await b.js(SK)
    check("project: projecting the same edges twice adds nothing", len(projected(sk2)) == 4, len(projected(sk2)))
    await press(b, "Escape")
    # a sketch line across the box, dimensioned to the projected left edge
    await b.js("app.sketcher.setTool('line'); 1")
    await click_uv(b, -18, -12)
    await click_uv(b, -18, 12)
    await press(b, "Escape")
    await settle(b)
    sk = await b.js(SK)
    mine = [e for e in sk["entities"] if e["type"] == "line" and not e.get("projected")]
    check("line drawn", len(mine) == 1, mine)
    left = next((e for e in pl if abs(sk["points"][e["p1"]][0] + 30) < 1e-3 and abs(sk["points"][e["p2"]][0] + 30) < 1e-3), None)
    await b.js("app.sketcher.setTool('dimension'); 1")
    await click_uv(b, -18, 0)
    await click_uv(b, -30, 3)
    await click_uv(b, -24, 8, 0.6)
    vis = await b.js("!document.getElementById('typein').classList.contains('hidden')")
    check("dimension to the projected line: type-in opens", vis)
    await b.js("(() => { const i = document.getElementById('typein-input'); i.value = '10'; return 1; })()")
    await press(b, "Enter")
    await b.js("app.sketcher.cancelTool(); 1")
    await settle(b)
    sk = await b.js(SK)
    dims = [c for c in sk["constraints"] if c["type"] == "distance" and left and {c.get("e1"), c.get("e2")} == {mine[0]["id"], left["id"]}]
    check("dimension: distance(line, projected left edge) = 10", len(dims) == 1 and str(dims[0]["value"]) == "10", sk["constraints"])
    px = [sk["points"][mine[0]["p1"]][0], sk["points"][mine[0]["p2"]][0]] if mine else None
    check("dimension: the line moved to x = -20", px and all(abs(x + 20) < 1e-3 for x in px), px)
    await b.shot(os.path.join(out, "4d_project.png"))
    await finish(b)
    return sid, (mine[0] if mine else None), left


async def t_follow(b, out, sid, mine):
    await set_param(b, "W", "100")
    st = await status(b, sid)
    check("W=100: the sketch stays ok", st and st[0] == "ok", st)
    pts = await b.js(f"app.payload.sketches[{json.dumps(sid)}].points")
    f = await b.js(f"JSON.parse(JSON.stringify(app.project.features.find((x) => x.id === {json.dumps(sid)})))")
    pl = projected(f)
    xs = sorted({round(pts[p][0], 3) for e in pl for p in (e["p1"], e["p2"])})
    check("W=100: projected lines follow the box (x = -50 / 50)", xs == [-50, 50], xs)
    if mine:
        mx = [pts[mine["p1"]][0], pts[mine["p2"]][0]]
        check("W=100: the dimensioned line stays 10 from the projected edge (x = -40)", all(abs(x + 40) < 1e-3 for x in mx), mx)
    # re-entering the sketch shows (and solves with) the moved positions
    await enter(b, sid)
    sk = await b.js(SK)
    xs2 = sorted({round(sk["points"][p][0], 3) for e in projected(sk) for p in (e["p1"], e["p2"])})
    info = await b.js("({ok: app.sketcher.info && app.sketcher.info.ok, error: app.sketcher.info && app.sketcher.info.error})")
    check("re-enter: the sketcher has the moved projected points and solves ok", xs2 == [-50, 50] and info["ok"], [xs2, info])
    await b.shot(os.path.join(out, "4d_follow.png"))
    cols = await b.js("app.sketchFeature.entities.filter((e) => e.projected).map((e) => app.sketcher.projectedColor(e))")
    check("linked projected curves use the linked colour", cols and all(c == LINKED for c in cols), cols)


async def t_break_link(b, out, sid):
    # click the front projected edge (no tool) to select it, then right-click -> Break link
    sk = await b.js(SK)
    front = next((e for e in projected(sk) if e["type"] == "line" and abs(sk["points"][e["p1"]][1] + 20) < 1e-3 and abs(sk["points"][e["p2"]][1] + 20) < 1e-3), None)
    await click_uv(b, 10, -20)
    sel = await b.js("app.sketcher.sel.map((s) => s.id)")
    check("break link: clicking the projected line selects it", front and sel == [front["id"]], [sel, front and front["id"]])
    x, y = await uv(b, 10, -20)
    await b.mouse("mousePressed", x, y, "right", 2)
    await b.mouse("mouseReleased", x, y, "right", 0)
    await asyncio.sleep(0.4)
    pos = await b.js("(() => { const bt = [...document.querySelectorAll('#ctx-menu button')].find((x) => x.textContent.startsWith('Break link'));"
                     " if (!bt) return null; const r = bt.getBoundingClientRect(); return [r.left + r.width / 2, r.top + r.height / 2]; })()")
    check("break link: the context menu offers Break link", pos is not None)
    if pos:
        await b.click(*pos)
        await asyncio.sleep(0.4)
    sk = await b.js(SK)
    e = next((x for x in sk["entities"] if front and x["id"] == front["id"]), None)
    check("break link: the line keeps projected but loses its ref", e and e.get("projected") and "ref" not in e, e)
    col = await b.js(f"app.sketcher.projectedColor(app.sketcher.E({json.dumps(front['id'] if front else '')}) || {{}})")
    check("break link: drawn in the unlinked colour", col == UNLINKED, col)
    await b.shot(os.path.join(out, "4d_break.png"))
    await finish(b)
    await set_param(b, "D", "30")
    pts = await b.js(f"app.payload.sketches[{json.dumps(sid)}].points")
    if front:
        e2 = next(x for x in (await b.js(f"app.project.features.find((x) => x.id === {json.dumps(sid)}).entities")) if x["id"] == front["id"])
        ys = [pts[e2["p1"]][1], pts[e2["p2"]][1]]
        check("break link: the unlinked line got its own points and stays put when the box changes (y = -20)",
              e2["p1"] != front["p1"] and all(abs(y + 20) < 1e-3 for y in ys), [e2, ys])
        xs = sorted({round(pts[p][0], 3) for x in projected(f2) if x.get("ref") for p in (x["p1"], x["p2"])}) if (f2 := await b.js(
            f"app.project.features.find((x) => x.id === {json.dumps(sid)})")) else None
        ys2 = sorted({round(pts[p][1], 3) for x in projected(f2) if x.get("ref") for p in (x["p1"], x["p2"])})
        check("break link: the still-linked lines follow D = 30 (y = -15 / 15)", ys2 == [-15, 15], [xs, ys2])
    await set_param(b, "D", "40")


async def t_intersect(b, out):
    await b.js("app.pushUndo(); app.project.features.push({id: 'cy', type: 'cylinder', name: 'Cyl', diameter: 'Dc', height: 30,"
               " position: [0, 0, -50], operation: 'new'}); app.rebuild(); 1")
    await asyncio.sleep(2.5)
    await b.js("app.createSketchOn('XZ'); 1")
    await asyncio.sleep(2.5)
    await settle(b)
    sid = await b.js("app.sketchFeature.id")
    await b.js("app.sketcher.setTool('intersect'); 1")
    await click_uv(b, 4, -36, 1.5)      # the cylinder's side face (x = 4, z = -36 on the XZ plane)
    await settle(b)
    sk = await b.js(SK)
    pl = projected(sk)
    check("intersect: the side face cut by a plane through the axis gives two lines",
          len(pl) == 2 and all(e["type"] == "line" and "section" in (e.get("ref") or {}) for e in pl), pl)
    xs = sorted(round(sk["points"][e["p1"]][0], 3) for e in pl)
    check("intersect: lines at x = -10 / 10", xs == [-10, 10], xs)
    await b.shot(os.path.join(out, "4d_intersect.png"))
    await press(b, "Escape")
    await finish(b)
    await set_param(b, "Dc", "30")
    pts = await b.js(f"app.payload.sketches[{json.dumps(sid)}].points")
    xs = sorted(round(pts[e["p1"]][0], 3) for e in pl)
    st = await status(b, sid)
    check("intersect: Dc=30 -> the lines follow (x = -15 / 15), sketch ok", xs == [-15, 15] and st[0] == "ok", [xs, st])


async def t_delete_box(b, out):
    await b.js("app.createSketchOn({ref: 'XY', offset: 'H'}); 1")
    await asyncio.sleep(2.5)
    await settle(b)
    sid = await b.js("app.sketchFeature.id")
    await b.js("app.sketcher.setTool('project'); 1")
    await click_uv(b, 12, 6, 1.5)
    await settle(b)
    n = len(projected(await b.js(SK)))
    check("offset-plane sketch: the box top projected (4 lines)", n == 4, n)
    await press(b, "Escape")
    await finish(b)
    await b.js("window.confirm = () => true; app.deleteFeature(app.project.features.find((x) => x.id === 'b1')); 1")
    await asyncio.sleep(3)
    st = await status(b, sid)
    check("box deleted: the projecting sketch gets a warning naming the lost curves", st and st[0] == "warning" and "lost" in st[1], st)
    await enter(b, sid)
    cols = await b.js("app.sketchFeature.entities.filter((e) => e.projected).map((e) => app.sketcher.projectedColor(e))")
    check("box deleted: lost curves drawn in the lost colour", cols and all(c == LOST for c in cols), cols)
    await b.shot(os.path.join(out, "4d_lost.png"))
    await finish(b)
    errs = await b.js("JSON.stringify(window.__errs || [])")
    check("no JS exceptions", errs == "[]", errs)


async def run(b, out):
    sid, mine, _left = await t_project_box(b, out)
    await t_follow(b, out, sid, mine)
    await t_break_link(b, out, sid)
    await t_intersect(b, out)
    await t_delete_box(b, out)


async def main(out):
    tmp = tempfile.mkdtemp()
    out = out or tmp
    os.makedirs(out, exist_ok=True)
    proj = os.path.join(tmp, "sketch_4d.cadproj.json")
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
