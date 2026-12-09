"""Browser test for Press Pull / Offset Face and Delete Face dialogs (roadmap Stage 1 / 1B).

    FORGE_URL=http://127.0.0.1:8903/ FORGE_CDP=9903 .venv/Scripts/python tests/presspull_browser.py [out_dir]

Needs a running CompuCAD server (FORGE_URL) and Edge. Opens a scratch project written to a temp dir and checks,
with real CDP mouse / key input:
  - Press Pull: clicking the top face of a box with filleted top edges fills Faces; typing 5 previews
    (Automatic -> Modify existing feature: box height 10 -> 15, fillets re-made: 15 mm tall, blue note); the
    distance arrow is shown; -15 shows the red error banner and disables OK; Offset type "Extrude tool" reveals
    the Operation field; "New offset" + OK commits an offset face feature.
  - Press Pull Modify (3A): clicking the wall of a hole made by a cylinder cut, +1 with Automatic: the note says
    the cylinder diameter changes 10 -> 8; OK writes diameter 8 into the cylinder and leaves no press pull.
  - Delete Face: clicking a hole wall heals it on OK; clicking the top of a plain box shows the error banner.
Screenshots go to out_dir (default: a temp dir). Exit code 0 when every check passes.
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

# status texts carry arrows (10 → 15): a redirected cp1252 stdout would raise
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(errors="replace")

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from manip_browser import ARROW, CDP, EDGE, SCR, URL, Browser  # noqa: E402

PROJECT = {
    "format": "cadproj", "version": 1, "name": "1B press pull test", "units": "mm", "material": "PLA", "parameters": {},
    "features": [
        {"id": "bx", "type": "box", "size": [40, 30, 10], "operation": "new"},
        {"id": "fl", "type": "fillet", "edges": {"selector": ">Z", "body": "bx"}, "radius": 3},
        {"id": "b2", "type": "box", "size": [30, 30, 10], "position": [60, 0, 0], "operation": "new"},
        {"id": "h", "type": "cylinder", "diameter": 10, "height": 10, "position": [60, 0, 0], "operation": "cut"},
    ],
    "bodies": {}, "rollback": None,
}

# what the backend says about the model *with* the dialog's feature (what OK commits)
STATE = """(async () => { const r = await fetch('/api/rebuild', { method: 'POST', headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ project: app.project, have: [] }) });
  const p = await r.json(); const out = {};
  for (const b of p.bodies) out[b.id] = {volume: +b.stats.volume.toFixed(2), size: b.stats.size.map((x) => +x.toFixed(3))};
  const f = app.dialog ? app.dialog.f : app.project.features[app.project.features.length - 1];
  const st = p.features.find((s) => s.id === f.id);
  return {bodies: out, status: st && st.status, message: st && st.message}; })()"""
BANNER = """(() => { const e = document.querySelector('#dialog .dlg-status'), ok = document.querySelector('#dialog [data-a=ok]');
  return e ? {cls: e.className, text: e.textContent, okDisabled: !!(ok && ok.disabled)} : null; })()"""
LABELS = "[...document.querySelectorAll('#dialog .field > label')].map((l) => l.textContent)"

FAILS = []


def check(name, cond, got=None):
    print(("ok    " if cond else "FAIL  ") + name + ("" if got is None else f"   [{got}]"))
    if not cond:
        FAILS.append(name)


async def type_field(b, label, text):
    """Type into the expression input of the dialog row `label` and press Enter."""
    await b.js(f"""(() => {{ const row = [...document.querySelectorAll('#dialog .field')].find((r) => r.querySelector('label').textContent === {json.dumps(label)});
        const i = row.querySelector('input'); i.focus(); i.select(); }})()""")
    await b.call("Input.insertText", text=text)
    await b.key("Enter")
    await asyncio.sleep(2.5)


async def set_offset_type(b, value):
    await b.js(f"""(() => {{ const row = [...document.querySelectorAll('#dialog .field')].find((r) => r.querySelector('label').textContent === 'Offset type');
        const s = row.querySelector('select'); s.value = {json.dumps(value)}; s.dispatchEvent(new Event('change')); }})()""")
    await asyncio.sleep(2.5)


async def test_press_pull(b, out):
    await b.js("app.openFeatureDialog('press_pull', null, {}, {noSwing: true})"); await asyncio.sleep(1.5)
    labels = await b.js(LABELS)
    check("press pull dialog: Faces, Offset type, Distance (no Operation for offset face)",
          labels == ["Faces", "Offset type", "Distance"], labels)
    await b.click(*await b.js(f"{SCR}(5, 5, 10)"))  # top face
    items = await b.js("app.dialog.f.faces.items")
    check("clicking the top face adds one face item with a signature", len(items) == 1 and abs(items[0]["n"][2] - 1) < 1e-6 and "t" in items[0], items)
    await type_field(b, "Distance", "5")
    s = await b.js(STATE)
    bx = s["bodies"].get("bx", {})
    check("+5 (Automatic) keeps the fillets: 15 mm tall, 17739.96 mm3, ok", s["status"] == "ok" and abs(bx.get("size", [0, 0, 0])[2] - 15) < 0.05 and bx.get("volume") == 17739.96, s)
    ban = await b.js(BANNER)
    check("Automatic resolves to Modify existing feature: blue note names the box height", ban and "info" in ban["cls"] and "bx size Z 10 → 15" in ban["text"], ban)
    a = await b.js(ARROW)
    check("distance arrow shown at 5", a is not None and abs(a["value"] - 5) < 1e-6, a and a["value"])
    pv = await b.js("(() => { const p = app.payload && app.payload.preview; return p && {status: p.status, op: p.op, tool: !!p.tool, n: (p.bodies || []).length}; })()")
    check("preview payload present (status ok)", pv is not None and pv["status"] == "ok", pv)
    ban = await b.js(BANNER)
    check("no error banner, OK enabled", ban and "err" not in ban["cls"] and not ban["okDisabled"], ban)
    await b.shot(os.path.join(out, "pp_offset_plus5.png"))
    await type_field(b, "Distance", "-15")
    ban = await b.js(BANNER)
    check("-15 shows the red error banner and disables OK", ban and "err" in ban["cls"] and "through the body" in ban["text"] and ban["okDisabled"], ban)
    await b.shot(os.path.join(out, "pp_error_banner.png"))
    await set_offset_type(b, "extrude")
    labels = await b.js(LABELS)
    check("Extrude tool reveals the Operation field", labels == ["Faces", "Offset type", "Distance", "Operation"], labels)
    await type_field(b, "Distance", "5")
    s = await b.js(STATE)
    check("extrude tool +5: block on the fillets (15819.96 mm3)", s["status"] == "ok" and s["bodies"]["bx"]["volume"] == 15819.96, s)
    await b.shot(os.path.join(out, "pp_extrude_tool.png"))
    await set_offset_type(b, "offset")
    await b.js("document.querySelector('#dialog [data-a=ok]').click()"); await asyncio.sleep(2.5)
    s = await b.js(STATE)
    f = await b.js("app.project.features[app.project.features.length - 1]")
    check("OK commits the offset face feature", f["type"] == "press_pull" and f.get("offsetType") == "offset" and s["status"] == "ok"
          and s["bodies"]["bx"]["volume"] == 17739.96, (f.get("offsetType"), s))
    await b.shot(os.path.join(out, "pp_committed.png"))


async def test_modify_hole(b, out):
    """3A: Automatic press pull on the wall of a hole cut by a cylinder: OK edits the cylinder, no press pull."""
    n0 = await b.js("app.project.features.length")
    await b.js("app.openFeatureDialog('press_pull', null, {}, {noSwing: true})"); await asyncio.sleep(1.5)
    pt = None
    for k in range(12):
        a = 6.2832 * k / 12
        pt = await b.js(f"{SCR}({60 + 4.95 * math.cos(a)}, {4.95 * math.sin(a)}, 7)")
        await b.mouse("mouseMoved", *pt); await asyncio.sleep(0.3)
        t = await b.js("app.viewer.hover && app.viewer.hover.kind === 'face' && app.viewer.hover.info.t")
        if t == "cylinder":
            break
    await b.click(*pt)
    await asyncio.sleep(1.5)
    items = await b.js("app.dialog.f.faces.items")
    check("press pull: hole wall picked (cylinder face, tag h/side)", len(items) == 1 and items[0].get("t") == "cylinder" and items[0].get("tag") == "h/side", items)
    await type_field(b, "Distance", "1")
    ban = await b.js(BANNER)
    for _ in range(20):   # a busy machine: the preview for the typed value may still be on its way
        if ban and "10 → 8" in ban["text"]:
            break
        await asyncio.sleep(0.5)
        ban = await b.js(BANNER)
    check("Automatic on the hole wall: note says h diameter 10 → 8", ban and "info" in ban["cls"] and "h diameter 10 → 8" in ban["text"] and not ban["okDisabled"], ban)
    pv = await b.js("(() => { const p = app.payload && app.payload.preview; return p && {status: p.status, n: (p.bodies || []).length, modified: p.modified}; })()")
    check("modify preview: b2 drawn changed", pv and pv["status"] == "ok" and pv["n"] == 1 and pv["modified"] == ["b2"], pv)
    await b.shot(os.path.join(out, "pp_modify_hole_preview.png"))
    await b.js("document.querySelector('#dialog [data-a=ok]').click()"); await asyncio.sleep(5)
    feats = await b.js("app.project.features.map((f) => [f.id, f.type, f.diameter === undefined ? null : f.diameter])")
    h = next((f for f in feats if f[0] == "h"), None)
    check("OK writes diameter 8 into the cylinder and drops the press pull", h and h[2] == 8 and len(feats) == n0, feats)
    s = await b.js(STATE)
    check("model after the modify: b2 = 9000 - pi*16*10", abs(s["bodies"]["b2"]["volume"] - (9000 - math.pi * 160)) < 0.05, s)
    await b.shot(os.path.join(out, "pp_modify_hole_committed.png"))


async def test_delete_face(b, out):
    await b.js("app.openFeatureDialog('delete_face', null, {}, {noSwing: true})"); await asyncio.sleep(1.5)
    await b.click(*await b.js(f"{SCR}(70, 10, 10)"))  # top face of b2, away from the hole
    await asyncio.sleep(2.5)
    ban = await b.js(BANNER)
    check("delete face of a box top: error banner, OK disabled", ban and "err" in ban["cls"] and ban["okDisabled"], ban)
    await b.shot(os.path.join(out, "df_error.png"))
    await b.click(*await b.js(f"{SCR}(70, 10, 10)"))  # deselect
    # the hole wall that faces the camera: hover around the hole until a cylinder face is under the mouse
    for k in range(12):
        a = 6.2832 * k / 12
        pt = await b.js(f"{SCR}({60 + 4.95 * math.cos(a)}, {4.95 * math.sin(a)}, 7)")
        await b.mouse("mouseMoved", *pt); await asyncio.sleep(0.3)
        t = await b.js("app.viewer.hover && app.viewer.hover.kind === 'face' && app.viewer.hover.info.t")
        if t == "cylinder":
            break
    await b.click(*pt)
    await asyncio.sleep(2.5)
    items = await b.js("app.dialog.f.faces.items")
    ban = await b.js(BANNER)
    check("clicking the hole wall selects a cylinder face, no error", len(items) == 1 and items[0].get("t") == "cylinder" and "hidden" in ban["cls"], (items, ban))
    await b.shot(os.path.join(out, "df_hole_preview.png"))
    await b.js("document.querySelector('#dialog [data-a=ok]').click()"); await asyncio.sleep(2.5)
    s = await b.js(STATE)
    check("OK heals the hole: b2 = 9000 mm3", s["status"] == "ok" and s["bodies"]["b2"]["volume"] == 9000, s)
    await b.shot(os.path.join(out, "df_committed.png"))


async def main(out):
    tmp = tempfile.mkdtemp()
    out = out or tmp
    os.makedirs(out, exist_ok=True)
    proj = os.path.join(tmp, "pp_1b.cadproj.json")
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
            await b.js(f"app.open({json.dumps(proj)})"); await asyncio.sleep(2.5)
            await test_press_pull(b, out)
            await test_modify_hole(b, out)
            await test_delete_face(b, out)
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
