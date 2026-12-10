"""3D-printing workflow: print orientation, bed layout, printability check, multi-object 3MF and slicer hand-off.

The model is never changed: each body's print orientation is a rotation stored in the project's `print` block
(`print.bodies[id].rot` = 3x3 row-major, model -> print), applied only here and in the viewer's print view.

    "print": {"printer": {"name", "bed": [W, D, H], "nozzle", "layer", "overhang", "minWall", "slicer", "slicerPath"},
              "bodies": {"<id>": {"rot": [9 numbers]}}, "spacing": 6}

Coordinates: the layout is centred on the bed (viewer convention, bed drawn from -W/2..W/2); the 3MF moves it to
0..W / 0..D (slicer bed coordinates).
"""
from __future__ import annotations

import glob
import math
import os
import platform
import shutil
import subprocess
import zipfile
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
    verts, tris = shape.tessellate(tol, ang)
    V = np.array([[v.x, v.y, v.z] for v in verts], dtype=float).reshape(-1, 3)
    T = np.array(tris, dtype=np.int64).reshape(-1, 3)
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


def orient_metrics(V, T, R, pr, planar=None):
    """Support / overhang / contact metrics of the mesh turned by R."""
    P = V @ R.T
    c, n, area = tri_data(P, T)
    z0 = P[:, 2].min()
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


def auto_orient(shape, pr):
    """Best print rotation for a body: few supports, a stable flat base, fits the bed. Returns (R, metrics)."""
    V, T, P = body_mesh(shape, planar=True)
    cands = []
    # planar faces facing down -> on the bed (largest first)
    faces = []
    for f in shape.Faces():
        if f.geomType() != "PLANE":
            continue
        try:
            nrm = f.normalAt()
        except Exception:  # noqa: BLE001
            continue
        faces.append((f.Area(), (nrm.x, nrm.y, nrm.z)))
    faces.sort(key=lambda x: -x[0])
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
    best = None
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
        if best is None or cost < best[0]:
            best = (cost, R, m)
    return best[1], best[2]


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


def layout(project, state, meshes=None):
    """Per occurrence: 4x4 model->print matrix (row-major), print size, bed fit. Parts are packed in rows on the bed.
    `print.groupBy == "component"`: parts of one component sit together (each component starts a new row)."""
    pr = printer_of(project)
    bed = pr["bed"]
    pcfg = project.get("print") or {}
    gap = float(pcfg.get("spacing") or 6)
    group = pcfg.get("groupBy") == "component"
    corder = {c: i for i, c in enumerate(assembly.components_of(project))}
    items = []
    mcache = {}
    for o in print_occurrences(project, state):
        bid = o["body"]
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
    # shelf packing per plate: deepest first, rows along X; a body that doesn't fit the rest of a plate starts the
    # next plate (plates sit side by side along +X, PLATE_GAP apart; plate 0 is the bed at the origin)
    order = sorted(items, key=lambda it: (it["g"], -it["size"][1], -it["size"][0]))
    plates = []          # each: {"items": [...], "x", "y", "row_d", "w", "d"}

    def new_plate():
        plates.append({"items": [], "x": 0.0, "y": 0.0, "row_d": 0.0, "w": 0.0, "d": 0.0, "g": None})
        return plates[-1]

    for it in order:
        w, d = it["size"][0], it["size"][1]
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
            out[it["id"]] = {"m": [float(v) for v in M.reshape(-1)], "size": size, "fits": _fits(size, bed),
                             "rot": clean_rot(R), "plate": k}
            if group:
                out[it["id"]]["component"] = it["cid"]
    return {"bodies": out, "bed": bed, "printer": pr, "plates": max(1, len(plates)), "plateGap": PLATE_GAP,
            "packFits": len(plates) <= 1}


def _apply(M, p):
    M = np.asarray(M, float).reshape(4, 4)
    return (M[:3, :3] @ np.asarray(p, float) + M[:3, 3]).tolist()


# ------------------------------------------------------------------ printability check

def _thin_walls(shape, R, pr, limit_faces=400):
    """Faces whose wall (ray inward along -normal to the next surface) is thinner than minWall."""
    from OCP.gp import gp_Dir, gp_Lin, gp_Pnt
    from OCP.IntCurvesFace import IntCurvesFace_ShapeIntersector
    si = IntCurvesFace_ShapeIntersector()
    si.Load(shape.wrapped, 1e-6)
    lim = pr["minWall"]
    found = []
    faces = shape.Faces()[:limit_faces]
    for fi, f in enumerate(faces):
        try:
            vs, ts = f.tessellate(0.1, 0.3)
        except Exception:  # noqa: BLE001
            continue
        if not ts:
            continue
        V = np.array([[v.x, v.y, v.z] for v in vs])
        T = np.array(ts).reshape(-1, 3)
        c, n, area = tri_data(V, T)
        good = area > 1e-4
        c, n, area = c[good], n[good], area[good]
        if not len(c):
            continue
        k = min(len(c), 24)
        pick = np.argsort(-area)[:k]
        best = None
        for i in pick:
            try:
                from cadquery import Vector
                nv = f.normalAt(Vector(*c[i]))
                d = -np.array([nv.x, nv.y, nv.z])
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


def check(project, state, bodies=None):
    """Printability issues of the bodies in their print orientation. Each issue: {body, name, kind, severity, message,
    p (model coords), pp (print coords)}."""
    pr = printer_of(project)
    meshes = {}
    for b in _bodies(project, state, bodies):
        meshes[b["id"]] = body_mesh(b["shape"], planar=True)
    lay = layout(project, state, meshes)
    issues, summary = [], {}
    app = project.get("bodies", {})
    for b in _bodies(project, state, bodies):
        bid = b["id"]
        if bid not in lay["bodies"]:
            continue
        name = app.get(bid, {}).get("name", b.get("name", bid))
        M = lay["bodies"][bid]["m"]
        R = rot_of(project, b.get("origId") or bid)   # 5C: instances share the original's rotation
        V, T, Pl = meshes[bid]
        m = orient_metrics(V, T, R, pr, Pl)
        bi = []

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
        c, n, area = tri_data(P, T)
        z0 = P[:, 2].min()
        on_bed, over = _down(c, n, z0, pr, Pl)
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
                             "pts": list(c[tri])})
            regs.sort(key=lambda r: -r["a"])
            shown = 0
            for r in regs:
                if r["a"] < 2.0 or shown >= 6:
                    continue
                shown += 1
                ext = np.ptp(np.array(r["pts"])[:, :2], axis=0)
                span = float(min(ext)) if len(r["pts"]) > 2 else 0.0
                if r["flat"] > 0.9 * r["a"] and span <= 15:
                    add("bridge", "info", f"Flat ceiling about {max(span, 1):.0f} mm across: prints as a bridge (no support "
                        "needed on most printers)", r["c"] / r["a"])
                else:
                    add("overhang", "warning", f"Overhang of {r['a']:.0f} mm² steeper than {pr['overhang']:g}° needs support",
                        r["c"] / r["a"])
            if not shown:
                add("overhang", "info", f"Small overhangs ({m['overhang']:.0f} mm²) - usually printable without support",
                    regs[0]["c"] / regs[0]["a"])
        # first layer
        if m["contact"] < 1.0:
            add("contact", "error", "Nothing sits flat on the bed (curved / pointed bottom): lay a flat face down or add a flat base",
                ctr)
        else:
            ratio = m["height"] / math.sqrt(m["contact"])
            if m["contact"] < 30 or ratio > 6:
                add("contact", "warning", f"Small first layer ({m['contact']:.0f} mm² for a {m['height']:.0f} mm tall part): "
                    "use a brim, or lay the part down", ctr)
        thin = sorted(_thin_walls(b["shape"], R, pr), key=lambda t: t["t"])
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
    if bodies is None and lay["plates"] > 1:
        issues.append({"body": None, "name": "", "kind": "plate", "severity": "info", "p": [0, 0, 0], "pp": [0, 0, 0],
                       "message": f"The bodies need {lay['plates']} plates: they are laid out side by side "
                                  "(the slicer gets them all; arrange per plate there)"})
    order = {"error": 0, "warning": 1, "info": 2}
    issues.sort(key=lambda i: order.get(i["severity"], 3))
    return {"issues": issues, "bodies": summary, "layout": lay, "printer": pr}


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
        parts.append("".join(f'     <vertex x="{x:.5f}" y="{y:.5f}" z="{z:.5f}"/>\n' for x, y, z in Vb))
        parts.append("    </vertices>\n    <triangles>\n")
        parts.append("".join(f'     <triangle v1="{a}" v2="{b}" v3="{c}"/>\n' for a, b, c in T))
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
    with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as z:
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
    lay = layout(project, state, meshes)
    objs = []
    for o in sel:
        if o["id"] not in lay["bodies"]:
            continue
        M = np.array(lay["bodies"][o["id"]]["m"]).reshape(4, 4)
        V, T = meshes[o["body"]]
        objs.append((o["name"], V @ M[:3, :3].T + M[:3, 3], T))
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
