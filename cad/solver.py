"""2D geometric constraint solver for sketches.

Sketch format (all coordinates in sketch-plane mm):

    {
      "points":   {"p1": [0, 0], "p2": [40, 0], ...},
      "entities": [
        {"id": "l1", "type": "line",   "p1": "p1", "p2": "p2", "construction": false},
        {"id": "c1", "type": "circle", "c": "p3", "r": 5},
        {"id": "a1", "type": "arc",    "c": "p4", "p1": "p5", "p2": "p6"},   # CCW from p1 to p2
        {"id": "h1", "type": "point",  "p": "p7"},
        {"id": "s1", "type": "spline", "pts": ["p8", "p9", "p10"], "closed": false},  # fit-point spline
        {"id": "e1", "type": "ellipse", "c": "p11", "p1": "p12", "r2": 4}  # p1 = major-axis end, r2 = minor radius
      ],
      "constraints": [
        {"type": "coincident", "a": "p2", "b": "p5"},
        {"type": "horizontal", "e": "l1"},
        {"type": "distance", "a": "p1", "b": "p2", "value": "width"},
        ...
      ]
    }

Implicit references: point "O" is the fixed sketch origin, "XAXIS"/"YAXIS" are fixed lines.

Constraint types (geometric):  coincident(a,b) horizontal(e | a,b) vertical(e | a,b)
  parallel(e1,e2) perpendicular(e1,e2) equal(e1,e2) tangent(e1,e2) collinear(e1,e2)
  pointOnLine(p,e) pointOnCircle(p,e) midpoint(p,e) concentric(e1,e2) fix(p) symmetric(a,b,e)
Dimensional (need "value", an expression):  distance(a,b) | distance(p,e)  hdistance(a,b)
  vdistance(a,b)  length(e)  radius(e)  diameter(e)  angle(e1,e2)
A constraint with "driven": true (reference dimension) or "suppressed": true is ignored. A projected circle
(`projected: true`) keeps its radius.

Solver (Stage 4C):
- Every scalar (point x / y, circle / ellipse radius) is a *quantity*. Coincident, horizontal / vertical,
  concentric and point-on-axis constraints are applied by merging quantities (union-find), so they hold exactly and
  cost nothing; a merge of two different fixed values is kept as a residual (and reported as a conflict).
- The remaining constraints are residual blocks with analytic Jacobians (numeric fallback for ellipse distance).
- Variables are split into independent clusters (connected through blocks); each cluster is solved by its own
  Levenberg-Marquardt run and analysed (DOF via SVD) on its own. During a drag only the clusters that touch the
  dragged geometry are solved; the others keep their positions unless they are not solved yet.
"""
from __future__ import annotations

import math

import numpy as np

import scipy.sparse as _sp
import scipy.sparse.linalg as _spl
from scipy.linalg import cho_factor as _cho_factor, cho_solve as _cho_solve

from .params import evaluate

AXIS_ENTITIES = {
    "XAXIS": {"id": "XAXIS", "type": "line", "p1": "O", "p2": "_XP", "construction": True},
    "YAXIS": {"id": "YAXIS", "type": "line", "p1": "O", "p2": "_YP", "construction": True},
}
FIXED_POINTS = {"O": (0.0, 0.0), "_XP": (1.0, 0.0), "_YP": (0.0, 1.0)}

DIMENSION_TYPES = {"distance", "hdistance", "vdistance", "length", "radius", "diameter", "angle"}

_H = 1e-8  # finite-difference step of the numeric Jacobian fallback


def _unit(v):
    n = math.hypot(v[0], v[1])
    return v / n if n > 1e-12 else v


# ------------------------------------------------------------------ residual kernels
# Each kernel takes the list of its slot values and returns (residuals, jacobian rows) with one jacobian row per
# residual and one column per slot. A kernel may return None as jacobian: the system then differentiates numerically.

def _k_eq(v):
    return [v[0] - v[1]], [[1.0, -1.0]]


def _k_lin(coef, const):
    coef = tuple(float(c) for c in coef)

    def f(v):
        return [sum(c * x for c, x in zip(coef, v)) - const], [list(coef)]
    return f


def _k_dist(value):
    """|B - A| - value ; slots ax ay bx by."""
    def f(v):
        dx, dy = v[2] - v[0], v[3] - v[1]
        L = math.hypot(dx, dy)
        if L < 1e-12:
            return [L - value], [[-1.0, 0.0, 1.0, 0.0]]
        ux, uy = dx / L, dy / L
        return [L - value], [[-ux, -uy, ux, uy]]
    return f


def _k_arc(v):
    """|B - C| - |A - C| ; slots cx cy ax ay bx by."""
    cx, cy, ax, ay, bx, by = v
    la, lb = math.hypot(ax - cx, ay - cy), math.hypot(bx - cx, by - cy)
    ua = ((ax - cx) / la, (ay - cy) / la) if la > 1e-12 else (1.0, 0.0)
    ub = ((bx - cx) / lb, (by - cy) / lb) if lb > 1e-12 else (1.0, 0.0)
    return [lb - la], [[ua[0] - ub[0], ua[1] - ub[1], -ua[0], -ua[1], ub[0], ub[1]]]


def _sd(px, py, ax, ay, bx, by):
    """Signed distance of P from the line A->B (left = +) and its gradient w.r.t. (px py ax ay bx by)."""
    dx, dy = bx - ax, by - ay
    L = math.hypot(dx, dy)
    wx, wy = px - ax, py - ay
    C = dx * wy - dy * wx
    dC = [-dy, dx, -wy + dy, wx - dx, wy, -wx]
    if L < 1e-12:  # degenerate line: the old solver used the raw (zero) direction
        return C, dC
    s = C / L
    dL = (0.0, 0.0, -dx / L, -dy / L, dx / L, dy / L)
    return s, [(dC[i] - s * dL[i]) / L for i in range(6)]


def _k_sd(value=None, absolute=False):
    """Point-line distance ; slots px py ax ay bx by. Without absolute: the signed distance (point on line)."""
    def f(v):
        s, g = _sd(*v)
        if absolute:
            sg = 1.0 if s >= 0 else -1.0
            return [abs(s) - value], [[sg * x for x in g]]
        return [s], [g]
    return f


def _k_collinear(v):
    """slots a1 b1 (line 1), a2 b2 (line 2) -> two rows (a2 and b2 on line 1)."""
    a1x, a1y, b1x, b1y, a2x, a2y, b2x, b2y = v
    s1, g1 = _sd(a2x, a2y, a1x, a1y, b1x, b1y)
    s2, g2 = _sd(b2x, b2y, a1x, a1y, b1x, b1y)
    return [s1, s2], [[g1[2], g1[3], g1[4], g1[5], g1[0], g1[1], 0.0, 0.0],
                      [g2[2], g2[3], g2[4], g2[5], 0.0, 0.0, g2[0], g2[1]]]


def _unit_jac(vx, vy):
    """unit vector of (vx, vy) and d(unit)/d(v) as 2x2 [[dux/dvx, dux/dvy], [duy/dvx, duy/dvy]]."""
    L = math.hypot(vx, vy)
    if L < 1e-12:
        return vx, vy, ((1.0, 0.0), (0.0, 1.0))
    ux, uy = vx / L, vy / L
    return ux, uy, (((1 - ux * ux) / L, -ux * uy / L), (-ux * uy / L, (1 - uy * uy) / L))


def _k_pardot(parallel):
    """cross (parallel) / dot (perpendicular) of the unit directions of two lines ; slots a1 b1 a2 b2."""
    def f(v):
        a1x, a1y, b1x, b1y, a2x, a2y, b2x, b2y = v
        u1x, u1y, M1 = _unit_jac(b1x - a1x, b1y - a1y)
        u2x, u2y, M2 = _unit_jac(b2x - a2x, b2y - a2y)
        if parallel:
            r = u1x * u2y - u1y * u2x
            g1, g2 = (u2y, -u2x), (-u1y, u1x)
        else:
            r = u1x * u2x + u1y * u2y
            g1, g2 = (u2x, u2y), (u1x, u1y)
        d1 = (g1[0] * M1[0][0] + g1[1] * M1[1][0], g1[0] * M1[0][1] + g1[1] * M1[1][1])
        d2 = (g2[0] * M2[0][0] + g2[1] * M2[1][0], g2[0] * M2[0][1] + g2[1] * M2[1][1])
        return [r], [[-d1[0], -d1[1], d1[0], d1[1], -d2[0], -d2[1], d2[0], d2[1]]]
    return f


def _k_symmetric(v):
    """slots pa pb l1 l2 -> mid(pa, pb) on the line, (pb - pa) perpendicular to it."""
    pax, pay, pbx, pby, l1x, l1y, l2x, l2y = v
    mx, my = (pax + pbx) / 2, (pay + pby) / 2
    s, g = _sd(mx, my, l1x, l1y, l2x, l2y)
    row1 = [g[0] / 2, g[1] / 2, g[0] / 2, g[1] / 2, g[2], g[3], g[4], g[5]]
    dx, dy = l2x - l1x, l2y - l1y
    L = math.hypot(dx, dy)
    qx, qy = pbx - pax, pby - pay
    if L < 1e-12:
        D = qx * dx + qy * dy
        row2 = [-dx, -dy, dx, dy, -qx, -qy, qx, qy]
    else:
        D = (qx * dx + qy * dy) / L
        ex, ey = qx / L - D * dx / (L * L), qy / L - D * dy / (L * L)
        row2 = [-dx / L, -dy / L, dx / L, dy / L, -ex, -ey, ex, ey]
    return [s, D], [row1, row2]


def _k_angle(target):
    """wrapped (angle(d1, d2) - target) * 10 ; slots a1 b1 a2 b2."""
    def f(v):
        a1x, a1y, b1x, b1y, a2x, a2y, b2x, b2y = v
        v1x, v1y, v2x, v2y = b1x - a1x, b1y - a1y, b2x - a2x, b2y - a2y
        c = v1x * v2y - v1y * v2x
        d = v1x * v2x + v1y * v2y
        th = math.atan2(c, d)
        r = math.atan2(math.sin(th - target), math.cos(th - target)) * 10.0
        q = c * c + d * d
        if q < 1e-24:
            return [r], None
        g1 = ((d * v2y - c * v2x) / q * 10.0, (-d * v2x - c * v2y) / q * 10.0)
        g2 = ((-d * v1y - c * v1x) / q * 10.0, (d * v1x - c * v1y) / q * 10.0)
        return [r], [[-g1[0], -g1[1], g1[0], g1[1], -g2[0], -g2[1], g2[0], g2[1]]]
    return f


def _k_equal_lines(v):
    r1, J1 = _k_dist(0.0)(v[0:4])
    r2, J2 = _k_dist(0.0)(v[4:8])
    return [r1[0] - r2[0]], [J1[0] + [-x for x in J2[0]]]


class _Rad:
    """Radius of an entity in slot form: circle / ellipse = one slot (the r quantity), arc = |p1 - c| (4 slots)."""

    def __init__(self, slots, is_arc):
        self.slots, self.is_arc, self.n = slots, is_arc, len(slots)

    def value(self, v):
        """(R, dR/dslots) from this radius' slot values."""
        if not self.is_arc:
            return v[0], [1.0]
        cx, cy, px, py = v
        L = math.hypot(px - cx, py - cy)
        if L < 1e-12:
            return L, [0.0, 0.0, 0.0, 0.0]
        ux, uy = (px - cx) / L, (py - cy) / L
        return L, [-ux, -uy, ux, uy]


def _k_rad_combo(r1, r2, mode, value=0.0):
    """mode 'diff': R1 - R2 ; 'absdiff': |R1 - R2| - value ; 'value': R1 - value."""
    def f(v):
        R1, g1 = r1.value(v[:r1.n])
        if mode == "value":
            return [R1 - value], [g1]
        R2, g2 = r2.value(v[r1.n:])
        d = R1 - R2
        if mode == "diff":
            return [d], [g1 + [-x for x in g2]]
        sg = 1.0 if d >= 0 else -1.0
        return [abs(d) - value], [[sg * x for x in g1] + [-sg * x for x in g2]]
    return f


def _k_on_circle(r):
    """|P - C| - R ; slots px py cx cy + radius slots."""
    def f(v):
        px, py, cx, cy = v[:4]
        R, gR = r.value(v[4:])
        L = math.hypot(px - cx, py - cy)
        ux, uy = ((px - cx) / L, (py - cy) / L) if L > 1e-12 else (1.0, 0.0)
        return [L - R], [[ux, uy, -ux, -uy] + [-x for x in gR]]
    return f


def _k_tan_line(r):
    """|signed distance of C from the line| - R ; slots a b (line) c + radius slots."""
    def f(v):
        ax, ay, bx, by, cx, cy = v[:6]
        s, g = _sd(cx, cy, ax, ay, bx, by)
        R, gR = r.value(v[6:])
        sg = 1.0 if s >= 0 else -1.0
        return [abs(s) - R], [[sg * g[2], sg * g[3], sg * g[4], sg * g[5], sg * g[0], sg * g[1]] + [-x for x in gR]]
    return f


def _k_tan_circles(r1, r2, internal):
    """|C1 - C2| - |R1 - R2| (internal) or - (R1 + R2) ; slots c1 c2 + radius slots of 1 and 2."""
    def f(v):
        c1x, c1y, c2x, c2y = v[:4]
        R1, g1 = r1.value(v[4:4 + r1.n])
        R2, g2 = r2.value(v[4 + r1.n:])
        d = math.hypot(c1x - c2x, c1y - c2y)
        ux, uy = ((c1x - c2x) / d, (c1y - c2y) / d) if d > 1e-12 else (1.0, 0.0)
        gd = [ux, uy, -ux, -uy]
        if internal:
            sg = 1.0 if R1 - R2 >= 0 else -1.0
            return [d - abs(R1 - R2)], [gd + [-sg * x for x in g1] + [sg * x for x in g2]]
        return [d - (R1 + R2)], [gd + [-x for x in g1] + [-x for x in g2]]
    return f


def _k_ellipse(v):
    """Signed radial distance of point q from an ellipse (approx. distance in mm) ; slots q c m r2.
    No analytic Jacobian (numeric fallback)."""
    qx, qy, cx, cy, mx, my, b = v
    a = math.hypot(mx - cx, my - cy)
    dx, dy = ((mx - cx) / a, (my - cy) / a) if a > 1e-12 else (mx - cx, my - cy)
    rx, ry = qx - cx, qy - cy
    x, y = rx * dx + ry * dy, -rx * dy + ry * dx
    rho = math.hypot(x, y)
    if rho < 1e-12:
        return [-min(a, b)], None
    cs, sn = x / rho, y / rho
    rr = a * b / max(math.sqrt((b * cs) ** 2 + (a * sn) ** 2), 1e-12)
    return [rho - rr], None


_SPARSE_N = 40  # clusters with more variables than this use sparse matrices


def _spd_solve(A, b, add_diag=None):
    """Solve (A + diag(add_diag)) x = b for a symmetric positive (semi)definite A, dense (Cholesky: much faster than
    a general solve here) or scipy.sparse (sparse LU). Raises LinAlgError when singular."""
    if _sp.issparse(A):
        M = A + _sp.diags(add_diag) if add_diag is not None else A
        try:
            x = _spl.splu(M.tocsc()).solve(np.asarray(b, dtype=float))
        except RuntimeError as exc:  # exactly singular
            raise np.linalg.LinAlgError(str(exc)) from exc
        if not np.all(np.isfinite(x)):
            raise np.linalg.LinAlgError("singular")
        return x
    M = A + np.diag(add_diag) if add_diag is not None else A
    try:
        return _cho_solve(_cho_factor(M, check_finite=False), b, check_finite=False)
    except Exception:  # noqa: BLE001  (not positive definite: general solve, may raise LinAlgError)
        return np.linalg.solve(M, b)


# ------------------------------------------------------------------ system

class _Block:
    __slots__ = ("slots", "fn", "ci", "w", "drag")

    def __init__(self, slots, fn, ci, w=1.0):
        self.slots, self.fn, self.ci, self.w = slots, fn, ci, w
        self.drag = False


class _UF:
    def __init__(self, n):
        self.parent = list(range(n))

    def find(self, i):
        p = self.parent
        while p[i] != i:
            p[i] = p[p[i]]
            i = p[i]
        return i


class _System:
    def __init__(self, sketch: dict, names: dict, fixed_extra: dict | None = None, values: dict | None = None):
        self.sketch = sketch
        self.names = names or {}
        self.values = values if values is not None else {}
        self.entities = {e["id"]: e for e in sketch.get("entities", [])}
        self.entities.update(AXIS_ENTITIES)
        pts = sketch.get("points", {})
        # ---- quantities: 2 per point (fixed refs first), 1 per circle / ellipse radius
        self.pids = list(FIXED_POINTS) + [p for p in pts if p not in FIXED_POINTS]
        self.pix = {p: i for i, p in enumerate(self.pids)}
        q0 = []
        for p in self.pids:
            xy = FIXED_POINTS[p] if p in FIXED_POINTS else pts[p]
            q0 += [float(xy[0]), float(xy[1])]
        self.rq = {}
        for e in sketch.get("entities", []):
            if e["type"] in ("circle", "ellipse"):
                self.rq[e["id"]] = len(q0)
                q0.append(float(e.get("r" if e["type"] == "circle" else "r2", 1.0)))
        self.q0 = q0
        fixval = [None] * len(q0)
        for p, xy in FIXED_POINTS.items():
            i = self.pix[p]
            fixval[2 * i], fixval[2 * i + 1] = xy
        for c in sketch.get("constraints", []):
            if c.get("type") == "fix" and c.get("p") in pts and not c.get("suppressed"):
                i = self.pix[c["p"]]
                fixval[2 * i], fixval[2 * i + 1] = float(pts[c["p"]][0]), float(pts[c["p"]][1])
        self.drag_q = set()
        for p, xy in (fixed_extra or {}).items():
            i = self.pix[p]
            fixval[2 * i], fixval[2 * i + 1] = float(xy[0]), float(xy[1])
            self.drag_q.update((2 * i, 2 * i + 1))
        for e in sketch.get("entities", []):
            if e["type"] == "circle" and e.get("projected"):
                fixval[self.rq[e["id"]]] = q0[self.rq[e["id"]]]
        self.uf = _UF(len(q0))
        self.rootfix = fixval  # meaningful at union-find roots
        self.blocks = []

    # ---- quantity accessors
    def qp(self, pid):
        i = self.pix.get(pid)
        if i is None:
            raise KeyError(f"Unknown point '{pid}'")
        return 2 * i, 2 * i + 1

    def E(self, eid):
        e = self.entities.get(eid)
        if e is None:
            raise KeyError(f"Unknown entity '{eid}'")
        return e

    def line_q(self, eid):
        e = self.E(eid)
        if e["type"] != "line":
            raise ValueError(f"'{eid}' is not a line")
        return [*self.qp(e["p1"]), *self.qp(e["p2"])]

    def rad(self, eid):
        e = self.E(eid)
        if e["type"] in ("circle", "ellipse"):
            return _Rad([self.rq[eid]], False)
        if e["type"] == "arc":
            return _Rad([*self.qp(e["c"]), *self.qp(e["p1"])], True)
        raise ValueError(f"Entity '{eid}' has no radius")

    def center_q(self, eid):
        e = self.E(eid)
        if "c" not in e:
            raise ValueError(f"Entity '{eid}' has no centre")
        return self.qp(e["c"])

    def _val(self, k, ci):
        if ci not in self.values:
            self.values[ci] = evaluate(k.get("value"), self.names)
        return self.values[ci]

    # ---- merging
    def _merge(self, a, b):
        """Unite quantities a and b. False when both are fixed to different values (kept as a residual then)."""
        ra, rb = self.uf.find(a), self.uf.find(b)
        if ra == rb:
            return True
        fa, fb = self.rootfix[ra], self.rootfix[rb]
        if fa is not None and fb is not None and abs(fa - fb) > 1e-9 * max(1.0, abs(fa)):
            return False
        self.uf.parent[rb] = ra
        if fa is None:
            self.rootfix[ra] = fb
        return True

    def _merge_pairs(self, pairs, ci):
        for a, b in pairs:
            if not self._merge(a, b):
                self.blocks.append(_Block([a, b], _k_eq, ci))  # quantity slots, mapped in _finalize

    def _merge_constraint(self, k, ci):
        """Apply a constraint by merging quantities. True when handled that way."""
        t = k["type"]
        if t == "coincident":
            a, b = self.qp(k["a"]), self.qp(k["b"])
            self._merge_pairs([(a[0], b[0]), (a[1], b[1])], ci)
            return True
        if t in ("horizontal", "vertical"):
            idx = 1 if t == "horizontal" else 0
            if "e" in k:
                q = self.line_q(k["e"])
                a, b = q[idx], q[2 + idx]
            else:
                a, b = self.qp(k["a"])[idx], self.qp(k["b"])[idx]
            self._merge_pairs([(a, b)], ci)
            return True
        if t == "concentric":
            a, b = self.center_q(k["e1"]), self.center_q(k["e2"])
            self._merge_pairs([(a[0], b[0]), (a[1], b[1])], ci)
            return True
        if t == "pointOnLine" and k.get("e") in ("XAXIS", "YAXIS"):
            idx = 1 if k["e"] == "XAXIS" else 0
            self._merge_pairs([(self.qp(k["p"])[idx], self.qp("O")[idx])], ci)
            return True
        return False

    # ---- building
    def build(self):
        rest = []
        for ci, k in enumerate(self.sketch.get("constraints", [])):
            if k.get("suppressed") or k.get("driven") or k.get("type") == "fix":
                continue
            if not self._merge_constraint(k, ci):
                rest.append((ci, k))
        # implicit arc constraints: |p2-c| == |p1-c|
        for e in self.sketch.get("entities", []):
            if e["type"] == "arc":
                self.blocks.append(_Block([*self.qp(e["c"]), *self.qp(e["p1"]), *self.qp(e["p2"])], _k_arc, -1))
        for ci, k in rest:
            self._build_constraint(k, ci)
        self._finalize()

    def add(self, qslots, fn, ci, w=1.0):
        self.blocks.append(_Block(list(qslots), fn, ci, w))

    def _build_constraint(self, k, ci):
        t = k["type"]
        add = self.add
        q0 = self.q0
        if t in ("parallel", "perpendicular"):
            add(self.line_q(k["e1"]) + self.line_q(k["e2"]), _k_pardot(t == "parallel"), ci)
        elif t == "collinear":
            add(self.line_q(k["e1"]) + self.line_q(k["e2"]), _k_collinear, ci)
        elif t == "equal":
            e1, e2 = k["e1"], k["e2"]
            if self.E(e1)["type"] == "line":
                add(self.line_q(e1) + self.line_q(e2), _k_equal_lines, ci)
            else:
                r1, r2 = self.rad(e1), self.rad(e2)
                add(r1.slots + r2.slots, _k_rad_combo(r1, r2, "diff"), ci)
        elif t == "pointOnLine":
            add([*self.qp(k["p"])] + self.line_q(k["e"]), _k_sd(), ci)
        elif t == "pointOnCircle":
            p, e = k["p"], k["e"]
            ent = self.E(e)
            if ent["type"] == "ellipse":
                add([*self.qp(p), *self.qp(ent["c"]), *self.qp(ent["p1"]), self.rq[e]], _k_ellipse, ci)
            else:
                r = self.rad(e)
                add([*self.qp(p), *self.center_q(e)] + r.slots, _k_on_circle(r), ci)
        elif t == "midpoint":
            p = self.qp(k["p"])
            q = self.line_q(k["e"])
            add([p[0], q[0], q[2]], _k_lin((1.0, -0.5, -0.5), 0.0), ci)
            add([p[1], q[1], q[3]], _k_lin((1.0, -0.5, -0.5), 0.0), ci)
        elif t == "symmetric":
            add([*self.qp(k["a"]), *self.qp(k["b"])] + self.line_q(k["e"]), _k_symmetric, ci)
        elif t == "tangent":
            e1, e2 = k["e1"], k["e2"]
            ta, tb = self.E(e1)["type"], self.E(e2)["type"]
            if ta != "line" and tb == "line":
                e1, e2, ta, tb = e2, e1, tb, ta
            if ta == "line":
                r = self.rad(e2)
                add(self.line_q(e1) + [*self.center_q(e2)] + r.slots, _k_tan_line(r), ci)
            else:
                r1, r2 = self.rad(e1), self.rad(e2)
                c1, c2 = self.center_q(e1), self.center_q(e2)
                dist0 = math.hypot(q0[c1[0]] - q0[c2[0]], q0[c1[1]] - q0[c2[1]])
                R1 = r1.value([q0[s] for s in r1.slots])[0]
                R2 = r2.value([q0[s] for s in r2.slots])[0]
                internal = abs(dist0 - abs(R1 - R2)) < abs(dist0 - (R1 + R2))
                add([*c1, *c2] + r1.slots + r2.slots, _k_tan_circles(r1, r2, internal), ci)
        elif t == "distance":
            v = self._val(k, ci)
            if "e" in k and "p" in k:  # point to line
                add([*self.qp(k["p"])] + self.line_q(k["e"]), _k_sd(v, True), ci)
            elif "e1" in k and "e2" in k and self.E(k["e1"])["type"] != "line":  # concentric curves: |r1 - r2|
                r1, r2 = self.rad(k["e1"]), self.rad(k["e2"])
                add(r1.slots + r2.slots, _k_rad_combo(r1, r2, "absdiff", v), ci)
            elif "e1" in k and "e2" in k:  # parallel line to line distance
                l1, l2 = self.line_q(k["e1"]), self.line_q(k["e2"])
                add([l2[0], l2[1]] + l1, _k_sd(v, True), ci)
            else:
                add([*self.qp(k["a"]), *self.qp(k["b"])], _k_dist(v), ci)
        elif t in ("hdistance", "vdistance"):
            v = self._val(k, ci)
            idx = 0 if t == "hdistance" else 1
            a, b = self.qp(k["a"])[idx], self.qp(k["b"])[idx]
            s = -1.0 if q0[b] - q0[a] < 0 else 1.0
            add([b, a], _k_lin((s, -s), v), ci)
        elif t == "length":
            add(self.line_q(k["e"]), _k_dist(self._val(k, ci)), ci)
        elif t in ("radius", "diameter"):
            v = self._val(k, ci)
            if t == "diameter":
                v /= 2
            r = self.rad(k["e"])
            add(r.slots, _k_rad_combo(r, None, "value", v), ci)
        elif t == "angle":
            v = math.radians(self._val(k, ci))
            qs = self.line_q(k["e1"]) + self.line_q(k["e2"])
            a1x, a1y, b1x, b1y, a2x, a2y, b2x, b2y = [q0[s] for s in qs]
            d1, d2 = (b1x - a1x, b1y - a1y), (b2x - a2x, b2y - a2y)
            th0 = math.atan2(d1[0] * d2[1] - d1[1] * d2[0], d1[0] * d2[0] + d1[1] * d2[1])
            # choose the target direction closest to current configuration
            cands = [v, -v, math.pi - v, v - math.pi]
            target = min(cands, key=lambda c: abs(math.atan2(math.sin(th0 - c), math.cos(th0 - c))))
            add(qs, _k_angle(target), ci)
        else:
            raise ValueError(f"Unknown constraint type '{t}'")

    def _finalize(self):
        """Map quantities to variables (free merged classes) and constants; slots -> indices into E = X + consts."""
        find = self.uf.find
        roots = [find(q) for q in range(len(self.q0))]
        members = {}
        for q, r in enumerate(roots):
            members.setdefault(r, []).append(q)
        var_of, const_of = {}, {}
        x0, consts = [], []
        for r, mem in members.items():
            fv = self.rootfix[r]
            if fv is None:
                var_of[r] = len(x0)
                x0.append(sum(self.q0[m] for m in mem) / len(mem))
            else:
                const_of[r] = len(consts)
                consts.append(float(fv))
        nv = len(x0)
        self.nv = nv
        self.x0 = np.array(x0, dtype=float)
        self.consts = consts
        self.eidx = [var_of[r] if r in var_of else nv + const_of[r] for r in roots]
        drag_e = {self.eidx[q] for q in self.drag_q}
        for b in self.blocks:
            b.slots = [self.eidx[q] for q in b.slots]
            b.drag = any(s in drag_e for s in b.slots)
        self._clusters = None

    def add_soft(self, pid, tgt, w):
        """Soft pull of a point towards tgt (one block per coordinate, so the clusters stay as they are)."""
        out = []
        for k in (0, 1):
            e = self.eidx[self.qp(pid)[k]]
            if e < self.nv:
                out.append(_Block([e], _k_lin((1.0,), float(tgt[k])), -2, w))
        self.blocks += out
        self._clusters = None
        return out

    def remove_blocks(self, blocks):
        ids = set(map(id, blocks))
        self.blocks = [b for b in self.blocks if id(b) not in ids]
        self._clusters = None

    # ---- clusters
    def clusters(self):
        """[(variable list, block list)] of independent sub-systems; blocks without variables form one more."""
        if self._clusters is not None:
            return self._clusters
        nv = self.nv
        uf = _UF(nv)
        for b in self.blocks:
            vs = [s for s in b.slots if s < nv]
            if len(vs) > 1:
                r0 = uf.find(vs[0])
                for s in vs[1:]:
                    rs = uf.find(s)
                    if rs != r0:
                        uf.parent[rs] = r0
                        r0 = uf.find(r0)
        groups = {}
        for v in range(nv):
            groups.setdefault(uf.find(v), ([], []))[0].append(v)
        const_blocks = []
        for b in self.blocks:
            vs = [s for s in b.slots if s < nv]
            if vs:
                groups[uf.find(vs[0])][1].append(b)
            else:
                const_blocks.append(b)
        out = list(groups.values())
        if const_blocks:
            out.append(([], const_blocks))
        self._clusters = out
        return out

    # ---- numerics
    def E_list(self, X):
        return X.tolist() + self.consts

    @staticmethod
    def _block_eval(b, E):
        vals = [E[s] for s in b.slots]
        r, J = b.fn(vals)
        if J is None:
            J = [[0.0] * len(vals) for _ in r]
            for j in range(len(vals)):
                vp = list(vals)
                vp[j] += _H
                rp, _ = b.fn(vp)
                for i in range(len(r)):
                    J[i][j] = (rp[i] - r[i]) / _H
        return r, J

    @staticmethod
    def residual(blocks, E):
        out = []
        for b in blocks:
            r, _ = b.fn([E[s] for s in b.slots])
            w = b.w
            out += [x * w for x in r] if w != 1.0 else r
        return np.array(out, dtype=float)

    def res_jac(self, blocks, E, loc, sparse=False):
        """Weighted residuals and the Jacobian over the variables in loc {var: column} (dense, or CSR when sparse)."""
        rr, rows, cols, vals = [], [], [], []
        nv = self.nv
        m = 0
        for b in blocks:
            r, J = self._block_eval(b, E)
            w = b.w
            for i, ri in enumerate(r):
                rr.append(ri * w)
                Ji = J[i]
                for j, s in enumerate(b.slots):
                    if s < nv:
                        rows.append(m)
                        cols.append(loc[s])
                        vals.append(Ji[j] * w)
                m += 1
        n = len(loc)
        if sparse:
            return np.array(rr, dtype=float), _sp.csr_matrix((vals, (rows, cols)), shape=(m, n))
        if m and n and rows:
            J = np.bincount(np.asarray(rows, dtype=np.int64) * n + np.asarray(cols, dtype=np.int64),
                            weights=np.asarray(vals, dtype=float), minlength=m * n).reshape(m, n)
        else:
            J = np.zeros((m, n))
        return np.array(rr, dtype=float), J

    def solve_cluster(self, X, cvars, blocks, iters=300, tol=1e-22, lam0=1e-3):
        """Levenberg-Marquardt on one cluster (in place on X). Returns the cluster's cost. lam0 = starting damping
        (small = Gauss-Newton from the start, for re-projecting a configuration that is already close)."""
        if not blocks:
            return 0.0
        E = self.E_list(X)
        r = self.residual(blocks, E)
        cost = float(r @ r)
        if not cvars or cost < tol:
            return cost
        loc = {v: i for i, v in enumerate(cvars)}
        idx = np.asarray(cvars)
        x = X[idx].copy()
        n = len(cvars)
        lam = lam0
        sparse = n > _SPARSE_N  # big clusters: sparse matrices (the Jacobian has <= 8 entries per row)
        for _ in range(iters):
            if cost < tol:
                break
            r, J = self.res_jac(blocks, E, loc, sparse)
            m = J.shape[0]
            # fewer residuals than variables (under-constrained): the dual form J^T (J J^T + damping)^-1 r is the
            # minimum-norm step (least movement of the other geometry) and works on the smaller matrix
            dual = m < n
            A = J @ J.T if dual else J.T @ J
            g = r if dual else J.T @ r
            diag = A.diagonal().copy()
            diag[diag < 1e-9] = 1e-9
            if dual:  # J^T (J J^T + D)^-1 r is only a descent direction for a uniform D
                diag[:] = float(diag.mean())
            improved = small = False
            for _ in range(12):
                try:
                    y = _spd_solve(A, g, lam * diag + 1e-12)
                except np.linalg.LinAlgError:
                    lam *= 10
                    continue
                dx = -(J.T @ y) if dual else -y
                xn = x + dx
                for v, val in zip(cvars, xn.tolist()):
                    E[v] = val
                rn = self.residual(blocks, E)
                cn = float(rn @ rn)
                if cn < cost:
                    small = np.max(np.abs(dx)) < 1e-13
                    x, cost = xn, cn
                    lam = max(lam / 5, 1e-9)
                    improved = True
                    break
                lam *= 10
            if not improved:
                break
            if small:
                break
        X[idx] = x
        return cost

    def solve(self, X, only=None, lazy_tol=None, iters=300):
        """Solve every cluster, or only those for which only(vars, blocks) is true (the others only when their cost
        is above lazy_tol). Returns (X, summed cost of the clusters solved on purpose)."""
        total = 0.0
        for cvars, blocks in self.clusters():
            if only is not None and not only(cvars, blocks):
                if lazy_tol is not None and blocks and cvars:
                    r = self.residual(blocks, self.E_list(X))
                    if float(r @ r) > lazy_tol:
                        self.solve_cluster(X, cvars, blocks)
                continue
            total += self.solve_cluster(X, cvars, blocks, iters=iters)
        return X, total

    def analyse(self, X, rank_info=None):
        """(cost, conflicting constraint indices, dof, constrained flag per variable). rank_info = a cached
        (dof, constrained) of the same structure (drags): skips the SVD."""
        E = self.E_list(X)
        cost = 0.0
        bad = set()
        for b in self.blocks:
            r, _ = b.fn([E[s] for s in b.slots])
            cost += sum((x * b.w) ** 2 for x in r)
            if b.ci >= 0 and max(abs(x) for x in r) > 1e-4:
                bad.add(b.ci)
        if rank_info is not None:
            return cost, sorted(bad), rank_info[0], rank_info[1]
        dof = 0
        constrained = np.zeros(self.nv, dtype=bool)
        self.nulls = {}  # first variable of a cluster -> null-space basis (n x k) at X
        for cvars, blocks in self.clusters():
            if not cvars:
                continue
            n = len(cvars)
            if not blocks:
                dof += n
                self.nulls[cvars[0]] = np.eye(n)
                continue
            loc = {v: i for i, v in enumerate(cvars)}
            _, J = self.res_jac(blocks, E, loc)
            _, s, Vt = np.linalg.svd(J, full_matrices=True)
            rank = int(np.sum(s > 1e-6 * max(1.0, s[0] if len(s) else 1.0)))
            dof += n - rank
            null = Vt[rank:]
            self.nulls[cvars[0]] = null.T
            cv = np.linalg.norm(null, axis=0) < 1e-6 if null.shape[0] else np.ones(n, dtype=bool)
            constrained[np.asarray(cvars)] = cv
        return cost, sorted(bad), dof, constrained

    def rank_info(self, X):
        """(dof, constrained, null bases per cluster) at X (the SVD part of analyse)."""
        _, _, dof, constrained = self.analyse(X)
        return dof, constrained, self.nulls

    def q_value(self, X, q):
        e = self.eidx[q]
        return float(X[e]) if e < self.nv else float(self.consts[e - self.nv])

    def q_constrained(self, constrained, q):
        e = self.eidx[q]
        return True if e >= self.nv else bool(constrained[e])


# ------------------------------------------------------------------ public API

def solve_sketch(sketch: dict, names: dict | None = None, drag: dict | None = None) -> dict:
    """Solve a sketch. Returns a dict with solved points/radii and diagnostics.

    drag: {"point": id, "x": .., "y": ..} | {"points": {id: [x, y]}} or {"radius": entity_id, "value": ..}
    """
    names = names or {}
    sketch = _copy_sketch(sketch)
    result = {"ok": True, "error": None}
    values = {}  # evaluated dimension values per constraint index, shared by the systems below
    skey = None
    try:
        skey = _struct_key(sketch, names)
        if drag and ("point" in drag or "points" in drag):
            targets = dict(drag.get("points") or {})
            if "point" in drag:
                targets[drag["point"]] = [float(drag["x"]), float(drag["y"])]
            targets = {k: (float(v[0]), float(v[1])) for k, v in targets.items() if k in sketch["points"]}
            sysm, X = _drag_solve(sketch, names, values, targets, skey)
        else:
            radius_ent = None
            if drag and "radius" in drag:
                for e in sketch["entities"]:
                    if e["id"] == drag["radius"]:
                        e["r2" if e["type"] == "ellipse" else "r"] = float(drag["value"])
                        radius_ent = e["id"]
            sysm = _System(sketch, names, values=values)
            sysm.build()
            if radius_ent is not None and radius_ent in sysm.rq:
                rv = sysm.eidx[sysm.rq[radius_ent]]
                X, cost = sysm.solve(sysm.x0.copy(), only=lambda cv, bl: rv in cv, lazy_tol=1e-10)
            else:
                X, cost = sysm.solve(sysm.x0.copy())
        _writeback(sketch, sysm, X)
        cached = _RANK_CACHE.get(skey) if drag else None
        if cached is not None and cached[1].shape[0] != sysm.nv:
            cached = None
        cost, bad, dof, constrained = sysm.analyse(X, cached)
        if cached is None:
            _cache_rank(skey, (dof, constrained, sysm.nulls))
        result["ok"] = cost < 1e-6
        if not result["ok"]:
            result["error"] = "Sketch is over-constrained or has conflicting constraints"
        result["conflicts"] = bad
        result["dof"] = dof
        pstat = {}
        for pid in sketch["points"]:
            qx, qy = sysm.qp(pid)
            pstat[pid] = sysm.q_constrained(constrained, qx) and sysm.q_constrained(constrained, qy)
        estat = {}
        for e in sketch["entities"]:
            ok = all(pstat.get(p, True) for p in entity_point_ids(e))
            if e["id"] in sysm.rq:
                ok = ok and sysm.q_constrained(constrained, sysm.rq[e["id"]])
            estat[e["id"]] = ok
        result["pointConstrained"] = pstat
        result["entityConstrained"] = estat
    except Exception as exc:  # noqa: BLE001
        result["ok"] = False
        result["error"] = str(exc)
        result["dof"] = None
    result["points"] = sketch["points"]
    result["entities"] = sketch["entities"]
    return result


_RANK_CACHE: dict = {}


def _cache_rank(key, info):
    if key is None:
        return
    if len(_RANK_CACHE) > 32:
        _RANK_CACHE.pop(next(iter(_RANK_CACHE)))
    _RANK_CACHE[key] = info


def _struct_key(sketch, names):
    """Key of a sketch's structure: entities, constraints and fixed positions, not the free point positions.
    The rank analysis (dof, which coordinates are constrained) of one structure is reused while it is dragged."""
    import json
    pts = sketch.get("points", {})
    ents = [{k: v for k, v in e.items() if k not in ("r", "r2")} for e in sketch.get("entities", [])]
    cons = [{k: v for k, v in c.items() if k not in ("off", "value")} for c in sketch.get("constraints", [])]
    fixed = {c.get("p"): pts.get(c.get("p")) for c in sketch.get("constraints", []) if c.get("type") == "fix"}
    proj = {e["id"]: e.get("r") for e in sketch.get("entities", []) if e.get("projected")}
    return json.dumps([sorted(pts), ents, cons, fixed, proj], sort_keys=True, default=str)


def _null_space(sysm, X, cvars, blocks):
    """Null-space basis (n x k) of the cluster's Jacobian at X (the directions the cluster can still move in)."""
    loc = {v: i for i, v in enumerate(cvars)}
    _, J = sysm.res_jac(blocks, sysm.E_list(X), loc)
    if J.shape[0] == 0:
        return np.eye(len(cvars))
    _, s, Vt = np.linalg.svd(J, full_matrices=True)
    rank = int(np.sum(s > 1e-6 * max(1.0, s[0] if len(s) else 1.0)))
    return Vt[rank:].T


def _drag_solve(sketch, names, values, targets, skey=None):
    """Drag: move the dragged points towards their targets with the least movement the constraints allow.

    When every dragged coordinate is still free the points are put on the targets and the touched clusters are
    solved with them held there (the other geometry moves as little as LM takes it). Otherwise (a fully or partly
    constrained point, or a target out of reach) the touched clusters are moved along their null space towards the
    targets and projected back onto the constraints; a fully constrained point simply stays where it is.
    Clusters that the drag does not touch keep their positions (they are only solved when not solved yet).
    Which coordinates are free comes from the structure's cached rank analysis (computed once per drag)."""
    sysm = _System(sketch, names, values=values)
    sysm.build()
    X = sysm.x0.copy()
    nv = sysm.nv
    want = {}  # variable -> target value
    for pid, tgt in targets.items():
        for k in (0, 1):
            e = sysm.eidx[sysm.qp(pid)[k]]
            if e < nv:
                want[e] = tgt[k]
    touched = [(cv, bl) for cv, bl in sysm.clusters() if cv and want.keys() & set(cv)]
    tset = {v for cv, _ in touched for v in cv}
    sysm.solve(X, only=lambda cv, bl: bool(tset.intersection(cv)), lazy_tol=1e-10)
    if not touched:
        return sysm, X
    info = _RANK_CACHE.get(skey)
    if info is None or info[1].shape[0] != nv:
        info = sysm.rank_info(X)
        _cache_rank(skey, info)
    constrained, nullb = info[1], info[2]
    if all(constrained[v] for v in want):
        return sysm, X  # nothing the drag could move
    free = True  # can every dragged coordinate move independently (rank of the null space rows)?
    for cv, _bl in touched:
        N = nullb.get(cv[0])
        rows = [i for i, v in enumerate(cv) if v in want]
        if N is None or N.shape[0] != len(cv) or np.linalg.matrix_rank(N[rows], tol=1e-6) < len(rows):
            free = False
    if free:
        sh = _System(sketch, names, fixed_extra=targets, values=values)
        sh.build()
        X2, cost = sh.solve(sh.x0.copy(), only=lambda cv, bl: any(b.drag for b in bl), lazy_tol=1e-10, iters=60)
        if cost <= 1e-8:
            _writeback(sketch, sh, X2)
            sysm = _System(sketch, names, values=values)
            sysm.build()
            return sysm, sysm.x0.copy()
    nulls = [(cv, bl, [i for i, v in enumerate(cv) if v in want]) for cv, bl in touched]
    # constrained steps towards the targets (KKT: least movement + closest to the target with the linearised
    # constraints held), each projected back onto the constraints by LM
    for cv, bl, rows in nulls:
        idx = np.asarray(cv)
        tgt = np.array([want[cv[i]] for i in rows])
        loc = {v: i for i, v in enumerate(cv)}
        n = len(cv)
        hinv = np.full(n, 1.0 / 1e-4)
        hinv[rows] = 1.0 / (1.0 + 1e-4)
        for it in range(4):
            d = tgt - X[idx][rows]
            if not len(d) or float(np.max(np.abs(d))) < 1e-9:
                break
            sparse = n > _SPARSE_N
            r, J = sysm.res_jac(bl, sysm.E_list(X), loc, sparse)
            g = np.zeros(n)
            g[rows] = d
            M = (J @ _sp.diags(hinv) if sparse else J * hinv) @ J.T
            dg = M.diagonal()
            try:
                lam = _spd_solve(M, J @ (hinv * g) + r, np.full(len(dg), 1e-9 * max(1.0, float(dg.sum()) / max(1, len(dg)))))
            except np.linalg.LinAlgError:
                break
            dx = hinv * (g - J.T @ lam)
            if float(np.max(np.abs(dx))) < 1e-10:
                break
            if float(np.linalg.norm(d)) - float(np.linalg.norm(d - dx[rows])) < (1e-3 if it == 0 else 0.25) * float(np.linalg.norm(d)):
                break  # the linearised constraints let the point come (much) closer no more
            x_old = X[idx].copy()
            X[idx] = x_old + dx
            sysm.solve_cluster(X, cv, bl, iters=40, lam0=1e-7)
            if float(np.linalg.norm(tgt - X[idx][rows])) >= float(np.linalg.norm(d)) - 1e-9:
                X[idx] = x_old  # no progress (the constraints do not let it come closer)
                break
    return sysm, X


def check_constraints(sketch: dict, names: dict | None, ids: list) -> dict:
    """Would the constraints `ids` (already in sketch["constraints"]) over-constrain the sketch?

    They are added one at a time to the sketch without them: {id: "ok" | "redundant" (removes no freedom, i.e.
    over-constrains) | "conflict" (cannot be satisfied)}. A refused constraint is left out for the following ones.
    """
    ids = [i for i in ids if i]
    idset = set(ids)
    cons = sketch.get("constraints", [])
    base = [c for c in cons if c.get("id") not in idset]
    new = {c.get("id"): c for c in cons if c.get("id") in idset}
    probe = {"points": sketch.get("points", {}), "entities": sketch.get("entities", [])}
    r0 = solve_sketch({**probe, "constraints": base}, names)
    dof0, ok0 = r0.get("dof"), r0.get("ok")
    out = {}
    accepted = []
    for cid in ids:
        c = new.get(cid)
        if c is None:
            out[cid] = "conflict"
            continue
        c = {**c, "driven": False}
        r1 = solve_sketch({**probe, "constraints": base + accepted + [c]}, names)
        if r1.get("dof") is None or (not r1.get("ok") and ok0):
            out[cid] = "conflict"
        elif dof0 is not None and r1["dof"] >= dof0:
            out[cid] = "redundant"
        else:
            out[cid] = "ok"
            accepted.append(c)
            dof0, ok0 = r1["dof"], r1["ok"]
    return out


def entity_point_ids(e: dict) -> list:
    """All point ids an entity references (p1/p2/c/p and spline fit points)."""
    ids = [e[k] for k in ("p1", "p2", "c", "p") if k in e]
    ids += list(e.get("pts") or [])
    return ids


def _copy_sketch(sk):
    return {
        "points": {k: [float(v[0]), float(v[1])] for k, v in sk.get("points", {}).items()},
        "entities": [{**e, "pts": list(e["pts"])} if "pts" in e else dict(e) for e in sk.get("entities", [])],
        "constraints": [dict(c) for c in sk.get("constraints", [])],
    }


def _writeback(sketch, sysm, X):
    for pid in sketch["points"]:
        qx, qy = sysm.qp(pid)
        sketch["points"][pid] = [sysm.q_value(X, qx), sysm.q_value(X, qy)]
    for e in sketch["entities"]:
        q = sysm.rq.get(e["id"])
        if q is not None:
            e["r2" if e["type"] == "ellipse" else "r"] = sysm.q_value(X, q)
