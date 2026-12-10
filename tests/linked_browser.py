"""Stage 5C in the browser: linked components, instances, bill of materials, break link.

    FORGE_URL=http://127.0.0.1:9193/ FORGE_CDP=10193 FORGE_NO_SLICER=1 .venv/Scripts/python tests/linked_browser.py [out_dir]

Needs a running CompuCAD server (FORGE_URL) and Edge (helpers from tests/assembly_core_browser.py). Own temp projects:
  A. Live link: the open project links a temp source file (c9); the source file is rewritten on disk and the open
     page follows through the live link (reload message -> rebuild) without touching the project.
  B. Right-click the Components folder > Insert Component from File...: the project list dialog inserts
     projects/L-Bracket.cadproj.json (read-only, never written) as component c1; its bodies come from that file.
  C. Row menu > Duplicate (instance) twice: c2, c3 are instances of c1 (own bodies `c2:..`, one shared mesh key); a pick
     on a linked body in a feature dialog is refused (read-only).
  D. Folder menu > Bill of Materials: c1 row count 3, total count; Export CSV button works.
  E. Delete c1 (linked original): the first instance takes over the source, the other follows it.
  F. Row menu > Break Link on c2: the source is gone, `import` features own the bodies, every feature ok, the
     instance keeps its geometry (the BREP files it wrote under imports/ are removed again).
"""
import asyncio
import glob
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
from assembly_core_browser import wait_app, el_xy, click_el, right_click, menu, settle  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def src_project(w):
    return {"format": "cadproj", "version": 1, "name": "Linked source", "units": "mm", "material": "PETG",
            "parameters": {"w": {"expr": str(w)}}, "bodies": {}, "rollback": None,
            "features": [{"id": "b1", "type": "box", "size": ["w", 10, 10], "position": [0, 0, 0], "operation": "new"}]}


def asm_project(src):
    return {"format": "cadproj", "version": 1, "name": "Stage 5C assembly", "units": "mm", "material": "PLA", "parameters": {},
            "features": [{"id": "base", "type": "box", "size": [60, 60, 5], "position": [0, 0, 0], "operation": "new", "component": "c0"}],
            "components": {"c0": {"name": "Base", "grounded": True, "bodies": ["base"]},
                           "c9": {"name": "Live", "source": {"file": src.replace(os.sep, "/")}, "position": {"t": [0, 0, 10], "r": [0, 0, 0]}}},
            "bodies": {}, "rollback": None}


STATE = """(() => ({features: app.payload.features.map((s) => [s.id, s.status, s.message || '']),
  bodies: app.payload.bodies.map((x) => ({id: x.id, key: x.key, size: x.stats && x.stats.size, vol: x.stats && x.stats.volume})),
  comps: JSON.parse(JSON.stringify(app.project.components || {})), pcomps: app.payload.components || [],
  n: app.project.features.length, meshes: app.viewer.bodies.size}))()"""


def write(path, data):
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(data, fh)


async def run(b, out, tmp, src):
    # A ---------------------------------------------------------------- live link
    s = await b.js(STATE)
    live = next((x for x in s["bodies"] if x["id"] == "c9:b1"), None)
    check("A: linked body shown (w = 20)", live and abs(live["size"][0] - 20) < 1e-6, live)
    write(src, src_project(45))
    got = None
    for _ in range(40):
        await asyncio.sleep(0.5)
        s = await b.js(STATE)
        got = next((x for x in s["bodies"] if x["id"] == "c9:b1"), None)
        if got and abs(got["size"][0] - 45) < 1e-6:
            break
    check("A: source file changed on disk -> the open model follows (live link)", got and abs(got["size"][0] - 45) < 1e-6, got)
    await b.js("app.scheduleSave = () => {}; window.confirm = () => true; 1")

    # B ---------------------------------------------------------------- insert component from file
    xy = await el_xy(b, "document.querySelector('#browser-tree .tsection[data-section=components]')")
    await right_click(b, *xy)
    check("B: folder menu offers Insert Component from File", await menu(b, "Insert Component from File"))
    await asyncio.sleep(1)
    items = await b.js("[...document.querySelectorAll('#link-pick .proj-item')].map((x) => x.dataset.file)")
    check("B: dialog lists the other projects", "projects/L-Bracket.cadproj.json" in items, items)
    await click_el(b, "document.querySelector('#link-pick .proj-item[data-file=\"projects/L-Bracket.cadproj.json\"]')", 1)
    await settle(b, 2)
    s = await b.js(STATE)
    c1 = s["comps"].get("c1") or {}
    pc1 = next((c for c in s["pcomps"] if c["id"] == "c1"), {})
    check("B: component c1 linked to the file", c1.get("source", {}).get("file") == "projects/L-Bracket.cadproj.json", c1)
    check("B: linked bodies in the payload (c1:...)", pc1.get("bodies") and all(x.startswith("c1:") for x in pc1["bodies"]) and not pc1.get("status"), pc1)
    nb = len(pc1.get("bodies") or [])
    check("B: every timeline feature ok", all(f[1] == "ok" for f in s["features"]), s["features"])
    check("B: row tagged linked", await b.js("!!document.querySelector('#browser-tree .tcomp[data-comp=c1] .ctag')"))
    await b.shot(os.path.join(out, "b_inserted.png"))

    # C ---------------------------------------------------------------- instances
    for k in (2, 3):
        xy = await el_xy(b, "document.querySelector('#browser-tree .tcomp[data-comp=c1]')")
        await right_click(b, *xy)
        check(f"C: Duplicate #{k - 1}", await menu(b, "Duplicate"))
        await settle(b, 1.5)
    s = await b.js(STATE)
    check("C: c2, c3 are instances of c1", s["comps"].get("c2", {}).get("instanceOf") == "c1" and s["comps"].get("c3", {}).get("instanceOf") == "c1", s["comps"])
    check("C: instance placements differ (placed beside)", s["comps"]["c2"]["position"]["t"][0] != s["comps"]["c3"]["position"]["t"][0] != c1["position"]["t"][0],
          [s["comps"][c]["position"]["t"] for c in ("c1", "c2", "c3")])
    ids = [x["id"] for x in s["bodies"]]
    check("C: occurrences are separate bodies", all(f"{c}:{x.split(':', 1)[1]}" in ids for c in ("c2", "c3") for x in pc1["bodies"]) and len(ids) == 1 + 1 + 3 * nb, ids)
    keys = {x["key"] for x in s["bodies"] if x["id"].startswith(("c1:", "c2:", "c3:"))}
    check("C: instances share the mesh key", len(keys) == nb, list(keys))
    check("C: viewer shows every occurrence", s["meshes"] == len(ids), (s["meshes"], len(ids)))
    check("C: rows tagged instance", await b.js("document.querySelectorAll('#browser-tree .tcomp[data-comp=c2] .ctag, #browser-tree .tcomp[data-comp=c3] .ctag').length") == 2)
    check("C: linked / instance bodies are read-only", await b.js(f"app.isDerivedBody({json.dumps(pc1['bodies'][0])}) && app.isDerivedBody({json.dumps('c3:' + pc1['bodies'][0].split(':', 1)[1])}) && !app.isDerivedBody('base')"))
    await b.shot(os.path.join(out, "c_instances.png"))

    # D ---------------------------------------------------------------- BOM
    xy = await el_xy(b, "document.querySelector('#browser-tree .tsection[data-section=components]')")
    await right_click(b, *xy)
    check("D: folder menu offers Bill of Materials", await menu(b, "Bill of Materials"))
    await asyncio.sleep(1.5)
    cnt = await b.js("(() => { const r = document.querySelector('#bom tr[data-comp=c1] .bom-count'); return r ? r.textContent : null; })()")
    tot = await b.js("(() => { const r = document.querySelector('#bom tfoot .bom-count'); return r ? r.textContent : null; })()")
    rows = await b.js("[...document.querySelectorAll('#bom tbody tr')].map((r) => r.dataset.comp)")
    check("D: BOM counts 3 of the linked part", cnt == "3", cnt)
    check("D: instances are not separate rows; total = base + 3", "c2" not in rows and "c3" not in rows and tot == str(1 + 1 + 3), (rows, tot))
    await b.shot(os.path.join(out, "d_bom.png"))
    check("D: Export CSV button present", await b.js("[...document.querySelectorAll('#modal .m-foot button')].some((x) => x.textContent === 'Export CSV')"))
    await click_el(b, "[...document.querySelectorAll('#modal .m-foot button')].find((x) => x.textContent === 'Close')", 0.5)

    # E ---------------------------------------------------------------- delete the linked original
    xy = await el_xy(b, "document.querySelector('#browser-tree .tcomp[data-comp=c1]')")
    await right_click(b, *xy)
    await menu(b, "Delete Component")
    await settle(b, 2)
    s = await b.js(STATE)
    check("E: first instance took over the source, the other follows it",
          "c1" not in s["comps"] and s["comps"]["c2"].get("source", {}).get("file") == "projects/L-Bracket.cadproj.json"
          and "instanceOf" not in s["comps"]["c2"] and s["comps"]["c3"].get("instanceOf") == "c2", s["comps"])
    check("E: bodies unchanged in count", len(s["bodies"]) == 1 + 1 + 2 * nb, [x["id"] for x in s["bodies"]])

    # F ---------------------------------------------------------------- break link
    xy = await el_xy(b, "document.querySelector('#browser-tree .tcomp[data-comp=c2]')")
    await right_click(b, *xy)
    check("F: row menu offers Break Link", await menu(b, "Break Link"))
    await settle(b, 3)
    s = await b.js(STATE)
    c2 = s["comps"].get("c2", {})
    imps = [f for f in await b.js("app.project.features.filter((f) => f.type === 'import').map((f) => ({id: f.id, file: f.file, component: f.component}))")]
    check("F: link broken: no source, import features own the bodies", "source" not in c2 and len(imps) == nb and all(i["component"] == "c2" for i in imps), (c2, imps))
    check("F: every feature ok", all(f[1] == "ok" for f in s["features"]), s["features"])
    ids = [x["id"] for x in s["bodies"]]
    check("F: instance keeps working (copies of the imported bodies)", len(ids) == 1 + 1 + 2 * nb and any(x.startswith("c3:") for x in ids), ids)
    await b.shot(os.path.join(out, "f_broken.png"))
    for i in imps:
        try:
            os.remove(os.path.join(ROOT, i["file"]))
        except OSError:
            pass


async def main(out):
    tmp = tempfile.mkdtemp()
    out = out or tmp
    os.makedirs(out, exist_ok=True)
    src = os.path.join(tmp, "Linked source.cadproj.json")
    proj = os.path.join(tmp, "linked_asm.cadproj.json")
    write(src, src_project(20))
    write(proj, asm_project(src))
    before = set(glob.glob(os.path.join(ROOT, "imports", "linked_*.brep")))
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
            await run(b, out, tmp, src)
            for line in b.logs:
                print(line)
            check("no JS exceptions / console errors", not b.logs, len(b.logs))
    finally:
        subprocess.run(["taskkill", "/T", "/F", "/PID", str(proc.pid)], capture_output=True)
        proc.kill()
        subprocess.run(["powershell", "-NoProfile", "-Command", "Get-CimInstance Win32_Process -Filter \"Name='msedge.exe'\" | Where-Object { $_.CommandLine -like "
                        f"'*{prof}*' }} | ForEach-Object {{ Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }}"], capture_output=True)
        for f in set(glob.glob(os.path.join(ROOT, "imports", "linked_*.brep"))) - before:
            try:
                os.remove(f)
            except OSError:
                pass
    print(f"screenshots: {out}")
    print("PASSED" if not FAILS else f"FAILED: {len(FAILS)} check(s)")
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main(sys.argv[1] if len(sys.argv) > 1 else None)))
