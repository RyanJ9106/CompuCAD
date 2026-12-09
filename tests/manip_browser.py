"""Browser test for the manipulator framework and pickable axes (roadmap Stage 0b / F4).

    FORGE_URL=http://127.0.0.1:8827/ FORGE_CDP=9827 .venv/Scripts/python tests/manip_browser.py [out_dir]

Needs a running CompuCAD server (FORGE_URL, default http://127.0.0.1:8765/) and Edge. Starts headless Edge on
the debug port FORGE_CDP (default 9333), opens a scratch project written to a temp dir (the user's projects are
not touched) and checks, with real CDP mouse / key input:
  - Press Pull from a plain face selection: dragging the arrow writes the distance, dragging back into the
    body turns the arrow red (cut), typing into the value box applies the value.
  - Extrude arrow: dragging sets the distance, dragging into the body switches Join -> Cut.
  - viewer.setHandles(): a rotary handle dragged a quarter turn reports 90 (1 deg steps), Shift snaps to 15,
    min / max clamp, a linear handle Shift-snaps to its `snap`, radial handle, Tab / Shift+Tab cycle the value
    boxes, Enter calls onText; the move triad (triad.js) builds 9 handles and its plane square drags in 2D.
  - Origin / construction axes are pickable while an axis field is active ({kind:'axis', name:'Z'}), write
    the right axis spec into the feature, and an axis hidden inside a body is not picked.
Screenshots go to out_dir (default: the temp dir). Exit code 0 when every check passes.
"""
import asyncio
import base64
import json
import os
import subprocess
import sys
import tempfile
import time
import urllib.request

import websockets

EDGE = r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"
URL = os.environ.get("FORGE_URL", "http://127.0.0.1:8765/")
CDP = int(os.environ.get("FORGE_CDP", "9333"))
SHIFT = 8

PROJECT = {
    "format": "cadproj", "version": 1, "name": "F4 manipulator test", "units": "mm", "material": "PLA", "parameters": {},
    "features": [
        {"id": "bx", "type": "box", "size": [40, 30, 10], "operation": "new"},
        {"id": "ax1", "type": "axis", "mode": "points", "p1": [-30, -25, 0], "p2": [-30, 25, 0]},
        {"id": "sk1", "type": "sketch", "plane": {"ref": "XY", "offset": "10"}, "points": {"c": [0, 0]},
         "entities": [{"id": "c1", "type": "circle", "c": "c", "r": 5}],
         "constraints": [{"type": "coincident", "a": "c", "b": "O"}, {"type": "radius", "e": "c1", "value": "5"}]},
    ],
    "bodies": {}, "rollback": None,
}

# screen position (page px) of a world point
SCR = "((x, y, z) => { const V = app.viewer, r = V.canvas.getBoundingClientRect(); const s = V.toScreen(new (V.target.constructor)(x, y, z)); return [s.x + r.left, s.y + r.top]; })"
# grab point of the first linear handle (50 px up the arrow) and its screen direction
ARROW = """(() => { const V = app.viewer, m = V.manip; if (!m) return null; const h = m.handles[0];
  const p = h.origin.clone().addScaledVector(h.dir, h.value), s = V._wpp(p), r = V.canvas.getBoundingClientRect();
  const a = V.toScreen(p.clone().addScaledVector(h.dir, 50 * s)), b = V.toScreen(p.clone().addScaledVector(h.dir, 50 * s + 10));
  const n = Math.hypot(b.x - a.x, b.y - a.y);
  return {x: a.x + r.left, y: a.y + r.top, ux: (b.x - a.x) / n, uy: (b.y - a.y) / n, value: h.value, red: h.parts[0].material.color.getHex() === 0xe5534b}; })()"""
# volume = the model *with* the edited feature (what OK commits). While a dialog's selection field is active the
# viewer displays the model before the feature and shows the result as a preview mesh (F3), so ask the backend.
STATE = """(async () => { const f = app.project.features[app.project.features.length - 1];
  const r = await fetch('/api/rebuild', { method: 'POST', headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ project: app.project, have: [...app.viewer.meshCache.keys()] }) });
  const p = await r.json();
  return {type: f.type, distance: f.distance, operation: f.operation, dialog: app.dialog && app.dialog.type,
          volume: +p.bodies[0].stats.volume.toFixed(2)}; })()"""


class Browser:
    def __init__(self, ws):
        self.ws, self.mid, self.pending, self.logs = ws, 0, {}, []

    async def reader(self):
        try:
            async for msg in self.ws:
                m = json.loads(msg)
                if "id" in m and m["id"] in self.pending:
                    self.pending.pop(m["id"]).set_result(m)
                elif m.get("method") == "Runtime.exceptionThrown":
                    d = m["params"]["exceptionDetails"]
                    self.logs.append("EXCEPTION: %s" % d.get("exception", {}).get("description", d.get("text")))
                elif m.get("method") == "Runtime.consoleAPICalled" and m["params"]["type"] == "error":
                    self.logs.append("console.error: " + " ".join(str(a.get("value", a.get("description", ""))) for a in m["params"]["args"]))
        except websockets.exceptions.ConnectionClosed:
            pass

    async def call(self, method, **params):
        self.mid += 1
        fut = asyncio.get_running_loop().create_future()
        self.pending[self.mid] = fut
        await self.ws.send(json.dumps({"id": self.mid, "method": method, "params": params}))
        return await asyncio.wait_for(fut, 120)

    async def js(self, code):
        r = await self.call("Runtime.evaluate", expression=code, awaitPromise=True, returnByValue=True)
        res = r.get("result", {})
        if "exceptionDetails" in res:
            raise RuntimeError("JS: " + str(res["exceptionDetails"].get("exception", {}).get("description")))
        return res.get("result", {}).get("value")

    async def mouse(self, kind, x, y, button="none", buttons=0, mods=0):
        await self.call("Input.dispatchMouseEvent", type=kind, x=x, y=y, button=button, buttons=buttons, modifiers=mods,
                        clickCount=1 if kind != "mouseMoved" else 0)

    async def click(self, x, y):
        await self.mouse("mouseMoved", x, y); await asyncio.sleep(0.1)
        await self.mouse("mousePressed", x, y, "left", 1); await self.mouse("mouseReleased", x, y, "left", 0)
        await asyncio.sleep(0.3)

    async def drag_path(self, pts, mods=0):
        await self.mouse("mouseMoved", *pts[0]); await asyncio.sleep(0.15)
        await self.mouse("mousePressed", *pts[0], "left", 1, mods)
        for p in pts[1:]:
            await self.mouse("mouseMoved", *p, "left", 1, mods); await asyncio.sleep(0.03)
        await self.mouse("mouseReleased", *pts[-1], "left", 0, mods); await asyncio.sleep(0.3)

    async def drag(self, x1, y1, x2, y2, mods=0, n=12):
        await self.drag_path([(x1 + (x2 - x1) * k / n, y1 + (y2 - y1) * k / n) for k in range(n + 1)], mods)

    async def key(self, k, mods=0):
        vk = {"Enter": 13, "Escape": 27, "Tab": 9}[k]
        await self.call("Input.dispatchKeyEvent", type="keyDown", key=k, code=k, modifiers=mods, windowsVirtualKeyCode=vk, text="\r" if k == "Enter" else "")
        await self.call("Input.dispatchKeyEvent", type="keyUp", key=k, code=k, modifiers=mods, windowsVirtualKeyCode=vk)
        await asyncio.sleep(0.15)

    async def shot(self, path):
        r = await self.call("Page.captureScreenshot", format="png")
        with open(path, "wb") as fh:
            fh.write(base64.b64decode(r["result"]["data"]))


FAILS = []


def check(name, cond, got=None):
    print(("ok    " if cond else "FAIL  ") + name + ("" if got is None else f"   [{got}]"))
    if not cond:
        FAILS.append(name)


async def drag_arrow(b, px):
    a = await b.js(ARROW)
    await b.drag(a["x"], a["y"], a["x"] + a["ux"] * px, a["y"] + a["uy"] * px)
    await asyncio.sleep(2.5)  # preview rebuild


async def open_project(b, path):
    await b.js(f"app.open({json.dumps(path)})")
    await asyncio.sleep(2)


async def test_legacy_arrows(b, proj, out):
    await open_project(b, proj)
    await b.click(*await b.js(f"{SCR}(12, 8, 10)"))  # top face -> press-pull arrow
    a = await b.js(ARROW)
    check("face selection shows the press-pull arrow at 0", a is not None and a["value"] == 0, a and a["value"])
    await drag_arrow(b, 60)
    s = await b.js(STATE)
    check("arrow drag opens Press Pull with a positive distance", s["type"] == "press_pull" and s["dialog"] == "press_pull" and float(s["distance"]) > 0, s)
    check("press-pull preview grows the box", s["volume"] > 12000, s["volume"])
    await b.shot(os.path.join(out, "manip_presspull.png"))
    await drag_arrow(b, -140)
    s, a = await b.js(STATE), await b.js(ARROW)
    check("dragging back into the body gives a negative distance and a red arrow", float(s["distance"]) < 0 and a["red"] and s["volume"] < 12000, (s, a["red"]))
    await b.js("(() => { const l = document.querySelector('.manip-label'); l.focus(); l.value = '3'; })()")
    await b.key("Enter"); await asyncio.sleep(2.5)
    s = await b.js(STATE)
    check("typing 3 into the value box sets the distance", s["distance"] == "3" and s["volume"] == 15600, s)
    await b.js("app.closeDialog(true)"); await asyncio.sleep(2)
    await b.js("app.openFeatureDialog('extrude', null, {sketch: 'sk1', profiles: 'auto', distance: '5', operation: 'join'}, {noSwing: true})")
    await asyncio.sleep(2.5)
    a = await b.js(ARROW)
    check("extrude shows its arrow at the distance", a is not None and a["value"] == 5, a and a["value"])
    await drag_arrow(b, 50)
    s = await b.js(STATE)
    check("extrude drag increases the distance (join)", float(s["distance"]) > 5 and s["operation"] == "join", s)
    await drag_arrow(b, -200)
    s, a = await b.js(STATE), await b.js(ARROW)
    check("extrude dragged into the body switches to cut, arrow red", float(s["distance"]) < 0 and s["operation"] == "cut" and a["red"], s)
    await b.shot(os.path.join(out, "manip_extrude.png"))
    await b.js("app.closeDialog(false)"); await asyncio.sleep(1.5)


async def test_handles(b, proj, out):
    await open_project(b, proj)
    await b.js("""(() => { window._log = []; app.viewer.setHandles([
        {key: 'ang', kind: 'angle', origin: [0, 0, 10], axis: [0, 0, 1], ref: [1, 0, 0], value: 0, min: -180, max: 180},
        {key: 'd', kind: 'linear', origin: [25, 0, 5], dir: [1, 0, 0], value: 5, min: 0, max: 12, snap: 2.5},
        {key: 'r', kind: 'radial', origin: [0, 0, 10], dir: [0, -1, 0], value: 12},
      ], {onStart: (k) => _log.push(['start', k]), onDrag: (k, v) => _log.push(['drag', k, v]),
          onEnd: (k, v) => _log.push(['end', k, v]), onText: (k, s) => _log.push(['text', k, s])}); })()""")
    ring = """((a) => { const V = app.viewer, w = V.manip.handles[0], r = V.canvas.getBoundingClientRect(), R = w.R * V._wpp(w.origin);
       const p = w.origin.clone().addScaledVector(w.u, R * Math.cos(a * Math.PI / 180)).addScaledVector(w.w, R * Math.sin(a * Math.PI / 180));
       const s = V.toScreen(p); return [s.x + r.left, s.y + r.top]; })"""

    async def arc(a0, a1, mods=0, n=18):
        await b.drag_path([await b.js(f"{ring}({a0 + (a1 - a0) * k / n})") for k in range(n + 1)], mods)
        return await b.js("[app.viewer.getHandles()[0].value, _log[_log.length - 1]]")

    v, last = await arc(0, 90)
    check("rotary handle dragged a quarter turn reports 90", v == 90 and last == ["end", "ang", 90], (v, last))
    await b.shot(os.path.join(out, "manip_rotary.png"))
    v, _ = await arc(90, 137, SHIFT)
    check("Shift snaps the angle to 15 deg steps", v == 135, v)
    v, _ = await arc(135, 255)
    check("angle clamps to max 180", v == 180, v)
    v, _ = await arc(180, -45, 0, 30)
    check("angle unwraps back through 0 to -45", v == -45, v)
    grab = "((i) => { const V = app.viewer, w = V.manip.handles[i], p = w.anchor().addScaledVector(w.dir, 40 * V._wpp(w.origin)), s = V.toScreen(p), r = V.canvas.getBoundingClientRect(); return [s.x + r.left, s.y + r.top]; })"
    at = "((i, t) => { const V = app.viewer, w = V.manip.handles[i], p = w.origin.clone().addScaledVector(w.dir, t + 40 * V._wpp(w.origin)), s = V.toScreen(p), r = V.canvas.getBoundingClientRect(); return [s.x + r.left, s.y + r.top]; })"
    await b.drag(*await b.js(f"{grab}(1)"), *await b.js(f"{at}(1, 9.1)"), SHIFT)
    v = await b.js("app.viewer.getHandles()[1].value")
    check("linear handle Shift-snaps to its snap (2.5)", v == 10, v)
    await b.drag(*await b.js(f"{grab}(1)"), *await b.js(f"{at}(1, 40)"))
    v = await b.js("app.viewer.getHandles()[1].value")
    check("linear handle clamps to max 12", v == 12, v)
    rad0 = await b.js("((w) => { const V = app.viewer, s = V.toScreen(w.anchor()), r = V.canvas.getBoundingClientRect(); return [s.x + r.left, s.y + r.top]; })(app.viewer.manip.handles[2])")
    rad1 = await b.js("((w) => { const V = app.viewer, s = V.toScreen(w.origin.clone().addScaledVector(w.dir, 20)), r = V.canvas.getBoundingClientRect(); return [s.x + r.left, s.y + r.top]; })(app.viewer.manip.handles[2])")
    await b.drag(*rad0, *rad1)
    v = await b.js("app.viewer.getHandles()[2].value")
    check("radial handle follows the mouse to ~20", abs(v - 20) <= 0.5, v)
    await b.js("document.querySelector('.manip-label[data-key=ang]').focus()"); await asyncio.sleep(0.2)
    seq = []
    for mods in (0, 0, 0, SHIFT):
        await b.key("Tab", mods)
        seq.append(await b.js("document.activeElement.dataset.key"))
    check("Tab / Shift+Tab cycle the value boxes", seq == ["d", "r", "ang", "r"], seq)
    await b.js("document.activeElement.value = '7.5'"); await b.key("Enter")
    last = await b.js("_log[_log.length - 1]")
    check("Enter in a value box calls onText(key, text)", last == ["text", "r", "7.5"], last)
    keys = await b.js("""import('./js/manipulators/triad.js').then((m) => { window._log = [];
        app.viewer.setHandles(m.triadHandles({origin: [0, 0, 10]}), {onEnd: (k, v) => _log.push([k, v])});
        return app.viewer.getHandles().map((h) => h.key + ':' + h.kind); })""")
    check("triad has 3 arrows, 3 plane squares, 3 rings", len(keys) == 9 and sum(k.endswith(':angle') for k in keys) == 3 and sum(k.endswith(':planar') for k in keys) == 3, keys)
    await asyncio.sleep(0.3)
    await b.shot(os.path.join(out, "manip_triad.png"))
    pl = """((dx, dy) => { const V = app.viewer, w = V.manip.handles.find((h) => h.key === 'move.pxy'), s = V._wpp(w.origin);
        const p = w.anchor().addScaledVector(w.u, 30 * s + dx).addScaledVector(w.v, 30 * s + dy), q = V.toScreen(p), r = V.canvas.getBoundingClientRect(); return [q.x + r.left, q.y + r.top]; })"""
    await b.drag(*await b.js(f"{pl}(0, 0)"), *await b.js(f"{pl}(8, 4)"))
    last = await b.js("_log[_log.length - 1]")
    check("triad XY square drags in the plane", last == ["move.pxy", [8, 4]], last)
    await b.js("app.viewer.setHandles(null)")
    left = await b.js("[app.viewer.getHandles().length, document.querySelectorAll('.manip-label').length, app.viewer.manipGroup.children.length]")
    check("setHandles(null) removes handles and value boxes", left == [0, 0, 0], left)


async def test_axes(b, proj, out):
    await open_project(b, proj)
    await b.js("window._hits = []; { const op = app.viewer.onPick; app.viewer.onPick = (h, e) => { _hits.push(h ? {kind: h.kind, name: h.name, id: h.id} : null); op(h, e); }; } 1")
    await b.js("app.openFeatureDialog('revolve', null, {sketch: 'sk1', profiles: 'auto', angle: '360'}, {noSwing: true})"); await asyncio.sleep(1.5)
    await b.js("app.dialog.activate('axis'); app.viewer.dist *= 1.8; app.viewer.applyCamera(); 1"); await asyncio.sleep(0.3)
    p = await b.js(f"{SCR}(0, 0, 18)")
    await b.mouse("mouseMoved", p[0] + 4, p[1]); await asyncio.sleep(0.3)
    h = await b.js("app.viewer.hover && {kind: app.viewer.hover.kind, name: app.viewer.hover.name}")
    check("hovering the Z axis highlights it", h == {"kind": "axis", "name": "Z"}, h)
    await b.shot(os.path.join(out, "axis_hover.png"))
    await b.click(p[0] + 4, p[1])
    h, ax = await b.js("_hits[_hits.length - 1]"), await b.js("app.dialog.f.axis")
    check("clicking the origin Z axis returns {kind:'axis', name:'Z'}", h == {"kind": "axis", "name": "Z", "id": None}, h)
    check("revolve axis field (axis2) stores {world: 'Z'}", ax == {"world": "Z"}, ax)
    await b.click(*await b.js(f"{SCR}(32, 0, 0)"))
    ax = await b.js("app.dialog.f.axis")
    check("origin X axis next to a sketch stores the world axis explicitly", ax == {"world": "X"}, ax)
    await b.click(*await b.js(f"{SCR}(-30, -20, 0)"))
    h, ax = await b.js("_hits[_hits.length - 1]"), await b.js("app.dialog.f.axis")
    check("clicking a construction axis returns {kind:'axis', id}", h == {"kind": "axis", "name": None, "id": "ax1"} and ax == {"axis": "ax1"}, (h, ax))
    # re-activate the axis field (picking ax1 filled it) and forget earlier hits, so a missing pick is not
    # mistaken for the previous ax1 hit
    # also hide the revolve angle handle that appears once an axis is set: it can sit over the click point and
    # swallow the click as a handle drag
    # let the re-activation's preview / redraw settle first: a click right after it was sometimes swallowed (no pick at all)
    await b.js("app.dialog.activate('axis'); 1"); await asyncio.sleep(1.5)
    await b.js("app.viewer.setHandles(null); _hits.length = 0; 1"); await asyncio.sleep(0.3)
    await b.click(*await b.js(f"{SCR}(0, 0, 5)")); await asyncio.sleep(0.3)
    h = await b.js("_hits[_hits.length - 1]")
    check("an axis hidden inside a body is not picked", h is not None and h["kind"] != "axis", h)
    await b.js("app.closeDialog(false)"); await asyncio.sleep(1)
    await b.js("app.openFeatureDialog('pattern_circ', null, {bodies: ['bx'], count: 3}, {noSwing: true})"); await asyncio.sleep(1.5)
    await b.js("app.dialog.activate('axis')"); await asyncio.sleep(0.3)
    await b.click(*await b.js(f"{SCR}(0, 60, 0)"))
    ax = await b.js("app.dialog.f.axis")
    check("pattern axis field (no sketch, axis2) stores World Y", ax in ("Y", {"world": "Y"}), ax)
    await b.js("app.closeDialog(false)"); await asyncio.sleep(1)
    await b.click(*await b.js(f"{SCR}(0, 0, 18)"))
    h = await b.js("_hits[_hits.length - 1]")
    check("without an axis field, axes are not pickable", h is None or h["kind"] != "axis", h)


async def main(out):
    tmp = tempfile.mkdtemp()
    out = out or tmp
    os.makedirs(out, exist_ok=True)
    proj = os.path.join(tmp, "f4_manip.cadproj.json")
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
            for _ in range(120):   # the app module can take a while to load under load / swiftshader
                if await b.js("typeof window.app === 'object' && !!window.app && typeof window.app.open === 'function'"):
                    break
                await asyncio.sleep(0.5)
            await test_legacy_arrows(b, proj, out)
            await test_handles(b, proj, out)
            await test_axes(b, proj, out)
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
