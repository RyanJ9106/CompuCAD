"""Robust references v1 (cad/core/refs.py): checks the regression corpus cannot express.

    .venv/Scripts/python tests/refs_test.py

- lost reference indices reach the feature status (`st["lost"]`) for warnings and errors
- edge_info: line direction, adjacent face normals and convexity
- the UI signature of a face / edge resolves back to the same face / edge
"""
from __future__ import annotations

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import cadquery as cq  # noqa: E402

from cad.model import rebuild  # noqa: E402
from cad.core.refs import resolve_edges, resolve_faces  # noqa: E402
from cad.tessellate import mesh_shape  # noqa: E402

FAILS = []


def check(cond, msg):
    print(("ok    " if cond else "FAIL  ") + msg)
    if not cond:
        FAILS.append(msg)


def status(project, fid):
    _state, sts, _, _ = rebuild(project)
    return next(s for s in sts if s["id"] == fid)


def box_project(*features, L=40):
    return {"parameters": {"L": {"expr": str(L)}}, "features": [
        {"id": "b1", "type": "box", "size": ["L", 30, 10], "position": [0, 0, 0], "centered": False, "operation": "new"},
        *features]}


# --- lost indices in the feature status
st = status(box_project({"id": "fl", "type": "fillet", "radius": 1, "edges": {"items": [
    {"m": [20, 0, 10], "t": "line"}, {"m": [500, 500, 500], "t": "line"}, {"m": [20, 30, 0], "t": "line"}]}}), "fl")
check(st["status"] == "warning" and st.get("lost") == {"edges": [1]}, f"edge item 2 of 3 lost -> warning, lost={st.get('lost')}")
check("item 2 of 3" in st.get("message", ""), f"warning names the item: {st.get('message')!r}")

st = status(box_project({"id": "fl", "type": "fillet", "radius": 1, "edges": {"items": [{"m": [500, 0, 0], "t": "line"}]}}), "fl")
check(st["status"] == "error" and st.get("lost") == {"edges": [0]}, f"all edge items lost -> error, lost={st.get('lost')}")

st = status(box_project({"id": "pp", "type": "press_pull", "distance": 2, "faces": {"items": [
    {"p": [20, 15, 10], "n": [0, 0, 1]}, {"p": [20, 15, 99], "n": [0, 0, 1]}]}}), "pp")
check(st["status"] == "error" and st.get("lost") == {"faces": [1]} and "Face reference lost" in st["message"],
      f"face item 2 lost -> error, lost={st.get('lost')} msg={st.get('message')!r}")

st = status(box_project({"id": "sk", "type": "sketch", "plane": {"ref": "face", "point": [20, 15, 50], "normal": [0, 0, 1]},
                         "points": {}, "entities": [], "constraints": []}), "sk")
check(st["status"] == "error" and st.get("lost") == {"plane": [0]}, f"sketch on a lost face -> error, lost={st.get('lost')}")

st = status(box_project({"id": "sk", "type": "sketch", "plane": {"ref": "face", "point": [20, 15, 10], "normal": [0, 0, 1]},
                         "points": {}, "entities": [], "constraints": []}), "sk")
check(st["status"] == "ok" and "lost" not in st, "sketch on an existing face -> ok, no lost key")

# a later feature must not inherit an earlier feature's lost list
p = box_project({"id": "fl", "type": "fillet", "radius": 1, "edges": {"items": [{"m": [20, 0, 10], "t": "line"}, {"m": [500, 0, 0], "t": "line"}]}},
                {"id": "b2", "type": "box", "size": [5, 5, 5], "position": [100, 0, 0], "operation": "new"})
check("lost" not in status(p, "b2"), "lost indices do not leak into the next feature")

# --- edge_info signature
L = cq.Workplane().polyline([(0, 0), (40, 0), (40, 5), (5, 5), (5, 30), (0, 30)]).close().extrude(20).val()
mesh = mesh_shape(L)
vert = {tuple(round(v, 3) for v in e["m"][:2]): e for e in mesh["edges"] if e["t"] == "line" and abs(e["dir"][2]) > 0.99}
check(vert[(5.0, 5.0)]["convex"] is False, "inner corner of an L is concave")
check(all(e["convex"] is True for k, e in vert.items() if k != (5.0, 5.0)), "outer corners of an L are convex")
check(all("f1" in e and "f2" in e for e in vert.values()), "line edges carry both adjacent face normals")

# --- UI signatures resolve back to the picked face / edge
class _St:  # minimal state for resolve_*
    def __init__(self, shapes):
        self.bodies = [{"id": k, "name": k, "shape": s} for k, s in shapes.items()]
        self.warnings = []

    def body(self, bid):
        return next(b for b in self.bodies if b["id"] == bid)


pocket = cq.Workplane().box(40, 40, 10).faces(">Z").workplane().rect(20, 20).cutBlind(-5).edges("|Z").fillet(1).val()
s = _St({"p": pocket})
m = mesh_shape(pocket)
bad = 0
for i, e in enumerate(m["edges"]):
    it = {k: e[k] for k in ("m", "t", "len", "dir", "r", "f1", "f2", "convex") if k in e}
    it["body"] = "p"
    try:
        got = resolve_edges(s, {"items": [it]})["p"][0]
    except Exception:  # noqa: BLE001
        bad += 1
        continue
    from cad.tessellate import edge_info
    gi = edge_info(got.wrapped)
    if max(abs(a - b) for a, b in zip(gi["m"], e["m"])) > 1e-6:
        bad += 1
check(bad == 0 and s.warnings == [], f"every edge signature of a filleted pocket resolves to itself ({bad} wrong)")
bad = 0
for i, f in enumerate(m["faces"]):
    it = {"p": f["p"], "n": f.get("n"), "t": f["t"], "a": f["a"], "body": "p"}
    if f.get("r") is not None:
        it.update(r=f["r"], axis=f["axis"])
    it = {k: v for k, v in it.items() if v is not None}
    try:
        got = resolve_faces(s, {"items": [it]})["p"][0]
    except Exception as exc:  # noqa: BLE001
        print("   face", i, f["t"], exc)
        bad += 1
        continue
    from cad.tessellate import face_info
    if max(abs(a - b) for a, b in zip(face_info(got.wrapped)["p"], f["p"])) > 1e-3:
        bad += 1
check(bad == 0, f"every face signature of a filleted pocket resolves to itself ({bad} wrong)")

print()
print("FAILED: " + "; ".join(FAILS) if FAILS else "all refs checks passed")
sys.exit(1 if FAILS else 0)
