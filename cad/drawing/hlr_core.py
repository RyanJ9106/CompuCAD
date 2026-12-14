"""Exact hidden-line projection of shapes onto a view plane (OCCT HLRBRep_Algo), with edge identity.

Imports only OCP and the standard library so it also runs in the worker process (`python -m cad.drawing.hlr_core`,
see hlr.py), where a projection that takes too long can be stopped by killing the process.

project_exact(shapes, basis) -> list of segments, each a dict
  s     index of the shape in `shapes`
  vis   True = visible, False = hidden
  k     "sharp" (real edge or an edge lying on a contour), "tangent" (smooth edge that is not a contour),
        "outline" (silhouette of a curved face, not a model edge)
  f     face indices (0-based, TopExp.MapShapes order of that shape) the edge bounds; for an outline the face it lies on
  p     [[x, y], ...] 2D points in the view plane (x along basis right, y along basis up; origin = world origin)
  g     exact 2D geometry or None: {"t": "line"} | {"t": "circle", "c", "r"} | {"t": "arc", "c", "r", "a0", "a1"}
        (arc counter-clockwise from a0 to a1, degrees)

basis = (right, up, eye): unit vectors; eye points from the model towards the viewer.
"""
from __future__ import annotations

import io
import math
import pickle
import struct
import sys

from OCP.BRep import BRep_Builder
from OCP.BRepTools import BRepTools
from OCP.GeomAbs import GeomAbs_Circle, GeomAbs_Line
from OCP.HLRAlgo import HLRAlgo_EdgeIterator, HLRAlgo_Projector
from OCP.HLRBRep import HLRBRep_Algo
from OCP.TopoDS import TopoDS_Shape
from OCP.gp import gp_Ax2, gp_Dir, gp_Pnt

_TOL = 1e-7


def read_brep(data: bytes) -> TopoDS_Shape:
    s = TopoDS_Shape()
    BRepTools.Read_s(s, io.BytesIO(data), BRep_Builder())
    return s


def write_brep(shape) -> bytes:
    buf = io.BytesIO()
    BRepTools.Write_s(shape, buf)
    return buf.getvalue()


def _dot(a, b):
    return a[0] * b[0] + a[1] * b[1] + a[2] * b[2]


def _ang(c, p):
    return math.degrees(math.atan2(p[1] - c[1], p[0] - c[0]))


def _collinear(pts):
    """Points that all lie on one line (an edge-on circle, a line drawn as a curve) -> the two extreme points."""
    if len(pts) < 3:
        return pts
    xs = [p[0] for p in pts]
    ys = [p[1] for p in pts]
    mx, my = sum(xs) / len(xs), sum(ys) / len(ys)
    sxx = sum((x - mx) ** 2 for x in xs)
    syy = sum((y - my) ** 2 for y in ys)
    sxy = sum((x - mx) * (y - my) for x, y in zip(xs, ys))
    th = 0.5 * math.atan2(2 * sxy, sxx - syy)
    d = (math.cos(th), math.sin(th))
    n = (-d[1], d[0])
    if max(abs((x - mx) * n[0] + (y - my) * n[1]) for x, y in zip(xs, ys)) > 1e-5:
        return None
    ts = [(x - mx) * d[0] + (y - my) * d[1] for x, y in zip(xs, ys)]
    i0, i1 = ts.index(min(ts)), ts.index(max(ts))
    return [pts[i0], pts[i1]]


def _segment(g, ctype, circ, u0, u1, eye, right, up):
    """2D points and exact geometry of the piece [u0, u1] (2D parameters) of HLRBRep_Curve g."""
    def P(u):
        q = g.Value(u)
        return [q.X(), q.Y()]
    if ctype == GeomAbs_Line:
        return [P(u0), P(u1)], {"t": "line"}
    if ctype == GeomAbs_Circle and circ is not None:
        ax = circ.Axis().Direction()
        n = (ax.X(), ax.Y(), ax.Z())
        if abs(abs(_dot(n, eye)) - 1.0) < 1e-9:
            loc = circ.Location()
            c3 = (loc.X(), loc.Y(), loc.Z())
            c = [_dot(c3, right), _dot(c3, up)]
            r = circ.Radius()
            span = abs(u1 - u0)
            nseg = max(8, int(math.ceil(64 * span / (2 * math.pi))))
            pts = [P(u0 + (u1 - u0) * i / nseg) for i in range(nseg + 1)]
            if abs(span - 2 * math.pi) < 1e-7:
                return pts, {"t": "circle", "c": c, "r": r}
            a0, am, a1 = _ang(c, pts[0]), _ang(c, pts[len(pts) // 2]), _ang(c, pts[-1])
            # counter-clockwise from a0 to a1 must pass am; else the curve runs clockwise -> swap
            def ccw(a, b):
                return (b - a) % 360.0
            if ccw(a0, am) > ccw(a0, a1):
                a0, a1 = a1, a0
            return pts, {"t": "arc", "c": c, "r": r, "a0": a0, "a1": a1}
    nseg = 48 if ctype == GeomAbs_Circle else 64
    pts = [P(u0 + (u1 - u0) * i / nseg) for i in range(nseg + 1)]
    lin = _collinear(pts)
    if lin is not None:
        return lin, {"t": "line"}
    return pts, None


def project_exact(shapes, basis):
    right, up, eye = basis
    algo = HLRBRep_Algo()
    for s in shapes:
        algo.Add(s)
    ax = gp_Ax2(gp_Pnt(0, 0, 0), gp_Dir(*eye), gp_Dir(*right))
    algo.Projector(HLRAlgo_Projector(ax))
    algo.Update()
    algo.Hide()
    data = algo.DataStructure()
    if data is None:
        return []
    # shape ranges (edges / faces of shape k in the global data) -> local face index
    face_owner = {}
    edge_owner = {}
    for k in range(1, algo.NbShapes() + 1):
        _v1, _v2, e1, e2, f1, f2 = algo.ShapeBounds(k).Bounds()
        for j in range(f1, f2 + 1):
            face_owner[j] = (k - 1, j - f1)
        for i in range(e1, e2 + 1):
            edge_owner[i] = k - 1
    # edge -> [(face, flags)] from the faces' wires
    efaces = {}
    fa = data.FDataArray()
    for j in range(1, data.NbFaces() + 1):
        fd = fa.Value(j)
        wb = fd.Wires()
        if wb is None:
            continue
        for w in range(1, wb.NbWires() + 1):
            eb = wb.Wire(w)
            for ie in range(1, eb.NbEdges() + 1):
                efaces.setdefault(eb.Edge(ie), []).append((j, eb.OutLine(ie), eb.Internal(ie), eb.Double(ie)))
    out = []
    ea = data.EDataArray()
    it = HLRAlgo_EdgeIterator()
    for i in range(1, data.NbEdges() + 1):
        ed = ea.Value(i)
        if ed.Vertical():
            continue
        fl = efaces.get(i, [])
        faces = []
        for j, _o, _in, _d in fl:
            if j not in faces:
                faces.append(j)
        internal = any(x[2] for x in fl)
        double = any(x[3] for x in fl)
        contour = any(x[1] for x in fl)
        if internal:
            kind = "outline"
        elif double:
            if not contour:
                continue   # a seam that is not on a contour is not drawn
            kind = "outline"
        elif ed.Rg1Line() or ed.RgNLine():
            kind = "sharp" if contour else "tangent"
        else:
            kind = "sharp"
        sidx = edge_owner.get(i, face_owner.get(faces[0], (0, 0))[0] if faces else 0)
        lf = [face_owner[j][1] for j in faces if j in face_owner and face_owner[j][0] == sidx]
        g = ed.Geometry()
        try:
            bc = g.GetCurve()
            ctype = bc.GetType()
            circ = bc.Circle() if ctype == GeomAbs_Circle else None
        except Exception:  # noqa: BLE001
            ctype, circ = None, None
        for vis in (True, False):
            if vis:
                it.InitVisible(ed.Status())
                more, nxt, get = it.MoreVisible, it.NextVisible, it.Visible
            else:
                it.InitHidden(ed.Status())
                more, nxt, get = it.MoreHidden, it.NextHidden, it.Hidden
            while more():
                u0, u1 = get(0.0, 0.0)
                nxt()
                if abs(u1 - u0) < _TOL:
                    continue
                try:
                    pts, geo = _segment(g, ctype, circ, u0, u1, eye, right, up)
                except Exception:  # noqa: BLE001
                    continue
                if len(pts) < 2 or (len(pts) == 2 and abs(pts[0][0] - pts[1][0]) + abs(pts[0][1] - pts[1][1]) < 1e-6):
                    continue
                out.append({"s": sidx, "vis": vis, "k": kind, "f": lf, "p": pts, "g": geo})
    return out


# --------------------------------------------------------------------------- mesh-based fallback
def _edge_index(shapes, right, up, step):
    """Grid of 2D samples of every model edge: {(ix, iy): [(x, y, shape, faces)]} for matching mesh-HLR lines."""
    from OCP.BRepAdaptor import BRepAdaptor_Curve
    from OCP.GCPnts import GCPnts_UniformAbscissa
    from OCP.TopAbs import TopAbs_EDGE, TopAbs_FACE
    from OCP.TopExp import TopExp
    from OCP.TopTools import TopTools_IndexedDataMapOfShapeListOfShape, TopTools_IndexedMapOfShape
    from OCP.TopoDS import TopoDS
    grid = {}
    for si, s in enumerate(shapes):
        fmap = TopTools_IndexedMapOfShape()
        TopExp.MapShapes_s(s, TopAbs_FACE, fmap)
        anc = TopTools_IndexedDataMapOfShapeListOfShape()
        TopExp.MapShapesAndAncestors_s(s, TopAbs_EDGE, TopAbs_FACE, anc)
        for i in range(1, anc.Extent() + 1):
            e = TopoDS.Edge_s(anc.FindKey(i))
            faces = []
            for f in anc.FindFromIndex(i):
                k = fmap.FindIndex(f) - 1
                if k >= 0 and k not in faces:
                    faces.append(k)
            try:
                c = BRepAdaptor_Curve(e)
                ua = GCPnts_UniformAbscissa(c, step * 0.5)
                us = [ua.Parameter(j) for j in range(1, ua.NbPoints() + 1)] if ua.IsDone() and ua.NbPoints() > 1 else [c.FirstParameter(), c.LastParameter()]
            except Exception:  # noqa: BLE001
                continue
            for u in us:
                q = c.Value(u)
                p = (q.X(), q.Y(), q.Z())
                x, y = _dot(p, right), _dot(p, up)
                grid.setdefault((int(math.floor(x / step)), int(math.floor(y / step))), []).append((x, y, si, faces))
    return grid


def _match(grid, step, x, y, tol):
    best, bd = None, tol
    ix, iy = int(math.floor(x / step)), int(math.floor(y / step))
    for dx in (-1, 0, 1):
        for dy in (-1, 0, 1):
            for q in grid.get((ix + dx, iy + dy), ()):
                d = math.hypot(q[0] - x, q[1] - y)
                if d < bd:
                    best, bd = q, d
    return best


def project_poly(shapes, basis, deflection=None):
    """Mesh-based hidden-line projection (HLRBRep_PolyAlgo): fast, approximate (straight pieces). Lines are matched
    to the nearest projected model edge for their face indices (outlines stay unmatched)."""
    from OCP.BRepAdaptor import BRepAdaptor_Curve
    from OCP.BRepBndLib import BRepBndLib
    from OCP.BRepMesh import BRepMesh_IncrementalMesh
    from OCP.Bnd import Bnd_Box
    from OCP.HLRBRep import HLRBRep_PolyAlgo, HLRBRep_PolyHLRToShape
    from OCP.TopAbs import TopAbs_EDGE
    from OCP.TopExp import TopExp_Explorer
    from OCP.TopoDS import TopoDS
    right, up, eye = basis
    box = Bnd_Box()
    for s in shapes:
        BRepBndLib.Add_s(s, box)
    diag = math.sqrt(box.SquareExtent()) if not box.IsVoid() else 1.0
    defl = deflection or max(0.01, diag * 0.0015)
    pa = HLRBRep_PolyAlgo()
    for s in shapes:
        BRepMesh_IncrementalMesh(s, defl, False, 0.35, True)
        pa.Load(s)
    pa.Projector(HLRAlgo_Projector(gp_Ax2(gp_Pnt(0, 0, 0), gp_Dir(*eye), gp_Dir(*right))))
    pa.Update()
    ts = HLRBRep_PolyHLRToShape()
    ts.Update(pa)
    step = max(diag / 200.0, 0.05)
    grid = _edge_index(shapes, right, up, step)
    tol = max(defl * 4, step * 0.75)
    out = []
    for name, vis, kind in (("VCompound", True, "sharp"), ("OutLineVCompound", True, "outline"),
                            ("Rg1LineVCompound", True, "tangent"), ("HCompound", False, "sharp"),
                            ("OutLineHCompound", False, "outline")):
        comp = getattr(ts, name)()
        if comp is None or comp.IsNull():
            continue
        ex = TopExp_Explorer(comp, TopAbs_EDGE)
        while ex.More():
            e = TopoDS.Edge_s(ex.Current())
            ex.Next()
            try:
                c = BRepAdaptor_Curve(e)
                u0, u1 = c.FirstParameter(), c.LastParameter()
                n = 1 if c.GetType() == GeomAbs_Line else 16
                pts = []
                for j in range(n + 1):
                    q = c.Value(u0 + (u1 - u0) * j / n)
                    pts.append([q.X(), q.Y()])
            except Exception:  # noqa: BLE001
                continue
            if abs(pts[0][0] - pts[-1][0]) + abs(pts[0][1] - pts[-1][1]) < 1e-6 and len(pts) == 2:
                continue
            si, faces = 0, []
            if kind != "outline":
                m = pts[len(pts) // 2] if len(pts) > 2 else [(pts[0][0] + pts[1][0]) / 2, (pts[0][1] + pts[1][1]) / 2]
                hit = _match(grid, step, m[0], m[1], tol)
                if hit is not None:
                    si, faces = hit[2], list(hit[3])
            out.append({"s": si, "vis": vis, "k": kind, "f": faces, "p": pts, "g": {"t": "line"} if len(pts) == 2 else None})
    return out


# --------------------------------------------------------------------------- section cut (6A)
def _faces_of(shape):
    from OCP.TopAbs import TopAbs_FACE
    from OCP.TopExp import TopExp
    from OCP.TopTools import TopTools_IndexedMapOfShape
    m = TopTools_IndexedMapOfShape()
    TopExp.MapShapes_s(shape, TopAbs_FACE, m)
    return m


def _halfspace(origin, n, size, around):
    """Box occupying {P : (P - origin) . n in [0, size]} and a `size` square around the point `around` projected on the plane."""
    from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox
    nz = gp_Dir(*n)
    a = (1.0, 0.0, 0.0) if abs(n[0]) < 0.9 else (0.0, 1.0, 0.0)
    xd = gp_Dir(*a).Crossed(nz)
    yd = nz.Crossed(xd)
    t = sum((around[i] - origin[i]) * n[i] for i in range(3))
    c = [around[i] - t * n[i] for i in range(3)]
    o = gp_Pnt(*[c[i] - size / 2 * xd.Coord(i + 1) - size / 2 * yd.Coord(i + 1) for i in range(3)])
    return BRepPrimAPI_MakeBox(gp_Ax2(o, nz, xd), size, size, size).Shape()


def _cut_tags(shape, tags, tool):
    """shape - tool with the face names carried through the boolean: (result | None, tags of its faces)."""
    from OCP.BRepAlgoAPI import BRepAlgoAPI_Cut
    op = BRepAlgoAPI_Cut(shape, tool)
    if not op.IsDone():
        return None, []
    res = op.Shape()
    fin, fout = _faces_of(shape), _faces_of(res)
    out = [None] * fout.Extent()
    for i in range(1, fin.Extent() + 1):
        f = fin.FindKey(i)
        tg = tags[i - 1] if i - 1 < len(tags) else None
        if op.IsDeleted(f):
            continue
        mods = op.Modified(f)
        if mods.Size() > 0:
            for m in mods:
                j = fout.FindIndex(m)
                if j:
                    out[j - 1] = tg
        else:
            j = fout.FindIndex(f)
            if j:
                out[j - 1] = tg
    return res, out


def _cut_faces(shape, origin, w, tol):
    """Faces of `shape` lying in the plane through `origin` with outward normal -w (the faces the cut made)."""
    from OCP.BRepAdaptor import BRepAdaptor_Surface
    from OCP.GeomAbs import GeomAbs_Plane
    from OCP.TopAbs import TopAbs_REVERSED
    from OCP.TopoDS import TopoDS
    m = _faces_of(shape)
    out = []
    for i in range(1, m.Extent() + 1):
        f = TopoDS.Face_s(m.FindKey(i))
        sf = BRepAdaptor_Surface(f)
        if sf.GetType() != GeomAbs_Plane:
            continue
        pl = sf.Plane()
        nd = pl.Axis().Direction()
        n = [nd.X(), nd.Y(), nd.Z()]
        if f.Orientation() == TopAbs_REVERSED:
            n = [-x for x in n]
        if _dot(n, w) > -0.9999:
            continue
        loc = pl.Location()
        if abs(sum((c - o) * k for c, o, k in zip((loc.X(), loc.Y(), loc.Z()), origin, w))) > tol:
            continue
        out.append(f)
    return out


def _face_loops(face, right, up, defl=0.004):
    """Closed polylines (2D, view plane) of every wire of a planar face."""
    from OCP.BRepAdaptor import BRepAdaptor_Curve
    from OCP.BRepTools import BRepTools_WireExplorer
    from OCP.GCPnts import GCPnts_QuasiUniformDeflection
    from OCP.GeomAbs import GeomAbs_Line
    from OCP.TopAbs import TopAbs_REVERSED, TopAbs_WIRE
    from OCP.TopExp import TopExp_Explorer
    from OCP.TopoDS import TopoDS
    loops = []
    ex = TopExp_Explorer(face, TopAbs_WIRE)
    while ex.More():
        w = TopoDS.Wire_s(ex.Current())
        ex.Next()
        pts = []
        we = BRepTools_WireExplorer(w, face)
        while we.More():
            e = we.Current()
            we.Next()
            c = BRepAdaptor_Curve(e)
            if c.GetType() == GeomAbs_Line:
                q = [c.Value(c.FirstParameter()), c.Value(c.LastParameter())]
            else:
                qd = GCPnts_QuasiUniformDeflection(c, defl)
                q = [qd.Value(k) for k in range(1, qd.NbPoints() + 1)] if qd.IsDone() and qd.NbPoints() > 1 else [c.Value(c.FirstParameter()), c.Value(c.LastParameter())]
            seg = [[_dot((p.X(), p.Y(), p.Z()), right), _dot((p.X(), p.Y(), p.Z()), up)] for p in q]
            if e.Orientation() == TopAbs_REVERSED:
                seg.reverse()
            pts.extend(seg if not pts else seg[1:] if (abs(pts[-1][0] - seg[0][0]) + abs(pts[-1][1] - seg[0][1]) < 1e-6) else seg)
        if len(pts) > 2 and abs(pts[0][0] - pts[-1][0]) + abs(pts[0][1] - pts[-1][1]) < 1e-6:
            pts.pop()
        if len(pts) >= 3:
            loops.append([[round(a, 6), round(b, 6)] for a, b in pts])
    return loops


def section_shapes(shapes, tags, clip, basis):
    """Cut the shapes by the section line `clip` and return (pieces, hatch).

    clip = {pts: [[x,y,z]] 3D points of the cutting line (all on the cutting surface), ds: [[dx,dy,dz]] segment directions,
            ws: [[..]] viewing direction of each segment (material on the viewer's side, w . (P - a) < 0, is removed),
            axis: [x,y,z] the parent's eye direction (bends turn about it)}
    pieces = [{"shape", "b" (index in `shapes`), "tags"}] ; hatch = [{"p": piece index, "loops": [[[x, y]...]]}].
    Several segments: each body is split at the bisecting planes of the bends, piece k is cut by plane k, and every piece
    is turned about the bend points into the plane of the first segment (aligned section)."""
    from OCP.BRepBndLib import BRepBndLib
    from OCP.Bnd import Bnd_Box
    from OCP.TopLoc import TopLoc_Location
    from OCP.TopoDS import TopoDS
    from OCP.gp import gp_Ax1, gp_Trsf
    pts, ds, ws = clip["pts"], clip["ds"], clip["ws"]
    n = len(ds)
    box = Bnd_Box()
    for s in shapes:
        BRepBndLib.Add_s(s, box)
    lo, hi = box.CornerMin(), box.CornerMax()
    cen = [(lo.X() + hi.X()) / 2, (lo.Y() + hi.Y()) / 2, (lo.Z() + hi.Z()) / 2]
    diag = math.sqrt((hi.X() - lo.X()) ** 2 + (hi.Y() - lo.Y()) ** 2 + (hi.Z() - lo.Z()) ** 2)
    ext = max((math.sqrt(sum((a - b) ** 2 for a, b in zip(p, cen))) for p in pts), default=0.0)
    size = 3.0 * (diag + ext) + 10.0
    tol = max(1e-5, diag * 1e-7)
    right, up, _eye = basis
    # turn of segment k about the bend before it: from d_k to d_(k-1)
    axis = clip["axis"]
    rots = [0.0]
    for k in range(1, n):
        a, b = ds[k], ds[k - 1]
        cr = [a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0]]
        rots.append(math.atan2(_dot(cr, axis), _dot(a, b)))
    pieces, hatch = [], []
    for bi, (shape, tg) in enumerate(zip(shapes, tags)):
        base_tags = list(tg) if tg is not None else [None] * _faces_of(shape).Extent()
        for k in range(n):
            tools = [(pts[k], [-x for x in ws[k]])]      # the removed side of plane k
            if k < n - 1:
                nd = [ds[k][i] + ds[k + 1][i] for i in range(3)]
                tools.append((pts[k + 1], nd))           # beyond the bisecting plane after bend k + 1
            if k > 0:
                nd = [ds[k - 1][i] + ds[k][i] for i in range(3)]
                tools.append((pts[k], [-x for x in nd]))
            cur, ctags = shape, base_tags
            for org, nrm in tools:
                nl = math.sqrt(_dot(nrm, nrm)) or 1.0
                nrm = [x / nl for x in nrm]
                if cur is None:
                    break
                cur, ctags = _cut_tags(cur, ctags, _halfspace(org, nrm, size, cen))
            if cur is None or _faces_of(cur).Extent() == 0:
                continue
            cutf = _cut_faces(cur, pts[k], ws[k], tol)
            ctags = [t if t is not None else "sec" for t in ctags]
            loc_shape = cur
            for j in range(k, 0, -1):          # turn into the plane of segment 0, bend by bend
                tr = gp_Trsf()
                tr.SetRotation(gp_Ax1(gp_Pnt(*pts[j]), gp_Dir(*axis)), rots[j])
                loc_shape = loc_shape.Moved(TopLoc_Location(tr))
                cutf = [TopoDS.Face_s(f.Moved(TopLoc_Location(tr))) for f in cutf]
            idx = len(pieces)
            pieces.append({"shape": loc_shape, "b": bi, "tags": ctags})
            loops = []
            for f in cutf:
                loops.append(_face_loops(f, right, up))
            if loops:
                hatch.append({"p": idx, "faces": loops})
    return pieces, hatch


def run_msg(msg):
    """One projection request (worker process or in-process): {breps, basis, mode?, clip?, tags?} -> reply dict."""
    try:
        shapes = [read_brep(b) for b in msg["breps"]]
        extra = {}
        clip = msg.get("clip")
        if clip:
            pieces, hatch = section_shapes(shapes, msg.get("tags") or [None] * len(shapes), clip, msg["basis"])
            if not pieces:
                return {"ok": False, "final": True, "error": "The cutting line does not cut any part"}
            shapes = [p["shape"] for p in pieces]
            extra = {"pieces": [{"b": p["b"], "tags": p["tags"]} for p in pieces], "hatch": hatch}
        segs = project_poly(shapes, msg["basis"]) if msg.get("mode") == "poly" else project_exact(shapes, msg["basis"])
        return {"ok": True, "segs": segs, **extra}
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": f"{exc.__class__.__name__}: {exc}"}


# --------------------------------------------------------------------------- worker process
def _read_msg(f):
    h = f.read(4)
    if len(h) < 4:
        return None
    n = struct.unpack("<I", h)[0]
    return pickle.loads(f.read(n))


def _write_msg(f, obj):
    b = pickle.dumps(obj, protocol=pickle.HIGHEST_PROTOCOL)
    f.write(struct.pack("<I", len(b)))
    f.write(b)
    f.flush()


def worker_main():
    inp, out = sys.stdin.buffer, sys.stdout.buffer
    _write_msg(out, {"ready": True})
    while True:
        msg = _read_msg(inp)
        if msg is None:
            return
        res = run_msg(msg)
        _write_msg(out, res)


if __name__ == "__main__":
    worker_main()
