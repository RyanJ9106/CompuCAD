"""Body statistics, materials and interference analysis."""
from __future__ import annotations

import cadquery as cq

from .ops import _bbox_overlap, _is_valid, _solid_volume
from .state import _solids

MATERIALS = {"PLA": 1.24, "PETG": 1.27, "ABS": 1.04, "ASA": 1.07, "TPU": 1.21, "Nylon": 1.14,
             "PC": 1.20, "Resin": 1.15, "Aluminium": 2.70, "Steel": 7.85}


def body_stats(shape, density=1.24):
    bb = shape.BoundingBox()
    vol = _solid_volume(shape)   # memoised (the checked booleans measured it already)
    try:
        area = shape.Area()
    except Exception:  # noqa: BLE001
        area = 0
    return {
        "volume": vol, "area": area, "mass": vol / 1000.0 * density,
        "bbox": [bb.xmin, bb.ymin, bb.zmin, bb.xmax, bb.ymax, bb.zmax],
        "size": [bb.xlen, bb.ylen, bb.zlen],
        "solids": len(_solids(shape)),
        "valid": _is_valid(shape),   # memoised BRepCheck (the validity gate checked it already)
        "com": _com(shape),
    }


def _com(shape):
    try:
        c = cq.Shape.centerOfMass(shape)
        return [c.x, c.y, c.z]
    except Exception:  # noqa: BLE001
        return None


def interference(state, placed=None):
    """Pairwise overlapping volume between bodies. `placed` = [(body, shape)] with component placements applied
    (Stage 5.0, service.placed_bodies); default: the bodies as modelled."""
    out = []
    bs = [b for b, _s in placed] if placed is not None else state.bodies
    shp = [s for _b, s in placed] if placed is not None else [b["shape"] for b in bs]
    for i in range(len(bs)):
        for j in range(i + 1, len(bs)):
            a, b = bs[i], bs[j]
            if not _bbox_overlap(shp[i], shp[j]):
                continue
            try:
                inter = shp[i].intersect(shp[j])
                v = inter.Volume() if _solids(inter) else 0.0
            except Exception:  # noqa: BLE001
                v = -1
            if v > 1e-6 or v < 0:
                bb = inter.BoundingBox() if v > 0 else None
                out.append({"a": a["id"], "b": b["id"], "volume": v,
                            "center": [bb.center.x, bb.center.y, bb.center.z] if bb else None})
    return out
