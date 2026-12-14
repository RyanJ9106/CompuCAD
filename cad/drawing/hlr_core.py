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
        try:
            shapes = [read_brep(b) for b in msg["breps"]]
            if msg.get("mode") == "poly":
                res = {"ok": True, "segs": project_poly(shapes, msg["basis"])}
            else:
                res = {"ok": True, "segs": project_exact(shapes, msg["basis"])}
        except Exception as exc:  # noqa: BLE001
            res = {"ok": False, "error": f"{exc.__class__.__name__}: {exc}"}
        _write_msg(out, res)


if __name__ == "__main__":
    worker_main()
