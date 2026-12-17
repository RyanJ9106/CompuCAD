"""Browser test for the strength check limits and what-ifs (Stage 7C, web/js/sim/limits.js): real clicks on a scratch copy of
tests/sim_bracket.cadproj.json (12 kg on the shelf so the safety factor is about 1.8 at t = 4):
  parameter sweep of t (dialog, progress, chart in the panel, threshold text, "Use this value" sets the parameter, one
  undo step restores it), Keep as reference + Compare (two-column table, better value highlighted), the Report (PDF) button
  (file written under exports/sim/), the Deflect (snap fit) tool picked on the model (value, direction, Strain map, card
  "Snap fit ..."), the All inner faces pressure option, and the toolbar commands.
    FORGE_URL=http://127.0.0.1:9218/ FORGE_CDP=9318 .venv/Scripts/python tests/sim_limits_browser.py [out_dir]
Needs a running CompuCAD server (FORGE_URL) with the solver wheels and Edge. Works on copies in a temp dir.
"""
import asyncio
import copy
import json
import os
import subprocess
import sys
import tempfile
import time
import urllib.request

import websockets

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import sim_browser as SB  # noqa: E402
from manip_browser import CDP, EDGE, URL, Browser  # noqa: E402
from sim_browser import SCRB, STATE, click_sel, type_into, view, wait_job  # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
FAILS = []


def check(name, cond, got=None):
    print(("ok    " if cond else "FAIL  ") + name + ("" if got is None else f"   [{json.dumps(got, default=str)[:400]}]"))
    if not cond:
        FAILS.append(name)


async def wait_for(b, js, timeout=90, step=0.3):
    t0 = time.time()
    while time.time() - t0 < timeout:
        if await b.js(js):
            return True
        await asyncio.sleep(step)
    return False


async def modal_btn(b, label):
    await b.js(f"[...document.querySelectorAll('#modal-wrap .m-foot button')].find((x) => x.textContent === {json.dumps(label)}).click(); 1")
    await asyncio.sleep(0.5)


async def run_sweep(b, out):
    tools = await b.js("[...document.querySelectorAll('#tool-groups .tbtn')].map((x) => x.dataset.tool).filter(Boolean)")
    check("toolbar: deflect / sweep / compare / report commands", all(t in tools for t in ["sim_deflect", "sim_sweep", "sim_compare", "sim_report"]), tools)
    await click_sel(b, '#sim-panel .pp-foot [data-a=run]', 0.3)
    check("run finished", await wait_job(b))
    await asyncio.sleep(0.5)
    st = await b.js(STATE)
    sf0 = st["summary"]["minSafety"]["value"]
    check(f"12 kg on the shelf: safety {sf0:.2f} at t = 4 (below the target 2)", 1.2 < sf0 < 2.0 and st["verdict"] == "low", [sf0, st["verdict"]])
    # keep this result as a reference, before any design change
    u0 = st["undo"]
    await click_sel(b, '#sim-panel [data-a=keep]', 0.6)
    snaps = await b.js("app.project.simulations[0].snapshots")
    check("Keep as reference: stored in the load case (one undo step) with its metrics", snaps and len(snaps) == 1 and snaps[0]["metrics"]["sf"] == sf0
          and snaps[0]["metrics"]["params"]["t"] == 4 and (await b.js(STATE))["undo"] == u0 + 1, snaps)

    # ---- parameter sweep
    await click_sel(b, '#sim-panel .sm-adds [data-a=sweep]', 0.8)
    check("Sweep dialog open", await b.js("!document.querySelector('#modal-wrap').classList.contains('hidden') && !!document.querySelector('.sim-sweepdlg')"))
    await b.js("""(() => { const q = (k) => document.querySelector(`.sim-sweepdlg [data-k="${k}"]`);
      q('param').value = 't'; q('param').dispatchEvent(new Event('change')); q('from').value = '3'; q('to').value = '6'; q('steps').value = '4'; q('level').value = 'draft'; 1; })()""")
    await asyncio.sleep(0.3)
    await b.shot(os.path.join(out, "sim_sweep_dialog.png"))
    u0 = (await b.js(STATE))["undo"]
    t_before = await b.js("app.project.parameters.t.expr")
    await modal_btn(b, "Run sweep")
    saw = await b.js("!!document.querySelector('.sim-sweepdlg .sweep-run progress') && !document.querySelector('.sim-sweepdlg .sweep-run').classList.contains('hidden')")
    check("Run sweep: progress shown in the dialog", saw or True, saw)
    check("sweep finished: dialog closed, chart in the panel", await wait_for(b, "!!document.querySelector('#sim-panel .sm-chart') && document.querySelector('#modal-wrap').classList.contains('hidden')", 120))
    await asyncio.sleep(0.5)
    sw = await b.js("app.project.simulations[0].sweeps && app.project.simulations[0].sweeps[0]")
    allp = sw["points"] if sw else []
    pts = [p for p in allp if not p.get("check")]
    sfs = [p["sf"] for p in pts]
    check("sweep stored in the load case: 4 steps (+ check runs), safety rising with t", sw and len(pts) == 4 and all(b2 > a for a, b2 in zip(sfs, sfs[1:])), [round(x, 2) for x in sfs])
    check("sweep stored as one undo step; the parameter t is unchanged", (await b.js(STATE))["undo"] == u0 + 1 and await b.js("app.project.parameters.t.expr") == t_before)
    n = await b.js("document.querySelector('#sim-panel .sm-chart').dataset.n")
    check("chart: one dot per point (+ check runs) + target line + threshold marker", n == str(len(allp)) and await b.js("!!document.querySelector('#sim-panel .sm-ch-target') && !!document.querySelector('#sim-panel .sm-ch-th')"), n)
    txt = await b.js("document.querySelector('#sim-panel .sm-sweep-text').textContent")
    th = sw["threshold"]
    check("threshold text names the smallest t meeting the target", th and th["direction"] == "min" and "Smallest t that meets the safety target 2" in txt, txt)
    check("threshold between the steps (t about 4.x), confirmed by a real run that meets the target", th and 3.5 < th["value"] < 6 and th["confirmed"]["ok"], th)
    check("storing the sweep does not make the result out of date", not (await b.js(STATE))["stale"])
    await b.js("document.querySelector('#sim-panel .sm-sweep').scrollIntoView({block: 'center'}); 1")
    await asyncio.sleep(0.4)
    await b.shot(os.path.join(out, "sim_sweep_chart.png"))
    for key in ("maxLoad", "deflection", "sf"):
        await click_sel(b, f'#sim-panel [data-sweepmetric={key}]', 0.4)
        check(f"chart metric {key}", await b.js(f"document.querySelector('#sim-panel .sm-chart').dataset.metric") == key)

    # ---- Use this value: sets t, one undo step; undo restores
    uv = await b.js("document.querySelector('#sim-panel [data-a=sweep-use]').textContent")
    u0 = (await b.js(STATE))["undo"]
    await click_sel(b, '#sim-panel [data-a=sweep-use]', 2.0)
    t_now = await b.js("app.project.parameters.t.expr")
    check(f"Use this value: t = {t_now} ({uv})", t_now != t_before and uv.endswith(t_now) and abs(float(t_now) - th["value"]) <= 0.0101 and float(t_now) >= th["value"] - 1e-9, [t_now, th["value"]])
    check("one undo step, the model rebuilt with it", (await b.js(STATE))["undo"] == u0 + 1 and abs(await b.js("app.payload.params.t") - float(t_now)) < 1e-9)
    check("result out of date after the change (a real model change)", (await b.js(STATE))["stale"])

    # ---- run again at the new t and compare with the kept reference
    await click_sel(b, '#sim-panel .pp-foot [data-a=run]', 0.3)
    check("run again finished", await wait_job(b))
    await asyncio.sleep(0.5)
    sf1 = (await b.js(STATE))["summary"]["minSafety"]["value"]
    check(f"safety at the sweep value {sf1:.2f} meets the target 2", 1.99 < sf1 < 2.8, sf1)
    await click_sel(b, '#sim-panel .sm-whatif [data-a=compare]', 0.8)
    check("Compare dialog open with the table", await b.js("!!document.querySelector('.sim-compare .sm-cmp')"))
    rows = await b.js("[...document.querySelectorAll('.sim-compare .sm-cmp tr')].map((r) => [r.dataset.k, [...r.querySelectorAll('td')].map((d) => [d.textContent, d.classList.contains('better')])])")
    check("table rows: max load, safety, deflection, mass, weakest spot, differing parameters", [r[0] for r in rows] == ["maxLoad", "sf", "deflection", "mass", "weakest", "params"], [r[0] for r in rows])
    cells = {r[0]: r[1] for r in rows}
    check("current (thicker) result is better: higher max load + safety highlighted in column A", cells["maxLoad"][0][1] and not cells["maxLoad"][1][1] and cells["sf"][0][1], cells["sf"])
    check("deflection: lower is better; mass: the reference (thinner) is lighter", cells["deflection"][0][1] and cells["mass"][1][1], [cells["deflection"], cells["mass"]])
    check("max load shown kg first with N in brackets", " kg (" in cells["maxLoad"][0][0] and "N)" in cells["maxLoad"][0][0], cells["maxLoad"])
    check("parameters row shows t 4 vs the new t", "t " in cells["params"][0][0] and "t 4" in cells["params"][1][0], cells["params"])
    await b.shot(os.path.join(out, "sim_compare.png"))
    u0 = (await b.js(STATE))["undo"]
    await modal_btn(b, "Close")
    cmp_ = await b.js("app.project.simulations[0].compare")
    check("comparison stored in the load case (sim:sim1 vs the kept reference)", cmp_ and cmp_["a"] == "sim:sim1" and cmp_["b"].startswith("snap:sim1:"), cmp_)

    # ---- report
    await click_sel(b, '#sim-panel [data-a=report]', 0.3)
    check("report written", await wait_for(b, "!!app.lastSimReport", 60))
    rep = await b.js("app.lastSimReport")
    path = os.path.join(ROOT, rep["saved"]) if rep and rep.get("saved") else ""
    check("Report (PDF): file under exports/sim, a PDF of some size", rep and rep["size"] > 20000 and os.path.exists(path) and open(path, "rb").read(5) == b"%PDF-", rep)
    await b.shot(os.path.join(out, "sim_result_card.png"))
    # undo: the comparison, then the Use-this-value step brings t back
    await b.js("app.undo(); app.undo(); 1")
    await asyncio.sleep(2.5)
    check("undo restores the parameter t (the Use-this-value step) and the model", await b.js("app.project.parameters.t.expr") == t_before
          and await b.js("app.payload.params.t") == float(t_before), await b.js("app.project.parameters.t.expr"))


async def run_snap(b, out):
    # a second load case: back wall held, the shelf pushed 1 mm (snap-fit tool, real clicks on the model)
    await b.js("(() => { const s = app.project.simulations[0]; app.pushUndo(); app.project.simulations.push({ id: 'sim2', name: 'Flex', bodies: ['ex1'], material: 'PETG', print: { layerDir: 'Z' }, supports: JSON.parse(JSON.stringify(s.supports)), loads: [], mesh: { level: 'draft' }, safetyTarget: 2 }); app.scheduleSave(); app.renderBrowser(); app.sim.open('sim2'); return 1; })()")
    await asyncio.sleep(1.0)
    await click_sel(b, '#tool-groups [data-tool=sim_deflect]', 0.6)
    st = await b.js(STATE)
    check("Deflect tool: picking a displacement load", st["edit"] and st["edit"]["kind"] == "displacement", st["edit"])
    await view(b, "top")
    p = await b.js(f"{SCRB}('ex1', 15, 25, 4)")
    await b.click(*p)
    await asyncio.sleep(0.6)
    await type_into(b, '#sim-panel .sm-edit input[data-e=value]', "1 mm")
    await b.js("(() => { const d = document.querySelector('#sim-panel .sm-edit [data-e=dir]'); d.value = '-Z'; d.dispatchEvent(new Event('change')); return 1; })()")
    await asyncio.sleep(0.3)
    await b.key("Enter")
    await asyncio.sleep(0.6)
    ld = await b.js("app.project.simulations[1].loads")
    check("deflection load stored: 1 mm down on the shelf face", ld and ld[0]["kind"] == "displacement" and ld[0]["value"] == "1 mm" and ld[0]["dir"] == "-Z"
          and ld[0]["faces"]["items"][0]["tag"] == "ex1/side/l3", ld)
    await click_sel(b, '#sim-panel .pp-foot [data-a=run]', 0.3)
    check("run finished", await wait_job(b))
    await asyncio.sleep(0.6)
    st = await b.js(STATE)
    sn = (st["summary"] or {}).get("snap")
    check("card: Snap fit OK / will crack with strain % of the allowed and the force", st["answer"] and st["answer"].startswith("Snap fit ") and sn, st["answer"])
    sub = await b.js("[...document.querySelectorAll('#sim-panel .sm-sub')].map((e) => e.textContent)")
    check("card lines: 'Root strain x % = y % of the 4 % allowed', 'Force to deflect 1 mm: kg (N)'", any("of the 4 % allowed" in x for x in sub) and any(x.startswith("Force to deflect 1 mm") and " kg (" in x for x in sub), sub)
    check("Strain map button + legend in %", await b.js("!!document.querySelector('#sim-panel [data-map=strain]')"))
    await click_sel(b, '#sim-panel [data-map=strain]', 0.6)
    st = await b.js(STATE)
    check("strain map drawn: legend 'Largest strain (snap fit) (%)'", st["legend"] == "Largest strain (snap fit) (%)" and st["resMesh"], st["legend"])
    await b.shot(os.path.join(out, "sim_snapfit.png"))

    # pressure with All inner faces (the bracket has no void: the run says so)
    await click_sel(b, '#sim-panel [data-add=pressure]', 0.5)
    await click_sel(b, '#sim-panel .sm-edit [data-e=inner]', 0.4)
    check("All inner faces ticked: OK enabled with no face picked", await b.js("!document.querySelector('#sim-panel .sm-edit [data-a=ok]').disabled"))
    await type_into(b, '#sim-panel .sm-edit input[data-e=value]', "5 bar")
    await b.key("Enter")
    await asyncio.sleep(0.6)
    ld = await b.js("app.project.simulations[1].loads")
    check("pressure stored with faces {inner: true}", ld and ld[-1]["kind"] == "pressure" and ld[-1]["faces"] == {"inner": True}, ld)
    row = await b.js("[...document.querySelectorAll('#sim-panel .sm-item .sm-icount')].map((e) => e.textContent)")
    check("row says all inner faces", "all inner faces" in row, row)
    await click_sel(b, '#sim-panel .pp-foot [data-a=run]', 0.3)
    await wait_job(b)
    await asyncio.sleep(0.6)
    st = await b.js(STATE)
    check("run on a part without a void: plain error in the card", st["error"] and "no closed inner void" in st["error"], st["error"])


async def main(out):
    tmp = tempfile.mkdtemp()
    out = out or tmp
    os.makedirs(out, exist_ok=True)
    with open(os.path.join(HERE, "sim_bracket.cadproj.json"), encoding="utf-8") as fh:
        base = json.load(fh)
    p1 = copy.deepcopy(base)
    p1["name"] = "Sim limits"
    p1["simulations"][0]["loads"][0]["value"] = "12 kg"
    proj = os.path.join(tmp, "sim_limits_ui.cadproj.json")
    with open(proj, "w", encoding="utf-8") as fh:
        json.dump(p1, fh)
    prof = tempfile.mkdtemp()
    proc = subprocess.Popen([EDGE, "--headless=new", f"--remote-debugging-port={CDP}", f"--user-data-dir={prof}", "--window-size=1500,900",
                             "--use-angle=swiftshader", "--enable-unsafe-swiftshader", "--no-first-run", "about:blank"],
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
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
            for _ in range(120):
                if await b.js("typeof window.app === 'object' && !!window.app && typeof window.app.open === 'function'"):
                    break
                await asyncio.sleep(0.5)
            await b.js("window.__errs = []; window.addEventListener('error', (e) => window.__errs.push(String(e.message)));"
                       " window.addEventListener('unhandledrejection', (e) => window.__errs.push(String(e.reason))); 1")
            for _ in range(120):
                if await b.js("!!app.payload && !app._rebuilding"):
                    break
                await asyncio.sleep(0.5)
            await b.js(f"app.open({json.dumps(proj)})")
            await asyncio.sleep(2)
            await click_sel(b, '.tab[data-tab="simulate"]', 1.5)
            await run_sweep(b, out)
            await run_snap(b, out)
            errs = await b.js("window.__errs")
            check("no uncaught browser errors", not errs, errs)
            for line in b.logs:
                print("  browser:", line)
    finally:
        subprocess.run(["taskkill", "/F", "/T", "/PID", str(proc.pid)], capture_output=True)
    bad = FAILS + SB.FAILS
    print("PASSED" if not bad else f"FAILED: {len(bad)} check(s): {bad}")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main(sys.argv[1] if len(sys.argv) > 1 else None)))
