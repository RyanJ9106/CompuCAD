"""Boolean helpers and the standard new / join / cut / intersect operation.

Honest-results layer (roadmap F1, themes T1/T2):
- every boolean is checked by volume: a cut or join that changes nothing is reported as a warning, a cut
  that would delete a whole body is an error (unless the feature sets `allowConsume`), and an intersect
  with no overlap is an error;
- cut / intersect candidates are the bodies that really share volume with the tool, not every body whose
  bounding box overlaps it;
- a result with several solids is split into one body per solid (`State.set_shape_split`); a join tool
  that only touches a body along an edge or at a vertex stays a separate body (with a warning);
- `apply_operation` returns the ids of the bodies it created / changed / removed and records them in
  `state.tools[base_id]['affected']`.
`_validate_result` is the per-solid validity gate that `rebuild()` runs on every body a feature changed.
"""
from __future__ import annotations

import math
from collections import OrderedDict

import cadquery as cq
from OCP.Bnd import Bnd_Box
from OCP.BRepBndLib import BRepBndLib
from OCP.BRepCheck import BRepCheck_Analyzer
from OCP.BRepExtrema import BRepExtrema_DistShapeShape
from OCP.TopAbs import TopAbs_EDGE, TopAbs_FACE, TopAbs_VERTEX
from OCP.TopExp import TopExp_Explorer
from OCP.TopoDS import TopoDS
from cadquery.occ_impl.geom import BoundBox

from . import assembly
from .state import FeatureError, State, _solids

# A boolean "changed nothing" when the volume moved by less than this (relative to the bigger operand,
# with an absolute floor in mm^3).
VOL_REL_EPS = 1e-8
VOL_ABS_EPS = 1e-7


class _ShapeMemo:
    """Small LRU cache of a per-shape measurement (volume, bounding box).

    Keys are cadquery shapes: equal (`isSame`) wrappers of the same OCCT shape share an entry, so measuring a
    boolean result and then the solid stored on the body costs one computation. Shapes are immutable, and
    the entries hold strong references, so a key can never be recycled for a different shape.
    """

    def __init__(self, fn, size=128):
        self.fn, self.size, self.data = fn, size, OrderedDict()

    def __call__(self, shape):
        try:
            key = (shape, shape.wrapped.Orientation())   # isSame ignores orientation (volume sign)
            v = self.data[key]
            self.data.move_to_end(key)
            return v
        except KeyError:
            pass   # a miss: measured below and kept under `key`
        except (TypeError, AttributeError):
            key = None
        v = self.fn(shape)
        if key is None:
            return v
        try:
            self.data[key] = v
            if len(self.data) > self.size:
                self.data.popitem(last=False)
        except TypeError:   # unhashable wrapper
            pass
        return v

    def get(self, shape):
        """The memoised value of `shape`, or None when it was never measured (computes nothing)."""
        try:
            key = (shape, shape.wrapped.Orientation())
            v = self.data[key]
        except (KeyError, TypeError, AttributeError):
            return None
        self.data.move_to_end(key)
        return v


_solid_volume = _ShapeMemo(lambda s: float(s.Volume()))

# Optimal box of a face as OCCT gives it right now (BRepBndLib.AddOptimal, default arguments = cadquery's
# BoundingBox): it depends on the face's geometry and on the triangulation the face carries (nodes + deflection
# when it has one), so it is kept per face together with that triangulation and recomputed when it changes.
_FACE_NOW: "OrderedDict[int, tuple]" = OrderedDict()


def _face_box_now(f):
    """Bnd_Box = AddOptimal of TopoDS face `f` in its current state (memoised per face + triangulation)."""
    from OCP.BRep import BRep_Tool
    from OCP.TopLoc import TopLoc_Location
    tri = BRep_Tool.Triangulation_s(TopoDS.Face_s(f), TopLoc_Location())
    key = hash(f)
    e = _FACE_NOW.get(key)
    if e is not None and e[1] is tri and e[0].IsSame(f):
        _FACE_NOW.move_to_end(key)
        return e[2]
    b = Bnd_Box()
    BRepBndLib.AddOptimal_s(f, b)
    _FACE_NOW[key] = (f, tri, b)
    while len(_FACE_NOW) > 40000:
        _FACE_NOW.popitem(last=False)
    return b


_face_bbox = _ShapeMemo(lambda f: BoundBox(_face_box_now(f.wrapped)), size=20000)

# Surface types whose optimal box OCCT builds from the face's edges (cheap). Any other face (torus, sphere, B-spline,
# surface of revolution / extrusion, offset ...) runs a numerical optimisation: a torus fillet corner takes ~20 ms.
_EDGE_BOXED = None


def _cheap_face(f):
    """True when the optimal box of TopoDS face `f` is cheap (planes, cylinders, cones)."""
    global _EDGE_BOXED
    if _EDGE_BOXED is None:
        from OCP.GeomAbs import GeomAbs_Cone, GeomAbs_Cylinder, GeomAbs_Plane
        _EDGE_BOXED = (GeomAbs_Plane, GeomAbs_Cylinder, GeomAbs_Cone)
    try:
        from OCP.BRepAdaptor import BRepAdaptor_Surface
        return BRepAdaptor_Surface(TopoDS.Face_s(f), False).GetType() in _EDGE_BOXED
    except Exception:  # noqa: BLE001
        return False


def _loose_box(f):
    """A box that surely contains the optimal box of TopoDS shape `f` (with or without its triangulation): the plain
    BRepBndLib.Add boxes (surface patch / triangulation + tolerances), widened a little. Cheap."""
    b = Bnd_Box()
    BRepBndLib.Add_s(f, b, False)
    BRepBndLib.Add_s(f, b, True)
    if not b.IsVoid():
        b.Enlarge(1e-5)
    return b


def _box_inside(inner, outer):
    """Bnd_Box `inner` lies inside Bnd_Box `outer`."""
    if inner.IsVoid():
        return True
    if outer.IsVoid():
        return False
    a, b = inner.Get(), outer.Get()
    return b[0] <= a[0] and b[1] <= a[1] and b[2] <= a[2] and a[3] <= b[3] and a[4] <= b[4] and a[5] <= b[5]


def _faces_of(w):
    faces = []
    ex = TopExp_Explorer(w, TopAbs_FACE)
    while ex.More():
        faces.append(ex.Current())
        ex.Next()
    return faces


def _union_boxes(faces, box_of):
    """Union of the optimal boxes of `faces` (TopoDS faces) = the optimal box of a shape made of them, computing
    as few expensive face boxes as possible: `box_of(face)` gives a face's optimal box (Bnd_Box); a face whose
    optimal box is costly (curved, not built from its edges) and whose loose box already lies inside the union of
    the others cannot change the union, so it is never measured. The result is identical to the full union (same
    numbers): those faces only ever add points that are already inside."""
    u = Bnd_Box()
    later = []
    for f in faces:
        if _cheap_face(f):
            u.Add(box_of(f))
        else:
            later.append(f)
    for f in later:
        if not _box_inside(_loose_box(f), u):
            u.Add(box_of(f))
    return u


def _memo_face_box(f):
    """Optimal box of TopoDS face f (memoised, Bnd_Box)."""
    return _face_bbox(cq.Shape.cast(f)).wrapped


def optimal_box(s):
    """Same as `s.BoundingBox()` (OCCT optimal box, triangulations used where the faces have them) of a cadquery
    shape, but expensive face boxes inside the box of the rest are skipped (see `_union_boxes`). It reflects the
    shape as it is now (used where the box sizes a tessellation): face boxes are reused only while the face keeps
    the triangulation it had when it was measured (`_face_box_now`)."""
    w = s.wrapped
    try:
        if _faces_only(w):
            faces = _faces_of(w)
            if faces:
                u = _union_boxes(faces, _face_box_now)
                if not u.IsVoid():
                    return BoundBox(u)
    except Exception:  # noqa: BLE001
        pass
    return s.BoundingBox()


def _faces_only(w):
    """Every edge and vertex of the OCCT shape `w` lies on a face (solids, compounds of solids, shells)."""
    return not TopExp_Explorer(w, TopAbs_EDGE, TopAbs_FACE).More() and not TopExp_Explorer(w, TopAbs_VERTEX, TopAbs_EDGE).More()


def _bbox_of(s):
    """Optimal bounding box. Of a shape with many faces (and no free edges): the union of its faces' (memoised) optimal boxes, the
    same box OCCT computes for the whole solid (it adds the faces one by one), but after a boolean only the new
    or changed faces are measured (an optimal box of a big filleted part costs 0.5 s and more), and curved faces
    inside the box of the others are not measured at all (`_union_boxes`)."""
    try:
        w = s.wrapped
        if _faces_only(w):   # the faces alone give the whole box
            faces = _faces_of(w)
            if len(faces) >= 16:
                u = _union_boxes(faces, _memo_face_box)
                if not u.IsVoid():
                    return BoundBox(u)
    except Exception:  # noqa: BLE001
        pass
    return s.BoundingBox()


_bbox = _ShapeMemo(_bbox_of)
shape_bbox = _bbox   # public name: memoised optimal bounding box of a shape (bodies, tools)


def _fuse_all(shapes):
    shapes = [s for s in shapes if s is not None]
    if not shapes:
        return None
    if len(shapes) == 1:
        return shapes[0]
    return shapes[0].fuse(*shapes[1:]).clean()


def _gate_bbox_of(s):
    """A box containing shape `s`, for pre-filters only: its optimal box when that is known already, else the union
    of `_gate_face_box`es (the slow optimal boxes of curved faces are replaced by loose ones)."""
    hit = _bbox.get(s)
    if hit is not None:
        return hit
    try:
        w = s.wrapped
        if _faces_only(w):
            u = Bnd_Box()
            for f in _faces_of(w):
                u.Add(_gate_face_box(f).wrapped)
            if not u.IsVoid():
                return BoundBox(u)
    except Exception:  # noqa: BLE001
        pass
    return _bbox(s)


_gate_bbox = _ShapeMemo(_gate_bbox_of)


def _bbox_overlap(a, b, tol=1e-3):
    """The boxes of a and b meet (within tol): a pre-filter only (the boxes may be a little loose, see `_gate_bbox`),
    so a True answer must always be followed by the exact test (boolean, distance) it guards."""
    A, B = _gate_bbox(a), _gate_bbox(b)
    return not (A.xmax < B.xmin - tol or B.xmax < A.xmin - tol or A.ymax < B.ymin - tol or
                B.ymax < A.ymin - tol or A.zmax < B.zmin - tol or B.zmax < A.zmin - tol)


def _bbox_overlap_exact(a, b, tol=1e-3):
    """Like `_bbox_overlap`, with the optimal boxes."""
    A, B = _bbox(a), _bbox(b)
    return not (A.xmax < B.xmin - tol or B.xmax < A.xmin - tol or A.ymax < B.ymin - tol or
                B.ymax < A.ymin - tol or A.zmax < B.zmin - tol or B.zmax < A.zmin - tol)


def _boxes_meet(A, B, tol):
    return not (A.xmax < B.xmin - tol or B.xmax < A.xmin - tol or A.ymax < B.ymin - tol or
                B.ymax < A.ymin - tol or A.zmax < B.zmin - tol or B.zmax < A.zmin - tol)


def _faces_near(s, box, tol):
    """[(face, its box)] of the faces of s whose (memoised optimal) box comes within tol of `box`."""
    out = []
    ex = TopExp_Explorer(s.wrapped, TopAbs_FACE)
    while ex.More():
        f = ex.Current()
        fb = _gate_face_box(f)
        if _boxes_meet(fb, box, tol):
            out.append((f, fb))
        ex.Next()
    return out


def _gate_face_box(f):
    """A box of TopoDS face f good enough for a pre-filter (it contains the face): the memoised optimal box when
    there is one or it is cheap, else the loose box (never runs the slow optimisation of a curved face)."""
    sh = cq.Shape.cast(f)
    fb = _face_bbox.get(sh)
    if fb is not None:
        return fb
    if _cheap_face(f):
        return _face_bbox(sh)
    return BoundBox(_loose_box(f))


def _inside(solid_shape, point_shape):
    """True when a vertex of `point_shape` lies inside one of the solids of `solid_shape`."""
    from OCP.BRep import BRep_Tool
    from OCP.BRepClass3d import BRepClass3d_SolidClassifier
    from OCP.TopAbs import TopAbs_IN
    ex = TopExp_Explorer(point_shape.wrapped, TopAbs_VERTEX)
    if not ex.More():
        return None
    pnt = BRep_Tool.Pnt_s(TopoDS.Vertex_s(ex.Current()))
    for sol in _solids(solid_shape):
        cls = BRepClass3d_SolidClassifier(sol.wrapped, pnt, 1e-7)
        if cls.State() == TopAbs_IN:
            return True
    return False


def _touches(a, b):
    """The shapes touch or overlap (distance < 1e-4, one inside the other counts as touching). Only the faces near
    the other shape's box are measured (a distance query against every face of a big part takes seconds): two solids
    whose boundaries do not meet touch only when one contains the other, decided by classifying one vertex."""
    if not _bbox_overlap(a, b):
        return False
    tol = 1e-3
    try:
        if not (_faces_only(a.wrapped) and _faces_only(b.wrapped)):
            raise ValueError("free edges")
        fa = _faces_near(a, _gate_bbox(b), tol)
        fb = _faces_near(b, _gate_bbox(a), tol)
        # face pairs whose boxes meet, nearest boxes first: the first pair closer than 1e-4 decides
        pairs = sorted(((x, y) for x in fa for y in fb if _boxes_meet(x[1], y[1], tol)),
                       key=lambda p: -_box_overlap_amount(p[0][1], p[1][1]))
        for (f1, _b1), (f2, _b2) in pairs:
            d = BRepExtrema_DistShapeShape(f1, f2)
            if d.IsDone() and d.Value() < 1e-4:
                return True
        ins = _inside(a, b)
        ins2 = _inside(b, a) if not ins else True
        if ins is not None and ins2 is not None:
            return bool(ins or ins2)
    except Exception:  # noqa: BLE001
        pass
    d = BRepExtrema_DistShapeShape(a.wrapped, b.wrapped)
    return d.IsDone() and d.Value() < 1e-4


def _box_overlap_amount(A, B):
    return sum(min(getattr(A, hi), getattr(B, hi)) - max(getattr(A, lo), getattr(B, lo))
               for lo, hi in (("xmin", "xmax"), ("ymin", "ymax"), ("zmin", "zmax")))


def _clean_result(shape):
    try:
        return shape.clean()
    except Exception:  # noqa: BLE001
        return shape


def _single(shape):
    """Unwrap a compound holding a single solid."""
    sol = _solids(shape)
    if len(sol) == 1:
        return sol[0]
    if len(sol) == 0:
        return None
    return cq.Compound.makeCompound(sol)


# --------------------------------------------------------------------------- volume helpers

def _volume(shape):
    """Total volume of the solids in `shape` (0 for None / empty / solid-less shapes)."""
    if shape is None:
        return 0.0
    sol = _solids(shape)
    if not sol:
        return 0.0
    try:
        return float(sum(_solid_volume(s) for s in sol))
    except Exception:  # noqa: BLE001
        return 0.0


def _eps(*vols):
    return max(VOL_ABS_EPS, VOL_REL_EPS * max([abs(v) for v in vols] + [0.0]))


_COMMON_MEMO: "OrderedDict" = OrderedDict()


def _common(a, b):
    """BRepAlgoAPI_Common of a and b (None when their bounding boxes do not even overlap).

    The last few results are memoised, so choosing intersect candidates by common volume and then
    intersecting them does not run the boolean twice.
    """
    if a is None or b is None or not _bbox_overlap(a, b):
        return None
    try:
        key = (a, a.wrapped.Orientation(), b, b.wrapped.Orientation())
        hash(key)
    except Exception:  # noqa: BLE001
        key = None
    if key is not None and key in _COMMON_MEMO:
        _COMMON_MEMO.move_to_end(key)
        return _COMMON_MEMO[key]
    res = _clean_result(a.intersect(b))
    if key is not None:
        _COMMON_MEMO[key] = res
        if len(_COMMON_MEMO) > 8:
            _COMMON_MEMO.popitem(last=False)
    return res


_BOOL_MEMO: "OrderedDict" = OrderedDict()


def _bool_memo(kind, a, b, fn):
    """Result of boolean `kind` of shapes a and b, memoised for the last few pairs (shapes are immutable): a check
    that needs the result first (a batched pattern) and the operation that keeps it run the boolean once."""
    try:
        key = (kind, a, a.wrapped.Orientation(), b, b.wrapped.Orientation())
        hash(key)
    except Exception:  # noqa: BLE001
        return fn()
    if key in _BOOL_MEMO:
        _BOOL_MEMO.move_to_end(key)
        return _BOOL_MEMO[key]
    res = fn()
    _BOOL_MEMO[key] = res
    if len(_BOOL_MEMO) > 8:
        _BOOL_MEMO.popitem(last=False)
    return res


def cut_result(base, tool):
    """`base` cut by `tool`, cleaned (memoised)."""
    return _bool_memo("cut", base, tool, lambda: _clean_result(base.cut(tool)))


def fuse_result(base, tool):
    """`base` fused with `tool`, cleaned (memoised)."""
    return _bool_memo("fuse", base, tool, lambda: _clean_result(base.fuse(tool)))


def _common_volume(a, b):
    try:
        return _volume(_common(a, b))
    except Exception:  # noqa: BLE001
        return 0.0


def _compound(solids):
    if not solids:
        return None
    return solids[0] if len(solids) == 1 else cq.Compound.makeCompound(solids)


# --------------------------------------------------------------------------- validation

def _check_valid(shape):
    try:
        return bool(BRepCheck_Analyzer(shape.wrapped, True, True).IsValid())   # parallel check: ~2x faster, same verdict
    except Exception:  # noqa: BLE001
        return False


# memoised: the validity gate checks every result body, and body_stats (the payload) checks it again
_is_valid = _ShapeMemo(_check_valid)


def carry_valid(src, dst, trsf):
    """`dst` is a rigid copy of `src` (gp_Trsf `trsf` without scaling): when `src` is known to be valid, so is
    `dst` (BRepCheck would only repeat the same checks on moved geometry), so the validity gate skips it."""
    try:
        if abs(abs(trsf.ScaleFactor()) - 1.0) > 1e-12:
            return
        if _is_valid.get(src) is True and _is_valid.get(dst) is None:
            _is_valid.data[(dst, dst.wrapped.Orientation())] = True
    except Exception:  # noqa: BLE001
        pass


def self_intersects(shape):
    """True when BOPAlgo_ArgumentAnalyzer finds self-interference in `shape` (slow: opt-in only)."""
    try:
        from OCP.BOPAlgo import BOPAlgo_ArgumentAnalyzer
        an = BOPAlgo_ArgumentAnalyzer()
        an.SetShape1(shape.wrapped)
        an.SelfInterMode = True
        an.Perform()
        return bool(an.HasFaulty())
    except Exception:  # noqa: BLE001
        return False


def _validate_result(shape, kind="Feature", warnings=None, self_check=False):
    """Validity gate for one result solid. Returns the shape (possibly repaired) or raises FeatureError.

    BRepCheck_Analyzer → one ShapeFix_Shape retry (accepted only when it keeps a single solid of the same
    volume) → FeatureError. Also rejects zero / negative volume and a non-finite bounding box. With
    `self_check`, a BOPAlgo_ArgumentAnalyzer self-interference finding becomes a warning.
    """
    if shape is None or not _solids(shape):
        raise FeatureError(f"{kind} produced no solid geometry")
    if not _is_valid(shape):
        fixed = None
        try:
            from OCP.ShapeFix import ShapeFix_Shape
            sf = ShapeFix_Shape(shape.wrapped)
            sf.Perform()
            sol = _solids(cq.Shape.cast(sf.Shape()))
            v0 = abs(_volume(shape))
            if (len(sol) == 1 and _is_valid(sol[0]) and v0 > 0
                    and abs(abs(_volume(sol[0])) - v0) <= 1e-4 * v0):
                fixed = sol[0]
        except Exception:  # noqa: BLE001
            fixed = None
        if fixed is None:
            raise FeatureError(f"{kind} produced an invalid solid – the geometry kernel could not build a "
                               f"clean result (try smaller values or a different selection)")
        shape = fixed
        if warnings is not None:
            warnings.append(f"{kind}: the result needed a geometry repair – check it")
    vol = _volume(shape)
    if not math.isfinite(vol) or vol <= VOL_ABS_EPS:
        raise FeatureError(f"{kind} produced a solid with no volume")
    try:
        box = Bnd_Box()
        BRepBndLib.Add_s(shape.wrapped, box, False)   # a fast (non-optimal) box is enough for a sanity check
        vals = None if box.IsVoid() else box.Get()
    except Exception as exc:  # noqa: BLE001
        raise FeatureError(f"{kind} produced a solid whose size cannot be computed") from exc
    if vals is None or not all(math.isfinite(v) for v in vals) or max(abs(v) for v in vals) > 1e7:
        raise FeatureError(f"{kind} produced a solid with an invalid (infinite) size")
    if self_check and warnings is not None and self_intersects(shape):
        warnings.append(f"{kind}: the result intersects itself")
    return shape


def enforce_body_invariants(state, kind="Feature"):
    """Post-handler invariant run by `rebuild()`: every body the current feature created or changed
    (its key carries `state.cur_hash`) holds exactly one valid solid with volume > 0.

    A body with several solids is split (`State.set_shape_split`); an invalid solid gets one ShapeFix
    retry and otherwise raises FeatureError. Returns the ids of the bodies that were checked.
    """
    prefix = f"{state.cur_hash}:"
    checked = []
    for b in list(state.bodies):
        if not str(b.get("key", "")).startswith(prefix):
            continue
        n = len(_solids(b["shape"])) if b["shape"] is not None else 0
        if n == 0:
            raise FeatureError(f"{kind} left body {b['name']} without solid geometry")
        parts = state.set_shape_split(b, b["shape"])
        f = getattr(state, "feature", None)
        if len(parts) > 1 and isinstance(f, dict) and f.get("id"):
            _record_affected(state, f["id"], [x["id"] for x in parts])
        for nb in parts:
            shp = _validate_result(nb["shape"], kind, state.warnings)
            if shp is not nb["shape"]:
                state.set_shape(nb, shp)
            checked.append(nb["id"])
    return checked


# --------------------------------------------------------------------------- checked booleans

def _checked_boolean(op, base, tool, expect=None, name="body", allow_consume=False, warnings=None):
    """Run one boolean of `tool` on the body shape `base` and check what it did.

    op: "cut" | "intersect" | "join". Returns `(solids, changed)`: the result solids (an empty list when the
    body is consumed and `allow_consume` is set) and whether the volume changed at all. When nothing
    changed, `solids` are the solids of the unchanged `base`.
    `expect` (optional): "change" makes a no-op an error instead of a warning.
    Raises FeatureError for: a consumed body (cut / intersect), an intersect without overlap.
    """
    v0 = _volume(base)
    eps = _eps(v0, _volume(tool))
    if op == "cut":
        if not _bbox_overlap(base, tool):
            res, v1 = base, v0
        else:
            res = cut_result(base, tool)
            v1 = _volume(res)
        if v0 - v1 <= eps:
            if res is not base and _common_volume(base, tool) > max(eps, 1e-6 * v0):
                # the tool does overlap the body, so the boolean itself failed (tangent / coincident faces)
                raise FeatureError(f"Cut failed on {name}: the geometry kernel could not cut it (tangent or "
                                   f"coincident faces?) – change the size or position slightly")
            msg = f"Cut removed no material from {name} – check direction (Flip) or extent"
            if expect == "change":
                raise FeatureError(msg)
            if warnings is not None:
                warnings.append(msg)
            return _solids(base), False
        if v1 <= eps:
            if allow_consume:
                return [], True
            raise FeatureError(f"This would remove the whole body {name}")
        return _solids(res), True
    if op == "intersect":
        res = _common(base, tool)
        v1 = _volume(res)
        if v1 <= eps:
            if allow_consume:
                return [], True
            raise FeatureError(f"Intersect: the tool does not overlap {name} – nothing would be left")
        if v0 - v1 <= eps:
            msg = f"Intersect removed no material from {name} (the tool encloses it)"
            if expect == "change":
                raise FeatureError(msg)
            if warnings is not None:
                warnings.append(msg)
            return _solids(base), False
        return _solids(res), True
    if op == "join":
        res = _clean_result(base.fuse(tool))
        v1 = _volume(res)
        if v1 - v0 <= eps:
            msg = f"Join added no material to {name} (the tool is inside it)"
            if expect == "change":
                raise FeatureError(msg)
            if warnings is not None:
                warnings.append(msg)
            return _solids(base), False
        return _solids(res), True
    raise FeatureError(f"Unknown operation '{op}'")


def _consume_allowed(state):
    f = getattr(state, "feature", None)
    return bool(f.get("allowConsume")) if isinstance(f, dict) else False


def _record_affected(state, base_id, ids):
    ent = state.tools.get(base_id)
    if isinstance(ent, dict):
        prev = list(ent.get("affected") or [])
        # a fresh dict: State.copy() shares the tool entries between cached states
        state.tools[base_id] = {**ent, "affected": prev + [i for i in ids if i not in prev]}


def _keep_tool_tags(state, tool, base_id):
    """Stage 3 naming: the tool's face tags (registered by the handler) also go on its `state.tools` entry, so
    patterns / mirrors can still find them when the tool is re-applied later."""
    from . import naming
    tags = naming.lookup(tool, state)
    if tags is None:
        return
    ent = state.tools.get(base_id)
    if isinstance(ent, dict) and ent.get("shape") is not None and "tags" not in ent:
        try:
            if ent["shape"].wrapped.IsSame(tool.wrapped):
                state.tools[base_id] = {**ent, "tags": tags}
        except AttributeError:
            pass
    naming.register(tool, tags)   # a source of the running feature (it may have been registered earlier)


def apply_operation(state: State, tool, op, targets, base_id):
    """Apply a tool body with a standard operation: new / join / cut / intersect.

    Returns the list of affected body ids (created, changed or removed) and stores it in
    `state.tools[base_id]['affected']` when the feature registered a tool entry.
    """
    if tool is None or not _solids(tool):
        raise FeatureError("Feature produced no solid geometry")
    _keep_tool_tags(state, tool, base_id)
    op = (op or "new").lower()
    allow_consume = _consume_allowed(state)
    affected: list = []
    if op in ("new", "newbody", "new body"):
        for s in _solids(tool):
            affected.append(state.new_body(s, base_id)["id"])
    elif op == "join":
        affected = _join(state, tool, targets, base_id)
    elif op in ("cut", "intersect"):
        cands = [state.body(t) for t in targets] if targets else \
            [b for b in assembly.scope(state, state.bodies) if _bbox_overlap(b["shape"], tool)]
        explicit = bool(targets)
        changed_any = False
        if op == "intersect" and not explicit:
            # only bodies that really share volume with the tool take part
            cands = [b for b in cands if _common_volume(b["shape"], tool) > _eps(_volume(b["shape"]))]
            if not cands:
                raise FeatureError("Intersect: the tool does not overlap any body")
        quiet: list = []
        for b in cands:
            sink = state.warnings if explicit else quiet
            solids, changed = _checked_boolean(op, b["shape"], tool, name=b["name"],
                                               allow_consume=allow_consume, warnings=sink)
            if not changed:
                continue
            changed_any = True
            affected.append(b["id"])
            if not solids:
                state.bodies.remove(b)
                continue
            for nb in state.set_shape_split(b, _compound(solids))[1:]:
                affected.append(nb["id"])
        if op == "cut" and not changed_any and not explicit:
            state.warnings.append("Cut removed no material – check direction (Flip) or extent" if cands else
                                  "Cut removed no material: it did not intersect any body – check direction (Flip) "
                                  "or extent")
    else:
        raise FeatureError(f"Unknown operation '{op}'")
    _record_affected(state, base_id, affected)
    return affected


def _join(state, tool, targets, base_id):
    tool_solids = _solids(tool)
    if targets:
        cands = [state.body(t) for t in targets]
    else:
        cands = [b for b in assembly.scope(state, state.bodies) if _touches(b["shape"], tool)]
    affected: list = []
    if not cands:
        for s in tool_solids:
            affected.append(state.new_body(s, base_id)["id"])
        return affected
    before = {id(c): _volume(c["shape"]) for c in cands}
    v_before = sum(before.values()) + _volume(tool)
    if len(cands) == 1:
        fused = fuse_result(cands[0]["shape"], tool)
    else:
        fused = _clean_result(cands[0]["shape"].fuse(tool, *[c["shape"] for c in cands[1:]]))
    pieces = _solids(fused)
    if not pieces:
        raise FeatureError("Join failed: the geometry kernel returned no solid")
    # which result solid holds each candidate body?
    if len(pieces) == 1:
        owners = {0: list(cands)}
    else:
        owners = {i: [] for i in range(len(pieces))}
        for c in cands:
            best, best_v = None, 0.0
            for i, p in enumerate(pieces):
                cv = _common_volume(p, c["shape"])
                if cv > best_v:
                    best, best_v = i, cv
            if best is not None and best_v > _eps(before[id(c)]):
                owners[best].append(c)
    drop = set()
    for i, p in enumerate(pieces):
        lst = owners.get(i) or []
        if lst:
            keep = lst[0]
            if _volume(p) - sum(before[id(c)] for c in lst) > _eps(_volume(p)) or len(lst) > 1:
                state.set_shape(keep, p)
                affected.append(keep["id"])
            for c in lst[1:]:
                drop.add(id(c))
                affected.append(c["id"])
        else:
            # a tool piece that merged with no body
            touching = [c for c in cands if _touches(c["shape"], p)]
            nb = state.new_body(p, base_id)
            affected.append(nb["id"])
            if touching:
                state.warnings.append(
                    f"Join: the tool only touches {', '.join(c['name'] for c in touching)} along an edge or at a "
                    f"point – kept as a separate body")
            elif targets:
                state.warnings.append(
                    f"Join: the tool does not touch {', '.join(c['name'] for c in cands)} – kept as a separate body")
    # candidate bodies that ended up in no piece (should not happen) are left untouched
    if drop:
        state.bodies = [b for b in state.bodies if id(b) not in drop]
    v_after = sum(_volume(p) for p in pieces)
    v_tool = _volume(tool)
    if not affected or v_after - (v_before - v_tool) <= _eps(v_after):
        # nothing was added: either the tool lies inside the body, or the boolean dropped it
        inside = _common_volume(tool, fused)
        if v_tool - inside > max(_eps(v_tool), 1e-4 * v_tool):
            raise FeatureError("Join failed: the geometry kernel lost the tool (tangent or coincident faces?) – "
                               "change the size or position slightly")
        state.warnings.append("Join added no material (the tool lies inside the body)")
    return affected
