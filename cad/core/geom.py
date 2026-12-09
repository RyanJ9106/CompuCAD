"""Small shape-building helpers shared by several features."""
from __future__ import annotations

import cadquery as cq


def _extrude_face(face, vec, taper=0.0):
    return cq.Solid.extrudeLinear(face.outerWire(), face.innerWires(), vec, taper)


def shape_fingerprint(shape, digits=6):
    """Hashable geometric identity of a shape: counts, volume, area, bounding box and the sorted vertex
    coordinates (rounded). Two rebuilds that make the same geometry give the same fingerprint even though
    the OCCT shapes differ (cache keys of the slow max-size searches: fillet / chamfer / shell / draft)."""
    from OCP.BRepGProp import BRepGProp
    from OCP.GProp import GProp_GProps
    w = getattr(shape, "wrapped", shape)
    s = cq.Shape.cast(w)
    vol, area = GProp_GProps(), GProp_GProps()
    try:
        BRepGProp.VolumeProperties_s(w, vol)
        BRepGProp.SurfaceProperties_s(w, area)
        props = (round(vol.Mass(), 4), round(area.Mass(), 4))
    except Exception:  # noqa: BLE001
        props = ()
    bb = s.BoundingBox()
    verts = tuple(sorted(tuple(round(c, digits) for c in v.toTuple()) for v in s.Vertices()))
    return (len(s.Faces()), len(s.Edges()), len(verts), props,
            tuple(round(x, 4) for x in (bb.xmin, bb.ymin, bb.zmin, bb.xmax, bb.ymax, bb.zmax)), hash(verts))


def face_fingerprint(face, digits=5):
    """Hashable geometric identity of one face (type, area, centroid)."""
    f = cq.Face(getattr(face, "wrapped", face))
    c = f.Center()
    return (f.geomType(), round(f.Area(), 4), round(c.x, digits), round(c.y, digits), round(c.z, digits))
