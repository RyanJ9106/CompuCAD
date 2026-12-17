// Inactive sketches / profiles, markers. Mixed into Viewer. (Construction geometry: construction.js.)
import * as THREE from 'three';
import { buildSketchLines, regionMesh } from './sketchgeom.js';
import { detachChildren, disposeObject } from './dispose.js';

const addAll = (g, objs) => { for (const o of objs) g.add(o); };

export class DisplayPart {
  // ---------------------------------------------------------------- sketches (inactive display) & profiles
  // 8C: the display objects of a sketch are kept while its data (and placement) is unchanged, so a rebuild that did
  // not touch a sketch neither rebuilds nor re-uploads it; objects that are no longer shown are freed.
  setSketches(sketches, visibleIds, activeId, showProfilesFor) {
    const cache = this._skCache || (this._skCache = new Map());   // 'L:<fid>' / 'P:<fid>' -> {sig, objs}
    const fresh = new Map();
    detachChildren(this.sketchGroup); detachChildren(this.profileGroup);
    const get = (key, sig, make) => {
      const c = cache.get(key);
      if (c && c.sig === sig) { fresh.set(key, c); cache.delete(key); return c.objs; }
      const objs = make(); fresh.set(key, { sig, objs }); return objs;
    };
    for (const [fid, sk] of Object.entries(sketches || {})) {
      if (!sk.plane || fid === activeId) continue;
      const M = this.featMatrix(fid);   // a sketch on a placed component (Stage 5.0)
      const msig = M ? M.elements.join(',') : '';
      const place = (o) => { if (M) { o.matrixAutoUpdate = false; o.matrix.copy(M); o.updateMatrixWorld(true); } return o; };
      if (visibleIds.has(fid)) {
        const sig = msig + '|' + JSON.stringify({ ...sk, regions: undefined, linked: undefined });
        addAll(this.sketchGroup, get('L:' + fid, sig, () => [place(buildSketchLines(sk, { color: 0x8fb8e0, constructionColor: 0xb08050 }))]));
      }
      if ((visibleIds.has(fid) || (showProfilesFor && showProfilesFor.has(fid))) && sk.regions) {
        const sig = msig + '|' + JSON.stringify(sk.regions);
        addAll(this.profileGroup, get('P:' + fid, sig, () => {
          const out = [];
          sk.regions.forEach((r, i) => {
            if (!r.mesh) return;
            const m = place(regionMesh(r, 0x3d9df3, 0.08));
            m.userData = { kind: 'profile', sketch: fid, index: i, sample: r.sample };
            out.push(m);
          });
          return out;
        }));
      }
    }
    for (const c of cache.values()) for (const o of c.objs) disposeObject(o);   // no longer shown
    this._skCache = fresh;
  }

  // small crosshair markers (centre of mass, interference locations); optional m.label = short text (loft section numbers)
  setMarkers(list) {
    if (!this.markers) { this.markers = new THREE.Group(); this.scene.add(this.markers); }
    const g = this.markers;
    g.children.slice().forEach((c) => { g.remove(c); if (!c.isSprite) c.geometry.dispose(); if (c.material.map) c.material.map.dispose(); c.material.dispose(); });
    for (const m of list || []) {
      const s = m.size || 3, p = new THREE.Vector3(...m.p);
      const pts = [[-s, 0, 0], [s, 0, 0], [0, -s, 0], [0, s, 0], [0, 0, -s], [0, 0, s]].map((v) => p.clone().add(new THREE.Vector3(...v)));
      const seg = new THREE.LineSegments(new THREE.BufferGeometry().setFromPoints(pts), new THREE.LineBasicMaterial({ color: m.color || 0xff4fa0, depthTest: false }));
      seg.renderOrder = 10; g.add(seg);
      const dot = new THREE.Mesh(new THREE.SphereGeometry(s * 0.25, 12, 8), new THREE.MeshBasicMaterial({ color: m.color || 0xff4fa0, depthTest: false }));
      dot.position.copy(p); dot.renderOrder = 10; g.add(dot);
      if (m.label) {
        const cv = document.createElement('canvas'); cv.width = cv.height = 64;
        const cx = cv.getContext('2d');
        cx.fillStyle = '#' + new THREE.Color(m.color || 0xff4fa0).getHexString();
        cx.beginPath(); cx.arc(32, 32, 30, 0, Math.PI * 2); cx.fill();
        cx.fillStyle = '#fff'; cx.font = 'bold 38px sans-serif'; cx.textAlign = 'center'; cx.textBaseline = 'middle';
        cx.fillText(String(m.label), 32, 34);
        const sp = new THREE.Sprite(new THREE.SpriteMaterial({ map: new THREE.CanvasTexture(cv), depthTest: false, sizeAttenuation: false }));
        const ls = m.labelSize || 0.04; sp.scale.set(ls, ls, 1); sp.center.set(-0.15, -0.15); sp.position.copy(p); sp.renderOrder = 11; g.add(sp);
      }
    }
  }
}
