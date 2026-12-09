"""Unit checks for the F1 honest-results layer (cad/core/ops.py, cad/core/state.py, rebuild wrapper).

    .venv/Scripts/python tests/f1_results.py

Prints one line per check and exits 1 when any check fails. The geometry-level behaviour (consumed
bodies, no-op cuts, multi-solid splits ...) is covered by tests/regress/*; this file checks the parts an
expect block cannot see: affected ids, helper functions, error wrapping and the trace.
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import cadquery as cq  # noqa: E402

from cad.core.ops import _checked_boolean, _validate_result, apply_operation, self_intersects  # noqa: E402
from cad.core.state import (  # noqa: E402
    FeatureError, State, feature_label, friendly_error, require_positive, require_selection,
)
from cad.model import rebuild  # noqa: E402

FAILS = []


def check(name, cond, detail=""):
    print(f"{'ok  ' if cond else 'FAIL'} {name}" + (f"  ({detail})" if detail and not cond else ""))
    if not cond:
        FAILS.append(name)


def raises(fn, *a, **kw):
    try:
        fn(*a, **kw)
    except FeatureError as exc:
        return str(exc)
    return None


def box(x, y, z, at=(0, 0, 0)):
    return cq.Solid.makeBox(x, y, z, cq.Vector(*at))


def project(*features):
    return {"features": list(features)}


def bx(fid, size, pos, op="new", **kw):
    return {"id": fid, "type": "box", "size": size, "position": pos, "centered": False, "operation": op, **kw}


# ---------------------------------------------------------------- State.set_shape_split
st = State()
b = st.new_body(box(10, 10, 10), "b")
two = cq.Compound.makeCompound([box(5, 5, 5), box(10, 10, 10, (20, 0, 0))])
parts = st.set_shape_split(b, two)
check("split: two bodies", len(st.bodies) == 2 and len(parts) == 2)
check("split: biggest solid keeps the id", abs(st.body("b")["shape"].Volume() - 1000) < 1e-6)
check("split: extra id / name", parts[1]["id"] == "b.2" and parts[1]["name"] == "Body1 (2)", parts[1]["id"])
check("split: no solid raises", raises(st.set_shape_split, b, cq.Compound.makeCompound([])) is not None)

# ---------------------------------------------------------------- _checked_boolean
base = box(10, 10, 10)
w = []
sol, changed = _checked_boolean("cut", base, box(2, 2, 2, (50, 0, 0)), warnings=w)
check("cut no-op: warning, unchanged", not changed and w and "removed no material" in w[0], str(w))
check("cut no-op with expect=change errors",
      raises(_checked_boolean, "cut", base, box(2, 2, 2, (50, 0, 0)), expect="change") is not None)
msg = raises(_checked_boolean, "cut", base, box(30, 30, 30, (-5, -5, -5)), name="Body9")
check("cut consume: error names the body", msg is not None and "whole body Body9" in msg, str(msg))
sol, changed = _checked_boolean("cut", base, box(30, 30, 30, (-5, -5, -5)), allow_consume=True)
check("cut consume allowed: empty result", changed and sol == [])
sol, changed = _checked_boolean("cut", base, box(2, 20, 20, (4, -5, -5)))
check("cut split: two solids", changed and len(sol) == 2)
check("intersect disjoint errors", raises(_checked_boolean, "intersect", base, box(2, 2, 2, (50, 0, 0))) is not None)
sol, changed = _checked_boolean("join", base, box(10, 10, 10, (5, 0, 0)))
check("join adds material", changed and abs(sum(s.Volume() for s in sol) - 1500) < 1e-6)

# ---------------------------------------------------------------- apply_operation affected ids
st = State()
st.cur_hash = "h"
a = st.new_body(box(10, 10, 10), "a")
st.new_body(box(10, 10, 10, (30, 0, 0)), "b")
tool = box(30, 4, 4, (5, 3, 3))
st.tools["j"] = {"shape": tool, "op": "join", "targets": None}
aff = apply_operation(st, tool, "join", None, "j")
check("join merge: one body left", [x["id"] for x in st.bodies] == ["a"], str([x["id"] for x in st.bodies]))
check("join merge: affected = a, b", aff == ["a", "b"], str(aff))
check("affected stored in state.tools", st.tools["j"].get("affected") == ["a", "b"], str(st.tools["j"]))

st = State()
st.new_body(box(50, 10, 10), "bx")
cutter = box(2, 20, 20, (20, -5, -5))
st.tools["c"] = {"shape": cutter, "op": "cut", "targets": None}
aff = apply_operation(st, cutter, "cut", None, "c")
check("cut split: affected has both pieces", aff == ["bx", "bx.2"], str(aff))

st = State()
st.new_body(box(10, 10, 10), "bx")
aff = apply_operation(st, box(5, 5, 5, (10, 10, 0)), "join", None, "e")   # touches along an edge only
check("edge-touch join: separate body", len(st.bodies) == 2 and aff == ["e"], str(aff))
check("edge-touch join: warning", any("touches" in x for x in st.warnings), str(st.warnings))

st = State()
a = st.new_body(box(10, 10, 10), "a")
prev_tools = {"x": {"shape": box(1, 1, 1), "op": "cut"}}
st.tools = dict(prev_tools)
cp = st.copy()
apply_operation(cp, box(2, 2, 2, (0, 0, 8)), "cut", None, "x")
check("recording affected does not leak into the copied-from state", "affected" not in prev_tools["x"])

# ---------------------------------------------------------------- _validate_result
check("validate: valid box passes", _validate_result(box(1, 2, 3)).Volume() > 0)
check("validate: no solid errors", raises(_validate_result, cq.Compound.makeCompound([])) is not None)
# (zero-volume results: covered by tests/regress/revolve_axis_normal_to_sketch and scale_degenerate_factor)
check("self_intersects: clean box is False", self_intersects(box(5, 5, 5)) is False)

# ---------------------------------------------------------------- helpers
check("require_selection returns the first non-empty",
      require_selection({"a": [], "b": ["x"]}, "a", "b") == ["x"])
check("require_selection: empty pick dict raises",
      raises(require_selection, {"edges": {"items": []}}, "edges", msg="Select edges") == "Select edges")
check("require_selection: selector counts", require_selection({"edges": {"items": [], "selector": ">Z"}}, "edges"))
check("require_positive ok", require_positive("Radius", "2.5") == 2.5)
check("require_positive zero", "greater than 0" in (raises(require_positive, "Radius", 0) or ""))
check("require_positive nan", raises(require_positive, "Radius", float("nan")) is not None)
check("require_positive text", raises(require_positive, "Radius", "abc") is not None)
check("feature_label", feature_label("press_pull") == "Press pull")


class Standard_ConstructionError(Exception):   # stand-in with the OCP class name
    pass


m = friendly_error("thread", Standard_ConstructionError("Standard_ConstructionError: gp_Dir()"))
check("friendly OCCT error", m.startswith("Thread failed: ") and "Standard_" not in m, m)
m = friendly_error("sweep", TypeError("'NoneType' object is not subscriptable"))
check("friendly Python internal error", m.startswith("Sweep failed: ") and "NoneType" not in m, m)
m = friendly_error("loft", ValueError("Loft needs two sections\nmore text"))
check("friendly ValueError keeps the first line", m == "Loft failed: Loft needs two sections", m)

# ---------------------------------------------------------------- rebuild wrapper / invariant
_, sts, _, _ = rebuild(project(bx("b", [10, 10], [0, 0, 0])))
s = sts[0]
check("rebuild: wrapped message", s["status"] == "error" and s["message"].startswith("Box failed:"), s["message"])
check("rebuild: trace kept", "Traceback" in s.get("trace", "") and "ValueError" in s.get("trace", ""))

_, sts, _, _ = rebuild(project({"id": "sc", "type": "script", "code": "result = undefined_name"}))
check("rebuild: script errors keep the Python text", "NameError" in sts[0]["message"], sts[0]["message"])

state, sts, _, _ = rebuild(project(bx("b", [10, 10, 10], [0, 0, 0]),
                                   {"id": "p", "type": "pattern_rect", "bodies": ["b"], "dir1": "X", "count1": 3,
                                    "spacing1": 20}))
# 1H: disjoint body-pattern copies are new bodies of the pattern feature (ids p, p.2), one solid each
check("invariant: pattern copies become one body each",
      [x["id"] for x in state.bodies] == ["b", "p", "p.2"] and all(len(x["shape"].Solids()) == 1 for x in state.bodies),
      str([x["id"] for x in state.bodies]))

state, sts, _, _ = rebuild(project(bx("bx", [40, 2, 10], [0, 0, 0]),
                                   {"id": "fl", "type": "fillet", "radius": 1.5,
                                    "edges": {"selector": ">Z", "body": "bx"}}))
check("invariant: invalid fillet result errors, body kept",
      sts[1]["status"] == "error" and abs(state.body("bx")["shape"].Volume() - 800) < 1e-6, sts[1].get("message"))

state, sts, _, _ = rebuild(project(bx("a", [10, 10, 10], [0, 0, 0]), bx("j", [4, 4, 4], [3, 3, 3], "join")))
check("tool entry gets affected ids", state.tools.get("j", {}).get("affected") == [], str(state.tools.get("j")))
state, sts, _, _ = rebuild(project(bx("a", [10, 10, 10], [0, 0, 0]), bx("j", [4, 4, 4], [8, 3, 3], "join")))
check("tool entry affected = joined body", state.tools["j"].get("affected") == ["a"], str(state.tools.get("j")))

print(f"\n{len(FAILS)} failed" if FAILS else "\nall F1 checks passed")
sys.exit(1 if FAILS else 0)
