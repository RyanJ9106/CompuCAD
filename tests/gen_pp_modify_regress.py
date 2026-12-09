"""Generate the 3A regression cases. Expected volumes are measured on the *directly edited* project
(the edit Modify Existing Feature stands for), so each case proves virtual edit == real edit."""
import sys, json, copy
sys.path.insert(0, '.')
from cad import model
from cad.features import press_pull_modify as pm

def rect(id, plane, x0, y0, x1, y1):
    return {"id": id, "type": "sketch", "plane": plane,
            "points": {"a": [x0, y0], "b": [x1, y0], "c": [x1, y1], "d": [x0, y1]},
            "entities": [{"id": "l1", "type": "line", "p1": "a", "p2": "b"}, {"id": "l2", "type": "line", "p1": "b", "p2": "c"},
                         {"id": "l3", "type": "line", "p1": "c", "p2": "d"}, {"id": "l4", "type": "line", "p1": "d", "p2": "a"}],
            "constraints": []}

def pp(items, d, ot="modify", fid="pp"):
    return {"id": fid, "type": "press_pull", "faces": {"items": items}, "distance": d, "offsetType": ot}

BOX = {"id": "b1", "type": "box", "size": [40, 30, 10], "position": [0, 0, 0], "centered": True, "operation": "new"}

def stats(proj, params=None):
    p = copy.deepcopy(proj)
    for k, v in (params or {}).items():
        p["parameters"][k] = {"expr": str(v)}
    st, sts, _, _ = model.rebuild(p)
    return st, {s["id"]: s for s in sts}

def direct(proj, ppid, params=None):
    """The project with the press pull's edits written into the features (dialog OK) and the pp removed."""
    st, sts = stats(proj, params)
    s = sts[ppid]
    assert s["status"] in ("ok", "warning") and s.get("offsetResolved") == "modify", s
    feats = proj["features"]
    i = next(k for k, f in enumerate(feats) if f["id"] == ppid)
    edited = pm.apply_edits(feats[:i], s["modify"]) + copy.deepcopy(feats[i + 1:])
    return {**proj, "features": edited}, s

def body_exp(st, ids=None):
    out = {}
    for b in st.bodies:
        if ids and b["id"] not in ids:
            continue
        bb = b["shape"].BoundingBox()
        out[b["id"]] = {"volume": round(b["shape"].Volume(), 3), "bbox": [round(bb.xlen, 3), round(bb.ylen, 3), round(bb.zlen, 3)], "min": [round(bb.xmin, 3), round(bb.ymin, 3), round(bb.zmin, 3)],
                        "solids": 1, "valid": True}
    return out

def case(name, comment, feats, ppid="pp", params=None, groups_params=(None,), extra_groups=()):
    proj = {"format": "cadproj", "version": 1, "name": name, "comment": comment, "source": "stage3/3A",
            "units": "mm", "material": "PLA", "parameters": {k: {"expr": str(v)} for k, v in (params or {}).items()},
            "features": feats, "bodies": {}, "rollback": None}
    groups = []
    for gp in groups_params:
        dproj, s = direct(proj, ppid, gp)
        dst, dsts = stats(dproj, gp)
        assert all(x["status"] in ("ok",) for x in dsts.values()), dsts
        g = {"name": "modify" + ("" if not gp else "_" + "_".join(f"{k}{v}" for k, v in gp.items())),
             "features": {"*": "ok"}, "bodies": body_exp(dst)}
        if gp:
            g["params"] = {k: str(v) for k, v in gp.items()}
        g["comment"] = "equals editing the feature: " + pm.describe(s["modify"])
        groups.append(g)
        print(name, gp, pm.describe(s["modify"]), {k: v["volume"] for k, v in g["bodies"].items()})
    groups += list(extra_groups)
    proj["expect"] = groups
    with open(f"tests/regress/{name}.cadproj.json", "w", encoding="utf-8", newline="\n") as fh:
        json.dump(proj, fh, indent=1, ensure_ascii=False)
        fh.write("\n")

# 1. extrude end face, distance driven by a parameter (the edit keeps the parameter: "h + 5")
case("pp_modify_extrude_end",
     "3A: Press Pull Modify Existing Feature on an extrude's end face changes the extrude distance (h -> h + 5) instead of adding an offset; the edit follows the parameter (h = 20 -> 25).",
     [rect("s1", "XY", 0, 0, 40, 30), {"id": "e1", "type": "extrude", "sketch": "s1", "profiles": "auto", "distance": "h", "operation": "new"},
      pp([{"tag": "e1/end", "p": [20, 15, 10], "n": [0, 0, 1]}], 5)],
     params={"h": 10}, groups_params=(None, {"h": 20}))
# 2. pocket floor of a cut extrude: + adds material = shallower pocket
case("pp_modify_extrude_cut_floor",
     "3A: Modify on the floor of an extrude cut: +1 mm (adds material) makes the pocket 1 mm shallower (distance 3 -> 2).",
     [BOX, rect("s1", {"ref": "XY", "offset": 10}, -5, -5, 5, 5),
      {"id": "e1", "type": "extrude", "sketch": "s1", "profiles": "auto", "distance": 3, "operation": "cut"},
      pp([{"p": [0, 0, 7], "n": [0, 0, 1]}], 1)])
# 3. symmetric and two-sided extrudes
case("pp_modify_extrude_symmetric",
     "3A: Modify on one end of a symmetric extrude (total 10) grows both sides: distance 10 -> 14 for +2.",
     [rect("s1", "XY", 0, 0, 40, 30), {"id": "e1", "type": "extrude", "sketch": "s1", "profiles": "auto", "extent": "symmetric", "distance": 10, "operation": "new"},
      pp([{"p": [20, 15, 5], "n": [0, 0, 1]}], 2)])
case("pp_modify_extrude_two_sides",
     "3A: Modify on the side-2 end of a two-sided extrude changes distance2 (4 -> 6), not distance.",
     [rect("s1", "XY", 0, 0, 40, 30), {"id": "e1", "type": "extrude", "sketch": "s1", "profiles": "auto", "extent": "two", "distance": 10, "distance2": 4, "operation": "new"},
      pp([{"p": [20, 15, -4], "n": [0, 0, -1]}], 2)])
# 4. hole wall / floor
HOLE = {"id": "h1", "type": "hole", "placement": "face", "face": {"ref": "face", "point": [0, 0, 10], "normal": [0, 0, 1]},
        "points3d": [[0, 0, 10]], "diameter": 6, "depth": 5}
case("pp_modify_hole_diameter",
     "3A: Modify on a hole wall: +0.5 mm (adds material) makes the hole diameter 6 -> 5.",
     [BOX, HOLE, pp([{"p": [3, 0, 7.5], "n": [-1, 0, 0]}], 0.5)])
case("pp_modify_hole_depth",
     "3A: Modify on a flat hole floor: +1 mm makes the hole 1 mm shallower (depth 5 -> 4).",
     [BOX, {**HOLE, "drillPoint": "flat"}, pp([{"p": [0, 0, 5], "n": [0, 0, 1]}], 1)])
case("pp_modify_hole_standard",
     "3A: Modify on the wall of an ISO clearance hole (M3, 3.4) changes the diameter offset (FDM allowance) so the standard size is kept: -0.2 mm -> diameterOffset 0.4 (3.8).",
     [BOX, {**{k: v for k, v in HOLE.items() if k != "diameter"}, "standard": {"size": "M3", "fit": "clearance"}},
      pp([{"p": [1.7, 0, 7.5], "n": [-1, 0, 0]}], -0.2)])
# 5. fillet / chamfer
case("pp_modify_fillet_radius",
     "3A: Modify on a convex fillet face: -1 mm (removes material) makes the fillet radius 3 -> 4 (Press Pull edits the fillet).",
     [BOX, {"id": "f1", "type": "fillet", "edges": {"selector": "|Z", "body": "b1"}, "radius": 3},
      pp([{"p": [19.121, 14.121, 5], "n": [0.70710678, 0.70710678, 0]}], -1)])
case("pp_modify_chamfer",
     "3A: Modify on a 45° chamfer face: +0.5 mm (adds material) shrinks the chamfer legs by 0.5·√2 (2 -> 1.2929).",
     [BOX, {"id": "c1", "type": "chamfer", "edges": {"selector": ">Z", "body": "b1"}, "distance": 2},
      pp([{"tag": "c1/chamfer(b1/back,b1/top)", "p": [0, 14, 9], "n": [0, 0.70710678, 0.70710678]}], 0.5)])
# 6. revolve
case("pp_modify_revolve_angle",
     "3A: Modify on the end face of a 90° revolve turns the end by the arc length at the face centre (1 mm at r = 7.5 -> +7.64°).",
     [{"id": "s1", "type": "sketch", "plane": "XZ", "points": {"a": [5, 0], "b": [10, 0], "c": [10, 10], "d": [5, 10]},
       "entities": [{"id": "l1", "type": "line", "p1": "a", "p2": "b"}, {"id": "l2", "type": "line", "p1": "b", "p2": "c"},
                    {"id": "l3", "type": "line", "p1": "c", "p2": "d"}, {"id": "l4", "type": "line", "p1": "d", "p2": "a"}], "constraints": []},
      {"id": "r1", "type": "revolve", "sketch": "s1", "profiles": "auto", "axis": {"world": "Z"}, "angle": 90},
      pp([{"p": [0, 7.5, 5], "n": [-1, 0, 0]}], 1)])
# 7. shell
case("pp_modify_shell_thickness",
     "3A: Modify on an inner wall of a shell: +1 mm makes the shell thickness 2 -> 3 (all walls).",
     [BOX, {"id": "sh", "type": "shell", "faces": {"items": [{"p": [0, 0, 10], "n": [0, 0, 1]}]}, "thickness": 2},
      pp([{"p": [18, 0, 6], "n": [-1, 0, 0]}], 1)])
# 8. primitives
case("pp_modify_box_bottom",
     "3A: Modify on a box's bottom face: the box grows downwards (size Z 10 -> 15, position Z 0 -> -5); the top stays put.",
     [BOX, pp([{"p": [0, 0, 0], "n": [0, 0, -1]}], 5)])
case("pp_modify_cylinder_side",
     "3A: Modify on a cylinder's side: diameter 10 -> 12 for +1 mm.",
     [{"id": "c", "type": "cylinder", "diameter": 10, "height": 20}, pp([{"p": [5, 0, 10], "n": [1, 0, 0]}], 1)])
# 9. downstream features are re-run: fillet on the top edges of an extrude, pull the top
case("pp_modify_extrude_downstream_fillet",
     "3A: Modify on the top of an extrude that has filleted top edges: the extrude distance changes and the fillet is re-applied by the timeline (edges found by name), so the part is 15 tall with the fillets on top.",
     [rect("s1", "XY", 0, 0, 40, 30), {"id": "e1", "type": "extrude", "sketch": "s1", "profiles": "auto", "distance": 10, "operation": "new"},
      {"id": "f1", "type": "fillet", "edges": {"selector": ">Z", "body": "e1"}, "radius": 2},
      pp([{"p": [20, 15, 10], "n": [0, 0, 1]}], 5)])

# 10. errors / Automatic fallback (each part on its own body, far apart)
def far(x, f):
    f = copy.deepcopy(f)
    if f["type"] == "sketch":
        f["points"] = {k: [v[0] + x, v[1]] for k, v in f["points"].items()}
    return f
feats = [
    rect("s1", "XY", 0, 0, 40, 30), {"id": "e1", "type": "extrude", "sketch": "s1", "profiles": "auto", "distance": 10, "operation": "new"},
    pp([{"p": [40, 15, 5], "n": [1, 0, 0]}], 2, "modify", "pp_side"),
    far(100, rect("s2", "XY", 0, 0, 40, 30)), {"id": "e2", "type": "extrude", "sketch": "s2", "profiles": "auto", "distance": 10, "operation": "new"},
    pp([{"p": [140, 15, 5], "n": [1, 0, 0]}], 2, "automatic", "pp_auto"),
    far(200, rect("s3", "XY", 0, 0, 40, 30)), {"id": "e3", "type": "extrude", "sketch": "s3", "profiles": "auto", "extent": "all", "operation": "new"},
    pp([{"p": [220, 15, 0], "n": [0, 0, -1]}], 2, "modify", "pp_start"),
    {"id": "b4", "type": "box", "size": [20, 20, 10], "position": [300, 0, 0], "centered": True, "operation": "new"},
    pp([{"p": [300, 0, 10], "n": [0, 0, 1]}], -10, "modify", "pp_zero"),
    {"id": "b5", "type": "box", "size": [20, 20, 10], "position": [400, 0, 0], "centered": True, "operation": "new"},
    pp([{"p": [400, 0, 10], "n": [0, 0, 1]}], 3, "automatic", "pp_auto_box"),
]
proj = {"format": "cadproj", "version": 1, "name": "pp_modify_errors_and_automatic",
        "comment": "3A: Modify Existing Feature errors with a plain reason when the face has no feature parameter (an extrude side face, the start face of a through-all extrude, a box pulled to zero height) and names New offset; Automatic modifies the feature when the face maps (box top -> size) and otherwise makes a new offset (the side face is offset by 2: 40x30 -> 42x30).",
        "source": "stage3/3A", "units": "mm", "material": "PLA", "parameters": {}, "features": feats, "bodies": {}, "rollback": None,
        "expect": [{"features": {"pp_side": {"status": "error", "msg~": "side face.*New offset"},
                                 "pp_start": {"status": "error", "msg~": "(?i)modify existing feature"},
                                 "pp_zero": {"status": "error", "msg~": "(?i)modify existing feature"},
                                 "pp_auto": "ok", "pp_auto_box": "ok", "*": "ok"},
                    "bodies": {"e1": {"volume": 12000, "bbox": [40, 30, 10]},
                               "e2": {"volume": 12600, "bbox": [42, 30, 10]},
                               "b4": {"volume": 4000}, "b5": {"volume": 5200, "bbox": [20, 20, 13]}}}]}
with open("tests/regress/pp_modify_errors_and_automatic.cadproj.json", "w", encoding="utf-8", newline="\n") as fh:
    json.dump(proj, fh, indent=1, ensure_ascii=False); fh.write("\n")

# 11. Delete Face: only the top of an extruded boss (provenance: the face and its unselected neighbours were
#     made by the same join feature) -> error with the hint; every face of the boss -> heals.
def circ(id, plane, x, y, r, r2=None):
    ents = [{"id": "c1", "type": "circle", "c": "c", "r": r}]
    if r2:
        ents.append({"id": "c2", "type": "circle", "c": "c", "r": r2})
    return {"id": id, "type": "sketch", "plane": plane, "points": {"c": [x, y]}, "entities": ents, "constraints": []}
feats = [
    {"id": "b1", "type": "box", "size": [40, 30, 10], "position": [0, 0, 0], "centered": True, "operation": "new"},
    rect("s1", {"ref": "XY", "offset": 10}, -5, -5, 5, 5),
    {"id": "e1", "type": "extrude", "sketch": "s1", "profiles": "auto", "distance": 5, "operation": "join"},
    {"id": "d1", "type": "delete_face", "faces": {"items": [{"p": [0, 0, 15], "n": [0, 0, 1]}]}},
    {"id": "b2", "type": "box", "size": [40, 30, 10], "position": [100, 0, 0], "centered": True, "operation": "new"},
    circ("s2", {"ref": "XY", "offset": 10}, 100, 0, 5, 3),
    {"id": "e2", "type": "extrude", "sketch": "s2", "profiles": "auto", "distance": 5, "operation": "join"},
    {"id": "d2", "type": "delete_face", "faces": {"items": [{"p": [104, 0, 15], "n": [0, 0, 1]}]}},
    {"id": "b3", "type": "box", "size": [40, 30, 10], "position": [200, 0, 0], "centered": True, "operation": "new"},
    rect("s3", {"ref": "XY", "offset": 10}, 195, -5, 205, 5),
    {"id": "e3", "type": "extrude", "sketch": "s3", "profiles": "auto", "distance": 5, "operation": "join"},
    {"id": "d3", "type": "delete_face", "faces": {"items": [{"p": [200, 0, 15], "n": [0, 0, 1]}, {"p": [205, 0, 12.5], "n": [1, 0, 0]},
                                                            {"p": [195, 0, 12.5], "n": [-1, 0, 0]}, {"p": [200, 5, 12.5], "n": [0, 1, 0]},
                                                            {"p": [200, -5, 12.5], "n": [0, -1, 0]}]}},
]
proj = {"format": "cadproj", "version": 1, "name": "delete_face_boss_top_provenance",
        "comment": "3A (open 1B issue): Delete Face on only the top of an extruded boss (or a tube's top ring) must error with a hint instead of healing into a wrong body. Detected from face names: the picked face and an unpicked neighbour were both made by the same join feature. Selecting every face of the boss still deletes it (box back to 12000).",
        "source": "stage3/3A", "units": "mm", "material": "PLA", "parameters": {}, "features": feats, "bodies": {}, "rollback": None,
        "expect": [{"features": {"d1": {"status": "error", "msg~": "boss made by e1.*Select all faces"},
                                 "d2": {"status": "error", "msg~": "boss made by e2.*Select all faces"},
                                 "*": "ok"},
                    "bodies": {"b1": {"volume": 12500, "valid": True}, "b2": {"volume": 12251.327, "valid": True},
                               "b3": {"volume": 12000, "faces": 6, "valid": True}}}]}
with open("tests/regress/delete_face_boss_top_provenance.cadproj.json", "w", encoding="utf-8", newline="\n") as fh:
    json.dump(proj, fh, indent=1, ensure_ascii=False); fh.write("\n")
