"""Browser test for Stage 3 / 3B: Pattern / Mirror object types Features (canvas + timeline picking) and Faces.

    FORGE_URL=http://127.0.0.1:9213/ FORGE_CDP=10214 .venv/Scripts/python tests/pattern_features_browser.py [out_dir]

Needs a running CompuCAD server (FORGE_URL) and Edge. Opens a scratch project (plate, square boss, fillet on the
boss's vertical edges, a blind pocket) and drives the dialogs with real CDP mouse input:
  - Rectangular pattern, Features: clicking a boss side face selects the Boss feature (face name -> generating
    feature), clicking a fillet face adds the Fillet (patterned by its before/after delta), the model gets three
    rounded bosses; clicking the boss face again removes it; a timeline click adds / removes a feature; a face
    picked in the canvas highlights every face of the selected features.
  - Object type Faces: the pocket's wall and floor picked in the canvas give a Faces pattern; OK commits it.
  - Mirror: a face of a pattern instance picks the pattern feature itself.
  - Pre-selected face -> Mirror opens as a Faces mirror with that face.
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

SQ = {"a": [-45, -5], "b": [-35, -5], "c": [-35, 5], "d": [-45, 5]}
PROJECT = {
    "format": "cadproj", "version": 1, "name": "3B pattern features test", "units": "mm", "material": "PLA", "parameters": {},
    "features": [
        {"id": "plate", "type": "box", "name": "Plate", "size": [100, 30, 5], "operation": "new"},
        {"id": "skb", "type": "sketch", "name": "BossSketch", "plane": {"ref": "XY", "offset": "5"}, "points": SQ,
         "entities": [{"id": "l1", "type": "line", "p1": "a", "p2": "b"}, {"id": "l2", "type": "line", "p1": "b", "p2": "c"},
                      {"id": "l3", "type": "line", "p1": "c", "p2": "d"}, {"id": "l4", "type": "line", "p1": "d", "p2": "a"}],
         "constraints": []},
        {"id": "boss", "type": "extrude", "name": "Boss", "sketch": "skb", "profiles": "auto", "distance": "8", "operation": "join"},
        {"id": "fl1", "type": "fillet", "name": "BossFillet", "radius": "2", "edges": {"items": [
            {"m": [-45, -5, 9], "t": "line"}, {"m": [-35, -5, 9], "t": "line"},
            {"m": [-35, 5, 9], "t": "line"}, {"m": [-45, 5, 9], "t": "line"}]}},
        {"id": "skp", "type": "sketch", "name": "PocketSketch", "plane": {"ref": "XY", "offset": "5"}, "points": {"c": [35, 0]},
         "entities": [{"id": "c1", "type": "circle", "c": "c", "r": 4}], "constraints": []},
        {"id": "pk", "type": "extrude", "name": "Pocket", "sketch": "skp", "profiles": "auto", "distance": "3", "operation": "cut"},
    ],
    "bodies": {}, "rollback": None,
}
V_START = 15000 + 800 - 4 * (1 - 3.14159265 / 4) * 4 * 8 - 3.14159265 * 16 * 3   # plate + rounded boss - pocket

FAILS = []
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(errors="replace")   # selection summaries carry symbols a cp1252 console lacks


def check(name, cond, got=None):
    print(("ok    " if cond else "FAIL  ") + name + ("" if got is None else f"   [{got}]"))
    if not cond:
        FAILS.append(name)


MODEL = """(async () => {
  const r = await fetch('/api/rebuild', { method: 'POST', headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ project: app.project, have: [...app.viewer.meshCache.keys()] }) });
  const p = await r.json(), fid = (app.dialog && app.dialog.f.id) || app.project.features[app.project.features.length - 1].id;
  const st = p.features.find((s) => s.id === fid) || {};
  const bodies = {}; for (const b of p.bodies) bodies[b.id] = [+b.stats.volume.toFixed(1), b.stats.faces];
  return { id: fid, status: st.status, message: st.message || '', bodies }; })()"""

DLG = """(() => { const d = app.dialog; if (!d) return null; const s = d.el.querySelector('.dlg-status');
  return { type: d.type, f: JSON.parse(JSON.stringify(d.f)), banner: s.classList.contains('hidden') ? '' : s.textContent,
           err: s.classList.contains('err'), okDisabled: d.el.querySelector('[data-a=ok]').disabled, active: d.activeField,
           preview: app.viewer.featurePreview ? app.viewer.featurePreview.children.length : 0,
           hl: d.selectionHighlights().map((h) => h.info && h.info.tag),
           summary: [...d.el.querySelectorAll('.selbox')].map((x) => x.textContent) }; })()"""

# the face hit under a world point (what a click there would pick), for diagnostics
HIT = """((x, y, z) => { const p = %s(x, y, z); const h = app.viewer.pickAt({ clientX: p[0], clientY: p[1] });
  return h ? { kind: h.kind, tag: h.info && h.info.tag } : null; })""" % SCR


def rect_of(js_el):
    return f"""(() => {{ const e = {js_el}; if (!e) return null; e.scrollIntoView({{block: 'center'}}); const r = e.getBoundingClientRect();
      return [r.left + r.width / 2, r.top + r.height / 2]; }})()"""


def field(label):
    return f"[...app.dialog.el.querySelectorAll('.field')].find((r) => r.querySelector('label') && r.querySelector('label').textContent === {json.dumps(label)})"


async def click_js(b, js_el, what):
    p = await b.js(rect_of(js_el))
    check(f"found {what}", p is not None)
    if p:
        await b.click(*p)
    return p


async def click3d(b, x, y, z, wait=2.5):
    await b.click(*await b.js(f"{SCR}({x}, {y}, {z})"))
    await asyncio.sleep(wait)


async def seg(b, label, button):
    await click_js(b, f"[...({field(label)}).querySelectorAll('button')].find((x) => x.textContent === {json.dumps(button)})", f"'{button}' in {label}")
    await asyncio.sleep(2)


async def timeline(b, fid):
    i = await b.js(f"app.project.features.findIndex((x) => x.id === {json.dumps(fid)})")
    await click_js(b, f"document.querySelectorAll('#timeline .tl-item')[{i}]", f"timeline item {fid}")
    await asyncio.sleep(2.5)


async def ok(b):
    await click_js(b, "app.dialog.el.querySelector('[data-a=ok]')", "OK")
    await asyncio.sleep(2.5)


async def run(b, out):
    shot = lambda n: b.shot(os.path.join(out, n))  # noqa: E731
    m = await b.js(MODEL)
    check("start model: plate with rounded boss and pocket", abs(m["bodies"]["plate"][0] - V_START) < 0.5, m["bodies"])
    # ---------------------------------------------------------------- rectangular pattern of Features picked in the canvas
    await b.js("app.openFeatureDialog('pattern_rect', null, null, {noSwing: true})"); await asyncio.sleep(2.5)
    d = await b.js(DLG)
    check("Object type Features: the Features box is the active selection", d["active"] == "features" and d["f"]["patternType"] == "features", (d["active"], d["f"].get("patternType")))
    check("Object type offers Faces / Bodies / Features", await b.js(f"[...({field('Object type')}).querySelectorAll('button')].map((x) => x.textContent).join(',')") == "Faces,Bodies,Features")
    print("hit on boss side:", await b.js(f"{HIT}(-40, -5, 9)"))
    await click3d(b, -40, -5, 9)            # boss side face (-Y)
    d = await b.js(DLG)
    check("clicking a boss side face selects the Boss feature", d["f"]["features"] == ["boss"], d["f"]["features"])
    check("the selection box names the feature", any("Boss" in s for s in d["summary"]), d["summary"])
    check("every face of Boss is highlighted (and only those)", len(d["hl"]) >= 5 and all(t and t.startswith("boss/") for t in d["hl"]), d["hl"])
    print("hit on fillet:", await b.js(f"{HIT}(-35.59, -4.41, 9)"))
    await click3d(b, -35.59, -4.41, 9)      # fillet face on the boss's front right corner
    d = await b.js(DLG)
    check("clicking a fillet face adds the Fillet feature", d["f"]["features"] == ["boss", "fl1"], d["f"]["features"])
    await b.js(f"(() => {{ const i = ({field('Spacing')}).querySelector('input'); i.value = '30'; i.dispatchEvent(new Event('input')); }})()")
    await asyncio.sleep(3)
    d, m = await b.js(DLG), await b.js(MODEL)
    one = 800 - 4 * (1 - 3.14159265 / 4) * 4 * 8
    check("pattern of [Boss, Fillet]: three rounded bosses", m["status"] == "ok" and abs(m["bodies"]["plate"][0] - (V_START + 2 * one)) < 0.5, (m["status"], m["message"], m["bodies"]))
    check("preview drawn, no error", d["preview"] > 0 and not d["err"], (d["preview"], d["banner"]))
    await shot("3b_features_canvas.png")
    await click3d(b, -40, -5, 9)            # again: removes Boss
    d = await b.js(DLG)
    check("clicking the Boss face again removes it", d["f"]["features"] == ["fl1"], d["f"]["features"])
    await timeline(b, "boss")
    d = await b.js(DLG)
    check("a timeline click adds the feature", d["f"]["features"] == ["fl1", "boss"], d["f"]["features"])
    await timeline(b, "skb")
    d = await b.js(DLG)
    check("a sketch in the timeline is refused (selection unchanged)", d["f"]["features"] == ["fl1", "boss"], d["f"]["features"])
    await timeline(b, "fl1")
    await timeline(b, "fl1")
    d = await b.js(DLG)
    check("timeline click toggles (remove + add back)", sorted(d["f"]["features"]) == ["boss", "fl1"], d["f"]["features"])
    await ok(b)
    m = await b.js(MODEL)
    check("OK commits the feature pattern", (await b.js("!!app.dialog")) is False and m["status"] == "ok", m)
    # ---------------------------------------------------------------- Faces: the pocket wall + floor
    await b.js("app.openFeatureDialog('pattern_rect', null, null, {noSwing: true})"); await asyncio.sleep(2.5)
    await seg(b, "Object type", "Faces")
    d = await b.js(DLG)
    check("Faces type: the Faces box is active, banner 'Select faces'", d["active"] == "faces" and "Select faces" in d["banner"], (d["active"], d["banner"]))
    print("hit on pocket wall:", await b.js(f"{HIT}(35, 3.9, 4)"), "(floor picked from the top view)")
    await click3d(b, 35, 3.9, 4)          # far (+Y) wall of the pocket, seen through the opening
    await b.js("app.viewer.setView(new (app.viewer.target.constructor)(0, 0, 1), new (app.viewer.target.constructor)(0, 1, 0)); 1"); await asyncio.sleep(1)
    await click3d(b, 35, 0, 2)            # pocket floor, seen from the top
    await b.js("app.viewer.home(); 1"); await asyncio.sleep(1)
    d = await b.js(DLG)
    tags = [it.get("tag") for it in (d["f"].get("faces") or {}).get("items", [])]
    check("pocket wall and floor picked (named faces)", sorted(tags) == ["pk/end", "pk/side/c1"], tags)
    await b.js(f"(() => {{ const i = ({field('Spacing')}).querySelector('input'); i.value = '10'; i.dispatchEvent(new Event('input')); }})()")
    await b.js(f"(() => {{ const i = ({field('Quantity')}).querySelector('input'); i.value = '2'; i.dispatchEvent(new Event('input')); }})()")
    await asyncio.sleep(3)
    d, m = await b.js(DLG), await b.js(MODEL)
    check("Faces pattern cuts a second pocket", m["status"] == "ok" and abs(m["bodies"]["plate"][0] - (V_START + 2 * one - 3.14159265 * 16 * 3)) < 0.5, (m["status"], m["message"], m["bodies"]))
    await shot("3b_faces_pocket.png")
    await ok(b)
    check("OK commits the faces pattern", (await b.js("!!app.dialog")) is False)
    # ---------------------------------------------------------------- mirror: a pattern instance face picks the pattern
    await b.js("app.openFeatureDialog('mirror', null, null, {noSwing: true})"); await asyncio.sleep(2.5)
    print("hit on instance:", await b.js(f"{HIT}(-10, -5, 9)"))
    await click3d(b, -10, -5, 9)            # side of the second boss = instance 1 of the first pattern
    d = await b.js(DLG)
    pid = await b.js("app.project.features.find((x) => x.type === 'pattern_rect').id")
    check("a face of a pattern instance selects the pattern feature", d["f"]["features"] == [pid], (d["f"]["features"], pid))
    await click_js(b, "app.dialog.el.querySelector('[data-a=cancel]')", "Cancel")
    await asyncio.sleep(2)
    # ---------------------------------------------------------------- pre-selected face -> Faces mirror
    await click3d(b, -40, 0, 13, wait=0.7)  # boss top
    await b.js("app.openFeatureDialog('mirror', null, null, {noSwing: true})"); await asyncio.sleep(2.5)
    d = await b.js(DLG)
    items = (d["f"].get("faces") or {}).get("items", [])
    check("pre-selected face: Mirror opens as Faces with that face", d["f"].get("patternType") == "faces" and len(items) == 1 and items[0].get("tag") == "boss/end", d["f"])
    check("only the boss top: clean error (part of a feature)", d["err"] and "only part of a feature" in d["banner"], d["banner"])
    await shot("3b_mirror_preselected_face.png")
    await click_js(b, "app.dialog.el.querySelector('[data-a=cancel]')", "Cancel")
    await asyncio.sleep(1.5)


async def main(out):
    tmp = tempfile.mkdtemp()
    out = out or tmp
    os.makedirs(out, exist_ok=True)
    proj = os.path.join(tmp, "pattern_3b.cadproj.json")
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
            for _ in range(60):
                if await b.js("typeof window.app === 'object' && typeof app.open === 'function'"):
                    break
                await asyncio.sleep(0.5)
            await b.js(f"app.open({json.dumps(proj)})"); await asyncio.sleep(2.5)
            await b.js("app.scheduleSave = () => {}; 1")
            await b.js("app.viewer.home(); 1"); await asyncio.sleep(1.5)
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
