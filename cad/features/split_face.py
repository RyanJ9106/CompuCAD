"""Split Face (Solid > Modify > Split Face).

The picked faces of a body are divided along a splitting tool; the solid itself does not change (same volume,
more faces). Used to set up a draft or a press-pull on part of a face.

Feature keys:
- faces          faces to split (F2 face items; several bodies allowed)
- tool           the splitting tool when toolType is 'object' (default): a plane spec ("XY", {"ref": "face"...},
                 {"ref": "plane", "id"}), or an F5 object ref {kind: 'plane'|'face'|'body', ...}
- sketch / entities   sketch curves as the tool (toolType 'sketch'; entities [] = every non-construction curve)
- splitType      'surface' (default): the tool surface itself (sketch curves are extruded along the sketch normal)
                 'vector': sketch curves are extruded along `direction` (axis spec; default the sketch normal)
                 'closest': sketch curves are projected onto the faces along the closest distance
- extendTool     (default true) a finite tool face / sketch line is extended so it crosses the faces completely

Helpers used by Draft and Split Body: `split_shape_faces`, `plane_sheet`, `tool_sheet`, `resolve_object`.
"""
from __future__ import annotations

import cadquery as cq
from OCP.BRepAlgoAPI import BRepAlgoAPI_Section
from OCP.BRepFeat import BRepFeat_SplitShape
from OCP.TopAbs import TopAbs_EDGE
from OCP.TopExp import TopExp_Explorer
from OCP.TopoDS import TopoDS

from ..sketchgeo import sketch_edges
from ..core.ops import _is_valid, _volume
from ..core.refs import _axis_from_spec, resolve_faces, resolve_plane
from ..core.state import FeatureError, _model_size, _solids

# --------------------------------------------------------------------------- tool geometry


def plane_sheet(pl, L):
    """A planar face big enough to cross the whole model (size 4 L) for plane `pl`."""
    return cq.Face.makePlane(L * 4, L * 4, cq.Vector(*pl.origin), cq.Vector(*pl.normal))


def extended_face(face, L):
    """`face` grown along its own surface so it crosses everything within L (planes: a big square; cylinders /
    cones: the full turn, long; other surfaces: the face itself)."""
    from OCP.BRepAdaptor import BRepAdaptor_Surface
    from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeFace
    from OCP.BRep import BRep_Tool
    from OCP.GeomAbs import GeomAbs_Cone, GeomAbs_Cylinder, GeomAbs_Plane
    import math
    ad = BRepAdaptor_Surface(face.wrapped)
    t = ad.GetType()
    srf = BRep_Tool.Surface_s(face.wrapped)
    try:
        if t == GeomAbs_Plane:
            n = face.normalAt(face.Center())
            return cq.Face.makePlane(L * 4, L * 4, face.Center(), n)
        if t in (GeomAbs_Cylinder, GeomAbs_Cone):
            mf = BRepBuilderAPI_MakeFace(srf, 0.0, 2 * math.pi, -2 * L, 2 * L, 1e-6)
            if mf.IsDone():
                return cq.Face(mf.Face())
    except Exception:  # noqa: BLE001
        pass
    return face


def resolve_object(state, ctx, ref):
    """F5 object ref / plane spec -> ('plane', Plane) | ('face', cq.Face, body id) | ('body', body dict)."""
    if ref in (None, "", {}):
        raise FeatureError("Select a splitting tool")
    if isinstance(ref, str) or (isinstance(ref, dict) and ("ref" in ref or "origin" in ref)):
        return ("plane", resolve_plane(state, ctx, ref))
    kind = ref.get("kind") if isinstance(ref, dict) else None
    if kind == "plane":
        spec = ref.get("name") or {"ref": "plane", "id": ref.get("id")}
        return ("plane", resolve_plane(state, ctx, spec))
    if kind == "body":
        return ("body", state.body(ref.get("body")))
    if kind == "face":
        sel = resolve_faces(state, {"items": [ref]}, key="tool")
        bid, fcs = next(iter(sel.items()))
        return ("face", fcs[0], bid)
    raise FeatureError(f"Unsupported splitting tool {ref!r}")


def _extend_line(edge, L):
    if edge.geomType() != "LINE":
        return edge
    a, b = edge.startPoint(), edge.endPoint()
    d = (b - a).normalized()
    return cq.Edge.makeLine(a - d * (4 * L), b + d * (4 * L))


def sketch_tool_edges(state, f, extend, L):
    """3D edges of the tool sketch curves (lines extended when `extend`) and the sketch plane."""
    sk = state.sketches.get(f.get("sketch"))
    if sk is None:
        raise FeatureError("Select the splitting sketch curves" if not f.get("sketch")
                           else f"Sketch '{f.get('sketch')}' not found or failed")
    ids = f.get("entities") or None
    edges = [e for eid, e in sketch_edges(sk["data"], sk["plane"]) if ids is None or eid in ids]
    if not edges:
        raise FeatureError("The splitting sketch has no curves (construction curves are not used)")
    if extend:
        edges = [_extend_line(e, L) for e in edges]
    return edges, sk["plane"]


def prism_sheet(edges, direction, L):
    """Ruled sheet: every edge swept from -2L to +2L along `direction` (a cq.Vector)."""
    from OCP.BRepPrimAPI import BRepPrimAPI_MakePrism
    d = direction.normalized()
    faces = []
    for e in edges:
        moved = e.translate(d * (-2 * L))
        pr = BRepPrimAPI_MakePrism(moved.wrapped, (d * (4 * L)).wrapped)
        faces += cq.Shape.cast(pr.Shape()).Faces()
    return cq.Compound.makeCompound(faces)


# --------------------------------------------------------------------------- splitting

def _edges_of(shape):
    out = []
    ex = TopExp_Explorer(shape, TopAbs_EDGE)
    while ex.More():
        out.append(TopoDS.Edge_s(ex.Current()))
        ex.Next()
    return out


def section_edges(face, tool):
    """Edges where `tool` (a shape: sheet / solid) crosses `face`, with p-curves on the face."""
    sec = BRepAlgoAPI_Section(face.wrapped, tool.wrapped, False)
    sec.ComputePCurveOn1(True)
    sec.Approximation(True)
    sec.Build()
    if not sec.IsDone():
        return []
    return _edges_of(sec.Shape())


def section_pairs(shape, faces, tool):
    """[(face, [edges])] where `tool` crosses each of `faces` of `shape`. One section of the whole shape, so
    the cut edges of neighbouring faces share their end vertex (separate sections would not, and the split
    of the second face would fail)."""
    sec = BRepAlgoAPI_Section(shape.wrapped, tool.wrapped, False)
    sec.ComputePCurveOn1(True)
    sec.Approximation(True)
    sec.Build()
    if not sec.IsDone():
        return [(fc, []) for fc in faces]
    from OCP.TopoDS import TopoDS_Face
    out = [(fc, []) for fc in faces]
    for e in _edges_of(sec.Shape()):
        anc = TopoDS_Face()
        if not sec.HasAncestorFaceOn1(e, anc):
            continue
        for fc, lst in out:
            if anc.IsSame(fc.wrapped):
                lst.append(e)
                break
    return out


def projected_edges(face, edges):
    """`edges` projected onto `face` along the closest distance (BRepOffsetAPI_NormalProjection)."""
    from OCP.BRepOffsetAPI import BRepOffsetAPI_NormalProjection
    from OCP.GeomAbs import GeomAbs_C1
    pr = BRepOffsetAPI_NormalProjection(face.wrapped)
    for e in edges:
        pr.Add(e.wrapped)
    pr.SetParams(1e-6, 1e-6, GeomAbs_C1, 14, 16)  # tol3d, tol2d, continuity, max degree, max segments
    try:
        pr.Build()
    except Exception:  # noqa: BLE001
        return []
    if not pr.IsDone():
        return []
    return _edges_of(pr.Projection())


def split_shape_faces(shape, face_edges):
    """Split faces of `shape`: face_edges = [(cq.Face, [TopoDS_Edge])]. Returns (new shape, [[pieces] per
    entry]) where pieces are the cq.Faces the face became (the face itself when it was not split)."""
    ss = BRepFeat_SplitShape(shape.wrapped)
    n = 0
    for fc, edges in face_edges:
        for e in edges:
            try:
                ss.Add(e, fc.wrapped)
                n += 1
            except Exception:  # noqa: BLE001
                pass
    if not n:
        return shape, [[fc] for fc, _ in face_edges]
    try:
        ss.Build()
    except Exception:  # noqa: BLE001
        return shape, [[fc] for fc, _ in face_edges]
    if not ss.IsDone():
        return shape, [[fc] for fc, _ in face_edges]
    res = cq.Shape.cast(ss.Shape())
    res_faces = res.Faces()
    pieces = []
    for fc, _ in face_edges:
        try:
            mods = list(ss.Modified(fc.wrapped))
        except Exception:  # noqa: BLE001
            mods = []
        got = [g for g in res_faces if any(g.wrapped.IsSame(m) for m in mods)]
        pieces.append(got or [g for g in res_faces if g.isSame(fc)] or [fc])
    return res, pieces


def _as_solid(shape):
    sol = _solids(shape)
    if len(sol) == 1:
        return sol[0]
    if shape.ShapeType() == "Shell":
        try:
            return cq.Solid.makeSolid(shape)
        except Exception:  # noqa: BLE001
            return None
    return None


# --------------------------------------------------------------------------- handler

def f_split_face(state, ctx, f):
    from OCP.BRepBuilderAPI import BRepBuilderAPI_Copy
    split_type = (f.get("splitType") or "surface").lower()
    if split_type not in ("surface", "vector", "closest"):
        raise FeatureError(f"Unknown split type '{split_type}' (use surface, vector or closest)")
    tool_type = (f.get("toolType") or ("sketch" if f.get("sketch") and not f.get("tool") else "object")).lower()
    if tool_type not in ("object", "sketch"):
        raise FeatureError(f"Unknown splitting tool type '{tool_type}' (use object or sketch)")
    extend = f.get("extendTool", True) is not False
    faces_spec = f.get("faces") or {}
    if not (faces_spec.get("items") or faces_spec.get("selector")) if isinstance(faces_spec, dict) else not faces_spec:
        raise FeatureError("Select the faces to split")
    sel = resolve_faces(state, faces_spec)
    L = _model_size(state)

    # the tool as: a sheet / solid to intersect with (surface, vector) or curves to project (closest)
    sheet, curves, tool_body = None, None, None
    if tool_type == "sketch":
        edges, spl = sketch_tool_edges(state, f, extend, L)
        if split_type == "closest":
            # planar faces: the closest point is along the face normal (a ruled sheet, crosses the whole face);
            # curved faces: OCCT normal projection of the curves as drawn
            curves = (edges, sketch_tool_edges(state, f, False, L)[0])
        else:
            if split_type == "vector" and f.get("direction") not in (None, "", {}):
                o, d = _axis_from_spec(state, ctx, f.get("direction"), f.get("sketch"))
                dv = cq.Vector(*d)
            else:
                dv = cq.Vector(*spl.normal)
            sheet = prism_sheet(edges, dv, L)
    else:
        if split_type != "surface":
            raise FeatureError("Along vector / closest point need sketch curves as the splitting tool")
        obj = resolve_object(state, ctx, f.get("tool"))
        if obj[0] == "plane":
            sheet = plane_sheet(obj[1], L)
        elif obj[0] == "face":
            sheet = extended_face(obj[1], L) if extend else obj[1]
        else:
            tool_body = obj[1]["id"]
            sheet = obj[1]["shape"]

    n_faces, n_split = 0, 0
    for bid, faces in sel.items():
        if bid == tool_body:
            raise FeatureError("A body cannot split its own faces – pick another splitting tool")
        b = state.body(bid)
        # work on a copy: the split edits edges in place (p-curves) and the input shape is shared with the cache
        cp = BRepBuilderAPI_Copy(b["shape"].wrapped, True, False)
        shape = cq.Shape.cast(cp.Shape())
        own = []
        for fc in faces:
            mod = cp.Modified(fc.wrapped)
            own.append(cq.Face(TopoDS.Face_s(mod.First())) if mod.Size() else fc)
        pairs = [] if curves is not None else section_pairs(shape, own, sheet)
        for fc in own if curves is not None else ():
            if fc.geomType() == "PLANE":
                edges = section_edges(fc, prism_sheet(curves[0], fc.normalAt(fc.Center()), L))
            else:
                edges = projected_edges(fc, curves[1])
            pairs.append((fc, edges))
        n_faces += len(own)
        res, pieces = split_shape_faces(shape, pairs)
        k = sum(1 for p in pieces if len(p) > 1)
        if not k:
            continue
        sol = _as_solid(res)
        v0 = _volume(b["shape"])
        if sol is None or not _is_valid(sol) or abs(_volume(sol) - v0) > max(1e-6, 1e-3 * v0):
            raise FeatureError(f"Split face on {b['name']} produced an invalid solid – try another splitting tool")
        n_split += k
        state.set_shape(b, sol)
    if not n_split:
        raise FeatureError("The splitting tool does not cross the selected faces"
                           + ("" if extend else " – turn on Extend splitting tool"))
    if n_split < n_faces:
        state.warnings.append(f"The splitting tool crosses only {n_split} of the {n_faces} selected faces")


HANDLERS = {"split_face": f_split_face}
