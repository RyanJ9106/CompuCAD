// Pattern dialogs (rectangular / circular / on path; roadmap Stage 2 / 2G): on-canvas handles.
// The frame comes from the backend (payload.preview.handles, cad/features/pattern_mirror_move.py `_pattern`):
//   {kind: 'rect', dir1, dir2, step1, step2 | 'circ', origin, axis, step | 'path', poly, ... | 'mirror', ...,
//    anchor (centre of the patterned selection), instances: [{i, p, skip}] (first = the original),
//    matrices (row-major 3x4 per instance, skipped ones included), ghost {pos, idx} (coarse selection mesh)}
// Handles:
//   - a dot on every instance ("Suppression"): click to suppress / restore it (f.skip)
//   - rectangular: a distance arrow per direction (tip on the last instance; Spacing writes spacing = d / (n-1),
//     Extent writes the distance)
//   - circular Angle / Symmetric: an angle ring (total angle; symmetric: one side shows half of it)
//   - while an arrow / ring is dragged, translucent copies follow at once (client-side instancing), the
//     backend preview catches up on release.
// The last good frame is kept while the feature shows an error, as long as the selection is unchanged.
import * as THREE from 'three';

const fmt = (v) => String(+(+v).toFixed(3));
const MAX_DOTS = 400;
const sameIdx = (a, b) => JSON.stringify(Array.isArray(a) ? (a.length === 1 ? [a[0], 0] : a) : a) === JSON.stringify(Array.isArray(b) ? (b.length === 1 ? [b[0], 0] : b) : b);

function frameFor(app, d) {
  const f = d.f;
  const pv = app.payload && app.payload.preview;
  const key = JSON.stringify([f.patternType, f.features, f.bodies, f.dir1, f.dir2, f.axis, f.path, f.plane]);
  if (d._pmPredict && d._pmPredict.base === pv) return d._pmPredict.fr;
  d._pmPredict = null;
  if (pv && pv.id === f.id && pv.handles && pv.handles.instances) { d._pmFrame = { key, fr: pv.handles }; return pv.handles; }
  return d._pmFrame && d._pmFrame.key === key ? d._pmFrame.fr : null;
}

const V3 = (a) => new THREE.Vector3(a[0], a[1], a[2]);

// rectangular: translation of instance (ka, kb) with steps s1 / s2
const rectMatrix = (fr, idx, s1, s2) => {
  const v = V3(fr.dir1).multiplyScalar(idx[0] * s1);
  if (fr.dir2) v.addScaledVector(V3(fr.dir2), (idx[1] || 0) * s2);
  return new THREE.Matrix4().makeTranslation(v.x, v.y, v.z);
};

// circular: rotation of instance k by k * step degrees about the axis through fr.origin
const circMatrix = (fr, k, step) => {
  const o = V3(fr.origin), ax = V3(fr.axis).normalize();
  const r = new THREE.Matrix4().makeRotationAxis(ax, THREE.MathUtils.degToRad(k * step));
  return new THREE.Matrix4().makeTranslation(o.x, o.y, o.z).multiply(r).multiply(new THREE.Matrix4().makeTranslation(-o.x, -o.y, -o.z));
};

export default function patternManipulator(app, d) {
  const f = d.f;
  const fr = frameFor(app, d);
  if (!fr || !Array.isArray(fr.instances)) return null;
  const insts = fr.instances.slice(1);           // without the original
  const holder = {};
  const handles = [];
  const live = () => insts.filter((r) => !r.skip);
  // ---------------------------------------------------------------- ghost copies (shown while dragging)
  if (fr.ghost) handles.push({ key: 'ghost', kind: 'ghost', label: false, ghost: fr.ghost, matrices: [], holder });
  const showGhost = (mats) => { if (holder.w) holder.w.setMatrices(mats); };
  // ---------------------------------------------------------------- suppression dots
  if (insts.length <= MAX_DOTS) {
    insts.forEach((r, n) => handles.push({ key: 'inst:' + JSON.stringify(r.i), kind: 'dot', origin: r.p, skipped: !!r.skip, idx: r.i, label: false, n }));
  }
  // ---------------------------------------------------------------- distance arrows / angle ring
  const ev = (x, dflt) => { const v = app.evalExpr(x ?? dflt); return Number.isFinite(v) ? v : NaN; };
  if (fr.kind === 'rect') {
    for (const n of [1, 2]) {
      const dir = fr[`dir${n}`];
      const cnt = Math.round(ev(f[`count${n}`], n === 1 ? 2 : 1));
      if (!dir || !(cnt > 1) || (n === 2 && (f.count2 == null || f.count2 === ''))) continue;
      const step = fr[`step${n}`], sgn = step < 0 ? -1 : 1;
      const ext = f[`distribution${n}`] === 'extent';
      handles.push({ key: `spacing${n}`, kind: 'linear', origin: fr.anchor, dir: dir.map((x) => x * sgn), value: Math.abs(step) * (cnt - 1), min: 0,
        fmt: (v) => fmt(sgn * (ext ? v : v / (cnt - 1))), n, cnt, ext, sgn });
    }
  } else if (fr.kind === 'circ' && ['angle', 'symmetric'].includes(f.extentType)) {
    const cnt = Math.round(ev(f.count, 4));
    const o = V3(fr.origin), ax = V3(fr.axis).normalize(), a = V3(fr.anchor);
    const c = o.clone().addScaledVector(ax, a.clone().sub(o).dot(ax));
    const rv = a.clone().sub(c);
    const R = rv.length();
    if (R > 1e-6 && cnt > 1) {
      const sym = f.extentType === 'symmetric';
      const total = ev(f.angle, 360);
      handles.push({ key: 'angle', kind: 'angle', origin: [c.x, c.y, c.z], axis: fr.axis, ref: [rv.x / R, rv.y / R, rv.z / R],
        worldRadius: R, value: Number.isFinite(total) ? (sym ? total / 2 : total) : 0, min: sym ? -180 : -360, max: sym ? 180 : 360, snap: 15,
        fmt: (v) => fmt(sym ? 2 * v : v) + '°', cnt, sym });
    }
  }
  // instance matrices for a dragged value (null: use the backend's)
  const dragMatrices = (key, v, h) => {
    if (fr.kind === 'rect' && h.n) {
      const s = h.sgn * v / (h.cnt - 1);
      const s1 = h.n === 1 ? s : fr.step1, s2 = h.n === 2 ? s : fr.step2;
      return live().map((r) => rectMatrix(fr, Array.isArray(r.i) ? r.i : [r.i, 0], s1, s2));
    }
    if (fr.kind === 'circ' && key === 'angle') {
      const step = v / (h.cnt - 1);
      return live().map((r) => circMatrix(fr, r.i, step));
    }
    return null;
  };
  const commit = (key, s, h) => {
    s = String(s).replace(/°/g, '').trim();
    if (!Number.isFinite(app.evalExpr(s))) { app.toast('Invalid value: ' + s, 'err'); return; }
    if (key === 'angle') f.angle = h && h.sym ? fmt(2 * app.evalExpr(s)) : s;
    else f[key] = s;
    d.renderFields();
    app.updateManipulator();
    app.previewFeature();
  };
  return {
    handles,
    onStart: (key, h) => { if (h.kind !== 'dot') showGhost(dragMatrices(key, h.value, h) || []); },
    onDrag: (key, v, h) => { const m = dragMatrices(key, v, h); if (m) showGhost(m); },
    onEnd: (key, v, h) => {
      showGhost([]);
      if (key === 'angle') { commit('angle', fmt(v), h); return; }
      commit(`spacing${h.n}`, fmt(h.sgn * (h.ext ? v : v / (h.cnt - 1))), h);
    },
    // typed text: the box shows (and takes) the dialog field's value (spacing / distance / total angle)
    onText: (key, s, h) => commit(key, s, key === 'angle' ? null : h),
    onClick: (key, h) => {
      if (h.kind !== 'dot') return;
      const cur = Array.isArray(f.skip) ? f.skip.slice() : [];
      const k = cur.findIndex((x) => sameIdx(x, h.idx));
      if (k >= 0) cur.splice(k, 1); else cur.push(Array.isArray(h.idx) ? h.idx.slice() : h.idx);
      if (cur.length) f.skip = cur; else delete f.skip;
      // show the new state at once; the backend preview follows
      const nfr = { ...fr, instances: fr.instances.map((r, j) => (j > 0 && sameIdx(r.i, h.idx) ? { ...r, skip: k < 0 } : r)) };
      d._pmPredict = { base: app.payload && app.payload.preview, fr: nfr };
      d.renderFields();
      app.updateManipulator();
      app.previewFeature();
    },
  };
}

