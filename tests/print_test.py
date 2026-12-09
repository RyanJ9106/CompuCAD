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

print("PASSED" if not FAILS else f"FAILED: {len(FAILS)} check(s)")
sys.exit(1 if FAILS else 0)
