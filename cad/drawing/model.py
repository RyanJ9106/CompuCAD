"""Drawing data (project["drawings"]), defaults and view geometry.

A drawing is never part of the timeline: nothing here touches features, the rebuild cache or the model payload.

Format:
  drawings: [{id, name, standard: "iso", projection: "first" | "third",
              sheets: [{id, size: A4..A0, orientation: landscape | portrait, title: {field: text | "=material" ...},
                        views: [{id, kind: base | projected | iso, ...}], annotations: []}]}]
View kinds:
  base       dir (front | back | top | bottom | left | right | iso | iso2 | iso3 | iso4 | [x, y, z] | {"vector": [..]} |
             {"face": face item with "n"}) = direction from the model towards the viewer; up (optional vector); at; scale;
             source {bodies, components} (null = every visible body); style {hidden, tangent, threads}
  projected  parent, side (right | left | top | bottom | top-right | top-left | bottom-right | bottom-left); the view
             direction follows from the parent and the drawing's projection (first angle: the view from the left sits on
             the right). Orthographic sides share the parent's scale and stay aligned with it (same y for left / right,
             same x for top / bottom); diagonal sides are isometric-like views from that corner (own scale allowed).
  iso        dir iso (default) like a base view, optional parent (inherits source and style).
  section    (6A) parent (an orthographic view), line [[u, v], [u, v] (, [u, v] ...)] = cutting line in the parent's view
             plane, model mm (u along the parent's right, v along its up, absolute: the line stays where it is when the
             parent moves or the part grows), label (default: next free letter), at (sheet mm; only the distance along the
             viewing direction counts, the view stays in line with the cutting line), flip, scale (default: the parent's),
             style, hatch {angle, spacing}. Arrows point to the LEFT of the line's direction a -> b (flip: right) = the
             viewing direction; the material between the viewer and the line is removed. Several points = a bent cutting
             line (aligned section: every piece is turned into the plane of the first segment).
  detail     (6A) parent, circle {c: [u, v], r} in the parent's view plane (model mm, same coordinates as a section line),
             label, scale (absolute, default 2:1), at (sheet mm where the circle's centre lands).
Positions `at` are sheet mm from the sheet's bottom-left corner; `at` = where the model's reference point (centre of
the source's bounding box) lands, so a parent and its projected views line up exactly.
"""
from __future__ import annotations

import copy
import datetime
import math

SHEETS = {"A4": (297.0, 210.0), "A3": (420.0, 297.0), "A2": (594.0, 420.0), "A1": (841.0, 594.0), "A0": (1189.0, 841.0)}
# ISO 5455 scales, largest first
STANDARD_SCALES = [(50, 1), (20, 1), (10, 1), (5, 1), (2, 1), (1, 1), (1, 2), (1, 5), (1, 10), (1, 20), (1, 50),
                   (1, 100), (1, 200), (1, 500), (1, 1000)]
MARGIN_LEFT, MARGIN = 20.0, 10.0      # ISO 5457 frame: filing margin on the left
TITLE_W, TITLE_H = 180.0, 44.0         # ISO 7200 title block (bottom right, inside the frame)

DEFAULT_STYLE = {"hidden": True, "tangent": False, "threads": "cosmetic"}
DEFAULT_TITLE = {"title": "=name", "partNo": "", "material": "=material", "drawnBy": "", "date": "=today",
                 "scale": "=viewScale", "revision": "A", "units": "mm", "tolerance": "ISO 2768-m"}

# eye direction (model -> viewer) and up
NAMED_DIRS = {
    "front": ((0, -1, 0), (0, 0, 1)), "back": ((0, 1, 0), (0, 0, 1)),
    "top": ((0, 0, 1), (0, 1, 0)), "bottom": ((0, 0, -1), (0, -1, 0)),
    "right": ((1, 0, 0), (0, 0, 1)), "left": ((-1, 0, 0), (0, 0, 1)),
    "iso": ((1, -1, 1), (0, 0, 1)), "iso2": ((-1, -1, 1), (0, 0, 1)),
    "iso3": ((-1, 1, 1), (0, 0, 1)), "iso4": ((1, 1, 1), (0, 0, 1)),
}
SIDES = {"right": (1, 0), "left": (-1, 0), "top": (0, 1), "bottom": (0, -1),
         "top-right": (1, 1), "top-left": (-1, 1), "bottom-right": (1, -1), "bottom-left": (-1, -1)}


class DrawingError(ValueError):
    pass


# --------------------------------------------------------------------------- small vector helpers
def _norm(v):
    n = math.sqrt(sum(x * x for x in v))
    if n < 1e-12:
        raise DrawingError("Zero view direction")
    return tuple(x / n for x in v)


def _cross(a, b):
    return (a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0])


def _dot(a, b):
    return sum(x * y for x, y in zip(a, b))


def _sub(a, b, k=1.0):
    return tuple(x - k * y for x, y in zip(a, b))


def _clean(v):
    return tuple(0.0 if abs(x) < 1e-12 else round(x, 12) for x in v)


def make_basis(eye, up=None):
    """(right, up, eye) unit vectors; up defaults to +Z (+Y when looking along Z)."""
    e = _norm(eye)
    if up is None or abs(abs(_dot(_norm(up), e)) - 1) < 1e-6:
        up = (0, 1, 0) if abs(e[2]) > 0.99 else (0, 0, 1)
        if abs(e[2]) > 0.99 and e[2] < 0:
            up = (0, -1, 0)
    u = _norm(_sub(up, e, _dot(up, e)))
    r = _cross(u, e)
    return _clean(r), _clean(u), _clean(e)


# --------------------------------------------------------------------------- scales
def parse_scale(s, default=1.0):
    if s is None or s == "":
        return default
    if isinstance(s, (int, float)):
        return float(s) if s > 0 else default
    t = str(s).strip()
    try:
        if ":" in t:
            a, b = t.split(":", 1)
            v = float(a) / float(b)
        else:
            v = float(t)
        return v if v > 0 else default
    except (ValueError, ZeroDivisionError):
        return default


def fmt_scale(v):
    for a, b in STANDARD_SCALES:
        if abs(v - a / b) < 1e-9:
            return f"{a}:{b}"
    if v >= 1:
        return f"{v:g}:1"
    return f"1:{1 / v:g}"


def pick_scale(need_w, need_h, avail_w, avail_h):
    """Largest standard scale at which a need_w x need_h (model mm) layout fits avail_w x avail_h (sheet mm)."""
    for a, b in STANDARD_SCALES:
        s = a / b
        if need_w * s <= avail_w and need_h * s <= avail_h:
            return s
    return STANDARD_SCALES[-1][0] / STANDARD_SCALES[-1][1]


# --------------------------------------------------------------------------- lookup
def drawings_of(project):
    d = project.get("drawings")
    return d if isinstance(d, list) else []


def find(project, did=None, sid=None):
    """(drawing, sheet) by id (default: the first)."""
    ds = drawings_of(project)
    if not ds:
        raise DrawingError("The project has no drawings")
    d = next((x for x in ds if x.get("id") == did), None) if did else ds[0]
    if d is None:
        raise DrawingError(f"Drawing '{did}' not found")
    sheets = d.get("sheets") or []
    if not sheets:
        raise DrawingError(f"Drawing '{d.get('name', d.get('id'))}' has no sheets")
    s = next((x for x in sheets if x.get("id") == sid), None) if sid else sheets[0]
    if s is None:
        raise DrawingError(f"Sheet '{sid}' not found")
    return d, s


def sheet_size(sheet):
    w, h = SHEETS.get(str(sheet.get("size") or "A3").upper(), SHEETS["A3"])
    if sheet.get("orientation") == "portrait":
        w, h = h, w
    return w, h


def frame_rect(sheet):
    """Drawing frame (x0, y0, x1, y1) in sheet mm."""
    w, h = sheet_size(sheet)
    return MARGIN_LEFT, MARGIN, w - MARGIN, h - MARGIN


def views_by_id(sheet):
    return {v.get("id"): v for v in sheet.get("views") or [] if v.get("id")}


def _parent(view, views):
    p = view.get("parent")
    if p is None:
        return None
    pv = views.get(p)
    if pv is None:
        raise DrawingError(f"View '{view.get('id')}': parent view '{p}' not found")
    return pv


def root_of(view, views):
    seen = set()
    v = view
    while v.get("parent") and v.get("kind") in ("projected", "iso", "section", "detail"):
        if v.get("id") in seen:
            raise DrawingError("Views form a loop")
        seen.add(v.get("id"))
        pv = views.get(v["parent"])
        if pv is None:
            break
        v = pv
    return v


# --------------------------------------------------------------------------- view frames
def _dir_of(spec):
    """(eye, up) of a base / iso view direction spec."""
    if spec is None:
        spec = "front"
    if isinstance(spec, str):
        if spec not in NAMED_DIRS:
            raise DrawingError(f"Unknown view direction '{spec}'")
        return NAMED_DIRS[spec]
    if isinstance(spec, (list, tuple)) and len(spec) == 3:
        return tuple(float(x) for x in spec), None
    if isinstance(spec, dict):
        if spec.get("vector") is not None:
            return tuple(float(x) for x in spec["vector"]), None
        face = spec.get("face") or (spec if spec.get("n") is not None else None)
        if face and face.get("n") is not None:   # look straight at the face: eye = its outward normal
            return tuple(float(x) for x in face["n"]), None
    raise DrawingError(f"Bad view direction {spec!r}")


def is_aligned(view):
    """A projected view that keeps the parent's scale and one coordinate (orthographic side)."""
    return view.get("kind") == "projected" and view.get("side") in ("right", "left", "top", "bottom")


def basis_of(view, views, projection="first", _depth=0):
    """(right, up, eye) of a view."""
    if _depth > 20:
        raise DrawingError("Views form a loop")
    kind = view.get("kind") or "base"
    if kind == "projected":
        pv = _parent(view, views)
        if pv is None:
            raise DrawingError(f"Projected view '{view.get('id')}' has no parent")
        r, u, e = basis_of(pv, views, projection, _depth + 1)
        side = view.get("side") or "right"
        if side not in SIDES:
            raise DrawingError(f"Unknown side '{side}'")
        dx, dy = SIDES[side]
        if dx and dy:   # diagonal: look from that corner (towards the viewer and that side)
            eye = tuple(e[i] + dx * r[i] + dy * u[i] for i in range(3))
            return make_basis(eye, u)
        sgn = -1.0 if projection != "third" else 1.0    # first angle: the view from the left sits on the right
        if dx:
            eye = tuple(sgn * dx * r[i] for i in range(3))
            return make_basis(eye, u)
        eye = tuple(sgn * dy * u[i] for i in range(3))
        upv = tuple(-sgn * dy * e[i] for i in range(3))
        return make_basis(eye, upv)
    if kind == "detail":
        pv = _parent(view, views)
        if pv is None:
            raise DrawingError(f"Detail view '{view.get('id')}' has no parent")
        return basis_of(pv, views, projection, _depth + 1)
    if kind == "section":
        return section_plan(view, views, projection)["basis"]
    spec = view.get("dir", "iso" if kind == "iso" else "front")
    eye, up = _dir_of(spec)
    if view.get("up") is not None:
        up = tuple(float(x) for x in view["up"])
    return make_basis(eye, up)


def scale_of(view, views, _depth=0):
    if _depth > 20:
        raise DrawingError("Views form a loop")
    if is_aligned(view):
        pv = _parent(view, views)
        return scale_of(pv, views, _depth + 1) if pv else 1.0
    if view.get("kind") == "detail":
        return parse_scale(view.get("scale") or "2:1", 2.0)
    if view.get("kind") == "section" and view.get("scale") in (None, ""):
        pv = _parent(view, views)
        return scale_of(pv, views, _depth + 1) if pv else 1.0
    if view.get("scale") not in (None, ""):
        return parse_scale(view.get("scale"))
    pv = _parent(view, views) if view.get("parent") else None
    return scale_of(pv, views, _depth + 1) if pv else 1.0


def at_of(view, views, _depth=0):
    """Sheet position of the view's reference point; aligned projected views follow their parent."""
    if _depth > 20:
        raise DrawingError("Views form a loop")
    at = [float(x) for x in (view.get("at") or [100.0, 100.0])][:2]
    if is_aligned(view):
        pv = _parent(view, views)
        if pv is not None:
            pa = at_of(pv, views, _depth + 1)
            if view.get("side") in ("right", "left"):
                at[1] = pa[1]
            else:
                at[0] = pa[0]
    return at


def style_of(view, views, _depth=0):
    st = dict(DEFAULT_STYLE)
    chain = []
    v = view
    while v is not None and _depth < 20:
        chain.append(v)
        v = views.get(v.get("parent")) if v.get("parent") else None
        _depth += 1
    for v in reversed(chain):
        st.update({k: x for k, x in (v.get("style") or {}).items() if x is not None})
    # pictorial views (iso, diagonal projected) show no hidden lines unless they switch them on themselves
    if (is_pictorial(view) or view.get("kind") == "section") and (view.get("style") or {}).get("hidden") is None:
        st["hidden"] = False
    return st


def is_pictorial(view):
    k = view.get("kind") or "base"
    if k == "iso":
        return True
    if k == "projected":
        return view.get("side") in ("top-right", "top-left", "bottom-right", "bottom-left")
    d = view.get("dir")
    return isinstance(d, str) and d.startswith("iso")


def source_of(view, views):
    return (root_of(view, views).get("source") or {})


# --------------------------------------------------------------------------- section / detail views (6A)
LABEL_SKIP = "IOQ"


def _unit2(a, b):
    L = math.hypot(b[0] - a[0], b[1] - a[1])
    if L < 1e-6:
        raise DrawingError("The section line has a zero-length segment")
    return ((b[0] - a[0]) / L, (b[1] - a[1]) / L), L


def section_plan(view, views, projection="first"):
    """Geometry of a section view in its parent's view plane:
    {pb: parent basis, pts: [(u, v)], segs: [{a, b, d, w, len}] (d direction, w = viewing direction, 2D unit vectors),
     eye: 3D eye vector of the section view, basis, flip}. Raises DrawingError for a bad line / parent."""
    pv = _parent(view, views)
    if pv is None:
        raise DrawingError(f"Section view '{view.get('id')}' has no parent")
    if pv.get("kind") in ("section", "detail") or is_pictorial(pv):
        raise DrawingError("A section line needs an orthographic view (front, top, side) as its parent")
    pb = basis_of(pv, views, projection)
    r, u, e = pb
    raw = view.get("line") or []
    if len(raw) < 2:
        raise DrawingError("The section line needs two points")
    pts = [(float(p[0]), float(p[1])) for p in raw]
    flip = bool(view.get("flip"))
    segs = []
    for a, b in zip(pts, pts[1:]):
        d, L = _unit2(a, b)
        w = (-d[1], d[0])
        if flip:
            w = (-w[0], -w[1])
        if segs and d[0] * segs[-1]["d"][0] + d[1] * segs[-1]["d"][1] < -0.9999:
            raise DrawingError("The section line folds back on itself")
        segs.append({"a": a, "b": b, "d": tuple(x + 0.0 for x in d), "w": tuple(x + 0.0 for x in w), "len": L})
    V = lambda t: tuple(t[0] * r[i] + t[1] * u[i] for i in range(3))   # noqa: E731
    eye = _clean(tuple(-x for x in V(segs[0]["w"])))
    d0 = segs[0]["d"]
    if abs(d0[1]) >= abs(d0[0]):     # more vertical: the view's up axis runs along the cutting line
        dn = d0 if d0[1] > 0 else (-d0[0], -d0[1])
        up = V(dn)
    else:                            # more horizontal: the view's right axis runs along the cutting line
        dn = d0 if d0[0] > 0 else (-d0[0], -d0[1])
        up = _cross(eye, V(dn))
    if up[2] < -1e-6:    # keep the model's +Z pointing up on the sheet (a view from behind is mirrored, not upside down)
        up = tuple(-x for x in up)
    return {"pb": pb, "pts": pts, "segs": segs, "eye": eye, "basis": make_basis(eye, up), "flip": flip}


def next_label(views, exclude=None):
    """Next free view letter (A, B, ... skipping I O Q, then AA ...) among the sheet's labelled section / detail views."""
    used = {v.get("label") for v in views.values() if v.get("kind") in ("section", "detail") and v.get("label") and v is not exclude}
    letters = [c for c in "ABCDEFGHIJKLMNOPQRSTUVWXYZ" if c not in LABEL_SKIP]
    pool = letters + [a + b for a in letters for b in letters]
    return next((x for x in pool if x not in used), "Z")


def label_of(view, views):
    """The label of a section / detail view: its own, else the next free letter in file order."""
    if view.get("label"):
        return str(view["label"])
    used = {v.get("label") for v in views.values() if v.get("kind") in ("section", "detail") and v.get("label")}
    letters = [c for c in "ABCDEFGHIJKLMNOPQRSTUVWXYZ" if c not in LABEL_SKIP]
    pool = [x for x in letters + [a + b for a in letters for b in letters] if x not in used]
    k = 0
    for v in views.values():
        if v.get("kind") in ("section", "detail") and not v.get("label"):
            if v is view:
                return pool[k] if k < len(pool) else "Z"
            k += 1
    return "Z"


# --------------------------------------------------------------------------- title block
def title_values(project, drawing, sheet, today=None):
    """Title block fields with the `=` references filled in."""
    t = dict(DEFAULT_TITLE)
    t.update({k: v for k, v in (sheet.get("title") or {}).items() if v is not None})
    views = views_by_id(sheet)
    base = next((v for v in sheet.get("views") or [] if (v.get("kind") or "base") == "base"), None)
    sheets = drawing.get("sheets") or []
    idx = next((i for i, s in enumerate(sheets) if s is sheet or s.get("id") == sheet.get("id")), 0)
    refs = {
        "=name": project.get("name") or "Untitled",
        "=material": project.get("material") or "",
        "=today": (today or datetime.date.today()).isoformat(),
        "=viewScale": fmt_scale(scale_of(base, views)) if base else "1:1",
        "=drawing": drawing.get("name") or "",
    }
    out = {k: refs.get(v, v) if isinstance(v, str) else ("" if v is None else str(v)) for k, v in t.items()}
    out["sheet"] = f"{idx + 1} / {len(sheets) or 1}"
    out["projection"] = drawing.get("projection") or "first"
    return out


# --------------------------------------------------------------------------- new drawing
def _extent(bbox, basis):
    """(width, height, depth) of a bounding box seen in a view frame."""
    (x0, y0, z0), (x1, y1, z1) = bbox
    corners = [(x, y, z) for x in (x0, x1) for y in (y0, y1) for z in (z0, z1)]
    out = []
    for ax in basis:
        vals = [_dot(c, ax) for c in corners]
        out.append(max(vals) - min(vals))
    return out


def next_id(items, prefix):
    used = {x.get("id") for x in items}
    k = 1
    while f"{prefix}{k}" in used:
        k += 1
    return f"{prefix}{k}"


def layout_new(size, orientation, view_dir, bbox, projection="first"):
    """Scale and position of a first base view on a new sheet, leaving room for the projected views
    (first angle: right view right of it, top view below; third angle: right view right, top view above)."""
    sheet = {"size": size, "orientation": orientation}
    x0, y0, x1, y1 = frame_rect(sheet)
    basis = basis_of({"kind": "base", "dir": view_dir}, {}, projection)
    W, H, D = _extent(bbox, basis) if bbox else (100.0, 60.0, 40.0)
    W, H, D = max(W, 1e-3), max(H, 1e-3), max(D, 1e-3)
    gap = 18.0
    aw, ah = (x1 - x0) - 3 * gap, (y1 - y0) - 3 * gap
    s = pick_scale(W + D, H + D, aw, ah)
    smallest = STANDARD_SCALES[-1][0] / STANDARD_SCALES[-1][1]
    while True:
        cx = x0 + gap + W * s / 2
        if projection == "third":   # front bottom left, top view above
            cy = y0 + gap + H * s / 2
            row = (cx - W * s / 2, cy - H * s / 2, cx + W * s / 2)
        else:                       # front top left, top view below
            cy = y1 - gap - H * s / 2
            row = (cx - W * s / 2, cy - H * s / 2 - gap - D * s, cx + W * s / 2)
        clash = row[2] > x1 - TITLE_W and row[1] < y0 + TITLE_H
        if not clash or s <= smallest:
            break
        s = next((a / b for a, b in STANDARD_SCALES if a / b < s - 1e-12), smallest)
    return s, [round(cx, 2), round(cy, 2)]


def new_drawing(project, size="A3", orientation="landscape", view_dir="front", bbox=None, projection="first",
                name=None):
    ds = drawings_of(project)
    did = next_id(ds, "d")
    s, at = layout_new(size, orientation, view_dir, bbox, projection)
    return {
        "id": did, "name": name or f"Drawing{did[1:]}", "standard": "iso", "projection": projection,
        "sheets": [{
            "id": "s1", "size": size, "orientation": orientation, "title": copy.deepcopy(DEFAULT_TITLE),
            "views": [{"id": "v1", "kind": "base", "source": {"bodies": None, "components": None}, "dir": view_dir,
                       "at": at, "scale": fmt_scale(s), "style": dict(DEFAULT_STYLE)}],
            "annotations": [],
        }],
    }


def make_component_drawing(drawing, source, title, projection="first", bbox=None):
    """6C: turn a new drawing's sheet into the drawing of one component: its source (`components` + `unplaced`), the part's
    name / material in the title block, and the standard views (right of the front view, top view below it in first angle
    and above it in third angle)."""
    sheet = drawing["sheets"][0]
    v1 = sheet["views"][0]
    v1["source"] = dict(source)
    sheet["title"].update({k: v for k, v in (title or {}).items() if v})
    drawing["name"] = (title or {}).get("title") or drawing.get("name")
    # sheet positions of the other two views: right of the front view, the top view below it (above in third angle)
    s = parse_scale(v1.get("scale"))
    W, H, D = _extent(bbox, basis_of(v1, {}, projection)) if bbox else (100.0, 60.0, 40.0)
    gap = 18.0
    x, y = v1["at"]
    right = [round(x + (W + D) * s / 2 + gap, 2), y]
    third = projection == "third"
    top = [x, round(y + (H + D) * s / 2 + gap if third else y - (H + D) * s / 2 - gap, 2)]
    sheet["views"] += [
        {"id": "v2", "kind": "projected", "parent": "v1", "side": "right", "at": right},
        {"id": "v3", "kind": "projected", "parent": "v1", "side": "top" if third else "bottom", "at": top},
    ]
    return drawing
