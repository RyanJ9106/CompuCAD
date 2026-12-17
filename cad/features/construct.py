"""Construction geometry: planes, axes and points ("Construct" panel).

plane  `mode`:
  offset            base (plane spec / face), offset, angle (legacy tilt about the plane's x axis)
  midplane          base, base2: half way between two parallel planes, or the bisector of two crossing ones
  angle             axis (axis spec: edge / sketch line / axis), base (zero reference, default XY), angle
  tangent           face (cylinder / cone face item), base (optional zero reference), angle: tangent to the
                    face, rotated about its axis; angle 0 = at the clicked point, or (with a base) on the side
                    the base plane's normal points to
  two_edges         edge1, edge2 (axis specs: straight edges, sketch lines, axes) that lie in one plane
  points            p1, p2, p3 (point refs, see below)
  tangent_at_point  face (any face item), point (optional point ref; default the clicked point): tangent to
                    the face at the point (normal = face normal there)
  along_path        path ({sketch, entities} | {edges: {items}}), extentType proportional|physical|to, distance
                    (to: toObject point ref + toOffset mm along the path): normal to the path at that distance
                    (past either end the path continues along its tangent)
  Every mode except midplane takes `offset` (along the result's normal).
axis   `mode`: ref (edge / cylinder / any axis spec), points (p1, p2), perp_at_point (face or plane; the clicked
       point or `point`), point_face (face or plane + `point`, projected onto it), two_planes (base, base2),
       legacy edge / face / origin+dir; `flip`.
point  `mode`: at (point ref), two_edges (edge1, edge2: intersection of the lines, extended), three_planes
       (base, base2, base3), center (point ref: circle / arc edge, sphere / torus / circular face), edge_plane
       (edge, plane), along_path (as for planes), coords (position).

Point refs: [x, y, z] (expressions) | {"kind": "vertex", "p", "body"} (re-found: nearest vertex within the
reference tolerance) | {"kind": "center", "edge": edge item} | {"kind": "center", "face": face item} |
{"kind": "sketch", "sketch", "point"} | {"kind": "cpoint", "id"} | {"kind": "origin"}.

Display frames (state.cdisplay[fid], sent in the payload): planes {"center", "size": [w, h]} = the rectangle the
viewer draws, sized to the reference geometry and centred on it; axes {"a", "b"} = the drawn segment. The
dialog handles get the frame plus what they drag (state.tools[fid]["handles"], see manipulators/construct.js).
"""
from __future__ import annotations

import math

import cadquery as cq
import numpy as np
from OCP.BRep import BRep_Tool
from OCP.BRepAdaptor import BRepAdaptor_CompCurve, BRepAdaptor_Curve, BRepAdaptor_Surface
from OCP.BRepGProp import BRepGProp_Face
from OCP.GCPnts import GCPnts_AbscissaPoint
from OCP.GeomAbs import GeomAbs_Circle, GeomAbs_Cone, GeomAbs_Cylinder, GeomAbs_Ellipse, GeomAbs_Line, \
    GeomAbs_Plane, GeomAbs_Sphere, GeomAbs_Torus
from OCP.ShapeAnalysis import ShapeAnalysis_Surface
from OCP.gp import gp_Pnt, gp_Vec

from ..sketchgeo import NAMED_PLANES, Plane
from ..core.refs import ReferenceLost, _axis_from_spec, _default_xdir, _face_axis, resolve_edges, resolve_faces, \
    resolve_plane
from ..core.state import FeatureError

DEFAULT_SIZE = 60.0     # origin planes are drawn 60 x 60 (viewer.js)
PAD = 0.08              # display margin around the reference geometry (fraction of its size)
LINE_TOL = 1e-3         # mm: "lines meet" / "lines are coplanar"


# --------------------------------------------------------------------------- small helpers

def _np(v):
    return np.array([v.x, v.y, v.z], float) if hasattr(v, "x") else np.asarray(v, float)


def _unit(v):
    v = np.asarray(v, float)
    n = np.linalg.norm(v)
    return v / n if n > 1e-12 else None


def _fmt(x):
    return f"{x:.3g}"


def _empty(v):
    return v is None or v == "" or v == [] or v == {}


def _need(f, key, what):
    if _empty(f.get(key)):
        raise FeatureError(f"Select {what}")
    return f[key]


def _edge_samples(shape, n=12):
    """Points along every edge of a cq shape."""
    out = []
    for e in shape.Edges():
        c = BRepAdaptor_Curve(e.wrapped)
        a, b = c.FirstParameter(), c.LastParameter()
        k = 2 if c.GetType() == GeomAbs_Line else n
        for i in range(k):
            p = c.Value(a + (b - a) * i / (k - 1))
            out.append(np.array([p.X(), p.Y(), p.Z()]))
    return out


def _model_pts(state):
    pts = []
    from ..core.ops import shape_bbox
    for b in state.bodies:
        try:
            bb = shape_bbox(b["shape"])   # memoised: the same box as BoundingBox()
        except Exception:  # noqa: BLE001
            continue
        pts += [np.array([x, y, z]) for x in (bb.xmin, bb.xmax) for y in (bb.ymin, bb.ymax) for z in (bb.zmin, bb.zmax)]
    return pts


class _Rect(list):
    """Corner points of another plane's display rectangle: re-used as they are (no extra margin)."""


def _plane_disp(pl, pts, min_size=10.0):
    """Display rectangle {center, size} of plane `pl` around the projection of `pts` (world points)."""
    if pts is None or len(pts) == 0:
        return {"center": pl.origin.tolist(), "size": [DEFAULT_SIZE, DEFAULT_SIZE]}
    uv = np.array([pl.to2d(p) for p in pts])
    lo, hi = uv.min(axis=0), uv.max(axis=0)
    ext = hi - lo
    big = max(float(ext.max()), min_size)
    pad = 0.0 if isinstance(pts, _Rect) else PAD
    size = np.maximum(ext + 2 * pad * big, min_size)
    c = (lo + hi) / 2
    center = pl.origin + c[0] * pl.xDir + c[1] * pl.yDir
    return {"center": center.tolist(), "size": [float(size[0]), float(size[1])]}


def _rect_pts(disp, pl):
    c, (w, h) = np.asarray(disp["center"]), disp["size"]
    return [c + sx * w / 2 * pl.xDir + sy * h / 2 * pl.yDir for sx in (-1, 1) for sy in (-1, 1)]


def _set_plane(state, f, pl, pts, ref=None, disp=None):
    """Store the plane, its display frame and its handle frame. Applies f['_off'] (the offset)."""
    off = f.get("_off") or 0.0
    if off:
        pl = pl.offset(off)
        if pts is not None:
            pts = type(pts)(np.asarray(p) + off * pl.normal for p in pts)
        if disp is not None:
            disp = {**disp, "center": (np.asarray(disp["center"]) + off * pl.normal).tolist()}
    d = disp or _plane_disp(pl, pts)
    state.planes[f["id"]] = pl
    state.cdisplay[f["id"]] = d
    h = {"kind": "plane", **pl.to_dict(), **d, "offset": off,
         "offsetFrom": (np.asarray(d["center"]) - off * pl.normal).tolist()}
    if ref:
        h.update(ref)
    state.tools[f["id"]] = {"shape": None, "op": None, "targets": None, "handles": h}


# --------------------------------------------------------------------------- reference resolution

def _plane_spec(spec):
    """Object-field refs {kind: plane | face} -> plane spec."""
    if isinstance(spec, dict) and spec.get("kind") == "plane":
        return spec.get("name") or {"ref": "plane", "id": spec.get("id")}
    if isinstance(spec, dict) and spec.get("kind") == "face":
        if spec.get("t") not in (None, "plane"):
            raise FeatureError("Pick a planar face or a plane")
        out = {"ref": "face", "point": spec.get("p"), "normal": spec.get("n"), "q": spec.get("q"),
               "body": spec.get("body")}
        if spec.get("tag"):
            out["tag"] = spec["tag"]
        return out
    return spec


def _plane_ref(state, ctx, spec):
    """(Plane, display points of the reference or None) for a plane spec / object-field plane or face ref."""
    spec = _plane_spec(spec)
    pl = resolve_plane(state, ctx, spec)
    return pl, _plane_ref_pts(state, spec)


def _plane_ref_pts(state, spec):
    if isinstance(spec, str):
        spec = {"ref": spec}
    if not isinstance(spec, dict):
        return None
    ref = spec.get("ref")
    if ref in NAMED_PLANES:
        base = Plane.from_dict(NAMED_PLANES[ref])
        sq = [base.origin + sx * DEFAULT_SIZE / 2 * base.xDir + sy * DEFAULT_SIZE / 2 * base.yDir
              for sx in (-1, 1) for sy in (-1, 1)]
        return sq + _model_pts(state)
    if ref == "plane":
        d = state.cdisplay.get(spec.get("id"))
        base = state.planes.get(spec.get("id"))
        return _Rect(_rect_pts(d, base)) if d and base is not None else None
    if ref == "face":
        try:
            item = {"p": spec.get("point"), "q": spec.get("q"), "n": spec.get("normal"), "t": "plane",
                    "body": spec.get("body")}
            if spec.get("tag"):
                item["tag"] = spec["tag"]
            faces = resolve_faces(state, {"items": [item]}, "_display")
            return _edge_samples(next(iter(faces.values()))[0])
        except Exception:  # noqa: BLE001  (display only, e.g. a tangent plane on a curved face)
            return None
    return None


def _face_ref(state, item, key):
    """(cq.Face, item) for an object-field face ref / plain face item."""
    if not isinstance(item, dict):
        raise FeatureError("Bad face reference")
    it = {k: v for k, v in item.items() if k != "kind"}
    faces = resolve_faces(state, {"items": [it]}, key)
    return next(iter(faces.values()))[0], it


def _clicked_point(face, it):
    """The item's clicked point q (else p), moved with the face: q + (centroid now - centroid when picked), so
    a point picked on a face follows it when a parameter moves the body."""
    q = np.asarray(it.get("q") if it.get("q") is not None else it.get("p"), float)
    if it.get("q") is not None and it.get("p") is not None:
        try:
            q = q + (_np(face.Center()) - np.asarray(it["p"], float))
        except Exception:  # noqa: BLE001
            pass
    return q


def _surface_point(face, p):
    """(point of the face's surface nearest p, unit outward normal there). At a singular point (a sphere's or
    cone's pole) the normal is the limit of the normals around it."""
    fw = face.wrapped
    sas = ShapeAnalysis_Surface(BRep_Tool.Surface_s(fw))
    uv = sas.ValueOfUV(gp_Pnt(*map(float, p)), 1e-7)
    prop = BRepGProp_Face(fw)
    p3, v = gp_Pnt(), gp_Vec()
    prop.Normal(uv.X(), uv.Y(), p3, v)
    P = np.array([p3.X(), p3.Y(), p3.Z()])
    if v.Magnitude() < 1e-12:
        # a pole is a whole iso-line of the parameter space: average the normals just off it, all round
        u0, u1, v0, v1 = prop.Bounds()
        e = 1e-4
        vin = uv.Y() + (e * (v1 - v0) if uv.Y() - v0 < (v1 - v0) / 2 else -e * (v1 - v0))
        uin = uv.X() + (e * (u1 - u0) if uv.X() - u0 < (u1 - u0) / 2 else -e * (u1 - u0))
        samples = [(u0 + (u1 - u0) * k / 16, vin) for k in range(16)] + [(uin, v0 + (v1 - v0) * k / 16) for k in range(16)]
        got = []
        for uu, vv in samples:
            q3, w = gp_Pnt(), gp_Vec()
            prop.Normal(uu, vv, q3, w)
            if w.Magnitude() > 1e-12:
                got.append((q3.Distance(p3), np.array([w.X(), w.Y(), w.Z()]) / w.Magnitude()))
        dmin = min((d for d, _w in got), default=0.0)
        acc = np.zeros(3)
        for d, w in got:
            if d <= 2 * dmin + 1e-12:   # only the samples right next to the singular point
                acc += w
        if np.linalg.norm(acc) < 1e-6:
            raise FeatureError("The face has no normal at that point – pick another point")
        return P, acc / np.linalg.norm(acc)
    return P, np.array([v.X(), v.Y(), v.Z()]) / v.Magnitude()


def _line_ref(state, ctx, spec, key, what="an edge, a sketch line or an axis"):
    """(origin, unit dir, display points or None) of a line reference (axis spec)."""
    if _empty(spec):
        raise FeatureError(f"Select {what}")
    tor = _torus_axis(state, spec, key)
    o, d = tor if tor else _axis_from_spec(state, ctx, spec)
    o, d = _np(o), _unit(_np(d))
    if d is None:
        raise FeatureError("The selected line has no direction")
    pts = None
    if isinstance(spec, dict):
        if "edge" in spec:
            e = next(iter(resolve_edges(state, [spec["edge"]], key).values()))[0]
            pts = [_np(e.startPoint()), _np(e.endPoint())] if e.geomType() == "LINE" else _edge_samples(e)
        elif "entity" in spec:
            pts = [o, o + d * _sketch_line_len(state, spec)]
        elif "face" in spec:
            try:
                pts = _edge_samples(_face_ref(state, spec["face"], key)[0])
            except FeatureError:
                pts = None
        elif "axis" in spec and spec["axis"] in state.cdisplay:
            dd = state.cdisplay[spec["axis"]]
            pts = [np.array(dd["a"]), np.array(dd["b"])]
    elif isinstance(spec, str) and spec in state.cdisplay:
        dd = state.cdisplay[spec]
        pts = [np.array(dd["a"]), np.array(dd["b"])]
    return o, d, pts


def _torus_axis(state, spec, key):
    """(origin, dir) when spec is {face: item} on a torus (Axis Through Cylinder/Cone/Torus), else None."""
    if not (isinstance(spec, dict) and isinstance(spec.get("face"), dict)):
        return None
    try:
        face, _it = _face_ref(state, spec["face"], key)
    except FeatureError:
        return None
    s = BRepAdaptor_Surface(face.wrapped)
    if s.GetType() != GeomAbs_Torus:
        return None
    ax = s.Torus().Axis()
    loc, dd = ax.Location(), ax.Direction()
    return cq.Vector(loc.X(), loc.Y(), loc.Z()), cq.Vector(dd.X(), dd.Y(), dd.Z())


def _sketch_line_len(state, spec):
    sk = state.sketches.get(spec.get("sketch"))
    try:
        ent = next(e for e in sk["data"]["entities"] if e["id"] == spec["entity"])
        a, b = (np.array(sk["data"]["points"][ent[k]], float) for k in ("p1", "p2"))
        return float(np.linalg.norm(b - a))
    except Exception:  # noqa: BLE001
        return 40.0


def _seg_on_line(o, d, pts, fallback=40.0):
    """Display segment (a, b) of the line (o, d) covering the projection of pts (else +-fallback/2 about o)."""
    if pts:
        t = [float((np.asarray(p) - o) @ d) for p in pts]
        lo, hi = min(t), max(t)
        if hi - lo < 1e-6:
            lo, hi = lo - fallback / 2, hi + fallback / 2
        pad = PAD * (hi - lo)
        return o + d * (lo - pad), o + d * (hi + pad)
    return o - d * fallback / 2, o + d * fallback / 2


def _vertex_point(state, ref, key):
    p = np.asarray(ref.get("p"), float)
    bodies = state.bodies
    if ref.get("body"):
        bodies = [b for b in bodies if b["id"] == ref["body"]] or bodies
    best = None
    for b in bodies:
        try:
            diag = b["shape"].BoundingBox().DiagonalLength
        except Exception:  # noqa: BLE001
            diag = 100.0
        tol = max(1.0, 0.05 * diag)
        for v in b["shape"].Vertices():
            q = np.array(v.toTuple(), float)
            dist = float(np.linalg.norm(q - p))
            if dist <= tol and (best is None or dist < best[0]):
                best = (dist, q)
    if best is None:
        raise ReferenceLost("Point reference lost – reselect (no vertex near "
                            f"({', '.join(_fmt(x) for x in p)}))", {key: [0]})
    return best[1]


def _center_point(state, ref, key):
    if ref.get("edge"):
        e = next(iter(resolve_edges(state, [ref["edge"]], key).values()))[0]
        c = BRepAdaptor_Curve(e.wrapped)
        if c.GetType() == GeomAbs_Circle:
            loc = c.Circle().Location()
        elif c.GetType() == GeomAbs_Ellipse:
            loc = c.Ellipse().Location()
        else:
            raise FeatureError("Pick a circular edge, a sphere or a torus for the centre point")
        return np.array([loc.X(), loc.Y(), loc.Z()])
    if ref.get("face"):
        face, _it = _face_ref(state, ref["face"], key)
        s = BRepAdaptor_Surface(face.wrapped)
        t = s.GetType()
        if t == GeomAbs_Sphere:
            loc = s.Sphere().Location()
        elif t == GeomAbs_Torus:
            loc = s.Torus().Location()
        elif t == GeomAbs_Plane:
            circ = [e for e in face.Edges() if BRepAdaptor_Curve(e.wrapped).GetType() == GeomAbs_Circle]
            if not circ:
                raise FeatureError("The face has no circular edge – pick a circular edge or face, a sphere or a torus")
            loc = BRepAdaptor_Curve(max(circ, key=lambda e: e.Length()).wrapped).Circle().Location()
        else:
            raise FeatureError("Pick a circular edge, a sphere or a torus for the centre point")
        return np.array([loc.X(), loc.Y(), loc.Z()])
    raise FeatureError("Select a circular edge, a sphere or a torus")


def _point(state, ctx, ref, key, what="a point"):
    """World point (np.array) of a point reference."""
    if _empty(ref):
        raise FeatureError(f"Select {what}")
    if isinstance(ref, (list, tuple)):
        if len(ref) != 3:
            raise FeatureError("A point needs three coordinates")
        return np.array([ctx.ev(v) for v in ref], float)
    if isinstance(ref, str):
        if ref.lower() == "origin":
            return np.zeros(3)
        if ref in state.points:
            return np.array(state.points[ref], float)
        raise FeatureError(f"Unknown point '{ref}'")
    if not isinstance(ref, dict):
        raise FeatureError("Bad point reference")
    kind = ref.get("kind")
    if kind == "cpoint":
        if ref.get("id") not in state.points:
            raise FeatureError(f"Construction point '{ref.get('id')}' not found")
        return np.array(state.points[ref["id"]], float)
    if kind == "origin":
        return np.zeros(3)
    if kind == "vertex":
        return _vertex_point(state, ref, key)
    if kind == "center":
        return _center_point(state, ref, key)
    if kind == "sketch":
        sk = state.sketches.get(ref.get("sketch"))
        if sk is None:
            raise FeatureError(f"Sketch '{ref.get('sketch')}' not found or failed")
        uv = sk["data"]["points"].get(ref.get("point"))
        if uv is None:
            raise ReferenceLost(f"Sketch point '{ref.get('point')}' no longer exists – reselect", {key: [0]})
        return _np(sk["plane"].to3d(float(uv[0]), float(uv[1])))
    raise FeatureError("Bad point reference")


# --------------------------------------------------------------------------- paths (along path)

def _along(state, ctx, f):
    """(point, unit tangent, path length) at the feature's distance along its path."""
    from .sweep import _chain, _path_edges, _wire
    path = f.get("path")
    if not isinstance(path, dict) or not (path.get("sketch") or path.get("edges")) \
            or (path.get("sketch") and path.get("entities") == []):
        raise FeatureError("Select a path (sketch curves or body edges)")
    edges, _closed = _chain(_path_edges(state, f), 1e-4)
    c = BRepAdaptor_CompCurve(_wire(edges).wrapped)
    L = GCPnts_AbscissaPoint.Length_s(c)
    if L < 1e-9:
        raise FeatureError("The path has zero length")
    kind = _extent_kind(f)
    a, b = c.FirstParameter(), c.LastParameter()
    if kind == "to":
        s = _path_abscissa(c, a, b, _point(state, ctx, f.get("toObject"), "toObject", "a reference point"))
        s += ctx.ev(f.get("toOffset"), 0)
    else:
        d = ctx.ev(f.get("distance"), 0)
        if kind == "proportional":
            s = d * L
        elif kind == "absolute":
            s = d
        else:
            raise FeatureError(f"Unknown distance type '{f.get('extentType')}' (use proportional, physical or to)")
    sc = min(max(s, 0.0), L)
    if sc <= 0:
        u = a
    elif sc >= L:
        u = b
    else:
        ap = GCPnts_AbscissaPoint(c, sc, a)
        if not ap.IsDone():
            raise FeatureError("Could not find that distance along the path")
        u = ap.Parameter()
    p, v = gp_Pnt(), gp_Vec()
    c.D1(u, p, v)
    t = _unit([v.X(), v.Y(), v.Z()])
    if t is None:
        raise FeatureError("The path has no tangent at that point")
    P = np.array([p.X(), p.Y(), p.Z()]) + t * (s - sc)   # past an end: continue along the end tangent
    return P, t, L, s


def _extent_kind(f):
    """Distance / Extent Type: proportional (0..1 of the path) | physical (mm; also 'absolute') |
    to (where the path passes nearest the reference point `toObject`, + `toOffset` mm along the path)."""
    kind = (f.get("extentType") or "proportional").lower()
    return {"physical": "absolute", "to_object": "to", "object": "to"}.get(kind, kind)


def _path_abscissa(c, a, b, p):
    """Arc length from the path start to the path point nearest p."""
    from OCP.Extrema import Extrema_ExtPC
    g = gp_Pnt(*map(float, p))
    best = None
    ext = Extrema_ExtPC(g, c)
    if ext.IsDone():
        for i in range(1, ext.NbExt() + 1):
            if best is None or ext.SquareDistance(i) < best[0]:
                best = (ext.SquareDistance(i), ext.Point(i).Parameter())
    for u in (a, b):  # the path ends are candidates too
        d2 = c.Value(u).SquareDistance(g)
        if best is None or d2 < best[0] - 1e-12:
            best = (d2, u)
    u = min(max(best[1], a), b)
    return GCPnts_AbscissaPoint.Length_s(c, a, u) if u > a else 0.0


def _path_handle(P, t, L, s, f):
    return {"path": {"point": P.tolist(), "tangent": t.tolist(), "length": L, "s": s, "kind": _extent_kind(f)}}


# --------------------------------------------------------------------------- planes

def f_plane(state, ctx, f):
    mode = f.get("mode") or "offset"
    if mode == "tangent_angle":
        mode = "angle"
    fn = _PLANE_MODES.get(mode)
    if fn is None:
        raise FeatureError(f"Unknown plane type '{mode}'")
    f = dict(f)
    f["_off"] = ctx.ev(f.get("offset"), 0) if mode != "midplane" else 0.0
    fn(state, ctx, f)


def _plane_offset(state, ctx, f):
    # a dialog starts with base null (nothing picked yet); old files without a base offset from XY
    base = _need(f, "base", "a plane or planar face") if "base" in f else "XY"
    pl, pts = _plane_ref(state, ctx, base)
    ang = ctx.ev(f.get("angle"), 0)
    if not ang:
        _set_plane(state, f, pl, pts)
        return
    # legacy tilt: offset, then rotate about the plane's x axis through its origin
    off = f.pop("_off")
    base = pl
    pl = pl.offset(off)
    a = math.radians(ang)
    n = pl.normal * math.cos(a) - pl.yDir * math.sin(a)
    pl = Plane(pl.origin, pl.xDir, n)
    _set_plane(state, f, pl, [p + off * base.normal for p in pts] if pts else None,
               ref={"offset": off, "offsetFrom": base.origin.tolist(), "normal": base.normal.tolist()})


def _plane_midplane(state, ctx, f):
    p1, pts1 = _plane_ref(state, ctx, _need(f, "base", "the first plane or face"))
    p2, pts2 = _plane_ref(state, ctx, _need(f, "base2", "the second plane or face"))
    n1, n2 = p1.normal, p2.normal
    d1, d2 = float(p1.origin @ n1), float(p2.origin @ n2)
    s = 1.0 if n1 @ n2 >= 0 else -1.0
    if abs(abs(n1 @ n2) - 1) < 1e-6:
        pl = Plane(p1.origin + n1 * ((s * d2 - d1) / 2), p1.xDir, n1)
    else:  # angle bisector through the intersection line
        A = np.array([n1, n2])
        x0 = np.linalg.lstsq(A, np.array([d1, d2]), rcond=None)[0]
        n = n1 - s * n2
        pl = Plane(x0, np.cross(n1, n2), n / np.linalg.norm(n))
    pts = (pts1 or []) + (pts2 or [])
    _set_plane(state, f, pl, pts or None)


def _plane_angle(state, ctx, f):
    o, d, seg = _line_ref(state, ctx, f.get("axis"), "axis")
    ref = resolve_plane(state, ctx, _plane_spec(f.get("base") or "XY"))
    n0 = ref.normal - (ref.normal @ d) * d
    if np.linalg.norm(n0) < 1e-9:
        n0 = np.cross(d, [0, 0, 1]) if abs(d[2]) < 0.9 else np.cross(d, [1, 0, 0])
    n0 = n0 / np.linalg.norm(n0)
    deg = ctx.ev(f.get("angle"), 0)
    a = math.radians(deg)
    n = n0 * math.cos(a) + np.cross(d, n0) * math.sin(a)
    pl = Plane(o, d, n)    # origin on the axis spec's origin (sketches on old planes keep their place)
    a0, b0 = _seg_on_line(o, d, seg)
    mid = (a0 + b0) / 2
    L = float(np.linalg.norm(b0 - a0))
    w = np.cross(n, d)
    zero = np.cross(n0, d)   # in-plane direction of the angle-0 plane
    if float(w @ zero) < 0:
        w = -w
    _set_plane(state, f, pl, [a0, b0, a0 + w * L * 0.7, b0 + w * L * 0.7],
               ref={"rot": {"origin": mid.tolist(), "axis": d.tolist(), "ref": zero.tolist(),
                            "radius": max(L * 0.45, 5.0)}, "angle": deg})


def _plane_tangent(state, ctx, f):
    face, it = _face_ref(state, _need(f, "face", "a cylindrical or conical face"), "face")
    s = BRepAdaptor_Surface(face.wrapped)
    if s.GetType() == GeomAbs_Cylinder:
        ax = s.Cylinder().Axis()
    elif s.GetType() == GeomAbs_Cone:
        ax = s.Cone().Axis()
    else:
        raise FeatureError("Pick a cylindrical or conical face for a tangent plane")
    loc, dd = ax.Location(), ax.Direction()
    o, d = np.array([loc.X(), loc.Y(), loc.Z()]), np.array([dd.X(), dd.Y(), dd.Z()])
    pts = _edge_samples(face)
    q = _clicked_point(face, it)
    foot = o + d * float((q - o) @ d)
    if not _empty(f.get("base")):
        ref = resolve_plane(state, ctx, _plane_spec(f["base"]))
        r0 = ref.normal - (ref.normal @ d) * d
        if np.linalg.norm(r0) < 1e-6:
            raise FeatureError("The reference plane is perpendicular to the face's axis – pick another reference")
    else:
        r0 = q - foot
        if np.linalg.norm(r0) < 1e-9:
            r0 = np.cross(d, [0, 0, 1]) if abs(d[2]) < 0.9 else np.cross(d, [1, 0, 0])
    r0 = r0 / np.linalg.norm(r0)
    deg = ctx.ev(f.get("angle"), 0)
    a = math.radians(deg)
    r = r0 * math.cos(a) + np.cross(d, r0) * math.sin(a)
    # the tangent line: surface point nearest a far point in direction r (cylinders and cones)
    size = float(np.ptp(np.array(pts), axis=0).max()) if pts else 50.0
    P, n = _surface_point(face, foot + r * (10 * size + 100))
    if n @ r < 0:
        n = -n
    pl = Plane(P, d, n)
    _set_plane(state, f, pl, [p + n * float((P - p) @ n) for p in pts],
               ref={"rot": {"origin": foot.tolist(), "axis": d.tolist(), "ref": r0.tolist(),
                            "radius": max(float(np.linalg.norm(P - foot)) * 1.5, 5.0)}, "angle": deg})


def _plane_two_edges(state, ctx, f):
    o1, d1, s1 = _line_ref(state, ctx, f.get("edge1"), "edge1", "the first edge or axis")
    o2, d2, s2 = _line_ref(state, ctx, f.get("edge2"), "edge2", "the second edge or axis")
    n = np.cross(d1, d2)
    if np.linalg.norm(n) < 1e-9:  # parallel: the plane through both lines
        n = np.cross(d1, o2 - o1)
        if np.linalg.norm(n) < LINE_TOL:
            raise FeatureError("The two edges are collinear – they do not define a plane")
    n = n / np.linalg.norm(n)
    gap = abs(float((o2 - o1) @ n))
    if gap > LINE_TOL:
        raise FeatureError(f"The two edges do not lie in one plane (they pass {_fmt(gap)} mm apart)")
    pts = (s1 or [o1 - d1 * 20, o1 + d1 * 20]) + (s2 or [o2 - d2 * 20, o2 + d2 * 20])
    _set_plane(state, f, Plane(o1, d1, n), pts)


def _plane_points(state, ctx, f):
    a, b, c = (_point(state, ctx, f.get(k), k, f"point {i + 1}") for i, k in enumerate(("p1", "p2", "p3")))
    n = np.cross(b - a, c - a)
    if np.linalg.norm(n) < 1e-9 * max(1.0, float(np.linalg.norm(b - a) * np.linalg.norm(c - a))):
        raise FeatureError("The three points are collinear")
    _set_plane(state, f, Plane(a, b - a, n), [a, b, c])


def _plane_tangent_at_point(state, ctx, f):
    face, it = _face_ref(state, _need(f, "face", "a face"), "face")
    if not _empty(f.get("point")):
        p = _point(state, ctx, f["point"], "point")
    else:
        p = _clicked_point(face, it)
    P, n = _surface_point(face, p)
    pl = Plane(P, _default_xdir(n), n)
    _set_plane(state, f, pl, [x + n * float((P - x) @ n) for x in _edge_samples(face)] + [P],
               ref={"point": P.tolist()})


def _plane_along_path(state, ctx, f):
    P, t, L, s = _along(state, ctx, f)
    pl = Plane(P, _default_xdir(t), t)
    size = min(max(0.35 * L, 10.0), 200.0)
    _set_plane(state, f, pl, None, disp={"center": P.tolist(), "size": [size, size]},
               ref=_path_handle(P, t, L, s, f))


_PLANE_MODES = {
    "offset": _plane_offset, "midplane": _plane_midplane, "angle": _plane_angle, "tangent": _plane_tangent,
    "two_edges": _plane_two_edges, "points": _plane_points, "tangent_at_point": _plane_tangent_at_point,
    "along_path": _plane_along_path,
}


# --------------------------------------------------------------------------- axes

def _set_axis(state, f, o, d, seg_pts, fallback=40.0):
    if f.get("flip"):
        d = -d
    a, b = _seg_on_line(o, d, seg_pts, fallback)
    state.axes[f["id"]] = (cq.Vector(*map(float, o)), cq.Vector(*map(float, d)))
    state.cdisplay[f["id"]] = {"a": a.tolist(), "b": b.tolist()}
    state.tools[f["id"]] = {"shape": None, "op": None, "targets": None,
                            "handles": {"kind": "axis", "origin": o.tolist(), "dir": d.tolist(),
                                        "a": a.tolist(), "b": b.tolist()}}


def _normal_at(state, ctx, ref, p, key):
    """(foot of p on the face / plane, unit normal there, display points) for an axis normal to a face."""
    if isinstance(ref, dict) and ref.get("kind") == "face" and ref.get("t") not in (None, "plane"):
        face, _it = _face_ref(state, ref, key)
        P, n = _surface_point(face, p)
        return P, n, _edge_samples(face)
    pl, pts = _plane_ref(state, ctx, ref)
    return p - pl.normal * float((p - pl.origin) @ pl.normal), pl.normal, pts


def f_axis(state, ctx, f):
    mode = f.get("mode")
    if mode == "ref":
        o, d, pts = _line_ref(state, ctx, f.get("ref"), "ref", "an edge, a sketch line or a cylindrical face")
        _set_axis(state, f, o, d, pts)
    elif mode == "points" or (mode is None and f.get("p1") is not None):
        a = _point(state, ctx, f.get("p1"), "p1", "the first point")
        b = _point(state, ctx, f.get("p2") if f.get("p2") is not None or mode else [0, 0, 1], "p2", "the second point")
        if np.linalg.norm(b - a) < 1e-9:
            raise FeatureError("Axis points coincide")
        _set_axis(state, f, a, (b - a) / np.linalg.norm(b - a), [a, b])
    elif mode in ("perp_at_point", "point_face"):
        ref = _need(f, "face", "a face or plane")
        if not _empty(f.get("point")):
            p = _point(state, ctx, f["point"], "point")
        elif mode == "perp_at_point" and isinstance(ref, dict) and ref.get("q") is not None:
            p = np.asarray(ref["q"], float)
            if ref.get("kind") == "face":
                p = _clicked_point(_face_ref(state, ref, "face")[0], ref)
        else:
            raise FeatureError("Select a point for the axis")
        P, n, pts = _normal_at(state, ctx, ref, p, "face")
        size = max(float(np.ptp(np.array(pts, float), axis=0).max()) * 0.5, 10.0) if pts else 20.0
        _set_axis(state, f, P, n, [P - n * size / 2, P + n * size / 2])
    elif mode == "two_planes":
        p1, pts1 = _plane_ref(state, ctx, _need(f, "base", "the first plane or face"))
        p2, pts2 = _plane_ref(state, ctx, _need(f, "base2", "the second plane or face"))
        d = np.cross(p1.normal, p2.normal)
        if np.linalg.norm(d) < 1e-9:
            raise FeatureError("The two planes are parallel – they do not intersect")
        d = d / np.linalg.norm(d)
        pts = (pts1 or []) + (pts2 or [])
        mid = np.mean(np.array(pts), axis=0) if pts else np.zeros(3)
        o = np.linalg.solve(np.array([p1.normal, p2.normal, d]),
                            np.array([p1.origin @ p1.normal, p2.origin @ p2.normal, mid @ d]))
        _set_axis(state, f, o, d, pts or None)
    elif mode == "face" or (mode is None and f.get("face")):
        o, d = _face_axis(state, f["face"])
        _set_axis(state, f, _np(o), _unit(_np(d)), None)
    elif mode == "edge" or (mode is None and f.get("edge")):
        o, d, pts = _line_ref(state, ctx, {"edge": f["edge"]}, "edge")
        _set_axis(state, f, o, d, pts)
    elif mode in (None, "origin", "dir"):
        o = _np(ctx.vec(f.get("origin"), (0, 0, 0)))
        d = _unit(_np(ctx.vec(f.get("dir"), (0, 0, 1))))
        if d is None:
            raise FeatureError("The axis direction is zero")
        _set_axis(state, f, o, d, None)
    else:
        raise FeatureError(f"Unknown axis type '{mode}'")


# --------------------------------------------------------------------------- points

def _set_point(state, f, p, extra=None):
    p = np.asarray(p, float)
    state.points[f["id"]] = p
    state.tools[f["id"]] = {"shape": None, "op": None, "targets": None,
                            "handles": {"kind": "point", "p": p.tolist(), **(extra or {})}}


def f_point(state, ctx, f):
    mode = f.get("mode") or "at"
    if mode in ("at", "vertex"):
        _set_point(state, f, _point(state, ctx, f.get("point"), "point", "a vertex or point"))
    elif mode == "center":
        ref = f.get("point")
        if _empty(ref):
            raise FeatureError("Select a circular edge, a sphere or a torus")
        if not (isinstance(ref, dict) and ref.get("kind") == "center"):
            raise FeatureError("Pick a circular edge, a sphere or a torus for the centre point")
        _set_point(state, f, _point(state, ctx, ref, "point"))
    elif mode == "coords":
        _set_point(state, f, _np(ctx.vec(f.get("position"), (0, 0, 0))))
    elif mode == "two_edges":
        o1, d1, _s1 = _line_ref(state, ctx, f.get("edge1"), "edge1", "the first edge or axis")
        o2, d2, _s2 = _line_ref(state, ctx, f.get("edge2"), "edge2", "the second edge or axis")
        n = np.cross(d1, d2)
        nn = float(n @ n)
        if nn < 1e-12:
            raise FeatureError("The two edges are parallel – they do not intersect")
        w = o2 - o1
        t1 = float(np.cross(w, d2) @ n) / nn
        t2 = float(np.cross(w, d1) @ n) / nn
        q1, q2 = o1 + t1 * d1, o2 + t2 * d2
        gap = float(np.linalg.norm(q2 - q1))
        if gap > LINE_TOL:
            raise FeatureError(f"The two edges do not intersect (they pass {_fmt(gap)} mm apart)")
        _set_point(state, f, (q1 + q2) / 2)
    elif mode == "three_planes":
        pls = [_plane_ref(state, ctx, _need(f, k, f"plane {i + 1}"))[0]
               for i, k in enumerate(("base", "base2", "base3"))]
        A = np.array([p.normal for p in pls])
        if abs(np.linalg.det(A)) < 1e-6:
            raise FeatureError("The three planes do not meet in one point (two are parallel or all share a line)")
        _set_point(state, f, np.linalg.solve(A, np.array([p.origin @ p.normal for p in pls])))
    elif mode == "edge_plane":
        o, d, _s = _line_ref(state, ctx, f.get("edge"), "edge")
        pl, _pts = _plane_ref(state, ctx, _need(f, "plane", "a plane or planar face"))
        den = float(d @ pl.normal)
        if abs(den) < 1e-9:
            raise FeatureError("The edge is parallel to the plane – they do not meet")
        _set_point(state, f, o + float((pl.origin - o) @ pl.normal) / den * d)
    elif mode == "along_path":
        P, t, L, s = _along(state, ctx, f)
        _set_point(state, f, P, _path_handle(P, t, L, s, f))
    else:
        raise FeatureError(f"Unknown point type '{mode}'")


HANDLERS = {"plane": f_plane, "axis": f_axis, "point": f_point}
