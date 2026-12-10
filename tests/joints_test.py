"""Stage 5A joints (cad/assembly/joints.py): payload keys, client motion data, joint edits never rebuild features,
joint_origin timeline feature, placed export, driven components count as placed, origin frames.

    .venv/Scripts/python tests/joints_test.py
Exit code 0 when every check passes.
"""
import copy
import json
import os
import sys
import tempfile

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from cad import model, service  # noqa: E402
from cad.assembly import joints  # noqa: E402
from cad.core import assembly  # noqa: E402

FAILS = []
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def check(name, cond, got=None):
    print(("ok    " if cond else "FAIL  ") + name + ("" if got is None else f"   [{json.dumps(got, default=str)[:300]}]"))
    if not cond:
        FAILS.append(name)


def load(name):
    with open(os.path.join(ROOT, "tests", "regress", name), encoding="utf-8") as fh:
        p = json.load(fh)
    p.pop("expect", None)
    return p


def M16(a):
    return np.asarray(a, float).reshape(4, 4)


# --- frames / motion helpers
F = joints.frame([1, 2, 3], [0, 0, 1])
check("frame default X = world X", np.allclose(F[:3, 0], [1, 0, 0]) and np.allclose(F[:3, 3], [1, 2, 3]))
F = joints.frame([0, 0, 0], [1, 0, 0])
check("frame Z along X: X from world Y", np.allclose(F[:3, 0], [0, 1, 0]) and np.allclose(F[:3, 1], np.cross([1, 0, 0], [0, 1, 0])))
check("canonical sign", np.allclose(joints.canonical([0, -1, 0]), [0, 1, 0]) and np.allclose(joints.canonical([-1, 0, 0]), [1, 0, 0]))
check("dof per type", [len(joints.dof_of({"type": t})) for t in joints.TYPES] == [0, 1, 1, 2, 2, 3, 3])
m = joints.motion({"type": "revolute"}, {"rot": 90})
check("revolute motion about Z", np.allclose(m[:3, :3] @ [1, 0, 0], [0, 1, 0]))
m = joints.motion({"type": "slider", "axis": "x"}, {"slide": 4})
check("slider along the chosen axis", np.allclose(m[:3, 3], [4, 0, 0]))

# --- payload of the hinge project
p = load("joints_hinge_box_lid.cadproj.json")
pl = service.build_payload(copy.deepcopy(p))
js = {j["id"]: j for j in pl.get("joints", [])}
check("payload lists the joints", set(js) == {"j1", "j2"}, list(js))
j1 = js["j1"]
check("j1 ok, moves the lid", j1["status"] == "ok" and j1["child"] == "c2" and j1["moves"] == ["c2"], {k: j1.get(k) for k in ("status", "child", "moves")})
check("j1 dof = one rotation about X", j1["dof"] == [{"key": "rot", "kind": "rot", "axis": [1.0, 0.0, 0.0]}], j1["dof"])
# client motion: child placement = pre . motion(q) . post
q = {"rot": 90}
got = M16(j1["pre"]) @ joints.motion({"type": "revolute", "axis": "x"}, q) @ M16(j1["post"])
check("pre . motion . post = placement", np.allclose(got, M16(pl["placements"]["c2"])), pl["placements"]["c2"])
got0 = M16(j1["pre"]) @ joints.motion({"type": "revolute", "axis": "x"}, {"rot": 0}) @ M16(j1["post"])
check("motion data drives the lid closed at 0", np.allclose(got0[:3, 3], [0, 0, 20]) and np.allclose(got0[:3, :3], np.eye(3)))
fr = M16(j1["frame"])
check("joint frame on the hinge edge", np.allclose(fr[:3, 3], [20, 0, 20]), fr[:3, 3].tolist())

# --- joint edits never rebuild features (cache hits only)
calls = {"n": 0}
orig = model.HANDLERS["box"]


def counting(*a, **k):
    calls["n"] += 1
    return orig(*a, **k)


model.HANDLERS["box"] = counting
try:
    p2 = copy.deepcopy(p)
    service.build_payload(copy.deepcopy(p2))
    calls["n"] = 0
    p2["joints"][0]["value"]["rot"] = "45"
    p2["joints"][0]["angle"] = "5"
    p2["joints"][1]["value"]["slide"] = "7"
    p2["joints"][0]["flip"] = True
    p2["components"]["c2"]["position"] = {"t": [1, 2, 3]}
    pl2 = service.build_payload(copy.deepcopy(p2))
    check("changing joint values / alignment rebuilds no feature", calls["n"] == 0, calls["n"])
    check("... but the placement changed", not np.allclose(pl2["placements"]["c2"], pl["placements"]["c2"]))
    p2["joints"][0]["suppressed"] = True
    calls["n"] = 0
    pl3 = service.build_payload(copy.deepcopy(p2))
    check("suppressing a joint rebuilds no feature (component already placed)", calls["n"] == 0, calls["n"])
    check("suppressed joint: lid at its captured position", np.allclose(M16(pl3["placements"]["c2"])[:3, 3], [1, 2, 3]))
finally:
    model.HANDLERS["box"] = orig

# --- jointed components count as placed (cross-component rule, cache salt)
asm = assembly.Assembly(p, {})
check("jointed components are placed", {"c2", "c3"} <= asm.placed and "c1" not in asm.placed, sorted(asm.placed))
check("driven_components", joints.driven_components(p) == {"c2", "c3"})

# --- export / interference use the joint placements
with tempfile.TemporaryDirectory() as td:
    out = os.path.join(td, "x.stl")
    state, _st, values, _pe = model.rebuild(copy.deepcopy(p))
    placed = dict((b["id"], sh) for b, sh in service.placed_bodies(p, state, values))
    bb = placed["b2"].BoundingBox()
    check("placed export shape of the lid is upright", abs(bb.zmax - 50) < 1e-6 and abs(bb.ymin + 3) < 1e-6, [bb.ymin, bb.zmax])

# --- joint_origin timeline feature
jp = {"format": "cadproj", "version": 1, "name": "jo", "units": "mm", "material": "PLA", "parameters": {"H": {"expr": "10"}},
      "features": [
          {"id": "b1", "type": "box", "size": [20, 20, "H"], "position": [0, 0, 0], "centered": True, "operation": "new", "component": "c1"},
          {"id": "jo1", "type": "joint_origin", "component": "c1", "origin": {"kind": "face_center", "tag": "b1/top", "p": [0, 0, 10], "n": [0, 0, 1], "t": "plane"},
           "offset": [5, 0, 0], "angle": "0"},
          {"id": "b2", "type": "box", "size": [4, 4, 4], "position": [0, 0, 0], "centered": True, "operation": "new", "component": "c2"}],
      "components": {"c1": {"name": "A", "bodies": ["b1"], "grounded": True}, "c2": {"name": "B", "bodies": ["b2"]}},
      "joints": [{"id": "j1", "type": "rigid", "a": {"component": "c2", "origin": {"kind": "face_center", "tag": "b2/bottom", "p": [0, 0, 0], "n": [0, 0, -1], "t": "plane"}},
                  "b": {"component": "c1", "origin": {"kind": "joint_origin", "id": "jo1"}}}],
      "bodies": {}, "rollback": None}
pl = service.build_payload(copy.deepcopy(jp))
st = {s["id"]: s for s in pl["features"]}
check("joint_origin feature ok", st["jo1"]["status"] == "ok", st["jo1"])
check("payload jointOrigins", "jo1" in pl.get("jointOrigins", {}) and np.allclose(M16(pl["jointOrigins"]["jo1"]["frame"])[:3, 3], [5, 0, 10]))
check("joint on a joint_origin feature", np.allclose(M16(pl["placements"]["c2"])[:3, 3], [5, 0, 10]), pl["placements"]["c2"])
jp2 = copy.deepcopy(jp)
jp2["parameters"]["H"]["expr"] = "16"
pl = service.build_payload(jp2)
check("joint_origin follows the face (H = 16)", np.allclose(M16(pl["placements"]["c2"])[:3, 3], [5, 0, 16]), pl["placements"]["c2"])
jp3 = copy.deepcopy(jp)
jp3["features"][1]["origin"]["tag"] = "zz/top"
jp3["features"][1]["origin"]["p"] = [99, 99, 99]
pl = service.build_payload(jp3)
st = {s["id"]: s for s in pl["features"]}
check("joint_origin with a lost face errors", st["jo1"]["status"] == "error" and "Joint origin" in st["jo1"]["message"], st["jo1"])
check("... and the joint naming it errors", pl["joints"][0]["status"] == "error" and "joint origin 'jo1' not found" in pl["joints"][0]["message"], pl["joints"][0])

# --- origin kinds on a box: vertex with face, face_center of a cylinder, xRef / zFlip
vp = load("joints_pin_in_hole.cadproj.json")
state, _st, values, _pe = model.rebuild(copy.deepcopy(vp))
bodies = [state.body("pin")]
Fv = joints.resolve_origin({"kind": "face_center", "face": {"tag": "pin/side", "p": [3, 0, 10], "n": [1, 0, 0], "t": "cylinder"}}, bodies)
check("cylinder face: origin on the axis, Z along it", np.allclose(Fv[:3, 3], [0, 0, 10]) and np.allclose(Fv[:3, 2], [0, 0, 1]), Fv[:3, 3].tolist())
Fz = joints.resolve_origin({"kind": "face_center", "tag": "pin/top", "p": [0, 0, 20], "n": [0, 0, 1], "t": "plane", "zFlip": True}, bodies)
check("zFlip reverses Z", np.allclose(Fz[:3, 2], [0, 0, -1]))
bp = [state.body("pl")]
Fvx = joints.resolve_origin({"kind": "vertex", "p": [20, 20, 10], "face": {"tag": "pl/top", "p": [0, 0, 10], "n": [0, 0, 1], "t": "plane"}}, bp)
check("vertex of a face", np.allclose(Fvx[:3, 3], [20, 20, 10]) and np.allclose(Fvx[:3, 2], [0, 0, 1]))
Fx = joints.resolve_origin({"kind": "point", "p": [0, 0, 0], "xRef": [0, 1, 0]}, bp)
check("xRef direction", np.allclose(Fx[:3, 0], [0, 1, 0]))
try:
    joints.resolve_origin({"kind": "circle_center", "edge": {"ft": ["pl/top", "pl/front"], "m": [0, -20, 10], "t": "line"}}, bp)
    check("circle_center on a straight edge errors", False)
except joints.JointError as exc:
    check("circle_center on a straight edge errors", "not a circle" in str(exc), str(exc))

# --- files without joints: no joint keys
pl = service.build_payload(copy.deepcopy(load("asm_two_components_moved.cadproj.json")))
check("no joints: no joint payload keys", "joints" not in pl and "rigidGroups" not in pl and "jointOrigins" not in pl)

print()
print("FAILED: " + ", ".join(FAILS) if FAILS else "all joint checks passed")
sys.exit(1 if FAILS else 0)
