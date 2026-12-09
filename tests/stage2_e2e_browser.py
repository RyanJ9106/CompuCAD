"""End-to-end Stage 2 walkthrough: builds a small sensor bracket in the browser with the new Stage 2 tools.

    FORGE_URL=http://127.0.0.1:8961/ FORGE_CDP=9990 .venv/Scripts/python tests/stage2_e2e_browser.py [out_dir]

Needs a running CompuCAD server (FORGE_URL) and Edge (helpers from tests/manip_browser.py). Opens a scratch project
(a plate, a boss sketch on a raised plane and an arc path sketch, written to a temp dir) and, with real mouse picks
and the dialogs' OK button:
  1. Offset plane on the plate's top face (2H): drawn on the face, centred and sized to it; dragging its arrow
     moves the Offset box live (2I value boxes).
  2. Extrude To Object (2A): the boss circle, 22 mm above the plate, extruded down to the clicked top face (join).
  3. Variable fillet (2D): a vertical plate edge, 2 -> 5 mm.
  4. Tapped hole M5 with a cosmetic thread (2E) on the boss top.
  5. A small through hole, then Pattern on Path (2G) of that hole along the clicked arc (5 instances).
  6. Split Face (2F) of the plate's front face by the YZ plane, then Draft (2F) of its right half by 5 deg.
Every committed feature must be 'ok', the body one valid solid, and the page must log no JS exception or
console.error. Screenshots go to out_dir.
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

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from manip_browser import EDGE, URL, CDP, SCR, Browser, check, FAILS  # noqa: E402

PROJECT = {
    "format": "cadproj", "version": 1, "name": "Stage 2 e2e bracket", "units": "mm", "material": "PETG",
    "parameters": {"w": {"expr": "80"}, "d": {"expr": "50"}, "t": {"expr": "8"}},
    "features": [
        {"id": "plate", "type": "box", "size": ["w", "d", "t"], "operation": "new"},
        {"id": "skb", "type": "sketch", "plane": {"ref": "XY", "offset": "30"}, "points": {"c": [20, 0]},
         "entities": [{"id": "c1", "type": "circle", "c": "c", "r": 8}],
         "constraints": [{"type": "hdistance", "a": "O", "b": "c", "value": "20"}, {"type": "vdistance", "a": "O", "b": "c", "value": "0"},
                         {"type": "radius", "e": "c1", "value": "8"}]},
        {"id": "skp", "type": "sketch", "plane": {"ref": "XY", "offset": "8"},
         "points": {"ac": [-15, 0], "a1": [0, 0], "a2": [-30, 0]},
         "entities": [{"id": "arc", "type": "arc", "c": "ac", "p1": "a1", "p2": "a2"}],
         "constraints": [{"type": "fix", "p": "ac"}, {"type": "fix", "p": "a1"}, {"type": "fix", "p": "a2"}]},
    ],
    "bodies": {"plate": {"name": "Bracket", "color": "#7fa7c9", "visible": True}}, "rollback": None,
}

OK = "document.querySelector('#dialog [data-a=ok]')"
LAST = """(() => { const f = app.project.features[app.project.features.length - 1]; const s = app.payload.features.find((x) => x.id === f.id) || {};
  const b = app.payload.bodies.map((x) => ({id: x.id, vol: x.stats && x.stats.volume, valid: x.stats && x.stats.valid, solids: x.stats && x.stats.solids}));
  return {id: f.id, type: f.type, status: s.status, msg: s.message || '', st: s, bodies: b, dialog: app.dialog && app.dialog.type}; })()"""
BANNER = "(() => { const s = document.querySelector('#dialog .dlg-status'); const ok = document.querySelector('#dialog [data-a=ok]'); return s ? [s.classList.contains('hidden') ? '' : s.textContent, ok && ok.disabled] : null; })()"


async def wait_app(b):
    for _ in range(120):
        if await b.js("typeof window.app === 'object' && !!window.app && typeof window.app.open === 'function'"):
            return True
        await asyncio.sleep(0.5)
    return False


async def click_world(b, x, y, z):
    await b.click(*await b.js(f"{SCR}({x}, {y}, {z})"))
    await asyncio.sleep(0.4)


async def click_el(b, expr):
    xy = await b.js(f"(() => {{ const e = {expr}; if (!e) return null; e.scrollIntoView({{block: 'nearest'}}); const r = e.getBoundingClientRect(); return [r.left + r.width / 2, r.top + r.height / 2]; }})()")
    if xy is None:
        return False
    await b.click(*xy)
    await asyncio.sleep(0.6)
    return True


async def selbox(b, key):
    return await click_el(b, f"document.querySelector('#dialog .selbox[data-key={key}]')")


async def view(b, d):
    await b.js(f"(() => {{ const V = app.viewer, T = V.target.constructor; V.setView(new T({d[0]}, {d[1]}, {d[2]}), new T(0, 0, 1)); V.fit(); }})()")
    await asyncio.sleep(0.8)


async def commit(b, name, out):
    await asyncio.sleep(2.5)
    ban = await b.js(BANNER)
    check(f"{name}: dialog has no error before OK", ban is not None and not ban[1], ban)
    await b.shot(os.path.join(out, f"{name}_dialog.png"))
    await click_el(b, OK)
    await asyncio.sleep(3.5)
    s = await b.js(LAST)
    check(f"{name}: committed with status ok", s["dialog"] is None and s["status"] == "ok", (s["dialog"], s["status"], s["msg"]))
    return s


async def run(b, out):
    await view(b, (1, -1.3, 1))
    plate_v = 80 * 50 * 8
    # 1 ---------------------------------------------------------------- offset plane on the top face (2H, 2I)
    await b.js("app.runTool('plane')"); await asyncio.sleep(2)
    await click_world(b, -30, -18, 8); await asyncio.sleep(2.5)
    f = await b.js("app.dialog && app.dialog.f")
    check("offset plane: top face picked", f and isinstance(f.get("base"), dict), f and f.get("base"))
    await b.js("(() => { const r = document.querySelector('#dialog .field[data-field=offset]'); const i = r.querySelector('input'); i.focus(); i.select(); })()")
    await b.call("Input.insertText", text="22"); await b.key("Enter"); await asyncio.sleep(2.5)
    # drag the offset arrow: the Offset box follows the drag (onDrag + syncValueBoxes)
    h = await b.js("""(() => { const V = app.viewer, w = V.manip && V.manip.handles[0]; if (!w) return null; const a = w.anchor ? w.anchor() : w.origin;
       const r = V.canvas.getBoundingClientRect(); const p = a.clone().addScaledVector(w.dir, 40 * V._wpp(a)), q = a.clone().addScaledVector(w.dir, 120 * V._wpp(a));
       const s1 = V.toScreen(p), s2 = V.toScreen(q); return [s1.x + r.left, s1.y + r.top, s2.x + r.left, s2.y + r.top, w.value]; })()""")
    check("offset plane: arrow handle shown", h is not None, h)
    if h:
        await b.mouse("mouseMoved", h[0], h[1]); await asyncio.sleep(0.2)
        await b.mouse("mousePressed", h[0], h[1], "left", 1)
        box_mid = None
        for k in range(1, 13):
            x, y = h[0] + (h[2] - h[0]) * k / 24, h[1] + (h[3] - h[1]) * k / 24
            await b.mouse("mouseMoved", x, y, "left", 1); await asyncio.sleep(0.05)
            if k == 8:
                box_mid = await b.js("(() => { const r = document.querySelector('#dialog .field[data-field=offset]'); return r.querySelector('input').value; })()")
        await b.mouse("mouseReleased", x, y, "left", 0); await asyncio.sleep(2.5)
        check("offset plane: the Offset box follows the drag", box_mid not in (None, "22"), box_mid)
        await b.js("(() => { const r = document.querySelector('#dialog .field[data-field=offset]'); const i = r.querySelector('input'); i.focus(); i.select(); })()")
        await b.call("Input.insertText", text="22"); await b.key("Enter"); await asyncio.sleep(2.5)
    s = await commit(b, "1_offset_plane", out)
    pid = s["id"]
    pl = await b.js(f"app.payload.planes[{json.dumps(pid)}]")
    check("offset plane drawn on the top face: centre (0,0,30), sized to the 80 x 50 face (plus margin)",
          pl and all(abs(a - c) < 0.5 for a, c in zip(pl.get("center") or pl.get("origin"), [0, 0, 30]))
          and pl.get("size") and 80 <= max(pl["size"]) < 100 and 50 <= min(pl["size"]) < 70, pl)
    # hide the plane (browser eye icon) so it does not cover the top face for the next picks
    await b.js(f"(() => {{ app.project.features.find((x) => x.id === {json.dumps(pid)}).visible = false; app.rebuild(); }})()"); await asyncio.sleep(2.5)
    # 2 ---------------------------------------------------------------- extrude To Object (2A)
    await b.js("app.openFeatureDialog('extrude', null, {sketch: 'skb', profiles: 'auto', distance: '5', operation: 'join'}, {noSwing: true})")
    await asyncio.sleep(2.5)
    await b.js("""(() => { const el = [...document.querySelectorAll('#dialog select')].find((x) => [...x.options].some((o) => o.value === 'to'));
        el.value = 'to'; el.dispatchEvent(new Event('change')); })()"""); await asyncio.sleep(2)
    check("extrude: To object shows the Object box", await selbox(b, "toObject"))
    await click_world(b, -30, -18, 8); await asyncio.sleep(2.5)
    o = await b.js("app.dialog.f.toObject")
    check("extrude: the plate's top face is the To object", o and o.get("kind") == "face" and o.get("body") == "plate", o)
    s = await commit(b, "2_extrude_to_object", out)
    boss = math.pi * 64 * 22
    v = {x["id"]: x["vol"] for x in s["bodies"]}
    check("extrude: boss from z=30 down to the plate joined (one body)", len(v) == 1 and abs(v.get("plate", 0) - (plate_v + boss)) < 1, (v, plate_v + boss))
    # 3 ---------------------------------------------------------------- variable fillet (2D)
    await b.js("app.openFeatureDialog('fillet', null, {radiusType: 'variable', radius: '2', radiusEnd: '5'}, {noSwing: true})")
    await asyncio.sleep(2)
    await view(b, (1, 1.3, 1))
    await click_world(b, 40, 25, 4); await asyncio.sleep(2.5)
    items = await b.js("(app.dialog.f.edges && app.dialog.f.edges.items || []).length")
    check("variable fillet: the back-right vertical edge is picked", items == 1, items)
    hk = await b.js("app.viewer.getHandles().map((h) => h.key)")
    check("variable fillet: start / end radius arrows", isinstance(hk, list) and "radius" in hk and "radiusEnd" in hk, hk)
    s = await commit(b, "3_variable_fillet", out)
    await view(b, (1, -1.3, 1))
    # 4 ---------------------------------------------------------------- tapped hole, cosmetic thread (2E)
    await b.js("app.openFeatureDialog('hole', null, {placement: 'face', tapType: 'tapped', threadSize: 'M5', threadModeled: false, extent: 'distance', depth: '12'}, {noSwing: true})")
    await asyncio.sleep(2)
    await click_world(b, 20, 0, 30); await asyncio.sleep(3)
    p3 = await b.js("app.dialog.f.points3d")
    check("tapped hole: centre on the boss top", p3 and len(p3) == 1, p3)
    s = await commit(b, "4_tapped_hole_cosmetic", out)
    check("tapped hole: M5 thread listed as cosmetic and drawn", s["st"].get("thread") == "M5" and len(s["st"].get("cosmetic") or []) == 1
          and await b.js("app.viewer.getCosmeticThreads().length") == 1, (s["st"].get("thread"), s["st"].get("cosmetic")))
    # 5 ---------------------------------------------------------------- hole + pattern on path (2G)
    await b.js("app.openFeatureDialog('hole', null, {placement: 'face', tapType: 'simple', diameter: '3', extent: 'all'}, {noSwing: true})")
    await asyncio.sleep(2)
    await click_world(b, 0, -0.01, 8); await asyncio.sleep(3)
    s = await commit(b, "5a_small_hole", out)
    hid = s["id"]
    vol_before = s["bodies"][0]["vol"]
    await b.js(f"app.openFeatureDialog('pattern_path', null, {{patternType: 'features', features: [{json.dumps(hid)}], count: '5', distribution: 'extent'}}, {{noSwing: true}})")
    await asyncio.sleep(2.5)
    check("pattern on path: Path box", await selbox(b, "path"))
    await click_world(b, -15, 15, 8); await asyncio.sleep(3)
    pth = await b.js("app.dialog.f.path")
    check("pattern on path: the arc is the path", pth and pth.get("sketch") == "skp", pth)
    s = await commit(b, "5b_pattern_on_path", out)
    check("pattern on path: 5 instances, 4 new holes cut", len(s["st"].get("instances") or []) == 5
          and abs((vol_before - s["bodies"][0]["vol"]) - 4 * math.pi * 1.5 ** 2 * 8) < 1, (s["st"].get("instances"), vol_before, s["bodies"]))
    # 6 ---------------------------------------------------------------- split face + draft half (2F)
    await b.js("app.openFeatureDialog('split_face', null, {tool: {kind: 'plane', name: 'YZ'}}, {noSwing: true})")
    await asyncio.sleep(2)
    await selbox(b, "faces")
    await click_world(b, -20, -25, 4); await asyncio.sleep(3)
    s = await commit(b, "6a_split_face", out)
    v_split = s["bodies"][0]["vol"]
    await b.js("app.openFeatureDialog('draft', null, {plane: 'XY', angle: '5'}, {noSwing: true})")
    await asyncio.sleep(2)
    await selbox(b, "faces")
    await click_world(b, 20, -25, 4); await asyncio.sleep(3)
    hk = await b.js("app.viewer.getHandles().map((h) => h.key)")
    check("draft: angle ring shown", isinstance(hk, list) and "angle" in hk, hk)
    s = await commit(b, "6b_draft_half", out)
    b0 = s["bodies"][0]
    check("final body: one valid solid, draft removed a little material", len(s["bodies"]) == 1 and b0["valid"] and b0["solids"] == 1
          and 0 < v_split - b0["vol"] < 200, (s["bodies"], v_split))
    # final views
    await b.js("app.closeDialog && app.dialog && app.closeDialog(false)")
    await view(b, (1, -1.3, 1)); await b.shot(os.path.join(out, "7_final_iso.png"))
    await view(b, (-1, -1, 1.4)); await b.shot(os.path.join(out, "7_final_iso2.png"))
    statuses = await b.js("app.payload.features.map((s) => [s.id, s.status, s.message || ''])")
    check("every feature ok", all(x[1] == "ok" for x in statuses), statuses)


async def main(out):
    tmp = tempfile.mkdtemp()
    out = out or tmp
    os.makedirs(out, exist_ok=True)
    proj = os.path.join(tmp, "stage2_e2e.cadproj.json")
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
