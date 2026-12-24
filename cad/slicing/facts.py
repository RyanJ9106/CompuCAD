"""What the rules need to know about each printed part, measured in its print orientation.

`of(project, state)` -> {"parts": [part ...], "gaps": {group id: smallest clearance between its parts, mm}}. A part is one
occurrence on the plates (instances included). The overhang regions, thin walls, first layer contact and clearances come from the
printability check (`printing.check_facts`, shared with the PRINT tab); this module adds one pass over the display mesh of
each face. Everything is kept with that check, so a changed print setting costs nothing here. Lengths mm, areas mm2.
The fins of a part (`fins`) are listed beside it: everything else here is measured on the part alone, so a thin fin never counts as a thin
wall or a small first layer.
"""
from __future__ import annotations

import math

import numpy as np

SHALLOW = (3.0, 25.0)     # deg from horizontal: slopes on which the layer steps are wide enough to see


def of(project, state) -> dict:
    from .. import printing
    res, facts = printing.check_facts(project, state)
    if "slicing" not in facts:
        facts["slicing"] = _parts(project, state, res, facts, printing)
        from .. import fins
        pl = fins.plan(project, state)
        for p in facts["slicing"]["parts"] if pl else ():
            p["fins"] = pl["bodies"].get(p["id"])       # break-away fins of the part (cad/fins.py), absent when they are off
    return facts["slicing"]


def _parts(project, state, res, facts, printing):
    lay = res["layout"]
    bodies = {b["id"]: b for b in state.bodies}
    feats = {str(f.get("id")): f for f in project.get("features") or [] if isinstance(f, dict)}
    out = []
    for o in printing.print_occurrences(project, state):
        if o["id"] not in lay["bodies"]:
            continue
        L, own = lay["bodies"][o["id"]], facts["bodies"].get(o["id"])
        b = bodies.get(o["body"]) or bodies.get(o["id"])
        if own is None or b is None:
            continue
        shape, m = o["shape"], own["metrics"]
        vol, area = float(shape.Volume()), float(shape.Area())
        p = {"id": o["id"], "body": o["body"], "name": o["name"], "group": L.get("inPlace"), "size": list(L["size"]), "fits": L["fits"],
             "height": m["height"], "contact": m["contact"], "volume": vol, "area": area, "thickness": 2 * vol / max(area, 1e-9),
             "thin": [t for t in own["thin"]], "regions": [dict(r) for r in own["regions"]]}
        p.update(_scan(shape, np.asarray(L["m"], float).reshape(4, 4), p["regions"]))
        p.update(_features(b, feats, project))
        out.append(p)
    gaps = {}
    for gid, rows in facts["gaps"].items():
        d = [r[2] for r in rows if r[2] == r[2]]
        if d:
            gaps[gid] = min(d)
    return {"parts": out, "gaps": gaps}


def _scan(shape, M, regions):
    """One pass over the faces (display mesh, print coordinates):
    `shallow` area of gently sloping upward faces, `relief` {step height: length} of low upright faces (engraving, text, small steps),
    `top` area of the largest flat face at the very top, `round` the outside is one upright cylinder, `base_width` narrow side of
    the area that touches the bed. Marks overhang regions that are the roof of a small lying hole with `hole` = its diameter."""
    from OCP.BRepAdaptor import BRepAdaptor_Surface
    from ..tessellate import face_triangles
    from ..printing import tri_data
    R, t = M[:3, :3], M[:3, 3]
    rows = []
    for f in shape.Faces():
        ft = face_triangles(f.wrapped)
        if ft is None or not len(ft[1]):
            continue
        P = ft[0] @ R.T + t
        c, n, a = tri_data(P, ft[1])
        rows.append((f, P, c, n, a))
    if not rows:
        return {"shallow": 0.0, "relief": [], "top": 0.0, "round": 0.0, "base_width": 0.0}
    lo, hi = np.min([r[1].min(0) for r in rows], 0), np.max([r[1].max(0) for r in rows], 0)
    flat, steep = math.cos(math.radians(SHALLOW[0])), math.cos(math.radians(SHALLOW[1]))
    shallow, relief, top, base = 0.0, {}, 0.0, []
    H = float(hi[2] - lo[2])
    cyl = {}
    for f, P, c, n, a in rows:
        kind = f.geomType()
        nz = n[:, 2]
        up = (nz < flat) & (nz > steep)
        if up.any():
            shallow += float(a[up].sum())
        z0, z1 = float(P[:, 2].min()), float(P[:, 2].max())
        A = float(a.sum())
        if kind == "PLANE" and nz[0] > 0.9999 and z1 > hi[2] - 0.01:
            top = max(top, A)
        if kind == "PLANE" and nz[0] < -0.9999 and z0 < lo[2] + 0.05:
            base.append(P[:, :2])
        h = z1 - z0
        if 0.05 < h < 1.0 and z0 > lo[2] + 0.05 and float(np.abs(nz).max()) < 0.1:
            k = round(h, 2)
            relief[k] = relief.get(k, 0.0) + A / h
        if kind == "CYLINDER":
            cy = BRepAdaptor_Surface(f.wrapped).Cylinder()
            d = R @ np.array(cy.Axis().Direction().Coord())
            q = R @ np.array(cy.Axis().Location().Coord()) + t
            rad = cy.Radius()
            i = int(np.argmax(a))
            out = c[i] - q
            out = out - d * float(out @ d)
            hole = float(out @ n[i]) < 0
            if hole and abs(d[2]) < 0.3:
                for r in regions:
                    v = np.asarray(r["c"]) - q
                    dist = float(np.linalg.norm(v - d * float(v @ d)))
                    if abs(dist - rad) < 0.15 * rad + 0.1 and r["span"] <= 2 * rad and lo_hi(r["c"], P, 0.2):
                        r["hole"] = 2 * rad
            elif not hole and abs(d[2]) > 0.999 and 2 * rad > 0.97 * max(hi[0] - lo[0], hi[1] - lo[1]):
                k = round(rad, 2)
                cyl[k] = cyl.get(k, 0.0) + A
    rnd = max(((2 * r) for r, A in cyl.items() if A > 0.6 * 2 * math.pi * r * H), default=0.0)
    width = 0.0
    if base:
        B = np.vstack(base)
        width = float(min(B.max(0) - B.min(0)))
    return {"shallow": shallow, "relief": sorted(relief.items()), "top": top, "round": rnd, "base_width": width}


def lo_hi(p, P, tol):
    """The point p lies in the box of the points P (grown by tol)."""
    p = np.asarray(p)
    return bool(np.all(p >= P.min(0) - tol) and np.all(p <= P.max(0) + tol))


def _features(b, feats, project):
    """What the names of the body's faces tell about how it was made: `insert` = heat-set insert holes, `thread` = finest pitch (mm) of
    the threads modelled into it (0 = none)."""
    from ..core import naming
    try:
        ids = {naming.root(t) for tags in naming.body_tags(b) or [] for t in tags}
    except Exception:  # noqa: BLE001
        ids = set()
    insert, pitch = False, 0.0
    for fid in ids:
        f = feats.get(fid)
        if not f:
            continue
        gid = f.get("preset")
        if gid and ((project.get("presets") or {}).get(gid) or {}).get("preset") == "insert_boss":
            insert = True
        if f.get("type") == "hole" and isinstance(f.get("standard"), dict) and f["standard"].get("fit") == "insert" \
                and f.get("tapType") in (None, "", "clearance"):
            insert = True
        P = _pitch(f, project)
        if P:
            pitch = min(pitch, P) if pitch else P
    return {"insert": insert, "thread": pitch}


def _pitch(f, project):
    """Pitch of a thread that is really cut (cosmetic threads have no geometry); None when there is none / unknown."""
    from ..data.iso_metric import ISO_METRIC, designation_pitch, normalize_size
    if f.get("type") == "thread" and f.get("modeled", True) not in (False, "false", 0):
        size, own = f.get("size"), f.get("pitch")
    elif f.get("type") == "hole" and f.get("tapType") == "tapped" and f.get("threadModeled", True) not in (False, "false", 0):
        size, own = f.get("threadSize"), None
    else:
        return None
    if own not in (None, ""):
        try:
            from ..params import evaluate
            from ..printing import param_values
            return float(evaluate(own, param_values(project)))
        except Exception:  # noqa: BLE001
            return None
    key = normalize_size(size)
    return designation_pitch(size) or (ISO_METRIC[key]["P"] if key else None)
