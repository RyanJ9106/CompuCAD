"""Persistent face names ("topological naming", roadmap Stage 3 / 3.0).

Every face of every body carries one or more *tags*: strings that say which feature made the face and in
which role. They are kept on the body dict as `b["naming"] = (shape, tags)`, where `tags[i]` is a tuple of
strings for face i of `shape` in `TopExp.MapShapes(shape, FACE)` order (the order `mesh_shape` sends to the
viewer). The first tag of a face is its primary name.

Tag grammar
-----------
    <fid>/<role>            role names, e.g.  b1/top   ex1/side/l3   ex1/start   rv1/end   sh1/inner(b1/top)
    <tag>#k                 piece k (1-based) of a face that a later feature split into several faces
    <tag>@<label>           the copy of a face made by a pattern / mirror instance or a body copy
A face that a feature merged from several tagged faces keeps all their tags (union, oldest first).
`family(tag)` strips the `#k` piece suffixes: every piece of a split face is in the same family.

Roles given on creation
-----------------------
- primitives: box top/bottom/left/right/front/back (+Z/-Z/-X/+X/-Y/+Y), cylinder/cone side/top/bottom
  (top = along the direction), sphere/torus surface;
- swept tools (extrude, revolve, sweep, loft, rib, thicken, coil, ...): `start` (profile end), `end`
  (far end), `side/<sketch entity id>` (the face swept from that sketch curve; a body-face profile names
  the curve by the tag of the body face across that edge), several faces for one curve -> `#k`;
- hole: `wall`, `floor`, `tip`, `cbore`, `csink` ...; thread / coil: `thread`.
Faces with no explicit role (fillet blends, shell inner walls, the result of a script) are named after
their history by `propagate`.

How tags move from feature to feature (`propagate`, run by rebuild() after every feature)
---------------------------------------------------------------------------------------------
Sources are the bodies before the feature plus every shape a handler registered with `register` during
the feature (tool bodies with their role tags, transformed copies). For each body the feature changed:
1. a face that is the very same OCCT face as a source face keeps its tags (BRepAlgoAPI / fillet / offset
   makers keep untouched faces);
2. a face on the same surface as a source face that was modified (trimmed, split, merged, copied by
   ShapeFix) and overlapping it gets its tags ("Modified" without needing each maker's history);
   one source face split into several result faces -> `#k` pieces in a deterministic order;
3. a body with no face kept (move / mirror / scale copies) whose faces match a source body face for face
   (same count, surface types and area ratios) gets that body's tags in order;
4. a face whose surface moved (press pull, draft, delete face) takes the tags of the vanished source face
   of the same type with the same tagged neighbours;
5. anything else is new: `<fid>/<role>(<neighbour families>)` (role from the feature type: blend for
   fillets, chamfer, inner for shells, ...), an offset of a tagged face `<fid>/off(<tag>)`, else
   `<fid>/f<k>` in face order.

Edges are named by their two adjacent faces: `[tagA, tagB]` (+ the geometric signature to choose when the
pair shares several edges).

References (cad/core/refs.py) look the tag up first and use the geometric signature only to choose among
the faces of one tag family; a tag whose feature still exists but which no face carries any more means the
face was removed, and the reference is lost (no silent re-binding to a nearby face).
"""
from __future__ import annotations

import hashlib
import itertools
import math
import re
from collections import OrderedDict

import numpy as np
from OCP.BRep import BRep_Tool
from OCP.BRepAdaptor import BRepAdaptor_Surface
from OCP.BRepClass import BRepClass_FaceClassifier
from OCP.BRepGProp import BRepGProp, BRepGProp_Face
from OCP.BRepTools import BRepTools
from OCP.GeomAbs import (GeomAbs_Cone, GeomAbs_Cylinder, GeomAbs_Plane, GeomAbs_Sphere, GeomAbs_Torus)
from OCP.GProp import GProp_GProps
from OCP.TopAbs import TopAbs_EDGE, TopAbs_FACE, TopAbs_IN, TopAbs_ON, TopAbs_REVERSED
from OCP.TopExp import TopExp
from OCP.TopoDS import TopoDS
from OCP.TopTools import TopTools_IndexedMapOfShape
from OCP.gp import gp_Pnt, gp_Pnt2d, gp_Vec, gp_Vec2d

import os

# FORGE_NAMING=0 switches face naming off (benchmarks / emergencies): references then use the F2 signature only
ENABLED = os.environ.get("FORGE_NAMING", "1") != "0"

LIN_TOL = 1e-5        # mm: "same surface"
ANG_TOL = 1e-7        # 1 - |cos|: "same direction"
CLASS_TOL = 1e-4      # mm: point-in-face classification
MAX_TAG_LEN = 160

_PIECE = re.compile(r"#\d+")


def family(tag):
    """The tag without its split-piece suffixes (`b1/top#2` -> `b1/top`)."""
    return _PIECE.sub("", tag) if tag and "#" in tag else tag


def root(tag):
    """The feature id that created the face (`ex1/side/l3@2` -> `ex1`)."""
    return tag.split("/", 1)[0].split("@", 1)[0] if tag else ""


# --------------------------------------------------------------------------- face lists

_FACES: "OrderedDict[int, list]" = OrderedDict()   # hash(TopoDS_Shape) -> [(shape, [faces])]


def faces_of(shape):
    """Faces of a cq / OCCT shape in TopExp.MapShapes order (memoised)."""
    w = getattr(shape, "wrapped", shape)
    k = hash(w)
    lst = _FACES.get(k)
    if lst:
        for s, fl in lst:
            if s.IsSame(w):
                _FACES.move_to_end(k)
                return fl
    m = TopTools_IndexedMapOfShape()
    TopExp.MapShapes_s(w, TopAbs_FACE, m)
    fl = [TopoDS.Face_s(m.FindKey(i)) for i in range(1, m.Extent() + 1)]
    _FACES.setdefault(k, []).append((w, fl))
    _FACES.move_to_end(k)
    while len(_FACES) > 512:
        _FACES.popitem(last=False)
    return fl


_EFI: "OrderedDict[int, list]" = OrderedDict()


def edge_face_index(shape):
    """{hash(edge): [face indices]} for a shape (faces_of order; seam edges list their face once). Built by
    exploring each face's edges: iterating OCCT ancestor lists from Python is ~100x slower. Memoised."""
    w = getattr(shape, "wrapped", shape)
    k = hash(w)
    for s, d in _EFI.get(k, ()):
        if s.IsSame(w):
            _EFI.move_to_end(k)
            return d
    from OCP.TopExp import TopExp_Explorer
    d = {}
    for i, f in enumerate(faces_of(w)):
        exp = TopExp_Explorer(f, TopAbs_EDGE)
        while exp.More():
            lst = d.setdefault(hash(exp.Current()), [])
            if i not in lst:
                lst.append(i)
            exp.Next()
    _EFI.setdefault(k, []).append((w, d))
    _EFI.move_to_end(k)
    while len(_EFI) > 256:
        _EFI.popitem(last=False)
    return d


def neighbours(shape, faces=None):
    """face index -> set of adjacent face indices (sharing an edge)."""
    n = len(faces_of(shape))
    out = [set() for _ in range(n)]
    for ids in edge_face_index(shape).values():
        if len(ids) > 1:
            for a in ids:
                out[a].update(x for x in ids if x != a)
    return out


# --------------------------------------------------------------------------- body tags

def body_tags(b):
    """The tags of body `b` (tuple per face) or None when they are missing / stale."""
    nm = b.get("naming") if isinstance(b, dict) else None
    if not nm:
        return None
    shp = b.get("shape")
    if shp is None:
        return None
    if nm[0] is shp or nm[0].wrapped.IsSame(shp.wrapped):
        return nm[1]
    return None


def set_body_tags(b, tags):
    b["naming"] = (b["shape"], tuple(tuple(t) for t in tags))


def face_tags(b, face):
    """Tags of one face (cq.Face or TopoDS_Face) of body b: tuple (maybe empty)."""
    tags = body_tags(b)
    if tags is None:
        return ()
    w = getattr(face, "wrapped", face)
    for i, f in enumerate(faces_of(b["shape"])):
        if f.IsSame(w):
            return tags[i] if i < len(tags) else ()
    return ()


def primary_tags(b):
    """[primary tag or None] per face of body b (payload)."""
    tags = body_tags(b)
    if tags is None:
        return None
    return [t[0] if t else None for t in tags]


# --------------------------------------------------------------------------- registry of tagged shapes

_REG: "OrderedDict[int, list]" = OrderedDict()   # hash(TopoDS_Shape) -> [(shape, tags, seq)]
_SEQ = itertools.count(1)
_CUR = {"state": None, "seq0": 0}


def register(shape, tags):
    """Remember the face tags of a (tool / copy) shape: tags[i] = str or tuple for face i (faces_of order).
    Shapes registered while a feature runs are sources for that feature's propagate()."""
    if shape is None or tags is None or not ENABLED:
        return
    w = getattr(shape, "wrapped", shape)
    tt = tuple((t,) if isinstance(t, str) else tuple(t or ()) for t in tags)
    k = hash(w)
    lst = [e for e in _REG.get(k, []) if not e[0].IsSame(w)]
    lst.append((w, tt, next(_SEQ)))
    _REG[k] = lst
    _REG.move_to_end(k)
    while len(_REG) > 4096:
        _REG.popitem(last=False)
    st = _CUR["state"]
    if st is not None:
        st.__dict__.setdefault("naming_src", []).append((w, tt))


def lookup(shape, state=None):
    """Registered tags of `shape` (tuple per face) or None. Also finds body shapes and tool entries of `state`
    (default: the state of the feature being rebuilt)."""
    if shape is None:
        return None
    w = getattr(shape, "wrapped", shape)
    for e in _REG.get(hash(w), ()):
        if e[0].IsSame(w):
            return e[1]
    st = state if state is not None else _CUR["state"]
    if st is not None:
        for b in st.bodies:
            if b.get("shape") is not None and b["shape"].wrapped.IsSame(w):
                return body_tags(b)
        for ent in (st.tools or {}).values():
            if isinstance(ent, dict) and ent.get("tags") and ent.get("shape") is not None:
                try:
                    if ent["shape"].wrapped.IsSame(w):
                        return ent["tags"]
                except AttributeError:
                    pass
    return None


def suffixed(tags, sfx):
    """Tags with a copy suffix `@sfx` on every name."""
    return tuple(tuple(f"{t}@{sfx}" for t in tt) for tt in tags)


def carry(src, dst, sfx=None):
    """`dst` is `src` transformed (same topology, same face order): give it src's tags (+ `@sfx`)."""
    tags = lookup(src)
    if tags is None:
        return None
    try:
        if len(faces_of(dst)) != len(tags):
            return None
    except Exception:  # noqa: BLE001
        return None
    if sfx:
        tags = suffixed(tags, sfx)
    register(dst, tags)
    return tags


def begin_feature(state):
    """rebuild(): a feature starts running on `state`."""
    _CUR["state"] = state
    state.naming_src = []


def end_feature():
    _CUR["state"] = None


def earlier_features():
    """Ids of the features before the one being rebuilt (their faces have been named), or None outside a
    rebuild."""
    st = _CUR["state"]
    if st is None:
        return None
    feats = getattr(st, "feature_list", None)
    cur = getattr(st, "feature", None)
    if not feats or not isinstance(cur, dict):
        return None
    out = set()
    for g in feats:
        if g is cur or g.get("id") == cur.get("id"):
            break
        if g.get("id"):
            out.add(str(g["id"]))
    return out


# --------------------------------------------------------------------------- geometry helpers

_SAMPLE: "OrderedDict[int, list]" = OrderedDict()


def _surf(face):
    return BRepAdaptor_Surface(face)


def _canon(d):
    """Unit direction with a canonical sign (axis / unsigned normal)."""
    d = np.asarray(d, float)
    n = np.linalg.norm(d)
    if n < 1e-12:
        return d
    d = d / n
    for c in d:
        if abs(c) > 1e-9:
            return d if c > 0 else -d
    return d


def _xyz(p):
    return np.array([p.X(), p.Y(), p.Z()])


_DESC: "OrderedDict[int, list]" = OrderedDict()


def descriptor(face):
    """(type, params) of the face's underlying surface, orientation-free (memoised)."""
    k = hash(face)
    for f, d in _DESC.get(k, ()):
        if f.IsSame(face):
            return d
    d = _descriptor(face)
    _DESC.setdefault(k, []).append((face, d))
    while len(_DESC) > 8192:
        _DESC.popitem(last=False)
    return d


def _descriptor(face):
    s = _surf(face)
    t = s.GetType()
    try:
        if t == GeomAbs_Plane:
            pl = s.Plane()
            n = _canon(_xyz(pl.Axis().Direction()))
            return ("plane", np.concatenate([n, [float(n @ _xyz(pl.Location()))]]))
        if t == GeomAbs_Cylinder:
            c = s.Cylinder()
            a = _canon(_xyz(c.Axis().Direction()))
            o = _xyz(c.Axis().Location())
            o = o - (o @ a) * a
            return ("cylinder", np.concatenate([a, o, [c.Radius()]]))
        if t == GeomAbs_Cone:
            c = s.Cone()
            a = _canon(_xyz(c.Axis().Direction()))
            return ("cone", np.concatenate([a, _xyz(c.Apex()), [abs(c.SemiAngle())]]))
        if t == GeomAbs_Sphere:
            c = s.Sphere()
            return ("sphere", np.concatenate([_xyz(c.Location()), [c.Radius()]]))
        if t == GeomAbs_Torus:
            c = s.Torus()
            a = _canon(_xyz(c.Axis().Direction()))
            return ("torus", np.concatenate([a, _xyz(c.Location()), [c.MajorRadius(), c.MinorRadius()]]))
    except Exception:  # noqa: BLE001
        pass
    return ("other:%d" % int(t), None)


def _same_desc(d1, d2, scale):
    if d1[0] != d2[0]:
        return False
    if d1[1] is None or d2[1] is None:
        return True          # free-form: decided by the overlap test
    a, b = d1[1], d2[1]
    tol = LIN_TOL * max(1.0, scale * 1e-3)
    t = d1[0]
    if t in ("plane", "cylinder", "cone", "torus"):
        if 1 - abs(float(a[:3] @ b[:3])) > ANG_TOL:
            return False
        return bool(np.all(np.abs(a[3:] - b[3:]) <= tol))
    return bool(np.all(np.abs(a - b) <= tol))


def sample_point(face):
    """A 3D point strictly inside the face (memoised)."""
    k = hash(face)
    for f, p in _SAMPLE.get(k, ()):
        if f.IsSame(face):
            return p
    p = _inner_point(face)
    _SAMPLE.setdefault(k, []).append((face, p))
    while len(_SAMPLE) > 4096:
        _SAMPLE.popitem(last=False)
    return p


def _inner_point(face):
    s = _surf(face)
    try:
        u0, u1, v0, v1 = BRepTools.UVBounds_s(face)
    except Exception:  # noqa: BLE001
        u0, u1, v0, v1 = s.FirstUParameter(), s.LastUParameter(), s.FirstVParameter(), s.LastVParameter()
    tol = 1e-7
    try:   # one 2D classifier per face (much cheaper than a BRepClass_FaceClassifier per candidate)
        from OCP.BRepTopAdaptor import BRepTopAdaptor_FClass2d
        fcl = BRepTopAdaptor_FClass2d(face, tol)
        state_of = lambda u, v: fcl.Perform(gp_Pnt2d(u, v))  # noqa: E731
    except Exception:  # noqa: BLE001
        state_of = lambda u, v: BRepClass_FaceClassifier(face, gp_Pnt2d(u, v), tol).State()  # noqa: E731
    cands = []
    for i in range(1, 8):
        for j in range(1, 8):
            fu, fv = i / 8.0, j / 8.0
            cands.append(((fu - .5) ** 2 + (fv - .5) ** 2, fu, fv))
    cands.sort()
    for _d, fu, fv in cands:
        u, v = u0 + fu * (u1 - u0), v0 + fv * (v1 - v0)
        try:
            if state_of(u, v) == TopAbs_IN:
                return _xyz(s.Value(u, v))
        except Exception:  # noqa: BLE001
            break
    # rings / thin faces: just inside an edge (step off the middle of a boundary pcurve)
    try:
        from OCP.BRepAdaptor import BRepAdaptor_Curve2d
        from OCP.TopExp import TopExp_Explorer
        ext = max(u1 - u0, v1 - v0, 1e-9)
        exp = TopExp_Explorer(face, TopAbs_EDGE)
        tries = 0
        while exp.More() and tries < 6:
            e = TopoDS.Edge_s(exp.Current())
            exp.Next()
            tries += 1
            c2 = BRepAdaptor_Curve2d(e, face)
            t = (c2.FirstParameter() + c2.LastParameter()) / 2
            p2, d2 = gp_Pnt2d(), gp_Vec2d()
            c2.D1(t, p2, d2)
            ln = math.hypot(d2.X(), d2.Y())
            if ln < 1e-14:
                continue
            nx, ny = -d2.Y() / ln, d2.X() / ln
            for step in (1e-2, 1e-3, 1e-4):
                for sg in (1, -1):
                    u, v = p2.X() + sg * nx * step * ext, p2.Y() + sg * ny * step * ext
                    if state_of(u, v) == TopAbs_IN:
                        return _xyz(s.Value(u, v))
    except Exception:  # noqa: BLE001
        pass
    # odd faces: centre of the largest mesh triangle
    try:
        import cadquery as cq
        from ..sketchgeo import _sample_point
        return np.asarray(_sample_point(cq.Face(face)), float)
    except Exception:  # noqa: BLE001
        props = GProp_GProps()
        BRepGProp.SurfaceProperties_s(face, props)
        return _xyz(props.CentreOfMass())


def _inside(face, p):
    try:
        c = BRepClass_FaceClassifier(face, gp_Pnt(*map(float, p)), CLASS_TOL)
        return c.State() in (TopAbs_IN, TopAbs_ON)
    except Exception:  # noqa: BLE001
        return False


def _on_surface(face, p, tol):
    """Point p lies on the face (distance check, for free-form surfaces)."""
    from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeVertex
    from OCP.BRepExtrema import BRepExtrema_DistShapeShape
    v = BRepBuilderAPI_MakeVertex(gp_Pnt(*map(float, p))).Vertex()
    d = BRepExtrema_DistShapeShape(v, face)
    return d.IsDone() and d.Value() <= tol


def _boxes_apart(fa, fb, tol):
    a, b = _box_cached(fa), _box_cached(fb)
    if a is None or b is None:
        return False
    return bool(np.any(a[0] > b[1] + tol) or np.any(b[0] > a[1] + tol))


_BOX: "OrderedDict[int, list]" = OrderedDict()


def _box_cached(face):
    k = hash(face)
    for f, bx in _BOX.get(k, ()):
        if f.IsSame(face):
            return bx
    bx = _box(face)
    _BOX.setdefault(k, []).append((face, bx))
    while len(_BOX) > 8192:
        _BOX.popitem(last=False)
    return bx


def _overlap(fa, da, fb, db, scale):
    """Faces on the same surface share area (a sample point of one lies in the other)."""
    if _boxes_apart(fa, fb, 1e-4 * max(1.0, scale * 1e-3)):
        return False
    pa = sample_point(fa)
    if da[1] is None and not _on_surface(fb, pa, 1e-4 * max(1.0, scale * 1e-3)):
        pb = sample_point(fb)
        return _on_surface(fa, pb, 1e-4 * max(1.0, scale * 1e-3)) and _inside(fa, pb)
    tol = 1e-4 * max(1.0, scale * 1e-3) + CLASS_TOL
    if _pt_in_box(pa, _box_cached(fb), tol) and _inside(fb, pa):
        return True
    pb = sample_point(fb)
    return _pt_in_box(pb, _box_cached(fa), tol) and _inside(fa, pb)


def _pt_in_box(p, bx, tol):
    """Cheap pre-check before a face classifier: p lies in the (tol-grown) box (no box = unknown = True)."""
    if bx is None:
        return True
    return bool(np.all(p >= bx[0] - tol) and np.all(p <= bx[1] + tol))


def area(face):
    props = GProp_GProps()
    BRepGProp.SurfaceProperties_s(face, props)
    return props.Mass()


def outward_normal(face, p=None):
    """Outward unit normal of a face at its sample point (or at the point of the face nearest p)."""
    s = _surf(face)
    try:
        from OCP.ShapeAnalysis import ShapeAnalysis_Surface
        q = sample_point(face) if p is None else p
        uv = ShapeAnalysis_Surface(BRep_Tool.Surface_s(face)).ValueOfUV(gp_Pnt(*map(float, q)), 1e-6)
        pnt, vec = gp_Pnt(), gp_Vec()
        BRepGProp_Face(face).Normal(uv.X(), uv.Y(), pnt, vec)
        if vec.Magnitude() > 1e-12:
            n = _xyz(vec) / vec.Magnitude()
            return n
    except Exception:  # noqa: BLE001
        pass
    if s.GetType() == GeomAbs_Plane:
        n = _xyz(s.Plane().Axis().Direction())
        return -n if face.Orientation() == TopAbs_REVERSED else n
    return np.zeros(3)


def _centroid(face):
    props = GProp_GProps()
    BRepGProp.SurfaceProperties_s(face, props)
    return _xyz(props.CentreOfMass())


def _order_key(face):
    c = _centroid(face)
    return tuple(round(float(x), 4) for x in c)


def _shorten(tag):
    if len(tag) <= MAX_TAG_LEN:
        return tag
    h = hashlib.sha1(tag.encode()).hexdigest()[:12]
    head = tag.split("(", 1)[0]
    return f"{head}(~{h})"


# --------------------------------------------------------------------------- role tagging helpers

def tag_by_normal(shape, fid, names):
    """Tags from the outward normal of planar faces. names: [(direction, role)], first match wins
    (cos > 0.999); other faces get `default`-style roles from the next helpers."""
    out = []
    for f in faces_of(shape):
        n = outward_normal(f)
        role = None
        for d, r in names:
            if float(np.asarray(d, float) @ n) > 0.999:
                role = r
                break
        out.append(role)
    return out


def primitive_tags(shape, fid, kind, direction=(0, 0, 1)):
    """Fixed role tags for box / cylinder / cone / sphere / torus solids."""
    d = np.asarray(direction, float)
    d = d / (np.linalg.norm(d) or 1)
    tags = []
    for f in faces_of(shape):
        s = _surf(f)
        t = s.GetType()
        if kind == "box":
            n = outward_normal(f)
            role = "face"
            for v, r in (((0, 0, 1), "top"), ((0, 0, -1), "bottom"), ((-1, 0, 0), "left"), ((1, 0, 0), "right"),
                         ((0, -1, 0), "front"), ((0, 1, 0), "back")):
                if float(np.asarray(v, float) @ n) > 0.999:
                    role = r
                    break
        elif t == GeomAbs_Plane:
            n = outward_normal(f)
            role = "top" if float(n @ d) > 0 else "bottom"
        elif kind in ("cylinder", "cone"):
            role = "side"
        else:
            role = "surface"
        tags.append(f"{fid}/{role}")
    return _dedupe(tags, faces_of(shape))


def _dedupe(tags, faces):
    """Make repeated names unique with #k in a deterministic (centroid) order."""
    groups = {}
    for i, t in enumerate(tags):
        groups.setdefault(t, []).append(i)
    out = list(tags)
    for t, idx in groups.items():
        if len(idx) > 1 and t is not None:
            idx = sorted(idx, key=lambda i: _order_key(faces[i]))
            for k, i in enumerate(idx, 1):
                out[i] = f"{t}#{k}"
    return out


def curve_samples(edge, k=(0.3, 0.5, 0.7)):
    """Sample points along an edge (cq.Edge / TopoDS_Edge)."""
    from OCP.BRepAdaptor import BRepAdaptor_Curve
    c = BRepAdaptor_Curve(getattr(edge, "wrapped", edge))
    a, b = c.FirstParameter(), c.LastParameter()
    return [_xyz(c.Value(a + t * (b - a))) for t in k]


def _box(face):
    from OCP.Bnd import Bnd_Box
    from OCP.BRepBndLib import BRepBndLib
    b = Bnd_Box()
    BRepBndLib.Add_s(face, b)
    if b.IsVoid():
        return None
    x0, y0, z0, x1, y1, z1 = b.Get()
    return np.array([x0, y0, z0]), np.array([x1, y1, z1])


def _pt_box_dist(p, box):
    if box is None:
        return 0.0
    lo, hi = box
    return float(np.linalg.norm(np.maximum(0, np.maximum(lo - p, p - hi))))


def _line_box_dist(p, n, box):
    """Lower bound of the distance from the line (p, n) to a box."""
    if box is None:
        return 0.0
    lo, hi = box
    c = (lo + hi) / 2
    v = c - p
    d = float(np.linalg.norm(v - (v @ n) * n))
    return d - float(np.linalg.norm(hi - lo)) / 2


def _dist_point_face(p, face):
    from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeVertex
    from OCP.BRepExtrema import BRepExtrema_DistShapeShape
    v = BRepBuilderAPI_MakeVertex(gp_Pnt(*map(float, p))).Vertex()
    d = BRepExtrema_DistShapeShape(v, face)
    return d.Value() if d.IsDone() else 1e18


def _dist_line_face(p, n, L, face):
    """Distance from the segment p - L n .. p + L n to the face, and the face normal at the closest point."""
    from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeEdge
    from OCP.BRepExtrema import BRepExtrema_DistShapeShape
    a, b = p - L * n, p + L * n
    e = BRepBuilderAPI_MakeEdge(gp_Pnt(*map(float, a)), gp_Pnt(*map(float, b))).Edge()
    d = BRepExtrema_DistShapeShape(e, face)
    if not d.IsDone() or d.NbSolution() < 1:
        return 1e18, None
    q = _xyz(d.PointOnShape2(1))
    return d.Value(), outward_normal(face, q)


def swept_tags(shape, fid, curves, n=None, start=None, along=False, extra_tol=0.0, end_name="end"):
    """Role tags for a tool swept from a profile.

    curves: [(name, [sample points])] - the profile curves (sketch entity ids or neighbour tags);
    n: sweep direction at the profile (extrude direction; None = not a straight sweep);
    start: (point, normal) of the profile plane (revolve / sweep / loft start cap), optional;
    along: test each curve sample by a line along n (extrudes with a start offset / both sides);
    extra_tol: also accept curves this far from a face (thin extrude walls, rib sides).
    Caps: faces whose outward normal is (anti)parallel to n -> start (against n) / end (along n); with `start`
    given: faces in the start plane -> start. Sides: the face holding a curve's samples -> side/<name>.
    Everything else -> end (far cap of a revolve / sweep / loft, curved to-object end)."""
    faces = faces_of(shape)
    if not faces:
        return []
    try:
        from OCP.Bnd import Bnd_Box
        from OCP.BRepBndLib import BRepBndLib
        bx = Bnd_Box()
        BRepBndLib.Add_s(shape.wrapped if hasattr(shape, "wrapped") else shape, bx, True)
        scale = math.sqrt(bx.SquareExtent()) if not bx.IsVoid() else 100.0
    except Exception:  # noqa: BLE001
        scale = 100.0
    tol = max(1e-4, 1e-6 * scale)
    nn = None if n is None else np.asarray(n, float) / (np.linalg.norm(n) or 1)
    roles = [None] * len(faces)
    normals = [outward_normal(f) for f in faces]
    planar = [_surf(f).GetType() == GeomAbs_Plane for f in faces]
    # caps
    for i, f in enumerate(faces):
        if start is not None and planar[i]:
            sp, sn = np.asarray(start[0], float), np.asarray(start[1], float)
            sn = sn / (np.linalg.norm(sn) or 1)
            if abs(float(normals[i] @ sn)) > 0.9999 and abs(float((sample_point(f) - sp) @ sn)) <= tol:
                roles[i] = "start"
                continue
        if nn is not None and planar[i] and abs(float(normals[i] @ nn)) > 0.9999:
            roles[i] = "start" if float(normals[i] @ nn) < 0 else end_name
    # sides
    boxes = [_box(f) for f in faces]
    for name, pts in curves:
        if not pts:
            continue
        best = []
        for i, f in enumerate(faces):
            if roles[i] in ("start", end_name):
                continue
            ok = 0
            for p in pts:
                p = np.asarray(p, float)
                lim = tol + extra_tol
                if along and nn is not None:
                    if _line_box_dist(p, nn, boxes[i]) > lim:
                        continue
                    if planar[i] and abs(float(normals[i] @ nn)) < 1e-9 and                             abs(float((p - sample_point(f)) @ normals[i])) > lim:
                        continue      # a plane parallel to n that the line along n does not lie in
                    d, fn = _dist_line_face(p, nn, 2 * scale + 10, f)
                    if d <= lim and fn is not None and abs(float(fn @ nn)) < 0.999:
                        ok += 1
                else:
                    if _pt_box_dist(p, boxes[i]) > lim:
                        continue
                    if _dist_point_face(p, f) <= lim:
                        ok += 1
            if ok:
                best.append((ok, i))
        if not best:
            continue
        top = max(k for k, _i in best)
        for k, i in best:
            if k == top and roles[i] is None:
                roles[i] = f"side/{name}"
    # continuation faces (sweep along a path of several segments): side/<name>.<k>, k = segments away
    if any(r is None for r in roles) and any(r and r.startswith("side/") for r in roles):
        nbs = neighbours(shape, faces)
        starts = [i for i, r in enumerate(roles) if r == "start"]
        cap_deg = len(nbs[starts[0]]) if len(starts) == 1 else None
        depth = 0
        while True:
            depth += 1
            new = {}
            for i in range(len(faces)):
                if roles[i] is not None:
                    continue
                if cap_deg is not None and planar[i] and len(nbs[i]) == cap_deg:
                    continue     # looks like the far cap (bounded by the profile loop like the start cap)
                names = {roles[k] for k in nbs[i] if roles[k] and roles[k].startswith("side/")}
                if len(names) == 1:
                    base = names.pop()
                    base = base.rsplit(".", 1)[0] if re.search(r"\.\d+$", base) and "/" in base else base
                    new[i] = f"{base}.{depth}"
            if not new:
                break
            for i, r in new.items():
                roles[i] = r
    for i, f in enumerate(faces):
        if roles[i] is None:
            if nn is not None and float(normals[i] @ nn) < -1e-6 and not along:
                roles[i] = "start"
            else:
                roles[i] = end_name
    return _dedupe([f"{fid}/{r}" for r in roles], faces)


def sketch_curves(state, sketch_ids, shift=None):
    """[(entity id, samples)] of the non-construction curves of the given sketches (3D, optional shift)."""
    from ..sketchgeo import sketch_edges
    out = []
    seen = set()
    for sid in sketch_ids:
        sk = state.sketches.get(sid) if sid else None
        if not sk or sid in seen:
            continue
        seen.add(sid)
        try:
            eds = sketch_edges(sk["data"], sk["plane"])
        except Exception:  # noqa: BLE001
            continue
        multi = len([s for s in sketch_ids if s]) > 1
        for eid, e in eds:
            try:
                pts = curve_samples(e)
            except Exception:  # noqa: BLE001
                continue
            if shift is not None:
                pts = [p + shift for p in pts]
            out.append((f"{sid}:{eid}" if multi else str(eid), pts))
    return out


def face_curves(state, body_id, face):
    """[(neighbour tag family, samples)] for the edges of a body face used as a profile: each edge is named
    by the primary tag of the body face on the other side of it."""
    try:
        b = state.body(body_id)
    except Exception:  # noqa: BLE001
        return []
    tags = body_tags(b)
    if tags is None:
        return []
    fw = getattr(face, "wrapped", face)
    faces = faces_of(b["shape"])
    me = next((i for i, g in enumerate(faces) if g.IsSame(fw)), None)
    efi = edge_face_index(b["shape"])
    out = []
    from OCP.TopExp import TopExp_Explorer
    exp = TopExp_Explorer(fw, TopAbs_EDGE)
    seen = set()
    while exp.More():
        e = exp.Current()
        exp.Next()
        others = [i for i in efi.get(hash(e), ()) if i != me]
        if not others or not tags[others[0]]:
            continue
        name = family(tags[others[0]][0])
        if name in seen:
            continue
        seen.add(name)
        try:
            out.append((name, curve_samples(TopoDS.Edge_s(e))))
        except Exception:  # noqa: BLE001
            pass
    return out


# --------------------------------------------------------------------------- propagation

NEW_ROLE = {"fillet": "blend", "chamfer": "chamfer", "shell": "inner", "thicken": "wall", "draft": "draft",
            "press_pull": "pp", "offset_face": "pp", "delete_face": "heal", "hole": "hole", "thread": "thread",
            "coil": "coil", "split_body": "cut", "split_face": "split", "script": "f", "import": "f",
            "text": "text"}
_INDEX_ONLY = {"script", "import", "text"}
_OFFSET_TYPES = {"shell", "thicken", "press_pull", "offset_face"}   # new faces named as offsets of old ones


class _Src:
    __slots__ = ("shape", "faces", "tags", "kind", "body", "used", "desc", "nb", "hnd")

    def __init__(self, shape, tags, kind, body=None):
        self.shape = shape
        self.faces = faces_of(shape)
        self.tags = tags
        self.kind = kind
        self.body = body
        self.used = [False] * len(self.faces)
        self.desc = [None] * len(self.faces)
        self.nb = None
        self.hnd = {}


def _surface_handle(face):
    """(Geom_Surface wrapper, TopLoc_Location) of a face. Two faces built on the same surface object (a boolean
    or a blend keeps the surface of a face it only trims) give the same wrapper while both are alive."""
    from OCP.TopLoc import TopLoc_Location
    loc = TopLoc_Location()
    return BRep_Tool.Surface_s(face, loc), loc


def _same_surface(ha, hb):
    return ha[0] is hb[0] and ha[1].IsEqual(hb[1])


def _merge(tag_lists):
    out = []
    for tl in tag_lists:
        for t in tl:
            if t not in out:
                out.append(t)
    return tuple(out)


def propagate(prev_bodies, state, f):
    """Assign tags to every body of `state` whose tags are missing / stale (see the module doc)."""
    if not ENABLED:
        return
    changed = [b for b in state.bodies if body_tags(b) is None and b.get("shape") is not None]
    if not changed:
        return
    fid = str(f.get("id") or "f")
    ftype = f.get("type") or ""
    srcs = []
    for b in prev_bodies:
        t = body_tags(b)
        if t is not None:
            srcs.append(_Src(b["shape"].wrapped, t, "body", b["id"]))
    for w, tt in getattr(state, "naming_src", None) or []:
        try:
            s = _Src(w, tt, "tool")
        except Exception:  # noqa: BLE001
            continue
        if len(s.faces) == len(tt):
            srcs.append(s)
    index = {}
    for si, s in enumerate(srcs):
        for i, fc in enumerate(s.faces):
            index.setdefault(hash(fc), []).append((si, i))
    try:   # model size for tolerances (plain bounding box: the optimal one is slow and not needed here)
        from OCP.Bnd import Bnd_Box
        from OCP.BRepBndLib import BRepBndLib
        bx = Bnd_Box()
        for b in changed:
            BRepBndLib.Add_s(b["shape"].wrapped, bx, True)
        scale = max(math.sqrt(bx.SquareExtent()), 1.0) if not bx.IsVoid() else 100.0
    except Exception:  # noqa: BLE001
        scale = 100.0

    results = []   # (body, faces, tags list, how)
    for b in changed:
        faces = faces_of(b["shape"])
        tags = [None] * len(faces)
        hits = 0
        for i, fc in enumerate(faces):
            found = []
            for si, j in index.get(hash(fc), ()):
                s = srcs[si]
                if s.faces[j].IsSame(fc):
                    s.used[j] = True
                    found.append(s.tags[j])
            if found:
                tags[i] = _merge(found)
                hits += 1
        results.append([b, faces, tags, hits])

    # 3. whole-body copies (move / mirror / scale / pattern bodies): face-for-face alignment
    for r in results:
        b, faces, tags, hits = r
        if hits:
            continue
        cand = [s for s in srcs if s.kind == "body" and s.body == b["id"]] + \
               [s for s in srcs if s.kind == "tool"] + [s for s in srcs if s.kind == "body" and s.body != b["id"]]
        for s in cand:
            if len(s.faces) != len(faces):
                continue
            if _aligned(s.faces, faces, loose=(ftype == "scale" and s.kind == "body" and s.body == b["id"])):
                for i in range(len(faces)):
                    tags[i] = s.tags[i]
                    s.used[i] = True
                sfx = None
                if s.kind == "body" and s.body != b["id"] and any(pb["id"] == s.body for pb in state.bodies):
                    sfx = b["id"]     # a copy of a body that still exists
                if sfx:
                    for i in range(len(faces)):
                        tags[i] = tuple(f"{t}@{sfx}" for t in tags[i])
                r[3] = len(faces)
                break

    # 2. same surface + overlap (modified / split / merged faces)
    open_src = [(si, j) for si, s in enumerate(srcs) for j in range(len(s.faces)) if not s.used[j]]
    if open_src and any(None in r[2] for r in results):
        buckets = {}
        for si, j in open_src:
            s = srcs[si]
            if s.desc[j] is None:
                s.desc[j] = descriptor(s.faces[j])
            buckets.setdefault(s.desc[j][0], []).append((si, j))
        claims = {}    # (si, j) -> [(result idx, face idx)]
        for ri, r in enumerate(results):
            b, faces, tags, _h = r
            for i, fc in enumerate(faces):
                if tags[i] is not None:
                    continue
                d = descriptor(fc)
                same = [(si, j) for si, j in buckets.get(d[0], ()) if _same_desc(d, srcs[si].desc[j], scale)]
                found = []
                if len(same) == 1 and (srcs[same[0][0]].kind == "tool" or srcs[same[0][0]].body == b["id"]):
                    # fast path: the only candidate on this surface, of this body or the feature's tool, and the
                    # very same surface object (a face the feature trimmed / extended) -> no classification
                    # (another body's face on a shared surface, e.g. a split tool, still needs the overlap test)
                    si, j = same[0]
                    s = srcs[si]
                    try:
                        if j not in s.hnd:
                            s.hnd[j] = _surface_handle(s.faces[j])
                        if _same_surface(_surface_handle(fc), s.hnd[j]):
                            found.append((si, j))
                    except Exception:  # noqa: BLE001
                        pass
                for si, j in (same if not found else ()):
                    s = srcs[si]
                    try:
                        ok = _overlap(fc, d, s.faces[j], s.desc[j], scale)
                    except Exception:  # noqa: BLE001
                        ok = False
                    if ok:
                        found.append((si, j))
                if found:
                    tags[i] = _merge(srcs[si].tags[j] for si, j in found)
                    for key in found:
                        claims.setdefault(key, []).append((ri, i))
        # a source face split into several result faces -> pieces #k (deterministic order)
        renames = {}
        for (si, j), lst in claims.items():
            srcs[si].used[j] = True
            if len(lst) > 1:
                lst = sorted(lst, key=lambda x: (x[0], _order_key(results[x[0]][1][x[1]])))
                for k, (ri, i) in enumerate(lst, 1):
                    for t in srcs[si].tags[j]:
                        renames.setdefault((ri, i), {})[t] = f"{t}#{k}"
        for (ri, i), mp in renames.items():
            tags = results[ri][2]
            tags[i] = tuple(mp.get(t, t) for t in tags[i])

    # 4. moved surfaces (press pull / draft / delete face): same type, same tagged neighbours
    open_src = [(si, j) for si, s in enumerate(srcs) for j in range(len(s.faces))
                if not s.used[j] and s.kind == "body"]
    if open_src and any(None in r[2] for r in results):
        _match_moved(results, srcs, open_src)

    # 5. new faces
    role = NEW_ROLE.get(ftype, "new")
    for r in results:
        b, faces, tags, _h = r
        if None not in tags:
            continue
        if ftype in _INDEX_ONLY and r[3] == 0:
            k = 0
            for i in sorted((i for i in range(len(faces)) if tags[i] is None), key=lambda i: _order_key(faces[i])):
                k += 1
                tags[i] = (f"{fid}/{role}{k}",)
            continue
        _name_new(fid, role, faces, tags, b["shape"], scale, offsets=ftype in _OFFSET_TYPES)

    for r in results:
        b, faces, tags, _h = r
        set_body_tags(b, [t if t else (f"{fid}/f{i + 1}",) for i, t in enumerate(tags)])


def _aligned(fa, fb, loose=False):
    """Face lists of a shape and its transformed copy: same surface types and proportional areas."""
    ratio = None
    for x, y in zip(fa, fb):
        if _surf(x).GetType() != _surf(y).GetType():
            return False
    if loose:
        return True
    for x, y in zip(fa, fb):
        ax, ay = area(x), area(y)
        if ax < 1e-12 or ay < 1e-12:
            continue
        q = ay / ax
        if ratio is None:
            ratio = q
        elif abs(q - ratio) > 1e-6 * max(1.0, ratio):
            return False
    return True


def _families(tags):
    return {family(t) for t in tags} if tags else set()


def _match_moved(results, srcs, open_src):
    """Step 4: result faces with no tag <- vanished source faces with the same surface type and the same
    tagged neighbours (Jaccard >= 0.5, at least two shared neighbour families)."""
    pairs = []
    rnb = {}
    for ri, r in enumerate(results):
        b, faces, tags, _h = r
        if None not in tags:
            continue
        nbs = neighbours(b["shape"], faces)
        for i, fc in enumerate(faces):
            if tags[i] is not None:
                continue
            nf = set()
            for k in nbs[i]:
                nf |= _families(tags[k])
            rnb[(ri, i)] = nf
            ft = _surf(fc).GetType()
            for si, j in open_src:
                s = srcs[si]
                if _surf(s.faces[j]).GetType() != ft:
                    continue
                if s.nb is None:
                    s.nb = neighbours(s.shape, s.faces)
                ns = set()
                for k in s.nb[j]:
                    ns |= _families(s.tags[k])
                inter = len(nf & ns)
                union = len(nf | ns) or 1
                score = inter / union
                if inter >= 2 and score >= 0.5:
                    # tie-break (e.g. four drafted sides with the same named neighbours): same facing, then nearest
                    try:
                        ndot = float(outward_normal(fc) @ outward_normal(s.faces[j]))
                        dist = float(np.linalg.norm(sample_point(fc) - sample_point(s.faces[j])))
                    except Exception:  # noqa: BLE001
                        ndot, dist = 0.0, 0.0
                    pairs.append((-round(score, 9), -int(s.body == b["id"]), -round(ndot, 3), dist, ri, i, si, j))
    pairs.sort()
    taken_r, taken_s = set(), set()
    for _sc, _same, _nd, _dist, ri, i, si, j in pairs:
        if (ri, i) in taken_r or (si, j) in taken_s:
            continue
        taken_r.add((ri, i))
        taken_s.add((si, j))
        results[ri][2][i] = srcs[si].tags[j]
        srcs[si].used[j] = True


def _name_new(fid, role, faces, tags, shape, scale, offsets=True):
    """Step 5: names for faces no source explains."""
    nbs = None
    names = {}
    descs = {}
    for i, fc in enumerate(faces):
        if tags[i] is not None:
            continue
        # an offset of a tagged face of the same body (shell inner walls, thicken)
        name = None
        d = descriptor(fc) if offsets else ("", None)
        if d[1] is not None and d[0] in ("plane", "cylinder", "sphere", "torus", "cone"):
            gaps = []
            for k, g in enumerate(faces):
                if k == i or tags[k] is None:
                    continue
                dg = descs.get(k)
                if dg is None:
                    dg = descs[k] = descriptor(g)
                gap = _offset_gap(d, dg)
                if gap is not None and gap >= LIN_TOL:
                    gaps.append((gap, k))
            if gaps:
                p = sample_point(fc)
                for gap, k in sorted(gaps):
                    if _projects_into(faces[k], descs[k], p):
                        name = f"{fid}/{'inner' if role == 'inner' else 'off'}({family(tags[k][0])})"
                        break
        if name is None:
            if nbs is None:
                nbs = neighbours(shape, faces)
            fams = set()
            for k in nbs[i]:
                if tags[k] is not None:
                    fams |= {family(t) for t in tags[k][:1]}
            if fams:
                name = f"{fid}/{role}({','.join(sorted(fams))})"
        names[i] = _shorten(name) if name else None
    # numbered in centroid order: OCCT's face order of an offset / shell result is not stable between runs
    k = 0
    for i in sorted((i for i in names if names[i] is None), key=lambda i: _order_key(faces[i])):
        k += 1
        names[i] = f"{fid}/{role}{k}"
    deduped = _dedupe([names.get(i) for i in range(len(faces))], faces)
    for i in names:
        tags[i] = (deduped[i],)


def _offset_gap(d1, d2):
    """Offset distance between two parallel surfaces of the same kind, else None."""
    if d1[0] != d2[0] or d2[1] is None:
        return None
    a, b = d1[1], d2[1]
    t = d1[0]
    if t == "plane":
        if 1 - abs(float(a[:3] @ b[:3])) > ANG_TOL:
            return None
        return abs(float(a[3] - b[3]))
    if t == "cylinder":
        if 1 - abs(float(a[:3] @ b[:3])) > ANG_TOL or np.linalg.norm(a[3:6] - b[3:6]) > LIN_TOL * 10:
            return None
        return abs(float(a[6] - b[6]))
    if t == "sphere":
        if np.linalg.norm(a[:3] - b[:3]) > LIN_TOL * 10:
            return None
        return abs(float(a[3] - b[3]))
    if t == "torus":
        if 1 - abs(float(a[:3] @ b[:3])) > ANG_TOL or np.linalg.norm(a[3:6] - b[3:6]) > LIN_TOL * 10 or \
                abs(a[6] - b[6]) > LIN_TOL * 10:
            return None
        return abs(float(a[7] - b[7]))
    if t == "cone":
        if 1 - abs(float(a[:3] @ b[:3])) > ANG_TOL or abs(a[6] - b[6]) > 1e-7:
            return None
        return float(np.linalg.norm(a[3:6] - b[3:6]))
    return None


def _projects_into(g, dg, p):
    """The projection of p onto face g's surface lies inside g."""
    t = dg[0]
    a = dg[1]
    if t == "plane":
        n = a[:3]
        q = p - (float(n @ p) - a[3]) * n
    elif t == "cylinder":
        ax, o, r = a[:3], a[3:6], a[6]
        v = p - o
        h = float(v @ ax)
        radial = v - h * ax
        ln = np.linalg.norm(radial)
        if ln < 1e-12:
            return False
        q = o + h * ax + radial / ln * r
    elif t == "sphere":
        c, r = a[:3], a[3]
        v = p - c
        ln = np.linalg.norm(v)
        if ln < 1e-12:
            return False
        q = c + v / ln * r
    else:
        q = p
    return _inside(g, q)


# --------------------------------------------------------------------------- edges

def edge_tag_pairs(shape, tags):
    """{hash(edge): [primary tag of each adjacent face]} (payload / resolution)."""
    out = {}
    for h, ids in edge_face_index(shape).items():
        out[h] = [tags[i][0] if i < len(tags) and tags[i] else None for i in ids]
    return out


def math_isfinite(x):
    return isinstance(x, (int, float)) and math.isfinite(x)


# --------------------------------------------------------------------------- handler helpers

def body_of_face(state, face):
    """Id of the body holding this face (cq / OCCT face), or None."""
    w = getattr(face, "wrapped", face)
    for b in state.bodies:
        try:
            if any(g.IsSame(w) for g in faces_of(b["shape"])):
                return b["id"]
        except Exception:  # noqa: BLE001
            continue
    return None


def tag_profile_tool(state, fid, tool, sketch_ids=(), profile_faces=(), n=None, start=None, along=False,
                     extra_tol=0.0):
    """Name and register the faces of a tool swept from sketch profiles / body-face profiles (see swept_tags).
    Never raises: an unnamed tool just gets history names later."""
    if not ENABLED or tool is None:
        return None
    try:
        curves = sketch_curves(state, [s for s in sketch_ids if s])
        for pf in profile_faces:
            bid = body_of_face(state, pf)
            if bid is not None:
                curves += face_curves(state, bid, pf)
        tags = swept_tags(tool, fid, curves, n=n, start=start, along=along, extra_tol=extra_tol)
        register(tool, tags)
        return tags
    except Exception:  # noqa: BLE001
        return None


def inherit(shape, sources, fid, ftype=""):
    """Name `shape` from already named parts (e.g. a fused tool from its per-point pieces) with the same rules
    as propagate (kept faces, same-surface pieces, new faces), and register it."""
    if not ENABLED or shape is None:
        return None
    try:
        class _S:
            pass
        st = _S()
        st.bodies = [{"id": "_tool", "shape": shape}]
        st.naming_src = [(getattr(s, "wrapped", s), tuple((t,) if isinstance(t, str) else tuple(t) for t in tags))
                         for s, tags in sources if s is not None and tags is not None]
        propagate([], st, {"id": fid, "type": ftype})
        tags = body_tags(st.bodies[0])
        if tags is not None:
            register(shape, tags)
        return tags
    except Exception:  # noqa: BLE001
        return None
