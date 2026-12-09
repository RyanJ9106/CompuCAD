"""Script, import, text and remove body."""
from __future__ import annotations

import math
import os
import sys

import cadquery as cq
import numpy as np

from ..core.ops import _fuse_all, apply_operation
from ..core.refs import resolve_plane
from ..core.state import FeatureError, _solids


def f_remove(state, ctx, f):
    for bid in f.get("bodies", []):
        state.bodies.remove(state.body(bid))


def f_script(state, ctx, f):
    """Run CadQuery code. The code sees: cq, math, np, P (parameter values),
    bodies (name/id -> cq.Shape), sketches, plane(name). It must set `result`
    to a cq.Workplane, cq.Shape or list of shapes."""
    pv = {k: (int(v) if float(v).is_integer() else v) for k, v in ctx.values.items()}
    env = {
        "cq": cq, "math": math, "np": np, "P": pv, "params": pv,
        "bodies": {**{b["id"]: b["shape"] for b in state.bodies}, **{b["name"]: b["shape"] for b in state.bodies}},
        "result": None,
    }
    exec(compile(f.get("code", ""), f"<script {f['id']}>", "exec"), env)  # noqa: S102 - local user code
    res = env.get("result")
    if res is None:
        raise FeatureError("Script did not set `result`")
    if isinstance(res, cq.Workplane):
        vals = [v for v in res.vals() if isinstance(v, cq.Shape)]
        res = cq.Compound.makeCompound(vals) if len(vals) != 1 else vals[0]
    elif isinstance(res, (list, tuple)):
        res = cq.Compound.makeCompound(list(res))
    op = f.get("operation", "new")
    state.tools[f["id"]] = {"shape": res, "op": op, "targets": f.get("targets")}
    apply_operation(state, res, op, f.get("targets"), f["id"])


def f_import(state, ctx, f):
    """Import a STEP/BREP file as body/bodies. path is relative to the project root."""
    from pathlib import Path
    root = Path(__file__).resolve().parents[2]  # repo root (cad/features/misc.py)
    p = Path(f["file"])
    if not p.is_absolute():
        p = root / p
    if not p.exists():
        raise FeatureError(f"File not found: {p}")
    if p.suffix.lower() in (".step", ".stp"):
        shape = cq.importers.importStep(str(p)).val()
    elif p.suffix.lower() == ".brep":
        shape = cq.Shape.importBrep(str(p))
    else:
        raise FeatureError("Only STEP/BREP import is supported")
    sc = ctx.ev(f.get("scale"), 1)
    if sc != 1:
        shape = shape.scale(sc)
    if f.get("translate"):
        shape = shape.translate(ctx.vec(f["translate"]))
    op = f.get("operation", "new")
    state.tools[f["id"]] = {"shape": shape, "op": op, "targets": f.get("targets")}
    apply_operation(state, shape, op, f.get("targets"), f["id"])


_MAC_FONT_DIRS = ("~/Library/Fonts", "/Library/Fonts", "/System/Library/Fonts/Supplemental", "/System/Library/Fonts")


def _mac_font_path(font: str, style: str) -> str | None:
    """macOS: the font file for `font` in `style`, so text looks the same as on Windows.

    OCCT's font manager does not scan /System/Library/Fonts/Supplemental (where Arial lives on macOS) and would silently
    fall back to another font. Elsewhere returns None and OCCT's own lookup is used."""
    if sys.platform != "darwin":
        return None
    suffix = {"bold": [" Bold", "-Bold", "bd"], "italic": [" Italic", "-Italic", "i"]}.get(style, [""])
    names = [font + s for s in suffix] + ([font] if style != "regular" else [])
    for d in _MAC_FONT_DIRS:
        d = os.path.expanduser(d)
        for n in names:
            for ext in (".ttf", ".otf", ".ttc"):
                p = os.path.join(d, n + ext)
                if os.path.isfile(p):
                    return p
    return None


def f_text(state, ctx, f):
    """Embossed / engraved text on a plane or face. position is [u, v] in the plane."""
    pl = resolve_plane(state, ctx, f.get("plane", "XY"))
    txt = str(f.get("text", "Text"))
    if not txt.strip():
        raise FeatureError("Text is empty")
    size = ctx.ev(f.get("size"), 8)
    depth = ctx.ev(f.get("depth"), 1)
    op = f.get("operation", "join")
    u, v = (ctx.ev(c) for c in f.get("position", [0, 0]))
    ang = math.radians(ctx.ev(f.get("angle"), 0))
    xd = pl.xDir * math.cos(ang) + pl.yDir * math.sin(ang)
    org = pl.to3d(u, v)
    dist = -depth if op == "cut" else depth
    if f.get("flip"):
        dist = -dist
    cpl = cq.Plane(org, cq.Vector(*xd), cq.Vector(*pl.normal))
    style = "bold" if f.get("bold") else ("italic" if f.get("italic") else "regular")
    kw = {"font": f.get("font") or "Arial", "kind": style,
          "halign": f.get("halign", "center"), "valign": f.get("valign", "center")}
    fp = _mac_font_path(kw["font"], style)
    if fp:
        kw["fontPath"] = fp
    try:
        wp = cq.Workplane(cpl).text(txt, size, dist, combine=False, **kw)
    except Exception as exc:  # noqa: BLE001
        raise FeatureError(f"Text failed: {exc}") from exc
    vals = [v_ for v_ in wp.vals() if isinstance(v_, cq.Shape)]
    tool = _fuse_all([s for v_ in vals for s in _solids(v_)])
    if tool is None:
        raise FeatureError("Text produced no geometry (font missing?)")
    state.tools[f["id"]] = {"shape": tool, "op": op, "targets": f.get("targets")}
    apply_operation(state, tool, op, f.get("targets"), f["id"])


HANDLERS = {"remove": f_remove, "script": f_script, "import": f_import, "text": f_text}
