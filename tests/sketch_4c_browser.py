"""Browser test for Stage 4C of the sketcher (real mouse / keys via CDP): refused redundant constraint, driven
dimension prompt, window / crossing box selection (+ Shift adds), whole-entity drag of an arc / spline / ellipse,
"show under-constrained" toggle on the DOF status.
    FORGE_URL=http://127.0.0.1:9143/ FORGE_CDP=10143 .venv/Scripts/python tests/sketch_4c_browser.py [out_dir]
Needs a running CompuCAD server (FORGE_URL) and Edge. Uses tests/sketch_browser.py's harness (scratch project in a
temp dir; the user's projects are not touched). Exit code 0 when every check passes.
"""
import asyncio
import json
import math
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import sketch_browser as SB  # noqa: E402
from sketch_browser import SK, check, click_uv, new_sketch, press, settle, uv  # noqa: E402

SHIFT = 8


async def load(b, points, entities, constraints):
    """Replace the open sketch's content (as if drawn) and solve."""
    await b.js(f"(() => {{ const f = app.sketchFeature; f.points = {json.dumps(points)}; f.entities = {json.dumps(entities)};"
               f" f.constraints = {json.dumps(constraints)}; app.sketcher.sel = []; app.sketcher.solve(); return 1; }})()")
    await settle(b)


async def toasts(b):
    return await b.js("[...document.querySelectorAll('#toasts .toast')].map((t) => t.textContent)")


async def t_redundant(b, out):
    # a fixed horizontal line: adding Horizontal must be refused, the sketch stays ok
    await load(b, {"pa": [10, 10], "pb": [30, 10]}, [{"id": "l1", "type": "line", "p1": "pa", "p2": "pb"}],
               [{"id": "k1", "type": "fix", "p": "pa"}, {"id": "k2", "type": "fix", "p": "pb"}])
    await click_uv(b, 20, 10)
    sel = await b.js("app.sketcher.sel.map((s) => s.id)")
    check("redundant: the line is selected", sel == ["l1"], sel)
    await b.js("app.sketcher.setTool('horizontal'); 1")
    await asyncio.sleep(0.8)
    await settle(b)
    sk = await b.js(SK)
    info = await b.js("({ok: app.sketcher.info.ok, dof: app.sketcher.info.dof})")
    check("redundant: horizontal on a fixed horizontal line is refused", not SB.cons(sk, "horizontal"), sk["constraints"])
    check("redundant: sketch stays ok (dof 0)", info["ok"] and info["dof"] == 0, info)
    ts = await toasts(b)
    check("redundant: toast says it would over-constrain", any("over-constrain" in t for t in ts), ts)
    # a free slanted line takes a horizontal constraint
    await load(b, {"pa": [10, 10], "pb": [30, 14]}, [{"id": "l1", "type": "line", "p1": "pa", "p2": "pb"}],
               [{"id": "k1", "type": "fix", "p": "pa"}])
    await click_uv(b, 20, 12)
    await b.js("app.sketcher.setTool('horizontal'); 1")
    await asyncio.sleep(0.8)
    await settle(b)
    sk = await b.js(SK)
    check("constraint that fits: horizontal on a free line is added and solved",
          len(SB.cons(sk, "horizontal")) == 1 and abs(sk["points"]["pb"][1] - 10) < 1e-6, sk["constraints"])
    await b.shot(os.path.join(out, "4c_redundant.png"))


async def t_driven(b, out):
    # fully constrained line (fixed ends): a length dimension conflicts -> prompt -> driven dimension "(20)"
    await load(b, {"pa": [10, 10], "pb": [30, 10]}, [{"id": "l1", "type": "line", "p1": "pa", "p2": "pb"}],
               [{"id": "k1", "type": "fix", "p": "pa"}, {"id": "k2", "type": "fix", "p": "pb"}])
    await b.js("app.sketcher.setTool('dimension'); 1")
    await click_uv(b, 20, 10)
    await click_uv(b, 20, 4, 1.2)
    modal = await b.js("(() => { const w = document.getElementById('modal-wrap'); return [!w.classList.contains('hidden'), w.textContent]; })()")
    check("driven: prompt offers a driven (reference) dimension", modal[0] and "over-constrain" in modal[1] and "driven" in modal[1], modal)
    typein = await b.js("!document.getElementById('typein').classList.contains('hidden')")
    check("driven: no value box while the prompt is open", not typein)
    await b.shot(os.path.join(out, "4c_driven_prompt.png"))
    await b.js("[...document.querySelectorAll('#modal .m-foot button')].find((x) => /driven/i.test(x.textContent)).click(); 1")
    await asyncio.sleep(0.5)
    await settle(b)
    await b.js("app.sketcher.cancelTool(); app.sketcher.render(); 1")
    await asyncio.sleep(0.3)
    sk = await b.js(SK)
    dims = SB.cons(sk, "length")
    check("driven: the dimension is stored with driven: true", len(dims) == 1 and dims[0].get("driven") is True, dims)
    info = await b.js("({ok: app.sketcher.info.ok, dof: app.sketcher.info.dof, conflicts: app.sketcher.info.conflicts})")
    check("driven: sketch stays ok", info["ok"] and info["dof"] == 0 and not info["conflicts"], info)
    label = await b.js("[...document.querySelectorAll('.dim')].filter((d) => d.style.display !== 'none').map((d) => [d.textContent, d.className])")
    check("driven: label shows the measured value in parentheses", any(t == "(20)" and "driven" in c for t, c in label), label)
    await b.shot(os.path.join(out, "4c_driven.png"))
    # Cancel leaves the sketch as it was
    await b.js("app.sketcher.setTool('dimension'); 1")
    await click_uv(b, 10, 10)
    await click_uv(b, 30, 10)
    await click_uv(b, 20, 16, 1.2)
    await b.js("[...document.querySelectorAll('#modal .m-foot button')].find((x) => x.textContent === 'Cancel').click(); 1")
    await asyncio.sleep(0.4)
    await b.js("app.sketcher.cancelTool(); 1")
    sk = await b.js(SK)
    check("driven: Cancel adds nothing", len([c for c in sk["constraints"] if c["type"] in SB_DIMS]) == 1, sk["constraints"])
    # a dimension that fits is still a normal driving one (free line end)
    await load(b, {"pa": [10, 10], "pb": [30, 14]}, [{"id": "l1", "type": "line", "p1": "pa", "p2": "pb"}],
               [{"id": "k1", "type": "fix", "p": "pa"}])
    await b.js("app.sketcher.setTool('dimension'); 1")
    await click_uv(b, 20, 12)
    await click_uv(b, 18, 20, 1.0)
    typein = await b.js("!document.getElementById('typein').classList.contains('hidden')")
    check("dimension that fits: value box opens (driving dimension)", typein)
    await press(b, "Enter")
    await b.js("app.sketcher.cancelTool(); 1")
    await settle(b)
    sk = await b.js(SK)
    d = [c for c in sk["constraints"] if c["type"] in SB_DIMS]
    check("dimension that fits: not driven", len(d) == 1 and not d[0].get("driven"), d)


SB_DIMS = {"distance", "hdistance", "vdistance", "length", "radius", "diameter", "angle"}


def rect(prefix, u0, v0, w, h):
    ids = [f"{prefix}{k}" for k in range(4)]
    pts = dict(zip(ids, [[u0, v0], [u0 + w, v0], [u0 + w, v0 + h], [u0, v0 + h]]))
    ents = [{"id": f"{prefix}l{k}", "type": "line", "p1": ids[k], "p2": ids[(k + 1) % 4]} for k in range(4)]
    return pts, ents


async def t_box(b, out):
    pa, ea = rect("a", 10, 10, 20, 10)        # rectangle A: 10..30 x 10..20
    pts = {**pa, "q1": [40, 0], "q2": [40, 30], "c0": [60, 15], "r1": [-20, 10], "r2": [-5, 20]}
    ents = ea + [{"id": "lv", "type": "line", "p1": "q1", "p2": "q2"},      # vertical line at u = 40
                 {"id": "ci", "type": "circle", "c": "c0", "r": 5},          # circle 55..65
                 {"id": "lr", "type": "line", "p1": "r1", "p2": "r2"}]
    await load(b, pts, ents, [])
    sel = lambda: b.js("app.sketcher.sel.map((s) => s.type[0] + ':' + s.id).sort()")  # noqa: E731
    # window (left -> right) around rectangle A and the lower half of lv: only A (lv is not entirely inside)
    s0, s1 = await uv(b, 5, 25), await uv(b, 45, 5)
    await b.drag(s0[0], s0[1], s1[0], s1[1])
    await asyncio.sleep(0.3)
    got = await sel()
    want = sorted([f"p:a{k}" for k in range(4)] + [f"e:al{k}" for k in range(4)] + ["p:q1"] * 0)
    check("window: exactly rectangle A's lines and points", got == want, got)
    await b.shot(os.path.join(out, "4c_window.png"))
    # crossing (right -> left) through lv and the circle, not touching A: lv + circle, no points (all outside)
    s0, s1 = await uv(b, 58, 12), await uv(b, 36, 18)
    await b.drag(s0[0], s0[1], s1[0], s1[1], n=6)
    await asyncio.sleep(0.15)
    mode = None
    got = await sel()
    check("crossing: exactly the line and the circle it touches", got == ["e:ci", "e:lv"], got)
    # crossing box drawn while dragging is dashed (check the mode on a live drag)
    a, c = await uv(b, 58, 12), await uv(b, 36, 18)
    await b.mouse("mouseMoved", *a)
    await b.mouse("mousePressed", *a, "left", 1)
    await b.mouse("mouseMoved", *c, "left", 1)
    await asyncio.sleep(0.2)
    mode = await b.js("(() => { const e = document.getElementById('sketch-box'); return e && e.dataset.mode; })()")
    await b.shot(os.path.join(out, "4c_crossing.png"))
    await b.mouse("mouseReleased", *c, "left", 0)
    await asyncio.sleep(0.3)
    check("crossing: the box is drawn in crossing mode while dragging", mode == "crossing", mode)
    box_gone = await b.js("!document.getElementById('sketch-box')")
    check("box: removed after release", box_gone)
    # Shift + window adds lr to the selection
    s0, s1 = await uv(b, -25, 25), await uv(b, 0, 5)
    await b.drag(s0[0], s0[1], s1[0], s1[1], mods=SHIFT)
    await asyncio.sleep(0.3)
    got = await sel()
    check("Shift + window adds to the selection", got == ["e:ci", "e:lr", "e:lv", "p:r1", "p:r2"], got)
    # a click on empty space clears it; dragging a point still drags (no box)
    await click_uv(b, 0, -20)
    check("click on empty space clears the selection", await sel() == [])
    sk = await b.js(SK)
    p0 = sk["points"]["r2"]
    a, c = await uv(b, *p0), await uv(b, p0[0] + 6, p0[1] + 4)
    await b.drag(a[0], a[1], c[0], c[1], n=8)
    await settle(b)
    sk = await b.js(SK)
    p1 = sk["points"]["r2"]
    check("point drag still works (no box)", math.dist(p1, [p0[0] + 6, p0[1] + 4]) < 0.5 and not await b.js("!!document.getElementById('sketch-box')"), [p0, p1])


async def t_entity_drag(b, out):
    pts = {"c": [0, 0], "s": [10, 0], "e": [0, 10], "f1": [30, 0], "f2": [40, 8], "f3": [50, 0], "ec": [0, -30], "em": [12, -30]}
    ents = [{"id": "a1", "type": "arc", "c": "c", "p1": "s", "p2": "e"},
            {"id": "sp", "type": "spline", "pts": ["f1", "f2", "f3"], "closed": False},
            {"id": "el", "type": "ellipse", "c": "ec", "p1": "em", "r2": 5}]
    await load(b, pts, ents, [])
    # a spot on the spline between its fit points (its drawn polyline, a quarter of the way along)
    sp_at = await b.js("import('/js/viewer.js').then((m) => { const f = app.sketchFeature; const p = m.entityPolyline(f.entities.find((e) => e.id === 'sp'), f.points); return p[Math.round(p.length / 4)]; })")
    for eid, at, keys in (("a1", [10 * math.cos(math.pi / 4), 10 * math.sin(math.pi / 4)], ["c", "s", "e"]),
                          ("sp", sp_at, ["f1", "f2", "f3"]), ("el", [0, -25], ["ec", "em"])):
        sk0 = await b.js(SK)
        a, c = await uv(b, *at), await uv(b, at[0] + 5, at[1] - 3)
        await b.drag(a[0], a[1], c[0], c[1], n=8)
        await settle(b)
        sk = await b.js(SK)
        moved = [[round(sk["points"][k][0] - sk0["points"][k][0], 3), round(sk["points"][k][1] - sk0["points"][k][1], 3)] for k in keys]
        check(f"entity drag {eid}: every defining point moves by the drag", all(abs(m[0] - 5) < 0.3 and abs(m[1] + 3) < 0.3 for m in moved), moved)
    sk = await b.js(SK)
    r1 = math.dist(sk["points"]["s"], sk["points"]["c"]); r2 = math.dist(sk["points"]["e"], sk["points"]["c"])
    check("arc drag: radius kept", abs(r1 - 10) < 1e-6 and abs(r2 - 10) < 1e-6, [r1, r2])
    el = next(e for e in sk["entities"] if e["id"] == "el")
    check("ellipse drag: minor radius kept", abs(el["r2"] - 5) < 1e-9, el)
    # drag of an arc end: the arc keeps its radius rule (end stays on a circle about the centre)
    sk0 = await b.js(SK)
    p = sk0["points"]["e"]
    a, c = await uv(b, *p), await uv(b, p[0] - 4, p[1] + 2)
    await b.drag(a[0], a[1], c[0], c[1], n=8)
    await settle(b)
    sk = await b.js(SK)
    info = await b.js("app.sketcher.info.ok")
    r1 = math.dist(sk["points"]["s"], sk["points"]["c"]); r2 = math.dist(sk["points"]["e"], sk["points"]["c"])
    check("arc end drag: both ends stay at the same radius", info and abs(r1 - r2) < 1e-6, [r1, r2])
    await b.shot(os.path.join(out, "4c_entity_drag.png"))


async def t_show_free(b, out):
    # one line anchored at the origin with a length: the far end is free (1 DOF), the origin end is not
    await load(b, {"pa": [0, 0], "pb": [20, 5]}, [{"id": "l1", "type": "line", "p1": "pa", "p2": "pb"}],
               [{"id": "k1", "type": "coincident", "a": "pa", "b": "O"}, {"id": "k2", "type": "length", "e": "l1", "value": "20"}])
    txt = await b.js("document.getElementById('sketch-dof').textContent")
    check("show free: DOF status offers the toggle", "1 DOF" in txt and "show free" in txt, txt)
    await b.js("document.getElementById('sketch-dof').click(); 1")
    await asyncio.sleep(0.3)
    got = await b.js("[app.sketcher.showFree, app.sketcher.freePoints, !!app.viewer.activeSketchGroup.getObjectByName('free-points'), document.getElementById('sketch-dof').textContent]")
    check("show free: markers on exactly the under-constrained point", got[0] and got[1] == ["pb"] and got[2] and "hide free" in got[3], got)
    await b.shot(os.path.join(out, "4c_show_free.png"))
    await b.js("document.getElementById('sketch-dof').click(); 1")
    await asyncio.sleep(0.3)
    got = await b.js("[app.sketcher.showFree, !!app.viewer.activeSketchGroup.getObjectByName('free-points')]")
    check("show free: second click hides them", got == [False, False], got)


async def run(b, out):
    await new_sketch(b)
    check("sketch mode active", await b.js("app.sketcher.active && app.tab === 'sketch'"))
    await t_redundant(b, out)
    await t_driven(b, out)
    await t_box(b, out)
    await t_entity_drag(b, out)
    await t_show_free(b, out)
    await b.js("app.finishSketch(); 1")
    await asyncio.sleep(2.5)
    errs = await b.js("JSON.stringify(window.__errs || [])")
    check("no JS exceptions", errs == "[]", errs)


if __name__ == "__main__":
    SB.run = run
    sys.exit(asyncio.run(SB.main(sys.argv[1] if len(sys.argv) > 1 else None)))
