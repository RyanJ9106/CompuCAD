"""Frozen copy of the pre-4C sketch solver (cad/solver.py at 08ce8ac), used by tests/solver_test.py and
tests/solver_perf.py as the reference. Do not change.

2D geometric constraint solver for sketches.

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
"""
from __future__ import annotations

import math

import numpy as np

from cad.params import evaluate

AXIS_ENTITIES = {
    "XAXIS": {"id": "XAXIS", "type": "line", "p1": "O", "p2": "_XP", "construction": True},
    "YAXIS": {"id": "YAXIS", "type": "line", "p1": "O", "p2": "_YP", "construction": True},
}
FIXED_POINTS = {"O": (0.0, 0.0), "_XP": (1.0, 0.0), "_YP": (0.0, 1.0)}

DIMENSION_TYPES = {"distance", "hdistance", "vdistance", "length", "radius", "diameter", "angle"}


def _unit(v):
    n = math.hypot(v[0], v[1])
    return v / n if n > 1e-12 else v


class _System:
    def __init__(self, sketch: dict, names: dict, fixed_extra: dict | None = None):
        self.sketch = sketch
        self.names = names or {}
        self.entities = {e["id"]: e for e in sketch.get("entities", [])}
        self.entities.update(AXIS_ENTITIES)
        pts = sketch.get("points", {})
        self.fixed = dict(FIXED_POINTS)
        for c in sketch.get("constraints", []):
            if c.get("type") == "fix" and c.get("p") in pts:
                self.fixed[c["p"]] = tuple(pts[c["p"]][:2])
        if fixed_extra:
            self.fixed.update(fixed_extra)
        # variables
        self.var_index = {}  # key -> index ; key = ("p", id, 0/1) or ("r", entity)
        vals = []
        for pid, xy in pts.items():
            if pid in self.fixed:
                continue
            for k in (0, 1):
                self.var_index[("p", pid, k)] = len(vals)
                vals.append(float(xy[k]))
        self.radius_fixed = {}
        for e in sketch.get("entities", []):
            if e["type"] == "circle":
                self.var_index[("r", e["id"])] = len(vals)
                vals.append(float(e.get("r", 1.0)))
            elif e["type"] == "ellipse":
                self.var_index[("r", e["id"])] = len(vals)
                vals.append(float(e.get("r2", 1.0)))
        self.x0 = np.array(vals, dtype=float)
        self.pts = pts
        self.residuals = []  # list of (fn, var_indices, constraint_index)

    # ---- accessors ----
    def P(self, X, pid):
        if pid in self.fixed:
            return np.array(self.fixed[pid], dtype=float)
        ix = self.var_index.get(("p", pid, 0))
        if ix is None:
            raise KeyError(f"Unknown point '{pid}'")
        return np.array([X[ix], X[ix + 1]])

    def point_vars(self, pid):
        if pid in self.fixed:
            return []
        ix = self.var_index.get(("p", pid, 0))
        if ix is None:
            raise KeyError(f"Unknown point '{pid}'")
        return [ix, ix + 1]

    def E(self, eid):
        e = self.entities.get(eid)
        if e is None:
            raise KeyError(f"Unknown entity '{eid}'")
        return e

    def R(self, X, eid):
        e = self.E(eid)
        if e["type"] in ("circle", "ellipse"):
            if ("r", eid) in self.var_index:
                return X[self.var_index[("r", eid)]]
            return float(e.get("r" if e["type"] == "circle" else "r2", 1.0))
        if e["type"] == "arc":
            return float(np.linalg.norm(self.P(X, e["p1"]) - self.P(X, e["c"])))
        raise ValueError(f"Entity '{eid}' has no radius")

    def C(self, X, eid):
        return self.P(X, self.E(eid)["c"])

    def entity_vars(self, eid):
        e = self.E(eid)
        v = []
        for pid in entity_point_ids(e):
            v += self.point_vars(pid)
        if ("r", eid) in self.var_index:
            v.append(self.var_index[("r", eid)])
        return v

    def line_pts(self, X, eid):
        e = self.E(eid)
        if e["type"] != "line":
            raise ValueError(f"'{eid}' is not a line")
        return self.P(X, e["p1"]), self.P(X, e["p2"])

    # ---- residual building ----
    def add(self, fn, var_idx, ci, weight=1.0):
        self.residuals.append((fn, sorted(set(var_idx)), ci, weight))

    def build(self):
        X0 = self.x0
        # implicit arc constraints: |p2-c| == |p1-c|
        for e in self.sketch.get("entities", []):
            if e["type"] == "arc":
                c, a, b = e["c"], e["p1"], e["p2"]
                self.add(lambda X, c=c, a=a, b=b: np.array([
                    np.linalg.norm(self.P(X, b) - self.P(X, c)) - np.linalg.norm(self.P(X, a) - self.P(X, c))]),
                    self.point_vars(c) + self.point_vars(a) + self.point_vars(b), -1)
        for ci, k in enumerate(self.sketch.get("constraints", [])):
            if k.get("suppressed"):
                continue
            self._build_constraint(k, ci, X0)

    def _val(self, k):
        return evaluate(k.get("value"), self.names)

    def _build_constraint(self, k, ci, X0):
        t = k["type"]
        P, add = self.P, self.add
        if t == "fix":
            return
        if t == "coincident":
            a, b = k["a"], k["b"]
            add(lambda X: P(X, a) - P(X, b), self.point_vars(a) + self.point_vars(b), ci)
        elif t in ("horizontal", "vertical"):
            idx = 1 if t == "horizontal" else 0
            if "e" in k:
                e = self.E(k["e"])
                a, b = e["p1"], e["p2"]
            else:
                a, b = k["a"], k["b"]
            add(lambda X: np.array([P(X, a)[idx] - P(X, b)[idx]]), self.point_vars(a) + self.point_vars(b), ci)
        elif t in ("parallel", "perpendicular"):
            e1, e2 = k["e1"], k["e2"]

            def f(X, e1=e1, e2=e2):
                a1, b1 = self.line_pts(X, e1)
                a2, b2 = self.line_pts(X, e2)
                d1, d2 = _unit(b1 - a1), _unit(b2 - a2)
                if t == "parallel":
                    return np.array([d1[0] * d2[1] - d1[1] * d2[0]])
                return np.array([d1 @ d2])
            add(f, self.entity_vars(e1) + self.entity_vars(e2), ci)
        elif t == "collinear":
            e1, e2 = k["e1"], k["e2"]

            def f(X, e1=e1, e2=e2):
                a1, b1 = self.line_pts(X, e1)
                a2, b2 = self.line_pts(X, e2)
                d = _unit(b1 - a1)
                n = np.array([-d[1], d[0]])
                return np.array([(a2 - a1) @ n, (b2 - a1) @ n])
            add(f, self.entity_vars(e1) + self.entity_vars(e2), ci)
        elif t == "equal":
            e1, e2 = k["e1"], k["e2"]
            t1 = self.E(e1)["type"]

            def f(X, e1=e1, e2=e2):
                if t1 == "line":
                    a1, b1 = self.line_pts(X, e1)
                    a2, b2 = self.line_pts(X, e2)
                    return np.array([np.linalg.norm(b1 - a1) - np.linalg.norm(b2 - a2)])
                return np.array([self.R(X, e1) - self.R(X, e2)])
            add(f, self.entity_vars(e1) + self.entity_vars(e2), ci)
        elif t == "concentric":
            e1, e2 = k["e1"], k["e2"]
            add(lambda X: self.C(X, e1) - self.C(X, e2), self.entity_vars(e1) + self.entity_vars(e2), ci)
        elif t == "pointOnLine":
            p, e = k["p"], k["e"]

            def f(X, p=p, e=e):
                a, b = self.line_pts(X, e)
                d = _unit(b - a)
                return np.array([(P(X, p) - a) @ np.array([-d[1], d[0]])])
            add(f, self.point_vars(p) + self.entity_vars(e), ci)
        elif t == "pointOnCircle":
            p, e = k["p"], k["e"]
            if self.E(e)["type"] == "ellipse":
                add(lambda X, p=p, e=e: np.array([self._ellipse_resid(X, P(X, p), e)]),
                    self.point_vars(p) + self.entity_vars(e), ci)
            else:
                add(lambda X: np.array([np.linalg.norm(P(X, p) - self.C(X, e)) - self.R(X, e)]),
                    self.point_vars(p) + self.entity_vars(e), ci)
        elif t == "midpoint":
            p, e = k["p"], k["e"]

            def f(X, p=p, e=e):
                a, b = self.line_pts(X, e)
                return P(X, p) - (a + b) / 2
            add(f, self.point_vars(p) + self.entity_vars(e), ci)
        elif t == "symmetric":
            a, b, e = k["a"], k["b"], k["e"]

            def f(X):
                l1, l2 = self.line_pts(X, e)
                d = _unit(l2 - l1)
                n = np.array([-d[1], d[0]])
                pa, pb = P(X, a), P(X, b)
                m = (pa + pb) / 2
                return np.array([(m - l1) @ n, (pb - pa) @ d])
            add(f, self.point_vars(a) + self.point_vars(b) + self.entity_vars(e), ci)
        elif t == "tangent":
            e1, e2 = k["e1"], k["e2"]
            ta, tb = self.E(e1)["type"], self.E(e2)["type"]
            if ta != "line" and tb == "line":
                e1, e2, ta, tb = e2, e1, tb, ta
            if ta == "line":
                def f(X, e1=e1, e2=e2):
                    a, b = self.line_pts(X, e1)
                    d = _unit(b - a)
                    dist = (self.C(X, e2) - a) @ np.array([-d[1], d[0]])
                    return np.array([abs(dist) - self.R(X, e2)])
            else:
                dist0 = np.linalg.norm(self.C(X0, e1) - self.C(X0, e2))
                r1, r2 = self.R(X0, e1), self.R(X0, e2)
                internal = abs(dist0 - abs(r1 - r2)) < abs(dist0 - (r1 + r2))

                def f(X, e1=e1, e2=e2, internal=internal):
                    d = np.linalg.norm(self.C(X, e1) - self.C(X, e2))
                    ra, rb = self.R(X, e1), self.R(X, e2)
                    return np.array([d - abs(ra - rb) if internal else d - (ra + rb)])
            add(f, self.entity_vars(e1) + self.entity_vars(e2), ci)
        elif t == "distance":
            v = self._val(k)
            if "e" in k and "p" in k:  # point to line
                p, e = k["p"], k["e"]

                def f(X, p=p, e=e):
                    a, b = self.line_pts(X, e)
                    d = _unit(b - a)
                    return np.array([abs((P(X, p) - a) @ np.array([-d[1], d[0]])) - v])
                add(f, self.point_vars(p) + self.entity_vars(e), ci)
            elif "e1" in k and "e2" in k and self.E(k["e1"])["type"] != "line":  # concentric curves: |r1 - r2|
                e1, e2 = k["e1"], k["e2"]
                add(lambda X, e1=e1, e2=e2: np.array([abs(self.R(X, e1) - self.R(X, e2)) - v]),
                    self.entity_vars(e1) + self.entity_vars(e2), ci)
            elif "e1" in k and "e2" in k:  # parallel line to line distance
                e1, e2 = k["e1"], k["e2"]

                def f(X, e1=e1, e2=e2):
                    a, b = self.line_pts(X, e1)
                    c, _ = self.line_pts(X, e2)
                    d = _unit(b - a)
                    return np.array([abs((c - a) @ np.array([-d[1], d[0]])) - v])
                add(f, self.entity_vars(e1) + self.entity_vars(e2), ci)
            else:
                a, b = k["a"], k["b"]
                add(lambda X: np.array([np.linalg.norm(P(X, a) - P(X, b)) - v]),
                    self.point_vars(a) + self.point_vars(b), ci)
        elif t in ("hdistance", "vdistance"):
            v = self._val(k)
            idx = 0 if t == "hdistance" else 1
            a, b = k["a"], k["b"]
            cur = P(X0, b)[idx] - P(X0, a)[idx]
            s = -1.0 if cur < 0 else 1.0
            add(lambda X: np.array([s * (P(X, b)[idx] - P(X, a)[idx]) - v]),
                self.point_vars(a) + self.point_vars(b), ci)
        elif t == "length":
            v = self._val(k)
            e = k["e"]

            def f(X, e=e):
                a, b = self.line_pts(X, e)
                return np.array([np.linalg.norm(b - a) - v])
            add(f, self.entity_vars(e), ci)
        elif t in ("radius", "diameter"):
            v = self._val(k)
            if t == "diameter":
                v /= 2
            e = k["e"]
            add(lambda X: np.array([self.R(X, e) - v]), self.entity_vars(e), ci)
        elif t == "angle":
            v = math.radians(self._val(k))
            e1, e2 = k["e1"], k["e2"]

            def ang(X):
                a1, b1 = self.line_pts(X, e1)
                a2, b2 = self.line_pts(X, e2)
                d1, d2 = b1 - a1, b2 - a2
                return math.atan2(d1[0] * d2[1] - d1[1] * d2[0], d1 @ d2)
            th0 = ang(X0)
            # choose the target direction closest to current configuration
            cands = [v, -v, math.pi - v, v - math.pi]
            target = min(cands, key=lambda c: abs(math.atan2(math.sin(th0 - c), math.cos(th0 - c))))

            def f(X):
                th = ang(X)
                return np.array([math.atan2(math.sin(th - target), math.cos(th - target)) * 10.0])
            add(f, self.entity_vars(e1) + self.entity_vars(e2), ci)
        else:
            raise ValueError(f"Unknown constraint type '{t}'")

    def _ellipse_resid(self, X, q, eid):
        """Signed radial distance of point q from ellipse eid (approx. distance in mm)."""
        e = self.E(eid)
        c, m = self.P(X, e["c"]), self.P(X, e["p1"])
        a, b = np.linalg.norm(m - c), self.R(X, eid)
        d = _unit(m - c)
        rel = q - c
        x, y = rel @ d, rel @ np.array([-d[1], d[0]])
        rho = math.hypot(x, y)
        if rho < 1e-12:
            return -min(a, b)
        cs, sn = x / rho, y / rho
        rr = a * b / max(math.sqrt((b * cs) ** 2 + (a * sn) ** 2), 1e-12)
        return rho - rr

    # ---- numerical core ----
    def eval(self, X):
        parts = [fn(X) * w for fn, _, _, w in self.residuals]
        return np.concatenate(parts) if parts else np.zeros(0)

    def jacobian(self, X):
        rows = []
        h = 1e-8
        for fn, idx, _, w in self.residuals:
            r0 = fn(X) * w
            block = np.zeros((len(r0), len(X)))
            for i in idx:
                Xp = X.copy()
                Xp[i] += h
                block[:, i] = (fn(Xp) * w - r0) / h
            rows.append(block)
        return np.vstack(rows) if rows else np.zeros((0, len(X)))

    def solve(self, X, iters=300, tol=1e-22):
        lam = 1e-3
        r = self.eval(X)
        cost = r @ r
        for _ in range(iters):
            if cost < tol:
                break
            J = self.jacobian(X)
            A = J.T @ J
            g = J.T @ r
            diag = np.diag(A).copy()
            diag[diag < 1e-9] = 1e-9
            improved = False
            for _ in range(12):
                try:
                    dx = -np.linalg.solve(A + lam * np.diag(diag) + 1e-12 * np.eye(len(X)), g)
                except np.linalg.LinAlgError:
                    lam *= 10
                    continue
                Xn = X + dx
                rn = self.eval(Xn)
                cn = rn @ rn
                if cn < cost:
                    small = np.max(np.abs(dx)) < 1e-13
                    X, r, cost = Xn, rn, cn
                    lam = max(lam / 5, 1e-9)
                    improved = True
                    break
                lam *= 10
            if not improved or small:
                break
        return X, cost


def solve_sketch(sketch: dict, names: dict | None = None, drag: dict | None = None) -> dict:
    """Solve a sketch. Returns a dict with solved points/radii and diagnostics.

    drag: {"point": id, "x": .., "y": ..} or {"radius": entity_id, "value": ..}
    """
    names = names or {}
    sketch = _copy_sketch(sketch)
    result = {"ok": True, "error": None}
    try:
        X, sysm = None, None
        if drag and ("point" in drag or "points" in drag):
            targets = dict(drag.get("points") or {})
            if "point" in drag:
                targets[drag["point"]] = [float(drag["x"]), float(drag["y"])]
            targets = {k: (float(v[0]), float(v[1])) for k, v in targets.items() if k in sketch["points"]}
            sysm = _System(sketch, names, fixed_extra=targets)
            sysm.build()
            X, cost = sysm.solve(sysm.x0.copy())
            if cost > 1e-8:
                # dragged geometry is over-constrained: use a soft pull instead
                sysm = _System(sketch, names)
                sysm.build()
                n_soft = 0
                for pid, tgt in targets.items():
                    if ("p", pid, 0) in sysm.var_index:
                        ix = sysm.var_index[("p", pid, 0)]
                        sysm.add(lambda X, ix=ix, tgt=tgt: (np.array([X[ix], X[ix + 1]]) - np.array(tgt)),
                                 [ix, ix + 1], -2, 0.05)
                        n_soft += 1
                X, _ = sysm.solve(sysm.x0.copy())
                for _ in range(n_soft):
                    sysm.residuals.pop()
                X, cost = sysm.solve(X)
            else:
                for pid, tgt in targets.items():
                    sketch["points"][pid] = list(tgt)
                sysm2 = _System(sketch, names)
                sysm2.build()
                X2 = sysm2.x0.copy()
                for key, i in sysm2.var_index.items():
                    if key in sysm.var_index:
                        X2[i] = X[sysm.var_index[key]]
                X, sysm = X2, sysm2
        else:
            if drag and "radius" in drag:
                for e in sketch["entities"]:
                    if e["id"] == drag["radius"]:
                        e["r2" if e["type"] == "ellipse" else "r"] = float(drag["value"])
            sysm = _System(sketch, names)
            sysm.build()
            X, cost = sysm.solve(sysm.x0.copy())
        _writeback(sketch, sysm, X)
        r = sysm.eval(X)
        cost = float(r @ r)
        result["ok"] = cost < 1e-6
        if not result["ok"]:
            result["error"] = "Sketch is over-constrained or has conflicting constraints"
        # per-constraint residual check
        bad = set()
        for fn, _, ci, w in sysm.residuals:
            if ci >= 0 and np.max(np.abs(fn(X))) > 1e-4:
                bad.add(ci)
        result["conflicts"] = sorted(bad)
        # DOF analysis
        J = sysm.jacobian(X)
        n = len(X)
        constrained_vars = np.zeros(n, dtype=bool)
        if n:
            if J.shape[0]:
                _, s, Vt = np.linalg.svd(J, full_matrices=True)
                rank = int(np.sum(s > 1e-6 * max(1.0, s[0] if len(s) else 1.0)))
            else:
                rank, Vt = 0, np.eye(n)
            null = Vt[rank:]
            result["dof"] = n - rank
            if null.shape[0]:
                constrained_vars = np.linalg.norm(null, axis=0) < 1e-6
            else:
                constrained_vars[:] = True
        else:
            result["dof"] = 0
        pstat = {}
        for pid in sketch["points"]:
            if pid in sysm.fixed:
                pstat[pid] = True
            else:
                ix = sysm.var_index[("p", pid, 0)]
                pstat[pid] = bool(constrained_vars[ix] and constrained_vars[ix + 1])
        estat = {}
        for e in sketch["entities"]:
            keys = entity_point_ids(e)
            ok = all(pstat.get(p, True) for p in keys)
            if ("r", e["id"]) in sysm.var_index:
                ok = ok and bool(constrained_vars[sysm.var_index[("r", e["id"])]])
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
        key = ("p", pid, 0)
        if key in sysm.var_index:
            i = sysm.var_index[key]
            sketch["points"][pid] = [float(X[i]), float(X[i + 1])]
    for e in sketch["entities"]:
        key = ("r", e["id"])
        if key in sysm.var_index:
            e["r2" if e["type"] == "ellipse" else "r"] = float(X[sysm.var_index[key]])
