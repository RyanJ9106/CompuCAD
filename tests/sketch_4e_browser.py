"""Browser test for the Stage 4E sketch tools and the Sketch Palette, driven with real mouse / key input:
sketch chamfer (two distances, equal, distance + angle), Break (line at a click, circle at its intersections, undo),
Move / Copy (typed copy, clicked move, Esc cancel), Sketch Scale (dimension scaled), 2-tangent / 3-tangent circles,
tangent line between two circles, trim of a spline and an ellipse, extend of a spline, palette toggles (dimensions /
constraints / points hidden, slice clips the model in front of the sketch, look at), then finish sketch.
    FORGE_URL=http://127.0.0.1:9145/ FORGE_CDP=10145 .venv/Scripts/python tests/sketch_4e_browser.py [out_dir]
Needs a running CompuCAD server (FORGE_URL) and Edge. Opens a scratch project in a temp dir (the user's projects are
not touched). Exit code 0 when every check passes.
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
import sketch_browser as sb  # noqa: E402
from sketch_browser import SK, check, click_uv, cons, move_uv, new_sketch, press, settle, typ, uv  # noqa: E402
from manip_browser import CDP, EDGE, URL, Browser  # noqa: E402

PROJECT = {"format": "cadproj", "version": 1, "name": "sketch 4e test", "units": "mm", "material": "PLA",
           "parameters": {"w": {"expr": "24"}},
           "features": [{"id": "b1", "type": "box", "name": "Box", "size": [40, 30, 10], "position": [-40, -10, -5]}],
           "bodies": {}, "rollback": None}


def lines_of(sk, construction=False):
    return [e for e in sk["entities"] if e["type"] == "line" and bool(e.get("construction")) == construction]


def dist(a, b):
    return math.hypot(a[0] - b[0], a[1] - b[1])


def line_dist(p, a, b):
    d = (b[0] - a[0], b[1] - a[1])
    L = math.hypot(*d)
    return abs((p[0] - a[0]) * d[1] - (p[1] - a[1]) * d[0]) / L


async def info(b):
    return await b.js("(() => { const i = app.sketcher.info || {}; return {ok: i.ok, dof: i.dof, conflicts: i.conflicts || []}; })()")


async def draw_line(b, a, c):
    await b.js("app.sketcher.setTool('line'); 1")
    await click_uv(b, *a)
    await click_uv(b, *c)
    await press(b, "Escape")
    await b.js("app.sketcher.cancelTool(); 1")
    await settle(b, 0.4)


async def typed_rect(b, corner, wh):
    await b.js("app.sketcher.setTool('rect'); 1")
    await click_uv(b, *corner)
    await move_uv(b, corner[0] + 5, corner[1] + 3)
    await typ(b, wh)
    await press(b, "Enter")
    await settle(b, 0.4)
    await b.js("app.sketcher.cancelTool(); 1")


async def typed_circle(b, c, dia):
    await b.js("app.sketcher.setTool('circle'); 1")
    await click_uv(b, *c)
    await move_uv(b, c[0] + 3, c[1])
    await typ(b, dia)
    await press(b, "Enter")
    await settle(b, 0.4)
    await b.js("app.sketcher.cancelTool(); 1")


async def panel(b, key, value):
    """Set a field of the sketch tool panel the way a user edit does (input / change event)."""
    return await b.js(f"""(() => {{ const i = document.querySelector('#sk-tool-panel [data-k="{key}"]'); if (!i) return false;
        if (i.type === 'checkbox') {{ i.checked = {json.dumps(bool(value))}; i.dispatchEvent(new Event('change')); }}
        else if (i.tagName === 'SELECT') {{ i.value = {json.dumps(value)}; i.dispatchEvent(new Event('change')); }}
        else {{ i.value = {json.dumps(str(value))}; i.dispatchEvent(new Event('input')); }} return true; }})()""")


async def click_el(b, selector):
    r = await b.js(f"(() => {{ const e = document.querySelector({json.dumps(selector)}); if (!e) return null; const r = e.getBoundingClientRect(); return [r.left + r.width / 2, r.top + r.height / 2]; }})()")
    if r:
        await b.click(*r)
        await asyncio.sleep(0.3)
    return r


# ------------------------------------------------------------------------------------------------ tests
async def t_chamfer(b, out):
    await typed_rect(b, (5, 5), "20,10")
    sk0 = await b.js(SK)
    i0 = await info(b)
    await b.js("app.sketcher.setTool('sk_chamfer'); 1")
    check("chamfer: option panel opens", await b.js("!!document.querySelector('#sk-tool-panel')"))
    await panel(b, "type", "two")
    await panel(b, "d1", "3")
    await panel(b, "d2", "2")
    await click_uv(b, 25, 15)
    await settle(b)
    sk = await b.js(SK)
    i1 = await info(b)
    new = [e for e in lines_of(sk) if e["id"] not in {x["id"] for x in sk0["entities"]}]
    lens = [c for c in cons(sk, "length") if c not in cons(sk0, "length")]
    check("chamfer (two distances): one new line + two new dimensions", len(new) == 1 and sorted(c["value"] for c in lens) == ["2", "3"], [new, lens])
    if new:
        a, c = sk["points"][new[0]["p1"]], sk["points"][new[0]["p2"]]
        check("chamfer: setbacks 3 and 2 from the corner (chamfer length sqrt(13))", abs(dist(a, c) - math.sqrt(13)) < 1e-3, [a, c])
    check("chamfer: sketch solves, DOF unchanged or lower", i1["ok"] and i1["dof"] <= i0["dof"], [i0, i1])
    # equal distance at another corner (two picked lines), distance + angle at a third
    await panel(b, "type", "equal")
    await panel(b, "d1", "2")
    n_eq = len(cons(sk, "equal"))
    await click_uv(b, 5, 15)
    await settle(b)
    sk2 = await b.js(SK)
    check("chamfer (equal): one more line, one dimension + equal", len(lines_of(sk2)) == len(lines_of(sk)) + 1 and len(cons(sk2, "equal")) == n_eq + 1
          and len(cons(sk2, "length")) == len(cons(sk, "length")) + 1)
    await panel(b, "type", "angle")
    await panel(b, "d1", "2")
    await panel(b, "angle", "30")
    await click_uv(b, 25, 5)
    await settle(b)
    sk3 = await b.js(SK)
    i3 = await info(b)
    check("chamfer (distance + angle): angle dimension 30 added, solves", any(c["value"] == "30" for c in cons(sk3, "angle")) and i3["ok"]
          and len(lines_of(sk3)) == len(lines_of(sk2)) + 1, i3)
    # the old corners stay as construction corners: the rectangle keeps its 20 x 10 size
    pts = [sk3["points"][p] for p in sk0["points"]]
    check("chamfer: rectangle corners unchanged (virtual corners)", all(dist(p, sk0["points"][k]) < 1e-3 for p, k in zip(pts, sk0["points"])))
    await press(b, "Escape")
    check("chamfer: Esc closes the tool and its panel", await b.js("app.sketcher.tool === null && !document.querySelector('#sk-tool-panel')"))
    await b.shot(os.path.join(out, "sk4e_chamfer.png"))


async def t_break(b, out):
    await draw_line(b, (-60, -35), (-30, -35))
    sk0 = await b.js(SK)
    n0 = len(sk0["entities"])
    await b.js("app.sketcher.setTool('break'); 1")
    await click_uv(b, -40, -35)
    await settle(b)
    sk = await b.js(SK)
    ls = [e for e in lines_of(sk) if min(sk["points"][e["p1"]][1], sk["points"][e["p2"]][1]) < -34]
    shared = len(ls) == 2 and len({ls[0]["p1"], ls[0]["p2"]} & {ls[1]["p1"], ls[1]["p2"]}) == 1
    check("break: a lone line is split at the click into two lines sharing a point", len(sk["entities"]) == n0 + 1 and shared, ls)
    sp = None
    if shared:
        sp = ({ls[0]["p1"], ls[0]["p2"]} & {ls[1]["p1"], ls[1]["p2"]}).pop()
        check("break: split point at the click", abs(sk["points"][sp][0] + 40) < 0.5, sk["points"][sp])
    # undo / redo
    await b.js("app.undo(); 1")
    await settle(b, 0.4)
    check("break: undo restores the single line", len((await b.js(SK))["entities"]) == n0)
    await b.js("app.redo(); 1")
    await settle(b, 0.4)
    # a circle crossed by a line breaks into two arcs at the intersections
    await b.js("app.sketcher.cancelTool(); 1")
    await typed_circle(b, (-45, -15), "10")
    await draw_line(b, (-55, -15), (-35.5, -15))
    await b.js("app.sketcher.setTool('break'); 1")
    await click_uv(b, -45, -10)
    await settle(b)
    sk = await b.js(SK)
    arcs = [e for e in sk["entities"] if e["type"] == "arc"]
    i = await info(b)
    check("break: circle crossed by a line -> two arcs sharing the intersection points", len(arcs) == 2 and
          {arcs[0]["p1"], arcs[0]["p2"]} == {arcs[1]["p1"], arcs[1]["p2"]} and i["ok"], [arcs, i])
    await b.js("app.sketcher.cancelTool(); 1")


async def t_move_copy(b, out):
    await typed_rect(b, (40, -45), "10,6")
    sk = await b.js(SK)
    rect = [e for e in lines_of(sk) if all(sk["points"][e[k]][0] >= 39.9 and sk["points"][e[k]][1] <= -38.9 for k in ("p1", "p2"))]
    ids = [e["id"] for e in rect]
    n_lines, n_len, n_h = len(lines_of(sk)), len(cons(sk, "length")), len(cons(sk, "horizontal"))
    await b.js(f"app.sketcher.sel = {json.dumps([{'type': 'entity', 'id': i} for i in ids])}; app.sketcher.setTool('sk_move'); 1")
    await asyncio.sleep(0.3)
    check("move: panel opens straight away with a pre-selection", await b.js("!!document.querySelector('#sk-tool-panel [data-k=dx]')"))
    await panel(b, "dy", "10")
    await panel(b, "copy", True)
    await b.js("document.activeElement && document.activeElement.blur(); 1")
    await press(b, "Enter")
    await settle(b)
    sk2 = await b.js(SK)
    check("copy: four more lines (count doubled), the originals stay", len(rect) == 4 and len(lines_of(sk2)) == n_lines + 4
          and all(sk2["points"][e["p1"]] == sk["points"][e["p1"]] for e in rect), [len(rect), n_lines, len(lines_of(sk2))])
    check("copy: constraints between the copied lines copied (H/V + both dimensions)", len(cons(sk2, "length")) == n_len + 2 and len(cons(sk2, "horizontal")) == n_h + 2)
    copies = [s["id"] for s in await b.js("app.sketcher.sel")]
    ys = sorted({round(sk2["points"][p][1], 3) for e in sk2["entities"] if e["id"] in copies for p in (e["p1"], e["p2"])})
    check("copy: copies 10 mm higher", ys == [-35.0, -29.0], ys)
    # move the copy with the mouse: base point then target point
    await b.js("app.sketcher.setTool('sk_move'); 1")
    await asyncio.sleep(0.3)
    await click_uv(b, 40, -35)
    await click_uv(b, 55, -35)
    vals = await b.js("[document.querySelector('#sk-tool-panel [data-k=dx]').value, document.querySelector('#sk-tool-panel [data-k=dy]').value]")
    check("move: clicked base (snapped corner) / target (H inference) fill dX / dY", abs(float(vals[0]) - 15) < 0.25 and vals[1] == "0", vals)
    await press(b, "Enter")
    await settle(b)
    sk3 = await b.js(SK)
    xs = sorted({round(sk3["points"][p][0], 3) for e in sk3["entities"] if e["id"] in copies for p in (e["p1"], e["p2"])})
    i = await info(b)
    check("move: the copy moved ~15 mm right, constraints kept, sketch ok", len(xs) == 2 and abs(xs[0] - 55) < 0.25 and abs(xs[1] - xs[0] - 10) < 1e-6
          and len(cons(sk3, "length")) == n_len + 2 and i["ok"], [xs, i])
    # Esc cancels a move without changes
    await b.js(f"app.sketcher.sel = {json.dumps([{'type': 'entity', 'id': i} for i in ids])}; app.sketcher.setTool('sk_move'); 1")
    await asyncio.sleep(0.3)
    await panel(b, "dx", "7")
    await press(b, "Escape")
    await settle(b, 0.3)
    sk4 = await b.js(SK)
    check("move: Esc cancels (nothing moved, panel closed)", sk4["points"] == sk3["points"] and await b.js("!document.querySelector('#sk-tool-panel')"))
    await b.shot(os.path.join(out, "sk4e_move.png"))


async def t_scale(b, out):
    await typed_circle(b, (60, 25), "8")
    sk = await b.js(SK)
    circ = [e for e in sk["entities"] if e["type"] == "circle" and abs(sk["points"][e["c"]][0] - 60) < 0.01]
    if not circ:
        check("scale: circle drawn", False)
        return
    cid = circ[0]["id"]
    await b.js(f"app.sketcher.sel = [{{type: 'entity', id: '{cid}'}}]; app.sketcher.setTool('sk_scale'); 1")
    await asyncio.sleep(0.3)
    await click_uv(b, 60, 25)        # base point: the centre
    await panel(b, "k", "2")
    await b.js("document.activeElement && document.activeElement.blur(); 1")
    await press(b, "Enter")
    await settle(b)
    sk2 = await b.js(SK)
    e = next(x for x in sk2["entities"] if x["id"] == cid)
    d = [c for c in cons(sk2, "diameter") if c["e"] == cid]
    check("scale x2 about the centre: r 4 -> 8, diameter dimension 8 -> 16, centre kept",
          abs(e["r"] - 8) < 1e-6 and d and d[0]["value"] == "16" and dist(sk2["points"][e["c"]], [60, 25]) < 1e-3, [e, d])


async def t_tangent(b, out):
    # 2-tangent circle in the corner of two lines, typed radius
    await draw_line(b, (-60, 15), (-30, 15))
    await draw_line(b, (-60, 15.0), (-60, 42))
    sk = await b.js(SK)
    await b.js("app.sketcher.setTool('circle_2tan'); 1")
    await click_uv(b, -45, 15)
    await click_uv(b, -60, 30)
    await move_uv(b, -54, 21)
    await typ(b, "4")
    await press(b, "Enter")
    await settle(b)
    sk2 = await b.js(SK)
    new = [e for e in sk2["entities"] if e["type"] == "circle" and e["id"] not in {x["id"] for x in sk["entities"]}]
    ok = False
    if new:
        c = sk2["points"][new[0]["c"]]
        ok = abs(new[0]["r"] - 4) < 1e-4 and abs(c[1] - 19) < 1e-3 and abs(c[0] + 56) < 1e-3
    check("2-tangent circle: r = 4 tangent to both lines, radius dimension + 2 tangents", ok and len(cons(sk2, "tangent")) == len(cons(sk, "tangent")) + 2
          and any(k["e"] == new[0]["id"] for k in cons(sk2, "radius")), new)
    await b.js("app.sketcher.cancelTool(); 1")
    # 3-tangent circle: incircle of a triangle
    sk0 = await b.js(SK)
    await b.js("app.sketcher.setTool('line'); 1")
    for p in [(-15, 25), (5, 25), (-5, 42), (-15, 25)]:
        await click_uv(b, *p)
    await press(b, "Escape")
    await b.js("app.sketcher.cancelTool(); 1")
    await settle(b, 0.4)
    sk = await b.js(SK)
    await b.js("app.sketcher.setTool('circle_3tan'); 1")
    await click_uv(b, -5, 25)
    await click_uv(b, 0, 33.5)
    await click_uv(b, -10, 33.5)
    await move_uv(b, -5, 30)
    await click_uv(b, -5, 30)
    await settle(b)
    sk2 = await b.js(SK)
    new = [e for e in sk2["entities"] if e["type"] == "circle" and e["id"] not in {x["id"] for x in sk["entities"]}]
    ok = False
    if new:
        c, r = sk2["points"][new[0]["c"]], new[0]["r"]
        P = [sk2["points"][e["p1"]] for e in lines_of(sk2) if e["id"] not in {x["id"] for x in sk0["entities"]}] or [[-15, 25], [5, 25], [-5, 42]]
        tri = P if len(P) == 3 else [(-15, 25), (5, 25), (-5, 42)]   # the triangle as drawn (snaps can move a corner slightly)
        ok = all(abs(line_dist(c, tri[i], tri[(i + 1) % 3]) - r) < 1e-3 for i in range(3)) and c[1] > 25 and c[1] < 42
    check("3-tangent circle: the incircle, three tangent constraints", ok and len(cons(sk2, "tangent")) == len(cons(sk, "tangent")) + 3, new)
    await b.js("app.sketcher.cancelTool(); 1")
    # tangent line between two circles (upper external tangent)
    await typed_circle(b, (25, 38), "10")
    await typed_circle(b, (41, 38), "6")
    sk = await b.js(SK)
    await b.js("app.sketcher.setTool('line_tangent'); 1")
    await click_uv(b, 25, 43)
    await click_uv(b, 41, 41)
    await settle(b)
    sk2 = await b.js(SK)
    new = [e for e in lines_of(sk2) if e["id"] not in {x["id"] for x in sk["entities"]}]
    i = await info(b)
    ok = False
    if new:
        a, c = sk2["points"][new[0]["p1"]], sk2["points"][new[0]["p2"]]
        ok = abs(line_dist([25, 38], a, c) - 5) < 1e-3 and abs(line_dist([41, 38], a, c) - 3) < 1e-3 and min(a[1], c[1]) > 39
    check("tangent line: touches both circles on the clicked (upper) side, 2 tangent + 2 point-on-circle", ok and i["ok"]
          and len(cons(sk2, "tangent")) == len(cons(sk, "tangent")) + 2, [new, i])
    await b.js("app.sketcher.cancelTool(); 1")
    await b.shot(os.path.join(out, "sk4e_tangent.png"))


async def t_spline_ellipse(b, out):
    await b.js("app.sketcher.setTool('spline'); 1")
    for p in [(5, -15), (11, -8), (17, -15), (23, -8)]:
        await click_uv(b, *p)
    await press(b, "Enter")
    await settle(b, 0.4)
    await b.js("app.sketcher.cancelTool(); 1")
    await draw_line(b, (14, -22), (14, -3))
    await draw_line(b, (30, -22), (30, 4))
    sk = await b.js(SK)
    spl = [e for e in sk["entities"] if e["type"] == "spline"]
    if len(spl) != 1:
        check("spline drawn", False, spl)
        return
    sid = spl[0]["id"]
    await b.js("app.sketcher.setTool('trim'); 1")
    on = await b.js(f"app.sketcher._cparam(app.sketcher.E('{sid}')).at(0.45)")   # on the spline between its first two fit points
    await click_uv(b, *on)
    await settle(b)
    sk2 = await b.js(SK)
    s2 = next((e for e in sk2["entities"] if e["id"] == sid), None)
    ok = s2 and abs(sk2["points"][s2["pts"][0]][0] - 14) < 1e-3 and dist(sk2["points"][s2["pts"][-1]], [23, -8]) < 1e-6
    check("trim spline: the part left of the cutting line is removed, the new end lies on the line", bool(ok), s2 and [sk2["points"][p] for p in s2["pts"]])
    check("trim spline: new end held on the line (pointOnLine)", bool(s2) and any(c["p"] == s2["pts"][0] for c in cons(sk2, "pointOnLine")))
    await b.js("app.sketcher.cancelTool(); app.sketcher.setTool('extend'); 1")
    await click_uv(b, 23, -8)
    await settle(b)
    sk3 = await b.js(SK)
    s3 = next((e for e in sk3["entities"] if e["id"] == sid), None)
    check("extend spline: the free end reaches the line x = 30", bool(s3) and abs(sk3["points"][s3["pts"][-1]][0] - 30) < 1e-3, s3 and sk3["points"][s3["pts"][-1]])
    await b.js("app.sketcher.cancelTool(); 1")
    # ellipse crossed by a line: trimming the cap turns it into a spline ending on the line
    await b.js("app.sketcher.setTool('ellipse'); 1")
    await click_uv(b, -10, -42)
    await click_uv(b, 0, -42)
    await click_uv(b, -10, -38)
    await settle(b, 0.4)
    await b.js("app.sketcher.cancelTool(); 1")
    await draw_line(b, (-20, -39), (2, -39))
    sk = await b.js(SK)
    el = [e for e in sk["entities"] if e["type"] == "ellipse"]
    if not el:
        check("ellipse drawn", False)
        return
    await b.js("app.sketcher.setTool('trim'); 1")
    await click_uv(b, -10, -38)     # the top of the ellipse, above the cutting line
    await settle(b)
    sk2 = await b.js(SK)
    e2 = next((e for e in sk2["entities"] if e["id"] == el[0]["id"]), None)
    i = await info(b)
    ends = e2 and [sk2["points"][e2["pts"][0]], sk2["points"][e2["pts"][-1]]]
    check("trim ellipse: the cap above the line is removed; the rest is a spline ending on the line",
          bool(e2) and e2["type"] == "spline" and all(abs(p[1] + 39) < 1e-3 for p in ends) and i["ok"], [ends, i])
    await b.js("app.sketcher.cancelTool(); 1")
    await b.shot(os.path.join(out, "sk4e_spline.png"))


async def t_palette(b, out):
    check("palette: shown while sketching", await b.js("!!document.querySelector('#sk-palette')"))
    vis = "(sel) => [...document.querySelectorAll(sel)].filter((e) => getComputedStyle(e).display !== 'none').length"
    n_dims = await b.js(f"({vis})('#labels .dim')")
    n_gl = await b.js(f"({vis})('#labels .glyph')")
    await click_el(b, "#sk-palette input[data-pal=dims]")
    await click_el(b, "#sk-palette input[data-pal=glyphs]")
    nd, ng = await b.js(f"[({vis})('#labels .dim'), ({vis})('#labels .glyph')]")
    check("palette: dimensions and constraint glyphs hidden", n_dims > 0 and n_gl > 0 and nd == 0 and ng == 0, [n_dims, n_gl, nd, ng])
    prefs = await b.js("JSON.parse(localStorage.getItem('compucad.prefs')).skPal")
    check("palette: toggles persisted in prefs", prefs.get("dims") is False and prefs.get("glyphs") is False, prefs)
    await click_el(b, "#sk-palette input[data-pal=points]")
    await b.shot(os.path.join(out, "sk4e_palette_hidden.png"))
    await click_el(b, "#sk-palette input[data-pal=dims]")
    await click_el(b, "#sk-palette input[data-pal=glyphs]")
    await click_el(b, "#sk-palette input[data-pal=points]")
    nd, ng = await b.js(f"[({vis})('#labels .dim'), ({vis})('#labels .glyph')]")
    check("palette: shown again", nd == n_dims and ng == n_gl, [nd, ng])
    # slice: the bodies get a clipping plane that removes what is in front of the sketch plane (+Z for an XY sketch)
    await click_el(b, "#sk-palette input[data-pal=slice]")
    sl = await b.js("""(() => { const V = app.viewer, p = V.sectionPlane; if (!p) return null; const THREE_ = p.normal.constructor;
        const b = [...V.bodies.values()][0]; return { front: p.distanceToPoint(new THREE_(0, 0, 3)), back: p.distanceToPoint(new THREE_(0, 0, -3)),
        clip: b ? b.mesh.material.clippingPlanes.length : -1 }; })()""")
    check("slice: clipping plane on the body, front (z > 0) clipped, back kept", bool(sl) and sl["front"] < 0 and sl["back"] > 0 and sl["clip"] == 1, sl)
    await b.js("app.viewer.animateTo(new app.viewer.camera.position.constructor(1, -1, 1).normalize(), new app.viewer.camera.position.constructor(0, 0, 1), new app.viewer.camera.position.constructor(0, 0, 0), 200); 1")
    await asyncio.sleep(1.2)
    await b.shot(os.path.join(out, "sk4e_slice.png"))
    await click_el(b, "#sk-palette button[data-pal=look]")
    await asyncio.sleep(1.2)
    d = await b.js("(() => { const v = new app.viewer.camera.position.constructor(); app.viewer.camera.getWorldDirection(v); return [v.x, v.y, v.z]; })()")
    check("look at: camera looks straight down the sketch normal", d[2] < -0.999, d)
    await click_el(b, "#sk-palette input[data-pal=slice]")
    check("slice off: clipping removed", await b.js("!app.viewer.sectionPlane"))
    await click_el(b, "#sk-palette input[data-pal=slice]")   # leave it on: finishing the sketch must clear it


async def t_finish(b, out):
    await b.shot(os.path.join(out, "sk4e_final.png"))
    await b.js("app.finishSketch(); 1")
    await asyncio.sleep(3)
    st = await b.js("(() => { const f = app.project.features.find((x) => x.type === 'sketch'); const s = app.payload.features.find((x) => x.id === f.id); return [f.id, s && s.status, s && s.message, app.sketcher.active]; })()")
    check("finish: sketch saved and builds ok, sketcher closed", st[1] in ("ok", "warning") and not st[3], st)
    check("finish: slice cleared and palette removed", await b.js("!app.viewer.sectionPlane && !document.querySelector('#sk-palette')"))
    errs = await b.js("JSON.stringify(window.__errs || [])")
    check("no JS exceptions", errs == "[]", errs)


async def run(b, out):
    await new_sketch(b)
    check("sketch mode active", await b.js("app.sketcher.active && app.tab === 'sketch'"))
    icons = await b.js("['sk_chamfer'].map((t) => !!document.querySelector(`.tbtn[data-tool=${t}]`)).concat(['break', 'sk_move', 'sk_scale'].map((t) => [...document.querySelectorAll('.tbtn.more[data-more]')].some((m) => m.dataset.more.split(' ').includes(t))))")
    check("toolbar: chamfer button, break / move / scale in the MODIFY menu", all(icons), icons)
    over = await b.js("(() => { const g = document.getElementById('tool-groups'); return g.scrollWidth - g.clientWidth; })()")
    check("toolbar: the sketch toolbar fits a 1500 px window", over <= 0, over)
    await t_chamfer(b, out)
    await t_break(b, out)
    await t_move_copy(b, out)
    await t_scale(b, out)
    await t_tangent(b, out)
    await t_spline_ellipse(b, out)
    await t_palette(b, out)
    await t_finish(b, out)


async def main(out):
    tmp = tempfile.mkdtemp()
    out = out or tmp
    os.makedirs(out, exist_ok=True)
    proj = os.path.join(tmp, "sketch_4e.cadproj.json")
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
    print("PASSED" if not sb.FAILS else f"FAILED: {len(sb.FAILS)} check(s)")
    return 1 if sb.FAILS else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main(sys.argv[1] if len(sys.argv) > 1 else None)))
