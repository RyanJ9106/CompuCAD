// Extrude handles:
//   One side   distance arrow
//   Symmetric  two mirrored arrows bound to one value (the boxes show `distance`: the total length, or the length
//              per side with "Measure half length")
//   Two sides  `distance` arrow along the profile normal and `distance2` arrow on the other side
//   + a taper ring (angle handle) on the profile edge for One side / Symmetric / Two sides (side 1)
//   Start offset  arrow from the profile plane to the offset start (Start: Offset)
//   Thin          wall thickness arrow on the input curve, pointing towards the wall (status.thinAnchor; Center:
//                 the arrow is half the thickness)
// The arrows start at the first selected profile (or the clicked body face), shifted by the start offset, and
// follow Flip and the backend's auto direction (status.autoFlip). For a Thin extrude or Start: Object the start
// point and direction come from the last rebuild (status.frame), without a ghost sweep. Value boxes sit beyond the arrow tips
// (labelAway) so the shaft and the head stay grabbable. Dragging previews live (debounced); releasing writes the
// field and runs the dialog's onChange (a negative distance turns Join into Cut).
import * as THREE from 'three';
import { decodeF32, decodeU32 } from '../api.js';
import { planeBasis, to3 } from '../viewer.js';

const fmt = (v) => String(+(+v).toFixed(3));
const concat = (parts) => {
  const n = parts.reduce((s, p) => s + p.length, 0); if (!n) return null;
  const out = new Float32Array(n); let o = 0; for (const p of parts) { out.set(p, o); o += p.length; } return out;
};
const shiftF32 = (a, n, k) => { const out = new Float32Array(a.length); for (let i = 0; i < a.length; i += 3) { out[i] = a[i] + n.x * k; out[i + 1] = a[i + 1] + n.y * k; out[i + 2] = a[i + 2] + n.z * k; } return out; };
const itemSketch = (f, it) => (it && !Array.isArray(it) && it.sketch) || f.sketch;

// arrow frame {o, n, tris} of the selected sketch profiles (items may name other coplanar sketches)
export function profileFrame(app, f) {
  const sks = app.payload && app.payload.sketches; if (!sks) return null;
  const hs = Array.isArray(f.profiles) ? f.profiles.map((s) => app.matchProfile(itemSketch(f, s), s)).filter(Boolean)
    : (f.sketch ? app.autoProfiles(f.sketch) : []);
  if (!hs.length) return null;
  const sk0 = sks[hs[0].sketch]; if (!sk0 || !sk0.plane || !sk0.regions) return null;
  const basis = planeBasis(sk0.plane);
  const r0 = sk0.regions[hs[0].index]; if (!r0) return null;
  const parts = [];
  for (const h of hs) {
    const sk = sks[h.sketch], r = sk && sk.regions && sk.regions[h.index]; if (!r || !r.mesh) continue;
    const pos = decodeF32(r.mesh.pos), idx = decodeU32(r.mesh.idx);
    const t = new Float32Array(idx.length * 3);
    for (let i = 0; i < idx.length; i++) { const v = idx[i] * 3; t[i * 3] = pos[v]; t[i * 3 + 1] = pos[v + 1]; t[i * 3 + 2] = pos[v + 2]; }
    parts.push(t);
  }
  return { o: to3(basis, r0.sample[0], r0.sample[1]), n: basis.n.clone().normalize(), tris: concat(parts) };
}

// boundary edge of the ghost triangles farthest from their centre: [mid point, outward unit direction in the plane]
function taperAnchor(tris, n) {
  if (!tris || tris.length < 9) return null;
  const key = (i) => `${tris[i].toFixed(4)},${tris[i + 1].toFixed(4)},${tris[i + 2].toFixed(4)}`;
  const map = new Map();
  const c = new THREE.Vector3(); let area = 0;
  const A = new THREE.Vector3(), B = new THREE.Vector3(), C = new THREE.Vector3();
  for (let t = 0; t < tris.length; t += 9) {
    A.fromArray(tris, t); B.fromArray(tris, t + 3); C.fromArray(tris, t + 6);
    const ar = B.clone().sub(A).cross(C.clone().sub(A)).length() / 2;
    c.addScaledVector(A.clone().add(B).add(C).multiplyScalar(1 / 3), ar); area += ar;
    for (const [i, j] of [[t, t + 3], [t + 3, t + 6], [t + 6, t]]) {
      const ki = key(i), kj = key(j); if (ki === kj) continue;
      const k = ki < kj ? ki + '|' + kj : kj + '|' + ki;
      const e = map.get(k);
      if (e) e.n++; else map.set(k, { n: 1, i, j });
    }
  }
  if (area <= 0) return null;
  c.multiplyScalar(1 / area);
  let best = null, bd = -1;
  for (const e of map.values()) {
    if (e.n !== 1) continue;
    const m = new THREE.Vector3().fromArray(tris, e.i).add(new THREE.Vector3().fromArray(tris, e.j)).multiplyScalar(0.5);
    const d = m.distanceTo(c);
    if (d > bd) { bd = d; best = m; }
  }
  if (!best) return null;
  const r = best.clone().sub(c); r.addScaledVector(n, -r.dot(n));
  if (r.lengthSq() < 1e-12) return null;
  return { p: best, r: r.normalize() };
}

function status(app, f) {
  return (app.payload && app.payload.features && app.payload.features.find((s) => s.id === f.id)) || {};
}

export default function extrudeManipulator(app, d) {
  const f = d.f;
  const extent = f.extent || 'distance';
  const st = status(app, f);
  const val = (s, def) => { const v = app.evalExpr(s ?? def); return Number.isFinite(v) ? v : null; };
  const startMode = f.start || (f.startOffset && val(f.startOffset, '0') ? 'offset' : 'profile');
  const fromStatus = !!f.thin || startMode === 'object';
  let fr;
  if (fromStatus) {
    // thin walls / start object: where the extrude really starts is only known after a rebuild
    if (!st.frame) return null;
    fr = { o: new THREE.Vector3(...st.frame.o), n: new THREE.Vector3(...st.frame.n).normalize(), tris: null };
  } else {
    fr = f.faces && f.faces.items && f.faces.items.length ? app.faceFrame(f.faces.items) : profileFrame(app, f);
    if (!fr) return null;
    if (f.flip || st.autoFlip) fr.n.negate();
  }
  const handles = [];
  const so = startMode === 'offset' ? val(f.startOffset, '0') : 0;
  if (!fromStatus && startMode === 'offset' && so != null) {
    // start offset arrow: sits on the offset start plane, pointing back (away from the distance arrow); the
    // extrude arrows then start there
    handles.push({
      key: 'startOffset', field: 'startOffset', kind: 'linear', origin: fr.o.clone(), dir: fr.n.clone().negate(), value: -so,
      labelAway: true, fmt: (v) => fmt(-v), toField: (v) => -v,
    });
    if (so) { fr.o.addScaledVector(fr.n, so); if (fr.tris) fr.tris = shiftF32(fr.tris, fr.n, so); }
  }
  const ta0 = f.thin && st.thinAnchor;
  const tk = ta0 ? val(f.thickness, '2') : null;
  if (ta0 && tk != null) {
    const half = ta0.location === 'center';
    handles.push({
      key: 'thickness', field: 'thickness', kind: 'linear', origin: new THREE.Vector3(...ta0.p),
      dir: new THREE.Vector3(...ta0.d).normalize(), value: half ? tk / 2 : tk, min: 0, labelAway: true,
      fmt: (v) => fmt(half ? v * 2 : v), toField: (v) => (half ? v * 2 : v),
    });
  }
  const curOp = () => (f.operation === 'auto' ? (status(app, f).operationResolved || 'auto') : f.operation);
  const isCut = (v) => { const op = curOp(); return op === 'cut' || op === 'intersect' || (op === 'join' && v < 0); };
  const n = fr.n, back = n.clone().negate();
  const arrow = (key, field, dir, value, extra) => handles.push({
    key, field, kind: 'linear', origin: fr.o, dir, value, ghost: fr.tris, isCut, labelAway: true, fmt, ...extra,
  });
  const callbacks = () => (handles.length ? callbacksFor(app, d, handles) : null);
  if (!['distance', 'symmetric', 'two'].includes(extent)) return callbacks();
  const d1 = val(f.distance, '10');
  if (d1 == null) return callbacks();
  let side1 = n;  // direction the (positive) material goes on side 1, for the taper ring
  if (extent === 'distance') {
    arrow('distance', 'distance', n, d1);
    if (d1 < 0) side1 = back;
  } else if (extent === 'symmetric') {
    const half = f.halfLength ? Math.abs(d1) : Math.abs(d1) / 2;
    const k = f.halfLength ? 1 : 2;   // box value = arrow position * k
    const conv = { fmt: (v) => fmt(v * k), toField: (v) => v * k, min: 0 };
    arrow('distance', 'distance', n, half, conv);
    arrow('distance_b', 'distance', back, half, { ...conv, label: 'active' });
  } else {
    const d2 = val(f.distance2, '10');
    arrow('distance', 'distance', n, d1);
    if (d2 != null) arrow('distance2', 'distance2', back, d2);
    if (d1 < 0 || (d1 === 0 && d2 > 0)) side1 = back;
  }
  const ta = taperAnchor(fr.tris, n);
  const taper = val(f.taper, '0');
  // drag ghost taper (2I): side 1 / symmetric follow the taper ring live, side 2 uses taper2
  const taperRing = !!(ta && taper != null);
  for (const h of handles) h.ghostTaper = h.key === 'distance2' ? (val(f.taper2, '0') || 0) : (taperRing ? 'taper' : (taper || 0));
  if (taperRing) {
    // positive taper tilts the side inward: angle measured from the extrude direction towards -r
    handles.push({
      key: 'taper', field: 'taper', kind: 'angle', origin: ta.p, axis: ta.r.clone().cross(side1), ref: side1,
      value: taper, min: -89, max: 89, snap: 5, radius: 48, label: 'active', fmt: (v) => fmt(v) + '°',
    });
  }
  return callbacks();
}

function callbacksFor(app, d, handles) {
  const f = d.f;
  const write = (h, v) => { f[h.field] = fmt(h.toField ? h.toField(v) : v); };
  return {
    handles,
    onDrag(key, v, h) { write(h, v); if (d.def.onChange) d.def.onChange(d); app.previewFeature(); },
    // re-set the handles right away: a set deferred during the drag would show the mid-drag values
    onEnd(key, v, h) { write(h, v); d.change(true); app.updateManipulator(); },
    onText(key, s, h) {
      const t = String(s).replace(/°/g, '').trim();
      if (!Number.isFinite(app.evalExpr(t))) { app.toast('Invalid value: ' + s, 'err'); return; }
      f[h.field] = t;   // the box shows the field value itself
      d.change(true);
      app.updateManipulator();
    },
  };
}
