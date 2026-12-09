"""Box, cylinder, sphere, cone, torus."""
from __future__ import annotations

import cadquery as cq

from ..core import naming
from ..core.ops import apply_operation
from ..core.state import FeatureError


def f_primitive(state, ctx, f):
    t = f["type"]
    pos = ctx.vec(f.get("position"), (0, 0, 0))
    d = ctx.vec(f.get("direction"), (0, 0, 1)).normalized()
    if t == "box":
        sx, sy, sz = (ctx.ev(v) for v in f.get("size", [10, 10, 10]))
        if f.get("centered", True):
            solid = cq.Solid.makeBox(sx, sy, sz, pos - cq.Vector(sx / 2, sy / 2, 0))
        else:
            solid = cq.Solid.makeBox(sx, sy, sz, pos)
    elif t == "cylinder":
        r = ctx.ev(f.get("diameter")) / 2 if f.get("diameter") not in (None, "") else ctx.ev(f.get("radius"), 5)
        solid = cq.Solid.makeCylinder(r, ctx.ev(f.get("height"), 10), pos, d)
    elif t == "sphere":
        r = ctx.ev(f.get("diameter")) / 2 if f.get("diameter") not in (None, "") else ctx.ev(f.get("radius"), 5)
        solid = cq.Solid.makeSphere(r, pos, angleDegrees1=-90, angleDegrees2=90)
    elif t == "cone":
        solid = cq.Solid.makeCone(ctx.ev(f.get("radius1"), 5), ctx.ev(f.get("radius2"), 0),
                                  ctx.ev(f.get("height"), 10), pos, d)
    elif t == "torus":
        solid = cq.Solid.makeTorus(ctx.ev(f.get("radius1"), 10), ctx.ev(f.get("radius2"), 2), pos, d)
    else:
        raise FeatureError(f"Unknown primitive {t}")
    if naming.ENABLED:
        naming.register(solid, naming.primitive_tags(solid, f["id"], t, (d.x, d.y, d.z)))
    state.tools[f["id"]] = {"shape": solid, "op": f.get("operation", "new"), "targets": f.get("targets")}
    apply_operation(state, solid, f.get("operation", "new"), f.get("targets"), f["id"])


HANDLERS = {"box": f_primitive, "cylinder": f_primitive, "sphere": f_primitive, "cone": f_primitive, "torus": f_primitive}
