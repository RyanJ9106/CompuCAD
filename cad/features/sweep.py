"""Sweep (standard single-path sweep on BRepOffsetAPI_MakePipeShell).

Feature fields
  sketch, profiles   sketch regions ("auto" | "all" | [samples]); "none" = only the body faces
  faces              planar body faces as profiles: {"items": [{p, n, ...}]}
  path               {"sketch": id, "entities": [ids] | null}  (null = every non-construction curve)
                     or {"edges": {"items": [{m, t, ...}]}}    (body edges)
                     The curves must form one chain: gaps and branches are errors.
  orientation        "perpendicular" (default: the profile turns with the path) | "parallel" (the profile
                     keeps its orientation, it is only translated along the path)
  frenet             perpendicular orientation with the Frenet trihedron (helix-like paths)
  transition         corner treatment at sharp path corners: "right" (default) | "round" | "transformed"
  chain              with a body-edge path: also take the edges that continue the picked ones tangentially
                    ("Chain selection"; sketch-curve chains are expanded by the dialog when picked)
  distance           0 < d <= 1: fraction of the path swept from the profile (default 1 = to the path end)
  distance2          0 <= d <= 1: the same for the other side when the profile sits in the middle of the path
  taper              degrees; the profile scales linearly along the path so its farthest point from the
                     path moves in / out at this angle (+ = shrinks, like the Extrude taper). Collapse = error.
  twist              degrees: total rotation of the profile about the path over the whole sweep (right-hand
                     rule about the sweep direction). Perpendicular orientation only.
  sweepType          "single" (default) | "rail" ("Path + Guide Rail")
  rail               guide rail, same forms as `path` (sketch curves or body edges, one chain). The rail sets
                     the profile's turn about the path (it always points from the path to the rail) and with
                     profileScaling "scale" (default) the profile scales with the path-rail distance,
                     "stretch" it scales only towards the rail, "none" keeps its size.

Where the profile sits:
  * its plane contains a path end, or the path crosses the profile itself: the sweep follows the whole
    path from there (a profile in the middle of the path is swept both ways); an offset is kept.
  * otherwise (the profile is away from the path) the path is moved so that its end that best faces the
    profile starts at the profile centre - the body starts at the profile.
A profile plane parallel to the path at that point is an error. A self-intersecting result is a warning that
names the tightest bend radius.
"""
from __future__ import annotations

import math

import cadquery as cq
import numpy as np
from OCP.BRepAdaptor import BRepAdaptor_Curve
from OCP.BRepBuilderAPI import (BRepBuilderAPI_GTransform, BRepBuilderAPI_MakeEdge, BRepBuilderAPI_MakeVertex,
                                BRepBuilderAPI_TransitionMode)
from OCP.BRepFill import BRepFill_TypeOfContact
from OCP.BRepLProp import BRepLProp_CLProps
from OCP.BRepOffsetAPI import BRepOffsetAPI_MakePipeShell
from OCP.GCPnts import GCPnts_AbscissaPoint
from OCP.GeomAbs import GeomAbs_Circle, GeomAbs_Line
from OCP.Law import Law_Interpol, Law_Linear
from OCP.TColgp import TColgp_Array1OfPnt2d
from OCP.TopAbs import TopAbs_EDGE, TopAbs_REVERSED, TopAbs_VERTEX
from OCP.TopExp import TopExp
from OCP.TopLoc import TopLoc_Location
from OCP.TopTools import TopTools_IndexedDataMapOfShapeListOfShape
from OCP.gp import gp_Ax2, gp_Dir, gp_GTrsf, gp_Mat, gp_Pnt, gp_Pnt2d, gp_XYZ

from ..sketchgeo import sketch_edges
from ..core import naming
from ..core.ops import _fuse_all, _solids, _validate_result, apply_operation, self_intersects
from ..core.profiles import _faces_from_profiles
from ..core.refs import resolve_edges, resolve_faces
from ..core.state import FeatureError
from ..tessellate import face_info

_TRANSITIONS = {
    "right": BRepBuilderAPI_TransitionMode.BRepBuilderAPI_RightCorner,
    "round": BRepBuilderAPI_TransitionMode.BRepBuilderAPI_RoundCorner,
    "transformed": BRepBuilderAPI_TransitionMode.BRepBuilderAPI_Transformed,
}
_PARALLEL_DOT = 0.05      # |tangent . profile normal| below this = profile plane (nearly) parallel to the path


def _fmt_pt(p):
    return "(" + ", ".join(f"{v:.2f}".rstrip("0").rstrip(".") for v in (p.x, p.y, p.z)) + ")"


# --------------------------------------------------------------------------- profiles

def _profiles(state, f):
    """[(face, unit plane normal cq.Vector)] from sketch regions and / or planar body faces."""
    out = []
    has_faces = bool(f.get("faces") and (f["faces"].get("items") or f["faces"].get("selector")))
    prof = f.get("profiles", "auto")
    if f.get("sketch") and prof != "none" and (isinstance(prof, list) or not has_faces):
        faces, plane = _faces_from_profiles(state, f["sketch"], prof)
        out += [(fc, cq.Vector(*plane.normal).normalized()) for fc in faces]
    if has_faces:
        for _bid, fl in resolve_faces(state, f["faces"]).items():
            for fc in fl:
                if fc.geomType() != "PLANE":
                    raise FeatureError("Only flat body faces can be swept")
                out.append((fc, cq.Vector(*face_info(fc.wrapped)["n"]).normalized()))
    if not out:
        raise FeatureError("Select a profile (a sketch region or a flat body face) to sweep")
    return out


# --------------------------------------------------------------------------- path

def _path_edges(state, f):
    return _curve_edges(state, f.get("path"), "path", bool(f.get("chain")))


def _curve_edges(state, path, what="path", chain=False):
    """Edges of a path / rail selection: {"sketch", "entities"} or {"edges": {"items"}}."""
    noun = "a path for the sweep" if what == "path" else "a guide rail"
    if not isinstance(path, dict) or not (path.get("sketch") or path.get("edges")):
        raise FeatureError(f"Select {noun} (click curves of a sketch or edges of a body)")
    if path.get("edges"):
        res = resolve_edges(state, path["edges"], what)
        if chain:
            return [e for bid, lst in res.items() for e in _tangent_chain(state.body(bid)["shape"], lst)]
        return [e for lst in res.values() for e in lst]
    sk = state.sketches.get(path["sketch"])
    if sk is None:
        raise FeatureError(f"{what.capitalize()} sketch '{path['sketch']}' not found or failed")
    ids = path.get("entities")
    if ids is not None and not isinstance(ids, list):
        raise FeatureError(f"Bad {what} selection")
    if ids is not None and not ids:
        raise FeatureError(f"Select {noun} (no curves picked)")
    all_edges = sketch_edges(sk["data"], sk["plane"], include_construction=ids is not None)
    if ids is None:
        edges = [e for _, e in all_edges]
    else:
        have = {eid for eid, _ in all_edges}
        missing = [i for i in ids if i not in have]
        if missing:
            raise FeatureError(f"{what.capitalize()} curve{'s' if len(missing) > 1 else ''} "
                               f"{', '.join(map(str, missing))} not found in sketch {path['sketch']}")
        edges = [e for eid, e in all_edges if eid in ids]
    if not edges:
        raise FeatureError(f"The {what} sketch has no curves")
    return edges


def _tangent_chain(shape, picked, cos_tol=0.996):
    """`picked` body edges plus every edge that continues them tangentially (stops at corners / branches)."""
    vmap = TopTools_IndexedDataMapOfShapeListOfShape()
    TopExp.MapShapesAndAncestors_s(shape.wrapped, TopAbs_VERTEX, TopAbs_EDGE, vmap)

    def tangent_at(e, p):
        t0, t1 = e.startPoint(), e.endPoint()
        u = 0.0 if (t0 - p).Length <= (t1 - p).Length else 1.0
        return e.tangentAt(u).normalized()

    def next_edges(e):
        """Per end vertex of e: the one edge there that continues e tangentially (none at corners or when
        several do, e.g. at a fillet seam)."""
        out = []
        for v in e.Vertices():
            p = cq.Vector(v.toTuple())
            te = tangent_at(e, p)
            cands = []
            for x in vmap.FindFromKey(v.wrapped):
                ex = cq.Edge(x)
                if ex.isSame(e) or any(ex.isSame(o) for o in cands):
                    continue
                if abs(te.dot(tangent_at(ex, p))) >= cos_tol:
                    cands.append(ex)
            if len(cands) == 1:
                out.append(cands[0])
        return out

    res = list(picked)
    todo = list(picked)
    while todo:
        e = todo.pop()
        for o in next_edges(e):
            if not any(o.isSame(x) for x in res):
                res.append(o)
                todo.append(o)
    return res


def _chain(edges, tol):
    """Order `edges` into one chain. Raises clear errors for gaps and branches. Returns (edges, closed)."""
    if len(edges) == 1:
        e = edges[0]
        return edges, (e.startPoint() - e.endPoint()).Length <= tol
    if any((e.startPoint() - e.endPoint()).Length <= tol for e in edges):
        raise FeatureError("The path mixes a closed curve with other curves – a path must be one chain")
    nodes = []

    def node(p):
        for i, q in enumerate(nodes):
            if (p - q).Length <= tol:
                return i
        nodes.append(p)
        return len(nodes) - 1

    ends = [(node(e.startPoint()), node(e.endPoint())) for e in edges]
    deg = [0] * len(nodes)
    for a, b in ends:
        deg[a] += 1
        deg[b] += 1
    for i, d in enumerate(deg):
        if d > 2:
            raise FeatureError(f"The path branches at {_fmt_pt(nodes[i])} – pick one chain of curves")
    parent = list(range(len(nodes)))

    def find(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    for a, b in ends:
        parent[find(a)] = find(b)
    if len({find(a) for a, _ in ends}) > 1:
        free = [i for i, d in enumerate(deg) if d == 1]
        best = None
        for i in free:
            for j in free:
                if find(i) != find(j):
                    g = (nodes[i] - nodes[j]).Length
                    if best is None or g < best[0]:
                        best = (g, nodes[i])
        where = f" – gap of {best[0]:.3g} mm near {_fmt_pt(best[1])}" if best else ""
        raise FeatureError(f"The path curves are not connected{where}. Pick curves that join end to end")
    closed = all(d == 2 for d in deg)
    start = 0 if closed else next(i for i, d in enumerate(deg) if d == 1)
    used, order, cur = set(), [], start
    while len(order) < len(edges):
        k = next((k for k, (a, b) in enumerate(ends) if k not in used and cur in (a, b)), None)
        if k is None:
            break
        used.add(k)
        a, b = ends[k]
        order.append(edges[k] if a == cur else _reversed(edges[k]))
        cur = b if a == cur else a
    return order, closed


def _reversed(e):
    return cq.Edge(e.wrapped.Reversed())


def _wire(edges):
    try:
        return cq.Wire.assembleEdges(edges)
    except Exception:  # noqa: BLE001
        raise FeatureError("Could not join the path curves into one wire – check for tiny gaps or overlaps") from None


def _plane_crossings(edges, c, n, tol):
    """Points where the path meets the plane (c, n)."""
    pts = []
    for e in edges:
        m = 2 if e.geomType() == "LINE" else 64
        prev = None
        for k in range(m + 1):
            t = k / m
            p = e.positionAt(t)
            d = (p - c).dot(n)
            if abs(d) <= tol:
                pts.append(p)
            elif prev is not None and prev[1] * d < 0 and abs(prev[1]) > tol:
                lo, hi, dlo = prev[0], t, prev[1]
                for _ in range(50):
                    mid = 0.5 * (lo + hi)
                    dm = (e.positionAt(mid) - c).dot(n)
                    if dm * dlo > 0:
                        lo, dlo = mid, dm
                    else:
                        hi = mid
                pts.append(e.positionAt(0.5 * (lo + hi)))
            prev = (t, d)
    return pts


def _tangent_at(edges, p):
    """Unit path tangent at the path point nearest p."""
    best = None
    for e in edges:
        for k in range(65):
            t = k / 64
            d = (e.positionAt(t) - p).Length
            if best is None or d < best[0]:
                best = (d, e, t)
    _, e, t = best
    return e.tangentAt(t).normalized()


def _min_bend_radius(edges):
    rmin = math.inf
    for e in edges:
        c = BRepAdaptor_Curve(e.wrapped)
        if c.GetType() == GeomAbs_Line:
            continue
        if c.GetType() == GeomAbs_Circle:
            rmin = min(rmin, c.Circle().Radius())
            continue
        props = BRepLProp_CLProps(c, 2, 1e-7)
        u0, u1 = c.FirstParameter(), c.LastParameter()
        for k in range(65):
            props.SetParameter(u0 + (u1 - u0) * k / 64)
            try:
                if props.IsTangentDefined():
                    cur = props.Curvature()
                    if cur > 1e-12:
                        rmin = min(rmin, 1.0 / cur)
            except Exception:  # noqa: BLE001
                pass
    return rmin


def _straight(edges):
    """True for a path of collinear lines: a sweep along it cannot run into itself (skips the slow check)."""
    if any(e.geomType() != "LINE" for e in edges):
        return False
    d = (edges[0].endPoint() - edges[0].startPoint()).normalized()
    p0 = edges[0].startPoint()
    for e in edges:
        for p in (e.startPoint(), e.endPoint()):
            v = p - p0
            if (v - d * v.dot(d)).Length > 1e-6 * max(1.0, v.Length):
                return False
    return True


def _may_self_intersect(edges, closed, reach):
    """Cheap pre-test for the slow self-intersection probe: the profile reaches past the tightest bend,
    past half of an edge at a sharp corner, or to a non-neighbouring part of the path."""
    if _straight(edges):
        return False
    if reach >= 0.9 * _min_bend_radius(edges):
        return True
    n = len(edges)
    lens = [_elen(e) for e in edges]
    for i in range(n - 1 + (1 if closed and n > 1 else 0)):
        a, b = edges[i], edges[(i + 1) % n]
        p = a.endPoint()          # cq tangents ignore edge orientation: compare directions only
        ta = a.tangentAt(1 if (a.positionAt(1) - p).Length < (a.positionAt(0) - p).Length else 0)
        tb = b.tangentAt(0 if (b.positionAt(0) - p).Length < (b.positionAt(1) - p).Length else 1)
        if abs(ta.normalized().dot(tb.normalized())) < 0.999 and reach > 0.5 * min(lens[i], lens[(i + 1) % n]):
            return True
    for i in range(n):
        for j in range(i + 2, n):
            if closed and i == 0 and j == n - 1:
                continue
            if edges[i].distance(edges[j]) < 2.05 * reach:
                return True
    return False


# --------------------------------------------------------------------------- sweep

def _pipe(spine, wire, location, mode, transition):
    b = BRepOffsetAPI_MakePipeShell(spine.wrapped)
    if mode == "frenet":
        b.SetMode(True)
    elif isinstance(mode, tuple):           # parallel: fixed trihedron, the profile is only translated
        o, n = mode
        b.SetMode(gp_Ax2(gp_Pnt(o.x, o.y, o.z), gp_Dir(n.x, n.y, n.z)))
    else:
        b.SetMode(False)                     # corrected Frenet: the profile turns with the path
    b.SetTransitionMode(_TRANSITIONS[transition])
    v = BRepBuilderAPI_MakeVertex(gp_Pnt(location.x, location.y, location.z)).Vertex()
    b.Add(wire.wrapped, v, False, False)
    b.Build()
    if not b.IsDone():
        raise RuntimeError("pipe shell not done")
    b.MakeSolid()
    return cq.Shape.cast(b.Shape())


def _sweep_face(face, spine, location, mode, transition):
    outer = _pipe(spine, face.outerWire(), location, mode, transition)
    if not _solids(outer):
        raise RuntimeError("no solid")
    inner = [_pipe(spine, w, location, mode, transition) for w in face.innerWires()]
    return outer.cut(*inner) if inner else outer


def _place(face, n, edges, closed, tol):
    """(spine edges, location point, unit path tangent there, path shift or None) for one profile face."""
    c = face.Center()
    p0, p1 = edges[0].startPoint(), edges[-1].endPoint()
    cands = []
    if not closed:
        cands = [p for p in (p0, p1) if abs((p - c).dot(n)) <= tol]
    if not cands:
        cands = [p for p in _plane_crossings(edges, c, n, tol)
                 if face.distance(cq.Vertex.makeVertex(p.x, p.y, p.z)) <= tol]
    if cands:
        loc = min(cands, key=lambda p: (p - c).Length)
        return edges, loc, _tangent_at(edges, loc), None
    if closed:
        raise FeatureError("The profile does not touch the closed path – sketch the profile where the path "
                           "crosses its plane")
    # away from the path: move the path end that faces the profile best onto the profile centre
    t0 = edges[0].tangentAt(0).normalized()
    t1 = edges[-1].tangentAt(1).normalized()
    s0 = (round(abs(t0.dot(n)), 6), -(p0 - c).Length)
    s1 = (round(abs(t1.dot(n)), 6), -(p1 - c).Length)
    end, t = (p0, t0) if s0 >= s1 else (p1, t1)
    shift = c - end
    return [e.translate(shift) for e in edges], c, t, shift


# --------------------------------------------------------------------------- arc length along a chain

def _adaptor(e):
    return BRepAdaptor_Curve(e.wrapped)


def _elen(e):
    ad = _adaptor(e)
    return GCPnts_AbscissaPoint.Length_s(ad, ad.FirstParameter(), ad.LastParameter())


def _edge_param(e, s, L=None):
    """Curve parameter at arc length s measured along the edge in the chain direction."""
    ad = _adaptor(e)
    u0, u1 = ad.FirstParameter(), ad.LastParameter()
    L = GCPnts_AbscissaPoint.Length_s(ad, u0, u1) if L is None else L
    if e.wrapped.Orientation() == TopAbs_REVERSED:
        s = L - s
    s = min(max(s, 0.0), L)
    if s <= 1e-12:
        return u0
    if s >= L - 1e-12:
        return u1
    return GCPnts_AbscissaPoint(ad, s, u0).Parameter()


def _edge_point(e, s, L=None):
    ad = _adaptor(e)
    p = ad.Value(_edge_param(e, s, L))
    return cq.Vector(p.X(), p.Y(), p.Z())


def _sub_edge(e, sa, sb, L):
    """The piece of edge `e` between chain arc lengths sa < sb, in the chain direction."""
    if sa <= 1e-9 and sb >= L - 1e-9:
        return e
    ua, ub = _edge_param(e, sa, L), _edge_param(e, sb, L)
    ad = _adaptor(e)
    ne = BRepBuilderAPI_MakeEdge(ad.Curve().Curve(), min(ua, ub), max(ua, ub)).Edge()
    ne = ne.Moved(TopLoc_Location(ad.Trsf()))
    if e.wrapped.Orientation() == TopAbs_REVERSED:
        ne = ne.Reversed()
    return cq.Edge(ne)


class _Chain:
    """An ordered edge chain with arc-length helpers."""

    def __init__(self, edges):
        self.edges = edges
        self.lens = [_elen(e) for e in edges]
        self.length = sum(self.lens)

    def _locate(self, s):
        acc = 0.0
        for e, L in zip(self.edges, self.lens):
            if s <= acc + L + 1e-12:
                return e, L, s - acc
            acc += L
        return self.edges[-1], self.lens[-1], self.lens[-1]

    def point(self, s):
        e, L, t = self._locate(min(max(s, 0.0), self.length))
        return _edge_point(e, t, L)

    def tangent(self, s):
        h = max(1e-6, 1e-5 * self.length)
        a, b = max(0.0, s - h), min(self.length, s + h)
        if b - a < 1e-12:
            return cq.Vector(0, 0, 1)
        # one-sided at chain ends / corners: stay on the side of s that has length
        if s <= h:
            a, b = 0.0, 2 * h
        elif s >= self.length - h:
            a, b = self.length - 2 * h, self.length
        return (self.point(b) - self.point(a)).normalized()

    def arc_at(self, p):
        """Arc length of the chain point nearest p."""
        best, acc = None, 0.0
        for e, L in zip(self.edges, self.lens):
            m = 2 if e.geomType() == "LINE" else 48
            ss = [L * k / m for k in range(m + 1)]
            ds = [(_edge_point(e, x, L) - p).Length for x in ss]
            k = min(range(len(ds)), key=ds.__getitem__)
            lo, hi = ss[max(0, k - 1)], ss[min(m, k + 1)]
            for _ in range(60):                     # golden-section refinement
                g = 0.381966
                x1, x2 = lo + g * (hi - lo), hi - g * (hi - lo)
                if (_edge_point(e, x1, L) - p).Length < (_edge_point(e, x2, L) - p).Length:
                    hi = x2
                else:
                    lo = x1
            x = 0.5 * (lo + hi)
            d = (_edge_point(e, x, L) - p).Length
            if best is None or d < best[0]:
                best = (d, acc + x)
            acc += L
        return best[1]

    def sub(self, sa, sb):
        out, acc = [], 0.0
        for e, L in zip(self.edges, self.lens):
            a, b = max(sa - acc, 0.0), min(sb - acc, L)
            if b - a > 1e-7:
                out.append(_sub_edge(e, a, b, L))
            acc += L
        return out


def _reverse_chain(edges):
    return [_reversed(e) for e in reversed(edges)]


def _sides(sp_edges, closed, loc, n):
    """The path pieces that start at the profile: [(edges from loc outward, length)], side 1 first.
    Side 1 is the one the profile faces (its start tangent agrees with the profile normal)."""
    ch = _Chain(sp_edges)
    eps = max(1e-6, 1e-7 * ch.length)
    s0 = ch.arc_at(loc)
    if closed:
        edges = ch.sub(s0, ch.length) + ch.sub(0.0, s0)
        fwd = _Chain(edges)
        if fwd.tangent(0.0).dot(n) < 0:
            edges = _reverse_chain(edges)
        return [(edges, ch.length)], ch
    out = []
    if ch.length - s0 > eps:
        out.append((ch.sub(s0, ch.length), ch.length - s0))
    if s0 > eps:
        out.append((_reverse_chain(ch.sub(0.0, s0)), s0))
    if len(out) == 2 and _Chain(out[1][0]).tangent(0.0).dot(n) > _Chain(out[0][0]).tangent(0.0).dot(n):
        out.reverse()
    return out, ch


# --------------------------------------------------------------------------- frames / laws

def _any_perp(t):
    a = cq.Vector(1, 0, 0) if abs(t.x) < 0.9 else cq.Vector(0, 1, 0)
    return (a - t * a.dot(t)).normalized()


def _rmf(ch, K, n0=None):
    """Rotation-minimising frames (double reflection) at K+1 equal arc-length stations: [(P, T, N)]."""
    out = []
    P = [ch.point(ch.length * k / K) for k in range(K + 1)]
    T = [ch.tangent(ch.length * k / K) for k in range(K + 1)]
    r = n0 if n0 is not None else _any_perp(T[0])
    r = (r - T[0] * r.dot(T[0])).normalized()
    out.append((P[0], T[0], r))
    for i in range(1, K + 1):
        v1 = P[i] - P[i - 1]
        c1 = v1.dot(v1)
        if c1 > 1e-18:
            rl = r - v1 * (2.0 / c1 * v1.dot(r))
            tl = T[i - 1] - v1 * (2.0 / c1 * v1.dot(T[i - 1]))
        else:
            rl, tl = r, T[i - 1]
        v2 = T[i] - tl
        c2 = v2.dot(v2)
        r = rl - v2 * (2.0 / c2 * v2.dot(rl)) if c2 > 1e-18 else rl
        r = r - T[i] * r.dot(T[i])
        r = r.normalized() if r.Length > 1e-12 else _any_perp(T[i])
        out.append((P[i], T[i], r))
    return out


def _twist_aux(ch, R, phi_end):
    """Auxiliary spine for a twist: a curve circling the path at distance R, turning phi_end (radians) about it."""
    K = max(16, min(120, int(8 * max(1.0, abs(phi_end) / (0.5 * math.pi)) * len(ch.edges))))
    pts = []
    for k, (P, T, N) in enumerate(_rmf(ch, K)):
        phi = phi_end * k / K
        B = T.cross(N)
        pts.append(P + (N * math.cos(phi) + B * math.sin(phi)) * R)
    return cq.Wire.assembleEdges([cq.Edge.makeSpline(pts)])


def _law(values):
    """Law over the whole spine through (u in [0, 1], value) pairs."""
    if len(values) == 2:
        law = Law_Linear()
        law.Set(values[0][0], values[0][1], values[1][0], values[1][1])
        return law
    arr = TColgp_Array1OfPnt2d(1, len(values))
    for i, (u, v) in enumerate(values):
        arr.SetValue(i + 1, gp_Pnt2d(u, v))
    law = Law_Interpol()
    law.Set(arr, False)
    return law


def _rail_hits(ch, rail, K):
    """[(u, P, T, Q)] at K+1 stations: Q = where the plane normal to the path at P meets the rail."""
    m = 400
    xs = np.linspace(0.0, rail.length, m + 1)
    rp = np.array([rail.point(x).toTuple() for x in xs])
    out = []
    for k in range(K + 1):
        s = ch.length * k / K
        P, T = ch.point(s), ch.tangent(s)
        pa, ta = np.array(P.toTuple()), np.array(T.toTuple())
        d = (rp - pa) @ ta
        best = None
        hits = np.nonzero((d[:-1] * d[1:] <= 0) & ~((d[:-1] == 0) & (d[1:] == 0)))[0]
        for j in hits:
            lo, hi = xs[j], xs[j + 1]
            x = lo + (d[j] / (d[j] - d[j + 1]) if d[j] != d[j + 1] else 0.0) * (hi - lo)
            for _ in range(8):                        # secant refinement on the real rail
                fx = (rail.point(x) - P).dot(T)
                if abs(fx) < 1e-9:
                    break
                h = 1e-4 * max(1.0, hi - lo)
                sl = ((rail.point(min(rail.length, x + h)) - P).dot(T) - fx) / h
                if abs(sl) < 1e-12:
                    break
                x = min(max(x - fx / sl, lo), hi)
            q = rail.point(x)
            if best is None or (q - P).Length < (best - P).Length:
                best = q
        if best is None:
            raise FeatureError("The guide rail does not run along the whole path – every plane across the path "
                               "must meet the rail (make the rail as long as the swept part of the path)")
        out.append((k / K, P, T, best))
    return out


def _stretch_sections(wire, rail_hits, sx):
    """Copies of `wire` at the rail stations, scaled by sx[k] towards the rail only (Stretch)."""
    _u, P0, T0, Q0 = rail_hits[0]
    N0 = (Q0 - P0 - T0 * (Q0 - P0).dot(T0)).normalized()
    B0 = T0.cross(N0)
    out = []
    for (_u, P, T, Q), s in zip(rail_hits, sx):
        N = (Q - P - T * (Q - P).dot(T)).normalized()
        B = T.cross(N)
        # world <- (N, B, T) * diag(s, 1, 1) * (N0, B0, T0)^T, about P0 -> P
        cols = [N * s, B, T]
        m = gp_Mat()
        for i in range(3):
            for j in range(3):
                a0 = (N0, B0, T0)
                m.SetValue(i + 1, j + 1, sum(cols[k].toTuple()[i] * a0[k].toTuple()[j] for k in range(3)))
        g = gp_GTrsf()
        g.SetVectorialPart(m)
        tr = P - cq.Vector(*[sum(m.Value(i + 1, j + 1) * P0.toTuple()[j] for j in range(3)) for i in range(3)])
        g.SetTranslationPart(gp_XYZ(tr.x, tr.y, tr.z))
        out.append((cq.Wire(BRepBuilderAPI_GTransform(wire.wrapped, g, True).Shape()), P))
    return out


def _vertex(p):
    return BRepBuilderAPI_MakeVertex(gp_Pnt(p.x, p.y, p.z)).Vertex()


def _pipe_adv(spine, wire, loc, o):
    """One pipe shell of `wire` along `spine` (starting at loc) with the advanced options in `o`."""
    b = BRepOffsetAPI_MakePipeShell(spine.wrapped)
    if o.get("aux") is not None:
        b.SetMode(o["aux"].wrapped, o.get("curvilinear", True), BRepFill_TypeOfContact.BRepFill_NoContact)
    elif o.get("parallel") is not None:
        po, pn = o["parallel"]
        b.SetMode(gp_Ax2(gp_Pnt(po.x, po.y, po.z), gp_Dir(pn.x, pn.y, pn.z)))
    else:
        b.SetMode(bool(o.get("frenet")))
    b.SetTransitionMode(_TRANSITIONS[o["transition"]])
    if o.get("stretch"):
        for w, p in _stretch_sections(wire, o["stretch"][0], o["stretch"][1]):
            b.Add(w.wrapped, _vertex(p), False, False)
    elif o.get("law") is not None:
        b.SetLaw(wire.wrapped, o["law"], _vertex(loc), False, False)
    else:
        b.Add(wire.wrapped, _vertex(loc), False, False)
    b.Build()
    if not b.IsDone():
        raise RuntimeError("pipe shell not done")
    b.MakeSolid()
    return cq.Shape.cast(b.Shape())


def _sweep_face_adv(face, spine, loc, o):
    outer = _pipe_adv(spine, face.outerWire(), loc, o)
    if not _solids(outer):
        raise RuntimeError("no solid")
    inner = [_pipe_adv(spine, w, loc, o) for w in face.innerWires()]
    return outer.cut(*inner) if inner else outer


def _reach(face, loc, n=32):
    """Largest distance from loc to the profile's outer boundary (sampled per edge)."""
    best = 0.0
    for e in face.outerWire().Edges():
        ad = _adaptor(e)
        u0, u1 = ad.FirstParameter(), ad.LastParameter()
        m = 1 if e.geomType() == "LINE" else n
        for k in range(m + 1):
            p = ad.Value(u0 + (u1 - u0) * k / m)
            best = max(best, (cq.Vector(p.X(), p.Y(), p.Z()) - loc).Length)
    return best


def _fraction(ctx, f, key, lo_open):
    v = ctx.ev(f.get(key), 1)
    name = "Distance" if key == "distance" else "Distance 2"
    if not math.isfinite(v) or v > 1 + 1e-9 or (v <= 0 if lo_open else v < 0):
        raise FeatureError(f"{name} must be {'greater than 0' if lo_open else 'between 0'} and at most 1 "
                           "(a fraction of the path)")
    return min(v, 1.0)


def _sweep_advanced(state, f, face, n, sides, opts):
    """Sweep `face` along each side with distance / taper / twist / rail options. Returns the fused solid."""
    d1, d2 = opts["distance"], opts["distance2"]
    use = [(edges, L, d) for (edges, L), d in zip(sides, (d1, d2)) if d > 0]
    if not use:
        raise FeatureError("Distance is zero – nothing to sweep")
    total = sum(L * d for _e, L, d in use)
    reach = _reach(face, opts["loc"])
    solids = []
    for k, (edges, L, d) in enumerate(use):
        ch = _Chain(edges)
        if d < 1:
            ch = _Chain(ch.sub(0.0, L * d))
        Ls = ch.length
        spine = _wire(ch.edges)
        o = {"transition": opts["transition"], "frenet": opts["frenet"]}
        if opts["orientation"] == "parallel":
            o["parallel"] = (opts["loc"], n)
        if opts["rail"] is not None:
            K = 24
            hits = _rail_hits(ch, opts["rail"], K)
            r0 = (hits[0][3] - hits[0][1]).Length
            if r0 < 1e-6 * max(1.0, Ls):
                raise FeatureError("The guide rail touches the path at the profile – the rail must run beside the "
                                   "path, away from it")
            o.pop("parallel", None)
            o["aux"], o["curvilinear"] = opts["rail"].wire, False
            ratios = [(q - p).Length / r0 for _u, p, _t, q in hits]
            if min(ratios) < 1e-3:
                raise FeatureError("The guide rail meets the path – the profile would shrink to nothing there")
            if opts["scaling"] == "scale":
                o["law"] = _law([(u, r) for (u, *_x), r in zip(hits, ratios)])
            elif opts["scaling"] == "stretch":
                o["stretch"] = (hits, ratios)
        else:
            if opts["taper"]:
                if reach < 1e-9:
                    raise FeatureError("Cannot taper a profile of zero size")
                end = 1.0 - Ls * math.tan(math.radians(opts["taper"])) / reach
                if end <= 1e-3:
                    at = reach / math.tan(math.radians(opts["taper"]))
                    raise FeatureError(f"Taper angle too large: the profile collapses {at:.3g} mm along the path "
                                       f"(the sweep is {Ls:.3g} mm long)")
                o["law"] = _law([(0.0, 1.0), (1.0, end)])
            if opts["twist"] and opts["orientation"] != "parallel":
                o["aux"] = _twist_aux(ch, max(2.0 * reach, 1.0), math.radians(opts["twist"]) * Ls / total)
        try:
            s = _sweep_face_adv(face, spine, opts["loc"], o)
        except FeatureError:
            raise
        except Exception:  # noqa: BLE001
            what = "with this guide rail" if opts["rail"] is not None else "with this twist / taper"
            raise FeatureError(f"Sweep failed – the geometry kernel could not sweep this profile {what} "
                               "(try a smoother path or smaller values)") from None
        if not _solids(s) or abs(s.Volume()) <= 1e-9:
            raise FeatureError("Sweep produced no volume – check that the profile plane crosses the path")
        solids.append(s)
    return solids[0] if len(solids) == 1 else _fuse_all(solids)


def _handle_frame(sides, opts):
    """Distance drag handles: per side the point / tangent where the sweep currently ends."""
    def rnd(v):
        return [round(x, 6) for x in (v.x, v.y, v.z)]
    out = []
    for k, ((edges, L), key) in enumerate(zip(sides, ("distance", "distance2"))):
        d = opts[key]
        ch = _Chain(edges)
        s = L * d
        out.append({"key": key, "point": rnd(ch.point(s)), "dir": rnd(ch.tangent(s)), "length": round(L, 6),
                    "value": d})
    return {"kind": "sweep", "sides": out}


class _Rail:
    def __init__(self, edges, closed):
        self.chain = _Chain(edges)
        self.length = self.chain.length
        self.wire = _wire(edges)
        self.closed = closed

    def point(self, s):
        return self.chain.point(s)


def _options(state, ctx, f, size):
    orientation = f.get("orientation") or "perpendicular"
    if orientation not in ("perpendicular", "parallel"):
        raise FeatureError(f"Unknown sweep orientation '{orientation}' (use perpendicular or parallel)")
    transition = f.get("transition") or "right"
    if transition not in _TRANSITIONS:
        raise FeatureError(f"Unknown corner transition '{transition}' (use right, round or transformed)")
    stype = f.get("sweepType") or ("rail" if f.get("rail") and f.get("sweepType") is None else "single")
    if stype not in ("single", "rail"):
        raise FeatureError(f"Unknown sweep type '{stype}' (use single or rail)")
    taper = ctx.ev(f.get("taper"), 0)
    twist = ctx.ev(f.get("twist"), 0)
    if not (math.isfinite(taper) and abs(taper) < 89):
        raise FeatureError("Taper angle must be between -89° and 89°")
    if not math.isfinite(twist):
        raise FeatureError("Bad twist angle")
    o = {"orientation": orientation, "transition": transition, "frenet": bool(f.get("frenet")),
         "distance": _fraction(ctx, f, "distance", True), "distance2": _fraction(ctx, f, "distance2", False),
         "taper": taper, "twist": twist, "rail": None, "scaling": "scale"}
    if stype == "rail":
        scaling = f.get("profileScaling") or "scale"
        if scaling not in ("scale", "stretch", "none"):
            raise FeatureError(f"Unknown profile scaling '{scaling}' (use scale, stretch or none)")
        o["scaling"] = scaling
        redges = _curve_edges(state, f.get("rail"), "rail", bool(f.get("chain")))
        redges, rclosed = _chain(redges, max(1e-3, 1e-6 * size))
        o["rail"] = _Rail(redges, rclosed)
        if taper or twist:
            state.warnings.append("Sweep: taper and twist are not used with a guide rail – the rail sets the "
                                  "profile's size and turn")
            o["taper"] = o["twist"] = 0.0
    elif twist and orientation == "parallel":
        state.warnings.append("Sweep: twist needs Perpendicular orientation – it is ignored for Parallel")
        o["twist"] = 0.0
    return o


def f_sweep(state, ctx, f):
    profs = _profiles(state, f)
    edges = _path_edges(state, f)
    size = max([fc.BoundingBox().DiagonalLength for fc, _ in profs] +
               [e.BoundingBox().DiagonalLength for e in edges])
    tol = max(1e-4, 1e-6 * size)
    edges, closed = _chain(edges, max(1e-3, 1e-6 * size))
    opts = _options(state, ctx, f, size)
    transition = opts["transition"]
    solids, reach, frame, shifted = [], 0.0, None, None
    for face, n in profs:
        sp_edges, loc, tan, shift = _place(face, n, edges, closed, tol)
        if abs(tan.dot(n)) < _PARALLEL_DOT:
            raise FeatureError("The profile plane is parallel to the path – sketch the profile on a plane "
                               "across the path (perpendicular to it where they meet)")
        if shift is not None and (shifted is None or shift.Length > shifted.Length):
            shifted = shift
        sides, _ch = _sides(sp_edges, closed, loc, n)
        if frame is None:
            frame = _handle_frame(sides, opts)
        mid = len(sides) == 2
        advanced = (opts["distance"] < 1 or (mid and opts["distance2"] < 1) or opts["taper"] or opts["twist"]
                    or opts["rail"] is not None)
        if advanced:
            opts["loc"] = loc
            s = _sweep_advanced(state, f, face, n, sides, opts)
        else:
            spine = _wire(sp_edges)
            if opts["orientation"] == "parallel":
                mode = (loc, n)
            else:
                mode = "frenet" if opts["frenet"] else "corrected"
            try:
                s = _sweep_face(face, spine, loc, mode, transition)
            except Exception:  # noqa: BLE001
                raise FeatureError("Sweep failed – the geometry kernel could not sweep this profile (check that "
                                   "it is across the path and smaller than the tightest bend)") from None
        if not _solids(s) or abs(s.Volume()) <= 1e-9:
            raise FeatureError("Sweep produced no volume – check that the profile plane crosses the path")
        try:
            s = _validate_result(s, "Sweep", state.warnings)
        except FeatureError:
            if transition == "transformed":
                raise FeatureError("Sweep: 'Transformed' corners cannot follow the sharp corners of this path – "
                                   "use Right or Round corners") from None
            raise
        reach = max(reach, _reach(face, loc))
        solids.append(s)
    if shifted is not None:
        state.warnings.append(f"Sweep: the profile is not on the path – the path was moved {shifted.Length:.3g} mm "
                              "to start at the profile (sketch the profile where the path starts to sweep "
                              "along the path itself)")
    tool = _fuse_all(solids)
    if _may_self_intersect(edges, closed, reach) and self_intersects(tool):
        rmin = _min_bend_radius(edges)
        if math.isfinite(rmin) and reach > rmin * (1 - 1e-6):
            state.warnings.append(f"Sweep: the result intersects itself – the profile reaches {reach:.3g} mm from "
                                  f"the path but the tightest bend has radius {rmin:.3g} mm")
        else:
            state.warnings.append("Sweep: the result intersects itself – check the profile size, the path "
                                  "corners and the orientation")
    op = f.get("operation") or "new"
    c0, n0 = profs[0][0].Center(), profs[0][1]
    naming.tag_profile_tool(state, f["id"], tool, [f.get("sketch")] if f.get("sketch") else [],
                            [fc for fc, _n in profs], start=((c0.x, c0.y, c0.z), (n0.x, n0.y, n0.z)))
    state.tools[f["id"]] = {"shape": tool, "op": op, "targets": f.get("targets"), "handles": frame}
    apply_operation(state, tool, op, f.get("targets"), f["id"])


HANDLERS = {"sweep": f_sweep}
