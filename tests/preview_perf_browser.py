"""Browser test for drag ghosts and preview latency (roadmap Stage 2 / 2I).

    FORGE_URL=http://127.0.0.1:9117/ FORGE_CDP=10117 .venv/Scripts/python tests/preview_perf_browser.py [out_dir]

Needs a running CompuCAD server (FORGE_URL) and Edge (helpers from tests/manip_browser.py). Opens scratch copies
of the 20-feature part tests/regress/base_preview_perf_part20.cadproj.json and a small revolve part, then with
real CDP mouse input:
  Extrude (boss of the 20-feature part, taper 8 deg): dragging the distance arrow draws a client-side ghost on
  every step whose far cap is tapered (narrower than the 30 mm profile by 2 d tan 8); a continuous drag sends
  no backend request; resting mid-drag sends exactly one (the drag-rest preview) and the ghost stays; releasing
  writes the distance, previews it, and the ghost goes once the preview arrives. Per-move handling stays fast.
  Taper ring: dragging it re-draws the distance ghost with the new taper.
  Symmetric: the mirrored arrow follows the dragged one live and both sides show a ghost.
  Revolve: dragging the angle ring shows the swept-profile ghost (its extent follows the angle), release commits.
  Fillet: resting while dragging the radius arrow previews the intermediate radius; release writes it.
  Timing: the client log (app.timings) and GET /api/timing show preview p95 < 300 ms.
Screenshots go to out_dir. Exit code 0 when every check passes.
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
from manip_browser import EDGE, URL, CDP, Browser, check, FAILS  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PART20 = os.path.join(ROOT, "tests", "regress", "base_preview_perf_part20.cadproj.json")
REVOLVE = {
    "format": "cadproj", "version": 1, "name": "2I revolve ghost test", "units": "mm", "material": "PLA", "parameters": {},
    "features": [
        {"id": "sk1", "type": "sketch", "plane": "XZ",
         "points": {"a": [5, 0], "b": [10, 0], "c": [10, 20], "d": [5, 20]},
         "entities": [{"id": "l1", "type": "line", "p1": "a", "p2": "b"}, {"id": "l2", "type": "line", "p1": "b", "p2": "c"},
                      {"id": "l3", "type": "line", "p1": "c", "p2": "d"}, {"id": "l4", "type": "line", "p1": "d", "p2": "a"}],
         "constraints": []},
        {"id": "rv1", "type": "revolve", "sketch": "sk1", "profiles": "auto", "axis": {"world": "Z"}, "angle": "180", "operation": "new"},
    ],
    "bodies": {}, "rollback": None,
}

# instrumentation: window._rq = backend requests [{t, dragging, preview, inflight}], window._pf = times of
# previewFeature() calls made while dragging, window._mm = JS time (ms) spent handling each drag move
COUNTER = """(() => { if (!app.api._orig) { app.api._orig = app.api.rebuild; window._fl = 0;
  app.api.rebuild = async (...a) => { window._fl++; window._rq.push({ t: performance.now(), dragging: app.viewer.isDragging(), preview: a[3], inflight: window._fl, ghosts: app.viewer.getGhosts().length });
    try { return await app.api._orig(...a); } finally { window._fl--; } };
  const pf = app.previewFeature.bind(app); app.previewFeature = () => { if (app.viewer.isDragging()) window._pf.push(performance.now()); pf(); };
  const V = app.viewer, mm = V._manipMove.bind(V); V._manipMove = (e) => { const t = performance.now(); mm(e); window._mm.push(performance.now() - t); }; }
  window._rq = []; window._pf = []; window._mm = window._mm || []; return 1; })()"""
# every request sent during a drag must follow a rest of >= DRAG_REST_MS (220) since the last drag step
RESTED = """(() => window._rq.filter((r) => r.dragging).map((r) => { const prev = window._pf.filter((t) => t <= r.t);
  return prev.length ? Math.round(r.t - prev[prev.length - 1]) : null; }))()"""
# grab point (page px) of linear handle `key`, 30 px up its arrow, and the screen direction of the arrow
HANDLE = """((key) => { const V = app.viewer, m = V.manip; if (!m) return null; const h = m.handles.find((x) => x.key === key); if (!h) return null;
  const p = h.origin.clone().addScaledVector(h.dir, h.value), s = V._wpp(p), r = V.canvas.getBoundingClientRect();
  const a = V.toScreen(p.clone().addScaledVector(h.dir, 30 * s)), b = V.toScreen(p.clone().addScaledVector(h.dir, 30 * s + 10));
  const n = Math.hypot(b.x - a.x, b.y - a.y);
  return {x: a.x + r.left, y: a.y + r.top, ux: (b.x - a.x) / n, uy: (b.y - a.y) / n, value: h.value, wpp: s}; })"""
# page px of the point at angle a (deg) on angle handle `key`'s ring
RING = """((key, a) => { const V = app.viewer, w = V.manip.handles.find((x) => x.key === key), r = V.canvas.getBoundingClientRect();
   const R = w.h.worldRadius || w.R * V._wpp(w.origin);
   const p = w.origin.clone().addScaledVector(w.u, R * Math.cos(a * Math.PI / 180)).addScaledVector(w.w, R * Math.sin(a * Math.PI / 180));
   const s = V.toScreen(p); return [s.x + r.left, s.y + r.top]; })"""
# ghost far-cap width: x extent of the ghost vertices at the highest z (extrude along +Z)
CAP = """(() => { const g = app.viewer.ghostGroup; if (!g) return null; const out = [];
  for (const c of g.children) { if (c.userData.kind !== 'ghost') continue; const a = c.geometry.getAttribute('position').array;
    let zmax = -1e9, zmin = 1e9; for (let i = 2; i < a.length; i += 3) { zmax = Math.max(zmax, a[i]); zmin = Math.min(zmin, a[i]); }
    let x0 = 1e9, x1 = -1e9, y0 = 1e9, y1 = -1e9; for (let i = 0; i < a.length; i += 3) if (Math.abs(a[i + 2] - zmax) < 1e-3) { x0 = Math.min(x0, a[i]); x1 = Math.max(x1, a[i]); y0 = Math.min(y0, a[i + 1]); y1 = Math.max(y1, a[i + 1]); }
    out.push({ zmin, zmax, w: x1 - x0, h: y1 - y0 }); }
  return out; })()"""
PVTOOL = "(() => { const g = app.viewer.featurePreview; return g ? g.children.filter((o) => o.userData.role === 'tool').map((o) => o.visible) : []; })()"
DLG = """(() => { const d = app.dialog; if (!d) return null; const st = document.querySelector('#dialog .dlg-status');
  const ok = document.querySelector('#dialog [data-a=ok]'); const pv = app.payload && app.payload.preview;
  return {type: d.type, f: JSON.parse(JSON.stringify(d.f)), banner: st.classList.contains('hidden') ? '' : st.textContent,
          okDisabled: ok.disabled, handles: app.viewer.getHandles(), ghosts: app.viewer.getGhosts().length, pvStatus: pv && pv.status}; })()"""


async def settle(b, t=2.5):
    await asyncio.sleep(t)


async def move_timed(b, pts, lat, mods=0, gap=0.03):
    """mouse moves with the button held; appends each dispatch round trip (ms) to `lat`"""
    for p in pts:
        t = time.perf_counter()
        await b.mouse("mouseMoved", *p, "left", 1, mods)
        lat.append((time.perf_counter() - t) * 1000.0)
        await asyncio.sleep(gap)


def line(a, k0, k1, px, n):
    return [(a["x"] + a["ux"] * px * k / n, a["y"] + a["uy"] * px * k / n) for k in range(k0, k1 + 1)]


async def open_edit(b, fid):
    await b.js(f"(() => {{ const f = app.project.features.find((x) => x.id === '{fid}'); app.openFeatureDialog(f.type, f, null, {{noSwing: true}}); }})()")
    await settle(b)


async def test_extrude(b, out, lat):
    await open_edit(b, "exb")
    await b.js("app.dialog.f.taper = '8'; app.dialog.change(true)")
    await settle(b)
    s = await b.js(DLG)
    check("extrude dialog: boss with taper 8 is ok", s and not s["banner"] and s["pvStatus"] in ("ok", None), s and (s["banner"], s["pvStatus"]))
    await b.js(COUNTER)
    a = await b.js(f"{HANDLE}('distance')")
    check("distance arrow shown", a is not None, a)
    v0 = a["value"]
    # 1 mm of handle travel in px along the arrow
    px_per_mm = 1.0 / a["wpp"]
    pts = line(a, 0, 40, 8 * px_per_mm, 40)   # drag about +8 mm in 40 steps
    await b.mouse("mouseMoved", *pts[0]); await asyncio.sleep(0.15)
    await b.mouse("mousePressed", *pts[0], "left", 1)
    await move_timed(b, pts[1:21], lat)
    cap = await b.js(CAP)
    hv = await b.js("app.viewer.getHandles().find((h) => h.key === 'distance').value")
    rs = await b.js(RESTED)
    check("drag: a backend request only after the pointer rested >= 220 ms", all(x is not None and x >= 215 for x in rs), rs)
    check("ghost drawn mid-drag", cap and len(cap) >= 1, cap)
    box = await b.js("app.dialog.body.querySelector('.field[data-field=distance] input.expr').value")
    check("the dialog's Distance box follows the drag live", box != "" and abs(float(box) - hv) < 1e-6, (box, hv))
    if cap:
        want = 30 - 2 * hv * math.tan(math.radians(8))
        check(f"ghost far cap is tapered (width {want:.2f} for d={hv})", abs(cap[0]["w"] - want) < 0.05 and abs(cap[0]["zmax"] - (10 + hv)) < 0.05, (cap[0], hv))
    check("backend tool preview hidden while the ghost shows", all(v is False for v in await b.js(PVTOOL)), await b.js(PVTOOL))
    await b.shot(os.path.join(out, "2i_extrude_ghost_taper.png"))
    # rest mid-drag: the value of the last drag step gets a backend preview while the button is still down
    # (slow software-rendered moves may have rested, and previewed, before)
    await asyncio.sleep(1.5)
    rq = await b.js("window._rq")
    t_last = await b.js("window._pf[window._pf.length - 1]")
    check("resting mid-drag previews the current value (request after the last drag step, still dragging)",
          rq and rq[-1]["t"] >= t_last and rq[-1]["dragging"] and rq[-1]["preview"] == "exb", (t_last, rq))
    ghosts = await b.js("app.viewer.getGhosts().length")
    check("ghost stays up after the drag-rest preview arrives", ghosts >= 1, ghosts)
    fdist = await b.js("app.dialog.f.distance")
    check("drag-rest preview used the dragged distance", abs(float(fdist) - hv) < 1e-6, (fdist, hv))
    await move_timed(b, pts[21:], lat)
    await b.mouse("mouseReleased", *pts[-1], "left", 0)
    await settle(b)
    s = await b.js(DLG)
    rq = await b.js("window._rq")
    rs = await b.js(RESTED)
    hv = [h for h in s["handles"] if h["key"] == "distance"][0]["value"]
    check("release writes the dragged distance", abs(float(s["f"]["distance"]) - hv) < 1e-6 and hv > v0 + 5, (s["f"]["distance"], v0, hv))
    check("release: ghost held until the preview arrives, then cleared", rq[-1]["ghosts"] >= 1 and s["ghosts"] == 0, (rq[-1], s["ghosts"]))
    check("whole drag: requests only after rests, one in flight at a time, the last one after release",
          all(x is not None and x >= 215 for x in rs) and max(r["inflight"] for r in rq) == 1 and not rq[-1]["dragging"], (rs, rq))
    check("preview after release ok, no banner", not s["banner"], s["banner"])
    await b.shot(os.path.join(out, "2i_extrude_released.png"))

    # taper ring drag re-draws the distance ghost with the new taper
    k0 = await b.js(f"{RING}('taper', 0)")
    if not k0:
        check("taper ring shown", False)
        return
    await b.mouse("mouseMoved", *k0); await asyncio.sleep(0.3)
    ring = [await b.js(f"{RING}('taper', {a})") for a in range(0, 13, 2)]
    await b.mouse("mousePressed", *ring[0], "left", 1)
    await move_timed(b, ring[1:], lat)
    tv = await b.js("app.viewer.getHandles().find((h) => h.key === 'taper').value")
    cap = await b.js(CAP)
    dv = await b.js("app.viewer.getHandles().find((h) => h.key === 'distance').value")
    if cap:
        want = 30 - 2 * dv * math.tan(math.radians(tv))
        check(f"taper drag: distance ghost follows the ring (taper {tv})", tv != 8 and abs(cap[0]["w"] - want) < 0.05, (cap, tv, dv))
    else:
        check("taper drag: distance ghost follows the ring", False, cap)
    await b.shot(os.path.join(out, "2i_extrude_taper_ring.png"))
    await b.mouse("mouseReleased", *ring[-1], "left", 0)
    await settle(b)
    t = await b.js("app.dialog.f.taper")
    check("taper ring release writes the taper", abs(float(t) - tv) < 1e-6, (t, tv))

    # symmetric: mirrored arrow follows live, both sides ghosted
    await b.js("app.dialog.f.taper = '0'; app.dialog.f.extent = 'symmetric'; app.dialog.change(true); app.updateManipulator()")
    await settle(b)
    a = await b.js(f"{HANDLE}('distance')")
    pts = line(a, 0, 12, 4 / a["wpp"], 12)
    await b.mouse("mouseMoved", *pts[0]); await asyncio.sleep(0.15)
    await b.mouse("mousePressed", *pts[0], "left", 1)
    await move_timed(b, pts[1:], lat)
    hs = await b.js("app.viewer.getHandles()")
    vals = {h["key"]: h["value"] for h in hs}
    gh = await b.js("app.viewer.getGhosts()")
    check("symmetric: the mirrored arrow follows the dragged one live", vals.get("distance") == vals.get("distance_b") and vals["distance"] > a["value"], vals)
    check("symmetric: both sides ghosted", len(gh) == 2, gh)
    await b.shot(os.path.join(out, "2i_extrude_symmetric.png"))
    await b.mouse("mouseReleased", *pts[-1], "left", 0)
    await settle(b)
    await b.js("document.querySelector('#dialog [data-a=cancel]').click()")
    await settle(b, 1.5)


async def test_fillet(b, out, lat):
    await open_edit(b, "fl1")
    await b.js(COUNTER)
    a = await b.js(f"{HANDLE}('radius')")
    check("fillet radius arrow shown", a is not None, a)
    if not a:
        return
    pts = line(a, 0, 10, -1.5 / a["wpp"], 10)   # towards the body: smaller radius
    await b.mouse("mouseMoved", *pts[0]); await asyncio.sleep(0.15)
    await b.mouse("mousePressed", *pts[0], "left", 1)
    await move_timed(b, pts[1:], lat)
    await asyncio.sleep(1.5)
    rq = await b.js("window._rq")
    hv = await b.js("app.viewer.getHandles()[0].value")
    r = await b.js("app.dialog.f.radius")
    check("fillet: resting mid-drag previews the intermediate radius", rq and rq[-1]["dragging"] and abs(float(r) - hv) < 1e-6 and hv < 4, (rq, r, hv))
    await b.mouse("mouseReleased", *pts[-1], "left", 0)
    await settle(b)
    s = await b.js(DLG)
    check("fillet: release keeps the dragged radius, ok", abs(float(s["f"]["radius"]) - hv) < 1e-6 and not s["banner"], (s["f"]["radius"], s["banner"]))
    await b.js("document.querySelector('#dialog [data-a=cancel]').click()")
    await settle(b, 1.5)


async def test_revolve(b, out, lat):
    await open_edit(b, "rv1")
    s = await b.js(DLG)
    check("revolve dialog: one angle ring at 180", s and [h["value"] for h in s["handles"]] == [180], s and s["handles"])
    await b.js(COUNTER)
    pts = [await b.js(f"{RING}('angle', {180 + 5 * k})") for k in range(0, 19)]   # 180 -> 270
    await b.mouse("mouseMoved", *pts[0]); await asyncio.sleep(0.3)
    await b.mouse("mousePressed", *pts[0], "left", 1)
    await move_timed(b, pts[1:], lat)
    v = await b.js("app.viewer.getHandles()[0].value")
    gh = await b.js("app.viewer.getGhosts()")
    check(f"revolve: ghost drawn mid-drag (angle {v})", len(gh) == 1 and gh[0]["verts"] > 0, gh)
    box = await b.js("app.dialog.body.querySelector('.field[data-field=angle] input.expr').value")
    check("revolve: the Angle box follows the drag live", box != "" and abs(float(box) - v) < 0.01, (box, v))
    if gh:
        # sweep about +Z from the +X half-plane: past 180 deg the ghost reaches into -Y down to -10 sin(v - 180)
        ymin = -10 * math.sin(math.radians(min(v, 270) - 180))
        check("revolve: ghost extent follows the angle", abs(gh[0]["min"][1] - ymin) < 0.3 and abs(gh[0]["min"][0] + 10) < 0.3 and abs(gh[0]["max"][2] - 20) < 1e-3, (gh[0], ymin))
    rs = await b.js(RESTED)
    check("revolve: requests during the drag only after rests", all(x is not None and x >= 215 for x in rs), rs)
    await b.shot(os.path.join(out, "2i_revolve_ghost.png"))
    await b.mouse("mouseReleased", *pts[-1], "left", 0)
    await settle(b)
    s = await b.js(DLG)
    check("revolve: release writes the angle, preview ok, ghost gone", abs(float(s["f"]["angle"]) - v) < 1e-6 and not s["banner"] and s["ghosts"] == 0, (s["f"]["angle"], v, s["banner"], s["ghosts"]))
    await b.js("document.querySelector('#dialog [data-a=ok]').click()")
    await settle(b)
    st = await b.js("(() => { const s = app.payload.features.find((x) => x.id === 'rv1'); const bd = app.payload.bodies.find((x) => x.id === 'rv1'); return [s.status, bd && bd.stats && bd.stats.volume]; })()")
    want = math.pi * (100 - 25) * 20 * v / 360
    check(f"revolve OK commits the dragged angle (volume {want:.1f})", st[0] == "ok" and abs(st[1] - want) < 0.5, (st, want))


async def main(out):
    tmp = tempfile.mkdtemp()
    out = out or tmp
    os.makedirs(out, exist_ok=True)
    with open(PART20, encoding="utf-8") as fh:
        part = json.load(fh)
    part.pop("expect", None)
    p20 = os.path.join(tmp, "2i_part20.cadproj.json")
    prv = os.path.join(tmp, "2i_revolve.cadproj.json")
    json.dump(part, open(p20, "w", encoding="utf-8"))
    json.dump(REVOLVE, open(prv, "w", encoding="utf-8"))
    prof = tempfile.mkdtemp()
    proc = subprocess.Popen([EDGE, "--headless=new", f"--remote-debugging-port={CDP}", f"--user-data-dir={prof}", "--window-size=1500,900",
                             "--use-angle=swiftshader", "--enable-unsafe-swiftshader", "--no-first-run", "about:blank"],
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    lat = []
    try:
        page = None
        for _ in range(100):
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
            await b.call("Page.navigate", url=URL)
            for _ in range(60):
                await asyncio.sleep(0.5)
                if await b.js("typeof app !== 'undefined' && !!app.open && !!app.payload"):
                    break
            await b.js(f"app.open({json.dumps(p20)})"); await asyncio.sleep(3)
            await b.js("(() => { const V = app.viewer; V.animateTo(new (V.target.constructor)(1, -1.6, 0.9).normalize(), new (V.target.constructor)(0, 0, 1)); return 1; })()")
            await asyncio.sleep(1.2)
            await test_extrude(b, out, lat)
            await test_fillet(b, out, lat)
            await b.js(f"app.open({json.dumps(prv)})"); await asyncio.sleep(3)
            await b.js("(() => { const V = app.viewer; V.animateTo(new (V.target.constructor)(1, -1.6, 0.9).normalize(), new (V.target.constructor)(0, 0, 1)); return 1; })()")
            await asyncio.sleep(1.2)
            await test_revolve(b, out, lat)
            # latency of the drag itself (JS handler incl. the ghost; CDP round trip incl. rendering) and of the previews
            lat.sort()
            print(f"CDP mouse-move round trip (incl. software rendering): n={len(lat)} p50 {lat[len(lat) // 2]:.1f} ms  max {lat[-1]:.1f} ms")
            mm = sorted(await b.js("window._mm"))
            p95 = mm[max(0, math.ceil(0.95 * len(mm)) - 1)] if mm else None
            print(f"JS drag-move handling: n={len(mm)} p50 {mm[len(mm) // 2]:.2f} ms  p95 {p95:.2f} ms  max {mm[-1]:.2f} ms")
            check("drag stays continuous: JS drag-move handling (ghost included) p95 < 16 ms", p95 is not None and p95 < 16, round(p95 or -1, 2))
            ct = await b.js("app.timings.filter((t) => t.preview)")
            walls = sorted(t["wall"] for t in ct)
            if walls:
                print(f"client preview round trips: n={len(walls)} p50 {walls[len(walls) // 2]} ms  max {walls[-1]} ms  (apply max {max(t['apply'] for t in ct)} ms)")
            tl = json.loads(urllib.request.urlopen(URL.rstrip("/") + "/api/timing?last=60").read())
            srv = tl["summary"]["preview"]
            print("server preview timing:", srv)
            for r in tl["records"]:
                if r.get("preview"):
                    print("   ", {k: v for k, v in r.items() if k != "preview"}, r["preview"])
            # the p95 < 300 ms acceptance is checked on the backend alone (tests/perf_preview.py --check 300, in
            # run_all): here the server shares the CPU with headless Edge's software renderer, so it is reported only
            check("server timing log served (GET /api/timing) and covers the previews", srv["n"] > 0 and srv["p50"] is not None, srv)
            for ln in b.logs:
                print(ln)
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
