"""Stage 5E in the browser: the parts library with real pointer drags.

    FORGE_URL=http://127.0.0.1:9201/ FORGE_CDP=10201 FORGE_NO_SLICER=1 .venv/Scripts/python tests/library_browser.py [out_dir]

Needs a running CompuCAD server (FORGE_URL) and Edge (helpers from tests/manip_browser.py / assembly_core_browser.py).
Own temp projects (copies of the regress fixtures), plus one user preset written to library/user/ and removed again:
  A. ASSEMBLE > Parts Library opens the panel with the presets.
  B. Drag "Print-in-place hinge" from the panel onto the box's back top edge (real pointer events): the snap glyph and
     the preview appear while the pointer rests; releasing opens the dialog with the edge length and 0.3 mm clearance;
     OK inserts the features + a revolute joint with limits 0..180 in ONE undo step; every feature ok.
  C. Undo removes the whole insert, redo brings it back; the timeline menu "Remove preset" takes the group out.
  D. Drag "Socket head screw" onto a hole wall of a plate: the dialog detects M3, OK adds a linked component + rigid joint.
  E. Save to Library (panel button) writes the plate as a user preset; it appears under My parts; dragging it onto a
     face of another project inserts it as a linked component.
  F. Drag "Pin hinge" onto the box's back top edge: the dialog offers the knuckle count and L = edge - 4; OK adds two
     linked leaves + a linked pin (three components), a revolute joint between the leaves (limits 0..180) and rigid
     joints, all solving, in ONE undo step; the lid stays closed at 0 and opens on the client.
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

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(errors="replace")

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from manip_browser import EDGE, URL, CDP, SCR, Browser, check, FAILS  # noqa: E402
from assembly_core_browser import wait_app, el_xy, click_el, right_click, menu, settle, view  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
USER_PRESET = os.path.join(ROOT, "library", "user", "Library_test_plate.preset.json")

STATE = """(() => ({features: app.payload.features.map((s) => [s.id, s.status, s.message || '']),
  n: app.project.features.length, joints: JSON.parse(JSON.stringify(app.project.joints || [])),
  pjoints: (app.payload.joints || []).map((j) => [j.id, j.status, j.message || '']),
  comps: JSON.parse(JSON.stringify(app.project.components || {})), presets: JSON.parse(JSON.stringify(app.project.presets || {})),
  params: Object.keys(app.project.parameters || {}), undo: app.undoStack.length}))()"""


def load(name):
    with open(os.path.join(ROOT, "tests", "regress", name), encoding="utf-8") as fh:
        d = json.load(fh)
    d.pop("expect", None)
    return d


def box_project():
    d = load("library_hinge_box.cadproj.json")
    for k in ("presets", "joints"):
        d.pop(k, None)
    d["features"] = [f for f in d["features"] if not f.get("preset")]
    d["parameters"] = {k: v for k, v in d["parameters"].items() if not k.startswith("H1_")}
    return d


def plate_project():
    d = load("library_screw_plate.cadproj.json")
    d.pop("presets", None)
    d.pop("joints", None)
    d.pop("components", None)
    return d


PV_SPY = """(() => { const s = window.__pvSpy = {n: 0, cur: 0, max: 0, busy: false};
  if (!window.__pvFetch) window.__pvFetch = window.fetch;
  window.fetch = async (...a) => { const u = String((a[0] && a[0].url) || a[0]); const pv = u.includes('/api/library/preview');
    if (pv) { s.n++; s.cur++; s.max = Math.max(s.max, s.cur); }
    try { return await window.__pvFetch(...a); } finally { if (pv) s.cur--; } };
  new MutationObserver(() => { const g = document.querySelector('#lib-glyph'); if (g && /Building preview/.test(g.textContent)) s.busy = true; })
    .observe(document.body, {subtree: true, childList: true, characterData: true});
  return 1; })()"""


async def open_project(b, path):
    await b.js(f"app.open({json.dumps(path.replace(os.sep, '/'))})")
    await asyncio.sleep(3)
    await b.js("app.scheduleSave = () => {}; 1")
    await settle(b, 0.5)


async def card_xy(b, name):
    return await el_xy(b, f"[...document.querySelectorAll('#lib-panel .lp-card')].find((c) => c.querySelector('.lp-name').textContent === {json.dumps(name)})")


async def pointer_drag(b, start, end, rest=2.5, steps=16):
    """Real pointer drag from a library card to a viewport point; rests on the target before releasing."""
    await b.mouse("mouseMoved", *start); await asyncio.sleep(0.1)
    await b.mouse("mousePressed", *start, "left", 1)
    for k in range(1, steps + 1):
        x = start[0] + (end[0] - start[0]) * k / steps
        y = start[1] + (end[1] - start[1]) * k / steps
        await b.mouse("mouseMoved", x, y, "left", 1); await asyncio.sleep(0.03)
    await b.mouse("mouseMoved", end[0] + 1, end[1], "left", 1); await asyncio.sleep(0.05)
    await b.mouse("mouseMoved", *end, "left", 1)
    await asyncio.sleep(rest)
    seen = await b.js("({glyph: document.querySelector('#lib-glyph') ? document.querySelector('#lib-glyph').className : null, "
                      "ghost: !!document.querySelector('#lib-ghost'), preview: app.viewer.featurePreview ? app.viewer.featurePreview.children.length : 0, "
                      "hover: app.viewer.hover ? app.viewer.hover.kind : null})")
    await b.mouse("mouseReleased", *end, "left", 0)
    await asyncio.sleep(1.5)
    return seen


async def wait_dialog(b):
    for _ in range(40):
        st = await b.js("(() => { const d = document.querySelector('#lib-dialog'); if (!d) return null; const s = d.querySelector('.ld-status'); "
                        "return {status: s.textContent, ok: !d.querySelector('[data-ok]').disabled, vals: Object.fromEntries([...d.querySelectorAll('[data-p]')].map((x) => [x.dataset.p, x.value]))}; })()")
        if st and st["status"] and st["status"] not in ("Previewing…", "Building preview…"):
            return st
        await asyncio.sleep(0.5)
    return st


async def run(b, out, tmp):
    box_path = os.path.join(tmp, "box.cadproj.json")
    json.dump(box_project(), open(box_path, "w"))
    plate_path = os.path.join(tmp, "plate.cadproj.json")
    json.dump(plate_project(), open(plate_path, "w"))
    await open_project(b, box_path)
    await b.js("window.confirm = () => true; 1")

    # A ---------------------------------------------------------------- panel
    check("A: ASSEMBLE toolbar has Parts Library", await click_el(b, "document.querySelector('.tbtn[data-tool=library]')", 1.5))
    names = await b.js("[...document.querySelectorAll('#lib-panel .lp-card .lp-name')].map((x) => x.textContent)")
    check("A: panel lists the presets", all(n in names for n in ("Print-in-place hinge", "Heat-set insert boss", "Lid lip and groove", "Socket head screw", "Hex nut", "Washer", "Dowel pin")), names)
    await b.shot(os.path.join(out, "a_panel.png"))

    # B ---------------------------------------------------------------- drag the hinge onto the back top edge
    await view(b, [0.35, 1.0, 0.55])
    # B0: rest on three edges in turn: previews supersede each other (never two requests in flight), the glyph says
    # "Building preview…" while one runs; releasing over the panel cancels
    await b.js(PV_SPY)
    start = await card_xy(b, "Print-in-place hinge")
    pts = [await b.js(f"{SCR}(20, 30, 19.6)"), await b.js(f"{SCR}(20, 0, 19.6)"), await b.js(f"{SCR}(0, 15, 19.6)")]
    await b.mouse("mouseMoved", *start); await asyncio.sleep(0.1)
    await b.mouse("mousePressed", *start, "left", 1)
    for p in pts:
        for k in range(1, 9):
            await b.mouse("mouseMoved", p[0] + (k - 8) * 3, p[1], "left", 1); await asyncio.sleep(0.02)
        await asyncio.sleep(0.45)
    await asyncio.sleep(2.5)
    await b.mouse("mouseMoved", *start, "left", 1); await asyncio.sleep(0.1)
    await b.mouse("mouseReleased", *start, "left", 0); await asyncio.sleep(0.5)
    spy = await b.js("(() => { window.fetch = window.__pvFetch; return window.__pvSpy; })()")
    check("B0: hovering edges: previews sent one at a time (max 1 in flight), 'Building preview…' shown", spy and spy["n"] >= 1
          and spy["max"] == 1 and spy["busy"], spy)
    check("B0: released over the panel: no dialog, no preview left", not await b.js("!!document.querySelector('#lib-dialog')")
          and await b.js("app.viewer.featurePreview ? app.viewer.featurePreview.children.length : 0") == 0)
    s0 = await b.js(STATE)
    start = await card_xy(b, "Print-in-place hinge")
    end = await b.js(f"{SCR}(20, 30, 19.6)")
    seen = await pointer_drag(b, start, end)
    check("B: while dragging: ghost, snap glyph ok, edge highlighted, preview drawn", seen["ghost"] and seen["glyph"] == "ok" and seen["hover"] == "edge" and seen["preview"] > 0, seen)
    await b.shot(os.path.join(out, "b_drop_preview.png"))
    st = await wait_dialog(b)
    check("B: dialog opens with the edge length and 0.3 mm clearance", st and st["vals"].get("L") == "40" and st["vals"].get("gap") == "0.3", st)
    check("B: preview ok in the dialog (OK enabled)", st and st["ok"] and st["status"].startswith("Adds"), st)
    check("B: 'Print open and flat' option shown and on", await b.js("(() => { const o = document.querySelector('#lib-dialog [data-o=flat]'); return !!o && o.checked; })()"))
    await b.shot(os.path.join(out, "b_dialog.png"))
    await click_el(b, "document.querySelector('#lib-dialog [data-ok]')", 1.0)
    await settle(b, 2.5)
    s1 = await b.js(STATE)
    added = [f for f in s1["features"] if f[0].startswith("H1_")]
    check("B: hinge features inserted, every feature ok", len(added) >= 15 and all(f[1] == "ok" for f in s1["features"]), [f for f in s1["features"] if f[1] != "ok"])
    j = next((x for x in s1["joints"] if x.get("preset") == "H1"), None)
    check("B: revolute joint with limits 0..180", j and j["type"] == "revolute" and j["limits"]["rot"]["min"] == "0" and j["limits"]["rot"]["max"] == "180", j)
    check("B: joint solves ok", all(x[1] == "ok" for x in s1["pjoints"]), s1["pjoints"])
    check("B: one undo step for the insert", s1["undo"] == s0["undo"] + 1, (s0["undo"], s1["undo"]))
    check("B: preview cleared after OK", await b.js("app.viewer.featurePreview ? app.viewer.featurePreview.children.length : 0") == 0)
    # drive the lid open on the client (no rebuild) and look at it
    await b.js("(() => { const pl = app.jointSolveClient({j1: {rot: 90}}, {clamp: true}); app._livePlace = pl; app.applyPlacements(); return 1; })()")
    await asyncio.sleep(0.5)
    await b.shot(os.path.join(out, "b_open_90.png"))
    await b.js("app._livePlace = null; app.applyPlacements(); 1")

    # C ---------------------------------------------------------------- undo / redo / remove group
    await b.js("app.undo()"); await settle(b, 2)
    s2 = await b.js(STATE)
    check("C: undo removes the whole insert", s2["n"] == s0["n"] and not s2["joints"] and not s2["presets"], (s2["n"], s0["n"]))
    await b.js("app.redo()"); await settle(b, 2)
    s3 = await b.js(STATE)
    check("C: redo brings it back", s3["n"] == s1["n"] and s3["presets"].get("H1"), s3["n"])
    row = "document.querySelector('#timeline .tl-item[data-fid=\"H1_eb\"]')"
    xy = await el_xy(b, row)
    if xy:
        await right_click(b, *xy)
        ok = await menu(b, "Remove preset")
    else:
        ok = False
    await settle(b, 2)
    s4 = await b.js(STATE)
    check("C: Remove preset (timeline menu) takes the group out", ok and s4["n"] == s0["n"] and not s4["joints"] and not any(p.startswith("H1_") for p in s4["params"]), (ok, s4["n"]))

    # D ---------------------------------------------------------------- screw into a hole
    await open_project(b, plate_path)
    await view(b, [0.6, -1.0, 1.2])
    if not await b.js("!!document.querySelector('#lib-panel')"):
        await click_el(b, "document.querySelector('.tbtn[data-tool=library]')", 1.5)
    start = await card_xy(b, "Socket head screw")
    end = await b.js(f"{SCR}(10, 11.7, 4.0)")
    seen = await pointer_drag(b, start, end)
    check("D: hole wall accepted (glyph ok)", seen["glyph"] == "ok", seen)
    st = await wait_dialog(b)
    check("D: dialog detects M3 from the hole", st and st["vals"].get("size") == "M3" and st["vals"].get("D") == "3", st)
    await click_el(b, "document.querySelector('#lib-dialog [data-ok]')", 1.0)
    await settle(b, 2.5)
    s5 = await b.js(STATE)
    comp = next((c for c in s5["comps"].values() if c.get("preset")), None)
    check("D: linked screw component + rigid joint", comp and comp["source"]["file"].endswith("screw_shcs.preset.json") and any(x[1] == "ok" for x in s5["pjoints"]), (comp, s5["pjoints"]))
    await b.shot(os.path.join(out, "d_screw.png"))

    # E ---------------------------------------------------------------- save to library, drop into another project
    await b.js("app.undo()"); await settle(b, 1.5)
    await b.js("app.project.name = 'Library test plate'; 1")
    await click_el(b, "document.querySelector('#lib-panel [data-save]')", 1.0)
    await click_el(b, "[...document.querySelectorAll('#modal .m-foot button')].find((x) => x.textContent === 'Save')", 2.0)
    check("E: user preset file written", os.path.exists(USER_PRESET), USER_PRESET)
    names = await b.js("[...document.querySelectorAll('#lib-panel .lp-card .lp-name')].map((x) => x.textContent)")
    check("E: it is listed in the panel", "Library test plate" in names, names)
    await open_project(b, box_path)
    await view(b, [1, -1.2, 0.9])
    if not await b.js("!!document.querySelector('#lib-panel')"):
        await click_el(b, "document.querySelector('.tbtn[data-tool=library]')", 1.5)
    start = await card_xy(b, "Library test plate")
    end = await b.js(f"{SCR}(20, 15, 23.3)")
    seen = await pointer_drag(b, start, end)
    st = await wait_dialog(b)
    check("E: dialog for the saved part (parameter T)", st and "T" in st["vals"], st)
    await click_el(b, "document.querySelector('#lib-dialog [data-ok]')", 1.0)
    await settle(b, 2.5)
    s6 = await b.js(STATE)
    comp = next((c for c in s6["comps"].values() if c.get("preset")), None)
    check("E: the saved part is inserted as a linked component", comp and comp["source"]["file"].endswith("Library_test_plate.preset.json"), comp)
    check("E: its joint solves", all(x[1] == "ok" for x in s6["pjoints"]), s6["pjoints"])
    await b.shot(os.path.join(out, "e_user_preset.png"))

    # F ---------------------------------------------------------------- pin hinge (two printed leaves + pin)
    await open_project(b, box_path)
    await view(b, [0.35, 1.0, 0.55])
    if not await b.js("!!document.querySelector('#lib-panel')"):
        await click_el(b, "document.querySelector('.tbtn[data-tool=library]')", 1.5)
    s0 = await b.js(STATE)
    start = await card_xy(b, "Pin hinge")
    end = await b.js(f"{SCR}(20, 30, 19.6)")
    seen = await pointer_drag(b, start, end)
    check("F: pin hinge: edge accepted (glyph ok)", seen["glyph"] == "ok", seen)
    st = await wait_dialog(b)
    check("F: dialog: L = edge - 4, knuckle choice shown", st and st["vals"].get("L") == "36"
          and await b.js("!!document.querySelector('#lib-dialog [data-o=knuckles]')"), st)
    check("F: preview ok in the dialog (OK enabled)", st and st["ok"], st)
    await click_el(b, "document.querySelector('#lib-dialog [data-ok]')", 1.0)
    await settle(b, 3.0)
    s7 = await b.js(STATE)
    new = {k: c for k, c in s7["comps"].items() if c.get("preset")}
    files = sorted(os.path.basename(c["source"]["file"]) for c in new.values() if c.get("source"))
    check("F: two linked leaves + a linked pin", files == ["pin_hinge_leaf.preset.json", "pin_hinge_leaf.preset.json", "pin_hinge_pin.preset.json"], files)
    pj = [x for x in s7["joints"] if x.get("preset")]
    rev = [x for x in pj if x["type"] == "revolute"]
    check("F: one revolute joint between the leaves (limits 0..180) + rigid joints", len(rev) == 1 and rev[0]["limits"]["rot"]["min"] == "0"
          and rev[0]["limits"]["rot"]["max"] == "180" and len(pj) >= 3 and all(x["type"] in ("revolute", "rigid") for x in pj), pj)
    check("F: every joint solves ok, components without errors", all(x[1] == "ok" for x in s7["pjoints"])
          and all(c.get("status") != "error" for c in (await b.js("app.payload.components || []"))), s7["pjoints"])
    check("F: one undo step for the insert", s7["undo"] == s0["undo"] + 1, (s0["undo"], s7["undo"]))
    await b.shot(os.path.join(out, "f_pin_hinge.png"))
    jid = rev[0]["id"] if rev else "x"
    await b.js(f"(() => {{ const pl = app.jointSolveClient({{{json.dumps(jid)}: {{rot: 100}}}}, {{clamp: true}}); app._livePlace = pl; app.applyPlacements(); return 1; }})()")
    await asyncio.sleep(0.5)
    await b.shot(os.path.join(out, "f_pin_hinge_open.png"))
    await b.js("app._livePlace = null; app.applyPlacements(); 1")


async def main(out):
    tmp = tempfile.mkdtemp()
    out = out or tmp
    os.makedirs(out, exist_ok=True)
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
            check("app loaded", await wait_app(b))
            await asyncio.sleep(1)
            await run(b, out, tmp)
            for line in b.logs:
                print(line)
            check("no JS exceptions / console errors", not b.logs, len(b.logs))
    finally:
        if os.path.exists(USER_PRESET):
            os.remove(USER_PRESET)
        subprocess.run(["taskkill", "/T", "/F", "/PID", str(proc.pid)], capture_output=True)
        proc.kill()
        subprocess.run(["powershell", "-NoProfile", "-Command", "Get-CimInstance Win32_Process -Filter \"Name='msedge.exe'\" | Where-Object { $_.CommandLine -like "
                        f"'*{prof}*' }} | ForEach-Object {{ Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }}"], capture_output=True)
    print(f"screenshots: {out}")
    print("PASSED" if not FAILS else f"FAILED: {len(FAILS)} check(s)")
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main(sys.argv[1] if len(sys.argv) > 1 else None)))
