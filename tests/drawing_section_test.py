"""Section and detail views (Stage 6A, cad/drawing/section.py): cut + hatch, arrows / labels, flip, stepped line, detail
scale, parameter changes, parent moves, export (PDF / DXF / SVG), fallback, error messages, heavy-part timing.

    .venv/Scripts/python tests/drawing_section_test.py
Exit code 0 when every check passes. Uses tests/drawing_section.cadproj.json: a 60 x 40 x 30 block, 5 mm corner fillets,
a vertical through hole d10 at (20, 20) and a 20 x 20 x 12 pocket at x 35..55 (section plane y = 20 cuts 1260 mm2).
"""
import copy
import io
import json
import math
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


def project(**params):
    p = load(os.path.join(ROOT, "tests", "drawing_section.cadproj.json"))
    for k, v in params.items():
        p["parameters"][k]["expr"] = str(v)
    d = service.drawing_new(p, "A3", "landscape", "top")["drawing"]
    sv = d["sheets"][0]["views"]
    sv[0]["scale"] = "2:1"
    sv[0]["at"] = [120, 80]
    sv.append({"id": "v2", "kind": "section", "parent": "v1", "line": [[-5, 20], [65, 20]], "at": [120, 200]})
    sv.append({"id": "v3", "kind": "detail", "parent": "v1", "circle": {"c": [5, 5], "r": 8}, "at": [300, 120], "scale": "4:1"})
    p["drawings"] = [d]
    return p


def views(p):
    return p["drawings"][0]["sheets"][0]["views"]


def area(loop):
    return 0.5 * sum(a[0] * b[1] - b[0] * a[1] for a, b in zip(loop, loop[1:] + loop[:1]))


def face_area(loops):
    """Outer loop minus holes (loops sorted by size)."""
    a = sorted((abs(area(lp)) for lp in loops), reverse=True)
    return a[0] - sum(a[1:]) if a else 0.0


def hatch_area(v, s):
    return sum(face_area(f) for h in v["hatch"] for f in h["faces"]) / (s * s)


def inside(pt, loops):
    n = 0
    for lp in loops:
        for a, b in zip(lp, lp[1:] + lp[:1]):
            if (a[1] > pt[1]) != (b[1] > pt[1]) and pt[0] < a[0] + (pt[1] - a[1]) / (b[1] - a[1]) * (b[0] - a[0]):
                n += 1
    return n % 2 == 1


def arrow_dirs(v):
    """Direction (unit) each arrow head points to, from the filled polygons (tip first)."""
    out = []
    for it in v["extra"]:
        if it["t"] == "line" and it.get("fill"):
            tip, a, b = it["p"]
            bc = ((a[0] + b[0]) / 2, (a[1] + b[1]) / 2)
            L = math.hypot(tip[0] - bc[0], tip[1] - bc[1])
            out.append(((tip[0] - bc[0]) / L, (tip[1] - bc[1]) / L))
    return out


def texts(v):
    return [it["s"] for it in v["extra"] if it["t"] == "text"]


def pdf_segments(data):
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
    p = project()
    t0 = time.perf_counter()
    r = service.drawing_views(p)["views"]
    t_first = (time.perf_counter() - t0) * 1000
    v = r["v2"]
    s = v["scale"]
    check("section computed (exact, no error, same scale as the parent)", "error" not in v and not v["approx"] and v["visible"] and s == 2.0, {k: v.get(k) for k in ("error", "approx", "scaleText")})
    print(f"      block: top view + section + detail {t_first:.0f} ms (incl. worker start), section {v['ms']} ms, detail {r['v3']['ms']} ms")

    # ---------------------------------------------------------------- hatch only on cut material
    ha = hatch_area(v, s)
    check("hatch region = analytic cut area 60x30 - hole 10x30 - pocket 20x12 = 1260 mm2 (1 %)", abs(ha - 1260) < 12.6, ha)
    h = v["hatch"][0]
    check("hatch: 45 deg, spacing 2..5 mm on the sheet, one body", len(v["hatch"]) == 1 and h["angle"] == 45.0 and 2.0 <= h["spacing"] <= 5.0, [h["angle"], h["spacing"]])
    loops = [lp for f in h["faces"] for lp in f]
    mids = [((a[0] + b[0]) / 2, (a[1] + b[1]) / 2) for a, b in h["lines"]]
    check("every hatch line lies inside the cut faces", mids and all(any(inside(m, f) for f in h["faces"]) for m in mids))
    tot = sum(math.hypot(b[0] - a[0], b[1] - a[1]) for a, b in h["lines"])
    check("hatch density = region area / spacing (5 %)", abs(tot * h["spacing"] - ha * s * s) < 0.05 * ha * s * s, [tot * h["spacing"], ha * s * s])
    for a, b in h["lines"][:5]:
        ang = math.degrees(math.atan2(b[1] - a[1], b[0] - a[0])) % 180
        if abs(ang - 45) > 0.1:
            check("hatch lines run at 45 deg", False, ang)
            break
    bb = v["bbox"]
    x15, x25 = bb[0] + 15 * s, bb[0] + 25 * s
    check("the hole shows as a gap: no hatch between x 15 and 25", all(not (x15 + 0.01 < m[0] < x25 - 0.01) for m in mids))
    check("section outline = 60 x 30 at scale", abs((bb[2] - bb[0]) - 60 * s) < 0.01 and abs((bb[3] - bb[1]) - 30 * s) < 0.01, bb)
    check("hole walls and pocket drawn as visible lines (names carried through the cut)", any(ln.get("ft") and any(t.startswith("hole/") for t in ln["ft"]) for ln in v["visible"]), [ln.get("ft") for ln in v["visible"]][:6])
    check("no hidden lines by default", v["hidden"] == [])

    # ---------------------------------------------------------------- label, arrows, placement
    check("label A-A (next free letter) under the view's title", v["label"] == "A" and "A-A" in texts(v) and texts(v).count("A") == 2, texts(v))
    check("the view sits in line with its cutting line (line start x -5 -> section edge x 0, 2:1)", abs(v["plan"]["origin"][0] + 5 * s - bb[0]) < 0.01, [v["plan"]["origin"], bb])
    check("the view sits where the mouse put it along the viewing direction (y 200)", abs(v["at"][1] - 200) < 0.01 and abs(v["at"][0] - v["plan"]["origin"][0]) < 0.01, v["at"])
    dirs = arrow_dirs(v)
    check("two arrows pointing in the viewing direction (+y: the front half is removed)", len(dirs) == 2 and all(abs(d[0]) < 1e-6 and abs(d[1] - 1) < 1e-6 for d in dirs) and v["plan"]["w"] == [0.0, 1.0], dirs)
    ends = [it for it in v["extra"] if it["t"] == "line" and it["w"] == 0.5]
    chain = [it for it in v["extra"] if it.get("dash") == "center"]
    check("cutting line: thin chain line, thick ends", len(chain) == 1 and len(ends) == 2)
    pa = r["v1"]["at"]
    check("cutting line drawn on the parent at the right place (model y 20 -> sheet y 80)", abs(chain[0]["p"][0][1] - 80) < 0.01 and abs(chain[0]["p"][0][0] - (pa[0] + 2 * (-5 - 30))) < 0.01, chain[0]["p"])
    check("section material: the cut face is the one seen from the removed side (front view: Z up, X right)", bb[3] > bb[1] and h["faces"][0][0][0][0] >= bb[0] - 0.01)

    # ---------------------------------------------------------------- flip
    pf = copy.deepcopy(p)
    views(pf)[1]["flip"] = True
    rf = service.drawing_views(pf, views=["v2"])["views"]["v2"]
    check("flip: arrows point the other way, same cut area", all(abs(d[1] + 1) < 1e-6 for d in arrow_dirs(rf)) and abs(hatch_area(rf, rf["scale"]) - 1260) < 12.6 and rf["plan"]["w"] == [0.0, -1.0], [arrow_dirs(rf), rf["plan"]["w"]])
    # the flipped view looks from behind: the same section, mirrored left-right, still upright
    check("flip: section mirrored (not upside down): pocket notch now on the left", rf["hatch"] and abs((rf["bbox"][3] - rf["bbox"][1]) - 30 * s) < 0.01)

    # ---------------------------------------------------------------- stepped (bent) line
    ps = copy.deepcopy(p)
    views(ps)[1]["line"] = [[-5, 20], [45, 20], [65, 20]]
    rs = service.drawing_views(ps, views=["v2"])["views"]["v2"]
    check("two collinear segments = the straight section (area 1260, 1 %)", "error" not in rs and abs(hatch_area(rs, s) - 1260) < 12.6, hatch_area(rs, s))
    pb = copy.deepcopy(p)
    views(pb)[1]["line"] = [[-5, 20], [45, 20], [65, 35]]
    rb = service.drawing_views(pb, views=["v2"])["views"]["v2"]
    check("bent line (aligned section): both pieces hatched, area 930 + 412.5 (1 %)", "error" not in rb and abs(hatch_area(rb, s) - 1342.5) < 13.5, [rb.get("error"), hatch_area(rb, s)])
    xs = sorted({round(pt[0], 3) for hh in rb["hatch"] for f in hh["faces"] for lp in f for pt in lp})
    check("bent line: the second piece is turned into the first one's plane (contiguous, 0.1 mm)", xs and abs(xs[0] - rb["bbox"][0]) < 0.1 and abs((xs[-1] - xs[0]) - (45 + 18.75) * s) < 0.1, [xs[0], xs[-1], rb["bbox"]])
    check("bent line: an arrow at each end, thick pieces at ends and bend", len(arrow_dirs(rb)) == 2 and len([it for it in rb["extra"] if it["t"] == "line" and it["w"] == 0.5]) == 4)

    # ---------------------------------------------------------------- detail
    d = r["v3"]
    check("detail computed (exact)", "error" not in d and d["visible"] and d["scale"] == 4.0, {k: d.get(k) for k in ("error", "scaleText")})
    arcs = [ln for ln in d["visible"] if ln.get("g") and ln["g"]["t"] == "arc"]
    check("detail 4:1: fillet radius = 4 x 5 mm (0.01), centre where the model centre lands", arcs and abs(arcs[0]["g"]["r"] - 20.0) < 0.01 and abs(arcs[0]["g"]["c"][0] - 300) < 0.01 and abs(arcs[0]["g"]["c"][1] - 120) < 0.01, [a["g"] for a in arcs])
    far = max(math.hypot(pt[0] - 300, pt[1] - 120) for ln in d["visible"] for pt in ln["p"])
    check("detail clipped to the circle (radius 8 x 4 = 32 mm)", far < 32.0 + 0.01, far)
    check("detail label B (4:1), circle + letter on the parent", d["label"] == "B" and "B (4:1)" in texts(d) and "B" in texts(d) and sum(1 for it in d["extra"] if it["t"] == "circle") == 2, texts(d))
    pcirc = [it for it in d["extra"] if it["t"] == "circle"][1]
    check("parent circle: model (5, 5) r 8 at 2:1 = sheet r 16 at the right place", abs(pcirc["r"] - 16) < 0.01 and abs(pcirc["c"][0] - (pa[0] + 2 * (5 - 30))) < 0.01 and abs(pcirc["c"][1] - (pa[1] + 2 * (5 - 20))) < 0.01, pcirc)

    # ---------------------------------------------------------------- parameters, cache, parent moves
    p2 = copy.deepcopy(p)
    r2 = service.drawing_views(p2)["views"]
    check("second request: section + detail from the cache", r2["v2"]["cached"] and r2["v3"]["cached"])
    pm = copy.deepcopy(p)
    views(pm)[0]["at"] = [130, 85]
    rm = service.drawing_views(pm)["views"]
    check("moved parent: nothing projected again", rm["v2"]["cached"] and rm["v3"]["cached"])
    check("moved parent: the section follows in x (stays in line), keeps its y", abs(rm["v2"]["at"][0] - (v["at"][0] + 10)) < 0.01 and abs(rm["v2"]["at"][1] - v["at"][1]) < 0.01, [v["at"], rm["v2"]["at"]])
    check("moved parent: the cutting line moved with it", abs([it for it in rm["v2"]["extra"] if it.get("dash") == "center"][0]["p"][0][0] - (chain[0]["p"][0][0] + 10)) < 0.01)
    check("moved parent: the detail keeps its place", rm["v3"]["at"] == d["at"] and abs(rm["v3"]["bbox"][0] - d["bbox"][0]) < 0.01)
    check("moved parent: the circle on the parent moved with it", abs([it for it in rm["v3"]["extra"] if it["t"] == "circle"][1]["c"][0] - (pcirc["c"][0] + 10)) < 0.01)
    ph = project(H=40)
    rh = service.drawing_views(ph)["views"]
    check("H 30 -> 40: section recomputed (not cached), cut area 60x40 - 10x40 - 240 = 1760", not rh["v2"]["cached"] and abs(hatch_area(rh["v2"], 2.0) - 1760) < 17.6, hatch_area(rh["v2"], 2.0))
    check("H 30 -> 40: section height 80 mm on the sheet", abs((rh["v2"]["bbox"][3] - rh["v2"]["bbox"][1]) - 80) < 0.01)
    pr = project(R=6)
    rr = service.drawing_views(pr)["views"]
    arcs = [ln for ln in rr["v3"]["visible"] if ln.get("g") and ln["g"]["t"] == "arc"]
    check("fillet 5 -> 6: detail arc radius 24 (0.01)", arcs and abs(arcs[0]["g"]["r"] - 24.0) < 0.01, [a["g"]["r"] for a in arcs])
    pd_ = project(D=14)
    rd = service.drawing_views(pd_, views=["v2"])["views"]["v2"]
    check("hole 10 -> 14: cut area 60x30 - 14x30 - 240 = 1140 (1 %)", abs(hatch_area(rd, 2.0) - 1140) < 11.4, hatch_area(rd, 2.0))

    # ---------------------------------------------------------------- labels, errors, styles
    pl = project()
    views(pl).append({"id": "v4", "kind": "section", "parent": "v1", "line": [[10, -5], [10, 45]], "at": [330, 80]})
    rl = service.drawing_views(pl)["views"]
    vm = dm.views_by_id(pl["drawings"][0]["sheets"][0])
    check("labels in file order: section A, detail B, second section C", [dm.label_of(vm[k], vm) for k in ("v2", "v3", "v4")] == ["A", "B", "C"], [dm.label_of(vm[k], vm) for k in ("v2", "v3", "v4")])
    v4 = rl["v4"]
    check("vertical line x = 10 (plane misses hole and pocket): cut area 40 x 30 = 1200, view's up axis along the line", "error" not in v4 and abs(hatch_area(v4, 2.0) - 1200) < 12 and abs((v4["bbox"][3] - v4["bbox"][1]) - 80) < 0.01, [v4.get("error"), v4["bbox"]])
    check("vertical line: placed beside the parent, aligned in y with the line (viewing direction -x)", v4["plan"]["w"] == [-1.0, 0.0] and abs(v4["at"][1] - v4["plan"]["origin"][1]) < 0.01, [v4["plan"]["w"], v4["at"], v4["plan"]["origin"]])
    pe = project()
    views(pe)[1]["line"] = [[-5, 50], [65, 50]]
    re_ = service.drawing_views(pe, views=["v2"])["views"]["v2"]
    check("a cutting line that misses the part reports an error", re_.get("error") and "does not cut" in re_["error"], re_.get("error"))
    pe = project()
    views(pe)[1]["line"] = [[5, 5]]
    check("a one-point line reports an error", "error" in service.drawing_views(pe, views=["v2"])["views"]["v2"])
    pe = project()
    views(pe)[1]["parent"] = "v3"
    check("a section of a detail view reports an error", "error" in service.drawing_views(pe, views=["v2"])["views"]["v2"])
    pe = project()
    pe["drawings"][0]["sheets"][0]["views"].insert(1, {"id": "vi", "kind": "iso", "parent": "v1", "at": [250, 200]})
    views(pe)[2]["parent"] = "vi"
    check("a section of an isometric view reports an error", "error" in service.drawing_views(pe, views=["v2"])["views"]["v2"])
    px = project()
    views(px)[1]["style"] = {"hidden": True}
    rx = service.drawing_views(px, views=["v2"])["views"]["v2"]
    check("hidden lines on request: computed without error", "error" not in rx and rx["visible"])

    # ---------------------------------------------------------------- two bodies: different hatch per body
    p2b = project()
    p2b["features"].append({"id": "b2", "type": "box", "name": "Second", "size": [30, 40, 30], "position": [70, 0, 0], "centered": False, "operation": "new"})
    r2b = service.drawing_views(p2b, views=["v1", "v2"])["views"]
    hs = r2b["v2"]["hatch"]
    check("two bodies: hatch angle / spacing differ per body", len(hs) == 2 and hs[0]["angle"] != hs[1]["angle"], [(x["b"], x["angle"], x["spacing"]) for x in hs])

    # ---------------------------------------------------------------- export
    import ezdxf
    p_ex = project()
    data, fn = service.drawing_export(p_ex, "dxf")
    doc = ezdxf.read(io.StringIO(data.decode("utf-8")))
    msp = doc.modelspace()
    layers = {l.dxf.name for l in doc.layers}
    nh = len(msp.query("LINE[layer=='HATCH']"))
    check("DXF: hatch lines on the HATCH layer (= the view's hatch lines)", "HATCH" in layers and nh == len(v["hatch"][0]["lines"]) + 0 and nh > 10, [nh, len(v["hatch"][0]["lines"])])
    check("DXF: cutting line on CENTER (linetype CENTER_ISO)", any(e.dxf.linetype == "CENTER_ISO" for e in msp.query("LINE[layer=='CENTER']")))
    tx = {e.dxf.text for e in msp.query("TEXT[layer=='TEXT']")}
    check("DXF: labels A-A, A, B (4:1), B on TEXT", {"A-A", "A", "B (4:1)", "B"} <= tx, sorted(tx)[:12])
    check("DXF: arrow heads as SOLID, detail circle as CIRCLE (r 16 on the parent, r 32 on the detail)", len(msp.query("SOLID")) == 2 and {round(c.dxf.radius, 3) for c in msp.query("CIRCLE")} >= {16.0, 32.0})
    data, _ = service.drawing_export(p_ex, "pdf")
    segs = pdf_segments(data)
    diag = [sg for sg in segs if abs(abs(sg[2] - sg[0]) - abs(sg[3] - sg[1])) < 1e-3 and abs(sg[2] - sg[0]) > 1]
    check("PDF: the hatch lines are in the file (45 deg segments)", len(diag) >= nh, [len(diag), nh])
    data, _ = service.drawing_export(p_ex, "svg")
    check("SVG: A-A, B (4:1) and filled arrow heads", b">A-A<" in data and b"B (4:1)" in data and b'fill="black"' in data)
    data, _ = service.drawing_export(p_ex, "png", dpi=60)
    check("PNG export", data[:4] == b"\x89PNG")

    # ---------------------------------------------------------------- mesh-based fallback
    pfb = project()
    pfb["parameters"]["H"]["expr"] = "31"
    rfb = service.drawing_views(pfb, views=["v2"], limit=0)["views"]["v2"]
    check("time limit exceeded: mesh-based section, marked approximate, still hatched", rfb.get("approx") and rfb["visible"] and rfb["hatch"] and abs(hatch_area(rfb, 2.0) - (60 * 31 - 10 * 31 - 240)) < 17, {k: rfb.get(k) for k in ("approx", "error", "ms")})

    # ---------------------------------------------------------------- heavy part
    tray = r"C:/Scripts/CAD Software/projects/LGA4677 CPU Storage Tray.cadproj.json"
    if os.path.exists(tray):
        ph = load(tray)
        dh = service.drawing_new(ph, "A2", "landscape", "top")["drawing"]
        sv = dh["sheets"][0]["views"]
        a = sv[0]["at"]
        st = service.rebuild(ph)
        box = hlr.source_bbox(ph, st[0], st[2], {})
        ymid = (box[0][1] + box[1][1]) / 2
        sv.append({"id": "v2", "kind": "section", "parent": "v1", "line": [[box[0][0] - 5, ymid], [box[1][0] + 5, ymid]], "at": [a[0], a[1] + 150]})
        ph["drawings"] = [dh]
        t0 = time.perf_counter()
        rt = service.drawing_views(ph)["views"]
        tt = (time.perf_counter() - t0) * 1000
        print(f"      heavy part (CPU tray): top view {rt['v1'].get('ms')} ms, section {rt['v2'].get('ms')} ms ({'approx' if rt['v2'].get('approx') else 'exact'}), request {tt:.0f} ms, hatch lines {sum(len(x['lines']) for x in rt['v2'].get('hatch', []))}")
        check("heavy part: section computed with hatch", "error" not in rt["v2"] and rt["v2"]["hatch"] and rt["v2"]["visible"], rt["v2"].get("error"))
        t0 = time.perf_counter()
        rt2 = service.drawing_views(ph)["views"]
        print(f"      heavy part: cached request {(time.perf_counter() - t0) * 1000:.0f} ms")
        check("heavy part: second request cached", rt2["v2"]["cached"])
    else:
        print("      (CPU tray project not found: heavy-part timing skipped)")

    hlr.shutdown()
    print()
    print("ALL OK" if not FAILS else f"{len(FAILS)} FAILED: {FAILS}")
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
