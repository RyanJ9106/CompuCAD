"""Headless-browser test of the shared dialog field types (roadmap F5).

    .venv/Scripts/python tests/f5_fields_browser.py [out_dir]

Starts its own server from this checkout on a free port (or uses FORGE_URL if set), opens headless Edge,
registers the test schema tests/f5_fields_schema.js (object, participants, collapsible group, point, axis2
and two list fields) on an in-memory project, then clicks real canvas positions through CDP and checks
that every pick round-trips into the feature JSON. Exits 1 on the first failed check.
"""
import asyncio
import base64
import json
import os
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

import websockets

ROOT = Path(__file__).resolve().parent.parent
EDGE = r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"


def free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


class Page:
    def __init__(self, ws):
        self.ws, self.mid, self.pending, self.logs = ws, 0, {}, []

    async def reader(self):
        async for msg in self.ws:
            m = json.loads(msg)
            if "id" in m and m["id"] in self.pending:
                self.pending.pop(m["id"]).set_result(m)
            elif m.get("method") == "Runtime.exceptionThrown":
                d = m["params"]["exceptionDetails"]
                self.logs.append(f"EXCEPTION: {d.get('exception', {}).get('description', d.get('text'))}")
            elif m.get("method") == "Runtime.consoleAPICalled" and m["params"]["type"] in ("error", "warning"):
                args = " ".join(str(a.get("value", a.get("description", ""))) for a in m["params"]["args"])
                self.logs.append(f"console.{m['params']['type']}: {args}")

    async def call(self, method, **params):
        self.mid += 1
        fut = asyncio.get_running_loop().create_future()
        self.pending[self.mid] = fut
        await self.ws.send(json.dumps({"id": self.mid, "method": method, "params": params}))
        return await asyncio.wait_for(fut, 120)

    async def js(self, expr):
        r = await self.call("Runtime.evaluate", expression=expr, awaitPromise=True, returnByValue=True)
        res = r.get("result", {})
        if "exceptionDetails" in res:
            raise RuntimeError("JS error: " + str(res["exceptionDetails"].get("exception", {}).get("description", res["exceptionDetails"])))
        return res.get("result", {}).get("value")

    async def click(self, x, y):
        await self.call("Input.dispatchMouseEvent", type="mouseMoved", x=x, y=y, button="none", buttons=0)
        await asyncio.sleep(0.05)
        await self.call("Input.dispatchMouseEvent", type="mousePressed", x=x, y=y, button="left", buttons=1, clickCount=1)
        await self.call("Input.dispatchMouseEvent", type="mouseReleased", x=x, y=y, button="left", buttons=0, clickCount=1)
        await asyncio.sleep(0.3)

    async def click_world(self, p):
        """Click the screen position of world point p (mm)."""
        xy = await self.js(f"""(() => {{ const v = app.viewer, c = v.canvas.getBoundingClientRect();
            const s = v.toScreen(v.camera.position.clone().set({p[0]}, {p[1]}, {p[2]})); return [c.left + s.x, c.top + s.y]; }})()""")
        await self.click(*xy)

    async def click_el(self, selector):
        """Real mouse click on the centre of a DOM element."""
        xy = await self.js(f"""(() => {{ const e = document.querySelector({json.dumps(selector)}); if (!e) throw new Error('no element ' + {json.dumps(selector)});
            const r = e.getBoundingClientRect(); return [r.left + r.width / 2, r.top + r.height / 2]; }})()""")
        await self.click(*xy)

    async def shot(self, path):
        s = await self.call("Page.captureScreenshot", format="png")
        Path(path).write_bytes(base64.b64decode(s["result"]["data"]))


FAILS = []


def check(name, cond, detail=""):
    print(("PASS " if cond else "FAIL ") + name + ("" if cond else f"   {detail}"))
    if not cond:
        FAILS.append(name)


F = "app.dialog.f"


async def run(page, out):
    r = await page.js((ROOT / "tests" / "f5_fields_schema.js").read_text(encoding="utf-8"))
    check("project built", r["bodies"] == ["bx", "cy"] and not r["errors"], r)
    await page.js("app.openFeatureDialog('f5test', null, null, {noSwing: true})")
    await asyncio.sleep(0.8)
    val = lambda expr: page.js(f"((v) => v === undefined ? null : JSON.parse(JSON.stringify(v)))({expr})")
    active = lambda: page.js("app.dialog.activeField")

    # ---------------------------------------------------------------- object
    check("object field active first", await active() == "obj")
    await page.click_world([50, 5, 20])                       # top face of the block
    o = await val(f"{F}.obj")
    check("object: planar face", o and o["kind"] == "face" and o["t"] == "plane" and o["body"] == "bx" and o["n"] == [0, 0, 1] and abs(o["q"][2] - 20) < 1e-3, o)
    check("object: face highlighted", await page.js("app.dialog.selectionHighlights().map((h) => h.kind).join()") == "face")
    cyl = [40, -5, 28]                                        # boss side facing the camera (seam is at +X)
    await page.click_world(cyl)
    o = await val(f"{F}.obj")
    check("object: cylindrical face", o and o["kind"] == "face" and o["t"] == "cylinder" and o["body"] == "cy" and abs(o["r"] - 5) < 1e-6, o)
    await page.click_world([60, -15, 20])                     # block corner -> vertex snap
    o = await val(f"{F}.obj")
    check("object: vertex", o and o["kind"] == "vertex" and o["p"] == [60, -15, 20] and o["body"] == "bx", o)
    await page.js("(() => { const s = document.querySelector('.field select[title=\"Selection filter\"]'); s.value = 'body'; s.onchange(); })()")
    await page.click_world([50, 5, 20])
    o = await val(f"{F}.obj")
    check("object: body filter", o == {"kind": "body", "body": "bx"}, o)
    await page.js("(() => { const s = document.querySelector('.field select[title=\"Selection filter\"]'); s.value = 'any'; s.onchange(); })()")
    await page.click_world([10, -20, 0])                      # XY origin plane, in front of YZ / XZ, beside the block
    o = await val(f"{F}.obj")
    check("object: origin plane", o == {"kind": "plane", "name": "XY"}, o)
    await page.shot(os.path.join(out, "f5_object.png"))

    # ---------------------------------------------------------------- participants
    summ = lambda key: page.js(f"document.querySelector('.selbox[data-key=\"{key}\"] span').textContent")
    check("participants: Auto by default", (await summ("targets")).startswith("Auto") and await val(f"{F}.targets") is None)
    await page.js("app.payload.features.find((s) => s.id === app.dialog.f.id).participants = ['bx', 'cy']; app.dialog.renderFields()")
    check("participants: Auto (N bodies) from st.participants", await summ("targets") == "Auto (2 bodies)", await summ("targets"))
    await page.click_el('.selbox[data-key="targets"]')
    check("participants: activated", await active() == "targets")
    check("participants: auto highlights participants", await page.js("app.dialog.selectionHighlights().length") == 2)
    await page.click_world([50, 5, 20])
    check("participants: pick -> explicit list", await val(f"{F}.targets") == ["bx"])
    await page.click_world(cyl)
    check("participants: second body", await val(f"{F}.targets") == ["bx", "cy"])
    await page.click_world([50, 5, 20])
    check("participants: toggle off", await val(f"{F}.targets") == ["cy"])
    await page.click_el('.selbox[data-key="targets"] .clr')
    check("participants: clear -> Auto", await val(f"{F}.targets") is None and (await summ("targets")).startswith("Auto"))

    # ---------------------------------------------------------------- collapsible group
    check("group: collapsed hides children", await page.js("!document.querySelector('.selbox[data-key=\"pt\"]') && !!document.querySelector('.dlg-group[data-group=\"f5test.adv\"]')"))
    await page.click_el('.dlg-group[data-group="f5test.adv"]')
    check("group: expand shows children", await page.js("!!document.querySelector('.selbox[data-key=\"pt\"]') && !!document.querySelector('.selbox[data-key=\"ax\"]')"))

    # ---------------------------------------------------------------- point
    await page.click_el('.selbox[data-key="pt"]')
    check("point: activated", await active() == "pt")
    await page.click_world([0, 0, 0])
    check("point: origin", await val(f"{F}.pt") == ["0", "0", "0"] and await summ("pt") == "Origin", [await val(f"{F}.pt"), await summ("pt")])
    await page.click_world([-20, 20, 0])
    check("point: sketch point", await val(f"{F}.pt") == ["-20", "20", "0"] and await summ("pt") == "Sketch point", await val(f"{F}.pt"))
    await page.click_world([40, 0, 35])
    check("point: circle centre", await val(f"{F}.pt") == ["40", "0", "35"] and await summ("pt") == "Circle centre", await val(f"{F}.pt"))
    await page.click_world([60, -15, 0])
    check("point: vertex", await val(f"{F}.pt") == ["60", "-15", "0"] and await summ("pt") == "Vertex", await val(f"{F}.pt"))
    check("point: highlighted", await page.js("JSON.stringify(app.dialog.selectionHighlights())") == '[{"kind":"point","p":[60,-15,0]}]')

    # ---------------------------------------------------------------- axis v2
    await page.click_el('.selbox[data-key="ax"]')
    check("axis2: no default", await val(f"{F}.ax") is None and await summ("ax") == "Select axis")
    opts = await page.js("[...document.querySelector('.selbox[data-key=\"ax\"]').parentElement.querySelector('select').options].map((o) => o.value)")
    check("axis2: dropdown has sketch H/V + world XYZ", opts[:6] == ["", "s:u", "s:v", "w:X", "w:Y", "w:Z"], opts)
    await page.js("(() => { const s = document.querySelector('.selbox[data-key=\"ax\"]').parentElement.querySelector('select'); s.value = 'w:Z'; s.onchange(); })()")
    check("axis2: world Z", await val(f"{F}.ax") == {"world": "Z"} and await summ("ax") == "World Z")
    await page.js("(() => { const s = document.querySelector('.selbox[data-key=\"ax\"]').parentElement.querySelector('select'); s.value = 's:v'; s.onchange(); })()")
    check("axis2: sketch V", await val(f"{F}.ax") == {"sketch_axis": "v"})
    await page.click_el('.selbox[data-key="ax"]')
    await page.click_world(cyl)
    a = await val(f"{F}.ax")
    check("axis2: cylinder face pick", a and "face" in a and a["face"]["p"][2] > 20, a)
    await page.click_world([40, -15, 20])                     # straight top edge of the block
    a = await val(f"{F}.ax")
    check("axis2: edge pick", a and a.get("edge", {}).get("t") == "line", a)
    await page.click_el('.selbox[data-key="ax"] .clr')
    check("axis2: clear -> null (not 'Z')", await val(f"{F}.ax") is None)
    await page.shot(os.path.join(out, "f5_group_point_axis.png"))

    # ---------------------------------------------------------------- list (sets with sub-fields)
    await page.click_el('[data-list="sets"] .flist-add')
    check("list: add row", await val(f"{F}.sets") == [{"edges": {"items": []}, "radius": "1"}])
    check("list: new row active, its edges box receives picks", await active() == "sets" and await page.js("document.querySelector('.selbox[data-key=\"sets/0/edges\"]').classList.contains('active')"))
    await page.click_world([40, -15, 20])
    await page.js("(() => { const i = document.querySelector('[data-list=\"sets\"] .frow.active input.expr'); i.value = '2.5'; i.dispatchEvent(new KeyboardEvent('keydown', {key: 'Enter'})); })()")
    s = await val(f"{F}.sets")
    check("list: pick + sub-field edit go into row 1", len(s) == 1 and len(s[0]["edges"]["items"]) == 1 and s[0]["radius"] == "2.5", s)
    await page.click_el('[data-list="sets"] .flist-add')
    await page.click_world([60, 0, 20])
    await page.click_world([60, -15, 10])
    s = await val(f"{F}.sets")
    check("list: row 2 gets its own edges", len(s) == 2 and len(s[0]["edges"]["items"]) == 1 and len(s[1]["edges"]["items"]) == 2, s)
    check("list: highlights = active row only", await page.js("app.dialog.selectionHighlights().length") == 2)
    await page.click_el('[data-list="sets"] .frow[data-row="0"] .frow-title')
    check("list: click row 1 makes it active", await page.js("document.querySelector('[data-list=\"sets\"] .frow.active').dataset.row") == "0")
    await page.click_world([60, 0, 20])
    s = await val(f"{F}.sets")
    check("list: picks now go to row 1", len(s[0]["edges"]["items"]) == 2 and len(s[1]["edges"]["items"]) == 2, s)
    await page.click_el('[data-list="sets"] .frow[data-row="1"] button[title="Move up"]')
    s = await val(f"{F}.sets")
    check("list: move up reorders, active row follows", s[0]["radius"] == "1" and s[1]["radius"] == "2.5" and await page.js("document.querySelector('[data-list=\"sets\"] .frow.active').dataset.row") == "1", s)
    await page.click_el('[data-list="sets"] .frow[data-row="0"] button[title="Remove"]')
    s = await val(f"{F}.sets")
    check("list: remove row", len(s) == 1 and s[0]["radius"] == "2.5", s)

    # ---------------------------------------------------------------- list with addOnPick (points)
    await page.click_el('[data-list="pts"] .flist-add')
    check("list addOnPick: add mode active", await active() == "pts" and await page.js("document.querySelector('[data-list=\"pts\"] .flist-add').classList.contains('active')"))
    await page.click_world([0, 0, 0])
    await page.click_world([-20, 20, 0])
    await page.click_world([40, 0, 35])
    p = await val(f"{F}.pts")
    check("list addOnPick: each pick adds a row", p == [{"p": ["0", "0", "0"]}, {"p": ["-20", "20", "0"]}, {"p": ["40", "0", "35"]}], p)
    check("list addOnPick: add mode highlights every row", await page.js("app.dialog.selectionHighlights().length") == 3)
    await page.click_el('[data-list="pts"] .frow[data-row="1"] .frow-title')
    await page.click_world([60, -15, 20])
    p = await val(f"{F}.pts")
    check("list addOnPick: active row is edited, not appended", len(p) == 3 and p[1] == {"p": ["60", "-15", "20"]}, p)
    await page.shot(os.path.join(out, "f5_lists.png"))

    # ---------------------------------------------------------------- round trip
    feat = await page.js("JSON.stringify(app.project.features.find((f) => f.type === 'f5test'))")
    feat = json.loads(feat)
    check("round trip: feature JSON holds every value", feat["obj"] == {"kind": "plane", "name": "XY"} and "targets" not in feat and feat["pt"] == ["60", "-15", "0"]
          and feat["ax"] is None and len(feat["sets"]) == 1 and len(feat["pts"]) == 3, feat)
    # re-open the saved feature: values come back into the controls
    await page.js("(() => { const f = app.project.features.find((x) => x.type === 'f5test'); app.closeDialog(true); app.openFeatureDialog('f5test', f, null, {noSwing: true}); })()")
    await asyncio.sleep(0.5)
    check("round trip: reopened summaries", await summ("obj") == "XY plane" and await page.js("document.querySelectorAll('[data-list=\"pts\"] .frow').length") == 3)
    await page.js("app.closeDialog(false)")

    # ---------------------------------------------------------------- every existing dialog still opens
    bad = await page.js("""(async () => { const core = await import('/js/dialogs/core.js'); const bad = [];
        for (const t of Object.keys(core.FEATURES)) { if (t === 'sketch' || t === 'f5test') continue;
          try { app.openFeatureDialog(t, null, null, {noSwing: true}); app.closeDialog(false, true); } catch (e) { bad.push(t + ': ' + e.message); } }
        return bad; })()""")
    check("every dialog type opens", bad == [], bad)


async def main(out):
    os.makedirs(out, exist_ok=True)
    url = os.environ.get("FORGE_URL")
    server = None
    if not url:
        port = free_port()
        server = subprocess.Popen([sys.executable, "run.py", "--no-browser", "--port", str(port)], cwd=ROOT,
                                  stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        url = f"http://127.0.0.1:{port}/"
        for _ in range(100):
            try:
                urllib.request.urlopen(url, timeout=1)
                break
            except Exception:
                time.sleep(0.2)
    cdp = int(os.environ.get("FORGE_CDP") or free_port())
    prof = tempfile.mkdtemp()
    edge = subprocess.Popen([EDGE, "--headless=new", f"--remote-debugging-port={cdp}", f"--user-data-dir={prof}",
                             "--window-size=1500,900", "--use-angle=swiftshader", "--enable-unsafe-swiftshader",
                             "--no-first-run", "about:blank"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        for _ in range(50):
            try:
                tabs = json.loads(urllib.request.urlopen(f"http://127.0.0.1:{cdp}/json").read())
                target = next(t for t in tabs if t["type"] == "page")
                break
            except Exception:
                time.sleep(0.2)
        async with websockets.connect(target["webSocketDebuggerUrl"], max_size=50_000_000) as ws:
            page = Page(ws)
            asyncio.create_task(page.reader())
            await page.call("Runtime.enable")
            await page.call("Page.enable")
            await page.call("Emulation.setDeviceMetricsOverride", width=1500, height=900, deviceScaleFactor=1, mobile=False)
            await page.call("Page.navigate", url=url)
            for _ in range(60):
                await asyncio.sleep(0.5)
                if await page.js("!!(window.app && app.payload)"):
                    break
            try:
                await run(page, out)
            except Exception as exc:  # noqa: BLE001
                check("test ran to completion", False, repr(exc))
                await page.shot(os.path.join(out, "f5_failure.png"))
            for line in page.logs:
                print(line)
            check("no console errors / exceptions", not page.logs, page.logs)
    finally:
        subprocess.run(["taskkill", "/T", "/F", "/PID", str(edge.pid)], capture_output=True)
        edge.kill()
        subprocess.run(["powershell", "-NoProfile", "-Command",
                        "Get-CimInstance Win32_Process -Filter \"Name='msedge.exe'\" | Where-Object { $_.CommandLine -like "
                        f"'*{prof}*' }} | ForEach-Object {{ Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }}"],
                       capture_output=True)
        if server:
            server.kill()
    print(f"== {len(FAILS)} failed ==" if FAILS else "== all F5 field checks passed ==")
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main(sys.argv[1] if len(sys.argv) > 1 else str(ROOT / "exports" / "f5"))))
