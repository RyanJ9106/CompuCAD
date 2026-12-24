"""3D-printing workflow: print orientation, bed layout, printability check, multi-object 3MF and slicer hand-off.

The model is never changed: each body's print orientation is a rotation stored in the project's `print` block
(`print.bodies[id].rot` = 3x3 row-major, model -> print), applied only here and in the viewer's print view.

    "print": {"printer": {"name", "bed": [W, D, H], "nozzle", "layer", "overhang", "minWall", "slicer", "slicerPath"},
              "bodies": {"<id>": {"rot": [9 numbers]}}, "spacing": 6}

Print in place: components connected by a joint with `printPose` ({key: value}, e.g. the print-in-place hinge's
{"rot": 180}) are laid out as ONE rigid group at that pose (joints solved with those values): the group is oriented by
the rotation of its first body (`print.bodies[<that body>].rot`), dropped and packed as a unit, and each part keeps
its place relative to the others (the hinge clearance prints as modelled). `print.inPlace: false` turns it off.

Coordinates: the layout is centred on the bed (viewer convention, bed drawn from -W/2..W/2); the 3MF moves it to
0..W / 0..D (slicer bed coordinates).
"""
from __future__ import annotations

import copy
import glob
import hashlib
import json
import math
import os
import platform
import shutil
import subprocess
import zipfile
from collections import OrderedDict
from pathlib import Path

import numpy as np

from .core import assembly

PRINTERS = {
    "Bambu Lab H2D": {"bed": [325, 320, 325]},                     # single-nozzle print area
    "Bambu Lab H2D (two-nozzle print)": {"bed": [300, 320, 325]},  # area both nozzles reach
    "Bambu Lab A1": {"bed": [256, 256, 256]},
    "Bambu Lab A1 mini": {"bed": [180, 180, 180]},
    "Bambu Lab P1S / P1P / X1C": {"bed": [256, 256, 256]},
    "Creality K1 / K1C": {"bed": [220, 220, 250]},
    "Creality K1 Max": {"bed": [300, 300, 300]},
    "Creality Ender-3 V3": {"bed": [220, 220, 250]},
    "Prusa MK4 / MK4S": {"bed": [250, 210, 220]},
    "Prusa MINI+": {"bed": [180, 180, 180]},
    "Voron 2.4 (300)": {"bed": [300, 300, 280]},
    "Custom": {"bed": [256, 256, 256]},
}

PLATE_GAP = 40.0

DEFAULT_PRINTER = {"name": "Bambu Lab H2D", "bed": [325, 320, 325], "nozzle": 0.4, "layer": 0.2, "overhang": 45,
                   "minWall": None, "slicer": "auto", "slicerPath": ""}

# fit clearances (per side, mm) added as project parameters by "Fit parameters"
FITS = [
    ("fit_press", "0.05", "press fit: per-side clearance (parts pressed together, no glue)"),
    ("fit_snug", "0.1", "snug / location fit: per-side clearance (aligns, slides with force)"),
    ("fit_slip", "0.2", "slip fit: per-side clearance (slides freely, lids, sliding parts)"),
    ("fit_loose", "0.3", "loose / running fit: per-side clearance (hinges, rotating parts)"),
    ("fit_hole", "0.15", "extra diameter for printed holes (FDM holes print undersize)"),
    ("fit_magnet", "0.1", "extra diameter for magnet pockets (press-fit magnets)"),
    ("fit_insert_m3", "4.0", "heat-set insert hole M3 (short insert, check the insert datasheet)"),
]


def printer_of(project: dict) -> dict:
    pr = dict(DEFAULT_PRINTER)
    pr.update(((project.get("print") or {}).get("printer") or {}))
    bed = list(pr.get("bed") or DEFAULT_PRINTER["bed"])[:3]
    while len(bed) < 3:
        bed.append(256)
    pr["bed"] = [float(v) for v in bed]
    pr["nozzle"] = float(pr.get("nozzle") or 0.4)
    pr["layer"] = float(pr.get("layer") or 0.2)
    pr["overhang"] = float(pr.get("overhang") or 45)
    pr["minWall"] = float(pr["minWall"]) if pr.get("minWall") else round(2 * pr["nozzle"], 3)
    return pr


# ------------------------------------------------------------------ geometry helpers

def body_mesh(shape, tol=0.05, ang=0.2, planar=False):
    """(V [n,3], T [m,3]) welded triangle mesh of a solid (outward winding; one mesh of the whole solid, so shared
    edges match and the result is closed). planar=True also returns P [m] bool: triangle lies on a planar face (only
    those can sit flat on the bed; a sphere's bottom facet must not count)."""
    V, T = _tessellate(shape, tol, ang)
    P = np.zeros(len(T), dtype=bool)
    if planar and len(T):
        from OCP.BRep import BRep_Tool
        from OCP.TopLoc import TopLoc_Location
        flags = []
        for f in shape.Faces():           # same face order / triangle counts as Shape.tessellate
            poly = BRep_Tool.Triangulation_s(f.wrapped, TopLoc_Location())
            if poly is None:
                continue
            flags += [f.geomType() == "PLANE"] * poly.NbTriangles()
        if len(flags) == len(T):
            P = np.array(flags, dtype=bool)
    if not len(V):
        return (V, T, P) if planar else (V, T)
    key = np.round(V / 1e-5).astype(np.int64)
    _, first, inv = np.unique(key, axis=0, return_index=True, return_inverse=True)
    inv = inv.reshape(-1)
    V2 = V[first]
    T2 = inv[T]
    keep = (T2[:, 0] != T2[:, 1]) & (T2[:, 1] != T2[:, 2]) & (T2[:, 0] != T2[:, 2])
    return (V2, T2[keep], P[keep]) if planar else (V2, T2[keep])


def _raw_nodes(face, loc):
    """(untransformed nodes, triangles with outward winding, loc) of a meshed face."""
    from OCP.BRep import BRep_Tool
    from OCP.TopAbs import TopAbs_REVERSED
    from OCP.TopLoc import TopLoc_Location
    from .tessellate import triangulation_arrays
    tri = BRep_Tool.Triangulation_s(face, TopLoc_Location())
    pts, tris = triangulation_arrays(tri, TopLoc_Location())
    if face.Orientation() == TopAbs_REVERSED:
        tris = tris[:, [0, 2, 1]]
    return pts, tris, loc


def _occt_transformed(pts, tris, loc):
    """Points as `gp_Pnt.Transformed(loc.Transformation())` gives them (same operations in the same order, so the
    same floats): identity -> + 0.0 (-0.0 becomes 0.0 like the identity transform), translation -> + t, rotation
    -> row . p + t. None for other transforms (scale, mirror): the caller takes the node by node path."""
    from OCP.gp import gp_CompoundTrsf, gp_Identity, gp_Rotation, gp_Translation
    if loc.IsIdentity():
        return pts + 0.0, tris
    tr = loc.Transformation()
    form = tr.Form()
    t = tr.TranslationPart()
    t = np.array([t.X(), t.Y(), t.Z()])
    if form == gp_Identity:
        return pts + 0.0, tris
    if form == gp_Translation:
        return pts + t, tris
    if form in (gp_Rotation, gp_CompoundTrsf) and tr.ScaleFactor() == 1.0:
        m = tr.HVectorialPart()
        x, y, z = pts[:, 0], pts[:, 1], pts[:, 2]
        out = np.empty_like(pts)
        for r in range(3):
            out[:, r] = m.Value(r + 1, 1) * x + m.Value(r + 1, 2) * y + m.Value(r + 1, 3) * z
        return out + t, tris
    return None


def _tessellate(shape, tol, ang):
    """(V [n,3] float, T [m,3] int64) = `shape.tessellate(tol, ang)` (same meshing call, same face order, same
    numbers), read with numpy and the per-face cache of cad/tessellate.py instead of one Vector per node."""
    from OCP.BRep import BRep_Tool
    from OCP.TopLoc import TopLoc_Location
    from .tessellate import face_triangles
    shape.mesh(tol, ang)
    Vs, Ts, off = [], [], 0
    for f in shape.Faces():
        loc = TopLoc_Location()
        if BRep_Tool.Triangulation_s(f.wrapped, loc) is None:
            continue
        if loc.IsIdentity():
            pts, tri = face_triangles(f.wrapped)
            pts = pts + 0.0
        else:   # located face (a placed part): raw nodes moved with OCCT's own operation order
            tri = None
            pts = _occt_transformed(*_raw_nodes(f.wrapped, loc))
            if pts is not None:
                pts, tri = pts
        if pts is None:   # a scaled / mirrored location: the plain path, which transforms node by node
            verts, tris = shape.tessellate(tol, ang)
            return (np.array([[v.x, v.y, v.z] for v in verts], dtype=float).reshape(-1, 3),
                    np.array(tris, dtype=np.int64).reshape(-1, 3))
        Vs.append(pts)
        Ts.append(tri + off)
        off += len(pts)
    V = np.concatenate(Vs) if Vs else np.zeros((0, 3))
    T = np.concatenate(Ts).astype(np.int64) if Ts else np.zeros((0, 3), dtype=np.int64)
    return V, T


def tri_data(V, T):
    a, b, c = V[T[:, 0]], V[T[:, 1]], V[T[:, 2]]
    cr = np.cross(b - a, c - a)
    area2 = np.linalg.norm(cr, axis=1)
    n = cr / np.maximum(area2, 1e-12)[:, None]
    return (a + b + c) / 3.0, n, area2 / 2.0


def rot_from_to(a, b):
    """3x3 rotation turning unit vector a onto unit vector b."""
    a = np.asarray(a, float) / np.linalg.norm(a)
    b = np.asarray(b, float) / np.linalg.norm(b)
    v = np.cross(a, b)
    c = float(np.dot(a, b))
    if c > 1 - 1e-12:
        return np.eye(3)
    if c < -1 + 1e-12:
        p = np.array([1.0, 0, 0]) if abs(a[0]) < 0.9 else np.array([0, 1.0, 0])
        p = p - a * np.dot(p, a)
        p /= np.linalg.norm(p)
        return 2 * np.outer(p, p) - np.eye(3)
    vx = np.array([[0, -v[2], v[1]], [v[2], 0, -v[0]], [-v[1], v[0], 0]])
    return np.eye(3) + vx + vx @ vx * (1 / (1 + c))


def rot_axis(axis, deg):
    t = math.radians(deg)
    c, s = math.cos(t), math.sin(t)
    if axis == "X":
        return np.array([[1, 0, 0], [0, c, -s], [0, s, c]])
    if axis == "Y":
        return np.array([[c, 0, s], [0, 1, 0], [-s, 0, c]])
    return np.array([[c, -s, 0], [s, c, 0], [0, 0, 1]])


def clean_rot(R):
    R = np.asarray(R, float).reshape(3, 3)
    R[np.abs(R) < 1e-12] = 0.0
    return [round(float(x), 12) for x in R.reshape(-1)]


def rot_of(project, bid):
    r = (((project.get("print") or {}).get("bodies") or {}).get(bid) or {}).get("rot")
    if r and len(r) == 9:
        R = np.array(r, float).reshape(3, 3)
        u, _, vt = np.linalg.svd(R)  # re-orthonormalise (hand-edited files)
        R = u @ vt
        if np.linalg.det(R) > 0:
            return R
    return np.eye(3)


def best_spin(P):
    """Rotation about Z that gives the smallest XY bounding box (P = rotated points); 0 preferred on ties."""
    xy = P[:, :2]
    if len(xy) > 4000:
        xy = xy[np.linspace(0, len(xy) - 1, 4000).astype(int)]
    best, best_a = None, 0.0
    for a in range(0, 90, 3):
        t = math.radians(a)
        c, s = math.cos(t), math.sin(t)
        q = xy @ np.array([[c, s], [-s, c]])
        ext = q.max(0) - q.min(0)
        area = ext[0] * ext[1]
        if best is None or area < best * 0.995:
            best, best_a = area, a
    return rot_axis("Z", best_a)


def _down(c, n, z0, pr, P=None):
    """(on_bed, overhang) triangle masks: overhang = facing down steeper than the limit (2° grace, so 45° chamfers
    pass at a 45° limit), not on the bed and not within the first layer (elephant-foot chamfers)."""
    lim = math.sin(math.radians(pr["overhang"] + 2))
    on_bed = (n[:, 2] < -0.995) & (c[:, 2] < z0 + 0.05)
    if P is not None:
        on_bed &= P
    over = (n[:, 2] < -lim) & ~on_bed & (c[:, 2] > z0 + max(pr["layer"], 0.2) * 1.5)
    return on_bed, over


def orient_metrics(V, T, R, pr, planar=None, t=None, z0=None):
    """Support / overhang / contact metrics of the mesh turned by R (moved by t; z0 = bed level, default its lowest
    point)."""
    P = V @ R.T
    if t is not None:
        P = P + np.asarray(t, float)
    c, n, area = tri_data(P, T)
    z0 = P[:, 2].min() if z0 is None else float(z0)
    h = P[:, 2].max() - z0
    on_bed, over = _down(c, n, z0, pr, planar)
    proj = area * np.abs(n[:, 2])
    support = float(np.sum(proj[over] * (c[over, 2] - z0)))
    contact = float(np.sum(area[on_bed]))
    ext = P.max(0) - P.min(0)
    return {"support": support, "overhang": float(np.sum(area[over])), "contact": contact, "height": float(h),
            "size": [float(v) for v in ext]}


def _fits(size, bed):
    return size[0] <= bed[0] + 1e-6 and size[1] <= bed[1] + 1e-6 and size[2] <= bed[2] + 1e-6


def _planar_normals(shape, Rm=None):
    """[(area, normal)] of the planar faces of a shape (normals turned by Rm)."""
    faces = []
    for f in shape.Faces():
        if f.geomType() != "PLANE":
            continue
        try:
            nrm = f.normalAt()
        except Exception:  # noqa: BLE001
            continue
        n = np.array([nrm.x, nrm.y, nrm.z], float)
        faces.append((f.Area(), tuple(Rm @ n if Rm is not None else n)))
    return faces


def auto_orient(shape, pr):
    """Best print rotation for a body: few supports, a stable flat base, fits the bed. Returns (R, metrics)."""
    V, T, P = body_mesh(shape, planar=True)
    return orient_mesh(V, T, P, _planar_normals(shape), pr)


def orient_mesh(V, T, P, faces, pr):
    """auto_orient on a mesh (V, T, planar flags P) with candidate faces [(area, normal)] (print-in-place groups)."""
    best = orient_candidates(V, T, P, faces, pr)[0]
    return best[1], best[2]


def orient_candidates(V, T, P, faces, pr):
    """Every candidate print orientation [(cost, R, metrics)], cheapest first (7B "try orientations" ranks them by
    strength instead; `orient_mesh` takes the first)."""
    cands = []
    # planar faces facing down -> on the bed (largest first)
    faces = sorted(faces, key=lambda x: -x[0])
    seen = []
    for _, nv in faces:
        nv = np.array(nv) / np.linalg.norm(nv)
        if any(np.dot(nv, s) > 0.9999 for s in seen):
            continue
        seen.append(nv)
        cands.append(rot_from_to(nv, [0, 0, -1]))
        if len(cands) >= 16:
            break
    for ax in ([0, 0, -1], [0, 0, 1], [1, 0, 0], [-1, 0, 0], [0, 1, 0], [0, -1, 0]):
        ax = np.array(ax, float)
        if not any(np.dot(ax, s) > 0.9999 for s in seen):
            cands.append(rot_from_to(ax, [0, 0, -1]))
    bed = pr["bed"]
    out = []
    for k, R0 in enumerate(cands):
        R = best_spin(V @ R0.T) @ R0
        m = orient_metrics(V, T, R, pr, P)
        if not _fits(m["size"], bed):
            Rz = rot_axis("Z", 90) @ R
            m2 = orient_metrics(V, T, Rz, pr, P)
            if _fits(m2["size"], bed):
                R, m = Rz, m2
        foot = max(m["size"][0] * m["size"][1], 1e-6)
        cost = m["support"] + 2.0 * m["overhang"] + 0.002 * m["height"] * foot
        if m["contact"] < 25:
            cost += 5000 + 200 * (25 - m["contact"])
        if m["height"] > 0 and m["contact"] > 0 and m["height"] / math.sqrt(m["contact"]) > 6:
            cost += 2000
        if not _fits(m["size"], bed):
            cost += 1e9
        cost += k * 1e-6  # deterministic tie-break: bigger faces first
        out.append((cost, R, m))
    out.sort(key=lambda c: c[0])
    return out


def group_mesh(project, state, g, tol=0.2, ang=0.5, planar=False):
    """Mesh of a print-in-place group in its group frame (V, T[, P])."""
    occ = {o["id"]: o for o in print_occurrences(project, state)}
    Vs, Ts, Ps, Ms, k = [], [], [], [], 0
    for oid in g["members"]:
        o = occ.get(oid)
        if o is None:
            continue
        r = body_mesh(o["shape"], tol, ang, planar=planar)
        rel = g["rel"][oid]
        Vs.append(r[0] @ rel[:3, :3].T + rel[:3, 3])
        Ts.append(r[1] + k)
        if planar:
            Ps.append(r[2])
        Ms.append(np.full(len(r[1]), len(Ms)))
        k += len(r[0])
    V = np.vstack(Vs) if Vs else np.zeros((0, 3))
    T = np.vstack(Ts) if Ts else np.zeros((0, 3), dtype=np.int64)
    if planar:
        return V, T, (np.concatenate(Ps) if Ps else np.zeros(0, dtype=bool)), (np.concatenate(Ms) if Ms else np.zeros(0, int))
    return V, T


def group_points(project, state, g):
    return group_mesh(project, state, g)[0]


def orient_group(project, state, g, pr):
    """auto_orient for a print-in-place group as one rigid piece."""
    occ = {o["id"]: o for o in print_occurrences(project, state)}
    V, T, P, part = group_mesh(project, state, g, 0.05, 0.2, planar=True)
    faces = []
    for oid in g["members"]:
        if oid in occ:
            faces += _planar_normals(occ[oid]["shape"], g["rel"][oid][:3, :3])
    R, m = orient_mesh(V, T, P, faces, pr)
    # overhangs resting on another part of the group across the clearance need no support
    Pp = V @ R.T
    c, n, area = tri_data(Pp, T)
    z0 = Pp[:, 2].min()
    _on, over = _down(c, n, z0, pr, P)
    rest = _rest_mask_mesh(c, over, part, Pp, T)
    over &= ~rest
    m["overhang"] = float(area[over].sum())
    m["support"] = float(np.sum((area * np.abs(n[:, 2]))[over] * (c[over, 2] - z0)))
    return R, m


def _rest_mask_mesh(c, over, part, V, T):
    """Overhang triangles (centroids c) with a triangle of another part at most REST_GAP straight below (mesh rays)."""
    rest = np.zeros(len(c), dtype=bool)
    if not over.any():
        return rest
    a, b, d = V[T[:, 0]], V[T[:, 1]], V[T[:, 2]]
    e1, e2 = b - a, d - a
    lo_all = np.minimum(np.minimum(a, b), d)
    hi_all = np.maximum(np.maximum(a, b), d)
    grid = _XYGrid(lo_all, hi_all)
    for i, o in _rest_probes(c, over):
        # candidates: triangles whose XY box contains the probe (grid cell), of another part; then the same
        # box test and ray test as before on just those (same answer, without scanning every triangle)
        cand = grid.at(o)
        if not len(cand):
            continue
        cand = cand[part[cand] != part[i]]
        lo, hi = lo_all[cand], hi_all[cand]
        near = (lo[:, 0] <= o[0]) & (hi[:, 0] >= o[0]) & (lo[:, 1] <= o[1]) & (hi[:, 1] >= o[1]) & (lo[:, 2] <= o[2]) \
            & (hi[:, 2] >= o[2] - REST_GAP)
        if not near.any():
            continue
        sel = cand[near]
        A, E1, E2 = a[sel], e1[sel], e2[sel]
        dvec = np.array([0.0, 0.0, -1.0])
        pv = np.cross(dvec, E2)
        det = np.einsum("ij,ij->i", E1, pv)
        ok = np.abs(det) > 1e-12
        inv = np.where(ok, 1.0 / np.where(ok, det, 1.0), 0.0)
        tv = o - A
        u = np.einsum("ij,ij->i", tv, pv) * inv
        qv = np.cross(tv, E1)
        v = (qv @ dvec) * inv
        t = np.einsum("ij,ij->i", E2, qv) * inv
        hit = ok & (u >= 0) & (v >= 0) & (u + v <= 1) & (t >= 0) & (t <= REST_GAP)
        rest[i] |= bool(hit.any())
    return rest


class _XYGrid:
    """Uniform XY grid over triangle boxes (lo, hi [m,3]): `at(p)` = indices of the triangles whose XY box may contain
    p (a superset; every triangle whose box contains p is listed)."""

    def __init__(self, lo, hi):
        self.x0, self.y0 = float(lo[:, 0].min()), float(lo[:, 1].min())
        ext = max(float(hi[:, 0].max()) - self.x0, float(hi[:, 1].max()) - self.y0, 1e-9)
        n = int(max(1, min(256, math.sqrt(len(lo)) / 2)))
        self.h = ext / n * (1 + 1e-9)
        self.n = n
        i0 = np.clip(((lo[:, 0] - self.x0) // self.h).astype(np.int64), 0, n - 1)
        i1 = np.clip(((hi[:, 0] - self.x0) // self.h).astype(np.int64), 0, n - 1)
        j0 = np.clip(((lo[:, 1] - self.y0) // self.h).astype(np.int64), 0, n - 1)
        j1 = np.clip(((hi[:, 1] - self.y0) // self.h).astype(np.int64), 0, n - 1)
        ni, nj = i1 - i0 + 1, j1 - j0 + 1
        cnt = ni * nj
        tri = np.repeat(np.arange(len(lo), dtype=np.int64), cnt)
        k = np.arange(int(cnt.sum()), dtype=np.int64) - np.repeat(np.cumsum(cnt) - cnt, cnt)
        key = (i0[tri] + k // nj[tri]) * n + (j0[tri] + k % nj[tri])
        order = np.argsort(key, kind="stable")
        self.keys, first = np.unique(key[order], return_index=True)
        self.tri = tri[order]
        self.first = np.append(first, len(self.tri))
        self.empty = np.zeros(0, dtype=np.int64)

    def at(self, p):
        i = min(max(int((p[0] - self.x0) // self.h), 0), self.n - 1)   # clamped like the binning
        j = min(max(int((p[1] - self.y0) // self.h), 0), self.n - 1)
        key = i * self.n + j
        k = int(np.searchsorted(self.keys, key))
        if k >= len(self.keys) or self.keys[k] != key:
            return self.empty
        return self.tri[self.first[k]:self.first[k + 1]]


def _rest_probes(c, over):
    """(triangle index, probe point) pairs for the rest test: the centroid and points REST_SIDE beside it (an
    overhang that close to a resting point bridges onto it)."""
    for i in np.where(over)[0]:
        for dx, dy in ((0, 0), (REST_SIDE, 0), (-REST_SIDE, 0), (0, REST_SIDE), (0, -REST_SIDE)):
            yield int(i), c[i] + np.array([dx, dy, -1e-4])


def lay_flat_mesh(V, normal):
    R0 = rot_from_to(normal, [0, 0, -1])
    return best_spin(V @ R0.T) @ R0


def lay_flat(shape, normal, pr):
    """Rotation putting the face with this (model) normal on the bed, spun to the smallest footprint."""
    V, _ = body_mesh(shape)
    R0 = rot_from_to(normal, [0, 0, -1])
    return best_spin(V @ R0.T) @ R0


# ------------------------------------------------------------------ layout

def _bodies(project, state, only=None):
    app = project.get("bodies", {})
    out = []
    for b in state.bodies:
        if only is not None and b["id"] not in only:
            continue
        if only is None and app.get(b["id"], {}).get("visible", True) is False:
            continue
        out.append(b)
    return out


def print_occurrences(project, state, only=None):
    """What the PRINT tab lays out: one entry per occurrence of a visible body (cad/occurrences.py), in its own
    component frame (never placed). Today = one per body (id == body id); linked instances add more entries."""
    from . import occurrences
    return occurrences.occurrences(project, state, None, only=None if only is None else set(only), hidden="keep")


def param_values(project):
    from .params import resolve_parameters
    return resolve_parameters(project.get("parameters", {}))[0]


def inplace_joints(project):
    """Joints flagged for printing in place (`printPose`), unless `print.inPlace` is false."""
    if (project.get("print") or {}).get("inPlace") is False:
        return []
    return [j for j in project.get("joints") or [] if isinstance(j, dict) and isinstance(j.get("printPose"), dict)
            and j.get("printPose") and not j.get("suppressed")]


def inplace_groups(project, state, occs=None, values=None):
    """Print-in-place groups: [{id, key, ref, joints [{id, name, pose}], cids, members [occ id], rel {occ id: 4x4
    (part -> group frame)}, names}]. Group frame = the frame of the reference component (grounded / root member,
    else the base side `b` of the first joint). Joints that don't solve at their pose are left out (`skipped`)."""
    js = inplace_joints(project)
    if not js:
        return []
    from .assembly import joints as _joints
    values = param_values(project) if values is None else values
    over = {}
    for j in js:
        try:
            over[str(j.get("id"))] = {k: float(assembly._num(v, values)) for k, v in j["printPose"].items()}
        except Exception:  # noqa: BLE001
            continue
    mats, rep = _joints.solve(project, values, state, over)
    status = {str(r.get("id")): r for r in rep.get("joints") or []}
    P = assembly.placements(project, values, state, solver=lambda *_a: mats)
    comps = assembly.components_of(project)
    parent = {}

    def root(c):
        while parent.get(c, c) != c:
            c = parent[c]
        return c
    used = []
    for j in js:
        jid = str(j.get("id"))
        r = status.get(jid) or {}
        if jid not in over or r.get("status") == "error":
            continue
        ca, cb = (j.get("a") or {}).get("component", ""), (j.get("b") or {}).get("component", "")
        ca, cb = ca or assembly.ROOT, cb or assembly.ROOT
        if ca == cb:
            continue
        parent.setdefault(ca, ca)
        parent.setdefault(cb, cb)
        parent[root(ca)] = root(cb)
        used.append((j, ca, cb))
    if not used:
        return []
    occs = print_occurrences(project, state) if occs is None else occs
    groups = {}
    for j, ca, cb in used:
        g = groups.setdefault(root(cb), {"joints": [], "cids": set(), "first_b": cb})
        g["joints"].append({"id": str(j.get("id")), "name": j.get("name") or str(j.get("id")),
                            "pose": over[str(j.get("id"))]})
        g["cids"] |= {ca, cb}
    out = []
    for k, (gr, g) in enumerate(groups.items()):
        cids = g["cids"]
        grounded = [c for c in cids if c == assembly.ROOT or (comps.get(c) or {}).get("grounded")]
        ref = grounded[0] if grounded else g["first_b"]
        mem = [o for o in occs if (o["cid"] or assembly.ROOT) in cids]
        if len({o["cid"] for o in mem}) < 2:
            continue
        M = lambda c: np.eye(4) if c == assembly.ROOT else np.asarray(P.get(c, np.eye(4)), float)   # noqa: E731
        Pr_inv = assembly.invert(M(ref))
        refs = [o for o in mem if (o["cid"] or assembly.ROOT) == ref] or mem
        out.append({"id": f"g{k + 1}", "key": refs[0]["body"], "keyOcc": refs[0]["id"], "ref": ref, "joints": g["joints"], "cids": sorted(cids),
                    "members": [o["id"] for o in mem], "rel": {o["id"]: Pr_inv @ M(o["cid"] or assembly.ROOT) for o in mem},
                    "names": {o["id"]: o["name"] for o in mem}, "comp": {o["id"]: o["cid"] or assembly.ROOT for o in mem}})
    return out


def layout(project, state, meshes=None, fin_plan=None):
    """Per occurrence: 4x4 model->print matrix (row-major), print size, bed fit. Parts are packed in rows on the bed.
    Break-away fins (`print.fins`, cad/fins.py) take their room on the bed too (`fin_plan`: a plan made already).
    `print.groupBy == "component"`: parts of one component sit together (each component starts a new row)."""
    pr = printer_of(project)
    bed = pr["bed"]
    pcfg = project.get("print") or {}
    gap = float(pcfg.get("spacing") or 6)
    group = pcfg.get("groupBy") == "component"
    corder = {c: i for i, c in enumerate(assembly.components_of(project))}
    items = []
    mcache = {}
    occs = print_occurrences(project, state)
    groups = inplace_groups(project, state, occs)
    in_group = {m: g for g in groups for m in g["members"]}
    gitems = {}
    for o in occs:
        bid = o["body"]
        g = in_group.get(o["id"])
        if g is not None:     # print in place: the part goes into its group's item, in the group frame
            if bid not in mcache:
                mcache[bid] = meshes[bid][0] if meshes is not None and bid in meshes else body_mesh(o["shape"], 0.2, 0.5)[0]
            V = mcache[bid]
            if not len(V):
                continue
            rel = g["rel"][o["id"]]
            it = gitems.get(g["id"])
            if it is None:
                it = gitems[g["id"]] = {"id": g["id"], "R": rot_of(project, g["key"]), "pts": [], "parts": [], "group": g,
                                        "cid": g["ref"], "g": (corder.get(g["ref"], len(corder)) if group else 0)}
                items.append(it)
            it["pts"].append(V @ rel[:3, :3].T + rel[:3, 3])
            it["parts"].append((o["id"], o["cid"], rel))
            continue
        R = rot_of(project, bid)
        if bid not in mcache:
            mcache[bid] = meshes[bid][0] if meshes is not None and bid in meshes else body_mesh(o["shape"], 0.2, 0.5)[0]
        V = mcache[bid]
        if not len(V):
            continue
        P = V @ R.T
        lo, hi = P.min(0), P.max(0)
        items.append({"id": o["id"], "R": R, "lo": lo, "hi": hi, "size": hi - lo, "cid": o["cid"],
                      "g": (corder.get(o["cid"], len(corder)) if group else 0)})
    for it in gitems.values():
        P = np.vstack(it.pop("pts")) @ it["R"].T
        it["lo"], it["hi"] = P.min(0), P.max(0)
        it["size"] = it["hi"] - it["lo"]
    for it in items:
        it["room"] = it["size"]
    if fin_plan is None:
        from . import fins
        fin_plan = fins.plan(project, state)
    for it in items if fin_plan else ():
        f = fin_plan["items"].get(it["id"])
        if f is not None:
            z = it["lo"][2]
            it["lo"] = np.array([*np.minimum(it["lo"][:2], f["lo"][:2]), z])
            it["room"] = np.array([*(np.maximum(it["hi"][:2], f["hi"][:2]) - it["lo"][:2]), it["size"][2]])
    # shelf packing per plate: deepest first, rows along X; a body that doesn't fit the rest of a plate starts the
    # next plate (plates sit side by side along +X, PLATE_GAP apart; plate 0 is the bed at the origin)
    order = sorted(items, key=lambda it: (it["g"], -it["room"][1], -it["room"][0]))
    plates = []          # each: {"items": [...], "x", "y", "row_d", "w", "d"}

    def new_plate():
        plates.append({"items": [], "x": 0.0, "y": 0.0, "row_d": 0.0, "w": 0.0, "d": 0.0, "g": None})
        return plates[-1]

    for it in order:
        w, d = it["room"][0], it["room"][1]
        target = None
        for pl in plates:
            x, y, row_d = pl["x"], pl["y"], pl["row_d"]
            if x + w > bed[0] + 1e-6 or (pl["g"] is not None and pl["g"] != it["g"]):   # next row
                x, y, row_d = 0.0, y + row_d + gap, 0.0
            if x + w <= bed[0] + 1e-6 and y + d <= bed[1] + 1e-6:
                target = (pl, x, y, row_d)
                break
        if target is None:
            target = (new_plate(), 0.0, 0.0, 0.0)
        pl, x, y, row_d = target
        it["at"] = (x, y)
        pl["items"].append(it)
        pl["g"] = it["g"]
        pl["x"], pl["y"], pl["row_d"] = x + w + gap, y, max(row_d, d)
        pl["w"], pl["d"] = max(pl["w"], x + w), max(pl["d"], y + max(row_d, d))
    out = {}
    for k, pl in enumerate(plates):
        ox = -pl["w"] / 2 + k * (bed[0] + PLATE_GAP)
        oy = -pl["d"] / 2
        for it in pl["items"]:
            R, lo = it["R"], it["lo"]
            t = np.array([ox + it["at"][0] - lo[0], oy + it["at"][1] - lo[1], -lo[2]])
            M = np.eye(4)
            M[:3, :3] = R
            M[:3, 3] = t
            size = [float(v) for v in it["size"]]
            parts = it.get("parts") or [(it["id"], it["cid"], None)]
            for oid, cid, rel in parts:
                Mo = M if rel is None else M @ rel
                out[oid] = {"m": [float(v) for v in Mo.reshape(-1)], "size": size, "fits": bool(_fits(it["room"], bed)),
                            "rot": clean_rot(Mo[:3, :3]), "plate": k}
                if rel is not None:
                    g = it["group"]
                    out[oid].update(inPlace=g["id"], groupKey=g["key"], ref=oid == g["keyOcc"])
                if group:
                    out[oid]["component"] = cid if rel is not None else it["cid"]
    res = {"bodies": out, "bed": bed, "printer": pr, "plates": max(1, len(plates)), "plateGap": PLATE_GAP,
           "packFits": len(plates) <= 1}
    if groups:
        res["inPlace"] = [{"id": g["id"], "key": g["key"], "keyOcc": g["keyOcc"], "members": g["members"], "joints": g["joints"],
                           "names": g["names"], "comp": g["comp"]} for g in groups]
    return res


def _apply(M, p):
    M = np.asarray(M, float).reshape(4, 4)
    return (M[:3, :3] @ np.asarray(p, float) + M[:3, 3]).tolist()


# ------------------------------------------------------------------ printability check

_THIN_CACHE: "OrderedDict" = None


def _thin_walls(shape, R, pr, limit_faces=400):
    """Faces whose wall (ray inward along -normal to the next surface) is thinner than minWall. The answer depends
    only on the shape and minWall (not on the rotation), so it is cached per shape (a re-check after an orient or a
    layout change costs nothing)."""
    global _THIN_CACHE
    if _THIN_CACHE is None:
        _THIN_CACHE = OrderedDict()
    lim = pr["minWall"]
    w = shape.wrapped
    key = (hash(w), float(lim), limit_faces)
    hit = _THIN_CACHE.get(key)
    if hit is not None and hit[0].IsEqual(w):
        _THIN_CACHE.move_to_end(key)
        return [dict(x) for x in hit[1]]
    found = _thin_walls_run(shape, lim, limit_faces)
    _THIN_CACHE[key] = (w, found)
    while len(_THIN_CACHE) > 32:
        _THIN_CACHE.popitem(last=False)
    return [dict(x) for x in found]


def _face_mesh_np(f, tol, ang):
    """(V, T) of `f.tessellate(tol, ang)` (same meshing call and numbers) read with numpy."""
    from OCP.BRep import BRep_Tool
    from OCP.TopLoc import TopLoc_Location
    from .tessellate import face_triangles
    f.mesh(tol, ang)
    loc = TopLoc_Location()
    if BRep_Tool.Triangulation_s(f.wrapped, loc) is None:
        return None, None
    if not loc.IsIdentity():   # located face: Face.tessellate's own reading of it, node by node
        vs, ts = f.tessellate(tol, ang)
        return np.array([[v.x, v.y, v.z] for v in vs]), np.array(ts).reshape(-1, 3)
    pts, tri = face_triangles(f.wrapped)
    return pts + 0.0, tri


def _thin_walls_run(shape, lim, limit_faces):
    from cadquery import Vector
    from OCP.BRep import BRep_Tool
    from OCP.BRepGProp import BRepGProp_Face
    from OCP.GeomAPI import GeomAPI_ProjectPointOnSurf
    from OCP.gp import gp_Dir, gp_Lin, gp_Pnt, gp_Vec
    from OCP.IntCurvesFace import IntCurvesFace_ShapeIntersector
    si = IntCurvesFace_ShapeIntersector()
    si.Load(shape.wrapped, 1e-6)
    found = []
    faces = shape.Faces()[:limit_faces]
    for fi, f in enumerate(faces):
        try:
            V, T = _face_mesh_np(f, 0.1, 0.3)
        except Exception:  # noqa: BLE001
            continue
        if T is None or not len(T):
            continue
        c, n, area = tri_data(V, T)
        good = area > 1e-4
        c, n, area = c[good], n[good], area[good]
        if not len(c):
            continue
        k = min(len(c), 24)
        pick = np.argsort(-area)[:k]
        best = None
        plane_d = None
        planar = f.geomType() == "PLANE"
        surf = gface = None
        for i in pick:
            if plane_d is not None:
                d = plane_d          # a plane has one normal: the same numbers normalAt gives at every point
            else:
                try:
                    # = f.normalAt(Vector(*c[i])) (same OCCT calls), with the surface / face tool made once
                    if surf is None:
                        surf, gface = BRep_Tool.Surface_s(f.wrapped), BRepGProp_Face(f.wrapped)
                    u, v = GeomAPI_ProjectPointOnSurf(Vector(*c[i]).toPnt(), surf).LowerDistanceParameters()
                    pp, vn = gp_Pnt(), gp_Vec()
                    gface.Normal(u, v, pp, vn)
                    nv = vn.Normalized()
                    d = -np.array([nv.X(), nv.Y(), nv.Z()])
                    if planar:
                        plane_d = d
                except Exception:  # noqa: BLE001
                    d = -n[i]
            nd = np.linalg.norm(d)
            if nd < 1e-9:
                continue
            d = d / nd
            p = c[i] - d * 0.05          # start just outside the face (the chord centroid can sit off the surface)
            si.Perform(gp_Lin(gp_Pnt(*p), gp_Dir(*d)), 0.0, lim * 4 + 1)
            if not si.IsDone() or si.NbPnt() == 0:
                continue
            ws = sorted(si.WParameter(j) for j in range(1, si.NbPnt() + 1))
            if len(ws) < 2:
                continue
            t = ws[1] - ws[0]             # entry through this face -> next surface = wall thickness
            if 1e-3 < t < lim - 1e-3 and (best is None or t < best[0]):
                best = (t, c[i])
        if best is not None:
            found.append({"face": fi, "t": float(best[0]), "p": best[1].tolist(), "area": float(f.Area())})
    return found


def _round_features(shape, R, pr):
    """Small holes / pins (cylindrical faces) that print badly."""
    out = []
    noz = pr["nozzle"]
    for f in shape.Faces():
        if f.geomType() != "CYLINDER":
            continue
        try:
            from OCP.BRepGProp import BRepGProp_Face
            from OCP.BRepTools import BRepTools
            from OCP.gp import gp_Pnt, gp_Vec
            ad = f._geomAdaptor()
            cyl = ad.Cylinder()
            r = cyl.Radius()
            ax = cyl.Axis()
            o = np.array([ax.Location().X(), ax.Location().Y(), ax.Location().Z()])
            d = np.array([ax.Direction().X(), ax.Direction().Y(), ax.Direction().Z()])
            u0, u1, v0, v1 = BRepTools.UVBounds_s(f.wrapped)
            pnt, vec = gp_Pnt(), gp_Vec()
            BRepGProp_Face(f.wrapped).Normal((u0 + u1) / 2, (v0 + v1) / 2, pnt, vec)
            p = np.array([pnt.X(), pnt.Y(), pnt.Z()])
            nrm = np.array([vec.X(), vec.Y(), vec.Z()])
        except Exception:  # noqa: BLE001
            continue
        radial = (p - o) - d * np.dot(p - o, d)
        if np.linalg.norm(radial) < 1e-9:
            continue
        hole = np.dot(nrm, radial) < 0
        dia = 2 * r
        dz = abs((R @ d)[2])
        where = p.tolist()
        if hole and dia < max(1.5, 3 * noz):
            out.append({"kind": "small_hole", "severity": "warning", "p": where,
                        "message": f"Hole Ø{dia:.2f} mm is very small for a {noz:g} mm nozzle: it may close up (drill it out, or make it ≥ {max(1.5, 3 * noz):.1f} mm)"})
        elif hole and dz < 0.3 and dia > 8:
            out.append({"kind": "horizontal_hole", "severity": "info", "p": where,
                        "message": f"Horizontal hole Ø{dia:.1f} mm: its top is an unsupported arch (a teardrop or flat-top shape prints cleaner)"})
        elif not hole and dia < max(2.0, 4 * noz) and dz > 0.7:
            out.append({"kind": "thin_pin", "severity": "warning", "p": where,
                        "message": f"Pin Ø{dia:.2f} mm standing upright is fragile and may wobble (≥ {max(2.0, 4 * noz):.1f} mm recommended)"})
    return out


def _region_kind(r, gid, z0):
    """(kind, span) of an overhanging region of `_check`: "bridge" | "overhang" | "narrow" (under 1 mm wide inside a
    print-in-place group) | "tiny" (flat ceiling under 1 mm) | "low" (curved underside just above the bed)."""
    ext = np.ptp(np.array(r["pts"])[:, :2], axis=0)
    span = float(min(ext)) if len(r["pts"]) > 2 else 0.0
    if gid and span <= 1.0:
        return "narrow", span
    if r["flat"] > 0.9 * r["a"] and span <= 1.0:
        return "tiny", span
    if r["flat"] < 0.5 * r["a"] and max(p_[2] for p_ in r["pts"]) < z0 + NEAR_BED:
        return "low", span
    if r["flat"] > 0.9 * r["a"] and span <= 15:
        return "bridge", span
    return "overhang", span


_CHECKS = None        # OrderedDict: project text hash + body ids -> (shapes, result, facts) of the last whole-plate checks


def _check_key(project):
    """Everything of the project a check depends on (print choices of the slicer settings and other tabs left out)."""
    skip = {"simulations", "drawings", "history"}
    q = {k: v for k, v in project.items() if k not in skip}
    if isinstance(q.get("print"), dict):
        q["print"] = {k: v for k, v in q["print"].items() if k not in ("slicing", "autoSettings")}
        if not q["print"]:
            q.pop("print")
    return hashlib.sha1(json.dumps(q, sort_keys=True, default=str).encode()).hexdigest()


def check_facts(project, state):
    """(check result, facts) of everything on the plates; kept for the last few models, so the PRINT tab's check and the
    automatic print settings share one run. facts = {body id: {"regions": [{"kind", "a" (mm2), "flat" (mm2), "span", "z"
    (lowest point above the bed), "c" (centre, print coords)}...], "thin": [thin-wall entries], "metrics": orient_metrics}, "gaps": {group id: [(id, id, clearance mm,
    overlap mm3)]}}. Read only: the result is shared."""
    global _CHECKS
    if _CHECKS is None:
        _CHECKS = OrderedDict()
    key = _check_key(project)
    shapes = [b["shape"].wrapped for b in state.bodies]
    hit = _CHECKS.get(key)
    if hit is not None and len(hit[0]) == len(shapes) and all(a.IsEqual(b) for a, b in zip(hit[0], shapes)):
        _CHECKS.move_to_end(key)
        return hit[1], hit[2]
    facts = {"bodies": {}, "gaps": {}}
    res = _check(project, state, None, facts)
    _CHECKS[key] = (shapes, res, facts)
    while len(_CHECKS) > 4:
        _CHECKS.popitem(last=False)
    return res, facts


def check(project, state, bodies=None):
    """Printability issues of the bodies in their print orientation. Each issue: {body, name, kind, severity, message,
    p (model coords), pp (print coords)}."""
    if bodies is None:
        return copy.deepcopy(check_facts(project, state)[0])
    return _check(project, state, bodies)


def _check(project, state, bodies=None, facts=None):
    pr = printer_of(project)
    meshes = {}
    for b in _bodies(project, state, bodies):
        meshes[b["id"]] = body_mesh(b["shape"], planar=True)
    from . import fins
    held = fins.plan(project, state)
    lay = layout(project, state, meshes, held)
    issues, summary = [], {}
    inplace_rest = {}
    app = project.get("bodies", {})
    for b in _bodies(project, state, bodies):
        bid = b["id"]
        if bid not in lay["bodies"]:
            continue
        name = app.get(bid, {}).get("name", b.get("name", bid))
        M = lay["bodies"][bid]["m"]
        R = rot_of(project, b.get("origId") or bid)   # 5C: instances share the original's rotation
        V, T, Pl = meshes[bid]
        gid = lay["bodies"][bid].get("inPlace")
        tr, zb = None, None
        if gid:   # printed in place: its pose comes from the group (bed = z 0 of the whole group)
            Mm = np.asarray(M, float).reshape(4, 4)
            R, tr, zb = Mm[:3, :3], Mm[:3, 3], 0.0
        m = orient_metrics(V, T, R, pr, Pl, tr, zb)
        bi = []
        own = {"regions": [], "thin": [], "metrics": m, "mesh": (V, T)}   # the triangle numbers of the regions belong to this mesh
        if facts is not None:
            facts["bodies"][bid] = own

        def add(kind, severity, message, p):
            bi.append({"body": bid, "name": name, "kind": kind, "severity": severity, "message": message,
                       "p": [float(v) for v in p], "pp": _apply(M, p)})

        size = lay["bodies"][bid]["size"]
        ctr = ((V.min(0) + V.max(0)) / 2).tolist()
        if not lay["bodies"][bid]["fits"]:
            add("bed", "error", "Doesn't fit the build volume: {:.1f} × {:.1f} × {:.1f} mm on a {:g} × {:g} × {:g} mm printer "
                "(try Auto orient or another printer)".format(*size, *pr["bed"]), ctr)
        # overhangs, per connected group of faces is overkill: report the biggest overhanging regions per face
        P = V @ R.T
        if tr is not None:
            P = P + tr
        c, n, area = tri_data(P, T)
        z0 = P[:, 2].min() if zb is None else zb
        on_bed, over = _down(c, n, z0, pr, Pl)
        if gid and over.any():
            # print in place: an overhang that rests on another part of the group across the clearance (a hinge
            # knuckle over its cradle) prints on that part, not in the air
            rest = _rests_on_group(c, over, bid, gid, lay, state)
            if rest.any():
                inplace_rest[bid] = float(area[rest].sum())
                over = over & ~rest
                m["overhang"] = float(area[over].sum())
                proj_a = area * np.abs(n[:, 2])
                m["support"] = float(np.sum(proj_a[over] * (c[over, 2] - z0)))
        if m["overhang"] > 1.0:
            cm = tri_data(V, T)[0]
            idx = np.where(over)[0]
            # connected regions of overhanging triangles (sharing a vertex)
            parent = {int(i): int(i) for i in idx}

            def root(x):
                while parent[x] != x:
                    parent[x] = parent[parent[x]]
                    x = parent[x]
                return x
            owner = {}
            for i in idx:
                for v in T[i]:
                    v = int(v)
                    if v in owner:
                        ra, rb = root(owner[v]), root(int(i))
                        if ra != rb:
                            parent[ra] = rb
                    else:
                        owner[v] = int(i)
            groups = {}
            for i in idx:
                groups.setdefault(root(int(i)), []).append(int(i))
            regs = []
            for tri in groups.values():
                tri = np.array(tri)
                a_ = float(area[tri].sum())
                ctr = (cm[tri] * area[tri][:, None]).sum(0) / max(a_, 1e-12)
                near = tri[np.argmin(np.linalg.norm(cm[tri] - ctr, axis=1))]   # marker on the region itself
                regs.append({"a": a_, "c": cm[near] * a_, "flat": float(area[tri][n[tri, 2] < -0.995].sum()),
                             "pts": list(c[tri]), "tris": tri})
            regs.sort(key=lambda r: -r["a"])
            if facts is not None:
                for r in regs:
                    kind, span = _region_kind(r, gid, z0) if r["a"] >= 2.0 else ("tiny", 0.0)
                    own["regions"].append({"kind": kind, "a": r["a"], "flat": r["flat"], "span": span,
                                           "z": float(min(p_[2] for p_ in r["pts"]) - z0),
                                           "c": np.mean(np.array(r["pts"]), axis=0).tolist(), "tris": r["tris"]})
            shown = narrow = tiny = by_fins = 0
            low = []
            hf = held["bodies"][bid]["regions"] if held and bid in held["bodies"] else {}
            for i, r in enumerate(regs):
                f = hf.get(i)
                if f is not None:           # fins are on and looked at this spot
                    by_fins += 1
                    n = f"{f['fins']} break-away fin{'s' if f['fins'] != 1 else ''}"
                    if f["served"]:
                        add("overhang", "info", f"Overhang of {f['a']:.0f} mm² " + (f"held by {n}" if f["fins"] else "is narrow and held on "
                            "both sides: prints without support"), r["c"] / r["a"])
                    else:
                        add("overhang", "warning", f"Overhang of {f['a']:.0f} mm²: " + (f"{n} hold part of it, {f['left']:.0f} mm² need"
                            if f["fins"] else "needs") + f" slicer supports ({f['why']})", r["c"] / r["a"])
                    continue
                if r["a"] < 2.0 or shown >= 6:
                    continue
                kind, span = _region_kind(r, gid, z0)
                if kind == "narrow":
                    narrow += 1    # print in place: a strip under 1 mm wide between supports on the other part
                    continue
                if kind == "tiny":
                    tiny += 1      # a flat ceiling under 1 mm across (a teardrop hole's cut-off tip): nothing to report
                    continue
                if kind == "low":
                    low.append(r)  # the curved underside of a part lying on its side, just above the bed
                    continue
                shown += 1
                if kind == "bridge":
                    add("bridge", "info", f"Flat ceiling about {max(span, 1):.0f} mm across: prints as a bridge (no support "
                        "needed on most printers)", r["c"] / r["a"])
                else:
                    add("overhang", "warning", f"Overhang of {r['a']:.0f} mm² steeper than {pr['overhang']:g}° needs support",
                        r["c"] / r["a"])
            if low:
                add("overhang", "info", f"Curved underside just above the bed ({sum(r['a'] for r in low):.0f} mm² within "
                    f"{NEAR_BED:g} mm): prints from the first layers without support", low[0]["c"] / low[0]["a"])
            if not shown and not by_fins and not (gid and narrow) and not low and not tiny:
                add("overhang", "info", f"Small overhangs ({m['overhang']:.0f} mm²) - usually printable without support",
                    regs[0]["c"] / regs[0]["a"])
        side = held["bodies"][bid]["side"] if held and bid in held["bodies"] else 0
        if side:
            add("fins", "info", f"Tall and thin: {side} side fins keep it from swaying (they stand {held['options']['clear']:g} mm away and are not joined to it)", ctr)
        # first layer
        lift = float(P[:, 2].min() - z0) if gid else 0.0
        if gid and lift > max(pr["layer"], 0.2):
            add("contact", "warning", f"Floats {lift:.1f} mm above the bed in the print-in-place pose: it hangs on the joint "
                "and needs support (the joint's print pose doesn't lay this part flat)", ctr)
        elif m["contact"] < 1.0:
            add("contact", "error", "Nothing sits flat on the bed (curved / pointed bottom): lay a flat face down or add a flat base",
                ctr)
        else:
            ratio = m["height"] / math.sqrt(m["contact"])
            if m["contact"] < 30 or ratio > 6:
                add("contact", "warning", f"Small first layer ({m['contact']:.0f} mm² for a {m['height']:.0f} mm tall part): "
                    "use a brim, or lay the part down", ctr)
        thin = sorted(_thin_walls(b["shape"], R, pr), key=lambda t: t["t"])
        own["thin"] = thin
        if len(thin) > 6:
            add("thin_wall", "warning", f"{len(thin)} faces have walls thinner than {pr['minWall']:g} mm (thinnest "
                f"{thin[0]['t']:.2f} mm): thin walls and fine detail (small text) print with gaps or not at all", thin[0]["p"])
            thin = []
        for t in thin:
            add("thin_wall", "warning", f"Wall {t['t']:.2f} mm thick, thinner than {pr['minWall']:g} mm "
                f"(2 × {pr['nozzle']:g} mm nozzle): may print with gaps or not at all", t["p"])
        for it in _round_features(b["shape"], R, pr):
            add(it["kind"], it["severity"], it["message"], it["p"])
        summary[bid] = {"name": name, "size": size, "fits": lay["bodies"][bid]["fits"], "support": m["support"],
                        "overhang": m["overhang"], "contact": m["contact"], "height": m["height"],
                        "errors": sum(1 for i in bi if i["severity"] == "error"),
                        "warnings": sum(1 for i in bi if i["severity"] == "warning")}
        issues.extend(bi)
    for g in lay.get("inPlace") or []:
        if bodies is not None and not any(x in bodies for x in g["members"]):
            continue
        issues.extend(_group_issues(g, lay, state, inplace_rest, None if facts is None else facts["gaps"]))
    if bodies is None and lay["plates"] > 1:
        issues.append({"body": None, "name": "", "kind": "plate", "severity": "info", "p": [0, 0, 0], "pp": [0, 0, 0],
                       "message": f"The bodies need {lay['plates']} plates: they are laid out side by side "
                                  "(the slicer gets them all; arrange per plate there)"})
    order = {"error": 0, "warning": 1, "info": 2}
    issues.sort(key=lambda i: order.get(i["severity"], 3))
    return {"issues": issues, "bodies": summary, "layout": lay, "printer": pr}


NEAR_BED = 1.5    # a curved overhang (no flat ceiling) that stays this close to the bed prints without support
REST_GAP = 0.8    # an overhang with another part of a print-in-place group at most this far below rests on it
REST_SIDE = 0.5   # ... or that far beside such a point (bridges onto it)


def _print_shape(lay, state, oid):
    b = next((x for x in state.bodies if x["id"] == oid), None)
    if b is None or oid not in lay["bodies"]:
        return None
    return assembly.placed_shape(b["shape"], np.asarray(lay["bodies"][oid]["m"], float).reshape(4, 4))


def _rests_on_group(c, over, bid, gid, lay, state):
    """Mask of the overhang triangles (centroids c, print coords) with another part of group `gid` right below them."""
    from OCP.gp import gp_Dir, gp_Lin, gp_Pnt
    from OCP.IntCurvesFace import IntCurvesFace_ShapeIntersector
    rest = np.zeros(len(c), dtype=bool)
    others = [oid for oid, b in lay["bodies"].items() if b.get("inPlace") == gid and oid != bid]
    sis = []
    for oid in others:
        sh = _print_shape(lay, state, oid)
        if sh is None:
            continue
        si = IntCurvesFace_ShapeIntersector()
        si.Load(sh.wrapped, 1e-6)
        sis.append(si)
    down = gp_Dir(0, 0, -1)
    for i, p in _rest_probes(c, over):
        if rest[i]:
            continue
        for si in sis:
            si.Perform(gp_Lin(gp_Pnt(float(p[0]), float(p[1]), float(p[2])), down), 0.0, REST_GAP)
            if si.IsDone() and si.NbPnt() > 0:
                rest[i] = True
                break
    return rest


def _min_distance(a, b):
    """Smallest distance between two solids (0 when they touch, overlap or one holds the other), as
    BRepExtrema_DistShapeShape on the whole solids gives it, but measured face pair by face pair in the order of
    their box distance and stopped once no remaining pair can be closer (two big parts that only meet at a hinge
    measure a handful of face pairs instead of every one). NaN when OCCT fails."""
    from OCP.Bnd import Bnd_Box
    from OCP.BRepBndLib import BRepBndLib
    from OCP.BRepClass3d import BRepClass3d_SolidClassifier
    from OCP.BRepExtrema import BRepExtrema_DistShapeShape
    from OCP.TopAbs import TopAbs_IN, TopAbs_ON
    from OCP.gp import gp_Pnt

    def boxes(shape):
        fs = shape.Faces()
        out = np.zeros((len(fs), 6))
        for i, f in enumerate(fs):
            bx = Bnd_Box()
            BRepBndLib.Add_s(f.wrapped, bx, False)   # conservative box: a valid lower bound for the distance
            out[i] = bx.Get()
        return fs, out

    try:
        fa, ba = boxes(a)
        fb, bb = boxes(b)
        if not len(fa) or not len(fb):
            raise ValueError
        lo = np.maximum(0.0, np.maximum(ba[:, None, :3] - bb[None, :, 3:], bb[None, :, :3] - ba[:, None, 3:]))
        low = np.sqrt((lo ** 2).sum(-1)).ravel()
        order = np.argsort(low, kind="stable")
        best = math.inf
        for k in order:
            if low[k] >= best:
                break
            i, j = divmod(int(k), len(fb))
            d = BRepExtrema_DistShapeShape(fa[i].wrapped, fb[j].wrapped)
            if not d.IsDone():
                raise ValueError
            best = min(best, float(d.Value()))
            if best <= 0.0:
                return 0.0
        if best > 1e-7:
            # no face meets: one solid may still hold the other (BRepExtrema reports 0 for that)
            for s1, s2 in ((a, b), (b, a)):
                v = s1.Vertices()
                if v:
                    p = v[0].toTuple()
                    cl = BRepClass3d_SolidClassifier(s2.wrapped, gp_Pnt(*p), 1e-7)
                    if cl.State() in (TopAbs_IN, TopAbs_ON):
                        return 0.0
        return best
    except Exception:  # noqa: BLE001
        d = BRepExtrema_DistShapeShape(a.wrapped, b.wrapped)
        return float(d.Value()) if d.IsDone() else float("nan")


def _group_issues(g, lay, state, rest, gaps_out=None):
    """Issues of a print-in-place group: overlap / clearance between its parts as laid out."""
    names = g["names"]
    shapes = {oid: _print_shape(lay, state, oid) for oid in g["members"]}
    shapes = {k: v for k, v in shapes.items() if v is not None}
    gaps = []
    ids = list(shapes)
    for i, a in enumerate(ids):
        for b in ids[i + 1:]:
            if g["comp"].get(a) == g["comp"].get(b):
                continue   # parts of one component never move against each other
            dist = _min_distance(shapes[a], shapes[b])
            vol = 0.0
            if dist < 1e-6:
                inter = shapes[a].intersect(shapes[b])
                vol = float(inter.Volume()) if inter.Solids() else 0.0
            gaps.append((a, b, dist, vol))
    if gaps_out is not None:
        gaps_out[g["id"]] = list(gaps)
    jn = ", ".join(f"'{j['name']}' at " + ", ".join(f"{k} {v:g}" for k, v in j["pose"].items()) for j in g["joints"])
    parts = " + ".join(names.get(o, o) for o in g["members"])
    out = []

    def add(kind, sev, msg, oid):
        bb = shapes[oid].BoundingBox() if oid in shapes else None
        pp = [(bb.xmin + bb.xmax) / 2, (bb.ymin + bb.ymax) / 2, bb.zmin] if bb else [0, 0, 0]
        M = np.asarray(lay["bodies"][oid]["m"], float).reshape(4, 4)
        p = (np.linalg.inv(M) @ np.r_[pp, 1])[:3]
        out.append({"body": oid, "name": names.get(oid, oid), "kind": kind, "severity": sev, "message": msg,
                    "p": [float(v) for v in p], "pp": [float(v) for v in pp]})
    bad = [x for x in gaps if x[3] > 1e-3]
    for a, b, _d, vol in bad:
        add("inplace", "error", f"Overlaps {names.get(b, b)} by {vol:.2f} mm³ in the print-in-place pose ({jn}): the parts "
            "would print fused", a)
    close = [x for x in gaps if x[3] <= 1e-3 and x[2] < 0.1]
    for a, b, d, _v in close:
        add("inplace", "warning", f"Only {d:.2f} mm from {names.get(b, b)} in the print-in-place pose ({jn}): the parts may "
            "fuse (0.2 to 0.4 mm clearance prints free)", a)
    if not bad and not close and gaps:
        dmin = min(x[2] for x in gaps)
        ra = sum(rest.get(o, 0.0) for o in g["members"])
        add("inplace", "info", f"{parts} print in place, joined ({jn}): {dmin:.2f} mm clearance, no overlap"
            + (f"; {ra:.0f} mm² rest on the other part across the clearance (no support)" if ra > 0.5 else ""), g["keyOcc"])
    return out


# ------------------------------------------------------------------ 3MF

def write_3mf(path, objects, bed):
    """objects: [(name, V [n,3] in print coords centred on the bed, T)] -> 3MF with one object per body on the
    slicer bed (0..W, 0..D)."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    off = np.array([bed[0] / 2, bed[1] / 2, 0.0])
    parts = ['<?xml version="1.0" encoding="UTF-8"?>\n<model unit="millimeter" xml:lang="en-US" '
             'xmlns="http://schemas.microsoft.com/3dmanufacturing/core/2015/02">\n'
             ' <metadata name="Application">CompuCAD</metadata>\n <resources>\n']
    for k, (name, V, T) in enumerate(objects, 1):
        nm = (name or f"Body {k}").replace("&", "&amp;").replace('"', "&quot;").replace("<", "&lt;")
        parts.append(f'  <object id="{k}" type="model" name="{nm}">\n   <mesh>\n    <vertices>\n')
        Vb = V + off
        parts.append(('     <vertex x="%.5f" y="%.5f" z="%.5f"/>\n' * len(Vb)) % tuple(np.asarray(Vb, float).ravel().tolist()))
        parts.append("    </vertices>\n    <triangles>\n")
        parts.append(('     <triangle v1="%d" v2="%d" v3="%d"/>\n' * len(T)) % tuple(np.asarray(T).ravel().tolist()))
        parts.append("    </triangles>\n   </mesh>\n  </object>\n")
    parts.append(" </resources>\n <build>\n")
    parts.append("".join(f'  <item objectid="{k}"/>\n' for k in range(1, len(objects) + 1)))
    parts.append(" </build>\n</model>\n")
    ct = ('<?xml version="1.0" encoding="UTF-8"?>\n<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
          '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
          '<Default Extension="model" ContentType="application/vnd.ms-package.3dmanufacturing-3dmodel+xml"/></Types>')
    rels = ('<?xml version="1.0" encoding="UTF-8"?>\n<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Target="/3D/3dmodel.model" Id="rel0" '
            'Type="http://schemas.microsoft.com/3dmanufacturing/2013/01/3dmodel"/></Relationships>')
    tmp = path.with_suffix(".tmp")
    with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED, compresslevel=1) as z:   # fast deflate (same content)
        z.writestr("[Content_Types].xml", ct)
        z.writestr("_rels/.rels", rels)
        z.writestr("3D/3dmodel.model", "".join(parts))
    os.replace(tmp, path)
    return str(path)


def print_3mf(project, state, path, bodies=None, tol=0.01, ang=0.1):
    """Write the print layout (oriented, packed bodies) as a multi-object 3MF. Returns (path, layout)."""
    sel = print_occurrences(project, state, bodies)
    if not sel:
        raise ValueError("No visible bodies to print")
    meshes = {}
    for o in sel:
        if o["body"] not in meshes:
            meshes[o["body"]] = body_mesh(o["shape"], tol, ang)
    from . import fins
    fp = fins.plan(project, state)
    lay = layout(project, state, meshes, fp)
    at = fins.placed(fp, lay)
    extra = {fp["items"][k]["anchor"]: (fp["items"][k]["V"] + t, fp["items"][k]["F"]) for k, t in at.items()}
    objs = []
    for o in sel:
        if o["id"] not in lay["bodies"]:
            continue
        M = np.array(lay["bodies"][o["id"]]["m"]).reshape(4, 4)
        V, T = meshes[o["body"]]
        V = V @ M[:3, :3].T + M[:3, 3]
        if o["id"] in extra:      # the fins are part of the object, so they can't be moved apart
            Vf, Tf = extra[o["id"]]
            V, T = np.vstack([V, Vf]), np.vstack([T, Tf + len(V)])
        objs.append((o["name"], V, T))
    return write_3mf(path, objs, lay["bed"]), lay


# ------------------------------------------------------------------ slicers

SLICERS = [
    # key, label, windows globs, mac app names, linux executables
    ("bambu", "Bambu Studio", [r"C:\Program Files\Bambu Studio\bambu-studio.exe"], ["BambuStudio", "Bambu Studio"], ["bambu-studio"]),
    ("orca", "OrcaSlicer", [r"C:\Program Files\OrcaSlicer\orca-slicer.exe", r"C:\Program Files\OrcaSlicer\OrcaSlicer.exe"],
     ["OrcaSlicer"], ["orca-slicer", "OrcaSlicer"]),
    ("creality", "Creality Print", [r"C:\Program Files\Creality\Creality Print*\CrealityPrint.exe"], ["Creality Print", "CrealityPrint"],
     ["CrealityPrint"]),
    ("prusa", "PrusaSlicer", [r"C:\Program Files\Prusa3D\PrusaSlicer\prusa-slicer.exe"], ["PrusaSlicer", "Original Prusa Drivers/PrusaSlicer"],
     ["prusa-slicer"]),
    ("cura", "UltiMaker Cura", [r"C:\Program Files\UltiMaker Cura*\UltiMaker-Cura.exe", r"C:\Program Files\Ultimaker Cura*\Cura.exe"],
     ["UltiMaker Cura", "Ultimaker Cura"], ["cura", "UltiMaker-Cura"]),
]


def find_slicers():
    """Installed slicers: [{key, label, path}] (newest install first when several versions match)."""
    out = []
    system = platform.system()
    local = os.environ.get("LOCALAPPDATA", "")
    for key, label, wins, macs, linux in SLICERS:
        path = None
        if system == "Windows":
            pats = list(wins) + [p.replace(r"C:\Program Files", local + r"\Programs") for p in wins if local]
            for pat in pats:
                hits = sorted(glob.glob(pat), reverse=True)
                if hits:
                    path = hits[0]
                    break
        elif system == "Darwin":
            for app in macs:
                for root in ("/Applications", os.path.expanduser("~/Applications")):
                    p = os.path.join(root, app + ".app")
                    if os.path.isdir(p):
                        path = p
                        break
                if path:
                    break
        else:
            for exe in linux:
                p = shutil.which(exe)
                if p:
                    path = p
                    break
        if path:
            out.append({"key": key, "label": label, "path": path})
    return out


def pick_slicer(pr):
    found = find_slicers()
    want = pr.get("slicer") or "auto"
    if want == "custom" and pr.get("slicerPath"):
        return {"key": "custom", "label": Path(pr["slicerPath"]).stem, "path": pr["slicerPath"]}
    for s in found:
        if s["key"] == want:
            return s
    return found[0] if found else None


def launch(slicer, file):
    """Open the file in the slicer (detached)."""
    path = slicer["path"]
    if platform.system() == "Darwin":
        cmd = ["open", "-a", path, file] if path.endswith(".app") else [path, file]
    else:
        cmd = [path, file]
    kw = {"stdin": subprocess.DEVNULL, "stdout": subprocess.DEVNULL, "stderr": subprocess.DEVNULL, "close_fds": True}
    if os.name == "nt":
        kw["creationflags"] = 0x00000008 | 0x00000200  # DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP
        kw["cwd"] = str(Path(path).parent)
    else:
        kw["start_new_session"] = True
    subprocess.Popen(cmd, **kw)
    return cmd
