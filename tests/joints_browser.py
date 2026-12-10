"""Stage 5A joints end to end in the browser, with real clicks.

    FORGE_URL=http://127.0.0.1:9191/ FORGE_CDP=10191 .venv/Scripts/python tests/joints_browser.py [out_dir]

Needs a running CompuCAD server (FORGE_URL) and Edge (helpers from tests/manip_browser.py). Opens a scratch project
(Box 40 x 30 x 20 at the origin, Lid 40 x 30 x 3 at y = 60, Block 10 x 10 x 10 at x = 70) and:
  1. Browser tree: New Component from each body (c1 Box, c2 Lid, c3 Block); Ground c1.
  2. ASSEMBLE > Joint: hover the Lid's bottom face near its front edge (preview triad on the edge midpoint snap), click;
     then the Box's top face near its front edge; motion Revolute (axis defaults to X for two edge midpoints),
     Rotation 90: the Lid stands upright on the hinge edge (payload placement), OK. One undo step, no timeline entry,
     the joint is listed in the Joints folder, its glyph is drawn.
  3. Edit the joint (double-click the row): the origin triads and the rotation handle show; set 45; Play motion runs
     and restores; OK writes 45.
  4. Move on the Lid's component only moves it along the joint (5B, see motion_browser.py); Suppress from the row menu puts the Lid back
     at its captured position, Unsuppress brings the joint back.
  5. As-built Joint: click the Block (component 1), then the Box's right face centre: the Block keeps its place
     (identity placement), the joint is stored asBuilt with B's origin on the Box's right face.
  6. Rigid Group of the Lid and the Block (both already jointed): the over-constrained error shows, OK stays blocked,
     Cancel stores nothing.
  7. Joint Origin (timeline feature) on the Box's right face centre: feature ok, payload jointOrigins frame there.
  The page logs no JS exception or console.error.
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
from manip_browser import EDGE, URL, CDP, Browser, check, FAILS  # noqa: E402

PROJECT = {
    "format": "cadproj", "version": 1, "name": "Stage 5A joints", "units": "mm", "material": "PLA",
    "parameters": {},
    "features": [
        {"id": "b1", "type": "box", "name": "Box", "size": [40, 30, 20], "position": [0, 0, 0], "centered": False, "operation": "new"},
        {"id": "b2", "type": "box", "name": "Lid", "size": [40, 30, 3], "position": [0, 60, 0], "centered": False, "operation": "new"},
        {"id": "b3", "type": "box", "name": "Block", "size": [10, 10, 10], "position": [70, 0, 0], "centered": False, "operation": "new"},
    ],
    "bodies": {"b1": {"name": "Box", "color": "#7fa7c9"}, "b2": {"name": "Lid", "color": "#c49a6c"}, "b3": {"name": "Block", "color": "#9ac97f"}},
    "rollback": None,
}

OK = "document.querySelector('#dialog [data-a=ok]')"
UPRIGHT = [1, 0, 0, 0, 0, 0, -1, 0, 0, 1, 0, -40, 0, 0, 0, 1]
# model point of a body -> page px where it is drawn (its component placement applied)
SCR = """((bid, x, y, z) => { const V = app.viewer, r = V.canvas.getBoundingClientRect(); const p = new (V.target.constructor)(x, y, z);
  const M = app.bodyMatrix(bid); if (M) p.applyMatrix4(M); const s = V.toScreen(p); return [s.x + r.left, s.y + r.top]; })"""


def close(a, b, tol):
    return a is not None and b is not None and len(a) == len(b) and all(abs(x - y) <= tol for x, y in zip(a, b))


async def wait_app(b):
    for _ in range(120):
        if await b.js("typeof window.app === 'object' && !!window.app && typeof window.app.open === 'function'"):
            return True
        await asyncio.sleep(0.5)
    return False


async def el_xy(b, expr):
    return await b.js(f"(() => {{ const e = {expr}; if (!e) return null; e.scrollIntoView({{block: 'nearest'}}); const r = e.getBoundingClientRect(); return [r.left + r.width / 2, r.top + r.height / 2]; }})()")


async def click_el(b, expr, wait=0.6):
    xy = await el_xy(b, expr)
    if xy is None:
        return False
    await b.click(*xy)
    await asyncio.sleep(wait)
    return True


async def right_click(b, x, y, wait=0.8):
    await b.mouse("mouseMoved", x, y); await asyncio.sleep(0.15)
    await b.mouse("mousePressed", x, y, button="right", buttons=2)
    await b.mouse("mouseReleased", x, y, button="right", buttons=0)
    await asyncio.sleep(wait)


async def menu(b, text_prefix):
    return await click_el(b, f"[...document.querySelectorAll('#ctx-menu button')].find((x) => x.offsetParent && x.textContent.startsWith({json.dumps(text_prefix)}))", 1.0)


async def view(b, d):
    await b.js(f"(() => {{ const V = app.viewer, T = V.target.constructor; V.setView(new T({d[0]}, {d[1]}, {d[2]}), new T(0, 0, 1)); }})()")
    await asyncio.sleep(0.8)
    await b.js("app.viewer.fit()")
    await asyncio.sleep(0.8)


async def settle(b, extra=0.5):
    for _ in range(80):
        if not await b.js("!!(app._rbBusy || app._pvT)"):
            break
        await asyncio.sleep(0.25)
    await asyncio.sleep(extra)


async def placement(b, cid):
    return await b.js(f"(app.payload.placements || {{}})[{json.dumps(cid)}] || null")


async def drawn(b, bid):
    return await b.js(f"""(() => {{ const x = app.viewer.bodies.get({json.dumps(bid)}); if (!x || x.mesh.matrixAutoUpdate) return null; const e = x.mesh.matrix.elements;
      return [e[0], e[4], e[8], e[12], e[1], e[5], e[9], e[13], e[2], e[6], e[10], e[14], e[3], e[7], e[11], e[15]]; }})()""")


async def new_component_from_row(b, body_name):
    row = f"[...document.querySelectorAll('#browser-tree .tnode')].find((x) => x.querySelector('.name') && x.querySelector('.name').textContent === {json.dumps(body_name)} && x.querySelector('.swatch'))"
    await click_el(b, row)
    xy = await el_xy(b, "document.querySelector('#browser-tree .tsection[data-section=components]')")
    await right_click(b, *xy)
    return await menu(b, "New Component from 1 selected")


async def type_into(b, sel, text):
    """Focus an input (real click), select all, type, Enter."""
    ok = await click_el(b, sel, 0.3)
    await b.js(f"(() => {{ const i = {sel}; i.select(); return 1; }})()")
    for ch in text:
        await b.call("Input.insertText", text=ch)
    await b.key("Enter")
    await asyncio.sleep(0.3)
    return ok


async def pick_point(b, bid, p, tag, expect_kind):
    """Hover then click a model point of body bid; returns the snap seen while hovering."""
    xy = await b.js(f"{SCR}({json.dumps(bid)}, {p[0]}, {p[1]}, {p[2]})")
    await b.mouse("mouseMoved", xy[0] - 6, xy[1] - 4); await asyncio.sleep(0.2)
    await b.mouse("mouseMoved", *xy); await asyncio.sleep(0.4)
    hov = await b.js("app._jointHover ? {kind: app._jointHover.kind, comp: app._jointHover.comp, p: app._jointHover.p} : null")
    tri = await b.js("app.viewer.getJointTriads().filter((t) => t.hover).length")
    check(f"{tag}: hovering shows the {expect_kind} snap with a preview triad", hov and hov["kind"] == expect_kind and tri == 1, (hov, tri))
    await b.click(*xy)
    await asyncio.sleep(0.6)
    return hov


async def run(b, out):
    await view(b, (1, -1.3, 1))
    for name in ("Box", "Lid", "Block"):
        await new_component_from_row(b, name)
        await settle(b, 1.2)
    comps = await b.js("JSON.parse(JSON.stringify(app.project.components || {}))")
    check("three components from the bodies", [comps.get(c, {}).get("bodies") for c in ("c1", "c2", "c3")] == [["b1"], ["b2"], ["b3"]], comps)
    await right_click(b, *await el_xy(b, "document.querySelector('#browser-tree .tcomp[data-comp=c1]')"))
    await menu(b, "Ground")
    await settle(b, 1)
    check("Box grounded", await b.js("!!app.project.components.c1.grounded"))
    await b.js("app.activateComponent(null); 1")
    await settle(b, 0.5)

    # ---- 2. Joint dialog with real picks
    n0 = await b.js("app.project.features.length")
    u0 = await b.js("app.undoStack.length")
    btn = await click_el(b, "document.querySelector('.tbtn[data-tool=joint]')", 1.2)
    check("ASSEMBLE > Joint opens the joint dialog", btn and await b.js("app.dialog && app.dialog.type") == "joint")
    check("dialog asks for component 1 first (OK blocked)", await b.js("app.dialog.activeField === 'a' && app.dialog.okBlocked"))
    await view(b, (1, -1.3, -1))   # from below: the Lid's bottom face
    await pick_point(b, "b2", [20, 61, 0], "Lid bottom", "edge_mid")
    a = await b.js("JSON.parse(JSON.stringify(app.dialog.f.a))")
    check("A: Lid component, edge midpoint on its bottom face (local, named)", a.get("component") == "c2" and a["origin"]["kind"] == "edge_mid"
          and a["origin"]["face"].get("tag") == "b2/bottom" and sorted(a["origin"]["edge"].get("ft") or []) == ["b2/bottom", "b2/front"]
          and close(a["origin"]["edge"]["m"], [20, 60, 0], 1e-4), a)
    check("then the field for component 2 is active", await b.js("app.dialog.activeField") == "b")
    await view(b, (1, -1.3, 1))
    await pick_point(b, "b1", [20, 1, 20], "Box top", "edge_mid")
    await settle(b, 1.5)
    bb = await b.js("JSON.parse(JSON.stringify(app.dialog.f.b))")
    check("B: Box component, edge midpoint on its top face", bb.get("component") == "c1" and bb["origin"]["kind"] == "edge_mid"
          and bb["origin"]["face"].get("tag") == "b1/top" and close(bb["origin"]["edge"]["m"], [20, 0, 20], 1e-4), bb)
    pl = await placement(b, "c2")
    check("rigid preview: the Lid lands on the Box (hinge edges meet, lid closed)", close(pl, [1, 0, 0, 0, 0, 1, 0, -60, 0, 0, 1, 20, 0, 0, 0, 1], 1e-6), pl)
    await asyncio.sleep(0.6)
    check("... and is drawn there after the glide", close(await drawn(b, "b2"), pl, 1e-6), await drawn(b, "b2"))
    await click_el(b, "[...document.querySelectorAll('#dialog .seg button')].find((x) => x.textContent === 'Revolute')", 0.8)
    f = await b.js("JSON.parse(JSON.stringify(app.dialog.f))")
    check("Revolute chosen, axis defaults to X (two edge midpoints)", f["type"] == "revolute" and f.get("axis") == "x", (f["type"], f.get("axis")))
    await type_into(b, "document.querySelector('#dialog [data-jv=rot] input')", "90")
    await settle(b, 1.5)
    pl = await placement(b, "c2")
    check("Rotation 90: the Lid stands upright on the hinge edge", close(pl, UPRIGHT, 1e-6), pl)
    st = await b.js("app.dialog.errEl.className")
    check("dialog status ok (no error)", "err" not in st and not await b.js("app.dialog.okBlocked"), st)
    await b.shot(os.path.join(out, "2_joint_dialog.png"))
    await click_el(b, OK, 1.0)
    await settle(b, 1.5)
    s = await b.js("({dlg: !!app.dialog, n: app.project.features.length, j: JSON.parse(JSON.stringify(app.project.joints || [])), u: app.undoStack.length})")
    check("OK: one joint stored, no timeline entry, one undo step", not s["dlg"] and len(s["j"]) == 1 and s["n"] == n0 and s["u"] == u0 + 1, s)
    j = s["j"][0] if s["j"] else {}
    check("stored joint: revolute about X, value 90", j.get("type") == "revolute" and j.get("axis") == "x" and str((j.get("value") or {}).get("rot")) == "90", j)
    check("Lid drawn upright after OK", close(await drawn(b, "b2"), UPRIGHT, 1e-6))
    rows = await b.js("[...document.querySelectorAll('#browser-tree .tjoint')].map((x) => x.dataset.joint)")
    check("Joints folder lists the joint", rows == [j.get("id")], rows)
    gl = await b.js("app.viewer.jointGlyphData")
    check("joint glyph drawn at the hinge (world (20, 0, 20))", gl and len(gl) == 1 and close(gl[0]["o"], [20, 0, 20], 1e-6) and gl[0]["status"] == "ok", gl)
    await b.shot(os.path.join(out, "2b_after_ok.png"))

    # ---- 3. edit: triads, handle, value 45, play
    await b.js("(() => { const r = document.querySelector('#browser-tree .tjoint'); r.dispatchEvent(new MouseEvent('dblclick', {bubbles: true})); return 1; })()")
    await settle(b, 1.2)
    check("double-click the row edits the joint", await b.js("app.dialog && app.dialog.type === 'joint' && app.dialog.f.id") == j.get("id"))
    tri = await b.js("app.viewer.getJointTriads().filter((t) => t.side)")
    check("both origin triads drawn at the hinge", len(tri) == 2 and all(close(t["o"], [20, 0, 20], 1e-5) for t in tri), tri)
    hk = await b.js("app.viewer.getHandles().map((h) => h.key)")
    check("rotation handle shown", hk == ["jv.rot"], hk)
    await type_into(b, "document.querySelector('#dialog [data-jv=rot] input')", "45")
    await settle(b, 1.5)
    pl45 = await placement(b, "c2")
    c45 = 2 ** 0.5 / 2
    # world = T(20,0,20) . Rx(45) . T(-20,-60,0)
    exp45 = [1, 0, 0, 0, 0, c45, -c45, -60 * c45, 0, c45, c45, 20 - 60 * c45, 0, 0, 0, 1]
    check("Rotation 45 placement", close(pl45, exp45, 1e-6), pl45)
    await click_el(b, "document.querySelector('#dialog [data-a=play]')", 0.7)
    playing = await b.js("!!app._jointPlay")
    mid = await drawn(b, "b2")
    check("Play motion animates the Lid (client side)", playing and mid and not close(mid, pl45, 1e-3), (playing, mid))
    for _ in range(30):
        if not await b.js("!!app._jointPlay"):
            break
        await asyncio.sleep(0.25)
    check("play ends and the Lid is back at 45", not await b.js("!!app._jointPlay") and close(await drawn(b, "b2"), pl45, 1e-6))
    await click_el(b, OK, 1.0)
    await settle(b, 1.5)
    check("edit saved: value 45", await b.js("String(app.project.joints[0].value.rot)") == "45")

    # ---- 4. no free move of a jointed component; suppress / unsuppress
    await right_click(b, *await el_xy(b, "document.querySelector('#browser-tree .tcomp[data-comp=c2]')"))
    await menu(b, "Move")
    check("Move on the jointed Lid starts a move constrained to the joint (5B): triad shown", await b.js("!!(app.compMove && app.compMove.jplan)") and await b.js("app.viewer.getHandles().length") > 0)
    await b.js("app.endComponentMove(true); 1")
    await right_click(b, *await el_xy(b, "document.querySelector('#browser-tree .tjoint')"))
    await menu(b, "Suppress")
    await settle(b, 1.5)
    check("suppressed joint: the Lid is back at its captured position", await b.js("app.project.joints[0].suppressed === true")
          and close(await placement(b, "c2"), [1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1], 1e-9)
          and await b.js("app.payload.joints[0].status") == "suppressed")
    await right_click(b, *await el_xy(b, "document.querySelector('#browser-tree .tjoint')"))
    await menu(b, "Unsuppress")
    await settle(b, 1.5)
    check("unsuppressed: joint drives the Lid again", close(await placement(b, "c2"), pl45, 1e-6))

    # ---- 5. as-built joint: Block keeps its place
    await click_el(b, "document.querySelector('.tbtn[data-tool=joint_asbuilt]')", 1.2)
    check("As-built Joint dialog", await b.js("app.dialog && app.dialog.type") == "joint_asbuilt")
    xy = await b.js(f"{SCR}('b3', 75, 5, 10)")
    await b.click(*xy); await asyncio.sleep(0.6)
    check("component 1 = Block (component only)", await b.js("JSON.stringify(app.dialog.f.a)") == json.dumps({"component": "c3", "origin": None}, separators=(",", ":")))
    await pick_point(b, "b1", [40, 12, 8], "Box right face centre", "face_center")
    await settle(b, 1.5)
    f = await b.js("JSON.parse(JSON.stringify(app.dialog.f))")
    check("B origin: Box right face centre", f["b"]["component"] == "c1" and f["b"]["origin"]["kind"] == "face_center" and f["b"]["origin"]["face"].get("tag") == "b1/right", f["b"])
    pl3 = await placement(b, "c3")
    check("as-built: the Block stays where it is (identity)", close(pl3, [1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1], 1e-6), pl3)
    await click_el(b, OK, 1.0)
    await settle(b, 1.5)
    js = await b.js("JSON.parse(JSON.stringify(app.project.joints))")
    st = await b.js("app.payload.joints.map((r) => [r.id, r.status])")
    check("as-built joint stored (asBuilt, revolute) and both joints ok", len(js) == 2 and js[1].get("asBuilt") is True and js[1]["type"] == "revolute"
          and all(x[1] == "ok" for x in st), (js[-1], st))
    feats = await b.js("app.payload.features.map((s) => s.status)")
    check("every feature still ok", all(x == "ok" for x in feats), feats)
    await b.shot(os.path.join(out, "5_as_built.png"))

    # ---- 6. rigid group of two jointed components = over-constrained: error shown, OK blocked, Cancel restores
    await b.js("app.runTool('rigid_group'); 1")
    await asyncio.sleep(1.0)
    check("Rigid Group dialog", await b.js("app.dialog && app.dialog.type") == "rigid_group")
    for bid, p in (("b2", [20, 70, 3]), ("b3", [75, 5, 10])):
        await b.click(*await b.js(f"{SCR}({json.dumps(bid)}, {p[0]}, {p[1]}, {p[2]})")); await asyncio.sleep(0.8)
    await settle(b, 1.5)
    st = await b.js("({c: JSON.parse(JSON.stringify(app.dialog.f.components)), cls: app.dialog.errEl.className, msg: app.dialog.errEl.textContent, blocked: app.dialog.okBlocked})")
    check("rigid group Lid + Block: over-constrained error shown, OK blocked", st["c"] == ["c2", "c3"] and "err" in st["cls"]
          and "over-constrains" in st["msg"] and st["blocked"], st)
    await click_el(b, "document.querySelector('#dialog [data-a=cancel]')", 1.0)
    await settle(b, 1)
    check("Cancel: no rigid group stored", not await b.js("!!(app.project.rigidGroups && app.project.rigidGroups.length)"))

    # ---- 7. Joint Origin timeline feature on the Box's right face
    n0 = await b.js("app.project.features.length")
    await b.js("app.runTool('joint_origin'); 1")
    await asyncio.sleep(1.0)
    check("Joint Origin dialog (timeline feature)", await b.js("app.dialog && app.dialog.type") == "joint_origin")
    await pick_point(b, "b1", [40, 12, 8], "Joint Origin on the Box's right face", "face_center")
    await settle(b, 1.5)
    await click_el(b, OK, 1.0)
    await settle(b, 1.5)
    s = await b.js("({n: app.project.features.length, f: JSON.parse(JSON.stringify(app.project.features[app.project.features.length - 1])), st: app.payload.features[app.payload.features.length - 1], jo: app.payload.jointOrigins})")
    fid = s["f"].get("id")
    check("Joint Origin feature added and ok, frame at the right face centre (+X normal)", s["n"] == n0 + 1 and s["f"].get("type") == "joint_origin"
          and s["st"]["status"] == "ok" and s["jo"] and close(s["jo"][fid]["frame"][3::4][:3], [40, 15, 10], 1e-6)
          and close([s["jo"][fid]["frame"][2], s["jo"][fid]["frame"][6], s["jo"][fid]["frame"][10]], [1, 0, 0], 1e-9), s)


async def main(out):
    tmp = tempfile.mkdtemp()
    out = out or tmp
    os.makedirs(out, exist_ok=True)
    proj = os.path.join(tmp, "joints.cadproj.json")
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
            check("app loaded", await wait_app(b))
            await asyncio.sleep(1)
            await b.js(f"app.open({json.dumps(proj.replace(os.sep, '/'))})"); await asyncio.sleep(3)
            await b.js("app.scheduleSave = () => {}; 1")
            await run(b, out)
            for line in b.logs:
                print(line)
            check("no JS exceptions / console errors", not b.logs, len(b.logs))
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
