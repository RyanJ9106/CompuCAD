// Joints (Stage 5A): the App side of cad/assembly/joints.py. Mixed into App (main.js `Object.assign`).
//
// Format: project `joints` [{id, name, type, a: {component, origin}, b: {component, origin}, flip, angle, offset,
// axis, value: {rot, slide, ...}, limits (stored only), asBuilt, suppressed}] and `rigidGroups`
// [{id, name, components: [cid...]}] (or plain [cid...] lists). Joints are assembly items, not timeline features:
// editing one changes placements only (the backend never rebuilds features for it).
// Payload: `joints` [{id, status, message?, dof: [{key, kind, axis}], frame (world joint frame), frameA / frameB
// (origins in their component's frame), child, pre, post, inv, moves}] and `rigidGroups` statuses.
//   child placement = pre . motion(q)^(+-1) . post   (motion as in joints.py; inv = the tree runs A -> B)
// so the dialog's manipulator and the play button move components without asking the backend.
//
// UI: ASSEMBLE toolbar (Joint, As-built Joint, Rigid Group, Joint Origin), the joint dialog (dialogs/schemas/joint.js,
// field dialogs/fields/jointorigin.js: snap points on the hovered face with a preview triad), an animated preview of
// A moving onto B, a play button for the free DOF, joint glyphs at the joint frames (viewer/joints.js) and the Joints
// folder in the browser (edit / suppress / delete).
import * as THREE from 'three';
import { FeatureDialog } from './dialogs/core.js';
import { matrixPosition } from './components.js';
import { faceItem, edgeItem, toComponentFrame } from './selection.js';

const okRep = (r) => !!r && (r.status === 'ok' || r.status === 'warning');   // a limit clamp is a warning, the joint still works

const esc = (s) => String(s ?? '').replace(/[&<>"]/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]));
const r6 = (v) => +(+v).toFixed(6);
const DEG = Math.PI / 180;

export const JOINT_TYPES = [['rigid', 'Rigid'], ['revolute', 'Revolute'], ['slider', 'Slider'], ['cylindrical', 'Cylindrical'],
  ['pin_slot', 'Pin-slot'], ['planar', 'Planar'], ['ball', 'Ball']];
export const JOINT_TYPE_LABEL = Object.fromEntries(JOINT_TYPES);
const AXV = { x: [1, 0, 0], y: [0, 1, 0], z: [0, 0, 1] };
export const DOF_LABEL = { rot: 'Rotation', slide: 'Slide', slide2: 'Slide 2', pitch: 'Pitch', yaw: 'Yaw' };

// [[key, 'rot' | 'slide', axis]] of a joint (same as joints.py dof_of)
export function jointDof(j) {
  const ax = AXV[String((j && j.axis) || 'z').toLowerCase()] || AXV.z;
  switch (j && j.type) {
    case 'revolute': return [['rot', 'rot', ax]];
    case 'slider': return [['slide', 'slide', ax]];
    case 'cylindrical': return [['rot', 'rot', ax], ['slide', 'slide', ax]];
    case 'pin_slot': return [['rot', 'rot', AXV.z], ['slide', 'slide', AXV.x]];
    case 'planar': return [['slide', 'slide', AXV.x], ['slide2', 'slide', AXV.y], ['rot', 'rot', AXV.z]];
    case 'ball': return [['pitch', 'rot', AXV.x], ['yaw', 'rot', AXV.y], ['rot', 'rot', AXV.z]];
    default: return [];
  }
}

const R = (axis, deg) => new THREE.Matrix4().makeRotationAxis(new THREE.Vector3(...axis).normalize(), deg * DEG);
const T = (v) => new THREE.Matrix4().makeTranslation(v[0], v[1], v[2]);

// motion of the free DOF at values q {key: number} (same as joints.py motion)
export function jointMotion(j, q) {
  const g = (k) => +(q[k] || 0);
  const d = Object.fromEntries(jointDof(j).map(([k, , ax]) => [k, ax]));
  switch (j.type) {
    case 'revolute': return R(d.rot, g('rot'));
    case 'slider': return T(d.slide.map((x) => x * g('slide')));
    case 'cylindrical': return T(d.slide.map((x) => x * g('slide'))).multiply(R(d.rot, g('rot')));
    case 'pin_slot': return T([g('slide'), 0, 0]).multiply(R(AXV.z, g('rot')));
    case 'planar': return T([g('slide'), g('slide2'), 0]).multiply(R(AXV.z, g('rot')));
    case 'ball': return R(AXV.z, g('rot')).multiply(R(AXV.y, g('yaw'))).multiply(R(AXV.x, g('pitch')));
    default: return new THREE.Matrix4();
  }
}

const M4 = (a) => new THREE.Matrix4().set(...a);
const canonical = (d) => {
  const a = d.map(Math.abs); let k = 0;
  if (a[1] > a[k] + 1e-9) k = 1;
  if (a[2] > a[k] + 1e-9) k = 2;
  return d[k] < 0 ? d.map((x) => -x) : d.slice();
};

// 4x4 frame (THREE.Matrix4) from origin, Z and an optional X (default X: world X projected, else world Y)
export function jointFrame(o, z, x) {
  const Z = new THREE.Vector3(...z).normalize();
  let X = null;
  if (x) { X = new THREE.Vector3(...x); X.addScaledVector(Z, -X.dot(Z)); if (X.length() < 1e-6) X = null; }
  if (!X) for (const a of [[1, 0, 0], [0, 1, 0]]) { const v = new THREE.Vector3(...a); v.addScaledVector(Z, -v.dot(Z)); if (v.length() > 0.1) { X = v; break; } }
  X.normalize();
  const Y = new THREE.Vector3().crossVectors(Z, X);
  return new THREE.Matrix4().makeBasis(X, Y, Z).setPosition(...o);
}

export const JointsPart = {
  // ---------------------------------------------------------------- lookups
  jointReport(id) { return ((this.payload && this.payload.joints) || []).find((r) => r.id === id) || null; },
  groupReport(id) { return ((this.payload && this.payload.rigidGroups) || []).find((r) => r.id === id) || null; },

  // is component cid positioned by a joint / rigid group (it cannot be dragged freely in 5A)
  jointDriven(cid) {
    const p = this.payload || {};
    if ((p.joints || []).some((r) => okRep(r) && (r.moves || []).includes(cid))) return true;
    return (p.rigidGroups || []).some((g) => g.status === 'ok' && (g.components || []).includes(cid) && (p.joints || []).some((r) => okRep(r) && (r.moves || []).some((m) => g.components.includes(m))));
  },

  isAssembleTool(name) { return ['joint', 'joint_asbuilt', 'rigid_group', 'drive_joints', 'motion_link'].includes(name); },

  runAssembleTool(name) {
    if (!this.hasComponents()) { this.toast('Joints connect components: make components first (right-click the Components folder)', 'err'); return; }
    if (name === 'joint') this.openAssemblyDialog('joint');
    else if (name === 'joint_asbuilt') this.openAssemblyDialog('joint_asbuilt');
    else if (name === 'rigid_group') this.openAssemblyDialog('rigid_group');
    else if (name === 'drive_joints') this.openDriveJoints();   // 5B (assembly/motion.js)
    else if (name === 'motion_link') this.openMotionLink();
  },

  _newItemId(list, prefix) { const used = new Set(list.map((x) => x && x.id)); let n = 1; while (used.has(prefix + n)) n++; return prefix + n; },
  _newItemName(list, base) { const used = new Set(list.map((x) => x && x.name)); let n = 1; while (used.has(base + n)) n++; return base + n; },

  // normalise rigidGroups to objects (the dialog / tree edit them in place)
  _groups() {
    const g = this.project.rigidGroups = this.project.rigidGroups || [];
    g.forEach((x, i) => { if (Array.isArray(x)) g[i] = { id: `rg${i + 1}`, name: `RigidGroup${i + 1}`, components: x }; });
    return g;
  },

  // open the joint / as-built joint / rigid group dialog (a new item, or `item` to edit)
  openAssemblyDialog(type, item = null) {
    if (this.dialog) this.closeDialog(false);
    if (this.measure) this.toggleMeasure();
    if (this.compMove) this.endComponentMove(true);
    if (this.print.active) this.setTab('solid');
    const wel = document.querySelector('#welcome'); if (wel) wel.remove();
    this.pushUndo();
    let it = item;
    if (type === 'motion_link') {
      const list = this._links();
      if (!it) { it = { id: this._newItemId(list, 'ml'), name: this._newItemName(list, 'MotionLink'), a: { joint: null, key: null }, b: { joint: null, key: null }, ratio: '1', offset: '0' }; list.push(it); }
    } else if (type === 'rigid_group') {
      const list = this._groups();
      if (!it) { it = { id: this._newItemId(list, 'rg'), name: this._newItemName(list, 'RigidGroup'), components: [] }; list.push(it); }
    } else {
      const list = this.project.joints = this.project.joints || [];
      if (!it) {
        it = { id: this._newItemId(list, 'j'), name: this._newItemName(list, type === 'joint_asbuilt' ? 'AsBuilt' : 'Joint'), type: type === 'joint_asbuilt' ? 'revolute' : 'rigid',
          a: { component: null, origin: null }, b: { component: null, origin: null }, flip: false, angle: '0', offset: ['0', '0', '0'], value: {} };
        if (type === 'joint_asbuilt') { it.asBuilt = true; delete it.flip; delete it.angle; delete it.offset; }
        list.push(it);
      }
    }
    this._jointHover = null;
    this.dialog = new FeatureDialog(this, type, it, !item);
    this.previewFeature();
    this.refreshToolbar();
    this.updateManipulator();
    this.updateJointGlyphs();
  },

  editJoint(j) { this.openAssemblyDialog(j.asBuilt ? 'joint_asbuilt' : 'joint', j); },

  // inline status of an open joint / rigid group dialog (applyPayload)
  assemblyDialogStatus() {
    const d = this.dialog, f = d.f;
    if (d.type === 'rigid_group') {
      if ((f.components || []).length < 2) return { status: 'ok', info: 'Click two or more components to lock together', block: true };
      return this.groupReport(f.id);
    }
    if (d.type === 'motion_link') {
      if (!f.a || !f.a.joint || !f.a.key || !f.b || !f.b.joint || !f.b.key) return { status: 'ok', info: 'Pick the driving motion (A) and the driven motion (B)', block: true };
      return ((this.payload && this.payload.motionLinks) || []).find((r) => r.id === f.id) || { status: 'ok' };
    }
    const asb = d.type === 'joint_asbuilt';
    if (!f.a || f.a.component == null || (!asb && !f.a.origin)) return { status: 'ok', info: asb ? 'Click component 1 (the one that moves)' : 'Pick the joint origin on component 1 (the one that moves)', block: true };
    if (!f.b || f.b.component == null || !f.b.origin) return { status: 'ok', info: asb ? 'Pick where the joint is, on component 2' : 'Pick the joint origin on component 2 (it stays)', block: true };
    return this.jointReport(f.id);
  },

  // ---------------------------------------------------------------- snap points (jointorigin field)
  // candidates on a face hit (in the face's component frame): [{kind, p, z, x?, spec}] , first = face centre
  jointSnapCandidates(hit) {
    hit = toComponentFrame(hit);
    const b = this.viewer.bodies.get(hit.bodyId); if (!b || !b.data) return [];
    const info = hit.info, edges = b.data.edges || [];
    const n = info.n || [0, 0, 1];
    const planar = info.t === 'plane';
    const face = faceItem(hit);
    const out = [];
    let c = info.p, z = n;
    if ((info.t === 'cylinder' || info.t === 'cone') && info.axis && info.o) {
      const ax = canonical(info.axis), o = new THREE.Vector3(...info.o), p = new THREE.Vector3(...info.p);
      const a = new THREE.Vector3(...ax);
      c = o.addScaledVector(a, p.sub(new THREE.Vector3(...info.o)).dot(a)).toArray(); z = ax;
    }
    out.push({ kind: 'face_center', p: c, z, spec: { kind: 'face_center', face } });
    const seen = new Set();
    for (const ei of info.fe || []) {
      const ed = edges[ei]; if (!ed) continue;
      const ei2 = edgeItem(ed, hit.bodyId);
      if (ed.t === 'circle' && ed.c) out.push({ kind: 'circle_center', p: ed.c, z: planar ? n : (info.axis ? canonical(info.axis) : n), spec: { kind: 'circle_center', edge: ei2, face } });
      if (ed.m) out.push({ kind: 'edge_mid', p: ed.m, z: n, x: ed.dir ? canonical(ed.dir) : null, spec: { kind: 'edge_mid', edge: ei2, face } });
      for (const v of [ed.a, ed.b]) {
        if (!v) continue;
        const k = v.map((x) => x.toFixed(4)).join(',');
        if (seen.has(k)) continue;
        seen.add(k);
        out.push({ kind: 'vertex', p: v, z: n, spec: { kind: 'vertex', p: v.map(r6), face } });
      }
    }
    return out;
  },

  // the snap point under the cursor on a face hit (nearest candidate within 18 px, else the face centre)
  jointSnapAt(hit, e) {
    const cands = this.jointSnapCandidates(hit); if (!cands.length) return null;
    const V = this.viewer, r = V.canvas.getBoundingClientRect();
    const mx = e ? e.clientX - r.left : null, my = e ? e.clientY - r.top : null;
    const M = this.bodyMatrix(hit.bodyId);
    let best = cands[0], bd = 18;
    if (e) for (const c of cands.slice(1)) {
      const w = new THREE.Vector3(...c.p); if (M) w.applyMatrix4(M);
      const s = V.toScreen(w); if (s.behind) continue;
      const d = Math.hypot(s.x - mx, s.y - my);
      if (d < bd) { bd = d; best = c; }
    }
    return { ...best, bodyId: hit.bodyId, comp: this.bodyComp(hit.bodyId), frame: jointFrame(best.p, best.z, best.x) };
  },

  // viewer pointer moves while a jointorigin field is active: preview triad at the snap point
  jointPointer(type, e) {
    if (type !== 'move') return false;
    const d = this.dialog;
    const fd = d && d.def.fields.find((x) => x.key === d.activeField);
    if (!fd || fd.type !== 'jointorigin' || fd.componentOnly) { if (this._jointHover) { this._jointHover = null; this.updateJointGlyphs(); } return false; }
    const hit = this.viewer.pickAt(e);
    const s = hit && hit.kind === 'face' ? this.jointSnapAt(hit, e) : null;
    const key = s ? `${s.bodyId}:${s.kind}:${s.p.join(',')}` : '';
    if (key !== (this._jointHoverKey || '')) {
      this._jointHoverKey = key;
      this._jointHover = s;
      this.updateJointGlyphs();
      if (s) this.hoverStatus(`${{ face_center: 'Face centre', circle_center: 'Circle centre', edge_mid: 'Edge midpoint', vertex: 'Vertex' }[s.kind]}: click to place the joint origin`);
    }
    return false;
  },

  // world frame of a stored origin: payload frames (resolved by the backend) or the frame cached at pick time
  _originWorld(f, side) {
    const sideObj = f[side]; if (!sideObj || !sideObj.origin) return null;
    const rep = this.jointReport(f.id);
    const key = side === 'a' ? 'frameA' : 'frameB';
    let L = rep && rep[key] ? M4(rep[key]) : (PICKED.get(sideObj.origin) || null);
    if (!L) return null;
    const P = this.compMatrix(sideObj.component);
    return P ? P.clone().multiply(L) : L;
  },

  // joint glyphs + the open dialog's origin triads / hover triad (viewer/joints.js)
  updateJointGlyphs() {
    const V = this.viewer; if (!V.setJointGlyphs) return;
    const p = this.payload || {};
    if (this.print && this.print.active) { V.setJointGlyphs([], []); return; }
    const size = this._glyphSize();
    const glyphs = [];
    const d = this.dialog;
    const editing = d && (d.type === 'joint' || d.type === 'joint_asbuilt') ? d.f.id : null;
    for (const r of p.joints || []) {
      if (!r.frame || r.status === 'suppressed') continue;
      const j = (this.project.joints || []).find((x) => x.id === r.id); if (!j || j.suppressed) continue;
      glyphs.push({ m: M4(r.frame), dof: r.dof || [], status: r.status, size, hl: r.id === editing || r.id === this._jointSel });
    }
    const triads = [];
    if (editing) {
      for (const side of ['a', 'b']) { const m = this._originWorld(d.f, side); if (m) triads.push({ m, size, side }); }
    }
    if (d && d.type === 'joint_origin' && d.f.origin) {
      const st = p.jointOrigins && p.jointOrigins[d.f.id];
      const L = st ? M4(st.frame) : PICKED.get(d.f.origin);
      if (L) { const P = this.featureMatrix(d.f); triads.push({ m: P ? P.clone().multiply(L) : L, size }); }
    }
    for (const [fid, jo] of Object.entries(p.jointOrigins || {})) {
      const f = this.project.features.find((x) => x.id === fid);
      if (!f || f.visible === false || (d && d.f === f)) continue;
      const P = this.featureMatrix(f);
      triads.push({ m: P ? P.clone().multiply(M4(jo.frame)) : M4(jo.frame), size: size * 0.7, dim: true });
    }
    if (this._jointHover) {
      const P = this.bodyMatrix(this._jointHover.bodyId);
      triads.push({ m: P ? P.clone().multiply(this._jointHover.frame) : this._jointHover.frame, size, hover: true });
    }
    V.setJointGlyphs(glyphs, triads);
  },

  _glyphSize() {
    const box = new THREE.Box3();
    for (const b of this.viewer.bodies.values()) if (b.mesh.visible && b.mesh.geometry.boundingBox) box.union(b.mesh.geometry.boundingBox.clone().applyMatrix4(b.mesh.matrixWorld));
    const dg = box.isEmpty() ? 50 : box.getSize(new THREE.Vector3()).length();
    return Math.min(25, Math.max(3, dg * 0.06));
  },

  // ---------------------------------------------------------------- animation (preview of A moving onto B, play)
  // called by applyPayload with the matrices drawn before the new payload: components a joint moved glide there
  animateJointPlacements(prev) {
    const d = this.dialog;
    if (!d || !d.def.assembly || this._jointPlay || this.compMove) return;
    const from = {}, to = {};
    for (const cid of Object.keys(this.project.components || {})) {
      const a = prev[cid] || new THREE.Matrix4(), b = this.compMatrix(cid) || new THREE.Matrix4();
      if (a.elements.some((x, i) => Math.abs(x - b.elements[i]) > 1e-7)) { from[cid] = a.clone(); to[cid] = b.clone(); }
    }
    if (!Object.keys(to).length) return;
    cancelAnimationFrame(this._jointAnimF);
    const t0 = performance.now(), dur = 420;
    const dec = (M) => { const p = new THREE.Vector3(), q = new THREE.Quaternion(), s = new THREE.Vector3(); M.decompose(p, q, s); return { p, q }; };
    const A = Object.fromEntries(Object.entries(from).map(([k, M]) => [k, dec(M)])), B = Object.fromEntries(Object.entries(to).map(([k, M]) => [k, dec(M)]));
    const step = () => {
      const t = Math.min(1, (performance.now() - t0) / dur), e = t * t * (3 - 2 * t);
      const live = {};
      for (const k of Object.keys(B)) {
        const p = A[k].p.clone().lerp(B[k].p, e), q = A[k].q.clone().slerp(B[k].q, e);
        live[k] = new THREE.Matrix4().compose(p, q, new THREE.Vector3(1, 1, 1));
      }
      this._livePlace = t < 1 ? live : null;
      this._redrawPlaced();
      if (t < 1) this._jointAnimF = requestAnimationFrame(step);
    };
    this._livePlace = Object.fromEntries(Object.entries(from).map(([k, M]) => [k, M.clone()]));
    this._jointAnimF = requestAnimationFrame(step);
  },

  // placements of the components the joints move when joint j is at values q (client side, no backend; limits and
  // motion links applied, assembly/motion.js): {cid: Matrix4}, null when the joint is not solved
  jointPlacementsAt(j, q) {
    const r = this.jointReport(j.id);
    if (!okRep(r) || !r.pre || !r.child) return null;
    return this.jointSolveClient({ [j.id]: q }, { clamp: true });
  },

  jointValues(j) {
    const v = j.value || {};
    return Object.fromEntries(jointDof(j).map(([k]) => [k, this.evalExpr(v[k] ?? '0') || 0]));
  },

  // play the joint's free DOF once (rotations: a full turn, or min -> max of the limits; slides: back and forth)
  playJoint(j, done) {
    if (this._jointPlay) { this.stopJointPlay(); return; }
    const dof = jointDof(j);
    if (!dof.length) { this.toast('A rigid joint has no motion to play', 'err'); return; }
    if (!this.jointPlacementsAt(j, this.jointValues(j))) { this.toast('Finish the joint first (it has an error or is not solved yet)', 'err'); return; }
    const q0 = this.jointValues(j), lim = j.limits || {};
    const span = this._glyphSize() * 2;
    const t0 = performance.now(), dur = 2600 * dof.length;
    this._jointPlay = { done };
    const step = () => {
      if (!this._jointPlay) return;
      const t = Math.min(1, (performance.now() - t0) / dur);
      const k = Math.min(dof.length - 1, Math.floor(t * dof.length)), u = t * dof.length - k;
      const q = { ...q0 };
      const [key, kind] = dof[k];
      const L = lim[key] || {};
      const lo = L.min != null ? this.evalExpr(L.min) : null, hi = L.max != null ? this.evalExpr(L.max) : null;
      if (Number.isFinite(lo) && Number.isFinite(hi)) q[key] = u < 0.5 ? lo + (hi - lo) * (u * 2) : hi - (hi - lo) * ((u - 0.5) * 2);
      else if (kind === 'rot') q[key] = q0[key] + 360 * u;
      else q[key] = q0[key] + span * Math.sin(u * 2 * Math.PI);
      const pl = this.jointPlacementsAt(j, q);
      if (pl) { this._livePlace = pl; this._redrawPlaced(); }
      if (t < 1) this._jointPlayF = requestAnimationFrame(step); else this.stopJointPlay();
    };
    this._jointPlayF = requestAnimationFrame(step);
  },

  stopJointPlay() {
    if (!this._jointPlay) return;
    const done = this._jointPlay.done;
    cancelAnimationFrame(this._jointPlayF);
    this._jointPlay = null;
    this._livePlace = null;
    this._redrawPlaced();
    if (done) done();
  },

  // the dialog manipulator dragged a DOF value: the components follow at once (no backend)
  jointLiveValue(j, key, v) {
    j.value = j.value || {};
    const L = this.jointLimit(j.id, key);   // limits (assembly/motion.js): the handle stops at them
    if (L) { if (L.min != null && v < L.min) v = L.min; if (L.max != null && v > L.max) v = L.max; }
    j.value[key] = String(+(+v).toFixed(3));
    const pl = this.jointPlacementsAt(j, this.jointValues(j));
    if (pl) { this._livePlace = pl; this._redrawPlaced(); }
    const inp = document.querySelector(`#dialog [data-jv="${key}"] input`);
    if (inp && inp !== document.activeElement) inp.value = j.value[key];
  },

  // as-built joints keep the positions as drawn: write them into the components' captured positions
  captureDrawnPositions(cids) {
    for (const cid of cids) {
      const c = cid && this.project.components && this.project.components[cid];
      if (!c) continue;
      const M = this.compMatrix(cid) || new THREE.Matrix4();
      c.position = matrixPosition(M);
    }
  },

  // ---------------------------------------------------------------- browser tree + menus
  jointRows(node) {
    const rows = [];
    const p = this.payload || {};
    const comps = this.project.components || {};
    const cname = (c) => (c === '' ? 'Root' : (comps[c] && comps[c].name) || c || '?');
    const badge = (r) => (r && r.status === 'error' ? `<span class="tbadge err" title="${esc(r.message || 'Error')}">!</span>` : r && r.status === 'warning' ? `<span class="tbadge warn" title="${esc(r.message || 'Warning')}">!</span>` : '');
    for (const j of this.project.joints || []) {
      const r = (p.joints || []).find((x) => x.id === j.id);
      const label = `${JOINT_TYPE_LABEL[j.type] || j.type}${j.asBuilt ? ', as-built' : ''}`;
      const d = node(`<span class="tw"></span><span class="ticon jnt">&#9901;</span><span class="name">${esc(j.name || j.id)} <span class="muted">${esc(label)}: ${esc(cname(j.a && j.a.component))} &rarr; ${esc(cname(j.b && j.b.component))}</span></span>${badge(r)}`,
        'tjoint' + (j.suppressed ? ' tdim' : '') + (this._jointSel === j.id ? ' selected' : ''));
      d.dataset.joint = j.id;
      if (r && r.message) d.title = r.message;
      d.onclick = () => { this._jointSel = this._jointSel === j.id ? null : j.id; this.updateJointGlyphs(); this.renderBrowser(); if (r && r.message) this.status(r.message); };
      d.ondblclick = () => this.editJoint(j);
      d.oncontextmenu = (e) => { e.preventDefault(); e.stopPropagation(); this.jointMenu(j, e); };
      rows.push(d);
    }
    for (const g of this.project.rigidGroups || []) {
      const go = Array.isArray(g) ? { id: null, components: g } : g;
      const r = go.id ? (p.rigidGroups || []).find((x) => x.id === go.id) : null;
      const d = node(`<span class="tw"></span><span class="ticon jnt">&#9635;</span><span class="name">${esc(go.name || go.id || 'Rigid group')} <span class="muted">Rigid group: ${esc((go.components || []).map(cname).join(', '))}</span></span>${badge(r)}`, 'tjoint' + (go.suppressed ? ' tdim' : ''));
      d.dataset.group = go.id || '';
      d.ondblclick = () => { const list = this._groups(); this.openAssemblyDialog('rigid_group', list[this.project.rigidGroups.indexOf(g)] || g); };
      d.oncontextmenu = (e) => { e.preventDefault(); e.stopPropagation(); this.groupMenu(g, e); };
      rows.push(d);
    }
    return rows;
  },

  _jointEdit(fn) {
    this.pushUndo();
    fn();
    if (this.project.joints && !this.project.joints.length) delete this.project.joints;
    if (this.project.rigidGroups && !this.project.rigidGroups.length) delete this.project.rigidGroups;
    this.scheduleSave();
    this.rebuild();
  },

  jointMenu(j, e) {
    this.popMenu([
      ['Edit Joint', () => this.editJoint(j)],
      ['Rename', () => { const n = prompt('Joint name', j.name || j.id); if (n) this._jointEdit(() => { j.name = n; }); }],
      [j.suppressed ? 'Unsuppress' : 'Suppress', () => this._jointEdit(() => { if (j.suppressed) delete j.suppressed; else j.suppressed = true; })],
      null,
      ['Delete Joint', () => this._jointEdit(() => { this.project.joints = this.project.joints.filter((x) => x !== j); })],
    ], e.clientX, e.clientY);
  },

  groupMenu(g, e) {
    const go = Array.isArray(g) ? null : g;
    this.popMenu([
      ['Edit Rigid Group', () => { const list = this._groups(); this.openAssemblyDialog('rigid_group', list[this.project.rigidGroups.indexOf(g)] || g); }],
      ...(go ? [[go.suppressed ? 'Unsuppress' : 'Suppress', () => this._jointEdit(() => { if (go.suppressed) delete go.suppressed; else go.suppressed = true; })]] : []),
      null,
      ['Delete Rigid Group', () => this._jointEdit(() => { this.project.rigidGroups = this.project.rigidGroups.filter((x) => x !== g); })],
    ], e.clientX, e.clientY);
  },
};

// origin spec -> its local frame as computed at pick time (shown until the backend's resolved frame arrives)
export const PICKED = new WeakMap();
