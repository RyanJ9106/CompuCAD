// Camera: projection, view animation, fit, orbit / pan, screen <-> world helpers. Mixed into Viewer.
import * as THREE from 'three';
import { Z_UP } from './constants.js';

export class CameraPart {
  // ---------------------------------------------------------------- camera
  resize() {
    const el = this.canvas.parentElement;
    const w = el.clientWidth, h = el.clientHeight;
    const oldW = this.width;
    this.width = w; this.height = h;
    this.renderer.setSize(w, h, false);
    this.persp.aspect = w / Math.max(h, 1);
    this.applyCamera();
    // a side panel opening/closing changes the width at the right edge: keep the model where it
    // was on screen instead of re-centring it (no jump under the cursor, e.g. mid arrow-drag)
    if (oldW && h && w !== oldW) this.pan(-(w - oldW) / 2, 0);
  }

  applyCamera() {
    const pos = this.target.clone().addScaledVector(this.dir, this.dist);
    for (const cam of [this.persp, this.ortho]) {
      cam.position.copy(pos);
      cam.up.copy(this.up);
      cam.lookAt(this.target);
    }
    const h = 2 * this.dist * Math.tan(THREE.MathUtils.degToRad(this.persp.fov / 2));
    const w = h * (this.width / Math.max(this.height, 1));
    Object.assign(this.ortho, { left: -w / 2, right: w / 2, top: h / 2, bottom: -h / 2 });
    this.ortho.near = -this.dist * 50; this.ortho.far = this.dist * 50;
    this.persp.near = Math.max(this.dist / 1000, 0.01); this.persp.far = this.dist * 100;
    this.persp.updateProjectionMatrix(); this.ortho.updateProjectionMatrix();
    this.camera = this.useOrtho ? this.ortho : this.persp;
    this.keyLight.position.copy(pos).addScaledVector(this.up, this.dist * 0.5);
    this.keyLight.target.position.copy(this.target);
    if (this.rimLight) {
      this.rimLight.position.copy(this.target).addScaledVector(this.target.clone().sub(pos), 1).addScaledVector(this.up, this.dist * 0.8);
      this.rimLight.target.position.copy(this.target);
    }
  }

  setProjection(ortho) { this.useOrtho = ortho; this.applyCamera(); }

  animateTo(dir, up, target, dist, ms = 350) {
    const d0 = this.dir.clone(), u0 = this.up.clone(), t0 = this.target.clone(), s0 = this.dist;
    const d1 = dir.clone().normalize(), u1 = up.clone().normalize();
    const t1 = target ? target.clone() : t0, s1 = dist || s0;
    const q0 = new THREE.Quaternion().setFromRotationMatrix(new THREE.Matrix4().lookAt(d0, new THREE.Vector3(), u0));
    const q1 = new THREE.Quaternion().setFromRotationMatrix(new THREE.Matrix4().lookAt(d1, new THREE.Vector3(), u1));
    const start = performance.now();
    cancelAnimationFrame(this._anim);
    const step = () => {
      let k = Math.min((performance.now() - start) / ms, 1);
      k = k < 0.5 ? 2 * k * k : 1 - Math.pow(-2 * k + 2, 2) / 2;
      const q = q0.clone().slerp(q1, k);
      const m = new THREE.Matrix4().makeRotationFromQuaternion(q);
      this.dir.set(m.elements[8], m.elements[9], m.elements[10]).normalize();
      this.up.set(m.elements[4], m.elements[5], m.elements[6]).normalize();
      this.target.lerpVectors(t0, t1, k);
      this.dist = s0 + (s1 - s0) * k;
      this.applyCamera();
      if (k < 1) this._anim = requestAnimationFrame(step);
    };
    step();
  }

  setView(dir, up) {
    dir = dir.clone().normalize();
    if (!up) {
      up = Math.abs(dir.z) > 0.99 ? new THREE.Vector3(0, dir.z > 0 ? 1 : 1, 0) : Z_UP.clone();
      if (Math.abs(dir.z) > 0.99 && dir.z < 0) up = new THREE.Vector3(0, -1, 0).negate();
    }
    this.animateTo(dir, up);
  }

  home() { this.animateTo(new THREE.Vector3(1, -1.2, 0.9), Z_UP.clone()); setTimeout(() => this.fit(), 360); }

  visibleBox() {
    const box = new THREE.Box3();
    for (const b of this.bodies.values()) if (b.mesh.visible) box.expandByObject(b.mesh);
    for (const o of [this.sketchGroup, this.activeSketchGroup, this.previewGroup]) if (o.children.length) box.expandByObject(o);
    return box;
  }

  fit(box) {
    box = box || this.visibleBox();
    if (box.isEmpty()) { box = new THREE.Box3(new THREE.Vector3(-50, -50, 0), new THREE.Vector3(50, 50, 20)); }
    const c = box.getCenter(new THREE.Vector3());
    const r = Math.max(box.getSize(new THREE.Vector3()).length() / 2, 5);
    const dist = r / Math.tan(THREE.MathUtils.degToRad(this.persp.fov / 2)) * 1.15;
    this.animateTo(this.dir, this.up, c, dist, 300);
  }

  ndc(e) {
    const r = this.canvas.getBoundingClientRect();
    return new THREE.Vector2(((e.clientX - r.left) / r.width) * 2 - 1, -((e.clientY - r.top) / r.height) * 2 + 1);
  }

  ray(e) {
    const rc = new THREE.Raycaster();
    rc.setFromCamera(e.isVector2 ? e : this.ndc(e), this.camera);
    return rc;
  }

  cursorWorld(e) {
    const rc = this.ray(e);
    const meshes = [...this.bodies.values()].filter((b) => b.mesh.visible).map((b) => b.mesh);
    const hits = rc.intersectObjects(meshes, false);
    if (hits.length) return hits[0].point;
    const n = this.dir.clone();
    const pl = new THREE.Plane().setFromNormalAndCoplanarPoint(n, this.target);
    const p = new THREE.Vector3();
    return rc.ray.intersectPlane(pl, p) ? p : this.target.clone();
  }

  orbit(dx, dy) {
    const k = 0.006;
    const qz = new THREE.Quaternion().setFromAxisAngle(Z_UP, -dx * k);
    const right = new THREE.Vector3().crossVectors(this.up, this.dir).normalize();
    const qx = new THREE.Quaternion().setFromAxisAngle(right, -dy * k);
    const q = qz.multiply(qx);
    this.dir.applyQuaternion(q).normalize();
    this.up.applyQuaternion(q).normalize();
    this.applyCamera();
  }

  pan(dx, dy) {
    const h = 2 * this.dist * Math.tan(THREE.MathUtils.degToRad(this.persp.fov / 2));
    const s = h / this.height;
    const right = new THREE.Vector3().crossVectors(this.up, this.dir).normalize();
    this.target.addScaledVector(right, -dx * s).addScaledVector(this.up, dy * s);
    this.applyCamera();
  }

  toScreen(v) {
    const p = v.clone().project(this.camera);
    return { x: (p.x + 1) / 2 * this.width, y: (1 - p.y) / 2 * this.height, behind: p.z > 1 };
  }

  pixelSize() { // world units per pixel at target
    return 2 * this.dist * Math.tan(THREE.MathUtils.degToRad(this.persp.fov / 2)) / this.height;
  }
}
