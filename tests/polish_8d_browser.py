"""Browser test for package 8D (gaps and UI polish), real mouse / DOM, scratch copies in a temp dir:
status-bar messages held against hover text, de-duplicated fading toasts, spinner for Quick Drawing / drawing refresh,
SIMULATE / PRINT tab entry without a solve / check, joint "rest" button, Simulate slider button + torque axis pick + snap-fit
root picker, stacked balloons, draggable section lines, hand-added tangent at a shared end point.
    FORGE_URL=http://127.0.0.1:9270/ FORGE_CDP=10270 .venv/Scripts/python tests/polish_8d_browser.py [out_dir]
Needs a running CompuCAD server (FORGE_URL) and Edge. The user's projects are not touched.
"""
import asyncio
import copy
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.request

import websockets

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, HERE)
sys.path.insert(0, ROOT)
from manip_browser import CDP, EDGE, URL, Browser  # noqa: E402

FAILS = []


def check(name, cond, got=None):
    print(("ok    " if cond else "FAIL  ") + name + ("" if got is None else f"   [{json.dumps(got, default=str)[:400]}]"))
    if not cond:
        FAILS.append(name)


def load(rel):
    with open(os.path.join(ROOT, rel), encoding="utf-8") as f:
        return json.load(f)


def save(tmp, name, p):
    path = os.path.join(tmp, name)
    p = copy.deepcopy(p)
    p.pop("expect", None)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(p, f)
    return path


async def open_project(b, path, wait=4.0):
    await b.js(f"app.open({json.dumps(path)})")
    await asyncio.sleep(wait)
    for _ in range(40):
        if await b.js("!!app.payload && !app._rbBusy"):
            break
        await asyncio.sleep(0.25)
    await asyncio.sleep(0.5)


async def hook(b):
    await b.js("""(() => { window.__fl = []; const f = window.fetch;
      window.fetch = (u, o) => { try { window.__fl.push([String(u), o && o.body ? (String(u).includes('/api/sim/') ? String(o.body) : String(o.body).slice(0, 400)) : '']); } catch (e) {} return f(u, o); };
      window.__toastLog = []; const t = app.toast.bind(app); app.toast = (m, ...r) => { window.__toastLog.push(String(m)); return t(m, ...r); }; return 1; })()""")


# ============================================================================ status bar, toasts, spinner
async def t_status_toasts(b, out):
    await b.js("(() => { for (let i = 0; i < 3; i++) app.toast('same text'); app.toast('other text', 'err'); return 1; })()")
    n = await b.js("[...document.querySelectorAll('#toasts .toast')].map((e) => e.textContent)")
    check("toasts: the same text three times = one toast with a count, plus the other one", len(n) == 2 and "same text" in n[0] and "×3" in n[0], n)
    await asyncio.sleep(3.2)
    fade = await b.js("document.querySelector('#toasts .toast:not(.err)') ? document.querySelector('#toasts .toast:not(.err)').classList.contains('fade') : 'gone'")
    check("toast fades before it goes", fade is True or fade == "gone", fade)
    await asyncio.sleep(0.8)
    left = await b.js("[...document.querySelectorAll('#toasts .toast')].map((e) => e.textContent)")
    check("the plain toast is removed after its fade, the error one stays longer", left == ["other text"], left)
    # a toast shown again after it left is a fresh one
    await b.js("app.toast('same text'); 1")
    n = await b.js("[...document.querySelectorAll('#toasts .toast')].map((e) => e.textContent)")
    check("toast shown again later: new toast without a stale count", "same text" in n and not any("×" in x for x in n), n)

    await b.js("app.status('Rebuilt in 5 ms', 2500); app.hoverStatus('Face (plane) area 1'); 1")
    s = await b.js("document.querySelector('#status').textContent")
    check("status: hover text does not overwrite a held message", s == "Rebuilt in 5 ms", s)
    await b.js("app.onHover({kind: 'plane', name: 'XY'}); 1")
    s = await b.js("document.querySelector('#status').textContent")
    check("status: app.onHover (real hover path) does not either", s == "Rebuilt in 5 ms", s)
    await asyncio.sleep(2.8)
    s = await b.js("document.querySelector('#status').textContent")
    check("status: the message clears itself after its time", s == "", s)
    await b.js("app.hoverStatus('Face (plane) area 1'); 1")
    s = await b.js("document.querySelector('#status').textContent")
    check("status: hover text shows again afterwards", s.startswith("Face"), s)
    await b.js("app.rebuild(); 1")
    await asyncio.sleep(2.5)
    await b.js("app.onHover({kind: 'plane', name: 'XY'}); 1")
    s = await b.js("document.querySelector('#status').textContent")
    check("status: after a real rebuild 'Rebuilt in ...' stays against hover text", s.startswith("Rebuilt in"), s)
    await b.js("app.status(''); 1")


async def t_quick_spinner(b, out):
    r = await b.js("""(() => { const p = app.drawing.quickDrawing(); const sp = document.querySelector('#st-spin'), st = document.querySelector('#status');
      const during = { on: !sp.classList.contains('hidden'), text: st.textContent };
      return p.then(() => ({ during, after: { on: !sp.classList.contains('hidden'), text: st.textContent }, tab: app.tab, drawings: (app.project.drawings || []).length })); })()""")
    check("quick drawing: spinner + 'Building quick drawing' while it runs", r["during"]["on"] and "quick drawing" in r["during"]["text"], r)
    check("quick drawing: spinner gone afterwards, drawing made", not r["after"]["on"] and r["drawings"] == 1 and r["tab"] == "drawing", r)
    # view refresh status shows the busy class
    await b.js("app.drawing.busy.add('v1'); app.drawing._status(); 1")
    c = await b.js("(() => { const e = document.querySelector('#dw-status'); return [e.classList.contains('busy'), e.textContent]; })()")
    check("drawing refresh: status line with spinner while views compute", c[0] and "Computing" in c[1], c)
    await b.js("app.drawing.busy.delete('v1'); app.drawing._status(); app.setTab('solid'); 1")


# ============================================================================ tabs
async def t_tabs(b, out):
    await hook(b)
    await b.js("app.setTab('simulate'); 1")
    await asyncio.sleep(2.5)
    runs = await b.js("window.__fl.filter((x) => x[0].includes('/api/sim/')).map((x) => [x[0], x[1].includes('\"peek\":true')])")
    check("SIMULATE tab: opening it solves nothing (only peeks at the cache)", all(r[1] for r in runs if "/api/sim/run" in r[0]) and not any("/api/sim/status" in r[0] for r in runs), runs)
    check("SIMULATE tab: no job running after entry", await b.js("!app.sim.job"))
    await b.js("app.setTab('solid'); window.__fl = []; app.setTab('print'); 1")
    await asyncio.sleep(0.2)
    busy = await b.js("(document.querySelector('#print-panel .pp-busy') || {}).textContent || ''")
    await asyncio.sleep(3.0)
    fl = await b.js("window.__fl.map((x) => x[0])")
    check("PRINT tab: layout asked for, no printability check on entry", any("/api/print/layout" in u for u in fl) and not any("/api/print/check" in u for u in fl), fl)
    check("PRINT tab: panel built at once (not after the slicer list), layout drawn", await b.js("!!document.querySelector('#print-panel') && !!app.print.layout"), busy)
    await b.js("app.setTab('solid'); 1")


# ============================================================================ joints
async def t_joint_rest(b, out, path):
    await open_project(b, path, 5)
    await b.js("app.editJoint(app.project.joints[0]); 1")
    await asyncio.sleep(0.8)
    has = await b.js("!!document.querySelector('[data-rest=rot]')")
    check("joint dialog: 'Set value to rest' button under the limits", has)
    await b.js("(() => { const f = app.dialog.f; f.limits.rot.rest = '25'; f.value.rot = '90'; app.dialog.change(true); return 1; })()")
    await asyncio.sleep(0.3)
    await b.js("document.querySelector('[data-rest=rot]').click(); 1")
    await asyncio.sleep(0.3)
    v = await b.js("[app.dialog.f.value.rot, (document.querySelector('[data-jv=rot] input') || {}).value]")
    check("joint dialog: rest button sets the value to the rest value (box shows it)", v == ["25", "25"], v)
    await b.js("app.closeDialog(false); 1")


# ============================================================================ simulate UI
async def t_sim_ui(b, out):
    await b.js("app.setTab('simulate'); app.sim.open('sim1'); 1")
    await asyncio.sleep(1.5)
    check("SIMULATE: Slider support button on the toolbar", await b.js("!!document.querySelector('.tbtn[data-tool=sim_slider]')"))
    await b.js("document.querySelector('.tbtn[data-tool=sim_slider]').click(); 1")
    await asyncio.sleep(0.4)
    k = await b.js("[app.sim.edit && app.sim.edit.kind, app.sim.edit && app.sim.edit.list]")
    check("slider button starts a slider support edit", k == ["slider", "supports"], k)
    await b.js("app.sim.endEdit(false); document.querySelector('#sim-panel [data-add=slider]').click(); 1")
    await asyncio.sleep(0.3)
    check("panel '+ Slider' button does the same", await b.js("app.sim.edit && app.sim.edit.kind") == "slider")
    # a slider support with a picked face is stored with kind slider
    await b.js("(() => { const s = app.sim.sim(); const it = JSON.parse(JSON.stringify(s.supports[0].faces.items)); app.sim.edit.faces = it; app.sim.endEdit(true); return 1; })()")
    await asyncio.sleep(0.3)
    kinds = await b.js("app.sim.sim().supports.map((s) => s.kind)")
    check("slider support saved", "slider" in kinds, kinds)
    # torque axis: world axis from the drop-down, picked edge
    await b.js("app.sim.run('sim_torque'); 1")
    await asyncio.sleep(0.4)
    check("torque editor has an Axis select and a Pick button", await b.js("!!document.querySelector('#sim-panel select[data-e=axis]') && !!document.querySelector('#sim-panel [data-e=pickaxis]')"))
    await b.js("(() => { const s = document.querySelector('#sim-panel select[data-e=axis]'); s.value = 'w:Z'; s.dispatchEvent(new Event('change')); return 1; })()")
    ax = await b.js("app.sim.edit.axis")
    check("torque axis: World Z chosen", ax == {"world": "Z"}, ax)
    await b.js("document.querySelector('#sim-panel [data-e=pickaxis]').click(); 1")
    check("pick button arms an edge / cylinder pick (edges pickable)", await b.js("app.sim.edit.pickAxis && app.viewer.pick.edges"))
    body = await b.js("app.sim.simBodies()[0]")
    await b.js(f"app.sim.onPick({{kind: 'edge', bodyId: {json.dumps(body)}, point: [1, 2, 3], info: {{t: 'circle', m: [1, 2, 3], len: 9}}}}, {{}}); 1")
    ax = await b.js("app.sim.edit.axis")
    check("torque axis: a picked circular edge becomes the axis, pick mode off", ax and "edge" in ax and not await b.js("app.sim.edit.pickAxis"), ax)
    await b.js("(() => { const s = app.sim.sim(); app.sim.edit.faces = JSON.parse(JSON.stringify(s.loads[0].faces.items)); app.sim.endEdit(true); return 1; })()")
    await asyncio.sleep(0.3)
    tq = await b.js("app.sim.sim().loads.find((l) => l.kind === 'torque')")
    check("torque load stored with its axis spec", tq and tq.get("axis") and "edge" in tq["axis"], tq)
    # snap fit root
    await b.js("app.sim.run('sim_deflect'); 1")
    await asyncio.sleep(0.4)
    check("deflection editor has a root picker", await b.js("!!document.querySelector('#sim-panel [data-e=pickroot]')"))
    await b.js("document.querySelector('#sim-panel [data-e=pickroot]').click(); 1")
    check("root picker armed (clicks go to the root list)", await b.js("app.sim.edit.pickRoot"))
    await b.js("(() => { const s = app.sim.sim(); const it = JSON.parse(JSON.stringify(s.loads[0].faces.items)); app.sim.edit.faces = it; app.sim.edit.root = it; app.sim.edit.pickRoot = false; app.sim.edit.dir = 'Y'; app.sim.edit.value = '1 mm'; app.sim.endEdit(true); return 1; })()")
    dl = await b.js("app.sim.sim().loads.find((l) => l.kind === 'displacement')")
    check("deflection load stored with its root faces", dl and dl.get("root") and dl["root"]["items"], dl)
    await b.js("app.undo(); app.undo(); app.undo(); app.undo(); app.setTab('solid'); 1")


# ============================================================================ drawings
async def t_sections(b, out, path):
    await open_project(b, path, 5)
    await b.js("app.setTab('drawing'); app.drawing.open(app.project.drawings[0].id); 1")
    for _ in range(80):
        if await b.js("app.drawing.busy.size === 0 && !!app.drawing.res.v2 && !!app.drawing.res.v2.extra"):
            break
        await asyncio.sleep(0.5)
    await asyncio.sleep(0.5)
    await b.js("app.drawing.sel = 'v2'; app.drawing.renderNow(); 1")
    pts = await b.js("""(() => { const out = {}; document.querySelectorAll('#dw-slh [data-slpt]').forEach((e) => { const r = e.getBoundingClientRect(); out[e.dataset.slpt] = [r.left + r.width / 2, r.top + r.height / 2]; });
      const sg = document.querySelector('#dw-slh [data-slseg]'); return { pts: out, n: document.querySelectorAll('#dw-slh [data-slpt]').length, seg: !!sg }; })()""")
    check("selected section shows end handles and a drag line on the parent view", pts["n"] == 2 and pts["seg"], pts)
    if pts["n"] != 2:
        return
    line0 = await b.js("JSON.parse(JSON.stringify(app.drawing.view('v2').line))")
    u0 = await b.js("app.undoStack.length")
    p1 = pts["pts"]["1"]
    await b.drag(p1[0], p1[1], p1[0] - 14, p1[1], n=8)
    for _ in range(60):
        if await b.js("app.drawing.busy.size === 0"):
            break
        await asyncio.sleep(0.4)
    line1 = await b.js("JSON.parse(JSON.stringify(app.drawing.view('v2').line))")
    u1 = await b.js("app.undoStack.length")
    check("dragging the end handle moves that end of the cutting line (model u changes, v kept by snapping)", line1[0] == line0[0] and line1[1][0] != line0[1][0], [line0, line1])
    check("one undo step", u1 == u0 + 1, [u0, u1])
    err = await b.js("app.drawing.res.v2 && app.drawing.res.v2.error")
    check("the section view recomputed without error", not err, err)
    await b.js("app.undo(); 1")
    await asyncio.sleep(1.0)
    line2 = await b.js("JSON.parse(JSON.stringify(app.drawing.view('v2').line))")
    check("undo restores the cutting line", line2 == line0, line2)
    # whole line moves when dragging the segment
    await b.js("app.drawing.sel = 'v2'; app.drawing.renderNow(); 1")
    seg = await b.js("""(() => { const e = document.querySelector('#dw-slh [data-slseg]'); const L = e.getTotalLength(); const m = e.getPointAtLength(L / 2); const pt = document.querySelector('#dw-svg').createSVGPoint();
      pt.x = m.x; pt.y = m.y; const q = pt.matrixTransform(e.getScreenCTM()); return [q.x, q.y]; })()""")
    await b.drag(seg[0], seg[1], seg[0], seg[1] - 12, n=8)
    for _ in range(60):
        if await b.js("app.drawing.busy.size === 0"):
            break
        await asyncio.sleep(0.4)
    line3 = await b.js("JSON.parse(JSON.stringify(app.drawing.view('v2').line))")
    dv = [line3[0][1] - line0[0][1], line3[1][1] - line0[1][1]]
    check("dragging the line moves both ends together", abs(dv[0] - dv[1]) < 0.01 and abs(dv[0]) > 0.5 and abs(line3[0][0] - line0[0][0]) < 0.01, [line0, line3])
    await b.shot(os.path.join(out, "polish_section.png"))
    await b.js("app.setTab('solid'); 1")


async def t_balloons(b, out, path):
    await open_project(b, path, 5)
    await b.js("app.setTab('drawing'); app.drawing.open(app.project.drawings[0].id); 1")
    for _ in range(80):
        if await b.js("app.drawing.busy.size === 0 && !!app.drawing.res.v1 && !!app.drawing.res.v1.visible"):
            break
        await asyncio.sleep(0.5)
    await b.js("app.drawing.requestAnnots(); 1")
    await asyncio.sleep(2.0)
    r = await b.js("""(async () => { const D = app.drawing; await D.requestAnnots(); const asm = D.ann && D.ann.asm; if (!asm) return { err: 'no asm' };
      const bal = D.annotations().find((a) => a.kind === 'balloon'); const mid = (l) => l.p[Math.floor(l.p.length / 2)]; const ln = (D.res.v1.visible || []).find((l) => asm.occ[l.b] === 'c2' && (D.pickComp(mid(l)) || {}).key === 'c2');
      if (!bal || !ln) return { err: 'no balloon / c2 line', bal: !!bal };
      D.startStack(bal.id); D.balloonClick(mid(ln)); await new Promise((r) => setTimeout(r, 1500));
      const a = D.annotation(bal.id), res = D.ann.annotations[bal.id];
      return { stack: a.stack, text: res && res.text, status: res && res.status, undo: app.undoStack.length }; })()""")
    check("stacked balloon: a second component added with the balloon tool", r.get("stack") == [{"component": "c2"}] and r.get("text") == "1 2" and r.get("status") == "ok", r)
    await b.js("app.undo(); 1")
    await asyncio.sleep(1.0)
    check("undo removes it from the stack", await b.js("!app.drawing.annotations().find((a) => a.kind === 'balloon').stack"))
    # a dimension label dragged by hand is marked manual (never moved by the automatic separation)
    r = await b.js("""(async () => { const D = app.drawing; D.annotations(); const a = { id: 'dm1', kind: 'dim', view: 'v1', type: 'linear', refs: [], off: [0, 10] };
      D.sheet().annotations.push(a); D._adrag = { id: 'dm1', label: [50, 50], d: [4, 4], moved: true }; D.annotUp({}); return a.manual === true && Array.isArray(a.at); })()""")
    check("a dragged dimension label is marked manual", r is True, r)
    await b.js("app.setTab('solid'); 1")


# ============================================================================ sketcher
async def t_tangent(b, out, path):
    await open_project(b, path, 3)
    await b.js("app.createSketchOn('XY'); 1")
    await asyncio.sleep(2.5)
    await hook(b)
    pts = {"pa": [0, 0], "pb": [10, 0], "pc": [10, -5], "pd": [15, -5]}
    ents = [{"id": "l1", "type": "line", "p1": "pa", "p2": "pb"}, {"id": "a1", "type": "arc", "c": "pc", "p1": "pd", "p2": "pb"}]
    cons = [{"id": "k1", "type": "fix", "p": "pa"}, {"id": "k2", "type": "horizontal", "e": "l1"}, {"id": "k3", "type": "coincident", "a": "pb", "b": "pb"}]
    cons = cons[:2]
    await b.js(f"(() => {{ const f = app.sketchFeature; f.points = {json.dumps(pts)}; f.entities = {json.dumps(ents)}; f.constraints = {json.dumps(cons)}; app.sketcher.sel = []; app.sketcher.solve(); return 1; }})()")
    await asyncio.sleep(1.2)
    st = await b.js("""(async () => { const s = app.sketcher; const r = await s._checkConstraints([{ type: 'tangent', e1: 'l1', e2: 'a1' }]); return r; })()""")
    print(f"      solver check of the hand-added tangent: {st}")
    await b.js("app.sketcher._addChecked([{ type: 'tangent', e1: 'l1', e2: 'a1' }], 'tangent'); 1")
    await asyncio.sleep(1.5)
    sk = await b.js("JSON.parse(JSON.stringify(app.sketchFeature))")
    tl = [c for c in sk["constraints"] if c["type"] == "tangent"]
    tt = await b.js("window.__toastLog")
    check("hand-added tangent line / arc at the shared end point is kept, no 'over-constrain' refusal", len(tl) == 1 and not any("over-constrain" in t for t in tt), [tl, tt, st])
    await b.js("app.sketcher.finish && app.sketcher.finish(); 1")


async def run(b, out, tmp):
    base = save(tmp, "bracket.cadproj.json", load("tests/sim_bracket.cadproj.json"))
    await open_project(b, base, 5)
    await hook(b)
    await t_status_toasts(b, out)
    await t_quick_spinner(b, out)
    await t_tabs(b, out)
    await t_sim_ui(b, out)
    hinge = save(tmp, "hinge.cadproj.json", load("tests/regress/library_hinge_box.cadproj.json"))
    await t_joint_rest(b, out, hinge)
    # drawing fixtures made by the backend
    from cad import service
    p = load("tests/drawing_section.cadproj.json")
    d = service.drawing_new(p, "A3", "landscape", "top")["drawing"]
    sv = d["sheets"][0]["views"]
    sv[0]["scale"] = "2:1"
    sv[0]["at"] = [120, 80]
    sv.append({"id": "v2", "kind": "section", "parent": "v1", "line": [[-5, 20], [65, 20]], "at": [120, 200]})
    p["drawings"] = [d]
    await t_sections(b, out, save(tmp, "section.cadproj.json", p))
    q = load("tests/regress/library_hinge_box.cadproj.json")
    dq = service.drawing_new(q, "A3", "landscape", "front")["drawing"]
    q["drawings"] = [dq]
    ab = service.drawing_balloons(q, view="v1")["balloons"]
    dq["sheets"][0]["annotations"] = [{"id": "pl", "kind": "partslist", "at": None}] + [dict(x, id=f"b{i}") for i, x in enumerate(ab[:1])]
    await t_balloons(b, out, save(tmp, "balloons.cadproj.json", q))
    empty = {"format": "cadproj", "version": 1, "name": "sketch ui test", "units": "mm", "material": "PLA", "parameters": {}, "features": [], "bodies": {}, "rollback": None}
    await t_tangent(b, out, save(tmp, "empty.cadproj.json", empty))
    errs = await b.js("JSON.stringify(window.__errs || [])")
    check("no JS exceptions", errs == "[]", errs)


async def main(out):
    tmp = tempfile.mkdtemp()
    out = out or tmp
    os.makedirs(out, exist_ok=True)
    state = os.path.join(ROOT, ".cadstate.json")
    bak = None
    if os.path.exists(state):
        bak = state + ".8dbak"
        shutil.copy(state, bak)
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
            await run(b, out, tmp)
    finally:
        subprocess.run(["taskkill", "/F", "/T", "/PID", str(proc.pid)], capture_output=True)
        if bak:
            shutil.copy(bak, state)
            os.remove(bak)
    print("PASSED" if not FAILS else f"FAILED: {len(FAILS)} check(s)")
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main(sys.argv[1] if len(sys.argv) > 1 else None)))
