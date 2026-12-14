"""Drawing export: the sheet render list (sheet.frame_items + view lines) -> PDF / DXF / SVG / PNG.

The browser draws the same items, so the export matches the screen. Line types follow ISO 128 (line group 0.5):
visible 0.5 continuous, hidden 0.25 dashed, tangent 0.18 continuous, cosmetic thread 0.25 continuous, centre 0.18
long-dash-dot. PDF is vector at true scale (page = sheet size, 1 sheet mm = 1 mm on paper, TrueType font embedded).
DXF: layers VISIBLE / HIDDEN / CENTER / DIM / TEXT / BORDER, lines / circles / arcs as real entities, units mm,
sheet at 1:1 paper size (`scale="paper"`) or everything divided by the base view's scale (`scale="model"`).
"""
from __future__ import annotations

import io
import math

# class -> (width mm, dash, layer)
STYLES = {"visible": (0.5, None, "VISIBLE"), "hidden": (0.25, "hidden", "HIDDEN"), "tangent": (0.18, None, "VISIBLE"),
          "thread": (0.25, None, "VISIBLE")}
DASHES = {"hidden": (3.0, 1.0), "center": (8.0, 1.0, 1.0, 1.0)}   # mm on / off pattern
LAYERS = {"VISIBLE": (7, 50, "CONTINUOUS"), "HIDDEN": (7, 25, "HIDDEN_ISO"), "CENTER": (7, 18, "CENTER_ISO"),
          "DIM": (7, 25, "CONTINUOUS"), "TEXT": (7, 25, "CONTINUOUS"), "BORDER": (7, 35, "CONTINUOUS")}
FONT = ["Arial", "Helvetica", "Liberation Sans", "DejaVu Sans"]
CAP = 0.716   # cap height / em of the sans fonts above


def render_list(frame, views):
    """Every item to draw: frame items + one item per view line (`cls` = visible / hidden / tangent / thread)."""
    items = list(frame["items"])
    for vid, res in views.items():
        if not res or res.get("error") and not res.get("visible"):
            continue
        for cls in ("thread", "tangent", "hidden", "visible"):
            w, dash, layer = STYLES[cls]
            for ln in res.get(cls) or []:
                it = {"t": "geo", "p": ln["p"], "g": ln.get("g"), "w": w, "layer": layer, "cls": cls, "view": vid}
                if dash:
                    it["dash"] = dash
                items.append(it)
        if res.get("caption"):
            items.append(res["caption"])
    return items


# --------------------------------------------------------------------------- matplotlib (PDF / PNG)
def _figure(items, w, h):
    from matplotlib.collections import LineCollection
    from matplotlib.figure import Figure
    from matplotlib.patches import Arc, Circle
    pt = 72.0 / 25.4
    fig = Figure(figsize=(w / 25.4, h / 25.4))
    ax = fig.add_axes([0, 0, 1, 1])
    ax.set_xlim(0, w)
    ax.set_ylim(0, h)
    ax.set_aspect("equal")
    ax.axis("off")
    groups = {}
    for it in items:
        t = it["t"]
        lw = it.get("w", 0.25) * pt
        dash = it.get("dash")
        ls = (0, tuple(x * pt for x in DASHES[dash])) if dash else "solid"
        g = it.get("g") if t == "geo" else None
        if t == "circle" or (g and g["t"] == "circle"):
            c, r = (it["c"], it["r"]) if t == "circle" else (g["c"], g["r"])
            ax.add_patch(Circle(c, r, fill=False, lw=lw, ls=ls, ec="black", capstyle="round"))
        elif g and g["t"] == "arc":
            ax.add_patch(Arc(g["c"], 2 * g["r"], 2 * g["r"], theta1=g["a0"], theta2=g["a1"], lw=lw, ls=ls, ec="black", capstyle="round"))
        elif t in ("line", "geo"):
            pts = list(it["p"])
            if it.get("closed"):
                pts = pts + [pts[0]]
            groups.setdefault((lw, dash), []).append(pts)
        elif t == "text":
            ha = {"start": "left", "middle": "center", "end": "right"}.get(it.get("anchor"), "left")
            ax.text(it["p"][0], it["p"][1], it["s"], fontsize=it["h"] / CAP * pt, ha=ha, va="baseline", family=_fonts(),
                    color="black")
    for (lw, dash), segs in groups.items():
        ls = (0, tuple(x * pt for x in DASHES[dash])) if dash else "solid"
        ax.add_collection(LineCollection(segs, linewidths=lw, linestyles=[ls], colors="black", capstyle="round",
                                         joinstyle="round"))
    return fig


_FONTS = None


def _fonts():
    """The FONT families matplotlib can find (no 'font not found' warnings), DejaVu Sans last."""
    global _FONTS
    if _FONTS is None:
        from matplotlib import font_manager
        have = {f.name for f in font_manager.fontManager.ttflist}
        _FONTS = [f for f in FONT if f in have] or ["DejaVu Sans"]
    return _FONTS


def _rc():
    import matplotlib
    return matplotlib.rc_context({"pdf.fonttype": 42, "lines.scale_dashes": False, "svg.fonttype": "none",
                                  "font.family": "sans-serif", "font.sans-serif": _fonts()})


def to_pdf(items, w, h, title="Drawing"):
    with _rc():
        fig = _figure(items, w, h)
        buf = io.BytesIO()
        fig.savefig(buf, format="pdf", metadata={"Title": title, "Creator": "CompuCAD"})
    return buf.getvalue()


def to_png(items, w, h, dpi=150):
    with _rc():
        fig = _figure(items, w, h)
        buf = io.BytesIO()
        fig.savefig(buf, format="png", dpi=dpi, facecolor="white")
    return buf.getvalue()


# --------------------------------------------------------------------------- SVG
def _esc(s):
    return str(s).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace('"', "&quot;")


def to_svg(items, w, h):
    Y = lambda y: round(h - y, 4)   # noqa: E731
    out = [f'<svg xmlns="http://www.w3.org/2000/svg" width="{w}mm" height="{h}mm" viewBox="0 0 {w} {h}">',
           f'<rect x="0" y="0" width="{w}" height="{h}" fill="white"/>',
           '<g fill="none" stroke="black" stroke-linecap="round" stroke-linejoin="round">']
    for it in items:
        t = it["t"]
        sw = it.get("w", 0.25)
        dash = it.get("dash")
        da = f' stroke-dasharray="{" ".join(str(x) for x in DASHES[dash])}"' if dash else ""
        g = it.get("g") if t == "geo" else None
        if t == "circle" or (g and g["t"] == "circle"):
            c, r = (it["c"], it["r"]) if t == "circle" else (g["c"], g["r"])
            out.append(f'<circle cx="{c[0]}" cy="{Y(c[1])}" r="{r}" stroke-width="{sw}"{da}/>')
        elif g and g["t"] == "arc":
            c, r = g["c"], g["r"]
            a0, a1 = math.radians(g["a0"]), math.radians(g["a1"])
            sweep = (g["a1"] - g["a0"]) % 360.0
            p0 = (c[0] + r * math.cos(a0), c[1] + r * math.sin(a0))
            p1 = (c[0] + r * math.cos(a1), c[1] + r * math.sin(a1))
            large = 1 if sweep > 180 else 0
            # y flipped: counter-clockwise on the sheet = clockwise in SVG (sweep flag 0)
            out.append(f'<path d="M {p0[0]:.4f} {Y(p0[1])} A {r} {r} 0 {large} 0 {p1[0]:.4f} {Y(p1[1])}" stroke-width="{sw}"{da}/>')
        elif t in ("line", "geo"):
            pts = " ".join(f"{p[0]},{Y(p[1])}" for p in it["p"])
            tag = "polygon" if it.get("closed") else "polyline"
            out.append(f'<{tag} points="{pts}" stroke-width="{sw}"{da}/>')
        elif t == "text":
            anchor = it.get("anchor", "start")
            out.append(f'<text x="{it["p"][0]}" y="{Y(it["p"][1])}" font-family="Arial, Helvetica, sans-serif" '
                       f'font-size="{round(it["h"] / CAP, 4)}" text-anchor="{anchor}" fill="black" stroke="none">{_esc(it["s"])}</text>')
    out.append("</g></svg>")
    return "\n".join(out).encode("utf-8")


# --------------------------------------------------------------------------- DXF
def to_dxf(items, w, h, factor=1.0):
    import ezdxf
    from ezdxf.enums import TextEntityAlignment
    doc = ezdxf.new("R2010", setup=True)
    doc.header["$INSUNITS"] = 4       # mm
    doc.header["$MEASUREMENT"] = 1
    doc.header["$LTSCALE"] = 1.0
    if "HIDDEN_ISO" not in doc.linetypes:
        doc.linetypes.add("HIDDEN_ISO", pattern=[4.0, 3.0, -1.0], description="Hidden __ __ __ (ISO 128, 0.25)")
    if "CENTER_ISO" not in doc.linetypes:
        doc.linetypes.add("CENTER_ISO", pattern=[11.0, 8.0, -1.0, 1.0, -1.0], description="Centre ____ . ____ . (ISO 128)")
    for name, (color, lw, lt) in LAYERS.items():
        if name not in doc.layers:
            doc.layers.add(name, color=color, linetype=lt, lineweight=lw)
    msp = doc.modelspace()
    F = lambda p: (p[0] * factor, p[1] * factor)   # noqa: E731
    for it in items:
        t = it["t"]
        layer = it.get("layer", "VISIBLE")
        lw = int(round(it.get("w", 0.25) * 100))
        attrs = {"layer": layer, "lineweight": lw}
        if it.get("dash") == "center":
            attrs["linetype"] = "CENTER_ISO"
        g = it.get("g") if t == "geo" else None
        if t == "circle" or (g and g["t"] == "circle"):
            c, r = (it["c"], it["r"]) if t == "circle" else (g["c"], g["r"])
            msp.add_circle(F(c), r * factor, dxfattribs=attrs)
        elif g and g["t"] == "arc":
            msp.add_arc(F(g["c"]), g["r"] * factor, g["a0"], g["a1"], dxfattribs=attrs)
        elif t in ("line", "geo"):
            pts = [F(p) for p in it["p"]]
            if len(pts) == 2 and not it.get("closed"):
                msp.add_line(pts[0], pts[1], dxfattribs=attrs)
            else:
                msp.add_lwpolyline(pts, close=bool(it.get("closed")), dxfattribs=attrs)
        elif t == "text":
            txt = msp.add_text(it["s"], height=it["h"] * factor, dxfattribs={"layer": "TEXT", "style": "Standard"})
            al = {"start": TextEntityAlignment.LEFT, "middle": TextEntityAlignment.CENTER,
                  "end": TextEntityAlignment.RIGHT}.get(it.get("anchor"), TextEntityAlignment.LEFT)
            txt.set_placement(F(it["p"]), align=al)
    buf = io.StringIO()
    doc.write(buf)
    return buf.getvalue().encode("utf-8")
