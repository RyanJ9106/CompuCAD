"""Drawing annotations (Stage 6B): dimensions, centre marks / lines, hole and thread callouts, notes.

resolve(project, drawing, sheet, vres, statuses, values, extra=None) -> {"annotations": {id: result}, "auto": [result]}
`vres` = the sheet's view results (service.drawing_views, sheet mm; each carries `c2` = the model-plane point that
lands on the view's `at`). Nothing here touches the model: annotations are laid out on the projected lines.

Annotation format (sheet["annotations"]; positions in sheet mm, y up; q = model-plane point of the view, i.e. the
sheet point p maps to q = (p - at) / scale + c2, so it does not depend on where the view sits or its scale):
  dim       {id, kind: "dim", type: linear | aligned | radius | diameter | angle | ordinate, view, refs: [ref, ..],
             orient: h | v (linear, ordinate), off: [..] (label placement, see below), text: null | "<> TYP"
             ("<>" = the measured value with its Ø / R prefix), tol: {kind: none | sym | dev | limits | fit,
             upper, lower, fit: "H7"}, prec: decimals (default: up to 2, trailing zeros dropped), val (value when
             placed, shown while orphaned)}
            off: linear / aligned [t, d]: d = signed gap of the dimension line beyond the outermost reference point
            on that side of the measured direction, t = text shift along the line from its middle;
            radius / diameter [angle deg, d]: leader direction from the centre, d = text distance beyond the rim
            (< 0: inside); angle [r, s1, s2]: arc radius, sides of the two lines (+-1 along each line's canonical
            direction); ordinate [level]: leader end coordinate relative to the view's `at` (y for orient h, x for v).
            Instead of `off` a file may give `at` (sheet point), converted on the fly (handy for hand-written files).
  centermark {id, kind: "centermark", view, ref (circle)} | {.., key, hidden: true} hides the automatic mark / line `key`
  centerline {id, kind: "centerline", view, refs: [circle, circle] | [line, line]}
  callout   {id, kind: "callout", view, ref (circle of a hole, or a hole wall outline), off: [dx, dy] text start from
            the circle centre, text: null | override}
  note      {id, kind: "note", text, at: [x, y] (sheet), leader: null | {view, ref}}
Ref: {ft: [face tag, face tag] | tag: silhouette face tag, on: line | end | circle | center, end: 0 | 1 (end of the
line in (x, y) order), q: [x, y] model-plane point (line: midpoint, circle: centre), qd: [dx, dy] (line half vector),
r: radius (circle, model mm)}. The name decides (exact tags, else the same families without `#k`); q only chooses
between several lines / circles with that name. No line with the name -> the annotation is orphaned (drawn red at q).
Values are model sizes (sheet distances / view scale on the exact projected geometry), never read off the paper.

Automatic centre marks (view style `centerMarks`, default on for orthographic views): a cross on every circle /
arc >= 180 deg (concentric ones once), circles of one size on one horizontal / vertical line joined by one centre
line, and a centre line between the two silhouette lines of every cylinder seen from the side (hole walls too).
Each has a `key`; a `centermark` annotation with that key and `hidden: true` removes it.

Result: {id, kind, status: ok | orphaned, msg?, value?, text?, items: [render item], bbox, anchors, off?, view}.
Render items follow sheet.py plus {"t": "poly", "p", "fill": True} (arrows) and text "rot" (deg); dimension items
carry `dimOf` and one {"t": "dim", ...} item with what DXF needs for a real DIMENSION entity (export.py).
"""
from __future__ import annotations

import math
import re

from . import model as dm

DIM_W = 0.25          # ISO 128 thin line (line group 0.5)
CENTER_W = 0.25
EXT_GAP = 0.8         # gap between the outline and an extension line
EXT_OVER = 2.0        # extension line beyond the dimension line
TEXT_GAP = 1.0        # text above the dimension line
CM_OVER = 2.5         # centre lines beyond the outline
TOL = 0.05            # sheet mm: same line / circle
CHAR_W = 0.78         # text width per character / cap height (Arial, approx.)
ORPHAN = "#d0342c"


def text_h(sheet):
    return 2.5 if str(sheet.get("size") or "A3").upper() == "A4" else 3.5


def arrow_l(h):
    return 2.5 if h <= 2.5 else 3.0


# --------------------------------------------------------------------------- numbers / text
def fmt(v, prec=None):
    if v is None:
        return "?"
    if prec is None or prec == "":
        s = f"{v:.2f}".rstrip("0").rstrip(".")
    else:
        s = f"{v:.{int(prec)}f}"
    return "0" if s in ("-0", "-0.0", "-0.00") or re.fullmatch(r"-0\.?0*", s) else s


def fmt_fine(v, prec=None):
    """A tolerance / limit number: up to 4 decimals without trailing zeros unless `prec` is given."""
    if prec is None or prec == "":
        s = f"{v:.4f}".rstrip("0").rstrip(".")
        return "0" if re.fullmatch(r"-?0", s) else s
    return fmt(v, prec)


def fmt_tol(v, prec=None):
    """+0.1 / -0.05 / 0 (a deviation)."""
    if abs(v) < 1e-12:
        return "0"
    return ("+" if v > 0 else "-") + fmt_fine(abs(v), prec)


def _num(x):
    if x is None or x == "":
        return None
    try:
        return float(x)
    except (TypeError, ValueError):
        return None


# ISO 286-1 standard tolerance grades IT4..IT13 (um) for nominal sizes up to 500 mm
_RANGES = [3, 6, 10, 18, 30, 50, 80, 120, 180, 250, 315, 400, 500]
_IT = {
    4: [3, 4, 4, 5, 6, 7, 8, 10, 12, 14, 16, 18, 20],
    5: [4, 5, 6, 8, 9, 11, 13, 15, 18, 20, 23, 25, 27],
    6: [6, 8, 9, 11, 13, 16, 19, 22, 25, 29, 32, 36, 40],
    7: [10, 12, 15, 18, 21, 25, 30, 35, 40, 46, 52, 57, 63],
    8: [14, 18, 22, 27, 33, 39, 46, 54, 63, 72, 81, 89, 97],
    9: [25, 30, 36, 43, 52, 62, 74, 87, 100, 115, 130, 140, 155],
    10: [40, 48, 58, 70, 84, 100, 120, 140, 160, 185, 210, 230, 250],
    11: [60, 75, 90, 110, 130, 160, 190, 220, 250, 290, 320, 360, 400],
    12: [100, 120, 150, 180, 210, 250, 300, 350, 400, 460, 520, 570, 630],
    13: [140, 180, 220, 270, 330, 390, 460, 540, 630, 720, 810, 890, 970],
}
# ISO 286-2 fundamental deviations of shafts (um): es for d..h, ei for k..p (k: grades 4..7, else 0)
_SHAFT_ES = {
    "d": [-20, -30, -40, -50, -65, -80, -100, -120, -145, -170, -190, -210, -230],
    "e": [-14, -20, -25, -32, -40, -50, -60, -72, -85, -100, -110, -125, -135],
    "f": [-6, -10, -13, -16, -20, -25, -30, -36, -43, -50, -56, -62, -68],
    "g": [-2, -4, -5, -6, -7, -9, -10, -12, -14, -15, -17, -18, -20],
    "h": [0] * 13,
}
_SHAFT_EI = {
    "k": [0, 1, 1, 1, 2, 2, 2, 3, 3, 4, 4, 4, 5],
    "m": [2, 4, 6, 7, 8, 9, 11, 13, 15, 17, 20, 21, 23],
    "n": [4, 8, 10, 12, 15, 17, 20, 23, 27, 31, 34, 37, 40],
    "p": [6, 12, 15, 18, 22, 26, 32, 37, 43, 50, 56, 62, 68],
}


def iso286(size, cls):
    """(upper, lower) deviation in mm of a tolerance class like H7 / h6 / g6 / K7 at a nominal size, or None when the
    class / size is outside the built-in table (holes A..C, R..ZC, shafts a..c, r..zc, grades outside 4..13)."""
    m = re.fullmatch(r"\s*([A-Za-z]{1,2})\s*(\d{1,2})\s*", str(cls or ""))
    if not m or size is None or size <= 0 or size > 500:
        return None
    letter, g = m.group(1), int(m.group(2))
    if g not in _IT:
        return None
    k = next(i for i, top in enumerate(_RANGES) if size <= top)
    it = _IT[g][k]
    hole = letter[0].isupper()
    lo = letter.lower()
    if lo == "js":
        up, dn = it / 2, -it / 2
    elif not hole:
        if lo in _SHAFT_ES:
            up = _SHAFT_ES[lo][k]
            dn = up - it
        elif lo in _SHAFT_EI:
            ei = _SHAFT_EI[lo][k] if (lo != "k" or 4 <= g <= 7) else 0
            dn, up = ei, ei + it
        else:
            return None
    else:
        if lo in _SHAFT_ES:          # D..H: EI = -es
            dn = -_SHAFT_ES[lo][k]
            up = dn + it
        elif lo in ("k", "m", "n", "p"):
            delta = (it - _IT[g - 1][k]) if (g - 1) in _IT and k > 0 else 0
            limit = 7 if lo == "p" else 8
            if g <= limit:
                ei = _SHAFT_EI[lo][k] if (lo != "k" or 4 <= g <= 7) else 0
                es = -ei + delta
            elif lo == "k" or lo == "n":
                es = 0
            elif lo == "m":
                es = -_SHAFT_EI["m"][k]
            else:
                return None
            up, dn = es, es - it
        else:
            return None
    return up / 1000.0, dn / 1000.0


def tol_parts(tol, value, prec=None):
    """Tolerance of a dimension -> (suffix text, stacked (upper, lower) | None, replace_value)."""
    if not tol or (tol.get("kind") or "none") == "none":
        return "", None, False
    k = tol.get("kind")
    up, lo = _num(tol.get("upper")), _num(tol.get("lower"))
    if k == "sym":
        return f" ±{fmt_fine(abs(up if up is not None else (lo or 0)), prec)}", None, False
    if k == "dev":
        return "", (fmt_tol(up or 0.0, prec), fmt_tol(lo if lo is not None else -(up or 0.0), prec)), False
    if k == "limits":
        u = value + (up or 0.0)
        lw = value + (lo if lo is not None else -(up or 0.0))
        return "", (fmt_fine(u, prec), fmt_fine(lw, prec)), True
    if k == "fit":
        cls = str(tol.get("fit") or "").strip()
        dev = iso286(abs(value), cls) if cls else None
        s = f" {cls}" if cls else ""
        if dev:
            s += f" ({fmt_tol(dev[0])}/{fmt_tol(dev[1])})"
        return s, None, False
    return "", None, False


# --------------------------------------------------------------------------- 2D helpers
def _sub(a, b):
    return (a[0] - b[0], a[1] - b[1])


def _add(a, b, k=1.0):
    return (a[0] + k * b[0], a[1] + k * b[1])


def _dot(a, b):
    return a[0] * b[0] + a[1] * b[1]


def _len(a):
    return math.hypot(a[0], a[1])


def _unit(a):
    n = _len(a)
    return (a[0] / n, a[1] / n) if n > 1e-12 else (1.0, 0.0)


def _perp(u):
    return (-u[1], u[0])


def _r(p):
    return [round(float(p[0]), 4), round(float(p[1]), 4)]


def _seg_dist(p, a, b):
    ab = _sub(b, a)
    L2 = _dot(ab, ab)
    t = 0.0 if L2 < 1e-12 else max(0.0, min(1.0, _dot(_sub(p, a), ab) / L2))
    return _len(_sub(p, _add(a, ab, t)))


def _canon(a, b):
    """Line ends in (x, y) order (0.01 mm ties)."""
    ka = (round(a[0], 2), round(a[1], 2))
    kb = (round(b[0], 2), round(b[1], 2))
    return (a, b) if ka <= kb else (b, a)


# --------------------------------------------------------------------------- view context, names
class ViewCtx:
    def __init__(self, vid, view, res):
        self.vid = vid
        self.view = view
        self.res = res
        self.at = tuple(res.get("at") or (view or {}).get("at") or (0, 0))
        self.s = float(res.get("scale") or 1.0)
        self.c2 = tuple(res.get("c2") or (0.0, 0.0))
        self.lines = [dict(ln, cls=k) for k in ("visible", "hidden", "tangent") for ln in res.get(k) or []]

    def to_sheet(self, q):
        return (self.at[0] + self.s * (q[0] - self.c2[0]), self.at[1] + self.s * (q[1] - self.c2[1]))

    def to_model(self, p):
        return [round((p[0] - self.at[0]) / self.s + self.c2[0], 6), round((p[1] - self.at[1]) / self.s + self.c2[1], 6)]


def _fam(t):
    return re.sub(r"#\d+", "", str(t))


def _names_match(ln, ref, family=False):
    if ref.get("ft"):
        ft = ln.get("ft")
        if not ft:
            return False
        a = sorted(ref["ft"])
        b = sorted(ft)
        if family:
            a, b = sorted(_fam(x) for x in a), sorted(_fam(x) for x in b)
        return a == b
    if ref.get("tag"):
        t = ln.get("tag")
        if not t:
            return False
        return (_fam(t) == _fam(ref["tag"])) if family else t == ref["tag"]
    return False


def _is_straight(ln):
    g = ln.get("g")
    return (g and g.get("t") == "line") or (not g and len(ln["p"]) == 2)


def _is_round(ln):
    g = ln.get("g")
    return bool(g and g.get("t") in ("circle", "arc"))


def _line_groups(lines):
    """Collinear pieces that touch or overlap merged (one edge split by HLR into visible / hidden parts): [{a, b, d, lines}]
    (a, b in (x, y) order). Pieces with a gap between them stay apart (a section's cut outline broken by a hole carries
    the same names on both sides); refs pick among them by their stored point."""
    rows = []
    for ln in lines:
        a, b = tuple(ln["p"][0]), tuple(ln["p"][-1])
        if _len(_sub(b, a)) < 1e-6:
            continue
        d = _unit(_sub(b, a))
        if d[0] < -1e-9 or (abs(d[0]) < 1e-9 and d[1] < 0):
            d = (-d[0], -d[1])
        rows.append((ln, a, b, d))
    groups = []
    for ln, a, b, d in rows:
        hit = None
        for g in groups:
            if abs(g["d"][0] * d[1] - g["d"][1] * d[0]) < 1e-3 and abs(_dot(_sub(a, g["a"]), _perp(g["d"]))) < TOL:
                t0, t1 = sorted((_dot(_sub(a, g["o"]), g["d"]), _dot(_sub(b, g["o"]), g["d"])))
                if t0 <= g["t1"] + TOL and t1 >= g["t0"] - TOL:
                    hit = g
                    break
        if hit is None:
            groups.append({"o": a, "a": a, "b": b, "d": d, "t0": 0.0, "t1": 0.0, "lines": []})
            hit = groups[-1]
        hit["lines"].append(ln)
        ts = [hit["t0"], hit["t1"], _dot(_sub(a, hit["o"]), hit["d"]), _dot(_sub(b, hit["o"]), hit["d"])]
        hit["t0"], hit["t1"] = min(ts), max(ts)
        hit["a"], hit["b"] = _add(hit["o"], hit["d"], hit["t0"]), _add(hit["o"], hit["d"], hit["t1"])
    merged = True
    while merged:   # pieces added out of order can bridge two groups
        merged = False
        for i, g in enumerate(groups):
            for h in groups[i + 1:]:
                if abs(g["d"][0] * h["d"][1] - g["d"][1] * h["d"][0]) < 1e-3 and abs(_dot(_sub(h["a"], g["a"]), _perp(g["d"]))) < TOL:
                    t0, t1 = sorted((_dot(_sub(h["a"], g["o"]), g["d"]), _dot(_sub(h["b"], g["o"]), g["d"])))
                    if t0 <= g["t1"] + TOL and t1 >= g["t0"] - TOL:
                        g["lines"] += h["lines"]
                        g["t0"], g["t1"] = min(g["t0"], t0), max(g["t1"], t1)
                        g["a"], g["b"] = _add(g["o"], g["d"], g["t0"]), _add(g["o"], g["d"], g["t1"])
                        groups.remove(h)
                        merged = True
                        break
            if merged:
                break
    for g in groups:
        g["a"], g["b"] = _canon(g["a"], g["b"])
        g["hidden"] = all(ln["cls"] == "hidden" for ln in g["lines"])
    return groups


def _circle_groups(lines):
    groups = []
    for ln in lines:
        g = ln["g"]
        c, r = tuple(g["c"]), float(g["r"])
        span = 360.0 if g["t"] == "circle" else (g["a1"] - g["a0"]) % 360.0
        hit = next((x for x in groups if _len(_sub(x["c"], c)) < TOL and abs(x["r"] - r) < TOL), None)
        if hit is None:
            groups.append({"c": c, "r": r, "span": span, "arcs": [g], "lines": [ln]})
        else:
            hit["span"] += span
            hit["arcs"].append(g)
            hit["lines"].append(ln)
    for g in groups:
        g["full"] = g["span"] >= 359.0
        g["hidden"] = all(ln["cls"] == "hidden" for ln in g["lines"])
    return groups


def find_ref(vc, ref):
    """Geometry of a ref in the view (sheet mm) or None:
    {"t": "line", a, b, d} | {"t": "point", p} | {"t": "circle", c, r, full, arcs}."""
    on = ref.get("on") or "line"
    for family in (False, True):
        cand = [ln for ln in vc.lines if _names_match(ln, ref, family)]
        if not cand:
            continue
        qs = vc.to_sheet(ref["q"]) if ref.get("q") else None
        if on in ("line", "end", "mid"):
            groups = _line_groups([ln for ln in cand if _is_straight(ln)])
            if not groups:
                continue
            g = min(groups, key=lambda x: _seg_dist(qs, x["a"], x["b"])) if qs else groups[0]
            if on == "line":
                return {"t": "line", "a": g["a"], "b": g["b"], "d": g["d"], "hidden": g["hidden"]}
            if on == "mid":
                return {"t": "point", "p": _add(g["a"], _sub(g["b"], g["a"]), 0.5)}
            return {"t": "point", "p": g["b"] if int(ref.get("end") or 0) else g["a"]}
        groups = _circle_groups([ln for ln in cand if _is_round(ln)])
        if not groups:
            continue
        g = min(groups, key=lambda x: _len(_sub(qs, x["c"]))) if qs else groups[0]
        if on == "center":
            return {"t": "point", "p": g["c"], "circle": g}
        return {"t": "circle", "c": g["c"], "r": g["r"], "full": g["full"], "arcs": g["arcs"], "hidden": g["hidden"]}
    return None


def fallback_ref(vc, ref):
    """Geometry from the stored q / qd / r (orphaned annotations are drawn where they were)."""
    q = ref.get("q")
    if not q or vc is None:
        return None
    p = vc.to_sheet(q)
    on = ref.get("on") or "line"
    if on == "line":
        qd = ref.get("qd") or [1.0, 0.0]
        a = vc.to_sheet((q[0] - qd[0], q[1] - qd[1]))
        b = vc.to_sheet((q[0] + qd[0], q[1] + qd[1]))
        a, b = _canon(a, b)
        return {"t": "line", "a": a, "b": b, "d": _unit(_sub(b, a))}
    if on == "circle":
        return {"t": "circle", "c": p, "r": float(ref.get("r") or 1.0) * vc.s, "full": True, "arcs": []}
    return {"t": "point", "p": p}


def make_ref(vc, line, on, point=None):
    """A ref for a projected line (the client builds the same in dims.js): on line | end | circle | center | mid."""
    ref = {}
    if line.get("ft"):
        ref["ft"] = list(line["ft"])
    elif line.get("tag"):
        ref["tag"] = line["tag"]
    ref["on"] = on
    g = line.get("g")
    if on in ("circle", "center") and g and g.get("c"):
        ref["q"] = vc.to_model(g["c"])
        ref["r"] = round(float(g["r"]) / vc.s, 6)
    else:
        a, b = _canon(tuple(line["p"][0]), tuple(line["p"][-1]))
        m = _add(a, _sub(b, a), 0.5)
        ref["q"] = vc.to_model(m)
        qa = vc.to_model(a)
        ref["qd"] = [round(ref["q"][0] - qa[0], 6), round(ref["q"][1] - qa[1], 6)]
        if on == "end":
            ref["end"] = 0 if point is None or _len(_sub(point, a)) <= _len(_sub(point, b)) else 1
            ref["q"] = vc.to_model(b if ref["end"] else a)
            ref.pop("qd", None)
    return ref


# --------------------------------------------------------------------------- render items
def _ln(pts, owner, w=DIM_W, layer="DIM", dash=None):
    it = {"t": "line", "p": [_r(p) for p in pts], "w": w, "layer": layer}
    if dash:
        it["dash"] = dash
    if owner:
        it["dimOf"] = owner
    return it


def _arrow(tip, d, al, owner):
    """Filled arrow head with its tip at `tip`, pointing along d (30 deg included angle)."""
    d = _unit(d)
    n = _perp(d)
    hw = al * math.tan(math.radians(15))
    b = _add(tip, d, -al)
    it = {"t": "poly", "p": [_r(tip), _r(_add(b, n, hw)), _r(_add(b, n, -hw))], "fill": True, "w": 0.1, "layer": "DIM"}
    if owner:
        it["dimOf"] = owner
    return it


def _txt(p, s, h, anchor="middle", rot=0.0, owner=None, layer="TEXT"):
    it = {"t": "text", "p": _r(p), "h": h, "s": s, "anchor": anchor, "layer": layer}
    if abs(rot) > 1e-6:
        it["rot"] = round(rot, 4)
    if owner:
        it["dimOf"] = owner
    return it


def tw(s, h):
    return len(s) * h * CHAR_W


def _readable(u):
    """(reading direction, up direction, angle deg) of text along u, readable from the bottom or the right."""
    th = math.degrees(math.atan2(u[1], u[0]))
    if th <= -90 + 1e-6 or th > 90 + 1e-6:
        th = th + 180 if th <= -90 + 1e-6 else th - 180
    rd = (math.cos(math.radians(th)), math.sin(math.radians(th)))
    return rd, _perp(rd), th


def text_block(main, stack, origin, rd, up, h, anchor, owner):
    """Main text + optional stacked pair (tolerances) on one baseline. Returns (items, width)."""
    w_main = tw(main, h) if main else 0.0
    hs = h * 0.7
    w_st = max(tw(stack[0], hs), tw(stack[1], hs)) if stack else 0.0
    W = w_main + (0.6 + w_st if stack else 0.0)
    x0 = {"middle": -W / 2, "end": -W}.get(anchor, 0.0)
    th = math.degrees(math.atan2(rd[1], rd[0]))
    P = lambda x, y: _add(_add(origin, rd, x), up, y)   # noqa: E731
    items = []
    if main:
        items.append(_txt(P(x0, 0), main, h, "start", th, owner))
    if stack:
        xs = x0 + w_main + (0.6 if main else 0.0)
        items.append(_txt(P(xs, h * 0.55), stack[0], hs, "start", th, owner))
        items.append(_txt(P(xs, -h * 0.2), stack[1], hs, "start", th, owner))
    return items, W


def _bbox(items):
    xs, ys = [], []
    for it in items:
        if it["t"] == "text":
            w = tw(it["s"], it["h"])
            th = math.radians(it.get("rot", 0.0))
            rd, up = (math.cos(th), math.sin(th)), (-math.sin(th), math.cos(th))
            x0 = {"middle": -w / 2, "end": -w}.get(it.get("anchor"), 0.0)
            for x in (x0, x0 + w):
                for y in (-0.3 * it["h"], it["h"] * 1.1):
                    p = _add(_add(it["p"], rd, x), up, y)
                    xs.append(p[0])
                    ys.append(p[1])
        elif it["t"] == "geo" and it.get("g") and it["g"].get("t") == "arc":
            g = it["g"]
            for k in range(9):
                a = math.radians(g["a0"] + ((g["a1"] - g["a0"]) % 360) * k / 8)
                xs.append(g["c"][0] + g["r"] * math.cos(a))
                ys.append(g["c"][1] + g["r"] * math.sin(a))
        elif it.get("p"):
            for p in it["p"]:
                xs.append(p[0])
                ys.append(p[1])
    if not xs:
        return None
    return [round(min(xs), 3), round(min(ys), 3), round(max(xs), 3), round(max(ys), 3)]


# --------------------------------------------------------------------------- dimension geometry
def _pt_of(geo, other=None, u=None, sign=1.0):
    """Extension origin of a ref geometry for a linear dimension along u (dimension line on the `sign` side)."""
    if geo["t"] == "point":
        return geo["p"]
    if geo["t"] == "circle":
        return geo["c"]
    a, b = geo["a"], geo["b"]
    if u is not None and abs(_dot(geo["d"], u)) < 0.05:     # line across the measured direction: its outer end
        n = _perp(u)
        return a if sign * _dot(n, a) >= sign * _dot(n, b) else b
    if other is not None:
        return a if _len(_sub(a, other)) <= _len(_sub(b, other)) else b
    return a


def _ref_center(geo):
    if geo["t"] == "line":
        return _add(geo["a"], _sub(geo["b"], geo["a"]), 0.5)
    return geo["p"] if geo["t"] == "point" else geo["c"]


def linear_frame(ann, geos):
    """(u, points-provider) for linear / aligned dims: u = measured direction (unit, sheet)."""
    typ = ann.get("type") or "linear"
    orient = ann.get("orient") or {"horizontal": "h", "vertical": "v"}.get(typ)
    if typ in ("linear", "horizontal", "vertical"):
        if orient not in ("h", "v"):
            if len(geos) == 1 and geos[0]["t"] == "line":
                d = geos[0]["d"]
                orient = "h" if abs(d[0]) >= abs(d[1]) else "v"
            else:
                c1, c2 = _ref_center(geos[0]), _ref_center(geos[-1])
                orient = "h" if abs(c2[0] - c1[0]) >= abs(c2[1] - c1[1]) else "v"
        return ((1.0, 0.0) if orient == "h" else (0.0, 1.0)), orient
    # aligned
    if len(geos) == 1:
        return geos[0]["d"], None
    lines = [g for g in geos if g["t"] == "line"]
    if lines:
        return _perp(lines[0]["d"]), None
    return _unit(_sub(_ref_center(geos[1]), _ref_center(geos[0]))), None


def linear_points(geos, u, sign):
    if len(geos) == 1:
        g = geos[0]
        if g["t"] == "line":
            return g["a"], g["b"]
        if g["t"] == "circle":     # a circle's extent along u
            return _add(g["c"], u, -g["r"]), _add(g["c"], u, g["r"])
        return g["p"], g["p"]
    c0, c1 = _ref_center(geos[0]), _ref_center(geos[1])
    p1 = _pt_of(geos[0], c1, u, sign)
    p2 = _pt_of(geos[1], p1, u, sign)
    return p1, p2


def linear_value(geos, u, sign, s):
    p1, p2 = linear_points(geos, u, sign)
    return abs(_dot(_sub(p2, p1), u)) / s


def off_from_point(ann, geos, p, vc=None):
    """Label placement `off` for a dimension / callout when its label is put at sheet point p (dims.js mirrors this)."""
    typ = ann.get("type")
    kind = ann.get("kind")
    if kind == "callout":
        c = _ref_center(geos[0])
        return [round(p[0] - c[0], 3), round(p[1] - c[1], 3)]
    if typ in ("radius", "diameter"):
        g = geos[0]
        c = g["c"] if g["t"] == "circle" else _ref_center(g)
        r = g.get("r", 0.0)
        v = _sub(p, c)
        return [round(math.degrees(math.atan2(v[1], v[0])), 3), round(_len(v) - r, 3)]
    if typ == "angle":
        V = _intersect(geos[0], geos[1])
        if V is None:
            return [10.0, 1, 1]
        w = _sub(p, V)
        d1, d2 = geos[0]["d"], geos[1]["d"]
        det = d1[0] * d2[1] - d1[1] * d2[0]
        a = (w[0] * d2[1] - w[1] * d2[0]) / det
        b = (d1[0] * w[1] - d1[1] * w[0]) / det
        return [round(max(_len(w), 1.0), 3), 1 if a >= 0 else -1, 1 if b >= 0 else -1]
    if typ == "ordinate":
        at = vc.at if vc else (0, 0)
        return [round(p[1] - at[1], 3)] if (ann.get("orient") or "h") == "h" else [round(p[0] - at[0], 3)]
    u, _o = linear_frame(ann, geos)
    n = _perp(u)
    pn = _dot(n, p)
    p1, p2 = linear_points(geos, u, 1.0)
    q1, q2 = linear_points(geos, u, -1.0)
    hi = max(_dot(n, p1), _dot(n, p2))
    lo = min(_dot(n, q1), _dot(n, q2))
    mid = (hi + lo) / 2
    if pn >= mid:
        d = max(pn - hi, 0.5)
        P1, P2 = p1, p2
    else:
        d = min(pn - lo, -0.5)
        P1, P2 = q1, q2
    m = _add(P1, _sub(P2, P1), 0.5)
    t = _dot(_sub(p, m), u)
    return [round(t, 3), round(d, 3)]


def _intersect(g1, g2):
    if g1["t"] != "line" or g2["t"] != "line":
        return None
    d1, d2 = g1["d"], g2["d"]
    det = d1[0] * d2[1] - d1[1] * d2[0]
    if abs(det) < 1e-6:
        return None
    w = _sub(g2["a"], g1["a"])
    t = (w[0] * d2[1] - w[1] * d2[0]) / det
    return _add(g1["a"], d1, t)


# --------------------------------------------------------------------------- dimension layout
def _dim_text(ann, value, prefix, unit=""):
    prec = ann.get("prec")
    tol = ann.get("tol") or {}
    suffix, stack, replace = tol_parts(tol, value, prec)
    val = prefix + fmt(value, prec) + unit
    if replace:
        val = prefix
    tmpl = ann.get("text")
    main = tmpl.replace("<>", val) if isinstance(tmpl, str) and tmpl != "" else val
    main = main + suffix
    if replace and stack and not main:
        main = ""
    return main.strip() if replace else main, stack


def _plain_text(main, stack):
    if not stack:
        return main
    return f"{main} {stack[0]}/{stack[1]}".strip()


def layout_linear(ann, geos, s, h, owner):
    u, orient = linear_frame(ann, geos)
    n = _perp(u)
    off = ann.get("off") or [0.0, 10.0]
    t, d = float(off[0]), float(off[1])
    sign = 1.0 if d >= 0 else -1.0
    p1, p2 = linear_points(geos, u, sign)
    value = abs(_dot(_sub(p2, p1), u)) / s
    if _dot(_sub(p2, p1), u) < 0:
        p1, p2 = p2, p1
    edge = max(_dot(n, p1), _dot(n, p2)) if sign > 0 else min(_dot(n, p1), _dot(n, p2))
    nD = edge + d
    D1 = _add(p1, n, nD - _dot(n, p1))
    D2 = _add(p2, n, nD - _dot(n, p2))
    items = []
    al = arrow_l(h)
    for P, D in ((p1, D1), (p2, D2)):
        gap = _dot(n, _sub(D, P))
        if abs(gap) > EXT_GAP + 0.2:
            sg = 1.0 if gap > 0 else -1.0
            items.append(_ln([_add(P, n, sg * EXT_GAP), _add(D, n, sg * EXT_OVER)], owner))
    L = _len(_sub(D2, D1))
    main, stack = _dim_text(ann, value, "")
    rd, up, th = _readable(u)
    wtxt = tw(main, h) + ((0.6 + max(tw(stack[0], h * 0.7), tw(stack[1], h * 0.7))) if stack else 0)
    inside = L >= 2 * al + 1.0
    mid = _add(D1, _sub(D2, D1), 0.5)
    # text position along the line (sheet u): user shift t; no room -> beside D2
    tt = t
    if abs(t) < 1e-9 and wtxt + (2 * al if inside else 0) + 1.0 > L:
        tt = L / 2 + al + 2.0 + wtxt / 2
    tc = _add(mid, u, tt)
    lo_t, hi_t = -L / 2, L / 2
    if tt - wtxt / 2 < lo_t:
        lo_t = tt - wtxt / 2 - 0.5
    if tt + wtxt / 2 > hi_t:
        hi_t = tt + wtxt / 2 + 0.5
    if inside:
        items.append(_ln([_add(mid, u, lo_t), _add(mid, u, hi_t)], owner))
        items.append(_arrow(D1, (-u[0], -u[1]), al, owner))
        items.append(_arrow(D2, u, al, owner))
    else:   # arrows outside pointing in
        items.append(_ln([_add(mid, u, min(lo_t, -L / 2 - al - 2.0)), _add(mid, u, max(hi_t, L / 2 + al + 2.0))], owner))
        items.append(_arrow(D1, u, al, owner))
        items.append(_arrow(D2, (-u[0], -u[1]), al, owner))
    tb, _w = text_block(main, stack, _add(tc, up, TEXT_GAP), rd, up, h, "middle", owner)
    items += tb
    meta = {"t": "dim", "kind": "linear" if orient else "aligned", "p1": _r(p1), "p2": _r(p2), "base": _r(D1),
            "angle": 0.0 if orient == "h" else 90.0 if orient == "v" else None, "text": _plain_text(main, stack),
            "lfac": 1.0 / s, "h": h, "dimOf": owner, "distance": round(nD - _dot(n, p1), 4)}
    return items + [meta], value, _plain_text(main, stack), {"p1": _r(p1), "p2": _r(p2), "u": _r(u),
                                                             "label": _r(_add(mid, u, t))}


def layout_radial(ann, geo, s, h, owner):
    typ = ann.get("type")
    c, r = geo["c"], geo["r"]
    off = ann.get("off") or [45.0, 8.0]
    a, d = math.radians(float(off[0])), float(off[1])
    u = (math.cos(a), math.sin(a))
    al = arrow_l(h)
    value = (2 * r if typ == "diameter" else r) / s
    main, stack = _dim_text(ann, value, "Ø" if typ == "diameter" else "R")
    items = []
    rim = _add(c, u, r)
    if typ == "radius" and not geo.get("full") and geo.get("arcs") and not _in_arcs(geo["arcs"], math.degrees(a)) \
            and _in_arcs(geo["arcs"], math.degrees(a) + 180.0):
        # label on the centre side of an arc (a fillet): line from the arc through the centre to the label
        ua = (-u[0], -u[1])
        tip = _add(c, ua, r)
        end = _add(c, u, max(d + r, 0.0))
        right = u[0] >= 0
        sh = (1.0, 0.0) if right else (-1.0, 0.0)
        items.append(_ln([tip, end, _add(end, sh, tw(main, h) + 1.0)], owner))
        items.append(_arrow(tip, ua, al, owner))
        tb, _w = text_block(main, stack, _add(_add(end, (0.0, 1.0), TEXT_GAP), sh, 0.5 if right else -0.5), (1.0, 0.0),
                            (0.0, 1.0), h, "start" if right else "end", owner)
        items += tb
        meta = {"t": "dim", "kind": typ, "c": _r(c), "r": round(r, 4), "angle": round(math.degrees(a) + 180.0, 4),
                "loc": _r(end), "text": _plain_text(main, stack), "lfac": 1.0 / s, "h": h, "dimOf": owner}
        return items + [meta], value, _plain_text(main, stack), {"c": _r(c), "r": round(r, 4), "label": _r(_add(c, u, r + d))}
    wt = tw(main, h) + ((0.6 + max(tw(stack[0], h * 0.7), tw(stack[1], h * 0.7))) if stack else 0)
    if d >= 0:
        end = _add(c, u, r + d)
        right = u[0] >= 0
        sh = (1.0, 0.0) if right else (-1.0, 0.0)
        shoulder = _add(end, sh, wt + 1.0)
        if typ == "diameter":
            far = _add(c, u, -r)
            if 2 * r >= 2 * al + 2:
                items.append(_ln([far, end, shoulder], owner))
                items.append(_arrow(rim, u, al, owner))
                items.append(_arrow(far, (-u[0], -u[1]), al, owner))
            else:
                items.append(_ln([_add(rim, u, 0), end, shoulder], owner))
                items.append(_arrow(rim, (-u[0], -u[1]), al, owner))
                items.append(_ln([_add(far, u, 0), _add(far, u, -al - 2.0)], owner))
                items.append(_arrow(far, u, al, owner))
        else:
            if r >= al + 1:
                items.append(_ln([c, end, shoulder], owner))
                items.append(_arrow(rim, u, al, owner))
            else:
                items.append(_ln([rim, end, shoulder], owner))
                items.append(_arrow(rim, (-u[0], -u[1]), al, owner))
        org = _add(end, (0.0, 1.0), TEXT_GAP)
        tb, _w = text_block(main, stack, _add(org, sh, 0.5 if right else -0.5), (1.0, 0.0), (0.0, 1.0), h,
                            "start" if right else "end", owner)
        items += tb
        loc = _add(end, sh, (wt + 1.0) / 2)
    else:
        rd, up, _th = _readable(u)
        if typ == "diameter":
            far = _add(c, u, -r)
            items.append(_ln([far, rim], owner))
            items.append(_arrow(rim, u, al, owner))
            items.append(_arrow(far, (-u[0], -u[1]), al, owner))
            tcen = _add(c, u, max(min(r + d, r - al - wt / 2), -r + al + wt / 2) if r > al + wt / 2 else 0.0)
        else:
            items.append(_ln([c, rim], owner))
            items.append(_arrow(rim, u, al, owner))
            tcen = _add(c, u, max(min(r + d, r - al - wt / 2), wt / 2))
        tb, _w = text_block(main, stack, _add(tcen, up, TEXT_GAP), rd, up, h, "middle", owner)
        items += tb
        loc = tcen
    meta = {"t": "dim", "kind": typ, "c": _r(c), "r": round(r, 4), "angle": round(math.degrees(a), 4),
            "loc": _r(loc), "text": _plain_text(main, stack), "lfac": 1.0 / s, "h": h, "dimOf": owner}
    return items + [meta], value, _plain_text(main, stack), {"c": _r(c), "r": round(r, 4), "label": _r(_add(c, u, r + d))}


def _in_arcs(arcs, ang):
    for g in arcs:
        if g.get("t") == "circle":
            return True
        if (ang - g["a0"]) % 360.0 <= (g["a1"] - g["a0"]) % 360.0 + 1e-6:
            return True
    return False


def _arc_point(g):
    """A point on a circle / arc geometry (the middle of its first arc)."""
    arcs = [x for x in g.get("arcs") or [] if x.get("t") == "arc"]
    if g.get("full") or not arcs:
        return _add(g["c"], (0.7071, 0.7071), g["r"])
    a = arcs[0]
    m = math.radians(a["a0"] + ((a["a1"] - a["a0"]) % 360.0) / 2)
    return _add(g["c"], (math.cos(m), math.sin(m)), g["r"])


def layout_angle(ann, geos, s, h, owner):
    g1, g2 = geos
    V = _intersect(g1, g2)
    if V is None:
        return None
    off = ann.get("off") or [15.0, 1, 1]
    R = max(float(off[0]), 2.0)
    s1 = 1.0 if float(off[1] if len(off) > 1 else 1) >= 0 else -1.0
    s2 = 1.0 if float(off[2] if len(off) > 2 else 1) >= 0 else -1.0
    a = (g1["d"][0] * s1, g1["d"][1] * s1)
    b = (g2["d"][0] * s2, g2["d"][1] * s2)
    ta, tb_ = math.degrees(math.atan2(a[1], a[0])), math.degrees(math.atan2(b[1], b[0]))
    sweep = (tb_ - ta) % 360.0
    if sweep > 180.0:
        ta, tb_ = tb_, ta
        a, b = b, a
        sweep = 360.0 - sweep
    value = sweep
    al = arrow_l(h)
    items = []
    # extension lines from the line ends to beyond the arc
    for g, dvec in ((g1, a), (g2, b)):
        far = max(_dot(_sub(g["a"], V), dvec), _dot(_sub(g["b"], V), dvec))
        if far < R - EXT_GAP:
            items.append(_ln([_add(V, dvec, far + EXT_GAP), _add(V, dvec, R + EXT_OVER)], owner))
    arc_len = math.radians(sweep) * R
    main, stack = _dim_text(ann, value, "", "°")
    pa = _add(V, (math.cos(math.radians(ta)), math.sin(math.radians(ta))), R)
    pb = _add(V, (math.cos(math.radians(tb_)), math.sin(math.radians(tb_))), R)
    ga = {"t": "arc", "c": _r(V), "r": round(R, 4), "a0": round(ta, 4), "a1": round(tb_, 4)}
    arc_item = {"t": "geo", "p": [_r(pa), _r(pb)], "g": ga, "w": DIM_W, "layer": "DIM", "dimOf": owner}
    items.append(arc_item)
    ta_r, tb_r = math.radians(ta), math.radians(tb_)
    tan_a = (math.sin(ta_r), -math.cos(ta_r))     # leaving the arc at its start (clockwise)
    tan_b = (-math.sin(tb_r), math.cos(tb_r))
    if arc_len >= 2 * al + 1:
        items.append(_arrow(pa, tan_a, al, owner))
        items.append(_arrow(pb, tan_b, al, owner))
    else:
        items.append(_arrow(pa, (-tan_a[0], -tan_a[1]), al, owner))
        items.append(_arrow(pb, (-tan_b[0], -tan_b[1]), al, owner))
        items.append(_ln([pa, _add(pa, tan_a, al + 2)], owner))
        items.append(_ln([pb, _add(pb, tan_b, al + 2)], owner))
    tm = math.radians(ta + sweep / 2)
    um = (math.cos(tm), math.sin(tm))
    rd, up, _th = _readable(_perp(um))
    if _dot(up, um) < 0:
        up = (-up[0], -up[1])
    org = _add(V, um, R + TEXT_GAP)
    tbk, _w = text_block(main, stack, org, rd, up if _dot(up, um) >= 0 else um, h, "middle", owner)
    items += tbk
    meta = {"t": "dim", "kind": "angle", "c": _r(V), "p1": _r(pa), "p2": _r(pb),
            "base": _r(_add(V, um, R)), "text": _plain_text(main, stack), "h": h, "dimOf": owner, "lfac": 1.0}
    return items + [meta], value, _plain_text(main, stack), {"v": _r(V), "label": _r(_add(V, um, R))}


def layout_ordinate(ann, geos, vc, h, owner):
    orient = ann.get("orient") or "h"
    base = geos[0]
    P = _ref_center(geos[1]) if len(geos) > 1 else None
    ax = 0 if orient == "h" else 1
    if base["t"] == "line":
        x0 = _ref_center(base)[ax]
    else:
        x0 = _ref_center(base)[ax]
    off = ann.get("off") or [20.0]
    lvl = (vc.at[1] if orient == "h" else vc.at[0]) + float(off[0])
    if P is None:     # the base itself: 0
        if base["t"] == "line":
            a, b = base["a"], base["b"]
            other = 1 - ax
            P = a if abs(a[other] - lvl) <= abs(b[other] - lvl) else b
        else:
            P = base["p"] if base["t"] == "point" else base["c"]
    value = abs(P[ax] - x0) / vc.s
    main, stack = _dim_text(ann, value, "")
    items = []
    other = 1 - ax
    sg = 1.0 if lvl >= P[other] else -1.0
    start = list(P)
    start[other] += sg * EXT_GAP
    end = list(P)
    end[other] = lvl
    items.append(_ln([start, end], owner))
    if orient == "h":
        rd, up = (0.0, 1.0), (-1.0, 0.0)
        anchor = "start" if sg > 0 else "end"
        org = (end[0] + h * 0.35, end[1] + sg * 1.0)
    else:
        rd, up = (1.0, 0.0), (0.0, 1.0)
        anchor = "start" if sg > 0 else "end"
        org = (end[0] + sg * 1.0, end[1] - h * 0.35)
    tb, _w = text_block(main, stack, org, rd, up, h, anchor, owner)
    items += tb
    origin = list(P)
    origin[ax] = x0
    meta = {"t": "dim", "kind": "ordinate", "orient": orient, "p1": _r(P), "loc": _r(end), "origin": _r(origin),
            "text": _plain_text(main, stack), "lfac": 1.0 / vc.s, "h": h, "dimOf": owner}
    return items + [meta], value, _plain_text(main, stack), {"p": _r(P), "label": _r(end)}


# --------------------------------------------------------------------------- hole callouts
def _feature(project, fid):
    return next((f for f in project.get("features") or [] if f.get("id") == fid), None)


def hole_callout_lines(project, statuses, values, fid):
    """Callout text lines of a hole feature (ISO style), or None when it is not a working hole:
    ["4x Ø3.4 THRU"], ["M5 - 6H ↧ 10", "Ø4.2 ↧ 12"], [.., "⌴ Ø11 ↧ 6.4"], [.., "⌵ Ø12.4 × 90°"]."""
    from ..core.state import Ctx, FeatureError
    from ..features.hole import _diameter
    f = _feature(project, fid)
    st = next((x for x in statuses or [] if x.get("id") == fid), None)
    if f is None or f.get("type") != "hole" or st is None or st.get("status") == "error" or f.get("suppressed"):
        return None
    ctx = Ctx(values or {})
    try:
        d, row, thr = _diameter(ctx, f)
    except (FeatureError, Exception):  # noqa: BLE001
        return None
    n = len(st.get("holePoints") or []) or 1
    pre = f"{n}x " if n > 1 else ""
    extent = {"through": "all", "next": "throughNext"}.get(f.get("extent") or "distance", f.get("extent") or "distance")
    thru = extent in ("all", "throughNext")
    try:
        depth = ctx.ev(f.get("depth"), 10) if extent == "distance" else None
    except Exception:  # noqa: BLE001
        depth = None
    deep = (lambda v: f" ↧ {fmt(v)}")   # noqa: E731
    lines = []
    if thr is not None:
        lh = " LH" if f.get("leftHand") else ""
        t = f"{pre}{thr['designation']}{lh} - 6H"
        tap = None
        if f.get("fullTapDepth", True) in (False, "false", 0):
            try:
                tap = ctx.ev(f.get("tapDepth"), 8)
            except Exception:  # noqa: BLE001
                tap = None
        if tap is not None:
            t += deep(tap)
        elif thru:
            t += " THRU"
        elif depth is not None:
            t += deep(depth)
        lines.append(t)
        if not thru and depth is not None:
            lines.append(f"Ø{fmt(d)}" + deep(depth))
        elif thru and tap is not None:
            lines.append(f"Ø{fmt(d)} THRU")
    else:
        lines.append(f"{pre}Ø{fmt(d)}" + (" THRU" if thru else deep(depth) if depth is not None else ""))
    ht = f.get("holeType") or "simple"
    try:
        if ht == "counterbore":
            cbd = ctx.ev(f.get("cbDiameter"), row["cbD"] if row else d * 1.8)
            cbh = ctx.ev(f.get("cbDepth"), row["cbH"] if row else d)
            lines.append(f"⌴ Ø{fmt(cbd)}" + deep(cbh))
        elif ht == "countersink":
            csd = ctx.ev(f.get("csDiameter"), row["csD"] if row else d * 2)
            csa = ctx.ev(f.get("csAngle"), 90)
            lines.append(f"⌵ Ø{fmt(csd)} × {fmt(csa)}°")
    except Exception:  # noqa: BLE001
        pass
    return lines


def _names_of(geo_lines):
    out = []
    for ln in geo_lines:
        out += list(ln.get("ft") or []) + ([ln["tag"]] if ln.get("tag") else [])
    return out


def callout_lines(project, statuses, values, vc, geo, ref):
    """Text lines for a callout on a circle (or hole wall outline)."""
    names = list(ref.get("ft") or []) + ([ref["tag"]] if ref.get("tag") else [])
    for t in names:
        fid = str(t).split("/")[0]
        f = _feature(project, fid)
        if f is not None and f.get("type") == "hole":
            ls = hole_callout_lines(project, statuses, values, fid)
            if ls:
                return ls
    # not a hole feature: the diameter; a cut extrude's circles of this size in the view are counted ("2x")
    if geo["t"] != "circle":
        return None
    r = geo["r"]
    cut = None
    for t in names:
        f = _feature(project, str(t).split("/")[0])
        if f is not None and f.get("type") == "extrude" and f.get("operation") == "cut":
            cut = f
    cnt = 1
    if cut is not None:
        cnt = sum(1 for cg in _circle_groups([ln for ln in vc.lines if _is_round(ln)])
                  if abs(cg["r"] - r) < TOL and cg["full"]
                  and any(str(t).split("/")[0] == cut["id"] for t in _names_of(cg["lines"]))) or 1
    pre = f"{cnt}x " if cnt > 1 else ""
    thru = " THRU" if cut is not None and cut.get("extent") == "all" else ""
    return [f"{pre}\u00d8{fmt(2 * r / vc.s)}{thru}"]


def layout_callout(ann, lines, geo, h, owner):
    c = _ref_center(geo)
    off = ann.get("off") or [15.0, 12.0]
    end = _add(c, (float(off[0]), float(off[1])))
    if isinstance(ann.get("text"), str) and ann["text"].strip():
        tmpl = ann["text"]
        lines = [x.replace("<>", " ".join(lines)) for x in tmpl.split("\n")]
    right = end[0] >= c[0]
    v = _sub(end, c)
    u = _unit(v)
    if geo["t"] == "circle":
        tip = _add(c, u, geo["r"])
    elif geo["t"] == "line":
        tip = c
    else:
        tip = c
    al = arrow_l(h)
    wmax = max(tw(s, h) for s in lines) if lines else 10.0
    sh = (1.0, 0.0) if right else (-1.0, 0.0)
    shoulder = _add(end, sh, wmax + 1.0)
    items = [_ln([tip, end, shoulder], owner, layer="DIM"), _arrow(tip, _sub(tip, end), al, owner)]
    for k, s in enumerate(reversed(lines)):
        org = (end[0] + (0.5 if right else -0.5), end[1] + TEXT_GAP + k * h * 1.6)
        items.append(_txt(org, s, h, "start" if right else "end", 0.0, None))
    return items


# --------------------------------------------------------------------------- centre marks
def _cross(c, r, key, owner=None):
    L = r + CM_OVER
    items = []
    small = r < 1.5
    for d in ((1, 0), (-1, 0), (0, 1), (0, -1)):
        items.append({"t": "line", "p": [_r(c), _r(_add(c, d, L))], "w": CENTER_W, "layer": "CENTER",
                      **({} if small else {"dash": "center"})})
    return items


def auto_marks(vc):
    """Automatic centre marks / lines of a view: [{key, items, kind}]."""
    out = []
    rounds = [ln for ln in vc.lines if _is_round(ln) and ln["cls"] in ("visible", "hidden")]
    groups = _circle_groups(rounds)
    centres = []
    for g in groups:
        if not (g["full"] or g["span"] >= 179.0):
            continue
        hit = next((x for x in centres if _len(_sub(x["c"], g["c"])) < TOL), None)
        if hit is None:
            centres.append({"c": g["c"], "r": g["r"], "lines": list(g["lines"]), "r_min": g["r"]})
        else:
            hit["lines"] += g["lines"]
            hit["r"] = max(hit["r"], g["r"])
            hit["r_min"] = min(hit["r_min"], g["r"])
    for m in centres:
        ln = min(m["lines"], key=lambda x: x["g"]["r"])
        nm = ln.get("ft") or [ln.get("tag")]
        m["key"] = "cm:" + "|".join(sorted(str(x) for x in nm if x))
        m["arms"] = {(1, 0): True, (-1, 0): True, (0, 1): True, (0, -1): True}
    # centres of equal circles on one horizontal / vertical line: one centre line through them
    links = []
    for ax in (0, 1):
        other = 1 - ax
        buckets = {}
        for m in centres:
            k = next((k for k in buckets if abs(k[0] - m["c"][other]) < TOL and abs(k[1] - m["r_min"]) < TOL), None)
            buckets.setdefault(k or (m["c"][other], m["r_min"]), []).append(m)
        for ms in buckets.values():
            if len(ms) < 2:
                continue
            ms.sort(key=lambda m: m["c"][ax])
            for a, b in zip(ms, ms[1:]):
                d = (1, 0) if ax == 0 else (0, 1)
                a["arms"][d] = False
                b["arms"][(-d[0], -d[1])] = False
                links.append((a, b))
    for m in centres:
        L = m["r"] + CM_OVER
        small = m["r"] < 1.5
        items = []
        for d, on in m["arms"].items():
            if on:
                it = {"t": "line", "p": [_r(m["c"]), _r(_add(m["c"], d, L))], "w": CENTER_W, "layer": "CENTER"}
                if not small:
                    it["dash"] = "center"
                items.append(it)
        out.append({"key": m["key"], "kind": "centermark", "items": items, "c": _r(m["c"]), "r": round(m["r"], 4)})
    for a, b in links:
        mid = _add(a["c"], _sub(b["c"], a["c"]), 0.5)
        items = [{"t": "line", "p": [_r(mid), _r(a["c"])], "w": CENTER_W, "layer": "CENTER", "dash": "center"},
                 {"t": "line", "p": [_r(mid), _r(b["c"])], "w": CENTER_W, "layer": "CENTER", "dash": "center"}]
        out.append({"key": "cl:" + a["key"][3:] + "~" + b["key"][3:], "kind": "centerline", "items": items})
    # cylinders seen from the side: two parallel silhouette lines of one face family
    sil = {}
    for ln in vc.lines:
        if ln.get("tag") and ln.get("kind") == "outline" and _is_straight(ln) and ln["cls"] in ("visible", "hidden"):
            sil.setdefault(_fam(ln["tag"]), []).append(ln)
    seen = []
    for tag, lns in sil.items():
        groups = _line_groups(lns)
        for i in range(len(groups)):
            for j in range(i + 1, len(groups)):
                g1, g2 = groups[i], groups[j]
                if abs(g1["d"][0] * g2["d"][1] - g1["d"][1] * g2["d"][0]) > 1e-3:
                    continue
                n = _perp(g1["d"])
                if abs(_dot(_sub(g2["a"], g1["a"]), n)) < TOL:
                    continue
                t1 = sorted([_dot(g1["a"], g1["d"]), _dot(g1["b"], g1["d"])])
                t2 = sorted([_dot(g2["a"], g1["d"]), _dot(g2["b"], g1["d"])])
                lo, hi = max(t1[0], t2[0]), min(t1[1], t2[1])
                if hi - lo < 0.5:
                    continue
                off = (_dot(g1["a"], n) + _dot(g2["a"], n)) / 2
                p0 = _add(_add((0, 0), g1["d"], min(t1[0], t2[0]) - CM_OVER), n, off)
                p1 = _add(_add((0, 0), g1["d"], max(t1[1], t2[1]) + CM_OVER), n, off)
                k = (round(p0[0], 2), round(p0[1], 2), round(p1[0], 2), round(p1[1], 2))
                if k in seen:
                    continue
                seen.append(k)
                out.append({"key": "ax:" + tag, "kind": "centerline",
                            "items": [{"t": "line", "p": [_r(p0), _r(p1)], "w": CENTER_W, "layer": "CENTER", "dash": "center"}]})
                break
    return out


# --------------------------------------------------------------------------- notes
def layout_note(ann, h, lead_pt, owner):
    text = str(ann.get("text") or "")
    lines = text.split("\n") if text else [""]
    at = ann.get("at") or [50.0, 50.0]
    items = []
    for k, s in enumerate(lines):
        items.append(_txt((at[0], at[1] - k * h * 1.6), s, h, "start"))
    if lead_pt is not None:
        wmax = max(tw(s, h) for s in lines)
        y = at[1] + h / 2
        left = lead_pt[0] < at[0] + wmax / 2
        start = (at[0] - 1.0, y) if left else (at[0] + wmax + 1.0, y)
        knee = _add(start, (-1.0 if left else 1.0, 0.0), 3.0)
        items.append(_ln([start, knee, lead_pt], None))
        items.append(_arrow(lead_pt, _sub(lead_pt, knee), arrow_l(h), None))
    return items


# --------------------------------------------------------------------------- resolve a sheet
def _color(items, col):
    for it in items:
        it["color"] = col
    return items


def resolve(project, drawing, sheet, vres, statuses=None, values=None, extra=None):
    views = dm.views_by_id(sheet)
    h = text_h(sheet)
    ctx = {}
    for vid, r in (vres or {}).items():
        if r and not r.get("error") and vid in views:
            ctx[vid] = ViewCtx(vid, views[vid], r)
    anns = list(sheet.get("annotations") or []) + list(extra or [])
    out = {}
    hidden_keys = {}
    for a in anns:
        if a.get("kind") == "centermark" and a.get("hidden") and a.get("key"):
            hidden_keys.setdefault(a.get("view"), set()).add(a["key"])
    for a in anns:
        aid = a.get("id")
        if not aid or (a.get("kind") == "centermark" and a.get("hidden")) or a.get("kind") in ("balloon", "partslist"):
            continue   # (6C: balloons / parts list are laid out by asm.py)
        try:
            out[aid] = _resolve_one(project, statuses, values, ctx, a, h)
        except Exception as exc:  # noqa: BLE001
            out[aid] = {"id": aid, "kind": a.get("kind"), "status": "orphaned", "msg": f"{exc.__class__.__name__}: {exc}",
                        "items": [], "bbox": None}
    try:
        _separate_labels(project, statuses, values, ctx, anns, out, h)
    except Exception:  # noqa: BLE001  (a layout nicety must never lose the annotations)
        pass
    auto = []
    for vid, vc in ctx.items():
        st = dm.style_of(vc.view, views)
        on = st.get("centerMarks")
        if on is None:
            on = not dm.is_pictorial(vc.view)
        if not on:
            continue
        for m in auto_marks(vc):
            if m["key"] in hidden_keys.get(vid, ()):
                continue
            m["view"] = vid
            m["id"] = f"auto:{vid}:{m['key']}"
            m["auto"] = True
            m["status"] = "ok"
            m["bbox"] = _bbox(m["items"])
            auto.append(m)
    return {"annotations": out, "auto": auto}


# --------------------------------------------------------------------------- automatic label separation (8D)
LABEL_GAP = 0.5      # sheet mm kept between two label boxes


def _label_rect(res):
    """Box of the text of one resolved annotation (sheet mm) or None."""
    return _bbox([it for it in (res.get("items") or []) if it.get("t") == "text"])


def _hit(r, others):
    for o in others:
        if r[0] < o[2] + LABEL_GAP and o[0] < r[2] + LABEL_GAP and r[1] < o[3] + LABEL_GAP and o[1] < r[3] + LABEL_GAP:
            return True
    return False


def _label_candidates(a, res, h):
    """Alternative `off` values for a dimension / callout label, nearest first (the label slides along its free direction)."""
    kind, typ = a.get("kind"), a.get("type") or "linear"
    off = a.get("off") or res.get("off")
    if kind == "callout":
        o = [float(x) for x in (off or [15.0, 12.0])]
        step = h * 1.8
        return [[o[0], o[1] + s * k * step] for k in range(1, 9) for s in (1, -1)] + \
               [[o[0] + s * k * step * 2, o[1]] for k in range(1, 5) for s in (1, -1)]
    if typ in ("radius", "diameter"):
        o = [float(x) for x in (off or [45.0, 8.0])]
        return [[o[0] + s * 15.0 * k, o[1]] for k in range(1, 13) for s in (1, -1)] + [[o[0], o[1] + h * 2.2 * k] for k in (1, 2, 3)]
    if typ in ("linear", "aligned"):
        o = [float(x) for x in (off or [0.0, 10.0])]
        d = o[1]
        sg = 1.0 if d >= 0 else -1.0
        return [[o[0] + s * h * k, d] for k in range(1, 13) for s in (1, -1)] + [[0.0, d + sg * h * 2.2 * j] for j in (1, 2, 3)]
    return []


def _separate_labels(project, statuses, values, ctx, anns, out, h):
    """Move dimension / callout labels that overlap another label apart (a layout only: the stored `off` is not changed).
    Labels the user dragged (`manual: true`), notes and orphaned annotations stay where they are and the others slide
    around them: a linear label along its dimension line (then the line moves out), a radial one round the circle, a
    callout up / down. Result entries that moved carry `moved: true` and the effective `off`."""
    rects, fixed, movable = {}, [], []
    for a in anns:
        res = out.get(a.get("id"))
        if not res or a.get("kind") not in ("dim", "callout", "note"):
            continue
        r = _label_rect(res)
        if r is None:
            continue
        rects[a["id"]] = r
        if a.get("manual") or a.get("kind") == "note" or res.get("status") != "ok" or (a.get("kind") == "dim" and a.get("type") == "ordinate"):
            fixed.append(r)
        else:
            movable.append(a)
    placed = list(fixed)
    for a in movable:
        aid = a["id"]
        r = rects[aid]
        if _hit(r, placed):
            for off in _label_candidates(a, out[aid], h):
                try:
                    res = _resolve_one(project, statuses, values, ctx, dict(a, off=off, at=None), h)
                except Exception:  # noqa: BLE001
                    continue
                r2 = _label_rect(res)
                if res.get("status") == "ok" and r2 is not None and not _hit(r2, placed):
                    res["off"] = off
                    res["moved"] = True
                    out[aid] = res
                    r = r2
                    break
        placed.append(r)


def _resolve_one(project, statuses, values, ctx, a, h):
    aid, kind = a["id"], a.get("kind")
    res = {"id": aid, "kind": kind, "view": a.get("view"), "status": "ok"}
    if kind == "note":
        lead = None
        ld = a.get("leader")
        if ld:
            if ld.get("p"):
                lead = tuple(ld["p"])
            else:
                vc = ctx.get(ld.get("view"))
                g = find_ref(vc, ld.get("ref") or {}) if vc else None
                if g is None:
                    res["status"] = "orphaned"
                    res["msg"] = "The leader's edge is gone"
                    g = fallback_ref(vc, ld.get("ref") or {}) if vc else None
                if g is not None:
                    lead = _ref_center(g) if g["t"] != "circle" else _arc_point(g)
        items = layout_note(a, h, lead, aid)
        if res["status"] != "ok":
            _color(items, ORPHAN)
        res.update(items=items, bbox=_bbox(items), text=a.get("text") or "")
        return res
    vc = ctx.get(a.get("view"))
    if vc is None:
        res.update(status="orphaned", msg="Its view is missing or failed", items=[], bbox=None)
        return res
    refs = a.get("refs") if a.get("refs") is not None else ([a["ref"]] if a.get("ref") else [])
    geos, lost = [], []
    for i, rf in enumerate(refs):
        g = find_ref(vc, rf)
        if g is None:
            lost.append(i)
            g = fallback_ref(vc, rf)
        geos.append(g)
    if lost:
        res["status"] = "orphaned"
        res["lost"] = lost
        res["msg"] = "The referenced edge is no longer in the view (model changed)" if len(lost) == 1 else \
            "The referenced edges are no longer in the view (model changed)"
    if any(g is None for g in geos) or not geos:
        res.update(items=[], bbox=None, status="orphaned", msg=res.get("msg") or "No reference")
        return res
    if kind == "dim":
        typ = a.get("type") or "linear"
        ann = dict(a)
        if ann.get("off") is None and ann.get("at") is not None:
            ann["off"] = off_from_point(ann, geos, tuple(ann["at"]), vc)
            res["off"] = ann["off"]
        if typ in ("radius", "diameter"):
            g = geos[0]
            if g["t"] != "circle":
                raise ValueError("A radius / diameter needs a circle or arc")
            out = layout_radial(ann, g, vc.s, h, aid)
        elif typ == "angle":
            if len(geos) != 2 or geos[0]["t"] != "line" or geos[1]["t"] != "line":
                raise ValueError("An angle needs two lines")
            out = layout_angle(ann, geos, vc.s, h, aid)
            if out is None:
                res.update(items=[], bbox=None, status="orphaned", msg="The two lines are parallel")
                return res
        elif typ == "ordinate":
            out = layout_ordinate(ann, geos, vc, h, aid)
        else:
            out = layout_linear(ann, geos, vc.s, h, aid)
        items, value, text, anchors = out
        if res["status"] != "ok" and a.get("val") is not None and a.get("text") in (None, ""):
            pass
        res.update(items=items, value=round(value, 6), text=text, anchors=anchors)
    elif kind == "callout":
        ann = dict(a)
        g = geos[0]
        if ann.get("off") is None and ann.get("at") is not None:
            ann["off"] = off_from_point(ann, geos, tuple(ann["at"]), vc)
            res["off"] = ann["off"]
        lines = callout_lines(project, statuses, values, vc, g, refs[0]) if res["status"] == "ok" else None
        if not lines:
            lines = list(a.get("last") or []) or ["?"]
            if res["status"] == "ok":
                res["status"] = "orphaned"
                res["msg"] = "Not a hole (no hole feature found for this edge)"
        items = layout_callout(ann, lines, g, h, None)
        off = ann.get("off") or [15.0, 12.0]
        c = _ref_center(g)
        res.update(items=items, text="\n".join(lines), lines=lines,
                   anchors={"label": _r((c[0] + float(off[0]), c[1] + float(off[1])))})
    elif kind == "centermark":
        g = geos[0]
        if g["t"] != "circle":
            raise ValueError("A centre mark needs a circle")
        res.update(items=_cross(g["c"], g["r"], None))
    elif kind == "centerline":
        if len(geos) != 2:
            raise ValueError("A centre line needs two circles or two lines")
        g1, g2 = geos
        if g1["t"] == "line" and g2["t"] == "line":
            d = g1["d"]
            n = _perp(d)
            off = (_dot(g1["a"], n) + _dot(g2["a"], n)) / 2
            ts = [_dot(p, d) for p in (g1["a"], g1["b"], g2["a"], g2["b"])]
            p0 = _add(_add((0, 0), d, min(ts) - CM_OVER), n, off)
            p1 = _add(_add((0, 0), d, max(ts) + CM_OVER), n, off)
        else:
            c1, c2 = _ref_center(g1), _ref_center(g2)
            u = _unit(_sub(c2, c1))
            r1 = g1.get("r", 0.0)
            r2 = g2.get("r", 0.0)
            p0, p1 = _add(c1, u, -(r1 + CM_OVER)), _add(c2, u, r2 + CM_OVER)
        mid = _add(p0, _sub(p1, p0), 0.5)
        items = [{"t": "line", "p": [_r(mid), _r(p0)], "w": CENTER_W, "layer": "CENTER", "dash": "center"},
                 {"t": "line", "p": [_r(mid), _r(p1)], "w": CENTER_W, "layer": "CENTER", "dash": "center"}]
        res.update(items=items)
    else:
        raise ValueError(f"Unknown annotation kind '{kind}'")
    if res["status"] != "ok":
        _color(res["items"], ORPHAN)
    res["bbox"] = _bbox(res["items"])
    return res


def render_items(resolved, orphans=True):
    """Every annotation item for export (orphaned ones in red unless `orphans` is False)."""
    items = []
    for r in list(resolved.get("auto") or []) + list((resolved.get("annotations") or {}).values()):
        if r.get("status") != "ok" and not orphans:
            continue
        for it in r.get("items") or []:
            if r.get("status") != "ok" and it.get("t") == "dim":
                continue     # no DIMENSION entity for an orphan: its drawn lines go to the DXF as they are
            items.append(it)
    return items
