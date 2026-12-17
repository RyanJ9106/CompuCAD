// Feature preview while a dialog is open (roadmap F3). Mixed into Viewer.
//
// The pickable bodies (this.bodies) hold the model *before* the edited feature while a selection field
// is active; the feature's result is drawn here as translucent, non-pickable meshes:
//   - the tool body (extrude / revolve / hole ...) coloured by operation: blue new/join, red cut,
//     yellow intersect;
//   - result bodies of modify features (fillet, shell, ...) in orange, and of cut/intersect in the body
//     colour;
//   - the displayed bodies the feature changes (`modified`) are ghosted, so the result inside them shows,
//     but they stay pickable (the raycaster only looks at this.bodies, never at the preview group).
// setPreviewIssues() draws lost references / bad edges in red.
import * as THREE from 'three';
import { decodeF32, decodeU32 } from '../api.js';
import { clearGroup } from './dispose.js';

export const PREVIEW_COLORS = { new: 0x3d9df3, join: 0x3d9df3, cut: 0xe5534b, intersect: 0xe6c84a, modify: 0xff8c1a };
const ISSUE_COLOR = 0xff1f4f; // red-magenta: must read against the orange modify preview
const GHOST_OPACITY = 0.22;
const noRaycast = () => {};

export class PreviewPart {
  _previewGroups() {
    if (!this.featurePreview) {
      this.featurePreview = new THREE.Group(); this.featurePreview.name = 'featurePreview';
      this.featureIssues = new THREE.Group(); this.featureIssues.name = 'featureIssues';
      this.world.add(this.featurePreview, this.featureIssues);
      this._pvGhost = new Set();
    }
  }

  // pv = payload.preview ({mode, op, tool, bodies, modified}) or null to clear. Call it before setBodies():
  // result meshes live in the shared meshCache (keys the server was told we `have`), which setBodies trims.
  setPreviewBodies(pv) {
    this._previewGroups();
    const grp = this.featurePreview;
    // 8C: meshes whose geometry did not change since the last preview are kept (matched by signature + source data)
    const prev = new Map();
    for (const o of [...grp.children]) { grp.remove(o); if (o.userData.pvSig) { const l = prev.get(o.userData.pvSig) || []; l.push(o); prev.set(o.userData.pvSig, l); } else { o.geometry.dispose(); o.material.dispose(); } }
    const hadGhost = this._pvGhost.size > 0;
    this._pvGhost = new Set((pv && pv.modified) || []);
    this.previewState = null;
    if (pv) {
      const parts = [];
      for (const b of pv.bodies || []) {
        const data = b.mesh ? this.cacheMesh(b.key, b.mesh) : this.meshCache.get(b.key);   // "pv:<key>": kept so the server need not resend it (have)
        if (!data) continue;
        // cut/intersect: the body as it will be (the tool shows in red/yellow); modify features: orange
        // b.op (parts library): a tool body of its own, coloured by what it does (join blue, cut red)
        const color = b.op ? (PREVIEW_COLORS[b.op] ?? PREVIEW_COLORS.join)
          : pv.op === 'cut' || pv.op === 'intersect' ? new THREE.Color(b.color || '#8fa9c4').getHex() : (PREVIEW_COLORS[pv.op] ?? PREVIEW_COLORS.modify);
        parts.push(this._placed(this._pvReuse(prev, data, color, 0.5, 'result', b.id), this.compMatrix(b.component || pv.component)));
      }
      if (pv.tool) parts.push(this._placed(this._pvReuse(prev, pv.tool, PREVIEW_COLORS[pv.op] ?? PREVIEW_COLORS.join, 0.35, 'tool', null), this.compMatrix(pv.component)));
      for (const p of parts) grp.add(...p);
      this.previewState = { mode: pv.mode, op: pv.op || null, ghosted: [...this._pvGhost] };
    }
    for (const l of prev.values()) for (const o of l) { o.geometry.dispose(); o.material.dispose(); }
    if (hadGhost) this.applyDisplayMode(); // restores previously ghosted bodies, then re-ghosts the current set
    else this._applyPreviewGhost();
    if (this._ghostShown) this._hidePreviewTool(true);   // a drag ghost (manipulator.js) stands in for the tool
  }

  // Stage 5.0: preview meshes of a feature in a placed component are drawn at its placement
  _placed(objs, M) {
    for (const o of objs) {
      if (M) { o.matrixAutoUpdate = false; o.matrix.copy(M); o.updateMatrixWorld(true); }
      else if (!o.matrixAutoUpdate) { o.matrixAutoUpdate = true; o.position.set(0, 0, 0); o.quaternion.identity(); o.scale.set(1, 1, 1); o.updateMatrix(); o.updateMatrixWorld(true); }   // reused mesh that was placed before
    }
    return objs;
  }

  _pvReuse(prev, data, color, opacity, role, bodyId) {
    const clip = !!this.sectionPlane;
    const sig = `${role}|${bodyId}|${color}|${opacity}|${clip}|${data.pos.length}|${data.idx.length}`;
    const l = prev.get(sig);
    if (l && l.length >= 2) {
      const mesh = l.find((o) => o.userData.role === role), lines = l.find((o) => o.userData.role === role + '-edges');
      const s = mesh && mesh.userData.src;
      if (mesh && lines && s && (s === data || (s.pos === data.pos && s.idx === data.idx && s.nrm === data.nrm))) { prev.delete(sig); return [mesh, lines]; }
    }
    const objs = this._previewMesh(data, color, opacity, role, bodyId);
    for (const o of objs) o.userData.pvSig = sig;
    objs[0].userData.src = data;
    return objs;
  }

  _previewMesh(data, color, opacity, role, bodyId) {
    const g = new THREE.BufferGeometry();
    g.setAttribute('position', new THREE.BufferAttribute(decodeF32(data.pos), 3));
    g.setIndex(new THREE.BufferAttribute(decodeU32(data.idx), 1));
    if (data.nrm) g.setAttribute('normal', new THREE.BufferAttribute(decodeF32(data.nrm), 3));
    else g.computeVertexNormals();
    g.computeBoundingSphere();
    const clip = this.sectionPlane ? [this.sectionPlane] : [];
    // drawn after the opaque bodies, never writes depth, pulled towards the camera so it wins on faces
    // it shares with a body
    const mat = new THREE.MeshStandardMaterial({
      color, metalness: 0.05, roughness: 0.7, transparent: true, opacity, depthWrite: false, side: THREE.DoubleSide,
      polygonOffset: true, polygonOffsetFactor: -1, polygonOffsetUnits: -2, clippingPlanes: clip,
    });
    const mesh = new THREE.Mesh(g, mat);
    mesh.userData = { kind: 'preview', role, bodyId };
    mesh.renderOrder = 5;
    mesh.raycast = noRaycast;
    const eg = new THREE.EdgesGeometry(g, 25);
    const lines = new THREE.LineSegments(eg, new THREE.LineBasicMaterial({ color, transparent: true, opacity: 0.9, clippingPlanes: clip }));
    lines.userData = { kind: 'preview', role: role + '-edges', bodyId };
    lines.renderOrder = 6;
    lines.raycast = noRaycast;
    return [mesh, lines];
  }

  // called from applyDisplayMode (which resets body materials) and setPreviewBodies
  _applyPreviewGhost() {
    if (!this._pvGhost || !this._pvGhost.size) return;
    for (const b of this.bodies.values()) {
      if (!this._pvGhost.has(b.id)) continue;
      const m = b.mesh.material;
      m.transparent = true; m.opacity = Math.min(m.opacity, GHOST_OPACITY); m.depthWrite = false;
      m.needsUpdate = true;
    }
  }

  // red markers for references the feature could not resolve: [{kind:'edge'|'face', bodyId, index} | {p:[x,y,z]}]
  setPreviewIssues(list) {
    this._previewGroups();
    const grp = this.featureIssues;
    clearGroup(grp);
    const pts = [];
    for (const it of list || []) {
      const b = it.bodyId != null ? this.bodies.get(it.bodyId) : null;
      if (it.kind === 'edge' && b && b.data.edges[it.index]) {
        const ed = b.data.edges[it.index], v = [];
        for (let i = 0; i < ed.n; i++) { const k = (ed.o + i) * 3; v.push(new THREE.Vector3(b.ep[k], b.ep[k + 1], b.ep[k + 2])); }
        const ln = new THREE.Line(new THREE.BufferGeometry().setFromPoints(v), new THREE.LineBasicMaterial({ color: ISSUE_COLOR, depthTest: false }));
        ln.renderOrder = 11; ln.raycast = noRaycast; ln.userData = { kind: 'issue' };
        // lines are 1 px in WebGL: dot the polyline so the edge stands out against the preview
        const dots = [];
        for (let i = 0; i + 1 < v.length; i++) for (let t = 0; t < 1; t += 1 / 32) dots.push(v[i].clone().lerp(v[i + 1], t));
        if (v.length) dots.push(v[v.length - 1]);
        const pg = new THREE.Points(new THREE.BufferGeometry().setFromPoints(dots), new THREE.PointsMaterial({ color: ISSUE_COLOR, size: 5, sizeAttenuation: false, depthTest: false }));
        pg.renderOrder = 11; pg.raycast = noRaycast; pg.userData = { kind: 'issue' };
        this._followBody(ln, b); this._followBody(pg, b);
        grp.add(ln, pg);
      } else if (it.kind === 'face' && b && b.data.faces[it.index]) {
        const f = b.data.faces[it.index], src = b.mesh.geometry;
        const g = new THREE.BufferGeometry();
        g.setAttribute('position', src.getAttribute('position'));
        g.setIndex(new THREE.BufferAttribute(src.index.array.slice(f.s, f.s + f.c), 1));
        const m = new THREE.Mesh(g, new THREE.MeshBasicMaterial({ color: ISSUE_COLOR, transparent: true, opacity: 0.55, depthWrite: false, polygonOffset: true, polygonOffsetFactor: -2, polygonOffsetUnits: -2, side: THREE.DoubleSide }));
        m.raycast = noRaycast; m.userData = { kind: 'issue', sharedPos: true };
        this._followBody(m, b);
        grp.add(m);
      } else if (Array.isArray(it.p) && it.p.length === 3 && it.p.every(Number.isFinite)) {
        pts.push(new THREE.Vector3(...it.p));
      }
    }
    if (pts.length) {
      const pg = new THREE.Points(new THREE.BufferGeometry().setFromPoints(pts), new THREE.PointsMaterial({ color: ISSUE_COLOR, size: 9, sizeAttenuation: false, depthTest: false }));
      pg.renderOrder = 11; pg.raycast = noRaycast; pg.userData = { kind: 'issue' };
      grp.add(pg);
    }
    return grp.children.length;
  }
}
