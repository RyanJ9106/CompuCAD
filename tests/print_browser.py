"""Browser test for the PRINT tab (web/js/print.js): print view on the bed, auto orient, lay flat by clicking a face,
rotate, printability check with markers, 3MF download, Send to slicer (dry run), undo, back to SOLID. Then print in place
on a scratch copy of tests/regress/library_hinge_flat (box + lid on the print-in-place hinge): one group laid out open at
the joint's print pose (lid at 180 degrees beside the box, both on the bed, rows tagged "in place"), the check reports
only the in-place info, and the "Print hinged parts in place" checkbox switches it off and on again (undoable).
    FORGE_URL=http://127.0.0.1:9111/ FORGE_CDP=10111 .venv/Scripts/python tests/print_browser.py [out_dir]
Needs a running CompuCAD server (FORGE_URL) and Edge. Opens a scratch project in a temp dir (the user's projects are
not touched). Never opens a real slicer (the send check uses `dry`). Exit code 0 when every check passes.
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
from manip_browser import CDP, EDGE, URL, Browser  # noqa: E402

PROJECT = {
    "format": "cadproj", "version": 1, "name": "print ui test", "units": "mm", "material": "PLA", "parameters": {},
    "features": [
        {"id": "stem", "type": "cylinder", "diameter": 10, "height": 20, "position": [0, 0, 0], "operation": "new"},
        {"id": "cap", "type": "cylinder", "diameter": 40, "height": 5, "position": [0, 0, 20], "operation": "join"},
        {"id": "bx", "type": "box", "size": [40, 30, 20], "position": [60, 0, 0], "centered": False, "operation": "new"},
        {"id": "sp", "type": "sphere", "radius": 8, "position": [0, 60, 8], "operation": "new"},
    ],
    "bodies": {}, "rollback": None,
}
FAILS = []
# screen point of a MODEL point of a body as drawn in the print view (its print matrix applied)
SCRB = """((id, x, y, z) => { const V = app.viewer, r = V.canvas.getBoundingClientRect(), b = V.bodies.get(id);
  const p = new (V.target.constructor)(x, y, z).applyMatrix4(b.mesh.matrixWorld); const s = V.toScreen(p);
  return [s.x + r.left, s.y + r.top]; })"""
ROT = "(id) => (app.project.print && app.project.print.bodies && app.project.print.bodies[id] || {}).rot || null"
STATE = """(() => { const V = app.viewer, P = app.print; const zs = {};
  for (const [id, b] of V.bodies) { if (!b.mesh.visible) continue; b.mesh.updateMatrixWorld(true);
    const bb = new (V.bed.position.constructor)(); const box = new b.mesh.geometry.boundingBox.constructor().copy(b.mesh.geometry.boundingBox).applyMatrix4(b.mesh.matrixWorld); zs[id] = [box.min.z, box.max.z]; }
  return { active: P.active, tab: app.tab, panel: !!document.querySelector('#print-panel'), grid: V.grid.visible, bed: V.bed.visible,
    mats: [...V.bodies.values()].filter((b) => !b.mesh.matrixAutoUpdate).length, zs, plates: P.layout && P.layout.plates,
    issues: P.check && !P.check.stale ? P.check.issues.map((i) => [i.body, i.kind, i.severity]) : null,
    markers: V.markers ? V.markers.children.length : 0, picking: P.picking,
    rows: [...document.querySelectorAll('#print-panel .pp-body')].map((d) => d.dataset.id),
    send: (document.querySelector('#print-panel [data-g=send]') || {}).textContent }; })()"""


def check(name, cond, got=None):
    print(("ok    " if cond else "FAIL  ") + name + ("" if got is None else f"   [{json.dumps(got)[:400]}]"))
    if not cond:
        FAILS.append(name)


async def click_sel(b, sel, wait=4.0):
    p = await b.js(f"""(() => {{ const e = document.querySelector({json.dumps(sel)}); if (!e) return null; const r = e.getBoundingClientRect();
      return [r.left + r.width / 2, r.top + r.height / 2]; }})()""")
    if not p:
        check(f"element {sel} exists", False)
        return
    await b.click(*p)
    await asyncio.sleep(wait)


async def run(b, out):
    st = await b.js(STATE)
    check("solid tab: no print view", not st["active"] and st["mats"] == 0, st)
    await click_sel(b, '.tab[data-tab="print"]', 6)
    st = await b.js(STATE)
    check("print tab: active, panel, bed shown, grid hidden", st["active"] and st["panel"] and st["bed"] and not st["grid"], st)
    check("print view: every body has a print matrix", st["mats"] == 3, st["mats"])
    check("print view: every body rests on the bed (z min = 0)", all(abs(z[0]) < 1e-3 for z in st["zs"].values()), st["zs"])
    check("panel: one row per body, model order", st["rows"] == ["stem", "bx", "sp"], st["rows"])
    check("panel: send button names a slicer or says none", bool(st["send"]), st["send"])
    await b.shot(os.path.join(out, "print_tab.png"))

    await click_sel(b, '#print-panel [data-g=orient]', 9)
    rot = await b.js(f"({ROT})('stem')")
    check("auto orient all: mushroom turned cap-down", rot is not None and rot[8] < -0.99, rot)
    st = await b.js(STATE)
    check("auto orient: still on the bed", all(abs(z[0]) < 1e-3 for z in st["zs"].values()), st["zs"])

    await click_sel(b, '#print-panel [data-g=flat]', 0.6)
    st = await b.js(STATE)
    check("lay flat: picking mode on", st["picking"], st["picking"])
    p = await b.js(f"{SCRB}('bx', 100, 15, 10)")          # the box's +X side face (model coordinates)
    await b.click(*p)
    await asyncio.sleep(6)
    rot = await b.js(f"({ROT})('bx')")
    check("lay flat: clicked +X face now faces down (R · +X = -Z)", rot is not None and rot[6] < -0.99, rot)
    st = await b.js(STATE)
    check("lay flat: picking mode off again, box 40 tall", not st["picking"] and abs(st["zs"]["bx"][1] - 40) < 1e-2, [st["picking"], st["zs"]["bx"]])

    await b.js("app.undo(); 1")
    await asyncio.sleep(4)
    rot = await b.js(f"({ROT})('bx')")
    check("undo: lay flat reverted", rot is None or rot[6] > -0.5, rot)

    btn = await b.js("""(() => { const r = [...document.querySelectorAll('#print-panel .pp-body')].find((d) => d.dataset.id === 'bx');
      const e = r && r.querySelector('button[data-a=rx]'); if (!e) return null; const q = e.getBoundingClientRect(); return [q.left + q.width / 2, q.top + q.height / 2]; })()""")
    if btn:
        await b.click(*btn)
        await asyncio.sleep(5)
    st = await b.js(STATE)
    check("rotate X 90: box 30 tall", abs(st["zs"]["bx"][1] - 30) < 1e-2, st["zs"]["bx"])

    await click_sel(b, '#print-panel [data-g=check]', 10)
    st = await b.js(STATE)
    iss = st["issues"] or []
    check("check: sphere flagged (nothing flat on the bed, error)", ["sp", "contact", "error"] in iss, iss)
    check("check: markers drawn", st["markers"] > 0, st["markers"])
    check("check: issue rows listed", await b.js("document.querySelectorAll('#print-panel .pp-issue').length") == len(iss))
    await b.shot(os.path.join(out, "print_check.png"))
    await click_sel(b, '#print-panel .pp-issue', 1.5)
    check("issue click: focused", await b.js("app.print.focus") == 0)

    r = await b.js("""fetch('/api/print/3mf', {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify({project: app.project})})
      .then(async (r) => { const a = new Uint8Array(await r.arrayBuffer()); return [r.status, String.fromCharCode(a[0], a[1]), a.length]; })""")
    check("3MF download: zip returned", r[0] == 200 and r[1] == "PK" and r[2] > 1000, r)
    r = await b.js("""fetch('/api/print/send', {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify({project: app.project, dry: true})})
      .then(async (r) => [r.status, await r.json()])""")
    check("send (dry): 3MF written for 3 bodies, or a clear 'no slicer' error",
          (r[0] == 200 and r[1].get("bodies") == 3 and r[1]["path"].endswith(".3mf")) or (r[0] == 500 and "No slicer" in r[1].get("error", "")), r)

    await b.js("app.print.openSetup(); 1")
    await asyncio.sleep(0.6)
    await b.js("""(() => { const q = (k) => document.querySelector(`.print-setup [data-k="${k}"]`); q('name').value = 'Bambu Lab A1 mini'; q('name').onchange();
      [...document.querySelectorAll('#modal-wrap button')].find((x) => x.textContent === 'Save').click(); })()""")
    await asyncio.sleep(5)
    pr = await b.js("app.project.print.printer")
    check("setup: printer saved in the project", pr and pr["name"] == "Bambu Lab A1 mini" and pr["bed"] == [180, 180, 180], pr)

    await click_sel(b, '.tab[data-tab="solid"]', 3)
    st = await b.js(STATE)
    check("back to SOLID: print view gone, grid back, panel removed", not st["active"] and st["mats"] == 0 and st["grid"] and not st["panel"], st)
    check("model untouched by printing (features)", await b.js("app.project.features.length") == 4)
    errs = await b.js("JSON.stringify(window.__errs || [])")
    check("no JS exceptions", errs == "[]", errs)


async def run_inplace(b, out, proj):
    await b.js(f"app.open({json.dumps(proj)})")
    await asyncio.sleep(5)
    await click_sel(b, '.tab[data-tab="print"]', 6)
    st = await b.js(STATE)
    lay = await b.js("(() => { const L = app.print.layout; return {g: (L.inPlace || []).map((g) => g.members), b: Object.fromEntries(Object.entries(L.bodies).map(([k, v]) => [k, v.inPlace || null]))}; })()")
    check("in place: one group of the two hinged bodies", len(lay["g"]) == 1 and len(lay["g"][0]) == 2, lay)
    check("in place: both bodies on the bed", st["mats"] == 2 and all(abs(z[0]) < 1e-3 for z in st["zs"].values()), st["zs"])
    check("in place: checkbox shown and on, rows tagged", await b.js("(() => { const c = document.querySelector('#print-panel [data-g=inplace]'); return !!c && c.checked; })()")
          and await b.js("document.querySelectorAll('#print-panel .pp-inplace').length") == 2)
    # the drawn relative pose of the two parts = the joint solved at its print pose (180)
    rel = await b.js("""(() => { const V = app.viewer, L = app.print.layout, g = L.inPlace[0], [a, c] = g.members;
      const ca = app.bodyComp(a), cc = app.bodyComp(c), pl = app.jointSolveClient({[app.project.joints[0].id]: {rot: 180}}, {clamp: false});
      const P = (cid) => pl[cid] || app.compMatrix(cid) || new (V.target.constructor === Object ? Object : V.bodies.get(a).mesh.matrix.constructor)();
      const ma = V.bodies.get(a).mesh.matrix, mc = V.bodies.get(c).mesh.matrix;
      const drawn = ma.clone().invert().multiply(mc), want = P(ca).clone().invert().multiply(P(cc));
      return Math.max(...drawn.elements.map((x, i) => Math.abs(x - want.elements[i]))); })()""")
    check("in place: parts drawn in the joint's print pose relative to each other", rel < 1e-6, rel)
    await b.shot(os.path.join(out, "print_inplace.png"))
    await click_sel(b, '#print-panel [data-g=check]', 10)
    iss = await b.js("app.print.check.issues.map((i) => [i.kind, i.severity])")
    check("in place check: the hinge reported as info only (no warning / error)", ["inplace", "info"] in iss
          and not any(i[1] in ("warning", "error") for i in iss), iss)
    u0 = await b.js("app.undoStack.length")
    await click_sel(b, '#print-panel [data-g=inplace]', 5)
    st = await b.js("({ip: (app.project.print || {}).inPlace, g: (app.print.layout.inPlace || []).length, tags: document.querySelectorAll('#print-panel .pp-inplace').length})")
    check("checkbox off: print.inPlace false, parts laid out one by one", st["ip"] is False and st["g"] == 0 and st["tags"] == 0
          and await b.js("app.undoStack.length") == u0 + 1, st)
    await click_sel(b, '#print-panel [data-g=inplace]', 5)
    st = await b.js("({ip: 'inPlace' in (app.project.print || {}), g: (app.print.layout.inPlace || []).length})")
    check("checkbox on again: key removed, group back", st["ip"] is False and st["g"] == 1, st)
    await click_sel(b, '.tab[data-tab="solid"]', 3)
    errs = await b.js("JSON.stringify(window.__errs || [])")
    check("in place: no JS exceptions", errs == "[]", errs)


async def main(out):
    tmp = tempfile.mkdtemp()
    out = out or tmp
    os.makedirs(out, exist_ok=True)
    proj = os.path.join(tmp, "print_ui.cadproj.json")
    with open(proj, "w", encoding="utf-8") as fh:
        json.dump(PROJECT, fh)
    hinge = os.path.join(tmp, "print_inplace.cadproj.json")
    with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "regress", "library_hinge_flat.cadproj.json"), encoding="utf-8") as fh:
        hp = json.load(fh)
    hp.pop("expect", None)
    with open(hinge, "w", encoding="utf-8") as fh:
        json.dump(hp, fh)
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
            await asyncio.sleep(5)
            await run(b, out)
            await run_inplace(b, out, hinge)
    finally:
        subprocess.run(["taskkill", "/F", "/T", "/PID", str(proc.pid)], capture_output=True)
    print("PASSED" if not FAILS else f"FAILED: {len(FAILS)} check(s)")
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main(sys.argv[1] if len(sys.argv) > 1 else None)))
