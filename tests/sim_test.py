"""Strength check core (Stage 7.0, cad/sim/): analytic cases, units, load cases by face names, worker / cache / cancel.

    .venv/Scripts/python tests/sim_test.py [--quick]
Exit code 0 when every check passes. Analytic cases (Normal level, within 5 %):
  cantilever 200 x 10 x 10 PLA, 100 N at the tip: tip deflection vs Euler-Bernoulli + shear (Timoshenko, k = 5/6) and
      the bending stress M c / I on the top face 20 mm (2 x the depth) from the clamp (the clamp itself is a singular spot);
  plate 400 x 200 x 2 with a 20 mm central hole in tension: peak / gross stress vs Kt = 3.03 (Howland / Heywood, d/W = 0.1;
      an infinite plate would give 3.0);
  thick cylinder ri 10 / ro 20 under 10 MPa (100 bar) inside (quarter model on sliders): Lame hoop stress at the bore
      p (ro^2 + ri^2) / (ro^2 - ri^2) = 16.67 MPa;
  shaft d 20 x 100 fixed at one end, 10 N*m: surface shear 16 T / (pi d^3) and twist T L / (G J).
The L-bracket (tests/sim_bracket.cadproj.json) checks loads in kg, gravity, a width change, the worker process (progress,
cache, cancel, time limit) and the Draft timing; the CPU tray timing uses projects/LGA4677 CPU Storage Tray.cadproj.json
when it exists (read only, load case built in memory).
"""
import builtins
import copy
import json
import math
import os
import sys
import time

import numpy as np

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from cad import service  # noqa: E402
from cad.params import quantity  # noqa: E402
from cad.sim import SimError, worker  # noqa: E402

FAILS = []
REPORT_ONLY = False   # draft-level analytic rows are printed as "info" (only Normal is checked)
QUICK = "--quick" in sys.argv
TRAY = os.path.join(ROOT, "projects", "LGA4677 CPU Storage Tray.cadproj.json")
if not os.path.exists(TRAY):
    TRAY = os.path.join(os.path.dirname(ROOT), "CAD Software", "projects", "LGA4677 CPU Storage Tray.cadproj.json")
if not os.path.exists(TRAY):
    TRAY = "C:/Scripts/CAD Software/projects/LGA4677 CPU Storage Tray.cadproj.json"


def check(name, cond, got=None):
    print(("info  " if REPORT_ONLY else "ok    " if cond else "FAIL  ") + name + ("" if got is None else f"   [{json.dumps(got, default=str)[:300]}]"))
    if not cond and not REPORT_ONLY:
        FAILS.append(name)


def close(name, val, ref, tol=0.05):
    err = val / ref - 1
    check(f"{name}: {val:.4g} vs {ref:.4g} ({100 * err:+.2f} %)", abs(err) <= tol)
    return err


def load(path):
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def proj(features, sim, material="PLA"):
    return {"format": "cadproj", "version": 1, "name": "t", "units": "mm", "material": material, "parameters": {},
            "features": features, "bodies": {}, "simulations": [sim]}


def solve_in_process(p, level="normal", sim=None):
    job = service.sim_job(p, sim, level)
    return worker.run_job(job)


def fields(r):
    s = r["surface"]
    P = np.array(s["p"]).reshape(-1, 3)
    F = {k: np.array(v) for k, v in s["fields"].items()}
    F["disp"] = F["disp"].reshape(-1, 3)
    return P, F


def face(tag, p, n):
    return {"items": [{"tag": tag, "p": p, "n": n}]}


E, NU = 3000.0, 0.35   # PLA (materials.py)


# ============================================================================ pieces
def t_units():
    check("5 kg = 49.05 N (mass)", quantity("5 kg") == (5 * 9.81, "mass") or abs(quantity("5 kg")[0] - 49.05) < 1e-9)
    check("500 g = 4.905 N", abs(quantity("500 g")[0] - 4.905) < 1e-9)
    check("2 bar = 0.2 MPa", quantity("2 bar") == (0.2, "pressure"))
    check("1.5 N*m = 1500 N*mm", quantity("1.5 N*m") == (1500.0, "torque"))
    check("parameter g still works: 2*g", quantity("2*g", {"g": 7}) == (14.0, None))
    check("old units unchanged: 1 in, 30 deg", quantity("1 in")[0] == 25.4 and quantity("30 deg")[0] == 30.0)
    try:
        quantity("5 kg + 2 bar")
        check("mixed kinds refused", False)
    except ValueError:
        check("mixed kinds refused", True)


def t_missing_deps():
    real = builtins.__import__

    def fake(name, *a, **k):
        if name == "netgen" or name.startswith("netgen."):
            raise ImportError("no netgen")
        return real(name, *a, **k)
    builtins.__import__ = fake
    try:
        from cad.sim import check_deps
        try:
            check_deps()
            msg = ""
        except SimError as exc:
            msg = str(exc)
    finally:
        builtins.__import__ = real
    check("missing netgen: friendly message naming pip install netgen-mesher", "pip install netgen-mesher" in msg, msg)


def t_kernel_vs_skfem():
    """Strain energy of a quadratic displacement field: own Tet10 kernel vs scikit-fem's linear_elasticity form."""
    from skfem import Basis, BilinearForm, ElementTetP2, ElementVector, MeshTet, asm
    from skfem.models.elasticity import lame_parameters, linear_elasticity
    from cad.sim import fea, materials
    m = MeshTet.init_tensor(np.linspace(0, 2, 3), np.linspace(0, 1, 3), np.linspace(0, 1.5, 3))
    e = ElementVector(ElementTetP2())
    b = Basis(m, e, intorder=2)
    lam, mu = lame_parameters(E, NU)
    Ks = asm(linear_elasticity(lam, mu), b)
    f = lambda x, y, z: np.array([0.1 * x * y + 0.02 * z * z, -0.05 * x * x + 0.03 * y * z, 0.07 * x * z - 0.01 * y])  # noqa: E731
    us = np.zeros(b.N)
    for c in range(3):   # vector dofs are interleaved (3 k + component); P2 interpolates a quadratic field exactly
        loc = b.doflocs[:, c::3]
        us[c::3] = f(*loc)[c]
    es = float(us @ (Ks @ us))
    # own kernel: Tet10 nodes from skfem's mesh (vertices + edge midpoints in netgen order)
    p, t = m.p.T, m.t.T
    edges = {}
    X = list(p)
    T10 = []
    for tet in t:
        row = list(tet)
        for a, c in fea.EDGES10:
            k = tuple(sorted((tet[a], tet[c])))
            if k not in edges:
                edges[k] = len(X)
                X.append((p[k[0]] + p[k[1]]) / 2)
            row.append(edges[k])
        T10.append(row)
    X = np.array(X)
    T10 = np.array(T10)
    K = fea.assemble_stiffness(X, T10, materials.stiffness({"E": E, "nu": NU}))
    u = np.stack(f(*X.T), 1).ravel()
    eo = float(u @ (K @ u))
    check(f"Tet10 kernel = scikit-fem linear_elasticity (strain energy {eo:.6g} vs {es:.6g})", abs(eo / es - 1) < 1e-8)


# ============================================================================ analytic cases
def t_cantilever(level="normal"):
    L, b, h, P0 = 200.0, 10.0, 10.0, 100.0
    p = proj([{"id": "b1", "type": "box", "size": [L, b, h], "centered": False, "position": [0, -5, -5]}],
             {"id": "s", "bodies": ["b1"], "supports": [{"id": "fx", "kind": "fixed", "faces": face("b1/left", [0, 0, 0], [-1, 0, 0])}],
              "loads": [{"id": "f", "kind": "force", "value": f"{P0} N", "dir": "-Z", "faces": face("b1/right", [L, 0, 0], [1, 0, 0])}]})
    r = solve_in_process(p, level)
    P, F = fields(r)
    I = b * h ** 3 / 12
    G = E / 2 / (1 + NU)
    ref = P0 * L ** 3 / (3 * E * I) + P0 * L / (5 / 6 * G * b * h)
    tip = -F["disp"][np.abs(P[:, 0] - L) < 1e-6, 2].mean()
    x0 = 20.0
    m = (np.abs(P[:, 2] - h / 2) < 1e-6) & (np.abs(P[:, 0] - x0) < 4) & (np.abs(P[:, 1]) < 3)
    ratio = float(np.mean(F["p1"][m] / (P0 * (L - P[m, 0]) * (h / 2) / I)))
    e1 = close(f"[{level}] cantilever tip deflection (mm, {r['mesh']['ne']} el)", tip, ref)
    e2 = close(f"[{level}] cantilever bending stress 20 mm from the clamp / (M c / I)", ratio, 1.0)
    return [("cantilever tip deflection", tip, ref, e1, r), ("cantilever root bending stress (x = 20)", ratio, 1.0, e2, r)]


def t_plate_hole(level="normal"):
    W, Lp, t, d, Fx = 200.0, 400.0, 2.0, 20.0, 2000.0
    p = proj([{"id": "pl", "type": "box", "size": [Lp, W, t], "centered": False, "position": [-Lp / 2, -W / 2, 0]},
              {"id": "hc", "type": "cylinder", "diameter": d, "height": t, "position": [0, 0, 0], "operation": "cut"}],
             {"id": "s", "bodies": ["pl"], "supports": [{"id": "fx", "kind": "fixed", "faces": face("pl/left", [-Lp / 2, 0, t / 2], [-1, 0, 0])}],
              "loads": [{"id": "f", "kind": "force", "value": f"{Fx} N", "dir": "X", "faces": face("pl/right", [Lp / 2, 0, t / 2], [1, 0, 0])}]})
    r = solve_in_process(p, level)
    P, F = fields(r)
    m = np.hypot(P[:, 0], P[:, 1]) < d / 2 + 1e-3
    kt = float(F["p1"][m].max()) / (Fx / (W * t))
    e = close(f"[{level}] plate with a hole: peak / gross stress ({r['mesh']['ne']} el)", kt, 3.03)
    return [("plate with hole Kt (gross)", kt, 3.03, e, r)]


def t_lame(level="normal"):
    ri, ro, Lc, pr = 10.0, 20.0, 40.0, 10.0
    c45 = math.sqrt(0.5)
    code = (f"result = cq.Workplane('XY').circle({ro}).circle({ri}).extrude({Lc})"
            f".intersect(cq.Workplane('XY').box({ro + 1}, {ro + 1}, {Lc}, centered=False))")
    p = proj([{"id": "sc", "type": "script", "code": code}],
             {"id": "s", "bodies": ["sc"], "supports": [
                 {"id": "sx", "kind": "slider", "faces": {"items": [{"p": [0, 15, 20], "n": [-1, 0, 0]}]}},
                 {"id": "sy", "kind": "slider", "faces": {"items": [{"p": [15, 0, 20], "n": [0, -1, 0]}]}},
                 {"id": "sz", "kind": "slider", "faces": {"items": [{"p": [15 * c45, 15 * c45, 0], "n": [0, 0, -1]}]}}],
              "loads": [{"id": "pr", "kind": "pressure", "value": f"{pr * 10} bar",
                         "faces": {"items": [{"p": [ri * c45, ri * c45, 20], "n": [-c45, -c45, 0]}]}}]})
    r = solve_in_process(p, level)
    P, F = fields(r)
    ref = pr * (ro ** 2 + ri ** 2) / (ro ** 2 - ri ** 2)
    rr = np.hypot(P[:, 0], P[:, 1])
    m = (np.abs(rr - ri) < 1e-3) & (P[:, 2] > 10) & (P[:, 2] < 30)
    hoop = float(F["p1"][m].mean())
    e = close(f"[{level}] thick cylinder hoop stress at the bore (MPa, {r['mesh']['ne']} el)", hoop, ref)
    return [("thick cylinder hoop stress at bore (MPa)", hoop, ref, e, r)]


def t_torsion(level="normal"):
    D, Ls, Tq = 20.0, 100.0, 10.0
    p = proj([{"id": "sh", "type": "cylinder", "diameter": D, "height": Ls, "position": [0, 0, 0], "direction": [0, 0, 1]}],
             {"id": "s", "bodies": ["sh"], "supports": [{"id": "fx", "kind": "fixed", "faces": face("sh/bottom", [0, 0, 0], [0, 0, -1])}],
              "loads": [{"id": "tq", "kind": "torque", "value": f"{Tq} N*m", "axis": {"world": "Z"},
                         "faces": face("sh/top", [0, 0, Ls], [0, 0, 1])}]})
    r = solve_in_process(p, level)
    P, F = fields(r)
    tau_ref = 16 * Tq * 1000 / (math.pi * D ** 3)
    rr = np.hypot(P[:, 0], P[:, 1])
    m = (np.abs(rr - D / 2) < 1e-3) & (P[:, 2] > 30) & (P[:, 2] < 70)
    tau = float((F["vm"][m] / math.sqrt(3)).mean())
    J = math.pi * D ** 4 / 32
    phi_ref = Tq * 1000 * Ls / (E / 2 / (1 + NU) * J)
    me = (np.abs(P[:, 2] - Ls) < 1e-6) & (rr > 3)
    u, pp = F["disp"][me], P[me]
    phi = float(np.mean((pp[:, 0] * u[:, 1] - pp[:, 1] * u[:, 0]) / rr[me] ** 2))
    e1 = close(f"[{level}] shaft surface shear stress (MPa, {r['mesh']['ne']} el)", tau, tau_ref)
    e2 = close(f"[{level}] shaft twist (deg)", math.degrees(phi), math.degrees(phi_ref))
    return [("shaft shear stress (MPa)", tau, tau_ref, e1, r), ("shaft twist (deg)", math.degrees(phi), math.degrees(phi_ref), e2, r)]


def t_displacement_pin():
    """Prescribed tip displacement: the reaction matches the beam stiffness; a pin alone lets the part turn (error),
    a pin plus a slider holds it."""
    L, b, h, dz = 200.0, 10.0, 10.0, 2.0
    feats = [{"id": "b1", "type": "box", "size": [L, b, h], "centered": False, "position": [0, -5, -5]}]
    p = proj(feats, {"id": "s", "bodies": ["b1"], "supports": [{"id": "fx", "kind": "fixed", "faces": face("b1/left", [0, 0, 0], [-1, 0, 0])}],
                     "loads": [{"id": "d", "kind": "displacement", "value": f"{dz} mm", "dir": "-Z", "faces": face("b1/right", [L, 0, 0], [1, 0, 0])}]})
    r = solve_in_process(p, "normal")
    I = b * h ** 3 / 12
    G = E / 2 / (1 + NU)
    k = 1.0 / (L ** 3 / (3 * E * I) + L / (5 / 6 * G * b * h))
    close("[normal] prescribed tip displacement 2 mm: force needed (N)", -r["summary"]["reactions"]["d"][2], k * dz)
    feats2 = feats + [{"id": "hc", "type": "cylinder", "diameter": 4, "height": 20, "position": [10, -10, 0], "direction": [0, 1, 0],
                       "operation": "cut"}]
    hole = {"items": [{"p": [10, 0, 2], "n": [0, 0, -1], "t": "cylinder"}]}
    p2 = proj(feats2, {"id": "s", "bodies": ["b1"], "supports": [{"id": "pn", "kind": "pin", "faces": hole}],
                       "loads": [{"id": "g", "kind": "gravity"}]})
    try:
        solve_in_process(p2, "draft")
        check("pin alone: the part can turn -> 'not held' error", False)
    except SimError as exc:
        check("pin alone: the part can turn -> 'not held' error", "not held" in str(exc), str(exc))
    p2["simulations"][0]["supports"].append({"id": "sl", "kind": "slider", "faces": face("b1/bottom", [100, 0, -5], [0, 0, -1])})
    p2["simulations"][0]["loads"] = [{"id": "f", "kind": "force", "value": "1 kg", "faces": face("b1/top", [100, 0, 5], [0, 0, 1])}]
    r2 = solve_in_process(p2, "draft")
    check("pin + slider holds the bar (finite deflection)", 0 < r2["summary"]["maxDeflection"]["value"] < 50,
          r2["summary"]["maxDeflection"]["value"])


# ============================================================================ load cases on a real part
def t_bracket():
    p = load(os.path.join(ROOT, "tests", "sim_bracket.cadproj.json"))
    r = solve_in_process(p, "draft", "sim1")
    sm = r["summary"]
    rz = sm["reactions"]["s1"][2]
    check("2 kg load: the support carries 2 x 9.81 N", abs(rz - 19.62) < 1e-6, sm["reactions"])
    check("summary leads with kg: 'holds ... kg (... N)'", sm["text"].startswith("holds ") and " kg (" in sm["text"], sm["text"])
    check("max load = applied x safety factor", abs(sm["maxLoad"]["N"] - 19.62 * sm["minSafety"]["value"]) < 0.01 * sm["maxLoad"]["N"],
          [sm["maxLoad"], sm["minSafety"]["value"]])
    check("weakest spot carries a face name", bool(sm["minSafety"].get("tag")), sm["minSafety"])
    check("estimate label", sm["estimate"] is True)
    s = r["surface"]
    check("surface fields: one value per surface node, 3 indices per triangle",
          len(s["fields"]["vm"]) == s["nodes"] == len(s["p"]) // 3 and len(s["tri"]) == 3 * len(s["face"])
          and max(s["tri"]) < s["nodes"], [s["nodes"], len(s["tri"])])
    # width change: same faces found by name, load and reaction unchanged, part stiffer
    p2 = copy.deepcopy(p)
    p2["parameters"]["w"]["expr"] = "50"
    r2 = solve_in_process(p2, "draft", "sim1")
    check("width 30 -> 50: the load case still finds its faces (reaction 19.62 N)", abs(r2["summary"]["reactions"]["s1"][2] - 19.62) < 1e-6)
    check("width 30 -> 50: deflection smaller", r2["summary"]["maxDeflection"]["value"] < r["summary"]["maxDeflection"]["value"],
          [r["summary"]["maxDeflection"]["value"], r2["summary"]["maxDeflection"]["value"]])
    # gravity only: reaction = weight of the part (PETG 1.27 g/cm3)
    p3 = copy.deepcopy(p)
    p3["simulations"][0]["loads"] = [{"id": "g", "kind": "gravity"}]
    r3 = solve_in_process(p3, "draft", "sim1")
    job = service.sim_job(p3, "sim1", "draft")
    w = job["volume"] / 1000 * 1.27 / 1000 * 9.81
    check(f"gravity: reaction = weight ({w:.5f} N)", abs(r3["summary"]["reactions"]["s1"][2] / w - 1) < 1e-3, r3["summary"]["reactions"])
    # errors
    p4 = copy.deepcopy(p)
    p4["simulations"][0]["supports"] = []
    try:
        service.sim_job(p4, "sim1")
        check("no support: error", False)
    except SimError as exc:
        check("no support: plain error", "support" in str(exc).lower(), str(exc))
    p5 = copy.deepcopy(p)
    p5["simulations"][0]["material"] = "TPU"
    try:
        service.sim_job(p5, "sim1")
        check("TPU refused", False)
    except SimError as exc:
        check("TPU refused as non-linear", "non-linear" in str(exc), str(exc))
    p6 = copy.deepcopy(p)
    p6["simulations"][0]["supports"][0]["kind"] = "pin"
    try:
        service.sim_job(p6, "sim1")
        check("pin on a flat face refused", False)
    except SimError as exc:
        check("pin on a flat face refused", "cylindrical" in str(exc), str(exc))
    # model payload is not touched by simulations
    pa = copy.deepcopy(p)
    pa.pop("simulations")
    a1 = service.build_payload(pa)
    a2 = service.build_payload(p)
    for x in (a1, a2):
        x.pop("timing", None)
    check("simulations do not change the model payload", json.dumps(a1, sort_keys=True, default=str) == json.dumps(a2, sort_keys=True, default=str))
    return p


def t_worker(p):
    os.environ.pop("FORGE_SIM_WORKER", None)
    worker.clear_cache()
    t0 = time.perf_counter()
    worker._proc()   # start the worker (as the server does on the first run)
    t_start = time.perf_counter() - t0
    t0 = time.perf_counter()
    st = service.sim_run(p, "sim1", "draft", wait=True)
    t_draft = time.perf_counter() - t0
    check(f"worker: bracket Draft done in {t_draft:.2f} s (< 5 s; worker start {t_start:.2f} s)", st["status"] == "done" and t_draft < 5,
          [st["status"], st.get("error")])
    t0 = time.perf_counter()
    st2 = service.sim_run(p, "sim1", "draft", wait=True)
    t_hit = time.perf_counter() - t0
    check(f"cache hit in {t_hit * 1000:.0f} ms", st2["status"] == "done" and st2["result"]["cached"] and t_hit < 1.5, t_hit)
    # async run with progress, then cancel
    st3 = service.sim_run(p, "sim1", "normal", size=1.2)
    seen = set()
    t0 = time.perf_counter()
    while time.perf_counter() - t0 < 30:
        s = service.sim_status(st3["id"], False)
        seen.add(s["status"])
        if s["status"] == "running" and s.get("progress", 0) > 0.05:
            break
        time.sleep(0.05)
    service.sim_cancel(st3["id"])
    t0 = time.perf_counter()
    while service.sim_status(st3["id"], False)["status"] in ("running", "queued") and time.perf_counter() - t0 < 20:
        time.sleep(0.05)
    s = service.sim_status(st3["id"], False)
    check(f"cancel stops a running job ({time.perf_counter() - t0:.2f} s)", s["status"] == "cancelled", [s["status"], sorted(seen)])
    # time limit
    t0 = time.perf_counter()
    st4 = service.sim_run(p, "sim1", "normal", size=1.0, limit=1.0, wait=True)
    check(f"time limit stops the job ({time.perf_counter() - t0:.1f} s)", st4["status"] == "error" and "longer than" in st4["error"], st4.get("error"))
    # the next run starts a fresh worker
    st5 = service.sim_run(p, "sim1", "normal", wait=True)
    check("a run after a kill works (fresh worker)", st5["status"] == "done", st5.get("error"))
    return t_draft, t_start


def t_tray():
    if not os.path.exists(TRAY):
        print("skip  CPU tray timing (project file not found)")
        return None
    p = load(TRAY)
    p["simulations"] = [{"id": "t", "name": "2 kg in a pocket", "bodies": ["ex_tray"], "material": "PETG",
                         "supports": [{"id": "s", "kind": "fixed", "faces": face("ex_tray/start", [0, 0, 0], [0, 0, -1])}],
                         "loads": [{"id": "l", "kind": "force", "value": "2 kg", "faces": face("ex_pocket/end", [-46.25, -36.6, 2], [0, 0, 1])}]}]
    t0 = time.perf_counter()
    service.sim_job(p, "t", "draft")   # cold model build (not part of the budget: the app has the model built)
    t_build = time.perf_counter() - t0
    t0 = time.perf_counter()
    st = service.sim_run(p, "t", "draft", wait=True)
    t_run = time.perf_counter() - t0
    ok = st["status"] == "done" or ("too big" in (st.get("error") or ""))
    r = st.get("result") or {}
    check(f"CPU tray Draft: {t_run:.1f} s (< 30 s; cold model build before it {t_build:.1f} s), "
          f"{(r.get('mesh') or {}).get('ne')} elements", ok and t_run < 30, [st["status"], st.get("error"), r.get("ms")])
    if r:
        check("tray: 2 kg arrive at the fixed bottom", abs(r["summary"]["reactions"]["s"][2] - 19.62) < 1e-5)
        print("      " + r["summary"]["text"])
    return t_run, r


def main():
    global REPORT_ONLY
    t_units()
    t_missing_deps()
    t_kernel_vs_skfem()
    os.environ["FORGE_SIM_WORKER"] = "0"
    rows = []
    levels = ["normal"] if QUICK else ["draft", "normal"]
    for lv in levels:
        for fn in (t_cantilever, t_plate_hole, t_lame, t_torsion):
            REPORT_ONLY = lv == "draft"   # draft is reported, not checked
            rr = fn(lv)
            REPORT_ONLY = False
            rows += [(lv,) + x for x in rr]
    t_displacement_pin()
    p = t_bracket()
    t_draft, _ = t_worker(p)
    tray = t_tray()
    worker.shutdown()
    print("\nAnalytic cases (value / reference / error / elements / solve ms):")
    for lv, name, v, ref, e, r in rows:
        print(f"  {lv:6s} {name:42s} {v:10.4f} {ref:10.4f} {100 * e:+6.2f} %  {r['mesh']['ne']:6d} el  {r['ms']['total']:6d} ms")
    print(f"Timings: bracket Draft {t_draft:.2f} s" + (f", CPU tray Draft {tray[0]:.1f} s" if tray else ""))
    print(f"\n{'FAILED: ' + ', '.join(FAILS) if FAILS else 'all checks passed'}")
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
