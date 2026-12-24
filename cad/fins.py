"""Break-away fins for the PRINT tab: thin sacrificial walls under the overhangs that would need slicer supports, and beside tall thin parts
that would sway or tip.

Print only. `print.fins` in the project switches them on; the model never changes:

    "print": {"fins": {"on": true, "bodies": {"<part id>": false}, "gap": 1, "spacing": 8, "side": 0.3, "steady": true}}

`bodies` = parts without fins (or {"gap": n} = its own gap), `gap` = empty layers between fin and overhang, `spacing` = clear distance
between two fins (mm), `side` = air beside a side fin (mm), `steady` false = no side fins, `teeth` (default false) = contact points
across the gap. Absent or `on` false:
nothing here runs.

**A fin never touches the part.** It holds through one empty layer (as slicer supports do) or, beside a wall, a gap it can lean over. So there is
nothing to break off the part and nothing to sand, and the slicer draws the part's outer walls exactly as without fins. Contact points
(`teeth`) interrupt the outer wall of the first layer above them by 0.6 mm (measured in the slicer's output): off unless asked for.

What gets fins: the spots the printability check and the slicer rules call "needs support" (`rules.needs_support`), plus flat
ledges held on one side only, which the check passes as a bridge because they are narrow. Nothing else.

How a fin is made (all lengths mm, sizes in T)
- The underside is sampled on a grid (`_raster`): for every point the lowest surface of everything printed with the part. A
  fin stands on the bed straight below the overhang, so it can always be pulled off downwards; where something of the part is in
  between, or a joint that prints in place is near, there is no fin.
- Direction. A flat ceiling is printed as bridge lines and a slicer runs those along the free edges (fewest line ends in the
  air): the fins stand across them (`_bridge_dir` computes the same choice). A slope or a curve grows outwards layer by layer: there the
  fins run up the slope, so each new edge crosses them.
- Two lines wide (one loop of outer wall; a third line cost a quarter more time in test slices, openings to save plastic cost even
  more), `spacing` apart, at every free side one right at the edge. The top follows the underside, a whole number
  of layers below it. Beside a wall there is always `side` of air.
- A wider foot on the bed; tall fins are tied to their neighbour by small pointed arches, a single one gets buttresses.
- `_supported` then tests every point of the overhang: between two holds at most 1.5 x `spacing` apart (never over
  15 mm, what the check calls a clean bridge), or within `edge` of one. What fails is left to the slicer's supports and named in the result.

Side fins (`_side_fins`): a part more than `tall_ratio` times as high as it is wide gets pairs of buttresses with a T-shaped outline, one on each side,
`clear` away from it over the whole height: it can lean on them but is not joined to them. They stand where the side is flat.

Coordinates of a plan: x, y in the turned part (before the layout moves it), z above the bed. `placed()` puts it on the plate.
"""
from __future__ import annotations

import copy
import hashlib
import json
import math

import numpy as np

T = {
    "lines": 2,                 # fin width in extrusion lines (one closed loop of wall: quick, and it snaps off) ...
    "line": 1.05,               # ... of this many nozzle widths (0.42 for a 0.4 nozzle)
    "gap": 1,                   # empty layers between fin and part
    "gap_min": 0.15,            # thinner layers: as many as make up this much
    "spacing": 8.0, "spacing_min": 4.0, "spacing_max": 15.0,
    "edge": 2.0,                # an overhang this far past a hold prints by itself
    "inset": 0.3,               # outermost fin to the free edge
    "side": 0.6,                # air between a fin and a wall of the part
    "slope_side": 0.5,          # ... and a sloping underside, measured sideways
    "tooth": 0.8, "tooth_every": 7.0,
    "foot": 1.6, "foot_layers": 2,          # how far the foot sticks out on each side
    "min_length": 2.0, "min_layers": 2,
    "max_height": 80.0,         # above this slicer supports do it better
    "slender": 12.0,            # height / width from which a fin is tied or braced
    "tie_every": 25.0, "tie_step": 14.0, "tie_band": 1.6,
    "clear": 0.3, "clear_min": 0.2, "clear_max": 0.8,       # side fins: air to the part
    "tall": 40.0, "tall_ratio": 12.0,       # a part this high, and this many times as high as it is wide, gets side fins
    "side_height": 0.95, "side_max": 150.0, # ... up to this share of its height
    "side_every": 130.0,                    # ... one pair for every so many mm of length, at least two on a long part
    "joint": 3.0,               # no fin this close to where two parts that print in place meet
    "worth": 0.35,              # a spot of which less than this can be held is left alone
    "left_area": 5.0,           # an unheld rest up to this size prints (same limit as the check)
    "ledge_bridge": 15.0,       # widest flat ceiling the check calls a bridge
}


# ------------------------------------------------------------------ options

def options(project: dict) -> dict | None:
    """The cleaned `print.fins` block, None when fins are off."""
    f = (project.get("print") or {}).get("fins")
    if not isinstance(f, dict) or not f.get("on"):
        return None

    def num(k, lo, hi, d):
        try:
            v = float(f.get(k))
        except (TypeError, ValueError):
            return d
        return min(hi, max(lo, v)) if v == v else d
    off = f.get("bodies") if isinstance(f.get("bodies"), dict) else {}
    gap = f.get("gap")
    return {"off": sorted(str(k) for k, v in off.items() if v is False), "gap": None if gap in (None, "", "auto") else int(num("gap", 1, 5, 1)),
            "gaps": {str(k): int(min(5, max(1, v["gap"]))) for k, v in sorted(off.items()) if isinstance(v, dict) and isinstance(v.get("gap"), (int, float))},
            "steady": f.get("steady") is not False, "clear": num("side", T["clear_min"], T["clear_max"], T["clear"]),
            "spacing": num("spacing", T["spacing_min"], T["spacing_max"], T["spacing"]), "teeth": f.get("teeth") is True}


def without(project: dict) -> dict:
    """The project as if fins were off (shallow copy)."""
    q = dict(project)
    q["print"] = {k: v for k, v in (project.get("print") or {}).items() if k != "fins"}
    if not q["print"]:
        q.pop("print")
    return q


# ------------------------------------------------------------------ grid

class _Grid:
    """Sampling grid in a frame turned by `ang` (x along the fins): cell (i, j) = point (x0 + i h, y0 + j h)."""

    def __init__(self, ang, lo, hi, h):
        self.c, self.s = math.cos(ang), math.sin(ang)
        self.x0, self.y0, self.h = float(lo[0]), float(lo[1]), h
        self.nx, self.ny = int(math.ceil((hi[0] - lo[0]) / h)) + 1, int(math.ceil((hi[1] - lo[1]) / h)) + 1

    def turn(self, P):
        """print xy(z) -> grid frame xy(z)"""
        Q = np.array(P, float)
        Q[..., 0], Q[..., 1] = P[..., 0] * self.c + P[..., 1] * self.s, -P[..., 0] * self.s + P[..., 1] * self.c
        return Q

    def back(self, P):
        Q = np.array(P, float)
        Q[..., 0], Q[..., 1] = P[..., 0] * self.c - P[..., 1] * self.s, P[..., 0] * self.s + P[..., 1] * self.c
        return Q


def _raster(g: _Grid, Q, tri):
    """(Z, K) [nx, ny]: lowest surface over every grid point (inf = nothing) and the triangle it belongs to (-1). Q = points in
    the grid frame."""
    Z = np.full(g.nx * g.ny, np.inf)
    K = np.full(g.nx * g.ny, -1, dtype=np.int64)
    if not len(tri):
        return Z.reshape(g.nx, g.ny), K.reshape(g.nx, g.ny)
    a, b, c = Q[tri[:, 0]], Q[tri[:, 1]], Q[tri[:, 2]]
    det = (b[:, 0] - a[:, 0]) * (c[:, 1] - a[:, 1]) - (c[:, 0] - a[:, 0]) * (b[:, 1] - a[:, 1])
    lo = np.minimum(np.minimum(a, b), c)
    hi = np.maximum(np.maximum(a, b), c)
    i0 = np.clip(np.ceil((lo[:, 0] - g.x0) / g.h - 1e-6).astype(np.int64), 0, g.nx)
    i1 = np.clip(np.floor((hi[:, 0] - g.x0) / g.h + 1e-6).astype(np.int64) + 1, 0, g.nx)
    j0 = np.clip(np.ceil((lo[:, 1] - g.y0) / g.h - 1e-6).astype(np.int64), 0, g.ny)
    j1 = np.clip(np.floor((hi[:, 1] - g.y0) / g.h + 1e-6).astype(np.int64) + 1, 0, g.ny)
    ni, nj = np.maximum(i1 - i0, 0), np.maximum(j1 - j0, 0)
    cnt = ni * nj
    use = np.where((cnt > 0) & (np.abs(det) > 1e-9))[0]
    ends = np.cumsum(cnt[use])
    start = 0
    while start < len(use):
        base = ends[start - 1] if start else 0
        stop = max(start + 1, int(np.searchsorted(ends, base + 3_000_000, side="right")))
        t = use[start:stop]
        start = stop
        n = cnt[t]
        r = np.repeat(t, n)
        k = np.arange(int(n.sum())) - np.repeat(np.cumsum(n) - n, n)
        i, j = i0[r] + k // nj[r], j0[r] + k % nj[r]
        px, py = g.x0 + i * g.h, g.y0 + j * g.h
        u = ((px - a[r, 0]) * (c[r, 1] - a[r, 1]) - (c[r, 0] - a[r, 0]) * (py - a[r, 1])) / det[r]
        v = ((b[r, 0] - a[r, 0]) * (py - a[r, 1]) - (px - a[r, 0]) * (b[r, 1] - a[r, 1])) / det[r]
        ok = (u >= -1e-6) & (v >= -1e-6) & (u + v <= 1 + 1e-6)
        if not ok.any():
            continue
        r, u, v, cell = r[ok], u[ok], v[ok], i[ok] * g.ny + j[ok]
        z = a[r, 2] + u * (b[r, 2] - a[r, 2]) + v * (c[r, 2] - a[r, 2])
        o = np.argsort(-z, kind="stable")            # the lowest is written last
        cell, z, r = cell[o], z[o], r[o]
        low = np.full(len(Z), np.inf)
        who = np.full(len(Z), -1, dtype=np.int64)
        low[cell], who[cell] = z, r
        better = low < Z
        Z[better], K[better] = low[better], who[better]
    return Z.reshape(g.nx, g.ny), K.reshape(g.nx, g.ny)


def _shift(A, di, dj, fill):
    B = np.full_like(A, fill)
    n, m = A.shape
    if abs(di) < n and abs(dj) < m:
        B[max(0, di):n + min(0, di), max(0, dj):m + min(0, dj)] = A[max(0, -di):n + min(0, -di), max(0, -dj):m + min(0, -dj)]
    return B


def _disc(r, h):
    k = int(math.floor(r / h + 1e-9))
    return [(i, j, math.hypot(i, j) * h) for i in range(-k, k + 1) for j in range(-k, k + 1) if (i or j) and math.hypot(i, j) * h <= r + 1e-9]


def _headroom(L, h, gap):
    """How high a fin may reach at every grid point: `gap` below the surface above, `side` away from walls, `slope_side`
    sideways from a slope."""
    top = L - gap
    for i, j, d in _disc(T["side"] + h / 2, h):
        N = _shift(L, i, j, np.inf)
        if d <= T["slope_side"] + h / 2:
            top = np.minimum(top, N - 0.02)
        wall = N < L - 1.3 * d - 0.05
        top = np.where(wall, np.minimum(top, N - gap), top)
    return top


_DIRS = [(1, 0), (0, 1), (1, 1), (1, -1), (2, 1), (1, 2), (2, -1), (1, -2)]


def _supported(need, hold, h, span, edge):
    """Points of `need` that print: between two holds at most `span` apart in some direction, or within `edge` of one."""
    ok = need & hold
    for di, dj in _DIRS:
        step = math.hypot(di, dj) * h
        n = int(span / step + 1e-6)
        one = []
        for sg in (1, -1):
            dist = np.full(need.shape, np.inf)
            cur = hold
            for k in range(1, n + 1):
                cur = _shift(cur, sg * di, sg * dj, False) & need
                dist = np.where(cur & ~np.isfinite(dist), k * step, dist)
                if not cur.any():
                    break
            one.append(dist)
        ok |= need & ((one[0] + one[1] <= span + step) | (np.minimum(one[0], one[1]) <= edge))
    return ok


# ------------------------------------------------------------------ the overhanging region

class _Region:
    """One overhang of a part: triangles `tris` of the mesh (P print coordinates, tri)."""

    def __init__(self, P, tri, tris, flat):
        from .printing import tri_data
        self.t = tri[tris]
        self.flat = flat                    # a level ceiling (else a slope or a curve)
        c, n, a = tri_data(P, self.t)
        self.area = float((a * np.abs(n[:, 2])).sum())
        self.zlo, self.zhi = float(P[self.t][:, :, 2].min()), float(P[self.t][:, :, 2].max())
        # boundary edges with what the surface does beyond them: down = held by a wall below, up / nothing = free
        e = np.vstack([self.t[:, [0, 1]], self.t[:, [1, 2]], self.t[:, [2, 0]]])
        key = np.sort(e, 1)
        u, inv, cnt = np.unique(key, axis=0, return_inverse=True, return_counts=True)
        inv = inv.reshape(-1)
        bound = np.where(cnt[inv] == 1)[0]
        e = e[bound]
        inside = np.zeros(len(tri), dtype=bool)
        inside[tris] = True
        m = len(P) + 1
        want = np.minimum(e[:, 0], e[:, 1]) * m + np.maximum(e[:, 0], e[:, 1])
        third = np.full((len(e), 3), np.nan)
        out = np.where(~inside)[0]
        for p, q, r in ((0, 1, 2), (1, 2, 0), (2, 0, 1)):
            k = np.minimum(tri[out, p], tri[out, q]) * m + np.maximum(tri[out, p], tri[out, q])
            o = np.argsort(k)
            pos = np.searchsorted(k[o], want)
            pos = np.minimum(pos, len(k) - 1) if len(k) else pos
            if len(k):
                hit = k[o][pos] == want
                third[hit] = P[tri[out[o[pos[hit]]], r]]
        A, B = P[e[:, 0]], P[e[:, 1]]
        self.ea, self.eb = A, B
        # (the part of "third corner - edge" that is square to the edge: which way the neighbour leaves it)
        u, w = B - A, third - A
        u = u / np.maximum(np.linalg.norm(u, axis=1), 1e-12)[:, None]
        self.held = (w - u * np.einsum("ij,ij->i", w, u)[:, None])[:, 2] < -1e-6
        d = (B - A)[:, :2]
        self.elen = np.linalg.norm(d, axis=1)
        self.enrm = np.column_stack([d[:, 1], -d[:, 0]]) / np.maximum(self.elen, 1e-12)[:, None]
        # the triangles face down, so (seen from above) they wind clockwise: outward is the other side
        self.enrm = -self.enrm
        g = n[:, :2] * a[:, None]
        M = g.T @ n[:, :2]
        w, v = np.linalg.eigh(M)
        self.slope = v[:, 1] if w[1] > 1e-9 and w[1] > 1.5 * max(w[0], 1e-12) else None      # main direction of fall
        q = P[self.t][:, :, :2]
        flat_a = a * np.abs(n[:, 2]) + 1e-12
        mid = q.mean(1)
        o = np.average(mid, axis=0, weights=flat_a)
        q, mid = q - o, mid - o
        w, v = np.linalg.eigh(np.einsum("t,tki,tkj->ij", flat_a, q, q) + 9 * np.einsum("t,ti,tj->ij", flat_a, mid, mid))    # second moments
        self.long = v[:, 1]                 # longest axis of the outline
        self.round = w[0] > 0.8 * w[1]

    def bridge_dir(self):
        """(direction of the bridge lines, sure): the one with the fewest line ends over free edges, as slicers choose it."""
        fl = ~self.held & (self.elen > 1e-6)
        if not fl.any() or self.elen[fl].sum() < 0.02 * self.elen.sum():
            if self.round and len(self.elen):       # as wide as long: along its straight sides
                return self.enrm[int(np.argmax(self.elen))], False
            return np.array([-self.long[1], self.long[0]]), not self.round
        n, w = self.enrm[fl], self.elen[fl]
        ang = np.round(np.degrees(np.arctan2(n[:, 1], n[:, 0])) % 180, 0) % 180
        best = []
        for a in np.unique(ang):
            r = math.radians(a)
            d = np.array([math.cos(r), math.sin(r)])
            best.append((float((np.abs(n @ d) * w).sum()), a))
        best.sort()
        c0, a0 = best[0]
        away = [c for c, a in best if min(abs(a - a0), 180 - abs(a - a0)) > 25]
        r = math.radians(a0)
        return np.array([math.cos(r), math.sin(r)]), not away or away[0] > 1.1 * c0


def _held_cells(g, R, need):
    """Cells of the overhang next to an edge where the part itself holds it."""
    H = np.zeros(need.shape, dtype=bool)
    ed = np.where(R.held)[0]
    if len(ed):
        A, B = g.turn(R.ea[ed]), g.turn(R.eb[ed])
        n = np.maximum(1, np.ceil(R.elen[ed] / (0.5 * g.h)).astype(int)) + 1
        r = np.repeat(np.arange(len(ed)), n)
        k = (np.arange(int(n.sum())) - np.repeat(np.cumsum(n) - n, n)) / np.repeat(n - 1, n)
        q = A[r] + (B[r] - A[r]) * k[:, None]
        i, j = np.round((q[:, 0] - g.x0) / g.h).astype(int), np.round((q[:, 1] - g.y0) / g.h).astype(int)
        for di in (-1, 0, 1):
            for dj in (-1, 0, 1):
                ii, jj = np.clip(i + di, 0, g.nx - 1), np.clip(j + dj, 0, g.ny - 1)
                H[ii, jj] = True
    return H & need


def _side_free(R, g, sign):
    """The overhang ends freely on its -y / +y side (more than a quarter of that side has no wall)."""
    ny = -R.enrm[:, 0] * g.s + R.enrm[:, 1] * g.c
    w = R.elen * np.maximum(0.0, sign * ny)
    tot = float(w.sum())
    return tot <= 0 or float(w[~R.held].sum()) > 0.25 * tot


# ------------------------------------------------------------------ fins under one region

def _rows(y0, y1, free0, free1, t, span, more=0):
    """Centre lines of the fins over the width y0..y1."""
    a, b = y0 + T["inset"] + t / 2, y1 - T["inset"] - t / 2
    pitch = span + t
    if free0 and free1:
        if b - a < 1.0:
            return [(y0 + y1) / 2]
        n = max(1, math.ceil((b - a) / pitch - 1e-6)) + more
        return [a + (b - a) * k / n for k in range(n + 1)]
    if free0 or free1:
        room = (b - y0 if free1 else y1 - a) + t / 2
        n = max(1, math.ceil(room / pitch - 1e-6)) + more
        return sorted((b - k * room / n) if free1 else (a + k * room / n) for k in range(n))
    n = max(1, math.ceil((y1 - y0 - span) / pitch - 1e-6)) + more
    return [y0 + (y1 - y0) * (k + 1) / (n + 1) for k in range(n)]


def _runs(ok):
    """[(first, last)] of the True stretches of a 1D mask."""
    d = np.diff(np.concatenate([[0], ok.astype(np.int8), [0]]))
    return list(zip(np.where(d == 1)[0], np.where(d == -1)[0] - 1))


def _simplify(s, z, tol=0.02):
    """Douglas-Peucker on a profile z(s)."""
    keep = {0, len(s) - 1}
    todo = [(0, len(s) - 1)]
    while todo:
        a, b = todo.pop()
        if b - a < 2:
            continue
        d = np.abs(z[a + 1:b] - (z[a] + (z[b] - z[a]) * (s[a + 1:b] - s[a]) / (s[b] - s[a])))
        k = int(np.argmax(d))
        if d[k] > tol:
            keep.add(a + 1 + k)
            todo += [(a, a + 1 + k), (a + 1 + k, b)]
    k = sorted(keep)
    return s[k], z[k]


class _Work:
    """The surroundings of one region in the grid frame of one fin direction."""

    def __init__(self, P, tri, own, R, ang, lay, gap, group):
        u = np.array([math.cos(ang), math.sin(ang)])
        v = np.array([-u[1], u[0]])
        q = P[np.unique(R.t)][:, :2]
        a, b = q @ u, q @ v
        m = 4.0 + T["side"]
        lo, hi = np.array([a.min() - m, b.min() - m]), np.array([a.max() + m, b.max() + m])
        h = max(0.25, math.sqrt((hi[0] - lo[0]) * (hi[1] - lo[1]) / 900_000))
        g = self.g = _Grid(ang, lo, hi, h)
        self.x0, self.x1, self.y0, self.y1 = a.min(), a.max(), b.min(), b.max()
        Q = g.turn(P)
        self.L, K = _raster(g, Q, tri)
        self.Zr, _k = _raster(g, Q, R.t)
        self.need = np.isfinite(self.Zr)
        self.seen = self.need & (self.Zr <= self.L + 1e-3)
        self.joint = np.zeros(self.need.shape, dtype=bool)
        if group:
            who = np.where(K >= 0, own[np.maximum(K, 0)], -1)
            for i, j, _d in _disc(T["joint"], h):
                w = _shift(who, i, j, -1)
                self.joint |= (who >= 0) & (w >= 0) & (w != who)
        L = self.L
        if R.flat:      # whole layers: the slicer starts the ceiling at a layer boundary, the fin ends `gap` below that
            self.zb = lay.start(R.zlo)
            L = np.where(self.seen, np.minimum(L, self.zb), L)
        self.top = _headroom(L, h, gap)
        self.top = np.where(self.joint, -np.inf, self.top)
        self.free = _headroom(self.L, h, gap)          # for feet, ties and braces
        self.free = np.where(self.joint, -np.inf, self.free)
        self.hold = _held_cells(g, R, self.need)
        self.R = R

    def cols(self, a, b):
        g = self.g
        return max(0, int(math.ceil((a - g.y0) / g.h - 0.5))), min(g.ny - 1, int(math.floor((b - g.y0) / g.h + 0.5)))

    def rows(self, a, b):
        g = self.g
        return max(0, int(math.ceil((a - g.x0) / g.h - 0.5))), min(g.nx - 1, int(math.floor((b - g.x0) / g.h + 0.5)))

    def clear(self, xa, xb, ya, yb):
        """How high something may be over this rectangle (everything outside the grid is free)."""
        i0, i1 = self.rows(xa, xb)
        j0, j1 = self.cols(ya, yb)
        return float(self.free[i0:i1 + 1, j0:j1 + 1].min()) if i1 >= i0 and j1 >= j0 else math.inf


class Layers:
    """The slicer's layer planes."""

    def __init__(self, height, first=None):
        self.h, self.first = height, first or height

    def start(self, z):
        """Lower side of the first layer that prints a ceiling at height z (a layer is cut in its middle)."""
        k = math.ceil((z - self.first) / self.h - 0.5 - 1e-6)
        return max(0.0, self.first + k * self.h)


def _fins_at(W: _Work, ys, t, gap, lay, opt, only=None):
    """[fin] for the centre lines ys (`only`: just over these cells); marks the cells they hold (`W.held`)."""
    g = W.g
    out, held = [], np.zeros(W.need.shape, dtype=bool)
    low = max(T["min_layers"] * lay.h, 0.35)
    s = g.x0 + np.arange(g.nx) * g.h
    for y in ys:
        j0, j1 = W.cols(y - t / 2, y + t / 2)
        if j1 < j0:
            continue
        top = W.top[:, j0:j1 + 1].min(1)
        under = W.seen[:, j0:j1 + 1]
        z = np.where(under, W.Zr[:, j0:j1 + 1], np.inf).min(1)
        near = under.any(1) & np.isfinite(top) & (top >= low) & (top >= z - gap - 1.2)
        if only is not None:
            near &= only[:, j0:j1 + 1].any(1)
        for a, b in _runs(near):
            sa, sb = max(s[a], W.x0), min(s[b], W.x1)
            if s[b] - s[a] < min(T["min_length"], 0.7 * (W.x1 - W.x0)) or sb - sa < 0.5:
                continue
            ss, zz = _simplify(s[a:b + 1], top[a:b + 1])
            ss = ss.copy()
            ss[0], ss[-1] = sa, sb
            fin = {"y": y, "a": sa, "b": sb, "s": ss, "z": zz, "h": float(zz.max()), "roof": z[a:b + 1], "sr": s[a:b + 1]}
            out.append(fin)
            held[a:b + 1, j0:j1 + 1] |= W.need[a:b + 1, j0:j1 + 1]
    W.held = held
    return out


def reach(spacing):
    """Longest bridge that counts as held: fins stand `spacing` apart, along a slanting edge it is a little more."""
    return min(T["ledge_bridge"], 1.5 * spacing)


def _judge(W, span):
    ok = _supported(W.need, W.hold | W.held, W.g.h, span, T["edge"])
    left = W.need & ~ok
    return ok, _big(left, W.g.h)


def _big(mask, h):
    """Only the connected spots of a mask that are too large to ignore."""
    if not mask.any():
        return mask
    from scipy import ndimage
    lab, n = ndimage.label(mask, structure=np.ones((3, 3)))
    size = np.bincount(lab.ravel()) * h * h
    keep = size >= T["left_area"]
    keep[0] = False
    return keep[lab]


def _region_fins(P, tri, own, R, lay, gap, t, opt, group):
    """Best fins for one region: {"W", "fins", "ok", "left", "ang", "bridge" (forced bridge direction or None)}."""
    if R.flat or R.slope is None:
        d, sure = R.bridge_dir()
        a = math.atan2(d[1], d[0])
        tries = [(a + math.pi / 2, None if sure else a), (a, a + math.pi / 2)]
        if not R.flat:
            tries = [(a + math.pi / 2, None)]
    else:
        a = math.atan2(R.slope[1], R.slope[0])
        tries = [(a, None), (a + math.pi / 2, None)]
    best = None
    for k, (ang, force) in enumerate(tries):
        ang = math.atan2(math.sin(ang), math.cos(ang)) % math.pi
        ang = 0.0 if math.pi - ang < 1e-6 else ang
        W = _Work(P, tri, own, R, ang, lay, gap, group)
        f0, f1 = _side_free(R, W.g, -1), _side_free(R, W.g, 1)
        for more in (0, 1, 2):
            fins = _fins_at(W, _rows(W.y0, W.y1, f0, f1, t, opt["spacing"], more), t, gap, lay, opt)
            ok, left = _judge(W, reach(opt["spacing"]))
            al = float(left.sum()) * W.g.h ** 2
            got = (al, k, more)
            if best is None or al < best["rank"][0] - T["left_area"]:
                best = {"W": W, "fins": fins, "ok": ok, "left": left, "ang": ang, "bridge": force, "rank": got, "held": W.held}
            if al <= 0:
                break
        if best["rank"][0] <= 0:
            break
    if best["left"].any():
        _patch(best, t, gap, lay, opt)
    return best


def _patch(best, t, gap, lay, opt):
    """A frame or another branching outline: some short fins of their own for the spots the regular rows miss."""
    from scipy import ndimage
    W, held = best["W"], best["held"]
    g = W.g
    lab, n = ndimage.label(best["left"], structure=np.ones((3, 3)))
    if n > 40:
        return
    k = max(1, int(round(1.5 / g.h)))
    for i, (_sx, sy) in enumerate(ndimage.find_objects(lab), 1):
        spot = ndimage.binary_dilation(lab == i, iterations=k) & W.need
        y0, y1 = g.y0 + (sy.start - 0.5) * g.h, g.y0 + (sy.stop - 0.5) * g.h
        for ys in ([(y0 + y1) / 2], _rows(y0, y1, True, True, t, opt["spacing"])):
            new = _fins_at(W, ys, t, gap, lay, opt, spot)
            if not new:
                continue
            old = best["left"]
            W.held = held | W.held
            ok, left = _judge(W, reach(opt["spacing"]))
            if left.sum() < old.sum():
                held, best["fins"] = W.held, best["fins"] + new
                best.update(ok=ok, left=left, held=held)
            if not (left & (lab == i)).any():
                break
    W.held = held


def ledge(P, tri, R):
    """How much (mm2) of an overhang is neither between two holds nor right beside one. The check passes every narrow flat ceiling as a
    bridge, also one that hangs on one side only; and it reports narrow curved roofs that are held on both sides."""
    W = _Work(P, tri, np.zeros(len(tri), int), R, math.atan2(R.long[1], R.long[0]) % math.pi, Layers(0.2), 0.2, False)
    ok = _supported(W.need, W.hold, W.g.h, T["ledge_bridge"], T["edge"])
    return float(_big(W.need & ~ok, W.g.h).sum()) * W.g.h ** 2


# ------------------------------------------------------------------ pieces: every one is a straight prism

def _piece(kind, along, poly, lo, hi):
    """Polygon in (along, z) extruded over lo..hi of the other horizontal axis; `along` "x" (with the fin) | "y" (across)."""
    return {"kind": kind, "along": along, "poly": [(float(a), float(b)) for a, b in poly], "lo": float(lo), "hi": float(hi)}


def _pieces(W, fins, t, gap, lay, opt):
    """The solid pieces of the fins of one region, in its grid frame."""
    out = []
    fh = max(T["foot_layers"] * lay.h, 0.3)
    for f in fins:
        y0, y1, H = f["y"] - t / 2, f["y"] + t / 2, f["h"]
        a, b = f["a"], f["b"]
        length, left, right = b - a, [(a, 0.0)], [(b, 0.0)]
        # a short tall fin gets a sloping skirt at both ends
        if length < H / 5 and H > 8:
            for w in (min(6.0, H / 5), min(3.0, H / 10)):
                ha, hb = 0.6 * float(f["z"][0]), 0.6 * float(f["z"][-1])
                if len(left) == 1 and W.clear(a - w, a, y0, y1) > ha:
                    left = [(a, ha), (a - w, 0.0)]
                if len(right) == 1 and W.clear(b, b + w, y0, y1) > hb:
                    right = [(b + w, 0.0), (b, hb)]
        poly = left + right + list(zip(f["s"][::-1], f["z"][::-1]))
        out.append(_piece("fin", "x", poly, y0, y1))
        # foot: strips on both sides, as wide as there is room
        if H > 2.5 * fh:
            n = max(1, int(round(length / 5)))
            xs = np.linspace(a, b, n + 1)
            xs[0] -= next((e for e in (T["foot"], T["foot"] / 2, 0) if W.clear(a - e, a, y0, y1) > fh), 0)
            xs[-1] += next((e for e in (T["foot"], T["foot"] / 2, 0) if W.clear(b, b + e, y0, y1) > fh), 0)
            strips = []
            for x0, x1 in zip(xs[:-1], xs[1:]):
                wl, wr = (next((w for w in (T["foot"], T["foot"] * 0.75, T["foot"] / 2, T["foot"] / 4) if W.clear(x0, x1, *((y0 - w, y0) if sd < 0 else (y1, y1 + w))) > fh), 0)
                          for sd in (-1, 1))
                if strips and strips[-1][2:] == [wl, wr]:
                    strips[-1][1] = x1
                else:
                    strips.append([x0, x1, wl, wr])
            for x0, x1, wl, wr in strips:
                out.append(_piece("foot", "x", [(x0, 0), (x1, 0), (x1, fh), (x0, fh)], y0 - wl, y1 + wr))
        if opt["teeth"]:
            out += _teeth(W, f, y0, y1, gap)
    out += _ties(W, fins, t)
    return out


def _posts(f):
    """Places along a fin for ties and braces."""
    n = max(1, round((f["b"] - f["a"]) / T["tie_every"]))
    return list(np.linspace(f["a"], f["b"], n + 1))


def _teeth(W, f, y0, y1, gap):
    out, w = [], min(T["tooth"], (f["b"] - f["a"]) / 3)
    n = max(2, int(round((f["b"] - f["a"]) / T["tooth_every"])) + 1) if f["b"] - f["a"] > 4 else 1
    m = min(1.0, (f["b"] - f["a"] - w) / 2)
    xs = np.linspace(f["a"] + m, f["b"] - m - w, n) if n > 1 else [(f["a"] + f["b"] - w) / 2]
    for x in xs:
        lo = float(np.interp([x, x + w], f["s"], f["z"]).min())
        i0, i1 = W.rows(x, x + w)
        j0, j1 = W.cols(y0, y1)
        box = W.L[i0:i1 + 1, j0:j1 + 1]
        if not box.size or not W.seen[i0:i1 + 1, j0:j1 + 1].all():
            continue
        roof = float(box.min())
        if W.R.flat:
            roof = min(roof, W.zb)
        else:
            roof -= 0.02
        if lo + 0.02 < roof < lo + gap + 1.3:
            out.append(_piece("tooth", "x", [(x, lo - 0.3), (x + w, lo - 0.3), (x + w, roof), (x, roof)], y0, y1))
    return out


def _ties(W, fins, t):
    """Tall fins hold on to their neighbour (a small pointed arch between them); one without a neighbour gets buttresses."""
    out = []
    fins = sorted(fins, key=lambda f: (f["y"], f["a"]))
    tied = set()
    for i, f in enumerate(fins):
        if f["h"] < T["slender"] * t:
            continue
        nb = [k for k in fins if k["y"] > f["y"] + t and min(f["b"], k["b"]) - max(f["a"], k["a"]) > 2]
        if not nb:
            continue
        ymin = min(k["y"] for k in nb)
        for k in [k for k in nb if k["y"] < ymin + 0.1]:
            ya, yb = f["y"] + t / 2, k["y"] - t / 2
            w = yb - ya
            if w > T["spacing_max"] + 5:
                continue
            a, b = max(f["a"], k["a"]), min(f["b"], k["b"])
            for x in _posts(f):
                x0 = min(max(x - t / 2, a), b - t)
                if x0 < a - 1e-6:
                    continue
                roof = min(W.clear(x0, x0 + t, ya, yb), float(np.interp(x0, f["s"], f["z"])), float(np.interp(x0, k["s"], k["z"])))
                size = w / 2 + T["tie_band"]
                z = roof - 0.5 - size
                while z > 5:
                    out.append(_piece("tie", "y", [(yb + 0.2, z - 0.2), (yb + 0.2, z + size), (ya - 0.2, z + size), (ya - 0.2, z - 0.2),
                                                   ((ya + yb) / 2, z + w / 2)][::-1], x0, x0 + t))
                    tied |= {id(f), id(k)}
                    z -= max(T["tie_step"], size + 4)
    for f in fins:
        if id(f) in tied or f["h"] < T["slender"] * t:
            continue
        for x in _posts(f):
            x0 = min(max(x - t / 2, f["a"]), f["b"] - t)
            h = 0.75 * float(np.interp(x0 + t / 2, f["s"], f["z"]))
            for sd in (-1, 1):
                face = f["y"] + sd * t / 2
                for w in (h / 4, h / 6, h / 9):
                    w = min(w, 10.0)
                    steps = np.linspace(0, w, 7)
                    if all(W.clear(x0, x0 + t, *sorted((face + sd * d0, face + sd * d1))) > h * (1 - d0 / w) for d0, d1 in zip(steps[:-1], steps[1:])):
                        q = [(face - sd * 0.2, 0.0), (face + sd * w, 0.0), (face + sd * w, 0.6), (face - sd * 0.2, h)]
                        out.append(_piece("brace", "y", q if sd > 0 else q[::-1], x0, x0 + t))
                        break
    return out


def _turn(ang, x, y):
    c, s = math.cos(ang), math.sin(ang)
    return x * c - y * s, x * s + y * c


def solid(piece, ang):
    """The piece as a CAD solid (print coordinates of the plan)."""
    import cadquery as cq

    def wire(poly):
        pts = []
        for a, z in poly:
            x, y = (a, piece["lo"]) if piece["along"] == "x" else (piece["lo"], a)
            pts.append(cq.Vector(*_turn(ang, x, y), z))
        return cq.Wire.makePolygon(pts, close=True)
    d = piece["hi"] - piece["lo"]
    v = _turn(ang, 0, d) if piece["along"] == "x" else _turn(ang, d, 0)
    return cq.Solid.extrudeLinear(cq.Face.makeFromWires(wire(piece["poly"])), cq.Vector(v[0], v[1], 0))


def _mesh(piece, ang):
    """(V, T) closed mesh of the piece, outward winding."""
    p = np.array(piece["poly"])
    n = len(p)
    if piece["kind"] == "fin":
        from .printing import body_mesh
        V, F = body_mesh(solid(piece, ang), 0.05, 0.3)
    else:                               # star-shaped from its first corner: a fan does it
        cap = [(0, i, i + 1) for i in range(1, n - 1)]
        F = [(c, b, a) for a, b, c in cap] + [(a + n, b + n, c + n) for a, b, c in cap]
        for i in range(n):
            j = (i + 1) % n
            F += [(i, j, j + n), (i, j + n, i + n)]
        F = np.array(F)
        V = np.zeros((2 * n, 3))
        for k, y in enumerate((piece["lo"], piece["hi"])):
            x, w = (p[:, 0], np.full(n, y)) if piece["along"] == "x" else (np.full(n, y), p[:, 0])
            V[k * n:(k + 1) * n, 0], V[k * n:(k + 1) * n, 1] = _turn(ang, x, w)
            V[k * n:(k + 1) * n, 2] = p[:, 1]
    a, b, c = V[F[:, 0]], V[F[:, 1]], V[F[:, 2]]
    if float(np.einsum("ij,ij->i", a, np.cross(b, c)).sum()) < 0:
        F = F[:, [0, 2, 1]]
    return V, F


def mesh_volume(V, F):
    a, b, c = V[F[:, 0]], V[F[:, 1]], V[F[:, 2]]
    o = V.mean(0) if len(V) else 0
    return float(np.einsum("ij,ij->i", a - o, np.cross(b - o, c - o)).sum()) / 6


def _join(meshes):
    if not meshes:
        return np.zeros((0, 3)), np.zeros((0, 3), dtype=np.int64)
    V, F, k = [], [], 0
    for v, f in meshes:
        V.append(v)
        F.append(np.asarray(f) + k)
        k += len(v)
    return np.vstack(V), np.vstack(F)


def _columns(mask, W, z0, z1, ang):
    """Boxes over a cell mask, z0..z1 (support blocker / bridge direction area): stretches along x, equal neighbours merged."""
    g, out, open_ = W.g, [], {}
    for j in range(g.ny + 1):
        now = set(_runs(mask[:, j])) if j < g.ny else set()
        for r in [r for r in open_ if r not in now]:
            out.append((r, open_.pop(r), j - 1))
        for r in now:
            open_.setdefault(r, j)
    ms = []
    for (a, b), j0, j1 in out:
        x0, x1 = g.x0 + (a - 0.55) * g.h, g.x0 + (b + 0.55) * g.h
        ms.append(_mesh(_piece("area", "x", [(x0, z0), (x1, z0), (x1, z1), (x0, z1)], g.y0 + (j0 - 0.55) * g.h, g.y0 + (j1 + 0.55) * g.h), ang))
    return ms


# ------------------------------------------------------------------ side fins: steady a tall thin part without touching it

def _narrow(P):
    """(narrowest width of the outline seen from above, direction along it)"""
    from scipy.spatial import ConvexHull
    try:
        H = P[ConvexHull(P[:, :2], qhull_options="QJ").vertices][:, :2]
    except Exception:
        return 0.0, np.array([1.0, 0.0])
    best = None
    for a, b in zip(H, np.roll(H, -1, 0)):
        d = b - a
        n = math.hypot(*d)
        if n < 1e-6:
            continue
        d = d / n
        q = H @ np.array([-d[1], d[0]])
        w = float(q.max() - q.min())
        if best is None or w < best[0] - 1e-6:
            best = (w, d)
    return best


def _quad(piece, ang):
    """Outline of a piece from above (4 points)."""
    e = [p[0] for p in piece["poly"]]
    a, b, lo, hi = min(e), max(e), piece["lo"], piece["hi"]
    q = [(a, lo), (b, lo), (b, hi), (a, hi)] if piece["along"] == "x" else [(lo, a), (hi, a), (hi, b), (lo, b)]
    return np.array([_turn(ang, x, y) for x, y in q])


def _apart(A, B, d):
    """Two convex outlines are at least d apart (along a side of one of them)."""
    for Q in (A, B):
        for p, q in zip(Q, np.roll(Q, -1, 0)):
            n = np.array([q[1] - p[1], p[0] - q[0]])
            n = n / max(math.hypot(*n), 1e-9)
            a, b = A @ n, B @ n
            if a.min() > b.max() + d or b.min() > a.max() + d:
                return True
    return False


def tall(P):
    """The part would sway or tip while it prints: (needs side fins, height, width, direction)."""
    H = float(P[:, 2].max())
    if H < T["tall"]:
        return False, H, 0.0, None
    w, d = _narrow(P)
    return H >= T["tall_ratio"] * max(w, 1e-6), H, w, d


def _side_fins(P, tri, t, opt, ls, others):
    """[(piece, angle)] of the side fins of a part, and how many: pairs opposite each other. `others` = the pieces already there."""
    need, H, _w, d = tall(P)
    if not need:
        return [], 0
    ang = math.atan2(d[1], d[0]) % math.pi
    taken = [_quad(p, a) for p, a in others]
    out, count = [], 0
    u = P[:, :2] @ np.array([math.cos(ang), math.sin(ang)])
    post = H >= T["tall_ratio"] * float(u.max() - u.min())         # thin both ways: held on all four sides, by slimmer fins
    for turn in (0.0, math.pi / 2) if post else (0.0,):
        a = ang + turn
        c, s = math.cos(a), math.sin(a)
        X, Y = P[:, 0] * c + P[:, 1] * s, -P[:, 0] * s + P[:, 1] * c
        hb = min(T["side_height"] * H, T["side_max"])
        half = min(8.0, max(4.0, 0.08 * hb), 4.2 if post else 8.0)      # of the plate across the fin, at its foot
        x0, x1 = float(X.min()), float(X.max())
        L = x1 - x0
        h = 0.5 if L < 400 else 1.0
        g = _Grid(0.0, (x0 - 10, 0.0), (x1 + 10, hb), h)
        # how far the part reaches out on either side, at every place along it and every height
        E = {sg: -_raster(g, np.column_stack([X, P[:, 2], -sg * Y]), tri)[0] for sg in (1, -1)}
        n = 1 if L < 30 else max(2, math.ceil(L / T["side_every"]))
        inset = min(L / 2, max(5.0, 0.1 * L))
        for want in np.linspace(x0 + inset, x1 - inset, n) if n > 1 else [(x0 + x1) / 2]:
            slack = L / max(n - 1, 1) * 0.35 if n > 1 else L * 0.3
            best = None
            for x in want + np.arange(-math.floor(slack), math.floor(slack) + 0.5, 1.0):
                if not x0 + t <= x <= x1 - t:
                    continue
                got = [_side_place(g, E[sg], x, half, t) for sg in (1, -1)]
                if None in got:
                    continue
                rank = min(got[0][1], got[1][1]) - 0.3 * abs(x - want) / max(slack, 1)
                if best is not None and rank <= best[0]:
                    continue
                ps = [(p, a) for sg, (at, _c) in zip((1, -1), got) for p in _buttress(x, sg, at + opt["clear"], hb, half, t, ls)]
                if all(_apart(q, _quad(p, a), T["side"]) for q in taken for p, a in ps):
                    best = (rank, ps)
            if best is not None:
                out += best[1]
                taken += [_quad(p, a) for p, a in best[1]]
                count += 2
    return out, count


SIDE_BACK = 4.0         # the plate across a side fin stands this far behind its front edge


def _side_place(g, E, x, half, t):
    """(how far out the part reaches here, share of the height at which it is there) or None: nothing to lean on, or something in the way."""
    def cols(w):
        return slice(max(0, int(math.floor((x - w - g.x0) / g.h))), int(math.ceil((x + w - g.x0) / g.h)) + 1)
    near = E[cols(t / 2 + T["foot"] + T["side"])]
    if not np.isfinite(near).any():
        return None
    at = float(near.max())
    if float(E[cols(half + T["foot"] + T["side"])].max()) > at + SIDE_BACK - T["side"]:
        return None
    face = E[cols(t / 2 - g.h)].min(0) > at - 0.15
    if face.mean() < 0.5 or face[int(0.7 * len(face)):].mean() < 0.5:
        return None
    return at, float(face.mean())


def _buttress(x, sg, y, hb, half, t, ls):
    """A side fin at x along the part whose front edge is y out on side sg: a web that gets deeper downwards and a plate across it."""
    deep, w = min(30.0, max(10.0, hb / 4)), (half, 2.5)
    fh = max(T["foot_layers"] * ls.h, 0.3)
    web = [(0.8, 0.0), (deep, 0.0), (deep, 1.0), (SIDE_BACK + t + 0.8, hb), (0.0, hb), (0.0, 1.2)]     # (first layers a little back: they squeeze out)
    foot = [(1.2, 0.0), (deep + T["foot"], 0.0), (deep + T["foot"], fh), (1.2, fh)]

    def out(poly):
        return [(sg * (y + q), z) for q, z in poly][::sg]
    f = T["foot"]
    back = sorted((sg * (y + SIDE_BACK), sg * (y + SIDE_BACK + t)))
    return [_piece("side", "y", out(web), x - t / 2, x + t / 2), _piece("foot", "y", out(foot), x - t / 2 - f, x + t / 2 + f),
            _piece("side", "x", [(x - w[0], 0.0), (x + w[0], 0.0), (x + w[0], 1.0), (x + w[1], hb), (x - w[1], hb), (x - w[0], 1.0)], *back),
            _piece("foot", "x", [(x - w[0] - f, 0.0), (x + w[0] + f, 0.0), (x + w[0] + f, fh), (x - w[0] - f, fh)], back[0] - f, back[1] + f)]


# ------------------------------------------------------------------ the plan

def plan(project, state, layers=None) -> dict | None:
    """Fins of everything on the plates, None when they are off:

    {"items": {key: {"anchor": occurrence that carries them, "parts": [ids], "V", "F" (all fins, one mesh of closed prisms), "volume" mm3,
               "pieces": [(piece, angle)], "blockers": [mesh], "enforcers": [mesh] (what is left to slicer supports), "bridges": [(mesh, degrees)], "lo", "hi"}},
     "bodies": {id: {"name", "need" mm2, "spots", "fins", "volume", "left" mm2, "why": [text], "off", "regions": {index: {...}}}}}

    `layers` = {part id: layer height} of the slicer settings that will be used ("first": first layer height)."""
    opt = options(project)
    if opt is None:
        return None
    from . import printing
    base = without(project)
    facts = printing.check_facts(base, state)[1]
    key = hashlib.sha1(json.dumps([opt, layers], sort_keys=True).encode()).hexdigest()
    store = facts.setdefault("fins", {})
    if key not in store:
        if len(store) > 8:
            store.clear()
        store[key] = _plan(base, state, opt, layers or {})
    return store[key]


def needed(r) -> bool:
    from .slicing import rules
    return rules.needs_support(r)


def _measured(r, P, tri, in_group):
    """A region of the check with its span taken from its corners. The check measures between triangle centres, so a plain
    rectangular ceiling (two triangles) counts as 0 mm across there."""
    from . import printing
    if r["kind"] == "low":
        return r
    kind, span = printing._region_kind({"pts": P[np.unique(tri[r["tris"]])], "flat": r["flat"], "a": r["a"]}, in_group, 0.0)
    return dict(r, kind=kind, span=span)


def _plan(project, state, opt, layers):
    from . import printing
    from .slicing import facts as sf
    pr = printing.printer_of(project)
    res, known = printing.check_facts(project, state)
    lay = res["layout"]
    meshes = {k: b["mesh"] for k, b in known["bodies"].items()}
    parts = {p["id"]: p for p in sf.of(project, state)["parts"]}
    shapes = {o["id"]: o for o in printing.print_occurrences(project, state)}
    groups = {}
    for oid, b in lay["bodies"].items():
        if oid not in meshes:
            continue
        groups.setdefault(b.get("inPlace") or oid, []).append(oid)
    anchor = {g["id"]: g["keyOcc"] for g in lay.get("inPlace") or []}
    items, bodies = {}, {}
    bed = pr["bed"]
    t = T["lines"] * T["line"] * pr["nozzle"]
    for key, members in groups.items():
        want = {}
        for oid in members:
            rec = bodies[oid] = {"name": shapes[oid]["name"], "need": 0.0, "spots": 0, "fins": 0, "volume": 0.0, "left": 0.0, "why": [], "side": 0, "side_volume": 0.0,
                                 "off": oid in opt["off"] or shapes[oid]["body"] in opt["off"], "regions": {}}
            if oid in parts and any(r["a"] >= T["left_area"] and r["kind"] != "low" for r in parts[oid]["regions"]):
                want[oid] = parts[oid]["regions"]
        lone = members[0] if len(members) == 1 and not bodies[members[0]]["off"] else None
        if not want and (lone is None or max(lay["bodies"][lone]["size"][2], 0) < T["tall"]):
            continue
        Vs, Fs, own, off, k = [], [], [], {}, 0
        for n, oid in enumerate(members):
            V, F = meshes[oid]          # (a new mesh could differ: the regions name triangles of this one)
            M = np.asarray(lay["bodies"][oid]["m"], float).reshape(4, 4)
            Vs.append(V @ M[:3, :3].T + M[:3, 3])
            Fs.append(F + k)
            off[oid] = sum(len(x) for x in own)
            own.append(np.full(len(F), n))
            k += len(V)
        P, tri, own = np.vstack(Vs), np.vstack(Fs), np.concatenate(own)
        anc = anchor.get(key, members[0])
        shift = np.asarray(lay["bodies"][anc]["m"], float).reshape(4, 4)[:3, 3] * [1, 1, 0]
        P = P - shift
        it = {"anchor": anc, "parts": members, "pieces": [], "meshes": [], "blockers": [], "enforcers": [], "bridges": []}
        for oid, regs in want.items():
            rec = bodies[oid]
            ls = Layers(float((layers or {}).get(oid) or pr["layer"]), layers.get("first"))
            n = opt["gaps"].get(oid) or opt["gaps"].get(shapes[oid]["body"]) or opt["gap"] or max(T["gap"], math.ceil(T["gap_min"] / ls.h - 1e-6))
            for i, r in enumerate(regs):
                tris = np.asarray(r["tris"]) + off[oid]
                r = _measured(dict(r, tris=tris), P, tri, len(members) > 1)
                if not needed(r) and not (r["kind"] == "bridge" and r["a"] >= T["left_area"] and r["span"] >= 1.5):
                    continue
                R = _Region(P, tri, tris, r["flat"] > 0.9 * r["a"])
                a = ledge(P, tri, R)
                if a < T["left_area"]:          # narrow, and the part holds it on both sides: it prints by itself
                    if needed(r):
                        rec["regions"][i] = {"a": r["a"], "fins": 0, "left": 0.0, "served": True, "why": ""}
                    continue
                if not needed(r):
                    r = dict(r, a=a)
                rec["need"] += r["a"]
                rec["spots"] += 1
                if rec["off"]:
                    continue
                rec["regions"][i] = _serve(P, tri, own, R, r, ls, n * ls.h, t, opt, len(members) > 1, it, rec)
        if lone is not None and opt["steady"]:
            ps, k = _side_fins(P, tri, t, opt, Layers(float((layers or {}).get(lone) or pr["layer"])), it["pieces"])
            ms = [_mesh(p, a) for p, a in ps]
            size = np.ptp(np.vstack([P, *(m[0] for m in ms)]), axis=0)
            if k and all(size[i] <= bed[i] for i in (0, 1)):
                it["pieces"] += ps
                it["meshes"] += ms
                bodies[lone].update(side=k, side_volume=sum(mesh_volume(*m) for m in ms))
        if it["meshes"]:
            V, F = _join(it.pop("meshes"))
            it.update(V=V, F=F, volume=mesh_volume(V, F), lo=V.min(0), hi=V.max(0))
            items[key] = it
    return {"items": items, "bodies": {k: bodies[k] for k in shapes if k in bodies}, "options": opt, "width": t}


def _serve(P, tri, own, R, r, ls, gap, t, opt, group, it, rec):
    """Fins for one spot, added to the item; returns what the check needs to know about it."""
    got = {"a": r["a"], "fins": 0, "left": r["a"], "served": False, "why": ""}
    if R.zlo > T["max_height"]:
        got["why"] = f"{R.zlo:.0f} mm above the bed is too high for thin fins"
        W = _Work(P, tri, own, R, 0.0, ls, gap, group)
        it["enforcers"] += _columns(W.need, W, R.zlo - ls.h, R.zhi + 3 * ls.h, 0.0)
    else:
        best = _region_fins(P, tri, own, R, ls, gap, t, opt, group)
        W = best["W"]
        W.held = best["held"]
        h2 = W.g.h ** 2
        need, left = float(W.need.sum()) * h2, float(best["left"].sum()) * h2
        if left > 0:
            miss = best["left"]
            hidden, joint = float((miss & ~W.seen).sum()) * h2, float((miss & W.joint).sum()) * h2
            got["why"] = ("next to a joint that prints in place" if joint > 0.5 * left else
                          "above another surface of the part, a fin can't stand there" if hidden > 0.5 * left else "no room for a fin")
        good = best["fins"] and (need - left) >= T["worth"] * need
        rest = best["left"] if good else W.need
        if rest.any():
            it["enforcers"] += _columns(rest, W, R.zlo - ls.h, R.zhi + 3 * ls.h, best["ang"])
        if good:
            ang = best["ang"]
            ps = _pieces(W, best["fins"], t, gap, ls, opt)
            ms = [_mesh(p, ang) for p in ps]
            it["pieces"] += [(p, ang) for p in ps]
            it["meshes"] += ms
            it["blockers"] += _columns(best["ok"] | W.held, W, 0.0, R.zhi + 3 * ls.h, ang)
            if best["bridge"] is not None and R.flat:
                deg = math.degrees(best["bridge"]) % 180
                it["bridges"].append((_join(_columns(W.need, W, R.zlo - ls.h, R.zlo + 2 * ls.h, ang)), deg))
            got.update(fins=len(best["fins"]), left=left * r["a"] / max(need, 1e-9), served=left <= 0)
            rec["fins"] += got["fins"]
            rec["volume"] += sum(mesh_volume(*m) for m in ms)
    if not got["served"]:
        rec["left"] += got["left"]
        if got["why"] and got["why"] not in rec["why"]:
            rec["why"].append(got["why"])
    return got


def placed(pl, lay) -> dict:
    """{item key: offset (3)} of the fins on the plates of a layout."""
    out = {}
    for key, it in ((pl or {}).get("items") or {}).items():
        b = lay["bodies"].get(it["anchor"])
        if b is not None:
            m = b["m"]
            out[key] = np.array([m[3], m[7], 0.0])
    return out


# ------------------------------------------------------------------ words

def unheld(part, regions):
    """The spots of a part (rules / check facts) that still need slicer supports when its fins are on: `part` = its entry in the plan."""
    if part is None or part["off"]:
        return [r for r in regions if needed(r)]
    out = []
    for i, r in enumerate(regions):
        f = part["regions"].get(i)
        if f is None:
            if needed(r):
                out.append(r)
        elif not f["served"]:
            out.append(dict(r, a=f["left"], kind="overhang"))
    return out


def summary(pl, density=None) -> dict:
    """What the panel and the command line show: {"fins" (under overhangs), "side" (side fins), "grams", "text",
    "parts": [{id, name, fins, side, grams, left, off, text}]}."""
    from .sim.materials import MATERIALS
    rho = density or MATERIALS["PLA"]["density"]
    rows, total, vol, side = [], 0, 0.0, 0
    for bid, b in pl["bodies"].items():
        if not b["spots"] and not b["side"]:
            continue
        g = b["volume"] / 1000 * rho
        why = "; ".join(b["why"])
        if b["off"]:
            text = "No fins: slicer supports"
        elif not b["spots"]:
            text = ""
        elif not b["left"]:
            text = f"{b['fins']} fin{'s' if b['fins'] != 1 else ''}, {g:.1f} g"
        elif b["fins"]:
            text = f"{b['fins']} fin{'s' if b['fins'] != 1 else ''}, {g:.1f} g; {b['left']:.0f} mm² keeps slicer supports: {why}"
        else:
            text = f"Keeps slicer supports: {why}"
        if b["side"]:
            gs = b["side_volume"] / 1000 * rho
            text += ("; " if text else "") + f"{b['side']} side fins keep this tall, thin part from swaying, {gs:.1f} g"
            g += gs
        rows.append({"id": bid, "name": b["name"], "fins": b["fins"], "side": b["side"], "grams": round(g, 2), "left": round(b["left"], 1),
                     "off": b["off"], "text": text})
        total += b["fins"]
        side += b["side"]
        vol += b["volume"] + b["side_volume"]
    g = vol / 1000 * rho
    n = total + side
    text = "Nothing here needs support" if not rows else f"{n} fin{'s' if n != 1 else ''}, {g:.1f} g" if n else "No fins"
    return {"fins": total, "side": side, "grams": round(g, 2), "text": text, "parts": rows}
