// Snap-point picking for dialog fields that want a point (fields/point.js, fields/object.js vertices).
// The viewer only picks faces / edges / bodies / profiles / planes; this adds the point candidates
// a dialog may ask for with pickMode `points: {vertex, center, sketch, origin}` and returns the one
// nearest the cursor (within SNAP_PX screen pixels) as a hit `{kind: 'point', p: [x, y, z], src, ...}`.
// App.handlePick runs it before the normal viewer hit when the active field's pick mode has `points`.
import * as THREE from 'three';
import { planeBasis, to3 } from '../viewer.js';

export const SNAP_PX = 10;

// candidate points: [{p: [x,y,z], src, ...extra}]
export function snapCandidates(app, opts = {}) {
  const out = [];
  const viewer = app.viewer;
  if (opts.origin) out.push({ p: [0, 0, 0], src: 'origin' });
  if (opts.cpoint && viewer.cpoints) for (const c of viewer.cpoints) out.push({ p: c.p, src: 'cpoint', id: c.id });  // construction points (2H)
  if (opts.sketch && app.payload && app.payload.sketches) {
    for (const [sid, sk] of Object.entries(app.payload.sketches)) {
      if (!sk || !sk.plane || !sk.points) continue;
      const basis = planeBasis(sk.plane);
      for (const [pid, uv] of Object.entries(sk.points)) {
        if (!uv || !Number.isFinite(uv[0]) || !Number.isFinite(uv[1])) continue;
        const v = to3(basis, uv[0], uv[1]);
        out.push({ p: [v.x, v.y, v.z], src: 'sketch', sketch: sid, pointId: pid });
      }
    }
  }
  if (opts.vertex || opts.center) {
    for (const b of viewer.bodies.values()) {
      if (!b.mesh.visible || !b.data || !b.data.edges) continue;
      b.data.edges.forEach((ed, ei) => {
        if (opts.vertex) {
          if (ed.a) out.push({ p: ed.a, src: 'vertex', bodyId: b.id, edge: ei });
          if (ed.b) out.push({ p: ed.b, src: 'vertex', bodyId: b.id, edge: ei });
        }
        if (opts.center && ed.t === 'circle' && ed.c) out.push({ p: ed.c, src: 'center', bodyId: b.id, edge: ei });
      });
    }
  }
  return out;
}

const PRIORITY = { cpoint: 0, vertex: 1, sketch: 2, origin: 3, center: 4 };

export function pickSnapPoint(app, e, opts = {}) {
  const viewer = app.viewer;
  const r = viewer.canvas.getBoundingClientRect();
  const mx = e.clientX - r.left, my = e.clientY - r.top;
  const cands = snapCandidates(app, opts);
  if (!cands.length) return null;
  // occlusion: a body point must not lie behind the first body surface under the cursor
  const meshes = [...viewer.bodies.values()].filter((b) => b.mesh.visible).map((b) => b.mesh);
  const occl = meshes.length ? viewer.ray(viewer.ndc(e)).intersectObjects(meshes, false)[0] : null;
  const tol = viewer.pixelSize() * 12;
  const v = new THREE.Vector3();
  let best = null, bd = Infinity;
  for (const c of cands) {
    v.set(c.p[0], c.p[1], c.p[2]);
    const s = viewer.toScreen(v);
    if (s.behind) continue;
    const d = Math.hypot(s.x - mx, s.y - my);
    if (d > SNAP_PX) continue;
    if (occl && viewer.displayMode !== 2 && v.distanceTo(viewer.camera.position) > occl.distance + tol) continue;
    // nearest wins; on a tie (coincident points) prefer the more specific source
    if (!best || d < bd - 0.5 || (Math.abs(d - bd) <= 0.5 && PRIORITY[c.src] < PRIORITY[best.src])) { bd = d; best = c; }
  }
  if (!best) return null;
  return { kind: 'point', ...best, p: best.p.map(Number), point: new THREE.Vector3(...best.p) };
}

export const POINT_LABELS = { vertex: 'Vertex', center: 'Circle centre', sketch: 'Sketch point', origin: 'Origin', cpoint: 'Construction point' };
