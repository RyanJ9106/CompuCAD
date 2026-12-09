"""Sketch solver drag performance (Stage 4C): builds fully dimensioned 60 / 120-line sketches and times the
/api/solve work (service.solve_payload, with regions) for a simulated mouse drag: one plain solve when the sketch
opens, then the drag steps (regions are deferred to the release solve when they are expensive).

    .venv/Scripts/python tests/solver_perf.py [--check 60] [--ref]

--check MS  fail (exit 1) when the p95 of a drag step of any 120-line sketch is above MS (default 60)
--ref       also time the pre-4C solver (tests/solver_ref.py) for comparison (slow)
"""
from __future__ import annotations

import argparse
import math
import os
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "tests"))

from cad import service  # noqa: E402
from cad.solver import solve_sketch  # noqa: E402

PLANE = {"origin": [0, 0, 0], "xDir": [1, 0, 0], "normal": [0, 0, 1]}


def staircase(n):
    """Open chain of n lines alternating horizontal / vertical, every line dimensioned, start on the origin."""
    pts, ents, cons = {"p0": [0.3, -0.2]}, [], [{"id": "k0", "type": "coincident", "a": "p0", "b": "O"}]
    x = y = 0.0
    for i in range(n):
        L = 5 + (i % 4)
        if i % 2 == 0:
            x += L
        else:
            y += L
        pts[f"p{i + 1}"] = [x + 0.4 * math.sin(i), y + 0.3 * math.cos(i)]
        ents.append({"id": f"l{i}", "type": "line", "p1": f"p{i}", "p2": f"p{i + 1}"})
        cons.append({"id": f"h{i}", "type": "horizontal" if i % 2 == 0 else "vertical", "e": f"l{i}"})
        cons.append({"id": f"d{i}", "type": "length", "e": f"l{i}", "value": str(L)})
    return {"points": pts, "entities": ents, "constraints": cons}


def zigzag(n):
    """Open chain of n slanted lines: every line has a length and an angle to the previous one (one big cluster)."""
    pts, ents = {"p0": [0, 0]}, []
    cons = [{"id": "k0", "type": "coincident", "a": "p0", "b": "O"}]
    x = y = 0.0
    ang = 0.0
    for i in range(n):
        L = 6 + (i % 3)
        turn = 50 if i % 2 else -50
        ang += math.radians(turn) if i else math.radians(20)
        x += L * math.cos(ang)
        y += L * math.sin(ang)
        pts[f"p{i + 1}"] = [x + 0.2 * math.sin(3 * i), y + 0.2 * math.cos(5 * i)]
        ents.append({"id": f"l{i}", "type": "line", "p1": f"p{i}", "p2": f"p{i + 1}"})
        cons.append({"id": f"d{i}", "type": "length", "e": f"l{i}", "value": str(L)})
        if i == 0:
            cons.append({"id": "a0", "type": "angle", "e1": "XAXIS", "e2": "l0", "value": "20"})
        else:
            cons.append({"id": f"a{i}", "type": "angle", "e1": f"l{i - 1}", "e2": f"l{i}", "value": "50"})
    return {"points": pts, "entities": ents, "constraints": cons}


def rect_grid(n):
    """n / 4 separate rectangles, each fully dimensioned (size + position from the origin): many small clusters."""
    pts, ents, cons = {}, [], []
    for r in range(n // 4):
        ox, oy = (r % 6) * 30.0, (r // 6) * 25.0
        ids = [f"r{r}{c}" for c in "abcd"]
        for pid, (u, v) in zip(ids, [(ox, oy), (ox + 20, oy), (ox + 20, oy + 12), (ox, oy + 12)]):
            pts[pid] = [u + 0.3, v - 0.2]
        for k in range(4):
            ents.append({"id": f"l{r}_{k}", "type": "line", "p1": ids[k], "p2": ids[(k + 1) % 4]})
        cons += [{"type": "horizontal", "e": f"l{r}_0"}, {"type": "vertical", "e": f"l{r}_1"}, {"type": "horizontal", "e": f"l{r}_2"},
                 {"type": "vertical", "e": f"l{r}_3"}, {"type": "length", "e": f"l{r}_0", "value": "20"},
                 {"type": "length", "e": f"l{r}_1", "value": "12"}, {"type": "hdistance", "a": "O", "b": ids[0], "value": str(ox + 1)},
                 {"type": "vdistance", "a": "O", "b": ids[0], "value": str(oy + 1)}]
    for i, c in enumerate(cons):
        c["id"] = f"k{i}"
    return {"points": pts, "entities": ents, "constraints": cons}


def under_chain(n):
    """Open chain of n lines with lengths only (under-constrained): a drag really moves geometry."""
    sk = staircase(n)
    sk["constraints"] = [c for c in sk["constraints"] if c["type"] == "length" or c["id"] == "k0"]
    return sk


def loose_grid(n):
    """Rectangle grid without position dimensions: every rectangle keeps 2 DOF, a drag moves one rectangle."""
    sk = rect_grid(n)
    sk["constraints"] = [c for c in sk["constraints"] if c["type"] not in ("hdistance", "vdistance")]
    return sk


def loose_zigzag(n):
    """Zigzag whose middle angle is not dimensioned: one big cluster with 1 DOF, dragging the end swings half of it."""
    sk = zigzag(n)
    sk["constraints"] = [c for c in sk["constraints"] if c["id"] != f"a{n // 2}"]
    return sk


def drag_times(sk, solver, pid, steps=40, with_regions=True):
    sk = dict(sk)
    sk["points"] = solve_sketch(sk)["points"]
    sid = f"sk{id(sk)}"
    if with_regions:  # like the sketcher: a plain solve (with regions) when the sketch opens, then the drag
        service.solve_payload({"id": sid, **sk}, {}, PLANE)
    p0 = sk["points"][pid]
    times = []
    for k in range(steps):
        drag = {"points": {pid: [p0[0] + 0.15 * k, p0[1] + 0.1 * k]}}
        t = time.perf_counter()
        if with_regions:
            res = service.solve_payload({"id": sid, **sk}, {}, PLANE, drag=drag)
        else:
            res = solver(sk, {}, drag=drag)
        times.append((time.perf_counter() - t) * 1000)
        sk["points"] = res["points"]
    times.sort()
    return times[len(times) // 2], times[min(len(times) - 1, int(math.ceil(0.95 * len(times))) - 1)], res


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--check", type=float, default=60.0)
    ap.add_argument("--ref", action="store_true")
    a = ap.parse_args()
    bad = []
    for n in (60, 120):
        for name, sk, pid in [("staircase", staircase(n), f"p{n // 2}"), ("zigzag", zigzag(n), f"p{n // 2}"),
                              ("rect grid", rect_grid(n), "r3c"), ("under-constrained chain", under_chain(n), f"p{n // 2}"),
                              ("loose rect grid", loose_grid(n), "r3c"), ("zigzag, one angle free", loose_zigzag(n), f"p{n}")]:
            full = solve_sketch(sk)
            p50, p95, res = drag_times(sk, solve_sketch, pid)
            line = f"{n:4d} lines  {name:24s} dof {full['dof']:3d} ok {full['ok']!s:5s}  drag p50 {p50:6.1f} ms  p95 {p95:6.1f} ms"
            if a.ref:
                import solver_ref
                r50, r95, _ = drag_times(sk, solver_ref.solve_sketch, pid, steps=5, with_regions=False)
                line += f"   (pre-4C solver alone: p50 {r50:6.1f} ms)"
            print(line, flush=True)
            if not res["ok"]:
                bad.append(f"{n} {name}: drag result not ok")
            if n == 120 and p95 > a.check:
                bad.append(f"{n} {name}: p95 {p95:.1f} ms > {a.check} ms")
            if name in ("staircase", "zigzag", "rect grid") and full["dof"] != 0:
                bad.append(f"{n} {name}: expected a fully constrained sketch, dof {full['dof']}")
    print("PASSED" if not bad else "FAILED: " + "; ".join(bad))
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
