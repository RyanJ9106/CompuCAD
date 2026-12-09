"""Fillet / chamfer extras (Stage 2 / 2D) that the regression corpus cannot express.

    .venv/Scripts/python tests/fillet_adv_test.py

  - the largest-working-size search on failure is cached per (body shape, edges, size ratios): after the first
    failing rebuild, other failing sizes on the same edges (dialog typing, handle drags) run only the one
    failing build, no bisection, and report the same maximum;
  - the cache is keyed on the shape: a different body recomputes;
  - a fillet maker whose failure reports a contour index past NbContours does not crash the process (it used to
    dereference a null stripe in StripeStatus); as a feature that case is built in two passes (warning).
Exit code 0 when every check passes.
"""
import copy
import os
import sys
import time

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from cad import model  # noqa: E402
from cad.features import fillet_chamfer as fc  # noqa: E402

FAILS = []


def check(name, cond, got=None):
    print(("ok    " if cond else "FAIL  ") + name + ("" if got is None else f"   [{got}]"))
    if not cond:
        FAILS.append(name)


BOX = {"id": "bx", "type": "box", "size": [40, 30, 10], "position": [0, 0, 0], "centered": True, "operation": "new"}


def project(radius, size=None):
    box = dict(BOX, size=size or BOX["size"])
    return {"format": "cadproj", "version": 1, "name": "2D cache", "units": "mm", "parameters": {},
            "features": [box, {"id": "fl1", "type": "fillet", "edges": {"items": [{"m": [0, -15, box["size"][2]], "t": "line"},
                                                                                   {"m": [20, 0, box["size"][2]], "t": "line"}]},
                               "radius": str(radius)}],
            "bodies": {}}


def run(p):
    calls = {"n": 0}
    orig = fc._build

    def counting(*a, **k):
        calls["n"] += 1
        return orig(*a, **k)
    fc._build = counting
    try:
        t0 = time.perf_counter()
        _state, stats, *_ = model.rebuild(copy.deepcopy(p))
        dt = time.perf_counter() - t0
    finally:
        fc._build = orig
    st = next(s for s in stats if s["id"] == "fl1")
    return st, calls["n"], dt


def main():
    fc._MAX_CACHE.clear()
    st1, n1, t1 = run(project(25))
    check("radius 25 errors with the largest working radius", st1["status"] == "error" and "Largest radius that works" in st1["message"], st1.get("message"))
    check("first failure bisects (several builds)", n1 > 3, n1)
    for r in (30, 12, 50):
        st, n, t = run(project(r))
        same = st1["message"].split("Largest radius that works: ")[-1] == st["message"].split("Largest radius that works: ")[-1]
        check(f"radius {r}: cached maximum, one build only, same largest radius", st["status"] == "error" and n == 1 and same, (n, st.get("message"), f"{t:.3f}s vs {t1:.3f}s"))
    st, n, _t = run(project(4))
    check("a working radius is not affected by the cache", st["status"] == "ok" and n == 1, (st, n))
    st, n, _t = run(project(25, size=[40, 30, 14]))
    check("a different body recomputes the maximum", st["status"] == "error" and n > 3 and "Largest radius that works" in st["message"], (n, st.get("message")))
    # one maker for the L-bracket base's top face edges: OCCT reports a faulty contour past NbContours
    import cadquery as cq
    body = cq.Workplane().box(40, 30, 5, centered=(True, True, False)).union(
        cq.Workplane().box(5, 30, 30, centered=(True, True, False)).translate((-17.5, 0, 0))).val()
    top = next(f for f in body.Faces() if f.normalAt().z > 0.9 and f.Center().z < 6)
    adj = fc._Adj(body)
    res, fail = fc._build("Fillet", body, [(e, {"mode": "constant", "r": 1.0}, None, 1) for e in top.Edges()], 1.0, adj)
    check("faulty contour index past NbContours: failure reported, no crash", res is None and fail["reasons"], fail)
    st, _n, _t = run({"format": "cadproj", "version": 1, "name": "2D two pass", "units": "mm", "parameters": {}, "bodies": {}, "features": [
        {"id": "b1", "type": "box", "size": [40, 30, 5], "position": [0, 0, 0], "centered": True, "operation": "new"},
        {"id": "w1", "type": "box", "size": [5, 30, 30], "position": [-17.5, 0, 0], "centered": True, "operation": "join", "targets": ["b1"]},
        {"id": "fl1", "type": "fillet", "edges": {"items": [], "faces": [{"p": [2.5, 0, 5], "n": [0, 0, 1]}]}, "radius": "1"}]})
    check("the same face as a fillet feature: built in two passes (warning)", st["status"] == "warning" and "filleted first" in st["message"], st)
    print("PASSED" if not FAILS else f"FAILED: {len(FAILS)} check(s)")
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
