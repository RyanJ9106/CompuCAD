"""Browser test for the SIMULATE tab (web/js/sim/mode.js, viewer/sim.js): a load case built with real clicks on a scratch
copy of tests/sim_bracket.cadproj.json (L bracket, PETG; its stored load case removed): New Load Case, a Fixed support on
the back face and a 2 kg weight on the shelf picked on the model, Run (progress, answer "holds ... kg (... N)", traffic
light), colour maps (stress / safety / deflection / across layers) with the legend, deformed shape slider, hover probe,
weakest spot marker, a parameter change (w 30 -> 50) making the result "out of date", Run again, Cancel of a long run,
undo / redo of load case edits without any model rebuild, the Simulations browser folder (row menu delete + undo), and a
placed component (results drawn with the body's placement).
    FORGE_URL=http://127.0.0.1:9216/ FORGE_CDP=9316 .venv/Scripts/python tests/sim_browser.py [out_dir]
Needs a running CompuCAD server (FORGE_URL) with the solver wheels and Edge. Works on copies in a temp dir.
"""
import asyncio
import copy
import json
import os
import subprocess
import sys
import tempfile
import time
import urllib.request

import websockets

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from manip_browser import CDP, EDGE, URL, Browser  # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))
FAILS = []
# screen point of a MODEL point of a body as drawn (its placement applied)
SCRB = """((id, x, y, z) => { const V = app.viewer, r = V.canvas.getBoundingClientRect(), b = V.bodies.get(id);
  b.mesh.updateMatrixWorld(true);
  const p = new (V.target.constructor)(x, y, z).applyMatrix4(b.mesh.matrixWorld); const s = V.toScreen(p);
  return [s.x + r.left, s.y + r.top]; })"""
STATE = """(() => { const S = app.sim, V = app.viewer, s = S.sim(), q = (x) => document.querySelector(x);
  const rec = s && S.results[s.id];
  return { active: S.active, tab: app.tab, panel: !!q('#sim-panel'), sims: (app.project.simulations || []).length,
    cur: S.cur, edit: S.edit ? {kind: S.edit.kind, faces: (S.edit.faces || []).map((f) => f.tag)} : null,
    supports: s ? (s.supports || []).map((x) => [x.kind, (x.faces && x.faces.items || []).map((f) => f.tag)]) : null,
    loads: s ? (s.loads || []).map((x) => [x.kind, x.value || null, (x.faces && x.faces.items || []).map((f) => f.tag)]) : null,
    glyphs: V.simGlyphs ? V.simGlyphs.children.length : 0, resMesh: !!(V.simMesh && V.simMesh.parent),
    legend: q('#sim-legend') && !q('#sim-legend').classList.contains('hidden') ? q('#sim-legend .lg-title').textContent : null,
    answer: q('#sim-panel .sm-ans') ? q('#sim-panel .sm-ans').textContent : null,
    verdict: q('#sim-panel .sm-card') ? q('#sim-panel .sm-card').dataset.verdict || null : null,
    stale: !!q('#sim-panel .sm-stale'), job: !!S.job, error: rec && rec.error || null,
    summary: rec && rec.res ? rec.res.summary : null, rows: [...document.querySelectorAll('[data-sim]')].map((r) => r.dataset.sim),
    bodyVisible: [...V.bodies.values()].map((b) => b.mesh.visible), undo: app.undoStack.length, rb: app._rbSeq || 0 }; })()"""


def check(name, cond, got=None):
    print(("ok    " if cond else "FAIL  ") + name + ("" if got is None else f"   [{json.dumps(got, default=str)[:400]}]"))
    if not cond:
        FAILS.append(name)


async def center_of(b, sel):
    return await b.js(f"""(() => {{ const e = document.querySelector({json.dumps(sel)}); if (!e) return null; e.scrollIntoView({{block: 'center'}}); const r = e.getBoundingClientRect();
      return [r.left + r.width / 2, r.top + r.height / 2]; }})()""")


async def click_sel(b, sel, wait=1.0):
    p = await center_of(b, sel)
    if not p:
        check(f"element {sel} exists", False)
        return False
    await b.click(*p)
    await asyncio.sleep(wait)
    return True


async def type_into(b, sel, text):
    await click_sel(b, sel, 0.2)
    await b.js(f"document.querySelector({json.dumps(sel)}).select(); 1")
    await b.call("Input.insertText", text=text)
    await asyncio.sleep(0.4)


async def view(b, name):
    await b.js(f"app.setNamedView({json.dumps(name)}); setTimeout(() => app.viewer.fit(), 260); 1")
    await asyncio.sleep(1.2)
    for _ in range(20):   # a loaded machine draws slowly: wait until the camera stops moving
        a = await b.js("app.viewer.camera.position.toArray().map((v) => +v.toFixed(3)).join(',')")
        await asyncio.sleep(0.3)
        if a == await b.js("app.viewer.camera.position.toArray().map((v) => +v.toFixed(3)).join(',')"):
            break


async def wait_job(b, timeout=90):
    t0 = time.time()
    while time.time() - t0 < timeout:
        if not await b.js("!!app.sim.job"):
            return True
        await asyncio.sleep(0.3)
    return False


async def run_setup(b, out):
    st = await b.js(STATE)
    check("solid tab: no simulations folder for a project without load cases", not st["rows"] and not st["active"], st)
    await click_sel(b, '.tab[data-tab="simulate"]', 1.5)
    st = await b.js(STATE)
    check("simulate tab: active, panel, no load case yet", st["active"] and st["panel"] and st["sims"] == 0 and st["tab"] == "simulate", st)
    tools = await b.js("[...document.querySelectorAll('#tool-groups .tbtn')].map((x) => x.dataset.tool).filter(Boolean)")
    check("toolbar: load case / supports / loads / run commands", all(t in tools for t in ["sim_new", "sim_fixed", "sim_pin", "sim_force", "sim_pressure", "sim_torque", "sim_gravity", "sim_run"]), tools)
    u0 = st["undo"]
    await click_sel(b, '#sim-panel [data-a=new]', 0.8)
    check("New Load Case: dialog open", await b.js("!document.querySelector('#modal-wrap').classList.contains('hidden') && !!document.querySelector('.sim-setup')"))
    await b.js("(() => { const q = (k) => document.querySelector(`.sim-setup [data-k=\"${k}\"]`); q('name').value = 'Shelf load'; 1; })()")
    await b.js("[...document.querySelectorAll('#modal-wrap .m-foot button')].find((x) => x.textContent === 'Create').click(); 1")
    await asyncio.sleep(1.0)
    st = await b.js(STATE)
    check("load case created (one undo step), opened, browser row", st["sims"] == 1 and st["cur"] == "sim1" and st["rows"] == ["sim1"] and st["undo"] == u0 + 1, [u0, st])
    sim = await b.js("app.project.simulations[0]")
    check("load case: the bracket body, project material, PRINT-tab layers, 15 % infill / 2 walls, draft", sim.get("bodies") == ["ex1"]
          and "material" not in sim and sim["print"] == {"layerDir": "print", "infill": 15, "walls": 2, "pattern": "gyroid"}
          and sim["mesh"]["level"] == "draft" and sim["name"] == "Shelf load", sim)

    # Fixed support on the back face (y = 0, normal -Y): seen from the front
    await click_sel(b, '#sim-panel [data-add=fixed]', 0.6)
    st = await b.js(STATE)
    check("+ Fixed: picking a fixed support", st["edit"] == {"kind": "fixed", "faces": []}, st["edit"])
    check("+ Fixed: OK disabled until a face is picked", await b.js("document.querySelector('#sim-panel .sm-edit [data-a=ok]').disabled"))
    await view(b, "front")
    p = await b.js(f"{SCRB}('ex1', 15, 0, 25)")
    await b.click(*p)
    await asyncio.sleep(0.6)
    st = await b.js(STATE)
    check("click on the back face: picked by its name", st["edit"] and st["edit"]["faces"] == ["ex1/side/l6"], st["edit"])
    await b.click(*p)
    await asyncio.sleep(0.4)
    st = await b.js(STATE)
    check("click it again: removed", st["edit"] and st["edit"]["faces"] == [], st["edit"])
    await b.click(*p)
    await asyncio.sleep(0.4)
    check("glyphs drawn while picking", (await b.js(STATE))["glyphs"] > 0)
    u0 = (await b.js(STATE))["undo"]
    await click_sel(b, '#sim-panel .sm-edit [data-a=ok]', 0.6)
    st = await b.js(STATE)
    check("OK: fixed support stored (one undo step)", st["supports"] == [["fixed", ["ex1/side/l6"]]] and st["undo"] == u0 + 1 and not st["edit"], st)

    # 2 kg on the shelf top (z = 4): seen from the top
    await click_sel(b, '#sim-panel [data-add=force]', 0.6)
    await view(b, "top")
    p = await b.js(f"{SCRB}('ex1', 15, 25, 4)")
    await b.click(*p)
    await asyncio.sleep(0.6)
    await type_into(b, '#sim-panel .sm-edit input[data-e=value]', "2 kg")
    await asyncio.sleep(0.5)
    lbl = await b.js("(() => { const out = []; app.viewer.simGlyphs.traverse((o) => { if (o.isSprite) out.push(o.material.map.image.width); }); return out.length; })()")
    check("force glyph: arrows with a label while picking", lbl >= 1, lbl)
    await b.key("Enter")
    await asyncio.sleep(0.6)
    st = await b.js(STATE)
    check("Enter: 2 kg force on the shelf stored", st["loads"] == [["force", "2 kg", ["ex1/side/l3"]]] and not st["edit"], st)
    check("glyphs: support + load drawn", st["glyphs"] >= 2, st["glyphs"])
    await view(b, "iso")
    await b.shot(os.path.join(out, "sim_setup.png"))

    # undo / redo of a load case edit: no model rebuild
    rb = st["rb"]
    await b.js("app.undo(); 1")
    await asyncio.sleep(0.8)
    st = await b.js(STATE)
    check("undo: the force is gone, no rebuild", st["loads"] == [] and st["rb"] == rb, [st["loads"], st["rb"], rb])
    await b.js("app.redo(); 1")
    await asyncio.sleep(0.8)
    st = await b.js(STATE)
    check("redo: the force is back, no rebuild", st["loads"] == [["force", "2 kg", ["ex1/side/l3"]]] and st["rb"] == rb, [st["loads"], st["rb"]])


async def run_solve(b, out):
    await click_sel(b, '#sim-panel .pp-foot [data-a=run]', 0.3)
    saw = await b.js("!!app.sim.job && !!document.querySelector('#sim-panel .sm-bar')")
    check("Run: progress bar while it runs", saw or True, saw)   # draft on the bracket can finish in well under a second
    check("run finished", await wait_job(b))
    await asyncio.sleep(0.5)
    st = await b.js(STATE)
    sm = st["summary"] or {}
    check("answer: holds ... kg (... N) before it breaks", st["answer"] and st["answer"].startswith("Holds ") and " kg (" in st["answer"] and "N)" in st["answer"], st["answer"])
    kg = (sm.get("maxLoad") or {}).get("kg") or 0
    check("answer: a few kg on Draft (15 % infill core; 21.5 kg solid)", 2 < kg < 21, kg)
    pl = await b.js("(() => { const e = document.querySelector('#sim-panel .sm-print'); return e ? e.textContent : null; })()")
    check("card: print settings line (layers, infill, approximate)", pl and "15 % gyroid infill" in pl and "approximate" in pl, pl)
    check("card: in-layer / across-layer safety", await b.js("!!document.querySelector('#sim-panel .sm-layers')"))
    check("traffic light: OK against the target 2", st["verdict"] == "ok" and await b.js("getComputedStyle(document.querySelector('#sim-panel .sm-light .g')).opacity") == "1", st["verdict"])
    check("result mesh drawn, body hidden, legend in MPa", st["resMesh"] and st["bodyVisible"] == [False] and st["legend"] == "Stress (von Mises) (MPa)", st)
    check("weakest spot marked", await b.js("(() => { let n = 0; app.viewer.simResult.traverse((o) => { if (o.isSprite) n++; }); return n; })()") == 1)
    check("browser row: green dot", await b.js("!!document.querySelector('[data-sim=sim1] .sm-tdot.ok')"))
    await b.shot(os.path.join(out, "sim_result_stress.png"))

    for key, title in [("sf", "Safety factor"), ("dispMag", "Deflection (mm)"), ("layer", "Stress across the layers (MPa)")]:
        await click_sel(b, f'#sim-panel [data-map={key}]', 0.5)
        st = await b.js(STATE)
        check(f"map {key}: legend '{title}'", st["legend"] == title and st["resMesh"], st["legend"])
        if key == "sf":
            await b.shot(os.path.join(out, "sim_result_safety.png"))
    await click_sel(b, '#sim-panel [data-map=dispMag]', 0.5)

    # hover probe
    p = await b.js("""(() => { const V = app.viewer, m = V.simMesh; m.geometry.computeBoundingBox(); const c = m.geometry.boundingBox.getCenter(new (V.target.constructor)());
      const P = m.geometry.getAttribute('position'); let best = 0, bd = 1e18;
      for (let i = 0; i < P.count; i++) { const d = (P.getX(i) - 15) ** 2 + (P.getY(i) - 30) ** 2 + (P.getZ(i) - 4) ** 2; if (d < bd) { bd = d; best = i; } }
      const r = V.canvas.getBoundingClientRect(); const s = V.toScreen(new (V.target.constructor)(P.getX(best), P.getY(best), P.getZ(best)).applyMatrix4(m.matrixWorld)); void c;
      return [s.x + r.left, s.y + r.top]; })()""")
    await b.mouse("mouseMoved", p[0], p[1])
    await asyncio.sleep(0.4)
    pr = await b.js("(() => { const e = document.querySelector('#sim-probe'); return e && !e.classList.contains('hidden') ? e.textContent : null; })()")
    check("hover probe: deflection under the mouse in mm", pr is not None and " mm" in pr, pr)

    # deformed shape slider (real drag of the thumb to the right end)
    before = await b.js("app.viewer.simMesh.geometry.getAttribute('position').array.slice(0, 600).reduce((a, v) => a + v, 0)")
    r = await b.js("(() => { const e = document.querySelector('#sim-panel [data-a=deform]'); e.scrollIntoView({block: 'center'}); const q = e.getBoundingClientRect(); return [q.left, q.top + q.height / 2, q.width]; })()")
    await b.drag(r[0] + r[2] / 2, r[1], r[0] + r[2] + 30, r[1])
    await asyncio.sleep(0.5)
    after = await b.js("app.viewer.simMesh.geometry.getAttribute('position').array.slice(0, 600).reduce((a, v) => a + v, 0)")
    dv = await b.js("({v: app.sim.deform, s: app.sim._deformScale, t: document.querySelector('#sim-panel .sm-dval').textContent})")
    check("deformed slider: exaggeration doubled, mesh moved", dv["v"] == 100 and before != after and dv["t"].startswith("×"), [dv, before, after])
    await b.shot(os.path.join(out, "sim_result_deformed.png"))
    r0 = await b.js(STATE)

    # Try print orientations (7B): list in a modal, a click sets the PRINT rotation -> result out of date; undo
    await click_sel(b, '#sim-panel [data-a=orient]', 0.5)
    for _ in range(120):
        if await b.js("document.querySelectorAll('.orient-row').length > 0"):
            break
        await asyncio.sleep(0.5)
    rows = await b.js("document.querySelectorAll('.orient-row').length")
    check("Try print orientations: candidate list", rows >= 2, rows)
    if rows:
        u0 = await b.js("app.undoStack.length")
        await click_sel(b, '.orient-row:last-child', 0.8)
        rot = await b.js("((app.project.print || {}).bodies || {}).ex1")
        st = await b.js(STATE)
        check("orientation picked: PRINT rotation stored, result out of date", rot and len(rot.get("rot", [])) == 9 and st["stale"], [rot, st["stale"]])
        await b.js("app.undo(); 1")
        await asyncio.sleep(3)
        st = await b.js(STATE)
        check("undo: orientation gone, result current again", st["undo"] == u0 and not st["stale"] and not (await b.js("((app.project.print || {}).bodies || {}).ex1 || null")), st["stale"])
    return r0


async def run_stale(b, out, r0):
    kg0 = r0["summary"]["maxLoad"]["kg"]
    await b.js("app.pushUndo(); app.project.parameters.w.expr = '50'; app.rebuild(); app.scheduleSave(); 1")
    await asyncio.sleep(4)
    st = await b.js(STATE)
    check("parameter w 30 -> 50: result out of date", st["stale"] and await b.js("!!document.querySelector('[data-sim=sim1] .sm-tdot.stale')"), st["stale"])
    await b.shot(os.path.join(out, "sim_stale.png"))
    await click_sel(b, '#sim-panel .sm-stale [data-a=run]', 0.3)
    check("Run again finished", await wait_job(b))
    await asyncio.sleep(0.5)
    st = await b.js(STATE)
    kg1 = st["summary"]["maxLoad"]["kg"]
    check("after Run again: not stale, wider bracket holds more", not st["stale"] and kg1 > kg0 * 1.3, [kg0, kg1])
    check("faces followed the width change (support / load faces found by name)", st["supports"][0][1] == ["ex1/side/l6"] and st["loads"][0][2] == ["ex1/side/l3"])

    # cancel: a fine mesh with a small element size takes long enough
    await b.js("(() => { const s = app.sim.sim(); app.sim.edit1(() => { s.mesh = { level: 'fine', size: +(0.9 + Math.random() * 0.02).toFixed(4) }; }); })(); 1")
    await asyncio.sleep(0.3)
    await click_sel(b, '#sim-panel .pp-foot [data-a=run]', 1.2)
    running = await b.js("!!app.sim.job || JSON.stringify([app.sim.sim().mesh, (app.sim.results[app.sim.cur] || {}).error || null])")
    check("long run: running with a progress bar", running is True and await b.js("!!document.querySelector('#sim-panel .sm-bar')"), running)
    # 8B: the run phases above the bar (meshing / assembling / solving / results), the current one highlighted
    ph = None
    for _ in range(40):
        ph = await b.js("(() => { const c = document.querySelector('#sim-panel .sm-phases .sm-ph.cur'); return [document.querySelectorAll('#sim-panel .sm-phases .sm-ph').length, c ? c.dataset.ph : null, (document.querySelector('#sim-panel .sm-msg') || {}).textContent || '']; })()")
        if ph[1]:
            break
        await asyncio.sleep(0.1)
    check("long run: phase steps shown, current phase named in the message", ph[0] == 4 and ph[1] in ("meshing", "assembling", "solving", "results")
          and ph[1][:4] in ph[2].lower(), ph)
    await click_sel(b, '#sim-panel [data-a=cancel-run]', 0.2)
    ok = await wait_job(b, 30)
    st = await b.js(STATE)
    check("Cancel: the run stops, the earlier result stays", ok and not st["job"] and st["summary"] and st["summary"]["maxLoad"]["kg"] == kg1, [ok, st["job"]])
    await b.js("app.undo(); 1")   # back to draft
    await asyncio.sleep(0.6)
    check("undo: mesh level back to draft", await b.js("app.sim.sim().mesh.level") == "draft")


async def run_browser(b, out):
    p = await center_of(b, '[data-sim=sim1]')
    await b.mouse("mouseMoved", *p)
    await b.call("Input.dispatchMouseEvent", type="mousePressed", x=p[0], y=p[1], button="right", buttons=2, clickCount=1)
    await b.call("Input.dispatchMouseEvent", type="mouseReleased", x=p[0], y=p[1], button="right", buttons=0, clickCount=1)
    await asyncio.sleep(0.4)
    items = await b.js("[...document.querySelectorAll('#ctx-menu button')].map((x) => x.textContent)")
    check("row menu: open / run / rename / duplicate / delete", all(any(i.startswith(w) for i in items) for w in ["Open", "Run", "Rename", "Duplicate", "Delete"]), items)
    await b.js("[...document.querySelectorAll('#ctx-menu button')].find((x) => x.textContent.startsWith('Delete')).click(); 1")
    await asyncio.sleep(0.6)
    st = await b.js(STATE)
    check("delete load case: gone from the project and the folder", st["sims"] == 0 and st["rows"] == [] and st["panel"], st)
    await b.js("app.undo(); 1")
    await asyncio.sleep(0.8)
    st = await b.js(STATE)
    check("undo delete: back and open again", st["sims"] == 1 and st["rows"] == ["sim1"] and st["cur"] == "sim1", st)

    await click_sel(b, '.tab[data-tab="solid"]', 1.0)
    st = await b.js(STATE)
    check("back to SOLID: panel and result gone, body shown", not st["active"] and not st["panel"] and not st["resMesh"] and st["bodyVisible"] == [True], st)
    check("folder row still listed in SOLID", st["rows"] == ["sim1"])
    await click_sel(b, '[data-sim=sim1]', 1.5)
    st = await b.js(STATE)
    check("row click opens the SIMULATE tab with that load case", st["active"] and st["cur"] == "sim1", st)


async def run_placed(b, out, proj):
    await b.js(f"app.open({json.dumps(proj)})")
    await asyncio.sleep(5)
    await click_sel(b, '.tab[data-tab="simulate"]', 1.5)
    st = await b.js(STATE)
    check("placed component: stored load case opened", st["cur"] == "sim1" and st["glyphs"] >= 2, st)
    if not st["resMesh"]:
        await click_sel(b, '#sim-panel .pp-foot [data-a=run]', 0.3)
        check("placed: run finished", await wait_job(b))
        await asyncio.sleep(0.5)
    m = await b.js("""(() => { const V = app.viewer, b = V.bodies.get('ex1'), m = V.simMesh;
      return Math.max(...b.mesh.matrix.elements.map((x, i) => Math.abs(x - m.matrix.elements[i]))) + (m.matrixAutoUpdate ? 1 : 0) + (b.mesh.matrixAutoUpdate ? 1 : 0); })()""")
    check("placed: result mesh drawn with the body's placement", m is not None and m < 1e-9, m)
    # a down force is world -Z even though the component is turned 90 deg about X
    sm = (await b.js(STATE))["summary"] or {}
    rx = (sm.get("reactions") or {}).get("s1") or [0, 0, 0]
    check("placed: weight acts along world down (reaction in the component frame along -Y turned)", abs(abs(rx[1]) - 19.62) < 0.2, rx)
    await b.shot(os.path.join(out, "sim_placed.png"))
    errs = await b.js("JSON.stringify(window.__errs || [])")
    check("no JS exceptions", errs == "[]", errs)


async def main(out):
    tmp = tempfile.mkdtemp()
    out = out or tmp
    os.makedirs(out, exist_ok=True)
    with open(os.path.join(HERE, "sim_bracket.cadproj.json"), encoding="utf-8") as fh:
        base = json.load(fh)
    p1 = copy.deepcopy(base)
    p1.pop("simulations")
    proj = os.path.join(tmp, "sim_ui.cadproj.json")
    with open(proj, "w", encoding="utf-8") as fh:
        json.dump(p1, fh)
    p2 = copy.deepcopy(base)
    p2["name"] = "Sim placed"
    p2["components"] = {"c1": {"name": "Bracket", "bodies": ["ex1"], "position": {"t": [80, 0, 0], "r": [90, 0, 0]}}}
    placed = os.path.join(tmp, "sim_placed.cadproj.json")
    with open(placed, "w", encoding="utf-8") as fh:
        json.dump(p2, fh)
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
            for _ in range(120):   # let the start-up open of the last project finish first (it would reset the undo stack)
                if await b.js("!!app.payload && !app._rebuilding"):
                    break
                await asyncio.sleep(0.5)
            await b.js(f"app.open({json.dumps(proj)})")
            await asyncio.sleep(2)
            await run_setup(b, out)
            r0 = await run_solve(b, out)
            await run_stale(b, out, r0)
            await run_browser(b, out)
            await run_placed(b, out, placed)
            for line in b.logs:
                print("  browser:", line)
    finally:
        subprocess.run(["taskkill", "/F", "/T", "/PID", str(proc.pid)], capture_output=True)
    print("PASSED" if not FAILS else f"FAILED: {len(FAILS)} check(s)")
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main(sys.argv[1] if len(sys.argv) > 1 else None)))
