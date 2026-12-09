// Client-side drag ghosts that need more than the generic swept prism of viewer/manipulator.js (roadmap 2I).
// A handle spec's ghostFn(value) returns {tris, lines?, cut?} (world-space Float32Arrays); the viewer draws it on
// every drag step, so the drag stays smooth while the backend preview waits for the pointer to rest.
import * as THREE from 'three';
import { boundaryEdges } from '../viewer/manipulator.js';
import { profileFrame } from './extrude.js';

// world triangles of a feature's profiles: sketch regions (f.sketch / f.profiles) plus picked planar faces
export function profileTris(app, f) {
  const parts = [];
  const pf = f.sketch && f.profiles !== 'none' ? profileFrame(app, f) : null;
  if (pf && pf.tris) parts.push(pf.tris);
  const ff = f.faces && f.faces.items && f.faces.items.length ? app.faceFrame(f.faces.items) : null;
  if (ff && ff.tris) parts.push(ff.tris);
  const n = parts.reduce((s, p) => s + p.length, 0); if (!n) return null;
  const out = new Float32Array(n); let o = 0; for (const p of parts) { out.set(p, o); o += p.length; }
  return out;
}

// Revolve sweep ghost: the profile triangles turned about the axis (origin, unit axis; right-hand rule) from
// angle a0 to a1 (degrees): end caps, the surface swept by the profile outline, and the outline at both ends
// plus the arcs traced by its nearest / farthest points. Built once per profile set (edges cached).
export function revolveGhost(tris, origin, axis) {
  if (!tris || tris.length < 9) return null;
  const O = new THREE.Vector3(...origin), A = new THREE.Vector3(...axis).normalize();
  const gd = boundaryEdges(tris, null);
  // the outline vertices nearest to / farthest from the axis trace the arcs drawn as lines
  let rmin = Infinity, rmax = -1, pmin = null, pmax = null;
  const P = new THREE.Vector3();
  for (const e of gd.edges) {
    for (const p of [e.a, e.b]) {
      P.set(...p).sub(O); const r = P.clone().addScaledVector(A, -P.dot(A)).length();
      if (r < rmin) { rmin = r; pmin = p; }
      if (r > rmax) { rmax = r; pmax = p; }
    }
  }
  const q = new THREE.Quaternion(), V = new THREE.Vector3();
  const rot = (p, ang, arr, i) => {
    V.set(p[0] - O.x, p[1] - O.y, p[2] - O.z).applyQuaternion(q.setFromAxisAngle(A, ang)).add(O);
    arr[i] = V.x; arr[i + 1] = V.y; arr[i + 2] = V.z;
  };
  return (a0, a1, cut) => {
    const lo = Math.min(a0, a1) * Math.PI / 180, hi = Math.max(a0, a1) * Math.PI / 180, span = hi - lo;
    if (!(span > 1e-6)) return null;
    const steps = Math.max(2, Math.min(72, Math.ceil(span / (5 * Math.PI / 180))));
    const nE = gd.edges.length;
    const out = new Float32Array(2 * tris.length + nE * steps * 18);
    let o = 0;
    for (const ang of [lo, hi]) for (let i = 0; i < tris.length; i += 3) { rot([tris[i], tris[i + 1], tris[i + 2]], ang, out, o); o += 3; }
    const ring = (p) => { const r = new Float32Array((steps + 1) * 3); for (let k = 0; k <= steps; k++) rot(p, lo + span * k / steps, r, k * 3); return r; };
    for (const e of gd.edges) {
      const ra = ring(e.a), rb = ring(e.b);
      for (let k = 0; k < steps; k++) {
        const a0i = k * 3, a1i = (k + 1) * 3;
        for (const [src, j] of [[ra, a0i], [rb, a0i], [rb, a1i], [ra, a0i], [rb, a1i], [ra, a1i]]) { out[o++] = src[j]; out[o++] = src[j + 1]; out[o++] = src[j + 2]; }
      }
    }
    const lines = [];
    for (const ang of [lo, hi]) {
      const t = new Float32Array(6);
      for (const e of gd.edges) { rot(e.a, ang, t, 0); rot(e.b, ang, t, 3); lines.push(...t); }
    }
    for (const p of [pmin, pmax]) {
      if (!p) continue;
      const r = ring(p);
      for (let k = 0; k < steps; k++) lines.push(r[k * 3], r[k * 3 + 1], r[k * 3 + 2], r[k * 3 + 3], r[k * 3 + 4], r[k * 3 + 5]);
    }
    return { tris: out, lines: new Float32Array(lines), cut };
  };
}
