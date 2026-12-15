"""Quick drawing, sheets and flat DXF (Stage 6D: cad/drawing/auto.py, sheets.py, dxf2d.py).

    .venv/Scripts/python tests/drawing_quick_test.py
Exit code 0 when every check passes. Uses tests/drawing_bracket.cadproj.json (L bracket: flange hole, two base holes,
inner fillet) and tests/drawing_holes.cadproj.json (plate with clearance / tapped / counterbore / countersink holes).
"""
import copy
import io
import json
import math
import os
import re
import sys
import zipfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from cad import service  # noqa: E402
from cad.core import refs  # noqa: E402
from cad.drawing import annotate as an, auto, dxf2d, model as dm, sheets as dsh  # noqa: E402
from cad.model import rebuild  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FAILS = []
try:
    sys.stdout.reconfigure(errors="replace")
except Exception:  # noqa: BLE001
    pass


def check(name, cond, got=None):
    print(("ok    " if cond else "FAIL  ") + name + ("" if got is None else f"   [{json.dumps(got, default=str, ensure_ascii=True)[:400]}]"))
    if not cond:
        FAILS.append(name)


def load(name):
    with open(os.path.join(ROOT, "tests", name), encoding="utf-8") as f:
        return json.load(f)


def quick(name, **kw):
    p = load(name)
    r = service.drawing_quick(p, **kw)
    p["drawings"] = [r["drawing"]]
    return p, r


def hit(a, b, pad=0.0):
    return a[0] < b[2] + pad and b[0] < a[2] + pad and a[1] < b[3] + pad and b[1] < a[3] + pad


def layout_report(p, d, s):
    """(view boxes, annotation rects {id: rect}, resolved) of a sheet: callouts count with their text only (the leader runs
    over the view), dimensions with their extension lines."""
    vres = service.drawing_views(p, d["id"], s["id"])["views"]
    res = service.drawing_annotations(p, d["id"], s["id"], vres=vres)
    vb = {vid: tuple(r["bbox"]) for vid, r in vres.items() if r.get("bbox")}
    rects = {}
    for aid, r in res["annotations"].items():
        if r["kind"] == "callout":
            ts = [it for it in r["items"] if it["t"] == "text"]
            rects[aid] = tuple(an._bbox(ts))
        elif r.get("bbox"):
            rects[aid] = tuple(r["bbox"])
    return vb, rects, res, vres


def inside_frame(rect, s):
    x0, y0, x1, y1 = dm.frame_rect(s)
    return rect[0] >= x0 - 1e-6 and rect[1] >= y0 - 1e-6 and rect[2] <= x1 + 1e-6 and rect[3] <= y1 + 1e-6


def no_overlaps(p, d, s, tag):
    vb, rects, res, _v = layout_report(p, d, s)
    x0, y0, x1, y1 = dm.frame_rect(s)
    title = (x1 - dm.TITLE_W, y0, x1, y0 + dm.TITLE_H)
    ids = list(vb)
    clash = [(a, b) for i, a in enumerate(ids) for b in ids[i + 1:] if hit(vb[a], vb[b])]
    check(f"{tag}: no two view boxes overlap", not clash, clash)
    check(f"{tag}: views inside the frame, clear of the title block", all(inside_frame(r, s) and not hit(r, title) for r in vb.values()), vb)
    bad = []
    for aid, rect in rects.items():
        a = next(x for x in s["annotations"] if x["id"] == aid)
        if not inside_frame(rect, s) or hit(rect, title):
            bad.append((aid, "frame / title"))
        for vid, v in vb.items():
            own = a.get("view") == vid
            if a["kind"] == "callout" or not own:
                if hit(rect, v, -0.3):
                    bad.append((aid, "view " + vid))
    ids = list(rects)
    for i, a in enumerate(ids):
        for b in ids[i + 1:]:
            if hit(rects[a], rects[b], -0.2):
                bad.append((a, b))
    check(f"{tag}: no overlapping labels / dimension lines / views", not bad, bad)
    check(f"{tag}: nothing orphaned", all(r["status"] == "ok" for r in res["annotations"].values()),
          {k: r.get("msg") for k, r in res["annotations"].items() if r["status"] != "ok"})
    return vb, rects, res


# =========================================================================== quick drawing: bracket
p, r = quick("drawing_bracket.cadproj.json")
d = r["drawing"]
s = d["sheets"][0]
check("bracket: A4 landscape, 4 views (front, right, top, iso), first angle", s["size"] == "A4" and s["orientation"] == "landscape"
      and [v["kind"] for v in s["views"]] == ["base", "projected", "projected", "iso"] and d["projection"] == "first", [s["size"], s["orientation"]])
check("bracket: standard scale, report without warnings", dm.parse_scale(s["views"][0]["scale"]) > 0 and not r["report"]["warnings"], r["report"])
vb, rects, res = no_overlaps(p, d, s, "bracket")
dims = [a for a in s["annotations"] if a["kind"] == "dim"]
vals = {a["id"]: res["annotations"][a["id"]] for a in dims}
check("bracket: three overall dimensions 60 / 40 / 40", sorted(round(v["value"], 3) for v in vals.values()) == [40.0, 40.0, 60.0],
      {k: v["value"] for k, v in vals.items()})
check("bracket: width (h), height (v), depth (v of the top view)", sorted((a["view"], a["orient"]) for a in dims) == [("v1", "h"), ("v1", "v"), ("v3", "v")],
      [(a["view"], a["orient"]) for a in dims])
calls = [a for a in s["annotations"] if a["kind"] == "callout"]
texts = sorted(res["annotations"][a["id"]]["text"] for a in calls)
check("bracket: hole callouts (flange hole, base holes)", texts == ["2x \u00d86.4 THRU", "\u00d88 THRU"], texts)
check("bracket: centre marks on (automatic, orthographic views only)", {m["view"] for m in res["auto"]} >= {"v1", "v3"} and all(m["view"] != "v4" for m in res["auto"]),
      sorted({m["view"] for m in res["auto"]}))
check("bracket: title block filled (name, material, scale, date, sheet 1 / 1)",
      (lambda tv: tv["title"] == "Drawing Bracket" and tv["material"] == "PLA" and tv["scale"] == s["views"][0]["scale"] and tv["sheet"] == "1 / 1"
       and re.match(r"\d{4}-\d\d-\d\d", tv["date"]))(dm.title_values(p, d, s)))
check("bracket: associative (names, not positions): every dim ref carries ft names", all(all(rf.get("ft") for rf in a["refs"]) for a in dims))
# the dimensions follow the model: width 60 -> 80
p2 = copy.deepcopy(p)
p2["parameters"]["w"]["expr"] = "80"
res2 = service.drawing_annotations(p2, d["id"], "s1")
check("bracket: the overall width follows w = 80, nothing orphaned", any(abs(x["value"] - 80) < 1e-6 for x in res2["annotations"].values() if x["kind"] == "dim")
      and all(x["status"] == "ok" for x in res2["annotations"].values()), {k: (x["status"], x.get("value")) for k, x in res2["annotations"].items()})
check("the project passed in was not changed", "drawings" not in load("drawing_bracket.cadproj.json"))

# =========================================================================== quick drawing: hole plate (flat part: the largest silhouette is the main view)
p, r = quick("drawing_holes.cadproj.json")
d = r["drawing"]
s = d["sheets"][0]
check("plate: main view = top (largest silhouette)", s["views"][0]["dir"] == "top", s["views"][0]["dir"])
vb, rects, res = no_overlaps(p, d, s, "plate")
texts = sorted(res["annotations"][a["id"]]["text"] for a in s["annotations"] if a["kind"] == "callout")
check("plate: a callout for each of the 4 hole features", len(texts) == 4 and any(t.startswith("4x") for t in texts) and any(t.startswith("M5") for t in texts)
      and any("\u2334" in t or "\u2335" in t or "\u00d710 \u00d7 90" in t or "90\u00b0" in t for t in texts), texts)
dv = sorted(round(x["value"], 3) for x in res["annotations"].values() if x["kind"] == "dim")
check("plate: overall 100 x 50 x 10", dv == [10.0, 50.0, 100.0], dv)

# third angle, forced size / orientation
p3, r3 = quick("drawing_bracket.cadproj.json", size="A3", orientation="portrait", projection="third")
s3 = r3["drawing"]["sheets"][0]
check("forced A3 portrait, third angle: the top view sits above the front view", s3["size"] == "A3" and s3["orientation"] == "portrait"
      and s3["views"][2]["side"] == "top" and s3["views"][2]["at"][1] > s3["views"][0]["at"][1])
no_overlaps(p3, r3["drawing"], s3, "third angle")
# a section fixture (no holes in the main silhouette at all) still lays out
ps, rs = quick("drawing_section.cadproj.json")
no_overlaps(ps, rs["drawing"], rs["drawing"]["sheets"][0], "section fixture")

# a big part gets a bigger sheet
big = load("drawing_bracket.cadproj.json")
big["parameters"]["w"]["expr"] = "400"
big["parameters"]["d"]["expr"] = "300"
big["parameters"]["h"]["expr"] = "250"
rb = service.drawing_quick(big)
sb = rb["drawing"]["sheets"][0]
check("a 400 x 300 x 250 part: bigger sheet, scale 1:2 or better", sb["size"] in ("A3", "A2", "A1") and dm.parse_scale(sb["views"][0]["scale"]) >= 0.5, [sb["size"], sb["views"][0]["scale"]])
# a small part gets enlarged
tiny = load("drawing_bracket.cadproj.json")
for k, v in (("w", "12"), ("d", "8"), ("h", "8"), ("t", "1.5")):
    tiny["parameters"][k]["expr"] = v
rt = service.drawing_quick(tiny)
check("a 12 mm part: A4, enlarged", rt["drawing"]["sheets"][0]["size"] == "A4" and dm.parse_scale(rt["drawing"]["sheets"][0]["views"][0]["scale"]) >= 2, rt["drawing"]["sheets"][0]["views"][0]["scale"])
try:
    service.drawing_quick({"format": "cadproj", "version": 1, "name": "Empty", "features": []})
    check("an empty model is refused", False)
except Exception as exc:  # noqa: BLE001
    check("an empty model is refused with a plain message", "Nothing to draw" in str(exc), str(exc))

# =========================================================================== sheets
p, r = quick("drawing_bracket.cadproj.json")
d = r["drawing"]


def sheet_op(p, d, op, **a):
    out = service.drawing_sheet_op(p, d["id"], op, a)
    p2 = copy.deepcopy(p)
    p2["drawings"] = [out["drawing"]]
    return p2, out["drawing"], out["result"]


p, d, res_ = sheet_op(p, d, "add", size="A3", name="Details")
check("add a sheet: id s2, A3, title copied, own name", len(d["sheets"]) == 2 and d["sheets"][1]["id"] == "s2" and d["sheets"][1]["size"] == "A3" and d["sheets"][1]["name"] == "Details"
      and d["sheets"][1]["views"] == [] and d["sheets"][1]["title"] == d["sheets"][0]["title"], res_)
tv = dm.title_values(p, d, d["sheets"][1])
check("title block: sheet 2 / 2 (and 1 / 2 on the first)", tv["sheet"] == "2 / 2" and dm.title_values(p, d, d["sheets"][0])["sheet"] == "1 / 2", tv["sheet"])
# move the iso view (family = just itself, it hangs under v1: the whole family v1..v4 goes)
fam = dsh.family(d["sheets"][0], "v4")
check("a view's family = its root and everything derived from it", fam == ["v1", "v2", "v3", "v4"], fam)
p_copy, d_copy, tr = sheet_op(p, d, "transfer", sheet="s1", to="s2", view="v1", copy=True)
check("copy to another sheet: both sheets have the family and its annotations", len(d_copy["sheets"][0]["views"]) == 4 and len(d_copy["sheets"][1]["views"]) == 4
      and len(d_copy["sheets"][1]["annotations"]) == len(d_copy["sheets"][0]["annotations"]) > 0, tr)
vres_c = service.drawing_views(p_copy, d_copy["id"], "s2")["views"]
check("the copy builds (all views, no errors)", all(not x.get("error") for x in vres_c.values()) and len(vres_c) == 4)
p_mv, d_mv, tr = sheet_op(p, d, "transfer", sheet="s1", to="s2", view="v2", copy=False)
check("move: the whole family leaves sheet 1 (v2 is projected from v1)", d_mv["sheets"][0]["views"] == [] and d_mv["sheets"][0]["annotations"] == [] and len(d_mv["sheets"][1]["views"]) == 4, tr)
res_mv = service.drawing_annotations(p_mv, d_mv["id"], "s2")
check("moved annotations still resolve on the new sheet", res_mv["annotations"] and all(x["status"] == "ok" for x in res_mv["annotations"].values()))
# ids that clash are renumbered
p_c2, d_c2, tr = sheet_op(p_copy, d_copy, "transfer", sheet="s1", to="s2", view="v1", copy=True)
ids = [v["id"] for v in d_c2["sheets"][1]["views"]]
check("a second copy onto a sheet that has the ids: renumbered, parents follow", len(set(ids)) == 8 and all(v.get("parent") in ids for v in d_c2["sheets"][1]["views"] if v.get("parent")), ids)
aid = [a["id"] for a in d_c2["sheets"][1]["annotations"]]
check("annotation ids stay unique", len(set(aid)) == len(aid))

# rename / reorder / delete
p_r, d_r, _x = sheet_op(p, d, "rename", sheet="s2", name="Section A")
p_m, d_m, _x = sheet_op(p_r, d_r, "move", sheet="s2", index=0)
check("rename + reorder", d_r["sheets"][1]["name"] == "Section A" and [x["id"] for x in d_m["sheets"]] == ["s2", "s1"])
p_d, d_d, _x = sheet_op(p_m, d_m, "delete", sheet="s2")
check("delete a sheet", [x["id"] for x in d_d["sheets"]] == ["s1"])
try:
    service.drawing_sheet_op(p_d, d_d["id"], "delete", {"sheet": "s1"})
    check("the last sheet cannot be deleted", False)
except Exception as exc:  # noqa: BLE001
    check("the last sheet cannot be deleted", "at least one" in str(exc), str(exc))

# multi-page PDF: sheet 1 A4 landscape, sheet 2 A3 landscape
data, fname = service.drawing_export(p_copy, "pdf", d_copy["id"], "all")
pages = len(re.findall(rb"/Type\s*/Page\b", data))
boxes = [[float(x) for x in m.groups()] for m in re.finditer(rb"/MediaBox\s*\[\s*0\s+0\s+([\d.]+)\s+([\d.]+)\s*\]", data)]
mm = lambda pt: pt / 72.0 * 25.4   # noqa: E731
check("2-sheet drawing -> 2-page PDF", pages == 2 and fname.endswith(".pdf"), [pages, fname])
check("page sizes = the sheets (A4 297 x 210, A3 420 x 297)", len(boxes) == 2 and abs(mm(boxes[0][0]) - 297) < 0.5 and abs(mm(boxes[0][1]) - 210) < 0.5
      and abs(mm(boxes[1][0]) - 420) < 0.5 and abs(mm(boxes[1][1]) - 297) < 0.5, [[round(mm(x), 1) for x in b] for b in boxes])
one, fn1 = service.drawing_export(p_copy, "pdf", d_copy["id"], "s2")
check("one sheet = one page, named with the sheet id", len(re.findall(rb"/Type\s*/Page\b", one)) == 1 and "s2" in fn1, fn1)
zdata, zname = service.drawing_export(p_copy, "dxf", d_copy["id"], "all")
zf = zipfile.ZipFile(io.BytesIO(zdata))
check("DXF of all sheets = zip with one file per sheet", zname.endswith(".zip") and len(zf.namelist()) == 2 and all(n.endswith(".dxf") for n in zf.namelist()), zf.namelist())
zdata, zname = service.drawing_export(p_copy, "svg", d_copy["id"], "all")
check("SVG of all sheets = zip", len(zipfile.ZipFile(io.BytesIO(zdata)).namelist()) == 2)

# resize: views stay, clamp when they would fall off
pq, rq = quick("drawing_bracket.cadproj.json", size="A3", orientation="landscape")
dq = rq["drawing"]
sq = dq["sheets"][0]
before = {v["id"]: list(v["at"]) for v in sq["views"]}
p_big, d_big, moved = sheet_op(pq, dq, "resize", sheet="s1", size="A2")
check("A3 -> A2: nothing moves", moved["moved"] == {} and {v["id"]: v["at"] for v in d_big["sheets"][0]["views"]} == before, moved)
p_sm, d_sm, moved = sheet_op(pq, dq, "resize", sheet="s1", size="A4", orientation="portrait")
ssm = d_sm["sheets"][0]
vres = service.drawing_views(p_sm, d_sm["id"], "s1")["views"]
check("A3 -> A4 portrait: the views that would fall off were moved into the frame", moved["moved"] and all(inside_frame(tuple(x["bbox"]), ssm) for x in vres.values()),
      [moved, {k: x["bbox"] for k, x in vres.items()}])
al = dm.at_of(next(v for v in ssm["views"] if v["id"] == "v2"), dm.views_by_id(ssm))
check("aligned views stay aligned after the clamp", abs(al[1] - dm.at_of(ssm["views"][0], dm.views_by_id(ssm))[1]) < 1e-6)

# =========================================================================== flat DXF
import ezdxf  # noqa: E402


def dist_entity(e, pt):
    t = e.dxftype()
    if t == "LINE":
        a, b = (e.dxf.start.x, e.dxf.start.y), (e.dxf.end.x, e.dxf.end.y)
        dx, dy = b[0] - a[0], b[1] - a[1]
        L2 = dx * dx + dy * dy
        k = max(0.0, min(1.0, ((pt[0] - a[0]) * dx + (pt[1] - a[1]) * dy) / L2)) if L2 else 0.0
        return math.hypot(pt[0] - a[0] - k * dx, pt[1] - a[1] - k * dy)
    c = (e.dxf.center.x, e.dxf.center.y)
    dr = abs(math.hypot(pt[0] - c[0], pt[1] - c[1]) - e.dxf.radius)
    if t == "CIRCLE":
        return dr
    if t == "ARC":
        ang = math.degrees(math.atan2(pt[1] - c[1], pt[0] - c[0])) % 360
        a0, a1 = e.dxf.start_angle % 360, e.dxf.end_angle % 360
        if (ang - a0) % 360 <= (a1 - a0) % 360 + 1e-9:
            return dr
        return 1e9
    return 1e9


proj = load("drawing_bracket.cadproj.json")
state, _st, _v, _e = rebuild(proj)
body = state.bodies[0]["shape"]
import cadquery as cq  # noqa: E402
faces = [f for f in cq.Workplane().add(body).faces().vals() if f.geomType() == "PLANE" and len(f.innerWires()) >= 1]
check("the bracket has flat faces with holes", len(faces) >= 2, len(faces))
tags = dict(zip([id(f) for f in faces], range(len(faces))))
done = 0
for f in faces:
    c = f.Center()
    n = f.normalAt(c)
    item = {"p": [c.x, c.y, c.z], "n": [n.x, n.y, n.z], "body": state.bodies[0]["id"]}
    data, fname = service.export_dxf2d(proj, face=item)
    doc = ezdxf.read(io.StringIO(data.decode("utf-8")))
    ents = list(doc.modelspace())
    edges = f.Edges()
    plane = dxf2d.face_plane(f)
    kinds = sorted(e.dxftype() for e in ents)
    exp = sorted({"LINE": "LINE", "CIRCLE": "ARC"}.get(e.geomType(), "X") if not (e.geomType() == "CIRCLE" and e.startPoint().sub(e.endPoint()).Length < 1e-7) else "CIRCLE" for e in edges)
    worst = 0.0
    for e in edges:
        for k in (0.0, 0.25, 0.5, 0.75, 1.0):
            q = e.positionAt(k)
            pt = plane.to2d((q.x, q.y, q.z))
            worst = max(worst, min(dist_entity(x, pt) for x in ents))
    circles = sorted(round(e.dxf.radius, 4) for e in ents if e.dxftype() == "CIRCLE")
    exp_c = sorted(round(e.radius(), 4) for e in edges if e.geomType() == "CIRCLE" and e.startPoint().sub(e.endPoint()).Length < 1e-7)
    inner_layers = sorted({e.dxf.layer for e in ents})
    check(f"face DXF {done}: {len(edges)} edges -> same entity kinds, every OCCT edge within 0.01 mm of an entity",
          kinds == exp and worst < 0.01 and circles == exp_c, [kinds, exp, worst])
    check(f"face DXF {done}: circle holes are real CIRCLEs, layers OUTLINE / INNER, units mm", circles and set(inner_layers) <= {"OUTLINE", "INNER"} and "INNER" in inner_layers
          and doc.header["$INSUNITS"] == 4, [circles, inner_layers])
    xs = [v for e in ents for v in ((e.dxf.start.x, e.dxf.end.x) if e.dxftype() == "LINE" else (e.dxf.center.x - e.dxf.radius, e.dxf.center.x + e.dxf.radius))]
    done += 1
    if done >= 2:
        break
try:
    service.export_dxf2d(proj, face={"tag": "ex1/side/l4"} if False else {"p": [0, 0, 0], "n": [1, 0, 0], "body": "nonexistent"})
    check("a face that does not exist is refused", False)
except Exception as exc:  # noqa: BLE001
    check("a face that does not exist is refused", True, str(exc)[:80])
# the face is found again by its name after a parameter change (tag only)
data, _n = service.export_dxf2d(proj, face={"tag": "ex1/end"})
check("face by name only (tag ex1/end)", b"OUTLINE" in data)
# a face that is not flat
cyl = {"format": "cadproj", "version": 1, "name": "Cyl", "features": [{"id": "c1", "type": "cylinder", "diameter": 10, "height": 20}]}
try:
    service.export_dxf2d(cyl, face={"tag": "c1/side"})
    check("a curved face is refused", False)
except Exception as exc:  # noqa: BLE001
    check("a curved face is refused with a plain message", "flat" in str(exc).lower(), str(exc)[:100])

# sketch DXF: sk2 = two base holes (circles) + sk1 the L profile (lines and an arc)
for sk in ("sk1", "sk2", "sk3"):
    data, fname = service.export_dxf2d(proj, sketch=sk)
    doc = ezdxf.read(io.StringIO(data.decode("utf-8")))
    ents = list(doc.modelspace())
    f = next(x for x in proj["features"] if x["id"] == sk)
    solved = rebuild(proj)[0].sketches[sk]
    exp = [(eid, e) for eid, e in __import__("cad.sketchgeo", fromlist=["x"]).sketch_edges(solved["data"], solved["plane"])]
    plane = solved["plane"]
    worst = 0.0
    for _eid, e in exp:
        for k in (0.0, 0.3, 0.5, 1.0):
            q = e.positionAt(k)
            worst = max(worst, min(dist_entity(x, plane.to2d((q.x, q.y, q.z))) for x in ents))
    nc = sum(1 for e in f["entities"] if not e.get("construction") and e["type"] in ("line", "circle", "arc"))
    check(f"sketch DXF {sk}: {nc} curves -> {len(ents)} entities, within 0.01 mm of the sketch edges, layer SKETCH", len(ents) == nc and worst < 0.01
          and all(e.dxf.layer == "SKETCH" for e in ents), [len(ents), nc, worst])
    if sk != "sk1":
        check(f"sketch DXF {sk}: circles stay CIRCLE", sum(1 for e in ents if e.dxftype() == "CIRCLE") == sum(1 for e in f["entities"] if e["type"] == "circle" and not e.get("construction")))
try:
    service.export_dxf2d(proj, sketch="nope")
    check("unknown sketch refused", False)
except Exception as exc:  # noqa: BLE001
    check("unknown sketch refused", "not found" in str(exc), str(exc))

print()
if FAILS:
    print(f"{len(FAILS)} FAILED:")
    for f in FAILS:
        print("  -", f)
    sys.exit(1)
print("all drawing quick checks passed")
