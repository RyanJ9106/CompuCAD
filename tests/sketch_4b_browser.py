"""Browser test for Stage 4B (heads-up dimension boxes, web/js/sketcher/hud.js) driven with real mouse / key input:
line "40 Tab 30 Enter" (length + angle to the X axis, both dimensions), a chained line with the angle to the previous
line, Esc clearing the typing before cancelling, a locked length holding the rubber band on a circle, rectangle
"w/2 Tab 10" keeping the expression, circle diameter, center-point arc radius + sweep, polygon, slot, the dimension
tool's cursor-following label + Tab radius/diameter toggle, an angle dimension, and a typed line on a YZ sketch.
    FORGE_URL=http://127.0.0.1:9142/ FORGE_CDP=10142 .venv/Scripts/python tests/sketch_4b_browser.py [out_dir]
Needs a running CompuCAD server (FORGE_URL) and Edge. Uses tests/sketch_browser.py's scratch project and helpers.
"""
import asyncio
import math
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import sketch_browser as sb  # noqa: E402
from sketch_browser import SK, check, click_uv, cons, move_uv, new_sketch, press, settle, uv  # noqa: E402

BOXES = """[...document.querySelectorAll('#sk-hud .sk-hud-box')].map((el) => { const r = el.getBoundingClientRect();
  return { key: el.dataset.key, x: r.left + r.width / 2, y: r.top + r.height / 2, vis: el.style.display !== 'none' && r.width > 0,
           locked: el.classList.contains('locked'), focus: el.contains(document.activeElement), val: el.querySelector('input').value }; })"""


async def boxes(b):
    return await b.js(BOXES)


async def ins(b, text):
    await b.call("Input.insertText", text=text)
    await asyncio.sleep(0.15)


def near(a, b, tol=1e-3):
    return all(abs(x - y) < tol for x, y in zip(a, b))


async def t_line_typed(b, out):
    await b.js("app.sketcher.setTool('line'); 1")
    await click_uv(b, 0, 0)
    await move_uv(b, 22, 9)
    bx = await boxes(b)
    check("line: two boxes (length, angle) shown after the first point", [x["key"] for x in bx] == ["len", "ang"] and all(x["vis"] for x in bx), bx)
    if len(bx) == 2:
        mid = await uv(b, 11, 4.5)
        check("line: length box sits next to the rubber band", math.hypot(bx[0]["x"] - mid[0], bx[0]["y"] - mid[1]) < 70, [bx[0], mid])
        check("line: boxes show the live values", abs(float(bx[0]["val"]) - math.hypot(22, 9)) < 0.5 and abs(float(bx[1]["val"]) - math.degrees(math.atan2(9, 22))) < 1, bx)
    await press(b, "4")
    await asyncio.sleep(0.25)
    await ins(b, "0")
    bx = await boxes(b)
    check("line: typing focuses the length box and locks it", bx and bx[0]["focus"] and bx[0]["locked"] and bx[0]["val"] == "40", bx)
    cur = await b.js("[app.sketcher.ts.cursor.u, app.sketcher.ts.cursor.v]")
    check("line: locked length keeps the end on a 40 mm circle", abs(math.hypot(*cur) - 40) < 1e-6, cur)
    await press(b, "Tab")
    await ins(b, "30")
    bx = await boxes(b)
    check("line: Tab moves to the angle box, typed angle locks", len(bx) == 2 and bx[1]["focus"] and bx[1]["locked"] and bx[0]["locked"], bx)
    await b.shot(os.path.join(out, "hud_line.png"))
    await press(b, "Enter")
    await settle(b)
    sk = await b.js(SK)
    lines = [e for e in sk["entities"] if e["type"] == "line"]
    l1 = lines[0] if lines else None
    p2 = sk["points"][l1["p2"]] if l1 else None
    check("line: Enter places a 40 mm line at 30 deg", p2 and near(p2, [40 * math.cos(math.radians(30)), 20], 1e-4), p2)
    lc = [c for c in cons(sk, "length") if l1 and c["e"] == l1["id"]]
    ac = [c for c in cons(sk, "angle") if l1 and l1["id"] in (c["e1"], c["e2"])]
    check("line: length dimension '40' and angle dimension '30' to the X axis",
          [c["value"] for c in lc] == ["40"] and len(ac) == 1 and ac[0]["value"] == "30" and "XAXIS" in (ac[0]["e1"], ac[0]["e2"]), [lc, ac])
    check("line: no horizontal / vertical on the typed line", not [c for c in sk["constraints"] if c["type"] in ("horizontal", "vertical") and l1 and c.get("e") == l1["id"]])
    # chained line: the angle is measured from the previous line
    await move_uv(b, 30, 35)
    await press(b, "2")
    await asyncio.sleep(0.25)
    await ins(b, "5")
    await press(b, "Tab")
    await ins(b, "90")
    await press(b, "Enter")
    await settle(b)
    await press(b, "Escape")
    await settle(b)
    sk = await b.js(SK)
    lines = [e for e in sk["entities"] if e["type"] == "line"]
    ok = len(lines) == 2 and lines[1]["p1"] == lines[0]["p2"]
    if ok:
        A, B = sk["points"][lines[1]["p1"]], sk["points"][lines[1]["p2"]]
        d0 = [math.cos(math.radians(30)), 0.5]
        d1 = [(B[0] - A[0]) / 25, (B[1] - A[1]) / 25]
        ok = abs(math.hypot(B[0] - A[0], B[1] - A[1]) - 25) < 1e-4 and abs(d0[0] * d1[0] + d0[1] * d1[1]) < 1e-4
    ac = [c for c in cons(sk, "angle") if len(lines) == 2 and {c["e1"], c["e2"]} == {lines[0]["id"], lines[1]["id"]}]
    check("chained line: 25 mm at 90 deg to the previous line, angle dimension between the lines", ok and len(ac) == 1 and ac[0]["value"] == "90", [lines, ac])
    dof = await b.js("app.sketcher.info && app.sketcher.info.dof")
    check("typed chain is fully constrained (dof 0)", dof == 0, dof)
    return lines


async def t_escape(b, out):
    await b.js("app.sketcher.setTool('line'); 1")
    await click_uv(b, -40, 45)
    await move_uv(b, -20, 50)
    await press(b, "1")
    await asyncio.sleep(0.25)
    await ins(b, "5")
    CUR = "(() => { const t = app.sketcher.ts; return [t.cursor.u - t.pts[0].u, t.cursor.v - t.pts[0].v]; })()"
    cur = await b.js(CUR)
    check("locked length: cursor held 15 mm from the start", abs(math.hypot(*cur) - 15) < 1e-6, cur)
    await move_uv(b, -30, 30)
    d = await b.js(CUR)
    check("locked length: the end follows the cursor direction on the circle", abs(math.hypot(*d) - 15) < 1e-6 and d[0] > 0 and d[1] < 0, d)
    await press(b, "Escape")
    st = await b.js("[app.sketcher.tool, app.sketcher.ts.pts.length, [...document.querySelectorAll('#sk-hud .sk-hud-box.locked')].length]")
    check("Esc 1: clears the typing, the line stays started", st == ["line", 1, 0], st)
    await press(b, "Escape")
    st = await b.js("[app.sketcher.tool, app.sketcher.ts.pts.length, document.querySelectorAll('#sk-hud .sk-hud-box').length]")
    check("Esc 2: cancels the line (no boxes left)", st == ["line", 0, 0], st)
    await press(b, "Escape")
    check("Esc 3: leaves the tool", await b.js("app.sketcher.tool === null"))


async def t_rect_expr(b, out):
    n0 = len((await b.js(SK))["constraints"])
    await b.js("app.sketcher.setTool('rect'); 1")
    await click_uv(b, -55, -45)
    await move_uv(b, -45, -38)
    await press(b, "w")
    await asyncio.sleep(0.25)
    await ins(b, "/2")
    await press(b, "Tab")
    await ins(b, "10")
    bx = await boxes(b)
    check("rect: width 'w/2' and height '10' both locked", [x["locked"] for x in bx] == [True, True] and bx[0]["val"] == "w/2", bx)
    await b.shot(os.path.join(out, "hud_rect.png"))
    await press(b, "Enter")
    await settle(b)
    sk = await b.js(SK)
    new = sk["constraints"][n0:]
    vals = sorted(c["value"] for c in new if c["type"] == "length")
    check("rect: dims keep the expression 'w/2' and '10'", vals == ["10", "w/2"], vals)
    pts = [sk["points"][k] for k in sk["points"] if sk["points"][k][1] < -30]
    us, vs = [p[0] for p in pts], [p[1] for p in pts]
    check("rect: 12 x 10 (w = 24)", pts and abs(max(us) - min(us) - 12) < 1e-4 and abs(max(vs) - min(vs) - 10) < 1e-4, pts)
    await b.js("app.sketcher.cancelTool(); 1")


async def t_circle(b, out):
    await b.js("app.sketcher.setTool('circle'); 1")
    await click_uv(b, 45, 40)
    await move_uv(b, 50, 40)
    bx = await boxes(b)
    check("circle: one diameter box", [x["key"] for x in bx] == ["dia"], bx)
    await press(b, "w")
    await asyncio.sleep(0.25)
    await ins(b, "/4")
    await press(b, "Enter")
    await settle(b)
    sk = await b.js(SK)
    circ = [e for e in sk["entities"] if e["type"] == "circle" and not e.get("construction")]
    dd = [c for c in cons(sk, "diameter") if circ and c["e"] == circ[-1]["id"]]
    check("circle: typed diameter 'w/4' -> r = 3 with the expression kept", circ and abs(circ[-1]["r"] - 3) < 1e-4 and dd and dd[0]["value"] == "w/4", [circ, dd])
    await b.js("app.sketcher.cancelTool(); 1")


async def t_arc_center(b, out):
    await b.js("app.sketcher.setTool('arc_center'); 1")
    await click_uv(b, 35, -35)
    await move_uv(b, 41, -35)
    await press(b, "8")
    await press(b, "Enter")
    await asyncio.sleep(0.3)
    await move_uv(b, 30, -28)
    bx = await boxes(b)
    check("center arc: sweep box after the start point", [x["key"] for x in bx] == ["sweep"], bx)
    await press(b, "9")
    await asyncio.sleep(0.25)
    await ins(b, "0")
    await press(b, "Enter")
    await settle(b)
    sk = await b.js(SK)
    arcs = [e for e in sk["entities"] if e["type"] == "arc"]
    ok = bool(arcs)
    if ok:
        a = arcs[-1]
        c, p1, p2 = sk["points"][a["c"]], sk["points"][a["p1"]], sk["points"][a["p2"]]
        ok = near(c, [35, -35], 0.3) and near([p1[0] - c[0], p1[1] - c[1]], [8, 0], 1e-3) and near([p2[0] - c[0], p2[1] - c[1]], [0, 8], 1e-3)
    rd = [x for x in cons(sk, "radius") if arcs and x["e"] == arcs[-1]["id"]]
    ad = [x for x in cons(sk, "angle") if x["value"] == "90" and "XAXIS" not in (x["e1"], x["e2"])]
    check("center arc: R 8, 90 deg sweep with radius + angle dimensions", ok and rd and rd[0]["value"] == "8" and len(ad) >= 1, [arcs[-1:], rd, ad])
    await b.js("app.sketcher.cancelTool(); 1")


async def t_polygon_slot(b, out):
    await b.js("app.sketcher.setTool('polygon'); 1")
    await click_uv(b, 0, -45)
    await move_uv(b, 6, -45)
    await press(b, "1")
    await asyncio.sleep(0.25)
    await ins(b, "4")
    await press(b, "Enter")
    await settle(b)
    sk = await b.js(SK)
    cc = [e for e in sk["entities"] if e["type"] == "circle" and e.get("construction")]
    dd = [c for c in cons(sk, "diameter") if cc and c["e"] == cc[-1]["id"]]
    check("polygon: circumscribed diameter 14 dimension", cc and abs(cc[-1]["r"] - 7) < 1e-4 and dd and dd[0]["value"] == "14", [cc, dd])
    await b.js("app.sketcher.setTool('slot'); 1")
    await click_uv(b, -20, 20)
    await move_uv(b, -10, 20)
    await press(b, "1")
    await asyncio.sleep(0.25)
    await ins(b, "6")
    await press(b, "Enter")
    await asyncio.sleep(0.3)
    await move_uv(b, -10, 23)
    await press(b, "6")
    await press(b, "Enter")
    await settle(b)
    sk = await b.js(SK)
    ld = [c for c in cons(sk, "length") if c["value"] == "16"]
    wd = [c for c in cons(sk, "distance") if c.get("e1") and c["value"] == "6"]
    ok = bool(ld and wd)
    if ok:
        ax = next(e for e in sk["entities"] if e["id"] == ld[0]["e"])
        A, B = sk["points"][ax["p1"]], sk["points"][ax["p2"]]
        l1 = next(e for e in sk["entities"] if e["id"] == wd[0]["e1"])
        Q = sk["points"][l1["p1"]]
        ok = abs(math.hypot(B[0] - A[0], B[1] - A[1]) - 16) < 1e-4 and abs(abs(Q[1] - A[1]) - 3) < 1e-3
    check("slot: length 16 between centres and width 6 dimensions", ok, [ld, wd])
    await b.js("app.sketcher.cancelTool(); 1")


async def t_rect3_ellipse(b, out):
    n0 = len((await b.js(SK))["constraints"])
    await b.js("app.sketcher.setTool('rect3'); 1")
    await click_uv(b, -50, -10)
    await move_uv(b, -30, -5)
    await press(b, "2")
    await asyncio.sleep(0.25)
    await ins(b, "0")
    await press(b, "Tab")
    await ins(b, "15")
    await press(b, "Enter")
    await asyncio.sleep(0.3)
    await move_uv(b, -36, 2)
    bx = await boxes(b)
    check("3-point rect: height box for the second side", [x["key"] for x in bx] == ["h"], bx)
    await press(b, "8")
    await press(b, "Enter")
    await settle(b)
    sk = await b.js(SK)
    new = sk["constraints"][n0:]
    lens = sorted(c["value"] for c in new if c["type"] == "length")
    ang = [c for c in new if c["type"] == "angle" and "XAXIS" in (c["e1"], c["e2"])]
    hv = [c for c in new if c["type"] in ("horizontal", "vertical")]
    check("3-point rect: length 20, height 8, 15 deg to the X axis", lens == ["20", "8"] and [c["value"] for c in ang] == ["15"] and not hv, new)
    await b.js("app.sketcher.cancelTool(); 1")
    await b.js("app.sketcher.setTool('ellipse'); 1")
    await click_uv(b, 60, -30)
    await move_uv(b, 68, -30)
    await press(b, "1")
    await asyncio.sleep(0.25)
    await ins(b, "0")
    await press(b, "Enter")
    await asyncio.sleep(0.3)
    await move_uv(b, 61, -26)
    await press(b, "4")
    await press(b, "Enter")
    await settle(b)
    sk = await b.js(SK)
    el = [e for e in sk["entities"] if e["type"] == "ellipse"]
    ok = bool(el)
    if ok:
        c, m = sk["points"][el[-1]["c"]], sk["points"][el[-1]["p1"]]
        ok = abs(math.hypot(m[0] - c[0], m[1] - c[1]) - 10) < 1e-4 and abs(el[-1]["r2"] - 4) < 1e-4
    rd = [c for c in cons(sk, "radius") if el and c["e"] == el[-1]["id"]]
    check("ellipse: major radius 10, minor radius 4 with dimensions", ok and rd and rd[0]["value"] == "4" and any(c["value"] == "10" for c in cons(sk, "length")), [el, rd])
    await b.js("app.sketcher.cancelTool(); 1")


async def t_dim_tool(b, out):
    # an untyped circle, then the dimension tool with the Tab radius / diameter toggle
    await b.js("app.sketcher.setTool('circle'); 1")
    await click_uv(b, -45, 20)
    await click_uv(b, -39, 20)
    await settle(b)
    sk = await b.js(SK)
    cid = [e for e in sk["entities"] if e["type"] == "circle" and not e.get("construction")][-1]["id"]
    await b.js("app.sketcher.setTool('dimension'); 1")
    await click_uv(b, -45, 26)
    await move_uv(b, -35, 30)
    pv = await b.js("(() => { const el = document.getElementById('sk-dim-preview'); return el && el.style.display !== 'none' ? [el.textContent, el.getBoundingClientRect().left + el.getBoundingClientRect().width / 2, el.getBoundingClientRect().top + el.getBoundingClientRect().height / 2] : null; })()")
    cur = await uv(b, -35, 30)
    check("dimension tool: the value label follows the cursor before placing", pv and pv[0].startswith("⌀") and math.hypot(pv[1] - cur[0], pv[2] - cur[1]) < 4, [pv, cur])
    await press(b, "Tab")
    await move_uv(b, -34, 31)
    pv2 = await b.js("document.getElementById('sk-dim-preview').textContent")
    check("dimension tool: Tab switches the circle to a radius", pv2.startswith("R"), pv2)
    await b.shot(os.path.join(out, "hud_dimtool.png"))
    await click_uv(b, -34, 31, 0.6)
    await press(b, "Enter")
    await settle(b)
    sk = await b.js(SK)
    check("dimension tool: radius dimension placed on the circle", any(c["e"] == cid for c in cons(sk, "radius")), cons(sk, "radius"))
    # angle between two free lines
    await b.js("app.sketcher.setTool('line'); 1")
    await click_uv(b, 20, -12)
    await click_uv(b, 45, -12)
    await press(b, "Escape")
    await click_uv(b, 20, -5)
    await click_uv(b, 40, 5)
    await press(b, "Escape")
    await settle(b)
    n0 = len(cons(await b.js(SK), "angle"))
    await b.js("app.sketcher.setTool('dimension'); 1")
    await click_uv(b, 32, -12)
    await click_uv(b, 36, 3)
    await move_uv(b, 50, -4)
    await click_uv(b, 50, -4, 0.6)
    await press(b, "Enter")
    await settle(b)
    sk = await b.js(SK)
    check("dimension tool: angle dimension between two lines", len(cons(sk, "angle")) == n0 + 1, cons(sk, "angle"))
    await b.shot(os.path.join(out, "hud_angle.png"))
    await b.js("app.sketcher.cancelTool(); 1")


async def t_finish(b, out, min_entities=8):
    await b.shot(os.path.join(out, "hud_final.png"))
    await b.js("app.finishSketch(); 1")
    await asyncio.sleep(3)
    st = await b.js("(() => { const f = app.project.features.filter((x) => x.type === 'sketch').pop(); const s = app.payload.features.find((x) => x.id === f.id); return [f.id, s && s.status, app.sketcher.active, f.entities.length]; })()")
    check("finish: sketch saved and builds ok", st[1] in ("ok", "warning") and not st[2] and st[3] >= min_entities, st)


async def t_yz(b, out):
    await b.js("app.createSketchOn('YZ'); 1")
    await asyncio.sleep(2.5)
    await settle(b)
    await b.js("app.sketcher.setTool('line'); 1")
    await click_uv(b, 5, 5)
    await move_uv(b, 5, 25)
    await press(b, "3")
    await asyncio.sleep(0.25)
    await ins(b, "0")
    await press(b, "Tab")
    await ins(b, "60")
    bx = await boxes(b)
    check("YZ sketch: boxes shown and locked", len(bx) == 2 and all(x["vis"] and x["locked"] for x in bx), bx)
    await b.shot(os.path.join(out, "hud_yz.png"))
    await press(b, "Enter")
    await settle(b)
    await press(b, "Escape")
    await settle(b)
    sk = await b.js(SK)
    ln = [e for e in sk["entities"] if e["type"] == "line"]
    ok = len(ln) == 1
    if ok:
        A, B = sk["points"][ln[0]["p1"]], sk["points"][ln[0]["p2"]]
        ok = near([B[0] - A[0], B[1] - A[1]], [15, 30 * math.sin(math.radians(60))], 1e-3)
    check("YZ sketch: 30 mm at 60 deg towards the cursor", ok, [sk["points"], ln])
    await t_finish(b, out, 1)


async def run(b, out):
    await new_sketch(b)
    check("sketch mode active", await b.js("app.sketcher.active && app.tab === 'sketch'"))
    await t_line_typed(b, out)
    await t_escape(b, out)
    await t_rect_expr(b, out)
    await t_circle(b, out)
    await t_arc_center(b, out)
    await t_polygon_slot(b, out)
    await t_rect3_ellipse(b, out)
    await t_dim_tool(b, out)
    await t_finish(b, out)
    await t_yz(b, out)
    errs = await b.js("JSON.stringify(window.__errs || [])")
    check("no JS exceptions", errs == "[]", errs)


if __name__ == "__main__":
    sb.run = run
    sys.exit(asyncio.run(sb.main(sys.argv[1] if len(sys.argv) > 1 else None)))
