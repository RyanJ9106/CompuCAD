"""Browser test for the Pattern / Mirror / Move dialogs (roadmap Stage 1 / 1H).

    FORGE_URL=http://127.0.0.1:8915/ FORGE_CDP=9915 .venv/Scripts/python tests/pattern_browser.py [out_dir]

Needs a running CompuCAD server (FORGE_URL) and Edge. Opens a scratch project written to a temp dir (the user's
projects are not touched) and drives the dialogs with real CDP mouse / keyboard input:
  - Rectangular pattern: an empty selection shows the error banner with OK disabled (V3: never "the last body");
    ticking a feature previews the instances; a clicked body edge becomes Direction 1 (axis2 field); typing the
    spacing updates the model; OK commits.
  - Circular pattern from a pre-selected body: Type = Bodies with that body, New-body copies, Type Angle +
    Total angle typed in.
  - Mirror of the pattern feature (pattern of a pattern tool) and a mirror plane picked on a face whose copies
    fall off the part: warning banner "had no effect".
  - Move: pre-selected body, typed angle spins it about its own centre; Pivot = Point without a point shows the
    error banner, picking an edge end fills the pivot.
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

PROJECT = {
    "format": "cadproj", "version": 1, "name": "1H pattern test", "units": "mm", "material": "PLA", "parameters": {},
    "features": [
        {"id": "plate", "type": "box", "name": "Plate", "size": [60, 40, 5], "operation": "new"},
        {"id": "skb", "type": "sketch", "plane": {"ref": "XY", "offset": "5"}, "points": {"c": [-20, -10]},
         "entities": [{"id": "c1", "type": "circle", "c": "c", "r": 3}], "constraints": []},
        {"id": "boss", "type": "extrude", "name": "Boss", "sketch": "skb", "profiles": "auto", "distance": "6", "operation": "join"},
        {"id": "cube", "type": "box", "name": "Cube", "size": [10, 10, 10], "position": [0, 50, 0], "operation": "new"},
    ],
    "bodies": {}, "rollback": None,
}

FAILS = []


def check(name, cond, got=None):
    print(("ok    " if cond else "FAIL  ") + name + ("" if got is None else f"   [{got}]"))
    if not cond:
        FAILS.append(name)


# the committed model (all features) from the backend: {status of the last feature, bodies: {id: [vol, bbox]}}
MODEL = """(async () => {
  const r = await fetch('/api/rebuild', { method: 'POST', headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ project: app.project, have: [...app.viewer.meshCache.keys()] }) });
  const p = await r.json(), fid = (app.dialog && app.dialog.f.id) || app.project.features[app.project.features.length - 1].id;
  const st = p.features.find((s) => s.id === fid) || {};
  const bodies = {}; for (const b of p.bodies) bodies[b.id] = [+b.stats.volume.toFixed(1), (b.stats.size || []).map((v) => +(+v).toFixed(2)), (b.stats.bbox || []).map((v) => +(+v).toFixed(2))];
  return { id: fid, status: st.status, message: st.message || '', participants: st.participants || null, bodies }; })()"""

DLG = """(() => { const d = app.dialog; if (!d) return null; const s = d.el.querySelector('.dlg-status');
  return { type: d.type, f: JSON.parse(JSON.stringify(d.f)), banner: s.classList.contains('hidden') ? '' : s.textContent,
           err: s.classList.contains('err'), warn: s.classList.contains('warn'), okDisabled: d.el.querySelector('[data-a=ok]').disabled,
           preview: app.viewer.featurePreview ? app.viewer.featurePreview.children.length : 0,
           labels: [...d.el.querySelectorAll('.field > label')].map((l) => l.textContent).filter(Boolean) }; })()"""


def rect_of(js_el):
    return f"""(() => {{ const e = {js_el}; if (!e) return null; e.scrollIntoView({{block: 'center'}}); const r = e.getBoundingClientRect();
      return [r.left + r.width / 2, r.top + r.height / 2]; }})()"""


def field(label):  # the .field row with this label
    return f"[...app.dialog.el.querySelectorAll('.field')].find((r) => r.querySelector('label') && r.querySelector('label').textContent === {json.dumps(label)})"


async def click_js(b, js_el, what):
    p = await b.js(rect_of(js_el))
    check(f"found {what}", p is not None)
    if p:
        await b.click(*p)
    return p


async def seg(b, label, button):
    await click_js(b, f"[...({field(label)}).querySelectorAll('button')].find((x) => x.textContent === {json.dumps(button)})", f"'{button}' in {label}")
    await asyncio.sleep(2)


async def type_into(b, label, text):
    await click_js(b, f"({field(label)}).querySelector('input')", f"input {label}")
    await b.js(f"(({field(label)}).querySelector('input')).select()")
    await b.call("Input.insertText", text=text)
    await b.key("Enter")
    await asyncio.sleep(2.5)


async def tick_feature(b, name):
    await click_js(b, f"[...app.dialog.el.querySelectorAll('.checklist label')].find((l) => l.textContent.includes({json.dumps(name)}))", f"checklist {name}")
    await asyncio.sleep(2.5)


async def ok(b):
    await click_js(b, "app.dialog.el.querySelector('[data-a=ok]')", "OK")
    await asyncio.sleep(2.5)


async def run(b, out):
    shot = lambda n: b.shot(os.path.join(out, n))  # noqa: E731
    # ---------------------------------------------------------------- rectangular pattern
    await b.js("app.openFeatureDialog('pattern_rect', null, null, {noSwing: true})"); await asyncio.sleep(2.5)
    d = await b.js(DLG)
    check("empty pattern: error banner 'Select features', OK disabled (V3)", d["err"] and "Select features" in d["banner"] and d["okDisabled"], d["banner"])
    check("rect dialog: Object type / Direction 1 / Quantity / Spacing / Direction 2 group", all(x in d["labels"] for x in ("Object type", "Direction 1", "Quantity", "Spacing")), d["labels"])
    m = await b.js(MODEL)
    check("empty pattern leaves the plate as it is", m["bodies"]["plate"][0] == 12169.6, m["bodies"]["plate"])
    await shot("rect_empty.png")
    await tick_feature(b, "Boss")
    d, m = await b.js(DLG), await b.js(MODEL)
    check("ticking Boss: no error, preview drawn", not d["err"] and d["preview"] > 0 and d["f"]["features"] == ["boss"], (d["banner"], d["preview"]))
    check("pattern of Boss adds 2 bosses to the plate", m["bodies"]["plate"][0] == 12508.9 and m["participants"] == ["plate"], m)
    await shot("rect_boss_preview.png")
    # Direction 1 from a clicked body edge: the plate's top left edge (along Y). Stage 3 / 3B: the Features box
    # is a canvas selection now (a face picks its feature) and stays active, so activate Direction 1 first
    await click_js(b, "app.dialog.el.querySelector('.selbox[data-key=dir1]')", "Direction 1 box")
    await b.click(*await b.js(f"{SCR}(-30, 5, 5)")); await asyncio.sleep(2.5)
    d = await b.js(DLG)
    check("clicking a body edge sets Direction 1 to that edge (axis2)", isinstance(d["f"].get("dir1"), dict) and "edge" in d["f"]["dir1"], d["f"].get("dir1"))
    await type_into(b, "Spacing", "12")
    d, m = await b.js(DLG), await b.js(MODEL)
    check("typed spacing 12 is stored", d["f"]["spacing1"] == "12", d["f"]["spacing1"])
    check("edge-direction pattern builds (ok / warning, volume grew)", m["status"] in ("ok", "warning") and m["bodies"]["plate"][0] > 12169.6, (m["status"], m["message"], m["bodies"]["plate"]))
    if m["status"] == "warning" or m["bodies"]["plate"][1][1] > 40:   # edge pointed to -Y: instances leave the plate
        await click_js(b, f"({field('Flip')}).querySelector('input')", "Flip")
        await asyncio.sleep(2.5)
        m = await b.js(MODEL)
    check("after Flip (if needed) the bosses sit on the plate", m["status"] == "ok" and m["bodies"]["plate"][0] == 12508.9 and max(abs(a - c) for a, c in zip(m["bodies"]["plate"][1], [60, 40, 11])) < 0.05, m)
    await click_js(b, "app.dialog.el.querySelector('[data-group=\"pattern.dir2\"]')", "Direction 2 group")
    await asyncio.sleep(0.5)
    d = await b.js(DLG)
    check("Direction 2 group expands", d["labels"].count("Quantity") == 2 and "Direction 2" in d["labels"], d["labels"])
    await shot("rect_edge_dir.png")
    await ok(b)
    m = await b.js(MODEL)
    check("OK commits the rectangular pattern", (await b.js("!!app.dialog")) is False and m["status"] == "ok", m)
    rect_id = m["id"]
    # ---------------------------------------------------------------- circular pattern from a pre-selected body
    # (3B: a body picked in the browser; a face picked in the canvas pre-selects a Faces pattern)
    await click_js(b, "[...document.querySelectorAll('#browser .tnode')].find((n) => n.querySelector('.name') && n.querySelector('.name').textContent === app.bodyName('cube'))", "Cube in the browser")
    await asyncio.sleep(0.5)
    await b.js("app.openFeatureDialog('pattern_circ', null, null, {noSwing: true})"); await asyncio.sleep(2.5)
    d = await b.js(DLG)
    check("pre-selected body: Type = Bodies with that body, New bodies", d["f"].get("patternType") == "bodies" and d["f"].get("bodies") == ["cube"] and d["f"].get("operation") == "new", d["f"])
    await seg(b, "Type", "Angle")
    await type_into(b, "Total angle", "90")
    d, m = await b.js(DLG), await b.js(MODEL)
    check("Angle type with 6 copies over 90 deg: 5 new bodies", d["f"]["extentType"] == "angle" and m["status"] == "ok" and len(m["bodies"]) == 7, (m["status"], m["message"], list(m["bodies"])))
    await b.js("app.viewer.fitAll && app.viewer.fitAll()"); await asyncio.sleep(0.5)
    await shot("circ_angle_bodies.png")
    await ok(b)
    # ---------------------------------------------------------------- mirror of the pattern feature
    await b.js("app.openFeatureDialog('mirror', null, null, {noSwing: true})"); await asyncio.sleep(2.5)
    d = await b.js(DLG)
    check("mirror opens with the Select features error", d["err"] and "Select features" in d["banner"], d["banner"])
    pname = await b.js(f"(app.project.features.find((x) => x.id === {json.dumps(rect_id)}) || {{}}).name")
    await tick_feature(b, pname)
    d, m = await b.js(DLG), await b.js(MODEL)
    check("mirror of a pattern feature (YZ) builds", m["status"] == "ok" and m["bodies"]["plate"][0] > 12508.9, (m["status"], m["message"], m["bodies"].get("plate")))
    await shot("mirror_yz_preview.png")
    await ok(b)
    m = await b.js(MODEL)
    check("OK commits the mirror", (await b.js("!!app.dialog")) is False and m["status"] == "ok" and m["bodies"]["plate"][0] > 12508.9, m)
    # a second mirror whose plane is a picked face: the copies fall off the plate
    await b.js("app.openFeatureDialog('mirror', null, null, {noSwing: true})"); await asyncio.sleep(2.5)
    await tick_feature(b, pname)
    await click_js(b,"app.dialog.el.querySelector('.selbox[data-key=plane]')", "plane box")
    await b.click(*await b.js(f"{SCR}(30, 3, 2.5)")); await asyncio.sleep(2.5)
    d = await b.js(DLG)
    check("mirror plane picked on the end face; copies fall off: warning banner", (d["f"]["plane"] or {}).get("ref") == "face" and d["warn"] and "had no effect" in d["banner"] and not d["okDisabled"], (d["f"]["plane"], d["banner"]))
    await shot("mirror_face_warning.png")
    await click_js(b, "app.dialog.el.querySelector('[data-a=cancel]')", "Cancel")
    await asyncio.sleep(2)
    # ---------------------------------------------------------------- move
    await b.click(*await b.js(f"{SCR}(1, 51, 10)")); await asyncio.sleep(0.5)
    await b.js("app.openFeatureDialog('move', null, null, {noSwing: true})"); await asyncio.sleep(2.5)
    d = await b.js(DLG)
    check("move: pre-selected body, pivot Centre", d["f"].get("bodies") == ["cube"] and d["f"].get("pivot") == "center", d["f"])
    # Stage 2 / 2G: Move opens as Free move; the axis + angle rows belong to the Rotate type
    await b.js(f"(() => {{ const s = ({field('Move type')}).querySelector('select'); s.value = 'rotate'; s.dispatchEvent(new Event('change')); }})()")
    await asyncio.sleep(2.5)
    await type_into(b, "Angle (°)", "45")
    m = await b.js(MODEL)
    bb = m["bodies"]["cube"][1]
    check("45 deg about World Z spins the cube in place", m["status"] == "ok" and abs(bb[0] - 14.14) < 0.05 and abs(m["bodies"]["cube"][2][0] + 7.07) < 0.05, (m["status"], bb, m["bodies"]["cube"][2]))
    await seg(b, "Pivot", "Point")
    d = await b.js(DLG)
    check("Pivot = Point without a point: error banner, OK disabled", d["err"] and "pivot point" in d["banner"] and d["okDisabled"], d["banner"])
    await shot("move_pivot_missing.png")
    await click_js(b, "app.dialog.el.querySelector('.selbox[data-key=pivotPoint]')", "pivot point box")
    await b.click(*await b.js(f"{SCR}(28, -20, 5)")); await asyncio.sleep(2.5)
    d = await b.js(DLG)
    pp = [float(v) for v in (d["f"].get("pivotPoint") or [])]
    check("clicking near the plate corner fills the pivot point", pp and max(abs(a - c) for a, c in zip(pp, [30, -20, 5])) < 1e-6 and not d["err"], (pp, d["banner"]))
    await shot("move_pivot_point.png")
    await ok(b)
    m = await b.js(MODEL)
    check("OK commits the move", m["status"] == "ok", m)


async def main(out):
    tmp = tempfile.mkdtemp()
    out = out or tmp
    os.makedirs(out, exist_ok=True)
    proj = os.path.join(tmp, "pattern_1h.cadproj.json")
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
            for _ in range(60):   # the app module can take a while to load in a fresh headless profile
                if await b.js("typeof window.app === 'object' && typeof app.open === 'function'"):
                    break
                await asyncio.sleep(0.5)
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
    print("PASSED" if not FAILS else f"FAILED: {len(FAILS)} check(s)")
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main(sys.argv[1] if len(sys.argv) > 1 else None)))
