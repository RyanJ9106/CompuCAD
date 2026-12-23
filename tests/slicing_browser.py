"""Browser test of the automatic print settings in the PRINT panel (web/js/print/settings.js): the checkbox, goal and
presets, the settings list (edit, per part, reset, invalid input, undo / redo without a rebuild), the estimate (result,
out of date, cancel, not confirmed), send with and without the settings, no slicer, another slicer, new projects.
    FORGE_CDP=10290 .venv/Scripts/python tests/slicing_browser.py [out_dir] [--port 9290]
Starts its own server (tests/slicing_server.py: made-up presets, stand-in slicer, temp folder) and drives headless Edge with
real mouse / keys. No slicer is needed and no window is ever opened. Exit code 0 when every check passes.
"""
import asyncio
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request
import zipfile
from pathlib import Path

import websockets

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from manip_browser import CDP, EDGE, Browser  # noqa: E402

PORT = int(sys.argv[sys.argv.index("--port") + 1]) if "--port" in sys.argv else 9290
TMP = Path(tempfile.mkdtemp(prefix="slicing_browser_"))
URL = f"http://127.0.0.1:{PORT}/"
FAILS = []
PROJECT = {
    "format": "cadproj", "version": 1, "name": "settings ui test", "units": "mm", "material": "PLA", "parameters": {},
    "features": [{"id": "a", "type": "box", "size": [40, 30, 12], "position": [0, 0, 0], "operation": "new"},
                 {"id": "b", "type": "box", "size": [20, 20, 25], "position": [60, 0, 0], "operation": "new"}],
    "bodies": {"a": {"name": "Tray"}, "b": {"name": "Post"}}, "rollback": None,
}
WALLS = {"key": "wall_loops", "value": 5, "reason": "Thicker walls so the thin rim is solid.", "goal": "balanced"}
RULES = [WALLS,
         {"key": "wall_loops", "value": 6, "reason": "Strong: extra walls.", "goal": "strong"},
         {"key": "enable_support", "value": True, "reason": "One overhang needs support."},
         {"key": "brim_type", "value": "outer_only", "reason": "Tall and narrow: a brim keeps it down.", "scope": "b"}]
control_state = {"rules": RULES}


def control(**kw):
    control_state.update(kw)
    (TMP / "control.json").write_text(json.dumps(control_state), encoding="utf-8")


def check(name, cond, got=None):
    print(("ok    " if cond else "FAIL  ") + name + ("" if got is None else f"   [{json.dumps(got, default=str)[:400]}]"))
    if not cond:
        FAILS.append(name)


async def until(b, expr, limit=20.0):
    t = time.time()
    v = None
    while time.time() - t < limit:
        v = await b.js(expr)
        if v:
            return v
        await asyncio.sleep(0.15)
    return v


IDLE = "!app.print.auto.loading && !!app.print.layout"


async def settle(b):
    await asyncio.sleep(0.3)
    await until(b, IDLE, 30)
    await asyncio.sleep(0.15)


async def pos(b, sel):
    return await b.js(f"""(() => {{ const e = document.querySelector({json.dumps(sel)}); if (!e) return null; e.scrollIntoView({{block: 'nearest'}});
      const r = e.getBoundingClientRect(); return [r.left + r.width / 2, r.top + r.height / 2]; }})()""")


async def click(b, sel, settle_=True):
    p = await pos(b, sel)
    if not p:
        check(f"element {sel} exists", False)
        return
    await b.click(*p)
    if settle_:
        await settle(b)


async def press(b, key, code, vk, mods=0, text=""):
    await b.call("Input.dispatchKeyEvent", type="keyDown", key=key, code=code, modifiers=mods, windowsVirtualKeyCode=vk, text=text)
    await b.call("Input.dispatchKeyEvent", type="keyUp", key=key, code=code, modifiers=mods, windowsVirtualKeyCode=vk)


async def choose(b, sel, value):
    """Pick an option of a select with the arrow keys."""
    q = f"document.querySelector({json.dumps(sel)})"
    d = await b.js(f"(() => {{ const e = {q}; if (!e) return null; e.scrollIntoView({{block: 'nearest'}}); e.focus(); return [...e.options].findIndex((o) => o.value === {json.dumps(value)}) - e.selectedIndex; }})()")
    if d is None:
        check(f"select {sel} exists", False)
        return
    for _ in range(abs(d)):
        await press(b, "ArrowDown" if d > 0 else "ArrowUp", "ArrowDown" if d > 0 else "ArrowUp", 40 if d > 0 else 38)
    await settle(b)


async def type_in(b, sel, text, enter=True):
    p = await pos(b, sel)
    if not p:
        check(f"input {sel} exists", False)
        return
    await b.click(*p)
    await b.js(f"document.querySelector({json.dumps(sel)}).select(); 1")
    await b.call("Input.insertText", text=text)
    if enter:
        await b.key("Enter")
    await settle(b)


async def ctrl(b, ch):
    await press(b, ch, "Key" + ch.upper(), ord(ch.upper()), 2)
    await settle(b)


def val(key, scope="plate"):
    return f'#print-panel [data-as=value][data-k={key}][data-s={scope}]'


def row(key, scope="plate"):
    return f'#print-panel .as-row[data-key={key}][data-scope={scope}]'


async def text_of(b, sel):
    return await b.js(f"(document.querySelector({json.dumps(sel)}) || {{}}).textContent || ''")


async def stored(b):
    return await b.js("app.project.print && app.project.print.slicing || {}")


async def undo_len(b):
    return await b.js("app.undoStack.length")


def prefs():
    try:
        return json.loads((TMP / "prefs.json").read_text(encoding="utf-8"))
    except OSError:
        return {}


def sent():
    f = TMP / "exports" / "print" / "settings ui test.3mf"
    if not f.exists():
        return None
    try:
        with zipfile.ZipFile(f) as z:
            names = z.namelist()
            cfg = json.loads(z.read("Metadata/project_settings.config")) if "Metadata/project_settings.config" in names else None
        f.unlink()
    except (PermissionError, zipfile.BadZipFile):   # the server is still writing it: the caller asks again
        return None
    return {"cfg": cfg}


async def send(b):
    await click(b, "#print-panel [data-g=send]", False)
    for _ in range(100):
        await asyncio.sleep(0.2)
        r = sent()
        if r is not None:
            await asyncio.sleep(0.5)
            return r
    return None


async def estimate(b):
    await click(b, "#print-panel [data-as=estimate]", False)
    await until(b, "app.print.auto.est && !app.print.auto._running() && !!document.querySelector('#print-panel [data-as=estimate]')", 40)


async def run(b, out, proj):
    await b.js(f"app.open({json.dumps(proj)})")
    await asyncio.sleep(3)
    await b.js("""window.__rb = 0; const real = app._rebuildOnce.bind(app); app._rebuildOnce = (u) => { window.__rb++; return real(u); }; 1""")
    control(installed=False)
    await click(b, '.tab[data-tab="print"]', False)
    await until(b, "!!app.print.auto.presets", 30)
    await settle(b)
    q = "document.querySelector('#print-panel [data-as=auto]')"
    st = await b.js(f"({{checked: {q}.checked, disabled: {q}.disabled, why: (document.querySelector('#print-panel .as-reason') || {{}}).textContent}})")
    check("no slicer: checkbox off and disabled, with the reason", not st["checked"] and st["disabled"] and "not found" in (st["why"] or ""), st)
    control(installed=True)
    await b.js("app.print.auto.load(); 1")
    await settle(b)
    check("slicer there: checkbox enabled, no settings while off", await b.js(f"!{q}.disabled && !{q}.checked && !document.querySelector('#print-panel .as-list')"))

    control(delay=1.5)
    u0 = await undo_len(b)
    await click(b, "#print-panel [data-as=auto]", False)
    check("tick: a spinner while the settings load, the view stays usable",
          await until(b, "!!document.querySelector('#print-panel .as-wait .as-dot')", 3) and await b.js("app.viewer.bodies.size === 2"))
    await until(b, "!!document.querySelector('#print-panel .as-list')", 30)
    await settle(b)
    control(delay=0)
    st = await b.js("({auto: app.project.print.autoSettings})")
    check("tick: stored in the project as one undo step", st["auto"] is True and await undo_len(b) == u0 + 1, st)
    check("tick: remembered for new projects", prefs().get("autoSettings") is True, prefs())
    r = await text_of(b, row("wall_loops"))
    check("list: changed settings with value, preset value and reason", all(s in r for s in ("Walls", "automatic", "2 →", WALLS["reason"])), r)
    keys = await b.js("[...document.querySelectorAll('#print-panel .as-row')].map((r) => r.dataset.scope + ':' + r.dataset.key)")
    check("list: only what differs from the preset, the part's own value under its name",
          keys == ["plate:wall_loops", "plate:enable_support", "b:brim_type"] and "Post" in await text_of(b, "#print-panel .as-partname"), keys)
    picks = await b.js("""(() => { const s = document.querySelector('#print-panel [data-fk=process]');
      return {v: s.value, groups: [...s.querySelectorAll('optgroup')].map((g) => g.label), text: s.selectedOptions[0].textContent,
        under: s.closest('.as-field').textContent, filament: document.querySelector('#print-panel [data-fk=filament]').value,
        machine: !!document.querySelector('#print-panel [data-fk=machine]')}; })()""")
    check("presets: own first, last used labelled, no printer choice when there is only one",
          picks["v"] == "0.28 Draft" and picks["groups"] == ["Your presets", "Built-in presets"] and "last used" in picks["text"]
          and picks["filament"] == "My PLA" and not picks["machine"], picks)
    await b.shot(os.path.join(out, "settings_on.png"))

    rb = await b.js("window.__rb")
    await choose(b, "#print-panel [data-fk=goal]", "strong")
    check("goal: stored and the automatic values follow",
          (await stored(b)).get("goal") == "strong" and await b.js(f"document.querySelector('{val('wall_loops')}').value") == "6", await stored(b))
    await choose(b, "#print-panel [data-fk=goal]", "balanced")
    await choose(b, "#print-panel [data-fk=process]", "My strong")
    check("process preset: picked for this print", (await stored(b)).get("process") == "My strong", await stored(b))
    r = await text_of(b, row("wall_loops"))
    check("list follows the preset (4 walls already in it)", "4 →" in r, r)
    await click(b, "#print-panel [data-as=default][data-k=process]")
    check("make this my default: kept on this computer", prefs().get("process") == "My strong", prefs())
    await click(b, "#print-panel [data-as=unpick][data-k=process]")
    check("undo my choice: the default is used again", "process" not in await stored(b)
          and "Your default" in await b.js("document.querySelector('#print-panel [data-fk=process]').closest('.as-field').textContent"))
    await choose(b, "#print-panel [data-fk=process]", "0.20 Normal")

    await click(b, "#print-panel [data-as=all]")
    n = await b.js("document.querySelectorAll('#print-panel .as-row[data-scope=plate]').length")
    check("show all: the main settings, grouped", n >= 10 and await b.js("document.querySelectorAll('#print-panel .as-group').length") >= 4, n)
    await b.shot(os.path.join(out, "settings_all.png"))

    u0 = await undo_len(b)
    await type_in(b, val("wall_loops"), "7")
    s = await stored(b)
    check("edit a plate value: stored, marked as yours, one undo step",
          s["overrides"]["plate"] == {"wall_loops": "7"} and await undo_len(b) == u0 + 1 and "yours" in await text_of(b, row("wall_loops")), s)
    r = await text_of(b, row("wall_loops"))
    check("edit: says what automatic would be", "Automatic would be 5" in r, r)
    await choose(b, val("sparse_infill_pattern"), "gyroid")
    check("edit a choice", (await stored(b))["overrides"]["plate"].get("sparse_infill_pattern") == "gyroid", await stored(b))
    await click(b, val("enable_support"))
    check("edit a checkbox", (await stored(b))["overrides"]["plate"].get("enable_support") == "0", await stored(b))

    u0 = await undo_len(b)
    await choose(b, "#print-panel [data-fk=scope]", "b")
    check("per part: arrows walk the list and keep the focus", await b.js("document.activeElement.dataset.fk") == "scope")
    check("per part: choosing the part is not an edit", await undo_len(b) == u0 and "same as the whole plate" in await text_of(b, "#print-panel .as-hint"))
    await type_in(b, val("sparse_infill_density", "b"), "40")
    s = await stored(b)
    check("per part value: stored for that part only", s["overrides"]["bodies"] == {"b": {"sparse_infill_density": "40%"}}
          and "sparse_infill_density" not in s["overrides"]["plate"], s)
    check("per part: plate value shown next to it", "Whole plate: 15%" in await text_of(b, row("sparse_infill_density", "b")))
    await b.shot(os.path.join(out, "settings_part.png"))
    await choose(b, "#print-panel [data-fk=scope]", "plate")
    check("plate view: the part's values under its name",
          await b.js('!!document.querySelector("#print-panel .as-part[data-part=b] .as-row[data-key=sparse_infill_density]")'))

    await click(b, row("wall_loops") + " [data-del]")
    check("reset: back to the automatic value", "wall_loops" not in (await stored(b))["overrides"]["plate"]
          and await b.js(f"document.querySelector('{val('wall_loops')}').value") == "5")
    await click(b, row("wall_loops") + " [data-as=set]")
    check("use preset: pinned to the preset's value", (await stored(b))["overrides"]["plate"].get("wall_loops") == "2"
          and await b.js(f"document.querySelector('{val('wall_loops')}').value") == "2", await stored(b))

    u0, before = await undo_len(b), await stored(b)
    await type_in(b, val("sparse_infill_density"), "500")
    r = await text_of(b, row("sparse_infill_density") + " .as-err")
    check("invalid: message, nothing stored", "at most 100" in r and await stored(b) == before and await undo_len(b) == u0, r)
    await type_in(b, val("top_shell_layers"), "2.5")
    r = await text_of(b, row("top_shell_layers") + " .as-err")
    check("invalid: whole number needed", "whole number" in r and await stored(b) == before, r)
    await type_in(b, val("sparse_infill_density"), "25")
    check("a valid value clears the message", await b.js(f"document.querySelector('{row('sparse_infill_density')} .as-err').classList.contains('hidden')")
          and (await stored(b))["overrides"]["plate"].get("sparse_infill_density") == "25%")

    u0 = await undo_len(b)
    await choose(b, "#print-panel [data-fk=goal]", "fast")
    await ctrl(b, "z")
    check("Ctrl+Z works with the focus still on a list", await undo_len(b) == u0 and (await stored(b)).get("goal") == "balanced", await stored(b))
    lay = await b.js("app.print._seq")
    await ctrl(b, "z")
    check("undo: the value is gone, the panel follows", "sparse_infill_density" not in (await stored(b))["overrides"]["plate"]
          and await b.js(f"document.querySelector('{val('sparse_infill_density')}').value") == "15", await stored(b))
    await ctrl(b, "y")
    check("redo: back", await b.js(f"document.querySelector('{val('sparse_infill_density')}').value") == "25")
    check("no rebuild and no new layout for any of this", await b.js("window.__rb") == rb and await b.js("app.print._seq") == lay,
          [rb, await b.js("window.__rb")])

    await estimate(b)
    r = await text_of(b, "#print-panel .as-est")
    check("estimate: time, grams, supports, confirmed", "min" in r and " g" in r and "upports" in r and "confirmed by Bambu Studio" in r and "Out of date" not in r, r)
    await b.shot(os.path.join(out, "estimate.png"))
    await type_in(b, val("sparse_infill_density"), "30")
    check("out of date after an edit", "Out of date" in await text_of(b, "#print-panel .as-est"))
    await ctrl(b, "z")
    check("undo: the estimate counts again", "Out of date" not in await text_of(b, "#print-panel .as-est"))

    control(mode="slow:30")
    await click(b, "#print-panel [data-as=estimate]", False)
    check("estimate: progress with Cancel", await until(b, "!!document.querySelector('#print-panel .as-prog [data-as=cancel]')", 5))
    await asyncio.sleep(1.0)
    t = time.time()
    await click(b, "#print-panel [data-as=cancel]", False)
    await until(b, "!!document.querySelector('#print-panel [data-as=estimate]')", 15)
    took = time.time() - t
    r = await text_of(b, "#print-panel .as-est")
    check("cancel: stopped quickly", "cancelled" in r and took < 8, [r, round(took, 1)])
    control(mode="drop:wall_loops")
    await estimate(b)
    r = await text_of(b, "#print-panel .as-est")
    check("not confirmed: a clear warning naming what did not arrive", "Not confirmed" in r and "Walls: wanted 2" in r, r)
    await b.shot(os.path.join(out, "not_confirmed.png"))
    control(mode="ok")

    r = await send(b)
    cfg = (r or {}).get("cfg") or {}
    check("send: the file carries the settings", cfg.get("wall_loops") == "2" and cfg.get("sparse_infill_density") == "25%"
          and cfg.get("print_settings_id") == "0.20 Normal", {k: cfg.get(k) for k in ("wall_loops", "sparse_infill_density", "print_settings_id")})
    check("send: says so", "automatic settings" in await text_of(b, "#toasts"), await text_of(b, "#toasts"))

    await b.js("app.pushUndo(); app.print.printBlock().printer = {name: 'Bambu Lab H2D', bed: [350, 320, 325], nozzle: 0.4, layer: 0.2, overhang: 45, slicer: 'orca'}; app.print.refresh(); 1")
    await asyncio.sleep(0.5)
    await settle(b)
    r = await text_of(b, "#print-panel .as-reason")
    check("another slicer: reason shown, no settings list", "Only for Bambu Studio" in r and await b.js("!document.querySelector('#print-panel .as-list')"), r)
    r = await send(b)
    check("another slicer: plain file and why", r is not None and r["cfg"] is None and "Bambu Studio" in await text_of(b, "#print-panel .as-est"),
          await text_of(b, "#print-panel .as-est"))
    await ctrl(b, "z")
    await b.js("app.print.refresh(); 1")
    await asyncio.sleep(0.5)
    await settle(b)

    await b.call("Emulation.setDeviceMetricsOverride", width=1280, height=720, deviceScaleFactor=1, mobile=False)
    await asyncio.sleep(1)
    await estimate(b)
    fit = await b.js("""(() => { const p = document.querySelector('#print-panel'), v = document.querySelector('#viewport').getBoundingClientRect(), r = p.getBoundingClientRect();
      const wide = [...p.querySelectorAll('*')].filter((e) => { const b = e.getBoundingClientRect(); return b.width && b.right > r.right + 1; }).map((e) => e.className || e.tagName);
      const s = p.querySelector('.pp-scroll'), f = p.querySelector('.pp-foot').getBoundingClientRect();
      return {wide, sideways: s.scrollWidth - s.clientWidth, below: r.bottom - v.bottom, send: f.bottom <= r.bottom + 1, scroll: s.clientHeight}; })()""")
    check("1280x720: fits, no sideways scroll, Send stays visible", not fit["wide"] and fit["sideways"] <= 0 and fit["below"] <= 0 and fit["send"] and fit["scroll"] > 120, fit)
    await b.js("document.querySelector('#print-panel .pp-scroll').scrollTop = 0; 1")
    await b.shot(os.path.join(out, "small_screen.png"))
    await b.call("Emulation.setDeviceMetricsOverride", width=1500, height=900, deviceScaleFactor=1, mobile=False)

    r = await b.js("fetch('/api/project/new', {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify({name: 'fresh'})}).then((r) => r.json()).then((j) => j.project.print || null)")
    check("new project: starts with the box ticked", r == {"autoSettings": True}, r)
    await b.js(f"app.open({json.dumps(proj)})")
    await asyncio.sleep(3)
    await settle(b)

    await click(b, "#print-panel [data-as=auto]")
    check("off: stored, list gone, preference follows", await b.js("app.project.print.autoSettings") is False
          and await b.js("!document.querySelector('#print-panel .as-list')") and prefs().get("autoSettings") is False, prefs())
    r = await send(b)
    check("off: a plain file", r is not None and r["cfg"] is None)
    r = await b.js("fetch('/api/project/new', {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify({name: 'fresh'})}).then((r) => r.json()).then((j) => j.project.print || null)")
    check("new project after unticking: nothing added", r is None, r)
    old = TMP / "old.cadproj.json"
    old.write_text(json.dumps(PROJECT), encoding="utf-8")
    control(mode="ok")
    await b.js("fetch('/api/slicing/prefs', {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify({autoSettings: true})}); 1")
    await b.js(f"app.open({json.dumps(str(old))})")
    await asyncio.sleep(3)
    await settle(b)
    check("an existing project without the key stays off", await b.js("!document.querySelector('#print-panel [data-as=auto]').checked && !(app.project.print || {}).autoSettings"))
    errs = await b.js("JSON.stringify(window.__errs || [])")
    check("no JS exceptions", errs == "[]", errs)


async def main(out):
    out = out or str(TMP)
    os.makedirs(out, exist_ok=True)
    with socket.socket() as s:
        if s.connect_ex(("127.0.0.1", PORT)) == 0:
            sys.exit(f"port {PORT} is in use: pass --port")
    control(installed=True)
    proj = TMP / "settings_ui.cadproj.json"
    proj.write_text(json.dumps(PROJECT), encoding="utf-8")
    log = open(TMP / "server.log", "w")
    srv = subprocess.Popen([sys.executable, str(HERE / "slicing_server.py"), str(TMP), str(PORT)], stdout=log, stderr=log)
    proc = None
    try:
        for _ in range(150):
            try:
                urllib.request.urlopen(URL + "api/slicing/prefs", timeout=2)
                break
            except Exception:  # noqa: BLE001
                time.sleep(0.2)
        proc = subprocess.Popen([EDGE, "--headless=new", f"--remote-debugging-port={CDP}", f"--user-data-dir={tempfile.mkdtemp()}", "--window-size=1500,900",
                                 "--use-angle=swiftshader", "--enable-unsafe-swiftshader", "--no-first-run", "about:blank"],
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        page = None
        for _ in range(100):
            try:
                page = next(t for t in json.loads(urllib.request.urlopen(f"http://127.0.0.1:{CDP}/json").read()) if t["type"] == "page")
                break
            except Exception:  # noqa: BLE001
                time.sleep(0.2)
        async with websockets.connect(page["webSocketDebuggerUrl"], max_size=50_000_000) as ws:
            b = Browser(ws)
            asyncio.create_task(b.reader())
            await b.call("Runtime.enable")
            await b.call("Page.enable")
            await b.call("Emulation.setDeviceMetricsOverride", width=1500, height=900, deviceScaleFactor=1, mobile=False)
            await b.call("Page.navigate", url=URL)
            await asyncio.sleep(2)
            await until(b, "typeof window.app === 'object' && !!window.app && typeof window.app.open === 'function'", 60)
            await b.js("window.__errs = []; window.addEventListener('error', (e) => window.__errs.push(String(e.message)));"
                       " window.addEventListener('unhandledrejection', (e) => window.__errs.push(String(e.reason))); 1")
            await run(b, out, str(proj))
    finally:
        if proc:
            subprocess.run(["taskkill", "/F", "/T", "/PID", str(proc.pid)], capture_output=True)
        subprocess.run(["taskkill", "/F", "/T", "/PID", str(srv.pid)], capture_output=True)
        log.close()
        if FAILS:
            print((TMP / "server.log").read_text(errors="replace")[-3000:])
        else:
            shutil.rmtree(TMP, ignore_errors=True) if out != str(TMP) else None
    print("PASSED" if not FAILS else f"FAILED: {len(FAILS)} check(s): {FAILS}")
    return 1 if FAILS else 0


if __name__ == "__main__":
    args = [a for i, a in enumerate(sys.argv[1:], 1) if a != "--port" and sys.argv[i - 1] != "--port"]
    sys.exit(asyncio.run(main(args[0] if args else None)))
