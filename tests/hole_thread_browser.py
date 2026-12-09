"""Browser test for the Hole / Thread / Coil dialogs (roadmap Stage 1 / 1D).

    FORGE_URL=http://127.0.0.1:8907/ FORGE_CDP=9907 .venv/Scripts/python tests/hole_thread_browser.py [out_dir]

Needs a running CompuCAD server (FORGE_URL) and Edge. Opens a scratch project written to a temp dir (the user's
projects are not touched) and checks with real CDP mouse input:
  - Hole: clicking the top face adds a centre on that face (face body = target); the size list comes from
    GET /api/threads (M1.6 … M64, loose fit); Distance extent shows a depth arrow that writes `depth` when
    dragged; Flip makes the hole miss the body -> red banner, OK disabled; OK commits a valid hole.
  - Thread: clicking the shaft's cylindrical face stores a face reference, detects M8, the preview cuts the
    groove (volume drops), OK commits status ok; a thread dialog with no face shows "Select a cylindrical face".
  - Thread on a 6.8 mm hole detects M8 (internal).
  - Coil: height arrow + diameter knob; dragging the arrow writes `height`.
Screenshots go to out_dir (default: a temp dir). Exit code 0 when every check passes.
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
from manip_browser import ARROW, CDP, EDGE, SCR, URL, Browser  # noqa: E402

PROJECT = {
    "format": "cadproj", "version": 1, "name": "1D hole thread test", "units": "mm", "material": "PLA", "parameters": {},
    "features": [
        {"id": "bx", "type": "box", "size": [40, 30, 10], "operation": "new"},
        {"id": "cy", "type": "cylinder", "diameter": 8, "height": 16, "position": [40, 0, 0]},
        {"id": "nb", "type": "box", "size": [16, 16, 10], "position": [0, 40, 0], "operation": "new"},
        {"id": "ho", "type": "hole", "placement": "face", "face": {"ref": "face", "point": [0, 40, 10], "normal": [0, 0, 1], "body": "nb"},
         "points3d": [[0, 40, 10]], "diameter": 6.8, "extent": "all"},
    ],
    "bodies": {}, "rollback": None,
}

FAILS = []


def check(name, cond, got=None):
    print(("ok   " if cond else "FAIL ") + name + ("" if cond else f"   got: {got}"))
    if not cond:
        FAILS.append(name)


# status of the edited feature + body volumes of the model *with* it (what OK commits)
STATE = """(async () => { const d = app.dialog, f = d ? d.f : app.project.features[app.project.features.length - 1];
  const r = await fetch('/api/rebuild', { method: 'POST', headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ project: app.project, have: [...app.viewer.meshCache.keys()] }) });
  const p = await r.json();
  const st = p.features.find((s) => s.id === f.id) || {};
  const vol = {}; for (const b of p.bodies) vol[b.id] = +b.stats.volume.toFixed(2);
  return {f: JSON.parse(JSON.stringify(f)), status: st.status, message: st.message || '', vol,
          banner: d ? d.errEl.textContent : null, bannerCls: d ? d.errEl.className : null,
          okDisabled: d ? d.el.querySelector('[data-a=ok]').disabled : null, dialog: d && d.type,
          handles: app.viewer.getHandles()}; })()"""


async def wait_preview(b, s=2.5):
    await asyncio.sleep(s)


async def click_world(b, x, y, z):
    await b.click(*await b.js(f"{SCR}({x}, {y}, {z})"))


async def seg(b, label):
    ok = await b.js(f"""(() => {{ const bt = [...document.querySelectorAll('#dialog .seg button')].find((x) => x.textContent === {json.dumps(label)});
      if (!bt) return false; bt.click(); return true; }})()""")
    check(f"seg button '{label}' exists", ok)


async def test_hole(b, out):
    await b.js("app.openFeatureDialog('hole', null, {}, {noSwing: true})")
    await asyncio.sleep(1.5)
    n_sizes = await b.js("document.querySelectorAll('#dialog select[data-role=size] option').length")
    fits = await b.js("[...document.querySelectorAll('#dialog select[data-role=fit] option')].map((o) => o.value)")
    check("hole size list comes from /api/threads (Custom + M1.6..M64)", n_sizes >= 25, n_sizes)
    check("hole fits include loose", "loose" in (fits or []), fits)
    await click_world(b, 6, 5, 10)
    await wait_preview(b)
    s = await b.js(STATE)
    f = s["f"]
    check("click on the top face adds one hole centre on bx", len(f.get("points3d", [])) == 1 and f["face"]["body"] == "bx", f)
    check("hole preview ok, removes material (through all)", s["status"] == "ok" and s["vol"]["bx"] < 12000, s)
    await b.shot(os.path.join(out, "hole_through.png"))
    await seg(b, "Distance")
    await wait_preview(b)
    s = await b.js(STATE)
    check("Distance extent shows a depth arrow", [h["key"] for h in s["handles"]] == ["depth"] and s["handles"][0]["value"] == 10, s["handles"])
    a = await b.js(ARROW)
    # drag the arrow back toward the face (it points down into the body) -> smaller depth
    await b.drag(a["x"], a["y"], a["x"] - a["ux"] * 40, a["y"] - a["uy"] * 40)
    await wait_preview(b)
    s = await b.js(STATE)
    dep = float(s["f"]["depth"])
    check("dragging the depth arrow writes a smaller depth", 0 < dep < 10, s["f"].get("depth"))
    await b.shot(os.path.join(out, "hole_depth_arrow.png"))
    # Flip -> the hole goes up out of the body -> error banner, OK disabled
    await b.js("(() => { const row = [...document.querySelectorAll('#dialog .dlg-body > *')].find((r) => r.textContent.includes('Flip direction')); row.querySelector('input[type=checkbox]').click(); })()")
    await wait_preview(b, 3)
    s = await b.js(STATE)
    check("flipped hole: feature error 'try Flip'", s["status"] == "error" and "Flip" in s["message"], s["message"])
    check("flipped hole: red banner + OK disabled", "err" in (s["bannerCls"] or "") and s["okDisabled"] and "Flip" in s["banner"], (s["bannerCls"], s["banner"], s["okDisabled"]))
    await b.shot(os.path.join(out, "hole_flip_error.png"))
    await b.js("(() => { const row = [...document.querySelectorAll('#dialog .dlg-body > *')].find((r) => r.textContent.includes('Flip direction')); row.querySelector('input[type=checkbox]').click(); })()")
    await wait_preview(b, 3)
    # loose fit
    await b.js("(() => { const s = document.querySelector('#dialog select[data-role=fit]'); s.value = 'loose'; s.onchange(); })()")
    await wait_preview(b)
    s = await b.js(STATE)
    resolved = await b.js("(document.querySelector('#dialog [data-role=resolved]') || {}).textContent")
    check("loose fit M3 resolves to 3.6", s["f"]["standard"] == {"size": "M3", "fit": "loose"} and resolved == "⌀3.6", (s["f"].get("standard"), resolved))
    await b.js("app.closeDialog(true)")
    await asyncio.sleep(2.5)
    s = await b.js(STATE)
    check("OK commits a valid hole", s["dialog"] is None and s["status"] == "ok" and s["f"]["type"] == "hole", s)


async def test_thread(b, out):
    await b.js("app.openFeatureDialog('thread', null, {}, {noSwing: true})")
    await asyncio.sleep(2.5)
    s = await b.js(STATE)
    check("thread without a face: banner 'Select a cylindrical face', OK disabled",
          s["okDisabled"] and "cylindrical face" in (s["banner"] or ""), (s["banner"], s["okDisabled"]))
    await b.shot(os.path.join(out, "thread_no_face.png"))
    v0 = s["vol"]["cy"]
    await click_world(b, 44, 0, 8)  # side of the Ø8 shaft at x=40
    await wait_preview(b, 4)
    s = await b.js(STATE)
    f = s["f"]
    check("shaft face picked as a face reference, M8 detected", f.get("face") and f["face"].get("t") == "cylinder" and f.get("size") == "M8", f)
    check("thread preview ok and cuts the groove", s["status"] == "ok" and s["vol"]["cy"] < v0 - 50, (s["status"], s["message"], s["vol"].get("cy"), v0))
    size_val = await b.js("document.querySelector('#dialog select[data-role=size]').value")
    pitches = await b.js("[...document.querySelectorAll('#dialog select[data-role=pitch] option')].map((o) => o.textContent)")
    check("size dropdown shows M8 with coarse + fine pitches", size_val == "M8" and len(pitches) >= 2, (size_val, pitches))
    await b.shot(os.path.join(out, "thread_shaft.png"))
    await b.js("app.closeDialog(true)")
    await asyncio.sleep(3)
    s = await b.js(STATE)
    check("OK commits the thread (status ok)", s["dialog"] is None and s["status"] == "ok", (s["status"], s["message"]))
    # internal: the 6.8 mm hole in nb
    await b.js("app.openFeatureDialog('thread', null, {}, {noSwing: true})")
    await asyncio.sleep(1.5)
    v0 = s["vol"]["nb"]
    f = {}
    # the far wall of the hole, seen through its opening from the default iso view
    for (x, y, z) in [(-2.4, 42.4, 9), (-2.4, 42.4, 8), (-3.4, 40, 9.5), (0, 43.4, 9.5)]:
        await click_world(b, x, y, z)
        await wait_preview(b, 4)
        s = await b.js(STATE)
        f = s["f"]
        if f.get("face") and f["face"].get("internal"):
            break
    check("hole face picked: internal, Ø6.8 -> M8", f.get("face") and f["face"].get("internal") and f.get("size") == "M8", f)
    check("internal thread preview ok, cuts into the wall", s["status"] == "ok" and s["vol"]["nb"] < v0 - 5, (s["status"], s["message"], s["vol"].get("nb"), v0))
    await b.shot(os.path.join(out, "thread_internal.png"))
    await b.js("app.closeDialog(false)")
    await asyncio.sleep(2)


async def test_coil(b, out):
    await b.js("app.openFeatureDialog('coil', null, {position: ['0', '-60', '0']}, {noSwing: true})")
    await asyncio.sleep(3)
    s = await b.js(STATE)
    check("coil shows height arrow + diameter knob", [h["key"] for h in s["handles"]] == ["height", "diameter"]
          and s["handles"][0]["value"] == 25 and s["handles"][1]["value"] == 10, s["handles"])
    a = await b.js(ARROW)
    await b.drag(a["x"], a["y"], a["x"] + a["ux"] * 40, a["y"] + a["uy"] * 40)
    await wait_preview(b, 3)
    s = await b.js(STATE)
    h = float(s["f"].get("height") or 0)
    check("dragging the height arrow writes a larger height", h > 25, s["f"])
    check("coil preview ok", s["status"] == "ok", (s["status"], s["message"]))
    await seg(b, "Outside")
    await wait_preview(b, 3)
    s = await b.js(STATE)
    check("section position Outside", s["f"].get("sectionPosition") == "outside" and s["status"] == "ok", s["f"])
    await b.shot(os.path.join(out, "coil_handles.png"))
    await b.js("app.closeDialog(true)")
    await asyncio.sleep(2.5)


async def main(out):
    tmp = tempfile.mkdtemp()
    out = out or tmp
    os.makedirs(out, exist_ok=True)
    proj = os.path.join(tmp, "1d_hole_thread.cadproj.json")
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
            await b.call("Page.navigate", url=URL); await asyncio.sleep(4)
            for k in range(60):   # a cold headless Edge / a busy server can take a while to load the modules
                if await b.js("typeof app === 'object' && typeof app.open === 'function'"):
                    break
                if k % 20 == 19:
                    await b.call("Page.navigate", url=URL)
                await asyncio.sleep(0.5)
            # the app restores the server's current project on load: let that finish, then open ours and check it stuck
            for _ in range(40):
                if await b.js("!!(app.project && app.payload)"):
                    break
                await asyncio.sleep(0.5)
            for _ in range(5):
                await b.js(f"app.open({json.dumps(proj)})"); await asyncio.sleep(3)
                if await b.js(f"app.project && app.project.name === {json.dumps(PROJECT['name'])}"):
                    break
            await test_hole(b, out)
            await test_thread(b, out)
            await test_coil(b, out)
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
