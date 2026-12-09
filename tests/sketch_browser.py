"""Browser test for the sketcher (web/js/sketcher.js + web/js/sketcher/*.js) driven with real mouse / key input:
line chain with origin / H / V inference, typed rectangle and circle, dimension tool with a typed value, drag of an
under-constrained point, trim, delete, box selection (when present), finish sketch.
    FORGE_URL=http://127.0.0.1:9111/ FORGE_CDP=10111 .venv/Scripts/python tests/sketch_browser.py [out_dir]
Needs a running CompuCAD server (FORGE_URL) and Edge. Opens a scratch project in a temp dir (the user's projects are
not touched). Exit code 0 when every check passes. Stage 4 packages add their checks here (one async function each,
listed in TESTS).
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
from manip_browser import CDP, EDGE, URL, Browser  # noqa: E402

PROJECT = {"format": "cadproj", "version": 1, "name": "sketch ui test", "units": "mm", "material": "PLA",
           "parameters": {"w": {"expr": "24"}}, "features": [], "bodies": {}, "rollback": None}
FAILS = []
# page coordinates of a sketch (u, v) point
UV = """((u, v) => { const s = app.sketcher.screenOf(u, v), r = app.viewer.canvas.getBoundingClientRect(); return [s.x + r.left, s.y + r.top]; })"""
SK = "JSON.parse(JSON.stringify(app.sketchFeature))"
VK = {"Enter": 13, "Escape": 27, "Tab": 9, "Delete": 46, "Backspace": 8}


def check(name, cond, got=None):
    print(("ok    " if cond else "FAIL  ") + name + ("" if got is None else f"   [{json.dumps(got)[:400]}]"))
    if not cond:
        FAILS.append(name)


async def uv(b, u, v):
    return await b.js(f"{UV}({u}, {v})")


async def click_uv(b, u, v, wait=0.35):
    await b.click(*await uv(b, u, v))
    await asyncio.sleep(wait)


async def move_uv(b, u, v):
    await b.mouse("mouseMoved", *await uv(b, u, v))
    await asyncio.sleep(0.15)


async def press(b, k, mods=0):
    """A key: named (Enter, Escape, Tab, Delete) or one character."""
    if k in ("Enter", "Escape", "Tab"):
        await b.key(k, mods)
        return
    if k in VK:
        await b.call("Input.dispatchKeyEvent", type="keyDown", key=k, code=k, modifiers=mods, windowsVirtualKeyCode=VK[k])
        await b.call("Input.dispatchKeyEvent", type="keyUp", key=k, code=k, modifiers=mods, windowsVirtualKeyCode=VK[k])
        await asyncio.sleep(0.15)
        return
    await b.call("Input.dispatchKeyEvent", type="keyDown", key=k, text=k, unmodifiedText=k, modifiers=mods,
                 windowsVirtualKeyCode=ord(k.upper()) if k.isalnum() else 0)
    await b.call("Input.dispatchKeyEvent", type="keyUp", key=k, modifiers=mods)
    await asyncio.sleep(0.08)


async def typ(b, text):
    """Type text: the first character goes through keydown (opens the sketcher's type-in box), the rest is inserted
    into the focused box once it has focus."""
    await press(b, text[0])
    await asyncio.sleep(0.25)
    if len(text) > 1:
        await b.call("Input.insertText", text=text[1:])
        await asyncio.sleep(0.1)


async def settle(b, t=0.8):
    """Wait for the in-flight solve to finish."""
    for _ in range(40):
        if not await b.js("!!app.sketcher._inflight"):
            break
        await asyncio.sleep(0.1)
    await asyncio.sleep(t)


def cons(sk, t):
    return [c for c in sk["constraints"] if c["type"] == t]


async def new_sketch(b):
    await b.js("app.createSketchOn('XY'); 1")
    await asyncio.sleep(2.5)
    await settle(b)


async def t_line_chain(b, out):
    await b.js("app.sketcher.setTool('line'); 1")
    await click_uv(b, 0, 0)
    await click_uv(b, 30, 0)
    await click_uv(b, 30, 20)
    await press(b, "Escape")
    await settle(b)
    sk = await b.js(SK)
    lines = [e for e in sk["entities"] if e["type"] == "line"]
    check("line chain: two lines sharing a point", len(lines) == 2 and lines[0]["p2"] == lines[1]["p1"], lines)
    check("line chain: start snapped to the origin (coincident to O)", any(c.get("b") == "O" or c.get("a") == "O" for c in cons(sk, "coincident")), cons(sk, "coincident"))
    # the first line ends on the sketch X axis: point-on-axis or horizontal both hold it level
    h_ok = [c["e"] for c in cons(sk, "horizontal")] == [lines[0]["id"]] or any(
        c["p"] == lines[0]["p2"] and c["e"] == "XAXIS" for c in cons(sk, "pointOnLine"))
    check("line chain: first line held horizontal, second vertical",
          h_ok and [c["e"] for c in cons(sk, "vertical")] == [lines[1]["id"]],
          [c for c in sk["constraints"] if c["type"] in ("horizontal", "vertical", "pointOnLine")])
    await b.shot(os.path.join(out, "sk_line.png"))
    return lines


async def t_dimension(b, out, lines):
    l1 = lines[0]["id"]
    await b.js("app.sketcher.setTool('dimension'); 1")
    await click_uv(b, 15, 0)            # the horizontal line
    await click_uv(b, 15, -8, 0.6)      # place the dimension below it -> type-in box opens with the current value
    vis = await b.js("!document.getElementById('typein').classList.contains('hidden')")
    check("dimension: type-in box opens after placing", vis)
    await b.js("(() => { const i = document.getElementById('typein-input'); i.value = 'w + 16'; return 1; })()")
    await press(b, "Enter")
    await b.js("app.sketcher.cancelTool(); 1")
    await settle(b)
    sk = await b.js(SK)
    d = [c for c in cons(sk, "length") if c["e"] == l1] or [c for c in sk["constraints"] if c["type"] in ("distance", "hdistance")]
    check("dimension: expression kept on the constraint", bool(d) and d[0]["value"] == "w + 16", d)
    p = sk["points"][lines[0]["p2"]]
    check("dimension: solved, line is 40 long", abs(p[0] - 40) < 1e-3 and abs(p[1]) < 1e-3, p)


async def t_drag(b, out, lines):
    sk = await b.js(SK)
    pid = lines[1]["p2"]                 # free end of the vertical line
    p0 = sk["points"][pid]
    a = await uv(b, p0[0], p0[1])
    c = await uv(b, p0[0] + 12, p0[1] + 9)
    await b.drag(a[0], a[1], c[0], c[1], n=10)
    await settle(b)
    sk = await b.js(SK)
    p1 = sk["points"][pid]
    check("drag: free end moved up, stays vertical above its start (x fixed by V + length)", abs(p1[0] - 40) < 1e-3 and p1[1] > p0[1] + 3, [p0, p1])


async def t_rect_typed(b, out):
    await b.js("app.sketcher.setTool('rect'); 1")
    await click_uv(b, -40, -30)
    await move_uv(b, -25, -20)
    await typ(b, "20,10")
    await press(b, "Enter")
    await settle(b)
    sk = await b.js(SK)
    vals = sorted(c["value"] for c in cons(sk, "length"))
    check("typed rectangle: 4 more lines and dims 20 / 10", "20" in vals and "10" in vals and sum(e["type"] == "line" for e in sk["entities"]) == 6, vals)
    await b.js("app.sketcher.cancelTool(); 1")


async def t_circle_typed(b, out):
    await b.js("app.sketcher.setTool('circle'); 1")
    await click_uv(b, -20, 25)
    await move_uv(b, -14, 25)
    await typ(b, "10")
    await press(b, "Enter")
    await settle(b)
    sk = await b.js(SK)
    circ = [e for e in sk["entities"] if e["type"] == "circle"]
    check("typed circle: r = 5 with a diameter dimension", len(circ) == 1 and abs(circ[0]["r"] - 5) < 1e-6 and cons(sk, "diameter"), circ)
    await b.js("app.sketcher.cancelTool(); 1")
    return circ[0]["id"] if circ else None


async def t_trim(b, out):
    # a free line through the circle, then trim the part inside it
    await b.js("app.sketcher.setTool('line'); 1")
    await click_uv(b, -32, 28)
    await click_uv(b, -8, 28)
    await press(b, "Escape")
    await settle(b)
    n0 = len((await b.js(SK))["entities"])
    await b.js("app.sketcher.setTool('trim'); 1")
    await click_uv(b, -20, 28)
    await settle(b)
    await b.js("app.sketcher.cancelTool(); 1")
    sk = await b.js(SK)
    segs = [e for e in sk["entities"] if e["type"] == "line" and min(sk["points"][e["p1"]][1], sk["points"][e["p2"]][1]) > 27.5]
    check("trim: the middle of the crossing line is removed (two pieces left)", len(segs) == 2 and len(sk["entities"]) == n0 + 1, [len(segs), n0, len(sk["entities"])])
    return segs


async def t_delete(b, out, segs):
    if not segs:
        return
    sid = segs[0]["id"]
    sk = await b.js(SK)
    e = next(x for x in sk["entities"] if x["id"] == sid)
    a, c = sk["points"][e["p1"]], sk["points"][e["p2"]]
    await click_uv(b, (a[0] + c[0]) / 2, (a[1] + c[1]) / 2)
    sel = await b.js("app.sketcher.sel.map((s) => s.id)")
    check("select: clicking a line selects it", sel == [sid], sel)
    await press(b, "Delete")
    await settle(b)
    sk = await b.js(SK)
    check("delete: the selected line is gone", all(x["id"] != sid for x in sk["entities"]))


async def t_finish(b, out):
    await b.shot(os.path.join(out, "sk_final.png"))
    await b.js("app.finishSketch(); 1")
    await asyncio.sleep(3)
    st = await b.js("(() => { const f = app.project.features.find((x) => x.type === 'sketch'); const s = app.payload.features.find((x) => x.id === f.id); return [f.id, s && s.status, app.sketcher.active, f.entities.length]; })()")
    check("finish: sketch saved and builds ok, sketcher closed", st[1] in ("ok", "warning") and not st[2] and st[3] >= 8, st)
    errs = await b.js("JSON.stringify(window.__errs || [])")
    check("no JS exceptions", errs == "[]", errs)


async def run(b, out):
    await new_sketch(b)
    check("sketch mode active", await b.js("app.sketcher.active && app.tab === 'sketch'"))
    lines = await t_line_chain(b, out)
    if len(lines) == 2:
        await t_dimension(b, out, lines)
        await t_drag(b, out, lines)
    await t_rect_typed(b, out)
    await t_circle_typed(b, out)
    segs = await t_trim(b, out)
    await t_delete(b, out, segs)
    await t_finish(b, out)


async def main(out):
    tmp = tempfile.mkdtemp()
    out = out or tmp
    os.makedirs(out, exist_ok=True)
    proj = os.path.join(tmp, "sketch_ui.cadproj.json")
    with open(proj, "w", encoding="utf-8") as fh:
        json.dump(PROJECT, fh)
    prof = tempfile.mkdtemp()
    proc = subprocess.Popen([EDGE, "--headless=new", f"--remote-debugging-port={CDP}", f"--user-data-dir={prof}", "--window-size=1500,900",
                             "--use-angle=swiftshader", "--enable-unsafe-swiftshader", "--no-first-run", "about:blank"],
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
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
            await b.call("Emulation.setDeviceMetricsOverride", width=1500, height=900, deviceScaleFactor=1, mobile=False)
            await b.call("Page.navigate", url=URL)
            await asyncio.sleep(2)
            for _ in range(120):
                if await b.js("typeof window.app === 'object' && !!window.app && typeof window.app.open === 'function'"):
                    break
                await asyncio.sleep(0.5)
            await b.js("window.__errs = []; window.addEventListener('error', (e) => window.__errs.push(String(e.message)));"
                       " window.addEventListener('unhandledrejection', (e) => window.__errs.push(String(e.reason))); 1")
            await b.js(f"app.open({json.dumps(proj)})")
            await asyncio.sleep(4)
            await run(b, out)
    finally:
        subprocess.run(["taskkill", "/F", "/T", "/PID", str(proc.pid)], capture_output=True)
    print("PASSED" if not FAILS else f"FAILED: {len(FAILS)} check(s)")
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main(sys.argv[1] if len(sys.argv) > 1 else None)))
