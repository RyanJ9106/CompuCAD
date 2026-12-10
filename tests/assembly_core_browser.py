"""Stage 5.0 components end to end in the browser: picks on a moved component are stored in its own frame.

    FORGE_URL=http://127.0.0.1:9185/ FORGE_CDP=10185 .venv/Scripts/python tests/assembly_core_browser.py [out_dir]

Needs a running CompuCAD server (FORGE_URL) and Edge (helpers from tests/manip_browser.py). Opens a scratch project
(two boxes: Base 40 x 40 x 10 at the origin, Block 20 x 20 x 10 centred at x = 60) and, with real clicks:
  1. Browser tree: select a body row, right-click the Components folder > New Component from 1 selected body (twice:
     Base -> c1, Block -> c2).
  2. Right-click c2 > Move: drag the triad's Y arrow and Z ring, then Capture Position (one undo step, no timeline
     entry); the payload placement matches the dragged one.
  3. Right-click the moved Block's top face > Create sketch on this face: the stored face plane spec (point, q,
     normal) is in the component's frame; a 2-point rectangle drawn on it has its corners in local sketch
     coordinates; extruded 5 mm (join) it sits on the face (local bbox z 0..15 over x 55..65).
  4. Move c2 again (triad + Capture): every feature stays ok, the body is drawn at the new placement (mesh matrix,
     world bbox) and the sketch is drawn with it.
  5. Fillet: click an edge of the moved Block (stored edge item in local coordinates); Hole: click its top face
     (points3d local). Both build; every feature ok. The page logs no JS exception or console.error.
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

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(errors="replace")

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from manip_browser import EDGE, URL, CDP, SCR, Browser, check, FAILS  # noqa: E402

PROJECT = {
    "format": "cadproj", "version": 1, "name": "Stage 5.0 components", "units": "mm", "material": "PLA",
    "parameters": {},
    "features": [
        {"id": "b1", "type": "box", "name": "Base", "size": [40, 40, 10], "position": [0, 0, 0], "centered": True, "operation": "new"},
        {"id": "b2", "type": "box", "name": "Block", "size": [20, 20, 10], "position": [60, 0, 0], "centered": True, "operation": "new"},
    ],
    "bodies": {"b1": {"name": "Base", "color": "#7fa7c9"}, "b2": {"name": "Block", "color": "#c49a6c"}}, "rollback": None,
}

OK = "document.querySelector('#dialog [data-a=ok]')"
STATE = """(() => ({features: app.payload.features.map((s) => [s.id, s.status, s.message || '']),
  bodies: app.payload.bodies.map((x) => ({id: x.id, vol: x.stats && x.stats.volume, bbox: x.stats && x.stats.bbox, valid: x.stats && x.stats.valid})),
  dialog: app.dialog && app.dialog.type, n: app.project.features.length,
  placements: app.payload.placements || null, comps: JSON.parse(JSON.stringify(app.project.components || null))}))()"""
UV = """((u, v) => { const s = app.sketcher.screenOf(u, v), r = app.viewer.canvas.getBoundingClientRect(); return [s.x + r.left, s.y + r.top]; })"""
# a local (component-frame) point of body b2 -> page px where it is drawn
SCR_LOCAL = """((x, y, z) => { const V = app.viewer, r = V.canvas.getBoundingClientRect(); const p = new (V.target.constructor)(x, y, z);
  const M = app.bodyMatrix('b2'); if (M) p.applyMatrix4(M); const s = V.toScreen(p); return [s.x + r.left, s.y + r.top]; })"""
# the drawn matrix of body b2 (16 numbers, row-major) or null
DRAWN = """(() => { const b = app.viewer.bodies.get('b2'); if (!b || b.mesh.matrixAutoUpdate) return null; const e = b.mesh.matrix.elements;
  return [e[0], e[4], e[8], e[12], e[1], e[5], e[9], e[13], e[2], e[6], e[10], e[14], e[3], e[7], e[11], e[15]]; })()"""


def matmul(A, B):
    return [sum(A[4 * i + k] * B[4 * k + j] for k in range(4)) for i in range(4) for j in range(4)]


def apply(M, p):
    return [M[4 * i] * p[0] + M[4 * i + 1] * p[1] + M[4 * i + 2] * p[2] + M[4 * i + 3] for i in range(3)]


def close(a, b, tol):
    return a is not None and b is not None and len(a) == len(b) and all(abs(x - y) <= tol for x, y in zip(a, b))


async def wait_app(b):
    for _ in range(120):
        if await b.js("typeof window.app === 'object' && !!window.app && typeof window.app.open === 'function'"):
            return True
        await asyncio.sleep(0.5)
    return False


async def el_xy(b, expr):
    return await b.js(f"(() => {{ const e = {expr}; if (!e) return null; e.scrollIntoView({{block: 'nearest'}}); const r = e.getBoundingClientRect(); return [r.left + r.width / 2, r.top + r.height / 2]; }})()")


async def click_el(b, expr, wait=0.6):
    xy = await el_xy(b, expr)
    if xy is None:
        return False
    await b.click(*xy)
    await asyncio.sleep(wait)
    return True


async def right_click(b, x, y, wait=0.8):
    await b.mouse("mouseMoved", x, y); await asyncio.sleep(0.15)
    await b.mouse("mousePressed", x, y, button="right", buttons=2)
    await b.mouse("mouseReleased", x, y, button="right", buttons=0)
    await asyncio.sleep(wait)


async def menu(b, text_prefix):
    """Click the context-menu entry whose text starts with text_prefix."""
    return await click_el(b, f"[...document.querySelectorAll('#ctx-menu button')].find((x) => x.offsetParent && x.textContent.startsWith({json.dumps(text_prefix)}))", 1.0)


async def view(b, d):
    await b.js(f"(() => {{ const V = app.viewer, T = V.target.constructor; V.setView(new T({d[0]}, {d[1]}, {d[2]}), new T(0, 0, 1)); }})()")
    await asyncio.sleep(0.8)
    await b.js("app.viewer.fit()")
    await asyncio.sleep(0.8)


async def settle(b, extra=0.5):
    for _ in range(80):
        if not await b.js("!!(app._rbBusy || app._pvT || (app.sketcher && app.sketcher._inflight))"):
            break
        await asyncio.sleep(0.25)
    await asyncio.sleep(extra)


async def commit(b, name, out):
    await asyncio.sleep(2.5)
    await b.shot(os.path.join(out, f"{name}_dialog.png"))
    await click_el(b, OK)
    await asyncio.sleep(1)
    await settle(b, 2)
    s = await b.js(STATE)
    bad = [f for f in s["features"] if f[1] != "ok"]
    check(f"{name}: committed, every feature ok", s["dialog"] is None and not bad, (s["dialog"], bad))
    return s


async def new_component_from_row(b, body_name):
    row = f"[...document.querySelectorAll('#browser-tree .tnode')].find((x) => x.querySelector('.name') && x.querySelector('.name').textContent === {json.dumps(body_name)} && x.querySelector('.swatch'))"
    await click_el(b, row)
    xy = await el_xy(b, "document.querySelector('#browser-tree .tsection[data-section=components]')")
    await right_click(b, *xy)
    return await menu(b, "New Component from 1 selected")


async def triad_move(b, out, tag, dy, rz):
    """Right-click c2 > Move, drag the Y arrow by dy (mm) and the Z ring by rz (deg), Capture Position."""
    xy = await el_xy(b, "document.querySelector('#browser-tree .tcomp[data-comp=c2]')")
    await right_click(b, *xy)
    await menu(b, "Move")
    keys = await b.js("app.viewer.getHandles().map((h) => h.key)")
    check(f"{tag}: Move shows the component triad", len(keys) == 9 and "cm.ty" in keys and "cm.rz" in keys, keys)
    undo0 = await b.js("app.undoStack.length")
    grab = "((k) => { const V = app.viewer, w = V.manip.handles.find((h) => h.key === k), p = w.anchor().addScaledVector(w.dir, 40 * V._wpp(w.origin)), s = V.toScreen(p), r = V.canvas.getBoundingClientRect(); return [s.x + r.left, s.y + r.top]; })"
    at = "((k, t) => { const V = app.viewer, w = V.manip.handles.find((h) => h.key === k), p = w.origin.clone().addScaledVector(w.dir, t + 40 * V._wpp(w.origin)), s = V.toScreen(p), r = V.canvas.getBoundingClientRect(); return [s.x + r.left, s.y + r.top]; })"
    await b.drag(*await b.js(f"{grab}('cm.ty')"), *await b.js(f"{at}('cm.ty', {dy})"), n=16)
    await asyncio.sleep(0.6)
    ring = """((a) => { const V = app.viewer, w = V.manip.handles.find((h) => h.key === 'cm.rz'), r = V.canvas.getBoundingClientRect(), R = w.R * V._wpp(w.origin);
       const p = w.origin.clone().addScaledVector(w.u, R * Math.cos(a * Math.PI / 180)).addScaledVector(w.w, R * Math.sin(a * Math.PI / 180));
       const s = V.toScreen(p); return [s.x + r.left, s.y + r.top]; })"""
    if rz:
        await b.drag_path([await b.js(f"{ring}({rz * k / 18})") for k in range(19)])
        await asyncio.sleep(0.6)
    live = await b.js(DRAWN)
    tri = await b.js("(() => { const t = app.viewer.manip.handles.find((h) => h.key === 'cm.ty'); return [t.origin.x, t.origin.y, t.origin.z]; })()")
    await b.shot(os.path.join(out, f"{tag}_dragged.png"))
    n0 = await b.js("app.project.features.length")
    ok = await click_el(b, "document.querySelector('#comp-move-bar [data-act=capture]')", 1.0)
    await settle(b, 2)
    s = await b.js(STATE)
    pos = (s["comps"] or {}).get("c2", {}).get("position")
    check(f"{tag}: Capture Position writes the position (no timeline entry, one undo step)",
          ok and pos and s["n"] == n0 and (await b.js("app.undoStack.length")) == undo0 + 1 and not await b.js("!!document.getElementById('comp-move-bar')"),
          (pos, s["n"], n0))
    pl = (s["placements"] or {}).get("c2")
    check(f"{tag}: payload placement = the dragged placement", close(pl, live, 1e-4), (pl, live))
    dr = await b.js(DRAWN)
    check(f"{tag}: Block drawn at the payload placement", close(dr, pl, 1e-6), dr)
    return pl, tri


async def run(b, out):
    await view(b, (1, -1.3, 1))
    # 1 ------------------------------------------------------------------ components from bodies (browser tree)
    ok1 = await new_component_from_row(b, "Base")
    await settle(b, 1.5)
    ok2 = await new_component_from_row(b, "Block")
    await settle(b, 1.5)
    s = await b.js(STATE)
    comps = s["comps"] or {}
    check("two components made from the selected bodies", ok1 and ok2 and comps.get("c1", {}).get("bodies") == ["b1"]
          and comps.get("c2", {}).get("bodies") == ["b2"], comps)
    rows = await b.js("[...document.querySelectorAll('#browser-tree .tcomp')].map((x) => x.dataset.comp)")
    check("Components folder lists c1, c2", rows == ["c1", "c2"], rows)
    check("timeline unchanged (components are no features)", s["n"] == 2, s["n"])
    # 2 ------------------------------------------------------------------ free move + Capture Position
    pl1, _ = await triad_move(b, out, "2_move", 25, 90)
    check("first move: turned about Z and shifted (non-identity)", pl1 and abs(pl1[0]) < 0.2 and abs(pl1[7]) > 5, pl1)
    # 3 ------------------------------------------------------------------ sketch on the moved Block's top face
    await view(b, (1, -1.3, 1.2))
    await right_click(b, *await b.js(f"{SCR_LOCAL}(62, 3, 10)"))
    made = await menu(b, "Create sketch on this face")
    await settle(b, 2)
    pl = await b.js("app.sketchFeature ? JSON.parse(JSON.stringify(app.sketchFeature.plane)) : null")
    check("sketch plane: Block top face by name", made and pl and pl.get("ref") == "face" and pl.get("tag") == "b2/top" and pl.get("body") == "b2", pl)
    check("sketch plane spec is in the component frame (point / normal / q local)",
          pl and close(pl.get("normal"), [0, 0, 1], 1e-6) and abs(pl["point"][2] - 10) < 1e-6 and abs(pl["point"][0] - 60) < 1e-6
          and close(pl.get("q"), [62, 3, 10], 0.6), pl)
    await b.js("app.sketcher.setTool('rect'); 1")
    await asyncio.sleep(0.3)
    await b.click(*await b.js(f"{UV}(55, -5)")); await asyncio.sleep(0.4)
    await b.click(*await b.js(f"{UV}(65, 5)")); await asyncio.sleep(0.4)
    await b.key("Escape")
    await settle(b, 1)
    sk = await b.js("JSON.parse(JSON.stringify(app.sketchFeature))")
    pts = list((sk or {}).get("points", {}).values())
    us, vs = [p[0] for p in pts], [p[1] for p in pts]
    check("rectangle drawn: 4 lines, corners near local (55, -5) .. (65, 5)",
          sum(e["type"] == "line" for e in sk["entities"]) == 4 and pts and abs(min(us) - 55) < 0.6 and abs(max(us) - 65) < 0.6
          and abs(min(vs) + 5) < 0.6 and abs(max(vs) - 5) < 0.6, pts)
    await b.shot(os.path.join(out, "3a_sketch_on_moved_face.png"))
    await b.js("app.finishSketch()")
    await settle(b, 2)
    skid = await b.js("app.project.features[app.project.features.length - 1].id")
    pls = await b.js(f"app.payload.sketches[{json.dumps(skid)}].plane")
    check("payload sketch plane is local (origin z = 10, normal +Z)", pls and abs(pls["origin"][2] - 10) < 1e-6 and close(pls["normal"], [0, 0, 1], 1e-9), pls)
    sm = await b.js(f"(() => {{ const M = app.viewer.featMatrix({json.dumps(skid)}); return M ? [...M.clone().transpose().elements] : null; }})()")
    check("sketch drawn with the component placement", close(sm, pl1, 1e-6), sm)
    await b.js(f"app.openFeatureDialog('extrude', null, {{sketch: {json.dumps(skid)}, profiles: 'auto', distance: '5', operation: 'join'}}, {{noSwing: true}})")
    s = await commit(b, "3b_extrude", out)
    bb = next((x["bbox"] for x in s["bodies"] if x["id"] == "b2"), None)
    vol = next((x["vol"] for x in s["bodies"] if x["id"] == "b2"), 0)
    w = (max(us) - min(us)) * (max(vs) - min(vs))
    check("extrusion joined on the Block's top face (local bbox z 0..15, x 50..70, volume)",
          bb and abs(bb[2]) < 1e-6 and abs(bb[5] - 15) < 1e-6 and abs(bb[0] - 50) < 1e-6 and abs(bb[3] - 70) < 1e-6 and abs(vol - (4000 + 5 * w)) < 0.5,
          (bb, vol, 4000 + 5 * w))
    check("Base untouched", abs(next((x["vol"] for x in s["bodies"] if x["id"] == "b1"), 0) - 16000) < 1e-6, s["bodies"])
    ext = await b.js("JSON.parse(JSON.stringify(app.project.features[app.project.features.length - 1]))")
    await view(b, (1, -1.3, 1.2)); await b.shot(os.path.join(out, "3c_extruded.png"))
    # 4 ------------------------------------------------------------------ move again: everything follows
    pl2, _ = await triad_move(b, out, "4_move_again", -15, 45)
    s = await b.js(STATE)
    bad = [f for f in s["features"] if f[1] != "ok"]
    check("after the second move every feature is ok", not bad, bad)
    vol2 = next((x["vol"] for x in s["bodies"] if x["id"] == "b2"), 0)
    check("Block geometry unchanged by moving (volume)", abs(vol2 - vol) < 1e-6, (vol, vol2))
    sm = await b.js(f"(() => {{ const M = app.viewer.featMatrix({json.dumps(skid)}); return M ? [...M.clone().transpose().elements] : null; }})()")
    check("sketch drawn at the new placement", close(sm, pl2, 1e-6), sm)
    wb = await b.js("(() => { const b = app.viewer.bodies.get('b2'); const T = b.mesh.geometry.boundingBox.constructor; const x = new T().setFromObject(b.mesh); return [x.min.x, x.min.y, x.min.z, x.max.x, x.max.y, x.max.z]; })()")
    corners = [apply(pl2, [x, y, z]) for x in (50, 70) for y in (-10, 10) for z in (0, 15)]
    exp = [min(c[i] for c in corners) for i in range(3)] + [max(c[i] for c in corners) for i in range(3)]
    check("rendered Block (with the boss) sits at the new placement (world bbox)", close(wb, exp, 0.05), (wb, exp))
    top = apply(pl2, [60, 0, 15])
    hit = await b.js(f"""(() => {{ const V = app.viewer, T = V.target.constructor; const p = new T({top[0]}, {top[1]}, {top[2] + 50});
        const rc = new (V.ray(new (V.target.constructor)()).constructor)(p, new T(0, 0, -1));
        const h = rc.intersectObjects([V.bodies.get('b2').mesh], false)[0]; return h ? [h.point.x, h.point.y, h.point.z] : null; }})()""")
    check("a ray down onto the boss top hits it at world z = 15 (the boss sits on the moved face)", hit and abs(hit[2] - 15) < 1e-3, hit)
    await view(b, (1, -1.3, 1.2)); await b.shot(os.path.join(out, "4_moved_again.png"))
    # 5 ------------------------------------------------------------------ fillet edge + hole face on the moved Block
    await b.js("app.openFeatureDialog('fillet', null, {radius: '2'}, {noSwing: true})"); await asyncio.sleep(2)
    await b.click(*await b.js(f"{SCR_LOCAL}(60, -10, 10)")); await asyncio.sleep(2.5)
    items = await b.js("(app.dialog.f.edges && app.dialog.f.edges.items || [])")
    check("fillet: the Block's top front edge picked, stored local", len(items) == 1 and items[0].get("body") == "b2"
          and close(items[0]["m"], [60, -10, 10], 1e-3) and items[0].get("ft"), items)
    s = await commit(b, "5a_fillet", out)
    check("fillet removed material", next((x["vol"] for x in s["bodies"] if x["id"] == "b2"), 1e9) < vol2 - 1, s["bodies"])
    await b.js("app.openFeatureDialog('hole', null, {placement: 'face', tapType: 'simple', diameter: '4', extent: 'all'}, {noSwing: true})")
    await asyncio.sleep(2)
    await b.click(*await b.js(f"{SCR_LOCAL}(67, 7, 10)")); await asyncio.sleep(3)
    hf = await b.js("JSON.parse(JSON.stringify(app.dialog.f))")
    p3 = [float(x) for x in (hf.get("points3d") or [[0, 0, 0]])[0]]
    check("hole: Block top face by name, centre stored local near (67, 7, 10)", (hf.get("face") or {}).get("tag") == "b2/top"
          and close(p3, [67, 7, 10], 0.7) and close((hf.get("face") or {}).get("q"), [67, 7, 10], 0.7), (hf.get("face"), p3))
    v_before = next((x["vol"] for x in s["bodies"] if x["id"] == "b2"), 0)
    s = await commit(b, "5b_hole", out)
    v_after = next((x["vol"] for x in s["bodies"] if x["id"] == "b2"), 0)
    check("hole: 4 mm through the 10 mm Block", abs((v_before - v_after) - math.pi * 4 * 10) < 0.5, (v_before, v_after))
    check("extrude feature carries no world coordinates (sketch-based)", ext.get("sketch") == skid, ext)
    await view(b, (1, -1.3, 1.2)); await b.shot(os.path.join(out, "5c_final.png"))


async def main(out):
    tmp = tempfile.mkdtemp()
    out = out or tmp
    os.makedirs(out, exist_ok=True)
    proj = os.path.join(tmp, "assembly_core.cadproj.json")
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
            check("app loaded", await wait_app(b))
            await asyncio.sleep(1)
            await b.js(f"app.open({json.dumps(proj.replace(os.sep, '/'))})"); await asyncio.sleep(3)
            await b.js("app.scheduleSave = () => {}; 1")
            await run(b, out)
            for line in b.logs:
                print(line)
            check("no JS exceptions / console errors", not b.logs, len(b.logs))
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
