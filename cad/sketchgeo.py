"""Sketch planes, sketch → OCCT edges, and closed-profile (region) detection."""
from __future__ import annotations

import math

import cadquery as cq
import numpy as np
from OCP.BRepAlgoAPI import BRepAlgoAPI_Splitter
from OCP.BRepClass import BRepClass_FaceClassifier
from OCP.BRep import BRep_Tool
from OCP.TopAbs import TopAbs_IN, TopAbs_ON
from OCP.TopTools import TopTools_ListOfShape
from OCP.gp import gp_Pnt, gp_Ax2, gp_Dir, gp_Elips
from OCP.Geom import Geom_BSplineCurve
from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeEdge
from OCP.TColgp import TColgp_Array1OfPnt
from OCP.TColStd import TColStd_Array1OfReal, TColStd_Array1OfInteger

NAMED_PLANES = {
    "XY": {"origin": [0, 0, 0], "xDir": [1, 0, 0], "normal": [0, 0, 1]},
    "XZ": {"origin": [0, 0, 0], "xDir": [1, 0, 0], "normal": [0, -1, 0]},
    "YZ": {"origin": [0, 0, 0], "xDir": [0, 1, 0], "normal": [1, 0, 0]},
}


class Plane:
    def __init__(self, origin, xDir, normal):
        n = np.asarray(normal, float)
        n /= np.linalg.norm(n)
        x = np.asarray(xDir, float)
        x = x - (x @ n) * n
        if np.linalg.norm(x) < 1e-9:
            x = np.cross([0, 0, 1], n) if abs(n[2]) < 0.9 else np.cross([0, 1, 0], n)
        x /= np.linalg.norm(x)
        self.origin = np.asarray(origin, float)
        self.normal = n
        self.xDir = x
        self.yDir = np.cross(n, x)

    def to3d(self, u, v):
        p = self.origin + u * self.xDir + v * self.yDir
        return cq.Vector(*p)

    def to2d(self, p):
        d = np.asarray([p[0], p[1], p[2]], float) - self.origin
        return [float(d @ self.xDir), float(d @ self.yDir)]

    def offset(self, dist):
        return Plane(self.origin + dist * self.normal, self.xDir, self.normal)

    def to_dict(self):
        return {"origin": self.origin.tolist(), "xDir": self.xDir.tolist(),
                "yDir": self.yDir.tolist(), "normal": self.normal.tolist()}

    def cq_plane(self):
        return cq.Plane(cq.Vector(*self.origin), cq.Vector(*self.xDir), cq.Vector(*self.normal))

    @staticmethod
    def from_dict(d):
        return Plane(d["origin"], d["xDir"], d["normal"])


def _arc_mid(c, a, b):
    r = math.hypot(a[0] - c[0], a[1] - c[1])
    a1 = math.atan2(a[1] - c[1], a[0] - c[0])
    a2 = math.atan2(b[1] - c[1], b[0] - c[0])
    if a2 <= a1 + 1e-12:
        a2 += 2 * math.pi
    am = (a1 + a2) / 2
    return (c[0] + r * math.cos(am), c[1] + r * math.sin(am))


def spline_beziers(P, closed=False):
    """Centripetal Catmull-Rom through fit points P -> list of (dt, [b0, b1, b2, b3]) cubic Bezier segments.

    Must stay identical to splineBeziers() in web/js/viewer.js (the sketcher draws the same curve).
    Open ends use reflected phantom points.
    """
    P = [np.asarray(p, float) for p in P]
    # drop consecutive duplicates
    Q = [P[0]] if P else []
    for p in P[1:]:
        if np.linalg.norm(p - Q[-1]) > 1e-9:
            Q.append(p)
    if closed and len(Q) > 2 and np.linalg.norm(Q[0] - Q[-1]) < 1e-9:
        Q.pop()
    n = len(Q)
    if n < 2:
        return []
    if closed and n < 3:
        closed = False

    def pt(i):
        if closed:
            return Q[i % n]
        if i < 0:
            return 2 * Q[0] - Q[1]
        if i >= n:
            return 2 * Q[n - 1] - Q[n - 2]
        return Q[i]

    def dt(i):  # parameter interval between pt(i) and pt(i+1)
        return max(math.sqrt(np.linalg.norm(pt(i + 1) - pt(i))), 1e-6)

    def tangent(i):
        p0, p1, p2 = pt(i - 1), pt(i), pt(i + 1)
        d0, d1 = dt(i - 1), dt(i)
        return (p1 - p0) / d0 - (p2 - p0) / (d0 + d1) + (p2 - p1) / d1

    segs = []
    for i in range(n if closed else n - 1):
        a, b = pt(i), pt(i + 1)
        h = dt(i)
        segs.append((h, [a, a + tangent(i) * h / 3, b - tangent(i + 1) * h / 3, b]))
    return segs


def spline_edge(P2, plane: Plane, closed=False):
    segs = spline_beziers(P2, closed)
    if not segs:
        return None
    poles = [segs[0][1][0]]
    for _, b in segs:
        poles += b[1:]
    if closed:
        poles[-1] = poles[0]
    arr = TColgp_Array1OfPnt(1, len(poles))
    for i, p in enumerate(poles):
        v = plane.to3d(float(p[0]), float(p[1]))
        arr.SetValue(i + 1, gp_Pnt(v.x, v.y, v.z))
    nk = len(segs) + 1
    knots, mults = TColStd_Array1OfReal(1, nk), TColStd_Array1OfInteger(1, nk)
    t = 0.0
    for i in range(nk):
        knots.SetValue(i + 1, t)
        mults.SetValue(i + 1, 4 if i in (0, nk - 1) else 3)
        if i < len(segs):
            t += segs[i][0]
    curve = Geom_BSplineCurve(arr, knots, mults, 3)
    # Catmull-Rom is C1 in this parameterisation: drop the interior knots to multiplicity 2
    for i in range(nk - 1, 1, -1):
        try:
            curve.RemoveKnot(i, 2, 1e-7)
        except Exception:  # noqa: BLE001
            pass
    return cq.Edge(BRepBuilderAPI_MakeEdge(curve).Edge())


def ellipse_edge(c, m, r2, plane: Plane):
    a = math.hypot(m[0] - c[0], m[1] - c[1])
    r2 = abs(float(r2))
    if a < 1e-9 or r2 < 1e-9:
        return None
    du, dv = (m[0] - c[0]) / a, (m[1] - c[1]) / a
    if r2 > a:  # OCC needs major >= minor: rotate the frame 90 degrees
        du, dv, a, r2 = -dv, du, r2, a
    ctr = plane.to3d(*c)
    xd = plane.xDir * du + plane.yDir * dv
    ax = gp_Ax2(gp_Pnt(ctr.x, ctr.y, ctr.z), gp_Dir(*plane.normal), gp_Dir(*xd))
    return cq.Edge(BRepBuilderAPI_MakeEdge(gp_Elips(ax, a, r2)).Edge())


def sketch_edges(sketch: dict, plane: Plane, include_construction=False):
    """Return list of (entity_id, cq.Edge) for the sketch's curve entities."""
    pts = dict(sketch["points"])
    pts.setdefault("O", [0.0, 0.0])
    out = []
    for e in sketch["entities"]:
        if e.get("construction") and not include_construction:
            continue
        t = e["type"]
        try:
            if t == "line":
                a, b = pts[e["p1"]], pts[e["p2"]]
                if math.hypot(b[0] - a[0], b[1] - a[1]) < 1e-9:
                    continue
                out.append((e["id"], cq.Edge.makeLine(plane.to3d(*a), plane.to3d(*b))))
            elif t == "circle":
                c = pts[e["c"]]
                r = float(e["r"])
                if r <= 1e-9:
                    continue
                out.append((e["id"], cq.Edge.makeCircle(r, plane.to3d(*c), cq.Vector(*plane.normal))))
            elif t == "arc":
                c, a, b = pts[e["c"]], pts[e["p1"]], pts[e["p2"]]
                m = _arc_mid(c, a, b)
                out.append((e["id"], cq.Edge.makeThreePointArc(plane.to3d(*a), plane.to3d(*m), plane.to3d(*b))))
            elif t == "spline":
                ed = spline_edge([pts[p] for p in e["pts"]], plane, bool(e.get("closed")))
                if ed is not None:
                    out.append((e["id"], ed))
            elif t == "ellipse":
                ed = ellipse_edge(pts[e["c"]], pts[e["p1"]], e.get("r2", 1.0), plane)
                if ed is not None:
                    out.append((e["id"], ed))
        except Exception:  # noqa: BLE001
            continue
    return out


def _classify(face, p3, tol=1e-6):
    c = BRepClass_FaceClassifier(face.wrapped, gp_Pnt(*p3), tol)
    return c.State()


def _sample_point(face):
    """A point strictly inside the face (centroid of the largest triangle)."""
    bb = face.BoundingBox()
    verts, tris = face.tessellate(max(bb.DiagonalLength / 200, 1e-3), 0.3)
    best, best_a = None, -1
    for t in tris:
        a, b, c = (np.array(verts[i].toTuple()) for i in t)
        area = np.linalg.norm(np.cross(b - a, c - a))
        if area > best_a:
            best_a, best = area, (a + b + c) / 3
    if best is None:
        return np.array(face.Center().toTuple())
    return best


def compute_regions(sketch: dict, plane: Plane):
    """Split the sketch plane by all (non-construction) curves; return bounded regions.

    Returns list of dicts {face, sample(2D), sample3, centroid(2D), area, depth}.
    """
    edges = [e for _, e in sketch_edges(sketch, plane)]
    if not edges:
        return []
    comp = cq.Compound.makeCompound(edges)
    bb = comp.BoundingBox()
    # big rectangle in plane coordinates
    corners2 = [plane.to2d(v.toTuple()) for v in comp.Vertices()] or [[0, 0]]
    for _, e in sketch_edges(sketch, plane):
        for t in np.linspace(0, 1, 9):
            corners2.append(plane.to2d(e.positionAt(t).toTuple()))
    arr = np.array(corners2)
    lo, hi = arr.min(axis=0), arr.max(axis=0)
    size = max(hi[0] - lo[0], hi[1] - lo[1], bb.DiagonalLength, 1.0)
    lo, hi = lo - size, hi + size
    rect = [plane.to3d(lo[0], lo[1]), plane.to3d(hi[0], lo[1]), plane.to3d(hi[0], hi[1]), plane.to3d(lo[0], hi[1])]
    big = cq.Face.makeFromWires(cq.Wire.makePolygon(rect, close=True))

    sp = BRepAlgoAPI_Splitter()
    args, tools = TopTools_ListOfShape(), TopTools_ListOfShape()
    args.Append(big.wrapped)
    for e in edges:
        tools.Append(e.wrapped)
    sp.SetArguments(args)
    sp.SetTools(tools)
    sp.SetFuzzyValue(1e-6)
    sp.Build()
    if not sp.IsDone():
        return []
    result = cq.Shape.cast(sp.Shape())

    regions = []
    for f in result.Faces():
        outside = False
        for v in f.Vertices():
            u, w = plane.to2d(v.toTuple())
            if (abs(u - lo[0]) < 1e-6 or abs(u - hi[0]) < 1e-6 or abs(w - lo[1]) < 1e-6 or abs(w - hi[1]) < 1e-6):
                outside = True
                break
        if outside:
            continue
        # rebuild the face from closed wires only (drop dangling internal edges)
        try:
            outer = f.outerWire()
            inners = [w for w in f.innerWires() if BRep_Tool.IsClosed_s(w.wrapped)]
            clean = cq.Face.makeFromWires(outer, inners)
        except Exception:  # noqa: BLE001
            clean = f
        if clean.Area() < 1e-9:
            continue
        s3 = _sample_point(clean)
        regions.append({
            "face": clean,
            "outer": cq.Face.makeFromWires(clean.outerWire()),
            "sample3": s3,
            "sample": plane.to2d(s3),
            "centroid": plane.to2d(clean.Center().toTuple()),
            "area": clean.Area(),
            "plane": plane,
        })
    # nesting depth: how many other regions' filled outlines contain this one
    for r in regions:
        d = 0
        for o in regions:
            if o is r:
                continue
            if _classify(o["outer"], r["sample3"]) == TopAbs_IN:
                d += 1
        r["depth"] = d
    return regions


def _region_tol(regions):
    """Profile re-match tolerance: max(1 mm, 5 % of the sketch regions' extent)."""
    try:
        diag = cq.Compound.makeCompound([r["face"] for r in regions]).BoundingBox().DiagonalLength
    except Exception:  # noqa: BLE001
        diag = 0.0
    return max(1.0, 0.05 * diag)


def _region_dist(r, p3):
    """Distance from a 3D point to a region face (0 inside)."""
    from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeVertex
    from OCP.BRepExtrema import BRepExtrema_DistShapeShape
    v = BRepBuilderAPI_MakeVertex(gp_Pnt(*map(float, p3))).Vertex()
    d = BRepExtrema_DistShapeShape(v, r["face"].wrapped)
    return d.Value() if d.IsDone() else 1e18


def _rematch_region(regions, sample, centroid, area, tol):
    """Region closest to a profile signature that no longer contains its sample point.
    Returns (region, None) or (None, "lost" | "ambiguous")."""
    scored = []
    for r in regions:
        if area and r["area"] > 0 and not (1 / 3 <= r["area"] / area <= 3):
            continue
        prim = _region_dist(r, r["plane"].to3d(*sample).toTuple()) if r.get("plane") is not None else 1e18
        cd = math.hypot(r["centroid"][0] - centroid[0], r["centroid"][1] - centroid[1]) if centroid is not None else None
        if cd is not None:
            prim = min(prim, cd)
        if prim > tol:
            continue
        sec = (cd or 0.0) + (0.1 * tol * abs(r["area"] - area) / max(r["area"], area) if area else 0.0)
        scored.append((prim, sec, r))
    if not scored:
        return None, "lost"
    scored.sort(key=lambda s: (s[0], s[1]))
    p0, s0, best = scored[0]
    for p1, s1, _r in scored[1:]:
        if p1 - p0 > max(1e-3, 0.25 * p0):
            break
        if s1 - s0 <= max(1e-3, 0.1 * s0):
            return None, "ambiguous"
    return best, None


def select_regions(regions, spec, report=None):
    """spec: "auto" | "all" | list of entries, each a region index, a [u, v] sample point (legacy UI)
    or a profile signature {"sample": [u, v], "area": a, "centroid": [u, v]}.

    An entry selects the region containing its sample point. Otherwise it is re-matched to the nearest
    region of similar area within max(1 mm, 5 % of the sketch extent) and a message goes to
    report["warnings"]; entries with no (or no unambiguous) close region go to report["lost"] as
    (index, reason). Without `report` lost entries are skipped silently."""
    if report is None:
        report = {}
    report.setdefault("warnings", [])
    report.setdefault("lost", [])
    if not regions:
        return []
    if spec in (None, "auto"):
        return [r for r in regions if r["depth"] % 2 == 0]
    if spec == "all":
        return list(regions)
    chosen = []
    tol = None
    for i, s in enumerate(spec):
        if isinstance(s, bool):
            report["lost"].append((i, "lost"))
            continue
        if isinstance(s, int):
            if 0 <= s < len(regions):
                chosen.append(regions[s])
            else:
                report["lost"].append((i, "lost"))
            continue
        centroid = area = None
        if isinstance(s, dict):
            sample, centroid, area = s.get("sample"), s.get("centroid"), s.get("area")
        else:
            sample = s
        try:
            sample = [float(sample[0]), float(sample[1])]
            centroid = [float(centroid[0]), float(centroid[1])] if centroid is not None else None
            area = float(area) if area else None
        except (TypeError, ValueError, IndexError, KeyError):
            report["lost"].append((i, "lost"))
            continue
        best = None
        for r in regions:
            if r.get("plane") is not None and _classify(r["face"], r["plane"].to3d(*sample).toTuple()) == TopAbs_IN:
                best = r
                break
        if best is None:
            if tol is None:
                tol = _region_tol(regions)
            best, why = _rematch_region(regions, sample, centroid, area, tol)
            if best is None:
                report["lost"].append((i, why))
                continue
            report["warnings"].append(f"Profile {i + 1} no longer contains its pick point – re-matched to the nearest profile")
        if best not in chosen:
            chosen.append(best)
    return chosen
