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
          "thread": (0.25, None, "VISIBLE"), "hatch": (0.18, None, "HATCH")}
DASHES = {"hidden": (3.0, 1.0), "center": (8.0, 1.0, 1.0, 1.0)}   # mm on / off pattern
LAYERS = {"VISIBLE": (7, 50, "CONTINUOUS"), "HIDDEN": (7, 25, "HIDDEN_ISO"), "CENTER": (7, 18, "CENTER_ISO"),
          "DIM": (7, 25, "CONTINUOUS"), "HATCH": (7, 18, "CONTINUOUS"), "TEXT": (7, 25, "CONTINUOUS"), "BORDER": (7, 35, "CONTINUOUS")}
FONT = ["Arial", "Helvetica", "Liberation Sans", "DejaVu Sans", "Segoe UI Symbol", "Apple Symbols"]   # last two: ⌴ ⌵ (6B)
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
        for h in res.get("hatch") or []:   # 6A: section hatching = thin lines on the HATCH layer
            w, _d, layer = STYLES["hatch"]
            for p in h.get("lines") or []:
                items.append({"t": "geo", "p": p, "g": None, "w": w, "layer": layer, "cls": "hatch", "view": vid})
        items.extend({**it, "view": vid} for it in res.get("extra") or [])   # 6A: cutting line, arrows, letters, detail circles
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
    from matplotlib.patches import Polygon
    groups = {}
    for it in items:
        t = it["t"]
        lw = it.get("w", 0.25) * pt
        col = it.get("color", "black")
        dash = it.get("dash")
        ls = (0, tuple(x * pt for x in DASHES[dash])) if dash else "solid"
        g = it.get("g") if t == "geo" else None
        if t == "circle" or (g and g["t"] == "circle"):
            c, r = (it["c"], it["r"]) if t == "circle" else (g["c"], g["r"])
            filled = t == "circle" and it.get("fill")   # 6C: leader dots
            ax.add_patch(Circle(c, r, fill=bool(filled), fc=col if filled else "none", lw=lw, ls=ls, ec=col, capstyle="round"))
        elif g and g["t"] == "arc":
            ax.add_patch(Arc(g["c"], 2 * g["r"], 2 * g["r"], theta1=g["a0"], theta2=g["a1"], lw=lw, ls=ls, ec=col, capstyle="round"))
        elif t == "poly":   # filled arrow heads (6B)
            ax.add_patch(Polygon(it["p"], closed=True, fill=True, fc=col, ec=col, lw=lw, joinstyle="miter"))
        elif t == "line" and it.get("fill"):
            ax.add_patch(Polygon(it["p"], closed=True, fc=col, ec=col, lw=lw))
        elif t in ("line", "geo") and col != "black":
            ax.plot([p[0] for p in it["p"]], [p[1] for p in it["p"]], lw=lw, ls=ls, color=col, solid_capstyle="round")
        elif t in ("line", "geo"):
            pts = list(it["p"])
            if it.get("closed"):
                pts = pts + [pts[0]]
            groups.setdefault((lw, dash), []).append(pts)
        elif t == "text":
            ha = {"start": "left", "middle": "center", "end": "right"}.get(it.get("anchor"), "left")
            ax.text(it["p"][0], it["p"][1], it["s"], fontsize=it["h"] / CAP * pt, ha=ha, va="baseline", family=_fonts(),
                    color=col, rotation=it.get("rot", 0.0), rotation_mode="anchor")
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


def warm_up():
    """Import matplotlib, find the fonts and draw one tiny PDF, so the first drawing / report export does not pay
    for it (server start-up, background thread)."""
    try:
        to_pdf([{"t": "line", "p": [[0, 0], [10, 10]], "w": 0.5}, {"t": "text", "p": [2, 2], "s": "A", "h": 3.5}], 20, 20)
    except Exception:  # noqa: BLE001
        pass


def to_pdf(items, w, h, title="Drawing"):
    with _rc():
        fig = _figure(items, w, h)
        buf = io.BytesIO()
        fig.savefig(buf, format="pdf", metadata={"Title": title, "Creator": "CompuCAD"})
    return buf.getvalue()


def to_pdf_pages(pages, title="Drawing"):
    """One PDF with a page per sheet: pages = [(items, w, h)], each page has its own sheet size (6D)."""
    from matplotlib.backends.backend_pdf import PdfPages
    buf = io.BytesIO()
    with _rc():
        with PdfPages(buf, metadata={"Title": title, "Creator": "CompuCAD"}) as pdf:
            for items, w, h in pages:
                pdf.savefig(_figure(items, w, h))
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
        if it.get("color"):
            da += f' stroke="{it["color"]}"'
        if t == "circle" or (g and g["t"] == "circle"):
            c, r = (it["c"], it["r"]) if t == "circle" else (g["c"], g["r"])
            fl = f' fill="{it.get("color", "black")}"' if t == "circle" and it.get("fill") else ""
            out.append(f'<circle cx="{c[0]}" cy="{Y(c[1])}" r="{r}" stroke-width="{sw}"{da}{fl}/>')
        elif t == "poly":
            pts = " ".join(f"{p[0]},{Y(p[1])}" for p in it["p"])
            col = it.get("color", "black")
            out.append(f'<polygon points="{pts}" fill="{col}" stroke="{col}" stroke-width="{sw}"/>')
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
            fill = ' fill="black"' if it.get("fill") else ""
            out.append(f'<{tag} points="{pts}" stroke-width="{sw}"{da}{fill}/>')
        elif t == "text":
            anchor = it.get("anchor", "start")
            rot = f' transform="rotate({-it["rot"]} {it["p"][0]} {Y(it["p"][1])})"' if it.get("rot") else ""
            out.append(f'<text x="{it["p"][0]}" y="{Y(it["p"][1])}" font-family="Arial, Helvetica, sans-serif" '
                       f'font-size="{round(it["h"] / CAP, 4)}" text-anchor="{anchor}" fill="{it.get("color", "black")}" stroke="none"{rot}>{_esc(it["s"])}</text>')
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
    dims_done = set()
    for it in items:   # 6B: real DIMENSION entities; their drawn lines / arrows / text are then left out
        if it["t"] == "dim":
            try:
                _dxf_dim(msp, it, F, factor)
                dims_done.add(it.get("dimOf"))
            except Exception:  # noqa: BLE001  (the drawn lines stay instead)
                pass
    for it in items:
        t = it["t"]
        if t == "dim" or (it.get("dimOf") is not None and it.get("dimOf") in dims_done):
            continue
        if t == "poly":
            msp.add_solid([F(p) for p in it["p"]], dxfattribs={"layer": it.get("layer", "DIM")})
            continue
        layer = it.get("layer", "VISIBLE")
        lw = int(round(it.get("w", 0.25) * 100))
        attrs = {"layer": layer, "lineweight": lw}
        if it.get("dash") == "center":
            attrs["linetype"] = "CENTER_ISO"
        g = it.get("g") if t == "geo" else None
        if t == "circle" or (g and g["t"] == "circle"):
            c, r = (it["c"], it["r"]) if t == "circle" else (g["c"], g["r"])
            msp.add_circle(F(c), r * factor, dxfattribs=attrs)
            if t == "circle" and it.get("fill"):   # 6C: leader dots = a solid hatch
                hp = msp.add_hatch(color=7, dxfattribs={"layer": layer})
                hp.paths.add_edge_path().add_arc(F(c), r * factor, 0, 360)
        elif g and g["t"] == "arc":
            msp.add_arc(F(g["c"]), g["r"] * factor, g["a0"], g["a1"], dxfattribs=attrs)
        elif t in ("line", "geo"):
            pts = [F(p) for p in it["p"]]
            if it.get("fill") and len(pts) in (3, 4):
                msp.add_solid(pts, dxfattribs={"layer": layer})
            elif len(pts) == 2 and not it.get("closed"):
                msp.add_line(pts[0], pts[1], dxfattribs=attrs)
            else:
                msp.add_lwpolyline(pts, close=bool(it.get("closed")), dxfattribs=attrs)
        elif t == "text":
            txt = msp.add_text(it["s"], height=it["h"] * factor, rotation=it.get("rot", 0.0),
                               dxfattribs={"layer": "TEXT", "style": "Standard"})
            al = {"start": TextEntityAlignment.LEFT, "middle": TextEntityAlignment.CENTER,
                  "end": TextEntityAlignment.RIGHT}.get(it.get("anchor"), TextEntityAlignment.LEFT)
            txt.set_placement(F(it["p"]), align=al)
    buf = io.StringIO()
    doc.write(buf)
    return buf.getvalue().encode("utf-8")


def _dxf_dim(msp, it, F, factor):
    """One DIMENSION entity (layer DIM) from an annotate.py "dim" item: geometry in sheet mm (x factor), measurement
    scaled to model size with DIMLFAC, the drawing's text as the text override."""
    h = it.get("h", 3.5) * factor
    lfac = it.get("lfac", 1.0) / (factor or 1.0)
    ov = {"dimtxt": h, "dimasz": 3.0 * factor, "dimexo": 0.8 * factor, "dimexe": 2.0 * factor, "dimgap": 1.0 * factor,
          "dimtad": 1, "dimdec": 2, "dimzin": 8, "dimlfac": lfac, "dimtih": 0, "dimtoh": 0,
          "dimblk": "", "dimblk1": "", "dimblk2": "", "dimtsz": 0}   # ISO closed filled arrows
    attrs = {"layer": "DIM"}
    text = it.get("text") or "<>"
    k = it["kind"]
    if k == "linear":
        d = msp.add_linear_dim(base=F(it["base"]), p1=F(it["p1"]), p2=F(it["p2"]), angle=it.get("angle") or 0.0,
                               text=text, override=ov, dxfattribs=attrs)
    elif k == "aligned":
        d = msp.add_aligned_dim(p1=F(it["p1"]), p2=F(it["p2"]), distance=it.get("distance", 10.0) * factor, text=text,
                                override=ov, dxfattribs=attrs)
    elif k in ("radius", "diameter"):
        fn = msp.add_radius_dim if k == "radius" else msp.add_diameter_dim
        d = fn(center=F(it["c"]), radius=it["r"] * factor, location=F(it["loc"]) if it.get("loc") else None,
               angle=None if it.get("loc") else it.get("angle", 45.0), text=text, override=ov, dxfattribs=attrs)
    elif k == "angle":
        ov.pop("dimlfac", None)
        d = msp.add_angular_dim_3p(base=F(it["base"]), center=F(it["c"]), p1=F(it["p1"]), p2=F(it["p2"]), text=text,
                                   override=ov, dxfattribs=attrs)
    elif k == "ordinate":
        fn = msp.add_ordinate_x_dim if it.get("orient", "h") == "h" else msp.add_ordinate_y_dim
        loc, p1 = F(it["loc"]), F(it["p1"])
        d = fn(feature_location=p1, offset=(loc[0] - p1[0], loc[1] - p1[1]), origin=F(it["origin"]), text=text,
               override=ov, dxfattribs=attrs)
    else:
        raise ValueError(k)
    d.render()
