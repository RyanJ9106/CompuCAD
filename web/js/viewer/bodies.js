// Body meshes, display modes, section plane and overhang colouring. Mixed into Viewer.
import * as THREE from 'three';
import { decodeF32, decodeU32, decodedMesh } from '../api.js';
import { disposeObject } from './dispose.js';

const MESH_CACHE_MAX_BYTES = 192 * 1024 * 1024;   // decoded arrays kept for the server's `have` list (8C)
const MESH_CACHE_MAX_ENTRIES = 80;
import { COLORS } from './constants.js';

export class BodiesPart {
  // ---------------------------------------------------------------- bodies
  setBodies(list) {
    const seen = new Set();
    for (const b of list) {
      seen.add(b.id);
      let entry = this.bodies.get(b.id);
      if (b.mesh) this.cacheMesh(b.key, b.mesh);
      const data = this.meshCache.get(b.key);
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
    this.trimMeshCache(new Set(list.map((b) => b.key)));
    for (const b of this.bodies.values()) this._applyPrintMat(b);   // print layout / component placement (new meshes too)
    this.applyDisplayMode();
    if (this.overhang) this.setOverhang(this.overhang);
  }

  // Mesh cache (8C): key -> decoded mesh (typed arrays, shared with the live body's buffers). Insertion order = last
  // use (LRU); capped by bytes and entries, entries of the bodies on screen are never dropped.
  cacheMesh(key, mesh) {
    const d = decodedMesh(mesh);
    const old = this.meshCache.get(key);
    if (old) { this.meshCache.delete(key); this._meshBytes -= old.bytes || 0; }
    this.meshCache.set(key, d);
    this._meshBytes = (this._meshBytes || 0) + (d.bytes || 0);
    return d;
  }

  trimMeshCache(keep) {
    if (this._meshBytes === undefined) this._meshBytes = [...this.meshCache.values()].reduce((a, d) => a + (d.bytes || 0), 0);
    for (const k of keep) { const d = this.meshCache.get(k); if (d) { this.meshCache.delete(k); this.meshCache.set(k, d); } }   // touched = newest
    for (const k of [...this.meshCache.keys()]) {
      if (this.meshCache.size <= MESH_CACHE_MAX_ENTRIES && this._meshBytes <= MESH_CACHE_MAX_BYTES) break;
      if (keep.has(k)) continue;
      this._meshBytes -= this.meshCache.get(k).bytes || 0;
      this.meshCache.delete(k);
    }
  }

  // Stage 5.0 components: each component is drawn at its placement. bodies / features / comps = {id: THREE.Matrix4}
  // (component -> assembly; identity placements are left out), faded = Set of body ids drawn translucent (bodies of
  // other components while one is active). Meshes, faces and edges stay in their own (model) frame; the matrix
  // goes on the mesh (raycasting follows it), and everything drawn from body / sketch / construction data follows
  // through bodyMatrix() / featMatrix() (picking.js, display.js, construction.js, preview.js, cosmetic.js).
  // The print view (setPrintLayout) replaces the placements: parts print in their own frame.
  setPlacements(pl) {
    this.bodyPlace = (pl && pl.bodies) || {};
    this.featPlace = (pl && pl.features) || {};
    this.compPlace = (pl && pl.comps) || {};
    this.fadedBodies = (pl && pl.faded) || new Set();
    for (const b of this.bodies.values()) this._applyPrintMat(b);
    this.applyDisplayMode();
  }

  // the matrix a body is drawn with (component placement or print layout), or null (identity)
  bodyMatrix(id) { const b = this.bodies.get(id); return b && !b.mesh.matrixAutoUpdate ? b.mesh.matrix : null; }
  // placement of a feature's sketch / construction geometry (null = identity / print view)
  featMatrix(id) { return (!this.printMats && this.featPlace && this.featPlace[id]) || null; }
  compMatrix(cid) { return (!this.printMats && cid && this.compPlace && this.compPlace[cid]) || null; }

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
    const c = !this.printMats && this.bodyPlace && this.bodyPlace[b.id];
    for (const o of [b.mesh, b.edges]) {
      if (m) { o.matrixAutoUpdate = false; o.matrix.set(...m); }
      else if (c) { o.matrixAutoUpdate = false; o.matrix.copy(c); }
      else { o.matrixAutoUpdate = true; o.position.set(0, 0, 0); o.quaternion.identity(); o.scale.set(1, 1, 1); o.updateMatrix(); }
      o.matrixWorldNeedsUpdate = true;
      o.updateMatrixWorld(true);   // picks before the next frame already see the placement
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
    disposeObject(e.mesh); disposeObject(e.edges);
  }

  applyDisplayMode() {
    for (const b of this.bodies.values()) {
      const m = b.mesh.material;
      m.wireframe = false;
      const faded = this.fadedBodies && this.fadedBodies.has(b.id);   // another component is active
      m.transparent = this.displayMode === 2 || faded; m.opacity = this.displayMode === 2 ? 0.15 : faded ? 0.25 : 1;
      m.depthWrite = this.displayMode !== 2 && !faded;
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
    const zOf = (b, p, i) => { const m = !this.printMats || b.mesh.matrixAutoUpdate ? null : b.mesh.matrix.elements; return m ? m[2] * p.getX(i) + m[6] * p.getY(i) + m[10] * p.getZ(i) + m[14] : p.getZ(i); };
    const nzOf = (b, n, i) => { const m = !this.printMats || b.mesh.matrixAutoUpdate ? null : b.mesh.matrix.elements; return m ? m[2] * n.getX(i) + m[6] * n.getY(i) + m[10] * n.getZ(i) : n.getZ(i); };
    let zmin = Infinity;
    // model view: overhangs in each part's own frame (component placements ignored), floor = lowest model point
    for (const b of this.bodies.values()) if (!this.printMats || b.mesh.matrixAutoUpdate) zmin = Math.min(zmin, b.mesh.geometry.boundingBox.min.z);
    const floor = (opts && opts.floor) || 0.05;
    for (const b of this.bodies.values()) {
      const g = b.mesh.geometry;
      if (!opts) { g.deleteAttribute('color'); b.mesh.material.vertexColors = false; b.mesh.material.needsUpdate = true; continue; }
      const n = g.getAttribute('normal'), p = g.getAttribute('position');
      const z0 = !this.printMats || b.mesh.matrixAutoUpdate ? zmin : 0;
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
