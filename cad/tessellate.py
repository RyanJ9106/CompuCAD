"""Convert OCCT shapes into compact mesh payloads for the web viewer.

Each body mesh keeps a per-B-rep-face triangle range and per-edge polylines so the
viewer can highlight/pick faces and edges, with geometric descriptors that features
store as selections.
"""
from __future__ import annotations

import base64
import math
from collections import OrderedDict

import numpy as np
from OCP.BRep import BRep_Tool
from OCP.BRepAdaptor import BRepAdaptor_Curve, BRepAdaptor_Curve2d, BRepAdaptor_Surface
from OCP.BRepGProp import BRepGProp, BRepGProp_Face
from OCP.BRepMesh import BRepMesh_IncrementalMesh
from OCP.GCPnts import GCPnts_TangentialDeflection
from OCP.GeomAbs import (GeomAbs_BSplineCurve, GeomAbs_BSplineSurface, GeomAbs_Circle, GeomAbs_Cone,
                         GeomAbs_Cylinder, GeomAbs_Ellipse, GeomAbs_Line, GeomAbs_Plane, GeomAbs_Sphere,
                         GeomAbs_Torus)
from OCP.GProp import GProp_GProps
from OCP.TopAbs import TopAbs_EDGE, TopAbs_FACE, TopAbs_REVERSED
from OCP.TopExp import TopExp_Explorer
from OCP.TopExp import TopExp
from OCP.TopLoc import TopLoc_Location
from OCP.TopoDS import TopoDS
from OCP.TopTools import TopTools_IndexedMapOfShape
from OCP.gp import gp_Pnt, gp_Vec

SURF_TYPES = {GeomAbs_Plane: "plane", GeomAbs_Cylinder: "cylinder", GeomAbs_Cone: "cone",
              GeomAbs_Sphere: "sphere", GeomAbs_Torus: "torus", GeomAbs_BSplineSurface: "bspline"}
CURVE_TYPES = {GeomAbs_Line: "line", GeomAbs_Circle: "circle", GeomAbs_Ellipse: "ellipse",
               GeomAbs_BSplineCurve: "bspline"}


def b64(arr: np.ndarray) -> str:
    return base64.b64encode(np.ascontiguousarray(arr).tobytes()).decode("ascii")


def _bbox_diag(shape) -> float:
    try:
        from .core.ops import optimal_box
        bb = optimal_box(shape)   # = shape.BoundingBox(), skipping curved faces that cannot widen it
        return max(bb.DiagonalLength, 1e-3)
    except Exception:  # noqa: BLE001
        return 100.0


def face_info(face, mesh=None) -> dict:
    """Geometric descriptor of a TopoDS_Face (used for selections).
    `mesh=(pts, tris)` computes centroid / area from the triangulation (much faster on
    complex faces such as text)."""
    surf = BRepAdaptor_Surface(face)
    st = SURF_TYPES.get(surf.GetType(), "other")
    if mesh is not None and len(mesh[1]):
        pts, tris = mesh
        v0, v1, v2 = pts[tris[:, 0]], pts[tris[:, 1]], pts[tris[:, 2]]
        ar = np.linalg.norm(np.cross(v1 - v0, v2 - v0), axis=1) / 2
        tot = float(ar.sum())
        cen = ((v0 + v1 + v2) / 3 * ar[:, None]).sum(0) / tot if tot > 0 else pts.mean(0)
        info = {"t": st, "p": [float(cen[0]), float(cen[1]), float(cen[2])], "a": tot}
    else:
        props = GProp_GProps()
        BRepGProp.SurfaceProperties_s(face, props)
        c = props.CentreOfMass()
        info = {"t": st, "p": [c.X(), c.Y(), c.Z()], "a": props.Mass()}
    u = (surf.FirstUParameter() + surf.LastUParameter()) / 2
    v = (surf.FirstVParameter() + surf.LastVParameter()) / 2
    pnt, vec = gp_Pnt(), gp_Vec()
    try:
        BRepGProp_Face(face).Normal(u, v, pnt, vec)
        if vec.Magnitude() > 1e-12:
            vec.Normalize()
            info["n"] = [vec.X(), vec.Y(), vec.Z()]
    except Exception:  # noqa: BLE001
        pass
    if st == "plane":
        pl = surf.Plane()
        d = pl.Axis().Direction()
        n = [d.X(), d.Y(), d.Z()]
        if face.Orientation() == TopAbs_REVERSED:
            n = [-n[0], -n[1], -n[2]]
        info["n"] = n
    elif st == "cylinder":
        cyl = surf.Cylinder()
        ax = cyl.Axis()
        info["r"] = cyl.Radius()
        info["axis"] = [ax.Direction().X(), ax.Direction().Y(), ax.Direction().Z()]
        info["o"] = [ax.Location().X(), ax.Location().Y(), ax.Location().Z()]
    return info


def _edge_in_face(face, edge):
    """The occurrence of `edge` in `face`'s wires (None if absent or a seam, i.e. present twice)."""
    exp = TopExp_Explorer(face, TopAbs_EDGE)
    occ = None
    while exp.More():
        if exp.Current().IsSame(edge):
            if occ is not None and exp.Current().Orientation() != occ.Orientation():
                return None  # seam edge: both sides are the same face
            occ = exp.Current()
        exp.Next()
    return occ


def _cross(a, b):
    return np.array([a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0]])


class _FaceNormals:
    """Per-face cache for `_face_normal_at_edge` (mesh_shape asks for two normals per edge: ~0.4 ms each
    uncached, which made edge descriptors the slowest part of meshing). A planar face's normal is computed
    once; other faces keep their BRepGProp_Face."""
    __slots__ = ("face", "gp", "plane", "n")

    def __init__(self, face):
        self.face = TopoDS.Face_s(face)
        self.gp = None
        self.plane = BRepAdaptor_Surface(self.face, False).GetType() == GeomAbs_Plane
        self.n = None

    def normal(self, occ, u):
        if self.plane and self.n is not None:
            return self.n
        if self.gp is None:
            self.gp = BRepGProp_Face(self.face)
        uv = BRepAdaptor_Curve2d(TopoDS.Edge_s(occ), self.face).Value(u)
        p, v = gp_Pnt(), gp_Vec()
        self.gp.Normal(uv.X(), uv.Y(), p, v)
        if self.plane:
            self.n = v
        return v


def _face_normal_at_edge(face, occ, u, cache=None):
    """(outward normal of `face` at curve parameter `u` of the edge occurrence `occ` in that face,
    orientation of the occurrence) or None. The normal includes the face orientation; the occurrence's
    orientation is the one in the face's wire (material lies to the left of it, seen from outside).
    `cache`: the face's _FaceNormals (optional, faster)."""
    if occ is None:
        return None
    try:
        if cache is not None:
            v = cache.normal(occ, u)
        else:
            uv = BRepAdaptor_Curve2d(TopoDS.Edge_s(occ), TopoDS.Face_s(face)).Value(u)
            p, v = gp_Pnt(), gp_Vec()
            BRepGProp_Face(TopoDS.Face_s(face)).Normal(uv.X(), uv.Y(), p, v)
    except Exception:  # noqa: BLE001
        return None
    mag = v.Magnitude()
    if mag < 1e-12:
        return None
    return np.array([v.X(), v.Y(), v.Z()]) / mag, occ.Orientation()


def edge_info(edge, faces=None) -> dict:
    """Geometric descriptor of a TopoDS_Edge (used for selections): type t, midpoint m, length len,
    end points a / b, circle r / c, line direction dir. With `faces` (the edge's adjacent faces) also
    f1 / f2 (outward normals of the two faces at the midpoint) and convex (True for an outside corner,
    False for an inside corner, None when the faces meet tangentially or only one face is known).
    `faces` items are TopoDS_Face or (face, occurrence of the edge in that face[, _FaceNormals]) tuples (faster)."""
    curve = BRepAdaptor_Curve(edge)
    ct = CURVE_TYPES.get(curve.GetType(), "other")
    u0, u1 = curve.FirstParameter(), curve.LastParameter()
    um = (u0 + u1) / 2
    m = curve.Value(um)
    props = GProp_GProps()
    BRepGProp.LinearProperties_s(edge, props)
    info = {"t": ct, "m": [m.X(), m.Y(), m.Z()], "len": props.Mass()}
    if ct == "circle":
        circ = curve.Circle()
        info["r"] = circ.Radius()
        loc = circ.Location()
        info["c"] = [loc.X(), loc.Y(), loc.Z()]
    a, b = curve.Value(u0), curve.Value(u1)
    info["a"] = [a.X(), a.Y(), a.Z()]
    info["b"] = [b.X(), b.Y(), b.Z()]
    if ct == "line":
        d = curve.Line().Direction()
        info["dir"] = [d.X(), d.Y(), d.Z()]
    if faces:
        nrm = []
        for fc in faces[:2]:
            fc, occ, cache = (fc + (None,))[:3] if isinstance(fc, tuple) else (fc, _edge_in_face(fc, edge), None)
            r = _face_normal_at_edge(fc, occ, um, cache)
            if r is not None:
                nrm.append(r)
        if nrm:
            info["f1"] = [float(x) for x in nrm[0][0]]
        if len(nrm) == 2:
            info["f2"] = [float(x) for x in nrm[1][0]]
            (n1, o1), (n2, _o2) = nrm
            pt, tg = gp_Pnt(), gp_Vec()
            curve.D1(um, pt, tg)
            t = np.array([tg.X(), tg.Y(), tg.Z()])
            if o1 == TopAbs_REVERSED:
                t = -t
            # direction from the edge into face 1 (material is left of the edge, seen from outside)
            into1 = _cross(n1, t)
            ln = math.sqrt(float(into1 @ into1))
            c12 = _cross(n1, n2)
            if ln > 1e-12 and math.sqrt(float(c12 @ c12)) > 1e-3:
                info["convex"] = bool(float(into1 @ n2) / ln < 0)
            else:
                info["convex"] = None
    return info


def triangulation_arrays(tri, loc):
    """(float64 node positions (n, 3) in world space, int64 0-based triangles (m, 3)) of a Poly_Triangulation
    with location `loc` (node order as stored; flip the winding for reversed faces). Bulk tuple reads plus one
    numpy transform: ~1.4x faster than transforming every node through gp_Pnt."""
    nb, nt = tri.NbNodes(), tri.NbTriangles()
    node, trian = tri.Node, tri.Triangle
    pts = np.array([node(k).Coord() for k in range(1, nb + 1)], dtype=float).reshape(-1, 3)
    if not loc.IsIdentity():
        tr = loc.Transformation()
        m = np.array([[tr.Value(r, c) for c in range(1, 5)] for r in range(1, 4)])
        pts = pts @ m[:, :3].T + m[:, 3]
    tris = np.array([trian(k).Get() for k in range(1, nt + 1)], dtype=np.int64).reshape(-1, 3) - 1
    return pts, tris


# --------------------------------------------------------------------------- per-face / per-edge mesh cache (8A)
# A body that changed in one place (a parameter drag, one feature edited) keeps most of its OCCT faces and edges
# (booleans pass untouched faces through), and BRepMesh keeps their triangulations. The Python side of meshing
# (reading the triangulation, the face descriptor, smooth normals, edge polylines + descriptors) is therefore
# cached per face / edge and reused while the face keeps the very same triangulation object (pybind returns the
# same Python wrapper for the same Poly_Triangulation, and the cache holds a reference, so identity is reliable).
# Same inputs, same computations: the payload is identical.
_FACE_MESH: "OrderedDict[tuple, dict]" = OrderedDict()
_EDGE_MESH: "OrderedDict[tuple, tuple]" = OrderedDict()
_FACE_MESH_MAX = 40000
_EDGE_MESH_MAX = 80000


def _face_entry(face):
    """Cached {face, tri, pts, tris (outward winding)} of TopoDS face `face` (+ 'info' / 'nrm' once asked for)."""
    loc = TopLoc_Location()
    tri = BRep_Tool.Triangulation_s(face, loc)
    key = (hash(face), int(face.Orientation()))
    e = _FACE_MESH.get(key)
    if e is not None and e["tri"] is tri and e["face"].IsSame(face) and e["face"].Orientation() == face.Orientation():
        _FACE_MESH.move_to_end(key)
        return e
    e = {"face": face, "tri": tri, "loc": loc, "pts": None, "tris": None}
    if tri is not None:
        pts, tris = triangulation_arrays(tri, loc)
        if face.Orientation() == TopAbs_REVERSED:
            tris = tris[:, [0, 2, 1]]
        e["pts"], e["tris"] = pts, tris
    _FACE_MESH[key] = e
    while len(_FACE_MESH) > _FACE_MESH_MAX:
        _FACE_MESH.popitem(last=False)
    return e


def face_triangles(face):
    """(float64 points, int64 triangles with outward winding) of a meshed TopoDS face, or None (cached)."""
    e = _face_entry(face)
    return None if e["tri"] is None else (e["pts"], e["tris"])


def _face_mesh_data(face):
    """Cached (info, pts, tris, nrm) of a face for `mesh_shape` (pts / tris / nrm None without a triangulation)."""
    e = _face_entry(face)
    if "info" in e:
        return e["info"], e["pts"], e["tris"], e["nrm"]
    tri = e["tri"]
    if tri is None:
        e["info"], e["nrm"] = face_info(face), None
        return e["info"], None, None, None
    pts, tris = e["pts"], e["tris"]
    nb = tri.NbNodes()
    info = face_info(face, (pts, tris))
    nrm = np.zeros((nb, 3))
    if info["t"] == "plane" and "n" in info:
        nrm[:] = info["n"]  # flat face: one normal
    elif tri.HasUVNodes() and nb <= 400:
        # exact surface normals for small curved faces (smooth shading)
        gf = BRepGProp_Face(face)
        p_tmp, v_tmp = gp_Pnt(), gp_Vec()
        for k in range(1, nb + 1):
            uv = tri.UVNode(k)
            try:
                gf.Normal(uv.X(), uv.Y(), p_tmp, v_tmp)
                mag = v_tmp.Magnitude()
                if mag > 1e-12:
                    nrm[k - 1] = (v_tmp.X() / mag, v_tmp.Y() / mag, v_tmp.Z() / mag)
            except Exception:  # noqa: BLE001
                pass
    # big curved faces fall through to the averaged triangle normals below
    # fallback normals where surface normal failed
    bad = np.linalg.norm(nrm, axis=1) < 0.5
    if bad.any() and len(tris):
        v0, v1, v2 = pts[tris[:, 0]], pts[tris[:, 1]], pts[tris[:, 2]]
        fn = np.cross(v1 - v0, v2 - v0)
        acc = np.zeros_like(pts)
        for j in range(3):
            np.add.at(acc, tris[:, j], fn)
        ln = np.linalg.norm(acc, axis=1, keepdims=True)
        ln[ln == 0] = 1
        nrm[bad] = (acc / ln)[bad]
    e["info"], e["nrm"] = info, nrm
    return info, pts, tris, nrm


def _edge_data(edge, uniq, lin):
    """Cached (polyline points, edge_info) of TopoDS edge `edge` with adjacent faces `uniq` [(face, occurrence,
    normals getter)], or None for an edge that is not drawn (degenerated, seam, unusable curve)."""
    key = (hash(edge), int(edge.Orientation()), lin,
           tuple((hash(fc), int(fc.Orientation()), int(oc.Orientation())) for fc, oc, _fn in uniq))
    hit = _EDGE_MESH.get(key)
    if hit is not None and hit[0].IsSame(edge) and len(hit[1]) == len(uniq) and \
            all(a.IsSame(fc) for a, (fc, _oc, _fn) in zip(hit[1], uniq)):
        _EDGE_MESH.move_to_end(key)
        return hit[2]
    res = _edge_data_raw(edge, uniq, lin)
    _EDGE_MESH[key] = (edge, [fc for fc, _oc, _fn in uniq], res)
    while len(_EDGE_MESH) > _EDGE_MESH_MAX:
        _EDGE_MESH.popitem(last=False)
    return res


def _edge_data_raw(edge, uniq, lin):
    if BRep_Tool.Degenerated_s(edge):
        return None
    if len(uniq) == 1 and BRep_Tool.IsClosed_s(edge, TopoDS.Face_s(uniq[0][0])):
        return None  # seam
    try:
        curve = BRepAdaptor_Curve(edge)
        disc = GCPnts_TangentialDeflection(curve, 0.15, lin * 2)
        n = disc.NbPoints()
        if n < 2:
            return None
        pts = np.array([[disc.Value(k).X(), disc.Value(k).Y(), disc.Value(k).Z()] for k in range(1, n + 1)])
    except Exception:  # noqa: BLE001
        return None
    info = edge_info(edge, [(fc, oc, fn()) for fc, oc, fn in uniq] if uniq else uniq)
    return pts, info


def mesh_shape(shape, quality: float = 1.0, tags=None) -> dict:
    """Tessellate a cadquery Shape into the viewer payload.
    `tags` (Stage 3 face names, one per face in TopExp.MapShapes order): faces get `tag` (primary name),
    edges get `ft` = the names of their two adjacent faces."""
    wrapped = shape.wrapped
    diag = _bbox_diag(shape)
    lin = max(min(diag / 1500.0, 0.05), 0.002) / quality
    ang = 0.25 / quality
    BRepMesh_IncrementalMesh(wrapped, lin, False, ang, True)

    positions, normals, indices, faces = [], [], [], []
    nidx = 0  # triangle indices so far (3 per triangle)
    vcount = 0
    fmap = TopTools_IndexedMapOfShape()
    TopExp.MapShapes_s(wrapped, TopAbs_FACE, fmap)
    for i in range(1, fmap.Extent() + 1):
        face = TopoDS.Face_s(fmap.FindKey(i))
        info, pts, tris, nrm = _face_mesh_data(face)
        info = dict(info)
        start = nidx
        if pts is not None:
            positions.append(pts)
            normals.append(nrm)
            indices.append((tris + vcount).ravel())
            nidx += tris.size
            vcount += len(pts)
        info["s"] = start
        info["c"] = nidx - start
        if tags is not None and i - 1 < len(tags) and tags[i - 1]:
            info["tag"] = tags[i - 1]
        faces.append(info)

    # edges (skip seam edges)
    emap = TopTools_IndexedMapOfShape()
    TopExp.MapShapes_s(wrapped, TopAbs_EDGE, emap)
    # each face's edges once: face -> edge indices (for "fe") and edge -> (face, occurrence) pairs
    face_edges, occ = [], {}
    for fi_idx in range(1, fmap.Extent() + 1):
        fc = fmap.FindKey(fi_idx)
        fn = _lazy_normals(fc)
        exp = TopExp_Explorer(fc, TopAbs_EDGE)
        ks = []
        while exp.More():
            k = emap.FindIndex(exp.Current())
            ks.append(k)
            lst = occ.setdefault(k, [])
            if not any(fc.IsSame(f[0]) for f in lst):
                lst.append((fc, exp.Current(), fn))
            exp.Next()
        face_edges.append(ks)
    edge_pts, edges = [], []
    out_index = {}
    off = 0
    for i in range(1, emap.Extent() + 1):
        edge = TopoDS.Edge_s(emap.FindKey(i))
        # adjacent faces from `occ` (iterating an OCCT TopTools_ListOfShape from Python costs ~0.4 ms per
        # list, which made this loop the slowest part of meshing)
        uniq = occ.get(i) or []
        res = _edge_data(edge, uniq, lin)
        if res is None:
            continue
        pts, info = res
        info = dict(info)
        if tags is not None and len(uniq) == 2:
            ft = []
            for fc, _e, _fn in uniq:
                k = fmap.FindIndex(fc)
                ft.append(tags[k - 1] if 0 < k <= len(tags) else None)
            if all(ft):
                info["ft"] = ft
        info["o"] = off
        info["n"] = len(pts)
        out_index[i] = len(edges)
        off += len(pts)
        edge_pts.append(pts)
        edges.append(info)

    for fi_idx, ks in enumerate(face_edges):
        fe = []
        for k in ks:
            if k in out_index and out_index[k] not in fe:
                fe.append(out_index[k])
        faces[fi_idx]["fe"] = fe

    pos = np.concatenate(positions).astype(np.float32) if positions else np.zeros((0, 3), np.float32)
    nrm = np.concatenate(normals).astype(np.float32) if normals else np.zeros((0, 3), np.float32)
    ep = np.concatenate(edge_pts).astype(np.float32) if edge_pts else np.zeros((0, 3), np.float32)
    return {
        "pos": b64(pos), "nrm": b64(nrm), "idx": b64(np.concatenate(indices).astype(np.uint32) if indices else np.zeros(0, np.uint32)),
        "faces": faces, "edgePos": b64(ep), "edges": edges,
    }


def _lazy_normals(fc):
    """A getter of the face's _FaceNormals, made on first use (only edges missing from the cache need it)."""
    box = []

    def get():
        if not box:
            box.append(_FaceNormals(fc))
        return box[0]
    return get


def mesh_face_simple(face, tol: float = 0.05) -> dict:
    """Simple triangle mesh of a single face (sketch profiles / previews)."""
    verts, tris = face.tessellate(tol, 0.3)
    pos = np.array([[v.x, v.y, v.z] for v in verts], dtype=np.float32).reshape(-1, 3)
    idx = np.array(tris, dtype=np.uint32).reshape(-1)
    return {"pos": b64(pos), "idx": b64(idx)}
