"""Browser test for the Extrude tool (roadmap Stage 1 / 1A).

    FORGE_URL=http://127.0.0.1:8901/ FORGE_CDP=9901 .venv/Scripts/python tests/extrude_browser.py [out_dir]

Needs a running CompuCAD server (FORGE_URL) and Edge (helpers from tests/manip_browser.py). Opens a scratch project
from a temp dir and checks, with real CDP mouse / key input:
  - profiles are picked with the mouse; a profile of another coplanar sketch is added as {sketch, sample} and the
    preview / result use both; a profile in another plane is rejected
  - Symmetric shows two opposite arrows bound to one value, Two sides shows distance + distance2 arrows,
    dragging the second arrow changes the distance
  - the taper ring drags the taper; a collapsing taper shows the error banner and disables OK
  - typing a negative distance turns Join into Cut; the Objects field says "Auto (1 body)"; Allow removing shows
  - the auto direction (flip absent) turns a Cut arrow into the body and the cut removes material
  - the value box never covers the arrow shaft / head (iso, top and front views)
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
from manip_browser import EDGE, SCR, Browser  # noqa: E402

URL = os.environ.get("FORGE_URL", "http://127.0.0.1:8765/")
CDP = int(os.environ.get("FORGE_CDP", "9333"))


def rect(sid, x0, y0, x1, y1, plane):
    return {"id": sid, "type": "sketch", "plane": plane,
            "points": {"a": [x0, y0], "b": [x1, y0], "c": [x1, y1], "d": [x0, y1]},
            "entities": [{"id": "l1", "type": "line", "p1": "a", "p2": "b"}, {"id": "l2", "type": "line", "p1": "b", "p2": "c"},
                         {"id": "l3", "type": "line", "p1": "c", "p2": "d"}, {"id": "l4", "type": "line", "p1": "d", "p2": "a"}],
            "constraints": []}


TOP = {"ref": "XY", "offset": "10"}
SK2 = rect("sk2", 5, 5, 15, 15, TOP)
SK2["points"]["cc"] = [30, 15]
SK2["entities"].append({"id": "c1", "type": "circle", "c": "cc", "r": 4})
PROJECT = {
    "format": "cadproj", "version": 1, "name": "1A extrude test", "units": "mm", "material": "PLA", "parameters": {},
    "features": [
        rect("sk1", 0, 0, 40, 30, "XY"),
        {"id": "ex1", "type": "extrude", "sketch": "sk1", "profiles": "auto", "distance": 10, "operation": "new"},
        SK2,
        rect("sk3", 20, 20, 25, 27, TOP),
        rect("sk4", -30, 0, -20, 10, {"ref": "XY", "offset": "30"}),
    ],
    "bodies": {}, "rollback": None,
}
BOX = 12000.0

# volume of the committed model (what OK gives), not of the viewer's before-the-feature display
VOL = """(async () => { const r = await fetch('/api/rebuild', { method: 'POST', headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ project: app.project, have: [...app.viewer.meshCache.keys()] }) });
  const p = await r.json(); const st = p.features.find((s) => s.id === app.dialog.f.id) || {};
  return {vols: p.bodies.map((b) => +b.stats.volume.toFixed(2)), status: st.status, message: st.message || ''}; })()"""
HANDLES = "app.viewer.getHandles()"
# screen point of a handle: linear -> `px` pixels up the arrow from its anchor; angle -> its knob
HPOS = """((key, px) => { const V = app.viewer, w = V.manip.handles.find((h) => h.key === key), r = V.canvas.getBoundingClientRect();
  let p; if (w.kind === 'angle') p = w.knob.getWorldPosition(new w.origin.constructor());
  else { const a = w.anchor(); p = a.clone().addScaledVector(w.dir, px * V._wpp(a)); }
  const s = V.toScreen(p); return [s.x + r.left, s.y + r.top]; })"""
# label rectangle vs arrow segment (anchor .. tip) of the linear handle `key`: does any sample point fall inside?
COVER = """((key) => { const V = app.viewer, w = V.manip.handles.find((h) => h.key === key); V._placeManip();
  const lab = w.label, r = V.canvas.getBoundingClientRect(), lr = lab.getBoundingClientRect(), a = w.anchor(), s = V._wpp(a);
  let hits = 0; for (let px = 0; px <= w.tipPx - 2; px += 4) { const q = V.toScreen(a.clone().addScaledVector(w.dir, px * s));
    const x = q.x + r.left, y = q.y + r.top; if (x >= lr.left - 1 && x <= lr.right + 1 && y >= lr.top - 1 && y <= lr.bottom + 1) hits++; }
  const head = V.toScreen(a.clone().addScaledVector(w.dir, 62 * s)); const el = document.elementFromPoint(head.x + r.left, head.y + r.top);
  return {hits, headFree: el === V.canvas, label: [lr.left, lr.top, lr.width, lr.height]}; })"""

FAILS = []


def check(name, cond, got=None):
    print(("ok    " if cond else "FAIL  ") + name + ("" if got is None else f"   [{got}]"))
    if not cond:
        FAILS.append(name)


async def select(b, value):
    """Choose `value` in the dialog drop-down that offers it (extent / operation) like a user would."""
    await b.js(f"""(() => {{ const el = [...document.querySelectorAll('#dialog select')]
        .find((x) => [...x.options].some((o) => o.value === {json.dumps(value)})); el.value = {json.dumps(value)};
        el.dispatchEvent(new Event('change')); }})()""")
    await asyncio.sleep(2.5)


async def type_field(b, label, text):
    """Focus the expr input of the row labelled `label`, type `text` with real key events, press Enter."""
    await b.js(f"""(() => {{ const row = [...document.querySelectorAll('#dialog .field')].find((r) => r.querySelector('label').textContent === {json.dumps(label)});
        const i = row.querySelector('input'); i.focus(); i.select(); }})()""")
    await b.call("Input.insertText", text=text)
    await b.key("Enter")
    await asyncio.sleep(2.5)


async def row_text(b, label):
    return await b.js(f"""(() => {{ const row = [...document.querySelectorAll('#dialog .field')].find((r) => r.querySelector('label').textContent === {json.dumps(label)});
        return row ? row.textContent.replace(/\\s+/g, ' ').trim() : null; }})()""")


async def view(b, d, up=(0, 0, 1)):
    await b.js(f"(() => {{ const V = app.viewer, T = V.target.constructor; V.setView(new T({d[0]}, {d[1]}, {d[2]}), new T({up[0]}, {up[1]}, {up[2]})); }})()")
    await asyncio.sleep(0.6)
    await b.js("app.viewer.fit()")
    await asyncio.sleep(0.6)


async def test_profiles(b, out):
    await b.js("app.openFeatureDialog('extrude', null, {sketch: 'sk2', profiles: 'auto', distance: '5', operation: 'join'}, {noSwing: true})")
    await asyncio.sleep(2.5)
    await view(b, (1, -1.2, 1.4))
    await b.click(*await b.js(f"{SCR}(10, 10, 10)"))
    await asyncio.sleep(1)
    f = await b.js("app.dialog.f")
    check("clicking a profile selects it", isinstance(f["profiles"], list) and len(f["profiles"]) == 1 and f["sketch"] == "sk2", f["profiles"])
    await b.click(*await b.js(f"{SCR}(22.5, 23.5, 10)"))
    await asyncio.sleep(2.5)
    f = await b.js("app.dialog.f")
    pr = f["profiles"]
    check("a coplanar profile from another sketch is added as {sketch, sample}",
          len(pr) == 2 and pr[1].get("sketch") == "sk3" and "sketch" not in pr[0] and f["sketch"] == "sk2", pr)
    summ = await row_text(b, "Profiles")
    check("the profile box counts two sketches", summ and "2 sketches" in summ, summ)
    v = await b.js(VOL)
    check("result joins both profiles (12000 + 500 + 175)", v["status"] == "ok" and v["vols"] == [BOX + 500 + 175], v)
    pv = await b.js("(() => { const p = app.payload.preview; return p && {op: p.op, tool: !!p.tool, mode: p.mode}; })()")
    check("live preview shows the join tool body", pv and pv["op"] == "join" and pv["tool"], pv)
    await b.shot(os.path.join(out, "1a_multisketch.png"))
    await view(b, (1, -1.2, 0.6))
    await b.click(*await b.js(f"{SCR}(-25, 5, 30)"))
    await asyncio.sleep(1)
    f = await b.js("app.dialog.f")
    toast = await b.js("[...document.querySelectorAll('.toast')].map((t) => t.textContent).join(' | ')")
    check("a profile in another plane is rejected with a toast", len(f["profiles"]) == 2 and "coplanar" in toast, (len(f["profiles"]), toast))


async def test_arrows(b, out):
    await view(b, (1, -1.2, 0.9))
    await select(b, "symmetric")
    hs = await b.js(HANDLES)
    lin = [h for h in hs if h["kind"] == "linear"]
    check("Symmetric shows two arrows + the taper ring", [h["key"] for h in hs] == ["distance", "distance_b", "taper"], [h["key"] for h in hs])
    dirs = await b.js("app.viewer.manip.handles.filter((w) => w.kind === 'linear').map((w) => w.dir.toArray().map((x) => +x.toFixed(3)))")
    check("the symmetric arrows point opposite ways along the normal", dirs == [[0, 0, 1], [0, 0, -1]], dirs)
    check("symmetric arrows sit at half the distance", [h["value"] for h in lin] == [2.5, 2.5], [h["value"] for h in lin])
    lbl = await row_text(b, "Total distance")
    check("Symmetric labels the distance as total", lbl is not None, lbl)
    await b.shot(os.path.join(out, "1a_symmetric_two_arrows.png"))
    p0 = await b.js(f"{HPOS}('distance_b', 40)")
    p1 = await b.js(f"{HPOS}('distance_b', 100)")
    await b.drag(*p0, *p1)
    await asyncio.sleep(2.5)
    d = await b.js("app.dialog.f.distance")
    hs = await b.js(HANDLES)
    check("dragging the lower arrow grows the total distance (both arrows follow)",
          float(d) > 5 and hs[0]["value"] == hs[1]["value"] and abs(hs[0]["value"] * 2 - float(d)) < 1e-6, (d, hs[:2]))
    v = await b.js(VOL)
    check("symmetric preview builds", v["status"] == "ok", v)
    await select(b, "two")
    hs = await b.js(HANDLES)
    check("Two sides shows distance and distance2 arrows", [h["key"] for h in hs][:2] == ["distance", "distance2"], [h["key"] for h in hs])
    await b.shot(os.path.join(out, "1a_two_sides.png"))
    await select(b, "distance")


async def test_taper_and_errors(b, out):
    await b.js("app.dialog.f.distance = '5'; app.dialog.change(true); app.updateManipulator()")
    await asyncio.sleep(2.5)
    await view(b, (0.2, -1, 0.35))
    k0 = await b.js(f"{HPOS}('taper', 0)")
    await b.mouse("mouseMoved", *k0)
    await asyncio.sleep(0.3)
    # drag the knob a little along the ring towards the profile centre
    pts = await b.js("""(() => { const V = app.viewer, w = V.manip.handles.find((h) => h.key === 'taper'), r = V.canvas.getBoundingClientRect(), R = w.R * V._wpp(w.origin);
        const out = []; for (let a = 0; a <= 12; a += 1.5) { const t = a * Math.PI / 180;
          const p = w.origin.clone().addScaledVector(w.u, R * Math.cos(t)).addScaledVector(w.w, R * Math.sin(t)); const s = V.toScreen(p); out.push([s.x + r.left, s.y + r.top]); }
        return out; })()""")
    await b.drag_path(pts)
    await asyncio.sleep(2.5)
    t = await b.js("app.dialog.f.taper")
    v = await b.js(VOL)
    check("dragging the taper ring sets a positive taper", t is not None and 5 <= float(t) <= 15, t)
    check("tapered join is smaller than the straight one", v["status"] == "ok" and v["vols"][0] < BOX + 675, v)
    await b.shot(os.path.join(out, "1a_taper_ring.png"))
    await type_field(b, "Taper angle", "45")
    await type_field(b, "Distance", "30")
    st = await b.js("[document.querySelector('.dlg-status').className, document.querySelector('.dlg-status').textContent, document.querySelector('#dialog [data-a=ok]').disabled]")
    check("collapsing taper shows the error banner and disables OK", "err" in st[0] and "Taper angle too large" in st[1] and st[2], st)
    await b.shot(os.path.join(out, "1a_taper_error.png"))
    await type_field(b, "Taper angle", "0")
    await type_field(b, "Distance", "-3")
    f = await b.js("app.dialog.f")
    op = await b.js("[...document.querySelectorAll('#dialog select')].map((s) => s.value)")
    check("typing a negative distance turns Join into Cut", f["operation"] == "cut" and "cut" in op, (f["operation"], op))
    objs = await row_text(b, "Objects")
    check("Objects (participants) shows Auto (1 body)", objs and "Auto (1 body)" in objs, objs)
    allow = await row_text(b, "Allow removing whole bodies")
    check("Allow removing whole bodies is offered for Cut", allow is not None, allow)
    v = await b.js(VOL)
    check("the cut removes 3 mm deep pockets", v["status"] == "ok" and abs(v["vols"][0] - (BOX - 3 * 135)) < 0.05, v)
    await b.shot(os.path.join(out, "1a_negative_cut.png"))
    await type_field(b, "Distance", "4")
    f = await b.js("app.dialog.f")
    check("a positive distance turns the automatic Cut back into Join", f["operation"] == "join", f["operation"])
    await b.js("app.closeDialog(false)")
    await asyncio.sleep(1.5)


async def test_auto_direction(b, out):
    # a circle on the top face with Cut, Flip unticked: the arrow and the cut go into the block
    await b.js("app.openFeatureDialog('extrude', null, {sketch: 'sk2', profiles: [{sample: [30, 15]}], distance: '5', operation: 'cut'}, {noSwing: true})")
    await asyncio.sleep(3)
    await view(b, (1, -1.2, 0.9))
    await asyncio.sleep(1.5)
    w = await b.js("app.viewer.manip && app.viewer.manip.handles[0].dir.toArray().map((x) => +x.toFixed(3))")
    v = await b.js(VOL)
    st = await b.js("app.payload.features.find((s) => s.id === app.dialog.f.id)")
    check("auto direction: the cut arrow points into the body", w == [0, 0, -1] and st.get("autoFlip") is True, (w, st.get("autoFlip")))
    check("auto direction: the cut removes material", v["status"] == "ok" and v["vols"][0] < BOX - 200, v)
    objs = await row_text(b, "Objects")
    check("Objects summary follows the rebuild status without a re-render", objs and "Auto (1 body)" in objs, objs)
    await b.shot(os.path.join(out, "1a_auto_direction.png"))
    # value box placement: never on the arrow, in several views
    for name, d, up in (("iso", (1, -1.2, 0.9), (0, 0, 1)), ("top", (0, 0, 1), (0, 1, 0)), ("front", (0, -1, 0), (0, 0, 1)),
                        ("below", (-0.6, 0.8, -0.5), (0, 0, 1))):
        await view(b, d, up)
        c = await b.js(f"{COVER}('distance')")
        check(f"value box clear of the arrow ({name} view)", c["hits"] == 0 and c["headFree"], c)
        if name == "top":
            await b.shot(os.path.join(out, "1a_label_top.png"))
    await b.js("app.closeDialog(false)")
    await asyncio.sleep(1)


async def main(out):
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(errors="replace")
    tmp = tempfile.mkdtemp()
    out = out or tmp
    os.makedirs(out, exist_ok=True)
    proj = os.path.join(tmp, "1a_extrude.cadproj.json")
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
            await b.call("Page.navigate", url=URL)
            for _ in range(40):
                await asyncio.sleep(0.5)
                if await b.js("typeof app === 'object' && !!app.open && !!app.payload"):
                    break
            await b.js(f"app.open({json.dumps(proj)})")
            await asyncio.sleep(2.5)
            await test_profiles(b, out)
            await test_arrows(b, out)
            await test_taper_and_errors(b, out)
            await test_auto_direction(b, out)
            for line in b.logs:
                print(line)
            check("no JS exceptions", not b.logs, len(b.logs))
    finally:
        subprocess.run(["taskkill", "/T", "/F", "/PID", str(proc.pid)], capture_output=True)
        proc.kill()
        subprocess.run(["powershell", "-NoProfile", "-Command", "Get-CimInstance Win32_Process -Filter \"Name='msedge.exe'\" | Where-Object { $_.CommandLine -like "
                        f"'*{prof}*' }} | ForEach-Object {{ Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }}"], capture_output=True)
    print(f"screenshots: {out}")
    print("PASSED" if not FAILS else f"FAILED: {len(FAILS)} check(s): " + "; ".join(FAILS))
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main(sys.argv[1] if len(sys.argv) > 1 else None)))
