// Construction geometry display (2H): construction planes, axes and points, plus the live preview of the
// plane / axis / point being edited in a dialog. Mixed into Viewer.
//   payload.planes {id: {origin, xDir, yDir, normal, center?, size?: [w, h]}}  drawn as a w x h rectangle at
//                  `center` (sized to the reference geometry by cad/features/construct.py); 60 x 60 at origin
//                  for old payloads
//   payload.axes   {id: {origin, dir, a?, b?}}   dashed segment a..b (else +-40 about origin)
//   payload.points {id: [x, y, z]}               screen-sized dot + ring (picked through dialogs/snap.js)
// The edited feature: while a selection field is active the displayed model is the one *before* it, so the
// feature is not in the payload; setConstructionPreview draws it from payload.preview.handles instead
// (non-pickable, highlighted). Plane meshes keep userData {kind: 'plane', id} (picking.js ray-tests
// this.constructionPlanes) and axis lines userData {kind: 'axis', id} with a 2-point geometry (_axisSegments).
import * as THREE from 'three';

const YELLOW = 0xe8c95a;
const ACTIVE = 0xf39c34;   // the edited feature

function disposeGroup(g) {
  g.children.slice().forEach((c) => {
    g.remove(c);
    c.traverse((o) => {
      if (o.geometry) o.geometry.dispose();
      if (o.material) { if (o.material.map) o.material.map.dispose(); o.material.dispose(); }
    });
  });
}

function planeMesh(pl, color, opacity) {
  const [w, h] = pl.size && pl.size.every((v) => v > 1e-6) ? pl.size : [60, 60];
  const m = new THREE.Mesh(new THREE.PlaneGeometry(w, h), new THREE.MeshBasicMaterial({ color, transparent: true, opacity, side: THREE.DoubleSide, depthWrite: false }));
  m.add(new THREE.LineSegments(new THREE.EdgesGeometry(m.geometry), new THREE.LineBasicMaterial({ color })));
  const basis = new THREE.Matrix4().makeBasis(new THREE.Vector3(...pl.xDir), new THREE.Vector3(...pl.yDir), new THREE.Vector3(...pl.normal));
  m.quaternion.setFromRotationMatrix(basis);
  m.position.set(...(pl.center || pl.origin));
  return m;
}

function axisLine(ax, color) {
  let a, b;
  if (ax.a && ax.b) { a = new THREE.Vector3(...ax.a); b = new THREE.Vector3(...ax.b); }
  else {
    const o = new THREE.Vector3(...ax.origin), d = new THREE.Vector3(...ax.dir).normalize();
    a = o.clone().addScaledVector(d, -40); b = o.clone().addScaledVector(d, 40);
  }
  const line = new THREE.Line(new THREE.BufferGeometry().setFromPoints([a, b]), new THREE.LineDashedMaterial({ color, dashSize: 2, gapSize: 1.2, depthTest: false }));
  line.computeLineDistances(); line.renderOrder = 5;
  return line;
}

let DOT_TEX = null;
function dotTexture() {
  if (DOT_TEX) return DOT_TEX;
  const cv = document.createElement('canvas'); cv.width = cv.height = 64;
  const cx = cv.getContext('2d');
  cx.strokeStyle = '#fff'; cx.lineWidth = 6;
  cx.beginPath(); cx.arc(32, 32, 24, 0, Math.PI * 2); cx.stroke();
  cx.fillStyle = '#fff'; cx.beginPath(); cx.arc(32, 32, 9, 0, Math.PI * 2); cx.fill();
  DOT_TEX = new THREE.CanvasTexture(cv);
  return DOT_TEX;
}

function pointSprite(p, color, scale = 0.022) {
  const sp = new THREE.Sprite(new THREE.SpriteMaterial({ map: dotTexture(), color, depthTest: false, sizeAttenuation: false, transparent: true }));
  sp.scale.set(scale, scale, 1); sp.position.set(...p); sp.renderOrder = 9;
  return sp;
}

export class ConstructionPart {
  _cgroup(name) {
    if (!this[name]) { this[name] = new THREE.Group(); this.world.add(this[name]); }
    return this[name];
  }

  setConstructionPlanes(planes, visible) {
    disposeGroup(this.constructionPlanes);
    for (const [id, pl] of Object.entries(planes || {})) {
      if (!visible(id)) continue;
      const m = planeMesh(pl, YELLOW, 0.12);
      const M = this.featMatrix(id);   // on a placed component (Stage 5.0)
      if (M) { m.applyMatrix4(M); m.updateMatrixWorld(true); }
      m.userData = { kind: 'plane', id, name: null };
      this.constructionPlanes.add(m);
    }
  }

  setConstructionAxes(axes, visible) {
    const g = this._cgroup('constructionAxes');
    disposeGroup(g);
    for (const [id, ax] of Object.entries(axes || {})) {
      if (!visible(id)) continue;
      const line = axisLine(ax, YELLOW);
      const M = this.featMatrix(id);
      if (M) { line.geometry.applyMatrix4(M); line.computeLineDistances(); }   // _axisSegments reads the positions
      line.userData = { kind: 'axis', id };
      g.add(line);
    }
  }

  // construction points: [{id, p}] kept on the viewer for snapping (dialogs/snap.js `cpoint`)
  setConstructionPoints(points, visible) {
    const g = this._cgroup('constructionPoints');
    disposeGroup(g);
    this.cpoints = [];
    for (let [id, p] of Object.entries(points || {})) {
      if (!visible(id) || !Array.isArray(p) || !p.every(Number.isFinite)) continue;
      const M = this.featMatrix(id);
      if (M) p = new THREE.Vector3(...p).applyMatrix4(M).toArray();   // drawn / snapped where it shows
      const sp = pointSprite(p, YELLOW);
      sp.userData = { kind: 'cpoint', id };
      g.add(sp);
      this.cpoints.push({ id, p });
    }
  }

  // the plane / axis / point being edited (h = payload.preview.handles: {kind: plane|axis|point, ...}); null clears
  setConstructionPreview(h, M) {
    const g = this._cgroup('constructionPreview');
    disposeGroup(g);
    // the edited feature's component placement (Stage 5.0; payload.preview.component)
    if (M) { g.matrixAutoUpdate = false; g.matrix.copy(M); } else { g.matrixAutoUpdate = true; g.matrix.identity(); }
    g.matrixWorldNeedsUpdate = true;
    if (!h || !h.kind) return;
    if (h.kind === 'plane' && h.xDir && h.normal) g.add(planeMesh(h, ACTIVE, 0.2));
    else if (h.kind === 'axis' && h.a && h.b) g.add(axisLine(h, ACTIVE));
    else if (h.kind === 'point' && h.p) g.add(pointSprite(h.p, ACTIVE, 0.028));
    if (h.path && h.path.point) g.add(pointSprite(h.path.point, ACTIVE, 0.018));
  }

  // everything at once from a rebuild payload; `visible(id)` = the feature's eye toggle; `edited` = the open
  // dialog's feature id and `preview` its payload.preview (drawn highlighted, never twice)
  setConstruction(p, visible, edited, preview) {
    const vis = (id) => id !== edited && visible(id);
    this.setConstructionPlanes(p.planes, vis);
    this.setConstructionAxes(p.axes, vis);
    this.setConstructionPoints(p.points, vis);
    this.setConstructionPreview(edited && preview && preview.handles && ['plane', 'axis', 'point'].includes(preview.handles.kind) ? preview.handles : null,
      preview && this.compMatrix(preview.component));
  }
}
