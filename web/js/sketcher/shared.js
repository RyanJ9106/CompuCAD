// Shared constants and 2D helpers of the sketcher parts (split out of sketcher.js, Stage 4.0).
import { entityPolyline } from '../viewer.js';
export const C = {
  free: 0x6cb4ff, fixed: 0xf0f4f8, constr: 0xe0a050, sel: 0xffd43b, hover: 0xff9e3d, bad: 0xe5534b,
  preview: 0x9fd0ff, dim: 0x9fb4c8, projected: 0xc58ae0,
};
export const GLYPH = { horizontal: 'H', vertical: 'V', parallel: '∥', perpendicular: '⊥', equal: '=', tangent: 'T', concentric: '◎',
  midpoint: 'M', fix: '⊕', symmetric: '⟷', collinear: '⋯', pointOnLine: '•', pointOnCircle: '•', coincident: null };
export const DIM_TYPES = new Set(['distance', 'hdistance', 'vdistance', 'length', 'radius', 'diameter', 'angle']);
export const fmt = (v) => (Math.abs(v) < 1e-9 ? 0 : +v.toFixed(3)).toString();

// ------------------------------------------------------------- 2D geometry helpers
export function sub2(a, b) { return [a[0] - b[0], a[1] - b[1]]; }
export function norm2(a) { const l = Math.hypot(a[0], a[1]) || 1; return [a[0] / l, a[1] / l]; }

export function curveOf(e, pts) {
  if (e.type === 'line') return { kind: 'line', a: pts[e.p1], b: pts[e.p2] };
  const c = pts[e.c];
  if (e.type === 'circle') return { kind: 'circle', c, r: e.r, full: true };
  const r = Math.hypot(pts[e.p1][0] - c[0], pts[e.p1][1] - c[1]);
  return { kind: 'circle', c, r, full: false, a1: Math.atan2(pts[e.p1][1] - c[1], pts[e.p1][0] - c[0]), a2: Math.atan2(pts[e.p2][1] - c[1], pts[e.p2][0] - c[0]) };
}

export function onArc(cv, p) {
  if (cv.full) return true;
  const N = (x) => ((x % (2 * Math.PI)) + 2 * Math.PI) % (2 * Math.PI);
  const t = N(Math.atan2(p[1] - cv.c[1], p[0] - cv.c[0]) - cv.a1);
  return t <= N(cv.a2 - cv.a1) + 1e-9;
}

export function onSeg(cv, p) {
  const dx = cv.b[0] - cv.a[0], dy = cv.b[1] - cv.a[1];
  const t = ((p[0] - cv.a[0]) * dx + (p[1] - cv.a[1]) * dy) / (dx * dx + dy * dy);
  return t >= -1e-9 && t <= 1 + 1e-9;
}

// intersections of entity o with entity e (points on both, using bounded segments/arcs)
export const ANALYTIC = new Set(['line', 'circle', 'arc']);

export function nearestOnPolyline(poly, p) {
  let best = null, bd = Infinity;
  for (let i = 1; i < poly.length; i++) {
    const a = poly[i - 1], b = poly[i]; if (!a || !b) continue;
    const dx = b[0] - a[0], dy = b[1] - a[1], l2 = dx * dx + dy * dy;
    const t = l2 ? Math.max(0, Math.min(1, ((p[0] - a[0]) * dx + (p[1] - a[1]) * dy) / l2)) : 0;
    const q = [a[0] + t * dx, a[1] + t * dy]; const d = Math.hypot(q[0] - p[0], q[1] - p[1]);
    if (d < bd) { bd = d; best = q; }
  }
  return best;
}

// segment/segment intersections of two polylines
export function polyIntersections(A, B) {
  const out = [];
  for (let i = 1; i < A.length; i++) for (let j = 1; j < B.length; j++) {
    const p = A[i - 1], r = sub2(A[i], p), q = B[j - 1], s = sub2(B[j], q);
    const den = r[0] * s[1] - r[1] * s[0]; if (Math.abs(den) < 1e-14) continue;
    const qp = sub2(q, p);
    const t = (qp[0] * s[1] - qp[1] * s[0]) / den, u = (qp[0] * r[1] - qp[1] * r[0]) / den;
    if (t >= -1e-9 && t <= 1 + 1e-9 && u >= -1e-9 && u <= 1 + 1e-9) {
      const x = [p[0] + t * r[0], p[1] + t * r[1]];
      if (!out.some((o) => Math.hypot(o[0] - x[0], o[1] - x[1]) < 1e-6)) out.push(x);
    }
  }
  return out;
}

// intersections of unbounded offset curves {kind:'line', a, b} | {kind:'circle', c, r}
export function infIntersect(s1, s2) {
  if (s1.kind === 'line' && s2.kind === 'line') {
    const r = sub2(s1.b, s1.a), s = sub2(s2.b, s2.a); const den = r[0] * s[1] - r[1] * s[0];
    if (Math.abs(den) < 1e-12) return [];
    const qp = sub2(s2.a, s1.a); const t = (qp[0] * s[1] - qp[1] * s[0]) / den;
    return [[s1.a[0] + t * r[0], s1.a[1] + t * r[1]]];
  }
  if (s1.kind === 'line' || s2.kind === 'line') {
    const L = s1.kind === 'line' ? s1 : s2, Cc = s1.kind === 'line' ? s2 : s1;
    return lineCircle(L.a, sub2(L.b, L.a), Cc.c, Cc.r).map((t) => [L.a[0] + t * (L.b[0] - L.a[0]), L.a[1] + t * (L.b[1] - L.a[1])]);
  }
  const d = Math.hypot(s2.c[0] - s1.c[0], s2.c[1] - s1.c[1]);
  if (d < 1e-12 || d > s1.r + s2.r || d < Math.abs(s1.r - s2.r)) return [];
  const a = (s1.r * s1.r - s2.r * s2.r + d * d) / (2 * d), h = Math.sqrt(Math.max(s1.r * s1.r - a * a, 0));
  const ex = (s2.c[0] - s1.c[0]) / d, ey = (s2.c[1] - s1.c[1]) / d, mx = s1.c[0] + a * ex, my = s1.c[1] + a * ey;
  return [[mx + h * ey, my - h * ex], [mx - h * ey, my + h * ex]];
}

// parameters t of p0 + t*dir hitting a circle (c, r)
export function lineCircle(p0, dir, c, r) {
  const fx = p0[0] - c[0], fy = p0[1] - c[1];
  const a = dir[0] * dir[0] + dir[1] * dir[1], b = 2 * (fx * dir[0] + fy * dir[1]), cc = fx * fx + fy * fy - r * r;
  const disc = b * b - 4 * a * cc; if (disc < 0 || a < 1e-18) return [];
  const s = Math.sqrt(disc); return [(-b - s) / (2 * a), (-b + s) / (2 * a)];
}

// distances t >= 0 along a ray (from, unit dir) at which it meets the bounded entity o
export function rayHits(from, dir, o, pts) {
  if (!ANALYTIC.has(o.type)) {
    const far = [from[0] + dir[0] * 1e5, from[1] + dir[1] * 1e5];
    return polyIntersections([from, far], entityPolyline(o, pts).filter(Boolean)).map((p) => (p[0] - from[0]) * dir[0] + (p[1] - from[1]) * dir[1]);
  }
  const cv = curveOf(o, pts);
  if (cv.kind === 'line') {
    const s = sub2(cv.b, cv.a); const den = dir[0] * s[1] - dir[1] * s[0];
    if (Math.abs(den) < 1e-12) return [];
    const qp = sub2(cv.a, from);
    const t = (qp[0] * s[1] - qp[1] * s[0]) / den, u = (qp[0] * dir[1] - qp[1] * dir[0]) / den;
    return u >= -1e-9 && u <= 1 + 1e-9 ? [t] : [];
  }
  return lineCircle(from, dir, cv.c, cv.r).filter((t) => onArc(cv, [from[0] + t * dir[0], from[1] + t * dir[1]]));
}

export function intersections(o, e, pts) {
  if (!ANALYTIC.has(o.type) || !ANALYTIC.has(e.type)) return polyIntersections(entityPolyline(o, pts).filter(Boolean), entityPolyline(e, pts).filter(Boolean));
  const A = curveOf(o, pts), B = curveOf(e, pts);
  let res = [];
  if (A.kind === 'line' && B.kind === 'line') {
    const [x1, y1] = A.a, [x2, y2] = A.b, [x3, y3] = B.a, [x4, y4] = B.b;
    const d = (x1 - x2) * (y3 - y4) - (y1 - y2) * (x3 - x4);
    if (Math.abs(d) < 1e-12) return [];
    const t = ((x1 - x3) * (y3 - y4) - (y1 - y3) * (x3 - x4)) / d;
    res = [[x1 + t * (x2 - x1), y1 + t * (y2 - y1)]];
  } else if (A.kind === 'line' || B.kind === 'line') {
    const L = A.kind === 'line' ? A : B, Cc = A.kind === 'line' ? B : A;
    const dx = L.b[0] - L.a[0], dy = L.b[1] - L.a[1];
    const fx = L.a[0] - Cc.c[0], fy = L.a[1] - Cc.c[1];
    const a = dx * dx + dy * dy, b = 2 * (fx * dx + fy * dy), c = fx * fx + fy * fy - Cc.r * Cc.r;
    const disc = b * b - 4 * a * c;
    if (disc < 0) return [];
    const s = Math.sqrt(disc);
    res = [(-b - s) / (2 * a), (-b + s) / (2 * a)].map((t) => [L.a[0] + t * dx, L.a[1] + t * dy]);
  } else {
    const d = Math.hypot(B.c[0] - A.c[0], B.c[1] - A.c[1]);
    if (d < 1e-12 || d > A.r + B.r || d < Math.abs(A.r - B.r)) return [];
    const a = (A.r * A.r - B.r * B.r + d * d) / (2 * d);
    const h = Math.sqrt(Math.max(A.r * A.r - a * a, 0));
    const mx = A.c[0] + a * (B.c[0] - A.c[0]) / d, my = A.c[1] + a * (B.c[1] - A.c[1]) / d;
    res = [[mx + h * (B.c[1] - A.c[1]) / d, my - h * (B.c[0] - A.c[0]) / d], [mx - h * (B.c[1] - A.c[1]) / d, my + h * (B.c[0] - A.c[0]) / d]];
  }
  const ok = (cv, p) => (cv.kind === 'line' ? onSeg(cv, p) : onArc(cv, p));
  return res.filter((p) => ok(A, p) && ok(B, p));
}
