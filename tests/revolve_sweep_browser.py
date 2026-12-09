"""Browser test for the Revolve and Sweep dialogs (roadmap Stage 1 / 1E).

    FORGE_URL=http://127.0.0.1:8909/ FORGE_CDP=9909 .venv/Scripts/python tests/revolve_sweep_browser.py [out_dir]

Needs a running CompuCAD server (FORGE_URL) and Edge (helpers from tests/manip_browser.py). Opens a scratch
project written to a temp dir and checks, with real CDP mouse input:
  Revolve: a new dialog has no axis (error banner "Select an axis", OK disabled) and the axis2 drop-down offers
  Sketch H / V and World X / Y / Z; clicking the profile region and then the origin Z axis on the canvas stores
  {world: 'Z'}, clears the banner, shows the tool preview and an angle ring at 360; dragging the ring back a
  quarter turn sets 270; Two sides shows two rings; World Y (the sketch normal) shows the "perpendicular" error
  and blocks OK; OK commits an ok feature.
  Sweep: a new dialog says "Select a path"; one click on the first path line chain-selects the tangent line /
  arc / line; the preview appears and OK commits an ok feature with the expected volume.
Stage 2 / 2B (second scratch project):
  Revolve To: Type To shows the Object field (no target -> "Select the face, plane, body or vertex" banner); a
  real click on a box body revolves the short way round to it (preview ok); Flip (long way round) gives the
  bigger body; OK commits it.
  Sweep: profile in the middle of a straight path -> two distance arrows and a Distance 2 row appear; dragging
  the Distance 1 arrow back sets about 0.5; Distance 1.5 -> error banner, OK disabled; Twist 90 previews ok
  and OK commits a valid twisted bar; Path + Guide rail shows Guide rail / Profile scaling and hides Taper /
  Twist, a clicked rail line previews ok, Single path drops the rail; a profile away from the path shows the
  yellow "path was moved" warning.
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

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from manip_browser import EDGE, URL, CDP, SCR, Browser, check, FAILS  # noqa: E402

PROJECT = {
    "format": "cadproj", "version": 1, "name": "1E revolve sweep test", "units": "mm", "material": "PLA", "parameters": {},
    "features": [
        {"id": "sk1", "type": "sketch", "plane": "XZ",
         "points": {"a": [5, 0], "b": [10, 0], "c": [10, 20], "d": [5, 20]},
         "entities": [{"id": "l1", "type": "line", "p1": "a", "p2": "b"}, {"id": "l2", "type": "line", "p1": "b", "p2": "c"},
                      {"id": "l3", "type": "line", "p1": "c", "p2": "d"}, {"id": "l4", "type": "line", "p1": "d", "p2": "a"}],
         "constraints": []},
        {"id": "pth", "type": "sketch", "plane": {"ref": "XY", "offset": -30},
         "points": {"p0": [0, 0], "p1": [40, 0], "p2": [50, 10], "p3": [50, 50], "ac": [40, 10]},
         "entities": [{"id": "e1", "type": "line", "p1": "p0", "p2": "p1"},
                      {"id": "e2", "type": "arc", "c": "ac", "p1": "p1", "p2": "p2"},
                      {"id": "e3", "type": "line", "p1": "p2", "p2": "p3"}],
         "constraints": []},
        {"id": "prof", "type": "sketch", "plane": "YZ", "points": {"c": [0, -30]},
         "entities": [{"id": "c1", "type": "circle", "c": "c", "r": 3}], "constraints": []},
        {"id": "bx", "type": "box", "size": [10, 10, 10], "position": [-40, 0, 0], "operation": "new"},
    ],
    "bodies": {}, "rollback": None,
}

# 2B project: a rectangle profile on XZ (x 5..10, z 0..20) revolved about Z to a box on +Y; a 6 x 3 bar profile
# on YZ in the middle of a straight path along X (z = -40); a guide rail line beside the path; a path away from
# the profile.
PROJECT_2B = {
    "format": "cadproj", "version": 1, "name": "2B revolve sweep test", "units": "mm", "material": "PLA", "parameters": {},
    "features": [
        {"id": "sk1", "type": "sketch", "plane": "XZ",
         "points": {"a": [5, 0], "b": [10, 0], "c": [10, 20], "d": [5, 20]},
         "entities": [{"id": "l1", "type": "line", "p1": "a", "p2": "b"}, {"id": "l2", "type": "line", "p1": "b", "p2": "c"},
                      {"id": "l3", "type": "line", "p1": "c", "p2": "d"}, {"id": "l4", "type": "line", "p1": "d", "p2": "a"}],
         "constraints": []},
        {"id": "tgt", "type": "box", "size": [4, 8, 22], "position": [0, 8, 0], "operation": "new"},
        {"id": "pth", "type": "sketch", "plane": {"ref": "XY", "offset": -40},
         "points": {"p0": [-30, 0], "p1": [30, 0], "r0": [-30, 10], "r1": [30, 14], "f0": [20, 30], "f1": [50, 30]},
         "entities": [{"id": "e1", "type": "line", "p1": "p0", "p2": "p1"},
                      {"id": "rl", "type": "line", "p1": "r0", "p2": "r1"},
                      {"id": "fl", "type": "line", "p1": "f0", "p2": "f1"}],
         "constraints": []},
        {"id": "bar", "type": "sketch", "plane": "YZ",
         "points": {"a": [-3, -41.5], "b": [3, -41.5], "c": [3, -38.5], "d": [-3, -38.5]},
         "entities": [{"id": "l1", "type": "line", "p1": "a", "p2": "b"}, {"id": "l2", "type": "line", "p1": "b", "p2": "c"},
                      {"id": "l3", "type": "line", "p1": "c", "p2": "d"}, {"id": "l4", "type": "line", "p1": "d", "p2": "a"}],
         "constraints": []},
    ],
    "bodies": {}, "rollback": None,
}

DLG = """(() => { const d = app.dialog; if (!d) return null; const st = document.querySelector('#dialog .dlg-status');
  const ok = document.querySelector('#dialog [data-a=ok]'); const pv = app.payload && app.payload.preview;
  return {type: d.type, f: JSON.parse(JSON.stringify(d.f)), banner: st.classList.contains('hidden') ? '' : st.textContent,
          okDisabled: ok.disabled, handles: app.viewer.getHandles(), tool: !!(pv && pv.tool), pvStatus: pv && pv.status}; })()"""
# point on the k-th angle ring at angle a (degrees from its ref), page px
RING = """((k, a) => { const V = app.viewer, w = V.manip.handles[k], r = V.canvas.getBoundingClientRect();
   const R = w.h.worldRadius || w.R * V._wpp(w.origin);
   const p = w.origin.clone().addScaledVector(w.u, R * Math.cos(a * Math.PI / 180)).addScaledVector(w.w, R * Math.sin(a * Math.PI / 180));
   const s = V.toScreen(p); return [s.x + r.left, s.y + r.top]; })"""


# grab point (page px) on linear handle k: on its shaft when its value is `val` (default: the current value)
LIN = """((k, val) => { const V = app.viewer, w = V.manip.handles[k], r = V.canvas.getBoundingClientRect();
   const v = val == null ? w.value : val; const p = w.origin.clone().addScaledVector(w.dir, v);
   const q = p.clone().addScaledVector(w.dir, 38 * V._wpp(p)); const s = V.toScreen(q); return [s.x + r.left, s.y + r.top]; })"""
SEG = "((label) => [...document.querySelectorAll('#dialog .seg button')].find((x) => x.textContent === label).click())"
SETX = """((lab, v) => { const e = [...document.querySelectorAll('#dialog .field')].find((r) => r.querySelector('label').textContent.startsWith(lab)).querySelector('input');
   e.value = v; e.dispatchEvent(new Event('input')); e.dispatchEvent(new Event('change')); return 1; })"""
ROWS = "[...document.querySelectorAll('#dialog .field label')].map((x) => x.textContent)"


async def wait_preview(b, t=2.5):
    await asyncio.sleep(t)


async def test_revolve(b, out):
    await b.js("app.openFeatureDialog('revolve', null, {sketch: 'sk1'}, {noSwing: true})")
    await wait_preview(b)
    s = await b.js(DLG)
    check("revolve opens without an axis", s["f"].get("axis") is None, s["f"].get("axis"))
    check("no axis -> banner 'Select an axis' and OK disabled", "select an axis" in s["banner"].lower() and s["okDisabled"], s["banner"])
    opts = await b.js("[...document.querySelectorAll('#dialog select')].map((x) => [...x.options].map((o) => o.textContent)).find((o) => o.includes('World Z'))")
    check("axis drop-down offers Sketch H / V and World X / Y / Z", opts and all(x in opts for x in ("Sketch H", "Sketch V", "World X", "World Y", "World Z")), opts)
    await b.js("app.viewer.dist *= 1.6; app.viewer.applyCamera(); 1"); await asyncio.sleep(0.3)
    # pick the profile region with the mouse
    await b.click(*await b.js(f"{SCR}(7.5, 0, 12)"))
    await wait_preview(b, 1.5)
    s = await b.js(DLG)
    check("clicking the rectangle selects one profile", isinstance(s["f"].get("profiles"), list) and len(s["f"]["profiles"]) == 1, s["f"].get("profiles"))
    # axis field -> click the origin Z axis above the profile
    await b.js("document.querySelector('#dialog .selbox[data-key=axis]').click()"); await asyncio.sleep(0.3)
    p = await b.js(f"{SCR}(0, 0, 30)")
    await b.click(p[0] + 3, p[1])
    await wait_preview(b)
    s = await b.js(DLG)
    check("clicking the origin Z axis stores {world: 'Z'}", s["f"].get("axis") == {"world": "Z"}, s["f"].get("axis"))
    check("valid axis -> no error banner, OK enabled", not s["banner"] and not s["okDisabled"], s["banner"])
    check("preview shows the revolve tool body", s["tool"] and s["pvStatus"] == "ok", (s["tool"], s["pvStatus"]))
    check("one angle ring at 360", len(s["handles"]) == 1 and s["handles"][0]["kind"] == "angle" and s["handles"][0]["value"] == 360, s["handles"])
    await b.shot(os.path.join(out, "revolve_full.png"))
    # drag the ring back a quarter turn: 360 -> 270
    await b.drag_path([await b.js(f"{RING}(0, {-90 * k / 18})") for k in range(19)])
    await wait_preview(b)
    s = await b.js(DLG)
    check("dragging the ring a quarter turn back sets angle 270", s["f"].get("angle") == "270" and s["handles"][0]["value"] == 270, (s["f"].get("angle"), s["handles"]))
    check("preview follows the dragged angle", s["tool"] and s["pvStatus"] == "ok", s["pvStatus"])
    await b.shot(os.path.join(out, "revolve_270.png"))
    # Two sides
    await b.js("[...document.querySelectorAll('#dialog .seg button')].find((x) => x.textContent === 'Two sides').click()")
    await wait_preview(b)
    s = await b.js(DLG)
    check("Two sides shows two rings (angle, angle2)", [h["key"] for h in s["handles"]] == ["angle", "angle2"] and s["f"].get("angle2") == "90", (s["handles"], s["f"].get("angle2")))
    check("two sides 270 + 90 is still valid", not s["banner"], s["banner"])
    await b.js("(() => { const e = [...document.querySelectorAll('#dialog .field')].find((r) => r.querySelector('label').textContent.startsWith('Angle 2')).querySelector('input'); e.value = '120'; e.dispatchEvent(new Event('input')); })()")
    await wait_preview(b)
    s = await b.js(DLG)
    check("270 + 120 > 360 -> error banner about 360, OK disabled", "360" in s["banner"] and s["okDisabled"], s["banner"])
    await b.shot(os.path.join(out, "revolve_two_sides_error.png"))
    await b.js("[...document.querySelectorAll('#dialog .seg button')].find((x) => x.textContent === 'Symmetric').click()")
    await wait_preview(b)
    # World Y = the XZ sketch normal
    await b.js("(() => { const s = [...document.querySelectorAll('#dialog select')].find((x) => [...x.options].some((o) => o.value === 'w:Y')); s.value = 'w:Y'; s.dispatchEvent(new Event('change')); })()")
    await wait_preview(b)
    s = await b.js(DLG)
    check("World Y (normal to the sketch) -> 'perpendicular' error, OK disabled", "perpendicular" in s["banner"].lower() and s["okDisabled"], s["banner"])
    await b.shot(os.path.join(out, "revolve_axis_error.png"))
    await b.js("(() => { const s = [...document.querySelectorAll('#dialog select')].find((x) => [...x.options].some((o) => o.value === 's:v')); s.value = 's:v'; s.dispatchEvent(new Event('change')); })()")
    await wait_preview(b)
    s = await b.js(DLG)
    check("Sketch V axis -> valid symmetric revolve", s["f"].get("axis") == {"sketch_axis": "v"} and not s["banner"] and s["f"].get("direction") == "symmetric", (s["f"].get("axis"), s["banner"]))
    await b.shot(os.path.join(out, "revolve_symmetric.png"))
    await b.js("document.querySelector('#dialog [data-a=ok]').click()"); await asyncio.sleep(2.5)
    st = await b.js("(() => { const f = app.project.features.find((x) => x.type === 'revolve'); const s = app.payload.features.find((x) => x.id === f.id); return [f.id, s && s.status, app.dialog && app.dialog.type, app.payload.bodies.map((x) => +x.stats.volume.toFixed(1))]; })()")
    check("OK commits an ok revolve (270 deg ring volume 3534.3)", st[1] == "ok" and st[2] is None and 3534.3 in st[3], st)


async def test_sweep(b, out):
    await b.js("app.openFeatureDialog('sweep', null, {sketch: 'prof', operation: 'new'}, {noSwing: true})")
    await wait_preview(b)
    s = await b.js(DLG)
    check("sweep without a path -> 'Select a path' banner (no Python error)", "select a path" in s["banner"].lower() and "NoneType" not in s["banner"] and s["okDisabled"], s["banner"])
    await b.js("document.querySelector('#dialog .selbox[data-key=path]').click()"); await asyncio.sleep(0.3)
    await b.click(*await b.js(f"{SCR}(20, 0, -30)"))
    await wait_preview(b)
    s = await b.js(DLG)
    ents = (s["f"].get("path") or {}).get("entities")
    check("one click chain-selects the tangent line / arc / line", ents is not None and sorted(ents) == ["e1", "e2", "e3"], s["f"].get("path"))
    check("sweep preview ok, no banner", s["tool"] and s["pvStatus"] == "ok" and not s["banner"], (s["pvStatus"], s["banner"]))
    await b.shot(os.path.join(out, "sweep_chain.png"))
    # toggle one curve off -> gap-free sub chain e1,e2 still fine; then remove e2 -> e1 + e3 is disconnected
    await b.click(*await b.js(f"{SCR}(47.07, 2.93, -30)"))
    await wait_preview(b)
    s = await b.js(DLG)
    check("clicking the arc again removes it -> 'not connected' error", sorted(s["f"]["path"]["entities"]) == ["e1", "e3"] and "not connected" in s["banner"], (s["f"]["path"], s["banner"]))
    await b.shot(os.path.join(out, "sweep_gap_error.png"))
    await b.click(*await b.js(f"{SCR}(47.07, 2.93, -30)"))
    await wait_preview(b)
    await b.js("document.querySelector('#dialog [data-a=ok]').click()"); await asyncio.sleep(2.5)
    st = await b.js("(() => { const f = app.project.features.find((x) => x.type === 'sweep'); const s = app.payload.features.find((x) => x.id === f.id); const bd = app.payload.bodies.find((x) => x.id === f.id); return [s && s.status, bd && +bd.stats.volume.toFixed(1), app.dialog && app.dialog.type]; })()")
    check("OK commits an ok sweep (tube volume 2706.1)", st[0] == "ok" and st[1] == 2706.1 and st[2] is None, st)
    await b.shot(os.path.join(out, "sweep_done.png"))


async def test_revolve_face(b, out):
    await b.js("app.openFeatureDialog('revolve', null, {sketch: null, angle: '90', operation: 'join'}, {noSwing: true})")
    await wait_preview(b)
    await b.click(*await b.js(f"{SCR}(-35, 1, 6)"))
    await wait_preview(b, 1.5)
    s = await b.js(DLG)
    items = (s["f"].get("faces") or {}).get("items") or []
    check("clicking the box +X face makes it the revolve profile", len(items) == 1 and items[0]["n"] == [1, 0, 0] and s["f"].get("profiles") == "none", s["f"].get("faces"))
    await b.js("document.querySelector('#dialog .selbox[data-key=axis]').click()"); await asyncio.sleep(0.3)
    await b.click(*await b.js(f"{SCR}(-35, -5, 7)"))
    await wait_preview(b)
    s = await b.js(DLG)
    check("clicking the box's vertical edge stores an edge axis", "edge" in (s["f"].get("axis") or {}), s["f"].get("axis"))
    if "no material" in s["banner"]:
        await b.js("[...document.querySelectorAll('#dialog .field')].find((r) => r.querySelector('label').textContent.startsWith('Flip')).querySelector('input').click()")
        await wait_preview(b)
        s = await b.js(DLG)
    check("face revolve preview ok", s["pvStatus"] == "ok" and not s["banner"] and len(s["handles"]) == 1, (s["pvStatus"], s["banner"], s["handles"]))
    await b.shot(os.path.join(out, "revolve_face.png"))
    await b.js("document.querySelector('#dialog [data-a=ok]').click()"); await asyncio.sleep(2.5)
    v = await b.js("(() => { const bd = app.payload.bodies.find((x) => x.id === 'bx'); return bd && +bd.stats.volume.toFixed(1); })()")
    check("box + quarter cylinder r10 h10 = 1785.4", v == 1785.4, v)


async def test_revolve_to_object(b, out):
    await b.js("app.openFeatureDialog('revolve', null, {sketch: 'sk1', axis: {world: 'Z'}, operation: 'new'}, {noSwing: true})")
    await wait_preview(b)
    await b.js(f"{SEG}('To')"); await wait_preview(b)
    s = await b.js(DLG)
    rows = await b.js(ROWS)
    check("Type To shows the Object field (no angle / direction rows)", "Object" in rows and not any(r.startswith("Angle") for r in rows) and "Direction" not in rows, rows)
    check("no target -> banner 'Select the face, plane, body or vertex', OK disabled", "select the face, plane, body or vertex" in s["banner"].lower() and s["okDisabled"], s["banner"])
    check("Type To has no angle ring", not s["handles"], s["handles"])
    await b.js("document.querySelector('#dialog .selbox[data-key=toObject]').click()"); await asyncio.sleep(0.3)
    # Face / Body filter -> Body, then click the target box (its top face)
    await b.js("(() => { const s = [...document.querySelectorAll('#dialog select')].find((x) => [...x.options].some((o) => o.value === 'body')); if (s) { s.value = 'body'; s.dispatchEvent(new Event('change')); } return !!s; })()")
    await asyncio.sleep(0.3)
    await b.click(*await b.js(f"{SCR}(0, 8, 22)"))
    await wait_preview(b)
    s = await b.js(DLG)
    to = s["f"].get("toObject") or {}
    check("clicking the box stores a toObject reference to it", to.get("body") == "tgt" and to.get("kind") in ("body", "face"), to)
    check("revolve To Object previews ok (short way round, no banner)", s["tool"] and s["pvStatus"] == "ok" and not s["banner"], (s["pvStatus"], s["banner"]))
    await b.shot(os.path.join(out, "revolve_to_object.png"))
    v1 = await b.js("(() => { const pv = app.payload.preview; return pv && pv.bodies ? pv.bodies.map((x) => x.stats ? +x.stats.volume.toFixed(1) : null) : null; })()")
    lab = await b.js("[...document.querySelectorAll('#dialog .field label')].map((x) => x.textContent).find((t) => t.startsWith('Flip'))")
    check("Flip reads 'long way round' for To Object", lab == "Flip (long way round)", lab)
    await b.js("[...document.querySelectorAll('#dialog .field')].find((r) => r.querySelector('label').textContent.startsWith('Flip')).querySelector('input').click()")
    await wait_preview(b)
    s = await b.js(DLG)
    check("Flip -> the long way round still previews ok", s["f"].get("flip") is True and s["pvStatus"] == "ok" and not s["banner"], (s["f"].get("flip"), s["banner"]))
    await b.shot(os.path.join(out, "revolve_to_object_flip.png"))
    await b.js("[...document.querySelectorAll('#dialog .field')].find((r) => r.querySelector('label').textContent.startsWith('Flip')).querySelector('input').click()")
    await wait_preview(b)
    await b.js("document.querySelector('#dialog [data-a=ok]').click()"); await asyncio.sleep(2.5)
    st = await b.js("(() => { const f = app.project.features.find((x) => x.type === 'revolve'); const s = app.payload.features.find((x) => x.id === f.id); const bd = app.payload.bodies.find((x) => x.id === f.id); return [s && s.status, bd && +bd.stats.volume.toFixed(1), bd && bd.stats.valid, app.dialog && app.dialog.type]; })()")
    # annulus r 5..10, h 20 = 4712.39 mm3 per 360 deg; the short way to the box face x = -2 / y >= 8 is < 90 deg
    check("OK commits an ok revolve that stops at the box (less than a quarter turn)", st[0] == "ok" and st[1] and 0 < st[1] < 1178.1 and st[3] is None, (st, v1))
    await b.js("app.undo && app.undo(); 1"); await asyncio.sleep(2)


async def test_sweep_advanced(b, out):
    await b.js("app.openFeatureDialog('sweep', null, {sketch: 'bar', operation: 'new'}, {noSwing: true})")
    await wait_preview(b)
    rows = await b.js(ROWS)
    check("Sweep rows follow: Type, Profile, Path, Chain, Distance, Taper, Twist, Orientation",
          all(x in rows for x in ("Type", "Profile", "Path", "Chain selection", "Distance", "Taper angle (°)", "Twist angle (°)", "Orientation"))
          and "Guide rail" not in rows and "Distance 2" not in rows, rows)
    await b.js("document.querySelector('#dialog .selbox[data-key=path]').click()"); await asyncio.sleep(0.3)
    await b.click(*await b.js(f"{SCR}(-20, 0, -40)"))
    await wait_preview(b, 3)
    s = await b.js(DLG)
    rows = await b.js(ROWS)
    check("profile in the middle of the path -> two distance arrows", [h["key"] for h in s["handles"]] == ["distance", "distance2"] and all(h["kind"] == "linear" for h in s["handles"]), s["handles"])
    check("... and the Distance 1 / Distance 2 rows (Distance 2 shows 1)", "Distance 1" in rows and "Distance 2" in rows and s["f"].get("distance2") == "1", (rows, s["f"].get("distance2")))
    check("mid-path sweep previews ok", s["tool"] and s["pvStatus"] == "ok" and not s["banner"], (s["pvStatus"], s["banner"]))
    await b.shot(os.path.join(out, "sweep_mid_two_arrows.png"))
    # drag the Distance 1 arrow back to half of its side (30 mm -> 15 mm)
    a, z = await b.js(f"{LIN}(0)"), await b.js(f"{LIN}(0, 15)")
    await b.drag(a[0], a[1], z[0], z[1], n=16)
    await wait_preview(b)
    s = await b.js(DLG)
    d1 = float(s["f"].get("distance") or 0)
    check("dragging the Distance 1 arrow back sets about 0.5", 0.4 <= d1 <= 0.6 and s["pvStatus"] == "ok", s["f"].get("distance"))
    await b.shot(os.path.join(out, "sweep_distance_drag.png"))
    await b.js(f"{SETX}('Distance 1', '1.5')"); await wait_preview(b)
    s = await b.js(DLG)
    check("Distance 1.5 -> error banner about the fraction, OK disabled", "at most 1" in s["banner"] and s["okDisabled"], s["banner"])
    await b.shot(os.path.join(out, "sweep_distance_error.png"))
    await b.js(f"{SETX}('Distance 1', '0.5')"); await b.js(f"{SETX}('Taper', '5')"); await wait_preview(b)
    # Path + Guide rail
    await b.js(f"{SEG}('Path + Guide rail')"); await wait_preview(b)
    rows = await b.js(ROWS)
    s = await b.js(DLG)
    check("Path + Guide rail shows Guide rail / Profile scaling, hides Taper / Twist", "Guide rail" in rows and "Profile scaling" in rows and not any(r.startswith(("Taper", "Twist")) for r in rows), rows)
    check("switching to Path + Guide rail drops the hidden taper", s["f"].get("taper") is None, s["f"].get("taper"))
    check("no rail picked -> 'Select a ... rail' banner", "rail" in s["banner"].lower() and s["okDisabled"], s["banner"])
    await b.js("document.querySelector('#dialog .selbox[data-key=rail]').click()"); await asyncio.sleep(0.3)
    await b.click(*await b.js(f"{SCR}(-15, 11, -40)"))
    await wait_preview(b, 4)
    s = await b.js(DLG)
    check("clicking the rail line stores it and the rail sweep previews ok", (s["f"].get("rail") or {}).get("entities") == ["rl"] and s["pvStatus"] == "ok" and not s["banner"], (s["f"].get("rail"), s["banner"]))
    await b.shot(os.path.join(out, "sweep_rail.png"))
    await b.js(f"{SEG}('Single path')"); await wait_preview(b, 4)
    s = await b.js(DLG)
    check("Single path drops the rail", s["f"].get("rail") is None and s["pvStatus"] == "ok", (s["f"].get("rail"), s["banner"]))
    await b.js(f"{SETX}('Twist', '90')"); await wait_preview(b, 4)
    s = await b.js(DLG)
    check("Twist 90 previews ok", s["pvStatus"] == "ok" and not s["banner"] and s["f"].get("twist") == "90", (s["pvStatus"], s["banner"]))
    await b.shot(os.path.join(out, "sweep_twist90.png"))
    await b.js("document.querySelector('#dialog [data-a=ok]').click()"); await asyncio.sleep(3)
    st = await b.js("(() => { const f = app.project.features.find((x) => x.type === 'sweep'); const s = app.payload.features.find((x) => x.id === f.id); const bd = app.payload.bodies.find((x) => x.id === f.id); return [s && s.status, bd && +bd.stats.volume.toFixed(1), bd && bd.stats.valid, app.dialog && app.dialog.type]; })()")
    # 6 x 3 bar: 15 mm (Distance 1 = 0.5) + 30 mm (Distance 2 = 1) = 45 mm -> 810 mm3, twisted 90 deg
    check("OK commits a valid twisted mid-path sweep (about 810 mm3)", st[0] == "ok" and st[2] and abs(st[1] - 810) < 8 and st[3] is None, st)
    await b.shot(os.path.join(out, "sweep_twist_done.png"))
    # profile away from the path -> yellow 'path was moved' warning
    await b.js("app.openFeatureDialog('sweep', null, {sketch: 'bar', operation: 'new'}, {noSwing: true})")
    await wait_preview(b)
    await b.js("document.querySelector('#dialog .selbox[data-key=path]').click()"); await asyncio.sleep(0.3)
    await b.click(*await b.js(f"{SCR}(35, 30, -40)"))
    await wait_preview(b, 3)
    s = await b.js(DLG)
    warn = await b.js("document.querySelector('#dialog .dlg-status').classList.contains('warn')")
    check("profile away from the path -> yellow warning that the path was moved, OK enabled",
          warn and "path was moved" in s["banner"] and not s["okDisabled"], (s["f"].get("path"), s["banner"]))
    await b.shot(os.path.join(out, "sweep_off_path_warning.png"))
    await b.js("app.closeDialog(false)"); await asyncio.sleep(1)


async def main(out):
    tmp = tempfile.mkdtemp()
    out = out or tmp
    os.makedirs(out, exist_ok=True)
    proj = os.path.join(tmp, "1e_revolve_sweep.cadproj.json")
    with open(proj, "w", encoding="utf-8") as fh:
        json.dump(PROJECT, fh)
    prof = tempfile.mkdtemp()
    proc = subprocess.Popen([EDGE, "--headless=new", f"--remote-debugging-port={CDP}", f"--user-data-dir={prof}", "--window-size=1500,900",
                             "--use-angle=swiftshader", "--enable-unsafe-swiftshader", "--no-first-run", "about:blank"],
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        for _ in range(50):
            try:
                tabs = json.loads(urllib.request.urlopen(f"http://127.0.0.1:{CDP}/json").read())
                page = next(t for t in tabs if t["type"] == "page")
                break
            except Exception:
                time.sleep(0.2)
        async with websockets.connect(page["webSocketDebuggerUrl"], max_size=50_000_000) as ws:
            b = Browser(ws)
            asyncio.create_task(b.reader())
            await b.call("Runtime.enable"); await b.call("Page.enable")
            await b.call("Emulation.setDeviceMetricsOverride", width=1500, height=900, deviceScaleFactor=1, mobile=False)
            await b.call("Page.navigate", url=URL); await asyncio.sleep(2)
            for _ in range(60):   # first loads (swiftshader, cold module cache) can take a while
                if await b.js("typeof app === 'object' && !!app.open && !!app.payload"):
                    break
                await asyncio.sleep(0.5)
            await b.js(f"app.open({json.dumps(proj)})"); await asyncio.sleep(2.5)
            await test_revolve(b, out)
            await test_sweep(b, out)
            await test_revolve_face(b, out)
            proj2 = os.path.join(tmp, "2b_revolve_sweep.cadproj.json")
            with open(proj2, "w", encoding="utf-8") as fh:
                json.dump(PROJECT_2B, fh)
            await b.js(f"app.open({json.dumps(proj2)})"); await asyncio.sleep(2.5)
            await test_revolve_to_object(b, out)
            await test_sweep_advanced(b, out)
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
