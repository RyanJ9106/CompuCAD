"""Flat DXF of a planar face or of a sketch (Stage 6D, for laser cutters / CNC): true geometry at 1:1, mm, in the plane
of the face / sketch (x, y = the plane's own axes, as in a sketch made on that face).

face_dxf(state, item)      outline of a flat face: outer loop on layer OUTLINE, inner loops (holes) on layer INNER
sketch_dxf(state, sketch)  the non-construction curves of a solved sketch on layer SKETCH
Lines -> LINE, full circles -> CIRCLE, circular arcs -> ARC, anything else (ellipse, spline) -> LWPOLYLINE sampled
to 0.005 mm.
"""
from __future__ import annotations

import io
import math

from ..sketchgeo import Plane, sketch_edges


class Dxf2dError(ValueError):
    pass


LAYERS = {"OUTLINE": (7, 50), "INNER": (7, 50), "SKETCH": (7, 25)}


def face_plane(face) -> Plane:
    """The plane a sketch on this face would use: origin = projection of the world origin onto it, X = world X on
    horizontal faces, else the direction that keeps sketch +v closest to world +Z."""
    from ..core.refs import _default_xdir
    c = face.Center()
    n = face.normalAt(c)
    nv = (n.x, n.y, n.z)
    d = nv[0] * c.x + nv[1] * c.y + nv[2] * c.z      # plane: n . p = d
    origin = (nv[0] * d, nv[1] * d, nv[2] * d)
    return Plane(origin, _default_xdir(nv), nv)


def _sample(edge, plane, tol=0.005):
    n = int(min(400, max(16, edge.Length() / max(tol * 40, 0.2))))
    pts = []
    for i in range(n + 1):
        p = edge.positionAt(i / n)
        pts.append(tuple(plane.to2d((p.x, p.y, p.z))))
    return pts


def add_edge(msp, edge, plane, attrs):
    """One OCCT edge as DXF entities in the plane's 2D frame. Returns the entity kind."""
    gt = edge.geomType()
    p0, p1 = edge.startPoint(), edge.endPoint()
    a = plane.to2d((p0.x, p0.y, p0.z))
    b = plane.to2d((p1.x, p1.y, p1.z))
    if gt == "LINE":
        msp.add_line(a, b, dxfattribs=attrs)
        return "LINE"
    if gt == "CIRCLE":
        c3 = edge.arcCenter()
        c = plane.to2d((c3.x, c3.y, c3.z))
        r = edge.radius()
        if math.hypot(a[0] - b[0], a[1] - b[1]) < 1e-7:
            msp.add_circle(c, r, dxfattribs=attrs)
            return "CIRCLE"
        m3 = edge.positionAt(0.5)
        m = plane.to2d((m3.x, m3.y, m3.z))
        ang = lambda q: math.degrees(math.atan2(q[1] - c[1], q[0] - c[0])) % 360.0   # noqa: E731
        a0, am, a1 = ang(a), ang(m), ang(b)
        if (am - a0) % 360.0 <= (a1 - a0) % 360.0:      # counter-clockwise a -> b passes the middle
            msp.add_arc(c, r, a0, a1, dxfattribs=attrs)
        else:
            msp.add_arc(c, r, a1, a0, dxfattribs=attrs)
        return "ARC"
    pts = _sample(edge, plane)
    msp.add_lwpolyline(pts, close=False, dxfattribs=attrs)
    return "LWPOLYLINE"


def _doc():
    import ezdxf
    doc = ezdxf.new("R2010", setup=True)
    doc.header["$INSUNITS"] = 4       # mm
    doc.header["$MEASUREMENT"] = 1
    for name, (color, lw) in LAYERS.items():
        if name not in doc.layers:
            doc.layers.add(name, color=color, lineweight=lw)
    return doc


def _bytes(doc):
    buf = io.StringIO()
    doc.write(buf)
    return buf.getvalue().encode("utf-8")


def face_to_dxf(face) -> bytes:
    """DXF of one planar OCCT face (see module docstring)."""
    if face.geomType() != "PLANE":
        raise Dxf2dError("Only flat faces can be exported as DXF")
    plane = face_plane(face)
    doc = _doc()
    msp = doc.modelspace()
    outer = face.outerWire()
    for layer, wires in (("OUTLINE", [outer]), ("INNER", [w for w in face.innerWires()])):
        for w in wires:
            for e in w.Edges():
                add_edge(msp, e, plane, {"layer": layer})
    return _bytes(doc)


def sketch_to_dxf(sketch_data: dict, plane: Plane) -> bytes:
    """DXF of the non-construction curves of a solved sketch (state.sketches[id]["data"], its plane)."""
    edges = sketch_edges(sketch_data, plane)
    if not edges:
        raise Dxf2dError("The sketch has no curves to export (construction geometry is skipped)")
    doc = _doc()
    msp = doc.modelspace()
    for _eid, e in edges:
        add_edge(msp, e, plane, {"layer": "SKETCH"})
    return _bytes(doc)
