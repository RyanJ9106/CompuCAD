"""Quick Drawing (Stage 6D): one call makes a finished sheet of a model.

plan(project, bbox, ...)  -> drawing dict (front / right / top views + isometric on the smallest ISO sheet that fits at a
                             standard scale, title block filled, no annotations yet)
annotate(project, drawing, sheet, vres, statuses, values) -> ([annotation], [warning])   (overall width / depth / height as associative
                             dimensions, a callout for every hole feature, placed so that nothing overlaps)
Layout rules (first angle; third angle mirrors the top view above the front view):
  front (or the view with the largest silhouette) top left, right view to its right, top view below it, the isometric view
  in the first free corner at its own standard scale (never larger than the main scale); every gap leaves room for the
  dimension lines and labels that go with the view (left and above the main view, left of the top view).
"""
from __future__ import annotations

import math

from . import annotate as an, model as dm

GAP = 26.0                 # between two views (sheet mm): room for dimension lines / callouts
PAD_L, PAD_T, PAD_R, PAD_B = 30.0, 22.0, 12.0, 12.0     # frame to views (left: height dimension; top: width dimension)
ISO_GAP = 14.0
MIN_SCALE = 0.5            # the smallest sheet on which the views reach 1:2 wins
MAX_SCALE = 10.0
SIZE_ORDER = ["A4", "A3", "A2", "A1", "A0"]


def _rect_hit(a, b, pad=0.0):
    return a[0] < b[2] + pad and b[0] < a[2] + pad and a[1] < b[3] + pad and b[1] < a[3] + pad


def _inflate(r, m):
    return (r[0] - m, r[1] - m, r[2] + m, r[3] + m)


def _basis_extent(bbox, view):
    return dm._extent(bbox, dm.basis_of(view, {}, "first"))


def main_direction(bbox):
    """Direction (front | top | right) of the main view: the model's front when its silhouette is nearly as large as the
    largest one, else the largest silhouette (a flat plate is drawn from above, a long bar from its long side)."""
    best, area_best = "front", -1.0
    areas = {}
    for name in ("front", "top", "right"):
        W, H, _D = _basis_extent(bbox, {"kind": "base", "dir": name})
        areas[name] = W * H
    area_best = max(areas.values())
    if areas["front"] >= 0.7 * area_best:
        return "front"
    return max(areas, key=areas.get) if area_best > 0 else best


def _layout(sheet, ext, iso_ext, s, projection):
    """Rects of the views at scale s or None. ext = (W, H, D) of the main view; returns {front, right, side, iso, iso_s}."""
    x0, y0, x1, y1 = dm.frame_rect(sheet)
    W, H, D = ext
    title = (x1 - dm.TITLE_W - 6, y0 - 1, x1 + 1, y0 + dm.TITLE_H + 6)
    left = x0 + PAD_L
    third = projection == "third"
    ftop = y1 - PAD_T - ((D * s + GAP) if third else 0.0)
    front = (left, ftop - H * s, left + W * s, ftop)
    right = (front[2] + GAP, front[1], front[2] + GAP + D * s, front[3])
    if third:
        side = (left, front[3] + GAP, left + W * s, front[3] + GAP + D * s)
    else:
        side = (left, front[1] - GAP - D * s, left + W * s, front[1] - GAP)
    rects = {"front": front, "right": right, "side": side}
    lim = (x0 + 2, y0 + 2, x1 - PAD_R + 2, y1 - 4)
    for r in rects.values():
        if r[0] < lim[0] or r[2] > lim[2] or r[1] < y0 + PAD_B - 2 or r[3] > y1 - 8:
            return None
        if _rect_hit(r, title, 8.0):
            return None
    # isometric view: largest standard scale <= s that fits somewhere free (top right first), caption room below
    iso = None
    for a, b in dm.STANDARD_SCALES:
        si = a / b
        if si > s + 1e-9:
            continue
        w, h = iso_ext[0] * si, iso_ext[1] * si + (8.0 if abs(si - s) > 1e-9 else 0.0)
        if si < s / 4.0 - 1e-9:
            break
        placed = None
        y = y1 - PAD_T / 2 - h
        while y >= y0 + PAD_B and placed is None:
            x = x1 - PAD_R - w
            while x >= x0 + 4 and placed is None:
                r = (x, y, x + w, y + h)
                if not any(_rect_hit(r, o, ISO_GAP) for o in rects.values()) and not _rect_hit(r, title, 6.0):
                    placed = r
                x -= 4.0
            y -= 4.0
        if placed:
            iso = (placed, si)
            break
    if iso is None:
        return None
    rects["iso"], rects["iso_s"] = iso
    return rects


def plan(project, bbox, size=None, orientation=None, projection="first", name=None, direction=None):
    """A new drawing (see module docstring). `size` / `orientation` fix those choices, else the smallest sheet on which the
    views reach MIN_SCALE wins (landscape unless portrait gives a larger scale)."""
    if not bbox:
        raise dm.DrawingError("Nothing to draw: the model has no visible bodies")
    d0 = direction or main_direction(bbox)
    view0 = {"kind": "base", "dir": d0}
    ext = _basis_extent(bbox, view0)
    ext = tuple(max(x, 1e-3) for x in ext)
    iso_ext = _basis_extent(bbox, {"kind": "iso", "dir": "iso"})
    sizes = [size] if size else SIZE_ORDER
    orients = [orientation] if orientation else ["landscape", "portrait"]
    choice = None
    for sz in sizes:
        cand = []
        for o in orients:
            sheet = {"size": sz, "orientation": o}
            for a, b in dm.STANDARD_SCALES:
                s = a / b
                if s > MAX_SCALE:
                    continue
                lay = _layout(sheet, ext, iso_ext, s, projection)
                if lay:
                    cand.append((s, o, lay))
                    break
        if cand:
            best = max(cand, key=lambda c: (round(c[0], 9), c[1] == "landscape"))
            choice = (sz, *best)
            if best[0] >= MIN_SCALE - 1e-9 or sz == sizes[-1]:
                break
    if choice is None:
        raise dm.DrawingError("The views do not fit any ISO sheet")
    sz, s, o, lay = choice
    cx = lambda r: (r[0] + r[2]) / 2   # noqa: E731
    cy = lambda r: (r[1] + r[3]) / 2   # noqa: E731
    fr = lay["front"]
    third = projection == "third"
    sc = dm.fmt_scale(s)
    views = [
        {"id": "v1", "kind": "base", "source": {"bodies": None, "components": None}, "dir": d0,
         "at": [round(cx(fr), 2), round(cy(fr), 2)], "scale": sc,
         "style": {"hidden": True, "tangent": False, "threads": "cosmetic", "centerMarks": True}},
        {"id": "v2", "kind": "projected", "parent": "v1", "side": "right", "at": [round(cx(lay["right"]), 2), round(cy(fr), 2)]},
        {"id": "v3", "kind": "projected", "parent": "v1", "side": "top" if third else "bottom",
         "at": [round(cx(fr), 2), round(cy(lay["side"]), 2)]},
    ]
    ir, si = lay["iso"], lay["iso_s"]
    ih = ir[3] - ir[1] - (8.0 if abs(si - s) > 1e-9 else 0.0)
    views.append({"id": "v4", "kind": "iso", "parent": "v1", "dir": "iso", "scale": dm.fmt_scale(si),
                  "at": [round(cx(ir), 2), round(ir[1] + (ir[3] - ir[1] - ih) + ih / 2, 2)],
                  "style": {"centerMarks": False, "hidden": False}})
    title = dict(dm.DEFAULT_TITLE)
    ds = dm.drawings_of(project)
    k = 1 + sum(1 for x in ds if str(x.get("name") or "").startswith("Quick Drawing"))
    nm = name or ("Quick Drawing" if k == 1 else f"Quick Drawing {k}")
    return {"id": dm.next_id(ds, "d"), "name": nm, "standard": "iso", "projection": projection, "quick": True,
            "sheets": [{"id": "s1", "size": sz, "orientation": o, "title": title, "views": views, "annotations": []}]}


# --------------------------------------------------------------------------- annotations
def _extreme_ref(vc, k):
    """(lo_item, hi_item) = the visible geometry reaching the smallest / largest sheet coordinate k (0 x, 1 y) of a view:
    items {value, line, kind: line | end | circle | arc, point}. None entries where nothing can be referenced."""
    cands = []
    for ln in vc.lines:
        if ln["cls"] != "visible":
            continue
        g = ln.get("g")
        if g and g.get("t") == "circle":
            c, r = g["c"], g["r"]
            cands += [{"value": c[k] - r, "line": ln, "kind": "circle", "side": 0}, {"value": c[k] + r, "line": ln, "kind": "circle", "side": 1}]
        elif g and g.get("t") == "arc":
            for p in (ln["p"][0], ln["p"][-1]):
                cands.append({"value": p[k], "line": ln, "kind": "arc", "side": None})
            c, r = g["c"], g["r"]
            for ang in (0, 90, 180, 270):
                span = (g["a1"] - g["a0"]) % 360
                if (ang - g["a0"]) % 360 <= span:
                    p = (c[0] + r * math.cos(math.radians(ang)), c[1] + r * math.sin(math.radians(ang)))
                    cands.append({"value": p[k], "line": ln, "kind": "arc", "side": None})
        elif an._is_straight(ln):
            a, b = tuple(ln["p"][0]), tuple(ln["p"][-1])
            d = an._unit(an._sub(b, a))
            perp = abs(d[k]) < 1e-3          # the line stands across the measured direction
            for p in (a, b):
                cands.append({"value": p[k], "line": ln, "kind": "line" if perp else "end", "point": p, "side": None})
        else:   # polyline / spline: its sampled points
            for p in ln["p"]:
                cands.append({"value": p[k], "line": ln, "kind": "arc", "side": None})
    if not cands:
        return None, None
    rank = {"line": 0, "end": 1, "circle": 2, "arc": 3}
    out = []
    for sign in (1, -1):
        extreme = min(sign * c["value"] for c in cands)
        near = [c for c in cands if abs(sign * c["value"] - extreme) < 0.02]
        out.append(min(near, key=lambda c: rank[c["kind"]]))
    return out[0], out[1]


def _bbox_rect(res):
    bb = res.get("bbox")
    return tuple(bb) if bb else None


class _Placer:
    """Resolves candidate annotations and keeps the ones that do not collide with anything placed so far."""

    def __init__(self, project, drawing, sheet, vres, statuses, values):
        self.project, self.sheet, self.statuses, self.values = project, sheet, statuses, values
        self.views = dm.views_by_id(sheet)
        self.h = an.text_h(sheet)
        self.ctx = {vid: an.ViewCtx(vid, self.views[vid], r) for vid, r in vres.items() if r and not r.get("error") and vid in self.views}
        self.vrect = {vid: tuple(r["bbox"]) for vid, r in vres.items() if r and r.get("bbox") and vid in self.views}
        x0, y0, x1, y1 = dm.frame_rect(sheet)
        self.frame = (x0 + 3, y0 + 3, x1 - 3, y1 - 3)
        self.title = (x1 - dm.TITLE_W - 1, y0 - 1, x1 + 1, y0 + dm.TITLE_H + 1)
        self.placed = []            # (rect, id)
        self.segs = []              # callout leaders (p, q)
        self.anns = []
        self.warnings = []
        self.ids = {a.get("id") for a in sheet.get("annotations") or []}

    def new_id(self):
        k = 1
        while f"a{k}" in self.ids:
            k += 1
        self.ids.add(f"a{k}")
        return f"a{k}"

    def resolve(self, a):
        return an._resolve_one(self.project, self.statuses, self.values, self.ctx, dict(a, id=a.get("id") or "tmp"), self.h)

    def free(self, rect, own=None, text_only=None, margin=0.4):
        """No collision of `rect` with the frame border, title block, other views (own view allowed when `own` is given)
        or annotations placed before."""
        if rect[0] < self.frame[0] or rect[1] < self.frame[1] or rect[2] > self.frame[2] or rect[3] > self.frame[3]:
            return False
        if _rect_hit(rect, self.title, -margin):
            return False
        for vid, vr in self.vrect.items():
            if vid == own:
                continue
            if _rect_hit(rect, vr, -margin):
                return False
        for pr, _id in self.placed:
            if _rect_hit(rect, pr, -margin):
                return False
        if text_only is not None and own in self.vrect and _rect_hit(text_only, self.vrect[own], 1.0):
            return False
        return True

    def try_candidates(self, base, offs, own):
        for off in offs:
            a = dict(base, off=off)
            r = self.resolve(a)
            if r.get("status") != "ok" or not r.get("bbox"):
                continue
            if self.free(tuple(r["bbox"]), own):
                return a, r
        return None, None

    def accept(self, a, r):
        a["id"] = a.get("id") or self.new_id()
        self.placed.append((tuple(r["bbox"]), a["id"]))
        self.anns.append(a)


def _seg_hits_rect(p, q, r):
    """Does the segment p-q cross the rectangle r?"""
    n = 24
    for i in range(1, n):
        t = i / n
        x, y = p[0] + (q[0] - p[0]) * t, p[1] + (q[1] - p[1]) * t
        if r[0] < x < r[2] and r[1] < y < r[3]:
            return True
    return False


def annotate(project, drawing, sheet, vres, statuses=None, values=None):
    """Overall dimensions and hole callouts of a quick drawing sheet: ([annotation dict], [warning]). Nothing is changed in `project`."""
    pl = _Placer(project, drawing, sheet, vres, statuses, values)
    views = pl.views
    third = (drawing.get("projection") or "first") == "third"
    main = next((v for v in sheet["views"] if v.get("kind") == "base"), None)
    if main is None or main["id"] not in pl.ctx:
        return [], ["The main view could not be computed"]
    done_circle = set()
    steps = (8.0, 14.0, 20.0, 26.0)

    def overall(vid, orient, prefer):
        vc = pl.ctx.get(vid)
        if vc is None:
            return
        k = 0 if orient == "h" else 1
        lo, hi = _extreme_ref(vc, k)
        if lo is None or hi is None:
            return
        if lo["kind"] == "circle" and hi["kind"] == "circle" and lo["line"] is hi["line"] or \
                (lo["kind"] == "circle" and hi["kind"] == "circle" and lo["line"].get("g") and hi["line"].get("g")
                 and abs(lo["line"]["g"]["r"] - hi["line"]["g"]["r"]) < 1e-6 and
                 an._len(an._sub(lo["line"]["g"]["c"], hi["line"]["g"]["c"])) < 1e-6):
            key = (vid, tuple(round(x, 2) for x in lo["line"]["g"]["c"]))
            if key in done_circle:
                return
            done_circle.add(key)
            ref = an.make_ref(vc, lo["line"], "circle")
            base = {"kind": "dim", "type": "diameter", "view": vid, "refs": [ref]}
            offs = [[a, 6.0] for a in (45, 135, -45, -135, 0, 180)]
            a, r = pl.try_candidates(base, offs, vid)
            if a:
                pl.accept(a, r)
            return
        if "arc" in (lo["kind"], hi["kind"]) or "circle" in (lo["kind"], hi["kind"]):
            return
        refs = []
        for it in (lo, hi):
            on = "line" if it["kind"] == "line" else "end"
            refs.append(an.make_ref(vc, it["line"], on, it.get("point")))
        base = {"kind": "dim", "type": "linear", "view": vid, "orient": orient, "refs": refs}
        offs = []
        for sgn in prefer:
            offs += [[0.0, sgn * d] for d in steps]
        a, r = pl.try_candidates(base, offs, vid)
        if a is None:
            pl.warnings.append(f"No free place for the {'width' if orient == 'h' else 'height'} dimension of view {vid}")
            return
        pl.accept(a, r)

    v_side = next((v for v in sheet["views"] if v.get("kind") == "projected" and v.get("side") in ("top", "bottom")), None)
    v_right = next((v for v in sheet["views"] if v.get("kind") == "projected" and v.get("side") == "right"), None)
    # width: along the main view, on the side away from the top view; height: left of the main view
    overall(main["id"], "h", (-1.0, 1.0) if third else (1.0, -1.0))
    overall(main["id"], "v", (1.0, -1.0))
    if v_side is not None:      # depth: vertical extent of the top view, left of it
        overall(v_side["id"], "v", (1.0, -1.0))
    elif v_right is not None:
        overall(v_right["id"], "h", (1.0, -1.0))
    _callouts(pl, sheet)
    return pl.anns, pl.warnings


def _callouts(pl, sheet):
    """One callout per hole feature (and per cut extrude of circles), on the view that shows its circles end on."""
    from . import annotate as an2
    order = [v["id"] for v in sheet["views"] if dm.is_aligned(v) or v.get("kind") == "base"]
    seen = set()
    h = pl.h
    for vid in order:
        vc = pl.ctx.get(vid)
        if vc is None or dm.is_pictorial(vc.view):
            continue
        rounds = [ln for ln in vc.lines if an._is_round(ln) and ln["cls"] == "visible"]
        groups = [g for g in an._circle_groups(rounds) if g["full"]]
        byf = {}
        for g in groups:
            for t in an._names_of(g["lines"]):
                fid = str(t).split("/")[0]
                f = an._feature(pl.project, fid)
                if f is None or f.get("suppressed"):
                    continue
                if f.get("type") == "hole" or (f.get("type") == "extrude" and f.get("operation") == "cut"):
                    byf.setdefault(fid, []).append(g)
        for fid, gs in byf.items():
            if fid in seen:
                continue
            seen.add(fid)
            g = max(gs, key=lambda x: x["r"])
            ref = an.make_ref(vc, g["lines"][0], "circle")
            ref["q"] = vc.to_model(g["c"])
            base = {"kind": "callout", "view": vid, "ref": ref}
            lines = an.callout_lines(pl.project, pl.statuses, pl.values, vc, {"t": "circle", "c": g["c"], "r": g["r"]}, ref)
            if not lines:
                continue
            wmax = max(an.tw(s, h) for s in lines)
            boxh = h * 1.6 * len(lines) + an.TEXT_GAP + 1.0
            c = g["c"]
            cands = []
            fx0, fy0, fx1, fy1 = pl.frame
            x = fx0
            while x <= fx1 - wmax - 2:
                y = fy0
                while y <= fy1 - boxh:
                    for right in (True, False):
                        if right:
                            tr = (x + 0.5, y + 1.0, x + 0.5 + wmax, y + boxh)
                        else:
                            tr = (x - 0.5 - wmax, y + 1.0, x - 0.5, y + boxh)
                        lead = an._len((x - c[0], y - c[1]))
                        if lead < g["r"] + 5.0:
                            continue
                        cands.append((lead, (x, y), right, tr))
                    y += 4.0
                x += 5.0
            cands.sort(key=lambda t: t[0])
            tried, placed = 0, False
            for lead, (x, y), right, tr in cands:
                tr_full = (tr[0] - 1.5, tr[1] - 1.5, tr[2] + 2.0, tr[3] + 0.5)
                if not pl.free(tr_full, vid, text_only=tr_full):
                    continue
                if any(_seg_hits_rect(c, (x, y), r) for r, _i in pl.placed):
                    continue
                if any(_seg_hits_rect(c, (x, y), vr) for v2, vr in pl.vrect.items() if v2 != vid):
                    continue
                if any(_segs_cross(c, (x, y), s0, s1) for s0, s1 in pl.segs):
                    continue
                tried += 1
                if tried > 40:
                    break
                a = dict(base, off=[round(x - c[0], 2), round(y - c[1], 2)])
                r = pl.resolve(a)
                if r.get("status") != "ok" or not r.get("bbox"):
                    continue
                trect = _text_rect(r["items"]) or tr_full
                trect = (trect[0] - 0.5, trect[1] - 0.5, trect[2] + 0.5, trect[3] + 0.5)
                if not pl.free(trect, vid, text_only=trect):
                    continue
                a["id"] = pl.new_id()
                pl.placed.append((trect, a["id"]))
                pl.segs.append((c, (x, y)))
                pl.anns.append(a)
                placed = True
                break
            if not placed:
                pl.warnings.append(f"No free place for the callout of {fid}")


def _segs_cross(p, q, r, s):
    def ccw(a, b, c):
        return (c[1] - a[1]) * (b[0] - a[0]) > (b[1] - a[1]) * (c[0] - a[0])
    return ccw(p, r, s) != ccw(q, r, s) and ccw(p, q, r) != ccw(p, q, s)


def _text_rect(items):
    ts = [it for it in items if it.get("t") == "text"]
    return an._bbox(ts) if ts else None
