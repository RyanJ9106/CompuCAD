"""Stage 5D: export and print with components (cad/occurrences.py, service.export_bodies, cad/printing.py).

STEP assembly (component names, placements), per-component STL, unchanged export without components,
PRINT layout per occurrence in the parts' own frames and `print.groupBy == "component"`.

    .venv/Scripts/python tests/export_assembly_test.py
Exit code 0 when every check passes.
"""
import copy
import json
import os
import re
import sys
import tempfile
import zipfile

import cadquery as cq
import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from cad import occurrences, printing, service  # noqa: E402

FAILS = []


def check(name, cond, got=None):
    print(("ok    " if cond else "FAIL  ") + name + ("" if got is None else f"   [{json.dumps(got, default=str)[:300]}]"))
    if not cond:
        FAILS.append(name)


def box(i, size, pos=(0, 0, 0)):
    return {"id": i, "type": "box", "size": list(size), "position": list(pos), "centered": True, "operation": "new"}


def proj(features, **extra):
    p = {"format": "cadproj", "version": 1, "name": "asm export", "units": "mm", "material": "PLA", "parameters": {},
         "features": features, "bodies": {"b1": {"name": "Plate", "color": "#c49a6c", "visible": True}}, "rollback": None}
    p.update(extra)
    return p


FEATS = [box("b1", (20, 20, 10)), box("b2", (10, 10, 10)), box("b3", (4, 4, 4))]
COMPS = {"c1": {"name": "Base", "bodies": ["b1"], "grounded": True},
         "c2": {"name": "Block Unit", "bodies": ["b2", "b3"], "position": {"t": [50, 0, 0], "r": [0, 0, 90]}, "color": "#77aaaa"}}
tmp = tempfile.mkdtemp()
asm = proj(copy.deepcopy(FEATS), components=copy.deepcopy(COMPS))
state, _s, values, _e = service.rebuild(asm)

# --- occurrences: one per body, own frame + placement + colour
occs = occurrences.occurrences(asm, state, values)
byid = {o["id"]: o for o in occs}
check("occurrences: one per body", sorted(byid) == ["b1", "b2", "b3"])
check("occurrences: component name / cid / placement", byid["b2"]["comp"] == "Block Unit" and byid["b2"]["cid"] == "c2"
      and np.allclose(byid["b2"]["M"][:3, 3], [50, 0, 0]))
check("occurrences: colour = body colour else component colour", byid["b1"]["color"] == "#c49a6c" and byid["b3"]["color"] == "#77aaaa")
check("occurrences: shape in component frame, placed() applies the placement",
      abs(byid["b2"]["shape"].BoundingBox().xmin + 5) < 1e-6 and abs(occurrences.placed(byid["b2"]).BoundingBox().xmin - 50 + 5) < 1e-6)

# --- STEP assembly
step = os.path.join(tmp, "asm.step")
service.export_bodies(asm, "step", step)
txt = open(step, errors="replace").read()
names = re.findall(r"PRODUCT\('([^']*)'", txt)
check("step: 'Block Unit' and part names present", {"Block Unit", "Base", "Body2", "Body3", "Plate"} <= set(names), names)
back = cq.importers.importStep(step)
sols = back.solids().vals()
check("step: three solids back", len(sols) == 3, len(sols))
want = {}
for o in occs:
    p = occurrences.placed(o)
    want[round(p.Volume(), 3)] = (p.BoundingBox().xmin, p.BoundingBox().xmax, p.BoundingBox().ymin, p.BoundingBox().ymax)
ok = True
for sd in sols:
    bb = sd.BoundingBox()
    w = want.get(round(sd.Volume(), 3))
    ok = ok and w is not None and np.allclose([bb.xmin, bb.xmax, bb.ymin, bb.ymax], w, atol=1e-3)
check("step: re-imported solids sit at the placed positions (volume + bbox)", ok, [round(s.Volume(), 3) for s in sols])
# names through the OCCT document reader
from OCP.IFSelect import IFSelect_RetDone
from OCP.STEPCAFControl import STEPCAFControl_Reader
from OCP.TCollection import TCollection_ExtendedString
from OCP.TDocStd import TDocStd_Document
from OCP.TDF import TDF_LabelSequence
from OCP.XCAFDoc import XCAFDoc_DocumentTool
from OCP.TDataStd import TDataStd_Name
doc = TDocStd_Document(TCollection_ExtendedString("MDTV-XCAF"))
rd = STEPCAFControl_Reader()
rd.SetNameMode(True)
rd.SetColorMode(True)
ok = rd.ReadFile(step) == IFSelect_RetDone and rd.Transfer(doc)
st = XCAFDoc_DocumentTool.ShapeTool_s(doc.Main())
labs = TDF_LabelSequence()
st.GetFreeShapes(labs)
found = []


def walk(lab):
    nm = TDataStd_Name()
    if lab.FindAttribute(TDataStd_Name.GetID_s(), nm):
        found.append(nm.Get().ToExtString())
    kids = TDF_LabelSequence()
    st.GetComponents_s(lab, kids)
    for i in range(1, kids.Length() + 1):
        walk(kids.Value(i))
        ref = type(lab)()
        if st.GetReferredShape_s(kids.Value(i), ref):
            walk(ref)


for i in range(1, labs.Length() + 1):
    walk(labs.Value(i))
check("step: XCAF reader sees the component name", ok and "Block Unit" in found, found)

# --- STL: placed assembly, one per component, separate
stl = os.path.join(tmp, "asm.stl")
w = service.export_bodies(asm, "stl", stl)
m = cq.importers.importShape(cq.exporters.ExportTypes.STL, w[0]) if False else None
check("stl: one placed file", len(w) == 1 and os.path.getsize(w[0]) > 100)
w = service.export_bodies(asm, "stl", stl, split="component")
check("stl: one file per component", sorted(os.path.basename(x) for x in w) == ["asm_Base.stl", "asm_Block Unit.stl"], w)
w = service.export_bodies(asm, "stl", stl, separate=True)
check("stl: separate = one per body", len(w) == 3)
w = service.export_bodies(asm, "3mf", os.path.join(tmp, "asm.3mf"), split="component")
check("3mf: one file per component", len(w) == 2 and all(zipfile.is_zipfile(x) for x in w))


def stl_bbox(path):
    raw = open(path, "rb").read()
    if raw[:5] == b"solid" and b"facet" in raw[:300]:
        a = np.array([[float(v) for v in ln.split()[1:4]] for ln in raw.decode().splitlines() if ln.split()[:1] == ["vertex"]])
    else:   # binary STL: 80 byte header, count, 50 bytes per facet (normal + 3 vertices + attr)
        n = int(np.frombuffer(raw[80:84], "<u4")[0])
        a = np.frombuffer(raw[84:84 + 50 * n], np.dtype([("f", "<f4", 12), ("a", "<u2")]))["f"][:, 3:].reshape(-1, 3)
    return a.min(0), a.max(0)


mn, mx = stl_bbox(os.path.join(tmp, "asm_Block Unit.stl"))
check("stl per component: parts in the component's own frame", mn[0] > -6 and mx[0] < 6, [mn[0], mx[0]])
service.export_bodies(asm, "stl", stl)
mn, mx = stl_bbox(stl)
check("stl assembly: placed (x up to 55)", mx[0] > 54, [mn[0], mx[0]])

# --- no components: same as before (solids, names, bbox)
plain = proj(copy.deepcopy(FEATS))
sp = os.path.join(tmp, "plain.step")
service.export_bodies(plain, "step", sp)
solids = cq.importers.importStep(sp).solids().vals()
check("plain project: STEP is the flat compound of all bodies", len(solids) == 3
      and sorted(round(s.Volume()) for s in solids) == [64, 1000, 4000])
check("plain project: no component names in the STEP", "Block Unit" not in open(sp, errors="replace").read())
w = service.export_bodies(plain, "stl", os.path.join(tmp, "plain.stl"), separate=True)
check("plain project: separate STL names unchanged", sorted(os.path.basename(x) for x in w) == ["plain_Body2.stl", "plain_Body3.stl", "plain_Plate.stl"], w)

# --- print layout: own frames (unplaced), one entry per occurrence
L = service.print_layout(asm)
check("print: one entry per occurrence", sorted(L["bodies"]) == ["b1", "b2", "b3"])
b2 = state.body("b2")["shape"]
M = np.array(L["bodies"]["b2"]["m"]).reshape(4, 4)
check("print: size is the unplaced part (placement rotation ignored)", np.allclose(L["bodies"]["b2"]["size"], [10, 10, 10]))
check("print: no 'component' key without groupBy", "component" not in L["bodies"]["b2"])

# --- group by component
PF = [box("a1", (20, 30, 5)), box("b1", (20, 28, 5)), box("a2", (20, 10, 5)), box("b2", (20, 12, 5)), box("a3", (20, 20, 5))]
PC = {"cA": {"name": "A", "bodies": ["a1", "a2", "a3"]}, "cB": {"name": "B", "bodies": ["b1", "b2"], "position": {"t": [0, 100, 0]}}}
pp = proj(PF, components=PC)
pp["bodies"] = {}
pp["print"] = {"printer": {"bed": [60, 200, 100]}}


def yranges(lay):
    out = {}
    pst = service.rebuild(pp)[0]   # (grouping does not change the geometry)
    for b in pst.bodies:
        cid = {"a1": "cA", "a2": "cA", "a3": "cA", "b1": "cB", "b2": "cB"}[b["id"]]
        e = lay["bodies"][b["id"]]
        M = np.array(e["m"]).reshape(4, 4)
        sz = e["size"]
        # all boxes are axis aligned: position = min corner after translation
        c = M[:3, :3] @ np.array([0, 0, 0]) + M[:3, 3]
        V, _ = printing.body_mesh(b["shape"], 0.5, 0.5)
        P = V @ M[:3, :3].T + M[:3, 3]
        r = out.setdefault((e["plate"], cid), [1e9, -1e9, 1e9, -1e9])
        r[0], r[1] = min(r[0], P[:, 1].min()), max(r[1], P[:, 1].max())
        r[2], r[3] = min(r[2], P[:, 0].min()), max(r[3], P[:, 0].max())
    return out


def overlap(r1, r2):
    return not (r1[1] <= r2[0] + 1e-6 or r2[1] <= r1[0] + 1e-6 or r1[3] <= r2[2] + 1e-6 or r2[3] <= r1[2] + 1e-6)


L0 = service.print_layout(pp)
r0 = yranges(L0)
check("groupBy absent: parts interleave (components share rows)", not (r0[(0, "cA")][1] <= r0[(0, "cB")][0] or r0[(0, "cB")][1] <= r0[(0, "cA")][0]), str(r0))
pg = copy.deepcopy(pp)
pg["print"]["groupBy"] = "component"
L1 = service.print_layout(pg)
r1 = yranges(L1)
check("groupBy component: each component's parts sit apart", not overlap(r1[(0, "cA")], r1[(0, "cB")]), str(r1))
check("groupBy component: entries carry their component", L1["bodies"]["a1"]["component"] == "cA" and L1["bodies"]["b2"]["component"] == "cB")
check("groupBy component: still one plate, all fit", L1["plates"] == 1 and all(e["fits"] for e in L1["bodies"].values()), L1["plates"])
sel = printing.print_occurrences(pg, service.rebuild(pg)[0])
check("print_occurrences: unplaced shapes", all(np.allclose(o["shape"].BoundingBox().xmin, -10) for o in sel))
# print 3MF follows the grouping and still has one object per occurrence
r = service.print_3mf(pg, os.path.join(tmp, "p.3mf"))
with zipfile.ZipFile(r["path"]) as z:
    model = z.read("3D/3dmodel.model").decode()
check("print 3mf: one object per part", model.count("<object ") == 5)


# --- Stage 5C: 3 instances of one component -> 3 STEP children, 3 print entries, shared print rotation
pi = proj([box("b1", (20, 10, 6))], components={
    "c1": {"name": "Screw", "bodies": ["b1"], "position": {"t": [0, 0, 0], "r": [0, 0, 0]}},
    "c2": {"name": "Screw (2)", "instanceOf": "c1", "position": {"t": [30, 0, 0], "r": [0, 0, 0]}},
    "c3": {"name": "Screw (3)", "instanceOf": "c1", "position": {"t": [60, 0, 0], "r": [0, 0, 90]}}})
pi["print"] = {"bodies": {"b1": {"rot": [1, 0, 0, 0, 0, -1, 0, 1, 0]}}}
st_i, _s, v_i, _e = service.rebuild(pi)
oi = occurrences.occurrences(pi, st_i, v_i)
check("instances: 3 occurrences with unique ids", sorted(o["id"] for o in oi) == ["b1", "c2:b1", "c3:b1"], [o["id"] for o in oi])
check("instances: own placements, shared geometry", len({round(o["M"][0, 3]) for o in oi}) == 3 and len({id(o["shape"]) for o in oi}) == 1)
check("instances: print rotation keyed by the original body", {o["body"] for o in oi} == {"b1"})
stepi = os.path.join(tmp, "inst.step")
service.export_bodies(pi, "step", stepi)
back_i = cq.importers.importStep(stepi)
check("instances: STEP has 3 placed solids", len(back_i.solids().vals()) == 3)
names_i = re.findall(r"PRODUCT\('([^']*)'", open(stepi, errors="replace").read())
check("instances: 3 STEP children named after the components", {"Screw", "Screw (2)", "Screw (3)"} <= set(names_i), names_i)
Li = service.print_layout(pi)
check("instances: 3 print entries", sorted(Li["bodies"]) == ["b1", "c2:b1", "c3:b1"], sorted(Li["bodies"]))
check("instances: same print orientation (equal footprint)", len({tuple(round(x, 3) for x in e["size"]) for e in Li["bodies"].values()}) == 1,
      [e["size"] for e in Li["bodies"].values()])
o3 = service.print_orient(pi, "reset", bodies=["c3:b1"])
check("instances: orient through an instance writes the original's rotation", list(o3["rot"]) == ["b1"], list(o3["rot"]))
r3 = service.print_3mf(pi, os.path.join(tmp, "i.3mf"))
with zipfile.ZipFile(r3["path"]) as z:
    check("instances: 3mf has 3 objects", z.read("3D/3dmodel.model").decode().count("<object ") == 3)

# --- a component and a body with the same name (a "Lid" component holding a body "Lid"): STEP export used to fail
dup = proj(copy.deepcopy(FEATS), components={"c1": {"name": "Plate", "bodies": ["b1"]}, "c2": {"name": "Block", "bodies": ["b2", "b3"]}})
dup["bodies"]["b2"] = {"name": "Block"}
dup["bodies"]["b3"] = {"name": "Plate"}
stepd = os.path.join(tmp, "dup.step")
try:
    service.export_bodies(dup, "step", stepd)
    names_d = re.findall(r"PRODUCT\('([^']*)'", open(stepd, errors="replace").read())
except Exception as e:  # noqa: BLE001
    names_d = [f"ERR {e}"]
check("step: component and body with the same name export (unique names)", {"Plate", "Block", "Plate (2)", "Block (2)"} <= set(names_d)
      and len(cq.importers.importStep(stepd).solids().vals()) == 3, names_d)

print("PASSED" if not FAILS else f"FAILED: {len(FAILS)} check(s)")
sys.exit(1 if FAILS else 0)
