// Joint dialog handle (Stage 5A): an angle ring (rotation) or arrow (slide) at the joint frame for the first free
// DOF. Dragging moves the components at once on the client (App.jointLiveValue: pre . motion . post from the
// payload, no rebuild); release previews through the backend. Built in world coordinates (the joint frame is).
import * as THREE from 'three';
import { jointDof, jointMotion } from '../joints.js';

export default function jointManip(app, d) {
  const f = d.f, r = app.jointReport(f.id);
  const dof = jointDof(f);
  if (!r || (r.status !== 'ok' && r.status !== 'warning') || !r.frame || !dof.length || app._jointPlay) return null;
  const [key, kind, axis] = dof[0];
  const q = app.jointValues(f);
  // frame at value 0 = frame . motion(q)^-1
  const F0 = new THREE.Matrix4().set(...r.frame).multiply(jointMotion(f, q).invert());
  const o = new THREE.Vector3().setFromMatrixPosition(F0);
  const ax = new THREE.Vector3(...axis).transformDirection(F0);
  const ref = new THREE.Vector3(...(Math.abs(axis[0]) > 0.9 ? [0, 1, 0] : [1, 0, 0])).transformDirection(F0);
  const h = kind === 'rot'
    ? { key: 'jv.' + key, kind: 'angle', origin: o, axis: ax, ref, value: q[key] }
    : { key: 'jv.' + key, kind: 'linear', origin: o, dir: ax, value: q[key] };
  return {
    handles: [h],
    onDrag: (k, v) => app.jointLiveValue(f, key, v),
    onEnd: (k, v) => { app.jointLiveValue(f, key, v); d.renderFields(); app.previewFeature(); },
    onText: (k, s) => { const v = app.evalExpr(s); if (!Number.isFinite(v)) return; f.value = f.value || {}; f.value[key] = s; d.renderFields(); app.previewFeature(); },
  };
}
