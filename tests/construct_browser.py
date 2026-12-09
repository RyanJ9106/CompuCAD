"""Browser test for the Construct commands: planes, axes and points (roadmap Stage 2 / 2H).

    FORGE_URL=http://127.0.0.1:9115/ FORGE_CDP=10115 .venv/Scripts/python tests/construct_browser.py [out_dir]

Needs a running CompuCAD server (FORGE_URL) and Edge (helpers from tests/manip_browser.py). Opens a scratch
project written to a temp dir and checks, with real CDP mouse input:
  Offset plane: the toolbar command opens with nothing picked (banner "Select a plane or planar face", OK
  disabled); clicking the box top face picks it, the preview plane is drawn on that face (centred on it, sized to
  it, 10 above) with a distance arrow; dragging the arrow changes the offset; OK commits a plane drawn there.
  Point through three planes: three clicks (the new plane, a box side face, the origin YZ plane) fill Plane 1-3
  in order (the selection moves on by itself) and the point resolves; OK draws the point.
  Plane at angle: a box edge + angle ring; dragging the ring changes the angle.
  Plane along path: a sketch line path, the arrow drags the proportional distance; switching to Physical keeps
  the position.
  Axis through cylinder: one click on the cylinder; the axis is drawn over the cylinder's length.
  Plane through three points: picks the construction point (snap), a vertex and a circle centre.
Screenshots go to out_dir. Exit code 0 when every check passes.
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
from manip_browser import EDGE, URL, CDP, SCR, ARROW, Browser, check, FAILS  # noqa: E402

PROJECT = {
    "format": "cadproj", "version": 1, "name": "2H construct test", "units": "mm", "material": "PLA", "parameters": {},
    "features": [
        {"id": "bx", "type": "box", "size": [40, 30, 10], "operation": "new"},
        {"id": "cy", "type": "cylinder", "radius": 5, "height": 20, "position": [40, 0, 0], "operation": "new"},
        {"id": "pth", "type": "sketch", "plane": "XY", "points": {"a": [-20, -40], "b": [40, -40]},
         "entities": [{"id": "l1", "type": "line", "p1": "a", "p2": "b"}], "constraints": []},
    ],
    "bodies": {}, "rollback": None,
}

DLG = """(() => { const d = app.dialog; if (!d) return null; const st = document.querySelector('#dialog .dlg-status');
  const ok = document.querySelector('#dialog [data-a=ok]'); const pv = app.payload && app.payload.preview;
  const g = app.viewer.constructionPreview; const m = g && g.children[0];
  return {type: d.type, f: JSON.parse(JSON.stringify(d.f)), banner: st.classList.contains('hidden') ? '' : st.textContent,
          okDisabled: ok.disabled, handles: app.viewer.getHandles(), active: d.activeField, pvStatus: pv && pv.status,
          frame: pv && pv.handles || null,
          drawn: m ? {pos: m.position.toArray(), w: m.geometry.parameters && m.geometry.parameters.width, h: m.geometry.parameters && m.geometry.parameters.height} : null}; })()"""
RING = """((k, a) => { const V = app.viewer, w = V.manip.handles[k], r = V.canvas.getBoundingClientRect();
   const R = w.h.worldRadius || w.R * V._wpp(w.origin);
   const p = w.origin.clone().addScaledVector(w.u, R * Math.cos(a * Math.PI / 180)).addScaledVector(w.w, R * Math.sin(a * Math.PI / 180));
   const s = V.toScreen(p); return [s.x + r.left, s.y + r.top]; })"""
SEL = "document.querySelector('#dialog .selbox[data-key={}]').click()"
OK = "document.querySelector('#dialog [data-a=ok]').click()"
LAST = """(() => { const f = app.project.features[app.project.features.length - 1]; const s = app.payload.features.find((x) => x.id === f.id);
  return {id: f.id, type: f.type, name: f.name, status: s && s.status, msg: s && s.message, plane: app.payload.planes[f.id] || null,
          axis: app.payload.axes[f.id] || null, point: (app.payload.points || {})[f.id] || null, dialog: app.dialog && app.dialog.type}; })()"""


def near(a, b, tol=1e-3):
    return a is not None and b is not None and len(a) == len(b) and all(abs(x - y) <= tol for x, y in zip(a, b))


async def settle(b, t=2.2):
    await asyncio.sleep(t)


async def test_offset_plane(b, out):
    await b.js("app.runTool('plane')")
    await settle(b)
    s = await b.js(DLG)
    check("Offset Plane opens with nothing picked", s["type"] == "plane" and s["f"].get("mode") == "offset" and s["f"].get("base") is None, s["f"])
    check("-> banner 'Select a plane or planar face', OK disabled", "select a plane or planar face" in s["banner"].lower() and s["okDisabled"], s["banner"])
    check("toolbar lights the Offset Plane button", await b.js("!!document.querySelector('.tbtn.active[data-tool=plane]')"))
    await b.click(*await b.js(f"{SCR}(8, -6, 10)"))
    await settle(b)
    s = await b.js(DLG)
    base = s["f"].get("base") or {}
    check("clicking the box top face stores a face plane spec", base.get("ref") == "face" and near(base.get("normal"), [0, 0, 1]), base)
    check("no banner, OK enabled, preview ok", not s["banner"] and not s["okDisabled"] and s["pvStatus"] == "ok", (s["banner"], s["pvStatus"]))
    d = s["drawn"]
    check("preview plane drawn on the face: centred over it, 10 above", d and near(d["pos"], [0, 0, 20], 1e-3), d)
    check("preview plane sized to the face (40 x 30 + margin)", d and 40 < d["w"] < 50 and 30 < d["h"] < 40, d)
    check("one distance arrow at 10", len(s["handles"]) == 1 and s["handles"][0]["key"] == "offset" and s["handles"][0]["value"] == 10, s["handles"])
    await b.shot(os.path.join(out, "offset_plane_preview.png"))
    a = await b.js(ARROW)
    await b.drag(a["x"], a["y"], a["x"] + a["ux"] * 60, a["y"] + a["uy"] * 60)
    await settle(b)
    s = await b.js(DLG)
    off = float(s["f"].get("offset", "0"))
    check("dragging the arrow up increases the offset", off > 12, s["f"].get("offset"))
    check("the preview follows the drag", s["drawn"] and abs(s["drawn"]["pos"][2] - (10 + off)) < 1e-3, s["drawn"])
    await b.js("(() => { const e = [...document.querySelectorAll('#dialog .field')].find((r) => r.querySelector('label').textContent === 'Distance').querySelector('input'); e.value = '10'; e.dispatchEvent(new KeyboardEvent('keydown', {key: 'Enter'})); })()")
    await settle(b)
    await b.js(OK); await settle(b, 2.5)
    st = await b.js(LAST)
    check("OK commits an ok plane at z = 20 drawn on the face", st["status"] == "ok" and st["dialog"] is None and st["plane"]
          and near(st["plane"].get("center"), [0, 0, 20]) and near(st["plane"]["normal"], [0, 0, 1]), st)
    drawn = await b.js(f"(() => {{ const m = app.viewer.constructionPlanes.children.find((x) => x.userData.id === {json.dumps(st['id'])}); return m && m.position.toArray(); }})()")
    check("the committed plane is drawn (pickable) on the face", near(drawn, [0, 0, 20]), drawn)
    await b.shot(os.path.join(out, "offset_plane_done.png"))
    return st["id"]


async def test_point_three_planes(b, out, plane_id):
    await b.js("app.runTool('point_3planes')")
    await settle(b)
    s = await b.js(DLG)
    check("Point Through Three Planes: banner asks for plane 1, Plane 1 active", "plane 1" in s["banner"].lower() and s["active"] == "base", (s["banner"], s["active"]))
    await b.click(*await b.js(f"{SCR}(12, -8, 20)"))            # the offset plane (above the box)
    await settle(b, 1.0)
    s = await b.js(DLG)
    check("pick 1 = the construction plane, selection moves on to Plane 2", s["f"].get("base") == {"ref": "plane", "id": plane_id} and s["active"] == "base2", (s["f"].get("base"), s["active"]))
    await b.click(*await b.js(f"{SCR}(8, -15, 4)"))             # box -Y face
    await settle(b, 1.0)
    s = await b.js(DLG)
    check("pick 2 = the box -Y face, selection moves on to Plane 3", (s["f"].get("base2") or {}).get("ref") == "face" and s["active"] == "base3", (s["f"].get("base2"), s["active"]))
    await b.click(*await b.js(f"{SCR}(0, -22, 26)"))            # origin YZ plane, clear of the box (origin planes show while a plane is picked)
    await settle(b)
    s = await b.js(DLG)
    check("pick 3 = the origin YZ plane", s["f"].get("base3") == "YZ", s["f"].get("base3"))
    check("the point resolves at (0, -15, 20) and is previewed", s["pvStatus"] == "ok" and s["frame"] and near(s["frame"].get("p"), [0, -15, 20]), s["frame"])
    await b.shot(os.path.join(out, "point_three_planes.png"))
    await b.js(OK); await settle(b, 2.5)
    st = await b.js(LAST)
    check("OK commits Point1 (pt1) at (0, -15, 20)", st["status"] == "ok" and st["type"] == "point" and st["id"] == "pt1" and st["name"] == "Point1" and near(st["point"], [0, -15, 20]), st)
    n = await b.js("app.viewer.constructionPoints.children.length")
    check("the point is drawn", n == 1, n)
    br = await b.js("[...document.querySelectorAll('#browser .name')].map((x) => x.textContent).filter((t) => t.includes('Point1'))")
    check("the browser lists it under Construction", bool(br), len(br or []))
    return st["id"]


async def test_plane_at_angle(b, out):
    await b.js("app.runTool('plane_angle')")
    await settle(b)
    s = await b.js(DLG)
    check("Plane at Angle opens asking for a line", "select" in s["banner"].lower() and s["okDisabled"], s["banner"])
    await b.click(*await b.js(f"{SCR}(5, -15, 10)"))           # top front edge of the box (along X)
    await settle(b)
    s = await b.js(DLG)
    check("clicking a box edge stores an edge axis spec", "edge" in (s["f"].get("axis") or {}) and s["f"]["axis"]["edge"].get("t") == "line", (s["f"].get("axis"), s["banner"], s["active"]))
    check("angle ring shown at 45", len(s["handles"]) == 1 and s["handles"][0]["kind"] == "angle" and abs(s["handles"][0]["value"] - 45) < 1e-6, s["handles"])
    check("preview ok", s["pvStatus"] == "ok" and s["drawn"] is not None, s["pvStatus"])
    await b.shot(os.path.join(out, "plane_angle_45.png"))
    if not s["handles"]:
        await b.shot(os.path.join(out, "plane_angle_fail.png"))
        return
    await b.drag_path([await b.js(f"{RING}(0, {45 + 45 * k / 12})") for k in range(13)])
    await settle(b)
    s = await b.js(DLG)
    ang = float(s["f"].get("angle", "0"))
    check("dragging the ring to 90 sets the angle", abs(ang - 90) <= 2, s["f"].get("angle"))
    await b.shot(os.path.join(out, "plane_angle_90.png"))
    await b.js(OK); await settle(b, 2.5)
    st = await b.js(LAST)
    check("OK commits an ok plane at angle", st["status"] == "ok" and st["plane"], st["status"])


async def test_plane_along_path(b, out):
    await b.js("app.runTool('plane_path')")
    await settle(b)
    s = await b.js(DLG)
    check("Plane Along Path opens asking for a path", "path" in s["banner"].lower() and s["okDisabled"], s["banner"])
    await b.click(*await b.js(f"{SCR}(0, -40, 0)"))
    await settle(b)
    s = await b.js(DLG)
    check("clicking the sketch line picks the path", (s["f"].get("path") or {}).get("entities") == ["l1"], s["f"].get("path"))
    check("plane at the middle of the path (x = 10)", s["frame"] and near(s["frame"]["path"]["point"], [10, -40, 0]), s["frame"] and s["frame"].get("path"))
    check("one distance arrow along the path", len(s["handles"]) == 1 and s["handles"][0]["key"] == "distance", s["handles"])
    await b.shot(os.path.join(out, "plane_path_half.png"))
    a = await b.js(ARROW)
    await b.drag(a["x"], a["y"], a["x"] + a["ux"] * 50, a["y"] + a["uy"] * 50)
    await settle(b)
    s = await b.js(DLG)
    dist = float(s["f"].get("distance", "0"))
    check("dragging the arrow moves the plane along the path (proportional > 0.5)", 0.5 < dist < 3, s["f"].get("distance"))
    x_before = s["frame"]["path"]["point"][0]
    await b.js("(() => { const s = [...document.querySelectorAll('#dialog select')].find((x) => [...x.options].some((o) => o.value === 'physical')); s.value = 'physical'; s.dispatchEvent(new Event('change')); })()")
    await settle(b)
    s = await b.js(DLG)
    check("Physical keeps the position (distance now in mm)", abs(float(s["f"].get("distance")) - (x_before + 20)) < 0.01 and near(s["frame"]["path"]["point"], [x_before, -40, 0], 0.01),
          (s["f"].get("distance"), s["frame"]["path"]["point"]))
    await b.js(OK); await settle(b, 2.5)
    st = await b.js(LAST)
    check("OK commits an ok plane along path", st["status"] == "ok" and near(st["plane"]["normal"], [1, 0, 0]), st)


async def test_axis_cylinder(b, out):
    await b.js("app.runTool('axis')")
    await settle(b)
    await b.click(*await b.js(f"{SCR}(36, -2, 12)"))
    await settle(b)
    s = await b.js(DLG)
    check("clicking the cylinder stores a face axis", "face" in (s["f"].get("ref") or {}), s["f"].get("ref"))
    fr = s["frame"] or {}
    check("axis preview spans the cylinder length (z 0..20, + margin)", near(fr.get("a", [0, 0, 0])[:2], [40, 0]) and fr["a"][2] <= 0 and fr["b"][2] >= 20 and fr["b"][2] < 23, fr)
    await b.shot(os.path.join(out, "axis_cylinder.png"))
    await b.js(OK); await settle(b, 2.5)
    st = await b.js(LAST)
    check("OK commits an ok axis", st["status"] == "ok" and st["axis"] and near(st["axis"]["dir"], [0, 0, 1]), st)


async def test_plane_three_points(b, out, pt_id):
    await b.js("app.runTool('plane_3pt')")
    await settle(b)
    await b.click(*await b.js(f"{SCR}(0, -15, 20)"))          # the construction point (snap)
    await settle(b, 1.0)
    s = await b.js(DLG)
    check("pick 1 snaps to the construction point", s["f"].get("p1") == {"kind": "cpoint", "id": pt_id} and s["active"] == "p2", (s["f"].get("p1"), s["active"]))
    await b.click(*await b.js(f"{SCR}(20, -15, 10)"))          # box vertex
    await settle(b, 1.0)
    s = await b.js(DLG)
    check("pick 2 = a box vertex", (s["f"].get("p2") or {}).get("kind") == "vertex" and near(s["f"]["p2"]["p"], [20, -15, 10]), s["f"].get("p2"))
    await b.click(*await b.js(f"{SCR}(40, -5, 20)"))            # cylinder top circle
    await settle(b)
    s = await b.js(DLG)
    check("pick 3 = the cylinder's top circle centre", (s["f"].get("p3") or {}).get("kind") == "center" and near(s["f"]["p3"].get("at"), [40, 0, 20]), s["f"].get("p3"))
    check("plane through the three points previews ok", s["pvStatus"] == "ok" and not s["banner"], (s["pvStatus"], s["banner"]))
    await b.shot(os.path.join(out, "plane_three_points.png"))
    await b.js(OK); await settle(b, 2.5)
    st = await b.js(LAST)
    check("OK commits an ok plane through 3 points", st["status"] == "ok", st)


async def main(out):
    tmp = tempfile.mkdtemp()
    out = out or tmp
    os.makedirs(out, exist_ok=True)
    proj = os.path.join(tmp, "2h_construct.cadproj.json")
    with open(proj, "w", encoding="utf-8") as fh:
        json.dump(PROJECT, fh)
    prof = tempfile.mkdtemp()
    proc = subprocess.Popen([EDGE, "--headless=new", f"--remote-debugging-port={CDP}", f"--user-data-dir={prof}", "--window-size=1500,900",
                             "--use-angle=swiftshader", "--enable-unsafe-swiftshader", "--no-first-run", "about:blank"],
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        page = None
        for _ in range(150):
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
            for _ in range(120):   # the app module may take a while to load under swiftshader
                if await b.js("typeof window.app === 'object' && !!window.app && typeof window.app.open === 'function'"):
                    break
                await asyncio.sleep(0.5)
            await b.js(f"app.open({json.dumps(proj)})"); await asyncio.sleep(2.5)
            await b.js("app.viewer.target.set(10, -5, 8); app.viewer.dist = 210; app.viewer.applyCamera(); 1"); await asyncio.sleep(0.3)
            plane_id = await test_offset_plane(b, out)
            pt_id = await test_point_three_planes(b, out, plane_id)
            await test_plane_at_angle(b, out)
            await test_plane_along_path(b, out)
            await test_axis_cylinder(b, out)
            await test_plane_three_points(b, out, pt_id)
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
