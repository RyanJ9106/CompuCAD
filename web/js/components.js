// Components (Stage 5.0): the App side of cad/core/assembly.py. Mixed into App (main.js `Object.assign`).
//
// Project format: `components` {cid: {name, bodies: [ids], grounded, position: {t: [x,y,z], r: [rx,ry,rz] deg
// about X, Y, Z in turn}, color?, visible?}}, `activeComponent`, features carry `component`. The payload gives
// `components`, `placements` {cid: 16 floats row-major}, `bodyComponent` {body: cid}, `featureComponent`
// {feature: cid} and `activeComponent` (all absent for a file without components).
//
// Every component is modelled in its own frame; its placement is only applied where things are drawn:
//   - viewer.setPlacements({bodies, features, comps, faded}) puts the matrices on the body meshes, sketches,
//     construction geometry and previews (viewer/*.js);
//   - picks go back to the component's frame through selection.js toComponentFrame (App.handlePick);
//   - manipulators of a feature dialog are moved by featureMatrix(f) (manipulators/registry.js).
// Free move: the context menu's Move shows a triad (manipulators/triad.js) that changes the placement live
// (no rebuild); Capture Position writes it to `position` (one undo step). No timeline entry.
import * as THREE from 'three';
import { triadHandles } from './manipulators/triad.js';

const esc = (s) => String(s ?? '').replace(/[&<>"]/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]));
const r6 = (v) => +(+v).toFixed(6);
const AX = { x: new THREE.Vector3(1, 0, 0), y: new THREE.Vector3(0, 1, 0), z: new THREE.Vector3(0, 0, 1) };

// position {t, r} (numbers) -> Matrix4 (R = Rz·Ry·Rx about the component origin, then translate); same as assembly.py
export function positionMatrix(pos, ev = (x) => +x) {
  const t = (pos && pos.t) || [0, 0, 0], r = (pos && pos.r) || [0, 0, 0];
  const e = new THREE.Euler(...r.map((a) => THREE.MathUtils.degToRad(ev(a) || 0)), 'ZYX');
  return new THREE.Matrix4().makeRotationFromEuler(e).setPosition(...t.map((x) => ev(x) || 0));
}

// Matrix4 -> position {t, r}
export function matrixPosition(M) {
  const e = new THREE.Euler().setFromRotationMatrix(M, 'ZYX');
  const p = new THREE.Vector3().setFromMatrixPosition(M);
  const clean = (v) => { const x = r6(v); return Object.is(x, -0) ? 0 : x; };
  return { t: p.toArray().map(clean), r: [e.x, e.y, e.z].map((a) => clean(THREE.MathUtils.radToDeg(a))) };
}

const isIdentity = (M) => M.elements.every((v, i) => Math.abs(v - (i % 5 === 0 ? 1 : 0)) < 1e-12);

export const ComponentsPart = {
  // ---------------------------------------------------------------- lookups
  hasComponents() { return !!(this.project && this.project.components && Object.keys(this.project.components).length); },

  // placement of component `cid` as drawn now (live drag override, else the payload's), null = identity
  compMatrix(cid) {
    if (!cid || !this.hasComponents() || !this.project.components[cid]) return null;
    const live = this._livePlace && this._livePlace[cid];
    if (live) return isIdentity(live) ? null : live;
    const pl = this.payload && this.payload.placements && this.payload.placements[cid];
    if (!pl) return null;
    const M = new THREE.Matrix4().set(...pl);
    return isIdentity(M) ? null : M;
  },

  bodyComp(bid) { return (this.payload && this.payload.bodyComponent && this.payload.bodyComponent[bid]) || ''; },
  bodyMatrix(bid) { return this.compMatrix(this.bodyComp(bid)); },

  // the component a feature works in: the backend's answer (featureComponent / preview.component), else its own
  // `component`, else the component of the first body one of its references names
  featureComp(f) {
    if (!f || !this.hasComponents()) return '';
    if (this.dialog && this.dialog.def.assembly && f === this.dialog.f) return '';   // 5A joints: drawn in world coordinates
    const p = this.payload || {};
    if (p.featureComponent && p.featureComponent[f.id]) return p.featureComponent[f.id];
    if (p.preview && p.preview.id === f.id && p.preview.component) return p.preview.component;
    if (f.component && this.project.components[f.component]) return f.component;
    let found = '';
    const walk = (v) => {
      if (found || !v || typeof v !== 'object') return;
      if (Array.isArray(v)) { v.forEach(walk); return; }
      if (typeof v.body === 'string' && this.bodyComp(v.body)) { found = this.bodyComp(v.body); return; }
      for (const [k, x] of Object.entries(v)) {
        if (k === 'sketch' && typeof x === 'string' && p.featureComponent && p.featureComponent[x]) { found = p.featureComponent[x]; return; }
        walk(x);
      }
    };
    walk(f);
    return found;
  },
  featureMatrix(f) { return f ? this.compMatrix(this.featureComp(typeof f === 'string' ? { id: f } : f)) : null; },

  // the placement a viewer hit was drawn with (selection.js toComponentFrame)
  hitMatrix(hit) {
    if (!hit || !this.hasComponents() || (this.print && this.print.active)) return null;
    if (hit.bodyId) return this.bodyMatrix(hit.bodyId);
    if (hit.sketch) return this.featureMatrix({ id: hit.sketch });
    if (hit.src === 'cpoint' && hit.id) return this.featureMatrix({ id: hit.id });
    return null;
  },

  // a payload sketch plane where the sketch is drawn (the sketcher works in that plane; 2D data is unchanged)
  worldPlane(fid, plane) {
    const M = this.featureMatrix({ id: fid });
    if (!M || !plane) return plane;
    const P = (a) => new THREE.Vector3(...a).applyMatrix4(M).toArray();
    const D = (a) => new THREE.Vector3(...a).transformDirection(M).toArray();
    const out = { ...plane };
    for (const k of Object.keys(plane)) {
      if (!Array.isArray(plane[k]) || plane[k].length !== 3) continue;
      out[k] = k === 'origin' ? P(plane[k]) : D(plane[k]);
    }
    return out;
  },

  // highlights / markers with stored (component-frame) points -> where they show
  placePoints(list, M) {
    if (!M) return list;
    return (list || []).map((it) => (it && Array.isArray(it.p) && !it.world && !it.bodyId ? { ...it, p: new THREE.Vector3(...it.p).applyMatrix4(M).toArray() } : it));
  },

  // bodies as the viewer shows them: bodies of hidden components are hidden
  viewerBodies() {
    const list = (this.payload && this.payload.bodies) || [];
    if (!this.hasComponents()) return list;
    const comps = this.project.components;
    return list.map((b) => { const c = comps[this.bodyComp(b.id)]; return c && c.visible === false ? { ...b, visible: false } : b; });
  },

  // push the current placements / fading to the viewer (cheap: no rebuild)
  applyPlacements() {
    const V = this.viewer;
    if (!this.hasComponents()) { if (V.bodyPlace && (Object.keys(V.bodyPlace).length || Object.keys(V.featPlace).length || V.fadedBodies.size)) V.setPlacements(null); return; }
    const p = this.payload || {};
    const comps = {}, bodies = {}, features = {};
    for (const cid of Object.keys(this.project.components)) { const M = this.compMatrix(cid); if (M) comps[cid] = M; }
    for (const [bid, cid] of Object.entries(p.bodyComponent || {})) if (comps[cid]) bodies[bid] = comps[cid];
    for (const [fid, cid] of Object.entries(p.featureComponent || {})) if (comps[cid]) features[fid] = comps[cid];
    const act = this.project.activeComponent;
    const faded = new Set();
    if (act && this.project.components[act]) for (const b of p.bodies || []) if (this.bodyComp(b.id) !== act) faded.add(b.id);
    V.setPlacements({ bodies, features, comps, faded });
  },

  // live placement change (triad drag): bodies, sketches, construction geometry and highlights follow
  _redrawPlaced() {
    this.applyPlacements();
    this.refreshSketchDisplay();
    if (this.payload) {
      this.viewer.setCosmeticThreads(this.payload.features);
      this.viewer.setConstruction(this.payload, (id) => { const f = this.project.features.find((x) => x.id === id); return f && f.visible !== false; }, this.dialog && this.dialog.f.id, null);
    }
    this.viewer.renderHighlights();
  },

  // ---------------------------------------------------------------- editing
  _compEdit(fn, rebuild = true) {
    this.pushUndo();
    this.project.components = this.project.components || {};
    fn(this.project.components);
    if (!Object.keys(this.project.components).length) { delete this.project.components; delete this.project.activeComponent; }
    this.scheduleSave();
    if (rebuild) this.rebuild(); else { this.applyPlacements(); this.viewer.setBodies(this.viewerBodies()); this.renderBrowser(); }
  },

  _newCompId() {
    const used = new Set(Object.keys(this.project.components || {}));
    let n = 1; while (used.has('c' + n)) n++;
    return 'c' + n;
  },
  _newCompName() {
    const used = new Set(Object.values(this.project.components || {}).map((c) => c.name));
    let n = 1; while (used.has('Component' + n)) n++;
    return 'Component' + n;
  },

  // New Component (empty: it becomes the active one) or from bodies (they leave their old component; a single
  // old placed component's placement is kept, so the bodies stay where they are drawn)
  newComponent(bodyIds = null) {
    const ids = [...new Set(bodyIds || [])];
    const cid = this._newCompId(), name = this._newCompName();
    const olds = [...new Set(ids.map((b) => this.bodyComp(b)))];
    const keep = olds.length === 1 && olds[0] && this.project.components && this.project.components[olds[0]];
    const pos = keep && keep.position ? JSON.parse(JSON.stringify(keep.position)) : { t: [0, 0, 0], r: [0, 0, 0] };
    this._compEdit((comps) => {
      for (const c of Object.values(comps)) if (Array.isArray(c.bodies)) c.bodies = c.bodies.filter((b) => !ids.includes(b));
      comps[cid] = { name, bodies: ids, grounded: false, position: pos };
      if (!ids.length) this.project.activeComponent = cid;
    });
    this.toast(ids.length ? `${name}: ${ids.length} bod${ids.length === 1 ? 'y' : 'ies'}` : `${name} created and activated: new features go into it`, 'ok');
    return cid;
  },

  selectedBodyIds() { return [...new Set((this.selection || []).map((s) => s && s.bodyId).filter(Boolean))]; },

  renameComponent(cid) {
    const c = this.project.components[cid]; if (!c) return;
    const n = prompt('Component name', c.name || cid);
    if (n) this._compEdit((comps) => { comps[cid].name = n; }, false);
  },

  activateComponent(cid) {
    this.pushUndo();
    if (cid && this.project.components && this.project.components[cid]) this.project.activeComponent = cid;
    else delete this.project.activeComponent;
    this.scheduleSave();
    this.applyPlacements(); this.renderBrowser();
  },

  groundComponent(cid, on) { this._compEdit((comps) => { comps[cid].grounded = !!on; }, false); },
  showComponent(cid, on) { this._compEdit((comps) => { comps[cid].visible = !!on; }, false); },

  deleteComponent(cid) {
    if (!this.confirmDeleteComponent(cid)) return;   // 5C: instances of an in-project original (assembly/linked.js)
    this._compEdit((comps) => {
      this.deleteInstancesOf(comps, cid);   // 5C: promote the first instance of a linked original / delete instances
      delete comps[cid];
      if (this.project.activeComponent === cid) delete this.project.activeComponent;
      for (const f of this.project.features) if (f.component === cid) delete f.component;
    });
  },

  // a feature made now belongs to the active component
  stampComponent(f) { const a = this.project.activeComponent; if (a && this.project.components && this.project.components[a]) f.component = a; },

  // ---------------------------------------------------------------- free move (triad) + Capture Position
  startComponentMove(cid) {
    const c = this.project.components && this.project.components[cid]; if (!c) return;
    if (c.grounded) { this.toast(`${c.name || cid} is grounded: unground it to move it`, 'err'); return; }
    let jplan = null;
    if (this.jointDriven && this.jointDriven(cid)) {   // 5B: a jointed component moves only along its joints' free motion
      jplan = this.dragPlan(cid);
      if (!jplan || jplan.fixed) { this.toast(`${c.name || cid} is held by its joints: edit or suppress a joint to move it`, 'err'); return; }
    }
    if (this.dialog) this.closeDialog(false);
    const base = this.compMatrix(cid) || new THREE.Matrix4();
    this._livePlace = { [cid]: base.clone() };
    this.compMove = { cid, base: base.clone(), cur: base.clone(), center: this._compCenter(cid) };
    if (jplan) {
      this.compMove.jplan = jplan;
      this.compMove.u = Object.fromEntries(this.jointReps().map(({ r }) => [r.id, { ...(r.values || {}) }]));
    }
    this._compMoveBar(true);
    this.updateManipulator();
  },

  // centre of the component's bodies in its own frame
  _compCenter(cid) {
    const box = new THREE.Box3();
    for (const b of this.viewer.bodies.values()) if (this.bodyComp(b.id) === cid && b.mesh.geometry.boundingBox) box.union(b.mesh.geometry.boundingBox);
    return box.isEmpty() ? new THREE.Vector3() : box.getCenter(new THREE.Vector3());
  },

  _compTriad() {
    const m = this.compMove;
    const origin = m.center.clone().applyMatrix4(m.cur);
    const handles = triadHandles({ key: 'cm', origin });
    this.viewer.setHandles(handles, {
      onDrag: (k, v) => { this._compSet(this._compDelta(k, v, origin).multiply(m.base)); },
      onEnd: (k, v) => { this._compSet(this._compDelta(k, v, origin).multiply(m.base)); m.base = m.cur.clone(); this._compTriad(); },
      onText: (k, s) => { const v = this.evalExpr(s); if (!Number.isFinite(v)) return; this._compSet(this._compDelta(k, k.split('.').pop()[0] === 'p' ? [v, 0] : v, origin).multiply(m.base)); m.base = m.cur.clone(); this._compTriad(); },
    });
  },

  // the Move triad asks for placement T; a jointed component gets the nearest placement its joints allow (5B)
  _compSet(T) {
    const m = this.compMove;
    if (m.jplan) {
      const pl = this.jointFitTo(m, T);
      m.cur = (pl[m.cid] || T).clone();
      this._livePlace = pl;
    } else { m.cur = T; this._livePlace[m.cid] = m.cur.clone(); }
    this._redrawPlaced();
  },

  _compDelta(key, v, at) {
    const s = key.split('.').pop();
    if (s[0] === 't') { const a = AX[s[1]]; return new THREE.Matrix4().makeTranslation(a.x * v, a.y * v, a.z * v); }
    if (s[0] === 'p') { const t = AX[s[1]].clone().multiplyScalar(v[0]).addScaledVector(AX[s[2]], v[1]); return new THREE.Matrix4().makeTranslation(t.x, t.y, t.z); }
    if (s[0] === 'r') {
      const r = new THREE.Matrix4().makeRotationAxis(AX[s[1]], THREE.MathUtils.degToRad(v));
      return new THREE.Matrix4().makeTranslation(at.x, at.y, at.z).multiply(r).multiply(new THREE.Matrix4().makeTranslation(-at.x, -at.y, -at.z));
    }
    return new THREE.Matrix4();
  },

  // write the dragged placement into the file (one undo step) and leave the move
  captureComponentPosition() {
    const m = this.compMove; if (!m) return;
    if (m.jplan) { this.commitJointedMove(m); return; }   // 5B: writes the joint values instead of a position
    const pos = matrixPosition(m.cur);
    this.endComponentMove(false);
    this._livePlace = { [m.cid]: m.cur.clone() };   // keep it drawn there until the rebuild brings the placement
    this._compEdit((comps) => { if (comps[m.cid]) comps[m.cid].position = pos; });
    this.toast('Position captured', 'ok');
  },

  endComponentMove(revert = true) {
    if (!this.compMove) return;
    this.compMove = null;
    if (revert) { this._livePlace = null; this._redrawPlaced(); }
    this._compMoveBar(false);
    this.viewer.setHandles(null);
    this.updateManipulator();
  },

  _compMoveBar(on) {
    let bar = document.getElementById('comp-move-bar');
    if (!on) { if (bar) bar.remove(); return; }
    if (!bar) { bar = document.createElement('div'); bar.id = 'comp-move-bar'; document.body.appendChild(bar); }
    const c = this.project.components[this.compMove.cid];
    bar.innerHTML = `<span>Move <b>${esc(c.name || this.compMove.cid)}</b>: drag the triad</span><button class="btn primary" data-act="capture">Capture Position</button><button class="btn" data-act="cancel">Cancel</button>`;
    bar.querySelector('[data-act=capture]').onclick = () => this.captureComponentPosition();
    bar.querySelector('[data-act=cancel]').onclick = () => this.endComponentMove(true);
  },

  // ---------------------------------------------------------------- browser tree + menus
  // the Components folder rows (renderBrowser): one row per component, its bodies under it
  componentRows(node, eye) {
    const comps = (this.project && this.project.components) || {};
    const act = this.project.activeComponent;
    const pcomps = Object.fromEntries(((this.payload && this.payload.components) || []).map((c) => [c.id, c]));
    const rows = [];
    for (const [cid, c] of Object.entries(comps)) {
      const nb = pcomps[cid] ? pcomps[cid].bodies.length : (c.bodies || []).length;
      const d = node(`${eye(c.visible !== false)}<span class="ticon cmp">${c.grounded ? '&#128204;' : '&#9635;'}</span><span class="name">${act === cid ? '<b>' : ''}${esc(c.name || cid)}${act === cid ? '</b> <span class="muted">(active)</span>' : ''}</span>${this.componentRowExtra(cid, c)}<span class="tcount">${nb}</span>`, 'tcomp' + (c.visible === false ? ' tdim' : '') + (act === cid ? ' active' : ''));
      d.dataset.comp = cid;
      d.querySelector('.eye').onclick = (e) => { e.stopPropagation(); this.showComponent(cid, c.visible === false); };
      d.onclick = () => {
        const ids = pcomps[cid] ? pcomps[cid].bodies : [];
        this.selection = ids.map((b) => ({ kind: 'body', bodyId: b }));
        this.viewer.setSelection(this.selection); this.renderBrowser(); this.renderProps();
      };
      d.ondblclick = () => this.activateComponent(act === cid ? null : cid);
      d.oncontextmenu = (e) => { e.preventDefault(); e.stopPropagation(); this.componentMenu(cid, e); };
      rows.push(d);
    }
    return rows;
  },

  componentMenu(cid, e) {
    const c = this.project.components[cid]; if (!c) return;
    const act = this.project.activeComponent === cid;
    this.popMenu([
      [act ? 'Deactivate' : 'Activate', () => this.activateComponent(act ? null : cid)],
      ['Move', () => this.startComponentMove(cid)],
      ['Rename', () => this.renameComponent(cid)],
      [c.grounded ? 'Unground' : 'Ground', () => this.groundComponent(cid, !c.grounded)],
      [c.visible === false ? 'Show' : 'Hide', () => this.showComponent(cid, c.visible === false)],
      null,
      ...this.componentMenuItems(cid),   // 5C: Duplicate / Copy / Open Source / Break Link (assembly/linked.js)
      null,
      ['Delete Component', () => this.deleteComponent(cid)],
    ], e.clientX, e.clientY);
  },

  componentsFolderMenu(e) {
    const sel = this.selectedBodyIds();
    this.popMenu([
      ['New Component', () => this.newComponent()],
      ...(sel.length ? [[`New Component from ${sel.length} selected bod${sel.length === 1 ? 'y' : 'ies'}`, () => this.newComponent(sel)]] : []),
      ...(this.project.activeComponent ? [['Activate root (no component)', () => this.activateComponent(null)]] : []),
      null,
      ...this.componentsFolderItems(),   // 5C: Insert Component from File / Paste / Bill of Materials
    ], e.clientX, e.clientY);
  },
};
