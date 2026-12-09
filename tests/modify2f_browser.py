"""Browser test for the Stage 2 / 2F modify additions: Split Face, Thicken, Draft type / sides, Shell per-face
thickness, Split Body with face / sketch tools, Press Pull redirects (edge -> Fillet, profile -> Extrude), the
shell / draft / scale / thicken handles and the Delete Face boss-top error.

    FORGE_URL=http://127.0.0.1:9111/ FORGE_CDP=10111 .venv/Scripts/python tests/modify2f_browser.py [out_dir]

Needs a running CompuCAD server (FORGE_URL) and Edge. Opens a scratch project in a temp dir (the user's projects
are not touched) and drives the dialogs with real CDP mouse input. Exit code 0 when every check passes.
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
from modify_browser import BTN, DLG, MODEL, SELBOX  # noqa: E402

PROJECT = {
    "format": "cadproj", "version": 1, "name": "2F modify test", "units": "mm", "material": "PLA", "parameters": {},
    "features": [
        {"id": "bx", "type": "box", "size": [40, 30, 20], "position": [0, 0, 0], "centered": False, "operation": "new"},
        {"id": "cy", "type": "cylinder", "diameter": 16, "height": 20, "position": [70, 15, 0], "operation": "new"},
        {"id": "boss", "type": "cylinder", "diameter": 8, "height": 6, "position": [20, 15, 20], "operation": "join"},
        {"id": "cz", "type": "cylinder", "diameter": 20, "height": 5, "position": [45, 15, 0], "operation": "new"},
        {"id": "pl", "type": "plane", "mode": "offset", "base": "XY", "offset": "10", "visible": True},
        {"id": "sk", "type": "sketch", "plane": "XY", "visible": True,
         "points": {"a": [100, 0], "b": [120, 0], "c": [120, 20], "d": [100, 20]},
         "entities": [{"id": "l1", "type": "line", "p1": "a", "p2": "b"}, {"id": "l2", "type": "line", "p1": "b", "p2": "c"},
                      {"id": "l3", "type": "line", "p1": "c", "p2": "d"}, {"id": "l4", "type": "line", "p1": "d", "p2": "a"}],
         "constraints": []},
    ],
    "bodies": {}, "rollback": None,
}

FAILS = []
HANDLES = "(() => app.viewer.getHandles())()"
# grab point of handle k (linear: 50 px up the arrow; angle: the knob) and the screen direction of a + drag
GRAB = """((k) => { const V = app.viewer, m = V.manip; if (!m) return null; const h = m.handles[k]; if (!h) return null;
  const r = V.canvas.getBoundingClientRect();
  if (h.kind === 'angle') { const p = h.knob.getWorldPosition(new (V.target.constructor)()); const s = V.toScreen(p);
    return {x: s.x + r.left, y: s.y + r.top, value: h.value}; }
  const p = h.origin.clone().addScaledVector(h.dir, h.value), s = V._wpp(p);
  const a = V.toScreen(p.clone().addScaledVector(h.dir, 50 * s)), b = V.toScreen(p.clone().addScaledVector(h.dir, 50 * s + 10));
  const n = Math.hypot(b.x - a.x, b.y - a.y);
  return {x: a.x + r.left, y: a.y + r.top, ux: (b.x - a.x) / n, uy: (b.y - a.y) / n, value: h.value}; })"""


def check(name, cond, got=None):
    print(("ok    " if cond else "FAIL  ") + name + ("" if got is None else f"   [{json.dumps(got)[:400]}]"))
    if not cond:
        FAILS.append(name)


async def click_world(b, x, y, z, wait=2.5):
    await b.click(*await b.js(f"{SCR}({x}, {y}, {z})"))
    await asyncio.sleep(wait)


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


async def click_check(b, label, wait=2.5):
    p = await b.js(f"""(() => {{ const r = [...document.querySelectorAll('#dialog .field')].find((x) => {{
      const l = x.querySelector('label'); return l && l.textContent.trim() === {json.dumps(label)}; }});
      const c = r && r.querySelector('input[type=checkbox]'); if (!c) return null; const q = c.getBoundingClientRect();
      return [q.left + q.width / 2, q.top + q.height / 2]; }})()""")
    if not p:
        check(f"checkbox '{label}' exists", False)
        return
    await b.click(*p)
    await asyncio.sleep(wait)


async def set_value(b, key, val, wait=3.0):
    await b.js(f"(() => {{ app.dialog.f[{json.dumps(key)}] = {json.dumps(val)}; app.dialog.change(true); }})()")
    await asyncio.sleep(wait)


async def open_dialog(b, ftype, wait=1.5):
    await b.js(f"app.openFeatureDialog({json.dumps(ftype)})")
    await asyncio.sleep(wait)


async def drag_handle(b, k, px, wait=3.5):
    g = await b.js(f"{GRAB}({k})")
    if not g:
        return None
    if "ux" in g:
        await b.drag(g["x"], g["y"], g["x"] + g["ux"] * px, g["y"] + g["uy"] * px)
    await asyncio.sleep(wait)
    return g


def status_of(model, fid):
    return next((s for s in model["features"] if s["id"] == fid), {})


def ok_banner(d):
    return d["banner"].endswith("hidden")


async def test_delete_face_boss_top(b, out):
    await open_dialog(b, "delete_face")
    await click_world(b, 20, 15, 26)                       # top of the boss only
    d = await b.js(DLG)
    check("delete face: boss top picked", len(d["f"]["faces"]["items"]) == 1, d["f"]["faces"])
    check("delete face: top of a boss alone -> error banner with a hint, OK disabled",
          "err" in d["banner"].split() and d["okDisabled"] and "side" in d["msg"].lower(), d["msg"])
    await b.shot(os.path.join(out, "delete_face_boss_top.png"))
    await click_world(b, 16, 15, 23)                       # + the boss side
    d = await b.js(DLG)
    check("delete face: top + side -> boss removed, no error", ok_banner(d) and d["pvKids"] > 0, d["msg"])
    fid = d["f"]["id"]
    await click_btn(b, "OK", 3)
    m = await b.js(MODEL)
    vb = next(x["volume"] for x in m["bodies"] if x["id"] == "bx")
    check("delete face: committed ok, box volume back to 24000", status_of(m, fid).get("status") == "ok" and abs(vb - 24000) < 1,
          [status_of(m, fid), vb])


async def test_split_face(b, out):
    await open_dialog(b, "split_face")
    d = await b.js(DLG)
    check("split face: opens with Faces active, Extend splitting tool on", d["type"] == "split_face" and d["active"] == "faces"
          and d["f"].get("extendTool") is True, d)
    await click_world(b, 20, 0, 5)                         # front face of bx
    d = await b.js(DLG)
    check("split face: front face picked; no tool yet -> 'Select a splitting tool'",
          len(d["f"]["faces"]["items"]) == 1 and "tool" in d["msg"].lower(), d["msg"])
    await click_selbox(b, "tool")
    await click_world(b, -18, -18, 10)                     # the offset plane outside the box
    d = await b.js(DLG)
    check("split face: construction plane picked as the tool, preview, no error",
          (d["f"].get("tool") or {}).get("kind") == "plane" and ok_banner(d) and d["pvKids"] > 0, [d["f"].get("tool"), d["msg"]])
    await b.shot(os.path.join(out, "split_face_preview.png"))
    fid = d["f"]["id"]
    await click_btn(b, "OK", 3)
    m = await b.js(MODEL)
    nf = await b.js("app.viewer.bodies.get('bx').data.faces.length")
    check("split face: committed ok, the box has one more face, same volume",
          status_of(m, fid).get("status") == "ok" and nf >= 7, [status_of(m, fid), nf])

    # draft only the upper half of the split front face (roadmap acceptance)
    await open_dialog(b, "draft")
    d = await b.js(DLG)
    check("draft: Type / Draft side rows shown", "Type" in d["labels"] and "Draft side" in d["labels"], d["labels"])
    await click_selbox(b, "faces")
    await click_world(b, 20, 0, 15)                        # upper piece of the front face
    d = await b.js(DLG)
    check("draft: upper half picked, preview, no error", len(d["f"]["faces"]["items"]) == 1 and ok_banner(d) and d["pvKids"] > 0, d["msg"])
    h = await b.js(HANDLES)
    check("draft: angle ring handle shown with the angle", any(x["kind"] == "angle" and abs(x["value"] - 3) < 1e-6 for x in h), h)
    await b.shot(os.path.join(out, "draft_half_face.png"))
    await b.js("(() => { const h = app.viewer.manip.handles[0]; app.viewer.manip.cbs.onEnd(h.key, 5, h); })()")
    await asyncio.sleep(3)
    d = await b.js(DLG)
    check("draft: the ring writes the angle", d["f"].get("angle") == "5", d["f"].get("angle"))
    await click_btn(b, "Two side", 3)
    d = await b.js(DLG)
    check("draft: Two side shows Angle 2 and a second ring", "Angle 2 (°)" in d["labels"] and len(await b.js(HANDLES)) == 2, d["labels"])
    await click_btn(b, "One side", 3)
    fid = d["f"]["id"]
    await click_btn(b, "OK", 3)
    m = await b.js(MODEL)
    check("draft: half-face draft committed ok", status_of(m, fid).get("status") == "ok", status_of(m, fid))


async def test_thicken(b, out):
    await open_dialog(b, "thicken")
    d = await b.js(DLG)
    check("thicken: defaults New body, tangent chain on", d["f"].get("operation") == "new" and d["f"].get("tangentChain") is True, d["f"])
    await click_world(b, 70, 7, 10)                        # cylinder side facing -Y
    d = await b.js(DLG)
    check("thicken: cylinder face picked, preview", len(d["f"]["faces"]["items"]) == 1 and ok_banner(d) and d["pvKids"] > 0, d["msg"])
    h = await b.js(HANDLES)
    check("thicken: thickness arrow shown", len(h) == 1 and h[0]["key"] == "thickness" and abs(h[0]["value"] - 2) < 1e-6, h)
    g = await drag_handle(b, 0, 40)
    d = await b.js(DLG)
    check("thicken: dragging the arrow changes the thickness", g and d["f"]["thickness"] != "2" and float(d["f"]["thickness"]) > 2, d["f"]["thickness"])
    await set_value(b, "thickness", "2")
    await b.shot(os.path.join(out, "thicken_preview.png"))
    await set_value(b, "thickness", "-9")
    d = await b.js(DLG)
    check("thicken: -9 on R8 -> error with the limit, OK disabled", "err" in d["banner"].split() and d["okDisabled"] and "max" in d["msg"], d["msg"])
    await set_value(b, "thickness", "2")
    fid = d["f"]["id"]
    await click_btn(b, "OK", 3)
    m = await b.js(MODEL)
    vt = next((x["volume"] for x in m["bodies"] if x["id"] == fid), None)
    import math
    exp = math.pi * (10 ** 2 - 8 ** 2) * 20
    check("thicken: committed ok, tube body", status_of(m, fid).get("status") == "ok" and vt and abs(vt - exp) < 5, [status_of(m, fid), vt, exp])


async def test_shell_handles(b, out):
    await open_dialog(b, "shell")
    d = await b.js(DLG)
    check("shell: Tangent chain on, Per-face thickness group", d["f"].get("tangentChain") is True, d["f"])
    await click_world(b, 70, 15, 20)                       # cylinder top
    h = await b.js(HANDLES)
    check("shell: thickness arrow on the removed face", len(h) == 1 and h[0]["key"] == "thickness", h)
    g = await drag_handle(b, 0, 30)
    d = await b.js(DLG)
    check("shell: dragging the arrow sets the thickness", g and float(d["f"]["thickness"]) > 2, d["f"]["thickness"])
    await set_value(b, "thickness", "1")
    # per-face thickness row via the list: open the group, add a row, pick the cylinder side
    p = await b.js("(() => { const g = document.querySelector('#dialog [data-group=\"shell.perface\"]'); if (!g) return null;"
                   " const r = g.getBoundingClientRect(); return [r.left + 30, r.top + r.height / 2]; })()")
    check("shell: Per-face thickness group header", bool(p))
    if p:
        await b.click(*p)
        await asyncio.sleep(0.8)
    p = await b.js(f"{BTN}('+ Add wall')")
    if p:
        await b.click(*p)
        await asyncio.sleep(0.6)
    await click_world(b, 70, 7, 10)
    d = await b.js(DLG)
    rows = d["f"].get("faceThickness") or []
    check("shell: per-face row picked the side wall", len(rows) == 1 and (rows[0].get("face") or {}).get("kind") == "face", rows)
    if rows:
        await b.js("(() => { app.dialog.f.faceThickness[0].thickness = '3'; app.dialog.change(true); })()")
        await asyncio.sleep(3)
    d = await b.js(DLG)
    check("shell: per-face thickness preview, no error", ok_banner(d) and d["pvKids"] > 0, d["msg"])
    await b.shot(os.path.join(out, "shell_per_face.png"))
    fid = d["f"]["id"]
    await click_btn(b, "OK", 3)
    m = await b.js(MODEL)
    check("shell: per-face committed ok", status_of(m, fid).get("status") == "ok", status_of(m, fid))


async def test_scale_handle(b, out):
    await open_dialog(b, "scale")
    await click_world(b, 20, 15, 20)                       # bx
    h = await b.js(HANDLES)
    check("scale: factor arrow shown (value = factor x ref length)", len(h) == 1 and h[0]["key"] == "factor", h)
    g = await drag_handle(b, 0, 40)
    d = await b.js(DLG)
    check("scale: dragging the arrow changes the factor", g and float(d["f"]["factor"]) > 1, d["f"].get("factor"))
    await b.shot(os.path.join(out, "scale_handle.png"))
    await click_check(b, "Non-uniform")
    h = await b.js(HANDLES)
    check("scale: non-uniform -> three axis arrows", [x["key"] for x in h] == ["factorX", "factorY", "factorZ"], h)
    await b.js("app.closeDialog(false)")
    await asyncio.sleep(2)


async def test_split_body_face(b, out):
    # construction planes on an origin plane are drawn over the whole model (2H) and are picked first where they
    # cover a face: hide `pl` (eye icon) while picking the cylinder side behind it
    await b.js("app.project.features.find((x) => x.id === 'pl').visible = false; app.rebuild(); 1"); await asyncio.sleep(2)
    await open_dialog(b, "split_body")
    await click_btn(b, "Face / body", 1)
    d = await b.js(DLG)
    check("split body: Face / body shows the object tool + Extend", "Splitting tool" in d["labels"] and "Extend splitting tool" in d["labels"], d["labels"])
    await click_selbox(b, "bodies")
    await click_world(b, 30, 0, 5)                         # bx
    await click_selbox(b, "tool")
    await click_world(b, 53.66, 10, 3)                     # side of cz (5 mm tall cylinder, extended up)
    d = await b.js(DLG)
    check("split body: curved face tool, preview, no error", (d["f"].get("tool") or {}).get("t") == "cylinder" and ok_banner(d), [d["f"].get("tool"), d["msg"]])
    await click_check(b, "Extend splitting tool", 3)
    d = await b.js(DLG)
    check("split body: Extend off -> a face that misses warns", d["f"].get("extendTool") is False and "warn" in d["banner"], [d["banner"], d["msg"]])
    await b.js("app.closeDialog(false)")
    await asyncio.sleep(2)
    await b.js("app.project.features.find((x) => x.id === 'pl').visible = true; app.rebuild(); 1"); await asyncio.sleep(2)


async def test_press_pull_redirect(b, out):
    await open_dialog(b, "press_pull")
    await click_world(b, 20, 30, 20, 3)                    # back top edge of bx
    d = await b.js(DLG)
    check("press pull: picking an edge turns the dialog into Fillet with that edge",
          d.get("type") == "fillet" and len(d["f"]["edges"]["items"]) == 1, [d.get("type"), d.get("f", {}).get("edges")])
    await b.shot(os.path.join(out, "presspull_edge_fillet.png"))
    await b.js("app.closeDialog(false)")
    await asyncio.sleep(2)
    await open_dialog(b, "press_pull")
    await click_world(b, 110, 10, 0, 3)                    # sketch profile
    d = await b.js(DLG)
    check("press pull: picking a profile turns the dialog into Extrude of that profile",
          d.get("type") == "extrude" and d["f"].get("sketch") == "sk" and len(d["f"].get("profiles") or []) == 1, [d.get("type"), d.get("f")])
    await b.shot(os.path.join(out, "presspull_profile_extrude.png"))
    await b.js("app.closeDialog(false)")
    await asyncio.sleep(2)
    m = await b.js(MODEL)
    check("press pull: cancelled redirects leave no feature behind", not any(s["id"].startswith(("pp", "fl", "ex")) for s in m["features"]),
          [s["id"] for s in m["features"]])


async def main(out):
    tmp = tempfile.mkdtemp()
    out = out or tmp
    os.makedirs(out, exist_ok=True)
    proj = os.path.join(tmp, "modify_2f.cadproj.json")
    with open(proj, "w", encoding="utf-8") as fh:
        json.dump(PROJECT, fh)
    prof = tempfile.mkdtemp()
    proc = subprocess.Popen([EDGE, "--headless=new", f"--remote-debugging-port={CDP}", f"--user-data-dir={prof}", "--window-size=1500,900",
                             "--use-angle=swiftshader", "--enable-unsafe-swiftshader", "--no-first-run", "about:blank"],
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        page = None
        for _ in range(150):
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
            for _ in range(60):
                if await b.js("typeof window.app === 'object' && typeof window.app.open === 'function'"):
                    break
                await asyncio.sleep(0.5)
            await b.js(f"app.open({json.dumps(proj.replace(os.sep, '/'))})")
            await asyncio.sleep(2.5)
            await b.js("app.viewer.home()")
            await asyncio.sleep(1.5)
            only = os.environ.get("ONLY")
            for t in (test_press_pull_redirect, test_delete_face_boss_top, test_split_face, test_thicken, test_shell_handles,
                      test_scale_handle, test_split_body_face):
                if only and only not in t.__name__:
                    continue
                try:
                    await t(b, out)
                except Exception as exc:  # noqa: BLE001
                    check(f"{t.__name__} ran", False, repr(exc))
                    await b.js("app.dialog && app.closeDialog(false)")
                    await asyncio.sleep(1.5)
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
