"""Browser test for the Stage 2 / 2G Pattern / Move UX (Pattern on Path, suppression dots, client-side ghosts,
drag handles, Move types with the triad, Point to Point, Align).

    FORGE_URL=http://127.0.0.1:9113/ FORGE_CDP=10113 .venv/Scripts/python tests/pattern_move_browser.py [out_dir]

Needs a running CompuCAD server (FORGE_URL) and Edge. Opens a scratch project written to a temp dir (the user's
projects are not touched) and drives the dialogs with real CDP mouse / keyboard input:
  - Pattern on Path from the toolbar: Boss ticked, the path arc clicked in the canvas, 6 instances over the arc;
    clicking an instance dot suppresses it (one boss less), Restore all brings it back.
  - Rectangular pattern: dragging the Direction 1 arrow shows the ghost copies while dragging and writes the
    spacing; clicking dot [1, 0] skips that instance.
  - Circular pattern (Type Angle): dragging the angle ring writes the total angle.
  - Move / Copy (Free): the triad X arrow drag translates the cube, the Z ring turns it about its centre.
  - Move Point to Point: cube corner -> plate corner; after the plate width parameter changes the cube follows.
  - Align (from the MODIFY menu): cube bottom face onto the plate top face.
Screenshots go to out_dir (default: a temp dir). Exit code 0 when every check passes.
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
from manip_browser import CDP, EDGE, SCR, URL, Browser  # noqa: E402
from pattern_browser import DLG, MODEL, click_js, field, seg, tick_feature, type_into  # noqa: E402
import pattern_browser as pb  # noqa: E402

PROJECT = {
    "format": "cadproj", "version": 1, "name": "2G pattern/move test", "units": "mm", "material": "PLA",
    "parameters": {"w": {"expr": "60"}},
    "features": [
        {"id": "plate", "type": "box", "name": "Plate", "size": ["w", 40, 5], "operation": "new"},
        {"id": "skb", "type": "sketch", "plane": {"ref": "XY", "offset": "5"}, "points": {"c": [20, -10]},
         "entities": [{"id": "c1", "type": "circle", "c": "c", "r": 3}], "constraints": []},
        {"id": "boss", "type": "extrude", "name": "Boss", "sketch": "skb", "profiles": "auto", "distance": "6", "operation": "join"},
        {"id": "skp", "type": "sketch", "name": "PathSketch", "plane": {"ref": "XY", "offset": "5"},
         "points": {"pc": [0, -10], "p1": [20, -10], "p2": [-20, -10]},
         "entities": [{"id": "a1", "type": "arc", "c": "pc", "p1": "p1", "p2": "p2"}], "constraints": []},
        {"id": "cube", "type": "box", "name": "Cube", "size": [10, 10, 10], "position": [0, 50, 0], "operation": "new"},
    ],
    "bodies": {}, "rollback": None,
}

check = pb.check
BOSS = 3.0 ** 2 * 3.141592653589793 * 6   # one boss: 169.6 mm^3

# screen position of a handle's grab point (first hit mesh) by key
HPOS = """((k) => { const V = app.viewer; V._placeManip(); const w = V._handleByKey(k); if (!w || !w.hits.length) return null;
  const p = w.hits[0].getWorldPosition(new (V.target.constructor)()); const s = V.toScreen(p), r = V.canvas.getBoundingClientRect();
  return s.behind ? null : [s.x + r.left, s.y + r.top]; })"""
# screen offset of moving `dist` world units along a linear handle's direction
HDIR = """((k, dist) => { const V = app.viewer, w = V._handleByKey(k); const a = w.anchor(); const b = a.clone().addScaledVector(w.dir, dist);
  const sa = V.toScreen(a), sb = V.toScreen(b); return [sb.x - sa.x, sb.y - sa.y]; })"""
# screen points along an angle handle's ring from its current value to value + deg
RING = """((k, deg, n) => { const V = app.viewer, w = V._handleByKey(k); V._placeManip(); const r = V.canvas.getBoundingClientRect();
  const R = w.R * w.ring.scale.x, out = [];
  for (let i = 0; i <= n; i++) { const a = ((+w.value || 0) + deg * i / n) * Math.PI / 180;
    const p = w.origin.clone().addScaledVector(w.u, R * Math.cos(a)).addScaledVector(w.w, R * Math.sin(a));
    const s = V.toScreen(p); out.push([s.x + r.left, s.y + r.top]); } return out; })"""
HANDLES = "app.viewer.getHandles().map((h) => h.key)"
GHOST = "(() => { const w = app.viewer._handleByKey('ghost'); return w && w.mesh ? w.mesh.count : 0; })()"
STATUS = """(async () => { const r = await fetch('/api/rebuild', { method: 'POST', headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ project: app.project, have: [...app.viewer.meshCache.keys()] }) });
  const p = await r.json(), fid = app.dialog ? app.dialog.f.id : app.project.features[app.project.features.length - 1].id;
  return p.features.find((s) => s.id === fid) || {}; })()"""


async def hpos(b, key):
    return await b.js(f"{HPOS}({json.dumps(key)})")


async def drag_linear(b, key, dist, ghost_probe=None):
    """Drag a linear handle by `dist` world units with real mouse moves; returns the ghost count seen mid-drag."""
    p0 = await hpos(b, key)
    dx, dy = await b.js(f"{HDIR}({json.dumps(key)}, {dist})")
    n = 14
    pts = [(p0[0] + dx * k / n, p0[1] + dy * k / n) for k in range(n + 1)]
    await b.mouse("mouseMoved", *pts[0]); await asyncio.sleep(0.15)
    await b.mouse("mousePressed", *pts[0], "left", 1)
    seen = 0
    for i, p in enumerate(pts[1:]):
        await b.mouse("mouseMoved", *p, "left", 1); await asyncio.sleep(0.04)
        if i == n // 2:
            seen = await b.js(GHOST)
            if ghost_probe:
                await ghost_probe()
    await b.mouse("mouseReleased", *pts[-1], "left", 0); await asyncio.sleep(2.5)
    return seen


async def drag_ring(b, key, deg):
    pts = await b.js(f"{RING}({json.dumps(key)}, {deg}, 24)")
    await b.mouse("mouseMoved", *pts[0]); await asyncio.sleep(0.15)
    await b.mouse("mousePressed", *pts[0], "left", 1)
    seen = 0
    for i, p in enumerate(pts[1:]):
        await b.mouse("mouseMoved", *p, "left", 1); await asyncio.sleep(0.04)
        if i == 12:
            seen = await b.js(GHOST)
    await b.mouse("mouseReleased", *pts[-1], "left", 0); await asyncio.sleep(2.5)
    return seen


async def choose(b, label, value):
    """Pick `value` in the drop-down of the dialog row `label` (native pop-ups cannot be driven headless: set + change)."""
    ok_ = await b.js(f"(() => {{ const s = ({field(label)}).querySelector('select'); s.focus(); s.value = {json.dumps(value)}; s.dispatchEvent(new Event('change')); return s.value === {json.dumps(value)}; }})()")
    check(f"{label} = {value}", ok_)
    await asyncio.sleep(2.5)


async def ok(b):
    await click_js(b, "app.dialog.el.querySelector('[data-a=ok]')", "OK")
    await asyncio.sleep(2.5)


async def run(b, out):
    shot = lambda n: b.shot(os.path.join(out, n))  # noqa: E731
    plate0 = (await b.js(MODEL))["bodies"]["plate"][0]
    # ---------------------------------------------------------------- pattern on path (toolbar button)
    await click_js(b, "document.querySelector('.tbtn[data-tool=pattern_path]')", "Pattern on Path toolbar button")
    await asyncio.sleep(2.5)
    d = await b.js(DLG)
    check("Pattern on Path dialog opens from the toolbar (error: select features)", d and d["type"] == "pattern_path" and d["err"], d and d["banner"])
    check("path dialog rows: Path / Distribution / Quantity / Start point / Orientation / Suppressed / Compute",
          d and all(x in d["labels"] for x in ("Path", "Distribution", "Quantity", "Start point (0–1)", "Orientation", "Suppressed", "Compute")), d and d["labels"])
    await tick_feature(b, "Boss")
    d = await b.js(DLG)
    check("Boss ticked, no path yet: error asks for a path", d["err"] and "path" in d["banner"].lower(), d["banner"])
    await click_js(b, "app.dialog.el.querySelector('.selbox[data-key=path]')", "path box")
    await b.click(*await b.js(f"{SCR}(0, 10, 5)")); await asyncio.sleep(1)
    await type_into(b, "Quantity", "6")
    d, m = await b.js(DLG), await b.js(MODEL)
    check("clicking the arc sets the path", (d["f"].get("path") or {}).get("sketch") == "skp", d["f"].get("path"))
    check("6 bosses spread over the arc (5 new ones on the plate)", m["status"] == "ok" and abs(m["bodies"]["plate"][0] - (plate0 + 5 * BOSS)) < 2, (m["status"], m["message"], m["bodies"]["plate"], plate0))
    st = await b.js(STATUS)
    check("status lists 6 instances", len(st.get("instances") or []) == 6, st.get("instances"))
    keys = await b.js(HANDLES)
    dots = [k for k in keys if k.startswith("inst:")]
    check("5 instance dots drawn (not on the original)", len(dots) == 5, keys)
    await shot("path_six.png")
    p = await hpos(b, "inst:2")
    check("dot 2 on screen", p is not None)
    await b.click(*p); await asyncio.sleep(2.5)
    d, m = await b.js(DLG), await b.js(MODEL)
    check("clicking dot 2 suppresses it: skip [2], one boss fewer", d["f"].get("skip") == [2] and abs(m["bodies"]["plate"][0] - (plate0 + 4 * BOSS)) < 2, (d["f"].get("skip"), m["bodies"]["plate"]))
    check("Suppressed row says 1 suppressed", "1 suppressed" in await b.js("app.dialog.el.textContent"))
    await shot("path_dot_suppressed.png")
    await b.click(*await hpos(b, "inst:2")); await asyncio.sleep(2.5)
    d = await b.js(DLG)
    check("clicking the grey dot again restores it", not d["f"].get("skip"), d["f"].get("skip"))
    await b.click(*await hpos(b, "inst:4")); await asyncio.sleep(2)
    await click_js(b, "app.dialog.el.querySelector('.skip-restore')", "Restore all")
    await asyncio.sleep(2.5)
    d, m = await b.js(DLG), await b.js(MODEL)
    check("Restore all clears the suppression", not d["f"].get("skip") and abs(m["bodies"]["plate"][0] - (plate0 + 5 * BOSS)) < 2, (d["f"].get("skip"), m["bodies"]["plate"]))
    await seg(b, "Orientation", "Path direction")
    m = await b.js(MODEL)
    check("Orientation Path direction builds", m["status"] == "ok", (m["status"], m["message"]))
    await click_js(b, "app.dialog.el.querySelector('[data-a=cancel]')", "Cancel")
    await asyncio.sleep(2)
    # ---------------------------------------------------------------- rectangular pattern: arrow drag, ghost, dot
    await b.js("app.openFeatureDialog('pattern_rect', null, null, {noSwing: true})"); await asyncio.sleep(2.5)
    await tick_feature(b, "Boss")
    await seg(b, "Direction type", "One side")
    await click_js(b, f"({field('Flip')}).querySelector('input')", "Flip")   # Direction 1 = -X (the boss sits at x = 20)
    await asyncio.sleep(2.5)
    d = await b.js(DLG)
    check("rect pattern of Boss along -X builds", not d["err"] and not d["warn"], d["banner"])
    keys = await b.js(HANDLES)
    check("rect: spacing arrow + ghost + 2 dots", "spacing1" in keys and "ghost" in keys and len([k for k in keys if k.startswith("inst:")]) == 2, keys)
    seen = await drag_linear(b, "spacing1", 10)   # arrow tip at 20 (2 x 10) -> 30: spacing 15
    d, m = await b.js(DLG), await b.js(MODEL)
    check("ghost copies follow the arrow during the drag (2 instances)", seen == 2, seen)
    check("after the drag the ghost is gone", await b.js(GHOST) == 0)
    sp = float(d["f"]["spacing1"])
    check("dragging the arrow by 10 sets spacing ~15", abs(sp - 15) < 1.01, d["f"]["spacing1"])
    check("pattern rebuilt with the new spacing", m["status"] == "ok" and abs(m["bodies"]["plate"][0] - (plate0 + 2 * BOSS)) < 2, (m["status"], m["message"]))
    await shot("rect_arrow_drag.png")
    await b.click(*await hpos(b, "inst:[1,0]")); await asyncio.sleep(2.5)
    d, m = await b.js(DLG), await b.js(MODEL)
    check("dot [1, 0] skips that instance (acceptance: skip [1,0] removes one)", d["f"].get("skip") == [[1, 0]] and abs(m["bodies"]["plate"][0] - (plate0 + BOSS)) < 2, (d["f"].get("skip"), m["bodies"]["plate"]))
    await shot("rect_skip_10.png")
    await ok(b)
    m = await b.js(MODEL)
    check("OK commits the rectangular pattern with the skip", m["status"] == "ok" and abs(m["bodies"]["plate"][0] - (plate0 + BOSS)) < 2, m["status"])
    # ---------------------------------------------------------------- circular pattern: angle ring
    await b.js("app.openFeatureDialog('pattern_circ', null, null, {noSwing: true})"); await asyncio.sleep(2.5)
    await tick_feature(b, "Boss")
    await seg(b, "Type", "Angle")
    await type_into(b, "Quantity", "3")
    await type_into(b, "Total angle", "60")
    keys = await b.js(HANDLES)
    check("circ Angle: angle ring shown", "angle" in keys, keys)
    seen = await drag_ring(b, "angle", 30)
    d = await b.js(DLG)
    check("dragging the ring by +30 deg writes total angle ~90", abs(float(d["f"]["angle"]) - 90) <= 2, d["f"]["angle"])
    check("ring drag showed the ghost copies", seen == 2, seen)
    await shot("circ_ring.png")
    await click_js(b, "app.dialog.el.querySelector('[data-a=cancel]')", "Cancel")
    await asyncio.sleep(2)
    # ---------------------------------------------------------------- move (free): triad
    await b.click(*await b.js(f"{SCR}(1, 51, 10)")); await asyncio.sleep(0.5)
    await b.js("app.openFeatureDialog('move', null, null, {noSwing: true})"); await asyncio.sleep(2.5)
    d = await b.js(DLG)
    check("move opens as Free move with the cube", d["f"].get("moveType") == "free" and d["f"].get("bodies") == ["cube"], d["f"])
    keys = await b.js(HANDLES)
    check("triad: 3 arrows, 3 squares, 3 rings", all(f"move.{k}" in keys for k in ("tx", "ty", "tz", "pxy", "pyz", "pzx", "rx", "ry", "rz")), keys)
    seen = await drag_linear(b, "move.tx", 20)
    d, m = await b.js(DLG), await b.js(MODEL)
    tx = float(d["f"]["translate"][0])
    check("dragging the X arrow by 20 writes translate X ~20", abs(tx - 20) <= 1.01, d["f"]["translate"])
    check("ghost of the cube follows the arrow", seen == 1, seen)
    check("the cube moved along X", m["status"] == "ok" and abs(m["bodies"]["cube"][2][0] - (-5 + tx)) < 0.05, m["bodies"]["cube"])
    keys = await b.js(HANDLES)
    p = await hpos(b, "move.tx")
    check("the triad follows the moved cube", p is not None and abs((await b.js(f"{SCR}({tx + 0}, 55, 5)"))[0] - p[0]) < 200, p)
    await drag_ring(b, "move.rz", 45)
    d, m = await b.js(DLG), await b.js(MODEL)
    az = float(d["f"]["angles"][2])
    check("Z ring drag writes Z angle ~45", abs(az - 45) <= 2, d["f"]["angles"])
    check("the cube turned in place (bbox ~14.1 wide, centre kept)", m["status"] == "ok" and abs(m["bodies"]["cube"][1][0] - 14.14) < 0.4
          and abs((m["bodies"]["cube"][2][0] + m["bodies"]["cube"][2][3]) / 2 - tx) < 0.05, m["bodies"]["cube"])
    await shot("move_free_triad.png")
    # type Rotate: one ring about Z
    await choose(b, "Move type", "rotate")
    keys = await b.js(HANDLES)
    check("Rotate type: single angle ring", keys == ["ghost", "rotateAngle"] or (set(keys) == {"ghost", "rotateAngle"}), keys)
    await drag_ring(b, "rotateAngle", 30)
    d = await b.js(DLG)
    check("Rotate ring drag writes the angle ~30", abs(float(d["f"]["rotateAngle"]) - 30) <= 2, d["f"].get("rotateAngle"))
    # ---------------------------------------------------------------- point to point
    await choose(b, "Move type", "point_to_point")
    d = await b.js(DLG)
    check("Point to Point: error asks for the origin point", d["err"] and "origin point" in d["banner"].lower(), d["banner"])
    await click_js(b, "app.dialog.el.querySelector('.selbox[data-key=from]')", "origin point box")
    await b.click(*await b.js(f"{SCR}(5, 45, 10)")); await asyncio.sleep(2)
    d = await b.js(DLG)
    check("cube corner picked as a vertex reference with its 3 face normals", (d["f"].get("from") or {}).get("kind") == "vertex" and len(d["f"]["from"].get("n") or []) == 3, d["f"].get("from"))
    check("the Target box became active", await b.js("app.dialog.activeField") == "to")
    await b.click(*await b.js(f"{SCR}(30, 20, 5)")); await asyncio.sleep(2.5)
    d, m = await b.js(DLG), await b.js(MODEL)
    check("target = plate corner (vertex)", (d["f"].get("to") or {}).get("kind") == "vertex", d["f"].get("to"))
    bb = m["bodies"]["cube"][2]
    # picked corner = (x max, y min, z max) of the cube
    check("cube corner now on the plate corner (30, 20, 5)", m["status"] == "ok" and abs(bb[3] - 30) < 0.05 and abs(bb[1] - 20) < 0.05 and abs(bb[5] - 5) < 0.05, bb)
    await shot("move_p2p.png")
    await ok(b)
    await b.js("app.project.parameters.w.expr = '80'; app.rebuild()"); await asyncio.sleep(3)
    m = await b.js(MODEL)
    bb = m["bodies"]["cube"][2]
    check("acceptance: after w = 80 the cube follows the plate corner (x max 40)", m["status"] == "ok" and abs(bb[3] - 40) < 0.05, (m["status"], m["message"], bb))
    await b.js("app.project.parameters.w.expr = '60'; app.rebuild()"); await asyncio.sleep(3)
    # ---------------------------------------------------------------- align (MODIFY menu)
    await click_js(b, "[...document.querySelectorAll('.tbtn')].find((x) => x.dataset.tool === 'move').parentElement.querySelector('.tbtn.more')", "MODIFY more menu")
    await asyncio.sleep(0.6)
    item = await b.js("(() => { const it = [...document.querySelectorAll('#ctx-menu button')].find((e) => e.textContent.trim().startsWith('Align')); if (!it) return null; const r = it.getBoundingClientRect(); return [r.left + r.width / 2, r.top + r.height / 2]; })()")
    if item:
        await b.click(*item)
    else:
        await b.js("app.runTool('align')")
    check("Align listed in the MODIFY menu", item is not None)
    await asyncio.sleep(2.5)
    d = await b.js(DLG)
    check("Align dialog open, error asks for bodies", d and d["type"] == "align" and d["err"], d and d["banner"])
    # the cube now sits at x 20..30, y 20..30, z -5..5 (point-to-point move above)
    await b.click(*await b.js(f"{SCR}(25, 25, 5)")); await asyncio.sleep(1.5)   # select the cube
    d = await b.js(DLG)
    check("Align: clicking the cube selects it", d["f"].get("bodies") == ["cube"], d["f"].get("bodies"))
    await click_js(b, "app.dialog.el.querySelector('.selbox[data-key=from]')", "From box")
    await b.click(*await b.js(f"{SCR}(25, 25, 5)")); await asyncio.sleep(1.5)   # cube top face
    d = await b.js(DLG)
    check("From = the cube's top face", (d["f"].get("from") or {}).get("kind") == "face" and d["f"]["from"]["face"].get("body") == "cube", d["f"].get("from"))
    check("the To box became active", await b.js("app.dialog.activeField") == "to")
    await b.click(*await b.js(f"{SCR}(0, -8, 5)")); await asyncio.sleep(2.5)   # plate top face (in front of the XZ origin plane)
    d, m = await b.js(DLG), await b.js(MODEL)
    check("To = the plate's top face", (d["f"].get("to") or {}).get("kind") == "face" and d["f"]["to"]["face"].get("body") == "plate", d["f"].get("to"))
    bb = m["bodies"]["cube"][2]
    # centred on the top face's centroid (slightly off (0, 0): the boss footprints are not part of that face)
    check("align: faces mate, the cube stands on the plate at its top face centroid", m["status"] == "ok"
          and abs(bb[2] - 5) < 0.05 and abs(bb[5] - 15) < 0.05 and max(abs(a - c) for a, c in zip(bb, [-5, -5, 5, 5, 5, 15])) < 0.5, (m["status"], m["message"], bb))
    await click_js(b, f"({field('Angle (°)')}).querySelector('input')", "Align angle")
    await type_into(b, "Angle (°)", "45")
    m = await b.js(MODEL)
    check("Align angle 45 turns the cube about the mate normal", m["status"] == "ok" and abs(m["bodies"]["cube"][1][0] - 14.14) < 0.05, m["bodies"]["cube"])
    await shot("align.png")
    await ok(b)


async def main(out):
    tmp = tempfile.mkdtemp()
    out = out or tmp
    os.makedirs(out, exist_ok=True)
    proj = os.path.join(tmp, "pattern_2g.cadproj.json")
    with open(proj, "w", encoding="utf-8") as fh:
        json.dump(PROJECT, fh)
    prof = tempfile.mkdtemp()
    proc = subprocess.Popen([EDGE, "--headless=new", f"--remote-debugging-port={CDP}", f"--user-data-dir={prof}", "--window-size=1500,900",
                             "--use-angle=swiftshader", "--enable-unsafe-swiftshader", "--no-first-run", "about:blank"],
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        for _ in range(100):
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
            for _ in range(60):   # the app module can take a while to load in a fresh headless profile
                if await b.js("typeof window.app === 'object' && typeof app.open === 'function'"):
                    break
                await asyncio.sleep(0.5)
            await asyncio.sleep(1)
            await b.js(f"app.open({json.dumps(proj)})"); await asyncio.sleep(2.5)
            await b.js("app.scheduleSave = () => {}; 1")
            await run(b, out)
            for line in b.logs:
                print(line)
            check("no JS exceptions", not b.logs, len(b.logs))
    finally:
        subprocess.run(["taskkill", "/T", "/F", "/PID", str(proc.pid)], capture_output=True)
        proc.kill()
        subprocess.run(["powershell", "-NoProfile", "-Command", "Get-CimInstance Win32_Process -Filter \"Name='msedge.exe'\" | Where-Object { $_.CommandLine -like "
                        f"'*{prof}*' }} | ForEach-Object {{ Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }}"], capture_output=True)
    print(f"screenshots: {out}")
    print("PASSED" if not pb.FAILS else f"FAILED: {len(pb.FAILS)} check(s)")
    return 1 if pb.FAILS else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main(sys.argv[1] if len(sys.argv) > 1 else None)))
