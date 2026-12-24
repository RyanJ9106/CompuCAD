"""Browser test for the break-away fins in the PRINT panel (web/js/print/fins.js), with real clicks: tick box, status per part, a part
switched off, gap, the drawing (own colour, not pickable, freed), undo without a rebuild, the layout never waiting for the fins, the reason in
the settings list, the check, leaving the tab.
    .venv/Scripts/python tests/fins_browser.py [out_dir] [--port N]
Starts its own server (tests/slicing_server.py: made-up presets, stand-in slicer, temp folders) and headless Edge (FORGE_CDP).
"""
import asyncio
import json
import os
import subprocess
import sys
import tempfile
import time
import urllib.request

PORT = int(sys.argv[sys.argv.index("--port") + 1]) if "--port" in sys.argv else 9318
os.environ["FORGE_URL"] = f"http://127.0.0.1:{PORT}/"
os.environ.setdefault("FORGE_CDP", str(PORT + 1000))
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import websockets  # noqa: E402
from manip_browser import CDP, EDGE, URL, Browser  # noqa: E402


def box(i, size, pos, op="new", **kw):
    return {"id": i, "type": "box", "size": size, "position": pos, "centered": False, "operation": op, **kw}


PROJECT = {"format": "cadproj", "version": 1, "name": "fins ui", "units": "mm", "material": "PLA", "parameters": {},
           "features": [box("shelf", [10, 40, "h"], [0, 0, 0]), box("top", [45, 40, 4], [0, 0, "h - 4"], "join", targets=["shelf"]),
                        box("wall", [100, 2, 80], [0, 80, 0]), box("block", [20, 20, 20], [80, 0, 0]),
                        box("hollow", [40, 40, 30], [120, 0, 0]), box("void", [30, 30, 15], [125, 5, 8], "cut", targets=["hollow"])],
           "bodies": {"shelf": {"name": "Shelf"}, "wall": {"name": "Divider"}, "block": {"name": "Block"}, "hollow": {"name": "Hollow"}}, "rollback": None}
PROJECT["parameters"] = {"h": {"expr": "24", "comment": ""}}
FAILS = []
STATE = """(() => { const P = app.print, F = P.fins, V = app.viewer, box = document.querySelector('#print-panel .fn-box');
  return { on: F.on, loading: F.loading, meshes: F.group ? F.group.children.length : 0, inScene: !!(F.group && F.group.parent),
    text: box ? box.querySelector('.fn-status').textContent : '', rows: [...document.querySelectorAll('#print-panel .fn-part')].map((e) => e.textContent.trim()),
    note: box && box.querySelector('.fn-note') ? box.querySelector('.fn-note').textContent : '', stored: (app.project.print || {}).fins || null, undo: app.undoStack.length,
    rebuilds: window.__calls.filter((u) => u.includes('/api/rebuild')).length, geos: V.renderer.info.memory.geometries }; })()"""


def check(name, cond, got=None):
    print(("ok    " if cond else "FAIL  ") + name + ("" if cond or got is None else f"   [{json.dumps(got)[:600]}]"), flush=True)
    if not cond:
        FAILS.append(name)


async def click(b, sel, k=0):
    p = await b.js(f"""(() => {{ const e = document.querySelectorAll({json.dumps(sel)})[{k}]; if (!e) return null; e.scrollIntoView({{block: 'center'}});
      const r = e.getBoundingClientRect(); return [r.left + Math.min(r.width / 2, 60), r.top + r.height / 2]; }})()""")
    if not p:
        check(f"element {sel} exists", False)
        return
    await b.click(*p)


async def settled(b, limit=40):
    """The fins of the last change are there (or off)."""
    await asyncio.sleep(0.4)
    for _ in range(int(limit / 0.2)):
        if await b.js("!app.print.fins.loading && !app.print._busy && !app.print.auto.loading && app.print.fins.drawn === app.print.fins.key()"):
            break
        await asyncio.sleep(0.2)
    await asyncio.sleep(0.3)
    return await b.js(STATE)


async def run(b, out, control):
    await click(b, '.tab[data-tab="print"]')
    s0 = await settled(b)
    check("fins are off by default, nothing drawn or asked for", not s0["on"] and s0["meshes"] == 0 and not await b.js("window.__calls.some((u) => u.includes('/print/fins'))"), s0)

    # the layout is there while the fins are still being worked out
    await b.js("window.__slow = 1500; 1")
    await click(b, '#print-panel [data-fin="on"]')
    await asyncio.sleep(0.9)
    w = await b.js("""({busy: document.querySelector('#print-panel .as-reason') && document.querySelector('#print-panel').textContent.includes('Working out the fins'),
      drawn: [...app.viewer.bodies.values()].filter((x) => x.mesh.visible && !x.mesh.matrixAutoUpdate).length, meshes: app.print.fins.group ? 1 : 0})""")
    check("the parts stay on the bed while the fins are worked out", w["busy"] and w["drawn"] == 4 and w["meshes"] == 0, w)
    await b.js("window.__slow = 0; 1")
    s = await settled(b)
    check("ticked: stored, one undo step, no rebuild", s["stored"] == {"on": True} and s["undo"] == s0["undo"] + 1 and s["rebuilds"] == s0["rebuilds"], s)
    check("status: number and weight", s["text"].startswith("8 fins, ") and s["text"].endswith(" g"), s["text"])
    rows = " | ".join(s["rows"])
    check("one line per part that has something to say", len(s["rows"]) == 3 and "Shelf" in rows and "4 fins, " in rows and "Divider" in rows
          and "side fins keep this tall, thin part from swaying" in rows and "Keeps slicer supports" in rows and "Block" not in rows, s["rows"])
    check("without automatic settings it says what to do in the slicer", "supports" in s["note"], s["note"])
    check("fins drawn for two parts, in the scene", s["meshes"] == 2 and s["inScene"], s)
    col = await b.js("[...new Set(app.print.fins.group.children.map((m) => m.material.color.getHex()))]")
    own = await b.js("[...app.viewer.bodies.values()].map((x) => x.mesh.material.color.getHex())")
    check("in a colour of their own", len(col) == 1 and col[0] not in own, [col, own])
    z = await b.js("app.print.fins.group.children.map((m) => { m.geometry.computeBoundingBox(); return m.geometry.boundingBox.min.z; })")
    check("fins stand on the bed", all(abs(v) < 1e-4 for v in z), z)
    await b.shot(os.path.join(out, "fins_on.png"))
    # a click on a fin: it is not there for picking
    p = await b.js("""(() => { const V = app.viewer, r = V.canvas.getBoundingClientRect(), g = app.print.fins.group.children.find((m) => m.geometry.boundingBox.max.z > 60).geometry, a = g.attributes.position, box = g.boundingBox;
      let best = null; for (let i = 0; i < a.count; i++) if (a.getZ(i) < 2 && (!best || a.getY(i) < best.y)) best = new V.target.constructor(a.getX(i), a.getY(i), 0.1);
      const s = V.toScreen(best); return [s.x + r.left, s.y + r.top]; })()""")
    await b.click(*p)
    await asyncio.sleep(0.4)
    check("a fin can't be picked", await b.js("app.selection.length") == 0 and await b.js("app.print.fins.group.children.every((m) => { const hits = []; m.raycast({}, hits); return !hits.length; })"))
    f0 = await b.js("app.viewer._frames")
    await asyncio.sleep(1.5)
    check("nothing is drawn while idle", await b.js("app.viewer._frames") - f0 <= 1, await b.js("app.viewer._frames") - f0)

    # one part off, undo, redo
    k = await b.js("[...document.querySelectorAll('#print-panel [data-fin=part]')].findIndex((e) => e.dataset.id === 'shelf')")
    await click(b, '#print-panel [data-fin="part"]', k)
    s = await settled(b)
    check("a part switched off keeps slicer supports", s["stored"] == {"on": True, "bodies": {"shelf": False}} and s["meshes"] == 1 and any("No fins: slicer supports" in r for r in s["rows"]), s)
    await b.js("app.undo(); 1")
    s = await settled(b)
    check("undo: back, without a rebuild", s["stored"] == {"on": True} and s["meshes"] == 2 and s["rebuilds"] == s0["rebuilds"], s)
    await b.js("app.redo(); 1")
    s = await settled(b)
    check("redo", s["meshes"] == 1, s)
    await b.js("app.undo(); 1")
    await settled(b)

    # gap
    top = "Math.max(...app.print.fins.group.children.map((m) => { m.geometry.computeBoundingBox(); return m.geometry.boundingBox.max.z; }).filter((z) => z < 30))"
    a = await b.js(top)
    await b.js("(() => { const e = document.querySelector('#print-panel [data-fin=gap]'); e.value = '2'; e.dispatchEvent(new Event('change')); })()")
    s = await settled(b)
    c = await b.js(top)
    check("gap of two layers: the fins end one layer lower", s["stored"].get("gap") == 2 and abs(a - 19.8) < 1e-3 and abs(c - 19.6) < 1e-3, [a, c, s["stored"]])
    await b.js("app.undo(); 1")
    await settled(b)

    # turned part, changed parameter
    await b.js("app.print.orient('rotate', ['shelf'], {axis: 'X', angle: 180}); 1")
    await asyncio.sleep(1)
    s = await settled(b)
    check("turned over: that part needs none any more", s["meshes"] == 1 and not any("Shelf" in r for r in s["rows"]), s)
    await b.js("app.undo(); 1")
    await asyncio.sleep(2)
    await settled(b)
    await b.js("app.pushUndo(); app.project.parameters.h.expr = '34'; app.rebuild(); 1")
    await asyncio.sleep(3)
    s = await settled(b)
    c = await b.js("Math.max(...app.print.fins.group.children.map((m) => { m.geometry.computeBoundingBox(); return m.geometry.boundingBox.max.z; }).filter((z) => z < 40))")
    check("a changed parameter: the fins follow", abs(c - 29.8) < 1e-3, c)

    # memory
    g = []
    for _ in range(4):
        await b.js("app.print.refresh(); 1")
        g.append((await settled(b))["geos"])
    check("drawing them again and again leaves nothing behind", max(g) - min(g) == 0, g)

    # check
    await click(b, '#print-panel [data-g="check"]')
    await asyncio.sleep(3)
    iss = await b.js("app.print.check.issues.map((i) => [i.body, i.kind, i.severity, i.message])")
    check("check: held is an info, the cavity stays a warning", any(i[0] == "shelf" and i[2] == "info" and "break-away fins" in i[3] for i in iss)
          and any(i[0] == "hollow" and i[1] == "overhang" and i[2] == "warning" for i in iss), iss)

    # automatic settings: the reason, the estimate goes out of date
    control(realRules=True)
    await click(b, '#print-panel [data-as="auto"]')
    s = await settled(b)
    t = await b.js("document.querySelector('#print-panel .as-list') ? document.querySelector('#print-panel .as-list').textContent : ''")
    check("settings list: fins instead of supports", "break-away fins hold the overhangs instead of supports" in t, t[:400])
    check("no hint about the slicer any more", s["note"] == "", s["note"])
    await click(b, '#print-panel [data-as="estimate"]')
    for _ in range(60):
        await asyncio.sleep(0.5)
        if await b.js("!!document.querySelector('#print-panel .as-result')"):
            break
    check("estimate works with fins", await b.js("!!document.querySelector('#print-panel .as-result:not(.stale)')"), await b.js("document.querySelector('#print-panel .as-est').textContent"))
    await b.shot(os.path.join(out, "fins_settings.png"))
    await click(b, '#print-panel [data-fin="on"]')
    s = await settled(b)
    check("unticked: nothing left in the project or the view, the estimate is out of date", s["stored"] is None and s["meshes"] == 0 and
          await b.js("!!document.querySelector('#print-panel .as-result.stale')"), s)
    await b.js("app.undo(); 1")
    s = await settled(b)
    check("undo brings them back", s["meshes"] == 2, s)

    # leaving the tab while they are being worked out, and with them on screen
    await click(b, '.tab[data-tab="solid"]')
    await asyncio.sleep(1)
    check("SOLID tab: no fins", await b.js("!app.print.fins.group"))
    await b.js("window.__slow = 1200; 1")
    await click(b, '.tab[data-tab="print"]')
    await asyncio.sleep(0.6)
    await click(b, '.tab[data-tab="solid"]')
    await asyncio.sleep(2.5)
    check("a late answer after leaving draws nothing", await b.js("!app.print.fins.group && !app.viewer.printMats"))
    errs = await b.js("JSON.stringify(window.__errs)")
    check("no JS exceptions", errs == "[]" and not b.logs, [errs, b.logs])


async def main(out):
    tmp = tempfile.mkdtemp(prefix="fins_ui_")
    out = out or tmp
    os.makedirs(out, exist_ok=True)
    folder = os.path.join(tmp, "server")
    os.makedirs(folder)

    def control(**kw):
        with open(os.path.join(folder, "control.json"), "w", encoding="utf-8") as fh:
            json.dump(kw, fh)
    control()
    proj = os.path.join(tmp, "fins_ui.cadproj.json")
    with open(proj, "w", encoding="utf-8") as fh:
        json.dump(PROJECT, fh)
    srv = subprocess.Popen([sys.executable, os.path.join(HERE, "slicing_server.py"), folder, str(PORT)], stdout=open(os.path.join(tmp, "server.log"), "wb"), stderr=subprocess.STDOUT)
    edge = None
    try:
        for _ in range(240):
            try:
                urllib.request.urlopen(URL, timeout=2)
                break
            except Exception:  # noqa: BLE001
                time.sleep(0.5)
        edge = subprocess.Popen([EDGE, "--headless=new", f"--remote-debugging-port={CDP}", f"--user-data-dir={os.path.join(tmp, 'edge')}", "--window-size=1500,900",
                                 "--use-angle=swiftshader", "--enable-unsafe-swiftshader", "--no-first-run", "about:blank"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        page = None
        for _ in range(100):
            try:
                page = next(t for t in json.loads(urllib.request.urlopen(f"http://127.0.0.1:{CDP}/json").read()) if t["type"] == "page")
                break
            except Exception:  # noqa: BLE001
                time.sleep(0.2)
        async with websockets.connect(page["webSocketDebuggerUrl"], max_size=50_000_000) as ws:
            b = Browser(ws)
            asyncio.create_task(b.reader())
            await b.call("Runtime.enable")
            await b.call("Page.enable")
            await b.call("Emulation.setDeviceMetricsOverride", width=1500, height=1000, deviceScaleFactor=1, mobile=False)
            await b.call("Page.addScriptToEvaluateOnNewDocument", source="""window.__calls = []; window.__slow = 0; window.__errs = [];
              window.addEventListener('error', (e) => window.__errs.push(String(e.message))); window.addEventListener('unhandledrejection', (e) => window.__errs.push(String(e.reason)));
              const f0 = window.fetch; window.fetch = async (...a) => { const u = String(a[0].url || a[0]); window.__calls.push(u); if (u.includes('/api/print/fins') && window.__slow) await new Promise((r) => setTimeout(r, window.__slow)); return f0(...a); };""")
            await b.call("Page.navigate", url=URL)
            for _ in range(120):
                await asyncio.sleep(0.5)
                if await b.js("typeof window.app === 'object' && !!window.app && typeof window.app.open === 'function'"):
                    break
            if b.logs:
                print(b.logs)
            await b.js(f"app.open({json.dumps(proj)})")
            for _ in range(60):
                await asyncio.sleep(0.5)
                if await b.js("!!app.payload && app.payload.bodies.length === 4"):
                    break
            await asyncio.sleep(1)
            await run(b, out, control)
    finally:
        for p in (edge, srv):
            if p is not None:
                subprocess.run(["taskkill", "/F", "/T", "/PID", str(p.pid)], capture_output=True)
    print("PASSED" if not FAILS else f"FAILED: {len(FAILS)} check(s)")
    return 1 if FAILS else 0


if __name__ == "__main__":
    args = [a for i, a in enumerate(sys.argv[1:], 1) if a != "--port" and sys.argv[i - 1] != "--port"]
    sys.exit(asyncio.run(main(args[0] if args else None)))
