// Move / Copy dialog (roadmap Stage 2 / 2G): the F4 move triad and the rotate ring.
// The frame comes from the backend (payload.preview.handles, cad/features/pattern_mirror_move.py `_place`):
//   {kind: 'move', type, center (selection centre before the move), pivot, at (the pivot after the move),
//    matrix (row-major 3x4 move transform), ghost {pos, idx} (coarse mesh of the unmoved selection), axis?}
//   Free Move   triad at the pivot: arrows / plane squares add to translate, rings turn about the pivot
//               (the new rotation is composed with the old one and written back as X / Y / Z angles)
//   Translate   arrows and plane squares only
//   Rotate      one ring about the rotate axis, value = the angle
// While a handle is dragged a translucent copy of the selection follows it (client-side), the backend
// preview catches up on release. Point to Point / Point to Position and Align have no handles.
import * as THREE from 'three';
import { mat4 } from './dot.js';
import { perpendicular } from './base.js';
import { triadHandles } from './triad.js';

const fmt = (v) => String(+(+v).toFixed(3));
const V3 = (a) => new THREE.Vector3(+a[0], +a[1], +a[2]);
const AX = [new THREE.Vector3(1, 0, 0), new THREE.Vector3(0, 1, 0), new THREE.Vector3(0, 0, 1)];

function frameFor(app, d) {
  const f = d.f;
  const pv = app.payload && app.payload.preview;
  const key = JSON.stringify([f.bodies, f.moveType, f.pivot, f.pivotPoint, f.rotateAxis]);
  if (d._mvPredict && d._mvPredict.base === pv) return d._mvPredict.fr;
  d._mvPredict = null;
  if (pv && pv.id === f.id && pv.handles && pv.handles.kind === 'move') { d._mvFrame = { key, fr: pv.handles }; return pv.handles; }
  return d._mvFrame && d._mvFrame.key === key ? d._mvFrame.fr : null;
}

const rotAbout = (p, axis, deg) => {
  const r = new THREE.Matrix4().makeRotationAxis(axis.clone().normalize(), THREE.MathUtils.degToRad(deg));
  return new THREE.Matrix4().makeTranslation(p.x, p.y, p.z).multiply(r).multiply(new THREE.Matrix4().makeTranslation(-p.x, -p.y, -p.z));
};

// the triad drag (key suffix tx / pxy / rz ..., value) as a world transform about point `at`
function dragDelta(key, v, at) {
  const s = key.split('.').pop();
  if (s[0] === 't') { const a = AX['xyz'.indexOf(s[1])]; return new THREE.Matrix4().makeTranslation(a.x * v, a.y * v, a.z * v); }
  if (s[0] === 'p') {
    const u = AX['xyz'.indexOf(s[1])], w = AX['xyz'.indexOf(s[2])];
    const t = u.clone().multiplyScalar(v[0]).addScaledVector(w, v[1]);
    return new THREE.Matrix4().makeTranslation(t.x, t.y, t.z);
  }
  if (s[0] === 'r') return rotAbout(at, AX['xyz'.indexOf(s[1])], v);
  return new THREE.Matrix4();
}

const exprs = (a) => (Array.isArray(a) && a.length === 3 ? a : ['0', '0', '0']);

export default function moveManipulator(app, d) {
  const f = d.f;
  if (d.type !== 'move') return null;
  const mt = f.moveType || '';
  if (!['free', 'translate', 'rotate'].includes(mt)) return null;
  const fr = frameFor(app, d);
  if (!fr || !fr.at) return null;
  const holder = {};
  const M = mat4(fr.matrix || [1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0]);
  const at = V3(fr.at);
  const handles = [];
  if (fr.ghost) handles.push({ key: 'ghost', kind: 'ghost', label: false, ghost: fr.ghost, matrices: [], holder });
  const ghost = (m) => { if (holder.w) holder.w.setMatrices(m ? [m] : []); };
  const refresh = (nfr) => {
    if (nfr) d._mvPredict = { base: app.payload && app.payload.preview, fr: nfr };
    d.renderFields();
    app.updateManipulator();
    app.previewFeature();
  };

  if (mt === 'rotate') {
    if (!fr.axis) return { handles };
    const ax = V3(fr.axis).normalize(), c0 = V3(fr.center), p0 = V3(fr.pivot);
    // ring centred on the axis level with the selection centre, its zero pointing at the centre
    const c = p0.clone().addScaledVector(ax, c0.clone().sub(p0).dot(ax));
    const rv = c0.clone().sub(c);
    const ref = rv.length() > 1e-6 ? rv.normalize() : perpendicular(ax);
    const a0 = app.evalExpr(f.rotateAngle ?? 0);
    handles.push({ key: 'rotateAngle', kind: 'angle', origin: [c.x, c.y, c.z], axis: [ax.x, ax.y, ax.z], ref: [ref.x, ref.y, ref.z],
      value: Number.isFinite(a0) ? a0 : 0, min: -360, max: 360, snap: 15, fmt: (v) => fmt(v) + '°' });
    const set = (s) => {
      s = String(s).replace(/°/g, '').trim();
      if (!Number.isFinite(app.evalExpr(s))) { app.toast('Invalid angle: ' + s, 'err'); return; }
      f.rotateAngle = s;
      refresh();
    };
    return {
      handles,
      onStart: (k, h) => ghost(rotAbout(c, ax, h.value)),
      onDrag: (k, v) => ghost(rotAbout(c, ax, v)),
      onEnd: (k, v) => { ghost(null); set(fmt(v)); },
      onText: (k, s) => set(s),
    };
  }

  handles.push(...triadHandles({ key: 'move', origin: fr.at, rotate: mt === 'free', snap: { angle: 15 } }));
  const apply = (key, v) => {
    const s = key.split('.').pop();
    const tr = exprs(f.translate).map((x) => app.evalExpr(x));
    if (!tr.every(Number.isFinite)) { app.toast('The translate values are not numbers – fix them in the dialog', 'err'); return; }
    if (s[0] === 't' || s[0] === 'p') {
      const D = dragDelta(key, v, at), t = new THREE.Vector3().setFromMatrixPosition(D);
      const cur = exprs(f.translate);
      // typed expressions stay expressions: append the dragged amount (only to the axes that moved)
      f.translate = cur.map((x, i) => {
        const dv = [t.x, t.y, t.z][i];
        if (Math.abs(dv) < 1e-9) return x;
        const n = Number(x);
        return Number.isFinite(n) && String(x).trim() !== '' ? fmt(n + dv) : `${x} + ${fmt(dv)}`;
      });
      const nat = at.clone().add(t);
      refresh({ ...fr, at: [nat.x, nat.y, nat.z], matrix: matRows(D.clone().multiply(M)) });
    } else {
      // free move rotation: R' = Rd * R about the pivot; the pivot itself stays where it is
      const D = dragDelta(key, v, at);
      const R = new THREE.Matrix4().extractRotation(D.clone().multiply(M));
      const e = new THREE.Euler().setFromRotationMatrix(R, 'ZYX');   // backend: about X, then Y, then Z (R = Rz Ry Rx)
      f.angles = [e.x, e.y, e.z].map((r) => fmt(THREE.MathUtils.radToDeg(r)));
      refresh({ ...fr, matrix: matRows(D.clone().multiply(M)) });
    }
  };
  return {
    handles,
    onStart: (key, h) => ghost(dragDelta(key, h.value, at).multiply(M)),
    onDrag: (key, v) => ghost(dragDelta(key, v, at).multiply(M)),
    onEnd: (key, v) => {
      ghost(null);
      const zero = Array.isArray(v) ? v.every((x) => Math.abs(x) < 1e-9) : Math.abs(v) < 1e-9;
      if (!zero) apply(key, v);
    },
    // a value typed into a handle's box is a relative step along / about that handle
    onText: (key, s) => {
      const parts = String(s).replace(/°/g, '').split(',').map((x) => app.evalExpr(x.trim()));
      if (!parts.every(Number.isFinite)) { app.toast('Invalid value: ' + s, 'err'); return; }
      apply(key, parts.length > 1 ? parts.slice(0, 2) : parts[0]);
    },
  };
}

// THREE.Matrix4 -> row-major 3x4 (backend format)
function matRows(m) {
  const e = m.elements;   // column-major
  return [e[0], e[4], e[8], e[12], e[1], e[5], e[9], e[13], e[2], e[6], e[10], e[14]];
}
