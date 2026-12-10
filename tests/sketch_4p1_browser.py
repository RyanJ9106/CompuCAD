"""Browser test for Stage 4 polish 1 of the sketcher (real mouse / keys via CDP): dimension value edits are
conflict-checked (impossible value reverted + toast), constraints added by tools are batch-checked (redundant ones
dropped, typed dimensions become driven), box selection also picks dimension labels and constraint glyphs.
    FORGE_URL=http://127.0.0.1:9181/ FORGE_CDP=10181 .venv/Scripts/python tests/sketch_4p1_browser.py [out_dir]
Needs a running server (FORGE_URL) and Edge; uses tests/sketch_browser.py's harness (scratch project in a temp dir).
"""
import asyncio
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import sketch_browser as SB  # noqa: E402
from sketch_browser import SK, check, new_sketch, press, settle, typ  # noqa: E402

DIMS = {"distance", "hdistance", "vdistance", "length", "radius", "diameter", "angle"}


async def load(b, points, entities, constraints):
    await b.js(f"(() => {{ const f = app.sketchFeature; f.points = {json.dumps(points)}; f.entities = {json.dumps(entities)};"
               f" f.constraints = {json.dumps(constraints)}; app.sketcher.sel = []; app.sketcher.solve(); return 1; }})()")
    await settle(b)


async def toasts(b):
    return await b.js("window.__toastLog")


async def info(b):
    return await b.js("({ok: app.sketcher.info.ok, dof: app.sketcher.info.dof, conflicts: app.sketcher.info.conflicts})")


def triangle():
    pts = {"pa": [0, 0], "pb": [10, 0], "pc": [7, 4]}
    ents = [{"id": "l1", "type": "line", "p1": "pa", "p2": "pb"}, {"id": "l2", "type": "line", "p1": "pb", "p2": "pc"},
            {"id": "l3", "type": "line", "p1": "pc", "p2": "pa"}]
    cons = [{"id": "k1", "type": "fix", "p": "pa"}, {"id": "k2", "type": "fix", "p": "pb"},
            {"id": "k3", "type": "length", "e": "l2", "value": "5", "off": [2, 0]},
            {"id": "k4", "type": "length", "e": "l3", "value": "8", "off": [-2, 2]}]
    return pts, ents, cons


async def edit_dim(b, cid, text):
    await b.js(f"app.sketcher.editDimension('{cid}'); 1")
    await asyncio.sleep(0.3)
    await b.js("(() => { const i = document.querySelector('#typein input') || document.getElementById('typein'); i.focus && i.focus(); i.select && i.select(); return 1; })()")
    await b.call("Input.insertText", text=text)
    await asyncio.sleep(0.1)
    await press(b, "Enter")
    await settle(b)


async def t_edit(b, out):
    await load(b, *triangle())
    await edit_dim(b, "k4", "30")
    sk = await b.js(SK)
    k4 = next(c for c in sk["constraints"] if c["id"] == "k4")
    check("edit: impossible value is reverted", str(k4["value"]) == "8", k4)
    check("edit: sketch still solves", (await info(b))["ok"], await info(b))
    ts = await toasts(b)
    check("edit: toast explains", any("can't be reached" in t for t in ts), ts)
    await edit_dim(b, "k4", "7")
    sk = await b.js(SK)
    k4 = next(c for c in sk["constraints"] if c["id"] == "k4")
    check("edit: valid value is kept", str(k4["value"]) == "7", k4)
    d = await b.js("(() => { const p = app.sketchFeature.points; return Math.hypot(p.pc[0], p.pc[1]); })()")
    check("edit: geometry follows", abs(d - 7) < 1e-4, d)
    await b.shot(os.path.join(out, "4p1_edit.png"))


async def t_tool_checks(b, out):
    # a fixed horizontal line: an inferred Horizontal is redundant and dropped quietly
    await load(b, {"pa": [10, 10], "pb": [30, 10]}, [{"id": "l1", "type": "line", "p1": "pa", "p2": "pb"}],
               [{"id": "k1", "type": "fix", "p": "pa"}, {"id": "k2", "type": "fix", "p": "pb"}])
    await b.js("(() => { const s = app.sketcher; s.addConstraint({type: 'horizontal', e: 'l1'}); s.addConstraint({type: 'coincident', a: 'pa', b: 'pa'}); s.solve(); return 1; })()")
    await settle(b)
    sk = await b.js(SK)
    check("tool: redundant inferred constraint dropped", not SB.cons(sk, "horizontal"), sk["constraints"])
    i = await info(b)
    check("tool: sketch still ok, dof 0, no conflicts", i["ok"] and i["dof"] == 0 and not i["conflicts"], i)
    # a typed dimension on it becomes driven, one toast
    await b.js("window.__toastLog = []; 1")
    await b.js("(() => { const s = app.sketcher; s.addConstraint({type: 'length', e: 'l1', value: '20', off: [0, 3]}); s.solve(); return 1; })()")
    await settle(b)
    sk = await b.js(SK)
    d = SB.cons(sk, "length")
    check("tool: typed dimension made driven", len(d) == 1 and d[0].get("driven") is True, d)
    ts = await toasts(b)
    check("tool: one toast", len([t for t in ts if "driven" in t]) == 1, ts)
    # a constraint that fits is kept
    await load(b, {"pa": [10, 10], "pb": [30, 14]}, [{"id": "l1", "type": "line", "p1": "pa", "p2": "pb"}],
               [{"id": "k1", "type": "fix", "p": "pa"}])
    await b.js("(() => { const s = app.sketcher; s.addConstraint({type: 'horizontal', e: 'l1'}); s.solve(); return 1; })()")
    await settle(b)
    sk = await b.js(SK)
    check("tool: fitting constraint kept and applied", len(SB.cons(sk, "horizontal")) == 1 and abs(sk["points"]["pb"][1] - 10) < 1e-6, sk["constraints"])
    # real tool commit: draw a line from a fixed point with the line tool, geometry is still created
    await load(b, {"pa": [0, 0]}, [{"id": "pt", "type": "point", "p": "pa"}], [{"id": "k1", "type": "fix", "p": "pa"}])
    await b.js("app.sketcher.setTool('line'); 1")
    await SB.click_uv(b, 0, 0)
    await SB.click_uv(b, 20, 0)
    await b.js("app.sketcher.cancelTool(); 1")
    await settle(b)
    sk = await b.js(SK)
    i = await info(b)
    check("tool: line tool still creates the line", any(e["type"] == "line" for e in sk["entities"]), sk["entities"])
    check("tool: no conflicts after the tool commit", i["ok"] and not i["conflicts"], i)


async def label_rect(b, cid):
    """Rectangle of a label in page coordinates."""
    return await b.js(f"(() => {{ const el = app.sketcher.labelEls.get('{cid}'); const r = el.getBoundingClientRect(); return [r.left, r.top, r.right, r.bottom]; }})()")


async def sel(b):
    return await b.js("app.sketcher.sel.map((s) => s.type[0] + ':' + s.id).sort()")


async def t_box(b, out):
    await load(b, {"pa": [0, 10], "pb": [60, 10]}, [{"id": "l1", "type": "line", "p1": "pa", "p2": "pb"}],
               [{"id": "k1", "type": "coincident", "a": "pa", "b": "O"},
                {"id": "k2", "type": "horizontal", "e": "l1"},
                {"id": "k3", "type": "length", "e": "l1", "value": "60", "off": [0, 8]}])
    # make sure the horizontal glyph exists (pa to O: not horizontal; keep the glyph test on l1)
    r3, r2 = await label_rect(b, "k3"), await label_rect(b, "k2")
    check("box: dimension label and glyph are drawn", r3[2] > r3[0] and r2[2] > r2[0], [r3, r2])
    pad = 6
    x0 = min(r3[0], r2[0]) - pad; y0 = min(r3[1], r2[1]) - pad
    x1 = max(r3[2], r2[2]) + pad; y1 = max(r3[3], r2[3]) + pad
    line_ok = await b.js("(() => { const a = app.sketcher.screenOf(0, 10), c = app.sketcher.screenOf(60, 10); return c.x - a.x; })()")
    check("box: line longer than the box (window must not take it)", line_ok > (x1 - x0) + 4, [line_ok, x1 - x0])
    await b.drag(x0, y0, x1, y1, n=6)
    await asyncio.sleep(0.3)
    got = await sel(b)
    check("window box selects the dimension and the glyph, nothing else", got == ["c:k2", "c:k3"], got)
    await b.shot(os.path.join(out, "4p1_window.png"))
    await press(b, "Delete")
    await settle(b)
    sk = await b.js(SK)
    check("Delete removes them", not SB.cons(sk, "horizontal") and not SB.cons(sk, "length") and len(sk["entities"]) == 1, sk["constraints"])
    check("sketch still ok after deleting", (await info(b))["ok"])
    # crossing box over the dimension label only (right -> left, overlapping its corner)
    await load(b, {"pa": [0, 10], "pb": [60, 10]}, [{"id": "l1", "type": "line", "p1": "pa", "p2": "pb"}],
               [{"id": "k1", "type": "coincident", "a": "pa", "b": "O"},
                {"id": "k3", "type": "length", "e": "l1", "value": "60", "off": [0, 8]}])
    r3 = await label_rect(b, "k3")
    # window that only partly covers the label selects nothing; crossing picks it
    await b.drag(r3[0] + 6, r3[3] + 20, r3[2] - 6 + 0, r3[1] + 3, n=6)
    await asyncio.sleep(0.3)
    got = await sel(b)
    check("window over half the label selects nothing", got == [], got)
    await b.drag(r3[2] + 20, r3[3] + 20, r3[2] - 4, r3[1] + 2, n=6)
    await asyncio.sleep(0.3)
    got = await sel(b)
    check("crossing box overlapping the label selects it", got == ["c:k3"], got)
    await b.shot(os.path.join(out, "4p1_crossing.png"))


async def run(b, out):
    await new_sketch(b)
    await b.js("(() => { window.__toastLog = []; const t = app.toast.bind(app); app.toast = (m, ...r) => { window.__toastLog.push(String(m)); return t(m, ...r); }; return 1; })()")
    check("sketch mode active", await b.js("app.sketcher.active && app.tab === 'sketch'"))
    await t_edit(b, out)
    await t_tool_checks(b, out)
    await t_box(b, out)
    await b.js("app.finishSketch(); 1")
    await asyncio.sleep(2.5)
    errs = await b.js("JSON.stringify(window.__errs || [])")
    check("no JS exceptions", errs == "[]", errs)


if __name__ == "__main__":
    SB.run = run
    sys.exit(asyncio.run(SB.main(sys.argv[1] if len(sys.argv) > 1 else None)))
