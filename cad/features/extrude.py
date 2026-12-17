"""Extrude.

Spec keys: sketch + profiles (see core/profiles.py; items may name other coplanar sketches) and/or `faces`
(planar body faces), extent distance | symmetric | two | to | all, distance, distance2, halfLength (symmetric:
`distance` is per side), taper, taper2 (side 2 of `two`), flip, bothSides (all), operation new | join | cut |
intersect | auto, targets, allowConsume.

Start ("Start"): `start` profile | offset | object.
- profile: the extrude starts on the profile plane.
- offset: it starts `startOffset` along the extrude direction (legacy: no `start` key + a non-zero startOffset).
- object: it starts on `startObject` (an F5 object ref: a face, a plane or a vertex), plus `startOffset`. The
  profile is projected along its normal onto that object: a plane / flat face parallel to the profile moves the
  profile; a slanted plane / flat face gives a sheared start (no taper); a vertex starts on the plane through it
  parallel to the profile. Curved start faces are an error.

To Object (extent `to`): `toObject` (F5 object ref {kind: face | plane | body | vertex, ...}) or the legacy plane
spec `toFace`, plus `toOffset` (measured along the extrude direction) and `toExtend`:
- face / plane:  selected (default: the face's surface, extended - a flat face acts as its infinite plane, a
                 cylinder as its full cylinder) | adjacent (the face and the faces next to it on its body, as they are)
- body:          body (default: "To Body", stops where the extrude meets the body) | through ("Through Body",
                 stops where it leaves the body for the last time)
- vertex:        the plane through the vertex parallel to the profile.
The extrude goes towards the object: with Flip unticked (absent / null) the direction is chosen automatically
(status `autoFlip` when it is reversed); with an explicit `flip` an object behind the profile is an error. A
profile that (partly) misses the object is an error ("falls outside the boundary of the selected object").
Implementation: a prism long enough to pass the object is split with BRepAlgoAPI_Splitter by the object's
(extended) faces / body, and the pieces that start on the profile are kept.

Thin ("Thin Extrude"): `thin: true`, `thickness` (default 2), `wallLocation` side1 | side2 | center
(closed loops: side1 = inside the loop, side2 = outside; open chains: side1 = the concave side, e.g. the inside of
an open rectangle; a straight chain: the left side looking along +X / +Y). Input curves: the boundaries of
explicitly listed profiles / body faces, `curves: {"sketch": id, "entities": [ids]}` or `entities: [ids]` of
`sketch` (open or closed chains), or, with neither, every non-construction curve of `sketch`. Each chain becomes a
wall cross section (2D offset with sharp corners), then the extent logic above applies.

- `flip`: true / false, or absent / null = auto: a Cut / Intersect whose tool would miss every body goes to the
  other side of the profile when that side does overlap material (e.g. a sketch on a top face cut "All").
- operation `auto`: Cut when most of the tool lies inside a body, Join when it touches one, else New Body.
- taper: degrees, positive = the profile shrinks along the extrude (draft inward). A taper so large that the
  profile collapses before the requested distance is an error.
- A planar body face extruded onto its own body uses a local prism (BRepFeat_MakePrism / MakeDPrism), so the
  side faces of the body continue into the new material without sliver faces; when that fails (or the tool
  reaches other bodies) the ordinary checked boolean is used.

The rebuild status carries `participants` (ids of the existing bodies the boolean changed), `operationResolved`
(for `auto`), `autoFlip` (true when the auto direction reversed the extrude), `frame` {o, n} (where the extrude
of the first profile starts and its direction, for the dialog handles) and for Thin `thinAnchor` {p, d, location}
(the wall thickness handle: a point on the input curve and the in-plane direction towards the wall).
"""
from __future__ import annotations

import math

import cadquery as cq
from OCP.BRep import BRep_Tool
from OCP.BRepAlgoAPI import BRepAlgoAPI_Splitter
from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeFace
from OCP.BRepFeat import BRepFeat_MakeDPrism, BRepFeat_MakePrism
from OCP.BRepOffsetAPI import BRepOffsetAPI_MakeOffset
from OCP.BRepTools import BRepTools
from OCP.GeomAbs import GeomAbs_Cone, GeomAbs_Intersection
from OCP.GeomAdaptor import GeomAdaptor_Surface
from OCP.TopAbs import TopAbs_EDGE, TopAbs_FACE
from OCP.TopExp import TopExp
from OCP.TopTools import TopTools_IndexedDataMapOfShapeListOfShape, TopTools_ListOfShape
from OCP.gp import gp_Dir

from ..core.geom import _extrude_face
from ..core import naming
from ..core.ops import (_clean_result, _common_volume, _eps, _fuse_all, _is_valid, _record_affected, _single,
                        _touches, _volume, apply_operation)
from ..core.profiles import Profile, profile_faces, sketch_profile_faces
from ..core.refs import ReferenceLost, resolve_faces, resolve_plane
from ..core.state import FeatureError, _model_size, _solids
from ..sketchgeo import sketch_edges
from ..tessellate import face_info

EXTENTS = ("distance", "symmetric", "two", "to", "all")
STARTS = ("profile", "offset", "object")
WALLS = ("side1", "side2", "center")
OUTSIDE_MSG = "The extrusion profile falls outside the boundary of the selected object"


def _cut_beyond_plane(tool, plane_pt, plane_n, size):
    """Trim `tool` to the half-space behind the plane (point, normal)."""
    big = cq.Face.makePlane(size * 4, size * 4, plane_pt, plane_n)
    slab = cq.Solid.extrudeLinear(big.outerWire(), [], plane_n * size * 2)
    return _single(_clean_result(tool.cut(slab)))


def _height(shape, origin, n):
    """How far `shape` reaches from the plane (origin, unit normal n) along n (vertex based)."""
    return max((v.Center() - origin).dot(n) for v in shape.Vertices())


def _prism(face, vec, taper=0.0):
    """Prism of `face` along `vec` with a taper (degrees, + = inward). Clean FeatureErrors instead of raw OCCT
    text; a taper that makes the profile collapse before |vec| is an error."""
    L = vec.Length
    if L < 1e-9:
        raise FeatureError("Distance is zero")
    try:
        s = _extrude_face(face, vec, taper)
    except Exception as exc:  # noqa: BLE001
        if taper:
            raise FeatureError(f"Taper angle too large: the kernel could not build a {taper:g}° taper over "
                               f"{L:g} mm") from exc
        raise FeatureError("Extrude failed: the kernel could not build the prism from this profile") from exc
    if s is None or not _solids(s) or _volume(s) <= 1e-9:
        raise FeatureError("Extrude produced no solid (check the profile and the taper angle)")
    if taper:
        n = vec.normalized()
        h = _height(s, face.Center(), n)
        if h < L - max(1e-4, 1e-6 * L):
            raise FeatureError(f"Taper angle too large: profile collapses at {h:.2f} mm")
    return s


def _candidates(state, targets):
    return [state.body(t) for t in targets] if targets else list(state.bodies)


def _overlap(state, tool, targets):
    """Volume of `tool` inside the candidate bodies."""
    if tool is None:
        return 0.0
    return sum(_common_volume(b["shape"], tool) for b in _candidates(state, targets))


def _resolve_auto(state, tool, targets):
    """Operation for `auto`: cut when most of the tool lies inside material, join when it touches a body,
    else new."""
    bodies = _candidates(state, targets)
    if not bodies:
        return "new"
    vt = _volume(tool)
    ov = _overlap(state, tool, targets)
    if ov >= 0.5 * vt:
        return "cut"
    if ov > _eps(vt) or any(_touches(b["shape"], tool) for b in bodies):
        return "join"
    return "new"


def _distances(ctx, f, extent):
    """Validated distances: (d, d2) for the extent (d2 only for 'two')."""
    if extent == "distance":
        d = ctx.ev(f.get("distance"), 10)
        if abs(d) < 1e-9:
            raise FeatureError("Distance is zero")
        return d, 0.0
    if extent == "symmetric":
        d = abs(ctx.ev(f.get("distance"), 10))
        if d < 1e-9:
            raise FeatureError("Distance is zero")
        return d, 0.0
    if extent == "two":
        d1, d2 = ctx.ev(f.get("distance"), 10), ctx.ev(f.get("distance2"), 10)
        if abs(d1) < 1e-9 and abs(d2) < 1e-9:
            raise FeatureError("Distance is zero (both sides)")
        if abs(d1) >= 1e-9 and abs(d2) >= 1e-9 and (d1 > 0) != (d2 > 0):
            raise FeatureError("Both sides point the same way – Distance 2 extends to the other side of the "
                               "profile, so give both distances the same sign")
        return d1, d2
    return 0.0, 0.0


# --------------------------------------------------------------------------- object references

def _vertex_point(state, obj, key):
    """A vertex ref {p, body?}: the body vertex nearest to p (within the reference tolerance), or p itself
    when the ref names no body."""
    try:
        pv = cq.Vector(*map(float, obj.get("p")))
    except (TypeError, ValueError):
        raise FeatureError("Bad vertex reference") from None
    bid = obj.get("body")
    if not bid:
        return pv
    try:
        shape = state.body(bid)["shape"]
    except FeatureError:
        raise ReferenceLost("Vertex reference lost – its body no longer exists; reselect", {key: [0]}) from None
    tol = max(1.0, 0.05 * shape.BoundingBox().DiagonalLength)
    dist, best = min((((v.Center() - pv).Length, i) for i, v in enumerate(shape.Vertices())), default=(1e18, -1))
    if dist > tol:
        raise ReferenceLost("Vertex reference lost – no vertex near the picked point; reselect", {key: [0]})
    return shape.Vertices()[best].Center()


def _adjacent_faces(body, face):
    """`face` and the faces of `body` that share an edge with it (TopoDS faces)."""
    m = TopTools_IndexedDataMapOfShapeListOfShape()
    TopExp.MapShapesAndAncestors_s(body.wrapped, TopAbs_EDGE, TopAbs_FACE, m)
    out = [face.wrapped]
    for e in face.Edges():
        i = m.FindIndex(e.wrapped)
        if not i:
            continue
        for g in m.FindFromIndex(i):
            if not any(g.IsSame(x) for x in out):
                out.append(g)
    return out


def _extended_face(face, size):
    """The untrimmed surface of a curved face as a face: periodic directions over a full period, infinite
    directions clamped to +-size (a cone stops short of its apex)."""
    surf = BRep_Tool.Surface_s(face.wrapped)
    if surf.DynamicType().Name() == "Geom_RectangularTrimmedSurface":
        surf = surf.BasisSurface()
    a = GeomAdaptor_Surface(surf)
    u0, u1, v0, v1 = a.FirstUParameter(), a.LastUParameter(), a.FirstVParameter(), a.LastVParameter()
    if surf.IsUPeriodic():
        u0, u1 = 0.0, surf.UPeriod()
    if surf.IsVPeriodic():
        v0, v1 = 0.0, surf.VPeriod()
    u0, u1, v0, v1 = max(u0, -size), min(u1, size), max(v0, -size), min(v1, size)
    if a.GetType() == GeomAbs_Cone:
        cone = a.Cone()
        apex = -cone.RefRadius() / math.sin(cone.SemiAngle())
        _fu0, _fu1, fv0, _fv1 = BRepTools.UVBounds_s(face.wrapped)
        if fv0 >= apex:
            v0 = max(v0, apex + 1e-6 * size)
        else:
            v1 = min(v1, apex - 1e-6 * size)
    mk = BRepBuilderAPI_MakeFace(surf, u0, u1, v0, v1, 1e-7)
    if not mk.IsDone():
        raise FeatureError("Could not extend the selected face – use Extend: To Adjacent Faces")
    return mk.Face()


def _plane_target(pt, m):
    return {"kind": "plane", "pt": cq.Vector(pt), "m": cq.Vector(m).normalized()}


def _resolve_object(state, ctx, obj, key, what, extend=None, size=1000.0):
    """Resolve an F5 object ref for To Object / Start Object.

    Returns {"kind": "plane", pt, m} | {"kind": "vertex", pt} | {"kind": "shape", tools: [TopoDS], mode:
    "face" | "body" | "through", body: cq.Shape | None, box: [cq.Shape]}."""
    if not isinstance(obj, dict) or not obj.get("kind"):
        raise FeatureError(f"Select the object to extrude {what}")
    kind = obj["kind"]
    if kind == "plane":
        spec = {"ref": obj["name"]} if obj.get("name") else {"ref": "plane", "id": obj.get("id")}
        pl = resolve_plane(state, ctx, spec)
        return _plane_target(cq.Vector(*pl.origin), cq.Vector(*pl.normal))
    if kind == "vertex":
        return {"kind": "vertex", "pt": _vertex_point(state, obj, key)}
    if kind == "face":
        item = {k: v for k, v in obj.items() if k != "kind"}
        found = resolve_faces(state, {"items": [item]}, key)
        bid, faces = next(iter(found.items()))
        face = faces[0]
        body = state.body(bid)["shape"]
        if extend == "adjacent":
            return {"kind": "shape", "tools": _adjacent_faces(body, face), "mode": "face", "body": None,
                    "box": [body]}
        if face.geomType() == "PLANE":
            fi = face_info(face.wrapped)
            return _plane_target(cq.Vector(*fi["p"]), cq.Vector(*fi["n"]))
        return {"kind": "shape", "tools": [_extended_face(face, size)], "mode": "face", "body": None,
                "box": [body]}
    if kind == "body":
        try:
            b = state.body(obj.get("body"))
        except FeatureError:
            raise ReferenceLost(f"Body '{obj.get('body')}' no longer exists – reselect the object",
                                {key: [0]}) from None
        return {"kind": "shape", "tools": [b["shape"].wrapped], "mode": "through" if extend == "through" else "body",
                "body": b["shape"], "box": [b["shape"]]}
    raise FeatureError(f"Unknown object kind '{kind}'")


# --------------------------------------------------------------------------- To Object

def _samples(face, k=12):
    """Points along the boundary of a face (where does a plane cut this profile)."""
    pts = []
    for e in face.Edges():
        pts += [e.positionAt(i / k) for i in range(k + 1)]
    return pts or [face.Center()]


def _on_plane(face, pt, m, tol):
    if face.geomType() != "PLANE":
        return False
    try:
        fn = face.normalAt()
    except Exception:  # noqa: BLE001
        return False
    if abs(fn.dot(m)) < 1 - 1e-6:
        return False
    return abs((face.Center() - pt).dot(m)) <= tol


def _touches_plane(solid, pt, m, tol):
    return any(_on_plane(fc, pt, m, tol) for fc in solid.Faces())


def _split(shape, tools):
    sp = BRepAlgoAPI_Splitter()
    args, tl = TopTools_ListOfShape(), TopTools_ListOfShape()
    args.Append(shape.wrapped)
    for t in tools:
        tl.Append(t)
    sp.SetArguments(args)
    sp.SetTools(tl)
    sp.SetNonDestructive(True)
    sp.Build()
    if not sp.IsDone():
        raise FeatureError("Extrude to object failed: the kernel could not intersect the extrude with the "
                           "selected object")
    return _solids(cq.Shape.cast(sp.Shape()))


def _reach(face, n, shapes, off):
    """Distance along n from the profile centre to the far side of `shapes` (bounding box), plus the offset."""
    bb = cq.Compound.makeCompound(shapes).BoundingBox()
    c = face.Center()
    far = max((cq.Vector(x, y, z) - c).dot(n) for x in (bb.xmin, bb.xmax) for y in (bb.ymin, bb.ymax)
              for z in (bb.zmin, bb.zmax))
    return far + off


def _to_plane(face, n, taper, tgt, off, size):
    """Prism from `face` along n up to the plane target. Returns (tool, None) or (None, 'miss' | 'partial')."""
    m, pt = tgt["m"], tgt["pt"] + n * off
    denom = n.dot(m)
    if abs(denom) < 1e-6:
        raise FeatureError("The target face / plane is parallel to the extrude direction")
    if abs(denom) > 0.999999:
        dist = (pt - face.Center()).dot(m) / denom
        if abs(dist) < 1e-9:
            raise FeatureError("The profile already lies on the target face (distance is zero)")
        if dist < 0:
            return None, "miss"
        return _prism(face, n * dist, taper), None
    ds = [(pt - q).dot(m) / denom for q in _samples(face)]
    if max(ds) <= 1e-9:
        return None, "miss"
    if min(ds) <= 1e-9:
        return None, "partial"
    long = _prism(face, n * (max(ds) * 1.05 + 1), taper)
    keep_n = m if denom > 0 else -m
    tool = _cut_beyond_plane(long, pt, keep_n, size + max(ds))
    if tool is None:
        raise FeatureError("Extrude to object produced nothing")
    return tool, None


def _to_shape(face, n, taper, tgt, off, slant=None, size=1000.0):
    """Prism from `face` along n up to a face / body target (splitter). `slant` = (pt, m): the extrude starts
    on that slanted plane instead of the profile plane. Returns (tool, None) or (None, 'miss' | 'partial')."""
    tools = tgt["tools"]
    if off:
        tr = cq.Vector(n * off)
        tools = [cq.Shape.cast(t).translate(tr).wrapped for t in tools]
    reach = _reach(face, n, tgt["box"], off)
    if slant is None:
        if reach <= 1e-9:
            return None, "miss"
        reach = reach * 1.05 + 1
        T = _prism(face, n * reach, taper)
        spt, sm = face.Center(), n
    else:
        spt, sm = slant
        ds = [(spt - q).dot(sm) / n.dot(sm) for q in _samples(face)]
        if reach <= min(ds):
            return None, "miss"
        reach = max(reach, max(ds)) * 1.05 + 1
        R = abs(min(ds)) + 1
        T = _cut_beyond_plane(_prism(face.translate(n * -R), n * (R + reach)), spt, -sm, R + reach + size)
        if T is None:
            return None, "miss"
    cap_pt = face.Center() + n * reach
    tol = max(1e-5, 1e-7 * reach)
    info = [(p, _touches_plane(p, spt, sm, tol), _touches_plane(p, cap_pt, n, tol)) for p in _split(T, tools)]
    starts = [p for p, s, _c in info if s]
    misses = [p for p, s, c in info if s and c]
    if not starts or len(misses) == len(starts):
        return None, "miss"
    if misses:
        return None, "partial"
    if tgt["mode"] == "through":
        keep = [p for p, _s, c in info if not c]
    else:
        keep = starts
        if tgt["mode"] == "body":
            for p in keep:
                if _common_volume(tgt["body"], p) > 0.5 * _volume(p):
                    raise FeatureError("The profile starts inside the target body – pick another object or use "
                                       "Extend: Through Body")
    tool = _single(_clean_result(_fuse_all(keep))) if len(keep) > 1 else keep[0]
    if tool is None:
        raise FeatureError("Extrude to object produced pieces that do not connect")
    return tool, None


def _target(state, ctx, f, size):
    if f.get("toObject"):
        return _resolve_object(state, ctx, f["toObject"], "toObject", "to", f.get("toExtend"), size)
    if f.get("toFace"):
        pl = resolve_plane(state, ctx, f["toFace"])
        return _plane_target(cq.Vector(*pl.origin), cq.Vector(*pl.normal))
    raise FeatureError("Select the object to extrude to (a face, plane, body or vertex)")


def _to_one(face, n, taper, tgt, off, size, slant=None):
    if tgt["kind"] == "vertex":
        tgt = _plane_target(tgt["pt"], n)
    if tgt["kind"] == "plane":
        if slant is not None:   # slanted start: split by a big plane
            big = cq.Face.makePlane(size * 8, size * 8, tgt["pt"], tgt["m"])
            return _to_shape(face, n, taper, {"tools": [big.wrapped], "mode": "face", "box": [big]}, off, slant,
                             size)
        return _to_plane(face, n, taper, tgt, off, size)
    return _to_shape(face, n, taper, tgt, off, slant, size)


# --------------------------------------------------------------------------- start

def _start_spec(state, ctx, f, size):
    """None (profile plane), ("shift", s) or ("object", target, offset)."""
    mode = f.get("start")
    so = ctx.ev(f.get("startOffset"), 0)
    if mode in (None, ""):
        mode = "offset" if so else "profile"
    if mode not in STARTS:
        raise FeatureError(f"Unknown start '{mode}' (use profile, offset or object)")
    if mode == "profile":
        return None
    if mode == "offset":
        return ("shift", so) if so else None
    obj = f.get("startObject")
    if not obj:
        raise FeatureError("Select the face, plane or vertex to start the extrude from")
    if isinstance(obj, dict) and obj.get("kind") == "body":
        raise FeatureError("Start object must be a face, a plane or a vertex (not a body)")
    tgt = _resolve_object(state, ctx, obj, "startObject", "from", "selected", size() if callable(size) else size)
    if tgt["kind"] == "shape":
        raise FeatureError("Start object must be a flat face, a plane or a vertex – curved start faces are not "
                           "supported")
    return ("object", tgt, so)


def _start_for(spec, face, n):
    """Where this profile starts: (shift along n, None), or (None, (pt, m)) for a slanted start plane (m points
    along n)."""
    if spec is None:
        return 0.0, None
    if spec[0] == "shift":
        return spec[1], None
    tgt, so = spec[1], spec[2]
    if tgt["kind"] == "vertex":
        return (tgt["pt"] - face.Center()).dot(n) + so, None
    m, pt = tgt["m"], tgt["pt"] + n * so
    denom = n.dot(m)
    if abs(denom) < 1e-6:
        raise FeatureError("The start face / plane is parallel to the extrude direction")
    if abs(denom) > 0.999999:
        return (pt - face.Center()).dot(m) / denom, None
    return None, (pt, m if denom > 0 else -m)


def _slanted_between(face, n, slant, lo, hi, size):
    """The prism of `face` between the slanted start plane shifted by lo and by hi along n (lo < hi)."""
    pt, m = slant
    ds = [(pt - q).dot(m) / n.dot(m) for q in _samples(face)]
    R = max(abs(min(ds)), abs(max(ds))) + abs(lo) + abs(hi) + 1
    big = R * 2 + size
    t = _prism(face.translate(n * -R), n * (2 * R))
    t = _cut_beyond_plane(t, pt + n * hi, m, big)
    t = _cut_beyond_plane(t, pt + n * lo, -m, big) if t is not None else None
    if t is None:
        raise FeatureError("Extrude from the start object produced nothing")
    return t


# --------------------------------------------------------------------------- tool

def _build_tool(state, ctx, f, profs, extent, sign, d, d2, taper, taper2, start_spec, tgt=None):
    """Union of the prisms of every profile. `sign` = -1 reverses the extrude direction.
    For extent `to` returns (tool, None) or (None, 'miss' | 'partial')."""
    solids, whys = [], []
    # the model size (an optimal box of every body) only matters for to / all / slanted starts: measured on demand
    size_box = []

    def model_size():
        if not size_box:
            size_box.append(_model_size(state))
        return size_box[0]
    off = ctx.ev(f.get("toOffset"), 0) if extent == "to" else 0.0
    for p in profs:
        face, n = p.face, p.normal * sign
        shift, slant = _start_for(start_spec, face, n)
        if slant is not None and (taper or taper2):
            raise FeatureError("Taper is not available with a slanted start face – set the taper to 0")
        if slant is None and shift:
            face = face.translate(n * shift)
        if extent == "to":
            tool, why = _to_one(face, n, taper, tgt, off, model_size(), slant)
            if why:
                whys.append(why)
            else:
                solids.append(tool)
        elif slant is not None:
            if extent == "distance":
                lo, hi = min(0.0, d), max(0.0, d)
            elif extent == "symmetric":
                hi = d if f.get("halfLength") else d / 2
                lo = -hi
            elif extent == "two":
                lo, hi = min(d, -d2, 0.0), max(d, -d2, 0.0)
            else:
                lo, hi = (-model_size() if f.get("bothSides") else 0.0), model_size()
            solids.append(_slanted_between(face, n, slant, lo, hi, model_size()))
        elif extent == "distance":
            solids.append(_prism(face, n * d, taper))
        elif extent == "symmetric":
            half = d if f.get("halfLength") else d / 2
            if taper:
                a, b = _prism(face, n * half, taper), _prism(face, n * -half, taper)
                solids.append(_single(_clean_result(a.fuse(b))))
            else:
                solids.append(_prism(face.translate(n * -half), n * (2 * half)))
        elif extent == "two":
            if abs(d) >= 1e-9:
                solids.append(_prism(face, n * d, taper))
            if abs(d2) >= 1e-9:
                solids.append(_prism(face, n * -d2, taper2))
        elif extent == "all":
            if f.get("bothSides"):
                solids.append(_prism(face.translate(n * -model_size()), n * (2 * model_size())))
            else:
                solids.append(_prism(face, n * model_size()))
    if extent == "to":
        if "partial" in whys or (whys and solids):
            return None, "partial"
        if whys:
            return None, "miss"
        return _fuse_all(solids), None
    return _fuse_all(solids)


def _to_tool(state, ctx, f, profs, sign, taper, start_spec):
    """Extent `to`: (tool, sign, auto_flipped). Flip absent / null = towards the object (either side)."""
    tgt = _target(state, ctx, f, _model_size(state))
    flip = f.get("flip")
    tool, why = _build_tool(state, ctx, f, profs, "to", sign, 0, 0, taper, 0, start_spec, tgt)
    if tool is not None:
        return tool, sign, False
    if why == "partial":
        hint = (" – try Extend: To Adjacent Faces" if (f.get("toObject") or {}).get("kind") == "face"
                and f.get("toExtend") == "adjacent" else "")
        raise FeatureError(OUTSIDE_MSG + (hint if hint else " – make sure the whole profile meets it"))
    other, why2 = _build_tool(state, ctx, f, profs, "to", -sign, 0, 0, taper, 0, start_spec, tgt)
    if other is not None:
        if flip is None:
            return other, -sign, True
        raise FeatureError("The target is behind the profile – " + ("untick Flip" if flip else "tick Flip")
                           + " to extrude towards it")
    if why2 == "partial":
        raise FeatureError(OUTSIDE_MSG + " – make sure the whole profile meets it")
    if ctx.ev(f.get("toOffset"), 0):
        raise FeatureError("The extrude never reaches the selected object (the offset may put the end before the "
                           "profile)")
    raise FeatureError("The extrude never reaches the selected object – " + OUTSIDE_MSG[0].lower() + OUTSIDE_MSG[1:])


# --------------------------------------------------------------------------- thin extrude

def _fmt_pt(p):
    return "(" + ", ".join(f"{v:.2f}".rstrip("0").rstrip(".") for v in (p.x, p.y, p.z)) + ")"


def _chains(edges, tol):
    """Group edges into wires: closed single curves as they are, the rest into connected chains (one wire per
    chain; a branch is an error)."""
    wires = [cq.Wire.assembleEdges([e]) for e in edges if e.IsClosed()]
    rest = [e for e in edges if not e.IsClosed()]
    nodes = []

    def node(p):
        for i, q in enumerate(nodes):
            if (p - q).Length <= tol:
                return i
        nodes.append(p)
        return len(nodes) - 1

    ends = [(node(e.startPoint()), node(e.endPoint())) for e in rest]
    deg = [0] * len(nodes)
    for a, b in ends:
        deg[a] += 1
        deg[b] += 1
    for i, dg in enumerate(deg):
        if dg > 2:
            raise FeatureError(f"The thin extrude curves branch at {_fmt_pt(nodes[i])} – each wall must be one "
                               f"chain of curves")
    used = set()
    for k0 in range(len(rest)):
        if k0 in used:
            continue
        comp, stack = {k0}, [k0]
        while stack:
            k = stack.pop()
            for j, ab in enumerate(ends):
                if j not in comp and set(ab) & set(ends[k]):
                    comp.add(j)
                    stack.append(j)
        used |= comp
        free = [x for k in comp for x in ends[k] if deg[x] == 1]
        cur = free[0] if free else ends[min(comp)][0]
        order, left = [], set(comp)
        while left:
            k = next((k for k in sorted(left) if cur in ends[k]), None)
            if k is None:
                break
            left.discard(k)
            a, b = ends[k]
            order.append(rest[k] if a == cur else cq.Edge(rest[k].wrapped.Reversed()))
            cur = b if a == cur else a
        try:
            wires.append(cq.Wire.assembleEdges(order))
        except Exception:  # noqa: BLE001
            raise FeatureError("Could not join the thin extrude curves into one chain – check for tiny gaps") from None
    return wires


def _straight(w):
    """Unit direction of a wire whose edges all lie on one straight line, else None (OCCT cannot find the plane
    of such a wire, so it is offset by hand)."""
    a, b = w.startPoint(), w.endPoint()
    if (b - a).Length < 1e-9 or any(e.geomType() != "LINE" for e in w.Edges()):
        return None
    d = (b - a).normalized()
    for v in w.Vertices():
        r = v.Center() - a
        if (r - d * r.dot(d)).Length > 1e-7 * max(1.0, w.Length()):
            return None
    return d


def _offset_open(w, d, n):
    sd = _straight(w)
    if sd is not None:      # + = the (normal x direction) side
        return w.translate(n.cross(sd).normalized() * d)
    try:
        mo = BRepOffsetAPI_MakeOffset()
        mo.Init(GeomAbs_Intersection, True)
        mo.AddWire(w.wrapped)
        mo.Perform(d)
        ok = mo.IsDone()
        s = cq.Shape.cast(mo.Shape()) if ok else None
    except Exception:  # noqa: BLE001
        s = None
    ws = [] if s is None else ([s] if s.ShapeType() == "Wire" else s.Wires())
    if len(ws) != 1 or ws[0].IsClosed():
        raise FeatureError(f"Could not offset the curve by {abs(d):g} mm (wall thickness too large for its bends?)")
    return ws[0]


def _offset_closed(w, d):
    try:
        r = w.offset2D(d, "intersection")
    except Exception:  # noqa: BLE001
        r = []
    if len(r) != 1:
        raise FeatureError(f"Wall thickness too large for this profile (cannot offset it by {abs(d):g} mm)")
    return r[0]


def _side1_sign(w, n, t):
    """Offset sign that puts an open chain's wall on Side 1: the concave side of a bent chain (the inside of an
    open rectangle, like a closed loop's Side 1), for a straight chain the left side (sketch normal x direction)
    with the direction pointing along +X (else +Y, else +Z)."""
    h = min(t, 1e-2 * max(w.Length(), 1e-6))
    lp, lm = _offset_open(w, h, n).Length(), _offset_open(w, -h, n).Length()
    if abs(lp - lm) > 1e-6 * max(lp, lm, 1e-9) + 1e-9:
        return 1 if lp < lm else -1
    d = w.endPoint() - w.startPoint()
    for c in (d.x, d.y, d.z):
        if abs(c) > 1e-9:
            if c < 0:
                d = -d
            break
    left = n.cross(d)
    mid = _offset_open(w, h, n).positionAt(0.5) - w.positionAt(0.5)
    return 1 if mid.dot(left) > 0 else -1


def _thin_face(w, t, loc, n):
    """Cross section of the wall along wire `w` (thickness t, location side1 | side2 | center)."""
    try:
        if w.IsClosed():
            a0 = cq.Face.makeFromWires(w).Area()
            out = 1 if cq.Face.makeFromWires(_offset_closed(w, t)).Area() > a0 else -1
            if loc == "side1":      # inside the loop: the sketch gives the outer size
                outer, inner = w, _offset_closed(w, -out * t)
            elif loc == "side2":
                outer, inner = _offset_closed(w, out * t), w
            else:
                outer, inner = _offset_closed(w, out * t / 2), _offset_closed(w, -out * t / 2)
            face = cq.Face.makeFromWires(outer, [inner])
        else:
            s1 = _side1_sign(w, n, t)
            if loc == "side1":
                a, b = w, _offset_open(w, s1 * t, n)
            elif loc == "side2":
                a, b = w, _offset_open(w, -s1 * t, n)
            else:
                a, b = _offset_open(w, t / 2, n), _offset_open(w, -t / 2, n)
            a0, a1 = a.startPoint(), a.endPoint()
            b0, b1 = b.startPoint(), b.endPoint()
            if (b0 - a0).Length > (b1 - a0).Length:
                b0, b1 = b1, b0
            edges = list(a.Edges()) + [cq.Edge.makeLine(a1, b1)] + list(b.Edges()) + [cq.Edge.makeLine(b0, a0)]
            face = cq.Face.makeFromWires(cq.Wire.assembleEdges(edges))
    except FeatureError:
        raise
    except Exception:  # noqa: BLE001
        raise FeatureError("Could not build the thin wall from these curves (wall thickness too large?)") from None
    if not face.isValid() or face.Area() <= 1e-9:
        raise FeatureError("The thin wall intersects itself – reduce the wall thickness")
    return face


def _thin_profiles(state, ctx, f):
    """Thin extrude input as [Profile] whose faces are the wall cross sections."""
    t = ctx.ev(f.get("thickness"), 2)
    if not t > 1e-9:
        raise FeatureError(f"Wall thickness must be positive (got {t:g})")
    loc = (f.get("wallLocation") or "side1").lower()
    if loc not in WALLS:
        raise FeatureError(f"Unknown wall location '{loc}' (use side1, side2 or center)")
    loops = []   # (wire, normal, sketch, plane)
    prof = f.get("profiles", "auto")
    has_faces = bool(f.get("faces") and (f["faces"].get("items") or f["faces"].get("selector")))
    curves = f.get("curves") if isinstance(f.get("curves"), dict) else None
    if curves is None and f.get("entities") and f.get("sketch"):     # the dialog's Curves field (f.sketch + ids)
        curves = {"sketch": f["sketch"], "entities": f["entities"]}
    if isinstance(prof, list) and prof:
        for p in sketch_profile_faces(state, f):
            loops += [(w, p.normal, p.sketch, p.plane) for w in [p.face.outerWire()] + p.face.innerWires()]
    if has_faces:
        for p in profile_faces(state, {"faces": f["faces"], "profiles": "none"}):
            loops += [(w, p.normal, None, None) for w in [p.face.outerWire()] + p.face.innerWires()]
    sid, ids = None, None
    if curves and curves.get("sketch"):
        sid, ids = curves["sketch"], curves.get("entities")
        if ids is not None and not isinstance(ids, list):
            raise FeatureError("Bad thin extrude curve selection")
        if ids is not None and not ids:
            ids = None
    elif not loops and f.get("sketch") and prof != "none":
        sid = f["sketch"]
    if sid:
        sk = state.sketches.get(sid)
        if sk is None:
            raise FeatureError(f"Sketch '{sid}' not found or failed")
        all_edges = sketch_edges(sk["data"], sk["plane"], include_construction=ids is not None)
        if ids is not None:
            have = {eid for eid, _ in all_edges}
            missing = [i for i in ids if i not in have]
            if missing:
                raise FeatureError(f"Curve{'s' if len(missing) > 1 else ''} {', '.join(map(str, missing))} not "
                                   f"found in sketch {sid}")
        edges = [e for eid, e in all_edges if ids is None or eid in ids]
        if not edges:
            raise FeatureError(f"Sketch {sid} has no curves to thin extrude")
        size = max(1.0, cq.Compound.makeCompound(edges).BoundingBox().DiagonalLength)
        n = cq.Vector(*sk["plane"].normal)
        loops += [(w, n, sid, sk["plane"]) for w in _chains(edges, max(1e-4, 1e-6 * size))]
    if not loops:
        raise FeatureError("Select the curves or profiles for the thin extrude")
    profs = [Profile(_thin_face(w, t, loc, n), n, None, s, pl) for w, n, s, pl in loops]
    return profs, _thin_anchor(loops[0][0], loops[0][1], profs[0].face, t, loc)


def _thin_anchor(w, n, face, t, loc):
    """Where the dialog's wall thickness handle sits: the middle `p` of the longest edge of the first input chain
    and the in-plane unit direction `d` towards the wall (Side 1 / Side 2; Center: either side, the handle then
    drags t / 2)."""
    try:
        e = max(w.Edges(), key=lambda x: x.Length())
        p, tan = e.positionAt(0.5), e.tangentAt(0.5)
        left = n.cross(tan)
        if left.Length < 1e-9:
            return None
        left = left.normalized()
        q = cq.Vertex.makeVertex(*(p + left * (t / 2)).toTuple())
        d = left if face.distance(q) <= 1e-6 * max(1.0, t) else -left
    except Exception:  # noqa: BLE001  (only a UI hint)
        return None
    return {"p": list(p.toTuple()), "d": list(d.toTuple()), "location": loc}


def _handle_frame(profs, sign, start_spec, at=None):
    """Arrow frame for the dialog handles: origin = the centre of the first profile (or the point `at` in its
    plane) moved to where the extrude starts (start offset / start object applied), n = the extrude direction."""
    p = profs[0]
    n = p.normal * sign
    o = cq.Vector(*at) if at else p.face.Center()
    try:
        shift, slant = _start_for(start_spec, p.face, n)
    except FeatureError:
        shift, slant = 0.0, None
    if slant is not None:
        pt, m = slant
        shift = (pt - o).dot(m) / n.dot(m)
    o = o + n * (shift or 0.0)
    return {"o": list(o.toTuple()), "n": list(n.toTuple())}


# --------------------------------------------------------------------------- local prism on the own body

def _local_prism(state, f, profs, extent, op, sign, d, taper, start, tool):
    """A planar face extruded onto its own body (join outwards / cut inwards) as a BRepFeat local prism.
    Returns the affected body ids, or None when it does not apply / fails (caller uses the boolean)."""
    if extent != "distance" or start or op not in ("join", "cut") or len(profs) != 1:
        return None
    p = profs[0]
    if p.body is None:
        return None
    targets = f.get("targets")
    if targets and list(targets) != [p.body]:
        return None
    try:
        body = state.body(p.body)
    except FeatureError:
        return None
    if any(b is not body and _touches(b["shape"], tool) for b in state.bodies):
        return None
    along = d * sign            # > 0: along the outward face normal
    if op == "join" and along <= 0 or op == "cut" and (along >= 0 or taper):
        return None
    base = body["shape"]
    v0, vt = _volume(base), _volume(tool)
    expect = v0 + vt if op == "join" else v0 - _common_volume(base, tool)
    if expect <= _eps(v0):
        return None             # would consume the body: the checked boolean reports it
    try:
        fw = p.face.wrapped
        if taper:
            mp = BRepFeat_MakeDPrism(base.wrapped, fw, fw, math.radians(taper), 1, True)
        else:
            n = p.normal * (1 if along > 0 else -1)
            mp = BRepFeat_MakePrism(base.wrapped, fw, fw, gp_Dir(n.x, n.y, n.z), 1 if op == "join" else 0, True)
        mp.Perform(abs(along))
        if not mp.IsDone():
            return None
        res = _clean_result(cq.Shape.cast(mp.Shape()))
    except Exception:  # noqa: BLE001
        return None
    sol = _solids(res)
    if len(sol) != 1 or not _is_valid(sol[0]):
        return None
    if abs(_volume(sol[0]) - expect) > max(1e-6 * max(v0, vt), 1e-6):
        return None
    state.set_shape(body, sol[0])
    return [body["id"]]


def _sliver_warning(state, ids):
    for bid in ids:
        try:
            b = state.body(bid)
        except FeatureError:
            continue
        tiny = [fc for fc in b["shape"].Faces() if fc.Area() < 1e-4]
        if tiny:
            state.warnings.append(f"Extrude left {len(tiny)} sliver face{'s' if len(tiny) > 1 else ''} on "
                                  f"{b['name']} – later fillets / chamfers may fail there")


# --------------------------------------------------------------------------- face names (Stage 3)

def _tag_tool(state, f, tool, profs, sign, ctx):
    """Name the tool's faces: start / end caps and side/<sketch entity id> (body-face profiles: side/<tag of
    the body face across that edge>). A naming failure leaves the tool unnamed (generic names later)."""
    if not naming.ENABLED:
        return
    try:
        curves = naming.sketch_curves(state, [p.sketch for p in profs if p.sketch])
        for p in profs:
            if p.body is not None:
                curves += naming.face_curves(state, p.body, p.face)
        n = profs[0].normal * sign
        extra = ctx.ev(f.get("thickness"), 2) if f.get("thin") else 0.0
        naming.register(tool, naming.swept_tags(tool, f["id"], curves, n=(n.x, n.y, n.z), along=True,
                                                extra_tol=extra))
    except Exception:  # noqa: BLE001
        pass


# --------------------------------------------------------------------------- handler

def f_extrude(state, ctx, f):
    extent = {"through": "all", "toFace": "to", "toObject": "to"}.get(f.get("extent") or "distance",
                                                                      f.get("extent") or "distance")
    if extent not in EXTENTS:
        raise FeatureError(f"Unknown extent '{extent}'")
    op = (f.get("operation") or "new").lower()
    if op in ("newbody", "new body"):
        op = "new"
    if op not in ("new", "join", "cut", "intersect", "auto"):
        raise FeatureError(f"Unknown operation '{op}'")
    targets = f.get("targets") or None
    taper = ctx.ev(f.get("taper"), 0) if extent in ("distance", "symmetric", "two", "to") else 0.0
    taper2 = ctx.ev(f.get("taper2"), 0) if extent == "two" else 0.0
    for t in (taper, taper2):
        if not abs(t) < 89.9:
            raise FeatureError(f"Taper angle must be between -89.9° and 89.9° (got {t:g}°)")
    d, d2 = _distances(ctx, f, extent)
    anchor = None
    if f.get("thin"):
        profs, anchor = _thin_profiles(state, ctx, f)
    else:
        profs = profile_faces(state, f)
    start_spec = _start_spec(state, ctx, f, lambda: _model_size(state))

    flip = f.get("flip")
    sign = -1 if flip else 1
    auto_flip = False
    if extent == "to":
        tool, sign, auto_flip = _to_tool(state, ctx, f, profs, sign, taper, start_spec)
    else:
        tool = _build_tool(state, ctx, f, profs, extent, sign, d, d2, taper, taper2, start_spec)
    if (flip is None and op in ("cut", "intersect") and state.bodies
            and (extent == "distance" or extent == "all" and not f.get("bothSides"))):
        # auto direction: a cut that misses all material goes to the other side of the profile, if that helps
        eps = _eps(_volume(tool))
        if _overlap(state, tool, targets) <= eps:
            other = _build_tool(state, ctx, f, profs, extent, -sign, d, d2, taper, taper2, start_spec)
            if _overlap(state, other, targets) > eps:
                tool, sign, auto_flip = other, -sign, True
    if op == "auto":
        op = _resolve_auto(state, tool, targets)
        resolved = op
    else:
        resolved = None

    _tag_tool(state, f, tool, profs, sign, ctx)
    state.tools[f["id"]] = {"shape": tool, "op": op, "targets": targets}
    before = {b["id"] for b in state.bodies}
    affected = _local_prism(state, f, profs, extent, op, sign, d, taper, start_spec, tool)
    if affected is not None:
        _record_affected(state, f["id"], affected)
    else:
        affected = apply_operation(state, tool, op, targets, f["id"]) or []
    if any(p.body is not None for p in profs) and op in ("join", "cut"):
        _sliver_warning(state, affected)
    info = {"participants": [i for i in affected if i in before]}
    if resolved:
        info["operationResolved"] = resolved
    if auto_flip:
        info["autoFlip"] = True
    try:    # where the dialog's handles go (thin extrude / start object, see manipulators/extrude.js)
        info["frame"] = _handle_frame(profs, sign, start_spec)
        if anchor:  # the thickness handle: the anchor point moved to where the extrude starts
            info["thinAnchor"] = {**anchor, "p": _handle_frame(profs, sign, start_spec, anchor["p"])["o"]}
    except Exception:  # noqa: BLE001
        pass
    state.status_info = info


HANDLERS = {"extrude": f_extrude}
