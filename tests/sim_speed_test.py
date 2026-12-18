"""Strength check speed (Stage 8B, cad/sim/worker.py model cache, cad/sim/fea.py System): what may be re-used and what not.

    .venv/Scripts/python tests/sim_speed_test.py
Exit code 0 when every check passes. The L bracket (tests/sim_bracket.cadproj.json) in process (FORGE_SIM_WORKER=0):
  - a load value / direction change re-uses the mesh and the factorised system and gives exactly the answer of a fresh
    run (cache cleared), on Draft (direct solver) and Normal (multigrid CG);
  - a load on another face meshes again (its faces are refined), a support kind change on the same faces keeps the mesh but
    builds a new system, a material / infill change builds a new system, a prescribed displacement re-uses it;
  - the cache stays within FORGE_SIM_CACHE_MB (the newest entry is kept);
  - the old one-off fea.solve gives the same answer as System;
then with the worker process: warm_up() starts it (no-op with FORGE_SIM_WORKER=0), the status of a run names its phases
(meshing / assembling / solving / results), a load edit re-run is fast.
"""
import copy
import json
import os
import sys
import time

import numpy as np

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
os.chdir(ROOT)
from cad import service  # noqa: E402
from cad.sim import worker  # noqa: E402

FAILS = []


def check(name, cond, got=None):
    print(("ok    " if cond else "FAIL  ") + name + ("" if got is None else f"   [{json.dumps(got, default=str)[:300]}]"))
    if not cond:
        FAILS.append(name)


def bracket():
    with open(os.path.join(ROOT, "tests", "sim_bracket.cadproj.json"), encoding="utf-8") as f:
        return json.load(f)


def run(p, level="draft"):
    job = service.sim_job(p, "sim1", level)
    return worker.run_job(job)


def same(a, b, tol=0.0):
    """Surface fields of two results equal (tol = relative to the field's max)."""
    fa, fb = a["surface"]["fields"], b["surface"]["fields"]
    worst = 0.0
    for k in ("vm", "disp", "sf"):
        x, y = np.asarray(fa[k], float), np.asarray(fb[k], float)
        if x.shape != y.shape:
            return False, "shape"
        worst = max(worst, float(np.max(np.abs(x - y)) / max(1e-30, float(np.max(np.abs(x))))))
    ra, rb = a["summary"]["reactions"], b["summary"]["reactions"]
    for k in ra:
        worst = max(worst, float(np.max(np.abs(np.asarray(ra[k]) - np.asarray(rb[k])))) / max(1e-30, float(np.max(np.abs(ra[k])))))
    return worst <= tol, worst


def fresh(p, level):
    worker.clear_model_cache()
    return run(p, level)


def t_reuse(level):
    p = bracket()
    worker.clear_model_cache()
    r0 = run(p, level)
    check(f"[{level}] first run builds everything", r0.get("reused") is False and r0["ms"].get("mesh", 0) > 0, r0["ms"])
    # load value
    p1 = copy.deepcopy(p)
    p1["simulations"][0]["loads"][0]["value"] = "3.5 kg"
    t = time.perf_counter()
    r1 = run(p1, level)
    dt = time.perf_counter() - t
    check(f"[{level}] load value change: mesh + system re-used ({dt * 1000:.0f} ms, was {r0['ms']['total']} ms)",
          r1.get("reused") is True and r1["ms"].get("mesh") == 0, r1["ms"])
    ok, w = same(r1, fresh(p1, level))
    check(f"[{level}] ... same answer as a fresh run (max rel. difference {w:.1e})", ok, w)
    # load direction
    p2 = copy.deepcopy(p1)
    p2["simulations"][0]["loads"][0]["dir"] = "X"
    r2 = run(p2, level)
    check(f"[{level}] load direction change: re-used", r2.get("reused") is True and r2["ms"].get("mesh") == 0, r2["ms"])
    ok, w = same(r2, fresh(p2, level))
    check(f"[{level}] ... same answer as a fresh run ({w:.1e})", ok, w)


def t_rules():
    p = bracket()
    worker.clear_model_cache()
    run(p)
    # a second load on another face: that face is refined -> new mesh (as a fresh run would make)
    p3 = copy.deepcopy(p)
    p3["simulations"][0]["loads"].append({"id": "l2", "kind": "force", "value": "5 N", "dir": "X",
                                          "faces": {"items": [{"tag": "ex1/end", "p": [30, 20, 20], "n": [1, 0, 0]}]}})
    r3 = run(p3)
    check("load on another face: meshed again (refined faces changed)", r3["ms"].get("mesh", 0) > 0 and r3.get("reused") is False, r3["ms"])
    # a second load on the same face as the first: same refined faces -> mesh and system re-used
    p4 = copy.deepcopy(p)
    p4["simulations"][0]["loads"].append({"id": "l3", "kind": "pressure", "value": "0.01 MPa",
                                          "faces": copy.deepcopy(p["simulations"][0]["loads"][0]["faces"])})
    run(p)
    r4 = run(p4)
    check("extra load on an already loaded face: re-used", r4.get("reused") is True and r4["ms"].get("mesh") == 0, r4["ms"])
    ok, w = same(r4, fresh(p4, "draft"))
    check(f"... same answer as a fresh run ({w:.1e})", ok, w)
    # support kind on the same face: same mesh, new system
    run(p)
    p5 = copy.deepcopy(p)
    p5["simulations"][0]["supports"][0]["kind"] = "slider"
    p5["simulations"][0]["supports"].append({"id": "s2", "kind": "fixed",
                                             "faces": copy.deepcopy(p["simulations"][0]["supports"][0]["faces"])})
    r5 = run(p5)
    check("support kind change on the same faces: mesh re-used, new system", r5["ms"].get("mesh") == 0 and r5.get("reused") is False, r5["ms"])
    # material / infill: new system on the same mesh
    run(p)
    p6 = copy.deepcopy(p)
    p6["simulations"][0]["material"] = "PLA"
    r6 = run(p6)
    check("material change: mesh re-used, new system", r6["ms"].get("mesh") == 0 and r6.get("reused") is False, r6["ms"])
    p7 = copy.deepcopy(p)
    p7["simulations"][0]["print"] = {"layerDir": "Z", "infill": 20, "walls": 2}
    r7 = run(p7)
    check("infill change: new system", r7.get("reused") is False, r7["ms"])
    p7b = copy.deepcopy(p7)
    p7b["simulations"][0]["loads"][0]["value"] = "1 kg"
    r7b = run(p7b)
    ok, w = same(r7b, fresh(p7b, "draft"))
    check(f"infill case, load value change: re-used and same as fresh ({w:.1e})", r7b.get("reused") is True and ok, [r7b.get("reused"), w])
    # prescribed displacement: the value is not part of the system
    pd = copy.deepcopy(p)
    pd["simulations"][0]["loads"] = [{"id": "d1", "kind": "displacement", "value": "0.2 mm", "dir": "-Z",
                                      "faces": copy.deepcopy(p["simulations"][0]["loads"][0]["faces"])}]
    run(pd)
    pd2 = copy.deepcopy(pd)
    pd2["simulations"][0]["loads"][0]["value"] = "0.5 mm"
    rd = run(pd2)
    ok, w = same(rd, fresh(pd2, "draft"))
    check(f"displacement value change: re-used, same reaction as fresh ({w:.1e})", rd.get("reused") is True and ok, [rd.get("reused"), w])
    # bounded cache
    os.environ["FORGE_SIM_CACHE_MB"] = "0.001"
    try:
        worker.clear_model_cache()
        run(p)
        run(p6)
        info = worker.model_cache_info()
        check("cache bound: only the newest entry is kept", info["entries"] == 1, info)
    finally:
        os.environ.pop("FORGE_SIM_CACHE_MB", None)
    worker.clear_model_cache()


def t_solve_compat():
    """fea.solve (one-off) = System.solve, direct and CG."""
    from cad.sim import fea, loads as L
    from cad.sim import mesh as M
    p = bracket()
    job = service.sim_job(p, "sim1", "normal")
    mesh, _w = M.mesh_brep(job["brep"], job["nfaces"], job["diag"], "normal", 6.0, job["refine"])   # ~10k unknowns
    K = fea.assemble_stiffness(mesh.X, mesh.T, np.asarray(job["C"]))
    K2, F, fd, fv, groups, _dp, _sg = L.apply(job, mesh, K, 3 * len(mesh.X))
    u1, R1, i1 = fea.solve(K2, F, fd, fv, X=mesh.X, T=mesh.T, method="direct")
    u2, R2, i2 = fea.solve(K2, F, fd, fv, X=mesh.X, T=mesh.T, method="cg")
    err = float(np.max(np.abs(u1 - u2)) / np.max(np.abs(u1)))
    check(f"direct vs multigrid CG on the same system: {err:.1e} (CG tolerance 1e-8)", err < 1e-5, [i1.get("solver"), i2.get("iterations")])
    rs = float(R1[groups["s1"]].reshape(-1, 3).sum(0)[2])
    check(f"reactions from the fixed rows: {rs:.6f} N (2 kg)", abs(rs - 19.62) < 1e-6, rs)


def t_worker():
    os.environ.pop("FORGE_SIM_WORKER", None)
    worker.shutdown()
    os.environ["FORGE_SIM_WORKER"] = "0"
    check("warm_up does nothing with FORGE_SIM_WORKER=0", worker.warm_up() is False and worker._PROC is None)
    os.environ.pop("FORGE_SIM_WORKER", None)
    t = time.perf_counter()
    ok = worker.warm_up()
    check(f"warm_up starts the solver process ({time.perf_counter() - t:.2f} s)", ok and worker._PROC is not None and worker._PROC.alive())
    pid = worker._PROC.proc.pid
    p = bracket()
    p["simulations"][0]["mesh"] = {"level": "normal"}
    worker.clear_cache()
    st = service.sim_run(p, "sim1")
    phases, msgs = [], []
    t0 = time.perf_counter()
    while time.perf_counter() - t0 < 60:
        s = service.sim_status(st["id"], False)
        if s.get("phase") and (not phases or phases[-1] != s["phase"]):
            phases.append(s["phase"])
            msgs.append(s.get("message"))
        if s["status"] not in ("queued", "running"):
            break
        time.sleep(0.01)
    check("the run used the warmed process", worker._PROC is not None and worker._PROC.proc.pid == pid)
    check("status names the phases in order", s["status"] == "done" and len(phases) >= 2
          and phases == sorted(phases, key=worker.PHASES.index), [phases, msgs])
    p2 = copy.deepcopy(p)
    p2["simulations"][0]["loads"][0]["value"] = "4 kg"
    t = time.perf_counter()
    st2 = service.sim_run(p2, "sim1", wait=True)
    dt = time.perf_counter() - t
    r2 = st2.get("result") or {}
    check(f"worker: load edit re-run {dt:.2f} s, re-used", st2["status"] == "done" and r2.get("reused") is True, r2.get("ms"))
    check("phase names", worker.phase_of("Meshing: reusing the mesh") == "meshing" and worker.phase_of("Assembling (12 elements)") == "assembling"
          and worker.phase_of("Solving (300 unknowns)") == "solving" and worker.phase_of("Results: stresses") == "results"
          and worker.phase_of("Step 1 of 3, t = 2: Solving (3 unknowns)") == "solving")
    worker.shutdown()


def main():
    os.environ["FORGE_SIM_WORKER"] = "0"
    t_reuse("draft")
    t_reuse("normal")
    t_rules()
    t_solve_compat()
    t_worker()
    print()
    print("all checks passed" if not FAILS else f"{len(FAILS)} FAILED: " + "; ".join(FAILS))
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
