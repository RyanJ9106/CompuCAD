"""Sheet frame: ISO 5457 sheet sizes and border, centring marks, ISO 7200 title block, projection symbol.

frame_items(project, drawing, sheet) -> {"w", "h", "items": [render item], "title": {field: text}, "fields": [...]}
Render items (sheet mm, origin bottom left, y up), shared with export.py and the browser:
  {"t": "line", "p": [[x, y], ...], "w": width mm, "layer", "closed"?}
  {"t": "circle", "c": [x, y], "r", "w", "layer"}
  {"t": "text", "p": [x, y], "h": cap height mm, "s": text, "anchor": start | middle | end, "layer", "field"?}
`field` marks an editable title block value (the browser opens the field editor on a click).
"""
from __future__ import annotations

from . import model as dm

W_FRAME = 0.7
W_THIN = 0.25
W_MED = 0.35

# title block cells: (row bottom y, row height, [(field, label, width)]); 180 mm wide, rows from the bottom
TITLE_ROWS = [
    (0.0, 18.0, [("title", "Title", 120.0), ("partNo", "Part no.", 60.0)]),
    (18.0, 14.0, [("material", "Material", 80.0), ("scale", "Scale", 25.0), (None, "Projection", 35.0),
                  ("sheet", "Sheet", 20.0), ("revision", "Rev.", 20.0)]),
    (32.0, 12.0, [("units", "Units", 30.0), ("tolerance", "General tolerance", 50.0), ("drawnBy", "Drawn by", 50.0),
                  ("date", "Date", 50.0)]),
]
FIELD_LABELS = {f: lab for _y, _h, cells in TITLE_ROWS for f, lab, _w in cells if f}
EDITABLE = ["title", "partNo", "material", "scale", "revision", "units", "tolerance", "drawnBy", "date"]


def _line(pts, w=W_THIN, layer="BORDER", closed=False):
    it = {"t": "line", "p": [[round(x, 4), round(y, 4)] for x, y in pts], "w": w, "layer": layer}
    if closed:
        it["closed"] = True
    return it


def _rect(x0, y0, x1, y1, w=W_THIN, layer="BORDER"):
    return _line([(x0, y0), (x1, y0), (x1, y1), (x0, y1)], w, layer, closed=True)


def _text(x, y, s, h, anchor="start", field=None, layer="TEXT"):
    it = {"t": "text", "p": [round(x, 4), round(y, 4)], "h": h, "s": str(s), "anchor": anchor, "layer": layer}
    if field:
        it["field"] = field
    return it


def projection_symbol(cx, cy, first=True, size=7.0):
    """ISO 5456-2 projection symbol centred at (cx, cy): truncated cone (side view) and its end view."""
    h1, h2 = size, size / 2       # big / small diameter
    L = size * 1.1                 # cone length
    gap = size * 0.55
    total = L + gap + h1
    x = cx - total / 2
    out = []
    # side view (trapezoid, big end left) and end view (two circles)
    if first:
        tx, ex = x, x + L + gap + h1 / 2
    else:
        ex, tx = x + h1 / 2, x + h1 + gap
    out.append(_line([(tx, cy - h1 / 2), (tx + L, cy - h2 / 2), (tx + L, cy + h2 / 2), (tx, cy + h1 / 2)], W_MED, "BORDER", True))
    out.append({"t": "circle", "c": [round(ex, 4), round(cy, 4)], "r": h1 / 2, "w": W_MED, "layer": "BORDER"})
    out.append({"t": "circle", "c": [round(ex, 4), round(cy, 4)], "r": h2 / 2, "w": W_MED, "layer": "BORDER"})
    # centre lines
    out.append({**_line([(tx - 1.5, cy), (tx + L + 1.5, cy)], 0.18, "CENTER"), "dash": "center"})
    out.append({**_line([(ex - h1 / 2 - 1.5, cy), (ex + h1 / 2 + 1.5, cy)], 0.18, "CENTER"), "dash": "center"})
    out.append({**_line([(ex, cy - h1 / 2 - 1.5), (ex, cy + h1 / 2 + 1.5)], 0.18, "CENTER"), "dash": "center"})
    return out


def frame_items(project, drawing, sheet, today=None):
    w, h = dm.sheet_size(sheet)
    x0, y0, x1, y1 = dm.frame_rect(sheet)
    items = [_rect(0, 0, w, h, 0.18, "BORDER")]   # trimmed sheet edge
    items.append(_rect(x0, y0, x1, y1, W_FRAME, "BORDER"))
    # centring marks (ISO 5457): from the sheet edge to 5 mm inside the frame, at the middle of each side
    mx, my = (x0 + x1) / 2, (y0 + y1) / 2
    items += [_line([(mx, 0), (mx, y0 + 5)], W_FRAME), _line([(mx, h), (mx, y1 - 5)], W_FRAME),
              _line([(0, my), (x0 + 5, my)], W_FRAME), _line([(w, my), (x1 - 5, my)], W_FRAME)]
    # title block
    vals = dm.title_values(project, drawing, sheet, today)
    tw = dm.TITLE_W
    bx, by = x1 - tw, y0
    th = sum(r[1] for r in TITLE_ROWS)
    items.append(_rect(bx, by, x1, by + th, W_FRAME, "BORDER"))
    for ry, rh, cells in TITLE_ROWS:
        if ry > 0:
            items.append(_line([(bx, by + ry), (x1, by + ry)], W_MED))
        cx = bx
        for k, (field, label, cw) in enumerate(cells):
            if k:
                items.append(_line([(cx, by + ry), (cx, by + ry + rh)], W_MED))
            items.append(_text(cx + 1.5, by + ry + rh - 3.0, label, 1.8))
            if field:
                big = field == "title"
                hv = 5.0 if big else 3.5 if field in ("partNo", "material", "scale", "sheet", "revision") else 2.5
                val = vals.get(field, "")
                # long values shrink to fit the cell
                est = len(val) * hv * 0.62
                if est > cw - 3 and val:
                    hv = max(1.8, hv * (cw - 3) / est)
                items.append(_text(cx + 1.5, by + ry + 2.5 if rh > 12 else by + ry + 2.0, val, hv, field=field if field in EDITABLE else None))
            else:
                items += projection_symbol(cx + cw / 2, by + ry + rh / 2 - 1.5, (drawing.get("projection") or "first") != "third")
            cx += cw
    return {"w": w, "h": h, "items": items, "title": vals, "frame": [x0, y0, x1, y1],
            "titleBlock": [bx, by, x1, by + th],
            "fields": [{"key": f, "label": FIELD_LABELS.get(f, f), "value": (sheet.get("title") or {}).get(f, dm.DEFAULT_TITLE.get(f, ""))} for f in EDITABLE]}


def view_caption(view, views, res, base_scale):
    """'SCALE 1:2' under a view whose scale differs from the sheet scale (None otherwise)."""
    s = res.get("scale") or dm.scale_of(view, views)
    if abs(s - base_scale) < 1e-12:
        return None
    bb = res.get("bbox")
    if not bb:
        return None
    return _text((bb[0] + bb[2]) / 2, bb[1] - 7.0, f"SCALE {dm.fmt_scale(s)}", 3.5, "middle")
