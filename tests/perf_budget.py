"""Speed budget of the main backend paths (Stage 8A): fails when one gets about twice as slow as measured.

    .venv/Scripts/python tests/perf_budget.py            # check (exit 1 when a budget is exceeded)
    .venv/Scripts/python tests/perf_budget.py --report   # print the numbers only

Fixtures: tests/regress/library_hinge_tray (a tray with patterned filleted pockets, magnet holes, an engraved lid
and a print-in-place hinge: components, joints, many faces), tests/drawing_bracket. The user's CPU storage tray
(projects/, read only) is measured too when it exists, else skipped. 8B adds the strength check: the bracket of
tests/sim_bracket (Draft and Normal first runs with the solver process warmed as at server start, a load-value edit that
re-uses the mesh and the solver) and the user's tray (Draft, 2 kg on a pocket floor). Budgets are generous (about 2x the time on a
quiet machine) so a busy machine does not fail them; every number is the best of `RUNS` tries where that is cheap.
"""
from __future__ import annotations

import argparse
import copy
import json
import os
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.chdir(ROOT)
os.environ.setdefault("FORGE_NO_SLICER", "1")

from cad import service  # noqa: E402
from cad.model import _CACHE  # noqa: E402

TRAY = ROOT / "tests/regress/library_hinge_tray.cadproj.json"
BRACKET = ROOT / "tests/drawing_bracket.cadproj.json"
SIM_BRACKET = ROOT / "tests/sim_bracket.cadproj.json"
USER_TRAY = Path(os.environ.get("FORGE_PERF_TRAY") or ROOT / "projects/LGA4677 CPU Storage Tray.cadproj.json")

# ms; about 2x the quiet-machine time measured when 8A was built
BUDGET = {
    "tray cold open": 9000,
    "tray parameter edit (early)": 9000,
    "tray preview drag step p95": 400,
    "tray payload JSON": 120,
    "tray print check": 4500,
    "tray print orient": 1000,
    "tray print 3MF": 2000,
    "tray STEP export": 1000,
    "bracket first drawing view": 4000,
    "bracket drawing PDF": 1500,
    "user tray cold open": 7000,
    "user tray print check": 6000,
    "user tray print orient": 3000,
    # 8B strength check (solver process warmed as at server start; draft = direct solver, normal = multigrid CG)
    "bracket sim draft first run": 1500,
    "bracket sim normal first run": 8000,
    "bracket sim normal load edit": 3000,
    "user tray sim draft first run": 36000,
    "user tray sim draft load edit": 9000,
}
RES: dict = {}


def timed(name, fn, runs=1):
    best, out = None, None
    for _ in range(runs):
        t = time.perf_counter()
        out = fn()
        ms = (time.perf_counter() - t) * 1000.0
        best = ms if best is None else min(best, ms)
    RES[name] = round(best)
    return out


def load(p):
    return json.loads(Path(p).read_text(encoding="utf-8"))


def param_edit(project, name="D"):
    """A copy with parameter `name` changed by 3 % (the tray's depth: its first feature, everything re-runs)."""
    from cad.params import resolve_parameters
    p = copy.deepcopy(project)
    v = resolve_parameters(p.get("parameters", {}))[0][name]
    p["parameters"][name]["expr"] = repr(round(float(v) * 1.03, 4))
    return p


def sim_done(project, sim):
    """One strength-check run to the end (the result cache of the job registry is bypassed by a changed key)."""
    st = service.sim_run(project, sim, wait=True, limit=900)
    if st["status"] != "done":
        raise RuntimeError(f"strength check failed: {st.get('error')}")
    return st["result"]


def sim_budget(ut):
    """8B: bracket draft / normal first runs and a load-value edit (re-uses the mesh and the solver), and the same on the
    user's tray (2 kg on a pocket floor, bottom fixed) when it is here."""
    from cad.sim import worker as sim_worker
    os.environ.pop("FORGE_SIM_WORKER", None)
    if not sim_worker.warm_up():
        print("skip  strength check (solver libraries not installed)")
        return
    sb = load(SIM_BRACKET)
    sim_worker.clear_cache()
    sim_worker.clear_model_cache()
    service.sim_job(copy.deepcopy(sb), "sim1")    # model build is not part of the budget
    timed("bracket sim draft first run", lambda: sim_done(copy.deepcopy(sb), "sim1"))
    sn = copy.deepcopy(sb)
    sn["simulations"][0]["mesh"] = {"level": "normal"}
    timed("bracket sim normal first run", lambda: sim_done(copy.deepcopy(sn), "sim1"))
    sn["simulations"][0]["loads"][0]["value"] = "3 kg"
    r = timed("bracket sim normal load edit", lambda: sim_done(copy.deepcopy(sn), "sim1"))
    if not r.get("reused"):
        RES["bracket sim normal load edit"] = 10 ** 6     # not re-used = a failure of the cache
    if ut is not None:
        ut = copy.deepcopy(ut)
        ut["simulations"] = [{"id": "t", "name": "2 kg in a pocket", "bodies": ["ex_tray"], "material": "PETG",
                              "supports": [{"id": "s", "kind": "fixed", "faces": {"items": [{"tag": "ex_tray/start", "p": [0, 0, 0], "n": [0, 0, -1]}]}}],
                              "loads": [{"id": "l", "kind": "force", "value": "2 kg",
                                         "faces": {"items": [{"tag": "ex_pocket/end", "p": [-46.25, -36.6, 2], "n": [0, 0, 1]}]}}],
                              "mesh": {"level": "draft"}}]
        service.sim_job(copy.deepcopy(ut), "t")
        timed("user tray sim draft first run", lambda: sim_done(copy.deepcopy(ut), "t"))
        ut["simulations"][0]["loads"][0]["value"] = "3 kg"
        r = timed("user tray sim draft load edit", lambda: sim_done(copy.deepcopy(ut), "t"))
        if not r.get("reused"):
            RES["user tray sim draft load edit"] = 10 ** 6
    sim_worker.shutdown()


def drag_p95(project, fids=("fl_pk", "H1_eb")):
    """Preview drag steps (what a dialog handle drag sends): the pocket fillet before the pattern and the hinge
    knuckle extrude, 6 steps each, result displayed."""
    from tests.perf_preview import _pct, drag_feature
    walls = []
    for i, f in enumerate(project["features"]):
        if f["id"] in fids:
            walls += [r["wall"] for r in drag_feature(copy.deepcopy(project), i, 6, "after") or []]
    return _pct(walls, 95) if walls else None


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--report", action="store_true", help="only print the numbers")
    a = ap.parse_args()
    from cad import server

    tray = load(TRAY)
    _CACHE.clear()
    pl = timed("tray cold open", lambda: service.build_payload(copy.deepcopy(tray)))
    timed("tray payload JSON", lambda: server.json_bytes(pl), runs=3)
    have = [b["key"] for b in pl["bodies"]]
    edited = param_edit(tray)
    timed("tray parameter edit (early)", lambda: service.build_payload(edited, have=have))
    service.build_payload(copy.deepcopy(tray))
    p95 = drag_p95(tray)
    if p95 is not None:
        RES["tray preview drag step p95"] = round(p95)
    timed("tray print check", lambda: service.print_check(copy.deepcopy(tray)))
    timed("tray print orient", lambda: service.print_orient(copy.deepcopy(tray), "auto"))
    tmp = tempfile.mkdtemp()
    timed("tray print 3MF", lambda: service.print_3mf(copy.deepcopy(tray), os.path.join(tmp, "t.3mf")))
    timed("tray STEP export", lambda: service.export_bodies(copy.deepcopy(tray), "step", os.path.join(tmp, "t.step")))

    from cad.drawing import export as dexport
    from cad.drawing import hlr
    hlr.warm_up()      # what the server does at start-up
    dexport.warm_up()
    br = load(BRACKET)
    service.build_payload(copy.deepcopy(br))
    pd = copy.deepcopy(br)

    def first_view():
        dn = service.drawing_new(copy.deepcopy(br), view="front")
        pd["drawings"] = [dn["drawing"]]
        service.drawing_views(pd, dn["drawing"]["id"])
        return dn["drawing"]["id"]
    did = timed("bracket first drawing view", first_view)
    timed("bracket drawing PDF", lambda: service.drawing_export(pd, "pdf", did))

    if USER_TRAY.exists():   # read only
        ut = load(USER_TRAY)
        _CACHE.clear()
        timed("user tray cold open", lambda: service.build_payload(copy.deepcopy(ut)))
        timed("user tray print check", lambda: service.print_check(copy.deepcopy(ut)))
        timed("user tray print orient", lambda: service.print_orient(copy.deepcopy(ut), "auto"))
    else:
        ut = None
        print("skip  user tray (projects/LGA4677 CPU Storage Tray.cadproj.json not here)")
    hlr.shutdown()
    sim_budget(ut)

    fails = 0
    for name, ms in RES.items():
        lim = BUDGET.get(name)
        bad = lim is not None and ms > lim and not a.report
        fails += bad
        print(f"{'FAIL' if bad else 'ok  '}  {name:<30} {ms:>7} ms   (budget {lim} ms)")
    print("PASSED" if not fails else f"FAILED: {fails} budget(s) exceeded")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
