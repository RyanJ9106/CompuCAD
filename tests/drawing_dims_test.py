"""Drawing annotations (Stage 6B, cad/drawing/annotate.py): dimensions, ordinate set, centre marks, hole callouts, notes,
associativity through face / edge names, orphans, tolerances, export (SVG / PDF / DXF DIMENSION entities).

    .venv/Scripts/python tests/drawing_dims_test.py
Exit code 0 when every check passes. Uses tests/drawing_bracket.cadproj.json (fully dimensioned, then width 60 -> 80 and
thickness 6 -> 8, then the flange hole suppressed) and tests/drawing_holes.cadproj.json (clearance / tapped / counterbore
/ countersink holes for the callouts).
"""
import copy
import io
import json
import math
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from cad import service  # noqa: E402
from cad.drawing import annotate as an, hlr  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FAILS = []
try:
    sys.stdout.reconfigure(errors="replace")   # symbols in check names on a cp1252 console
except Exception:  # noqa: BLE001
    pass


def check(name, cond, got=None):
    msg = ("ok    " if cond else "FAIL  ") + name + ("" if got is None else f"   [{json.dumps(got, default=str, ensure_ascii=True)[:400]}]")
    print(msg)
    if not cond:
        FAILS.append(name)


def load(name):
    with open(os.path.join(ROOT, "tests", name), encoding="utf-8") as f:
        return json.load(f)


def views_of(p):
    s = p["drawings"][0]["sheets"][0]
    vres = service.drawing_views(p)["views"]
    return s, vres, {vid: an.ViewCtx(vid, next(v for v in s["views"] if v["id"] == vid), r) for vid, r in vres.items()}


def line(vc, ft=None, tag=None, circle=False):
    for ln in vc.lines:
        if ft and sorted(ln.get("ft") or []) != sorted(ft):
            continue
        if tag and tag not in (ln.get("ft") or []) and ln.get("tag") != tag:
            continue
        rnd = bool(ln.get("g") and ln["g"]["t"] in ("circle", "arc"))
        if rnd != circle:
            continue
        return ln
    raise AssertionError(f"no line {ft or tag}")


def R(vc, ft, on="line", end=None, circle=False, tag=None):
    ln = line(vc, ft, tag, circle or on in ("circle", "center"))
    pt = None
    if on == "end":
        a, b = an._canon(tuple(ln["p"][0]), tuple(ln["p"][-1]))
        pt = b if end else a
    return an.make_ref(vc, ln, on, pt)


def bracket_drawing():
    p = load("drawing_bracket.cadproj.json")
    d = service.drawing_new(p, "A3", "landscape", "front")["drawing"]
    s = d["sheets"][0]
    a = s["views"][0]["at"]
    s["views"] += [{"id": "v2", "kind": "projected", "parent": "v1", "side": "right", "at": [a[0] + 170, 0]},
                   {"id": "v3", "kind": "projected", "parent": "v1", "side": "bottom", "at": [0, a[1] - 130]}]
    p["drawings"] = [d]
    return p


L1 = ["ex1/start", "ex1/side/l6"]       # front view: left edge
R1 = ["ex1/side/l6", "ex1/end"]         # right edge
B1 = ["ex1/side/l1", "ex1/side/l6"]     # bottom
T1 = ["ex1/side/l5", "ex1/side/l6"]     # top
C1 = ["ex1/side/l6", "ex3/side/h3"]     # flange hole
S = "ex1/start"                         # right view = the profile end face
H1 = ["ex1/side/l3", "ex2/side/sk2:h1"]
H2 = ["ex1/side/l3", "ex2/side/sk2:h2"]


def dimension_bracket(p):
    s, vres, vc = views_of(p)
    v1, v2, v3 = vc["v1"], vc["v2"], vc["v3"]
    A = []

    def dim(i, view, typ, refs, at, **kw):
        A.append({"id": i, "kind": "dim", "type": typ, "view": view, "refs": refs, "at": at, **kw})
    bb1 = vres["v1"]["bbox"]
    dim("w", "v1", "linear", [R(v1, L1), R(v1, R1)], [100, bb1[3] + 10], orient="h")
    dim("h", "v1", "linear", [R(v1, B1), R(v1, T1)], [bb1[0] - 18, 220], orient="v")
    dim("hz", "v1", "linear", [R(v1, B1), R(v1, C1, "center")], [bb1[0] - 8, 200], orient="v")
    dim("hx", "v1", "linear", [R(v1, L1), R(v1, C1, "center")], [70, bb1[1] - 8], orient="h")
    dim("hd", "v1", "diameter", [R(v1, C1, "circle")], [bb1[2] - 20, bb1[3] - 6])
    bb2 = vres["v2"]["bbox"]
    dim("t", "v2", "linear", [R(v2, [S, "ex1/side/l1"]), R(v2, [S, "ex1/side/l3"])], [bb2[0] - 8, 195], orient="v")
    dim("ft", "v2", "linear", [R(v2, [S, "ex1/side/l4"]), R(v2, [S, "ex1/side/l6"])], [bb2[2] - 6, bb2[3] + 8], orient="h")
    dim("d", "v2", "linear", [R(v2, [S, "ex1/side/l2"]), R(v2, [S, "ex1/side/l6"])], [240, bb2[1] - 10], orient="h")
    dim("h2", "v2", "linear", [R(v2, [S, "ex1/side/l1"]), R(v2, [S, "ex1/side/l5"])], [bb2[2] + 10, 230], orient="v")
    arc = next(ln for ln in v2.lines if ln.get("g") and ln["g"]["t"] == "arc" and any(str(t).startswith("fl1/") for t in ln.get("ft") or []))
    dim("fr", "v2", "radius", [an.make_ref(v2, arc, "circle")], [arc["g"]["c"][0] - 26, arc["g"]["c"][1] + 3])
    dim("ang", "v2", "angle", [R(v2, [S, "ex1/side/l3"]), R(v2, [S, "ex1/side/l4"])], [bb2[2] - 30, 225])
    dim("al", "v2", "aligned", [R(v2, [S, "ex1/side/l2"], "end", 0), R(v2, [S, "ex1/side/l6"], "end", 1)], [250, 250])
    bb3 = vres["v3"]["bbox"]
    dim("sp", "v3", "linear", [R(v3, H1, "center"), R(v3, H2, "center")], [100, bb3[3] + 8], orient="h")
    dim("hd3", "v3", "diameter", [R(v3, H1, "circle")], [60, 140])
    dim("ey", "v3", "linear", [R(v3, ["ex1/side/l3", "ex1/side/l2"]), R(v3, H1, "center")], [bb3[0] - 8, 120], orient="v")
    dim("ex", "v3", "linear", [R(v3, [S, "ex1/side/l3"]), R(v3, H1, "center")], [60, bb3[1] - 8], orient="h")
    # ordinate set from the left edge of the front view
    dim("o0", "v1", "ordinate", [R(v1, L1)], [0, bb1[1] - 20], orient="h")
    dim("o1", "v1", "ordinate", [R(v1, L1), R(v1, C1, "center")], [0, bb1[1] - 20], orient="h")
    dim("o2", "v1", "ordinate", [R(v1, L1), R(v1, R1, "end", 1)], [0, bb1[1] - 20], orient="h")
    A.append({"id": "co1", "kind": "callout", "view": "v1", "ref": R(v1, C1, "circle"), "at": [bb1[2] - 10, bb1[3] + 4]})
    A.append({"id": "co3", "kind": "callout", "view": "v3", "ref": R(v3, H1, "circle"), "at": [50, 150]})
    A.append({"id": "nt", "kind": "note", "text": "Break sharp edges\nGeneral tolerance ISO 2768-m", "at": [40, 40],
              "leader": {"view": "v2", "ref": an.make_ref(v2, arc, "circle")}})
    A.append({"id": "cl", "kind": "centerline", "view": "v2", "refs": [R(v2, None, tag="ex3/side/h3"), R(v2, None, tag="ex3/side/h3")]})
    s["annotations"] = A
    return A


EXPECT0 = {"w": 60, "h": 40, "hz": 25, "hx": 30, "hd": 8, "t": 6, "ft": 6, "d": 40, "h2": 40, "fr": 4, "ang": 90,
           "al": math.hypot(40, 40), "sp": 30, "hd3": 6.4, "ey": 15, "ex": 15, "o0": 0, "o1": 30, "o2": 60}
EXPECT1 = {**EXPECT0, "w": 80, "hx": 40, "t": 8, "ft": 8, "sp": 50, "o1": 40, "o2": 80}
TEXT0 = {"w": "60", "hd": "Ø8", "fr": "R4", "ang": "90°", "al": "56.57", "hd3": "Ø6.4"}


def on_geo(pt, g, tol=0.02):
    if g["t"] == "line":
        return an._seg_dist(tuple(pt), g["a"], g["b"]) < tol
    if g["t"] == "point":
        return math.hypot(pt[0] - g["p"][0], pt[1] - g["p"][1]) < tol
    return math.hypot(pt[0] - g["c"][0], pt[1] - g["c"][1]) < tol


def check_positions(label, p, res, ids):
    """Every linear dimension's extension origins lie on its (re-found) lines / points, radial ones sit on the circle."""
    s, vres, vc = views_of(p)
    bad = []
    for a in s["annotations"]:
        if a["id"] not in ids or a.get("kind") != "dim":
            continue
        r = res["annotations"][a["id"]]
        geos = [an.find_ref(vc[a["view"]], rf) for rf in a["refs"]]
        anc = r.get("anchors") or {}
        if a["type"] in ("linear", "aligned") and len(geos) == 2:
            ok = on_geo(anc["p1"], geos[0]) or on_geo(anc["p1"], geos[1])
            ok = ok and (on_geo(anc["p2"], geos[1]) or on_geo(anc["p2"], geos[0]))
        elif a["type"] in ("radius", "diameter"):
            ok = math.hypot(anc["c"][0] - geos[0]["c"][0], anc["c"][1] - geos[0]["c"][1]) < 0.02 and abs(anc["r"] - geos[0]["r"]) < 0.02
        else:
            continue
        if not ok:
            bad.append(a["id"])
    check(f"{label}: every dimension sits on its re-found geometry", not bad, bad)


def values(res):
    return {k: v.get("value") for k, v in res["annotations"].items()}


def main():
    # ---------------------------------------------------------------- formatting / tolerances (no model)
    check("fmt: 60 / 6.4 / 56.57 / 0", [an.fmt(60.0), an.fmt(6.4), an.fmt(math.hypot(40, 40)), an.fmt(-1e-9)] == ["60", "6.4", "56.57", "0"])
    check("tol sym: ' ±0.1'", an.tol_parts({"kind": "sym", "upper": "0.1"}, 60)[0] == " ±0.1")
    check("tol dev: stacked +0.1 / -0.05", an.tol_parts({"kind": "dev", "upper": "0.1", "lower": "-0.05"}, 60)[1] == ("+0.1", "-0.05"))
    check("tol limits: 60.1 / 59.95 replaces the value", an.tol_parts({"kind": "limits", "upper": "0.1", "lower": "-0.05"}, 60)[1:] == (("60.1", "59.95"), True))
    check("ISO 286: H7 at 50 = +0.025 / 0", an.iso286(50, "H7") == (0.025, 0.0), an.iso286(50, "H7"))
    check("ISO 286: g6 at 20 = -0.007 / -0.020", an.iso286(20, "g6") == (-0.007, -0.02), an.iso286(20, "g6"))
    check("ISO 286: K7 at 25 = +0.006 / -0.015, N7 = -0.007 / -0.028", an.iso286(25, "K7") == (0.006, -0.015) and an.iso286(25, "N7") == (-0.007, -0.028),
          [an.iso286(25, "K7"), an.iso286(25, "N7")])
    check("ISO 286: js6 at 10 = +-0.0045, h11 at 8 = 0 / -0.09", an.iso286(10, "js6") == (0.0045, -0.0045) and an.iso286(8, "h11") == (0.0, -0.09))
    check("ISO 286: unknown class -> None (shows the class only)", an.iso286(20, "ZC9") is None and an.tol_parts({"kind": "fit", "fit": "ZC9"}, 20)[0] == " ZC9")
    check("tol fit: ' H7 (+0.025/0)'", an.tol_parts({"kind": "fit", "fit": "H7"}, 50)[0] == " H7 (+0.025/0)", an.tol_parts({"kind": "fit", "fit": "H7"}, 50)[0])

    # ---------------------------------------------------------------- the fully dimensioned bracket
    p = bracket_drawing()
    dimension_bracket(p)
    res = service.drawing_annotations(p)
    st = {k: v["status"] for k, v in res["annotations"].items()}
    check("bracket: every annotation resolves (ok)", all(v == "ok" for v in st.values()), {k: (v["status"], v.get("msg")) for k, v in res["annotations"].items() if v["status"] != "ok"})
    vals = values(res)
    bad = {k: (vals.get(k), e) for k, e in EXPECT0.items() if vals.get(k) is None or abs(vals[k] - e) > 1e-3}
    check("bracket: model values (60, 40, 25, 30, Ø8, t 6, 40, R4, 90°, 56.57, 30, Ø6.4, 15, ordinates 0/30/60)", not bad, bad)
    texts = {k: res["annotations"][k]["text"] for k in TEXT0}
    check("bracket: dimension texts (60, Ø8, R4, 90°, 56.57, Ø6.4)", texts == TEXT0, texts)
    check("callouts: flange hole 'Ø8 THRU', base holes '2x Ø6.4 THRU' (cut extrudes)",
          res["annotations"]["co1"]["lines"] == ["Ø8 THRU"] and res["annotations"]["co3"]["lines"] == ["2x Ø6.4 THRU"],
          [res["annotations"]["co1"].get("lines"), res["annotations"]["co3"].get("lines")])
    check("label placed with `at` gets an associative `off`", all(res["annotations"][k].get("off") for k in ("w", "hd", "ang", "co1")))
    check_positions("bracket", p, res, set(EXPECT0))
    w_base = next(it for it in res["annotations"]["w"]["items"] if it["t"] == "dim")["base"]
    s, vres, _vc = views_of(p)
    top0 = vres["v1"]["bbox"][3]
    gap0 = w_base[1] - top0
    # auto centre marks: the flange hole (front), the two base holes joined by a centre line (top view), hidden hole axes
    auto = {(m["view"], m["kind"]) for m in res["auto"]}
    check("auto centre marks: circle marks, a centre line between the base holes, hole axes in side views",
          ("v1", "centermark") in auto and ("v3", "centermark") in auto and ("v3", "centerline") in auto and ("v2", "centerline") in auto, sorted(auto))
    cl3 = [m for m in res["auto"] if m["view"] == "v3" and m["kind"] == "centerline" and m["key"].startswith("cl:")]
    check("top view: one centre line through both base holes", len(cl3) == 1, [m["key"] for m in cl3])
    # store the off values the client would write back
    for a in s["annotations"]:
        r = res["annotations"].get(a["id"])
        if r and r.get("off") and a.get("at") and a["kind"] in ("dim", "callout"):
            a["off"] = r["off"]
            del a["at"]
    res_b = service.drawing_annotations(p)
    check("off written back: same layout as with `at`", values(res_b) == vals and all(
        res_b["annotations"][k]["bbox"] == res["annotations"][k]["bbox"] for k in ("w", "hd", "ang", "co1")))

    # hidden centre mark + toggle
    key = next(m["key"] for m in res["auto"] if m["view"] == "v1" and m["kind"] == "centermark")
    p2 = copy.deepcopy(p)
    p2["drawings"][0]["sheets"][0]["annotations"].append({"id": "x1", "kind": "centermark", "view": "v1", "key": key, "hidden": True})
    r2 = service.drawing_annotations(p2)
    check("a removed automatic centre mark stays removed", not any(m["key"] == key and m["view"] == "v1" for m in r2["auto"]))
    p2["drawings"][0]["sheets"][0]["views"][0]["style"]["centerMarks"] = False
    r2 = service.drawing_annotations(p2)
    check("view style centerMarks off: no automatic marks in that view (nor its projected views)", not any(m["view"] in ("v1", "v2", "v3") for m in r2["auto"]),
          sorted({m["view"] for m in r2["auto"]}))

    # annotation edits never project again
    m0 = hlr.STATS["misses"]
    p3 = copy.deepcopy(p)
    ann = next(a for a in p3["drawings"][0]["sheets"][0]["annotations"] if a["id"] == "w")
    ann["off"] = [5.0, 20.0]
    ann["tol"] = {"kind": "sym", "upper": "0.1"}
    r3 = service.drawing_annotations(p3)
    check("editing a dimension (label, tolerance) projects no view again", hlr.STATS["misses"] == m0, [m0, hlr.STATS["misses"]])
    check("tolerance shown: '60 ±0.1'", r3["annotations"]["w"]["text"] == "60 ±0.1", r3["annotations"]["w"]["text"])
    ann["tol"] = {"kind": "dev", "upper": "0.2", "lower": "0"}
    ann["text"] = "2x <>"
    r3 = service.drawing_annotations(p3)
    tx = [it["s"] for it in r3["annotations"]["w"]["items"] if it["t"] == "text"]
    check("text override '2x <>' with a stacked deviation (+0.2 over 0)", tx == ["2x 60", "+0.2", "0"], tx)
    ann.pop("text")
    ann["tol"] = {"kind": "fit", "fit": "h9"}
    r3 = service.drawing_annotations(p3)
    check("fit class with ISO 286 deviations: '60 h9 (0/-0.074)'", r3["annotations"]["w"]["text"] == "60 h9 (0/-0.074)", r3["annotations"]["w"]["text"])

    # ---------------------------------------------------------------- exports
    svg, _n = service.drawing_export(p, "svg")
    sv = svg.decode("utf-8")
    check("SVG export: dimension texts, filled arrows, centre lines", ">60<" in sv and ">Ø8 THRU<" in sv and 'fill="black"' in sv and sv.count("<polygon") > 30, sv.count("<polygon"))
    pdf, _n = service.drawing_export(p, "pdf")
    check("PDF export with annotations", pdf[:5] == b"%PDF-" and len(pdf) > 20000, len(pdf))
    dxf, _n = service.drawing_export(p, "dxf")
    import ezdxf
    from ezdxf.entities.dimstyleoverride import DimStyleOverride
    doc = ezdxf.read(io.StringIO(dxf.decode("utf-8")))
    msp = doc.modelspace()
    dims = list(msp.query("DIMENSION"))
    ndims = sum(1 for a in s["annotations"] if a["kind"] == "dim")
    check("DXF: one DIMENSION entity per dimension, on layer DIM", len(dims) == ndims and all(d.dxf.layer == "DIM" for d in dims), [len(dims), ndims])
    meas = {}
    for d in dims:
        lfac = DimStyleOverride(d).get("dimlfac", 1.0) or 1.0
        m = d.get_measurement()
        if isinstance(m, (int, float)):
            meas[d.dxf.text] = meas.get(d.dxf.text, []) + [round(m * lfac, 4)]
    want = {"60": 60.0, "40": 40.0, "25": 25.0, "Ø8": 8.0, "R4": 4.0, "56.57": 56.5685}
    badm = {t: (meas.get(t), v) for t, v in want.items() if not meas.get(t) or all(abs(m - v) > 1e-3 for m in meas[t])}
    check("DXF: DIMENSION measurements x DIMLFAC = model values (60, 40, 25, Ø8, R4, 56.57)", not badm, badm)
    angs = [d for d in dims if d.dxf.text == "90°"]
    check("DXF: angular dimension measures 90°", angs and abs(angs[0].get_measurement() - 90) < 1e-3 if angs else False)
    layers = {e.dxf.layer for e in msp}
    check("DXF: centre lines on CENTER, notes / callouts on TEXT", "CENTER" in layers and any(e.dxftype() == "TEXT" and e.dxf.layer == "TEXT" and "Break sharp" in e.dxf.text for e in msp))
    dxm, _n = service.drawing_export(p, "dxf", scale="model")
    docm = ezdxf.read(io.StringIO(dxm.decode("utf-8")))
    dm_ = [d for d in docm.modelspace().query("DIMENSION") if d.dxf.text == "60"]
    check("DXF model scale: the 60 dimension measures 60 drawing units", dm_ and abs(dm_[0].get_measurement() * (DimStyleOverride(dm_[0]).get("dimlfac", 1.0) or 1.0) - 60) < 1e-3)

    # ---------------------------------------------------------------- width 60 -> 80, thickness 6 -> 8
    q = copy.deepcopy(p)
    q["parameters"]["w"]["expr"] = "80"
    q["parameters"]["t"]["expr"] = "8"
    res1 = service.drawing_annotations(q)
    st1 = {k: v["status"] for k, v in res1["annotations"].items()}
    check("w 80 / t 8: no annotation orphaned", all(v == "ok" for v in st1.values()), {k: v for k, v in st1.items() if v != "ok"})
    vals1 = values(res1)
    bad = {k: (vals1.get(k), e) for k, e in EXPECT1.items() if vals1.get(k) is None or abs(vals1[k] - e) > 1e-3}
    check("w 80 / t 8: every dimension shows the new value (80, 40 hole x, t 8, flange 8, spacing 50, ordinates 40 / 80)", not bad, bad)
    check("w 80 / t 8: texts follow ('80', 'Ø8 THRU')", res1["annotations"]["w"]["text"] == "80" and res1["annotations"]["co1"]["lines"] == ["Ø8 THRU"])
    check_positions("w 80 / t 8", q, res1, set(EXPECT1))
    _s, vres1, _vc1 = views_of(q)
    w_base1 = next(it for it in res1["annotations"]["w"]["items"] if it["t"] == "dim")["base"]
    check("w 80 / t 8: the width dimension stays the same gap above the (moved) top edge", abs((w_base1[1] - vres1["v1"]["bbox"][3]) - gap0) < 0.01,
          [gap0, w_base1[1] - vres1["v1"]["bbox"][3]])
    co = res1["annotations"]["co1"]["items"][0]["p"][0]
    c1g = an.find_ref(_vc1["v1"], next(a for a in q["drawings"][0]["sheets"][0]["annotations"] if a["id"] == "co1")["ref"])
    check("w 80 / t 8: the callout leader starts on the moved hole", abs(math.hypot(co[0] - c1g["c"][0], co[1] - c1g["c"][1]) - c1g["r"]) < 0.02)

    # ---------------------------------------------------------------- the flange hole removed: its annotations turn orphaned
    q2 = copy.deepcopy(q)
    next(f for f in q2["features"] if f["id"] == "ex3")["suppressed"] = True
    res2 = service.drawing_annotations(q2)
    orph = sorted(k for k, v in res2["annotations"].items() if v["status"] == "orphaned")
    check("flange hole suppressed: its dimensions, ordinate, callout and centre line are orphaned, nothing else",
          orph == sorted(["hz", "hx", "hd", "o1", "co1", "cl"]), orph)
    o = res2["annotations"]["hd"]
    check("orphaned dimension: drawn red at its last place with its last value", o["items"] and all(it.get("color") == an.ORPHAN for it in o["items"])
          and abs(o["value"] - 8) < 1e-6 and o.get("msg"), o.get("msg"))
    q3 = copy.deepcopy(q2)
    del next(f for f in q3["features"] if f["id"] == "ex3")["suppressed"]
    res3 = service.drawing_annotations(q3)
    check("hole back: the annotations re-attach by name", all(v["status"] == "ok" for v in res3["annotations"].values()))
    dx2, _n = service.drawing_export(q2, "dxf")
    d2 = list(ezdxf.read(io.StringIO(dx2.decode("utf-8"))).modelspace().query("DIMENSION"))
    check("DXF: orphaned dimensions get no DIMENSION entity", len(d2) == ndims - 4, [len(d2), ndims - 4])

    # ---------------------------------------------------------------- hole callouts from hole features
    hp = load("drawing_holes.cadproj.json")
    hd = service.drawing_new(hp, "A3", "landscape", "top")["drawing"]
    hp["drawings"] = [hd]
    hs = hd["sheets"][0]
    _s, hv, hvc = views_of(hp)
    v = hvc["v1"]
    want = {"h1/1/wall": ["4x Ø3.4 THRU"], "h2/1/wall": ["M5 - 6H ↧ 6", "Ø4.2 ↧ 8"],
            "h3/1/cbore": ["Ø4.5 THRU", "⌴ Ø8 ↧ 4"], "h4/1/csink": ["Ø5 THRU", "⌵ Ø10 × 90°"]}
    hs["annotations"] = [{"id": f"c{i}", "kind": "callout", "view": "v1", "ref": R(v, None, "circle", tag=t), "off": [12, 12]}
                         for i, t in enumerate(want)]
    hs["annotations"].append({"id": "dm", "kind": "dim", "type": "diameter", "view": "v1", "refs": [R(v, None, "circle", tag="h1/1/wall")], "off": [45, 5]})
    hr = service.drawing_annotations(hp)
    got = {t: hr["annotations"][f"c{i}"].get("lines") for i, t in enumerate(want)}
    check("callout: clearance M3 x4 through = '4x Ø3.4 THRU'", got["h1/1/wall"] == want["h1/1/wall"], got["h1/1/wall"])
    check("callout: tapped M5, tap depth 6, drill 8 = 'M5 - 6H ↧ 6' / 'Ø4.2 ↧ 8'", got["h2/1/wall"] == want["h2/1/wall"], got["h2/1/wall"])
    check("callout: counterbore = 'Ø4.5 THRU' / '⌴ Ø8 ↧ 4'", got["h3/1/cbore"] == want["h3/1/cbore"], got["h3/1/cbore"])
    check("callout: countersink = 'Ø5 THRU' / '⌵ Ø10 × 90°'", got["h4/1/csink"] == want["h4/1/csink"], got["h4/1/csink"])
    check("diameter dimension on the clearance hole = Ø3.4", abs(hr["annotations"]["dm"]["value"] - 3.4) < 1e-6 and hr["annotations"]["dm"]["text"] == "Ø3.4")
    # callout text = the values in the hole dialog (feature fields / ISO table)
    from cad.data.iso_metric import hole_diameter, tap_drill
    check("callout sizes come from the same ISO table as the hole dialog (M3 clearance, M5 tap drill)",
          an.fmt(hole_diameter("M3", "clearance")) == "3.4" and an.fmt(tap_drill("M5", 0.8)) == "4.2")
    hp2 = copy.deepcopy(hp)
    next(f for f in hp2["features"] if f["id"] == "h2")["suppressed"] = True
    hr2 = service.drawing_annotations(hp2)
    stx = {k: v["status"] for k, v in hr2["annotations"].items()}
    check("tapped hole suppressed: its callout turns orphaned, the others stay", stx == {"c0": "ok", "c1": "orphaned", "c2": "ok", "c3": "ok", "dm": "ok"}, stx)
    hp3 = copy.deepcopy(hp)
    hp3["features"] = [f for f in hp3["features"] if f["id"] != "h1"]
    hr3 = service.drawing_annotations(hp3)
    check("clearance hole feature deleted: its callout and dimension turn orphaned",
          hr3["annotations"]["c0"]["status"] == "orphaned" and hr3["annotations"]["dm"]["status"] == "orphaned")
    hp4 = copy.deepcopy(hp)
    next(f for f in hp4["features"] if f["id"] == "h2")["tapDepth"] = "5"
    hr4 = service.drawing_annotations(hp4)
    check("callout follows a hole edit (tap depth 6 -> 5)", hr4["annotations"]["c1"]["lines"][0] == "M5 - 6H ↧ 5", hr4["annotations"]["c1"]["lines"])

    # 8D: labels that overlap are moved apart automatically (layout only); a label the user dragged (manual) stays
    p5 = bracket_drawing()
    s5, _vr, vc5 = views_of(p5)
    v1 = vc5["v1"]
    mk = lambda i, **kw: {"id": i, "kind": "dim", "type": "linear", "view": "v1", "refs": [R(v1, L1), R(v1, R1)], "orient": "h", "off": [0, 12], **kw}  # noqa: E731
    s5["annotations"] = [mk("a"), mk("b"), mk("c", manual=True, off=[0, 12])]
    before = copy.deepcopy(s5["annotations"])
    r5 = service.drawing_annotations(p5)["annotations"]
    rect = lambda k: an._label_rect(r5[k])  # noqa: E731
    boxes = {k: rect(k) for k in "abc"}
    ov = lambda a, b: not (a[2] <= b[0] or b[2] <= a[0] or a[3] <= b[1] or b[3] <= a[1])  # noqa: E731
    check("3 identical dimensions: label boxes no longer overlap", not (ov(boxes["a"], boxes["b"]) or ov(boxes["a"], boxes["c"]) or ov(boxes["b"], boxes["c"])), boxes)
    check("the manual one stays, the others moved", not r5["c"].get("moved") and r5["a"].get("moved") and r5["b"].get("moved") is not None, [r5[k].get("moved") for k in "abc"])
    check("stored annotations unchanged by the layout", s5["annotations"] == before)
    check("values unaffected (60 each)", all(abs(r5[k]["value"] - 60) < 1e-3 for k in "abc"))
    r5b = service.drawing_annotations(p5)["annotations"]
    check("layout is deterministic", {k: r5b[k]["bbox"] for k in "abc"} == {k: r5["bbox"] if False else r5[k]["bbox"] for k in "abc"})

    print("PASSED" if not FAILS else f"FAILED: {len(FAILS)} check(s)")
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
