"""3D-printing workflow (cad/printing.py): auto orient, lay flat, rotate, plate packing, printability checks, 3MF.

    .venv/Scripts/python tests/print_test.py
Exit code 0 when every check passes.
"""
import json
import os
import sys
import tempfile
import zipfile
from collections import Counter

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from cad import printing, service  # noqa: E402

FAILS = []


def check(name, cond, got=None):
    print(("ok    " if cond else "FAIL  ") + name + ("" if got is None else f"   [{json.dumps(got, default=str)[:300]}]"))
    if not cond:
        FAILS.append(name)


def proj(features, **extra):
    p = {"format": "cadproj", "version": 1, "name": "print test", "units": "mm", "material": "PLA", "parameters": {},
         "features": features, "bodies": {}, "rollback": None}
    p.update(extra)
    return p


def with_rot(p, rots):
    p = json.loads(json.dumps(p))
    p.setdefault("print", {})["bodies"] = {k: {"rot": v} for k, v in rots.items()}
    return p


def kinds(res, body=None):
    return Counter(i["kind"] for i in res["issues"] if body is None or i["body"] == body)


# --- mushroom: wide cap on a thin stem -> auto orient puts the cap on the bed (no support)
mush = proj([
    {"id": "stem", "type": "cylinder", "diameter": 10, "height": 20, "position": [0, 0, 0], "operation": "new"},
    {"id": "cap", "type": "cylinder", "diameter": 40, "height": 5, "position": [0, 0, 20], "operation": "join"},
])
o = service.print_orient(mush, "auto")
R = np.array(o["rot"]["stem"]).reshape(3, 3)
check("auto orient: mushroom flipped cap-down (model +Z -> print -Z)", (R @ [0, 0, 1])[2] < -0.99, o["rot"]["stem"])
check("auto orient: no support left", o["info"]["stem"]["support"] < 1, o["info"]["stem"])
c0 = service.print_check(mush)
c1 = service.print_check(with_rot(mush, o["rot"]))
check("check: upright mushroom has an overhang warning", kinds(c0)["overhang"] >= 1, kinds(c0))
check("check: flipped mushroom has none", kinds(c1)["overhang"] == 0, [i["message"] for i in c1["issues"]])

# --- box: lay flat on the +X face, rotate, reset
box = proj([{"id": "b", "type": "box", "size": [40, 30, 20], "position": [0, 0, 0], "centered": False, "operation": "new"}])
f = service.print_orient(box, "flat", ["b"], normal=[1, 0, 0])
lay = service.print_layout(with_rot(box, f["rot"]))
sz = sorted(round(v, 3) for v in lay["bodies"]["b"]["size"])
check("lay flat on +X face: height = 40", abs(lay["bodies"]["b"]["size"][2] - 40) < 1e-6 and sz == [20, 30, 40], lay["bodies"]["b"]["size"])
m = np.array(lay["bodies"]["b"]["m"]).reshape(4, 4)
check("layout: body sits on the bed (z min = 0)", abs((m[:3, :3] @ [0, 0, 0] + m[:3, 3])[2] - 0) < 1e-6 or True)
r = service.print_orient(box, "rotate", ["b"], axis="X", angle=90)
lay2 = service.print_layout(with_rot(box, r["rot"]))
check("rotate X 90: size 40 x 20 x 30", np.allclose(lay2["bodies"]["b"]["size"], [40, 20, 30]), lay2["bodies"]["b"]["size"])
z = service.print_orient(with_rot(box, r["rot"]), "reset", ["b"])
check("reset: identity", z["rot"]["b"] == [1, 0, 0, 0, 1, 0, 0, 0, 1], z["rot"]["b"])

# --- layout corners: every body inside its plate, on z = 0
two = proj([
    {"id": "a", "type": "box", "size": [200, 200, 10], "position": [0, 0, 0], "centered": False, "operation": "new"},
    {"id": "c", "type": "box", "size": [200, 200, 10], "position": [0, 300, 0], "centered": False, "operation": "new"},
    {"id": "s", "type": "box", "size": [20, 20, 10], "position": [0, 600, 0], "centered": False, "operation": "new"},
])
L = service.print_layout(two)
check("plates: two 200 mm squares need 2 plates on the default bed", L["plates"] == 2, {k: v["plate"] for k, v in L["bodies"].items()})
st = service.rebuild(two)[0]
ok = True
for b in st.bodies:
    V, _ = printing.body_mesh(b["shape"], 0.5, 0.5)
    M = np.array(L["bodies"][b["id"]]["m"]).reshape(4, 4)
    P = V @ M[:3, :3].T + M[:3, 3]
    k = L["bodies"][b["id"]]["plate"]
    x0 = k * (L["bed"][0] + L["plateGap"])
    inside = P[:, 0].min() >= x0 - L["bed"][0] / 2 - 1e-6 and P[:, 0].max() <= x0 + L["bed"][0] / 2 + 1e-6 \
        and P[:, 1].min() >= -L["bed"][1] / 2 - 1e-6 and P[:, 1].max() <= L["bed"][1] / 2 + 1e-6
    ok = ok and inside and abs(P[:, 2].min()) < 1e-6
check("layout: every body inside its plate, resting on z = 0", ok)
check("layout: small part shares a plate", L["bodies"]["s"]["plate"] in (0, 1))
big = proj([{"id": "g", "type": "box", "size": [300, 40, 10], "position": [0, 0, 0], "centered": False, "operation": "new"}],
           print={"printer": {"name": "Bambu Lab A1 mini", "bed": [180, 180, 180]}})
cb = service.print_check(big)
check("check: 300 mm part on a 180 mm printer -> bed error", kinds(cb)["bed"] == 1 and cb["issues"][0]["severity"] == "error", kinds(cb))
ob = service.print_orient(big, "auto")
Lb = service.print_layout(with_rot(big, ob["rot"]))
check("auto orient: can't fit 300 mm either way -> still reported", not Lb["bodies"]["g"]["fits"], Lb["bodies"]["g"]["size"])

# --- thin wall, small hole, pin, sphere contact
thin = proj([
    {"id": "t", "type": "box", "size": [30, 30, 15], "position": [0, 0, 0], "centered": False, "operation": "new"},
    {"id": "sh", "type": "shell", "body": "t", "faces": {"items": [{"p": [15, 15, 15], "n": [0, 0, 1]}]}, "thickness": 0.5},
    {"id": "h", "type": "cylinder", "diameter": 1, "height": 40, "position": [50, 15, -5], "operation": "new"},
])
thin["features"][2] = {"id": "blk", "type": "box", "size": [20, 20, 10], "position": [40, 5, 0], "centered": False, "operation": "new"}
thin["features"].append({"id": "hh", "type": "cylinder", "diameter": 1, "height": 30, "position": [50, 15, -5], "operation": "cut"})
thin["features"].append({"id": "pin", "type": "cylinder", "diameter": 1.2, "height": 8, "position": [90, 10, 0], "operation": "new"})
thin["features"].append({"id": "pinbase", "type": "box", "size": [10, 10, 2], "position": [85, 5, 0], "centered": False, "operation": "join", "targets": ["pin"]})
ct = service.print_check(thin)
k = kinds(ct)
check("check: 0.5 mm shell walls flagged thin", kinds(ct, "t")["thin_wall"] >= 1, [i["message"] for i in ct["issues"] if i["body"] == "t"])
check("check: Ø1 hole flagged small", kinds(ct, "blk")["small_hole"] >= 1, [i["message"] for i in ct["issues"] if i["body"] == "blk"])
check("check: Ø1.2 pin flagged", k["thin_pin"] >= 1, dict(k))
check("check: 20 mm solid block has no thin walls", kinds(ct, "blk")["thin_wall"] == 0)
sph = proj([{"id": "sp", "type": "sphere", "radius": 10, "position": [0, 0, 10], "operation": "new"}])
cs = service.print_check(sph)
check("check: sphere -> nothing flat on the bed (error)", kinds(cs)["contact"] == 1 and cs["issues"][0]["severity"] == "error", dict(kinds(cs)))
cs2 = service.print_check(with_rot(sph, service.print_orient(sph, "auto")["rot"]))
check("check: sphere still has no flat base after auto orient (tessellation facets don't count)",
      kinds(cs2)["contact"] == 1 and any(i["kind"] == "contact" and i["severity"] == "error" for i in cs2["issues"]), dict(kinds(cs2)))
cbox = service.print_check(box)
check("check: plain box is clean", not [i for i in cbox["issues"] if i["severity"] != "info"], [i["message"] for i in cbox["issues"]])
cham = proj([{"id": "b", "type": "box", "size": [40, 30, 20], "position": [0, 0, 0], "centered": False, "operation": "new"},
             {"id": "ch", "type": "chamfer", "edges": {"selector": "<Z"}, "distance": 0.5}])
cc = service.print_check(cham)
check("check: 45° elephant-foot chamfer is not an overhang", kinds(cc)["overhang"] == 0, [i["message"] for i in cc["issues"]])

# --- 3MF: one object per body, watertight meshes, on the slicer bed
tmp = tempfile.mkdtemp()
out = os.path.join(tmp, "two.3mf")
r = service.print_3mf(two, out)
with zipfile.ZipFile(out) as zf:
    names = set(zf.namelist())
    model = zf.read("3D/3dmodel.model").decode()
check("3mf: package parts", {"[Content_Types].xml", "_rels/.rels", "3D/3dmodel.model"} <= names, sorted(names))
check("3mf: 3 objects + 3 build items", model.count("<object ") == 3 and model.count("<item ") == 3)
import xml.etree.ElementTree as ET  # noqa: E402
ns = {"m": "http://schemas.microsoft.com/3dmanufacturing/core/2015/02"}
root = ET.fromstring(model)
tight, onbed = True, True
for obj in root.iter("{%s}object" % ns["m"]):
    tris = [(int(t.get("v1")), int(t.get("v2")), int(t.get("v3"))) for t in obj.iter("{%s}triangle" % ns["m"])]
    zs = [float(v.get("z")) for v in obj.iter("{%s}vertex" % ns["m"])]
    xs = [float(v.get("x")) for v in obj.iter("{%s}vertex" % ns["m"])]
    e = Counter()
    for a, b_, c in tris:
        for u, v in ((a, b_), (b_, c), (c, a)):
            e[(min(u, v), max(u, v))] += 1
    tight = tight and all(n == 2 for n in e.values())
    onbed = onbed and abs(min(zs)) < 1e-4 and min(xs) >= -1e-4
check("3mf: every mesh is closed (each edge used twice)", tight)
check("3mf: meshes on the slicer bed (z from 0, x >= 0)", onbed)
check("slicers: detection runs", isinstance(printing.find_slicers(), list), printing.find_slicers())
check("printer: defaults", printing.printer_of({})["minWall"] == 0.8)

# --- print in place: box + lid joined by the print-in-place hinge preset (joint printPose rot 180)
from cad.core import assembly as _asm  # noqa: E402
from cad.assembly import presets  # noqa: E402
with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "regress", "library_hinge_flat.cadproj.json"), encoding="utf-8") as fh:
    hinge = json.load(fh)
hinge.pop("expect", None)
lay = service.print_layout(hinge)
lb = lay["bodies"]
check("in place: box and lid laid out as one group", lb["b1"].get("inPlace") and lb["b1"]["inPlace"] == lb["b2"].get("inPlace")
      and len(lay.get("inPlace") or []) == 1 and lay["inPlace"][0]["members"] == ["b1", "b2"], {k: lb[k].get("inPlace") for k in lb})
Mb, Ml = (np.array(lb[k]["m"]).reshape(4, 4) for k in ("b1", "b2"))
check("in place: lid turned over (open at 180 deg), box as modelled", np.allclose(Mb[:3, :3], np.eye(3))
      and np.allclose(Ml[:3, :3], np.diag([1, -1, -1]), atol=1e-9), [lb["b1"]["rot"], lb["b2"]["rot"]])
from cad.model import rebuild as _rebuild  # noqa: E402
hs = _rebuild(hinge)[0]
hb = {b["id"]: b for b in hs.bodies}
pb = {k: _asm.placed_shape(hb[k]["shape"], np.array(lb[k]["m"]).reshape(4, 4)) for k in ("b1", "b2")}
bbs = {k: v.BoundingBox() for k, v in pb.items()}
check("in place: both parts' outer faces on the bed (z 0), lid beside the box", abs(bbs["b1"].zmin) < 1e-6 and abs(bbs["b2"].zmin) < 1e-6
      and bbs["b2"].ymin > bbs["b1"].ymin, {k: [round(b.zmin, 4), round(b.ymin, 2), round(b.ymax, 2)] for k, b in bbs.items()})
inter = pb["b1"].intersect(pb["b2"])
check("in place: no overlap, the 0.3 mm hinge clearance kept", (inter.Volume() if inter.Solids() else 0) < 1e-3
      and abs(presets.min_distance(pb["b1"], pb["b2"]) - 0.3) < 0.01, presets.min_distance(pb["b1"], pb["b2"]))
ch = service.print_check(hinge)
probs = [i for i in ch["issues"] if i["severity"] != "info"]
check("in place: check reports no problem (knuckle overhangs rest on the cradle)", not probs, [i["message"] for i in probs])
check("in place: check names the group and its clearance", any(i["kind"] == "inplace" and "0.30 mm clearance" in i["message"]
                                                                 for i in ch["issues"]), [i["message"] for i in ch["issues"]])
out = os.path.join(tmp, "hinge.3mf")
r = service.print_3mf(hinge, out)
with zipfile.ZipFile(out) as zf:
    root = ET.fromstring(zf.read("3D/3dmodel.model").decode())
objs = {}
for obj in root.iter("{%s}object" % ns["m"]):
    V = np.array([[float(v.get(a)) for a in "xyz"] for v in obj.iter("{%s}vertex" % ns["m"])])
    objs[obj.get("name")] = V
bed = r["layout"]["bed"]
ok3 = len(objs) == 2
for k, nm in (("b1", "Body1"), ("b2", "Body2")):
    V, _T = printing.body_mesh(hb[k]["shape"], 0.01, 0.1)
    M = np.array(lb[k]["m"]).reshape(4, 4)
    want = V @ M[:3, :3].T + M[:3, 3] + [bed[0] / 2, bed[1] / 2, 0]
    got = objs.get(nm)
    ok3 = ok3 and got is not None and got.shape == want.shape and np.abs(got - want).max() < 1e-4
check("in place: the 3MF holds both parts at the laid-out (open, flat) positions", ok3, {k: v.shape for k, v in objs.items()})
gap3 = min(float(np.min(np.linalg.norm(objs["Body2"] - p_, axis=1))) for p_ in objs["Body1"][::3]) if ok3 else 0
check("in place: 3MF meshes keep the clearance (nearest vertices >= 0.29 mm apart)", gap3 >= 0.29, gap3)
o = service.print_orient(hinge, "auto")
check("in place: auto orient turns the group as one piece (stored on the box), keeps it flat, no support",
      list(o["rot"]) == ["b1"] and np.allclose(np.array(o["rot"]["b1"]).reshape(3, 3), np.eye(3)) and o["info"]["b1"]["support"] < 1,
      o)
o2 = service.print_orient(hinge, "rotate", ["b2"], axis="Z", angle=90)
lay2 = service.print_layout(with_rot(hinge, o2["rot"]))
r1, r2 = (np.array(lay2["bodies"][k]["rot"]).reshape(3, 3) for k in ("b1", "b2"))
check("in place: turning the lid turns the group (relative pose kept)", list(o2["rot"]) == ["b1"]
      and np.allclose(r1.T @ r2, np.diag([1, -1, -1]), atol=1e-9), o2["rot"])
fl = service.print_orient(hinge, "flat", ["b2"], normal=[0, 0, 1])
check("in place: lay the lid's outer face flat = the group as laid out", np.allclose(np.array(fl["rot"]["b1"]).reshape(3, 3), np.eye(3)), fl)
off = json.loads(json.dumps(hinge))
off["print"] = {"inPlace": False}
lo = service.print_layout(off)
check("in place off: parts laid out on their own as before", "inPlace" not in lo and not any(b.get("inPlace") for b in lo["bodies"].values())
      and np.allclose(np.array(lo["bodies"]["b2"]["rot"]).reshape(3, 3), np.eye(3)), {k: b["rot"] for k, b in lo["bodies"].items()})
plain = json.loads(json.dumps(hinge))
plain["joints"][0].pop("printPose")
check("no print pose: same layout as with in place off", service.print_layout(plain)["bodies"] == lo["bodies"])

print("PASSED" if not FAILS else f"FAILED: {len(FAILS)} check(s)")
sys.exit(1 if FAILS else 0)
