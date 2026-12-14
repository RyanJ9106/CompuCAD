"""Section and detail views (Stage 6A): cut the placed bodies by the section line, project, hatch the cut faces;
enlarge a circular part of a view.

Format and geometry: see cad/drawing/model.py (section_plan, `section` / `detail` views). Everything here is called by
hlr.py (prepare / run / to_sheet dispatch on the view kind), so the service, cache and export work as for other views:

* section: the cut runs in the HLR worker process (hlr_core.section_shapes; killed after the time limit like a slow
  projection, then the mesh-based algorithm), the result is cached per (bodies, placements, cutting line, view frame).
  The cut faces come back as outlines (model plane); `to_sheet` turns them into hatch lines (45 deg, spacing from the size
  of the cut on the sheet, another angle / spacing for every neighbouring component or body) and adds the cutting line
  with thick ends and arrows on the parent, the letters and the view title as render items (`extra`).
* detail: the parent's (cached) model-plane lines are clipped to the circle and scaled; the boundary circle, the letter
  and the same circle on the parent are `extra` items.

Render items (`extra`) are in sheet mm like the sheet frame's ({t: line | circle | text, ...}); a closed line with
`fill` is a filled polygon (arrow head).
"""
from __future__ import annotations

import math

import numpy as np

from . import hlr
from . import model as dm

W_THIN = 0.25
W_THICK = 0.5
W_HATCH = 0.18
TEXT_H = 5.0
HATCH_CYCLE = [(45.0, 1.0), (135.0, 1.0), (45.0, 2.0), (135.0, 2.0), (15.0, 1.0), (165.0, 1.0)]   # (angle, spacing factor)
ARROW_LEN, ARROW_HEAD, ARROW_HALF = 9.0, 3.5, 1.3
DEFAULT_OFFSET = 70.0          # sheet mm a new section sits away from its cutting line when `at` is missing


def _dot(a, b):
    return sum(x * y for x, y in zip(a, b))


# --------------------------------------------------------------------------- prepare
def _gather(project, state, values, view, views):
    from ..core import naming
    occs = hlr._occurrences_for(project, state, values, dm.source_of(view, views))
    bmap = {b["id"]: b for b in state.bodies}
    bkeys = {b["id"]: b["key"] for b in state.bodies if b.get("key") is not None}
    root = dm.root_of(view, views)
    rbox = hlr._bbox(hlr._occurrences_for(project, state, values, root.get("source") or {}), bkeys)
    centre = tuple((a + b) / 2 for a, b in zip(*rbox)) if rbox else (0.0, 0.0, 0.0)
    keys, ids, tags = [], [], []
    for o in occs:
        b = bmap.get(o["id"])
        keys.append((b["key"] if b else o["id"], hlr._mkey(o["M"])))
        ids.append(o["id"])
        tags.append(naming.primary_tags(b) if b else None)
    return occs, keys, ids, tags, centre


def _breps(occs, keys):
    from .. import occurrences as occ_mod
    out = []
    for o, k in zip(occs, keys):
        if k in hlr._BREP:
            hlr._BREP.move_to_end(k)
        else:
            hlr._BREP[k] = hlr.hlr_core.write_brep(occ_mod.placed(o).wrapped)
            while len(hlr._BREP) > 200:
                hlr._BREP.popitem(last=False)
        out.append(hlr._BREP[k])
    return out


def _hatch_styles(occs):
    """{occurrence id: (angle, spacing factor)}: one style per component when there are several, else per body."""
    cids = []
    for o in occs:
        if o["cid"] not in cids:
            cids.append(o["cid"])
    by_comp = len(cids) > 1
    order, out = [], {}
    for o in occs:
        k = o["cid"] if by_comp else o["id"]
        if k not in order:
            order.append(k)
        out[o["id"]] = HATCH_CYCLE[order.index(k) % len(HATCH_CYCLE)]
    return out


def prepare(project, state, values, statuses, drawing, sheet, view):
    views = dm.views_by_id(sheet)
    projection = drawing.get("projection") or "first"
    if view.get("kind") == "detail":
        pv = views.get(view.get("parent"))
        if pv is None:
            raise dm.DrawingError(f"Detail view '{view.get('id')}': parent view '{view.get('parent')}' not found")
        if pv.get("kind") == "detail":
            raise dm.DrawingError("A detail view of a detail view is not supported")
        c, r = _circle_of(view)
        pjob = hlr.prepare(project, state, values, statuses, drawing, sheet, pv)
        return {"kind": "detail", "key": ("detail", pjob["key"]), "parent": pjob, "circle": (c, r), "basis": pjob["basis"]}
    plan = dm.section_plan(view, views, projection)
    pr, pu, pe = plan["pb"]
    occs, keys, ids, tags, pcentre = _gather(project, state, values, view, views)
    V3 = lambda t: tuple(t[0] * pr[i] + t[1] * pu[i] for i in range(3))   # noqa: E731
    pts3 = [V3(p) for p in plan["pts"]]
    clip = {"pts": [list(p) for p in pts3], "ds": [list(V3(sg["d"])) for sg in plan["segs"]],
            "ws": [list(V3(sg["w"])) for sg in plan["segs"]], "axis": list(pe)}
    sig = (tuple(round(x, 6) for p in pts3 for x in p), tuple(round(x, 6) for sg in plan["segs"] for x in sg["w"]))
    vkey = ("section", tuple(keys), tuple(tuple(round(x, 9) for x in a) for a in plan["basis"]), sig)
    job = {"kind": "section", "key": vkey, "basis": plan["basis"], "ids": ids, "tags": tags, "centre": pts3[0],
           "pcentre": pcentre, "plan": plan, "clip": clip, "breps": None, "threads": [], "hatch_styles": _hatch_styles(occs)}
    if vkey not in hlr._CACHE:
        job["breps"] = _breps(occs, keys)
    return job


def _circle_of(view):
    circ = view.get("circle") or {}
    try:
        c = (float(circ["c"][0]), float(circ["c"][1]))
        r = float(circ["r"])
    except (KeyError, TypeError, ValueError, IndexError):
        raise dm.DrawingError("The detail circle needs a centre and a radius")
    if r <= 0:
        raise dm.DrawingError("The detail circle needs a positive radius")
    return c, r


# --------------------------------------------------------------------------- run
def run(job, limit=None):
    import time
    if job["kind"] == "detail":
        pr = hlr.run(job["parent"], limit)
        return {"parent": pr, "approx": pr.get("approx", False), "ms": pr.get("ms"), "cached": pr.get("cached", False),
                **({"error": pr["error"]} if pr.get("error") else {})}
    key = job["key"]
    if key in hlr._CACHE:
        hlr._CACHE.move_to_end(key)
        hlr.STATS["hits"] += 1
        return {**hlr._CACHE[key], "cached": True}
    hlr.STATS["misses"] += 1
    t0 = time.perf_counter()
    extra = {}
    segs, approx, err = hlr._project(job["breps"], job["basis"], hlr.time_limit() if limit is None else limit,
                                     clip=job["clip"], tags=job["tags"], extra=extra)
    pieces = extra.get("pieces") or []
    ids = job["ids"]
    sets = hlr.sets_from(segs, lambda si: ids[pieces[si]["b"]] if si < len(pieces) else None,
                         lambda si: pieces[si]["tags"] if si < len(pieces) else None)
    hatch = [{"b": ids[pieces[h["p"]]["b"]], "faces": h["faces"]} for h in extra.get("hatch", []) if h["p"] < len(pieces)]
    res = {**sets, "hatch": hatch, "approx": approx, "ms": round((time.perf_counter() - t0) * 1000, 1)}
    if err:
        res["error"] = err
    if segs or not err:
        hlr._CACHE[key] = res
        while len(hlr._CACHE) > hlr._CACHE_MAX:
            hlr._CACHE.popitem(last=False)
    return {**res, "cached": False}


# --------------------------------------------------------------------------- sheet placement
def section_xf(job, view, views):
    """(at, scale, c2) of a section view: the sheet position of the cutting line's first point is `at`, moved along the
    viewing direction only (the view stays in line with its cutting line)."""
    plan = job["plan"]
    pv = views[view["parent"]]
    ps, pat = dm.scale_of(pv, views), dm.at_of(pv, views)
    pr, pu, _pe = plan["pb"]
    pc = job["pcentre"]
    pc2 = (_dot(pc, pr), _dot(pc, pu))
    a = plan["pts"][0]
    A = [pat[0] + ps * (a[0] - pc2[0]), pat[1] + ps * (a[1] - pc2[1])]
    w0 = plan["segs"][0]["w"]
    raw = view.get("at")
    t = (raw[0] - A[0]) * w0[0] + (raw[1] - A[1]) * w0[1] if raw else DEFAULT_OFFSET
    at = [round(A[0] + t * w0[0], 5), round(A[1] + t * w0[1], 5)]
    r, u, _e = job["basis"]
    c = job["centre"]
    return at, dm.scale_of(view, views), (_dot(c, r), _dot(c, u))


def view_xf(job, view, views):
    """(at, scale, c2): sheet = at + scale * (model plane point - c2) for a plain or section view's job."""
    if job.get("kind") == "section":
        return section_xf(job, view, views)
    r, u, _e = job["basis"]
    c = job["centre"]
    return dm.at_of(view, views), dm.scale_of(view, views), (_dot(c, r), _dot(c, u))


def parent_sheet_point(job, view, views):
    """Function mapping a model-plane point (u, v) of a view to sheet mm."""
    at, s, c2 = view_xf(job, view, views)
    return lambda p: [at[0] + s * (p[0] - c2[0]), at[1] + s * (p[1] - c2[1])]


# --------------------------------------------------------------------------- hatch
def hatch_lines(faces, angle, spacing, offset=0.0):
    """Hatch segments [[p, q], ...] filling `faces` = [[loop, ...], ...] (loops = [[x, y], ...], even-odd) with parallel
    lines `angle` deg from the x axis, `spacing` apart on the lines m . p = k * spacing + offset (global, so neighbouring
    faces of one part carry the same lines)."""
    th = math.radians(angle)
    t = np.array([math.cos(th), math.sin(th)])
    m = np.array([-math.sin(th), math.cos(th)])
    out = []
    for loops in faces:
        arrs = [np.asarray(lp, float) for lp in loops if len(lp) >= 3]
        if not arrs:
            continue
        P = np.vstack(arrs)
        Q = np.vstack([np.roll(a, -1, axis=0) for a in arrs])
        mp, mq, tp, tq = P @ m, Q @ m, P @ t, Q @ t
        k0 = int(math.ceil((mp.min() - offset) / spacing))
        k1 = int(math.floor((mp.max() - offset) / spacing))
        dm_ = mq - mp
        for k in range(k0, k1 + 1):
            c = k * spacing + offset
            mask = ((mp <= c) & (c < mq)) | ((mq <= c) & (c < mp))
            if not mask.any():
                continue
            ts = np.sort(tp[mask] + (tq[mask] - tp[mask]) * (c - mp[mask]) / dm_[mask])
            for i in range(0, len(ts) - 1, 2):
                if ts[i + 1] - ts[i] > 1e-6:
                    out.append([[round(float(t[0] * ts[i] + m[0] * c), 4), round(float(t[1] * ts[i] + m[1] * c), 4)],
                                [round(float(t[0] * ts[i + 1] + m[0] * c), 4), round(float(t[1] * ts[i + 1] + m[1] * c), 4)]])
    return out


def _sheet_hatch(hatch, job, view, X):
    """Model-plane cut outlines -> [{b, angle, spacing, faces, lines}] in sheet mm."""
    if not hatch:
        return []
    groups = {}
    for h in hatch:
        groups.setdefault(h["b"], []).extend([[X(p) for p in lp] for lp in loops] for loops in h["faces"])
    allp = [p for fs in groups.values() for loops in fs for lp in loops for p in lp]
    xs, ys = [p[0] for p in allp], [p[1] for p in allp]
    diag = math.hypot(max(xs) - min(xs), max(ys) - min(ys)) if allp else 0.0
    base = min(max(round(diag / 25.0 * 2) / 2, 2.0), 5.0)
    ov = view.get("hatch") or {}
    out = []
    for n, (bid, faces) in enumerate(groups.items()):
        ang, fac = (job.get("hatch_styles") or {}).get(bid, HATCH_CYCLE[n % len(HATCH_CYCLE)])
        if ov.get("angle") is not None:
            ang = float(ov["angle"])
        sp = float(ov["spacing"]) if ov.get("spacing") else base * fac
        out.append({"b": bid, "angle": ang, "spacing": sp, "faces": faces, "lines": hatch_lines(faces, ang, sp)})
    return out


# --------------------------------------------------------------------------- render items
def _txt(x, y, s, h=TEXT_H, anchor="middle"):
    return {"t": "text", "p": [round(x, 4), round(y - h / 2, 4)], "h": h, "s": s, "anchor": anchor, "layer": "TEXT"}


def _ln(pts, w, layer="VISIBLE", **kw):
    return {"t": "line", "p": [[round(p[0], 4), round(p[1], 4)] for p in pts], "w": w, "layer": layer, **kw}


def section_marks(plan, P, letter):
    """ISO 128-40 cutting line on the parent: thin chain line, thick ends and bends, arrows (viewing direction) and letters."""
    segs = plan["segs"]
    pts = [P(p) for p in plan["pts"]]
    items = []
    for k, sg in enumerate(segs):
        a, b = pts[k], pts[k + 1]
        items.append(_ln([a, b], W_THIN, "CENTER", dash="center"))
    # thick pieces at the ends and at the bends
    for k, p in enumerate(pts):
        for sg_i, sgn in ((k - 1, -1.0), (k, 1.0)):
            if 0 <= sg_i < len(segs):
                d = segs[sg_i]["d"]
                L = min(6.0, math.hypot(pts[sg_i + 1][0] - pts[sg_i][0], pts[sg_i + 1][1] - pts[sg_i][1]) / 3.0)
                items.append(_ln([p, [p[0] + sgn * d[0] * L, p[1] + sgn * d[1] * L]], W_THICK))
    # arrows at the first and the last point, pointing in the viewing direction; the letter beyond the arrow head
    for p, sg in ((pts[0], segs[0]), (pts[-1], segs[-1])):
        w, d = sg["w"], sg["d"]
        tip = [p[0] + w[0] * ARROW_LEN, p[1] + w[1] * ARROW_LEN]
        base = [tip[0] - w[0] * ARROW_HEAD, tip[1] - w[1] * ARROW_HEAD]
        items.append(_ln([p, base], W_THIN))
        items.append(_ln([tip, [base[0] + d[0] * ARROW_HALF, base[1] + d[1] * ARROW_HALF],
                          [base[0] - d[0] * ARROW_HALF, base[1] - d[1] * ARROW_HALF]], W_HATCH, closed=True, fill=True))
        lx, ly = tip[0] + w[0] * (TEXT_H * 0.7), tip[1] + w[1] * (TEXT_H * 0.7)
        items.append(_txt(lx, ly, letter))
    return items


def _bbox_of(res):
    xs, ys = [], []
    for k in ("visible", "hidden", "tangent", "thread"):
        for ln in res.get(k) or []:
            for p in ln["p"]:
                xs.append(p[0])
                ys.append(p[1])
    return [min(xs), min(ys), max(xs), max(ys)] if xs else None


# --------------------------------------------------------------------------- to sheet
def to_sheet(res, job, view, views, style):
    if job["kind"] == "detail":
        return _detail_sheet(res, job, view, views, style)
    at, s, c2 = section_xf(job, view, views)
    out = hlr.transform(res, job, s, at, style)
    X = lambda p: [round(at[0] + s * (p[0] - c2[0]), 5), round(at[1] + s * (p[1] - c2[1]), 5)]   # noqa: E731
    out["hatch"] = _sheet_hatch(res.get("hatch"), job, view, X)
    plan = job["plan"]
    letter = dm.label_of(view, views)
    pv = views[view["parent"]]
    ps = dm.scale_of(pv, views)
    pat = dm.at_of(pv, views)
    pr, pu, _pe = plan["pb"]
    pc = job["pcentre"]
    pc2 = (_dot(pc, pr), _dot(pc, pu))
    P = lambda p: [pat[0] + ps * (p[0] - pc2[0]), pat[1] + ps * (p[1] - pc2[1])]   # noqa: E731
    extra = section_marks(plan, P, letter)
    bb = out["bbox"]
    title = f"{letter}-{letter}" + (f" ({dm.fmt_scale(s)})" if abs(s - ps) > 1e-9 else "")
    extra.append(_txt((bb[0] + bb[2]) / 2, bb[3] + 8.0, title))
    out["extra"] = extra
    out["label"] = letter
    out["plan"] = {"origin": P(plan["pts"][0]), "w": list(plan["segs"][0]["w"]), "points": [P(p) for p in plan["pts"]]}
    return out


# --------------------------------------------------------------------------- detail
def _seg_circle(a, b, c, R):
    dx, dy = b[0] - a[0], b[1] - a[1]
    fx, fy = a[0] - c[0], a[1] - c[1]
    A = dx * dx + dy * dy
    if A < 1e-18:
        return None
    B = 2 * (fx * dx + fy * dy)
    C = fx * fx + fy * fy - R * R
    disc = B * B - 4 * A * C
    if disc <= 0:
        return None
    sq = math.sqrt(disc)
    lo, hi = max(0.0, (-B - sq) / (2 * A)), min(1.0, (-B + sq) / (2 * A))
    return (lo, hi) if hi - lo > 1e-9 else None


def _clip_poly(pts, c, R):
    pieces, cur = [], []
    for a, b in zip(pts, pts[1:]):
        iv = _seg_circle(a, b, c, R)
        if iv is None:
            if len(cur) > 1:
                pieces.append(cur)
            cur = []
            continue
        t0, t1 = iv
        pa = [a[0] + (b[0] - a[0]) * t0, a[1] + (b[1] - a[1]) * t0]
        pb = [a[0] + (b[0] - a[0]) * t1, a[1] + (b[1] - a[1]) * t1]
        if cur and t0 > 1e-9:
            pieces.append(cur)
            cur = []
        if not cur:
            cur = [pa]
        cur.append(pb)
        if t1 < 1 - 1e-9:
            pieces.append(cur)
            cur = []
    if len(cur) > 1:
        pieces.append(cur)
    return pieces


TWO_PI = 2 * math.pi


def _arc_inside(cc, rr, c, R):
    """Angles (start, length, radians) of the circle (cc, rr) lying inside the circle (c, R); None = none, (0, 2 pi) = all."""
    d = math.hypot(cc[0] - c[0], cc[1] - c[1])
    if d < 1e-9:
        return (0.0, TWO_PI) if rr < R else None
    K = (R * R - d * d - rr * rr) / (2 * rr * d)
    if K >= 1:
        return (0.0, TWO_PI)
    if K <= -1:
        return None
    psi = math.atan2(cc[1] - c[1], cc[0] - c[0])
    al = math.acos(K)
    return ((psi + al) % TWO_PI, TWO_PI - 2 * al)


def _arc_intervals(a0, span, inside):
    """Intersection of the arc (start a0, length span) with the inside interval: [(start, length)]."""
    s2, l2 = inside
    if l2 >= TWO_PI - 1e-12:
        return [(a0, span)]
    rel = (s2 - a0) % TWO_PI
    out = []
    for lo, hi in ((rel, min(rel + l2, TWO_PI)), (0.0, rel + l2 - TWO_PI)):
        lo, hi = max(lo, 0.0), min(hi, span)
        if hi - lo > 1e-9:
            out.append((a0 + lo, hi - lo))
    return out


def _arc_points(cc, rr, a, span):
    n = max(2, int(math.ceil(span / math.radians(4))))
    return [[cc[0] + rr * math.cos(a + span * i / n), cc[1] + rr * math.sin(a + span * i / n)] for i in range(n + 1)]


def clip_line(ln, c, R):
    """A sheet-mm line dict clipped to the circle (c, R): list of line dicts (exact arcs / circles stay exact)."""
    g = ln.get("g")
    keep = {k: v for k, v in ln.items() if k not in ("p", "g")}
    if g and g["t"] in ("circle", "arc"):
        cc, rr = g["c"], g["r"]
        ins = _arc_inside(cc, rr, c, R)
        if ins is None:
            return []
        if g["t"] == "circle":
            if ins[1] >= TWO_PI - 1e-12:
                return [ln]
            ivs, a0, span = [(ins[0], ins[1])], None, None
        else:
            a0 = math.radians(g["a0"])
            span = (math.radians(g["a1"]) - a0) % TWO_PI or TWO_PI
            if ins[1] >= TWO_PI - 1e-12:
                return [ln]
            ivs = _arc_intervals(a0, span, ins)
        out = []
        for a, sp in ivs:
            out.append({**keep, "p": [[round(x, 5), round(y, 5)] for x, y in _arc_points(cc, rr, a, sp)],
                        "g": {"t": "arc", "c": cc, "r": rr, "a0": round(math.degrees(a) % 360.0, 6),
                              "a1": round(math.degrees(a + sp) % 360.0 or 360.0, 6)}})
        return out
    pts = ln["p"]
    return [{**keep, "p": [[round(x, 5), round(y, 5)] for x, y in pc], "g": {"t": "line"} if g and g["t"] == "line" and len(pc) == 2 else None}
            for pc in _clip_poly(pts, c, R)]


def _detail_sheet(res, job, view, views, style):
    pv = views[view["parent"]]
    pjob, pres = job["parent"], res["parent"]
    (cu, cv), R = job["circle"]
    s = dm.scale_of(view, views)
    at = [float(x) for x in (view.get("at") or [150.0, 100.0])][:2]
    X = lambda p: [round(at[0] + s * (p[0] - cu), 5), round(at[1] + s * (p[1] - cv), 5)]   # noqa: E731
    Rs = R * s
    out = {"at": at, "scale": s, "scaleText": dm.fmt_scale(s), "approx": res.get("approx", False), "ms": res.get("ms"),
           "cached": res.get("cached", False), "c2": [cu, cv]}
    if res.get("error"):
        out["error"] = res["error"]

    def xf(ln):
        o = {**ln, "p": [X(p) for p in ln["p"]]}
        g = ln.get("g")
        if g:
            g = dict(g)
            if "c" in g:
                g["c"] = X(g["c"])
            if "r" in g:
                g["r"] = round(g["r"] * s, 6)
            o["g"] = g
        return o

    def clipped(lines):
        return [q for ln in lines for q in clip_line(xf(ln), at, Rs)]

    out["visible"] = clipped(pres.get("visible") or [])
    out["hidden"] = clipped(pres.get("hidden") or []) if style.get("hidden", True) else []
    out["tangent"] = clipped(pres.get("tangent") or []) if style.get("tangent", False) else []
    out["thread"] = clipped(pjob.get("threads") or []) if style.get("threads", "cosmetic") not in (False, "none", "off") else []
    hatch = _sheet_hatch(pres.get("hatch"), pjob, pv, X)
    for h in hatch:
        h["lines"] = [q["p"] for ln in h["lines"] for q in clip_line({"p": ln, "g": {"t": "line"}}, at, Rs)]
        h["faces"] = []   # the outlines are not clipped: only the lines are shown
    out["hatch"] = hatch
    out["bbox"] = [at[0] - Rs, at[1] - Rs, at[0] + Rs, at[1] + Rs]
    letter = dm.label_of(view, views)
    extra = [{"t": "circle", "c": at, "r": round(Rs, 5), "w": W_THIN, "layer": "VISIBLE"},
             _txt(at[0], at[1] + Rs + 6.0, f"{letter} ({dm.fmt_scale(s)})")]
    # the same circle and the letter on the parent
    P = parent_sheet_point(pjob, pv, views)
    pc = P((cu, cv))
    pRs = R * view_xf(pjob, pv, views)[1]
    extra.append({"t": "circle", "c": [round(pc[0], 5), round(pc[1], 5)], "r": round(pRs, 5), "w": W_THIN, "layer": "VISIBLE"})
    k = math.sqrt(0.5)
    extra.append(_txt(pc[0] + pRs * k + TEXT_H * 0.6, pc[1] + pRs * k + TEXT_H * 0.6, letter))
    out["extra"] = extra
    out["label"] = letter
    out["plan"] = {"origin": pc, "r": pRs}
    return out
