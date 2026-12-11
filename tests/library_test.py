"""Stage 5E backend: parts library presets (cad/assembly/presets.py).

    .venv/Scripts/python tests/library_test.py
Exit code 0 when every check passes. Works on in-memory copies of the regress fixtures
tests/regress/library_hinge_box.cadproj.json and library_screw_plate.cadproj.json (preset parts stripped first);
the user preset it saves under library/user/ is removed again.
"""
import copy
import json
import os
import sys

import cadquery as cq

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from cad import service  # noqa: E402
from cad.assembly import presets  # noqa: E402
from cad.core import naming  # noqa: E402
from cad.model import rebuild  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FAILS = []


def check(name, cond, got=None):
    print(("ok    " if cond else "FAIL  ") + name + ("" if got is None else f"   [{json.dumps(got, default=str)[:300]}]"))
    if not cond:
        FAILS.append(name)


def load(name):
    with open(os.path.join(ROOT, "tests", "regress", name), encoding="utf-8") as fh:
        d = json.load(fh)
    d.pop("expect", None)
    return d


def box_project(wall=None):
    d = load("library_hinge_box.cadproj.json")
    for k in ("presets", "joints"):
        d.pop(k, None)
    d["features"] = [f for f in d["features"] if not f.get("preset")]
    d["parameters"] = {k: v for k, v in d["parameters"].items() if not k.startswith("H1_") and k != "A"}
    if wall is not None:
        next(f for f in d["features"] if f["type"] == "shell")["thickness"] = wall
    return d


def plate_project():
    d = load("library_screw_plate.cadproj.json")
    for k in ("presets", "joints", "components"):
        d.pop(k, None)
    return d


def body(state, bid):
    return next(b for b in state.bodies if b["id"] == bid)


def face_drop(project, bid, pred, point=None):
    state, _st, _v, _e = rebuild(project)
    b = body(state, bid)
    for f in naming.faces_of(b["shape"]):
        it = presets.face_item(b, f)
        if pred(it):
            return {"kind": "face", "body": bid, "item": it, "point": point or it["p"]}
    raise AssertionError(f"no such face on {bid}")


def circle_drop(project, bid, z):
    state, _st, _v, _e = rebuild(project)
    b = body(state, bid)
    for e in presets._edges_of(b["shape"]):
        it = presets.edge_item(b, e)
        if it["t"] == "circle" and abs(it["m"][2] - z) < 1e-6 and it["m"][0] < 20:
            return {"kind": "edge", "body": bid, "item": it}
    raise AssertionError("no hole rim")


def statuses_ok(project):
    _s, st, _v, _e = rebuild(project)
    return [(s["id"], s["status"], s.get("message")) for s in st if s["status"] != "ok"]


def joint_status(project):
    from cad.assembly import joints
    state, _st, values, _e = rebuild(project)
    return {j["id"]: j["status"] for j in joints.report(project, values, state)["joints"]}


def main():
    # ---- library listing
    lib = presets.list_presets()
    ids = {p["id"] for p in lib}
    want = {"hinge_pip", "insert_boss", "lid_lip", "snap_clip", "screw_shcs", "hex_nut", "washer", "dowel"}
    check("library lists the shipped presets", want <= ids, sorted(ids))
    check("hinge comes first (Hinges category)", lib and lib[0]["category"] == "Hinges", [p["id"] for p in lib][:3])

    # ---- print-in-place hinge on the back top edge (box b1 under lid b2)
    box = box_project()
    drop = None
    state, _st, _v, _e = rebuild(box)
    b1 = body(state, "b1")
    for e in presets._edges_of(b1["shape"]):
        it = presets.edge_item(b1, e)
        if it["t"] == "line" and abs(it["m"][1] - 30) < 1e-6 and abs(it["m"][2] - 20) < 1e-6:
            drop = {"kind": "edge", "body": "b1", "item": it}
    check("hinge: found the back top edge of the box", drop is not None)
    d = presets.defaults(box, "hinge_pip", drop)
    check("hinge defaults: 0.3 mm clearance, L = edge length", d["params"].get("gap") == "0.3" and float(d["params"]["L"]) == 40.0, d["params"])
    ex = presets.expand(box, "hinge_pip", drop)
    proj, gid = ex["project"], ex["group"]
    check("hinge: input project not changed", "presets" not in box and len(box["features"]) == 3)
    check("hinge: group H1 with features, a joint and parameters", gid == "H1" and len(ex["added"]["features"]) >= 10
          and len(ex["added"]["joints"]) == 1 and all(k.startswith("H1_") for k in proj["parameters"] if k not in box["parameters"]),
          ex["added"])
    check("hinge: every feature ok", statuses_ok(proj) == [], statuses_ok(proj))
    j = next(x for x in proj["joints"] if x["id"] == ex["added"]["joints"][0])
    check("hinge: revolute joint with 0..180 limits", j["type"] == "revolute" and j["limits"]["rot"]["min"] in (0, "0")
          and str(j["limits"]["rot"]["max"]) == "180", j)
    check("hinge: joint ok", set(joint_status(proj).values()) == {"ok"}, joint_status(proj))
    rep = presets.hinge_report(proj, gid, angles=(0, 45, 90, 135, 180))
    check("hinge: printed clearance 0.3 mm on both parts", abs(rep["clearance"]["base"] - 0.3) < 0.02 and abs(rep["clearance"]["lid"] - 0.3) < 0.02, rep["clearance"])
    check("hinge: no overlap from 0 to 180 deg", all(v < 1e-3 for v in rep["overlap"].values()), rep["overlap"])
    check("hinge: parts never closer than the clearance", min(rep["gap"].values()) > 0.25, rep["gap"])
    check("hinge axis along the edge (X) at the back", abs(abs(rep["axis"]["d"][0]) - 1) < 1e-6 and rep["axis"]["o"][1] > 30, rep["axis"])

    # wider box: the hinge stays on the edge
    wide = copy.deepcopy(proj)
    wide["parameters"]["W"] = {"expr": "60"}
    check("hinge, W = 60: every feature ok", statuses_ok(wide) == [], statuses_ok(wide))
    rep2 = presets.hinge_report(wide, gid, angles=(0, 90, 180))
    check("hinge, W = 60: axis moved with the edge (centre x = 30)", abs(rep2["axis"]["o"][0] - 30) < 1e-3, rep2["axis"])
    check("hinge, W = 60: clearance kept and no overlap", abs(rep2["clearance"]["base"] - 0.3) < 0.02
          and all(v < 1e-3 for v in rep2["overlap"].values()), rep2)

    # tighter print settings
    ex3 = presets.expand(box, "hinge_pip", drop, {"gap": "0.2", "od": "8"})
    rep3 = presets.hinge_report(ex3["project"], ex3["group"], angles=(0, 90, 180))
    check("hinge gap 0.2 / od 8: clearance 0.2, no overlap", abs(rep3["clearance"]["base"] - 0.2) < 0.02
          and all(v < 1e-3 for v in rep3["overlap"].values()), rep3)
    ex7 = presets.expand(box, "hinge_pip", drop, None, {"knuckles": 7})
    check("hinge 7 knuckles: features ok", statuses_ok(ex7["project"]) == [], statuses_ok(ex7["project"]))

    # bad values / wrong drop
    try:
        presets.expand(box, "hinge_pip", drop, {"gap": "0"})
        check("hinge: gap 0 refused", False)
    except presets.PresetError as e:
        check("hinge: gap 0 refused", True, str(e))
    bad = None
    for e in presets._edges_of(b1["shape"]):
        it = presets.edge_item(b1, e)
        if it["t"] == "line" and abs(it["m"][2]) < 1e-6:
            bad = {"kind": "edge", "body": "b1", "item": it}
            break
    try:
        presets.defaults(box, "hinge_pip", bad)
        check("hinge: bottom edge (no lid) refused", False)
    except presets.PresetError as e:
        check("hinge: bottom edge (no lid) refused", True, str(e))

    # preview
    pv = presets.preview(box, "hinge_pip", drop)
    check("hinge preview: ok, both parts changed, placements", pv["status"] == "ok" and set(pv["modified"]) == {"b1", "b2"}
          and all(bd["key"].startswith("pv:") for bd in pv["bodies"]), {k: pv[k] for k in ("status", "message", "modified")})

    # remove the group = the original project
    rm = presets.remove_group(proj, gid)["project"]
    check("remove group restores the project", rm["features"] == box["features"] and rm["parameters"] == box["parameters"]
          and "joints" not in rm and "presets" not in rm and rm.get("components") == box.get("components"),
          sorted(rm.keys()))
    try:
        presets.remove_group(box, "H9")
        check("remove unknown group refused", False)
    except presets.PresetError:
        check("remove unknown group refused", True)

    # ---- heat-set insert boss on the inside floor
    def floor(it):
        return abs(it["n"][2] - 1) < 1e-6 and 1.9 < it["p"][2] < 2.1
    bdrop = face_drop(box, "b1", floor, [12, 12, 2])
    bd = presets.defaults(box, "insert_boss", bdrop)
    check("boss defaults M3: 4 mm hole (insert table)", bd["params"].get("size") == "M3" and float(bd["params"]["d"]) == 4.0, bd["params"])
    v0 = body(rebuild(box)[0], "b1")["shape"].Volume()
    bx = presets.expand(box, "insert_boss", bdrop)
    s, st, _v, _e = rebuild(bx["project"])
    v1 = body(s, "b1")["shape"].Volume()
    check("boss: features ok, material added", statuses_ok(bx["project"]) == [] and v1 > v0 + 100, (v0, v1))
    for size in ("M2", "M2.5", "M4", "M5"):
        sv = presets.size_values("insert_boss", size)
        bx2 = presets.expand(box, "insert_boss", bdrop, sv.get("params", sv))
        check(f"boss {size}: features ok", statuses_ok(bx2["project"]) == [], (sv, statuses_ok(bx2["project"])))

    # ---- lid lip (+ groove on a 3 mm wall)
    def rim(it):
        return abs(it["n"][2] - 1) < 1e-6 and abs(it["p"][2] - 20) < 1e-6
    ld = presets.defaults(box, "lid_lip", face_drop(box, "b1", rim))
    check("lip defaults: wall 2 measured, no groove", float(ld["params"]["wall"]) == 2 and ld["params"]["groove"] == "no", ld["params"])
    lx = presets.expand(box, "lid_lip", face_drop(box, "b1", rim))
    check("lip: features ok", statuses_ok(lx["project"]) == [], statuses_ok(lx["project"]))
    box3 = box_project(wall=3)
    lx3 = presets.expand(box3, "lid_lip", face_drop(box3, "b1", rim))
    check("lip on a 3 mm wall: groove chosen, features ok", lx3["project"]["presets"][lx3["group"]]["params"]["groove"] == "yes"
          and statuses_ok(lx3["project"]) == [], statuses_ok(lx3["project"]))
    s3, _st, v3, _e = rebuild(lx3["project"])
    base, lid = body(s3, "b1")["shape"], body(s3, "b2")["shape"]
    # lid lowered onto the box (0.3 mm gap above the rim closed): the lip must still not hit the groove
    lid_down = lid.moved(cq.Location(cq.Vector(0, 0, -0.3)))
    inter = base.intersect(lid_down)
    check("lip + groove: lid seated on the rim has no overlap", (inter.Volume() if inter.Solids() else 0) < 1e-3, inter.Volume() if inter.Solids() else 0)

    # ---- snap-fit clip on the front top edge
    cdrop = None
    for e in presets._edges_of(b1["shape"]):
        it = presets.edge_item(b1, e)
        if it["t"] == "line" and abs(it["m"][1]) < 1e-6 and abs(it["m"][2] - 20) < 1e-6:
            cdrop = {"kind": "edge", "body": "b1", "item": it}
    cd = presets.defaults(box, "snap_clip", cdrop)
    check("clip defaults: wall 2 measured", float(cd["params"]["wall"]) == 2, cd["params"])
    cx = presets.expand(box, "snap_clip", cdrop)
    cp = cx["project"]
    check("clip: features ok", statuses_ok(cp) == [], statuses_ok(cp))
    for name, q in (("as inserted", cp), ("W = 60", dict(copy.deepcopy(cp), parameters={**cp["parameters"], "W": {"expr": "60"}}))):
        s, _st, _v, _e = rebuild(q)
        base, lid = body(s, "b1")["shape"], body(s, "b2")["shape"]
        inter = base.intersect(lid)
        ov = inter.Volume() if inter.Solids() else 0
        bb = lid.BoundingBox()
        arm = lid.intersect(cq.Solid.makeBox(200, 200, 15, cq.Vector(-50, -50, 0))).BoundingBox()
        check(f"clip {name}: lid closed has no overlap, 0.2 mm clearance", ov < 1e-3 and abs(presets.min_distance(base, lid) - 0.2) < 1e-3, ov)
        check(f"clip {name}: arm reaches 8 mm below the rim, centred on the edge", abs(bb.zmin - 12) < 1e-3
              and abs((arm.xmin + arm.xmax) / 2 - float(rebuild(q)[2]["W"]) / 2) < 1e-3, (bb.zmin, arm.xmin, arm.xmax))
    try:
        presets.expand(box, "snap_clip", cdrop, {"hd": "1.8"})
        check("clip: hook deeper than the wall allows refused", False)
    except presets.PresetError as e:
        check("clip: hook deeper than the wall allows refused", True, str(e))

    # ---- fasteners on the plate holes
    plate = plate_project()
    top = circle_drop(plate, "b1", 5)
    sd = presets.defaults(plate, "screw_shcs", top)
    check("screw defaults: M3 from the 3.4 mm clearance hole", sd["params"].get("size") == "M3" and float(sd["params"]["D"]) == 3, sd["params"])
    px = presets.expand(plate, "screw_shcs", top)
    pp = px["project"]
    comp = pp["components"][px["added"]["components"][0]]
    check("screw: linked component of the preset file + rigid joint", comp["source"]["file"].endswith("screw_shcs.preset.json")
          and pp["joints"][0]["type"] == "rigid", comp)
    check("screw: joint ok", set(joint_status(pp).values()) == {"ok"}, joint_status(pp))
    s, _st, vals, _e = rebuild(pp)
    pb = {b["id"]: sh for b, sh in service.placed_bodies(pp, s, vals)}
    sb = pb[next(k for k in pb if k.startswith(px["added"]["components"][0] + ":"))].BoundingBox()
    check("screw: head on the top face, shank down the hole", abs(sb.zmin - (5 - 6)) < 1e-3 and abs(sb.xmin + sb.xmax - 20) < 1e-3, (sb.zmin, sb.zmax, sb.xmin, sb.xmax))
    for pid in ("hex_nut", "washer", "dowel"):
        x = presets.expand(plate, pid, top)
        check(f"{pid}: joint ok", set(joint_status(x["project"]).values()) == {"ok"}, joint_status(x["project"]))
    big = copy.deepcopy(plate)
    big["features"][1]["standard"] = {"size": "M5", "fit": "clearance"}
    check("screw on an M5 hole: M5", presets.defaults(big, "screw_shcs", circle_drop(big, "b1", 5))["params"]["size"] == "M5")
    rmp = presets.remove_group(pp, px["group"])["project"]
    check("remove part group: component + joint gone", "components" not in rmp and "joints" not in rmp and "presets" not in rmp, sorted(rmp))

    # ---- save to library round trip
    user = None
    try:
        sv = presets.save_to_library(plate, name="Library test part", exposed=["T"])
        user = os.path.join(ROOT, sv["file"])
        check("save to library: file written under library/user", os.path.exists(user) and "/user/" in sv["file"].replace("\\", "/"), sv["file"])
        lst = [p for p in presets.list_presets() if p["file"] == sv["file"]]
        check("saved part listed under My parts", lst and lst[0]["category"] == "My parts" and lst[0]["user"], lst)
        tdrop = face_drop(box, "b1", rim)
        ux = presets.expand(box, sv["file"], tdrop, {"T": "4"})
        c = ux["project"]["components"][ux["added"]["components"][0]]
        check("saved part inserted as a linked component with the override", c["source"]["parameters"].get("T") == "4"
              and set(joint_status(ux["project"]).values()) == {"ok"}, c)
    finally:
        if user and os.path.exists(user):
            os.remove(user)

    try:
        presets.load_preset("nope")
        check("unknown preset refused", False)
    except presets.PresetError:
        check("unknown preset refused", True)

    # ---- existing files are untouched: no presets key = nothing added
    s0 = rebuild(box)
    check("a project without presets builds as before", "presets" not in box and statuses_ok(box) == [] and len(s0[0].bodies) == 2)

    print(f"\n{'FAILED: ' + str(len(FAILS)) if FAILS else 'all passed'}")
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
