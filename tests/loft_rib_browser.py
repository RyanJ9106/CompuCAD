"""Headless-browser check of the Loft and Rib dialogs (Stage 1F).

    FORGE_URL=http://127.0.0.1:8911/ FORGE_CDP=9911 .venv/Scripts/python tests/loft_rib_browser.py [out_dir]

Needs a running CompuCAD server (FORGE_URL) and Edge. Opens scratch projects written to a temp dir (the user's
projects are not touched) and checks, with real CDP mouse input:
  - Loft: clicking profiles adds numbered section rows (+ numbered markers on the canvas), a section added out of
    order shows the yellow warning banner, ▲ reorders it and clears the warning, the preview shows the loft,
    clicking a profile again removes its section, OK commits a valid body.
  - Loft advanced (2C): a sketch point as the last section (row "Point · sp"), the end-condition drop-downs
    offered by section kind (Point tangent dome, Direction with takeoff angle), the takeoff weight arrow dragged on
    the canvas, a too-large weight -> red banner, Closed hides the end conditions and needs three sections, a rail
    picked in the Rails list (one-sided bulge, V 18807.6), Guide type Centerline -> its box activates and
    the "Select the centerline" error shows.
  - Rib: clicking a sketch curve picks it (orange marker), the preview shows the rib, Depth extent shows the
    depth field, a zero depth shows the red error banner with OK disabled, OK commits the joined body.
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

sys.path.insert(0, os.path.dirname(__file__))
from manip_browser import EDGE, SCR, Browser  # noqa: E402

URL = os.environ.get("FORGE_URL", "http://127.0.0.1:8765/")
CDP = int(os.environ.get("FORGE_CDP", "9333"))


def _sq(pid, h):
    pts = {f"{pid}a": [-h, -h], f"{pid}b": [h, -h], f"{pid}c": [h, h], f"{pid}d": [-h, h]}
    k = list(pts)
    return pts, [{"id": f"{pid}{i}", "type": "line", "p1": k[i], "p2": k[(i + 1) % 4]} for i in range(4)]


P1, E1 = _sq("a", 10)
P3, E3 = _sq("b", 6)
LOFT = {
    "format": "cadproj", "version": 1, "name": "1F loft test", "units": "mm", "material": "PLA", "parameters": {},
    "features": [
        {"id": "s1", "type": "sketch", "plane": "XY", "points": P1, "entities": E1, "constraints": []},
        {"id": "s2", "type": "sketch", "plane": {"ref": "XY", "offset": 25}, "points": {"c": [0, 0]},
         "entities": [{"id": "c1", "type": "circle", "c": "c", "r": 8}], "constraints": []},
        {"id": "s3", "type": "sketch", "plane": {"ref": "XY", "offset": 50}, "points": P3, "entities": E3, "constraints": []},
    ],
    "bodies": {}, "rollback": None,
}
LOFT2 = {
    "format": "cadproj", "version": 1, "name": "2C loft test", "units": "mm", "material": "PLA", "parameters": {},
    "features": [
        {"id": "s1", "type": "sketch", "plane": "XY", "points": P1, "entities": E1, "constraints": []},
        {"id": "sp", "type": "sketch", "plane": {"ref": "XY", "offset": 30}, "points": {"p": [0, 0]},
         "entities": [{"id": "h", "type": "point", "p": "p"}], "constraints": []},
        {"id": "q1", "type": "sketch", "plane": "XY", "points": {k: [v[0] + 80, v[1]] for k, v in P1.items()}, "entities": E1, "constraints": []},
        {"id": "q2", "type": "sketch", "plane": {"ref": "XY", "offset": 40}, "points": {k: [v[0] + 80, v[1]] for k, v in P1.items()},
         "entities": E1, "constraints": []},
        {"id": "r1", "type": "sketch", "plane": "XZ", "points": {"a": [90, 0], "m": [96, 20], "b": [90, 40]},
         "entities": [{"id": "s", "type": "spline", "pts": ["a", "m", "b"]}], "constraints": []},
    ],
    "bodies": {}, "rollback": None,
}
RIB = {
    "format": "cadproj", "version": 1, "name": "1F rib test", "units": "mm", "material": "PLA", "parameters": {},
    "features": [
        {"id": "b1", "type": "box", "size": [40, 20, 4], "position": [0, 0, 0]},
        {"id": "b2", "type": "box", "size": [4, 20, 40], "position": [-18, 0, 0], "operation": "join"},
        {"id": "rs", "type": "sketch", "plane": "XZ", "points": {"a": [-10, 14], "b": [0, 8], "c": [5, 30], "d": [15, 25]},
         "entities": [{"id": "l1", "type": "line", "p1": "a", "p2": "b"}, {"id": "l2", "type": "line", "p1": "c", "p2": "d"}],
         "constraints": []},
    ],
    "bodies": {}, "rollback": None,
}

FAILS = []


def check(name, cond, got=None):
    print(("ok    " if cond else "FAIL  ") + name + ("" if got is None else f"   [{got}]"))
    if not cond:
        FAILS.append(name)


DLG = """(() => { const d = app.dialog; if (!d) return null; const st = d.errEl;
  const pv = app.payload && app.payload.preview;
  return { f: JSON.parse(JSON.stringify(d.f)), status: st.className, msg: st.textContent,
    ok: !document.querySelector('#dialog [data-a=ok]').disabled,
    rows: [...document.querySelectorAll('#dialog .frow .frow-title')].map((e) => e.textContent),
    labels: app.viewer.markers ? app.viewer.markers.children.filter((c) => c.isSprite).length : 0,
    markers: app.viewer.markers ? app.viewer.markers.children.filter((c) => c.isMesh).length : 0,
    preview: !!(pv && pv.id === d.f.id && ((pv.bodies && pv.bodies.length) || pv.tool)) }; })()"""


async def settle(b, t=1.2):
    """Wait for the debounced preview rebuild to finish (status line no longer 'Rebuilding...')."""
    await asyncio.sleep(t)
    for _ in range(80):
        if not (await b.js("document.querySelector('#status').textContent")).startswith("Rebuilding"):
            break
        await asyncio.sleep(0.25)
    await asyncio.sleep(0.3)


async def open_project(b, path):
    for _ in range(60):
        if await b.js("typeof app !== 'undefined' && !!app.project"):
            break
        await asyncio.sleep(0.5)
    await b.js(f"app.open({json.dumps(path)})")
    await asyncio.sleep(2.5)


async def test_loft(b, path, out):
    await open_project(b, path)
    await b.js("app.runTool('loft')")
    await asyncio.sleep(0.5)
    # sections in the order bottom (s1), top (s3), middle (s2): out of order
    for w in [(7, 7, 0), (4, 4, 50), (5, 0, 25)]:
        await b.click(*await b.js(f"{SCR}{w}"))
        await settle(b, 1.0)
    await settle(b)
    d = await b.js(DLG)
    secs = d["f"]["sections"]
    check("loft: three clicks -> three sections", len(secs) == 3, [s.get("sketch") for s in secs])
    check("loft: sections keep click order", [s.get("sketch") for s in secs] == ["s1", "s3", "s2"])
    check("loft: list rows numbered with sketch names", len(d["rows"]) == 3, d["rows"])
    check("loft: numbered markers on the canvas", d["labels"] == 3, d["labels"])
    check("loft: out-of-order warning banner", "warn" in d["status"] and "out of order" in d["msg"], d["msg"])
    await b.shot(os.path.join(out, "loft_out_of_order.png"))
    # move section 3 (s2, middle) up one place
    await b.js("[...document.querySelectorAll('#dialog .frow')][2].querySelector('button[title=\"Move up\"]').click()")
    await settle(b)
    d = await b.js(DLG)
    check("loft: up-button reorders the sections", [s.get("sketch") for s in d["f"]["sections"]] == ["s1", "s2", "s3"],
          [s.get("sketch") for s in d["f"]["sections"]])
    check("loft: warning cleared after reorder", "warn" not in d["status"] and "err" not in d["status"], d["msg"])
    check("loft: preview shows the loft", d["preview"])
    await b.shot(os.path.join(out, "loft_preview.png"))
    # clicking the top profile again (add mode) removes its section
    await b.js("document.querySelector('#dialog .flist-add').click()")
    await asyncio.sleep(0.3)
    await b.click(*await b.js(f"{SCR}(4, 4, 50)"))
    await settle(b)
    d = await b.js(DLG)
    check("loft: picking a section's profile again removes it", [s.get("sketch") for s in d["f"]["sections"]] == ["s1", "s2"],
          [s.get("sketch") for s in d["f"]["sections"]])
    await b.js("document.querySelector('#dialog [data-a=ok]').click()")
    await settle(b, 3)
    res = await b.js("app.payload.bodies.map((x) => ({id: x.id, v: x.stats && x.stats.volume}))")
    st = await b.js("app.payload.features.filter((f) => f.type === 'loft' || f.id.startsWith('lof')).map((f) => f.status)")
    check("loft: OK commits one body", len(res) == 1 and res[0]["v"] > 1000, res)
    check("loft: committed status ok", st == ["ok"], st)
    await b.shot(os.path.join(out, "loft_done.png"))


# set a dialog field by its label: a <select> (value) or an expression input (typed + Enter)
SETF = """((label, v) => { const f = [...document.querySelectorAll('#dialog .field')].find((x) => x.querySelector('label') && x.querySelector('label').textContent === label);
  if (!f) return false; const s = f.querySelector('select');
  if (s) { s.value = v; s.dispatchEvent(new Event('change')); return true; }
  const i = f.querySelector('input'); i.value = v; i.dispatchEvent(new KeyboardEvent('keydown', {key: 'Enter'})); return true; })"""
LABELS = "[...document.querySelectorAll('#dialog .field > label')].map((l) => l.textContent)"
OPTS = "((label) => { const f = [...document.querySelectorAll('#dialog .field')].find((x) => x.querySelector('label') && x.querySelector('label').textContent === label); return f ? [...f.querySelectorAll('option')].map((o) => o.value) : null; })"
HANDLES = "app.viewer.getHandles().map((h) => h.key + ':' + h.kind)"
# grab point (40 px up the arrow from its tip) of the linear handle `key`, and a point t mm further along it
GRAB = """((key, t) => { const V = app.viewer, w = V.manip.handles.find((h) => h.key === key); const p = w.anchor().addScaledVector(w.dir, t + 40 * V._wpp(w.origin));
  const s = V.toScreen(p), r = V.canvas.getBoundingClientRect(); return [s.x + r.left, s.y + r.top]; })"""


async def test_loft_advanced(b, path, out):
    await open_project(b, path)
    await b.js("app.runTool('loft')")
    await asyncio.sleep(0.5)
    await b.click(*await b.js(f"{SCR}(7, 7, 0)"))
    await settle(b, 1.0)
    await b.click(*await b.js(f"{SCR}(0, 0, 30)"))   # the sketch point (snapped)
    await settle(b)
    d = await b.js(DLG)
    secs = d["f"]["sections"]
    check("loft2: square then sketch point -> point section", len(secs) == 2 and secs[1].get("point") == {"sketch": "sp", "id": "p"}, secs)
    check("loft2: point row label", len(d["rows"]) == 2 and d["rows"][1].startswith("Point"), d["rows"])
    check("loft2: point loft previews without error", d["preview"] and "err" not in d["status"] and "warn" not in d["status"], d["msg"])
    labels = await b.js(LABELS)
    check("loft2: start / end condition fields shown", "Start condition" in labels and "End condition" in labels, labels)
    check("loft2: start (profile) offers Free / Direction", await b.js(f"{OPTS}('Start condition')") == ["free", "direction"])
    check("loft2: end (point) offers Point sharp / Point tangent", await b.js(f"{OPTS}('End condition')") == ["sharp", "pointTangent"])
    await b.js(f"{SETF}('End condition', 'pointTangent')")
    await settle(b)
    d = await b.js(DLG)
    hs = await b.js(HANDLES)
    check("loft2: point tangent -> dome preview, ok", d["f"].get("endCondition") == "pointTangent" and d["preview"] and "err" not in d["status"], d["msg"])
    check("loft2: point tangent shows the end weight arrow", "endWeight:linear" in hs, hs)
    await b.shot(os.path.join(out, "loft2_point_dome.png"))
    await b.js(f"{SETF}('Start condition', 'direction')")
    await settle(b)
    hs = await b.js(HANDLES)
    labels = await b.js(LABELS)
    check("loft2: Direction shows the takeoff angle + weight fields", "Start takeoff angle (°)" in labels and "Start takeoff weight" in labels, labels)
    check("loft2: Direction shows weight arrow + angle ring", "startWeight:linear" in hs and "startAngle:angle" in hs, hs)
    v0 = await b.js("app.viewer.getHandles().find((h) => h.key === 'startWeight').value")
    await b.drag(*await b.js(f"{GRAB}('startWeight', 0)"), *await b.js(f"{GRAB}('startWeight', 5)"))
    await settle(b)
    d = await b.js(DLG)
    w = d["f"].get("startWeight")
    check("loft2: dragging the weight arrow raises the takeoff weight", w is not None and float(w) > 1.2, (v0, w))
    check("loft2: dragged weight previews ok", d["preview"] and "err" not in d["status"], d["msg"])
    await b.js(f"{SETF}('Start takeoff angle (°)', '15')")
    await settle(b)
    a = await b.js("app.viewer.getHandles().find((h) => h.key === 'startAngle').value")
    check("loft2: typed takeoff angle moves the angle lever (handle value -15)", a == -15, a)
    # drag the lever a quarter of the way back up towards the loft: the angle drops to about 0 or below
    lever = """((deg) => { const V = app.viewer, w = V.manip.handles.find((h) => h.key === 'startAngle'), r = V.canvas.getBoundingClientRect(), R = w.R * V._wpp(w.origin);
       const p = w.origin.clone().addScaledVector(w.u, R * Math.cos(deg * Math.PI / 180)).addScaledVector(w.w, R * Math.sin(deg * Math.PI / 180));
       const s = V.toScreen(p); return [s.x + r.left, s.y + r.top]; })"""
    await b.drag_path([await b.js(f"{lever}({-15 + 45 * k / 12})") for k in range(13)])
    await settle(b)
    d = await b.js(DLG)
    ang = d["f"].get("startAngle")
    check("loft2: dragging the angle lever sets the takeoff angle (-30)", ang is not None and abs(float(ang) + 30) <= 1, ang)
    check("loft2: inward takeoff previews ok", d["preview"] and "err" not in d["status"], d["msg"])
    await b.js(f"{SETF}('Start takeoff angle (°)', '15')")
    await settle(b)
    await b.shot(os.path.join(out, "loft2_direction_handles.png"))
    await b.js(f"{SETF}('Start takeoff weight', '9')")
    await settle(b)
    d = await b.js(DLG)
    check("loft2: weight 9 -> red banner, OK disabled", "err" in d["status"] and not d["ok"] and "weight" in d["msg"], d["msg"])
    await b.shot(os.path.join(out, "loft2_weight_error.png"))
    await b.js(f"{SETF}('Start takeoff weight', '1')")
    await settle(b)
    await b.js("[...document.querySelectorAll('#dialog .field')].find((x) => x.querySelector('label').textContent === 'Closed').querySelector('input').click()")
    await settle(b)
    d = await b.js(DLG)
    labels = await b.js(LABELS)
    check("loft2: Closed hides the end conditions", "Start condition" not in labels and "End condition" not in labels, labels)
    check("loft2: Closed with a point / two sections -> error", "err" in d["status"] and not d["ok"], d["msg"])
    await b.js("[...document.querySelectorAll('#dialog .field')].find((x) => x.querySelector('label').textContent === 'Closed').querySelector('input').click()")
    await settle(b)
    d = await b.js(DLG)
    check("loft2: unticking Closed restores the loft", "err" not in d["status"] and d["ok"], d["msg"])
    await b.js("document.querySelector('#dialog [data-a=ok]').click()")
    await settle(b, 3)
    res = await b.js("app.payload.bodies.map((x) => ({id: x.id, v: x.stats && x.stats.volume}))")
    st = await b.js("app.payload.features.filter((f) => f.id.startsWith('lof')).map((f) => f.status)")
    check("loft2: OK commits the point loft", len(res) == 1 and res[0]["v"] > 2666 and st == ["ok"], (res, st))

    # rails: square -> square with one rail; then the centerline guide type
    await b.js("app.runTool('loft')")
    await asyncio.sleep(0.5)
    await b.click(*await b.js(f"{SCR}(87, 7, 0)"))
    await settle(b, 1.0)
    await b.click(*await b.js(f"{SCR}(85, 5, 40)"))
    await settle(b)
    d = await b.js(DLG)
    check("loft2: two square sections", [s.get("sketch") for s in d["f"]["sections"]] == ["q1", "q2"], d["f"]["sections"])
    check("loft2: guide type defaults to Rails", await b.js("[...document.querySelectorAll('#dialog .seg button.on')].map((x) => x.textContent).includes('Rails')"))
    await b.js("document.querySelector('#dialog [data-key=\"rails/add\"]').click()")
    await asyncio.sleep(0.4)
    await b.click(*await b.js(f"{SCR}(95.6, 0, 20)"))   # on the rail spline
    await settle(b)
    d = await b.js(DLG)
    rails = d["f"].get("rails") or []
    check("loft2: clicking the rail curve adds a rail row", len(rails) == 1 and (rails[0].get("path") or {}).get("sketch") == "r1", rails)
    check("loft2: rail loft previews ok", d["preview"] and "err" not in d["status"], d["msg"])
    await b.shot(os.path.join(out, "loft2_rail_preview.png"))
    await b.js("[...document.querySelectorAll('#dialog .seg button')].find((x) => x.textContent === 'Centerline').click()")
    await settle(b)
    d = await b.js(DLG)
    act = await b.js("app.dialog.activeField")
    check("loft2: Centerline guide activates its box", act == "centerline", act)
    check("loft2: no centerline -> 'Select the centerline' error", "err" in d["status"] and "centerline" in d["msg"].lower(), d["msg"])
    await b.js("[...document.querySelectorAll('#dialog .seg button')].find((x) => x.textContent === 'Rails').click()")
    await settle(b)
    d = await b.js(DLG)
    check("loft2: back to Rails keeps the rail, ok", "err" not in d["status"] and len(d["f"].get("rails") or []) == 1, d["msg"])
    await b.js("document.querySelector('#dialog [data-a=ok]').click()")
    await settle(b, 3)
    res = await b.js("app.payload.bodies.map((x) => ({id: x.id, v: x.stats && x.stats.volume}))")
    rb = [r for r in res if r["id"] == "lof2"]
    # (plain square loft 16000; one rail pulls one side out: 18807.6 as in tests/regress/loft_rails)
    check("loft2: rail loft committed with the one-sided bulge (V 18807.6)", rb and abs(rb[0]["v"] - 18807.6) < 20, res)
    await b.shot(os.path.join(out, "loft2_rail_done.png"))


async def test_rib(b, path, out):
    await open_project(b, path)
    await b.js("app.runTool('rib')")
    await settle(b)
    d = await b.js(DLG)
    check("rib: defaults to the last sketch, all curves", d["f"].get("sketch") == "rs" and d["f"].get("entities") == [], d["f"])
    check("rib: all curves -> error (l2 runs out of the part)", "err" in d["status"] and not d["ok"], d["msg"])
    await b.shot(os.path.join(out, "rib_all_curves_error.png"))
    # click the short line l1 (mid (-5, 0, 11))
    await b.click(*await b.js(f"{SCR}(-5, 0, 11)"))
    await settle(b)
    d = await b.js(DLG)
    check("rib: clicking the curve picks it", d["f"].get("entities") == ["l1"], d["f"].get("entities"))
    check("rib: orange marker at the picked curve", d["markers"] >= 1, d["markers"])
    check("rib: no error, OK enabled", "err" not in d["status"] and d["ok"], d["msg"])
    check("rib: preview shows the rib", d["preview"])
    await b.shot(os.path.join(out, "rib_preview.png"))
    # Depth extent -> depth field appears; depth 0 -> red banner, OK disabled
    await b.js("[...document.querySelectorAll('#dialog button, #dialog .seg span, #dialog .seg div')].find((e) => e.textContent.trim() === 'Depth').click()")
    await settle(b, 1)
    has_depth = await b.js("[...document.querySelectorAll('#dialog .field label')].some((l) => l.textContent === 'Depth')")
    check("rib: Depth extent shows the depth field", has_depth)
    await b.js("(() => { const f = [...document.querySelectorAll('#dialog .field')].find((x) => x.querySelector('label').textContent === 'Depth'); "
               "const i = f.querySelector('input'); i.value = '0'; i.dispatchEvent(new KeyboardEvent('keydown', {key: 'Enter'})); })()")
    await settle(b)
    d = await b.js(DLG)
    check("rib: depth 0 -> red error banner, OK disabled", "err" in d["status"] and not d["ok"] and "Depth" in d["msg"], d["msg"])
    await b.shot(os.path.join(out, "rib_depth_error.png"))
    await b.js("(() => { const f = [...document.querySelectorAll('#dialog .field')].find((x) => x.querySelector('label').textContent === 'Depth'); "
               "const i = f.querySelector('input'); i.value = '4'; i.dispatchEvent(new KeyboardEvent('keydown', {key: 'Enter'})); })()")
    await settle(b)
    d = await b.js(DLG)
    check("rib: depth 4 ok", "err" not in d["status"] and d["ok"] and d["f"].get("depth") == "4", (d["msg"], d["f"].get("depth")))
    await b.js("document.querySelector('#dialog [data-a=ok]').click()")
    await settle(b, 3)
    res = await b.js("app.payload.bodies.map((x) => ({id: x.id, v: x.stats && +x.stats.volume.toFixed(2)}))")
    check("rib: OK joins the rib onto the bracket (one body, more volume)", len(res) == 1 and res[0]["v"] > 6080, res)
    await b.shot(os.path.join(out, "rib_done.png"))


async def main(out):
    tmp = tempfile.mkdtemp()
    out = out or tmp
    os.makedirs(out, exist_ok=True)
    paths = {}
    for k, proj in (("loft", LOFT), ("loft2", LOFT2), ("rib", RIB)):
        paths[k] = os.path.join(tmp, f"1f_{k}.cadproj.json")
        with open(paths[k], "w", encoding="utf-8") as fh:
            json.dump(proj, fh)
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
            for _ in range(120):   # the app module can take a while to load under load / swiftshader
                if await b.js("typeof window.app === 'object' && !!window.app && typeof window.app.open === 'function'"):
                    break
                await asyncio.sleep(0.5)
            await test_loft(b, paths["loft"], out)
            await test_loft_advanced(b, paths["loft2"], out)
            await test_rib(b, paths["rib"], out)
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
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.exit(asyncio.run(main(sys.argv[1] if len(sys.argv) > 1 else None)))
