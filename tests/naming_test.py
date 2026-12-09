"""Stage 3 / 3.0 persistent face names (cad/core/naming.py): checks the regression corpus cannot express.

    .venv/Scripts/python tests/naming_test.py

- the viewer payload carries face tags (faces[i].tag) and edge face-name pairs (edges[i].ft)
- every face / edge item built the way selection.js builds it resolves back to the same face / edge
- a reference found by name after its geometry moved is reported in the status (`refound` + `info`)
- names survive the per-feature rebuild cache, merged faces keep both names, copies get @ suffixes
- an edge whose two named faces no longer touch is lost ("removed"), not re-bound
- naming switched off (FORGE_NAMING=0) gives the same geometry for legacy (untagged) references
"""
from __future__ import annotations

import copy
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import numpy as np  # noqa: E402

from cad import model, service  # noqa: E402
from cad.core import naming  # noqa: E402
from cad.core.refs import _point_dist, resolve_edges, resolve_faces  # noqa: E402
from cad.model import rebuild  # noqa: E402

FAILS = []


def check(cond, msg):
    print(("ok    " if cond else "FAIL  ") + msg)
    if not cond:
        FAILS.append(msg)


def box(fid, size, pos=(0, 0, 0), centered=True, op="new"):
    return {"id": fid, "type": "box", "size": list(size), "position": list(pos), "centered": centered, "operation": op}


def status(sts, fid):
    return next(s for s in sts if s["id"] == fid)


def part():
    """Box with a pocket (extrude cut of a sketch rectangle) and a filleted corner."""
    return {"parameters": {"H": {"expr": "10"}}, "features": [
        box("b1", [40, 30, "H"]),
        {"id": "sk", "type": "sketch", "plane": {"ref": "XY", "offset": "H"},
         "points": {"a": [-5, -5], "b": [5, -5], "c": [5, 5], "d": [-5, 5]},
         "entities": [{"id": "l1", "type": "line", "p1": "a", "p2": "b"}, {"id": "l2", "type": "line", "p1": "b", "p2": "c"},
                      {"id": "l3", "type": "line", "p1": "c", "p2": "d"}, {"id": "l4", "type": "line", "p1": "d", "p2": "a"}],
         "constraints": []},
        {"id": "pk", "type": "extrude", "sketch": "sk", "profiles": "auto", "distance": 3, "flip": True, "operation": "cut"},
        {"id": "fl", "type": "fillet", "edges": {"items": [{"m": [20, 15, 5], "t": "line"}]}, "radius": 2},
    ]}


# --------------------------------------------------------------------------- payload

proj = part()
pl = service.build_payload(copy.deepcopy(proj))
body = pl["bodies"][0]["mesh"]
tags = [f.get("tag") for f in body["faces"]]
check(all(tags), f"every payload face has a tag ({len(tags)} faces)")
check(len(set(tags)) == len(tags), "face tags are unique within the body")
check("b1/top" in tags and "pk/end" in tags, "box top and pocket floor are named b1/top / pk/end")
check(any(t.startswith("pk/side/l") for t in tags), "pocket walls are named after their sketch lines (pk/side/l*)")
check(any(t.startswith("fl/blend(") for t in tags), "the fillet face is named fl/blend(<neighbours>)")
ft = [e.get("ft") for e in body["edges"]]
check(all(isinstance(x, list) and len(x) == 2 for x in ft), "every payload edge carries the names of its two faces")
check(any(set(x) == {"pk/side/l1", "pk/end"} for x in ft), "the pocket floor edge is [pk/side/l1, pk/end]")

# --------------------------------------------------------------------------- round trip

state, sts, _, _ = rebuild(copy.deepcopy(proj))
b = state.bodies[0]
faces = naming.faces_of(b["shape"])
bad = 0
for i, fi in enumerate(body["faces"]):
    it = {"tag": fi["tag"], "p": fi["p"], "n": fi.get("n", [0, 0, 0]), "t": fi["t"], "a": fi["a"], "body": b["id"]}
    got = resolve_faces(state, {"items": [it]})
    if not got[b["id"]][0].wrapped.IsSame(faces[i]):
        bad += 1
check(bad == 0, f"every face item resolves to its own face by tag ({bad} wrong)")
bad = 0
for e in body["edges"]:
    it = {"ft": e["ft"], "m": e["m"], "t": e["t"], "body": b["id"]}
    for k in ("dir", "len", "f1", "f2", "convex", "r"):
        if e.get(k) is not None:
            it[k] = e[k]
    got = resolve_edges(state, {"items": [it]})
    ed = got[b["id"]][0]
    if _point_dist(e["m"], ed.wrapped) > 1e-6 or abs(ed.Length() - e["len"]) > 1e-6:
        bad += 1
check(bad == 0, f"every edge item resolves to its own edge by face names ({bad} wrong)")

# --------------------------------------------------------------------------- refound status

sh = {"parameters": {"h": {"expr": "20"}}, "features": [
    box("b1", [40, 30, "h"]),
    {"id": "s", "type": "shell", "faces": {"items": [{"tag": "b1/top", "p": [0, 0, 20], "q": [5, 5, 20], "n": [0, 0, 1],
                                                      "t": "plane", "a": 1200, "body": "b1"}]}, "thickness": 2}]}
_s, sts, _, _ = rebuild(copy.deepcopy(sh))
check(status(sts, "s")["status"] == "ok" and "refound" not in status(sts, "s"), "shell at the recorded size: no refound")
sh["parameters"]["h"]["expr"] = "60"
_s, sts, _, _ = rebuild(copy.deepcopy(sh))
st = status(sts, "s")
check(st["status"] == "ok" and st.get("refound") == {"faces": [0]}, f"shell after h=60: refound {st.get('refound')}")
check("by name" in (st.get("info") or ""), f"refound info message: {st.get('info')!r}")

# --------------------------------------------------------------------------- cache

model._CACHE.clear()
s1, _, _, _ = rebuild(copy.deepcopy(proj))
s2, _, _, _ = rebuild(copy.deepcopy(proj))          # every feature from the cache
t1 = naming.body_tags(s1.bodies[0])
t2 = naming.body_tags(s2.bodies[0])
check(t1 is not None and t1 == t2, "tags are identical after a full cache hit")
p3 = copy.deepcopy(proj)
p3["features"][-1]["radius"] = 3                     # only the fillet re-runs
s3, _, _, _ = rebuild(p3)
fam = {t[0] for t in naming.body_tags(s3.bodies[0])}
check({"b1/top", "pk/end", "b1/bottom"} <= fam, "earlier names survive a partial rebuild from the cache")

# --------------------------------------------------------------------------- merged faces / copies

mj = {"parameters": {}, "features": [box("b1", [20, 20, 10]), box("b2", [20, 20, 10], (20, 0, 0), op="join")]}
s, _, _, _ = rebuild(mj)
tt = [t for t in naming.body_tags(s.bodies[0]) if len(t) > 1]
check(any(set(t) >= {"b1/top", "b2/top"} for t in tt), "a face merged by a join keeps both names (b1/top + b2/top)")

mv = {"parameters": {}, "features": [box("b1", [10, 10, 10]),
                                     {"id": "cp", "type": "move", "bodies": ["b1"], "copy": True, "moveType": "translate",
                                      "translate": [30, 0, 0]}]}
s, _, _, _ = rebuild(mv)
names = {b["id"]: {t[0] for t in naming.body_tags(b)} for b in s.bodies}
check("b1/top" in names.get("b1", set()) and "b1/top@cp" in names.get("cp", set()),
      f"a move copy is named with @<feature>: {sorted(names.get('cp', []))[:3]}")

# --------------------------------------------------------------------------- pattern instance position

import json  # noqa: E402

pp = json.load(open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "regress",
                                  "naming_pattern_instance_edge.cadproj.json"), encoding="utf-8"))
pp.pop("expect", None)
pp["parameters"]["s"]["expr"] = "38"
s, sts, _, _ = rebuild(pp)
bl = [f for f, t in zip(naming.faces_of(s.bodies[0]["shape"]), naming.body_tags(s.bodies[0])) if t[0].startswith("f1/")]
xs = [round(float(naming._centroid(f)[0]), 2) for f in bl]
check(len(bl) == 1 and abs(xs[0] - 36) < 0.01, f"the fillet follows pattern instance 2 to x=36 (blend at {xs})")

# --------------------------------------------------------------------------- edge whose faces no longer touch

ed = {"parameters": {}, "features": [box("b1", [20, 20, 10]),
                                     {"id": "f", "type": "fillet", "radius": 1, "edges": {"items": [
                                         {"ft": ["b1/top", "b1/front"], "m": [0, -10, 10], "t": "line"},
                                         {"ft": ["b1/top", "b1/bottom"], "m": [0, 10, 10], "t": "line"}]}}]}
_s, sts, _, _ = rebuild(ed)
st = status(sts, "f")
check(st["status"] == "warning" and st.get("lost") == {"edges": [1]} and "removed" in st.get("message", ""),
      f"ft naming two faces that do not touch -> lost item 2 (removed): {st.get('status')} {st.get('message')!r}")

# --------------------------------------------------------------------------- naming off

legacy = json.load(open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "regress",
                                      "base_fillet_corner_and_circle.cadproj.json"), encoding="utf-8"))
legacy.pop("expect", None)
model._CACHE.clear()
on, _, _, _ = rebuild(copy.deepcopy(legacy))
naming.ENABLED = False
model._CACHE.clear()
try:
    off, _, _, _ = rebuild(copy.deepcopy(legacy))
finally:
    naming.ENABLED = True
    model._CACHE.clear()
vo = sorted(round(b["shape"].Volume(), 4) for b in on.bodies)
vf = sorted(round(b["shape"].Volume(), 4) for b in off.bodies)
check(vo == vf, "legacy references give the same volumes with naming on and off")

print()
if FAILS:
    print(f"{len(FAILS)} FAILED")
    sys.exit(1)
print("all naming checks passed")
