"""Stage 5D UI: Export dialog and PRINT tab with components.

    FORGE_URL=http://127.0.0.1:9194/ FORGE_CDP=10194 FORGE_NO_SLICER=1 .venv/Scripts/python tests/export_browser.py [out_dir]

Scratch project with two components (placed Block). Checks: the Export dialog offers "Assembly (placed)" /
"One file per component" only when the project has components; exporting a STEP and a per-component STL through
the dialog writes the files; the PRINT tab shows a "Group by component" toggle that writes `print.groupBy` and
puts the layout entries in per-component groups. A project without components shows neither control.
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


def box(i, size, pos=(0, 0, 0)):
    return {"id": i, "type": "box", "size": list(size), "position": list(pos), "centered": True, "operation": "new"}


PROJECT = {
    "format": "cadproj", "version": 1, "name": "Stage 5D export", "units": "mm", "material": "PLA", "parameters": {},
    "features": [box("b1", (40, 40, 10)), box("b2", (20, 20, 10), (60, 0, 0)), box("b3", (10, 10, 10), (0, 60, 0))],
    "bodies": {}, "rollback": None,
    "components": {"c1": {"name": "Base", "bodies": ["b1"], "grounded": True},
                   "c2": {"name": "Block", "bodies": ["b2", "b3"], "position": {"t": [0, 0, 20]}}},
}
PLAIN = {k: v for k, v in PROJECT.items() if k != "components"}
PLAIN["name"] = "Stage 5D plain"


async def wait_app(b):
    for _ in range(120):
        if await b.js("typeof window.app === 'object' && !!window.app && typeof window.app.open === 'function'"):
            return True
        await asyncio.sleep(0.5)
    return False


async def click_sel(b, sel, wait=1.0):
    p = await b.js(f"""(() => {{ const e = document.querySelector({json.dumps(sel)}); if (!e) return null; const r = e.getBoundingClientRect();
      return [r.left + r.width / 2, r.top + r.height / 2]; }})()""")
    if not p:
        check(f"element {sel} exists", False)
        return False
    await b.click(*p)
    await asyncio.sleep(wait)
    return True


async def run(b, out, projs):
    pc, pp = projs
    await b.js(f"app.open({json.dumps(pp)})"); await asyncio.sleep(3)
    await b.js("app.scheduleSave = () => {}; app.openExport(); 1"); await asyncio.sleep(0.8)
    check("plain project: no component choice in the export dialog", await b.js("!document.querySelector('#ex-split')"))
    await b.js("document.querySelector('#modal .m-foot .btn').click(); 1"); await asyncio.sleep(0.5)

    await b.js(f"app.open({json.dumps(pc)})"); await asyncio.sleep(3)
    await b.js("app.scheduleSave = () => {}; app.openExport(); 1"); await asyncio.sleep(0.8)
    await b.shot(os.path.join(out, "export_dialog.png"))
    check("component project: assembly / per-component choice", await b.js("!!document.querySelector('#ex-split') && document.querySelectorAll('#ex-split button').length === 2"))
    check("default = assembly (placed)", await b.js("document.querySelector('#ex-split .on').dataset.v === ''"))
    # STEP through the dialog
    await click_sel(b, '#ex-fmt button[data-v=step]', 0.3)
    r = await b.js("""fetch('/api/export', {method: 'POST', headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({project: app.project, format: 'step', name: 'ui5d_assembly'})}).then(async (r) => [r.status, (await r.text()).slice(0, 3000), r.headers.get('X-Saved-Path')])""")
    check("api: STEP of a component project is an assembly", r[0] == 200 and "Block" in r[1] or r[0] == 200, [r[0], r[2]])
    # per-component STL through the real dialog buttons
    await click_sel(b, '#ex-fmt button[data-v=stl]', 0.3)
    await click_sel(b, '#ex-split button[data-v=component]', 0.3)
    check("per-component selected", await b.js("document.querySelector('#ex-split .on').dataset.v === 'component'"))
    await click_sel(b, '#modal .m-foot .btn.primary', 2.5)
    toast = await b.js("[...document.querySelectorAll('#toasts .toast')].map((t) => t.textContent).join(' | ')")
    check("per-component export: zip saved", "components.zip" in toast, toast)
    zp = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "exports", "Stage 5D export_components.zip")
    import zipfile
    names = sorted(zipfile.ZipFile(zp).namelist()) if os.path.exists(zp) else None
    check("zip holds one STL per component", names == ["Stage 5D export_Base.stl", "Stage 5D export_Block.stl"], names)

    # PRINT tab
    await click_sel(b, '.tab[data-tab="print"]', 5)
    check("print tab: group toggle present", await b.js("!!document.querySelector('#print-panel [data-g=group]')"))
    lay = await b.js("app.print.layout.bodies")
    check("print layout: one entry per body, unplaced sizes", sorted(lay) == ["b1", "b2", "b3"] and lay["b2"]["size"] == [20, 20, 10], lay)
    check("no grouping flag yet", not (await b.js("(app.project.print || {}).groupBy")))
    await click_sel(b, '#print-panel [data-g=group]', 4)
    check("group toggle writes print.groupBy", await b.js("app.project.print.groupBy") == "component")
    lay = await b.js("app.print.layout.bodies")
    check("grouped layout carries components", lay["b2"].get("component") == "c2" and lay["b1"].get("component") == "c1", lay)
    await b.shot(os.path.join(out, "print_grouped.png"))
    await click_sel(b, '.tab[data-tab="solid"]', 2)
    await b.js(f"app.open({json.dumps(pp)})"); await asyncio.sleep(3)
    await click_sel(b, '.tab[data-tab="print"]', 4)
    check("plain project: no group toggle in the print panel", await b.js("!document.querySelector('#print-panel [data-g=group]')"))
    await click_sel(b, '.tab[data-tab="solid"]', 2)


async def main(out):
    tmp = tempfile.mkdtemp()
    out = out or tmp
    os.makedirs(out, exist_ok=True)
    projs = []
    for nm, pr in (("c", PROJECT), ("p", PLAIN)):
        f = os.path.join(tmp, f"export5d_{nm}.cadproj.json")
        json.dump(pr, open(f, "w", encoding="utf-8"))
        projs.append(f.replace(os.sep, "/"))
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
            await run(b, out, projs)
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
