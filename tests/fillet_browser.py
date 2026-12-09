"""Browser test for the Fillet / Chamfer dialogs (roadmap Stage 1 / 1C).

    FORGE_URL=http://127.0.0.1:8905/ FORGE_CDP=9905 .venv/Scripts/python tests/fillet_browser.py [out_dir]

Needs a running CompuCAD server (FORGE_URL) and Edge (started headless on FORGE_CDP, killed on exit). Opens a
scratch project written to a temp dir and checks with real CDP mouse input:
  - a face click adds a live face entry (edges.faces), the preview shows the filleted body, the face and its 4
    edges are highlighted; clicking the same face again removes it (toggle);
  - an edge click adds an edge item and shows the radius arrow on it; dragging the arrow away from the body
    increases the radius; typing into the value box sets it;
  - a too-large radius shows the red error banner (cause + largest radius that works), disables OK and draws
    the failing edge red (st.badEdges);
  - the tangent chain of a picked edge (box with rounded vertical edges) is highlighted;
  - "Add set" creates a second selection set that receives the next pick; OK commits a valid two-set fillet;
  - chamfer: the type switch shows Distance 2 / Angle / Flip, and flip swaps the measured side.
Stage 2 / 2D (fillet types):
  - Radius type Chord length seeds the chord of the current radius and puts the arrow on `chord`;
  - Radius type Variable: start / end radius arrows at the two edge ends, "Add point" adds a radius point with a
    radius arrow and a position arrow along the edge; dragging the position arrow moves the point; preview ok;
    OK commits a valid variable fillet;
  - Rule fillet on an L-bracket: picking the base's top face previews Rounds + fillets (two passes, warning);
    Rounds only fillets the 3 convex edges and leaves the concave inside corner sharp (exact volume);
  - Full round: one click on a rib's top face finds both side faces (Side 1 / Side 2 = Auto), the preview is ok
    and OK commits the round (exact volume); a curved center face shows the error banner.
Screenshots go to out_dir. Exit code 0 when every check passes.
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

sys.path.insert(0, os.path.dirname(__file__))
from manip_browser import ARROW, EDGE, SCR, Browser  # noqa: E402

URL = os.environ.get("FORGE_URL", "http://127.0.0.1:8765/")
CDP = int(os.environ.get("FORGE_CDP", "9333"))

BOX = {"id": "bx", "type": "box", "size": [40, 30, 10], "position": [0, 0, 0], "centered": True, "operation": "new"}
PROJECT = {"format": "cadproj", "version": 1, "name": "1C fillet test", "units": "mm", "material": "PLA",
           "parameters": {}, "features": [BOX], "bodies": {}, "rollback": None}
ROUNDED = {**PROJECT, "name": "1C tangent chain", "features": [
    BOX, {"id": "fv", "type": "fillet", "edges": {"selector": "|Z"}, "radius": "5"}]}

LBRACKET = {**PROJECT, "name": "2D rule fillet", "features": [
    {"id": "b1", "type": "box", "size": [40, 30, 5], "position": [0, 0, 0], "centered": True, "operation": "new"},
    {"id": "w1", "type": "box", "size": [5, 30, 30], "position": [-17.5, 0, 0], "centered": True, "operation": "join", "targets": ["b1"]}]}
RIB = {**PROJECT, "name": "2D full round", "features": [
    {"id": "b1", "type": "box", "size": [60, 30, 5], "position": [0, 0, 0], "centered": True, "operation": "new"},
    {"id": "r1", "type": "box", "size": [4, 30, 20], "position": [0, 0, 0], "centered": True, "operation": "join", "targets": ["b1"]},
    {"id": "c1", "type": "cylinder", "diameter": 10, "height": 8, "position": [20, 0, 5], "operation": "join", "targets": ["b1"]}]}

FAILS = []


def check(name, cond, got=None):
    got = None if got is None else str(got).encode("ascii", "replace").decode()
    print(("ok    " if cond else "FAIL  ") + name + ("" if got is None else f"   [{got}]"))
    if not cond:
        FAILS.append(name)


DLG = """(() => { const d = app.dialog; if (!d) return null; const st = document.querySelector('#dialog .dlg-status');
  const ok = document.querySelector('#dialog [data-a=ok]'); const pv = app.payload && app.payload.preview;
  return {type: d.type, f: JSON.parse(JSON.stringify(d.f)), active: d.activeField,
          status: st.className, msg: st.textContent, okDisabled: ok.disabled,
          hl: d.selectionHighlights().map((h) => h.kind), issues: app.viewer.featureIssues ? app.viewer.featureIssues.children.length : 0,
          handles: app.viewer.getHandles(), pvBodies: pv ? pv.bodies.length : -1, pvStatus: pv && pv.status,
          labels: [...document.querySelectorAll('#dialog .field > label')].map((l) => l.textContent)}; })()"""

COMMITTED = """(async () => { const r = await fetch('/api/rebuild', { method: 'POST', headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ project: app.project, have: [] }) });
  const p = await r.json(); return {features: p.features.map((s) => [s.id, s.status, s.message || '']),
    bodies: p.bodies.map((b) => [b.id, +b.stats.volume.toFixed(3)])}; })()"""


# counts rebuilds in flight (and a scheduled preview), so settle() waits for the real result on a slow machine
HOOK = """(() => { if (app._testHook) return; app._testHook = true; app._pend = 0; app._pvPending = false;
  const rb = app.rebuild.bind(app), pf = app.previewFeature.bind(app);
  app.rebuild = async (...a) => { app._pvPending = false; app._pend++; try { return await rb(...a); } finally { app._pend--; } };
  app.previewFeature = (...a) => { app._pvPending = true; return pf(...a); }; })()"""


async def settle(b, t=2.5):
    await asyncio.sleep(min(t, 1.0))
    t0 = time.monotonic()
    while time.monotonic() - t0 < 90:
        busy = await b.js("!!(window.app && (app._pend > 0 || app._pvPending))")
        if not busy:
            break
        await asyncio.sleep(0.3)
    await asyncio.sleep(max(0.0, t - 1.0) if t > 1.0 else 0.2)


async def open_project(b, path):
    await b.js(f"app.open({json.dumps(path)})")
    await settle(b, 2)
    # fixed iso view looking at the front (-Y), top and right (+X) faces
    await b.js("(() => { const V = app.viewer; const T = V.target.constructor; V.animateTo(new T(1, -1.2, 0.9).normalize(), new T(0, 0, 1)); })()")
    await settle(b, 1.5)


async def click_world(b, x, y, z):
    await b.click(*await b.js(f"{SCR}({x}, {y}, {z})"))
    await settle(b)


async def test_fillet(b, proj, out):
    await open_project(b, proj)
    await b.js("app.openFeatureDialog('fillet', null, null, {noSwing: true})")
    await settle(b)
    s = await b.js(DLG)
    check("fillet dialog opens with the edge field active", s and s["active"] == "edges", s and s["active"])
    # face click -> live face entry
    await click_world(b, 8, 5, 10)
    s = await b.js(DLG)
    faces = (s["f"]["edges"].get("faces") or [])
    check("face click adds a live face entry (not frozen edge items)", len(faces) == 1 and not s["f"]["edges"]["items"], s["f"]["edges"])
    check("face + its 4 edges are highlighted", s["hl"].count("face") == 1 and s["hl"].count("edge") == 4, s["hl"])
    check("preview shows the filleted body, status ok", s["pvBodies"] >= 1 and s["pvStatus"] == "ok", (s["pvBodies"], s["pvStatus"]))
    await b.shot(os.path.join(out, "fillet_face_pick.png"))
    await click_world(b, 8, 5, 10)
    s = await b.js(DLG)
    check("clicking the same face again deselects it", not s["f"]["edges"].get("faces") and not s["hl"], s["f"]["edges"])
    # edge click -> item + radius arrow
    await click_world(b, 0, -15, 10)
    s = await b.js(DLG)
    check("edge click adds one edge item", len(s["f"]["edges"]["items"]) == 1, s["f"]["edges"])
    h = s["handles"]
    check("radius arrow on the edge with value = radius 2", len(h) == 1 and h[0]["key"] == "radius" and h[0]["value"] == 2, h)
    # look along the edge's side so the bisector arrow is not foreshortened (in the iso view it points at the camera)
    await b.js("(() => { const V = app.viewer; const T = V.target.constructor; V.animateTo(new T(1, -0.15, 0.2).normalize(), new T(0, 0, 1)); })()")
    await settle(b, 1.5)
    a = await b.js(ARROW)
    await b.drag(a["x"], a["y"], a["x"] + a["ux"] * 40, a["y"] + a["uy"] * 40)
    await settle(b)
    s = await b.js(DLG)
    r = float(s["f"]["radius"])
    check("dragging the arrow away from the body increases the radius", r > 2, s["f"]["radius"])
    await b.shot(os.path.join(out, "fillet_drag.png"))
    await b.js("(() => { const V = app.viewer; const T = V.target.constructor; V.animateTo(new T(1, -1.2, 0.9).normalize(), new T(0, 0, 1)); })()")
    await settle(b, 1.5)
    await b.js("(() => { const l = document.querySelector('.manip-label'); l.focus(); l.value = '3'; })()")
    await b.key("Enter")
    await settle(b)
    s = await b.js(DLG)
    check("typing 3 in the value box sets the radius", s["f"]["radius"] == "3" and s["pvStatus"] == "ok", (s["f"]["radius"], s["pvStatus"]))
    # too large -> red banner with the largest radius, OK disabled, red edge
    await b.js("(() => { const l = document.querySelector('.manip-label'); l.focus(); l.value = '25'; })()")
    await b.key("Enter")
    await settle(b, 4)
    s = await b.js(DLG)
    check("radius 25: red error banner", "err" in s["status"] and "too large" in s["msg"], s["msg"])
    check("error names the largest radius that works", "Largest radius that works" in s["msg"] and "BRep_API" not in s["msg"], s["msg"])
    check("OK is disabled on error", s["okDisabled"], s["okDisabled"])
    check("the failing edge is drawn red (badEdges)", s["issues"] >= 1, s["issues"])
    await b.shot(os.path.join(out, "fillet_error.png"))
    await b.js("(() => { const l = document.querySelector('.manip-label'); l.focus(); l.value = '2'; })()")
    await b.key("Enter")
    await settle(b)
    # second selection set
    await b.js("[...document.querySelectorAll('#dialog .flist-add')].find((x) => x.dataset.key === 'sets/add').click()")
    await settle(b, 1)
    s = await b.js(DLG)
    check("Add set creates set 2 and makes it active", len(s["f"].get("sets") or []) == 1 and s["active"] == "sets", (s["f"].get("sets"), s["active"]))
    await click_world(b, 20, -15, 5)   # vertical front-right edge -> set 2
    s = await b.js(DLG)
    sets = s["f"].get("sets") or []
    check("the next pick goes into set 2", len(sets) == 1 and len(sets[0]["edges"]["items"]) == 1 and len(s["f"]["edges"]["items"]) == 1, sets)
    await b.js("(() => { const inp = [...document.querySelectorAll('#dialog .frow.active input.expr')][0]; inp.value = '4'; inp.dispatchEvent(new KeyboardEvent('keydown', {key: 'Enter'})); })()")
    await settle(b)
    s = await b.js(DLG)
    check("set 2 has its own radius; radius arrow follows the active set", (s["f"]["sets"][0]["radius"] == "4") and s["handles"] and s["handles"][0]["value"] == 4, (s["f"]["sets"][0], s["handles"]))
    check("two-set preview ok", s["pvStatus"] == "ok" and "err" not in s["status"], (s["pvStatus"], s["msg"]))
    await b.shot(os.path.join(out, "fillet_two_sets.png"))
    await b.js("app.closeDialog(true)")
    await settle(b)
    c = await b.js(COMMITTED)
    fl = [x for x in c["features"] if x[0].startswith("fl")]
    check("OK commits the two-set fillet, status ok", fl and fl[-1][1] == "ok", c)
    check("committed body volume is below the box (material removed)", c["bodies"] and c["bodies"][0][1] < 12000, c["bodies"])


async def test_tangent_chain(b, proj, out):
    await open_project(b, proj)
    await b.js("app.openFeatureDialog('fillet', null, {radius: '1'}, {noSwing: true})")
    await settle(b)
    await click_world(b, 0, -15, 10)
    s = await b.js(DLG)
    check("picked edge + its tangent chain highlighted (4 lines + 4 arcs)", len(s["f"]["edges"]["items"]) == 1 and s["hl"].count("edge") == 8, s["hl"])
    check("tangent-chain fillet preview ok", s["pvStatus"] == "ok", (s["pvStatus"], s["msg"]))
    await b.shot(os.path.join(out, "fillet_tangent_chain.png"))
    await b.js("app.closeDialog(false)")
    await settle(b, 1)


async def test_chamfer(b, proj, out):
    await open_project(b, proj)
    await b.js("app.openFeatureDialog('chamfer', null, null, {noSwing: true})")
    await settle(b)
    s = await b.js(DLG)
    check("chamfer opens as Equal distance (no Distance 2 / Flip)", s["f"].get("chamferType") == "equal" and "Distance 2" not in s["labels"] and "Flip sides" not in s["labels"], s["labels"])
    await click_world(b, 0, -15, 10)
    s = await b.js(DLG)
    check("chamfer distance arrow shown", len(s["handles"]) == 1 and s["handles"][0]["key"] == "distance", s["handles"])
    await b.js("[...document.querySelectorAll('#dialog .seg button')].find((x) => x.textContent === 'Two dist.').click()")
    await settle(b, 1)
    await b.js("(() => { const row = [...document.querySelectorAll('#dialog .field')].find((r) => r.querySelector('label').textContent === 'Distance 2'); const inp = row.querySelector('input'); inp.value = '4'; inp.dispatchEvent(new KeyboardEvent('keydown', {key: 'Enter'})); })()")
    await settle(b)
    s = await b.js(DLG)
    check("two distances: Distance 2 and Flip appear", "Distance 2" in s["labels"] and "Flip sides" in s["labels"] and s["f"].get("distance2") == "4", s["labels"])
    await b.shot(os.path.join(out, "chamfer_two.png"))
    await b.js("(() => { const row = [...document.querySelectorAll('#dialog .field')].find((r) => r.querySelector('label').textContent === 'Flip sides'); row.querySelector('input').click(); })()")
    await settle(b)
    s = await b.js(DLG)
    check("flip set, preview ok", s["f"].get("flip") is True and s["pvStatus"] == "ok", (s["f"].get("flip"), s["pvStatus"]))
    await b.shot(os.path.join(out, "chamfer_two_flip.png"))
    await b.js("[...document.querySelectorAll('#dialog .seg button')].find((x) => x.textContent === 'Dist + angle').click()")
    await settle(b)
    s = await b.js(DLG)
    check("distance + angle shows Angle", "Angle" in s["labels"] and "Distance 2" not in s["labels"] and s["pvStatus"] == "ok", (s["labels"], s["pvStatus"]))
    await b.js("app.closeDialog(true)")
    await settle(b)
    c = await b.js(COMMITTED)
    check("angle chamfer committed ok", c["features"][-1][1] == "ok" and c["bodies"][0][1] < 12000, c)


# grab point (30 px along the arrow beyond its tip) and screen direction of the linear handle with this key
ARROW_K = """((key) => { const V = app.viewer, m = V.manip; if (!m) return null; const h = m.handles.find((x) => x.key === key);
  if (!h) return null; const p = h.origin.clone().addScaledVector(h.dir, h.value), s = V._wpp(p), r = V.canvas.getBoundingClientRect();
  const a = V.toScreen(p.clone().addScaledVector(h.dir, 30 * s)), b = V.toScreen(p.clone().addScaledVector(h.dir, 30 * s + 10));
  const n = Math.hypot(b.x - a.x, b.y - a.y);
  return {x: a.x + r.left, y: a.y + r.top, ux: (b.x - a.x) / n, uy: (b.y - a.y) / n, value: h.value}; })"""


async def seg(b, text):
    ok = await b.js(f"(() => {{ const x = [...document.querySelectorAll('#dialog .seg button')].find((x) => x.textContent === {json.dumps(text)}); if (!x) return false; x.click(); return true; }})()")
    await settle(b, 1.5)
    return ok


async def set_input(b, label, value):
    await b.js(f"""(() => {{ const row = [...document.querySelectorAll('#dialog .field')].find((r) => r.querySelector('label') && r.querySelector('label').textContent === {json.dumps(label)});
      const inp = row.querySelector('input'); inp.value = {json.dumps(value)}; inp.dispatchEvent(new KeyboardEvent('keydown', {{key: 'Enter'}})); }})()""")
    await settle(b)


async def test_radius_types(b, proj, out):
    await open_project(b, proj)
    await b.js("app.openFeatureDialog('fillet', null, null, {noSwing: true})")
    await settle(b)
    s = await b.js(DLG)
    check("fillet dialog has Type and Radius type rows", "Type" in s["labels"] and "Radius type" in s["labels"], s["labels"])
    await click_world(b, 0, -15, 10)
    check("Chord length button", await seg(b, "Chord length"))
    s = await b.js(DLG)
    check("chord length seeded from radius 2 (2*sqrt2) and the arrow edits the chord",
          s["f"].get("chord") == "2.828" and s["handles"] and s["handles"][0]["key"] == "chord" and "Chord length" in s["labels"] and "Radius" not in s["labels"],
          (s["f"].get("chord"), s["handles"], s["labels"]))
    check("chord preview ok", s["pvStatus"] == "ok", (s["pvStatus"], s["msg"]))
    check("Variable button", await seg(b, "Variable"))
    s = await b.js(DLG)
    keys = [h["key"] for h in s["handles"]]
    check("variable: Start / End radius fields, arrows at both edge ends", keys == ["radius", "radiusEnd"] and "Start radius" in s["labels"] and "End radius" in s["labels"], (keys, s["labels"]))
    await set_input(b, "End radius", "4")
    s = await b.js(DLG)
    check("end radius 4: preview ok, end arrow = 4", s["pvStatus"] == "ok" and [h["value"] for h in s["handles"]] == [2, 4], (s["pvStatus"], s["msg"], s["handles"]))
    await b.js("[...document.querySelectorAll('#dialog .flist-add')].find((x) => x.dataset.key === 'radiusPoints/add').click()")
    await settle(b)
    s = await b.js(DLG)
    keys = [h["key"] for h in s["handles"]]
    pts = s["f"].get("radiusPoints") or []
    check("Add point: a radius point at 0.5 with a radius arrow and a position arrow", len(pts) == 1 and pts[0]["position"] == "0.5" and keys == ["radius", "radiusEnd", "pt0", "pos0"], (pts, keys))
    await b.shot(os.path.join(out, "fillet_variable_point.png"))
    # look at the front face so the position arrow (along +X) is long on screen
    await b.js("(() => { const V = app.viewer; const T = V.target.constructor; V.animateTo(new T(0.2, -1, 0.5).normalize(), new T(0, 0, 1)); })()")
    await settle(b, 1.5)
    a = await b.js(f"{ARROW_K}('pos0')")
    check("position arrow found on screen", bool(a), a)
    if a:
        await b.drag(a["x"], a["y"], a["x"] + a["ux"] * 60, a["y"] + a["uy"] * 60)
        await settle(b, 3)
    s = await b.js(DLG)
    pos = float((s["f"].get("radiusPoints") or [{"position": "0"}])[0]["position"])
    check("dragging the position arrow along the edge moves the point towards the end", 0.5 < pos < 1, pos)
    await b.js("(() => { const l = document.querySelector('.manip-label[data-key=pt0]'); l.focus(); l.value = '3'; })()")
    await b.key("Enter")
    await settle(b)
    s = await b.js(DLG)
    check("typing 3 in the point's radius box sets it, preview ok", s["f"]["radiusPoints"][0]["radius"] == "3" and s["pvStatus"] == "ok", (s["f"]["radiusPoints"], s["pvStatus"], s["msg"]))
    await b.shot(os.path.join(out, "fillet_variable_drag.png"))
    await set_input(b, "Radius", "0")   # radius of the point row (the only "Radius" label while the row is open)
    s = await b.js(DLG)
    check("radius point 0: error banner names the point, OK disabled", "err" in s["status"] and "Radius point 1" in s["msg"] and s["okDisabled"], s["msg"])
    await set_input(b, "Radius", "3")
    await b.js("app.closeDialog(true)")
    await settle(b)
    c = await b.js(COMMITTED)
    check("OK commits the variable fillet (ok, material removed)", c["features"][-1][1] == "ok" and c["bodies"][0][1] < 12000, c)


async def test_rule(b, proj, out):
    await open_project(b, proj)
    await b.js("app.openFeatureDialog('fillet', null, {radius: '1'}, {noSwing: true})")
    await settle(b)
    check("Rule fillet button", await seg(b, "Rule fillet"))
    s = await b.js(DLG)
    check("rule fillet: Faces field active, Bodies / Rule / Edges rows shown",
          s["active"] == "faces" and all(x in s["labels"] for x in ("Faces", "Bodies", "Rule", "Radius")), (s["active"], s["labels"]))
    await click_world(b, 5, 0, 5)
    s = await b.js(DLG)
    check("base top face picked", len((s["f"].get("faces") or {}).get("items") or []) == 1, s["f"].get("faces"))
    check("rounds + fillets: preview built (two passes, warning banner)", s["pvStatus"] == "warning" and "filleted first" in s["msg"], (s["pvStatus"], s["msg"]))
    check("radius arrow on the first sharp edge of the face", len(s["handles"]) == 1 and s["handles"][0]["key"] == "radius", s["handles"])
    check("Rounds only button", await seg(b, "Rounds only"))
    s = await b.js(DLG)
    check("rounds only preview ok", s["pvStatus"] == "ok" and s["f"].get("edgeFilter") == "rounds", (s["pvStatus"], s["msg"]))
    await b.shot(os.path.join(out, "fillet_rule_rounds_only.png"))
    await b.js("app.closeDialog(true)")
    await settle(b)
    c = await b.js(COMMITTED)
    check("rule fillet committed ok; rounds only leaves the concave inside corner sharp (3 convex edges, 9728.732)",
          c["features"][-1][1] == "ok" and abs(c["bodies"][0][1] - 9728.732) < 0.01, c)


async def test_full_round(b, proj, out):
    await open_project(b, proj)
    await b.js("app.openFeatureDialog('fillet', null, null, {noSwing: true})")
    await settle(b)
    check("Full round button", await seg(b, "Full round"))
    s = await b.js(DLG)
    check("full round: Center face active, Side 1 / Side 2 shown, no radius", s["active"] == "center" and "Side 1" in s["labels"] and "Radius" not in s["labels"], (s["active"], s["labels"]))
    sides = await b.js("[...document.querySelectorAll('#dialog .selbox span')].map((x) => x.textContent)")
    check("sides default to Auto", sides.count("Auto") == 2, sides)
    await click_world(b, 0, 5, 20)
    s = await b.js(DLG)
    check("rib top face picked, preview ok", len((s["f"].get("center") or {}).get("items") or []) == 1 and s["pvStatus"] == "ok" and "err" not in s["status"], (s["f"].get("center"), s["pvStatus"], s["msg"]))
    check("full round has no handles", not s["handles"], s["handles"])
    await b.shot(os.path.join(out, "fillet_full_round.png"))
    await b.js("app.closeDialog(true)")
    await settle(b)
    c = await b.js(COMMITTED)
    base = 60 * 30 * 5 + 4 * 30 * 15 + 3.141592653589793 * 25 * 8
    expect = base - 30 * (4 * 2 - 3.141592653589793 * 2)
    check("OK commits the full round: volume = rib with a half-round top", c["features"][-1][1] == "ok" and abs(c["bodies"][0][1] - expect) < 0.05, (c["bodies"], round(expect, 3)))
    # a curved center face (the cylinder's side) -> error banner
    await b.js("app.openFeatureDialog('fillet', null, {filletType: 'full_round'}, {noSwing: true})")
    await settle(b)
    await click_world(b, 25, 0, 9)
    s = await b.js(DLG)
    check("curved center face: error banner, OK disabled", "err" in s["status"] and "planar center face" in s["msg"] and s["okDisabled"], s["msg"])
    await b.shot(os.path.join(out, "fillet_full_round_error.png"))
    await b.js("app.closeDialog(false)")
    await settle(b, 1)


async def main(out):
    tmp = tempfile.mkdtemp()
    out = out or tmp
    os.makedirs(out, exist_ok=True)
    paths = {}
    for name, p in (("plain", PROJECT), ("rounded", ROUNDED), ("plain2", PROJECT), ("plain3", PROJECT), ("lbracket", LBRACKET), ("rib", RIB)):
        paths[name] = os.path.join(tmp, f"1c_{name}.cadproj.json")
        with open(paths[name], "w", encoding="utf-8") as fh:
            json.dump(p, fh)
    prof = tempfile.mkdtemp()
    proc = subprocess.Popen([EDGE, "--headless=new", f"--remote-debugging-port={CDP}", f"--user-data-dir={prof}", "--window-size=1500,900",
                             "--use-angle=swiftshader", "--enable-unsafe-swiftshader", "--no-first-run", "about:blank"],
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        page = None
        for _ in range(50):
            try:
                tabs = json.loads(urllib.request.urlopen(f"http://127.0.0.1:{CDP}/json").read())
                page = next(t for t in tabs if t["type"] == "page")
                break
            except Exception:  # noqa: BLE001
                time.sleep(0.2)
        async with websockets.connect(page["webSocketDebuggerUrl"], max_size=50_000_000) as ws:
            b = Browser(ws)
            asyncio.create_task(b.reader())
            await b.call("Runtime.enable"); await b.call("Page.enable")
            await b.call("Emulation.setDeviceMetricsOverride", width=1500, height=900, deviceScaleFactor=1, mobile=False)
            await b.call("Page.navigate", url=URL); await asyncio.sleep(4)
            for _ in range(120):
                if await b.js("!!(window.app && typeof app.rebuild === 'function')"):
                    break
                await asyncio.sleep(0.5)
            await b.js(HOOK)
            await test_fillet(b, paths["plain"], out)
            await test_tangent_chain(b, paths["rounded"], out)
            await test_chamfer(b, paths["plain2"], out)
            await test_radius_types(b, paths["plain3"], out)
            await test_rule(b, paths["lbracket"], out)
            await test_full_round(b, paths["rib"], out)
            for line in b.logs:
                print(line)
            check("no JS exceptions", not b.logs, len(b.logs))
    finally:
        subprocess.run(["taskkill", "/T", "/F", "/PID", str(proc.pid)], capture_output=True)
        proc.kill()
        subprocess.run(["powershell", "-NoProfile", "-Command", "Get-CimInstance Win32_Process -Filter \"Name='msedge.exe'\" | Where-Object { $_.CommandLine -like "
                        f"'*{prof}*' }} | ForEach-Object {{ Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }}"], capture_output=True)
    print(f"screenshots: {out}")
    print("PASSED" if not FAILS else f"FAILED: {len(FAILS)} check(s)")
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main(sys.argv[1] if len(sys.argv) > 1 else None)))
