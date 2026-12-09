"""Loft command.

Sections (`sections`, in loft order), each one of
  {"sketch": id, "profiles": "auto" | [samples]}   sketch profiles (several per section allowed)
  {"faces": {"items": [...]}}                      planar body faces
  {"point": {"sketch": id, "id": pointId}}         a sketch point - only as the first or last section
  {"point": [x, y, z]}                             a fixed point (origin, typed) - first or last section only
Every section must give the same number of profiles; profiles are paired by order (explicit lists) or by
position (auto). Each profile chain is lofted with BRepOffsetAPI_ThruSections (CheckCompatibility on, so wires
with a different vertex count / start vertex are re-aligned instead of twisting); inner loops (holes) are lofted
the same way and cut out.

End conditions (set on the first / last profile; `startCondition` / `endCondition`):
  free         nothing imposed (default for profiles and faces)
  direction    sketch profiles: the loft leaves the profile at `startAngle` / `endAngle` (takeoff angle, deg,
               0 = square to the sketch plane, + = flares outward) with influence `startWeight` / `endWeight`
               (takeoff weight, default 1)
  tangent      body faces: G1 - the loft continues the body's side faces (their draft is kept)
  smooth       body faces: G2 - as tangent, held over a longer stretch
  sharp        points: the loft runs straight into the point (cone-like tip; default for points)
  pointTangent points: the surface is tangent at the point - a dome (weight = fullness, default 1)
Direction / tangent / smooth are approximated by inserting take-off sections next to the end section (moved
0.25 x weight x the span to the next section along the takeoff direction, i.e. the normal tilted by the angle /
draft; smooth inserts two); point tangent inserts a quarter-ellipse of scaled copies of the
neighbouring profile. A condition that does not fit the end section's kind is ignored with a warning.

`closed: true` loops the last section back to the first (needs >= 3 profile sections, no points; end
conditions are ignored); the loop is smooth (periodic interpolation) unless ruled.

Guides (`guide`: "none" | "rails" | "centerline"):
  rails        `rails: [curve spec, ...]` - every rail must touch every section (none listed = plain loft).
               Intermediate sections of the plain loft are re-shaped so that they pass through the rails (one rail: stretched from the opposite
               side towards it, two: stretched along the line between them, three or more: affine fit), then the
               loft is rebuilt through them.
  centerline   `centerline: curve spec` - one curve; the sections need not touch it. The loft is a
               multi-section sweep (BRepOffsetAPI_MakePipeShell) along it, trimmed to the first / last section.
Curve specs: {"sketch": id, "entities": [ids] | null} (null = every non-construction curve) or
{"edges": {"items": [...]}} (body edges). Rails / centerline need one profile per section.
"""
from __future__ import annotations

import math

import cadquery as cq
import numpy as np
from OCP.BRep import BRep_Tool
from OCP.BRepAlgoAPI import BRepAlgoAPI_Section
from OCP.BRepBuilderAPI import (BRepBuilderAPI_GTransform, BRepBuilderAPI_MakeEdge, BRepBuilderAPI_MakeFace,
                                BRepBuilderAPI_MakeSolid, BRepBuilderAPI_Sewing)
from OCP.BRepExtrema import BRepExtrema_DistShapeShape
from OCP.BRepOffsetAPI import BRepOffsetAPI_MakePipeShell, BRepOffsetAPI_ThruSections
from OCP.ShapeFix import ShapeFix_Solid
from OCP.TopAbs import TopAbs_EDGE, TopAbs_FACE
from OCP.TopExp import TopExp
from OCP.TopoDS import TopoDS
from OCP.TopTools import TopTools_IndexedDataMapOfShapeListOfShape
from OCP.gp import gp_GTrsf, gp_Mat, gp_Pnt, gp_XYZ

from ..sketchgeo import sketch_edges
from ..core import naming
from ..core.ops import _fuse_all, _is_valid, _volume, apply_operation, self_intersects
from ..core.profiles import _faces_from_profiles
from ..core.refs import resolve_edges, resolve_faces
from ..core.state import FeatureError, _solids, require_selection
from ..tessellate import face_info

CONDITIONS = {
    "profile": ("free", "direction"),
    "face": ("free", "tangent", "smooth"),
    "point": ("sharp", "pointTangent"),
}
_KIND_NAME = {"profile": "a sketch profile", "face": "a body face", "point": "a point"}
_RAIL_STEPS = 5          # intermediate sections per span when lofting along rails


# --------------------------------------------------------------------------- sections

class _Sec:
    """One loft section: profile faces (kind profile / face) or a point."""

    def __init__(self, kind, faces=None, normal=None, explicit=False, point=None, bodies=None):
        self.kind = kind
        self.faces = faces or []
        self.normal = normal
        self.explicit = explicit
        self.point = point
        self.bodies = bodies or []      # body shape per face (face sections)

    def center(self):
        if self.kind == "point":
            return self.point
        return sum((fc.Center() for fc in self.faces), cq.Vector()) * (1.0 / len(self.faces))


def _point_of(state, ctx, k, spec):
    if isinstance(spec, dict):
        sid, pid = spec.get("sketch"), spec.get("id")
        sk = state.sketches.get(sid)
        if sk is None:
            raise FeatureError(f"Section {k}: the point's sketch '{sid}' was not found or failed")
        pts = sk["data"].get("points") or {}
        if pid not in pts:
            raise FeatureError(f"Section {k}: point '{pid}' not found in sketch {sid}")
        return sk["plane"].to3d(*pts[pid])
    if isinstance(spec, (list, tuple)) and len(spec) == 3:
        return cq.Vector(*[float(ctx.ev(v)) for v in spec])
    raise FeatureError(f"Section {k}: bad point")


def _section(state, ctx, k, sec):
    if not isinstance(sec, dict):
        raise FeatureError(f"Section {k} is not a profile selection")
    if sec.get("point") is not None and not sec.get("sketch") and not sec.get("faces"):
        return _Sec("point", point=_point_of(state, ctx, k, sec["point"]))
    has_faces = bool(sec.get("faces") and (sec["faces"].get("items") or sec["faces"].get("selector")))
    if has_faces and not sec.get("sketch"):
        faces, bodies = [], []
        for bid, fl in resolve_faces(state, sec["faces"]).items():
            for fc in fl:
                if fc.geomType() != "PLANE":
                    raise FeatureError(f"Section {k}: only planar body faces can be loft sections")
                faces.append(fc)
                bodies.append(state.body(bid)["shape"])
        if not faces:
            raise FeatureError(f"Section {k}: the face was not found")
        n = cq.Vector(*face_info(faces[0].wrapped)["n"])
        return _Sec("face", faces, n, True, bodies=bodies)
    if not sec.get("sketch"):
        raise FeatureError(f"Section {k} has no profile – pick a sketch profile, a flat face or a sketch point")
    prof = sec.get("profiles", "auto")
    if prof in (None, "", []):
        prof = "auto"
    faces, plane = _faces_from_profiles(state, sec["sketch"], prof)
    return _Sec("profile", faces, cq.Vector(*plane.normal), isinstance(prof, list))


def _uv_key(face, normal):
    """Sort key for auto profiles: centroid in an in-plane frame of the section (u, v)."""
    c = face.Center()
    n = normal.normalized()
    ref = cq.Vector(1, 0, 0) if abs(n.x) < 0.9 else cq.Vector(0, 1, 0)
    v = n.cross(ref).normalized()
    u = v.cross(n)
    return (round(c.dot(u), 3), round(c.dot(v), 3))


def _center(x):
    if isinstance(x, cq.Vector):
        return x
    try:
        return cq.Face.makeFromWires(x).Center() if isinstance(x, cq.Wire) else x.Center()
    except Exception:  # noqa: BLE001
        return x.Center()


def _pair(prev, items):
    """Order `items` so items[i] pairs with prev[i] (greedy nearest centroid)."""
    left = list(items)
    out = []
    for p in prev:
        pc = _center(p)
        j = min(range(len(left)), key=lambda i: (_center(left[i]) - pc).Length)
        out.append(left.pop(j))
    return out


# --------------------------------------------------------------------------- vertex alignment

def _wire_normal(w):
    try:
        return cq.Face.makeFromWires(w).normalAt().normalized()
    except Exception:  # noqa: BLE001
        return None


def _rotation(a, b):
    """3x3 matrix of the smallest rotation taking unit vector a to unit vector b."""
    a, b = np.asarray(a.toTuple()), np.asarray(b.toTuple())
    v, c = np.cross(a, b), float(np.dot(a, b))
    if c < -1 + 1e-9:   # opposite: half turn about any perpendicular axis
        p = np.cross(a, [1, 0, 0] if abs(a[0]) < 0.9 else [0, 1, 0])
        p /= np.linalg.norm(p)
        return 2 * np.outer(p, p) - np.eye(3)
    K = np.array([[0, -v[2], v[1]], [v[2], 0, -v[0]], [-v[1], v[0], 0]])
    return np.eye(3) + K + K @ K / (1 + c)


def _ordered_edges(w):
    from OCP.BRepTools import BRepTools_WireExplorer
    ex = BRepTools_WireExplorer(w.wrapped)
    out = []
    while ex.More():
        out.append(cq.Edge(ex.Current()))
        ex.Next()
    return out


def _forward(e, flip=False):
    """Copy of edge e running in its wire direction (reversed again when flip) as a FORWARD edge on a
    re-parameterised curve. ThruSections pairs the edges in their stored order and orientation, so a restarted
    wire must not hold REVERSED edges (their stored order differs from the wire-explorer order)."""
    rev = (e.wrapped.Orientation() == 1) != bool(flip)
    crv = BRep_Tool.Curve_s(e.wrapped, 0.0, 1.0)
    a, b = BRep_Tool.Range_s(e.wrapped)
    if rev:
        a, b = crv.ReversedParameter(b), crv.ReversedParameter(a)
        crv = crv.Reversed()
    mk = BRepBuilderAPI_MakeEdge(crv, a, b)
    if not mk.IsDone():
        raise ValueError("edge copy failed")
    return cq.Edge(mk.Edge())


def _restart(w, k, reverse):
    """Closed wire w re-assembled to start at its k-th vertex (explorer order), optionally reversed."""
    from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeWire
    es = _ordered_edges(w)
    if reverse:
        es = list(reversed(es))
    es = es[k:] + es[:k]
    mw = BRepBuilderAPI_MakeWire()
    for e in es:
        mw.Add(_forward(e, reverse).wrapped)
    if not mw.IsDone():
        raise ValueError("wire rebuild failed")
    return cq.Wire(mw.Wire())


def _start_points(w):
    es = _ordered_edges(w)
    pts = []
    for e in es:
        p = e.startPoint() if e.wrapped.Orientation() == 0 else e.endPoint()
        pts.append(p)
    return pts


def _reseat(w, p0, p1):
    """Single-edge closed wire (circle, ellipse, closed spline) re-parameterised to start at the curve point
    nearest p0 and to run towards p1 (the mapped start / quarter point of the previous section)."""
    from OCP.GeomAPI import GeomAPI_ProjectPointOnCurve
    e = w.Edges()[0]
    crv = BRep_Tool.Curve_s(e.wrapped, 0.0, 1.0)
    if not crv.IsPeriodic():
        return w
    per = crv.Period()
    pr = GeomAPI_ProjectPointOnCurve(gp_Pnt(*p0), crv)
    if pr.NbPoints() == 0:
        return w
    u = pr.LowerDistanceParameter()
    best = None
    for rev in (False, True):
        q = crv.Value(u - per / 4 if rev else u + per / 4)
        d = float(np.linalg.norm(np.array([q.X(), q.Y(), q.Z()]) - p1))
        if best is None or d < best[0]:
            best = (d, rev)
    if best[1]:   # a reversed copy of the curve (a reversed-orientation edge crashes ThruSections' compatibility)
        u = crv.ReversedParameter(u)
        crv = crv.Reversed()
    mk = BRepBuilderAPI_MakeEdge(crv, u, u + per)
    if not mk.IsDone():
        return w
    return cq.Wire.assembleEdges([cq.Edge(mk.Edge())])


def _quarter_point(w):
    """Point a quarter of the way round a closed wire, in its own running direction."""
    e = _ordered_edges(w)[0] if len(_ordered_edges(w)) == 1 else None
    if e is None:
        return None
    crv = BRep_Tool.Curve_s(e.wrapped, 0.0, 1.0)
    a, b = BRep_Tool.Range_s(e.wrapped)
    if e.wrapped.Orientation() == 0:
        q = crv.Value(a + (b - a) / 4)
        s = crv.Value(a)
    else:
        q = crv.Value(b - (b - a) / 4)
        s = crv.Value(b)
    return np.array([s.X(), s.Y(), s.Z()]), np.array([q.X(), q.Y(), q.Z()])


def _align_wires(entries, closed=False):
    """Carry the start vertex and running direction of each section wire on to the next one through the
    rotation between their planes, so sections on turning planes (closed loops, bends) are joined vertex to
    vertex instead of twisting. Each plane normal is first oriented along the loft's travel direction there
    (previous -> next section centre), so the rotation follows the loft round the bend. Single-edge sections
    (circles, ellipses) are re-seated to start at the mapped point. Returns (entries, same edge counts)."""
    out = list(entries)
    n = len(out)
    cs = [np.asarray(_center(w).toTuple()) for w in out]
    prev = None
    same = True
    n0 = None
    for i, w in enumerate(out):
        if isinstance(w, cq.Vector):
            continue
        ne = len(_ordered_edges(w))
        n0 = ne if n0 is None else n0
        same = same and ne == n0
        nw = _wire_normal(w)
        if nw is not None:
            a = cs[(i - 1) % n] if (closed or i > 0) else cs[i]
            b = cs[(i + 1) % n] if (closed or i < n - 1) else cs[i]
            if np.linalg.norm(b - a) > 1e-9 and float(np.dot(nw.toTuple(), b - a)) < 0:
                nw = -nw
        if prev is None or nw is None or prev[1] is None or ne != len(_ordered_edges(prev[0])):
            prev = (w, nw)
            continue
        pw, pn = prev
        R = _rotation(pn, nw)
        pc, c = np.asarray(_center(pw).toTuple()), np.asarray(_center(w).toTuple())
        mapped = lambda p: c + R @ (np.asarray(p) - pc)  # noqa: E731
        if ne == 1:
            sq = _quarter_point(pw)
            if sq is not None:
                try:
                    w = _reseat(w, mapped(sq[0]), mapped(sq[1]))
                    out[i] = w
                except Exception:  # noqa: BLE001
                    pass
            prev = (w, nw)
            continue
        mp = [mapped(p.toTuple()) for p in _start_points(pw)]
        best = None
        for rev in (False, True):
            try:
                cand = _restart(w, 0, rev)
            except Exception:  # noqa: BLE001
                continue
            pts = [np.asarray(p.toTuple()) for p in _start_points(cand)]
            for k in range(len(pts)):
                err = sum(float(np.linalg.norm(pts[(k + j) % len(pts)] - mp[j])) for j in range(len(mp)))
                if best is None or err < best[0] - 1e-9:
                    best = (err, k, rev)
        if best is not None and (best[1] or best[2]):
            try:
                w = _restart(w, best[1], best[2])
                out[i] = w
            except Exception:  # noqa: BLE001
                pass
        prev = (w, nw)
    return out, same


# --------------------------------------------------------------------------- ThruSections

def _build_thru(entries, ruled, smooth, solid=True, compat=True):
    """Loft through wires (cq.Wire) and end points (cq.Vector). Returns a solid / shell or None."""
    b = BRepOffsetAPI_ThruSections(bool(solid), bool(ruled), 1e-6)
    b.CheckCompatibility(bool(compat))
    if smooth:
        b.SetSmoothing(True)
    for w in entries:
        if isinstance(w, cq.Vector):
            b.AddVertex(cq.Vertex.makeVertex(w.x, w.y, w.z).wrapped)
        else:
            b.AddWire(w.wrapped)
    try:
        b.Build()
        if not b.IsDone():
            return None
        shape = cq.Shape.cast(b.Shape())
    except Exception:  # noqa: BLE001
        return None
    if not solid:
        return shape
    sol = _solids(shape)
    if not sol:
        return None
    out = sol[0] if len(sol) == 1 else cq.Compound.makeCompound(sol)
    if out.Volume() < 0:   # inside-out shell
        out = cq.Shape.cast(out.wrapped.Reversed())
    return out


def _turns(entries, limit=30.0):
    """True when the planes of two consecutive section wires differ by more than `limit` degrees."""
    ns = [_wire_normal(w) for w in entries if not isinstance(w, cq.Vector)]
    ns = [n for n in ns if n is not None]
    c = math.cos(math.radians(limit))
    return any(abs(a.dot(b)) < c for a, b in zip(ns, ns[1:]))


def _thru(entries, ruled, what, closed=False):
    """Loft one chain into a solid (smoothed approximation first, plain fit as the fallback)."""
    compat = True
    if closed or _turns(entries):
        # sections on turning planes: carry the vertex correspondence along ourselves (OCCT's compatibility
        # pass re-picks start vertices by distance and twists such lofts)
        entries, same = _align_wires(entries, closed)
        compat = not same
    if closed:
        solid = None if ruled else _closed_periodic(entries)
        if solid is None:
            solid = _closed_plain(entries, ruled, compat)
    else:
        solid = None if ruled else _build_thru(entries, ruled, True, compat=compat)
        if solid is None:
            solid = _build_thru(entries, ruled, False, compat=compat)
    if solid is None:
        raise FeatureError(f"Loft failed for {what} – the sections could not be connected (try Ruled, or "
                           f"sections with a similar shape)")
    return solid


def _no_free_edges(shell):
    """True when every edge of the shell is shared by two faces (or is a seam): a closed shell. (The shell's
    Closed() flag is not set for a shell made of one periodic face.)"""
    from OCP.ShapeAnalysis import ShapeAnalysis_FreeBounds
    fb = ShapeAnalysis_FreeBounds(shell.wrapped)
    return all(w.IsNull() or not cq.Shape.cast(w).Edges() for w in (fb.GetClosedWires(), fb.GetOpenWires()))


def _sew_solid(faces):
    sew = BRepBuilderAPI_Sewing(1e-4)
    for fc in faces:
        sew.Add(fc)
    sew.Perform()
    sewed = cq.Shape.cast(sew.SewedShape())
    shells = sewed.Shells()
    if not shells and isinstance(sewed, cq.Face):   # one periodic face (closed loft of circles)
        from OCP.BRep import BRep_Builder
        from OCP.TopoDS import TopoDS_Shell
        sh, bb = TopoDS_Shell(), BRep_Builder()
        bb.MakeShell(sh)
        bb.Add(sh, sewed.wrapped)
        shells = [cq.Shell(sh)]
    if len(shells) != 1 or not _no_free_edges(shells[0]):
        return None
    ms = BRepBuilderAPI_MakeSolid(TopoDS.Shell_s(shells[0].wrapped))
    if not ms.IsDone():
        return None
    fix = ShapeFix_Solid(ms.Solid())
    fix.Perform()
    sol = _solids(cq.Shape.cast(fix.Solid()))
    if len(sol) != 1:
        return None
    s = sol[0]
    if s.Volume() < 0:
        s = cq.Shape.cast(s.wrapped.Reversed())
    return s if s.Volume() > 1e-9 and s.isValid() else None


def _closed_plain(wires, ruled, compat=True):
    """Closed loft as an open loft back to the first wire, sewn shut (C0 at the first section)."""
    shell = _build_thru(list(wires) + [wires[0]], ruled, False, solid=False, compat=compat)
    if shell is None:
        return None
    return _sew_solid([fc.wrapped for fc in shell.Faces()])


def _edge_samples(e, m, closed):
    """m points along edge e in its wire direction (uniform curve parameter); a closed edge without its end."""
    crv = BRep_Tool.Curve_s(e.wrapped, 0.0, 1.0)
    a, b = BRep_Tool.Range_s(e.wrapped)
    if e.wrapped.Orientation() == 1:
        a, b = b, a
    n = m if closed else m - 1
    return [crv.Value(a + (b - a) * j / n) for j in range(m)]


def _interp(pts, params, periodic):
    from OCP.GeomAPI import GeomAPI_Interpolate
    from OCP.TColgp import TColgp_HArray1OfPnt
    from OCP.TColStd import TColStd_HArray1OfReal
    # (periodic: one parameter more than points - the end of the period, 1.0)
    hp = TColgp_HArray1OfPnt(1, len(pts))
    hr = TColStd_HArray1OfReal(1, len(pts) + (1 if periodic else 0))
    for j, (p, t) in enumerate(zip(pts, params), 1):
        hp.SetValue(j, p)
        hr.SetValue(j, float(t))
    if periodic:
        hr.SetValue(len(pts) + 1, 1.0)
    it = GeomAPI_Interpolate(hp, hr, bool(periodic), 1e-9)
    it.Perform()
    if not it.IsDone():
        raise ValueError("interpolation failed")
    return it.Curve()


def _closed_periodic(wires, m=24):
    """Smooth closed loft: one surface per edge of the (aligned) sections, periodic in the loft direction.
    Each section edge is re-fitted as a cubic B-spline with the same parameters (so every section of one
    edge has the same knots), then every control point is interpolated round the loop with a periodic
    B-spline; the surface passes through the sections (within the fit tolerance) and is C2 everywhere,
    including at section 1. Returns a solid or None."""
    from OCP.Geom import Geom_BSplineSurface
    from OCP.TColgp import TColgp_Array2OfPnt
    edges = [_ordered_edges(w) for w in wires]
    ne = len(edges[0])
    if any(len(es) != ne for es in edges):
        return None
    K = len(wires)
    cs = [_center(w) for w in wires]
    d = [max((cs[(k + 1) % K] - cs[k]).Length, 1e-6) for k in range(K)]
    tot = sum(d)
    vpar = [sum(d[:k]) / tot for k in range(K)]
    closed_u = ne == 1
    faces = []
    try:
        for i in range(ne):
            # straight edges in every section: 2 points (a ruled-across, light surface); else m samples
            mi = 2 if all(edges[k][i].geomType() == "LINE" for k in range(K)) else m
            upar = [j / mi for j in range(mi)] if closed_u else [j / (mi - 1) for j in range(mi)]
            secs = [_interp(_edge_samples(edges[k][i], mi, closed_u), upar, closed_u) for k in range(K)]
            nu = secs[0].NbPoles()
            if any(c.NbPoles() != nu for c in secs):
                return None
            rows = []
            for p in range(1, nu + 1):
                rows.append(_interp([c.Pole(p) for c in secs], vpar, True))
            nv = rows[0].NbPoles()
            grid = TColgp_Array2OfPnt(1, nu, 1, nv)
            for p, rc in enumerate(rows, 1):
                for q in range(1, nv + 1):
                    grid.SetValue(p, q, rc.Pole(q))
            c0, r0 = secs[0], rows[0]
            surf = Geom_BSplineSurface(grid, c0.Knots(), r0.Knots(), c0.Multiplicities(), r0.Multiplicities(),
                                       c0.Degree(), r0.Degree(), bool(closed_u), True)
            mk = BRepBuilderAPI_MakeFace(surf, 1e-6)
            if not mk.IsDone():
                return None
            faces.append(mk.Face())
    except Exception:  # noqa: BLE001
        return None
    return _sew_solid(faces)


# --------------------------------------------------------------------------- end conditions

def _scaled(w, c, s, shift):
    """Copy of wire w scaled by s about c, then moved by shift."""
    return w.translate(-c).scale(s).translate(c + shift)


def _takeoff_wire(w, d, alpha_deg, dist):
    """Wire w moved `dist` along the takeoff direction: d tilted outward by alpha (axial dist cos a, the wire grown
    outward by dist sin a). Measured along the tilted direction, so a steep angle bends the loft out by about
    the weight, not by dist tan(a) (which overshoots wildly near 90 degrees)."""
    a = math.radians(alpha_deg)
    off = dist * math.sin(a)
    shift = dist * math.cos(a)
    if abs(off) > 1e-7:
        try:
            ws = w.offset2D(off, "intersection")
        except Exception:  # noqa: BLE001
            ws = []
        if len(ws) != 1 or len(ws[0].Edges()) != len(w.Edges()):
            raise FeatureError("Loft: the takeoff angle is too steep for this profile – use a smaller angle or "
                               "weight")
        w = ws[0]
    return w.translate(d * shift)


def _face_draft(face, body):
    """Mean draft angle (deg, + = outward) of the body's side faces along the outer wire of `face`, measured
    from the face normal: the direction in which a tangent (G1) loft leaves the face."""
    n = cq.Vector(*face_info(face.wrapped)["n"]).normalized()
    c = face.Center()
    emap = TopTools_IndexedDataMapOfShapeListOfShape()
    TopExp.MapShapesAndAncestors_s(body.wrapped, TopAbs_EDGE, TopAbs_FACE, emap)
    tot, wsum = 0.0, 0.0
    for e in face.outerWire().Edges():
        idx = emap.FindIndex(e.wrapped)
        if idx == 0:
            continue
        adj = None
        for fa in emap.FindFromIndex(idx):
            if not fa.IsSame(face.wrapped):
                adj = cq.Face(TopoDS.Face_s(fa))
                break
        if adj is None:
            continue
        m = e.positionAt(0.5)
        te = e.tangentAt(0.5).normalized()
        d = adj.normalAt(m).normalized().cross(te)
        if d.Length < 1e-9:
            continue
        d = d.normalized()
        if d.dot(n) < 0:
            d = -d
        r = (m - c) - n * (m - c).dot(n)
        if r.Length < 1e-9 or d.dot(n) < 1e-3:
            continue
        a = math.degrees(math.atan2(d.dot(r.normalized()), d.dot(n)))
        L = e.Length()
        tot += a * L
        wsum += L
    return tot / wsum if wsum else 0.0


def _dome(w, apex, weight):
    """Scaled copies of w shrinking along a quarter ellipse towards apex; ordered from w to apex."""
    c = _center(w)
    p = 1.0 / (2.0 * weight)
    return [_scaled(w, c, (1 - t * t) ** p, (apex - c) * t) for t in (0.2, 0.4, 0.55, 0.7, 0.82, 0.91, 0.97)]


def _cond(f, end, kind, state):
    c = f.get(f"{end}Condition") or ""
    default = CONDITIONS[kind][0]
    if not c:
        return default
    if c not in CONDITIONS[kind]:
        state.warnings.append(f"The {end} condition '{c}' does not apply to {_KIND_NAME[kind]} – using {default}")
        return default
    return c


def _num(ctx, f, key, default):
    v = f.get(key)
    if v in (None, ""):
        return float(default)
    return float(ctx.ev(v))


def _apply_conditions(entries, conds, f, ctx, info, holes=False):
    """Insert take-off / dome sections at the ends of one chain of entries (wires / points)."""
    out = list(entries)
    for end in ("start", "end"):
        cond = conds[end]
        if cond in ("free", "sharp"):
            continue
        weight = _num(ctx, f, f"{end}Weight", 1)
        if weight <= 0:
            raise FeatureError(f"Loft: the {end} weight must be greater than 0")
        i, j = (0, 1) if end == "start" else (len(out) - 1, len(out) - 2)
        if cond == "pointTangent":
            if holes:
                continue
            dome = _dome(out[j], out[i], weight)
            out = ([out[i]] + dome[::-1] + out[1:]) if end == "start" else (out[:-1] + dome + [out[i]])
            continue
        sec = info[0] if end == "start" else info[-1]
        w, nb = out[i], out[j]
        c, cn = _center(w), _center(nb)
        span = (cn - c).Length
        n = sec["normal"].normalized()
        d = n if n.dot(cn - c) >= 0 else -n
        if cond == "direction":
            alpha = _num(ctx, f, f"{end}Angle", 0)
            if not -89 < alpha < 89:
                raise FeatureError(f"Loft: the {end} takeoff angle must be between -89 and 89 degrees")
        else:
            alpha = sec["draft"]
        dists = [0.25 * weight * span] if cond != "smooth" else [0.15 * weight * span, 0.3 * weight * span]
        if max(dists) >= 0.8 * span:
            raise FeatureError(f"Loft: the {end} weight is too large for the distance to the next section")
        ins = [_takeoff_wire(w, d, alpha, s) for s in dists]
        out = ([w] + ins + out[1:]) if end == "start" else (out[:-1] + ins[::-1] + [w])
    return out


# --------------------------------------------------------------------------- guide curves

def _curve_spec(x):
    """A rail / centerline value: a curve spec, or a dialog list row {path: spec} (or a list of one row)."""
    if isinstance(x, list):
        x = x[0] if x else None
    if isinstance(x, dict) and "path" in x and not (x.get("sketch") or x.get("edges")):
        x = x["path"]
    return x


def _curve_edges(state, spec, what):
    spec = _curve_spec(spec)
    if not isinstance(spec, dict) or not (spec.get("sketch") or spec.get("edges")):
        raise FeatureError(f"Select the {what} (sketch curves or body edges)")
    if spec.get("edges"):
        res = resolve_edges(state, spec["edges"], "edges")
        edges = [e for lst in res.values() for e in lst]
    else:
        sk = state.sketches.get(spec["sketch"])
        if sk is None:
            raise FeatureError(f"The {what} sketch '{spec['sketch']}' was not found or failed")
        ids = spec.get("entities")
        allc = sketch_edges(sk["data"], sk["plane"], include_construction=bool(ids))
        edges = [e for eid, e in allc if not ids or eid in ids]
    if not edges:
        raise FeatureError(f"The {what} has no curves")
    try:
        wires = cq.Wire.combine(edges, tol=1e-4)
    except Exception as exc:  # noqa: BLE001
        raise FeatureError(f"The {what} curves could not be joined into one chain") from exc
    if len(wires) != 1:
        raise FeatureError(f"The {what} must be one connected chain of curves ({len(wires)} separate pieces)")
    return wires[0]


def _dist(a, b):
    d = BRepExtrema_DistShapeShape(a.wrapped, b.wrapped)
    if not d.IsDone() or d.NbSolution() == 0:
        return float("inf"), None, None
    return d.Value(), cq.Vector(d.PointOnShape1(1)), cq.Vector(d.PointOnShape2(1))


def _perp(n):
    ref = cq.Vector(1, 0, 0) if abs(n.x) < 0.9 else cq.Vector(0, 1, 0)
    return n.cross(ref).normalized()


def _rail_point(rail, c, n, near, size):
    """Point where the rail crosses the plane (c, n), nearest `near`."""
    face = cq.Face.makePlane(4 * size, 4 * size, c, n)
    sec = BRepAlgoAPI_Section(rail.wrapped, face.wrapped)
    sec.Build()
    if not sec.IsDone():
        return None
    vs = cq.Shape.cast(sec.Shape()).Vertices()
    if not vs:
        return None
    return min((cq.Vector(v.toTuple()) for v in vs), key=lambda p: (p - near).Length)


def _ray_hit(wire, c, toward, size):
    """Point of `wire` on the ray from c towards `toward`."""
    d = toward - c
    if d.Length < 1e-9:
        return None
    ray = cq.Edge.makeLine(c, c + d.normalized() * (3 * size))
    dist, _p1, p2 = _dist(ray, wire)
    return p2 if dist < 1e-3 * size + 1e-6 else None


def _gtransform(shape, M, c, shift):
    """p' = c + M (p - c) + shift (M 3x3) applied to a shape."""
    g = gp_GTrsf()
    g.SetVectorialPart(gp_Mat(*[float(M[i][j]) for i in range(3) for j in range(3)]))
    cv = np.asarray(c.toTuple())
    t = cv - M @ cv + np.asarray(shift.toTuple())
    g.SetTranslationPart(gp_XYZ(*[float(x) for x in t]))
    b = BRepBuilderAPI_GTransform(shape.wrapped, g, True)
    return cq.Shape.cast(b.Shape())


def _rail_map(c, n, hits, rails_pts):
    """(3x3 M, shift) mapping hits[i] -> rails_pts[i] within the plane through c with normal n."""
    u = _perp(n)
    v = n.cross(u)
    B = np.array([u.toTuple(), v.toTuple(), n.toTuple()]).T     # columns u v n
    A = [np.array([(p - c).dot(u), (p - c).dot(v)]) for p in hits]
    R = [np.array([(p - c).dot(u), (p - c).dot(v)]) for p in rails_pts]
    if len(A) == 1:
        la = np.linalg.norm(A[0])
        if la < 1e-9:
            return None
        M2, t2 = np.eye(2) * (np.linalg.norm(R[0]) / la), np.zeros(2)
    elif len(A) == 2:
        # two rails: stretch along the line between the rail points only (plus the turn of that line); across
        # it the section keeps the plain loft's size - two side rails widen a loft, they do not inflate it
        da, dr = A[1] - A[0], R[1] - R[0]
        la, lr = np.linalg.norm(da), np.linalg.norm(dr)
        if la < 1e-9 or lr < 1e-9:
            return None
        e = da / la
        S = np.eye(2) + (lr / la - 1.0) * np.outer(e, e)
        th = math.atan2(dr[1], dr[0]) - math.atan2(da[1], da[0])
        Rm = np.array([[math.cos(th), -math.sin(th)], [math.sin(th), math.cos(th)]])
        M2 = Rm @ S
        t2 = R[0] - M2 @ A[0]
    else:
        X = np.array([[a[0], a[1], 1.0] for a in A])
        sol, *_ = np.linalg.lstsq(X, np.array(R), rcond=None)
        M2, t2 = sol[:2].T, sol[2]
    M3 = np.eye(3)
    M3[:2, :2] = M2
    return B @ M3 @ B.T, cq.Vector(*(B @ np.array([t2[0], t2[1], 0.0])))


def _rail_sections(base, info, rails, size):
    """Per span: sections of the plain loft `base` between consecutive sections, re-shaped through the rails."""
    out = []
    for k in range(len(info) - 1):
        ca, cb = info[k]["center"], info[k + 1]["center"]
        na = info[k]["normal"] if info[k]["normal"].dot(cb - ca) >= 0 else -info[k]["normal"]
        nb = info[k + 1]["normal"] if info[k + 1]["normal"].dot(cb - ca) >= 0 else -info[k + 1]["normal"]
        ra = [_rail_point(r, ca, na, ca, size) for r in rails]
        rb = [_rail_point(r, cb, nb, cb, size) for r in rails]
        faces = []
        for s in range(1, _RAIL_STEPS + 1):
            t = s / (_RAIL_STEPS + 1)
            c = ca * (1 - t) + cb * t
            n = (na * (1 - t) + nb * t).normalized()
            try:
                fl = base.intersect(cq.Face.makePlane(4 * size, 4 * size, c, n)).Faces()
            except Exception:  # noqa: BLE001
                continue
            if len(fl) != 1:
                continue
            fc = fl[0]
            cc = fc.Center()
            hits, rps = [], []
            for i, r in enumerate(rails):
                guess = ra[i] * (1 - t) + rb[i] * t if ra[i] is not None and rb[i] is not None else cc
                rp = _rail_point(r, c, n, guess, size)
                if rp is None:
                    raise FeatureError(f"Rail {i + 1} does not run between sections {k + 1} and {k + 2}")
                h = _ray_hit(fc.outerWire(), cc, rp, size)
                if h is None:
                    break
                hits.append(h)
                rps.append(rp)
            if len(hits) != len(rails):
                continue
            if len(rails) == 1:
                # one rail pulls its own side only: stretch from the opposite side of the section (kept where
                # the plain loft has it) towards the rail
                opp = _ray_hit(fc.outerWire(), cc, cc * 2 - rps[0], size)
                if opp is not None:
                    hits, rps = [opp, hits[0]], [opp, rps[0]]
            mp = _rail_map(cc, n, hits, rps)
            if mp is None:
                continue
            g = _gtransform(fc, mp[0], cc, mp[1]).Faces()
            if len(g) == 1:
                faces.append(g[0])
        out.append(faces)
    return out


# --------------------------------------------------------------------------- centerline

def _edge_runs(wire):
    """[(edge, adaptor, u_start, u_end, length)] along the wire: u_start -> u_end is the wire's running
    direction on the edge's curve (reversed edges run from Last to First)."""
    from OCP.BRepAdaptor import BRepAdaptor_Curve
    from OCP.GCPnts import GCPnts_AbscissaPoint
    out = []
    for e in _ordered_edges(wire):
        ad = BRepAdaptor_Curve(e.wrapped)
        a, b = ad.FirstParameter(), ad.LastParameter()
        if e.wrapped.Orientation() == 1:
            a, b = b, a
        out.append((e, ad, a, b, GCPnts_AbscissaPoint.Length_s(ad, min(a, b), max(a, b))))
    return out


def _wire_param(wire, p):
    """Length fraction (0..1) of the wire point nearest p."""
    from OCP.GCPnts import GCPnts_AbscissaPoint
    runs = _edge_runs(wire)
    total = sum(r[4] for r in runs) or 1.0
    v = cq.Vertex.makeVertex(p.x, p.y, p.z)
    best, acc = None, 0.0
    for e, ad, a, b, L in runs:
        d = BRepExtrema_DistShapeShape(v.wrapped, e.wrapped)
        if d.IsDone() and d.NbSolution():
            dist = d.Value()
            if best is None or dist < best[0] - 1e-9:
                pt = d.PointOnShape2(1)
                pr = GeomAPI_ProjectPointOnCurve_param(BRep_Tool.Curve_s(e.wrapped, 0.0, 1.0), cq.Vector(pt))
                pr = min(max(pr, min(a, b)), max(a, b))
                part = GCPnts_AbscissaPoint.Length_s(ad, min(a, pr), max(a, pr))
                best = (dist, acc + part)
        acc += L
    return 0.0 if best is None else best[1] / total


def _trim_wire(wire, s0, s1):
    """Part of the wire between the length fractions s0 < s1 (edges kept in the wire's running direction)."""
    from OCP.GCPnts import GCPnts_AbscissaPoint
    runs = _edge_runs(wire)
    total = sum(r[4] for r in runs)
    L0, L1 = s0 * total, s1 * total
    out, acc = [], 0.0
    for e, ad, a, b, le in runs:
        lo, hi = acc, acc + le
        acc = hi
        if hi <= L0 + 1e-9 or lo >= L1 - 1e-9:
            continue
        if lo >= L0 - 1e-9 and hi <= L1 + 1e-9:
            out.append(e)
            continue
        sgn = 1.0 if b >= a else -1.0
        ua = a if lo >= L0 else GCPnts_AbscissaPoint(ad, sgn * (L0 - lo), a).Parameter()
        ub = b if hi <= L1 else GCPnts_AbscissaPoint(ad, sgn * (L1 - lo), a).Parameter()
        crv = BRep_Tool.Curve_s(e.wrapped, 0.0, 1.0)
        mk = BRepBuilderAPI_MakeEdge(crv, min(ua, ub), max(ua, ub))
        if mk.IsDone():
            ne = cq.Edge(mk.Edge())
            out.append(ne if sgn > 0 else cq.Edge(ne.wrapped.Reversed()))
    return cq.Wire.assembleEdges(out)


def GeomAPI_ProjectPointOnCurve_param(crv, p):
    from OCP.GeomAPI import GeomAPI_ProjectPointOnCurve
    pr = GeomAPI_ProjectPointOnCurve(gp_Pnt(p.x, p.y, p.z), crv)
    return pr.LowerDistanceParameter()


def _pipe(spine, entries):
    b = BRepOffsetAPI_MakePipeShell(spine.wrapped)
    for w in entries:
        if isinstance(w, cq.Vector):
            b.Add(cq.Vertex.makeVertex(w.x, w.y, w.z).wrapped, False, False)
        else:
            b.Add(w.wrapped, False, False)
    try:
        b.Build()
        if not b.IsDone() or not b.MakeSolid():
            return None
        sol = _solids(cq.Shape.cast(b.Shape()))
    except Exception:  # noqa: BLE001
        return None
    if len(sol) != 1:
        return None
    s = sol[0]
    if s.Volume() < 0:
        s = cq.Shape.cast(s.wrapped.Reversed())
    return s


def _centerline_spine(wire, centers):
    fr = [_wire_param(wire, c) for c in centers]
    up = all(fr[i + 1] > fr[i] + 1e-6 for i in range(len(fr) - 1))
    down = all(fr[i + 1] < fr[i] - 1e-6 for i in range(len(fr) - 1))
    if not (up or down):
        raise FeatureError("Loft: the sections are not in order along the centerline – reorder them")
    s0, s1 = min(fr[0], fr[-1]), max(fr[0], fr[-1])
    spine = _trim_wire(wire, s0, s1) if (s0 > 1e-4 or s1 < 1 - 1e-4) else wire
    if down:
        spine = cq.Wire.assembleEdges([cq.Edge(e.wrapped.Reversed()) for e in reversed(spine.Edges())])
    return spine


# --------------------------------------------------------------------------- feature

def _handle_frame(secs, centers, conds, closed):
    """JSON frame for the dialog's end-condition handles (web/js/manipulators/loft.js): per loft end with a
    takeoff condition, the end section's centre, the unit takeoff direction `dir` (into the loft), an in-plane
    unit `axis` and `side` = axis x dir (a takeoff angle a tilts dir about axis: cos a dir + sin a side, so a
    positive angle flares out at the `rim`, the point of the section outline on the ray centre -> side), the
    span to the next section (weight 1 = 0.25 x span along the tilted direction) and `draft` (deg, the body
    faces' draft that a tangent / smooth face condition continues; 0 otherwise)."""
    if closed or len(secs) < 2:
        return None
    out = {"kind": "loft"}
    for end, i, j in (("start", 0, 1), ("end", len(secs) - 1, len(secs) - 2)):
        if conds.get(end) in (None, "free", "sharp"):
            continue
        c, cn = centers[i], centers[j]
        span = (cn - c).Length
        if span < 1e-9:
            continue
        s = secs[i]
        if s.kind == "point":
            d = (cn - c).normalized()
        else:
            d = s.normal.normalized()
            if d.dot(cn - c) < 0:
                d = -d
        a = _perp(d)
        side = a.cross(d).normalized()
        rim, draft = c, 0.0
        if s.kind != "point":
            fc = s.faces[0]
            fcen = fc.Center()
            bb = fc.BoundingBox().DiagonalLength or 1.0
            rim = _ray_hit(fc.outerWire(), fcen, fcen + side, bb) or fcen
            if s.kind == "face" and conds[end] in ("tangent", "smooth"):
                try:
                    draft = _face_draft(fc, s.bodies[0])
                except Exception:  # noqa: BLE001
                    draft = 0.0
        out[end] = {"origin": list(c.toTuple()), "dir": list(d.toTuple()), "axis": list(a.toTuple()),
                    "side": list(side.toTuple()), "rim": list(rim.toTuple()), "span": span, "kind": s.kind,
                    "condition": conds[end], "draft": draft}
    return out if len(out) > 1 else None


def _order_warning(state, centers):
    """Warn when the section centroids do not progress monotonically along the loft. True when it warned."""
    if len(centers) < 3:
        return False
    d = centers[-1] - centers[0]
    if d.Length < 1e-6:
        return False
    d = d.normalized()
    s = [(c - centers[0]).dot(d) for c in centers]
    for i in range(1, len(s)):
        if s[i] <= s[i - 1] + 1e-6:
            state.warnings.append(
                f"Loft sections are out of order: section {i + 1} does not lie beyond section {i} – the loft "
                f"folds back on itself; reorder the sections")
            return True
    return False


def _hollow(solid, holes, what):
    v0 = _volume(solid)
    try:
        cut = solid.cut(*holes).clean()
    except Exception as exc:  # noqa: BLE001
        raise FeatureError(f"Loft: could not hollow {what}") from exc
    v1 = _volume(cut)
    if v1 <= 1e-9 or v1 >= v0 - 1e-9:
        raise FeatureError(f"Loft: the holes of {what} do not stay inside its outline")
    return cut


def _chain_entries(items, what, multi):
    """(outer entries, [hole chains]) of one profile chain (faces / points)."""
    outer = [it if isinstance(it, cq.Vector) else it.outerWire() for it in items]
    inners = [[] if isinstance(it, cq.Vector) else it.innerWires() for it in items]
    nh = len(inners[0])
    if any(len(h) != nh for h in inners):
        counts = ", ".join(str(len(h)) for h in inners)
        raise FeatureError(f"Hollow sections must all have the same number of holes (holes per section"
                           f"{' for ' + what if multi else ''}: {counts})")
    holes = []
    if nh:
        hc = [inners[0]]
        for hs in inners[1:]:
            hc.append(_pair(hc[-1], hs))
        holes = [[c[h] for c in hc] for h in range(nh)]
    return outer, holes


def _loft_chain(entries, holes, conds, f, ctx, info, ruled, closed, spine, what):
    ents = _apply_conditions(entries, conds, f, ctx, info)
    if spine is not None:
        solid = _pipe(spine, ents)
        if solid is None:
            raise FeatureError(f"Loft along the centerline failed for {what} – check that the sections are in "
                               f"order along it and roughly across it")
    else:
        solid = _thru(ents, ruled, what, closed)
    if holes:
        tools = []
        for h, hl in enumerate(holes):
            he = _apply_conditions(hl, conds, f, ctx, info, holes=True)
            hw = f"hole {h + 1} of {what}"
            if spine is not None:
                hs = _pipe(spine, he)
                if hs is None:
                    raise FeatureError(f"Loft along the centerline failed for {hw}")
            else:
                hs = _thru(he, ruled, hw, closed)
            tools.append(hs)
        solid = _hollow(solid, tools, what)
    return solid


def _tag_loft(state, f, tool, secs_in, secs):
    """Stage 3 face names: start (first section) / end (last section) / side/<entity of the first profile
    section>."""
    k = next((i for i, s in enumerate(secs) if s.kind != "point"), None)
    if k is None:
        return
    s, sin = secs[k], secs_in[k]
    try:
        faces = list(s.faces) if s.kind == "face" else []
        c = s.faces[0].Center() if s.faces else None
        start = ((c.x, c.y, c.z), (s.normal.x, s.normal.y, s.normal.z)) if (k == 0 and c is not None
                                                                           and not f.get("closed")) else None
    except Exception:  # noqa: BLE001
        faces, start = [], None
    naming.tag_profile_tool(state, f["id"], tool, [sin.get("sketch")] if s.kind == "profile" else [], faces,
                            start=start)


def f_loft(state, ctx, f):
    secs_in = require_selection(f, "sections", msg="Select at least two loft sections")
    if not isinstance(secs_in, list) or len(secs_in) < 2:
        raise FeatureError("Loft needs at least two sections")
    ruled = bool(f.get("ruled"))
    closed = bool(f.get("closed"))
    guide = f.get("guide") or "none"
    if guide not in ("none", "rails", "centerline"):
        raise FeatureError(f"Unknown loft guide type '{guide}'")
    secs = [_section(state, ctx, k, s) for k, s in enumerate(secs_in, 1)]
    has_rails = guide == "rails" and any(_curve_spec(r) for r in (f.get("rails") or []))
    guided = has_rails or guide == "centerline"
    pts = [k for k, s in enumerate(secs) if s.kind == "point"]
    for k in pts:
        if 0 < k < len(secs) - 1:
            raise FeatureError(f"Section {k + 1}: a point can only be the first or the last loft section")
    if len(pts) == len(secs):
        raise FeatureError("Loft needs at least one profile – points can only start or end a loft")
    if pts and closed:
        raise FeatureError("A closed loft cannot have point sections")
    if closed and len(secs) < 3:
        raise FeatureError("A closed loft needs at least three sections")
    if has_rails and pts:
        raise FeatureError("Loft with rails: point sections are not supported – use profiles")
    if closed and guided:
        raise FeatureError("A closed loft cannot use rails or a centerline – clear Closed or remove the rails / centerline")

    prof_secs = [s for s in secs if s.kind != "point"]
    for s in prof_secs:
        if not s.explicit:
            s.faces = sorted(s.faces, key=lambda fc, n=s.normal: _uv_key(fc, n))
    m = len(prof_secs[0].faces)
    first = secs.index(prof_secs[0]) + 1
    for k, s in enumerate(secs, 1):
        if s.kind != "point" and len(s.faces) != m:
            raise FeatureError(f"Section {k} has {len(s.faces)} profile{'s' * (len(s.faces) != 1)}, section "
                               f"{first} has {m} – every section needs the same number of profiles")
    if pts and m != 1:
        raise FeatureError("A point section can only loft to one profile per section")
    if guided and m != 1:
        raise FeatureError("Loft with rails or a centerline needs one profile per section")

    if closed:
        conds = {"start": "free", "end": "free"}
        if f.get("startCondition") not in (None, "", "free") or f.get("endCondition") not in (None, "", "free"):
            state.warnings.append("A closed loft has no ends – the end conditions are ignored")
    else:
        conds = {"start": _cond(f, "start", secs[0].kind, state), "end": _cond(f, "end", secs[-1].kind, state)}

    # pair profiles across sections: explicit lists keep their order, auto pairs by nearest centroid
    chains, prev = [], None
    for s in secs:
        if s.kind == "point":
            chains.append([s.point] * m)
            continue
        items = s.faces if (prev is None or s.explicit or m == 1) else _pair(prev, s.faces)
        chains.append(items)
        prev = items
    centers = [s.center() for s in secs]
    warned = False if (closed or guide == "centerline") else _order_warning(state, centers)
    size = 1.0
    for a in centers:
        for b in centers:
            size = max(size, (a - b).Length)
    for s in prof_secs:
        for fc in s.faces:
            size = max(size, fc.BoundingBox().DiagonalLength)

    spine, rails = None, []
    if guide == "centerline":
        spine = _centerline_spine(_curve_edges(state, f.get("centerline"), "centerline"), centers)
    elif guide == "rails":
        # (guide type Rails with an empty rail list is a plain loft)
        specs = [r for r in (f.get("rails") or []) if _curve_spec(r)]
        rails = [_curve_edges(state, spec, f"rail {i}") for i, spec in enumerate(specs, 1)]
        tol = max(0.02, 1e-3 * size)
        for i, r in enumerate(rails, 1):
            for k, s in enumerate(secs, 1):
                if _dist(r, s.faces[0].outerWire())[0] > tol:
                    raise FeatureError(f"Rail {i} does not touch section {k} – a rail must cross every section")

    tools, probes = [], []
    shaped = bool(rails) or any(conds[e] not in ("free", "sharp") for e in conds)
    for j in range(m):
        chain = [c[j] for c in chains]
        what = "the sections" if m == 1 else f"profile {j + 1}"
        info = []
        for s, it in zip(secs, chain):
            d = {"normal": s.normal if s.kind != "point" else cq.Vector(0, 0, 1), "center": _center(it), "draft": 0.0}
            if s.kind == "face":
                d["draft"] = _face_draft(it, s.bodies[s.faces.index(it)])
            info.append(d)
        outer, holes = _chain_entries(chain, what, m > 1)
        solid = _loft_chain(outer, holes, conds, f, ctx, info, ruled, closed, spine, what)
        if rails:
            extra = _rail_sections(solid, info, rails, size)
            items = []
            for k, it in enumerate(chain):
                items.append(it)
                if k < len(extra):
                    items.extend(extra[k])
            outer2, holes2 = _chain_entries(items, what, m > 1)
            # the end conditions already shaped the plain loft and so the rail sections: not applied twice
            solid = _loft_chain(outer2, holes2, {"start": "free", "end": "free"}, f, ctx, None, ruled, closed,
                                None, what)
        tools.append(solid)
        # self-intersection probe: the probe is slow on the dense surfaces of the end-condition / rail sections,
        # which are well-behaved offsets of the plain loft; so a shaped loft probes its plain loft instead
        probe = solid
        if shaped and spine is None:
            try:
                probe = _thru(list(outer), ruled, what, closed)
            except FeatureError:
                probe = solid
        probes.append(probe)
    tool = _fuse_all(tools) if len(tools) > 1 else tools[0]
    probe = _fuse_all(probes) if len(probes) > 1 else probes[0]
    # (the self-intersection probe is slow: skip it when the order warning already explains a fold)
    if not _is_valid(tool) or (not warned and self_intersects(probe)):
        state.warnings.append("Loft intersects itself – check the section order and shapes")
    _tag_loft(state, f, tool, secs_in, secs)
    state.tools[f["id"]] = {"shape": tool, "op": f.get("operation", "new"), "targets": f.get("targets"),
                            "handles": _handle_frame(secs, centers, conds, closed)}
    apply_operation(state, tool, f.get("operation", "new"), f.get("targets"), f["id"])


HANDLERS = {"loft": f_loft}
