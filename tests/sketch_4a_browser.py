"""Browser test for Stage 4A (sketch inference and snapping) driven with real mouse input:
tangent line leaving an arc end, parallel / perpendicular inference, line/circle intersection snap, quadrant snap,
Ctrl (Cmd on a Mac) suspending every snap, press-drag from the line chain end = tangent arc, 3-point arc tangent to a
line end, alignment guide, and a line-drawn rectangle without redundant constraints (dof bookkeeping).
    FORGE_URL=http://127.0.0.1:9141/ FORGE_CDP=10141 .venv/Scripts/python tests/sketch_4a_browser.py [out_dir]
Needs a running CompuCAD server (FORGE_URL) and Edge. Opens a scratch project in a temp dir. Exit code 0 when every
check passes.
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
import sketch_browser as sb  # noqa: E402
from sketch_browser import PROJECT, SK, check, cons, uv, click_uv, move_uv, press, settle, new_sketch  # noqa: E402

FAILS = sb.FAILS
CTRL = 2   # CDP modifier bit
EQ2 = {"coincident", "midpoint", "concentric"}


async def setup(b, points, entities, constraints=()):
    """Replace the open sketch's content (fresh inference state) and solve."""
    await b.js(f"""(() => {{ const s = app.sketcher, f = s.f;
        f.points = {json.dumps(points)}; f.entities = {json.dumps(entities)}; f.constraints = {json.dumps(list(constraints))};
        s._recentPts = []; s._hoverLine = null; s.cancelTool(); s.sel = []; s.solve(); return 1; }})()""")
    await settle(b, 0.5)


async def tool(b, name):
    await b.js(f"app.sketcher.setTool('{name}'); 1")
    await asyncio.sleep(0.1)


async def glyph(b):
    return await b.js("(document.getElementById('snap-glyph') || {}).textContent || ''")


async def info(b):
    return await b.js("(() => { const i = app.sketcher.info || {}; return {ok: i.ok, dof: i.dof, conflicts: i.conflicts || []}; })()")


def eq_count(sk):
    """Independent equations if nothing is redundant. A tangent at a shared end point (line / arc chains) has a zero
    first derivative at the solution, so the solver's rank-based dof counts it as free: it is not counted here."""
    ents = {e["id"]: e for e in sk["entities"]}
    ends = lambda e: {e.get("p1"), e.get("p2")} - {None}  # noqa: E731
    n = 0
    for c in sk["constraints"]:
        if c["type"] == "fix":
            continue
        if c["type"] == "tangent" and ends(ents[c["e1"]]) & ends(ents[c["e2"]]):
            continue
        n += 2 if c["type"] in EQ2 else 1
    return n + sum(e["type"] == "arc" for e in sk["entities"])


def var_count(sk):
    fixed = {c["p"] for c in sk["constraints"] if c["type"] == "fix"}
    return 2 * len(set(sk["points"]) - fixed) + sum(e["type"] in ("circle", "ellipse") for e in sk["entities"])


async def sane(b, name, redundant_ok=False):
    """Solved, no conflicts; and (unless redundant_ok) no redundant constraint: dof == vars - equations."""
    i = await info(b)
    sk = await b.js(SK)
    good = i["ok"] and not i["conflicts"] and (redundant_ok or i["dof"] == var_count(sk) - eq_count(sk))
    check(name + ": solved, no conflicts, no redundant constraints", good, [i, var_count(sk), eq_count(sk)])


def new_of(sk, before, typ):
    return [e for e in sk["entities"] if e["type"] == typ and e["id"] not in before]


async def ids(b):
    return set(await b.js("app.sketcher.f.entities.map((e) => e.id)"))


# ----------------------------------------------------------------------------------------------- tests
async def t_tangent_line(b, out):
    # arc centre (-20, 10), r 10, CCW from -45 deg to +45 deg; a line leaving the +45 deg end 3 deg off its tangent
    c = (-20.0, 10.0)
    pe = (c[0] + 10 * math.cos(math.pi / 4), c[1] + 10 * math.sin(math.pi / 4))
    await setup(b, {"pc": list(c), "ps": [c[0] + 10 * math.cos(-math.pi / 4), c[1] + 10 * math.sin(-math.pi / 4)], "pe": list(pe)},
                [{"id": "a1", "type": "arc", "c": "pc", "p1": "ps", "p2": "pe"}])
    await tool(b, "line")
    await click_uv(b, *pe)
    a = math.radians(135 + 3)
    end = (pe[0] + 25 * math.cos(a), pe[1] + 25 * math.sin(a))
    await move_uv(b, *end)
    g = await glyph(b)
    check("tangent: glyph lists the tangent", "tangent" in g, g)
    await b.shot(os.path.join(out, "4a_tangent_live.png"))
    await click_uv(b, *end)
    await press(b, "Escape")
    await settle(b)
    sk = await b.js(SK)
    ln = [e for e in sk["entities"] if e["type"] == "line"]
    t = cons(sk, "tangent")
    check("tangent: line starts on the arc end and gets tangent(a1, line)", len(ln) == 1 and ln[0]["p1"] == "pe" and len(t) == 1 and
          {t[0]["e1"], t[0]["e2"]} == {"a1", ln[0]["id"]} and len(sk["constraints"]) == 1, sk["constraints"])
    if ln:
        p1, p2 = sk["points"][ln[0]["p1"]], sk["points"][ln[0]["p2"]]
        ang = math.degrees(math.atan2(p2[1] - p1[1], p2[0] - p1[0]))
        check("tangent: solved line leaves at 135 deg", abs(ang - 135) < 0.05, ang)
    await sane(b, "tangent")
    await b.shot(os.path.join(out, "4a_tangent.png"))


async def t_parallel(b, out):
    await setup(b, {"q1": [0, -30], "q2": [30, -20]}, [{"id": "l1", "type": "line", "p1": "q1", "p2": "q2"}],
                [{"type": "fix", "p": "q1", "id": "k1"}, {"type": "fix", "p": "q2", "id": "k2"}])
    base = math.degrees(math.atan2(10, 30))
    await tool(b, "line")
    s0 = (6, -48)
    await click_uv(b, *s0)
    a = math.radians(base + 2)
    e1 = (s0[0] + 25 * math.cos(a), s0[1] + 25 * math.sin(a))
    await move_uv(b, *e1)
    g = await glyph(b)
    check("parallel: glyph shows parallel only", g == "∥ parallel", g)
    await click_uv(b, *e1)
    # then perpendicular (to l1 or the new line) 2 deg off
    a2 = math.radians(base + 90 - 2)
    sk = await b.js(SK)
    pend = sk["points"][[e for e in sk["entities"] if e["type"] == "line" and e["id"] != "l1"][0]["p2"]]
    e2 = (pend[0] + 15 * math.cos(a2), pend[1] + 15 * math.sin(a2))
    await move_uv(b, *e2)
    g2 = await glyph(b)
    await click_uv(b, *e2)
    await press(b, "Escape")
    await settle(b)
    sk = await b.js(SK)
    new = [e for e in sk["entities"] if e["type"] == "line" and e["id"] != "l1"]
    par = cons(sk, "parallel")
    check("parallel: near-parallel line gets parallel to l1 (no H/V)", len(new) == 2 and len(par) == 1 and
          {par[0]["e1"], par[0]["e2"]} == {"l1", new[0]["id"]} and not cons(sk, "horizontal") and not cons(sk, "vertical"), sk["constraints"])
    per = cons(sk, "perpendicular")
    check("perpendicular: second line gets perpendicular (glyph said so)", len(per) == 1 and new[1]["id"] in (per[0]["e1"], per[0]["e2"]) and
          "perpendicular" in g2, [per, g2])
    if len(new) == 2:
        A, B = sk["points"][new[0]["p1"]], sk["points"][new[0]["p2"]]
        check("parallel: solved direction equals l1's", abs(math.degrees(math.atan2(B[1] - A[1], B[0] - A[0])) - base) < 0.05)
    await sane(b, "parallel")
    await b.shot(os.path.join(out, "4a_parallel.png"))


async def t_intersection(b, out):
    await setup(b, {"pc": [30, 30], "r1": [12, 32], "r2": [48, 32]},
                [{"id": "c1", "type": "circle", "c": "pc", "r": 10}, {"id": "l1", "type": "line", "p1": "r1", "p2": "r2"}],
                [{"type": "fix", "p": "pc", "id": "k1"}, {"type": "fix", "p": "r1", "id": "k2"}, {"type": "fix", "p": "r2", "id": "k3"},
                 {"type": "radius", "e": "c1", "value": "10", "id": "k4"}])
    x = 30 + math.sqrt(100 - 4)
    await tool(b, "point")
    await move_uv(b, x + 0.3, 32.2)
    g = await glyph(b)
    await b.shot(os.path.join(out, "4a_ix_live.png"))
    check("intersection: glyph lists both curves", g.startswith("✕") and "on line" in g and "on circle" in g, g)
    await click_uv(b, x + 0.3, 32.2)
    await settle(b)
    sk = await b.js(SK)
    pts = [e for e in sk["entities"] if e["type"] == "point"]
    pid = pts[0]["p"] if pts else None
    mine = [c for c in sk["constraints"] if c.get("p") == pid]
    check("intersection: one point, on the line and on the circle",
          len(pts) == 1 and sorted((c["type"], c["e"]) for c in mine) == [("pointOnCircle", "c1"), ("pointOnLine", "l1")], mine)
    if pid:
        p = sk["points"][pid]
        check("intersection: the point sits at the crossing", abs(p[0] - x) < 1e-4 and abs(p[1] - 32) < 1e-4, p)
    # quadrant: top of the circle
    await move_uv(b, 30.2, 40.1)
    g = await glyph(b)
    await click_uv(b, 30.2, 40.1)
    await settle(b)
    sk = await b.js(SK)
    pts = [e for e in sk["entities"] if e["type"] == "point"]
    q = sk["points"][pts[-1]["p"]] if len(pts) == 2 else None
    qc = [c for c in sk["constraints"] if len(pts) == 2 and c.get("p") == pts[-1]["p"]]
    check("quadrant: point at the top of the circle, on the circle", q is not None and abs(q[0] - 30) < 1e-6 and abs(q[1] - 40) < 1e-6 and
          [c["type"] for c in qc] == ["pointOnCircle"] and g.startswith("◔"), [q, qc, g])
    await b.js("app.sketcher.cancelTool(); 1")
    await sane(b, "intersection")


async def t_ctrl(b, out):
    await setup(b, {"q1": [0, -30], "q2": [30, -30]}, [{"id": "l1", "type": "line", "p1": "q1", "p2": "q2"}])
    await tool(b, "line")
    p0 = await uv(b, 0, 0)
    p1 = await uv(b, 30, 0.3)
    await b.mouse("mouseMoved", *p0, mods=CTRL); await asyncio.sleep(0.15)
    await b.mouse("mousePressed", *p0, "left", 1, CTRL); await b.mouse("mouseReleased", *p0, "left", 0, CTRL); await asyncio.sleep(0.3)
    await b.mouse("mouseMoved", *p1, mods=CTRL); await asyncio.sleep(0.15)
    g = await glyph(b)
    await b.mouse("mousePressed", *p1, "left", 1, CTRL); await b.mouse("mouseReleased", *p1, "left", 0, CTRL); await asyncio.sleep(0.3)
    await press(b, "Escape")
    await settle(b)
    sk = await b.js(SK)
    ln = [e for e in sk["entities"] if e["type"] == "line" and e["id"] != "l1"]
    ok = len(ln) == 1 and not sk["constraints"] and g == ""
    if ln:
        A, B = sk["points"][ln[0]["p1"]], sk["points"][ln[0]["p2"]]
        ok = ok and abs(B[1] - A[1]) > 0.05   # not pulled horizontal
    check("ctrl: line drawn with Ctrl held gets no constraints (no origin, H or parallel snap)", ok, [sk["constraints"], g])


async def t_arc_drag(b, out):
    await setup(b, {}, [])
    await tool(b, "line")
    await click_uv(b, -40, -40)
    await click_uv(b, -20, -40)
    a = await uv(b, -20, -40)
    path = [(a[0], a[1])]
    for k in range(1, 13):   # quarter circle up and right, centre (-20, -30)
        t = -math.pi / 2 + (math.pi / 2) * k / 12
        path.append(tuple(await uv(b, -20 + 10 * math.cos(t), -30 + 10 * math.sin(t))))
    await b.drag_path(path)
    await settle(b, 0.4)
    # the chain continues from the arc end; leave it tangentially (straight up) 2 deg off
    a2 = math.radians(90 + 2)
    end = (-10 + 15 * math.cos(a2), -30 + 15 * math.sin(a2))
    await move_uv(b, *end)
    g = await glyph(b)
    await click_uv(b, *end)
    await press(b, "Escape")
    await settle(b)
    sk = await b.js(SK)
    lines = [e for e in sk["entities"] if e["type"] == "line"]
    arcs = [e for e in sk["entities"] if e["type"] == "arc"]
    ok = len(lines) == 2 and len(arcs) == 1
    if ok:
        l1, l2, ar = lines[0], lines[1], arcs[0]
        ends = {ar["p1"], ar["p2"]}
        tans = [{c["e1"], c["e2"]} for c in cons(sk, "tangent")]
        ok = l1["p2"] in ends and l2["p1"] in ends and {l1["id"], ar["id"]} in tans and {l2["id"], ar["id"]} in tans
    check("tangent arc: press-drag from the chain end makes an arc tangent to the line, the next line continues tangent", ok and "tangent" in g,
          [sk["entities"], sk["constraints"], g])
    if arcs:
        c = sk["points"][arcs[0]["c"]]
        check("tangent arc: centre straight above the line end", abs(c[0] + 20) < 0.05 and abs(c[1] + 30) < 0.5, c)
    await sane(b, "tangent arc")
    await b.shot(os.path.join(out, "4a_arcdrag.png"))


async def t_arc3_tangent(b, out):
    await setup(b, {"q1": [20, -40], "q2": [40, -40]}, [{"id": "l1", "type": "line", "p1": "q1", "p2": "q2"}])
    await tool(b, "arc")
    await click_uv(b, 40, -40)
    await click_uv(b, 50, -30)
    m = (40 + 10 * math.cos(-math.pi / 4) + 0.15, -30 + 10 * math.sin(-math.pi / 4) - 0.1)
    await move_uv(b, *m)
    g = await glyph(b)
    await click_uv(b, *m)
    await b.js("app.sketcher.cancelTool(); 1")
    await settle(b)
    sk = await b.js(SK)
    arcs = [e for e in sk["entities"] if e["type"] == "arc"]
    t = cons(sk, "tangent")
    check("3-point arc: started at a line end and drawn ~tangent gets tangent(l1, arc)", len(arcs) == 1 and len(t) == 1 and
          {t[0]["e1"], t[0]["e2"]} == {"l1", arcs[0]["id"]} and g == "T tangent", [sk["constraints"], g])
    await sane(b, "3-point arc")


async def t_guide_and_rect(b, out):
    # a closed line rectangle O -> (30,0) -> (30,20) -> (0,20) -> O: no redundant H / V, dof 2
    await setup(b, {}, [])
    await tool(b, "line")
    for p in [(0, 0), (30, 0), (30, 20), (0, 20), (0, 0)]:
        await click_uv(b, *p)
    await settle(b)
    sk = await b.js(SK)
    i = await info(b)
    check("line rectangle: 4 lines, closed, dof 2", sum(e["type"] == "line" for e in sk["entities"]) == 4 and i["dof"] == 2, [sk["constraints"], i])
    await sane(b, "line rectangle")
    # alignment guide: hover the rectangle's corner (30,20), then draw a line from (50,-10) up to the corner's height
    await move_uv(b, 30, 20)
    await click_uv(b, 50, -10)
    await move_uv(b, 50.2, 20.4)
    cur = await b.js("(() => { const c = app.sketcher.ts.cursor; return {u: c.u, v: c.v, infer: c.infer, guides: (c.guides || []).length}; })()")
    g = await glyph(b)
    await b.shot(os.path.join(out, "4a_guide_live.png"))
    await click_uv(b, 50.2, 20.4)
    await press(b, "Escape")
    await settle(b)
    check("alignment: vertical line stops on the dotted guide from the hovered corner", abs(cur["v"] - 20) < 1e-4 and abs(cur["u"] - 50) < 1e-4 and
          cur["guides"] == 1 and "aligned H" in g and "vertical" in g, [cur, g])
    sk = await b.js(SK)
    hs = [c for c in cons(sk, "horizontal") if "a" in c]
    check("alignment: snapping to the guide adds a two-point horizontal", len(hs) == 1, cons(sk, "horizontal"))
    await sane(b, "alignment")
    await b.shot(os.path.join(out, "4a_guides.png"))
    await b.js("app.sketcher.cancelTool(); 1")


async def run(b, out):
    await new_sketch(b)
    check("sketch mode active", await b.js("app.sketcher.active && app.tab === 'sketch'"))
    for t in (t_tangent_line, t_parallel, t_intersection, t_ctrl, t_arc_drag, t_arc3_tangent, t_guide_and_rect):
        try:
            await t(b, out)
        except Exception as exc:  # noqa: BLE001
            check(f"{t.__name__} raised {exc!r}", False)
        await b.js("app.sketcher.cancelTool(); 1")
    errs = await b.js("JSON.stringify(window.__errs || [])")
    check("no JS exceptions", errs == "[]", errs)


async def main(out):
    tmp = tempfile.mkdtemp()
    out = out or tmp
    os.makedirs(out, exist_ok=True)
    proj = os.path.join(tmp, "sketch_4a.cadproj.json")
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
