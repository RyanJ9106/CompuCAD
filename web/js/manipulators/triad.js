// Planar (two-axis drag square) handle and the move triad built from linear / planar / angle handles.
//
//   planar: {origin, u, v, value: [a, b]}   small square at origin + u*a + v*b, dragged in the (u, v) plane
//
// triadHandles(opts) returns the handle specs of a standard move triad (three arrows, three plane squares,
// three rings) for viewer.setHandles(); it is the building block for Stage 2 Move / Align. All handles start at
// value 0 relative to `origin`; the consumer applies the drag (onDrag(key, value)) and re-sets the handles with a
// new origin when it wants the triad to follow.
import * as THREE from 'three';
import { AXIS_COLORS, Handle, handleMat, hitMat, rayPlane, v3 } from './base.js';

export class PlanarHandle extends Handle {
  constructor(h) {
    super(h);
    this.origin = v3(h.origin);
    this.u = v3(h.u, new THREE.Vector3(1, 0, 0)).normalize();
    this.v = v3(h.v, new THREE.Vector3(0, 1, 0)).normalize();
    this.n = new THREE.Vector3().crossVectors(this.u, this.v).normalize();
    if (!Array.isArray(this.value)) this.value = [0, 0];
    const sq = this.sq = new THREE.Group(); this.group.add(sq);
    sq.quaternion.setFromRotationMatrix(new THREE.Matrix4().makeBasis(this.u, this.v, this.n));
    // square between 22 and 38 px along u and v (pixels; scaled to world-per-pixel every frame)
    const face = new THREE.Mesh(new THREE.PlaneGeometry(16, 16), handleMat(h.color));
    face.material.opacity = 0.55; face.material.side = THREE.DoubleSide; face.position.set(30, 30, 0);
    const hit = new THREE.Mesh(new THREE.PlaneGeometry(22, 22), hitMat()); hit.position.copy(face.position);
    face.renderOrder = 30; sq.add(face, hit);
    this.parts.push(face); this.hits.push(hit);
  }

  anchor() { return this.origin.clone().addScaledVector(this.u, this.value[0]).addScaledVector(this.v, this.value[1]); }

  place(V) {
    const p = this.anchor();
    this.sq.position.copy(p);
    const s = V._wpp(p); this.sq.scale.setScalar(s);
    this.group.updateMatrixWorld(true);
    return V.toScreen(p.clone().addScaledVector(this.u, 40 * s).addScaledVector(this.v, 40 * s));
  }

  _uv(V, e) {
    const p = rayPlane(V, e, this.origin, this.n, 0.08);
    if (!p) return null;
    const d = p.sub(this.origin);
    return [d.dot(this.u), d.dot(this.v)];
  }

  beginDrag(V, e) { return { v0: this.value.slice(), t0: this._uv(V, e) }; }

  dragValue(V, e, st) {
    const t = this._uv(V, e);
    if (!t || !st.t0) return null;
    return [st.v0[0] + t[0] - st.t0[0], st.v0[1] + t[1] - st.t0[1]];
  }
}

// Handle specs of a move triad. opts: {key='move', origin, frame?: [xDir, yDir, zDir] (default world axes),
// translate=true, planes=true, rotate=true, ringRadius=96 (px), snap?: {linear, angle}}
// Keys: <key>.tx/.ty/.tz (linear), <key>.pxy/.pyz/.pzx (planar), <key>.rx/.ry/.rz (angle).
export function triadHandles(opts = {}) {
  const key = opts.key || 'move';
  const origin = v3(opts.origin);
  const fr = (opts.frame || [[1, 0, 0], [0, 1, 0], [0, 0, 1]]).map((d) => v3(d).normalize());
  const names = ['X', 'Y', 'Z'];
  const snap = opts.snap || {};
  const out = [];
  if (opts.translate !== false) {
    names.forEach((nm, i) => out.push({ key: `${key}.t${nm.toLowerCase()}`, kind: 'linear', origin, dir: fr[i], value: 0,
      color: AXIS_COLORS[nm], label: 'active', snap: snap.linear }));
  }
  if (opts.planes !== false) {
    [[0, 1, 'xy', 'Z'], [1, 2, 'yz', 'X'], [2, 0, 'zx', 'Y']].forEach(([a, b, nm, col]) => out.push({ key: `${key}.p${nm}`, kind: 'planar',
      origin, u: fr[a], v: fr[b], value: [0, 0], color: AXIS_COLORS[col], label: false, snap: snap.linear }));
  }
  if (opts.rotate !== false) {
    names.forEach((nm, i) => out.push({ key: `${key}.r${nm.toLowerCase()}`, kind: 'angle', origin, axis: fr[i], ref: fr[(i + 1) % 3],
      value: 0, radius: opts.ringRadius || 96, color: AXIS_COLORS[nm], label: 'active', snap: snap.angle != null ? snap.angle : 15 }));
  }
  return out;
}
