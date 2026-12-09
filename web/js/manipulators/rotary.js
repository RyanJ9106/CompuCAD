// Rotary (angle) handle: {origin, axis, ref?, value (degrees), radius?}
// A ring around `axis` through `origin`; the knob sits at angle `value` measured from `ref` (counter-clockwise
// looking down -axis, right-hand rule). `radius` is in pixels (default 64) unless `worldRadius` is given.
// Dragging follows the mouse around the ring and unwraps, so the value can go past ±180°.
import * as THREE from 'three';
import { Handle, handleMat, hitMat, perpendicular, rayPlane, v3 } from './base.js';

const DEG = Math.PI / 180;

export class RotaryHandle extends Handle {
  constructor(h) {
    super(h);
    this.origin = v3(h.origin);
    this.n = v3(h.axis, new THREE.Vector3(0, 0, 1)).normalize();
    let u = h.ref ? v3(h.ref) : perpendicular(this.n);
    u.addScaledVector(this.n, -u.dot(this.n));
    if (u.lengthSq() < 1e-9) u = perpendicular(this.n);
    this.u = u.normalize();
    this.w = new THREE.Vector3().crossVectors(this.n, this.u);
    this.R = h.radius || 64;
    const ring = this.ring = new THREE.Group(); this.group.add(ring);
    ring.quaternion.setFromRotationMatrix(new THREE.Matrix4().makeBasis(this.u, this.w, this.n));
    // faint full track + zero tick
    const trackCol = h.color != null ? h.color : 0x9fb3c8;
    const track = new THREE.Mesh(new THREE.RingGeometry(this.R - 0.8, this.R + 0.8, 96), new THREE.MeshBasicMaterial({ color: trackCol, transparent: true, opacity: 0.45, depthTest: false, side: THREE.DoubleSide }));
    const tick = new THREE.Mesh(new THREE.PlaneGeometry(this.R * 0.35, 1.6), new THREE.MeshBasicMaterial({ color: 0x9fb3c8, transparent: true, opacity: 0.7, depthTest: false, side: THREE.DoubleSide }));
    tick.position.x = this.R * 0.825;
    for (const o of [track, tick]) { o.renderOrder = 28; ring.add(o); }
    // swept arc / sector (rebuilt when the value changes)
    this.arc = new THREE.Mesh(new THREE.BufferGeometry(), handleMat()); this.arc.material.side = THREE.DoubleSide;
    this.sector = new THREE.Mesh(new THREE.BufferGeometry(), new THREE.MeshBasicMaterial({ color: 0x3d9df3, transparent: true, opacity: 0.16, depthTest: false, depthWrite: false, side: THREE.DoubleSide }));
    this.arc.renderOrder = 29; this.sector.renderOrder = 27;
    ring.add(this.arc, this.sector);
    // knob + fat invisible grab sphere
    this.knob = new THREE.Mesh(new THREE.SphereGeometry(6.5, 16, 12), handleMat()); this.knob.renderOrder = 30;
    this.hit = new THREE.Mesh(new THREE.SphereGeometry(13, 10, 8), hitMat());
    ring.add(this.knob, this.hit);
    this.parts.push(this.arc, this.knob); this.hits.push(this.hit);
    this.setValue(this.value);
  }

  setValue(v) {
    this.value = v;
    const a = (+v || 0) * DEG, R = this.R;
    const start = Math.min(0, a), len = Math.abs(a);
    this.arc.geometry.dispose(); this.sector.geometry.dispose();
    const seg = Math.max(2, Math.ceil(len / (4 * DEG)));
    this.arc.geometry = len > 1e-6 ? new THREE.RingGeometry(R - 2, R + 2, seg, 1, start, len) : new THREE.BufferGeometry();
    this.sector.geometry = len > 1e-6 ? new THREE.CircleGeometry(R, seg, start, len) : new THREE.BufferGeometry();
    this.knob.position.set(R * Math.cos(a), R * Math.sin(a), 0);
    this.hit.position.copy(this.knob.position);
  }

  place(V) {
    const r = this.ring;
    r.position.copy(this.origin);
    const s = this.h.worldRadius ? this.h.worldRadius / this.R : V._wpp(this.origin);
    r.scale.setScalar(s);
    this.group.updateMatrixWorld(true);
    const kp = this.knob.getWorldPosition(new THREE.Vector3());
    const out = kp.clone().sub(this.origin);
    if (out.lengthSq() > 1e-12) out.normalize(); else out.copy(this.u);
    // the value box (CSS: starts 12 px right of the returned point, centred vertically, ~76 x 24 px) sits outside
    // the ring beyond the knob, so it never covers the knob (it did whenever the knob was on the ring's left side)
    const a = V.toScreen(kp), t = V.toScreen(kp.clone().addScaledVector(out, 10 * V._wpp(kp)));
    let ux = t.x - a.x, uy = t.y - a.y;
    const len = Math.hypot(ux, uy);
    if (len < 1e-6) return { x: a.x + 14, y: a.y, behind: a.behind };
    ux /= len; uy /= len;
    const gap = 14 + 38 * Math.abs(ux) + 12 * Math.abs(uy);
    return { x: a.x + ux * gap - 38 - 12, y: a.y + uy * gap, behind: a.behind };
  }

  // mouse angle (degrees) around the axis: in the ring plane, or in screen space when the plane is seen edge-on
  _angle(V, e) {
    const p = rayPlane(V, e, this.origin, this.n, 0.12);
    if (p) {
      const d = p.sub(this.origin);
      if (d.lengthSq() < 1e-12) return null;
      return Math.atan2(d.dot(this.w), d.dot(this.u)) / DEG;
    }
    const r = V.canvas.getBoundingClientRect();
    const c = V.toScreen(this.origin), mx = e.clientX - r.left, my = e.clientY - r.top;
    if (Math.hypot(mx - c.x, my - c.y) < 2) return null;
    const toCam = V.camera.position.clone().sub(this.origin);
    const sign = toCam.dot(this.n) >= 0 ? 1 : -1;  // screen y points down
    return sign * Math.atan2(-(my - c.y), mx - c.x) / DEG;
  }

  beginDrag(V, e) { return { v0: +this.value || 0, last: this._angle(V, e), acc: 0 }; }

  dragValue(V, e, st) {
    const a = this._angle(V, e);
    if (a == null) return null;
    if (st.last == null) { st.last = a; return null; }
    let d = a - st.last;
    d -= 360 * Math.round(d / 360);
    st.acc += d; st.last = a;
    return st.v0 + st.acc;
  }
}
