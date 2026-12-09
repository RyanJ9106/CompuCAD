"""Browser test for the Stage 1 / 1G modify dialogs: Shell, Draft, Split Body, Scale, Combine.

    FORGE_URL=http://127.0.0.1:8913/ FORGE_CDP=9913 .venv/Scripts/python tests/modify_browser.py [out_dir]

Needs a running CompuCAD server (FORGE_URL) and Edge. Opens a scratch project written to a temp dir (the user's
projects are not touched) and drives every dialog with real CDP mouse input (faces / bodies / points are clicked
on the canvas, segment buttons and selection boxes in the dialog). Checks the selection, the live preview, the
inline error banner (OK disabled on error), and that OK commits a feature with the expected status.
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
from manip_browser import CDP, EDGE, SCR, URL, Browser  # noqa: E402

PROJECT = {
    "format": "cadproj", "version": 1, "name": "1G modify test", "units": "mm", "material": "PLA", "parameters": {},
    "features": [
        {"id": "bx", "type": "box", "size": [40, 30, 20], "position": [0, 0, 0], "centered": False, "operation": "new"},
        {"id": "b2", "type": "box", "size": [10, 10, 10], "position": [60, 0, 0], "centered": False, "operation": "new"},
        {"id": "sp", "type": "sphere", "diameter": 20, "position": [40, 15, 10], "operation": "new"},
    ],
    "bodies": {}, "rollback": None,
}

FAILS = []


def check(name, cond, got=None):
    print(("ok    " if cond else "FAIL  ") + name + ("" if got is None else f"   [{json.dumps(got)[:400]}]"))
    if not cond:
        FAILS.append(name)


# centre of a dialog element: a button by its text, or a selection box by its field key
BTN = """((t) => { const b = [...document.querySelectorAll('#dialog button')].find((x) => x.textContent.trim() === t);
  if (!b) return null; const r = b.getBoundingClientRect(); return [r.left + r.width / 2, r.top + r.height / 2]; })"""
SELBOX = """((k) => { const b = document.querySelector(`#dialog .selbox[data-key="${k}"]`);
  if (!b) return null; const r = b.getBoundingClientRect(); return [r.left + 20, r.top + r.height / 2]; })"""
DLG = """(() => { const d = app.dialog; if (!d) return {open: false};
  const st = app.payload.features.find((s) => s.id === d.f.id) || {};
  return {open: true, type: d.type, active: d.activeField, f: JSON.parse(JSON.stringify(d.f)),
    banner: d.errEl.className, msg: d.errEl.textContent, okDisabled: d.el.querySelector('[data-a=ok]').disabled,
    preview: app.viewer.previewState, pvKids: app.viewer.featurePreview.children.length, status: st.status || null,
    participants: st.participants || null,
    labels: [...d.el.querySelectorAll('.field > label')].map((l) => l.textContent)}; })()"""
MODEL = """(() => ({ features: app.payload.features.map((s) => ({id: s.id, status: s.status, message: s.message || ''})),
  bodies: app.payload.bodies.map((b) => ({id: b.id, volume: +b.stats.volume.toFixed(2)})) }))()"""


async def click_world(b, x, y, z):
    await b.click(*await b.js(f"{SCR}({x}, {y}, {z})"))
    await asyncio.sleep(2.5)  # pick -> preview rebuild


async def click_btn(b, text, wait=2.0):
    p = await b.js(f"{BTN}({json.dumps(text)})")
    if not p:
        check(f"button '{text}' exists", False)
        return
    await b.click(*p)
    await asyncio.sleep(wait)


async def click_selbox(b, key):
    p = await b.js(f"{SELBOX}({json.dumps(key)})")
    if not p:
        check(f"selection box '{key}' exists", False)
        return
    await b.click(*p)
    await asyncio.sleep(0.5)


async def set_value(b, key, val, wait=3.0):
    await b.js(f"(() => {{ app.dialog.f[{json.dumps(key)}] = {json.dumps(val)}; app.dialog.change(true); }})()")
    await asyncio.sleep(wait)


async def open_dialog(b, ftype):
    await b.js(f"app.openFeatureDialog({json.dumps(ftype)})")
    await asyncio.sleep(1.5)


def status_of(model, fid):
    return next((s for s in model["features"] if s["id"] == fid), {})


def vol(model, bid):
    return next((x["volume"] for x in model["bodies"] if x["id"] == bid), None)


async def test_shell(b, out):
    await open_dialog(b, "shell")
    d = await b.js(DLG)
    check("shell: opens with 'Faces to remove' active, sharp corners default",
          d["active"] == "faces" and d["f"].get("kind") == "intersection", d)
    await click_world(b, 10, 8, 20)                       # top face of bx
    d = await b.js(DLG)
    check("shell: clicking the top face selects it", len(d["f"]["faces"]["items"]) == 1, d["f"]["faces"])
    check("shell: live preview shown, no banner", d["pvKids"] > 0 and d["banner"].endswith("hidden"), d)
    await b.shot(os.path.join(out, "shell_preview.png"))
    await set_value(b, "thickness", "19")
    d = await b.js(DLG)
    check("shell: t=19 -> red banner with a max thickness, OK disabled",
          "err" in d["banner"].split() and "max" in d["msg"] and d["okDisabled"], d)
    await b.shot(os.path.join(out, "shell_too_thick.png"))
    await set_value(b, "thickness", "2")
    fid = d["f"]["id"]
    await click_btn(b, "OK", 3)
    m = await b.js(MODEL)
    check("shell: OK commits, status ok, wall volume", status_of(m, fid).get("status") == "ok" and abs(vol(m, "bx") - 7152) < 1,
          status_of(m, fid))

    # closed hollow of b2, both directions
    await open_dialog(b, "shell")
    await click_btn(b, "Hollow body", 1.5)
    d = await b.js(DLG)
    check("shell: 'Hollow body' shows the Body field and makes it active", d["active"] == "body" and "Body" in d["labels"], d)
    await click_world(b, 65, 5, 10)                       # top of b2
    d = await b.js(DLG)
    check("shell: clicking b2 sets the body", d["f"].get("body") == "b2", d["f"])
    await click_btn(b, "Both", 3)
    d = await b.js(DLG)
    check("shell: Both shows inside / outside thickness", "Inside thickness" in d["labels"] and "Outside thickness" in d["labels"], d["labels"])
    await set_value(b, "insideThickness", "1")
    await set_value(b, "outsideThickness", "1")
    d = await b.js(DLG)
    check("shell closed both: preview, no error", d["pvKids"] > 0 and d["banner"].endswith("hidden"), d)
    await b.shot(os.path.join(out, "shell_closed_both.png"))
    fid = d["f"]["id"]
    await click_btn(b, "OK", 3)
    m = await b.js(MODEL)
    # 12^3 outer - 8^3 void, minus nothing else
    check("shell closed both: committed ok", status_of(m, fid).get("status") == "ok" and abs(vol(m, "b2") - (12 ** 3 - 8 ** 3)) < 1,
          [status_of(m, fid), vol(m, "b2")])


async def test_draft(b, out):
    await open_dialog(b, "draft")
    d = await b.js(DLG)
    check("draft: tangent chain shown, default On", "Tangent chain" in d["labels"] and d["f"].get("tangentChain") is True, d)
    await click_selbox(b, "faces")
    await click_world(b, 20, 0, 10)                       # front face of bx
    d = await b.js(DLG)
    check("draft: front face picked, preview", len(d["f"]["faces"]["items"]) == 1 and d["pvKids"] > 0 and d["banner"].endswith("hidden"), d)
    await set_value(b, "angle", "60")
    d = await b.js(DLG)
    check("draft: 60 deg -> error banner, OK disabled", "err" in d["banner"].split() and d["okDisabled"], d["msg"])
    await b.shot(os.path.join(out, "draft_error.png"))
    await set_value(b, "angle", "1.5")
    p = await b.js("""(() => { const r = [...document.querySelectorAll('#dialog .field')].find((x) => (x.querySelector('label') || {}).textContent === 'Tangent chain');
      const c = r && r.querySelector('input[type=checkbox]'); if (!c) return null; const q = c.getBoundingClientRect(); return [q.left + 6, q.top + 6]; })()""")
    if p:
        await b.click(*p)
    await asyncio.sleep(3)
    d = await b.js(DLG)
    check("draft: Tangent chain Off stored", d["f"].get("tangentChain") is False and d["banner"].endswith("hidden"), d)
    await b.shot(os.path.join(out, "draft_preview.png"))
    fid = d["f"]["id"]
    await click_btn(b, "OK", 3)
    m = await b.js(MODEL)
    check("draft: committed ok", status_of(m, fid).get("status") == "ok", status_of(m, fid))


async def test_split(b, out):
    await open_dialog(b, "split_body")
    await click_btn(b, "Body", 1.5)
    d = await b.js(DLG)
    check("split: tool type Body shows the Tool body field and Outside/Inside keep",
          "Tool body" in d["labels"] and "Splitting plane" not in d["labels"], d["labels"])
    await click_selbox(b, "toolBody")
    await click_world(b, 45.5, 8.4, 15)                   # sphere surface facing the camera
    d = await b.js(DLG)
    check("split: sphere picked as the tool body", d["f"].get("toolBody") == "sp", d["f"])
    await click_btn(b, "Outside tool", 3)
    d = await b.js(DLG)
    check("split: keep 'above' (= outside tool), preview, no error",
          d["f"].get("keep") == "above" and d["pvKids"] > 0 and d["banner"].endswith("hidden"), d)
    await b.shot(os.path.join(out, "split_tool_body.png"))
    fid = d["f"]["id"]
    await click_btn(b, "OK", 3)
    m = await b.js(MODEL)
    ids = [x["id"] for x in m["bodies"]]
    check("split: committed ok, sphere kept, no extra piece", status_of(m, fid).get("status") == "ok" and "sp" in ids and fid not in ids,
          [status_of(m, fid), ids])


async def test_scale(b, out):
    await open_dialog(b, "scale")
    await click_world(b, 65, 5, 11)                       # b2 (closed shell, top at z=11)
    d = await b.js(DLG)
    check("scale: body picked", d["f"].get("bodies") == ["b2"], d["f"].get("bodies"))
    await click_selbox(b, "origin")
    p = await b.js(f"{SCR}(59, -1, 11)")                  # top-front-left corner of b2
    await b.click(p[0] + 1, p[1] + 1)                     # at the corner
    await asyncio.sleep(2.5)
    d = await b.js(DLG)
    o = [float(v) for v in d["f"]["origin"]]
    check("scale: point pick snaps to the corner vertex", max(abs(a - c) for a, c in zip(o, (59, -1, 11))) < 0.01, d["f"]["origin"])
    await set_value(b, "factor", "0")
    d = await b.js(DLG)
    check("scale: factor 0 -> error banner", "err" in d["banner"].split() and d["okDisabled"], d["msg"])
    await set_value(b, "factor", "1.5")
    d = await b.js(DLG)
    check("scale: preview, no error", d["pvKids"] > 0 and d["banner"].endswith("hidden"), d)
    await b.shot(os.path.join(out, "scale_preview.png"))
    fid = d["f"]["id"]
    await click_btn(b, "OK", 3)
    m = await b.js(MODEL)
    check("scale: committed ok, volume x3.375", status_of(m, fid).get("status") == "ok" and abs(vol(m, "b2") - 1216 * 3.375) < 2,
          [status_of(m, fid), vol(m, "b2")])


async def test_combine(b, out):
    await open_dialog(b, "combine")
    await click_world(b, 10, 8, 20)                       # bx top rim (shelled) -> target
    d = await b.js(DLG)
    target = d["f"].get("target")
    check("combine: target picked", target == "bx", d["f"])
    await click_selbox(b, "tools")
    await click_world(b, 45.5, 8.4, 15)                   # sphere -> tool
    d = await b.js(DLG)
    check("combine: tool picked, preview, participants in status",
          d["f"].get("tools") == ["sp"] and d["pvKids"] > 0 and d["participants"] == ["bx", "sp"], d)
    await b.shot(os.path.join(out, "combine_join.png"))
    await b.js("(() => { app.dialog.f.tools = ['b2']; app.dialog.f.operation = 'intersect'; app.dialog.change(true); })()")
    await asyncio.sleep(3)
    d = await b.js(DLG)
    check("combine: intersect with a disjoint tool -> error banner, OK disabled", "err" in d["banner"].split() and d["okDisabled"], d["msg"])
    await b.shot(os.path.join(out, "combine_error.png"))
    m0 = await b.js(MODEL)
    await b.js("(() => { app.dialog.f.tools = ['sp']; app.dialog.f.operation = 'join'; app.dialog.change(true); })()")
    await asyncio.sleep(3)
    fid = d["f"]["id"]
    await click_btn(b, "OK", 3)
    m = await b.js(MODEL)
    ids = [x["id"] for x in m["bodies"]]
    check("combine: join committed ok, sphere consumed", status_of(m, fid).get("status") == "ok" and "sp" not in ids, [status_of(m, fid), ids])
    check("combine: no body lost while the error was shown", len(m0["bodies"]) >= 3, m0["bodies"])


async def main(out):
    tmp = tempfile.mkdtemp()
    out = out or tmp
    os.makedirs(out, exist_ok=True)
    proj = os.path.join(tmp, "modify_1g.cadproj.json")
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
            for _ in range(60):   # the ES modules may take a while under swiftshader
                if await b.js("typeof window.app === 'object' && typeof window.app.open === 'function'"):
                    break
                await asyncio.sleep(0.5)
            await b.js(f"app.open({json.dumps(proj.replace(os.sep, '/'))})")
            await asyncio.sleep(2)
            await b.js("app.viewer.home()")
            await asyncio.sleep(1.5)
            for t in (test_shell, test_draft, test_split, test_scale, test_combine):
                try:
                    await t(b, out)
                except Exception as exc:  # noqa: BLE001
                    check(f"{t.__name__} ran", False, repr(exc))
                    await b.js("app.dialog && app.closeDialog(false)")
            await b.shot(os.path.join(out, "final.png"))
            print(json.dumps(await b.js(MODEL)))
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
