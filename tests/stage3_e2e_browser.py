"""End-to-end Stage 3 walkthrough: a part built in the browser keeps every feature on its face when an early
parameter changes a lot (persistent face names, 3.0 / 3A-3D).

    FORGE_URL=http://127.0.0.1:8961/ FORGE_CDP=9990 .venv/Scripts/python tests/stage3_e2e_browser.py [out_dir]

Needs a running CompuCAD server (FORGE_URL) and Edge (helpers from tests/manip_browser.py). Opens a scratch project
(a fully constrained L x W rectangle extruded H, written to a temp dir) and, with real mouse picks and the dialogs'
OK button:
  1. Fillet r4 on the clicked back-right vertical edge.
  2. Simple 5 mm through hole on the top face (face placement, click).
  3. Sketch on the top face (right-click > Create sketch on this face), a r5 circle, extruded 5 mm as a boss (join).
  4. Press Pull, New offset: the front face pushed out 2 mm.
  5. Press Pull, Automatic on the boss top +3: resolves to Modify existing feature (boss distance 5 -> 8); OK
     writes the edit into the boss and leaves no press pull in the timeline.
  6. Rectangular pattern, Features: the boss picked by clicking its side face in the canvas, 2 along Y, 12 apart.
Then L 60 -> 120 and H 10 -> 16: every feature must stay ok and on its face (volume formula, boss tops at H + 8,
the fillet still on the back-right corner); then back to the original values (same volume as before). The page must
log no JS exception or console.error. Screenshots go to out_dir.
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
    "format": "cadproj", "version": 1, "name": "Stage 3 e2e block", "units": "mm", "material": "PLA",
    "parameters": {"L": {"expr": "60"}, "W": {"expr": "40"}, "H": {"expr": "10"}},
    "features": [
        {"id": "sk0", "type": "sketch", "plane": "XY",
         "points": {"a": [-30, -20], "b": [30, -20], "c": [30, 20], "d": [-30, 20]},
         "entities": [{"id": "l1", "type": "line", "p1": "a", "p2": "b"}, {"id": "l2", "type": "line", "p1": "b", "p2": "c"},
                      {"id": "l3", "type": "line", "p1": "c", "p2": "d"}, {"id": "l4", "type": "line", "p1": "d", "p2": "a"},
                      {"id": "dg", "type": "line", "p1": "a", "p2": "c", "construction": True}],
         "constraints": [{"type": "horizontal", "e": "l1"}, {"type": "horizontal", "e": "l3"},
                         {"type": "vertical", "e": "l2"}, {"type": "vertical", "e": "l4"},
                         {"type": "midpoint", "p": "O", "e": "dg"},
                         {"type": "length", "e": "l1", "value": "L"}, {"type": "length", "e": "l2", "value": "W"}]},
        {"id": "base", "type": "extrude", "sketch": "sk0", "profiles": "auto", "extent": "distance", "distance": "H",
         "operation": "new"},
    ],
    "bodies": {"base": {"name": "Block", "color": "#7fa7c9", "visible": True}}, "rollback": None,
}

OK = "document.querySelector('#dialog [data-a=ok]')"
STATE = """(() => { const b = app.payload.bodies.map((x) => ({id: x.id, vol: x.stats && x.stats.volume, valid: x.stats && x.stats.valid,
    solids: x.stats && x.stats.solids, bbox: x.stats && x.stats.bbox}));
  return {features: app.payload.features.map((s) => [s.id, s.status, s.message || '']), bodies: b, dialog: app.dialog && app.dialog.type,
          n: app.project.features.length}; })()"""
BANNER = """(() => { const s = document.querySelector('#dialog .dlg-status'); const ok = document.querySelector('#dialog [data-a=ok]');
  return s ? {text: s.classList.contains('hidden') ? '' : s.textContent, cls: s.className, okDisabled: !!(ok && ok.disabled)} : null; })()"""


def expected_volume(L, W, H):
    """Block L x (W + 2) x H, minus the r4 corner fillet and the 5 mm through hole, plus two r5 x 8 bosses."""
    return L * (W + 2) * H - 16 * (1 - math.pi / 4) * H - math.pi * 2.5 ** 2 * H + 2 * math.pi * 25 * 8


async def wait_app(b):
    for _ in range(120):
        if await b.js("typeof window.app === 'object' && !!window.app && typeof window.app.open === 'function'"):
            return True
        await asyncio.sleep(0.5)
    return False


async def click_world(b, x, y, z, wait=0.4):
    await b.click(*await b.js(f"{SCR}({x}, {y}, {z})"))
    await asyncio.sleep(wait)


async def click_el(b, expr):
    xy = await b.js(f"(() => {{ const e = {expr}; if (!e) return null; e.scrollIntoView({{block: 'nearest'}}); const r = e.getBoundingClientRect(); return [r.left + r.width / 2, r.top + r.height / 2]; }})()")
    if xy is None:
        return False
    await b.click(*xy)
    await asyncio.sleep(0.6)
    return True


async def view(b, d):
    # fit() starts its own camera animation, which would cancel the turn: turn first, then fit
    await b.js(f"(() => {{ const V = app.viewer, T = V.target.constructor; V.setView(new T({d[0]}, {d[1]}, {d[2]}), new T(0, 0, 1)); }})()")
    await asyncio.sleep(0.8)
    await b.js("app.viewer.fit()")
    await asyncio.sleep(0.8)


async def type_field(b, label, text):
    await b.js(f"""(() => {{ const row = [...document.querySelectorAll('#dialog .field')].find((r) => r.querySelector('label') && r.querySelector('label').textContent === {json.dumps(label)});
        const i = row.querySelector('input'); i.focus(); i.select(); }})()""")
    await b.call("Input.insertText", text=text)
    await b.key("Enter")
    await asyncio.sleep(2.5)


async def set_select(b, label, value):
    await b.js(f"""(() => {{ const row = [...document.querySelectorAll('#dialog .field')].find((r) => r.querySelector('label') && r.querySelector('label').textContent === {json.dumps(label)});
        const s = row.querySelector('select'); s.value = {json.dumps(value)}; s.dispatchEvent(new Event('change')); }})()""")
    await asyncio.sleep(2.5)


async def settle(b, extra=0.5):
    for _ in range(60):
        if not await b.js("!!(app.busy || app.rebuilding || app._rebuildPending)"):
            break
        await asyncio.sleep(0.25)
    await asyncio.sleep(extra)


async def commit(b, name, out):
    await asyncio.sleep(2.5)
    ban = await b.js(BANNER)
    check(f"{name}: dialog has no error before OK", ban is not None and not ban["okDisabled"] and "err" not in ban["cls"], ban)
    await b.shot(os.path.join(out, f"{name}_dialog.png"))
    await click_el(b, OK)
    await asyncio.sleep(3.5)
    s = await b.js(STATE)
    bad = [f for f in s["features"] if f[1] != "ok"]
    check(f"{name}: committed, every feature ok", s["dialog"] is None and not bad, (s["dialog"], bad))
    return s


async def run(b, out):
    L, W, H = 60, 40, 10
    await view(b, (1, 1.3, 1))
    # 1 ---------------------------------------------------------------- fillet on a clicked edge
    await b.js("app.openFeatureDialog('fillet', null, {radius: '4'}, {noSwing: true})"); await asyncio.sleep(2)
    await click_world(b, 30, 20, 5); await asyncio.sleep(2.5)
    items = await b.js("(app.dialog.f.edges && app.dialog.f.edges.items || [])")
    check("fillet: the back-right vertical edge is picked", len(items) == 1 and abs(items[0]["m"][0] - 30) < 0.5 and abs(items[0]["m"][1] - 20) < 0.5, items)
    s = await commit(b, "1_fillet", out)
    v_block = L * W * H - 16 * (1 - math.pi / 4) * H
    check("fillet: r4 corner removed", abs(s["bodies"][0]["vol"] - v_block) < 0.5, (s["bodies"], v_block))
    await view(b, (1, -1.3, 1))
    # 2 ---------------------------------------------------------------- hole on the top face
    await b.js("app.openFeatureDialog('hole', null, {placement: 'face', tapType: 'simple', diameter: '5', extent: 'all'}, {noSwing: true})")
    await asyncio.sleep(2)
    await click_world(b, -15, 0, 10); await asyncio.sleep(3)
    hf = await b.js("app.dialog.f")
    check("hole: top face picked by name, centre near (-15, 0)", (hf.get("face") or {}).get("tag") and hf.get("points3d")
          and abs(float(hf["points3d"][0][0]) + 15) < 1 and abs(float(hf["points3d"][0][1])) < 1, (hf.get("face"), hf.get("points3d")))
    s = await commit(b, "2_hole", out)
    v_block -= math.pi * 6.25 * H
    check("hole: 5 mm through", abs(s["bodies"][0]["vol"] - v_block) < 0.5, (s["bodies"], v_block))
    # 3 ---------------------------------------------------------------- sketch on the top face + boss
    x, y = await b.js(f"{SCR}(5, 8, 10)")
    await b.mouse("mouseMoved", x, y)
    await b.mouse("mousePressed", x, y, button="right", buttons=2)
    await b.mouse("mouseReleased", x, y, button="right", buttons=0)
    await asyncio.sleep(1.0)
    clicked = await b.js("""(() => { const it = [...document.querySelectorAll('button, div')].find((x) => x.textContent === 'Create sketch on this face' && x.offsetParent);
        if (!it) return false; it.click(); return true; })()""")
    await settle(b, 2)
    pl = await b.js("app.sketchFeature ? JSON.parse(JSON.stringify(app.sketchFeature.plane)) : null")
    check("sketch on the top face: face plane spec with name + follow anchor", clicked and pl and pl.get("ref") == "face" and pl.get("tag") and pl.get("per"), pl)
    await b.js("""(() => { const f = app.sketchFeature; f.points = Object.assign(f.points || {}, {bc: [15, 0]});
        f.entities = (f.entities || []).concat([{id: 'bc1', type: 'circle', c: 'bc', r: 5}]);
        f.constraints = (f.constraints || []).concat([{type: 'hdistance', a: 'O', b: 'bc', value: '15'}, {type: 'vdistance', a: 'O', b: 'bc', value: '0'},
                                                       {type: 'radius', e: 'bc1', value: '5'}]); })()""")
    await b.shot(os.path.join(out, "3a_sketch_on_face.png"))
    await b.js("app.finishSketch()")
    await settle(b, 2)
    skid = await b.js("app.project.features[app.project.features.length - 1].id")
    st = await b.js(STATE)
    check("sketch on face: committed ok", dict((f[0], f[1]) for f in st["features"]).get(skid) == "ok", st["features"])
    await b.js(f"app.openFeatureDialog('extrude', null, {{sketch: {json.dumps(skid)}, profiles: 'auto', distance: '5', operation: 'join'}}, {{noSwing: true}})")
    s = await commit(b, "3b_boss", out)
    boss_id = await b.js("app.project.features[app.project.features.length - 1].id")
    check("boss: joined on top (one body, top at z = 15)", len(s["bodies"]) == 1 and abs(s["bodies"][0]["bbox"][5] - 15) < 0.05
          and abs(s["bodies"][0]["vol"] - (v_block + math.pi * 25 * 5)) < 0.5, s["bodies"])
    # 4 ---------------------------------------------------------------- press pull (new offset) on the front face
    await b.js("app.openFeatureDialog('press_pull', null, {}, {noSwing: true})"); await asyncio.sleep(1.5)
    await view(b, (1, -1.3, 1))         # finishing the face sketch left the camera looking down on it
    await click_world(b, 0, -20, 5); await asyncio.sleep(1.5)
    items = await b.js("(app.dialog && app.dialog.f.faces && app.dialog.f.faces.items) || []")
    check("press pull: the front face picked", len(items) == 1 and abs(items[0]["n"][1] + 1) < 1e-6, items)
    await set_select(b, "Offset type", "offset")
    await type_field(b, "Distance", "2")
    s = await commit(b, "4_presspull_front", out)
    f = await b.js("app.project.features[app.project.features.length - 1]")
    check("press pull front: stays in the timeline as an offset", f["type"] == "press_pull" and f.get("offsetType") == "offset", f)
    v_now = L * (W + 2) * H - 16 * (1 - math.pi / 4) * H - math.pi * 6.25 * H + math.pi * 25 * 5
    check("press pull front: +2 mm across the front", abs(s["bodies"][0]["vol"] - v_now) < 0.5, (s["bodies"], v_now))
    # 5 ---------------------------------------------------------------- press pull Automatic -> modify the boss
    n0 = s and (await b.js("app.project.features.length"))
    await b.js("app.openFeatureDialog('press_pull', null, {}, {noSwing: true})"); await asyncio.sleep(1.5)
    await click_world(b, 15, 2, 15); await asyncio.sleep(1.5)
    items = await b.js("(app.dialog && app.dialog.f.faces && app.dialog.f.faces.items) || []")
    check("press pull modify: boss top picked (named by the boss)", len(items) == 1 and str(items[0].get("tag", "")).startswith(boss_id + "/"), items)
    await type_field(b, "Distance", "3")
    ban = await b.js(BANNER)
    for _ in range(20):
        if ban and "5 → 8" in ban["text"]:
            break
        await asyncio.sleep(0.5)
        ban = await b.js(BANNER)
    check("Automatic resolves to Modify existing feature: note boss distance 5 → 8", ban and "info" in ban["cls"] and "distance 5 → 8" in ban["text"] and not ban["okDisabled"], ban)
    await b.shot(os.path.join(out, "5_presspull_modify_dialog.png"))
    await click_el(b, OK); await asyncio.sleep(4)
    feats = await b.js("app.project.features.map((f) => [f.id, f.type, f.distance === undefined ? null : f.distance])")
    bf = next((x for x in feats if x[0] == boss_id), None)
    check("modify: OK writes distance 8 into the boss and leaves no press pull", bf and str(bf[2]) == "8" and len(feats) == n0, feats)
    s = await b.js(STATE)
    v_now += math.pi * 25 * 3
    check("modify: every feature ok, boss top at z = 18", all(x[1] == "ok" for x in s["features"]) and abs(s["bodies"][0]["bbox"][5] - 18) < 0.05
          and abs(s["bodies"][0]["vol"] - v_now) < 0.5, (s["features"], s["bodies"], v_now))
    # 6 ---------------------------------------------------------------- pattern of the boss picked on the canvas
    await b.js("app.openFeatureDialog('pattern_rect', null, {dir1: {world: 'Y'}, count1: '2', spacing1: '12'}, {noSwing: true})")
    await asyncio.sleep(2.5)
    act = await b.js("[app.dialog.activeField, app.dialog.f.patternType]")
    check("pattern: Features box active", act == ["features", "features"], act)
    await click_world(b, 20, 0, 14, wait=2.5)       # boss side face (+X)
    fs = await b.js("app.dialog.f.features")
    check("pattern: clicking the boss side face selects the boss feature", fs == [boss_id], (fs, boss_id))
    s = await commit(b, "6_pattern_boss", out)
    v_now += math.pi * 25 * 8
    check("pattern: second boss joined", len(s["bodies"]) == 1 and abs(s["bodies"][0]["vol"] - expected_volume(L, W, H)) < 0.5,
          (s["bodies"], expected_volume(L, W, H)))
    v_orig = s["bodies"][0]["vol"]
    await view(b, (1, -1.3, 1)); await b.shot(os.path.join(out, "7_built_iso.png"))
    await view(b, (1, 1.3, 1)); await b.shot(os.path.join(out, "7_built_iso_back.png"))
    # 7 ---------------------------------------------------------------- change early parameters a lot
    for (Ln, Hn) in ((120, 16), (60, 10)):
        await b.js(f"app.project.parameters.L.expr = '{Ln}'; app.project.parameters.H.expr = '{Hn}'; app.rebuild()")
        await asyncio.sleep(2); await settle(b, 3)
        s = await b.js(STATE)
        bad = [x for x in s["features"] if x[1] != "ok"]
        check(f"L={Ln} H={Hn}: every feature ok", not bad, bad)
        b0 = s["bodies"][0] if s["bodies"] else {}
        ev = expected_volume(Ln, W, Hn)
        check(f"L={Ln} H={Hn}: one valid body, volume {ev:.1f} (fillet, hole, two bosses, press pull all on their faces)",
              len(s["bodies"]) == 1 and b0.get("valid") and b0.get("solids") == 1 and abs(b0["vol"] - ev) < 1, (s["bodies"], ev))
        bb = b0.get("bbox") or [0] * 6
        check(f"L={Ln} H={Hn}: bbox x +-{Ln / 2}, y -{W / 2 + 2}..{W / 2}, bosses up to z = {Hn + 8}",
              abs(bb[0] + Ln / 2) < 0.05 and abs(bb[3] - Ln / 2) < 0.05 and abs(bb[1] + W / 2 + 2) < 0.05 and abs(bb[4] - W / 2) < 0.05
              and abs(bb[5] - (Hn + 8)) < 0.05, bb)
        corner = await b.js(f"""(async () => {{ const r = await fetch('/api/rebuild', {{ method: 'POST', headers: {{ 'Content-Type': 'application/json' }},
            body: JSON.stringify({{ project: app.project, have: [...app.viewer.meshCache.keys()] }}) }}); const p = await r.json();
            return p.features.map((s) => s.id); }})()""")
        check(f"L={Ln} H={Hn}: server rebuild lists every feature", corner and len(corner) == s["n"], corner)
        if Ln == 120:
            await view(b, (1, -1.3, 1)); await b.shot(os.path.join(out, "8_L120_H16_iso.png"))
            await view(b, (1, 1.3, 1)); await b.shot(os.path.join(out, "8_L120_H16_iso_back.png"))
            await view(b, (0, 0, 1)); await b.shot(os.path.join(out, "8_L120_H16_top.png"))
        else:
            check("back to L=60 H=10: same volume as built", abs(b0["vol"] - v_orig) < 0.01, (b0["vol"], v_orig))


async def main(out):
    tmp = tempfile.mkdtemp()
    out = out or tmp
    os.makedirs(out, exist_ok=True)
    proj = os.path.join(tmp, "stage3_e2e.cadproj.json")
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
