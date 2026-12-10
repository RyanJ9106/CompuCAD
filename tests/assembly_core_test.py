"""Stage 5.0 components (cad/core/assembly.py, cad/service.py): payload keys, placements, placed export and
interference, unchanged payload without components, print layout in the parts' own frames.

    .venv/Scripts/python tests/assembly_core_test.py
Exit code 0 when every check passes.
"""
import copy
import json
import os
import sys
import tempfile

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from cad import service  # noqa: E402
from cad.core import assembly  # noqa: E402

FAILS = []


def check(name, cond, got=None):
    print(("ok    " if cond else "FAIL  ") + name + ("" if got is None else f"   [{json.dumps(got, default=str)[:300]}]"))
    if not cond:
        FAILS.append(name)


def proj(**extra):
    p = {"format": "cadproj", "version": 1, "name": "asm test", "units": "mm", "material": "PLA", "parameters": {},
         "features": [
             {"id": "b1", "type": "box", "size": [20, 20, 10], "position": [0, 0, 0], "centered": True, "operation": "new"},
             {"id": "b2", "type": "box", "size": [10, 10, 10], "position": [0, 0, 0], "centered": True, "operation": "new"}],
         "bodies": {}, "rollback": None}
    p.update(extra)
    return p


COMPS = {"c1": {"name": "Base", "bodies": ["b1"], "grounded": True},
         "c2": {"name": "Block", "bodies": ["b2"], "position": {"t": [50, 0, 0], "r": [0, 0, 90]}, "color": "#7aa"}}

# --- matrices
M = assembly.position_matrix({"t": [1, 2, 3], "r": [10, 20, 30]})
check("invert is the inverse", np.allclose(M @ assembly.invert(M), np.eye(4)))
R = assembly.rot_xyz([0, 0, 90])
check("rot Z 90 maps X to Y", np.allclose(R @ [1, 0, 0], [0, 1, 0]))
check("expression positions", np.allclose(assembly.position_matrix({"t": ["a*2", 0, 0]}, {"a": 5})[:3, 3], [10, 0, 0]))

# --- no components: payload has none of the new keys
plain = service.build_payload(proj())
check("plain payload has no component keys", not ({"components", "placements", "bodyComponent", "featureComponent"} & set(plain)))

# --- components payload
p = proj(components=copy.deepcopy(COMPS), activeComponent="c2")
pl = service.build_payload(p)
check("components listed", [c["id"] for c in pl.get("components", [])] == ["c1", "c2"], pl.get("components"))
check("component bodies", {c["id"]: c["bodies"] for c in pl["components"]} == {"c1": ["b1"], "c2": ["b2"]})
check("grounded / color", pl["components"][0]["grounded"] is True and pl["components"][1].get("color") == "#7aa")
check("bodyComponent", pl.get("bodyComponent") == {"b1": "c1", "b2": "c2"}, pl.get("bodyComponent"))
check("placement c2", np.allclose(pl["placements"]["c2"], [0, -1, 0, 50, 1, 0, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1]), pl["placements"]["c2"])
check("activeComponent", pl.get("activeComponent") == "c2")
mesh_a = plain["bodies"][1]["mesh"]
mesh_b = pl["bodies"][1]["mesh"]
check("meshes stay in the model frame", mesh_a is None or mesh_b is None or mesh_a["pos"] == mesh_b["pos"])

# --- interference: overlapping in model coordinates, apart when placed (and the other way round)
r_plain = service.interference_payload(proj())
check("model-frame boxes interfere", len(r_plain["pairs"]) == 1, r_plain["pairs"])
r_asm = service.interference_payload(p)
check("placed boxes do not interfere", r_asm["pairs"] == [], r_asm["pairs"])
p2 = proj(components={"c1": {"name": "A", "bodies": ["b1"]},
                      "c2": {"name": "B", "bodies": ["b2"], "position": {"t": [12, 0, 0], "r": [0, 0, 0]}}})
r2 = service.interference_payload(p2)
ok = len(r2["pairs"]) == 1 and abs(r2["pairs"][0]["volume"] - 300) < 1e-3 and abs(r2["pairs"][0]["center"][0] - 8.5) < 1e-6
check("placed overlap volume / centre", ok, r2["pairs"])

# --- export uses placed shapes
with tempfile.TemporaryDirectory() as td:
    out = os.path.join(td, "x.brep")
    paths = service.export_bodies(p, "brep", out, body_ids=["b2"])
    import cadquery as cq
    sh = cq.Shape.importBrep(paths[0])
    bb = sh.BoundingBox()
    check("export placed bbox", abs(bb.xmin - 45) < 1e-6 and abs(bb.xmax - 55) < 1e-6, [bb.xmin, bb.xmax])
    hidden = copy.deepcopy(p)
    hidden["components"]["c2"]["visible"] = False
    paths = service.export_bodies(hidden, "brep", os.path.join(td, "y.brep"))
    bb = cq.Shape.importBrep(paths[0]).BoundingBox()
    check("hidden component not exported", bb.xmax < 10 + 1e-6, [bb.xmin, bb.xmax])

# --- print layout keeps the parts in their own frames (same as without components)
lay_a = service.print_layout(proj())
lay_b = service.print_layout(p)
check("print layout unchanged by placements", json.dumps(lay_a, sort_keys=True, default=str) == json.dumps(lay_b, sort_keys=True, default=str))

# --- preview of a feature in a placed component carries its component
p3 = copy.deepcopy(p)
p3["features"].append({"id": "fil", "type": "fillet", "radius": 1, "component": "c2",
                       "edges": {"items": [{"ft": ["b2/top", "b2/front"], "m": [0, -5, 10], "t": "line", "body": "b2"}]}})
pv = service.build_payload(p3, upto=2, preview="fil")
pr = pv.get("preview") or {}
check("preview component", pr.get("component") == "c2", {k: pr.get(k) for k in ("component", "status")})
check("preview result body component", any(b.get("component") == "c2" for b in pr.get("bodies") or []))
check("featureComponent of the fillet", service.build_payload(p3).get("featureComponent", {}).get("fil") == "c2")

print("\n" + ("ALL OK" if not FAILS else f"{len(FAILS)} FAILED: " + ", ".join(FAILS)))
sys.exit(1 if FAILS else 0)
