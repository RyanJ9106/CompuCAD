"""2D drawings (Stage 6.0, cad/drawing/): views, alignment, names, sheet, PDF / DXF / SVG / PNG export, cache, fallback.

    .venv/Scripts/python tests/drawing_test.py
Exit code 0 when every check passes. Uses tests/drawing_bracket.cadproj.json (an L bracket with two hidden base holes,
a flange hole and an inner fillet). The heavy-part timing uses projects/LGA4677 CPU Storage Tray.cadproj.json when it
exists (read only), else a generated plate with many filleted pockets.
"""
import copy
import io
import json
import os
import re
import sys
import time
import zlib

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from cad import service  # noqa: E402
from cad.drawing import hlr, model as dm  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FAILS = []


def check(name, cond, got=None):
    print(("ok    " if cond else "FAIL  ") + name + ("" if got is None else f"   [{json.dumps(got, default=str)[:300]}]"))
    if not cond:
        FAILS.append(name)


def load(path):
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def bracket(w=None, scale=None, projection="first"):
    p = load(os.path.join(ROOT, "tests", "drawing_bracket.cadproj.json"))
    if w is not None:
        p["parameters"]["w"]["expr"] = str(w)
    d = service.drawing_new(p, "A3", "landscape", "front", projection)["drawing"]
    s = d["sheets"][0]
    if scale:
        s["views"][0]["scale"] = scale
    a = s["views"][0]["at"]
    s["views"] += [{"id": "v2", "kind": "projected", "parent": "v1", "side": "right", "at": [a[0] + 170, 0]},
                   {"id": "v3", "kind": "projected", "parent": "v1", "side": "bottom", "at": [0, a[1] - 130]},
                   {"id": "v4", "kind": "iso", "parent": "v1", "at": [a[0] + 170, a[1] - 130], "scale": "1:1"}]
    p["drawings"] = [d]
    return p


def all_lines(v, sets=("visible", "hidden")):
    return [ln for k in sets for ln in v.get(k, [])]


def pdf_segments(data):
    """(x0, y0, x1, y1) of every 'x y m x y l' pair in the PDF's (deflated) content streams."""
    out = []
    for m in re.finditer(rb"stream\r?\n(.*?)\r?\nendstream", data, re.S):
        raw = m.group(1)
        try:
            raw = zlib.decompress(raw)
        except zlib.error:
            pass
        toks = raw.split()
        for i in range(len(toks) - 5):
            if toks[i + 2] == b"m" and toks[i + 5] == b"l":
                try:
                    out.append(tuple(float(t) for t in (toks[i], toks[i + 1], toks[i + 3], toks[i + 4])))
                except ValueError:
                    pass
    return out


def main():
    # ---------------------------------------------------------------- new drawing defaults
    p = bracket()
    d = p["drawings"][0]
    v1 = d["sheets"][0]["views"][0]
    check("new drawing: A3 landscape first angle, base front view", d["sheets"][0]["size"] == "A3" and d["projection"] == "first" and v1["dir"] == "front", v1)
    check("new drawing: standard scale picked", v1["scale"] in [dm.fmt_scale(a / b) for a, b in dm.STANDARD_SCALES], v1["scale"])

    t0 = time.perf_counter()
    r = service.drawing_views(p)["views"]
    t_first = (time.perf_counter() - t0) * 1000
    for vid in ("v1", "v2", "v3", "v4"):
        check(f"view {vid} computed (exact, no error)", "error" not in r[vid] and not r[vid]["approx"] and r[vid]["visible"], {k: r[vid].get(k) for k in ("error", "approx", "ms")})
    print(f"      bracket: 4 views {t_first:.0f} ms (incl. worker start), per view " + ", ".join(f"{k} {r[k]['ms']} ms" for k in r))

    # ---------------------------------------------------------------- alignment of projected views
    b1, b2, b3 = r["v1"]["bbox"], r["v2"]["bbox"], r["v3"]["bbox"]
    check("right view lines up with the front view (y within 0.01)", abs(b1[1] - b2[1]) < 0.01 and abs(b1[3] - b2[3]) < 0.01, [b1, b2])
    check("top view (below, first angle) lines up with the front view (x within 0.01)", abs(b1[0] - b3[0]) < 0.01 and abs(b1[2] - b3[2]) < 0.01, [b1, b3])
    s = r["v1"]["scale"]
    check("front view size = model size x scale", abs((b1[2] - b1[0]) - 60 * s) < 0.01 and abs((b1[3] - b1[1]) - 40 * s) < 0.01, b1)
    # flange hole centre (z = 25) at the same height in front (circle centre) and side view (hidden lines z 21 / 29)
    circ = [ln for ln in r["v1"]["visible"] if ln.get("g") and ln["g"]["t"] == "circle"]
    check("flange hole is a visible circle in the front view, named by its feature", len(circ) == 1 and any("ex3/" in t for t in circ[0].get("ft", [])), circ[0].get("ft") if circ else None)
    if circ:
        cy = circ[0]["g"]["c"][1]
        ys = sorted({round(ln["p"][0][1], 4) for ln in r["v2"]["hidden"] if abs(ln["p"][0][1] - ln["p"][-1][1]) < 1e-6})
        check("flange hole hidden in the side view at the circle's height (+-r)", any(abs(y - (cy + 4 * s)) < 0.01 for y in ys) and any(abs(y - (cy - 4 * s)) < 0.01 for y in ys), [cy, ys])
    # view frames: first angle right view = seen from the left (eye -X); third angle = from the right
    views = dm.views_by_id(d["sheets"][0])
    check("first angle: view placed right looks from the left", dm.basis_of(views["v2"], views, "first")[2] == (-1.0, 0.0, 0.0), dm.basis_of(views["v2"], views, "first"))
    check("first angle: view placed below looks from above", dm.basis_of(views["v3"], views, "first")[2] == (0.0, 0.0, 1.0))
    check("third angle: view placed right looks from the right", dm.basis_of(views["v2"], views, "third")[2] == (1.0, 0.0, 0.0))
    p3 = bracket(projection="third")
    r3 = service.drawing_views(p3)["views"]
    check("third angle drawing computes and aligns", abs(r3["v1"]["bbox"][1] - r3["v2"]["bbox"][1]) < 0.01 and "error" not in r3["v3"], [r3["v1"]["bbox"], r3["v2"]["bbox"]])
    # dragging the parent moves aligned children, a child keeps the parent's y
    p2 = copy.deepcopy(p)
    sv = p2["drawings"][0]["sheets"][0]["views"]
    sv[0]["at"] = [sv[0]["at"][0] + 10, sv[0]["at"][1] + 7]
    sv[1]["at"] = [sv[1]["at"][0] + 5, 0]
    r2 = service.drawing_views(p2)["views"]
    check("moved parent: right view follows in y, top view in x", abs(r2["v2"]["bbox"][1] - r2["v1"]["bbox"][1]) < 0.01 and abs(r2["v3"]["bbox"][0] - r2["v1"]["bbox"][0]) < 0.01)
    check("moving views never projects again (cache hits)", all(r2[k]["cached"] for k in r2), {k: r2[k]["cached"] for k in r2})

    # ---------------------------------------------------------------- hidden holes, styles
    hid = r["v1"]["hidden"]
    base_holes = [ln for ln in hid if ln.get("tag", "").startswith("ex2/") or any(t.startswith("ex2/") for t in ln.get("ft", []))]
    check("base holes are in the front view's hidden set", len(base_holes) >= 4, len(base_holes))
    check("no hidden line duplicates a visible one", not any(ln["p"] == v["p"] for ln in hid for v in r["v1"]["visible"]))
    check("iso view: no hidden lines by default", r["v4"]["hidden"] == [] and r["v4"]["visible"])
    check("tangent edges off by default", all(r[k]["tangent"] == [] for k in r))
    pt = copy.deepcopy(p)
    pt["drawings"][0]["sheets"][0]["views"][0]["style"] = {"hidden": False, "tangent": True}
    rt = service.drawing_views(pt, views=["v1", "v2", "v3"])["views"]
    check("style: hidden off / tangent on per view (children inherit)", rt["v1"]["hidden"] == [] and rt["v2"]["hidden"] == [] and len(rt["v3"]["tangent"]) >= 1, [len(rt["v3"]["tangent"])])

    # ---------------------------------------------------------------- names on every line
    unnamed = []
    for vid, v in r.items():
        for ln in all_lines(v, ("visible", "hidden")) + rt["v3"]["tangent"]:
            if not ln.get("ft") and not ln.get("tag"):
                unnamed.append((vid, ln["kind"], ln["p"][0]))
    check("every line maps to a model edge name (ft) or a face name (silhouette)", not unnamed, unnamed[:5])
    sil = [ln for v in r.values() for ln in all_lines(v) if ln["kind"] == "outline"]
    check("silhouettes carry the face's name", sil and all(ln.get("tag") for ln in sil), len(sil))

    # ---------------------------------------------------------------- width change
    pw = bracket(w=80)
    pw["drawings"][0]["sheets"][0]["views"] = p["drawings"][0]["sheets"][0]["views"]   # same views, new model
    rw = service.drawing_views(pw)["views"]
    bw = rw["v1"]["bbox"]
    check("width 60 -> 80: front view grows by 20 x scale", abs((bw[2] - bw[0]) - (b1[2] - b1[0]) - 20 * s) < 0.01, [b1, bw])
    check("width change: views projected again (not cached), top view follows", not rw["v1"]["cached"] and abs(rw["v3"]["bbox"][2] - rw["v3"]["bbox"][0] - 80 * s) < 0.01)
    circ_w = [ln for ln in rw["v1"]["visible"] if ln.get("g") and ln["g"]["t"] == "circle"]
    check("width change: the flange hole (at w / 2) stays centred", circ_w and abs(circ_w[0]["g"]["c"][0] - (bw[0] + bw[2]) / 2) < 0.01)

    # ---------------------------------------------------------------- sheet + title block
    fr = service.drawing_sheet(p)
    check("sheet A3 landscape = 420 x 297, frame 20 / 10 margins", (fr["w"], fr["h"]) == (420.0, 297.0) and fr["frame"] == [20.0, 10.0, 410.0, 287.0], fr["frame"])
    tv = fr["title"]
    check("title block filled from the project", tv["title"] == "Drawing Bracket" and tv["material"] == "PLA" and tv["scale"] == v1["scale"] and tv["sheet"] == "1 / 1" and re.match(r"\d{4}-\d\d-\d\d", tv["date"]), tv)
    texts = {it["s"] for it in fr["items"] if it["t"] == "text"}
    check("title block shows the values", {"Drawing Bracket", "PLA", v1["scale"]} <= texts)

    # ---------------------------------------------------------------- PDF true scale
    p50 = bracket(w=50, scale="1:1")
    data, fn = service.drawing_export(p50, "pdf")
    mb = re.search(rb"/MediaBox\s*\[\s*0\s+0\s+([\d.]+)\s+([\d.]+)\s*\]", data)
    pw_, ph_ = (float(mb.group(1)), float(mb.group(2))) if mb else (0, 0)
    check("PDF page is exactly 420 x 297 mm", abs(pw_ * 25.4 / 72 - 420) < 0.01 and abs(ph_ * 25.4 / 72 - 297) < 0.01, [pw_, ph_])
    segs = pdf_segments(data)
    fifty = [sg for sg in segs if abs(sg[1] - sg[3]) < 1e-3 and abs(abs(sg[2] - sg[0]) * 25.4 / 72 - 50.0) < 0.01]
    check("a 50 mm edge at 1:1 measures 50 mm in the PDF", len(fifty) >= 1, [len(segs), fifty[:2]])
    check("PDF embeds its font", b"/FontFile2" in data or b"/FontFile" in data)

    # ---------------------------------------------------------------- DXF
    import ezdxf
    data, fn = service.drawing_export(p, "dxf")
    doc = ezdxf.read(io.StringIO(data.decode("utf-8")))
    layers = {l.dxf.name for l in doc.layers}
    check("DXF has layers VISIBLE / HIDDEN / CENTER / DIM / TEXT / BORDER", {"VISIBLE", "HIDDEN", "CENTER", "DIM", "TEXT", "BORDER"} <= layers, sorted(layers))
    msp = doc.modelspace()
    circles = msp.query("CIRCLE[layer=='VISIBLE']")
    arcs = msp.query("ARC")
    check("DXF: holes are real CIRCLE entities, the fillet a real ARC", len(circles) >= 3 and len(arcs) >= 1, [len(circles), len(arcs)])
    check("DXF: hidden lines on HIDDEN, title text on TEXT", len(msp.query("LINE[layer=='HIDDEN']")) > 0 and len(msp.query("TEXT[layer=='TEXT']")) > 5)
    rad = sorted({round(c.dxf.radius, 4) for c in circles})
    check("DXF circle radii at paper size (scale x 3.2 / 4)", round(3.2 * s, 4) in rad and round(4 * s, 4) in rad, rad)
    data_m, _ = service.drawing_export(p, "dxf", scale="model")
    doc_m = ezdxf.read(io.StringIO(data_m.decode("utf-8")))
    radm = sorted({round(c.dxf.radius, 4) for c in doc_m.modelspace().query("CIRCLE[layer=='VISIBLE']")})
    check("DXF model 1:1 option: hole radii at model size", 3.2 in radm and 4.0 in radm, radm)

    # ---------------------------------------------------------------- SVG / PNG
    data, fn = service.drawing_export(p, "svg")
    check("SVG export: 420 x 297 mm page", b'width="420.0mm"' in data and b"<circle" in data)
    data, fn = service.drawing_export(p, "png")
    check("PNG export", data[:8] == b"\x89PNG\r\n\x1a\n" and len(data) > 10000)

    # ---------------------------------------------------------------- cache
    t0 = time.perf_counter()
    rc = service.drawing_views(p)["views"]
    tc = (time.perf_counter() - t0) * 1000
    check("second request: every view from the cache", all(rc[k]["cached"] for k in rc), {k: rc[k]["cached"] for k in rc})
    print(f"      cached request (4 views, rebuild cache hits): {tc:.0f} ms")

    # ---------------------------------------------------------------- fallback within the time limit
    pf = copy.deepcopy(p)
    pf["drawings"][0]["sheets"][0]["views"][3]["dir"] = "iso3"   # a frame not in the cache
    t0 = time.perf_counter()
    rf = service.drawing_views(pf, views=["v4"], limit=0)["views"]["v4"]   # limit 0 = mesh-based only
    tf = (time.perf_counter() - t0) * 1000
    named = [ln for ln in rf.get("visible", []) if ln.get("ft")]
    check("time limit exceeded: mesh-based fallback, marked approximate", rf.get("approx") and len(rf.get("visible", [])) > 10, {k: rf.get(k) for k in ("approx", "error", "ms")})
    check("fallback lines are matched to edge names", len(named) > len(rf.get("visible", [])) * 0.5, [len(named), len(rf.get("visible", []))])
    print(f"      forced fallback view: {tf:.0f} ms")

    # ---------------------------------------------------------------- heavy part
    tray = os.path.join(os.path.dirname(ROOT), "CAD Software", "projects", "LGA4677 CPU Storage Tray.cadproj.json")
    if not os.path.exists(tray):
        tray = r"C:/Scripts/CAD Software/projects/LGA4677 CPU Storage Tray.cadproj.json"
    if os.path.exists(tray):
        ph = load(tray)
        label = "CPU tray"
    else:
        ph = {"format": "cadproj", "version": 1, "name": "heavy", "units": "mm", "material": "PLA", "parameters": {},
              "features": [{"id": "sc", "type": "script", "code": (
                  "r = cq.Workplane().box(200, 150, 20)\n"
                  "r = r.faces('>Z').workplane().rarray(18, 18, 10, 7).rect(12, 12).cutBlind(-12)\n"
                  "r = r.edges('|Z').fillet(1.5)\nresult = r")}], "bodies": {}, "rollback": None}
        label = "generated pocket plate"
    dh = service.drawing_new(ph, "A3", "landscape", "front")["drawing"]
    a = dh["sheets"][0]["views"][0]["at"]
    dh["sheets"][0]["views"] += [{"id": "v2", "kind": "projected", "parent": "v1", "side": "right", "at": [a[0] + 150, 0]},
                                 {"id": "v3", "kind": "projected", "parent": "v1", "side": "bottom", "at": [0, a[1] - 120]},
                                 {"id": "v4", "kind": "iso", "parent": "v1", "at": [a[0] + 150, a[1] - 120]}]
    ph["drawings"] = [dh]
    service.rebuild(ph)   # model build not counted
    limit = hlr.time_limit()
    t0 = time.perf_counter()
    rh = service.drawing_views(ph)["views"]
    th = (time.perf_counter() - t0) * 1000
    per = {k: (rh[k].get("ms"), "approx" if rh[k].get("approx") else "exact") for k in rh}
    print(f"      heavy part ({label}): 4 views {th:.0f} ms, per view {per}, limit {limit} s")
    ok = all("error" not in rh[k] and rh[k]["visible"] and rh[k]["ms"] <= (limit * 1000 if not rh[k]["approx"] else limit * 1000 * 4 + 30000) for k in rh)
    check("heavy part: every view exact within the time limit or approximate after it", ok, per)
    t0 = time.perf_counter()
    rh2 = service.drawing_views(ph)["views"]
    th2 = (time.perf_counter() - t0) * 1000
    check("heavy part: second request all cached", all(rh2[k].get("cached") for k in rh2))
    print(f"      heavy part: cached request (4 views incl. the model rebuild cache hits) {th2:.0f} ms")
    # a time limit shorter than the exact projection: the worker is stopped and the view falls back
    ph2 = copy.deepcopy(ph)
    ph2["drawings"][0]["sheets"][0]["views"][3]["dir"] = "iso3"
    t0 = time.perf_counter()
    rk = service.drawing_views(ph2, views=["v4"], limit=0.02)["views"]["v4"]
    tk = (time.perf_counter() - t0) * 1000
    print(f"      heavy part: exact stopped after 0.02 s -> fallback view in {tk:.0f} ms (incl. worker restart), approx={rk.get('approx')}")
    check("heavy part: exact projection over the limit is stopped, mesh-based view instead", rk.get("approx") and rk.get("visible"), {k: rk.get(k) for k in ("approx", "error", "ms")})
    unnamed_h = sum(1 for v in rh.values() for ln in all_lines(v) if not ln.get("ft") and not ln.get("tag"))
    total_h = sum(len(all_lines(v)) for v in rh.values())
    print(f"      heavy part: {total_h} lines, {unnamed_h} without a name")

    # ---------------------------------------------------------------- projects without drawings are unchanged
    pb = load(os.path.join(ROOT, "tests", "drawing_bracket.cadproj.json"))
    a1 = service.build_payload(pb)
    pd_ = copy.deepcopy(pb)
    pd_["drawings"] = p["drawings"]
    a2 = service.build_payload(pd_)
    for x in (a1, a2):
        x.pop("timing", None)
    check("a drawing does not change the model payload", json.dumps(a1, sort_keys=True, default=str) == json.dumps(a2, sort_keys=True, default=str))

    # ---------------------------------------------------------------- errors
    pe = copy.deepcopy(p)
    pe["drawings"][0]["sheets"][0]["views"].append({"id": "v9", "kind": "projected", "parent": "nope", "side": "left", "at": [10, 10]})
    re_ = service.drawing_views(pe, views=["v9"])["views"]
    check("a view with a missing parent reports an error", "error" in re_["v9"], re_["v9"])

    hlr.shutdown()
    print()
    print("ALL OK" if not FAILS else f"{len(FAILS)} FAILED: {FAILS}")
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
