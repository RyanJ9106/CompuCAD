// Sketch geometry helpers shared by the viewer, the sketcher and main (polylines, splines, plane bases).
import * as THREE from 'three';
import { decodeF32, decodeU32 } from '../api.js';

export function distSeg(px, py, ax, ay, bx, by) {
  const dx = bx - ax, dy = by - ay;
  const l2 = dx * dx + dy * dy;
  let t = l2 ? ((px - ax) * dx + (py - ay) * dy) / l2 : 0;
  t = Math.max(0, Math.min(1, t));
  return Math.hypot(px - (ax + t * dx), py - (ay + t * dy));
}

export function planeBasis(pl) {
  return {
    o: new THREE.Vector3(...pl.origin), x: new THREE.Vector3(...pl.xDir),
    y: new THREE.Vector3(...pl.yDir), n: new THREE.Vector3(...pl.normal),
  };
}

export function to3(basis, u, v) {
  return basis.o.clone().addScaledVector(basis.x, u).addScaledVector(basis.y, v);
}

export function regionMesh(r, color, opacity) {
  const g = new THREE.BufferGeometry();
  g.setAttribute('position', new THREE.BufferAttribute(decodeF32(r.mesh.pos), 3));
  g.setIndex(new THREE.BufferAttribute(decodeU32(r.mesh.idx), 1));
  return new THREE.Mesh(g, new THREE.MeshBasicMaterial({ color, transparent: true, opacity, side: THREE.DoubleSide, depthWrite: false, polygonOffset: true, polygonOffsetFactor: -1 }));
}

export function arcPoints(c, a, b, n = 48) {
  const r = Math.hypot(a[0] - c[0], a[1] - c[1]);
  let a1 = Math.atan2(a[1] - c[1], a[0] - c[0]);
  let a2 = Math.atan2(b[1] - c[1], b[0] - c[0]);
  if (a2 <= a1 + 1e-12) a2 += Math.PI * 2;
  const out = [];
  for (let i = 0; i <= n; i++) { const t = a1 + (a2 - a1) * i / n; out.push([c[0] + r * Math.cos(t), c[1] + r * Math.sin(t)]); }
  return out;
}

// Centripetal Catmull-Rom through fit points -> [{dt, b: [b0, b1, b2, b3]}] cubic Bezier segments.
// Must stay identical to spline_beziers() in cad/sketchgeo.py (the backend builds the same B-spline).
export function splineBeziers(P0, closed) {
  const Q = [];
  for (const p of P0) if (p && (!Q.length || Math.hypot(p[0] - Q[Q.length - 1][0], p[1] - Q[Q.length - 1][1]) > 1e-9)) Q.push(p);
  if (closed && Q.length > 2 && Math.hypot(Q[0][0] - Q[Q.length - 1][0], Q[0][1] - Q[Q.length - 1][1]) < 1e-9) Q.pop();
  const n = Q.length;
  if (n < 2) return [];
  if (closed && n < 3) closed = false;
  const pt = (i) => {
    if (closed) return Q[((i % n) + n) % n];
    if (i < 0) return [2 * Q[0][0] - Q[1][0], 2 * Q[0][1] - Q[1][1]];
    if (i >= n) return [2 * Q[n - 1][0] - Q[n - 2][0], 2 * Q[n - 1][1] - Q[n - 2][1]];
    return Q[i];
  };
  const dt = (i) => { const a = pt(i), b = pt(i + 1); return Math.max(Math.sqrt(Math.hypot(b[0] - a[0], b[1] - a[1])), 1e-6); };
  const tan = (i) => {
    const p0 = pt(i - 1), p1 = pt(i), p2 = pt(i + 1), d0 = dt(i - 1), d1 = dt(i);
    return [0, 1].map((k) => (p1[k] - p0[k]) / d0 - (p2[k] - p0[k]) / (d0 + d1) + (p2[k] - p1[k]) / d1);
  };
  const segs = [];
  for (let i = 0; i < (closed ? n : n - 1); i++) {
    const a = pt(i), b = pt(i + 1), h = dt(i), ta = tan(i), tb = tan(i + 1);
    segs.push({ dt: h, b: [a, [a[0] + ta[0] * h / 3, a[1] + ta[1] * h / 3], [b[0] - tb[0] * h / 3, b[1] - tb[1] * h / 3], b] });
  }
  return segs;
}

export function splinePoints(P, closed, per = 16) {
  const segs = splineBeziers(P, closed);
  const out = [];
  segs.forEach(({ b }, si) => {
    for (let i = si ? 1 : 0; i <= per; i++) {
      const t = i / per, s = 1 - t;
      const w = [s * s * s, 3 * s * s * t, 3 * s * t * t, t * t * t];
      out.push([0, 1].map((k) => w[0] * b[0][k] + w[1] * b[1][k] + w[2] * b[2][k] + w[3] * b[3][k]));
    }
  });
  return out;
}

export function ellipsePoints(c, m, r2, n = 96) {
  const a = Math.hypot(m[0] - c[0], m[1] - c[1]) || 1e-9;
  const d = [(m[0] - c[0]) / a, (m[1] - c[1]) / a], q = [-d[1], d[0]];
  const out = [];
  for (let i = 0; i <= n; i++) { const t = i / n * Math.PI * 2; const x = a * Math.cos(t), y = r2 * Math.sin(t); out.push([c[0] + d[0] * x + q[0] * y, c[1] + d[1] * x + q[1] * y]); }
  return out;
}

// all point ids an entity references (incl. spline fit points)
export function entityPointIds(e) {
  const ids = ['p1', 'p2', 'c', 'p'].map((k) => e[k]).filter(Boolean);
  if (Array.isArray(e.pts)) ids.push(...e.pts);
  return ids;
}

export function entityPolyline(e, pts) {
  if (e.type === 'line') return [pts[e.p1], pts[e.p2]];
  if (e.type === 'circle') { const c = pts[e.c]; const out = []; for (let i = 0; i <= 64; i++) { const t = i / 64 * Math.PI * 2; out.push([c[0] + e.r * Math.cos(t), c[1] + e.r * Math.sin(t)]); } return out; }
  if (e.type === 'arc') return arcPoints(pts[e.c], pts[e.p1], pts[e.p2]);
  if (e.type === 'spline') { const P = (e.pts || []).map((id) => pts[id]); if (P.some((p) => !p)) return [null]; return splinePoints(P, !!e.closed); }
  if (e.type === 'ellipse') { if (!pts[e.c] || !pts[e.p1]) return [null]; return ellipsePoints(pts[e.c], pts[e.p1], +e.r2 || 0); }
  return [];
}

export function buildSketchLines(sk, opts) {
  const grp = new THREE.Group();
  const basis = planeBasis(sk.plane);
  const pts = sk.points || {};
  for (const e of sk.entities || []) {
    if (e.type === 'point') continue;
    const poly = entityPolyline(e, pts);
    if (poly.length < 2 || poly.some((p) => !p)) continue;
    const g = new THREE.BufferGeometry().setFromPoints(poly.map((p) => to3(basis, p[0], p[1])));
    const mat = e.construction
      ? new THREE.LineDashedMaterial({ color: opts.constructionColor, dashSize: 2, gapSize: 1.5 })
      : new THREE.LineBasicMaterial({ color: opts.color });
    const ln = new THREE.Line(g, mat);
    if (e.construction) ln.computeLineDistances();
    grp.add(ln);
  }
  const ptList = (sk.entities || []).filter((e) => e.type === 'point').map((e) => pts[e.p]).filter(Boolean);
  if (ptList.length) {
    grp.add(new THREE.Points(new THREE.BufferGeometry().setFromPoints(ptList.map((p) => to3(basis, p[0], p[1]))),
      new THREE.PointsMaterial({ color: opts.color, size: 6, sizeAttenuation: false })));
  }
  return grp;
}
