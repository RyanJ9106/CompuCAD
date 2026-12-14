"""Browser test for drawing annotations (Stage 6B, web/js/drawing/dims.js): with real mouse picks on the sheet place a
horizontal, a diameter, a radius and an angle dimension, edit a dimension's tolerance, add a hole callout and a note,
change a parameter (values follow, nothing orphaned), orphan a dimension (hole suppressed) and reattach it, export PDF.
    FORGE_URL=http://127.0.0.1:9212/ FORGE_CDP=9312 .venv/Scripts/python tests/drawing_dims_browser.py [out_dir]
Needs a running CompuCAD server (FORGE_URL) and Edge. Opens a scratch copy of tests/drawing_bracket.cadproj.json (with a
front / right / top drawing) in a temp dir. Exit code 0 when every check passes.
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

HERE = os.path.dirname(os.path.abspath(__file__))
FAILS = []
try:
    sys.stdout.reconfigure(errors="replace")
except Exception:  # noqa: BLE001
    pass
SCR = """((x, y) => { const s = document.querySelector('#dw-svg'); const H = app.drawing.sheetSize()[1];
  const pt = s.createSVGPoint(); pt.x = x; pt.y = H - y; const q = pt.matrixTransform(s.getScreenCTM()); return [q.x, q.y]; })"""
# a projected line of a view by its names: {p, g}
LINE = """((vid, names, round) => { const r = app.drawing.res[vid]; if (!r) return null;
  for (const k of ['visible', 'hidden']) for (const ln of r[k] || []) {
    const nm = [...(ln.ft || []), ...(ln.tag ? [ln.tag] : [])];
    const isR = !!(ln.g && (ln.g.t === 'circle' || ln.g.t === 'arc'));
    if (isR === !!round && names.every((n) => nm.some((x) => x === n || x.startsWith(n)))) return { p: ln.p, g: ln.g };
  } return null; })"""
ANN = """(() => { const D = app.drawing; const a = D.ann || { annotations: {}, auto: [] };
  return { list: D.annotations().map((x) => ({ id: x.id, kind: x.kind, type: x.type || null, view: x.view, off: x.off || null, at: x.at || null, tol: x.tol || null })),
    res: Object.fromEntries(Object.entries(a.annotations).map(([k, v]) => [k, { status: v.status, value: v.value, text: v.text, msg: v.msg || null, lines: v.lines || null }])),
    auto: (a.auto || []).length, tool: D.tool, rebuilds: (app.timings || []).length, undo: app.undoStack.length,
    orphSvg: document.querySelectorAll('#dw-svg g.dann.orph').length }; })()"""


def check(name, cond, got=None):
    print(("ok    " if cond else "FAIL  ") + name + ("" if got is None else f"   [{json.dumps(got, ensure_ascii=True)[:400]}]"))
    if not cond:
        FAILS.append(name)


async def wait_idle(b, t=30):
    for _ in range(int(t / 0.25)):
        if await b.js("app.drawing.busy.size === 0 && !app._rbBusy && !app.drawing._pvBusy"):
            await asyncio.sleep(0.5)
            return True
        await asyncio.sleep(0.25)
    return False


async def scr(b, x, y):
    return await b.js(f"({SCR})({x}, {y})")


async def line(b, vid, names, rnd=False):
    return await b.js(f"({LINE})({json.dumps(vid)}, {json.dumps(names)}, {json.dumps(rnd)})")


async def along(b, vid, names, t=0.4):
    ln = await line(b, vid, names)
    a, e = ln["p"][0], ln["p"][-1]
    return await scr(b, a[0] + (e[0] - a[0]) * t, a[1] + (e[1] - a[1]) * t)


async def move_to(b, p, q, n=10):
    for k in range(1, n + 1):
        await b.mouse("mouseMoved", p[0] + (q[0] - p[0]) * k / n, p[1] + (q[1] - p[1]) * k / n)
        await asyncio.sleep(0.04)
    await asyncio.sleep(0.4)


async def tool(b, name):
    p = await b.js(f"""(() => {{ const e = document.querySelector('.tbtn[data-tool="{name}"]'); if (!e) return null; const r = e.getBoundingClientRect(); return [r.left + r.width / 2, r.top + r.height / 2]; }})()""")
    if p is None:   # in a ▾ menu: run the command directly
        await b.js(f"app.runTool ? app.runTool('{name}') : app.drawing.run('{name}'); 1")
    else:
        await b.click(*p)
    await asyncio.sleep(0.3)


async def new_ids(b, before):
    st = await b.js(ANN)
    return [a for a in st["list"] if a["id"] not in before], st


async def right_click(b, x, y):
    await b.mouse("mouseMoved", x, y)
    await asyncio.sleep(0.1)
    await b.mouse("mousePressed", x, y, button="right", buttons=2)
    await b.mouse("mouseReleased", x, y, button="right", buttons=0)
    await asyncio.sleep(0.4)


async def menu(b, prefix):
    return await b.js(f"""(() => {{ const e = [...document.querySelectorAll('#ctx-menu button')].find((x) => x.offsetParent && x.textContent.startsWith({json.dumps(prefix)}));
      if (!e) return false; e.click(); return true; }})()""")


async def label_px(b, aid):
    """Client px of the middle of an annotation's text."""
    return await b.js(f"""(() => {{ const g = document.querySelector('#dw-svg g.dann[data-aid="{aid}"] text'); if (!g) return null;
      const r = g.getBoundingClientRect(); return [r.left + r.width / 2, r.top + r.height / 2]; }})()""")


async def run(b, out):
    await b.js("app.setTab('drawing'); 1")
    await asyncio.sleep(1.5)
    await wait_idle(b)
    st = await b.js(ANN)
    check("drawing open: views + automatic centre marks, no annotations yet", st["auto"] >= 3 and not st["list"], st)
    rb0 = st["rebuilds"]
    await b.shot(os.path.join(out, "dims_0_start.png"))
    ids = set()

    # ---------------------------------------------------------------- horizontal: left edge, right edge, above
    await tool(b, "drawing_dim")
    check("Dimension tool active", (await b.js(ANN))["tool"] == "dim")
    p1 = await along(b, "v1", ["ex1/start", "ex1/side/l6"], 0.3)
    await b.click(*p1)
    p2 = await along(b, "v1", ["ex1/side/l6", "ex1/end"], 0.3)
    await b.click(*p2)
    bb = await b.js("app.drawing.res.v1.bbox")
    q = await scr(b, (bb[0] + bb[2]) / 2 + 10, bb[3] + 10)
    await move_to(b, p2, q)
    pv = await b.js("app.drawing.annPv && app.drawing.annPv.text")
    check("preview follows the cursor before placing (label '60')", pv == "60", pv)
    await b.shot(os.path.join(out, "dims_1_preview.png"))
    await b.click(*q)
    await wait_idle(b)
    new, st = await new_ids(b, ids)
    ok = len(new) == 1 and new[0]["type"] == "linear"
    w_id = new[0]["id"] if new else None
    check("horizontal dimension placed with real picks = 60", ok and st["res"][w_id]["value"] == 60 and st["res"][w_id]["text"] == "60", [new, st["res"]])
    check("placed label stored associatively (off, no at)", ok and new[0]["off"] and not new[0]["at"], new)
    ids |= {a["id"] for a in new}

    # ---------------------------------------------------------------- diameter of the flange hole
    c = await line(b, "v1", ["ex3/side/h3"], True)
    g = c["g"]
    p = await scr(b, g["c"][0] + g["r"] * 0.7071, g["c"][1] + g["r"] * 0.7071)
    await b.click(*p)
    q = await scr(b, g["c"][0] + g["r"] + 22, g["c"][1] + g["r"] + 14)
    await move_to(b, p, q)
    await b.click(*q)
    await wait_idle(b)
    new, st = await new_ids(b, ids)
    check("diameter dimension on the hole = Ø8", len(new) == 1 and new[0]["type"] == "diameter" and st["res"][new[0]["id"]]["text"] == "Ø8", [new, st["res"]])
    d_id = new[0]["id"] if new else None
    ids |= {a["id"] for a in new}

    # ---------------------------------------------------------------- radius of the fillet (right view)
    arc = await line(b, "v2", ["fl1/"], True)
    g = arc["g"]
    import math
    am = math.radians(g["a0"] + ((g["a1"] - g["a0"]) % 360) / 2)
    p = await scr(b, g["c"][0] + g["r"] * math.cos(am), g["c"][1] + g["r"] * math.sin(am))
    await b.click(*p)
    q = await scr(b, g["c"][0] + 14, g["c"][1] - 14)
    await move_to(b, p, q)
    await b.click(*q)
    await wait_idle(b)
    new, st = await new_ids(b, ids)
    check("radius dimension on the fillet = R4", len(new) == 1 and new[0]["type"] == "radius" and st["res"][new[0]["id"]]["text"] == "R4", [new, st["res"]])
    ids |= {a["id"] for a in new}

    # ---------------------------------------------------------------- angle between the base top and the flange face
    p1 = await along(b, "v2", ["ex1/start", "ex1/side/l3"], 0.3)
    await b.click(*p1)
    p2 = await along(b, "v2", ["ex1/start", "ex1/side/l4"], 0.7)
    await b.click(*p2)
    l3 = await line(b, "v2", ["ex1/start", "ex1/side/l3"])
    l4 = await line(b, "v2", ["ex1/start", "ex1/side/l4"])
    x4 = l4["p"][0][0]
    y3 = l3["p"][0][1]
    q = await scr(b, x4 - 18, y3 + 18)
    await move_to(b, p2, q)
    await b.click(*q)
    await wait_idle(b)
    new, st = await new_ids(b, ids)
    check("angle dimension between two lines = 90°", len(new) == 1 and new[0]["type"] == "angle" and st["res"][new[0]["id"]]["text"] == "90°", [new, st["res"]])
    ids |= {a["id"] for a in new}
    await b.key("Escape")
    await b.key("Escape")
    st = await b.js(ANN)
    check("Esc ends the tool", st["tool"] is None, st["tool"])
    check("placing dimensions never rebuilt the model", st["rebuilds"] == rb0, [rb0, st["rebuilds"]])
    await b.shot(os.path.join(out, "dims_2_placed.png"))

    # ---------------------------------------------------------------- edit text / tolerance through the context menu
    lp = await label_px(b, w_id)
    await right_click(b, *lp)
    okm = await menu(b, "Edit dimension")
    check("context menu: Edit dimension…", okm)
    if okm:
        await asyncio.sleep(0.4)
        await b.js("""(() => { const m = document.querySelector('#modal'); const s = m.querySelector('[data-k="tol"]'); s.value = 'sym'; s.onchange();
          m.querySelector('[data-k="upper"]').value = '0.1'; [...document.querySelectorAll('#modal-wrap button')].find((x) => x.textContent === 'OK').click(); return 1; })()""")
        await wait_idle(b)
        st = await b.js(ANN)
        check("tolerance edited: '60 ±0.1'", st["res"][w_id]["text"] == "60 ±0.1", st["res"][w_id])

    # ---------------------------------------------------------------- drag a label: stays associative
    lp = await label_px(b, d_id)
    await b.drag(lp[0], lp[1], lp[0] + 40, lp[1] - 10, n=10)
    await wait_idle(b)
    st = await b.js(ANN)
    a = next(x for x in st["list"] if x["id"] == d_id)
    check("dragged label: new placement, still Ø8", a["off"] and not a["at"] and st["res"][d_id]["text"] == "Ø8", a)

    # ---------------------------------------------------------------- hole callout on the top view
    await tool(b, "drawing_callout")
    c = await line(b, "v3", ["ex2/side/sk2:h1"], True)
    g = c["g"]
    p = await scr(b, g["c"][0] - g["r"] * 0.7071, g["c"][1] + g["r"] * 0.7071)
    await b.click(*p)
    q = await scr(b, g["c"][0] - 18, g["c"][1] + 22)
    await move_to(b, p, q)
    await b.click(*q)
    await wait_idle(b)
    new, st = await new_ids(b, ids)
    check("hole callout = '2x Ø6.4 THRU'", len(new) == 1 and new[0]["kind"] == "callout" and st["res"][new[0]["id"]]["lines"] == ["2x Ø6.4 THRU"], [new, st["res"]])
    ids |= {a["id"] for a in new}
    await b.key("Escape")

    # ---------------------------------------------------------------- note (no leader)
    await tool(b, "drawing_note")
    q = await scr(b, 40, 40)
    await b.click(*q)
    await asyncio.sleep(0.5)
    has = await b.js("!!document.querySelector('#dw-note-text')")
    check("note: text box opens", has)
    if has:
        await b.js("document.querySelector('#dw-note-text').value = 'Break sharp edges'; [...document.querySelectorAll('#modal-wrap button')].find((x) => x.textContent === 'OK').click(); 1")
        await wait_idle(b)
    new, st = await new_ids(b, ids)
    check("note placed", len(new) == 1 and new[0]["kind"] == "note" and st["res"][new[0]["id"]]["status"] == "ok", new)
    ids |= {a["id"] for a in new}
    await b.shot(os.path.join(out, "dims_3_annotated.png"))

    # ---------------------------------------------------------------- export PDF
    await b.js("app.drawing.lastExport = null; 1")
    await tool(b, "drawing_pdf")
    le = None
    for _ in range(80):
        le = await b.js("app.drawing.lastExport")
        if le:
            break
        await asyncio.sleep(0.25)
    check("export PDF with the annotations", le and le["fmt"] == "pdf" and le["size"] > 20000, le)
    png = await b.js("""fetch('/api/drawing/export', {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify({project: app.project, format: 'png', dpi: 150})})
      .then(async (r) => { const b = new Uint8Array(await r.arrayBuffer()); let s = ''; for (let i = 0; i < b.length; i += 8192) s += String.fromCharCode(...b.subarray(i, i + 8192)); return btoa(s); })""")
    if png:
        import base64
        with open(os.path.join(out, "dims_export.png"), "wb") as fh:
            fh.write(base64.b64decode(png))

    # ---------------------------------------------------------------- parameter change: values follow
    await b.js("app.pushUndo(); app.project.parameters.w.expr = '80'; app.rebuild(); 1")
    await asyncio.sleep(1.5)
    await wait_idle(b)
    await asyncio.sleep(1.0)
    await wait_idle(b)
    st = await b.js(ANN)
    check("w 60 -> 80: width dimension shows 80 ±0.1", st["res"][w_id]["text"] == "80 ±0.1", st["res"][w_id])
    check("w 60 -> 80: nothing orphaned", all(v["status"] == "ok" for v in st["res"].values()), st["res"])
    await b.shot(os.path.join(out, "dims_4_w80.png"))

    # ---------------------------------------------------------------- orphan (flange hole suppressed) + reattach
    await b.js("app.pushUndo(); app.project.features.find((f) => f.id === 'ex3').suppressed = true; app.rebuild(); 1")
    await asyncio.sleep(1.5)
    await wait_idle(b)
    await asyncio.sleep(1.0)
    await wait_idle(b)
    st = await b.js(ANN)
    check("hole suppressed: its diameter dimension is orphaned (red)", st["res"][d_id]["status"] == "orphaned" and st["orphSvg"] >= 1, [st["res"][d_id], st["orphSvg"]])
    check("hole suppressed: the other dimensions stay", all(v["status"] == "ok" for k, v in st["res"].items() if k != d_id), st["res"])
    await b.shot(os.path.join(out, "dims_5_orphan.png"))
    lp = await label_px(b, d_id)
    await right_click(b, *lp)
    okm = await menu(b, "Reattach")
    check("context menu of an orphan: Reattach", okm)
    if okm:
        c = await line(b, "v3", ["ex2/side/sk2:h2"], True)
        g = c["g"]
        p = await scr(b, g["c"][0] + g["r"] * 0.7071, g["c"][1] - g["r"] * 0.7071)
        await b.click(*p)
        await wait_idle(b)
        st = await b.js(ANN)
        a = next(x for x in st["list"] if x["id"] == d_id)
        check("reattached to the base hole: Ø6.4, ok, in the top view", st["res"][d_id]["status"] == "ok" and st["res"][d_id]["text"] == "Ø6.4" and a["view"] == "v3",
              [st["res"][d_id], a])
    await b.shot(os.path.join(out, "dims_6_reattached.png"))

    # ---------------------------------------------------------------- delete with the key
    await b.js(f"app.drawing.annSel = {json.dumps(w_id)}; 1")
    await b.call("Input.dispatchKeyEvent", type="keyDown", key="Delete", code="Delete", windowsVirtualKeyCode=46)
    await b.call("Input.dispatchKeyEvent", type="keyUp", key="Delete", code="Delete", windowsVirtualKeyCode=46)
    await wait_idle(b)
    st = await b.js(ANN)
    check("Delete removes the selected dimension (views kept)", not any(x["id"] == w_id for x in st["list"]) and await b.js("app.drawing.views().length") == 3)
    errs = await b.js("JSON.stringify(window.__errs || [])")
    check("no JS exceptions", errs == "[]", errs)


def make_project(tmp):
    sys.path.insert(0, os.path.dirname(HERE))
    from cad import service
    with open(os.path.join(HERE, "drawing_bracket.cadproj.json"), encoding="utf-8") as fh:
        p = json.load(fh)
    p["name"] = "drawing dims ui test"
    d = service.drawing_new(p, "A3", "landscape", "front")["drawing"]
    s = d["sheets"][0]
    a = s["views"][0]["at"]
    s["views"] += [{"id": "v2", "kind": "projected", "parent": "v1", "side": "right", "at": [a[0] + 170, 0]},
                   {"id": "v3", "kind": "projected", "parent": "v1", "side": "bottom", "at": [0, a[1] - 130]}]
    p["drawings"] = [d]
    proj = os.path.join(tmp, "drawing_dims_ui.cadproj.json")
    with open(proj, "w", encoding="utf-8") as fh:
        json.dump(p, fh)
    return proj


async def main(out):
    tmp = tempfile.mkdtemp()
    out = out or tmp
    os.makedirs(out, exist_ok=True)
    proj = make_project(tmp)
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
            await asyncio.sleep(5)
            await run(b, out)
    finally:
        subprocess.run(["taskkill", "/F", "/T", "/PID", str(proc.pid)], capture_output=True)
    print("PASSED" if not FAILS else f"FAILED: {len(FAILS)} check(s)")
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main(sys.argv[1] if len(sys.argv) > 1 else None)))
