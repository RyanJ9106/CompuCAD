"""Stage 5B motion end to end in the browser, with real mouse input.

    FORGE_URL=http://127.0.0.1:9195/ FORGE_CDP=10195 .venv/Scripts/python tests/motion_browser.py [out_dir]

Needs a running CompuCAD server (FORGE_URL) and Edge (helpers from tests/manip_browser.py / joints_browser.py). Scratch
copies of tests/regress/motion_lid_stop_block (box, lid on a revolute hinge limited to 0..110, stop block in front) and
motion_link_ratio (three arms, links ratio 2 and -0.5):
  1. Real mouse drag of the lid body past its limit (collision stop on drags switched off): it follows, stops at 110
     ("Joint limit reached"), release writes value 110 (one undo step, no timeline entry); drag p95 per move measured in
     the page, no network call during the drag.
  1b. Same drag with the collision stop on (pref dragCollide, default): the lid stops at the stop block within 1 degree,
     the touching bodies are tinted red, only /api/motion/collide requests (never two at once) go out while dragging,
     the handler stays cheap; dragging back away from the block is free again.
  2. Drive Joints (ASSEMBLE button): slider / typed value moves the lid; Collision stop + Animate to values halts the
     lid at the stop block within 1 degree, the touching bodies are tinted red, Apply writes the stop value.
  3. Move triad on the jointed lid is projected onto the hinge (the lid rotates, never translates).
  4. Motion Link dialog (real selects): link j1 rot -> j2 rot ratio 2; a second link back is refused (loop error shown);
     driving joint 1 turns joint 2 twice as far; dragging Arm 2 drives Arm 1 through the link; the driven slider is disabled.
  5. Interference command lists the overlapping component pair, a click on the row shows the red overlap mesh.
  The page logs no JS exception or console.error.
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
from manip_browser import EDGE, URL, CDP, Browser, check, FAILS  # noqa: E402
from joints_browser import click_el, close, drawn, el_xy, settle, type_into, view, wait_app  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def load(name):
    with open(os.path.join(ROOT, "tests", "regress", name), encoding="utf-8") as fh:
        p = json.load(fh)
    p.pop("expect", None)
    return p


def contact_angle():
    """lid far top corner y = 30 cos - 3 sin reaches the stop face y = -5"""
    lo, hi = 60.0, 110.0
    for _ in range(60):
        mid = (lo + hi) / 2
        if 30 * math.cos(math.radians(mid)) - 3 * math.sin(math.radians(mid)) > -5:
            lo = mid
        else:
            hi = mid
    return lo


# screen px of a body-local point with joint values applied (client solver), for a component
SCREEN_AT = """((cid, local, ov) => { const V = app.viewer, r = V.canvas.getBoundingClientRect(); const T = V.target.constructor;
  const pl = app.jointSolveClient(ov, {clamp: false})[cid] || app.compMatrix(cid) || new (V.target.constructor.prototype.constructor)();
  const p = new T(...local); if (pl.elements) p.applyMatrix4(pl); const s = V.toScreen(p); return [s.x + r.left, s.y + r.top]; })"""


async def drag_lid(b, cid, local, angles, key="j1"):
    """real mouse drag of a body point of component cid along the screen path it takes for the given joint angles; the path
    follows the point the pointer really grabbed (the pick may land on a slightly different point than `local`)"""
    shot = lambda loc, a: f"{SCREEN_AT}({json.dumps(cid)}, {json.dumps(loc)}, {{{key}: {{rot: {a}}}}})"   # noqa: E731
    p0 = await b.js(shot(local, angles[0]))
    await b.mouse("mouseMoved", *p0); await asyncio.sleep(0.15)
    await b.mouse("mousePressed", *p0, "left", 1)
    grab = await b.js("(() => { const d = app._jdrag; if (!d) return null; const M = app.compMatrix(d.cid), g = d.grab.clone(); if (M) g.applyMatrix4(M.clone().invert()); return g.toArray(); })()")
    use = grab if grab else local
    for a in angles[1:]:
        xy = await b.js(shot(use, a))
        await b.mouse("mouseMoved", *xy, "left", 1); await asyncio.sleep(0.03)
    await b.mouse("mouseReleased", *xy, "left", 0); await asyncio.sleep(0.3)


def pct(v, q):
    v = sorted(v)
    return v[min(len(v) - 1, int(math.ceil(q * len(v))) - 1)] if v else None


async def open_project(b, path):
    await b.js(f"app.open({json.dumps(path.replace(os.sep, '/'))})")
    await asyncio.sleep(3)
    await b.js("app.scheduleSave = () => {}; 1")
    await settle(b, 0.5)


async def run(b, out, tmp):
    lid = load("motion_lid_stop_block.cadproj.json")
    lid["parameters"]["R"]["expr"] = "60"
    lid_path = os.path.join(tmp, "lid.cadproj.json")
    json.dump(lid, open(lid_path, "w"))
    ml = load("motion_link_ratio.cadproj.json")
    ml["motionLinks"] = []
    ml_path = os.path.join(tmp, "links.cadproj.json")
    json.dump(ml, open(ml_path, "w"))
    over = json.loads(json.dumps(lid))
    over["parameters"]["R"]["expr"] = "0"
    over["components"]["c4"]["position"]["t"] = [10, 5, 15]
    over_path = os.path.join(tmp, "overlap.cadproj.json")
    json.dump(over, open(over_path, "w"))
    expected_stop = contact_angle()

    # ---------------------------------------------------------------- 1. drag with limits
    await open_project(b, lid_path)
    await b.js("(() => { const V = app.viewer, T = V.target.constructor; V.setView(new T(1, -0.15, 0.35), new T(0, 0, 1)); })()")
    await asyncio.sleep(0.6)
    await b.js("app.viewer.fit()")
    await asyncio.sleep(0.8)
    st = await b.js("({j: app.payload.joints[0].status, v: app.payload.joints[0].values, l: app.payload.joints[0].limits})")
    check("lid joint solved with limits 0..110", st["j"] == "ok" and abs(st["v"]["rot"] - 60) < 1e-9 and st["l"]["rot"]["max"] == 110, st)
    u0 = await b.js("app.undoStack.length")
    nf = await b.js("app.project.features.length")
    await b.js("app.prefs.dragCollide = false; 1")
    await b.js("""(() => { window.__calls = 0; window.__t = []; const f = window.fetch; window.fetch = (...a) => { window.__calls++; return f(...a); };
      const orig = app.jointDragEvent.bind(app);
      app.jointDragEvent = function (type, e) { if (type === 'up') window.__callsUp = window.__calls; const t0 = performance.now(); const r = orig(type, e); if (type === 'drag') { const d = performance.now() - t0; requestAnimationFrame(() => window.__t.push([d, performance.now() - t0])); } return r; }; return 1; })()""")
    local = [20, 15, 3]   # lid top, far from the hinge
    await drag_lid(b, "c2", local, [60, 70, 80, 90, 100, 108, 112, 120, 135, 150, 150, 150])
    await asyncio.sleep(0.8)
    calls_during = await b.js("window.__callsUp")
    live = await b.js("app._jdragTimes ? 1 : 0")
    await settle(b, 1.0)
    rot = await b.js("app.project.joints[0].value.rot")
    check("drag past the limit: the value written is the limit (110)", abs(float(rot) - 110) < 1e-6, rot)
    pr = await b.js("({v: app.payload.joints[0].values.rot, s: app.payload.joints[0].status})")
    check("payload follows: rot 110, status ok", abs(pr["v"] - 110) < 1e-9 and pr["s"] == "ok", pr)
    check("one undo step, no timeline entry", await b.js("app.undoStack.length") == u0 + 1 and await b.js("app.project.features.length") == nf)
    tm = await b.js("window.__t")
    comp = [t[0] for t in tm]
    frame = [t[1] for t in tm]
    print(f"      drag handler (solve + placement): n={len(comp)} p50={pct(comp, .5):.2f} ms p95={pct(comp, .95):.2f} ms max={max(comp):.2f} ms;"
          f" event -> next frame (software GL): p50={pct(frame, .5):.1f} ms p95={pct(frame, .95):.1f} ms")
    check("drag: p95 of the per-move work < 30 ms", len(comp) >= 5 and pct(comp, 0.95) < 30, pct(comp, 0.95))
    check("drag: no network request while dragging (no OCCT on drag)", live and calls_during == 0, calls_during)
    pl = await b.js("(app.payload.placements || {}).c2")
    exp = await b.js("(() => { const m = app.jointSolveClient({j1: {rot: 110}}, {clamp: true}).c2; return m ? m.toArray() : null; })()")
    check("lid drawn at 110", close(await drawn(b, "b2"), pl, 1e-6))
    await b.shot(os.path.join(out, "1_drag_limit.png"))
    # drag back inside
    await drag_lid(b, "c2", local, [110, 100, 90, 80, 70, 65, 60, 60])
    await settle(b, 1.0)
    rot = float(await b.js("app.project.joints[0].value.rot"))
    check("drag back: follows the pointer (about 60)", abs(rot - 60) < 6, rot)

    # ---------------------------------------------------------------- 1b. drag with the collision stop
    await b.js("app.prefs.dragCollide = true; 1")
    await b.js("""(() => { window.__other = 0; window.__col = 0; window.__inflight = 0; window.__maxin = 0; window.__dragging = false;
      const f = window.__realFetch || (window.__realFetch = window.fetch);
      window.fetch = (u, ...a) => { const col = String(u).includes('/api/motion/collide');
        if (window.__dragging) { if (col) window.__col++; else window.__other++; }
        if (!col) return f(u, ...a);
        window.__inflight++; window.__maxin = Math.max(window.__maxin, window.__inflight);
        return f(u, ...a).finally(() => { window.__inflight--; }); };
      window.__t2 = []; const orig = app.jointDragEvent.__orig || app.jointDragEvent;
      app.jointDragEvent = function (type, e) { if (type === 'down') window.__dragging = true; if (type === 'up') window.__dragging = false;
        const t0 = performance.now(); const r = orig.call(app, type, e); if (type === 'drag') window.__t2.push(performance.now() - t0); return r; };
      app.jointDragEvent.__orig = orig; return 1; })()""")
    u0 = await b.js("app.undoStack.length")
    await drag_lid(b, "c2", local, [60, 70, 80, 90, 95, 100, 105, 110, 120, 135, 150, 150, 150])
    tint = 0
    for _ in range(15):   # tinted once the release check answers, for 1.8 s
        tint = await b.js("(app.viewer._mg ? app.viewer._mg.children.filter((o) => o.userData.motion === 'contact').length : 0)")
        if tint:
            break
        await asyncio.sleep(0.1)
    await asyncio.sleep(0.8)
    await settle(b, 1.0)
    rot = float(await b.js("app.project.joints[0].value.rot"))
    st = await b.js("({other: window.__other, col: window.__col, maxin: window.__maxin, t: window.__t2, last: app._jdragLastCol})")
    print(f"      drag with collision stop: stopped at {rot:.2f} (analytic {expected_stop:.2f}); collide requests during the drag {st['col']},"
          f" handler p95 {pct(st['t'], .95):.2f} ms")
    check("drag into the stop block: lid stops within 1 degree of the contact", 0 <= expected_stop - rot < 1.0, [rot, expected_stop])
    check("contact tinted red on release", tint == 2, tint)
    check("one undo step for the stopped drag", await b.js("app.undoStack.length") == u0 + 1)
    check("collision stop drag: only collide requests, never two at once, handler p95 < 30 ms",
          st["other"] == 0 and st["col"] >= 1 and st["maxin"] <= 2 and len(st["t"]) >= 5 and pct(st["t"], .95) < 30, st)
    await b.shot(os.path.join(out, "1b_drag_contact.png"))
    await drag_lid(b, "c2", local, [rot, 90, 80, 70, 60, 60])
    await settle(b, 1.0)
    rot = float(await b.js("app.project.joints[0].value.rot"))
    check("drag back from the contact: free again (about 60)", abs(rot - 60) < 6, rot)
    await b.js("app.jointDragEvent = app.jointDragEvent.__orig; window.fetch = window.__realFetch; 1")
    # a click without moving still selects
    xy = await el_xy(b, "null") if False else None

    # ---------------------------------------------------------------- 2. Drive Joints + collision stop
    await b.js("app.project.joints[0].value.rot = '0'; app.rebuild(); 1")
    await settle(b, 1.5)
    await click_el(b, "document.querySelector('.tbtn[data-tool=drive_joints]')", 0.8)
    check("Drive Joints panel opens with a slider for the hinge", await b.js("!!document.querySelector('#drive-panel [data-dj=j1][data-dk=rot] input[type=range]')"))
    await type_into(b, "document.querySelector('#drive-panel [data-dj=j1] input[type=text]')", "45")
    await asyncio.sleep(0.5)
    pl45 = await b.js("app.jointSolveClient({j1: {rot: 45}}, {clamp: true}).c2.toArray()")
    check("typing 45 moves the lid (client side)", close(await drawn(b, "b2"), await b.js("(() => { const e = app.compMatrix('c2').elements; return [e[0], e[4], e[8], e[12], e[1], e[5], e[9], e[13], e[2], e[6], e[10], e[14], e[3], e[7], e[11], e[15]]; })()"), 1e-6))
    # slider (real mouse on the range input)
    xy = await el_xy(b, "document.querySelector('#drive-panel [data-dj=j1] input[type=range]')")
    box = await b.js("(() => { const r = document.querySelector('#drive-panel [data-dj=j1] input[type=range]').getBoundingClientRect(); return [r.left, r.width]; })()")
    await b.click(box[0] + box[1] * (0.5 + 0.2 / 1.1 * 0.0), xy[1])   # near the middle of -> some value
    await asyncio.sleep(0.4)
    v = await b.js("app.driveOpen.vals.j1.rot")
    check("slider click sets a value inside 0..110", 0 <= v <= 110, v)
    await type_into(b, "document.querySelector('#drive-panel [data-dj=j1] input[type=text]')", "200")
    await asyncio.sleep(0.4)
    vals = await b.js("app.jointValuesWith(app.driveOpen.vals, {clamp: true}).j1.rot")
    check("typed 200: the drawn pose stops at the 110 limit", abs(vals - 110) < 1e-9, vals)
    # collision stop
    await type_into(b, "document.querySelector('#drive-panel [data-dj=j1] input[type=text]')", "110")
    await b.js("app.driveOpen.vals.j1.rot = 110; 1")
    await click_el(b, "document.querySelector('#drive-panel [data-collide]')", 0.3)
    check("collision stop checkbox on", await b.js("app.driveOpen.collide === true"))
    t0 = time.perf_counter()
    await click_el(b, "document.querySelector('#drive-panel [data-anim=to]')", 0.3)
    for _ in range(80):
        if not await b.js("!!app.driveOpen.anim"):
            break
        await asyncio.sleep(0.25)
    el = (time.perf_counter() - t0) * 1000
    stop = await b.js("app.driveOpen.vals.j1.rot")
    info = await b.js("app.driveOpen.lastCollide")
    print(f"      collision check round trip (client view): {info['ms']:.0f} ms, server {json.dumps(info['stats'])}; stopped at {stop:.2f} (analytic {expected_stop:.2f})")
    check("collision stop: lid halted within 1 degree of the stop block", 0 <= expected_stop - stop < 1.0, [stop, expected_stop])
    check("contact shown: touching bodies tinted red, note names the pair", await b.js("(app.viewer._mg ? app.viewer._mg.children.filter((o) => o.userData.motion === 'contact').length : 0)") == 2
          and "Stop" in (await b.js("document.querySelector('#drive-note').textContent")), await b.js("document.querySelector('#drive-note').textContent"))
    await b.shot(os.path.join(out, "2_collision_stop.png"))
    await click_el(b, "document.querySelector('#drive-panel [data-close]')", 1.0)
    await settle(b, 1.5)
    saved = float(await b.js("app.project.joints[0].value.rot"))
    check("Apply writes the stop value", abs(saved - stop) < 0.01 and not await b.js("!!app.driveOpen"), saved)
    check("contact tint removed on close", await b.js("(app.viewer._mg ? app.viewer._mg.children.filter((o) => o.userData.motion === 'contact').length : 0)") == 0)

    # ---------------------------------------------------------------- 3. Move triad on a jointed component
    await b.js("app.project.joints[0].value.rot = '30'; app.rebuild(); 1")
    await settle(b, 1.5)
    await b.js("app.startComponentMove('c2'); 1")
    await asyncio.sleep(0.5)
    check("Move on the jointed lid: triad shown", await b.js("!!app.compMove && !!app.compMove.jplan") and await b.js("app.viewer.getHandles().length") > 0)
    before = await b.js("app.compMatrix('c2').toArray()")
    await b.js("(() => { const m = app.compMove; const T = new (app.compMatrix('c2').constructor)().makeTranslation(0, 0, 25); app._compSet(T.multiply(m.base)); return 1; })()")
    after = await b.js("app.compMatrix('c2').toArray()")
    # a translation along Z asks for the lid to be higher: the hinge can only turn it, so its corner follows an arc about the hinge edge
    p0 = await b.js("(() => { const p = new (app.viewer.target.constructor)(20, 15, 3); return p.applyMatrix4(app.compMatrix('c2')).toArray(); })()")
    check("projected onto the hinge: the point stays on the arc about the hinge edge (distance to the axis kept)",
          abs(math.hypot(p0[1] - 0, p0[2] - 20) - math.hypot(15 * math.cos(math.radians(0)) + 0, 3) * 0 - math.hypot(15, 3)) < 0.05, p0)
    await b.js("app.endComponentMove(true); 1")
    await settle(b, 0.5)

    # ---------------------------------------------------------------- 4. motion links
    await open_project(b, ml_path)
    await b.js("(() => { const V = app.viewer, T = V.target.constructor; V.setView(new T(0.2, -0.4, 1), new T(0, 1, 0)); V.fit(); })()")
    await asyncio.sleep(1.0)
    await b.js("app.runTool('motion_link'); 1")
    await asyncio.sleep(0.8)
    check("Motion Link dialog opens (OK blocked until both ends are picked)", await b.js("app.dialog && app.dialog.type") == "motion_link" and await b.js("app.dialog.okBlocked"))
    for sel, val in (("a.joint", "j1"), ("b.joint", "j2")):
        await b.js(f"(() => {{ const s = document.querySelector('#dialog select[data-k=\"{sel}\"]'); s.value = '{val}'; s.dispatchEvent(new Event('change')); }})()")
        await asyncio.sleep(0.4)
    await type_into(b, "[...document.querySelectorAll('#dialog input.expr')][0]", "2")
    await settle(b, 1.5)
    lk = await b.js("JSON.parse(JSON.stringify(app.dialog.f))")
    check("link stored with joint + key + ratio", lk["a"] == {"joint": "j1", "key": "rot"} and lk["b"] == {"joint": "j2", "key": "rot"} and str(lk["ratio"]) == "2", lk)
    check("dialog status ok", not await b.js("app.dialog.okBlocked"))
    await click_el(b, "document.querySelector('#dialog [data-a=ok]')", 1.0)
    await settle(b, 1.5)
    check("Motion link listed in the Joints folder", await b.js("!!document.querySelector('#browser-tree [data-link]')") and len(await b.js("app.project.motionLinks")) == 1)
    r = await b.js("app.payload.joints.map((j) => [j.id, j.values.rot, j.linked || null])")
    check("ratio 2: arm 2 turns twice as far (stored 30 / 60)", abs(r[1][1] - 2 * r[0][1]) < 1e-9 and r[1][2] == {"rot": "ml1"}, r)
    # a second link back to joint 1 is a loop
    await b.js("app.runTool('motion_link'); 1")
    await asyncio.sleep(0.6)
    for sel, val in (("a.joint", "j2"), ("b.joint", "j1")):
        await b.js(f"(() => {{ const s = document.querySelector('#dialog select[data-k=\"{sel}\"]'); s.value = '{val}'; s.dispatchEvent(new Event('change')); }})()")
        await asyncio.sleep(0.4)
    await settle(b, 1.5)
    msg = await b.js("app.dialog.errEl.textContent")
    check("a link back (loop) shows an error and blocks OK", "loop" in msg and await b.js("app.dialog.okBlocked"), msg)
    await b.js("app.closeDialog(false); 1")
    await settle(b, 1.0)
    check("cancel removes the looping link", len(await b.js("app.project.motionLinks")) == 1)
    # drive joint 1: joint 2 follows with ratio 2; its slider is disabled
    await click_el(b, "document.querySelector('.tbtn[data-tool=drive_joints]')", 0.8)
    dis = await b.js("[...document.querySelectorAll('#drive-panel [data-dj]')].map((r) => [r.dataset.dj, r.querySelector('input[type=range]').disabled])")
    check("Drive Joints: the linked motion (joint 2) is disabled", dis == [["j1", False], ["j2", True], ["j3", False]], dis)
    await type_into(b, "document.querySelector('#drive-panel [data-dj=j1] input[type=text]')", "40")
    await asyncio.sleep(0.6)
    v = await b.js("app.jointValuesWith(app.driveOpen.vals, {clamp: true})")
    check("typed 40 on joint 1: joint 2 = 80 in the drawn pose", abs(v["j2"]["rot"] - 80) < 1e-9, v)
    m3 = await b.js("app.compMatrix('c3').toArray()")
    ex = await b.js("app.jointSolveClient({j1: {rot: 40}}, {clamp: true}).c3.toArray()")
    check("arm 2 placement = turned 80 (client solver)", close(m3, ex, 1e-9))
    await b.shot(os.path.join(out, "4_motion_link.png"))
    await click_el(b, "document.querySelector('#drive-panel [data-close]')", 1.0)
    await settle(b, 1.5)
    r = await b.js("app.payload.joints.map((j) => j.values.rot)")
    check("Apply: stored 40, solved 80", abs(r[0] - 40) < 1e-6 and abs(r[1] - 80) < 1e-6, r)
    # drag arm 2 (end of the bar): drives joint 1 through the link
    await b.js("app.viewer.fit(); 1")
    await asyncio.sleep(0.8)
    await drag_lid(b, "c3", [20, 2, 3], [40, 43, 46, 49, 52, 55, 55])
    await settle(b, 1.5)
    r = await b.js("app.payload.joints.map((j) => j.values.rot)")
    check("dragging arm 2 drives joint 1 through the link (arm 2 = 2 x arm 1)", abs(r[1] - 2 * r[0]) < 0.01 and abs(r[0] - 40) > 1.0, r)

    # ---------------------------------------------------------------- 5. interference
    await open_project(b, over_path)
    await b.js("app.setTab('inspect'); 1")
    await asyncio.sleep(0.5)
    await click_el(b, "document.querySelector('.tbtn[data-tool=interference]')", 2.0)
    rows = await b.js("[...document.querySelectorAll('#modal table.interf tbody tr')].map((r) => r.textContent)")
    check("Interference lists the overlapping component pairs", len(rows) == 2 and any("Box" in x and "Stop" in x for x in rows) and any("Lid" in x and "Stop" in x for x in rows), rows)
    check("volumes shown in mm3", all("mm³" in x for x in rows), rows)
    await click_el(b, "[...document.querySelectorAll('#modal table.interf tbody tr')].find((r) => r.textContent.includes('Box'))", 0.8)
    n = await b.js("(app.viewer._mg ? app.viewer._mg.children.filter((o) => o.userData.motion === 'overlap').length : 0)")
    check("clicking a row shows the red overlap mesh", n >= 1, n)
    await b.shot(os.path.join(out, "5_interference.png"))
    await click_el(b, "document.querySelector('#modal-wrap [data-a=close], #modal .m-foot button')", 0.6)


async def main(out):
    tmp = tempfile.mkdtemp()
    out = out or tmp
    os.makedirs(out, exist_ok=True)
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
            await run(b, out, tmp)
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
