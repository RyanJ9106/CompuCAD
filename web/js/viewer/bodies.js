// Body meshes, display modes, section plane and overhang colouring. Mixed into Viewer.
import * as THREE from 'three';
import { decodeF32, decodeU32 } from '../api.js';
import { COLORS } from './constants.js';

export class BodiesPart {
  // ---------------------------------------------------------------- bodies
  setBodies(list) {
    const seen = new Set();
    for (const b of list) {
      seen.add(b.id);
      let entry = this.bodies.get(b.id);
      if (b.mesh) this.meshCache.set(b.key, b.mesh);
      const data = b.mesh || this.meshCache.get(b.key);
      if (!entry || entry.key !== b.key) {
        if (entry) this._disposeBody(entry);
        if (!data) continue;
        entry = this._makeBody(b, data);
        this.bodies.set(b.id, entry);
      }
      entry.info = b;
      entry.mesh.material.color.set(b.color);
      entry.mesh.visible = b.visible !== false;
      entry.edges.visible = entry.mesh.visible && this.displayMode !== 1;
    }
    for (const [id, e] of this.bodies) if (!seen.has(id)) { this._disposeBody(e); this.bodies.delete(id); }
    // trim mesh cache
    const keys = new Set(list.map((b) => b.key));
    if (this.meshCache.size > 60) for (const k of [...this.meshCache.keys()]) if (!keys.has(k)) this.meshCache.delete(k);
    if (this.printMats) for (const b of this.bodies.values()) this._applyPrintMat(b);
    this.applyDisplayMode();
    if (this.overhang) this.setOverhang(this.overhang);
  }

  // print view (web/js/print.js): {bodyId: row-major 4x4 model -> print matrix}; bodies without one are hidden.
  // null = back to model coordinates.
  setPrintLayout(mats) {
    this.printMats = mats || null;
    for (const b of this.bodies.values()) this._applyPrintMat(b);
    this.applyDisplayMode();
    if (this.overhang) this.setOverhang(this.overhang);
  }

  _applyPrintMat(b) {
    const m = this.printMats && this.printMats[b.id];
    for (const o of [b.mesh, b.edges]) {
      if (m) { o.matrixAutoUpdate = false; o.matrix.set(...m); }
      else { o.matrixAutoUpdate = true; o.position.set(0, 0, 0); o.quaternion.identity(); o.scale.set(1, 1, 1); o.updateMatrix(); }
      o.matrixWorldNeedsUpdate = true;
    }
    if (this.printMats && !m) b.mesh.visible = false;
  }

  _makeBody(b, data) {
    const pos = decodeF32(data.pos), nrm = decodeF32(data.nrm), idx = decodeU32(data.idx);
    const g = new THREE.BufferGeometry();
    g.setAttribute('position', new THREE.BufferAttribute(pos, 3));
    g.setAttribute('normal', new THREE.BufferAttribute(nrm, 3));
    g.setIndex(new THREE.BufferAttribute(idx, 1));
    g.computeBoundingSphere(); g.computeBoundingBox();
    const mat = new THREE.MeshStandardMaterial({ color: b.color, metalness: 0.15, roughness: 0.55, polygonOffset: true, polygonOffsetFactor: 1, polygonOffsetUnits: 1, side: THREE.DoubleSide });
    const mesh = new THREE.Mesh(g, mat);
    mesh.userData = { bodyId: b.id };
    const ep = decodeF32(data.edgePos);
    const segs = [];
    for (const e of data.edges) {
      for (let i = 0; i < e.n - 1; i++) {
        const a = (e.o + i) * 3, c = (e.o + i + 1) * 3;
        segs.push(ep[a], ep[a + 1], ep[a + 2], ep[c], ep[c + 1], ep[c + 2]);
      }
    }
    const eg = new THREE.BufferGeometry();
    eg.setAttribute('position', new THREE.BufferAttribute(new Float32Array(segs), 3));
    const edges = new THREE.LineSegments(eg, new THREE.LineBasicMaterial({ color: COLORS.edge }));
    this.bodyGroup.add(mesh, edges);
    const faceStarts = data.faces.map((f) => f.s);
    return { id: b.id, key: b.key, mesh, edges, data, ep, faceStarts };
  }

  _disposeBody(e) {
    this.bodyGroup.remove(e.mesh, e.edges);
    e.mesh.geometry.dispose(); e.edges.geometry.dispose();
  }

  applyDisplayMode() {
    for (const b of this.bodies.values()) {
      const m = b.mesh.material;
      m.wireframe = false;
      m.transparent = this.displayMode === 2; m.opacity = this.displayMode === 2 ? 0.15 : 1;
      m.depthWrite = this.displayMode !== 2;
      b.edges.visible = b.mesh.visible && this.displayMode !== 1;
      b.edges.material.color.set(this.displayMode === 2 ? 0xcfd8e3 : COLORS.edge);
      m.clippingPlanes = this.sectionPlane ? [this.sectionPlane] : [];
      b.edges.material.clippingPlanes = m.clippingPlanes;
      m.needsUpdate = true;
    }
    if (this._applyPreviewGhost) this._applyPreviewGhost(); // feature preview (viewer/preview.js) ghosts bodies
  }

  setSection(plane) { this.sectionPlane = plane; this.applyDisplayMode(); }

  setOverhang(opts) {
    this.overhang = opts;
    // print view: each body's own placement (normals and heights in print coordinates, every body on z = 0)
    const zOf = (b, p, i) => { const m = b.mesh.matrixAutoUpdate ? null : b.mesh.matrix.elements; return m ? m[2] * p.getX(i) + m[6] * p.getY(i) + m[10] * p.getZ(i) + m[14] : p.getZ(i); };
    const nzOf = (b, n, i) => { const m = b.mesh.matrixAutoUpdate ? null : b.mesh.matrix.elements; return m ? m[2] * n.getX(i) + m[6] * n.getY(i) + m[10] * n.getZ(i) : n.getZ(i); };
    let zmin = Infinity;
    for (const b of this.bodies.values()) if (b.mesh.matrixAutoUpdate) zmin = Math.min(zmin, b.mesh.geometry.boundingBox.min.z);
    const floor = (opts && opts.floor) || 0.05;
    for (const b of this.bodies.values()) {
      const g = b.mesh.geometry;
      if (!opts) { g.deleteAttribute('color'); b.mesh.material.vertexColors = false; b.mesh.material.needsUpdate = true; continue; }
      const n = g.getAttribute('normal'), p = g.getAttribute('position');
      const z0 = b.mesh.matrixAutoUpdate ? zmin : 0;
      const col = new Float32Array(n.count * 3);
      const lim = Math.cos(THREE.MathUtils.degToRad(90 - opts.angle));
      const base = new THREE.Color(b.info.color);
      for (let i = 0; i < n.count; i++) {
        const nz = nzOf(b, n, i), z = zOf(b, p, i);
        let c = base;
        if (nz < -lim && z > z0 + floor) c = new THREE.Color(0xe5534b);
        else if (nz < -lim * 0.8 && z > z0 + floor) c = new THREE.Color(0xe6b74a);
        col[i * 3] = c.r; col[i * 3 + 1] = c.g; col[i * 3 + 2] = c.b;
      }
      g.setAttribute('color', new THREE.BufferAttribute(col, 3));
      b.mesh.material.vertexColors = true;
      b.mesh.material.color.set(0xffffff);
      b.mesh.material.needsUpdate = true;
    }
  }
}
