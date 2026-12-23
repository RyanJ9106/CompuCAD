"""Browser test of "Compare…" in the PRINT panel (web/js/print/compare.js): open, progress, rows filling, cancel, use and
undo, out of date, several load cases, target not met, no load case, small screen.
    FORGE_CDP=10290 .venv/Scripts/python tests/slicing_compare_browser.py [out_dir] [--port 9291]
Server, stand-in slicer and helpers of slicing_browser.py (made-up presets, temp folder, headless Edge, no slicer window);
the strength check is the real one. Exit code 0 when every check passes.
"""
import asyncio
import json
import os
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
if "--port" not in sys.argv:            # its own port: it may run beside slicing_browser.py
    sys.argv += ["--port", "9291"]
import slicing_browser as SB  # noqa: E402
from slicing_browser import check, choose, click, control, ctrl, settle, text_of, type_in, until, val  # noqa: E402

P = "#compare-panel"
DONE = "!!app.print.auto.compare.job && !['starting', 'queued', 'running'].includes(app.print.auto.compare.job.status)"
ROWS = f"""[...document.querySelectorAll('{P} tbody tr')].map((r) => ({{id: r.dataset.row, cur: r.classList.contains('cur'),
  text: r.textContent.replace(/\\s+/g, ' ').trim(), use: (r.querySelector('[data-cp=use]') || {{}}).disabled === false}}))"""
RULES = [{"key": "wall_loops", "value": 5, "reason": "Strong: walls.", "goal": "strong"},
         {"key": "sparse_infill_density", "value": "100%", "reason": "Strong: solid.", "goal": "strong"},
         {"key": "sparse_infill_density", "value": "10%", "reason": "Least filament.", "goal": "least"},
         {"key": "wall_loops", "value": 3, "reason": "Fast: walls.", "goal": "fast"}]


async def rows(b):
    return {r["id"]: r for r in await b.js(ROWS)}


async def finished(b, limit=120):
    await asyncio.sleep(0.4)
    await until(b, DONE, limit)
    await settle(b)


async def stored(b):
    return await b.js("(app.project.print || {}).slicing || {}")


async def run(b, out, proj):
    await b.js(f"app.open({json.dumps(proj)})")
    await asyncio.sleep(3)
    await b.js("""window.__rb = 0; const real = app._rebuildOnce.bind(app); app._rebuildOnce = (u) => { window.__rb++; return real(u); }; 1""")
    await click(b, '.tab[data-tab="print"]', False)
    await until(b, "!!document.querySelector('#print-panel [data-as=compare]')", 60)
    await settle(b)
    check("the panel offers Compare", "Compare" in await text_of(b, "#print-panel [data-as=compare]"))
    rb = await b.js("window.__rb")
    before = await b.js("JSON.stringify(app.project)")
    u0 = await b.js("app.undoStack.length")

    control(mode="slow:1.5")
    await click(b, "#print-panel [data-as=compare]", False)
    check("open: progress with Cancel at once, the 3D view stays usable",
          await until(b, f"!!document.querySelector('{P} .cp-prog [data-cp=cancel]')", 5) and await b.js("app.viewer.bodies.size === 1"))
    got = await until(b, f"""(() => {{ const j = app.print.auto.compare.job; if (!j || j.status !== 'running') return null;
        const d = j.rows.filter((r) => r.state === 'done').length; return d && d < j.rows.length ? [d, j.rows.length] : null; }})()""", 90)
    check("rows fill while the rest still runs", bool(got) and await b.js(f"document.querySelectorAll('{P} tbody tr .as-dot').length > 0"), got)
    await b.shot(os.path.join(out, "compare_running.png"))
    t = time.time()
    await click(b, f"{P} [data-cp=cancel]", False)
    await finished(b, 20)
    r = await text_of(b, f"{P} .cp-body")
    check("cancel: stopped quickly, says so, offers again", "Cancelled" in r and "Compare again" in r and time.time() - t < 10, [r[:120], round(time.time() - t, 1)])

    control(mode="ok")
    await click(b, f"{P} [data-cp=again]", False)
    await finished(b)
    r = await rows(b)
    check("done: four goals and the lightest", list(r) == ["strong", "balanced", "fast", "least", "lightest"], list(r))
    check("each row: time, grams, supports, strength in kg with safety, confirmed",
          all(s in r["strong"]["text"] for s in ("min", " g", "none", " kg", "safety", "✓")) and "5 walls" in r["strong"]["text"], r["strong"]["text"])
    check("the current row is marked and has no button", r["balanced"]["cur"] and "current" in r["balanced"]["text"] and not r["balanced"]["use"] and r["strong"]["use"], r["balanced"])
    check("too weak rows say so", "below 2" in r["balanced"]["text"] and "below 2" not in r["strong"]["text"], [r["balanced"]["text"], r["strong"]["text"]])
    body = await text_of(b, f"{P}")
    check("load case named; strength said to be an estimate", "Shelf load" in body and "estimate" in body, body[-300:])
    check("nothing was written to the project", await b.js("JSON.stringify(app.project)") == before and await b.js("app.undoStack.length") == u0)
    fit = await b.js(f"""(() => {{ const p = document.querySelector('{P}').getBoundingClientRect(), s = document.querySelector('#print-panel').getBoundingClientRect(),
        v = document.querySelector('#viewport').getBoundingClientRect(), t = document.querySelector('{P} .cp-body');
        return {{left: p.left - s.right, right: v.right - p.right, below: p.bottom - v.bottom, sideways: t.scrollWidth - t.clientWidth}}; }})()""")
    check("beside the print panel, inside the view", fit["left"] >= 0 and fit["right"] >= 0 and fit["below"] <= 0 and fit["sideways"] <= 0, fit)
    await b.shot(os.path.join(out, "compare_done.png"))

    n = await b.js("app.print.auto.compare.job.stats.slices")
    await click(b, f"{P} [data-cp=again]", False)
    await finished(b)
    again = await rows(b)
    check("again: the same table, nothing sliced anew", [x["text"] for x in again.values()] == [x["text"] for x in r.values()]
          and await b.js("app.print.auto.compare.job.stats.slices") == 0, [n])

    await click(b, f"{P} [data-cp=use][data-id=lightest]")
    s = await stored(b)
    check("use: goal and the values from the search stored, one undo step", s.get("goal") == "balanced" and len(s.get("fromCompare") or []) == 2
          and "sparse_infill_density" in s["overrides"]["plate"] and await b.js("app.undoStack.length") == u0 + 1, s)
    r = await rows(b)
    check("use: the row is now the current one, the table stays valid", r["lightest"]["cur"] and not r["balanced"]["cur"] and r["balanced"]["use"]
          and "Out of date" not in await text_of(b, P), [x["cur"] for x in r.values()])
    check("the settings list marks them as from Compare", "from Compare" in await text_of(b, "#print-panel .as-list"))
    await b.shot(os.path.join(out, "compare_used.png"))
    await ctrl(b, "z")
    r = await rows(b)
    check("undo: values gone, the old row is current again", "fromCompare" not in await stored(b) and r["balanced"]["cur"] and not r["lightest"]["cur"], await stored(b))
    await ctrl(b, "y")
    check("redo: back", (await rows(b))["lightest"]["cur"])

    await click(b, f"{P} [data-cp=use][data-id=strong]")
    s = await stored(b)
    check("use a goal: the searched values go with the row they came from", s.get("goal") == "strong" and "fromCompare" not in s and "overrides" not in s, s)
    await ctrl(b, "z")
    await choose(b, "#print-panel [data-fk=goal]", "fast")
    s = await stored(b)
    check("picking a goal in the panel drops the searched values too", s.get("goal") == "fast" and "fromCompare" not in s and "overrides" not in s, s)
    await ctrl(b, "z")

    await type_in(b, val("wall_loops"), "4")
    s = await stored(b)
    check("a value changed by hand becomes the user's own", ["plate", "wall_loops", "2"] not in (s.get("fromCompare") or []), s)
    r = await rows(b)
    check("out of date: said, and the buttons are off", "Out of date" in await text_of(b, P) and not any(x["use"] for x in r.values()), await text_of(b, f"{P} .cp-line"))
    await b.shot(os.path.join(out, "compare_stale.png"))
    await ctrl(b, "z")
    check("undo: counts again", "Out of date" not in await text_of(b, P))
    await ctrl(b, "z")          # back to before "Use this"
    check("no rebuild of the model for any of this", await b.js("window.__rb") == rb, [rb, await b.js("window.__rb")])

    await b.js("app.pushUndo(); app.project.simulations[0].loads[0].value = '40 kg'; app.scheduleSave(); app.print.auto.load(); 1")
    await settle(b)
    check("a changed load case: out of date", "Out of date" in await text_of(b, P))
    await click(b, f"{P} [data-cp=again]", False)
    await finished(b)
    r = await rows(b)
    check("target not met: said plainly with the best found", "Nothing meets the safety target of 2" in r["lightest"]["text"] and "best found" in r["lightest"]["text"]
          and not r["lightest"]["use"], r["lightest"]["text"])
    await b.shot(os.path.join(out, "compare_not_met.png"))

    await b.js("""app.pushUndo(); const s = app.project.simulations[0]; app.project.simulations.push({...JSON.parse(JSON.stringify(s)), id: 'sim2', name: 'Light shelf'});
        app.project.simulations[1].loads[0].value = '1 kg'; app.scheduleSave(); app.print.auto.load(); 1""")
    await settle(b)
    await click(b, f"{P} [data-cp=again]", False)
    await finished(b)
    check("several load cases: a picker", await b.js(f"[...document.querySelectorAll('{P} [data-cp=sim] option')].map((o) => o.value)") == ["sim1", "sim2"])
    await choose(b, f"{P} [data-cp=sim]", "sim2")
    await finished(b)
    r = await rows(b)
    check("... choosing one compares with it", await b.js("app.print.auto.compare.job.sim") == "sim2" and "below" not in r["balanced"]["text"], r["balanced"]["text"])

    await b.call("Emulation.setDeviceMetricsOverride", width=1280, height=720, deviceScaleFactor=1, mobile=False)
    await asyncio.sleep(1)
    fit = await b.js(f"""(() => {{ const p = document.querySelector('{P}').getBoundingClientRect(), s = document.querySelector('#print-panel').getBoundingClientRect(),
        v = document.querySelector('#viewport').getBoundingClientRect(), t = document.querySelector('{P} .cp-body');
        return {{left: p.left - s.right, right: v.right - p.right, below: p.bottom - v.bottom, sideways: t.scrollWidth - t.clientWidth}}; }})()""")
    check("1280x720: fits, no sideways scroll", fit["left"] >= 0 and fit["right"] >= 0 and fit["below"] <= 0 and fit["sideways"] <= 0, fit)
    await b.shot(os.path.join(out, "compare_small.png"))
    await b.call("Emulation.setDeviceMetricsOverride", width=1500, height=900, deviceScaleFactor=1, mobile=False)

    await b.key("Escape")
    check("Esc closes it", await until(b, f"!document.querySelector('{P}')", 5))
    await b.js("app.pushUndo(); delete app.project.simulations; app.scheduleSave(); app.print.auto.load(); 1")
    await settle(b)
    await click(b, "#print-panel [data-as=compare]", False)
    await finished(b)
    r = await rows(b)
    body = await text_of(b, P)
    check("no load case: time and grams only, one line saying why", list(r) == ["strong", "balanced", "fast", "least"] and "Add a load case in SIMULATE" in body
          and "Holds" not in body and "safety" not in body, [list(r), body[-200:]])
    await b.shot(os.path.join(out, "compare_no_load.png"))
    await click(b, f"{P} [data-cp=close]", False)
    check("the close button", await b.js(f"!document.querySelector('{P}')"))

    control(mode="slow:20")
    await b.js("app.project.print.slicing = {overrides: {plate: {wall_loops: '7'}}}; 1")
    await click(b, "#print-panel [data-as=compare]", False)
    await until(b, f"!!document.querySelector('{P} [data-cp=cancel]')", 5)
    await asyncio.sleep(1)
    jid = await b.js("app.print.auto.compare.job.id")
    await click(b, '.tab[data-tab="solid"]', False)
    await asyncio.sleep(2)
    st = await b.js(f"fetch('/api/slicing/compare/status?id={jid}').then((r) => r.json()).then((j) => j.status)")
    check("leaving PRINT closes it and stops the work", st == "cancelled" and await b.js(f"!document.querySelector('{P}')"), st)
    errs = await b.js("JSON.stringify(window.__errs || [])")
    check("no JS exceptions", errs == "[]", errs)


def project():
    p = json.loads((HERE / "sim_bracket.cadproj.json").read_text(encoding="utf-8"))
    p["name"] = "compare ui test"
    p["print"] = {"autoSettings": True}
    p["simulations"][0]["loads"][0]["value"] = "10 kg"
    return p


if __name__ == "__main__":
    SB.PROJECT = project()
    SB.control_state["rules"] = RULES
    SB.run = run
    args = [a for i, a in enumerate(sys.argv[1:], 1) if a != "--port" and sys.argv[i - 1] != "--port"]
    sys.exit(asyncio.run(SB.main(args[0] if args else None)))
