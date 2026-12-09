"""Pattern on Path: the path curve, arc-length evaluation and instance frames (roadmap Stage 2 / 2G).

Path spec (feature key `path`, the same as Sweep's path field): {"sketch": id, "entities": [ids] | null} (sketch
curves; null = every non-construction curve) or {"edges": {"items": [edge items]}} (body edges). The curves must
form one chain (gaps / branches are errors, via sweep's chain helpers).

`PathCurve(state, f)` evaluates the chained wire by arc length: point / unit tangent at a length s, and a
rotation-minimising frame (parallel transport of a normal along the curve) for orientation "Path direction".
"""
from __future__ import annotations

import math

import numpy as np
from OCP.BRepAdaptor import BRepAdaptor_CompCurve
from OCP.GCPnts import GCPnts_AbscissaPoint
from OCP.gp import gp_Ax3, gp_Dir, gp_Pnt, gp_Trsf, gp_Vec

from ..core.state import FeatureError


def _path_edges(state, f):
    from .sweep import _chain, _path_edges as sweep_path_edges, _wire   # sweep owns the path field's backend
    path = f.get("path")
    if not isinstance(path, dict) or not (path.get("sketch") or path.get("edges")):
        raise FeatureError("Select a path for the pattern (click sketch curves or body edges)")
    try:
        edges = sweep_path_edges(state, f)
        size = max(_diag(edges), 1.0)
        ordered, closed = _chain(edges, max(1e-4, size * 1e-6))
        wire = _wire(ordered)
    except FeatureError as exc:
        raise FeatureError(str(exc).replace("for the sweep", "for the pattern")) from None
    return wire, closed


def _diag(edges):
    import cadquery as cq
    return cq.Compound.makeCompound(edges).BoundingBox().DiagonalLength


def _unit(v):
    n = float(np.linalg.norm(v))
    return v / n if n > 1e-15 else v


def _min_rot(u, a, b):
    """Rotate vector u by the minimal rotation that takes unit vector a onto unit vector b."""
    c = float(np.clip(a @ b, -1.0, 1.0))
    ax = np.cross(a, b)
    s = float(np.linalg.norm(ax))
    if s < 1e-12:
        return u if c > 0 else -u   # antiparallel tangent (cusp): flip the normal with it
    k = ax / s
    ang = math.atan2(s, c)
    # Rodrigues
    return u * math.cos(ang) + np.cross(k, u) * math.sin(ang) + k * float(k @ u) * (1 - math.cos(ang))


class PathCurve:
    SAMPLES = 400

    def __init__(self, state, f):
        self.wire, self.closed = _path_edges(state, f)
        self.ad = BRepAdaptor_CompCurve(self.wire.wrapped)
        self.u0, self.u1 = self.ad.FirstParameter(), self.ad.LastParameter()
        self.length = GCPnts_AbscissaPoint.Length_s(self.ad)
        if not self.length > 1e-9:
            raise FeatureError("The path has zero length")
        self._frames()

    # ---- evaluation by arc length
    def param(self, s):
        s = min(max(s, 0.0), self.length)
        if s <= 0:
            return self.u0
        if s >= self.length:
            return self.u1
        ap = GCPnts_AbscissaPoint(self.ad, s, self.u0)
        return ap.Parameter() if ap.IsDone() else self.u0 + (self.u1 - self.u0) * s / self.length

    def point_tangent(self, s):
        p, v = gp_Pnt(), gp_Vec()
        self.ad.D1(self.param(s), p, v)
        t = np.array([v.X(), v.Y(), v.Z()])
        return np.array([p.X(), p.Y(), p.Z()]), _unit(t)

    def _frames(self):
        n = self.SAMPLES
        self.ss = np.linspace(0.0, self.length, n + 1)
        pts, tans = zip(*(self.point_tangent(s) for s in self.ss))
        self.pts, self.tans = np.array(pts), np.array(tans)
        # initial normal: in the curve's plane when it is planar (its normal x tangent), else any perpendicular
        c = self.pts - self.pts.mean(axis=0)
        _u, sv, vt = np.linalg.svd(c, full_matrices=False)
        t0 = self.tans[0]
        b = vt[2] if sv[0] > 1e-12 and sv[2] < 1e-6 * max(sv[0], 1e-12) + 1e-9 else None
        u = np.cross(b, t0) if b is not None and np.linalg.norm(np.cross(b, t0)) > 1e-6 else None
        if u is None:
            ref = np.array([0.0, 0.0, 1.0]) if abs(t0[2]) < 0.9 else np.array([1.0, 0.0, 0.0])
            u = np.cross(ref, t0)
        u = _unit(u)
        us = [u]
        for i in range(1, n + 1):
            u = _unit(_min_rot(u, self.tans[i - 1], self.tans[i]))
            u = _unit(u - (u @ self.tans[i]) * self.tans[i])
            us.append(u)
        self.us = np.array(us)

    def frame(self, s):
        """(point, unit tangent, unit normal) at arc length s (rotation-minimising normal)."""
        p, t = self.point_tangent(s)
        i = int(np.clip(round(s / self.length * self.SAMPLES), 0, self.SAMPLES))
        u = _min_rot(self.us[i], self.tans[i], t)
        u = _unit(u - (u @ t) * t)
        return p, t, u

    def polyline(self, k=120):
        """[[x, y, z], ...] samples for the client (start point slider / ghost)."""
        idx = np.linspace(0, self.SAMPLES, min(k, self.SAMPLES) + 1).round().astype(int)
        return [[round(float(c), 5) for c in self.pts[i]] for i in idx]


def displacement(p0, t0, u0, p1, t1, u1):
    """gp_Trsf taking the frame (p0, t0, u0) onto (p1, t1, u1)."""
    a = gp_Ax3(gp_Pnt(*map(float, p0)), gp_Dir(*map(float, t0)), gp_Dir(*map(float, u0)))
    b = gp_Ax3(gp_Pnt(*map(float, p1)), gp_Dir(*map(float, t1)), gp_Dir(*map(float, u1)))
    tr = gp_Trsf()
    tr.SetDisplacement(a, b)
    return tr
