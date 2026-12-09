"""Sketch solver checks (Stage 4C): the clustered / analytic-Jacobian solver (cad/solver.py) against the frozen
pre-4C solver (tests/solver_ref.py) on every sketch in tests/regress and tests/*.cadproj.json, plus drag, driven
dimensions, conflict checks (check_constraints) and cluster behaviour.

    .venv/Scripts/python tests/solver_test.py [-v]

Well-constrained sketches (reference ok, dof 0) must give identical solutions within 1e-6; every sketch must give
the same ok flag and dof. Exit code 0 when every check passes.
"""
from __future__ import annotations

import glob
import json
import math
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "tests"))

from cad.params import resolve_parameters  # noqa: E402
from cad.solver import check_constraints, solve_sketch  # noqa: E402
import solver_ref  # noqa: E402

FAILS = []
VERBOSE = "-v" in sys.argv


def check(name, cond, got=None):
    if not cond or VERBOSE:
        print(("ok    " if cond else "FAIL  ") + name + ("" if got is None else f"   [{json.dumps(got, default=str)[:300]}]"))
    if not cond:
        FAILS.append(name)


def corpus():
    files = sorted(glob.glob(os.path.join(ROOT, "tests", "regress", "*.cadproj.json"))) + \
        sorted(glob.glob(os.path.join(ROOT, "tests", "*.cadproj.json")))
    for fn in files:
        with open(fn, encoding="utf-8") as fh:
            proj = json.load(fh)
        vals, _ = resolve_parameters(proj.get("parameters") or {})
        for f in proj.get("features", []):
            if f.get("type") == "sketch":
                yield f"{os.path.basename(fn)}:{f['id']}", f, vals


def max_diff(a, b):
    d = 0.0
    for k, p in a["points"].items():
        q = b["points"][k]
        d = max(d, abs(p[0] - q[0]), abs(p[1] - q[1]))
    for ea, eb in zip(a["entities"], b["entities"]):
        for key in ("r", "r2"):
            if key in ea:
                d = max(d, abs(float(ea[key]) - float(eb[key])))
    return d


def t_corpus():
    n = n_full = 0
    for name, f, vals in corpus():
        n += 1
        ref = solver_ref.solve_sketch(f, vals)
        new = solve_sketch(f, vals)
        check(f"{name}: same ok flag", ref["ok"] == new["ok"], [ref["ok"], new["ok"], ref.get("error"), new.get("error")])
        check(f"{name}: same dof", ref.get("dof") == new.get("dof"), [ref.get("dof"), new.get("dof")])
        if ref["ok"] and ref.get("dof") == 0:
            n_full += 1
            d = max_diff(ref, new)
            check(f"{name}: identical solution (well-constrained)", d < 1e-6, d)
        if ref["ok"]:
            check(f"{name}: same constrained points", ref["pointConstrained"] == new["pointConstrained"],
                  [k for k in ref["pointConstrained"] if ref["pointConstrained"][k] != new["pointConstrained"].get(k)])
            check(f"{name}: same constrained entities", ref["entityConstrained"] == new["entityConstrained"])
    check(f"corpus: {n} sketches ({n_full} well-constrained) compared", n > 20 and n_full > 5, [n, n_full])


def rect(w=40, h=20, dims=True, fix_origin=True):
    pts = {"a": [0, 0], "b": [w + 3, 1], "c": [w - 2, h + 2], "d": [1, h - 1]}
    ents = [{"id": "l1", "type": "line", "p1": "a", "p2": "b"}, {"id": "l2", "type": "line", "p1": "b", "p2": "c"},
            {"id": "l3", "type": "line", "p1": "c", "p2": "d"}, {"id": "l4", "type": "line", "p1": "d", "p2": "a"}]
    cons = [{"id": "k1", "type": "horizontal", "e": "l1"}, {"id": "k2", "type": "vertical", "e": "l2"},
            {"id": "k3", "type": "horizontal", "e": "l3"}, {"id": "k4", "type": "vertical", "e": "l4"}]
    if fix_origin:
        cons.append({"id": "k5", "type": "coincident", "a": "a", "b": "O"})
    if dims:
        cons += [{"id": "k6", "type": "length", "e": "l1", "value": str(w)}, {"id": "k7", "type": "length", "e": "l2", "value": str(h)}]
    return {"points": pts, "entities": ents, "constraints": cons}


def t_rect_and_drag():
    sk = rect()
    r = solve_sketch(sk)
    check("rect: ok, dof 0", r["ok"] and r["dof"] == 0, [r["ok"], r["dof"]])
    check("rect: corner at (40, 20)", max(abs(r["points"]["c"][0] - 40), abs(r["points"]["c"][1] - 20)) < 1e-9, r["points"]["c"])
    # drag of an under-constrained rectangle corner: H / V kept, opposite corner fixed at the origin
    sk2 = rect(dims=False)
    s0 = solve_sketch(sk2)
    sk2["points"] = s0["points"]
    r = solve_sketch(sk2, drag={"point": "c", "x": 50, "y": 30})
    p = r["points"]
    check("drag: dragged corner at the target", abs(p["c"][0] - 50) < 1e-9 and abs(p["c"][1] - 30) < 1e-9, p["c"])
    check("drag: rectangle stays a rectangle", abs(p["b"][1]) < 1e-9 and abs(p["b"][0] - 50) < 1e-9 and abs(p["d"][0]) < 1e-9 and abs(p["d"][1] - 30) < 1e-9, p)
    check("drag: dof 2 after the drag", r["ok"] and r["dof"] == 2, [r["ok"], r["dof"]])
    ref = solver_ref.solve_sketch(sk2, drag={"point": "c", "x": 50, "y": 30})
    check("drag: same result as the reference solver", max_diff(ref, r) < 1e-6, max_diff(ref, r))
    # drag of a fully constrained point: soft pull, geometry snaps back, sketch stays ok
    sk["points"] = solve_sketch(sk)["points"]
    r = solve_sketch(sk, drag={"point": "c", "x": 60, "y": 35})
    check("drag fully constrained: stays put, ok", r["ok"] and abs(r["points"]["c"][0] - 40) < 1e-6, [r["ok"], r["points"]["c"]])
    # an under-constrained free line: dragging one end leaves the other where it is
    free = {"points": {"p": [0, 5], "q": [10, 5]}, "entities": [{"id": "l", "type": "line", "p1": "p", "p2": "q"}],
            "constraints": [{"id": "k", "type": "length", "e": "l", "value": "10"}]}
    r = solve_sketch(free, drag={"point": "q", "x": 10, "y": 8})
    d = math.dist(r["points"]["p"], [0, 5])
    check("drag free line with length: dragged end at target, length kept", r["ok"] and math.dist(r["points"]["q"], [10, 8]) < 1e-9 and abs(math.dist(r["points"]["p"], r["points"]["q"]) - 10) < 1e-6, r["points"])
    check("drag free line: other end moves little (minimal movement)", d < 3.5, d)


def t_partial_drag():
    """A point with one DOF left (end of a fixed-length line about a fixed point) follows the mouse along its circle."""
    sk = {"points": {"a": [0, 0], "b": [10, 0]}, "entities": [{"id": "l", "type": "line", "p1": "a", "p2": "b"}],
          "constraints": [{"id": "k", "type": "coincident", "a": "a", "b": "O"}, {"id": "d", "type": "length", "e": "l", "value": "10"}]}
    r = solve_sketch(sk)
    for tgt in ([10, 5], [0, 12], [-8, -1]):
        sk["points"] = r["points"]
        r = solve_sketch(sk, drag={"point": "b", "x": tgt[0], "y": tgt[1]})
    b = r["points"]["b"]
    check("partial drag: point stays on its circle", r["ok"] and abs(math.hypot(*b) - 10) < 1e-6, b)
    check("partial drag: point swung towards the mouse", b[0] < -5, b)
    # a horizontal line through a fixed point: dragging its free end sideways and up only slides it sideways
    sk = {"points": {"a": [0, 0], "b": [10, 0]}, "entities": [{"id": "l", "type": "line", "p1": "a", "p2": "b"}],
          "constraints": [{"id": "k", "type": "coincident", "a": "a", "b": "O"}, {"id": "h", "type": "horizontal", "e": "l"}]}
    r = solve_sketch(sk, drag={"point": "b", "x": 14, "y": 3})
    check("partial drag: horizontal line end slides along X only", r["ok"] and abs(r["points"]["b"][0] - 14) < 1e-6 and abs(r["points"]["b"][1]) < 1e-12, r["points"]["b"])


def t_clusters_untouched():
    """Two independent rectangles: dragging one leaves the other (even if not solved exactly) untouched."""
    a = rect(dims=False)
    b = rect(dims=False, fix_origin=False)
    sk = {"points": {**a["points"], **{k + "2": [v[0] + 100, v[1]] for k, v in b["points"].items()}},
          "entities": a["entities"] + [{**e, "id": e["id"] + "x", "p1": e["p1"] + "2", "p2": e["p2"] + "2"} for e in b["entities"]],
          "constraints": a["constraints"]}
    sk["points"] = solve_sketch(sk)["points"]
    before = dict(sk["points"])
    r = solve_sketch(sk, drag={"point": "c", "x": 45, "y": 25})
    moved = [k for k in before if k.endswith("2") and math.dist(before[k], r["points"][k]) > 0]
    check("clusters: dragging one rectangle leaves the other unchanged", not moved, moved)


def t_driven():
    sk = rect()
    sk["constraints"].append({"id": "k8", "type": "length", "e": "l3", "value": "99", "driven": True})
    r = solve_sketch(sk)
    check("driven: a reference dimension is ignored by the solver", r["ok"] and r["dof"] == 0 and r["conflicts"] == [], [r["ok"], r["dof"], r["conflicts"]])
    proj = {"points": {"c": [5, 5]}, "entities": [{"id": "c1", "type": "circle", "c": "c", "r": 4, "projected": True}],
            "constraints": [{"id": "f", "type": "fix", "p": "c"}, {"id": "k", "type": "radius", "e": "c1", "value": "4", "driven": True}]}
    r = solve_sketch(proj)
    check("driven: a projected circle keeps its radius (dof 0)", r["ok"] and r["dof"] == 0 and abs(r["entities"][0]["r"] - 4) < 1e-12, [r["dof"], r["entities"]])


def t_check():
    sk = rect()
    # redundant horizontal on a line that is already horizontal and fully fixed
    sk["constraints"].append({"id": "n1", "type": "horizontal", "e": "l3"})
    check("check: redundant horizontal -> redundant", check_constraints(sk, {}, ["n1"]) == {"n1": "redundant"})
    sk["constraints"][-1] = {"id": "n1", "type": "length", "e": "l3", "value": "40"}
    check("check: redundant dimension (same value) -> redundant", check_constraints(sk, {}, ["n1"]) == {"n1": "redundant"})
    sk["constraints"][-1] = {"id": "n1", "type": "length", "e": "l3", "value": "30"}
    check("check: conflicting dimension -> conflict", check_constraints(sk, {}, ["n1"]) == {"n1": "conflict"})
    sk = rect(dims=False)
    sk["constraints"] += [{"id": "n1", "type": "length", "e": "l1", "value": "30"}, {"id": "n2", "type": "length", "e": "l3", "value": "30"},
                          {"id": "n3", "type": "length", "e": "l2", "value": "10"}]
    res = check_constraints(sk, {}, ["n1", "n2", "n3"])
    check("check: several at once, the second one redundant", res == {"n1": "ok", "n2": "redundant", "n3": "ok"}, res)
    fixed = {"points": {"a": [0, 0], "b": [10, 0]}, "entities": [{"id": "l", "type": "line", "p1": "a", "p2": "b"}],
             "constraints": [{"id": "f1", "type": "fix", "p": "a"}, {"id": "f2", "type": "fix", "p": "b"}, {"id": "h", "type": "horizontal", "e": "l"}]}
    check("check: horizontal on a fixed horizontal line -> redundant", check_constraints(fixed, {}, ["h"]) == {"h": "redundant"})
    fixed["points"]["b"] = [10, 3]
    check("check: horizontal on a fixed slanted line -> conflict", check_constraints(fixed, {}, ["h"]) == {"h": "conflict"})


def t_jacobians():
    """Analytic Jacobians against finite differences on a random configuration of every kernel."""
    import random

    from cad import solver as S
    random.seed(3)
    sk = {"points": {f"p{i}": [random.uniform(-20, 20), random.uniform(-20, 20)] for i in range(12)},
          "entities": [{"id": "l1", "type": "line", "p1": "p0", "p2": "p1"}, {"id": "l2", "type": "line", "p1": "p2", "p2": "p3"},
                       {"id": "c1", "type": "circle", "c": "p4", "r": 3.0}, {"id": "a1", "type": "arc", "c": "p5", "p1": "p6", "p2": "p7"},
                       {"id": "c2", "type": "circle", "c": "p8", "r": 7.0}],
          "constraints": [{"type": "parallel", "e1": "l1", "e2": "l2"}, {"type": "perpendicular", "e1": "l1", "e2": "l2"},
                          {"type": "collinear", "e1": "l1", "e2": "l2"}, {"type": "equal", "e1": "l1", "e2": "l2"},
                          {"type": "equal", "e1": "c1", "e2": "a1"}, {"type": "pointOnLine", "p": "p9", "e": "l1"},
                          {"type": "pointOnCircle", "p": "p9", "e": "a1"}, {"type": "midpoint", "p": "p10", "e": "l2"},
                          {"type": "symmetric", "a": "p9", "b": "p10", "e": "l1"}, {"type": "tangent", "e1": "l1", "e2": "a1"},
                          {"type": "tangent", "e1": "c1", "e2": "c2"}, {"type": "tangent", "e1": "a1", "e2": "c2"},
                          {"type": "distance", "p": "p11", "e": "l2", "value": 4}, {"type": "distance", "e1": "l1", "e2": "l2", "value": 3},
                          {"type": "distance", "e1": "c1", "e2": "c2", "value": 2}, {"type": "distance", "a": "p0", "b": "p11", "value": 5},
                          {"type": "length", "e": "l1", "value": 9}, {"type": "radius", "e": "a1", "value": 2},
                          {"type": "diameter", "e": "c2", "value": 8}, {"type": "angle", "e1": "l1", "e2": "l2", "value": 30},
                          {"type": "hdistance", "a": "p1", "b": "p2", "value": 3}]}
    sysm = S._System(sk, {})
    sysm.build()
    E = sysm.E_list(sysm.x0)
    worst = 0.0
    for b in sysm.blocks:
        vals = [E[s] for s in b.slots]
        r, J = b.fn(vals)
        if J is None:
            continue
        for j in range(len(vals)):
            h = 1e-6
            vp, vm = list(vals), list(vals)
            vp[j] += h
            vm[j] -= h
            rp, _ = b.fn(vp)
            rm, _ = b.fn(vm)
            for i in range(len(r)):
                worst = max(worst, abs((rp[i] - rm[i]) / (2 * h) - J[i][j]))
    check("analytic Jacobians match finite differences", worst < 1e-5, worst)


def main():
    t_corpus()
    t_rect_and_drag()
    t_partial_drag()
    t_clusters_untouched()
    t_driven()
    t_check()
    t_jacobians()
    print("PASSED" if not FAILS else f"FAILED: {len(FAILS)} check(s)")
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
