"""Point / frame references for Move (point to point / position) and Align (roadmap Stage 2 / 2G).

A reference is stored as a tagged dict (built by web/js/dialogs/fields/pointref.js) and re-resolved on every
rebuild, so a move "from this vertex to that circle centre" follows parameter changes:
  {kind: 'vertex', p, body, n: [normals of the faces meeting there]}
        the body vertex whose adjacent planar faces have those normals (a box corner is unique by its three
        normals, wherever the parameters put it); several such vertices: the one nearest p within
        max(1 mm, 5 % of the body diagonal); no signature: nearest vertex within that tolerance
  {kind: 'center', edge: <edge item>}     centre of a circular body edge (F2 edge signature)
  {kind: 'edge', edge: <edge item>}       an edge: point = its midpoint (circle: centre), direction = its
                                          direction (circle: its axis)
  {kind: 'face', face: <face item>}       a face: point = centroid (cylinder / cone: on the axis), direction =
                                          outward normal (planar) or axis (cylinder / cone)
  {kind: 'sketch', sketch, point}         a sketch point (follows the sketch's dimensions exactly)
  {kind: 'origin'}                        the world origin
  {kind: 'plane', name | id}              origin plane / construction plane: its origin and normal
  [x, y, z]                               a typed position (expressions allowed)
`resolve_frame` -> (point cq.Vector, direction cq.Vector | None, kind); a lost reference raises ReferenceLost with
`lost = {key: [0]}`.
"""
from __future__ import annotations

import cadquery as cq
from OCP.BRepAdaptor import BRepAdaptor_Curve, BRepAdaptor_Surface
from OCP.GeomAbs import GeomAbs_Circle, GeomAbs_Cone, GeomAbs_Cylinder, GeomAbs_Plane
from OCP.TopAbs import TopAbs_FACE, TopAbs_VERTEX
from OCP.TopExp import TopExp
from OCP.TopTools import TopTools_IndexedDataMapOfShapeListOfShape

from ..core.refs import ReferenceLost, resolve_edges, resolve_faces
from ..core.state import FeatureError
from ..sketchgeo import NAMED_PLANES, Plane

_SIG_COS = 0.995


def _vec(v):
    return cq.Vector(float(v[0]), float(v[1]), float(v[2]))


def _vertex_normals(shape):
    """[(cq.Vector point, [unit normals of the planar faces meeting there])] for every vertex of `shape`."""
    mp = TopTools_IndexedDataMapOfShapeListOfShape()
    TopExp.MapShapesAndAncestors_s(shape.wrapped, TopAbs_VERTEX, TopAbs_FACE, mp)
    out = []
    for i in range(1, mp.Extent() + 1):
        v = cq.Vertex(mp.FindKey(i))
        p = cq.Vector(v.X, v.Y, v.Z)
        ns = []
        for fs in mp.FindFromIndex(i):
            f = cq.Face(fs)
            if BRepAdaptor_Surface(f.wrapped).GetType() != GeomAbs_Plane:
                continue
            n = f.normalAt(p)
            if not any(n.dot(m) > _SIG_COS for m in ns):
                ns.append(n)
        out.append((p, ns))
    return out


def _resolve_vertex(state, ref, key):
    p = _vec(ref.get("p") or (0, 0, 0))
    bodies = state.bodies
    if ref.get("body"):
        bodies = [b for b in state.bodies if b["id"] == ref["body"] or b["name"] == ref["body"]] or state.bodies
    sig = [_vec(n).normalized() for n in (ref.get("n") or []) if any(abs(float(c)) > 1e-9 for c in n)]
    cands = []
    for b in bodies:
        diag = b["shape"].BoundingBox().DiagonalLength
        for q, ns in _vertex_normals(b["shape"]):
            match = bool(sig) and len(ns) == len(sig) and all(any(s.dot(m) > _SIG_COS for m in ns) for s in sig)
            cands.append(((q - p).Length, match, q, max(1.0, 0.05 * diag)))
    if not cands:
        raise ReferenceLost("Point reference lost – there is no body vertex to snap to; reselect", {key: [0]})
    matched = sorted([c for c in cands if c[1]], key=lambda c: c[0])
    if len(matched) == 1:
        return matched[0][2]          # unique by its faces: found wherever the parameters moved it
    pool = matched or sorted(cands, key=lambda c: c[0])
    best = pool[0]
    if best[0] > best[3]:
        raise ReferenceLost("Point reference lost – the vertex moved or no longer exists; reselect", {key: [0]})
    if len(pool) > 1 and pool[1][0] - best[0] < 1e-6 and (pool[1][2] - best[2]).Length > 1e-6:
        raise ReferenceLost("Point reference lost (ambiguous) – reselect", {key: [0]})
    return best[2]


def _edge_frame(state, item, key):
    edges = resolve_edges(state, [item], key)
    e = next(iter(edges.values()))[0]
    c = BRepAdaptor_Curve(e.wrapped)
    if c.GetType() == GeomAbs_Circle:
        ax = c.Circle().Axis()
        loc, d = ax.Location(), ax.Direction()
        return cq.Vector(loc.X(), loc.Y(), loc.Z()), cq.Vector(d.X(), d.Y(), d.Z()), "circle"
    a, b = e.startPoint(), e.endPoint()
    mid = e.positionAt(0.5)
    d = b - a
    return mid, (d.normalized() if d.Length > 1e-9 else None), "edge"


def _face_frame(state, item, key):
    faces = resolve_faces(state, {"items": [item]}, key)
    f = next(iter(faces.values()))[0]
    s = BRepAdaptor_Surface(f.wrapped)
    c = f.Center()
    if s.GetType() in (GeomAbs_Cylinder, GeomAbs_Cone):
        ax = (s.Cylinder() if s.GetType() == GeomAbs_Cylinder else s.Cone()).Axis()
        loc, d = ax.Location(), ax.Direction()
        o, dv = cq.Vector(loc.X(), loc.Y(), loc.Z()), cq.Vector(d.X(), d.Y(), d.Z())
        return o + dv * (c - o).dot(dv), dv, "axis"
    return c, f.normalAt(c), "face"


def resolve_frame(state, ctx, ref, key="point", label="point"):
    """(point, direction | None, kind) of a reference (see the module doc)."""
    if ref is None or ref == "" or ref == {} or ref == []:
        raise FeatureError(f"Select the {label}")
    if isinstance(ref, (list, tuple)):
        if len(ref) != 3:
            raise FeatureError(f"The {label} needs three coordinates")
        return ctx.vec(ref), None, "position"
    if not isinstance(ref, dict):
        raise FeatureError(f"Bad {label} reference")
    k = ref.get("kind")
    if k == "origin":
        return cq.Vector(0, 0, 0), None, "point"
    if k == "vertex":
        return _resolve_vertex(state, ref, key), None, "point"
    if k == "center":
        o, d, _t = _edge_frame(state, ref.get("edge") or {}, key)
        return o, d, "circle"
    if k == "edge":
        return _edge_frame(state, ref.get("edge") or {}, key)
    if k == "face":   # {kind, face: item} (pointref field) or the flat object-field form {kind, p, n, ...}
        item = ref.get("face") or {x: v for x, v in ref.items() if x != "kind"}
        return _face_frame(state, item, key)
    if k == "sketch":
        sk = state.sketches.get(ref.get("sketch"))
        if sk is not None and sk.get("data", {}).get("points") is None:
            raise ReferenceLost(f"Sketch '{ref.get('sketch')}' of the {label} did not solve", {key: [0]})
        if sk is None:
            raise ReferenceLost(f"Sketch '{ref.get('sketch')}' of the {label} not found", {key: [0]})
        uv = (sk["data"].get("points") or {}).get(ref.get("point"))
        if uv is None:
            raise ReferenceLost(f"Sketch point '{ref.get('point')}' of the {label} no longer exists", {key: [0]})
        return sk["plane"].to3d(float(uv[0]), float(uv[1])), None, "point"
    if k == "plane":
        if ref.get("name"):
            nm = str(ref["name"]).upper()
            if nm not in NAMED_PLANES:
                raise FeatureError(f"Unknown plane '{ref['name']}'")
            pl = Plane.from_dict(NAMED_PLANES[nm])
        else:
            pl = state.planes.get(ref.get("id"))
            if pl is None:
                raise ReferenceLost(f"Construction plane '{ref.get('id')}' not found", {key: [0]})
        return cq.Vector(*pl.origin), cq.Vector(*pl.normal), "face"
    raise FeatureError(f"Unknown {label} reference kind '{k}'")


def resolve_point(state, ctx, ref, key="point", label="point"):
    return resolve_frame(state, ctx, ref, key, label)[0]
