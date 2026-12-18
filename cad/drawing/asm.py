"""Assembly drawings (Stage 6C): the parts list table and balloons, laid out on the sheet like the 6B annotations.

resolve(project, drawing, sheet, vres, state, values, extra=None, want=False) -> {"annotations": {id: result}, "asm": info}
The results have the shape of annotate.resolve (items, bbox, status, anchors, off) and are merged into the same payload,
so the sheet, the tool preview and every export draw them the same way. Nothing here touches the model.

The parts list is the bill of materials (`linked.bom`): one row per original component (instances add to its quantity)
and per body of the root component, numbered 1..n in BOM order. A row has a `key`: a component id, or `body:<id>` for a
body that belongs to no component. `info` = {"rows": [{key, item, name, qty, material, mass, component}], "occ": {occurrence
id (= the `b` of a view line): row key}, "items": {key: item}}.

Annotation formats (sheet["annotations"]):
  partslist {id, kind: "partslist", at: null | [x, y] (bottom-left corner, sheet mm; null = right edge of the frame,
             directly above the title block), title?: false, columns?: [...]}  -- rows grow upwards, the header row sits at the
             bottom (ISO 7573).
  balloon   {id, kind: "balloon", view, target: {"component": cid} | {"body": bodyId}, q: [x, y] (model-plane point of the view
             where the leader ends: the dot), off: [dx, dy] (balloon centre relative to the dot, sheet mm), n: last item number}
             `at` (sheet point of the balloon centre) may replace `off` (converted on the fly like the dimensions).
  A balloon may carry `stack: [target, ...]` (8D): several components in one balloon group (ISO 6433 stacked balloons): one
  leader to the first component, the circles in a row (numbers in `target` first, then `stack` order) running away from the
  leader along the dominant axis of `off`.
A balloon shows the item number of its component's row. It is orphaned (red) when the component is gone or not drawn in
its view (hidden there, or no visible line of it).

View options (source of the root view, see model.py): `components` = only these components, `hideComponents` = all but
these, `unplaced` = the parts in their own component frames (drawing of one component).
"""
from __future__ import annotations

import math

from . import annotate as an
from . import model as dm

KINDS = ("balloon", "partslist")
ORPHAN = an.ORPHAN
CAP = 0.716   # cap height / em (as export.CAP)
HEAD = ("ITEM", "NAME", "QTY", "MATERIAL", "MASS (g)")


# --------------------------------------------------------------------------- parts
def parts(project, state, values):
    """{"rows": [...], "occ": {occurrence id: row key}, "items": {key: item}} from the BOM."""
    from .. import occurrences as occ_mod
    from ..assembly import linked
    data = linked.bom(project, state, values)
    rows = []
    for k, r in enumerate(data["rows"]):
        key = r["component"] if r["component"] else "body:" + str(r.get("bodyId") or r["name"])
        rows.append({"key": key, "item": k + 1, "name": r["name"], "qty": r["count"], "material": r["material"],
                     "mass": r["mass"], "component": r["component"], "bodies": r.get("bodies", 0),
                     "instances": list(r.get("instances") or [])})
    comps = project.get("components") or {}
    occ = {}
    for o in occ_mod.occurrences(project, state, values, hidden="keep"):
        if o["cid"]:
            root = linked.root_of(comps, o["cid"]) or o["cid"]
            occ[o["id"]] = root
        else:
            occ[o["id"]] = "body:" + str(o["id"])
    return {"rows": rows, "occ": occ, "items": {r["key"]: r["item"] for r in rows}}


def key_of_target(project, target):
    """Row key a balloon target names (an instance counts as its original)."""
    from ..assembly import linked
    t = target or {}
    if t.get("component"):
        comps = project.get("components") or {}
        return linked.root_of(comps, t["component"]) or t["component"]
    if t.get("body") is not None:
        return "body:" + str(t["body"])
    return None


def target_of_key(key):
    return {"body": key[5:]} if str(key).startswith("body:") else {"component": key}


# --------------------------------------------------------------------------- parts list table
def _fmt_mass(m):
    return f"{m:.2f}".rstrip("0").rstrip(".") if m is not None else ""


def partslist_layout(ann, rows, sheet, h):
    """(items, bbox, at) of the table. Columns: item, name, qty, material, mass."""
    rh = round(h * 2.0, 3)
    cells = [[str(r["item"]), str(r["name"]), str(r["qty"]), str(r["material"]), _fmt_mass(r["mass"])] for r in rows]
    cw = []
    for c in range(5):
        wmax = max([an.tw(HEAD[c], h)] + [an.tw(row[c], h) for row in cells])
        cw.append(max(wmax + 2.4 * h * 0.8, {0: 2.8 * h, 1: 9 * h, 2: 2.8 * h, 3: 5 * h, 4: 4.6 * h}[c]))
    cw = [round(x, 3) for x in cw]
    W = sum(cw)
    n = len(rows) + 1
    H = rh * n
    at = ann.get("at")
    if at is None:
        fx0, fy0, fx1, _fy1 = dm.frame_rect(sheet)
        at = [fx1 - W, fy0 + dm.TITLE_H]
    x0, y0 = float(at[0]), float(at[1])
    items = []
    L = lambda pts, w: items.append({"t": "line", "p": [[round(a, 3), round(b, 3)] for a, b in pts], "w": w, "layer": "BORDER"})   # noqa: E731
    # outer frame thick, inner grid thin
    L([(x0, y0), (x0 + W, y0), (x0 + W, y0 + H), (x0, y0 + H), (x0, y0)], 0.5)
    for k in range(1, n):
        L([(x0, y0 + k * rh), (x0 + W, y0 + k * rh)], 0.5 if k == 1 else 0.25)   # a stronger line under the header's top
    xs = [x0]
    for w in cw:
        xs.append(xs[-1] + w)
    for x in xs[1:-1]:
        L([(x, y0), (x, y0 + H)], 0.25)
    base = (rh - h * CAP) / 2
    aligns = ["middle", "start", "middle", "start", "end"]
    allrows = [list(HEAD)] + cells
    for k, row in enumerate(allrows):
        y = y0 + k * rh + base
        for c, s in enumerate(row):
            if not s:
                continue
            x = {"middle": (xs[c] + xs[c + 1]) / 2, "start": xs[c] + 0.8 * h, "end": xs[c + 1] - 0.8 * h}[aligns[c]]
            it = an._txt((x, y), s, h, aligns[c], layer="TEXT")
            items.append(it)
    return items, [round(x0, 3), round(y0, 3), round(x0 + W, 3), round(y0 + H, 3)], [x0, y0]


# --------------------------------------------------------------------------- balloons
def balloon_r(h):
    return round(1.45 * h, 3)


def _vertices(lines):
    pts = []
    for ln in lines:
        g = ln.get("g")
        if g and g.get("t") in ("circle", "arc"):
            c, r = g["c"], g["r"]
            pts.extend([[c[0] + r, c[1]], [c[0] - r, c[1]], [c[0], c[1] + r], [c[0], c[1] - r]])
        pts.extend(ln["p"])
    return pts


def _bb(pts):
    xs = [p[0] for p in pts]
    ys = [p[1] for p in pts]
    return min(xs), min(ys), max(xs), max(ys)


def _nearest_on(lines, p):
    best, bd = None, 1e18
    for ln in lines:
        pts = ln["p"]
        for a, b in zip(pts, pts[1:]):
            ab = (b[0] - a[0], b[1] - a[1])
            L2 = ab[0] ** 2 + ab[1] ** 2
            t = 0.0 if L2 < 1e-12 else max(0.0, min(1.0, ((p[0] - a[0]) * ab[0] + (p[1] - a[1]) * ab[1]) / L2))
            q = (a[0] + ab[0] * t, a[1] + ab[1] * t)
            d = math.hypot(p[0] - q[0], p[1] - q[1])
            if d < bd:
                bd, best = d, q
    return best


def balloon_items(centre, tip, n, h, color=None, more=()):
    """Circle with the item number, leader line and the dot at `tip` (None = no leader). `more` = further item numbers of a
    stacked balloon: their circles follow the first one, in a row running away from the leader."""
    r = balloon_r(h)
    items = [{"t": "circle", "c": an._r(centre), "r": r, "w": 0.35, "layer": "DIM"}]
    extra = []
    if more:
        d = (centre[0] - tip[0], centre[1] - tip[1]) if tip is not None else (0.0, 1.0)
        step = (math.copysign(1.0, d[0] or 1.0), 0.0) if abs(d[0]) >= abs(d[1]) else (0.0, math.copysign(1.0, d[1] or 1.0))
        for k, m in enumerate(more, 1):
            c2 = (centre[0] + step[0] * 2 * r * k, centre[1] + step[1] * 2 * r * k)
            extra.append((c2, m))
            items.append({"t": "circle", "c": an._r(c2), "r": r, "w": 0.35, "layer": "DIM"})
    if tip is not None:
        d = (tip[0] - centre[0], tip[1] - centre[1])
        dist = math.hypot(*d)
        if dist > r + 0.8:
            u = (d[0] / dist, d[1] / dist)
            start = (centre[0] + u[0] * r, centre[1] + u[1] * r)
            items.append({"t": "line", "p": [an._r(start), an._r(tip)], "w": 0.25, "layer": "DIM"})
        items.append({"t": "circle", "c": an._r(tip), "r": 0.8, "w": 0.1, "layer": "DIM", "fill": True})
    for c, num in [(centre, n)] + extra:
        s = str(num)
        ht = h * (0.9 if len(s) > 2 else 1.0)
        items.append(an._txt((c[0], c[1] - ht * CAP / 2), s, ht, "middle", layer="TEXT"))
    if color:
        an._color(items, color)
    return items


def _bbox_items(items):
    xs, ys = [], []
    for it in items:
        if it["t"] == "circle":
            xs += [it["c"][0] - it["r"], it["c"][0] + it["r"]]
            ys += [it["c"][1] - it["r"], it["c"][1] + it["r"]]
    b = an._bbox([it for it in items if it["t"] != "circle"])
    if b:
        xs += [b[0], b[2]]
        ys += [b[1], b[3]]
    return [round(min(xs), 3), round(min(ys), 3), round(max(xs), 3), round(max(ys), 3)] if xs else None


def _lines_of(vc, occ, key, cls=("visible",)):
    return [ln for ln in vc.lines if ln.get("cls") in cls and occ.get(ln.get("b")) == key and ln.get("p")]


def resolve_balloon(project, a, ctx, info, h):
    aid = a["id"]
    res = {"id": aid, "kind": "balloon", "view": a.get("view"), "status": "ok"}
    vc = ctx.get(a.get("view"))
    key = key_of_target(project, a.get("target"))
    row = next((r for r in info["rows"] if r["key"] == key), None)
    n = row["item"] if row else a.get("n", "?")
    more = []
    for t in a.get("stack") or []:
        rw = next((r for r in info["rows"] if r["key"] == key_of_target(project, t)), None)
        more.append(rw["item"] if rw else "?")
    q = a.get("q") or [0.0, 0.0]
    tip = None
    if vc is None:
        res.update(status="orphaned", msg="Its view is missing or failed")
        tip = (0.0, 0.0)
        centre = (float(a["at"][0]), float(a["at"][1])) if a.get("at") else (50.0, 50.0)
    else:
        tip = vc.to_sheet(q)
        lines = _lines_of(vc, info["occ"], key) if row else []
        if row is None or "?" in more:
            res.update(status="orphaned", msg="The component no longer exists")
        elif not lines:
            res.update(status="orphaned", msg="The component is not shown in this view")
        else:
            x0, y0, x1, y1 = _bb(_vertices(lines))
            m = 0.6
            if not (x0 - m <= tip[0] <= x1 + m and y0 - m <= tip[1] <= y1 + m):
                tip = _nearest_on(lines, tip) or tip   # the part moved: keep the dot on it
        if a.get("off") is None and a.get("at") is not None:
            a = dict(a, off=[float(a["at"][0]) - tip[0], float(a["at"][1]) - tip[1]])
            res["off"] = [round(a["off"][0], 4), round(a["off"][1], 4)]
        off = a.get("off") or [12.0, 12.0]
        centre = (tip[0] + float(off[0]), tip[1] + float(off[1]))
    items = balloon_items(centre, tip, n, h, ORPHAN if res["status"] != "ok" else None, more)
    res.update(items=items, bbox=_bbox_items(items), text=" ".join(str(x) for x in [n] + more), item=n, key=key, items_n=[n] + more,
               anchors={"label": [round(centre[0], 4), round(centre[1], 4)], "tip": [round(tip[0], 4), round(tip[1], 4)]})
    return res


# --------------------------------------------------------------------------- resolve a sheet
def wanted(project, sheet, extra, want):
    if want or extra and any(a.get("kind") in KINDS for a in extra):
        return True
    if project.get("components"):
        return True
    return any(a.get("kind") in KINDS for a in sheet.get("annotations") or [])


def resolve(project, drawing, sheet, vres, state, values, extra=None, want=False):
    """Results of the sheet's parts list / balloon annotations (+ `extra` previews) and the parts info; {} when the
    sheet has none and the project has no components (`want` forces the info, e.g. while the balloon tool is active)."""
    anns = [a for a in list(sheet.get("annotations") or []) + list(extra or []) if a.get("kind") in KINDS]
    if state is None or not wanted(project, sheet, extra, want):
        return {"annotations": {}, "asm": None}
    views = dm.views_by_id(sheet)
    h = an.text_h(sheet)
    ctx = {}
    for vid, r in (vres or {}).items():
        if r and not r.get("error") and vid in views:
            ctx[vid] = an.ViewCtx(vid, views[vid], r)
    info = parts(project, state, values)
    out = {}
    for a in anns:
        aid = a.get("id")
        if not aid:
            continue
        try:
            if a["kind"] == "balloon":
                out[aid] = resolve_balloon(project, a, ctx, info, h)
            else:
                items, bb, at = partslist_layout(a, info["rows"], sheet, h)
                out[aid] = {"id": aid, "kind": "partslist", "status": "ok", "items": items, "bbox": bb,
                            "anchors": {"label": [round(at[0], 4), round(at[1], 4)]}, "rows": len(info["rows"])}
        except Exception as exc:  # noqa: BLE001
            out[aid] = {"id": aid, "kind": a.get("kind"), "status": "orphaned", "msg": f"{exc.__class__.__name__}: {exc}",
                        "items": [], "bbox": None}
    return {"annotations": out, "asm": {"rows": info["rows"], "occ": info["occ"], "items": info["items"]}}


# --------------------------------------------------------------------------- auto balloons
def _seg_x(p1, p2, p3, p4):
    d1 = (p2[0] - p1[0], p2[1] - p1[1])
    d2 = (p4[0] - p3[0], p4[1] - p3[1])
    den = d1[0] * d2[1] - d1[1] * d2[0]
    if abs(den) < 1e-12:
        return False
    t = ((p3[0] - p1[0]) * d2[1] - (p3[1] - p1[1]) * d2[0]) / den
    u = ((p3[0] - p1[0]) * d1[1] - (p3[1] - p1[1]) * d1[0]) / den
    return 0.0 < t < 1.0 and 0.0 < u < 1.0


def _perimeter_pt(rect, t):
    """Point at arc length t (counter-clockwise from the bottom-left corner) on the rectangle (x0, y0, x1, y1)."""
    x0, y0, x1, y1 = rect
    W, H = x1 - x0, y1 - y0
    P = 2 * (W + H)
    t %= P
    if t < W:
        return (x0 + t, y0)
    t -= W
    if t < H:
        return (x1, y0 + t)
    t -= H
    if t < W:
        return (x1 - t, y1)
    t -= W
    return (x0, y1 - t)


def _perimeter_t(rect, p):
    """Arc length position of the point where the ray from the rectangle's centre through p leaves the rectangle."""
    x0, y0, x1, y1 = rect
    cx, cy = (x0 + x1) / 2, (y0 + y1) / 2
    dx, dy = p[0] - cx, p[1] - cy
    if abs(dx) < 1e-9 and abs(dy) < 1e-9:
        dy = 1.0
    sx = ((x1 - cx) / abs(dx)) if abs(dx) > 1e-9 else 1e18
    sy = ((y1 - cy) / abs(dy)) if abs(dy) > 1e-9 else 1e18
    s = min(sx, sy)
    q = (cx + dx * s, cy + dy * s)
    W, H = x1 - x0, y1 - y0
    eps = 1e-6
    if abs(q[1] - y0) < eps:
        return q[0] - x0
    if abs(q[0] - x1) < eps:
        return W + (q[1] - y0)
    if abs(q[1] - y1) < eps:
        return W + H + (x1 - q[0])
    return 2 * W + H + (y1 - q[1])


def _seg_hits_rect(p, q, rect, pad=1.0):
    x0, y0, x1, y1 = rect[0] - pad, rect[1] - pad, rect[2] + pad, rect[3] + pad
    n = max(2, int(math.hypot(q[0] - p[0], q[1] - p[1]) / 0.8))
    for k in range(n + 1):
        x = p[0] + (q[0] - p[0]) * k / n
        y = p[1] + (q[1] - p[1]) * k / n
        if x0 <= x <= x1 and y0 <= y <= y1:
            return True
    return False


def _conflicts(pos, tip, rad, obstacles):
    """Does a balloon at `pos` with its leader to `tip` touch an obstacle box (dimension, parts list, other balloon)?"""
    n = 0
    for ob in obstacles:
        if pos[0] + rad + 1 > ob[0] and pos[0] - rad - 1 < ob[2] and pos[1] + rad + 1 > ob[1] and pos[1] - rad - 1 < ob[3]:
            n += 1
        elif _seg_hits_rect(pos, tip, ob):
            n += 1
    return n


def auto_balloons(project, drawing, sheet, view_id, vres, state, values, obstacles=None):
    """Balloons for every component drawn in view `view_id` that has none there yet: [{kind, view, target, q, off, n}] (no ids).
    The dots sit on the part's outermost point (seen from the view's centre), the balloons on a frame around the view; the
    order along the frame follows the angle of the dots and leaders that cross are exchanged."""
    views = dm.views_by_id(sheet)
    if view_id not in views:
        raise ValueError(f"View '{view_id}' not found")
    r = (vres or {}).get(view_id)
    if not r or r.get("error"):
        raise ValueError("The view has no geometry yet")
    h = an.text_h(sheet)
    rad = balloon_r(h)
    vc = an.ViewCtx(view_id, views[view_id], r)
    info = parts(project, state, values)
    have = {key_of_target(project, a.get("target")) for a in sheet.get("annotations") or []
            if a.get("kind") == "balloon" and a.get("view") == view_id}
    vis = [ln for ln in vc.lines if ln.get("cls") == "visible" and ln.get("p")]
    if not vis:
        raise ValueError("The view shows no visible lines")
    allpts = _vertices(vis)
    vx0, vy0, vx1, vy1 = _bb(allpts)
    C = ((vx0 + vx1) / 2, (vy0 + vy1) / 2)
    fx0, fy0, fx1, fy1 = dm.frame_rect(sheet)
    obstacles = [tuple(o) for o in (obstacles or []) if o]
    cand = []
    for row in info["rows"]:
        if row["key"] in have:
            continue
        lines = _lines_of(vc, info["occ"], row["key"])
        if not lines:
            continue
        pts = _vertices(lines)
        px0, py0, px1, py1 = _bb(pts)
        G = ((px0 + px1) / 2, (py0 + py1) / 2)
        u = (G[0] - C[0], G[1] - C[1])
        L = math.hypot(*u)
        u = (u[0] / L, u[1] / L) if L > 1e-6 else (0.0, 1.0)
        mids = [((ln["p"][0][0] + ln["p"][-1][0]) / 2, (ln["p"][0][1] + ln["p"][-1][1]) / 2) for ln in lines]
        T = max(pts + mids, key=lambda p: (p[0] - G[0]) * u[0] + (p[1] - G[1]) * u[1])
        dG = math.hypot(G[0] - T[0], G[1] - T[1])
        k = min(1.5, 0.25 * dG) / (dG or 1.0)
        T = (T[0] + (G[0] - T[0]) * k, T[1] + (G[1] - T[1]) * k)
        cand.append({"row": row, "T": T})
    if not cand:
        return []
    n = len(cand)

    def place(margin):
        """Balloons on a frame `margin` around the view: (positions, frame rect)."""
        rect = (vx0 - margin, vy0 - margin, vx1 + margin, vy1 + margin)
        rect = (max(rect[0], fx0 + rad + 1), max(rect[1], fy0 + rad + 1), min(rect[2], fx1 - rad - 1), min(rect[3], fy1 - rad - 1))
        order = sorted(range(n), key=lambda i: _perimeter_t(rect, cand[i]["T"]))
        P = 2 * ((rect[2] - rect[0]) + (rect[3] - rect[1]))
        gap = 2.6 * rad
        ts = [_perimeter_t(rect, cand[i]["T"]) for i in order]
        for _ in range(8):      # push neighbours apart along the frame (cyclic)
            moved = False
            for i in range(len(ts)):
                j = (i + 1) % len(ts)
                d = (ts[j] - ts[i]) % P if len(ts) > 1 else P
                if len(ts) > 1 and d < gap:
                    s = (gap - d) / 2
                    ts[i] -= s
                    ts[j] += s
                    moved = True
            if not moved:
                break
        pos = [None] * n
        for k, i in enumerate(order):
            pos[i] = _perimeter_pt(rect, ts[k])
        return pos, rect, ts, order, P, gap

    def crossings(pos):
        c = 0
        for i in range(n):
            for j in range(i + 1, n):
                if _seg_x(pos[i], cand[i]["T"], pos[j], cand[j]["T"]):
                    c += 1
        return c

    def uncross(pos):
        cur = crossings(pos)
        for _ in range(20):    # exchange two balloons while that removes crossings
            if cur == 0:
                break
            best = None
            for i in range(n):
                for j in range(i + 1, n):
                    pos[i], pos[j] = pos[j], pos[i]
                    c = crossings(pos)
                    pos[i], pos[j] = pos[j], pos[i]
                    if c < cur and (best is None or c < best[0]):
                        best = (c, i, j)
            if best is None:
                break
            _c, i, j = best
            pos[i], pos[j] = pos[j], pos[i]
            cur = best[0]
        return pos

    bad = lambda pos: sum(_conflicts(pos[i], cand[i]["T"], rad, obstacles) for i in range(n))   # noqa: E731
    pos, rect, ts, order, P, gap = place(rad + 7.0)
    pos = uncross(pos)
    if obstacles and bad(pos):
        # 8D: dimensions / the parts list in the way: try wider frames (the better one wins), then slide single balloons along it
        best = (bad(pos), rad + 7.0, pos, rect, ts, order, P, gap)
        for m in (rad + 14.0, rad + 21.0, rad + 28.0):
            if best[0] == 0:
                break
            p2, r2, t2, o2, P2, g2 = place(m)
            p2 = uncross(p2)
            b2 = bad(p2)
            if b2 < best[0]:
                best = (b2, m, p2, r2, t2, o2, P2, g2)
        _b, _m, pos, rect, ts, order, P, gap = best
        for i in range(n):
            if not _conflicts(pos[i], cand[i]["T"], rad, obstacles):
                continue
            for k in range(1, 25):
                done = False
                for sgn in (1, -1):
                    pi = _perimeter_pt(rect, _perimeter_t(rect, pos[i]) + sgn * k * rad)
                    if _conflicts(pi, cand[i]["T"], rad, obstacles):
                        continue
                    if any(j != i and math.hypot(pi[0] - pos[j][0], pi[1] - pos[j][1]) < 2.2 * rad for j in range(n)):
                        continue
                    pos[i] = pi
                    done = True
                    break
                if done:
                    break
    out = []
    for c, p in zip(cand, pos):
        row = c["row"]
        out.append({"kind": "balloon", "view": view_id, "target": target_of_key(row["key"]), "q": vc.to_model(c["T"]),
                    "off": [round(p[0] - c["T"][0], 3), round(p[1] - c["T"][1], 3)], "n": row["item"]})
    out.sort(key=lambda b: b["n"])
    return out
