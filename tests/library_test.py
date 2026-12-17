"""Stage 5E backend: parts library presets (cad/assembly/presets.py).

    .venv/Scripts/python tests/library_test.py
Exit code 0 when every check passes. Works on in-memory copies of the regress fixtures
tests/regress/library_hinge_box.cadproj.json, library_hinge_tray.cadproj.json and library_screw_plate.cadproj.json
(preset parts stripped first);
the user preset it saves under library/user/ is removed again.
"""
import copy
import json
import os
import sys

import cadquery as cq
import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from cad import printing, service  # noqa: E402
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

    # print open and flat (default): axis at half the closed height, joint print pose 180, lid flat at 180
    check("hinge flat: axis 8.35 below the rim (half of 20 + 0.3 + 3), print pose rot 180",
          proj["parameters"].get("H1_drop", {}).get("expr") == "8.35" and j.get("printPose") == {"rot": "180"}
          and abs(rep["axis"]["o"][2] - 11.65) < 1e-6, (proj["parameters"].get("H1_drop"), j.get("printPose"), rep["axis"]))
    from cad.core import assembly as _asm
    from cad.assembly import joints as _joints

    def placed_at(q, angle):
        s_, _st, vals, _e = rebuild(q)
        mats = _joints.solve(q, vals, s_, {q["joints"][0]["id"]: {"rot": angle}})[0]
        bm = _asm.body_components(q, s_)
        return {b["id"]: _asm.placed_shape(b["shape"], mats.get(bm.get(b["id"]), np.eye(4))).BoundingBox() for b in s_.bodies}
    bb180 = placed_at(proj, 180)
    check("hinge flat: at 180 deg the lid's outer face is level with the box bottom", abs(bb180["b2"].zmin) < 1e-6 and abs(bb180["b1"].zmin) < 1e-6,
          (bb180["b1"].zmin, bb180["b2"].zmin))
    exn = presets.expand(box, "hinge_pip", drop, None, {"flat": False})
    jn = exn["project"]["joints"][0]
    repn = presets.hinge_report(exn["project"], exn["group"], angles=(0, 90, 180))
    check("hinge flat off: axis on the rim, no print pose, clearance 0.3, no overlap", "printPose" not in jn and "H1_drop" not in exn["project"]["parameters"]
          and abs(repn["axis"]["o"][2] - 20) < 1e-6 and abs(repn["clearance"]["lid"] - 0.3) < 0.02 and all(v < 1e-3 for v in repn["overlap"].values()),
          repn)
    shallow = box_project()
    shallow["parameters"]["H"] = {"expr": "10"}
    sdrop = None
    sb1 = body(rebuild(shallow)[0], "b1")
    for e in presets._edges_of(sb1["shape"]):
        it = presets.edge_item(sb1, e)
        if it["t"] == "line" and abs(it["m"][1] - 30) < 1e-6 and abs(it["m"][2] - 10) < 1e-6:
            sdrop = {"kind": "edge", "body": "b1", "item": it}
    exs = presets.expand(shallow, "hinge_pip", sdrop)
    reps = presets.hinge_report(exs["project"], exs["group"], angles=tuple(range(0, 181, 30)))
    bbs = placed_at(exs["project"], 180)
    check("hinge flat on a 10 mm box: teardrop cut at the box bottom, lid flat at 180, clearance kept",
          statuses_ok(exs["project"]) == [] and abs(bbs["b1"].zmin) < 1e-6 and abs(bbs["b2"].zmin) < 1e-6
          and abs(reps["clearance"]["base"] - 0.3) < 0.02 and all(v < 1e-3 for v in reps["overlap"].values()) and min(reps["gap"].values()) > 0.25,
          (bbs["b1"].zmin, bbs["b2"].zmin, reps))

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

    # hinge structure (5G): the pieces are tool bodies; the parts change only in the final combines (3 base, 1 lid)
    on_parts = [f["id"] for f in proj["features"] if f.get("preset") == gid
                and ({"b1", "b2"} & set(f.get("targets") or []) or f.get("target") in ("b1", "b2"))]
    check("hinge: the parts are changed by 3 combines (base) + 1 (lid) only", on_parts == ["H1_bj", "H1_bc", "H1_bp", "H1_lj"]
          and all(next(f for f in proj["features"] if f["id"] == i)["type"] == "combine" for i in on_parts), on_parts)
    s_h = rebuild(proj)[0]
    check("hinge: no tool body left after the combines", sorted(b["id"] for b in s_h.bodies) == ["b1", "b2"], [b["id"] for b in s_h.bodies])

    # preview: the tool bodies, nothing joined / cut into the parts
    pv = presets.preview(box, "hinge_pip", drop)
    ops_ = {bd["id"]: bd["op"] for bd in pv["bodies"]}
    check("hinge preview: ok, tool bodies only (knuckles / pins join, lid zones cut), parts untouched", pv["status"] == "ok"
          and pv["modified"] == [] and not ({"b1", "b2"} & set(ops_)) and ops_.get("H1_eb") == "join" and ops_.get("H1_c1") == "cut"
          and ops_.get("H1_l1") == "join" and ops_.get("H1_p0e") == "join" and all(bd["key"].startswith("pv:") for bd in pv["bodies"]),
          {k: pv[k] for k in ("status", "message", "modified")} | {"ops": ops_})

    # lid search: a lid lying beside the box along the edge direction is not this edge's lid
    beside = box_project()
    next(f for f in beside["features"] if f["id"] == "b2")["position"] = ["W + 5", 0, "H + 0.3"]
    try:
        presets.defaults(beside, "hinge_pip", drop)
        check("hinge: lid beside the box along the edge refused (No lid found)", False)
    except presets.PresetError as e:
        check("hinge: lid beside the box along the edge refused (No lid found)", "No lid found" in str(e), str(e))
    try:
        presets.defaults(beside, "snap_clip", drop)
        check("snap clip: lid beside the box refused", False)
    except presets.PresetError as e:
        check("snap clip: lid beside the box refused", "No lid found" in str(e), str(e))
    pdb = presets.defaults(beside, "pin_hinge", drop)
    check("pin hinge: lid beside the box = no-lid mode", not pdb["info"].get("lid"), pdb["info"])
    half = box_project()
    next(f for f in half["features"] if f["id"] == "b2")["position"] = ["W/2", 0, "H + 0.3"]
    try:
        presets.defaults(half, "hinge_pip", drop)
        check("hinge: lid shifted half its length along the edge refused", False)
    except presets.PresetError as e:
        check("hinge: lid shifted half its length along the edge refused", "No lid found" in str(e), str(e))
    check("hinge: closed lid found (lid gap 0.3)", d["info"].get("lid") == "b2" and abs(d["info"]["lidGap"] - 0.3) < 1e-6, d["info"])

    # a tray with many faces (patterned filleted pockets, magnet holes, a lid with engraved text): the preview builds
    # no boolean on the parts, the insert's rebuild reuses everything before the preset
    import time
    tray = load("library_hinge_tray.cadproj.json")
    tray = presets.remove_group(tray, "H1")["project"]
    tray["parameters"].pop("A", None)
    t0 = time.perf_counter()
    ts = rebuild(tray)[0]
    t_base = time.perf_counter() - t0
    tb = body(ts, "b1")
    tdrop = None
    for e in presets._edges_of(tb["shape"]):
        it = presets.edge_item(tb, e)
        if it["t"] == "line" and abs(it["m"][1] - 60) < 1e-6 and abs(it["m"][2] - 10) < 1e-6:
            tdrop = {"kind": "edge", "body": "b1", "item": it}
    t0 = time.perf_counter()
    tpv = presets.preview(tray, "hinge_pip", tdrop)
    t_pv = time.perf_counter() - t0
    t0 = time.perf_counter()
    tex = presets.expand(tray, "hinge_pip", tdrop)
    _s, tst, _v, _e = rebuild(tex["project"])
    t_ins = time.perf_counter() - t0
    print(f"      tray: cold build {t_base:.1f} s, hinge preview {t_pv:.2f} s, insert (expand + rebuild) {t_ins:.2f} s")
    check("tray hinge: preview ok with tool bodies only", tpv["status"] == "ok" and tpv["modified"] == []
          and {"b1", "lid"}.isdisjoint(bd["id"] for bd in tpv["bodies"]), tpv["message"])
    check("tray hinge: inserted, every feature ok", all(x["status"] == "ok" for x in tst), [x for x in tst if x["status"] != "ok"])
    # 8A made the tray's own cold build ~3x faster; the preview (the hinge's own sketches / extrudes) did not shrink with
    # it, so the relative bound also accepts the absolute times the 5G check meant (preview < 3 s, insert < 4 s)
    check("tray hinge: preview and insert much cheaper than the cold build",
          (t_pv < 0.5 * t_base or t_pv < 3.0) and (t_ins < 0.6 * t_base or t_ins < 4.0),
          (round(t_base, 2), round(t_pv, 2), round(t_ins, 2)))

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

    # ---- pin hinge: two leaves + a pin as linked parts on the back top edge, the lid hangs on leaf B
    from cad.core import analysis as _an
    lst = {p["id"] for p in presets.list_presets()}
    check("pin hinge listed, its leaf / pin part files hidden", "pin_hinge" in lst and not ({"pin_hinge_leaf", "pin_hinge_pin"} & lst))
    pdef = presets.defaults(box, "pin_hinge", drop)
    check("pin hinge defaults: L = edge - 4, lid found", pdef["params"]["L"] == "36" and pdef["info"].get("lid") == "b2", pdef)
    px = presets.expand(box, "pin_hinge", drop)
    pp, padd = px["project"], px["added"]
    comps = pp["components"]
    check("pin hinge: leaves A / B and the pin are linked parts", len(padd["components"]) == 3
          and [comps[c]["source"]["file"].split("/")[-1] for c in padd["components"]] == ["pin_hinge_leaf.preset.json"] * 2 + ["pin_hinge_pin.preset.json"]
          and [comps[c]["source"]["parameters"].get("side") for c in padd["leaves"]] == ["0", "1"], padd)
    js = {j["id"]: j for j in pp["joints"]}
    jtypes = sorted(js[j]["type"] for j in padd["joints"])
    hj = next(js[j] for j in padd["joints"] if js[j]["type"] == "revolute")
    check("pin hinge: revolute 0..180 between the leaves, rigid leaf A / pin / lid", jtypes == ["revolute", "rigid", "rigid", "rigid"]
          and hj["limits"]["rot"] == {"min": "0", "max": "180", "rest": "0"}, jtypes)
    check("pin hinge: every joint ok", set(joint_status(pp).values()) == {"ok"}, joint_status(pp))
    ps, _st, pvals, _e = rebuild(pp)
    pbm = _asm.body_components(pp, ps)

    def pose(angle):
        mats = _joints.solve(pp, pvals, ps, {hj["id"]: {"rot": angle}})[0]
        return mats, {b["id"]: _asm.placed_shape(b["shape"], mats.get(pbm.get(b["id"]), np.eye(4))) for b in ps.bodies}
    m0, sh0 = pose(0)
    check("pin hinge: the lid stays closed where it was at 0 deg", np.allclose(m0.get("c2", np.eye(4)), np.eye(4), atol=1e-6),
          np.round(m0.get("c2", np.eye(4)), 4).tolist())
    over, ups = {}, {}
    for ang in (0, 45, 90, 135, 180):
        mats, sh = pose(ang)
        over[ang] = [(r["a"], r["b"], round(r["volume"], 4)) for r in _an.component_pairs(pp, ps, mats)]
        ups[ang] = round(sh["b2"].BoundingBox().zmax, 2)
    check("pin hinge: no part overlaps another from 0 to 180 deg", all(not v for v in over.values()), over)
    check("pin hinge: + opens the lid (up at 90, folded behind the box at 180)", ups[90] > 50 and ups[180] < 21, ups)
    pin_id = next(b for b in sh0 if b.startswith(padd["pin"] + ":"))
    la, lb_ = (next(b for b in sh0 if b.startswith(c + ":")) for c in padd["leaves"])
    ia = sh0[pin_id].intersect(sh0[la])
    check("pin hinge: the pin turns in leaf B's holes with 0.2 mm clearance, its head against leaf A", abs(presets.min_distance(sh0[pin_id], sh0[lb_]) - 0.2) < 0.02
          and (ia.Volume() if ia.Solids() else 0) < 1e-3, (presets.min_distance(sh0[pin_id], sh0[lb_]), presets.min_distance(sh0[pin_id], sh0[la])))
    play = service.print_layout(pp)
    pck = service.print_check(pp)
    leaf_probs = [i for i in pck["issues"] if i["severity"] != "info" and i["body"] in (la, lb_)]
    check("pin hinge: leaves print flat (6.3 mm high) with no printability problem", abs(play["bodies"][la]["size"][2] - 6.3) < 0.05
          and not leaf_probs, ([play["bodies"][k]["size"] for k in (la, lb_)], [i["message"] for i in leaf_probs]))
    rmh = presets.remove_group(pp, px["group"])["project"]
    check("pin hinge: remove group takes out its parts and joints", not rmh.get("joints") and rmh.get("components") == box.get("components"),
          sorted(rmh.get("components") or {}))
    for bad, why in (({"t": "4"}, "leaf thicker than the knuckle radius"), ({"pin": "4.5"}, "pin too big for the knuckle")):
        try:
            presets.expand(box, "pin_hinge", drop, bad)
            check(f"pin hinge: {why} refused", False)
        except presets.PresetError as e:
            check(f"pin hinge: {why} refused", True, str(e))
    # on a part with no lid (the box's bottom back edge): leaf A on the back face, leaf B free on the hinge
    for e in presets._edges_of(b1["shape"]):
        it = presets.edge_item(b1, e)
        if it["t"] == "line" and abs(it["m"][1] - 30) < 1e-6 and abs(it["m"][2]) < 1e-6:
            nolid = {"kind": "edge", "body": "b1", "item": it}
    nx = presets.expand(box, "pin_hinge", nolid)
    check("pin hinge without a lid: two leaves + pin, three joints ok", len(nx["added"]["joints"]) == 3
          and set(joint_status(nx["project"]).values()) == {"ok"}, joint_status(nx["project"]))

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
        if name == "as inserted":
            # lid printed upside down: the only upward model face below the rim on the lid (= a ceiling in print) is the
            # catch ledge, hc = 0.6 mm wide; the rest of the hook's underside slopes at 45 deg. The latch still holds:
            # the lid lifted 0.5 mm runs into the box wall
            ups = [f for f in lid.Faces() if f.geomType() == "PLANE" and f.normalAt().z > 0.99 and f.Center().z < 19.9]
            widths = [round(f.Area() / 8, 3) for f in ups]
            lifted = base.intersect(lid.moved(cq.Location(cq.Vector(0, 0, 0.5))))
            check("clip: catch ledge only 0.6 mm wide (prints upside down without support), latch holds",
                  widths == [0.6] and lifted.Solids() and lifted.Volume() > 1, (widths, lifted.Volume() if lifted.Solids() else 0))
            q2 = dict(copy.deepcopy(q), print={"bodies": {"b2": {"rot": [1, 0, 0, 0, -1, 0, 0, 0, -1]}}})
            s2 = rebuild(q2)[0]
            iss = [i for i in printing.check(q2, s2, ["b2"])["issues"] if i["kind"] in ("overhang", "bridge")]
            check("clip: lid upside down has no overhang / bridge issue", iss == [], iss)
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
