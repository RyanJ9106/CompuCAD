// Linear (distance arrow) and radial (radius knob) handles.
//   linear: {origin, dir, value}            arrow drawn from origin + dir*value, pointing along dir
//   radial: {origin (centre), dir, value}   ball at centre + dir*value (value = radius), dashed guide from the centre
// The value box sits beyond the arrow tip, clear of the arrow (see _labelAway; it used to cover the shaft of an
// arrow pointing left, so the handle could not be grabbed there). Option labelAway: false = the old placement.
// Dragging moves along the dir line: the value follows the point of that line nearest to the mouse ray.
import * as THREE from 'three';
import { Handle, handleMat, hitMat, v3 } from './base.js';

const LABEL_W = 76, LABEL_H = 24;  // .manip-label box (72 px wide, border-box) plus a little slack (web/css/app.css)

export class LinearHandle extends Handle {
  constructor(h) {
    super(h);
    this.origin = v3(h.origin);
    this.dir = v3(h.dir, new THREE.Vector3(0, 0, 1)).normalize();
    const k = this.knob = new THREE.Group(); this.group.add(k);
    // geometry in pixels along +Y; scaled to world-per-pixel every frame
    if (h.kind === 'radial') {
      const ball = new THREE.Mesh(new THREE.SphereGeometry(6, 16, 12), handleMat());
      const shaft = new THREE.Mesh(new THREE.CylinderGeometry(1.4, 1.4, 26, 8), handleMat()); shaft.position.y = 13;
      const head = new THREE.Mesh(new THREE.ConeGeometry(5, 12, 16), handleMat()); head.position.y = 32;
      const hit = new THREE.Mesh(new THREE.CylinderGeometry(11, 11, 50, 8), hitMat()); hit.position.y = 18;
      this.parts.push(ball, shaft, head); this.hits.push(hit);
      for (const o of this.parts) { o.renderOrder = 30; k.add(o); }
      k.add(hit);
      this.tipPx = 46;
      const gl = new THREE.BufferGeometry().setFromPoints([new THREE.Vector3(), new THREE.Vector3()]);
      this.guide = new THREE.Line(gl, new THREE.LineDashedMaterial({ color: 0x8fd0ff, dashSize: 1, gapSize: 1, depthTest: false, transparent: true, opacity: 0.8 }));
      this.guide.renderOrder = 29; this.guide.frustumCulled = false; this.group.add(this.guide);
    } else {
      const shaft = new THREE.Mesh(new THREE.CylinderGeometry(1.6, 1.6, 52, 10), handleMat()); shaft.position.y = 26;
      const head = new THREE.Mesh(new THREE.ConeGeometry(7, 20, 18), handleMat()); head.position.y = 62;
      const base = new THREE.Mesh(new THREE.SphereGeometry(4, 14, 10), handleMat());
      const hit = new THREE.Mesh(new THREE.CylinderGeometry(11, 11, 84, 8), hitMat()); hit.position.y = 38;
      this.parts.push(shaft, head, base); this.hits.push(hit);
      for (const o of this.parts) { o.renderOrder = 30; k.add(o); }
      k.add(hit);
      this.tipPx = 74;
    }
  }

  anchor() { return this.origin.clone().addScaledVector(this.dir, this.value); }

  place(V) {
    const p = this.anchor(), k = this.knob;
    k.position.copy(p);
    k.quaternion.setFromUnitVectors(new THREE.Vector3(0, 1, 0), this.dir);
    const s = V._wpp(p); k.scale.setScalar(s);
    if (this.guide) {
      const a = this.guide.geometry.getAttribute('position');
      a.setXYZ(0, this.origin.x, this.origin.y, this.origin.z); a.setXYZ(1, p.x, p.y, p.z); a.needsUpdate = true;
      this.guide.material.dashSize = this.guide.material.gapSize = 4 * s;
      this.guide.computeLineDistances();
    }
    this.group.updateMatrixWorld(true);
    if (this.h.labelAway !== false) return this._labelAway(V, p, s);
    return V.toScreen(p.clone().addScaledVector(this.dir, this.tipPx * s));
  }

  // labelAway: the value box (CSS: starts 12px right of the returned point, centred vertically, about
  // LABEL_W x LABEL_H px) goes beyond the arrow tip along the arrow's screen direction, so it never covers the
  // shaft or the head; looking straight down the arrow, it goes to the right of the head.
  _labelAway(V, p, s) {
    const a = V.toScreen(p), t = V.toScreen(p.clone().addScaledVector(this.dir, (this.tipPx - 2) * s));
    let ux = t.x - a.x, uy = t.y - a.y;
    const len = Math.hypot(ux, uy);
    let cx, cy;
    if (len < 14) { cx = a.x + 14 + LABEL_W / 2; cy = a.y; }
    else {
      ux /= len; uy /= len;
      const gap = 8 + (LABEL_W / 2) * Math.abs(ux) + (LABEL_H / 2) * Math.abs(uy);
      cx = t.x + ux * gap; cy = t.y + uy * gap;
    }
    return { x: cx - LABEL_W / 2 - 12, y: cy, behind: t.behind };
  }

  // parameter along the handle's line closest to the mouse ray (null when looking straight down the line)
  _param(V, e) {
    const r = V.ray(e).ray;
    const w0 = this.origin.clone().sub(r.origin);
    const b = this.dir.dot(r.direction), d = this.dir.dot(w0), ee = r.direction.dot(w0);
    const den = 1 - b * b;
    if (den < 1e-4) return null;
    return (b * ee - d) / den;
  }

  beginDrag(V, e) { return { v0: this.value, t0: this._param(V, e) }; }

  dragValue(V, e, st) {
    const t = this._param(V, e);
    if (t == null || st.t0 == null) return null;
    return st.v0 + (t - st.t0);
  }
}
