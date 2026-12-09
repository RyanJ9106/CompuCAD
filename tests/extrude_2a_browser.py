"""Browser test for Extrude To Object / Start / Thin (roadmap Stage 2 / 2A).

    FORGE_URL=http://127.0.0.1:9101/ FORGE_CDP=10101 .venv/Scripts/python tests/extrude_2a_browser.py [out_dir]

Needs a running CompuCAD server (FORGE_URL) and Edge (helpers from tests/manip_browser.py, tests/extrude_browser.py).
Opens a scratch project from a temp dir and checks, with real CDP mouse input:
  - Extent "To object": clicking a cylinder face picks {kind: face, t: cylinder}, the Extend row offers To selected /
    To adjacent faces, the preview stops on the cylinder (one solid, analytic volume); the Body filter picks the
    whole body, Extend offers To body / Through body and Through body goes on to the far side
  - ticking Flip (object behind the profile) shows the error banner and disables OK
  - Start: Object on a construction plane: the extrude starts there and the distance arrow sits on that plane
  - Start: Offset shows a start-offset arrow; dragging it changes the offset and the distance arrow follows
  - Type Thin: sketch curves are picked with the mouse (open chain), the wall volume follows the picks, the wall
    thickness arrow drags the thickness, Wall location Center halves the arrow; OK commits the feature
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
import extrude_browser as eb  # noqa: E402
from extrude_browser import HANDLES, HPOS, VOL, check, row_text, select, type_field, view  # noqa: E402
from manip_browser import EDGE, SCR, Browser  # noqa: E402

URL = os.environ.get("FORGE_URL", "http://127.0.0.1:8765/")
CDP = int(os.environ.get("FORGE_CDP", "9333"))

U = {"id": "sku", "type": "sketch", "plane": "XY",
     "points": {"a": [-30, 0], "b": [-60, 0], "c": [-60, 20], "d": [-30, 20]},
     "entities": [{"id": "l1", "type": "line", "p1": "a", "p2": "b"}, {"id": "l2", "type": "line", "p1": "b", "p2": "c"},
                  {"id": "l3", "type": "line", "p1": "c", "p2": "d"}], "constraints": []}
PROJECT = {
    "format": "cadproj", "version": 1, "name": "2A extrude test", "units": "mm", "material": "PLA", "parameters": {},
    "features": [
        eb.rect("sk1", 0, 0, 40, 30, "XY"),
        {"id": "ex1", "type": "extrude", "sketch": "sk1", "profiles": "auto", "distance": 10, "operation": "new"},
        {"id": "cyl", "type": "cylinder", "radius": 8, "height": 40, "position": [20, -5, 40], "direction": [0, 1, 0]},
        eb.rect("skc", 15, 10, 25, 20, {"ref": "XY", "offset": "10"}),
        {"id": "pl1", "type": "plane", "mode": "offset", "base": "XY", "offset": "20"},
        U,
    ],
    "bodies": {}, "rollback": None,
}
BOX, CYL = 12000.0, math.pi * 64 * 40
# block top (z 10) up to the cylinder (r 8, axis y at x 20, z 40) under a 10 x 10 profile at x 15..25
SEG = 2 * (2.5 * math.sqrt(39) + 32 * math.asin(5 / 8))
TO_FACE, THROUGH = 10 * (300 - SEG), 10 * (300 + SEG)

FAILS = eb.FAILS


def near(vols, v, tol=0.05):
    return any(abs(x - v) <= tol for x in vols)


async def click_selbox(b, key):
    xy = await b.js(f"""(() => {{ const r = document.querySelector('#dialog .selbox[data-key={key}]').getBoundingClientRect();
        return [r.left + r.width / 2, r.top + r.height / 2]; }})()""")
    await b.click(*xy)
    await asyncio.sleep(0.6)


async def click_button(b, label, text):
    """Real click on the button `text` of the dialog row labelled `label` (segmented buttons)."""
    xy = await b.js(f"""(() => {{ const row = [...document.querySelectorAll('#dialog .field')].find((r) => r.querySelector('label').textContent === {json.dumps(label)});
        const bt = [...row.querySelectorAll('button')].find((x) => x.textContent === {json.dumps(text)});
        const r = bt.getBoundingClientRect(); return [r.left + r.width / 2, r.top + r.height / 2]; }})()""")
    await b.click(*xy)
    await asyncio.sleep(2.5)


async def click_check(b, label):
    xy = await b.js(f"""(() => {{ const row = [...document.querySelectorAll('#dialog .field')].find((r) => r.querySelector('label').textContent === {json.dumps(label)});
        const r = row.querySelector('input').getBoundingClientRect(); return [r.left + r.width / 2, r.top + r.height / 2]; }})()""")
    await b.click(*xy)
    await asyncio.sleep(2.5)


async def banner(b):
    return await b.js("[document.querySelector('.dlg-status').className, document.querySelector('.dlg-status').textContent, document.querySelector('#dialog [data-a=ok]').disabled]")


async def handle_origin(b, key):
    return await b.js(f"(() => {{ const w = app.viewer.manip && app.viewer.manip.handles.find((h) => h.key === {json.dumps(key)}); return w ? w.origin.toArray().map((x) => +x.toFixed(3)) : null; }})()")


async def test_to_object(b, out):
    await b.js("app.openFeatureDialog('extrude', null, {sketch: 'skc', profiles: 'auto', distance: '5', operation: 'new'}, {noSwing: true})")
    await asyncio.sleep(2.5)
    await view(b, (1, -1.2, 0.9))
    await select(b, "to")
    labels = await b.js("[...document.querySelectorAll('#dialog .field > label')].map((l) => l.textContent)")
    check("To object shows the Object selector and Offset (no Distance)", "Object" in labels and "Offset" in labels and "Distance" not in labels, labels)
    await click_selbox(b, "toObject")
    await b.click(*await b.js(f"{SCR}(20, 15, 48)"))
    await asyncio.sleep(2.5)
    o = await b.js("app.dialog.f.toObject")
    check("clicking the cylinder picks its face", o and o.get("kind") == "face" and o.get("t") == "cylinder" and o.get("body") == "cyl", o)
    ext = await row_text(b, "Extend")
    check("Extend offers To selected face / To adjacent faces", ext and "To selected face" in ext, ext)
    v = await b.js(VOL)
    check("To object stops on the cylinder (one new solid of the analytic volume)",
          v["status"] == "ok" and len(v["vols"]) == 3 and near(v["vols"], TO_FACE), (v, round(TO_FACE, 2)))
    pv = await b.js("(() => { const p = app.payload.preview; return p && {tool: !!p.tool, bodies: (p.bodies || []).length}; })()")
    check("live preview is drawn", pv is not None, pv)
    await b.shot(os.path.join(out, "2a_to_cylinder_face.png"))
    await select(b, "adjacent")
    v = await b.js(VOL)
    check("Extend: To adjacent faces gives the same result here", v["status"] == "ok" and near(v["vols"], TO_FACE), v)
    # whole body: Body filter, then click the cylinder
    await select(b, "body")
    await b.click(*await b.js(f"{SCR}(20, 15, 48)"))
    await asyncio.sleep(2.5)
    o = await b.js("app.dialog.f.toObject")
    check("the Body filter picks the whole body", o == {"kind": "body", "body": "cyl"}, o)
    f = await b.js("app.dialog.f")
    check("an Extend value of the other object kind is dropped", f.get("toExtend") in (None, "body"), f.get("toExtend"))
    ext = await row_text(b, "Extend")
    check("Extend offers To body / Through body", ext and "Through body" in ext, ext)
    v = await b.js(VOL)
    check("To body stops where the extrude meets the body", v["status"] == "ok" and near(v["vols"], TO_FACE), v)
    await select(b, "through")
    v = await b.js(VOL)
    check("Through body goes on to where it leaves the body", v["status"] == "ok" and near(v["vols"], THROUGH), (v, round(THROUGH, 2)))
    await b.shot(os.path.join(out, "2a_through_body.png"))
    # explicit Flip: the object is behind -> error banner, OK disabled
    await click_check(b, "Flip direction")
    st = await banner(b)
    check("ticking Flip (object behind the profile) shows the error and disables OK",
          "err" in st[0] and "behind the profile" in st[1] and st[2], st)
    await b.shot(os.path.join(out, "2a_to_behind_error.png"))
    await click_check(b, "Flip direction")
    st = await banner(b)
    check("unticking Flip clears the error", "err" not in st[0] and not st[2], st)
    await b.js("app.closeDialog(false)")
    await asyncio.sleep(1.5)


async def test_start(b, out):
    await b.js("app.openFeatureDialog('extrude', null, {sketch: 'skc', profiles: 'auto', distance: '5', operation: 'new'}, {noSwing: true})")
    await asyncio.sleep(2.5)
    await view(b, (1, -1.2, 0.9))
    await select(b, "offset")
    await type_field(b, "Start offset", "3")
    hs = [h["key"] for h in await b.js(HANDLES)]
    check("Start: Offset shows a start-offset arrow next to the distance arrow", "startOffset" in hs and "distance" in hs, hs)
    a = await handle_origin(b, "distance")
    check("the distance arrow starts at the offset (z 13)", a and abs(a[2] - 13) < 1e-6, a)
    v = await b.js(VOL)
    check("offset start builds z 13..18", v["status"] == "ok" and near(v["vols"], 500), v)
    await b.shot(os.path.join(out, "2a_start_offset.png"))
    p0 = await b.js(f"{HPOS}('startOffset', 30)")
    p1 = await b.js(f"{HPOS}('startOffset', 80)")
    await b.drag(*p0, *p1)
    await asyncio.sleep(2.5)
    so = await b.js("app.dialog.f.startOffset")
    a = await handle_origin(b, "distance")
    check("dragging the start-offset arrow lowers the offset and the distance arrow follows",
          so is not None and float(so) < 3 and a and abs(a[2] - (10 + float(so))) < 1e-3, (so, a))
    # Start: Object on the construction plane at z 20
    await select(b, "object")
    await click_selbox(b, "startObject")
    pt = await b.js("""(() => { const o = app.viewer.constructionPlanes.children.find((p) => p.userData.id === 'pl1');
        const bb = new o.geometry.constructor().copy(o.geometry); bb.computeBoundingBox(); const B = bb.boundingBox.clone().applyMatrix4(o.matrixWorld);
        return [B.min.x + 0.12 * (B.max.x - B.min.x), B.min.y + 0.12 * (B.max.y - B.min.y), 20]; })()""")
    await b.click(*await b.js(f"{SCR}({pt[0]}, {pt[1]}, {pt[2]})"))
    await asyncio.sleep(2.5)
    o = await b.js("app.dialog.f.startObject")
    check("clicking the construction plane picks it as the start object", o == {"kind": "plane", "id": "pl1"}, o)
    v = await b.js(VOL)
    # the start offset dragged above still applies on top of the object
    so = float(await b.js("app.dialog.f.startOffset") or 0)
    check("Start: Object extrudes from the plane", v["status"] == "ok" and near(v["vols"], 500), v)
    a = await handle_origin(b, "distance")
    check("the distance arrow sits on the start plane (+ offset)", a and abs(a[2] - (20 + so)) < 1e-3, (a, so))
    await type_field(b, "Start offset", "0")
    a = await handle_origin(b, "distance")
    check("with offset 0 the arrow starts on the plane (z 20)", a and abs(a[2] - 20) < 1e-3, a)
    await b.shot(os.path.join(out, "2a_start_object.png"))
    await b.js("app.closeDialog(false)")
    await asyncio.sleep(1.5)


async def test_thin(b, out):
    await b.js("app.openFeatureDialog('extrude', null, {sketch: 'sku', profiles: 'auto', distance: '10', operation: 'new'}, {noSwing: true})")
    await asyncio.sleep(2.5)
    await view(b, (0, 0, 1), (0, 1, 0))
    await click_button(b, "Type", "Thin")
    f = await b.js("app.dialog.f")
    check("Type Thin sets thin with default wall 2 mm / Side 1", f.get("thin") is True and f.get("thickness") == "2" and f.get("wallLocation") == "side1", f)
    summ = await row_text(b, "Profiles / curves")
    check("the selector reads 'All curves' before any pick", summ and "All curves" in summ, summ)
    v = await b.js(VOL)
    check("thin wall along every curve of the sketch (open U, side 1)", v["status"] == "ok" and near(v["vols"], 1520), v)
    # click the curves a quarter along (the handles sit on the middle of the longest one)
    await b.click(*await b.js(f"{SCR}(-37, 0, 0)"))
    await asyncio.sleep(2.5)
    f = await b.js("app.dialog.f")
    check("clicking a sketch line picks it as a curve", f.get("entities") == ["l1"] and f.get("sketch") == "sku", f.get("entities"))
    v = await b.js(VOL)
    check("one straight line gives a 30 x 2 x 10 wall", v["status"] == "ok" and near(v["vols"], 600), v)
    for p in ((-60, 5, 0), (-37, 20, 0)):
        await b.click(*await b.js(f"{SCR}({p[0]}, {p[1]}, {p[2]})"))
        await asyncio.sleep(1.5)
    await asyncio.sleep(1.5)
    f = await b.js("app.dialog.f")
    summ = await row_text(b, "Profiles / curves")
    check("three picked curves", f.get("entities") == ["l1", "l2", "l3"] and summ and "3 curves" in summ, (f.get("entities"), summ))
    v = await b.js(VOL)
    check("the open chain gives the U wall (1520)", v["status"] == "ok" and near(v["vols"], 1520), v)
    await view(b, (1, -1.2, 0.9))
    hs = [h["key"] for h in await b.js(HANDLES)]
    check("Thin shows the wall thickness arrow and the distance arrow", "thickness" in hs and "distance" in hs, hs)
    a = await handle_origin(b, "thickness")
    check("the thickness arrow sits on the middle of the longest curve", a and abs(a[0] + 45) < 1e-3 and min(abs(a[1]), abs(a[1] - 20)) < 1e-3, a)
    await b.shot(os.path.join(out, "2a_thin_u.png"))
    p0 = await b.js(f"{HPOS}('thickness', 30)")
    p1 = await b.js(f"{HPOS}('thickness', 60)")
    await b.drag(*p0, *p1)
    await asyncio.sleep(2.5)
    t = await b.js("app.dialog.f.thickness")
    v = await b.js(VOL)
    check("dragging the thickness arrow makes the wall thicker", t is not None and float(t) > 2 and v["status"] == "ok"
          and len(v["vols"]) == 3 and v["vols"][2] > 1520, (t, v))
    await type_field(b, "Wall thickness", "2")
    await click_button(b, "Wall location", "Center")
    hs = await b.js(HANDLES)
    th = next((h for h in hs if h["key"] == "thickness"), None)
    v = await b.js(VOL)
    check("Center: the arrow shows half the wall, volume 1600", th and abs(th["value"] - 1) < 1e-6 and near(v["vols"], 1600), (th, v))
    await b.shot(os.path.join(out, "2a_thin_center.png"))
    # OK commits
    xy = await b.js("(() => { const r = document.querySelector('#dialog [data-a=ok]').getBoundingClientRect(); return [r.left + r.width / 2, r.top + r.height / 2]; })()")
    await b.click(*xy)
    await asyncio.sleep(3)
    last = await b.js("app.project.features[app.project.features.length - 1]")
    st = await b.js("app.payload.features[app.payload.features.length - 1]")
    check("OK adds the thin extrude", last.get("type") == "extrude" and last.get("thin") is True and last.get("entities") == ["l1", "l2", "l3"]
          and st.get("status") == "ok", (last, st.get("status")))
    await b.shot(os.path.join(out, "2a_thin_committed.png"))


async def test_legacy(b, out):
    # an old 'to face' extrude: the dialog keeps its plane reference (Up to) instead of the Object picker
    await b.js("""(() => { const f = {id: 'old', type: 'extrude', sketch: 'skc', profiles: 'auto', extent: 'to', toFace: {ref: 'XY', offset: '25'},
        operation: 'new', startOffset: '2'}; app.project.features.push(f); app.editFeature(f); })()""")
    await asyncio.sleep(2.5)
    labels = await b.js("[...document.querySelectorAll('#dialog .field > label')].map((l) => l.textContent)")
    start = await b.js("app.dialog.f.start")
    check("an old To face extrude shows its Up to plane", "Up to" in labels and "Object" not in labels, labels)
    check("an old start offset opens as Start: Offset", start == "offset" and "Start offset" in labels, (start, labels))
    v = await b.js(VOL)
    check("the old extrude still builds (z 12..25)", v["status"] == "ok" and near(v["vols"], 1300), v)
    await b.js("app.closeDialog(false); app.project.features = app.project.features.filter((f) => f.id !== 'old'); app.rebuild()")
    await asyncio.sleep(2)


async def main(out):
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(errors="replace")
    tmp = tempfile.mkdtemp()
    out = out or tmp
    os.makedirs(out, exist_ok=True)
    proj = os.path.join(tmp, "2a_extrude.cadproj.json")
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
            await test_to_object(b, out)
            await test_start(b, out)
            await test_legacy(b, out)
            await test_thin(b, out)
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
