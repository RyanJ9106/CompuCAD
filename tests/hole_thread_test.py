"""Package 1D checks that the regression corpus cannot express (exit code 0 = pass).

- ISO thread form: a section through the axis of a modelled thread has 60° ± 1° flanks (M3, M8, M30), crest
  flat P/8, and the thread is cut into a major-diameter shaft (volume decreases, one valid solid).
- Size detection from a face diameter (tap drills / minor / major diameters).
- ISO table sanity and the /api/threads payload shape.
- A 40-turn coil is within 1 % of the analytic volume.

    .venv/Scripts/python tests/hole_thread_test.py
"""
from __future__ import annotations

import math
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import cadquery as cq  # noqa: E402
from OCP.BRepAlgoAPI import BRepAlgoAPI_Section  # noqa: E402
from OCP.gp import gp_Dir, gp_Pln, gp_Pnt  # noqa: E402

from cad.data import iso_metric  # noqa: E402
from cad.model import rebuild  # noqa: E402

FAILS = []


def check(cond, msg):
    print(("ok   " if cond else "FAIL ") + msg)
    if not cond:
        FAILS.append(msg)


def flank_angles(shape, r_min, r_maj):
    """Angles (deg, from the radial direction) of the full flanks in the y=0 section, x > 0."""
    sec = BRepAlgoAPI_Section(shape.wrapped, gp_Pln(gp_Pnt(0, 0, 0), gp_Dir(0, 1, 0)))
    sec.Build()
    out, crest = [], []
    depth = r_maj - r_min
    for e in cq.Shape.cast(sec.Shape()).Edges():
        a, b = e.startPoint(), e.endPoint()
        if a.x < 0 or b.x < 0:
            continue
        dx, dz = abs(b.x - a.x), abs(b.z - a.z)
        lo, hi = min(a.x, b.x), max(a.x, b.x)
        if dz < 1e-6:
            continue   # radial line at the end of the thread
        if dx > 0.95 * depth and abs(lo - r_min) < 0.02 * depth + 1e-3 and abs(hi - r_maj) < 0.02 * depth + 1e-3:
            # a flank must be straight: its length equals the chord
            if abs(e.Length() - math.hypot(dx, dz)) < 1e-3 * e.Length():
                out.append(math.degrees(math.atan2(dz, dx)))
        elif dx < 1e-6 and abs(a.x - r_maj) < 1e-3 and dz < 0.9 * (r_maj - r_min) * 2:
            crest.append(dz)
    return out, crest


def thread_case(size, length=None):
    t0 = time.time()
    row = iso_metric.ISO_METRIC[size]
    D, P = row["D"], row["P"]
    L = length or 6 * P
    proj = {"parameters": {}, "features": [
        {"id": "cy", "type": "cylinder", "diameter": D, "height": L + 4, "position": [0, 0, 0]},
        {"id": "th", "type": "thread", "face": {"p": [D / 2, 0, L / 2], "q": [D / 2, 0, L / 2], "t": "cylinder",
                                                "r": D / 2, "axis": [0, 0, 1]},
         "size": size, "fullLength": False, "offset": 0, "length": L, "clearance": 0}]}
    state, st, _v, _e = rebuild(proj)
    s = {x["id"]: x for x in st}["th"]
    check(s["status"] == "ok", f"{size}: thread status {s['status']} {s.get('message', '')}")
    b = state.bodies[0]["shape"]
    v_bare = math.pi * (D / 2) ** 2 * (L + 4)
    check(len(b.Solids()) == 1 and b.isValid(), f"{size}: one valid solid")
    check(b.Volume() < v_bare - 1e-3, f"{size}: groove cut (vol {b.Volume():.3f} < bare {v_bare:.3f})")
    H = math.sqrt(3) / 2 * P
    r_maj, r_min = D / 2, D / 2 - 5 / 8 * H
    ang, crest = flank_angles(b, r_min, r_maj)
    check(len(ang) >= 4, f"{size}: found {len(ang)} full flanks in the axial section")
    if ang:
        lo, hi = min(ang), max(ang)
        check(abs(lo - 30) <= 0.5 and abs(hi - 30) <= 0.5,
              f"{size}: flank angle {2 * lo:.2f}..{2 * hi:.2f}° included (60 ± 1)")
    if crest:
        check(all(abs(c - P / 8) < 0.02 * P for c in crest[:3]), f"{size}: crest flat {crest[0]:.4f} = P/8 {P / 8:.4f}")
    print(f"     {size}: {time.time() - t0:.1f} s")


def main():
    for size in ("M3", "M8", "M30"):
        thread_case(size)

    # size detection
    for d, internal, want in [(6.8, True, "M8"), (8.5, True, "M10"), (2.5, True, "M3"), (10.2, True, "M12"),
                              (3.3, True, "M4"), (8.0, False, "M8"), (6.647, False, "M8"), (30, False, "M30"),
                              (2.0, False, "M2")]:
        got = iso_metric.detect_size(d, internal)
        check(got == want, f"detect {'internal' if internal else 'external'} Ø{d} -> {got} (want {want})")

    # table sanity
    for k, r in iso_metric.ISO_METRIC.items():
        ok = r["d3"] < r["D1"] < r["tap"] < r["D"] < r["fine_c"] <= r["medium_c"] <= r["coarse_c"] and r["cbD"] > r["D"]
        if not ok:
            check(False, f"table row {k} is inconsistent: {r}")
    check(iso_metric.SIZES[0] == "M1.6" and iso_metric.SIZES[-1] == "M64", "table covers M1.6 … M64")
    t = iso_metric.table()
    check(isinstance(t["sizes"], list) and t["sizes"][0]["size"] == "M1.6" and t["fits"], "table() payload")
    from cad.server import app, threads
    routes = {getattr(r, "path", None): r for r in app.routes}
    check("/api/threads" in routes and threads()["sizes"][6]["size"] == "M6", "GET /api/threads route")

    # coil accuracy (40 turns)
    proj = {"parameters": {}, "features": [{"id": "co", "type": "coil", "diameter": 6, "section": 1, "pitch": 1.2,
                                            "turns": 40, "operation": "new"}]}
    state, st, _v, _e = rebuild(proj)
    v = state.bodies[0]["shape"].Volume()
    an = math.pi * 0.25 * 40 * math.hypot(2 * math.pi * 3, 1.2)
    check(abs(v / an - 1) < 0.01, f"40-turn coil volume {v:.2f} vs analytic {an:.2f} ({100 * (v / an - 1):+.2f} %)")

    print(f"\n{'FAILED: ' + str(len(FAILS)) if FAILS else 'all passed'}")
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
