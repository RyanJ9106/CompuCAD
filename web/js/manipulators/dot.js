// Instance dots and client-side instance ghosts (roadmap Stage 2 / 2G; pattern.js, move.js).
//
//   dot:   {key, origin, skipped?}   click-only marker ("Suppression" dots): a filled ball, or a small grey
//                                    ring when the instance is suppressed. No drag; the viewer calls
//                                    cbs.onClick(key, spec) on a click (viewer/manipulator.js).
//   ghost: {key, ghost: {pos, idx} (base64, payload format), matrices: [[12 row-major 3x4], ...], holder?: {}}
//          translucent copies of a mesh, one per matrix (THREE.InstancedMesh). Not pickable. holder.w is set to
//          the widget so the owner can move the copies while a handle is dragged (setMatrices) without a
//          server round trip.
import * as THREE from 'three';
import { decodeF32, decodeU32 } from '../api.js';
import { Handle, handleMat, hitMat, v3 } from './base.js';

const GREY = 0x9aa4ae;

export class DotHandle extends Handle {
  constructor(h) {
    super(h);
    this.clickOnly = true;
    this.origin = v3(h.origin);
    const k = this.knob = new THREE.Group(); this.group.add(k);
    let vis;
    if (h.skipped) {
      vis = new THREE.Mesh(new THREE.TorusGeometry(4.5, 1.3, 8, 20), handleMat(GREY));
    } else {
      vis = new THREE.Mesh(new THREE.SphereGeometry(5, 14, 10), handleMat(h.color));
    }
    vis.renderOrder = 31;
    const hit = new THREE.Mesh(new THREE.SphereGeometry(10, 8, 6), hitMat());
    k.add(vis, hit);
    this.parts.push(vis); this.hits.push(hit);
    this.vis = vis;
  }

  place(V) {
    const k = this.knob;
    k.position.copy(this.origin);
    const s = V._wpp(this.origin); k.scale.setScalar(s);
    // rings face the camera
    if (this.h.skipped) k.quaternion.copy(V.camera.quaternion);
    this.group.updateMatrixWorld(true);
    return V.toScreen(this.origin.clone());
  }

  setColor(active) {
    if (this.h.skipped) { this.vis.material.color.set(active ? 0xd5dde5 : GREY); return; }
    super.setColor(active, false);
  }

  beginDrag() { return {}; }

  dragValue() { return null; }
}

// decoded ghost geometry per base64 string (the same selection is re-sent with every preview)
const GEOM = new Map();

function ghostGeometry(g) {
  const key = g.pos + '|' + g.idx;
  let geo = GEOM.get(key);
  if (!geo) {
    geo = new THREE.BufferGeometry();
    geo.setAttribute('position', new THREE.BufferAttribute(decodeF32(g.pos), 3));
    geo.setIndex(new THREE.BufferAttribute(decodeU32(g.idx), 1));
    geo.computeVertexNormals();
    if (GEOM.size > 8) GEOM.clear();
    GEOM.set(key, geo);
  }
  return geo;
}

// row-major 3x4 (backend gp_Trsf rows) -> THREE.Matrix4
export function mat4(m) {
  return new THREE.Matrix4().set(m[0], m[1], m[2], m[3], m[4], m[5], m[6], m[7], m[8], m[9], m[10], m[11], 0, 0, 0, 1);
}

export class GhostHandle extends Handle {
  constructor(h) {
    super(h);
    this.max = 0;
    this.mesh = null;
    if (h.ghost && h.ghost.pos) {
      this.geo = ghostGeometry(h.ghost);
      this.mat = new THREE.MeshStandardMaterial({ metalness: 0, roughness: 0.8, color: h.color != null ? h.color : 0x6fb6ff, transparent: true, opacity: 0.35, depthWrite: false, side: THREE.DoubleSide });
      this.setMatrices(h.matrices || []);
    }
    if (h.holder) h.holder.w = this;
  }

  setMatrices(ms) {
    if (!this.geo) return;
    const n = ms.length;
    if (!this.mesh || n > this.max) {
      if (this.mesh) this.group.remove(this.mesh);
      this.max = Math.max(n, 1);
      this.mesh = new THREE.InstancedMesh(this.geo, this.mat, this.max);
      this.mesh.frustumCulled = false;
      this.mesh.renderOrder = 5;
      this.group.add(this.mesh);
    }
    ms.forEach((m, i) => this.mesh.setMatrixAt(i, m.isMatrix4 ? m : mat4(m)));
    this.mesh.count = n;
    this.mesh.instanceMatrix.needsUpdate = true;
  }

  place() { return null; }

  setColor() {}

  beginDrag() { return {}; }

  dragValue() { return null; }

  dispose() {
    // the cached geometry is shared between rebuilds of the handles: only drop the material
    if (this.mat) this.mat.dispose();
  }
}
