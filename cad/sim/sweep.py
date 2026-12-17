"""Parameter sweeps and comparisons for the strength check (Stage 7C).

A sweep runs one load case over a range of one project parameter (the project is copied for every step: the real
parameter is never touched; `use this value` is a separate edit in the UI). Every step is an ordinary load case run
(model rebuilt with the parameter value, faces re-found by name), so steps are cached like single runs and a sweep that
is repeated is instant. The sweep is ONE job in the solver worker registry (`worker.start_sweep`): progress per step,
Cancel stops after the running step is killed.

Stored format (`simulations[i].sweeps`, newest first, at most 5; written by the UI after a sweep, never by the backend):
  {"id", "param", "from", "to", "steps", "level", "metric": "sf" | "maxLoad" | "deflection", "date",
   "points": [{"value", "sf", "maxLoad" {N, kg, pressure?, torque?}, "deflection", "maxStress", "mass", "verdict", "error"?}],
   "target", "threshold": {"value", "direction": "min" | "max", "interpolated", "confirmed": {"sf", "ok"}?} | null, "text"}
Other stored data in the entry: `snapshots` [{id, label, date, metrics}] (a kept result for before / after comparisons) and
`compare` {a, b} (`"sim:<id>"` = that load case's current result, `"snap:<sim id>:<snapshot id>"`).
"""
from __future__ import annotations

import math

from . import SimError


def values_of(a, b, steps):
    steps = int(steps)
    if steps < 2 or steps > 40:
        raise SimError("A sweep needs 2 to 40 steps")
    a, b = float(a), float(b)
    if not (math.isfinite(a) and math.isfinite(b)) or a == b:
        raise SimError("A sweep needs two different numbers (from and to)")
    return [a + (b - a) * i / (steps - 1) for i in range(steps)]


def point_of(value, res):
    """Plot values of one step's result (no surface)."""
    sm = res["summary"]
    ms = sm["minSafety"]
    p = {"value": value, "sf": ms["value"], "maxLoad": sm.get("maxLoad") or {}, "deflection": sm["maxDeflection"]["value"],
         "maxStress": sm["maxStress"]["value"], "mass": (sm.get("mass") or {}).get("g"), "verdict": sm.get("verdict"),
         "weakest": ms.get("tag")}
    if sm.get("snap"):
        p["snapPercent"] = sm["snap"]["percent"]
    return p


def threshold(points, target):
    """Smallest value that meets the safety target (safety factor rising with the value), or the largest one when the
    safety falls as the value grows; interpolated linearly between the two steps around the crossing.
    Returns None when no step meets it, else {value, direction, interpolated, atStep}; `all` when every step meets it."""
    pts = [(p["value"], p["sf"] if p.get("sf") is not None else 1e9) for p in points if not p.get("error")]
    if len(pts) < 2:
        return None
    rising = pts[-1][1] >= pts[0][1]
    ok = [s >= target for _v, s in pts]
    if not any(ok):
        return None
    seq = pts if rising else pts[::-1]            # walk from the weak end to the strong end
    oks = [s >= target for _v, s in seq]
    k = next(i for i, o in enumerate(oks) if o)   # first step that meets the target
    if k == 0:
        return {"value": seq[0][0], "direction": "min" if rising else "max", "interpolated": False, "all": True}
    (v0, s0), (v1, s1) = seq[k - 1], seq[k]
    if s1 >= 1e9 or s1 == s0:
        v = v1
    else:
        v = v0 + (v1 - v0) * (target - s0) / (s1 - s0)
    return {"value": v, "direction": "min" if rising else "max", "interpolated": True, "all": False}


def sweep_text(param, th, target, unit_note=""):
    if th is None:
        return f"No value in the range reaches the safety target {target:g}: widen the range or change the design"
    word = "Smallest" if th["direction"] == "min" else "Largest"
    t = f"{word} {param} that meets the safety target {target:g}: about {th['value']:.3g}{unit_note}"
    if th.get("all"):
        t += " (every step in the range meets it: try a smaller range)" if th["direction"] == "min" else " (every step meets it)"
    c = th.get("confirmed")
    if c:
        t += f"; checked: safety factor {c['sf']:.3g} at {th['value']:.3g}" + (" (meets it)" if c["ok"] else " (just below it: take a little more)")
    return t
