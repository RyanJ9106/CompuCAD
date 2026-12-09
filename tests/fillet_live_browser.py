"""Browser test for Stage 3 / 3C: fillet / chamfer feature selection sets ("select edges, faces, or features").

    FORGE_URL=http://127.0.0.1:9215/ FORGE_CDP=10215 .venv/Scripts/python tests/fillet_live_browser.py [out_dir]

Needs a running CompuCAD server (FORGE_URL) and Edge (started headless on FORGE_CDP, killed on exit). Opens a
scratch project (plate b1 + two bosses ex1 / ex2 of radius R) and checks with real CDP mouse input:
  - Fillet: activating the Features box and clicking boss ex1's top face selects feature ex1 (features ['ex1']),
    highlights ex1's faces, the preview is ok; clicking again deselects it, a third click selects it again;
    the + drop-down adds ex2; OK commits it and the result equals the backend's own build;
  - after R = 6 -> 9 the fillet still fillets both bosses (ok, same volume as the backend's build);
  - editing it shows the feature names in the Features box; then the fillet is deleted;
  - Rule fillet Between Faces/Features: Features = ex1 (click), Features 2 = b1 (click on the plate top) fillets
    only the circle where boss ex1 meets the plate; OK commits;
  - Chamfer: a "More sets" row with its own Features box (click boss ex2) stores sets[0].features = ['ex2'].
Screenshots go to out_dir. Exit code 0 when every check passes.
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
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from manip_browser import EDGE, SCR, Browser  # noqa: E402

URL = os.environ.get("FORGE_URL", "http://127.0.0.1:8765/")
CDP = int(os.environ.get("FORGE_CDP", "9333"))

PROJECT = {"format": "cadproj", "version": 1, "name": "3C feature sets", "units": "mm", "material": "PLA",
           "parameters": {"R": {"expr": "6"}},
           "features": [
               {"id": "b1", "type": "box", "size": [80, 40, 10], "position": [0, 0, 0], "centered": True, "operation": "new"},
               {"id": "sk1", "type": "sketch", "plane": {"ref": "XY", "offset": "10"}, "points": {"c": [-20, 0], "d": [20, 0]},
                "entities": [{"id": "c1", "type": "circle", "c": "c", "r": 6}, {"id": "c2", "type": "circle", "c": "d", "r": 6}],
                "constraints": [{"type": "fix", "p": "c"}, {"type": "fix", "p": "d"}, {"type": "radius", "e": "c1", "value": "R"},
                                {"type": "radius", "e": "c2", "value": "R"}]},
               {"id": "ex1", "type": "extrude", "sketch": "sk1", "profiles": [[-20, 0]], "extent": "distance", "distance": 8, "operation": "join"},
               {"id": "ex2", "type": "extrude", "sketch": "sk1", "profiles": [[20, 0]], "extent": "distance", "distance": 5, "operation": "join"}],
           "bodies": {}, "rollback": None}

FAILS = []


def check(name, cond, got=None):
    got = None if got is None else str(got).encode("ascii", "replace").decode()
    print(("ok    " if cond else "FAIL  ") + name + ("" if got is None else f"   [{got}]"))
    if not cond:
        FAILS.append(name)


def backend(project, params=None):
    """(statuses, {body id: volume}) of the project built by this checkout's backend."""
    from cad import model
    p = copy.deepcopy(project)
    for k, v in (params or {}).items():
        p["parameters"][k]["expr"] = str(v)
    state, stats, *_ = model.rebuild(p)
    return {s["id"]: s["status"] for s in stats}, {b["id"]: round(b["shape"].Volume(), 3) for b in state.bodies}


HOOK = """(() => { if (app._testHook) return; app._testHook = true; app._pend = 0; app._pvPending = false;
  const rb = app.rebuild.bind(app), pf = app.previewFeature.bind(app);
  app.rebuild = async (...a) => { app._pvPending = false; app._pend++; try { return await rb(...a); } finally { app._pend--; } };
  app.previewFeature = (...a) => { app._pvPending = true; return pf(...a); }; })()"""

STATE = """(async () => { const r = await fetch('/api/rebuild', { method: 'POST', headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ project: app.project, have: [] }) });
  const p = await r.json(); return {features: p.features.map((s) => [s.id, s.status, s.message || '']),
    bodies: p.bodies.map((b) => [b.id, +b.stats.volume.toFixed(3)])}; })()"""

DLG = """(() => { const d = app.dialog; if (!d) return null; const st = document.querySelector('#dialog .dlg-status');
  const ok = document.querySelector('#dialog [data-a=ok]'); const pv = app.payload && app.payload.preview;
  const hl = d.selectionHighlights();
  return {type: d.type, f: JSON.parse(JSON.stringify(d.f)), status: st.className, msg: st.textContent, okDisabled: ok.disabled,
          pvStatus: pv && pv.status, pvMsg: pv && pv.message, active: d.activeField,
          hl: hl.map((h) => [h.kind, h.bodyId, h.info && h.info.tag]),
          boxes: [...document.querySelectorAll('#dialog .selbox')].map((b) => [b.dataset.key, b.textContent])}; })()"""


async def settle(b, t=2.5):
    await asyncio.sleep(min(t, 1.0))
    t0 = time.monotonic()
    while time.monotonic() - t0 < 90:
        if not await b.js("!!(window.app && (app._pend > 0 || app._pvPending))"):
            break
        await asyncio.sleep(0.3)
    await asyncio.sleep(max(0.0, t - 1.0) if t > 1.0 else 0.2)


async def click_world(b, x, y, z):
    await b.click(*await b.js(f"{SCR}({x}, {y}, {z})"))
    await settle(b)


async def click_el(b, selector_js):
    """Real mouse click in the middle of the element the JS expression returns."""
    r = await b.js(f"(() => {{ const e = {selector_js}; if (!e) return null; const r = e.getBoundingClientRect(); return [r.left + r.width / 2, r.top + r.height / 2]; }})()")
    if not r:
        return False
    await b.click(*r)
    await settle(b, 1.5)
    return True


def box(key):
    return f"document.querySelector('#dialog .selbox[data-key=\"{key}\"]')"


def seg_button(label, text):
    return (f"[...document.querySelectorAll('#dialog .field')].filter((r) => r.querySelector('label') && r.querySelector('label').textContent === {json.dumps(label)})"
            f".map((r) => [...r.querySelectorAll('button')].find((x) => x.textContent === {json.dumps(text)})).find(Boolean)")


async def run(b, path, out):
    await b.js(f"app.open({json.dumps(path)})")
    await settle(b, 2)
    await b.js("(() => { const V = app.viewer; const T = V.target.constructor; V.animateTo(new T(0.6, -1.2, 1.1).normalize(), new T(0, 0, 1)); })()")
    await settle(b, 1.5)

    # --- fillet: Features box, click boss ex1's top face
    await b.js("app.openFeatureDialog('fillet', null, {radius: '1'}, {noSwing: true})")
    await settle(b, 1.5)
    check("fillet dialog has a Features box", await click_el(b, box("features")))
    s = await b.js(DLG)
    check("Features box active", s["active"] == "features", s["active"])
    await click_world(b, -20, 2, 18)
    s = await b.js(DLG)
    check("click on boss ex1 top selects feature ex1", s["f"].get("features") == ["ex1"], s["f"].get("features"))
    tags = sorted({h[2] for h in s["hl"] if h[0] == "face"})
    check("ex1's faces are highlighted (end + side)", tags == ["ex1/end", "ex1/side/c1"], s["hl"])
    check("preview ok, no banner", s["pvStatus"] == "ok" and "hidden" in s["status"], (s["pvStatus"], s.get("pvMsg"), s["status"]))
    check("Features box summary names the feature", any(k == "features" and "ex1" in t for k, t in s["boxes"]), s["boxes"])
    await b.shot(os.path.join(out, "3c_fillet_feature_pick.png"))
    await click_world(b, -20 + 6, 0, 14)   # the side face of the same feature: deselects it
    s = await b.js(DLG)
    check("clicking another face of ex1 deselects the feature", not s["f"].get("features"), s["f"].get("features"))
    await click_world(b, -20, 2, 18)
    s = await b.js(DLG)
    check("third click selects it again", s["f"].get("features") == ["ex1"], s["f"].get("features"))
    # + drop-down (timeline list of earlier features)
    opts = await b.js("[...document.querySelectorAll('#dialog .featsel select option')].map((o) => o.value)")
    check("+ list offers the earlier solid features (no sketch)", opts[:1] == [""] and "ex2" in opts and "sk1" not in opts, opts)
    await b.js("(() => { const s = document.querySelector('#dialog .featsel select'); s.value = 'ex2'; s.dispatchEvent(new Event('change')); })()")
    await settle(b)
    s = await b.js(DLG)
    check("+ list adds ex2", s["f"].get("features") == ["ex1", "ex2"], s["f"].get("features"))
    check("preview ok with both features", s["pvStatus"] == "ok", (s["pvStatus"], s.get("pvMsg")))
    await b.shot(os.path.join(out, "3c_fillet_two_features.png"))
    await b.js("document.querySelector('#dialog [data-a=ok]').click()")
    await settle(b, 2)
    fl = await b.js("JSON.parse(JSON.stringify(app.project.features[app.project.features.length - 1]))")
    check("OK commits features ['ex1', 'ex2']", fl.get("type") == "fillet" and fl.get("features") == ["ex1", "ex2"], fl)
    proj = await b.js("JSON.parse(JSON.stringify(app.project))")
    sts, vols = backend(proj)
    s0 = await b.js(STATE)
    check("app model: all ok", all(f[1] == "ok" for f in s0["features"]), s0["features"])
    check("app volume = backend build", abs(s0["bodies"][0][1] - vols["b1"]) < 1e-2, (s0["bodies"], vols))
    plain = copy.deepcopy(proj)
    plain["features"] = plain["features"][:-1]
    _s, vplain = backend(plain)
    check("the fillet changed the body (both bosses filleted)", abs(vols["b1"] - vplain["b1"]) > 1, (vols, vplain))

    # --- parameter change: the selection follows the bosses
    await b.js("app.project.parameters.R.expr = '9'; app.rebuild()")
    await settle(b, 3)
    s1 = await b.js(STATE)
    _sts, vols9 = backend(proj, {"R": 9})
    check("R=9: every feature ok", all(f[1] == "ok" for f in s1["features"]), s1["features"])
    check("R=9: volume = backend build", abs(s1["bodies"][0][1] - vols9["b1"]) < 1e-2, (s1["bodies"], vols9))
    await b.shot(os.path.join(out, "3c_fillet_R9.png"))
    await b.js(f"app.editFeature(app.project.features.find((f) => f.id === {json.dumps(fl['id'])}))")
    await settle(b, 2)
    s = await b.js(DLG)
    check("edit: Features box shows both names", any(k == "features" and "ex1" in t and "ex2" in t for k, t in s["boxes"]), s["boxes"])
    await b.js("app.closeDialog(false)")
    await settle(b, 1)

    # once fl1 has filleted the bosses, no sharp edge is left between them and the plate: delete fl1 first
    await b.js("app.project.features = app.project.features.filter((f) => f.id !== %s); app.rebuild()" % json.dumps(fl["id"]))
    await settle(b, 2)

    # --- rule fillet between features
    await b.js("app.openFeatureDialog('fillet', null, {radius: '2'}, {noSwing: true})")
    await settle(b, 1.5)
    await click_el(b, seg_button("Type", "Rule fillet"))
    await click_el(b, seg_button("Rule", "Between faces/features"))
    check("rule fillet: Features box", await click_el(b, box("features")))
    await click_world(b, -20, 2, 18)
    check("rule fillet: Features 2 box", await click_el(b, box("features2")))
    await click_world(b, 0, -10, 10)
    s = await b.js(DLG)
    check("rule between: features ['ex1'], features2 ['b1']", s["f"].get("features") == ["ex1"] and s["f"].get("features2") == ["b1"]
          and s["f"].get("filletType") == "rule" and s["f"].get("rule") == "between", s["f"])
    check("rule preview ok", s["pvStatus"] == "ok", (s["pvStatus"], s.get("pvMsg")))
    await b.shot(os.path.join(out, "3c_rule_between_features.png"))
    await b.js("document.querySelector('#dialog [data-a=ok]').click()")
    await settle(b, 2)
    proj = await b.js("JSON.parse(JSON.stringify(app.project))")
    sts, _v = backend(proj)
    s2 = await b.js(STATE)
    check("rule fillet committed and ok", all(f[1] == "ok" for f in s2["features"]) and proj["features"][-1].get("features2") == ["b1"], s2["features"])

    # --- chamfer: Features in a More sets row
    await b.js("app.openFeatureDialog('chamfer', null, {distance: '0.5'}, {noSwing: true})")
    await settle(b, 1.5)
    await click_el(b, box("features"))
    await click_world(b, -20, 2, 18)
    add = await b.js("[...document.querySelectorAll('#dialog button')].find((x) => x.textContent.includes('Add set'))")
    await click_el(b, "[...document.querySelectorAll('#dialog button')].find((x) => x.textContent.includes('Add set'))")
    s = await b.js(DLG)
    rowbox = next((k for k, _t in s["boxes"] if k.startswith("sets/") and k.endswith("features")), None)
    check("chamfer: the set row has a Features box", rowbox is not None, s["boxes"])
    if rowbox:
        await click_el(b, box(rowbox))
        await click_world(b, 20, 2, 15)
    s = await b.js(DLG)
    rows = s["f"].get("sets") or [{}]
    check("chamfer: set 1 features ['ex1'], set 2 features ['ex2']", s["f"].get("features") == ["ex1"] and rows[0].get("features") == ["ex2"], s["f"])
    check("chamfer preview ok", s["pvStatus"] == "ok", (s["pvStatus"], s.get("pvMsg")))
    await b.shot(os.path.join(out, "3c_chamfer_sets.png"))
    await b.js("document.querySelector('#dialog [data-a=ok]').click()")
    await settle(b, 2)
    s3 = await b.js(STATE)
    check("chamfer committed and ok", all(f[1] == "ok" for f in s3["features"]), s3["features"])
    await b.shot(os.path.join(out, "3c_final.png"))


async def main(out):
    tmp = tempfile.mkdtemp()
    out = out or tmp
    os.makedirs(out, exist_ok=True)
    path = os.path.join(tmp, "fillet_live.cadproj.json")
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(PROJECT, fh)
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
            await run(b, path, out)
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
