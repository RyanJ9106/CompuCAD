"""Sketch feature: re-project linked geometry, solve constraints and detect profiles."""
from __future__ import annotations

from ..sketchgeo import compute_regions
from ..solver import solve_sketch
from ..core.refs import _sketch_plane_from_feature
from .sketch_link import relink


def f_sketch(state, ctx, f):
    plane = _sketch_plane_from_feature(state, ctx, f)
    # Stage 4D: linked projected / intersect entities follow the model (moved, fixed points; see sketch_link.py)
    f, linked = relink(state, ctx, f, plane)
    solved = solve_sketch(f, ctx.values)
    sk_data = {"points": solved["points"], "entities": solved["entities"]}
    regions = compute_regions(sk_data, plane) if solved.get("points") is not None else []
    state.sketches[f["id"]] = {"plane": plane, "solved": solved, "regions": regions, "data": sk_data, "linked": linked}
    if not solved["ok"]:
        state.warnings.append(solved.get("error") or "Sketch solve failed")


HANDLERS = {"sketch": f_sketch}
