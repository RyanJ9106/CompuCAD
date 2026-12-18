"""Assembly drawings (Stage 6C, cad/drawing/asm.py): parts list from the BOM, balloons numbered like the list, auto-balloon,
orphaned balloons, per-view component options (hide / unplaced), the drawing of one component, instances counted, exports.

    .venv/Scripts/python tests/drawing_asm_test.py
Exit code 0 when every check passes. Fixtures: tests/regress/library_hinge_box (Box + Lid, hinge joint) and
tests/regress/linked_three_instances (Base + linked Screw with two instances).
"""
import copy
import json
import math
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from cad import service  # noqa: E402
from cad.drawing import asm, model as dm  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FAILS = []


def check(name, cond, got=None):
    print(("ok    " if cond else "FAIL  ") + name + ("" if got is None else f"   [{json.dumps(got, default=str)[:300]}]"))
    if not cond:
        FAILS.append(name)


def load(name):
    with open(os.path.join(ROOT, "tests", "regress", name), encoding="utf-8") as f:
        p = json.load(f)
    p.pop("expect", None)
    return p


def with_drawing(p, view="front", views=None):
    d = service.drawing_new(p, "A3", "landscape", view)["drawing"]
    if views:
        d["sheets"][0]["views"] += views
    p["drawings"] = [d]
    return d["sheets"][0]


def bset(res, vid="v1"):
    return {ln.get("b") for k in ("visible", "hidden") for ln in res[vid].get(k) or []}


def texts(items):
    return [it["s"] for it in items if it["t"] == "text"]


def main():
    # ------------------------------------------------------------------ hinged box
    p = load("library_hinge_box.cadproj.json")
    sh = with_drawing(p)
    views = service.drawing_views(p)["views"]
    check("assembly view shows both parts", {"b1", "b2"} <= bset(views), sorted(bset(views)))
    sh["annotations"] = [{"id": "pl", "kind": "partslist", "at": None}]
    r = service.drawing_annotations(p)
    info = r["asm"]
    check("parts list = 2 rows Box / Lid", [x["name"] for x in info["rows"]] == ["Box", "Lid"] and [x["item"] for x in info["rows"]] == [1, 2], info["rows"])
    pl = r["annotations"]["pl"]
    tx = texts(pl["items"])
    check("table has header + item, name, quantity, material, mass", all(t in tx for t in ("ITEM", "NAME", "QTY", "MATERIAL", "MASS (g)", "Box", "Lid", "PLA")), tx)
    fx0, fy0, fx1, fy1 = dm.frame_rect(sh)
    check("table sits right above the title block", abs(pl["bbox"][2] - fx1) < 0.01 and abs(pl["bbox"][1] - (fy0 + dm.TITLE_H)) < 0.01, pl["bbox"])
    bom = service.drawing_annotations  # noqa: F841
    from cad import model
    from cad.assembly import linked
    state, _s, values, _e = model.rebuild(p)
    bm = linked.bom(p, state, values)
    check("mass / quantity come from the BOM", [x["mass"] for x in info["rows"]] == [x["mass"] for x in bm["rows"]] and [x["qty"] for x in info["rows"]] == [1, 1])
    # a moved table
    sh["annotations"][0]["at"] = [40.0, 30.0]
    r2 = service.drawing_annotations(p)
    check("partslist `at` = bottom-left corner", r2["annotations"]["pl"]["bbox"][:2] == [40.0, 30.0], r2["annotations"]["pl"]["bbox"])
    sh["annotations"][0]["at"] = None

    # auto balloons
    ab = service.drawing_balloons(p, view="v1")
    nums = sorted(b["n"] for b in ab["balloons"])
    check("auto-balloon: one per component, numbers 1 and 2", nums == [1, 2] and len(ab["balloons"]) == 2, ab["balloons"])
    sh["annotations"] += [dict(b, id=f"b{i}") for i, b in enumerate(ab["balloons"])]
    r = service.drawing_annotations(p)
    bal = {k: v for k, v in r["annotations"].items() if v["kind"] == "balloon"}
    check("balloons resolve ok and show the list numbering", all(v["status"] == "ok" for v in bal.values()) and sorted(v["text"] for v in bal.values()) == ["1", "2"], [(v["status"], v["text"]) for v in bal.values()])
    # balloon number belongs to the right component
    for a in sh["annotations"]:
        if a["kind"] == "balloon":
            want = {"c1": "1", "c2": "2"}[a["target"]["component"]]
            check(f"balloon on {a['target']['component']} reads {want}", bal[a["id"]]["text"] == want)
    # leader dots lie on their part's silhouette box
    res = service.drawing_views(p)["views"]
    for a in sh["annotations"]:
        if a["kind"] != "balloon":
            continue
        b = bal[a["id"]]
        tip = b["anchors"]["tip"]
        lines = [ln for k in ("visible",) for ln in res["v1"][k] if ln.get("b") == {"c1": "b1", "c2": "b2"}[a["target"]["component"]]]
        xs = [q[0] for ln in lines for q in ln["p"]]
        ys = [q[1] for ln in lines for q in ln["p"]]
        check("dot of balloon %s on its part" % a["id"], min(xs) - 1 <= tip[0] <= max(xs) + 1 and min(ys) - 1 <= tip[1] <= max(ys) + 1, [tip, [min(xs), max(xs)]])
    leaders = [(v["anchors"]["label"], v["anchors"]["tip"]) for v in bal.values()]
    check("auto leaders do not cross", not asm._seg_x(leaders[0][0], leaders[0][1], leaders[1][0], leaders[1][1]))
    again = service.drawing_balloons(p, view="v1")
    check("auto-balloon again adds nothing", again["balloons"] == [], again["balloons"])

    # 8D: auto-balloons keep clear of dimensions / notes / the parts list on the sheet
    p6 = copy.deepcopy(p)
    s6 = p6["drawings"][0]["sheets"][0]
    s6["annotations"] = [a for a in s6["annotations"] if a["kind"] == "partslist"]
    free = service.drawing_balloons(p6, view="v1")["balloons"]
    vq = service.drawing_views(p6)["views"]["v1"]
    spot = [free[0]["off"][0] + asm.an.ViewCtx("v1", dm.views_by_id(s6)["v1"], vq).to_sheet(free[0]["q"])[0],
            free[0]["off"][1] + asm.an.ViewCtx("v1", dm.views_by_id(s6)["v1"], vq).to_sheet(free[0]["q"])[1]]
    s6["annotations"].append({"id": "nt", "kind": "note", "text": "NOTE IN THE WAY\nSECOND LINE", "at": [spot[0] - 20, spot[1] - 4]})
    blocked = service.drawing_balloons(p6, view="v1")["balloons"]
    rn = service.drawing_annotations(p6)["annotations"]
    ob = [rn["nt"]["bbox"]] + [rn[k]["bbox"] for k, v in rn.items() if v["kind"] == "partslist"]
    vc6 = asm.an.ViewCtx("v1", dm.views_by_id(s6)["v1"], vq)
    hit = [b["n"] for b in blocked if asm._conflicts([vc6.to_sheet(b["q"])[0] + b["off"][0], vc6.to_sheet(b["q"])[1] + b["off"][1]], vc6.to_sheet(b["q"]), asm.balloon_r(3.5), ob)]
    check("auto-balloons avoid the note and the parts list (no balloon / leader in their boxes)", not hit and len(blocked) == 2, [hit, ob])
    check("the note really was in the way of the free layout", any(asm._conflicts([vc6.to_sheet(b["q"])[0] + b["off"][0], vc6.to_sheet(b["q"])[1] + b["off"][1]], vc6.to_sheet(b["q"]), asm.balloon_r(3.5), ob) for b in free))

    # 8D: a stacked balloon: two components in one balloon group
    p7 = copy.deepcopy(p)
    s7 = p7["drawings"][0]["sheets"][0]
    b0 = next(a for a in s7["annotations"] if a["kind"] == "balloon")
    s7["annotations"] = [{"id": "st", "kind": "balloon", "view": "v1", "target": {"component": "c1"}, "stack": [{"component": "c2"}], "q": b0["q"], "off": [24, 0]}]
    rs7 = service.drawing_annotations(p7)["annotations"]["st"]
    circles = [it for it in rs7["items"] if it["t"] == "circle" and not it.get("fill")]
    check("stacked balloon: one group showing '1 2', two circles in a row, status ok",
          rs7["status"] == "ok" and rs7["text"] == "1 2" and len(circles) == 2 and abs(circles[0]["c"][1] - circles[1]["c"][1]) < 1e-6
          and abs(circles[1]["c"][0] - circles[0]["c"][0]) > asm.balloon_r(3.5) * 1.9, [rs7["status"], rs7["text"], circles])
    s7["annotations"][0]["stack"] = [{"component": "nope"}]
    check("a stack entry that no longer exists orphans the balloon", service.drawing_annotations(p7)["annotations"]["st"]["status"] == "orphaned")

    # an `at` balloon placement becomes `off`
    prev = service.drawing_annotations(p, extra=[{"id": "pv", "kind": "balloon", "view": "v1", "target": {"component": "c2"}, "q": [0, 20], "at": [100, 150]}])
    check("balloon `at` converted to `off`", prev["annotations"]["pv"].get("off") is not None and prev["annotations"]["pv"]["status"] == "ok", prev["annotations"]["pv"].get("off"))

    # ------------------------------------------------------------------ hide a component in a view
    q = copy.deepcopy(p)
    qs = q["drawings"][0]["sheets"][0]
    qs["views"][0]["source"] = {"bodies": None, "components": None, "hideComponents": ["c2"]}
    vq = service.drawing_views(q)["views"]
    check("hidden component: its lines are gone", bset(vq) == {"b1"}, sorted(bset(vq)))
    rq = service.drawing_annotations(q)
    st = {a["id"]: rq["annotations"][a["id"]] for a in qs["annotations"] if a["kind"] == "balloon"}
    gone = [v for v in st.values() if v["status"] != "ok"]
    check("its balloon is orphaned (red) with a message, the other stays ok", len(gone) == 1 and "not shown" in gone[0]["msg"] and any(it.get("color") for it in gone[0]["items"]), [(v["status"], v.get("msg")) for v in st.values()])
    check("parts list still lists both", len(rq["asm"]["rows"]) == 2)
    q["drawings"][0]["sheets"][0]["views"][0]["source"] = {"bodies": None, "components": ["c2"]}
    vq = service.drawing_views(q)["views"]
    check("show one component alone", bset(vq) == {"b2"}, sorted(bset(vq)))

    # ------------------------------------------------------------------ orphan: component deleted
    q = copy.deepcopy(p)
    del q["components"]["c2"]
    q["components"]["c1"]["bodies"] = ["b1"]
    q["features"] = [f for f in q["features"] if f.get("component") != "c2"] if False else q["features"]
    q.pop("joints", None)
    q["components"] = {"c1": q["components"]["c1"]}
    rq = service.drawing_annotations(q)
    st = {a["id"]: rq["annotations"][a["id"]] for a in q["drawings"][0]["sheets"][0]["annotations"] if a["kind"] == "balloon"}
    orph = [a for a in q["drawings"][0]["sheets"][0]["annotations"] if a["kind"] == "balloon" and a["target"]["component"] == "c2"]
    check("balloon of a deleted component is orphaned", orph and st[orph[0]["id"]]["status"] == "orphaned", st[orph[0]["id"]]["status"] if orph else None)

    # ------------------------------------------------------------------ the drawing of one component: unplaced
    q = copy.deepcopy(load("library_hinge_box.cadproj.json"))
    for j in q["joints"]:
        j["value"] = {"rot": "90"}
    dd = service.drawing_new(q, "A3", "landscape", "front", "first", None, "c2")["drawing"]
    s2 = dd["sheets"][0]
    check("component drawing: source unplaced, title = component, 3 views", s2["views"][0]["source"] == {"components": ["c2"], "unplaced": True} and s2["title"]["title"] == "Lid" and len(s2["views"]) == 3, [s2["views"][0]["source"], s2["title"]["title"]])
    q["drawings"] = [dd]
    vu = service.drawing_views(q)["views"]
    check("component drawing shows only the lid", bset(vu) == {"b2"}, sorted(bset(vu)))
    placed = copy.deepcopy(q)
    placed["drawings"][0]["sheets"][0]["views"][0]["source"] = {"components": ["c2"]}
    vp = service.drawing_views(placed)["views"]
    def span(res):
        pts = [pt for k in ("visible",) for ln in res["v1"][k] for pt in ln["p"]]
        xs = [x[0] for x in pts]
        ys = [x[1] for x in pts]
        return round(max(xs) - min(xs), 2), round(max(ys) - min(ys), 2)
    su, sp = span(vu), span(vp)
    state, _s, values, _e = model.rebuild(q)
    lid = next(b for b in state.bodies if b["id"] == "b2")["shape"].BoundingBox()
    sc = vu["v1"]["scale"]
    check("unplaced lid has its own frame size (front = x by z of the body)", abs(su[0] - lid.xlen * sc) < 0.05 and abs(su[1] - lid.zlen * sc) < 0.05, [su, lid.xlen * sc, lid.zlen * sc])
    check("placed lid (90 deg) differs from the unplaced one", su != sp, [su, sp])
    ex = service.drawing_export(q, "svg")[0].decode()
    check("component drawing exports", "<svg" in ex)

    # ------------------------------------------------------------------ instances counted
    p3 = load("linked_three_instances.cadproj.json")
    sh3 = with_drawing(p3, "iso")
    sh3["annotations"] = [{"id": "pl", "kind": "partslist"},
                          {"id": "bi", "kind": "balloon", "view": "v1", "target": {"component": "c3"}, "q": [0, 0], "off": [20, 20]},
                          {"id": "bs", "kind": "balloon", "view": "v1", "target": {"component": "c1"}, "q": [0, 0], "off": [-20, 20]}]
    r3 = service.drawing_annotations(p3)
    rows = {x["name"]: x for x in r3["asm"]["rows"]}
    check("instances add to the quantity (Screw x3, Base x1)", rows["Screw"]["qty"] == 3 and rows["Base"]["qty"] == 1, r3["asm"]["rows"])
    check("instance and original share one item number", r3["asm"]["items"]["c1"] == rows["Screw"]["item"] and r3["annotations"]["bi"]["text"] == r3["annotations"]["bs"]["text"] == str(rows["Screw"]["item"]), [r3["annotations"]["bi"]["text"], r3["annotations"]["bs"]["text"]])
    qcol = [it for it in r3["annotations"]["pl"]["items"] if it["t"] == "text"]
    check("quantity 3 in the table", any(it["s"] == "3" for it in qcol))
    ab3 = service.drawing_balloons(p3, view="v1")
    check("auto-balloon skips the original that has a balloon (via its instance)", [b["n"] for b in ab3["balloons"]] == [1], ab3["balloons"])
    sh3["annotations"] = [{"id": "pl", "kind": "partslist"}]
    ab3 = service.drawing_balloons(p3, view="v1")
    check("auto-balloon: one per original (instances share)", sorted(b["n"] for b in ab3["balloons"]) == [1, 2], ab3["balloons"])

    # ------------------------------------------------------------------ exports contain the table and the balloons
    svg = service.drawing_export(p, "svg")[0].decode()
    check("SVG: table text and balloon circles", "MATERIAL" in svg and "MASS (g)" in svg and svg.count("<circle") >= 4 and ">Lid<" in svg, svg.count("<circle"))
    dxf = service.drawing_export(p, "dxf")[0].decode()
    check("DXF: table text, balloon circles + dot hatches", "MASS (g)" in dxf and "Lid" in dxf and dxf.count("\nCIRCLE\n") >= 4 and "\nHATCH\n" in dxf, dxf.count("\nCIRCLE\n"))
    pdf = service.drawing_export(p, "pdf")[0]
    check("PDF exports", pdf[:4] == b"%PDF" and len(pdf) > 5000, len(pdf))
    png = service.drawing_export(p, "png", dpi=60)[0]
    check("PNG exports", png[:4] == b"\x89PNG")

    # ------------------------------------------------------------------ several sheets (6D): balloons travel with their view, the table stays
    q = copy.deepcopy(p)
    d0 = q["drawings"][0]
    from cad.drawing import sheets as dsh
    s2 = dsh.add_sheet(d0, "A3", "landscape", None, None)["id"]
    res = dsh.transfer_view(d0, "s1", s2, "v1")
    sa, sb = d0["sheets"]
    check("balloons moved with their view; the parts list stayed on sheet 1", sum(a["kind"] == "balloon" for a in sb["annotations"]) == 2 and not any(a["kind"] == "balloon" for a in sa["annotations"]) and any(a["kind"] == "partslist" for a in sa["annotations"]), res)
    r1 = service.drawing_annotations(q, "d1", "s1")
    r2 = service.drawing_annotations(q, "d1", s2)
    check("sheet 2 resolves its balloons ok, sheet 1 keeps the table", sum(v["kind"] == "balloon" and v["status"] == "ok" for v in r2["annotations"].values()) == 2 and any(v["kind"] == "partslist" for v in r1["annotations"].values()))
    z = service.drawing_export(q, "svg", "d1", "all")[0]
    import io, zipfile
    zf = zipfile.ZipFile(io.BytesIO(z))
    svgs = [zf.read(n).decode() for n in zf.namelist()]
    check("export of all sheets: table on sheet 1 only, balloons on sheet 2", len(svgs) == 2 and "MASS (g)" in svgs[0] and "MASS (g)" not in svgs[1] and svgs[1].count("<circle") >= 4, [x.count("<circle") for x in svgs])

    # ------------------------------------------------------------------ nothing changes without assembly annotations
    solo = load("drawing_bracket.cadproj.json") if os.path.exists(os.path.join(ROOT, "tests", "regress", "drawing_bracket.cadproj.json")) else None
    with open(os.path.join(ROOT, "tests", "drawing_bracket.cadproj.json"), encoding="utf-8") as f:
        solo = json.load(f)
    with_drawing(solo)
    rs = service.drawing_annotations(solo)
    check("a single part without a parts list: no asm info, nothing extra", rs["asm"] is None and not [k for k, v in rs["annotations"].items() if v["kind"] in ("balloon", "partslist")])
    print("PASSED" if not FAILS else f"FAILED: {len(FAILS)} check(s)")
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
