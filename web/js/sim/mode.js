// SIMULATE tab: strength check of a part (Stage 7A). Load cases live in project.simulations (see the backend docs in
// cad/sim/): never part of the timeline, never rebuild the model; every edit is one undo step. The panel (#sim-panel)
// lists the load case's supports and loads, runs it in the solver worker (POST /api/sim/run, progress by polling
// GET /api/sim/status, POST /api/sim/cancel) and shows the answer; the viewer (viewer/sim.js) draws the support / load
// glyphs on the model and the result colour map on the solver's boundary mesh (deformed on request) with the body's
// component placement. Results are kept per load case in memory (and come back from the server cache with `peek`);
// a result is "out of date" when the body keys (payload) or the load case changed since it was run.
import * as THREE from 'three';
import { api } from '../api.js';
import { faceItem, toComponentFrame } from '../selection.js';
import { axisFromHit, axisLabel } from '../dialogs/fields/axis2.js';
import { SIM_GRADIENT } from '../viewer/sim.js';
import { tryOrientations } from './orient.js';
import { currentParams, deleteSweep, downloadReport, keepReference, openCompare, openSweep, sweepPanelHtml, useSweepValue } from './limits.js';
import { fmtForce, fmtPressure, fmtSF, fmtTorque, faceLabel, sig3 } from './format.js';

const esc = (s) => String(s ?? '').replace(/[&<>"]/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]));
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
// 8B: the run phases the status reports (`phase`): done ones ticked, the current one highlighted
const PHASES = [['meshing', 'Meshing'], ['assembling', 'Assembling'], ['solving', 'Solving'], ['results', 'Results']];
const phaseSteps = (cur) => {
  const k = PHASES.findIndex(([id]) => id === cur);
  return PHASES.map(([id, label], i) => `<span class="sm-ph${i < k ? ' done' : i === k ? ' cur' : ''}" data-ph="${id}">${label}</span>`).join('<span class="sm-phsep">›</span>');
};

export const SIM_MATERIALS = ['PLA', 'PETG', 'ABS', 'ASA', 'PC', 'Nylon', 'Resin', 'Aluminium', 'Steel'];
const SUPPORTS = {
  fixed: { label: 'Fixed', color: 0x4cc38a, hint: 'Click the faces that are held (screwed / glued / clamped). Click a face again to remove it.' },
  pin: { label: 'Pin', color: 0x3fb8c9, hint: 'Click hole or shaft faces (cylinders): held in place, free to turn.' },
  slider: { label: 'Slider', color: 0x5a96e6, hint: 'Click flat faces that rest on something: they can slide but not move off it.' },
};
const LOADS = {
  force: { label: 'Force', color: 0xf39c34, def: '5 kg', hint: 'Click the faces the load acts on. A weight (g / kg / lb) pulls down; a force in N pushes into the face unless you pick a direction.' },
  pressure: { label: 'Pressure', color: 0xe5736b, def: '1 bar', hint: 'Click the faces under pressure (pushes into the face).' },
  torque: { label: 'Torque', color: 0xc58ae0, def: '1 N*m', hint: 'Click the faces the torque acts on. It turns about the axis of the first cylinder face, or about the axis you choose (World X / Y / Z, or Pick an edge / cylinder).' },
  gravity: { label: 'Gravity', color: 0xe8c95a },
  displacement: { label: 'Deflection', color: 0x8fb8e0, def: '1 mm', hint: 'Snap fit: click the faces that are pushed a set distance (the clip hook or arm tip); the check reads the strain at the root and the force needed. Pick the direction it moves.' },
};
const DIRS = [['', 'Auto'], ['down', 'Down'], ['up', 'Up'], ['normal', 'Into the face'], ['X', '+X'], ['-X', '−X'], ['Y', '+Y'], ['-Y', '−Y'], ['Z', '+Z'], ['-Z', '−Z']];
export const SIM_MAPS = [
  { key: 'vm', label: 'Stress', title: 'Stress (von Mises)', unit: 'MPa' },
  { key: 'sf', label: 'Safety', title: 'Safety factor', unit: '' },
  { key: 'dispMag', label: 'Deflection', title: 'Deflection', unit: 'mm' },
  { key: 'layer', label: 'Layers', title: 'Stress across the layers', unit: 'MPa' },
  { key: 'strain', label: 'Strain', title: 'Largest strain (snap fit)', unit: '%' },
];
const LEVELS = [['draft', 'Draft (fast)'], ['normal', 'Normal'], ['fine', 'Fine (slow)']];
const LAYERS = [['print', 'As oriented in the PRINT tab'], ['Z', 'Z up (as modelled)'], ['X', 'X'], ['Y', 'Y']];
export const NEW_PRINT = { layerDir: 'print', infill: 15, walls: 2, pattern: 'gyroid' };   // new load cases: a typical slicer default
const MASS_RE = /(\d|\))\s*(kg|g|lb)\b/;
export const SIM_ICON = '<svg class="ui-ic" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.4" stroke-linecap="round" stroke-linejoin="round"><path d="M2 13.5h12"/><path d="M4 13.5V6.5h5v7"/><path d="M11.5 2v6M9.8 6.3l1.7 1.7 1.7-1.7"/></svg>';

export class SimMode {
  constructor(app) {
    this.app = app;
    this.active = false;
    this.cur = null;            // open load case id
    this.edit = null;           // support / load being picked {list, kind, id, faces, value, dir}
    this.tool = null;           // toolbar command lit while editing
    this.results = {};          // sim id -> {res, surf, sig, error}
    this.job = null;            // running job {simId, id, progress, message}
    this.map = 'vm';
    this.deform = 50;           // slider 0..100: 50 = automatic exaggeration
    this.showLoads = true;
    this._peeked = new Set();
    this._runParams = {};       // sim id -> parameter values when it was run (for comparisons)
  }

  get project() { return this.app.project; }
  get viewer() { return this.app.viewer; }
  sims() { return Array.isArray(this.project.simulations) ? this.project.simulations : []; }
  sim() { return this.sims().find((s) => s.id === this.cur) || null; }
  unit() { return this.app.prefs.simUnit || 'kg'; }

  reset() { this.cur = null; this.edit = null; this.tool = null; this.results = {}; this._peeked = new Set(); }

  // ---------------------------------------------------------------- enter / leave
  enter(id) {
    if (!this.active) {
      this.active = true;
      const V = this.viewer;
      this._saved = [V.sketchGroup, V.profileGroup, V.planeGroup, V.constructionPlanes, V.originAxes].map((g) => [g, g.visible]);
      for (const [g] of this._saved) g.visible = false;
      this.app.selection = []; V.setSelection([]);
      V.setPickMode({});
      const el = document.createElement('div'); el.id = 'sim-panel'; document.querySelector('#viewport').appendChild(el);
      const lg = document.createElement('div'); lg.id = 'sim-legend'; lg.className = 'hidden'; document.querySelector('#viewport').appendChild(lg);
      const pr = document.createElement('div'); pr.id = 'sim-probe'; pr.className = 'hidden'; document.querySelector('#viewport').appendChild(pr);
      this._onMove = (e) => this._probe(e);
      this._onLeave = () => this._probe(null);
      V.canvas.addEventListener('pointermove', this._onMove);
      V.canvas.addEventListener('pointerleave', this._onLeave);
    }
    const ss = this.sims();
    const want = id || (this.cur && ss.some((s) => s.id === this.cur) ? this.cur : ss[0] && ss[0].id) || null;
    this.open(want);
  }

  exit() {
    if (!this.active) return;
    this.active = false;
    this.edit = null; this.tool = null;
    const V = this.viewer;
    for (const [g, vis] of this._saved || []) g.visible = vis;
    V.canvas.removeEventListener('pointermove', this._onMove);
    V.canvas.removeEventListener('pointerleave', this._onLeave);
    V.setSimGlyphs([], 1);
    V.setSimResult(null);
    if (this.app.payload) V.setBodies(this.app.viewerBodies());
    V.setPickMode({ faces: true });
    for (const s of ['#sim-panel', '#sim-legend', '#sim-probe']) { const e = document.querySelector(s); if (e) e.remove(); }
    this.app.setHint('');
    this.app.renderBrowser();
  }

  open(id) {
    this.cur = id && this.sims().some((s) => s.id === id) ? id : null;
    this.edit = null; this.tool = null;
    this.viewer.setPickMode({});
    this.app.setHint('');
    this.app.renderBrowser();
    this.app.refreshToolbar();
    this.redraw();
    if (this.cur) this._peek(this.cur);
  }

  // the model was rebuilt: face indices / placements may have changed, results may be out of date
  onPayload() { if (this.active) this.redraw(); }

  // undo / redo that touched only load cases: redraw from the restored data
  afterHistory() {
    if (!this.active) return;
    if (this.cur && !this.sim()) this.cur = null;
    if (this.edit) { this.edit = null; this.tool = null; this.viewer.setPickMode({}); this.app.setHint(''); }
    if (!this.cur) { this.enter(); return; }
    this.redraw();
  }

  redraw() {
    if (!this.active) return;
    this._drawResult();
    this._drawGlyphs();
    this._renderPanel();
    this.app.refreshToolbar();
  }

  // ---------------------------------------------------------------- commands (toolbar / palette)
  run(name) {
    const k = name.slice(4);
    if (k === 'new') return this.openSettings(null);
    if (k === 'settings') return this.sim() ? this.openSettings(this.sim()) : this.openSettings(null);
    if (k === 'run') return this.runCase();
    if (!this.sim()) { this.app.toast('Create a load case first (New Load Case)'); this.openSettings(null); return; }
    if (k === 'gravity') return this.addGravity();
    if (k === 'deflect') return this.startEdit('loads', 'displacement', null);
    if (k === 'sweep') return openSweep(this);
    if (k === 'compare') return openCompare(this);
    if (k === 'report') return downloadReport(this);
    if (SUPPORTS[k]) return this.startEdit('supports', k, null);
    if (LOADS[k]) return this.startEdit('loads', k, null);
  }

  // ---------------------------------------------------------------- load case data
  edit1(fn) {   // one undo step on the project, no rebuild
    this.app.pushUndo(); fn(); this.app.scheduleSave(); this.app.renderBrowser(); this.redraw();
  }

  _newId(prefix, list) { const used = new Set(list.map((x) => x.id)); let n = 1; while (used.has(prefix + n)) n++; return prefix + n; }

  // body ids the load case checks (as the backend picks them)
  simBodies(s = this.sim()) {
    if (!s) return [];
    const p = this.app.payload; if (!p) return [];
    let ids = s.bodies; if (typeof ids === 'string') ids = [ids];
    if (Array.isArray(ids) && ids.length) return ids.map((i) => (p.bodies.find((b) => b.id === i || b.name === i) || {}).id).filter(Boolean);
    if (s.component != null && s.component !== undefined) return p.bodies.filter((b) => this.app.bodyComp(b.id) === s.component).map((b) => b.id);
    const vis = p.bodies.filter((b) => b.visible !== false);
    return vis.length === 1 ? [vis[0].id] : [];
  }

  partName(s) {
    if (!s) return '';
    if (s.component != null && !(s.bodies && s.bodies.length)) { const c = (this.project.components || {})[s.component]; return c ? c.name || s.component : s.component || 'Root'; }
    return this.simBodies(s).map((id) => this.app.bodyName(id)).join(' + ') || 'no body';
  }

  materialName(s) {
    const m = s && s.material;
    if (m && typeof m === 'object') return (m.base || m.name || 'Custom') + ' (edited)';
    return m || this.project.material || 'PLA';
  }

  // face items -> [{bodyId, index}] on the drawn meshes (name first, else nearest centroid with the same normal)
  matchFaces(items, ids) {
    const out = [];
    for (const it of items || []) {
      let got = [];
      const bodies = (it.body && ids.includes(it.body) ? [it.body] : ids).map((id) => this.viewer.bodies.get(id)).filter(Boolean);
      if (it.tag) {
        const fam = String(it.tag).split('#')[0];
        for (const b of bodies) b.data.faces.forEach((f, i) => { if (f.tag === it.tag) got.push({ bodyId: b.id, index: i }); });
        if (!got.length) for (const b of bodies) b.data.faces.forEach((f, i) => { if (f.tag && f.tag.split('#')[0] === fam) got.push({ bodyId: b.id, index: i }); });
      }
      if (!got.length && it.p) {
        let best = null, bd = Infinity;
        for (const b of bodies) b.data.faces.forEach((f, i) => {
          if (it.n && f.n && f.n[0] * it.n[0] + f.n[1] * it.n[1] + f.n[2] * it.n[2] < 0.9 && f.t === 'plane') return;
          const d = Math.hypot(f.p[0] - it.p[0], f.p[1] - it.p[1], f.p[2] - it.p[2]);
          if (d < bd) { bd = d; best = { bodyId: b.id, index: i }; }
        });
        if (best && bd < 5) got = [best];
      }
      for (const g of got) if (!out.some((o) => o.bodyId === g.bodyId && o.index === g.index)) out.push(g);
    }
    return out;
  }

  // the inputs a result depends on, besides the body shapes (compared for "out of date")
  signature(s) {
    const js = JSON.stringify({ ...s, name: undefined, sweeps: undefined, snapshots: undefined, compare: undefined });   // 7C data is not an input
    const params = (this.app.payload && this.app.payload.params) || {};
    const used = {};
    for (const id of js.match(/[A-Za-z_][A-Za-z0-9_]*/g) || []) if (id in params) used[id] = params[id];
    const layer = s.print && s.print.layerDir === 'print' ? JSON.stringify((this.project.print || {}).bodies || {}) : '';
    return JSON.stringify([js, this.project.material || '', used, layer]);
  }

  stale(id) {
    const r = this.results[id], s = this.sims().find((x) => x.id === id);
    if (!r || !r.res || !s) return false;
    const p = this.app.payload; if (!p) return false;
    const keys = r.res.bodyKeys || [];
    const now = (r.res.bodies || []).map((b) => (p.bodies.find((x) => x.id === b) || {}).key);
    if (now.length !== keys.length || now.some((k, i) => k !== keys[i])) return true;
    return r.sig !== this.signature(s);
  }

  // ---------------------------------------------------------------- new / settings dialog
  // material table (typical values + the project's overrides) from the backend, cached per project state
  async materials() {
    const key = JSON.stringify(this.project.materials || null);
    if (this._mat && this._matKey === key) return this._mat;
    try { this._mat = await api.post('/api/sim/materials', { project: this.project }); this._matKey = key; } catch { this._mat = null; }
    return this._mat;
  }

  async openSettings(s) {
    const mt = await this.materials();
    const table = (mt && mt.materials) || Object.fromEntries(SIM_MATERIALS.map((m) => [m, {}]));
    const patterns = (mt && mt.infillPatterns) || ['gyroid'];
    const app = this.app, isNew = !s, p = app.payload || { bodies: [] };
    const comps = app.hasComponents() ? Object.entries(this.project.components) : [];
    const selBody = (app.selection || []).map((x) => x && x.bodyId).find(Boolean);
    const vis = p.bodies.filter((b) => b.visible !== false);
    const curPart = s ? (s.bodies && s.bodies.length ? 'b:' + (Array.isArray(s.bodies) ? s.bodies[0] : s.bodies) : s.component != null ? 'c:' + s.component : vis[0] ? 'b:' + vis[0].id : '')
      : 'b:' + (selBody || (vis[0] || p.bodies[0] || {}).id || '');
    const opt = (v, l, sel) => `<option value="${esc(v)}"${sel ? ' selected' : ''}>${esc(l)}</option>`;
    const mat = s && s.material, matName = typeof mat === 'string' ? mat : '';
    const body = document.createElement('div');
    body.className = 'sim-setup';
    body.innerHTML = `
      <div class="ps-row"><label>Name</label><input data-k="name" type="text" value="${esc(s ? s.name || s.id : this._newName())}"></div>
      <div class="ps-row"><label>Part</label><select data-k="part">${p.bodies.map((b) => opt('b:' + b.id, b.name, curPart === 'b:' + b.id)).join('')}${comps.map(([cid, c]) => opt('c:' + cid, 'Component: ' + (c.name || cid), curPart === 'c:' + cid)).join('')}</select></div>
      <div class="ps-row"><label>Material</label><select data-k="material">${opt('', `Project material (${this.project.material || 'PLA'})`, !matName)}${Object.entries(table).filter(([, v]) => !v.refused).map(([m, v]) => opt(m, m + (v.source === 'project' ? ' (project values)' : ''), m === matName)).join('')}</select></div>
      <div class="ps-row sm-matinfo"><label></label><span class="muted" data-k="matinfo"></span></div>
      <div class="ps-row"><label>Layers</label><select data-k="layer">${LAYERS.map(([v, l]) => opt(v, l, v === (s ? (s.print && s.print.layerDir) || 'Z' : NEW_PRINT.layerDir))).join('')}</select></div>
      <div class="ps-row"><label>Infill</label><span class="sm-inl"><input data-k="infill" type="text" value="${esc(((s ? s.print || {} : NEW_PRINT).infill) ?? 100)}"> % <select data-k="pattern">${patterns.map((x) => opt(x, x, ((s ? (s.print || {}).pattern : NEW_PRINT.pattern) || 'gyroid') === x)).join('')}</select></span></div>
      <div class="ps-row"><label>Walls</label><input data-k="walls" type="text" value="${esc(((s ? s.print || {} : NEW_PRINT).walls) ?? 2)}"></div>
      <div class="ps-row"><label>Mesh</label><select data-k="level">${LEVELS.map(([v, l]) => opt(v, l, ((s && s.mesh && s.mesh.level) || 'draft') === v)).join('')}</select></div>
      <div class="ps-row"><label>Safety target</label><input data-k="target" type="text" value="${esc(s ? s.safetyTarget ?? 2 : 2)}"></div>
      <div class="dlg-note">The check is an estimate (linear, typical material values). Printed parts are weaker across their layers: set how the part is printed.</div>`;
    const q = (k) => body.querySelector(`[data-k="${k}"]`);
    body.querySelectorAll('input').forEach((x) => x.addEventListener('keydown', (e) => e.stopPropagation()));
    const matInfo = () => {
      const v = table[q('material').value || this.project.material || 'PLA'] || {};
      q('matinfo').textContent = v.E ? `E ${sig3(v.E)} MPa, strength ${sig3(v.strength)}${v.layered !== false && v.strengthZ ? ` / ${sig3(v.strengthZ)} across layers` : ''} MPa (${v.source || 'typical'})` : v.refused || '';
    };
    q('material').onchange = matInfo; matInfo();
    app.modal(isNew ? 'New Load Case' : 'Load Case Settings', body, [['Cancel', () => true], [isNew ? 'Create' : 'OK', () => {
      const part = q('part').value;
      if (!part) { app.toast('There is no body to check', 'err'); return false; }
      const write = (x) => {
        x.name = q('name').value.trim() || x.id;
        delete x.bodies; delete x.component;
        if (part.startsWith('b:')) x.bodies = [part.slice(2)]; else x.component = part.slice(2);
        if (q('material').value) x.material = q('material').value; else if (typeof x.material !== 'object') delete x.material;
        const num = (k, d) => { const v = parseFloat(q(k).value); return Number.isFinite(v) ? v : d; };
        x.print = { ...(x.print || {}), layerDir: q('layer').value, infill: Math.min(100, Math.max(0, num('infill', 100))), walls: Math.max(0, Math.round(num('walls', 2))), pattern: q('pattern').value };
        x.mesh = { ...(x.mesh || {}), level: q('level').value };
        const t = q('target').value.trim(); x.safetyTarget = /^[0-9.]+$/.test(t) ? +t : t || 2;
      };
      if (isNew) {
        const ns = { id: this._newId('sim', this.sims()), name: '', supports: [], loads: [] };
        write(ns);
        this.edit1(() => { this.project.simulations = [...this.sims(), ns]; });
        if (!this.active) app.setTab('simulate');
        this.open(ns.id);
        app.toast('Load case created: add a support (Fixed / Pin) and a load (Force / Pressure / ...)', 'ok');
      } else {
        this.edit1(() => write(s));
      }
      return true;
    }, 'primary']]);
  }

  _newName() { const used = new Set(this.sims().map((s) => s.name)); let n = 1; while (used.has('Load case ' + n)) n++; return 'Load case ' + n; }

  // ---------------------------------------------------------------- supports / loads editing (face picking)
  startEdit(list, kind, id) {
    const s = this.sim(); if (!s) return;
    const ex = id ? (s[list] || []).find((x) => x.id === id) : null;
    const meta = list === 'supports' ? SUPPORTS[kind] : LOADS[kind];
    if (!meta) return;
    this.edit = { list, kind, id: ex ? ex.id : null, faces: ex ? JSON.parse(JSON.stringify((ex.faces && ex.faces.items) || [])) : [],
      value: ex ? ex.value ?? '' : meta.def || '', dir: ex && typeof ex.dir === 'string' ? ex.dir : '',
      inner: !!(ex && ex.faces && ex.faces.inner),
      axis: ex && ex.axis ? JSON.parse(JSON.stringify(ex.axis)) : null, pickAxis: false,
      root: ex && ex.root && ex.root.items ? JSON.parse(JSON.stringify(ex.root.items)) : [], pickRoot: false };
    if (kind === 'gravity') { this.edit.faces = null; this.edit.value = ex ? ex.g ?? '9.81' : '9.81'; }
    this.tool = 'sim_' + kind;
    this.viewer.setPickMode(kind === 'gravity' ? {} : { faces: true });
    this.app.setHint(meta.hint || '');
    this.redraw();
    const inp = document.querySelector('#sim-panel .sm-edit input[data-e=value]');
    if (inp && kind !== 'gravity') inp.select();
  }

  endEdit(ok) {
    const e = this.edit; if (!e) return;
    const s = this.sim();
    if (ok && s) {
      if (e.faces && !e.faces.length && !e.inner) { this.app.toast('Click at least one face first (or tick All inner faces)'); return; }
      if (e.list === 'loads' && e.kind !== 'gravity' && !String(e.value).trim()) { this.app.toast('Enter a value (e.g. 5 kg, 20 N, 2 bar)'); return; }
      this.edit = null;
      this.edit1(() => {
        const arr = s[e.list] = s[e.list] || [];
        let x = e.id ? arr.find((y) => y.id === e.id) : null;
        if (!x) { x = { id: this._newId(e.list === 'supports' ? 's' : 'l', arr), kind: e.kind }; arr.push(x); }
        if (e.faces) x.faces = e.inner && e.kind === 'pressure' ? { inner: true } : { items: e.faces };
        if (e.list === 'loads') {
          if (e.kind === 'torque') { if (e.axis) x.axis = e.axis; else delete x.axis; }
          if (e.kind === 'displacement') { if (e.root && e.root.length) x.root = { items: e.root }; else delete x.root; }
          if (e.kind === 'gravity') { if (String(e.value).trim() && String(e.value).trim() !== '9.81') x.g = String(e.value).trim(); else delete x.g; }
          else x.value = String(e.value).trim();
          if (e.kind === 'force' || e.kind === 'displacement') { if (e.dir) x.dir = e.dir; else delete x.dir; }
        }
      });
    }
    this.edit = null; this.tool = null;
    this.viewer.setPickMode({});
    this.app.setHint(''); this.app.status('');
    this.redraw();
  }

  addGravity() {
    const s = this.sim(); if (!s) return;
    const g = (s.loads || []).find((l) => l.kind === 'gravity');
    if (g) { this.startEdit('loads', 'gravity', g.id); return; }
    this.edit1(() => { s.loads = s.loads || []; s.loads.push({ id: this._newId('l', s.loads), kind: 'gravity' }); });
    this.app.toast('Gravity added: the part\'s own weight pulls down', 'ok');
  }

  removeItem(list, id) {
    const s = this.sim(); if (!s) return;
    this.edit1(() => { s[list] = (s[list] || []).filter((x) => x.id !== id); });
  }

  toggleSuppress(list, id) {
    const s = this.sim(); const x = s && (s[list] || []).find((y) => y.id === id); if (!x) return;
    this.edit1(() => { if (x.suppressed) delete x.suppressed; else x.suppressed = true; });
  }

  onPick(hit, e) {
    if (!this.edit || !this.edit.faces) return;
    if (!hit || (hit.kind !== 'face' && !(this.edit.pickAxis && hit.kind === 'edge'))) return;
    hit = toComponentFrame(hit);
    const ids = this.simBodies();
    if (this.edit.pickAxis) {   // torque axis: a straight / circular edge or a cylinder face
      const a = axisFromHit(hit);
      if (!a) { this.app.toast('Pick a straight or circular edge, or a cylinder face, for the axis', 'err'); return; }
      this.edit.axis = a; this.edit.pickAxis = false; this.viewer.setPickMode({ faces: true });
      this._renderPanel(); this.redraw(); return;
    }
    if (!ids.includes(hit.bodyId)) { this.app.toast(`That face is not on ${this.partName(this.sim())}: the load case checks that part`); return; }
    if (this.edit.kind === 'pin' && hit.info && hit.info.t !== 'cylinder') { this.app.toast('A pin support needs a hole or shaft face (cylinder)'); return; }
    const it = faceItem(hit);
    const same = (a) => (a.tag && it.tag ? a.tag === it.tag : Math.hypot(a.p[0] - it.p[0], a.p[1] - it.p[1], a.p[2] - it.p[2]) < 1e-6);
    const list = this.edit.pickRoot ? this.edit.root : this.edit.faces;   // snap fit: root faces where the strain is read
    const k = list.findIndex(same);
    if (k >= 0) list.splice(k, 1); else list.push(it);
    if (this.edit.pickRoot) this._renderPanel();
    this.redraw();
    void e;
  }

  onHover(hit) {
    if (this.edit && this.edit.faces && hit && hit.kind === 'face') this.app.hoverStatus(`${faceLabel(hit.info.tag, this.project.features) || 'Face'}: click to ${this.edit.faces.some((f) => f.tag && f.tag === hit.info.tag) ? 'remove' : 'add'}`);
  }

  onKey(e) {
    if (this.edit) {
      if (e.key === 'Escape') { this.endEdit(false); return true; }
      if (e.key === 'Enter') { this.endEdit(true); return true; }
    }
    return false;
  }

  contextMenu(hit, e) {
    const items = this.edit ? [['OK', () => this.endEdit(true)], ['Cancel', () => this.endEdit(false)]]
      : [['Run', () => this.runCase()], ['New Load Case…', () => this.openSettings(null)], ...(this.sim() ? [['Load Case Settings…', () => this.openSettings(this.sim())]] : [])];
    this.app.popMenu(items, e.clientX, e.clientY);
    void hit;
  }

  // ---------------------------------------------------------------- glyphs
  _glyphSize(ids) {
    let box = null;
    for (const id of ids) { const b = this.viewer.bodies.get(id); if (!b) continue; const bb = b.mesh.geometry.boundingBox; box = box ? box.union(bb.clone()) : bb.clone(); }
    if (!box) return { size: 10, center: [0, 0, 0], diag: 50 };
    const diag = box.min.distanceTo(box.max), c = box.getCenter(new THREE.Vector3());
    return { size: Math.max(3, diag * 0.2), center: c.toArray(), diag };
  }

  _dirWorld(spec, M) {
    if (!spec || spec === 'normal') return 'normal';
    if (spec === 'down') return [0, 0, -1];
    if (spec === 'up') return [0, 0, 1];
    const ax = { X: [1, 0, 0], Y: [0, 1, 0], Z: [0, 0, 1], '-X': [-1, 0, 0], '-Y': [0, -1, 0], '-Z': [0, 0, -1] }[String(spec).toUpperCase()];
    const v = ax || (Array.isArray(spec) && spec.length === 3 && spec.every((x) => Number.isFinite(+x)) ? spec.map(Number) : null);
    if (!v) return 'normal';
    const w = new THREE.Vector3(...v);
    if (M) w.applyMatrix3(new THREE.Matrix3().setFromMatrix4(M));
    return w.normalize().toArray();
  }

  _drawGlyphs() {
    const V = this.viewer, s = this.sim();
    if (!s || (!this.showLoads && !this.edit)) { V.setSimGlyphs([], 1); return; }
    const ids = this.simBodies(s);
    const { size, center } = this._glyphSize(ids);
    const M = ids.length ? V.bodyMatrix(ids[0]) : null;
    const glyphs = [];
    const add = (list, x, editing) => {
      if (x.suppressed && !editing) return;
      const sup = list === 'supports', meta = (sup ? SUPPORTS : LOADS)[x.kind] || { label: x.kind, color: 0xffffff };
      const faces = x.kind === 'gravity' ? [] : this.matchFaces((x.faces && x.faces.items) || [], ids);
      let dir = null;
      if (!sup) {
        const d = x.dir || (x.kind === 'force' ? (MASS_RE.test(String(x.value)) ? 'down' : 'normal') : x.kind === 'gravity' ? 'down' : 'normal');
        dir = this._dirWorld(d, M);
      }
      const label = sup ? meta.label : x.kind === 'gravity' ? 'Own weight' : String(x.value || '');
      glyphs.push({ kind: sup ? 'support' : 'load', type: x.kind, color: editing ? 0xffd43b : meta.color, faces, dir, label, M, center, inner: !!(x.faces && x.faces.inner), tint: !this._resultShown || editing });
    };
    for (const list of ['supports', 'loads']) {
      for (const x of s[list] || []) {
        if (this.edit && this.edit.id === x.id && this.edit.list === list) continue;
        add(list, x, false);
      }
    }
    if (this.edit) add(this.edit.list, { id: this.edit.id, kind: this.edit.kind, faces: { items: this.edit.faces || [] }, value: this.edit.value, dir: this.edit.dir }, true);
    V.setSimGlyphs(glyphs, size);
  }

  // ---------------------------------------------------------------- run / cancel / results
  async runCase() {
    const s = this.sim();
    if (!s) { this.openSettings(null); return; }
    if (this.edit) this.endEdit(true);
    if (this.edit) return;   // the edit could not be closed (no face picked)
    if (this.job) { this.app.toast('A check is already running'); return; }
    const sig = this.signature(s);
    const job = this.job = { simId: s.id, id: null, progress: 0, message: 'Preparing the part', t0: performance.now() };
    this._renderPanel();
    let st = null;
    try {
      st = await api.post('/api/sim/run', { project: this.project, sim: s.id });
      job.id = st.id;
      if (job.cancel) api.post('/api/sim/cancel', { id: st.id }).catch(() => {});
      while (st.status === 'queued' || st.status === 'running') {
        job.progress = st.progress || 0; job.message = st.message || ''; job.elapsed = st.elapsed; job.phase = st.phase || null;
        this._renderProgress();
        await sleep(250);
        st = await api.get(`/api/sim/status?id=${encodeURIComponent(st.id)}&surface=false`);
      }
      if (st.status === 'done') {
        const full = st.result && st.result.surface ? st : await api.get(`/api/sim/status?id=${encodeURIComponent(st.id)}&surface=true`);
        this.setResult(s.id, full.result, sig);
        this._runParams[s.id] = currentParams(this.app);
      } else if (st.status === 'cancelled') {
        this.app.toast('Check cancelled');
      } else {
        this.results[s.id] = { error: st.error || st.message || 'The check failed', sig };
      }
    } catch (e) {
      this.results[s.id] = { error: e.message, sig };
    } finally {
      if (this.job === job) this.job = null;
      this.app.renderBrowser();
      this.redraw();
    }
  }

  // 7B: solve the load case for the candidate print orientations (web/js/sim/orient.js); a picked row writes the PRINT
  // rotation (one undo step), so the result is then out of date (layers follow the PRINT tab)
  async tryOrient() {
    const s = this.sim(); if (!s || this.job) return;
    const r = await tryOrientations(this.app, s.id, { level: (s.mesh && s.mesh.level) || null });
    if (!r) return;
    document.querySelectorAll('#modal-wrap .orient-row').forEach((row) => row.addEventListener('click', () => setTimeout(() => {
      if (!s.print || s.print.layerDir !== 'print') this.edit1(() => { s.print = { ...(s.print || {}), layerDir: 'print' }; });
      this.app.renderBrowser(); this.redraw();
    }, 0)));
  }

  cancel() {
    const j = this.job; if (!j) return;
    j.cancel = true; j.message = 'Cancelling…';
    if (j.id) api.post('/api/sim/cancel', { id: j.id }).catch(() => {});
    this._renderProgress();
  }

  // a cached result for a load case opened again (server cache; never starts a run)
  async _peek(id) {
    if (this.results[id] || this._peeked.has(id) || this.job) return;
    this._peeked.add(id);
    const s = this.sims().find((x) => x.id === id); if (!s || !(s.supports || []).length || !(s.loads || []).length) return;
    const sig = this.signature(s);
    try {
      const r = await api.post('/api/sim/run', { project: this.project, sim: id, peek: true });
      if (r.status === 'done' && r.result && !this.results[id]) { this.setResult(id, r.result, sig); this.app.renderBrowser(); if (this.cur === id) this.redraw(); }
    } catch { /* not runnable yet: nothing to show */ }
  }

  setResult(id, res, sig) {
    const sf = res.surface;
    const surf = sf ? {
      p: Float32Array.from(sf.p), tri: Uint32Array.from(sf.tri), face: sf.face,
      fields: Object.fromEntries(Object.entries(sf.fields).map(([k, v]) => [k, Float32Array.from(v)])),
    } : null;
    if (surf) {
      // nearest boundary node to the weakest spot (so its marker follows the deformed shape)
      const w = res.summary && res.summary.minSafety && res.summary.minSafety.p;
      let bk = -1, bd = Infinity;
      if (w) for (let i = 0; i < surf.p.length / 3; i++) { const d = (surf.p[i * 3] - w[0]) ** 2 + (surf.p[i * 3 + 1] - w[1]) ** 2 + (surf.p[i * 3 + 2] - w[2]) ** 2; if (d < bd) { bd = d; bk = i; } }
      surf.weakK = bk;
    }
    this.results[id] = { res: { ...res, surface: undefined }, surf, sig };
  }

  _drawResult() {
    const V = this.viewer, s = this.sim(), rec = s && this.results[s.id];
    const lg = document.querySelector('#sim-legend');
    const show = !!(rec && rec.surf && !this.edit && !this.job);
    this._resultShown = show;
    if (!show) {
      if (V.simRes) { V.setSimResult(null); V.setBodies(this.app.viewerBodies()); }
      if (lg) lg.classList.add('hidden');
      this._probe(null);
      return;
    }
    const res = rec.res, surf = rec.surf, sum = res.summary || {};
    const ids = res.bodies || this.simBodies(s);
    for (const id of ids) { const b = V.bodies.get(id); if (b) b.mesh.visible = false; }
    const M = ids.length ? V.bodyMatrix(ids[0]) : null;
    const map = SIM_MAPS.find((m) => m.key === this.map) || SIM_MAPS[0];
    const values = surf.fields[map.key] || surf.fields.vm;
    let lo = 0, hi = 0, invert = false;
    if (map.key === 'sf') {
      const t = +sum.target || 2; lo = 1; hi = 1 + 4 * Math.max(t - 1, 0.25); invert = true;
    } else if (map.key === 'strain' && sum.snap) {
      hi = sum.snap.allowed * 100;   // red = the strain the material allows
    } else {
      for (let i = 0; i < values.length; i++) if (values[i] > hi) hi = values[i];
      if (hi <= 0) hi = 1;
    }
    const diag = this._glyphSize(ids).diag;
    const dmax = (sum.maxDeflection && sum.maxDeflection.value) || 0;
    const auto = dmax > 0 ? 0.08 * diag / dmax : 0;
    const scale = this.deform <= 0 ? 0 : auto * this.deform / 50;
    this._deformScale = scale;
    const ms = sum.minSafety || {};
    V.setSimResult({ p: surf.p, tri: surf.tri, values, disp: surf.fields.disp, scale, range: [lo, hi], invert, M,
      weakest: ms.p ? { p: ms.p, k: surf.weakK, size: Math.max(0.6, diag * 0.012), label: `Weakest: safety ${fmtSF(ms.value)}` } : null });
    // legend: top = red end of the colour bar
    if (lg) {
      const ticks = [];
      for (let k = 0; k <= 5; k++) {
        const t = 1 - k / 5;   // colour position from the top
        const v = invert ? lo + (1 - t) * (hi - lo) : lo + t * (hi - lo);
        ticks.push(`<span style="top:${(k / 5) * 100}%">${map.key === 'sf' && k === 5 ? '≥ ' : ''}${sig3(v)}</span>`);
      }
      lg.innerHTML = `<div class="lg-title">${esc(map.title)}${map.unit ? ` (${map.unit})` : ''}</div>
        <div class="lg-body"><div class="lg-bar" style="background: linear-gradient(to top, ${SIM_GRADIENT})"></div><div class="lg-ticks">${ticks.join('')}</div></div>
        <div class="lg-foot">${map.key === 'sf' ? `red = breaks, yellow = target ${sig3(+sum.target || 2)}` : map.key === 'strain' && sum.snap ? `red = the ${sig3(hi)} % ${esc(sum.material && sum.material.name || '')} allows` : `max ${sig3(hi)} ${map.unit}`}${scale > 0 ? `<br>deformation ×${sig3(scale)}` : ''}</div>`;
      lg.classList.remove('hidden');
    }
  }

  _probe(e) {
    const tip = document.querySelector('#sim-probe');
    if (!tip) return;
    const V = this.viewer;
    const pr = e && this._resultShown ? V.simProbe(e) : null;
    if (!pr) { tip.classList.add('hidden'); return; }
    const s = this.sim(), rec = s && this.results[s.id];
    const map = SIM_MAPS.find((m) => m.key === this.map) || SIM_MAPS[0];
    const v = map.key === 'sf' ? `safety ${fmtSF(pr.value)}` : `${sig3(pr.value)} ${map.unit}`;
    let where = '';
    if (rec && rec.surf && rec.surf.face && pr.tri != null) {
      const fi = rec.surf.face[pr.tri], bid = (rec.res.bodies || [])[0], b = bid && V.bodies.get(bid);
      const tag = b && b.data.faces[fi] && b.data.faces[fi].tag;
      if (tag) where = faceLabel(tag, this.project.features);
    }
    const r = V.canvas.getBoundingClientRect();
    tip.innerHTML = `<b>${esc(v)}</b>${where ? `<span>${esc(where)}</span>` : ''}`;
    tip.style.left = (e.clientX - r.left + 14) + 'px'; tip.style.top = (e.clientY - r.top + 14) + 'px';
    tip.classList.remove('hidden');
    this.probeValue = pr.value;
  }

  // ---------------------------------------------------------------- the answer in words
  answer(rec) {
    const sum = (rec && rec.res && rec.res.summary) || {};
    const u = this.unit();
    const ml = sum.maxLoad || {};
    const head = ml.N != null ? `Holds ${fmtForce(ml.N, u)}` : ml.pressure ? `Holds ${fmtPressure(ml.pressure.MPa)}` : ml.torque ? `Holds ${fmtTorque(ml.torque.Nmm)}` : 'Holds the load';
    const sf = sum.minSafety ? sum.minSafety.value : null;
    const at = sum.load && sum.load.N ? ` at ${fmtForce(sum.load.N, u)}` : ' at the applied load';
    if (sum.snap) {   // 7C snap fit: strain at the root against what the material allows
      const sn = sum.snap;
      return { head: `Snap fit ${sn.ok ? 'OK' : 'will crack'}`, sf: `Root strain ${sig3(sn.strainPercent)} % = ${sig3(sn.percent)} % of the ${sig3(sn.allowed * 100)} % allowed`,
        extra: `Force to deflect ${sig3(sn.deflection)} mm: ${fmtForce(sn.force.N, u)}`, verdict: sum.verdict || 'ok', snap: true };
    }
    if (sum.burst) {  // 7C burst pressure of a closed part / pocket
      return { head: `Bursts at about ${fmtPressure(sum.burst.MPa)}`, sf: `Safety factor ${fmtSF(sf)} at the applied ${sig3(sum.burst.applied.bar)} bar (target ${sig3(+sum.target || 2)})`, verdict: sum.verdict || 'ok', burst: true };
    }
    return { head: head + (ml.N != null || ml.pressure || ml.torque ? ' before it breaks' : ''), sf: `Safety factor ${fmtSF(sf)}${at} (target ${sig3(+sum.target || 2)})`, verdict: sum.verdict || 'ok' };
  }

  // ---------------------------------------------------------------- panel
  _renderProgress() {
    const j = this.job, el = document.querySelector('#sim-panel .sm-run');
    if (!j || !el) return;
    const bar = el.querySelector('.sm-bar i'), msg = el.querySelector('.sm-msg');
    if (bar) bar.style.width = Math.round((j.progress || 0) * 100) + '%';
    if (msg) msg.textContent = `${j.message || 'Working'}${j.elapsed != null ? ` · ${(+j.elapsed).toFixed(1)} s` : ''}`;
    const ph = el.querySelector('.sm-phases');
    if (ph) ph.innerHTML = phaseSteps(j.phase);
  }

  _row(list, x) {
    const sup = list === 'supports', meta = (sup ? SUPPORTS : LOADS)[x.kind] || { label: x.kind, color: 0x888888 };
    const inner = !!(x.faces && x.faces.inner);
    const n = x.kind === 'gravity' ? null : inner ? 0 : ((x.faces && x.faces.items) || []).length;
    const ids = this.simBodies();
    const lost = n ? this.matchFaces(x.faces.items, ids).length === 0 : false;
    const val = sup ? '' : x.kind === 'gravity' ? 'own weight' : esc(x.value || '');
    const dir = x.kind === 'force' ? (x.dir ? (DIRS.find((d) => d[0] === x.dir) || [0, String(x.dir)])[1].toLowerCase() : MASS_RE.test(String(x.value)) ? 'down' : 'into the face') : '';
    return `<div class="sm-item${x.suppressed ? ' off' : ''}${this.edit && this.edit.id === x.id && this.edit.list === list ? ' editing' : ''}" data-l="${list}" data-id="${esc(x.id)}" title="Click to edit">
      <span class="sm-dot" style="background:#${new THREE.Color(meta.color).getHexString()}"></span>
      <span class="sm-iname">${esc(meta.label)}${val ? ` <b>${val}</b>` : ''}${dir ? ` <span class="muted">${esc(dir)}</span>` : ''}</span>
      <span class="sm-icount${lost ? ' lost' : ''}">${inner ? 'all inner faces' : n == null ? '' : lost ? 'face lost' : `${n} face${n === 1 ? '' : 's'}`}</span>
      <button class="sm-x" data-a="sup" title="${x.suppressed ? 'Turn on' : 'Turn off (skip in the check)'}">${x.suppressed ? 'off' : 'on'}</button>
      <button class="sm-x" data-a="del" title="Delete">×</button></div>`;
  }

  _editHtml() {
    const e = this.edit; if (!e) return '';
    const meta = (e.list === 'supports' ? SUPPORTS : LOADS)[e.kind];
    const isLoad = e.list === 'loads';
    const n = e.faces ? e.faces.length : 0;
    const valLabel = { force: 'Load', pressure: 'Pressure', torque: 'Torque', gravity: 'g (m/s²)', displacement: 'Deflect by' }[e.kind];
    const ph = { force: '5 kg, 20 N, w*2 N', pressure: '2 bar, 0.1 MPa', torque: '1.5 N*m', gravity: '9.81', displacement: '1 mm' }[e.kind];
    return `<div class="sm-edit">
      <div class="sm-etitle">${e.id ? 'Edit' : 'New'} ${esc(meta.label.toLowerCase())}${e.list === 'supports' ? ' support' : ''}</div>
      ${e.faces ? `<div class="sm-ehint">${e.inner ? 'All faces of the inner voids' : n ? `${n} face${n === 1 ? '' : 's'} picked` : 'Click faces on the model'}</div>` : ''}
      ${e.kind === 'pressure' ? `<label class="sm-erow sm-inner"><input type="checkbox" data-e="inner"${e.inner ? ' checked' : ''}> All inner faces (closed hollow part: burst pressure)</label>` : ''}
      ${isLoad ? `<div class="sm-erow"><label>${valLabel}</label><input data-e="value" type="text" value="${esc(e.value)}" placeholder="${esc(ph)}"></div>` : ''}
      ${e.kind === 'force' || e.kind === 'displacement' ? `<div class="sm-erow"><label>Direction</label><select data-e="dir">${DIRS.map(([v, l]) => `<option value="${v}"${(e.dir || '') === v ? ' selected' : ''}>${l}${v === '' ? (e.kind === 'force' ? (MASS_RE.test(String(e.value)) ? ' (down)' : ' (into the face)') : ' (into the face)') : ''}</option>`).join('')}</select></div>` : ''}
      ${e.kind === 'torque' ? `<div class="sm-erow"><label>Axis</label><select data-e="axis"><option value="">Auto (first cylinder face)</option>${['X', 'Y', 'Z'].map((w) => `<option value="w:${w}"${e.axis && e.axis.world === w ? ' selected' : ''}>World ${w}</option>`).join('')}${e.axis && !e.axis.world ? `<option value="picked" selected>${esc(axisLabel(this.app, e.axis))}</option>` : ''}</select><button class="btn${e.pickAxis ? ' primary' : ''}" data-e="pickaxis" title="Click a straight or circular edge, or a cylinder face, on the model">${e.pickAxis ? 'Click an edge…' : 'Pick…'}</button></div>` : ''}
      ${e.kind === 'displacement' ? `<div class="sm-erow"><label>Root</label><button class="btn${e.pickRoot ? ' primary' : ''}" data-e="pickroot" title="Optional: click the faces where the strain is read (the root of the clip). Without them the largest strain away from the pushed faces is used.">${e.pickRoot ? 'Click root faces…' : 'Pick root faces'}</button><span class="muted">${e.root.length ? `${e.root.length} picked` : 'auto'}</span>${e.root.length ? '<button class="btn" data-e="clearroot" title="Back to automatic">Clear</button>' : ''}</div>` : ''}
      <div class="sm-ebtns"><button class="btn primary" data-a="ok"${e.faces && !n && !e.inner ? ' disabled' : ''}>OK</button><button class="btn" data-a="cancel">Cancel</button></div></div>`;
  }

  _resultHtml() {
    const s = this.sim(), rec = s && this.results[s.id];
    if (this.job && this.job.simId === (s && s.id)) {
      return `<div class="sm-run"><div class="sm-phases">${phaseSteps(this.job.phase)}</div><div class="sm-bar"><i style="width:${Math.round((this.job.progress || 0) * 100)}%"></i></div>
        <div class="sm-runrow"><span class="sm-msg">${esc(this.job.message || 'Working')}</span><button class="btn" data-a="cancel-run">Cancel</button></div></div>`;
    }
    if (!rec) return '<div class="sm-empty">Run the check to see how much the part holds.</div>';
    if (rec.error) return `<div class="sm-card fail err"><div class="sm-ans">The check could not run</div><div class="sm-sub">${esc(rec.error)}</div></div>`;
    const a = this.answer(rec), sum = rec.res.summary || {}, stale = this.stale(s.id);
    const ms = sum.minSafety || {};
    const where = ms.tag ? faceLabel(ms.tag, this.project.features) : '';
    const vtxt = (a.snap ? { ok: 'OK: well below the allowed strain', low: 'Tight: close to the allowed strain', fail: 'Will crack: more strain than the material allows' }
      : a.burst ? { ok: 'OK: bursts above the safety target', low: 'Holds the applied pressure, but below the safety target', fail: 'Bursts below the applied pressure' }
        : { ok: 'OK: meets the safety target', low: 'Holds, but below the safety target', fail: 'Breaks under this load' })[a.verdict] || '';
    const warns = rec.res.warnings || [];
    const mat = sum.material || {};
    const pi = sum.print || {};
    return `${stale ? '<div class="sm-stale">Out of date: the model or the load case changed. <button class="btn" data-a="run">Run again</button></div>' : ''}
      <div class="sm-card ${a.verdict}${stale ? ' stale' : ''}" data-verdict="${a.verdict}">
        <div class="sm-light" title="${esc(vtxt)}"><i class="r"></i><i class="y"></i><i class="g"></i></div>
        <div class="sm-ctext"><div class="sm-ans">${esc(a.head)}</div>
        <div class="sm-sub">${esc(a.sf)}</div>
        ${a.extra ? `<div class="sm-sub sm-extra">${esc(a.extra)}</div>` : ''}
        <div class="sm-verdict">${esc(vtxt)}</div>
        ${where ? `<div class="sm-sub">Weakest: ${esc(where)}${ms.mode === 'across layers' ? ' (across the layers)' : ''}</div>` : ''}
        <div class="sm-kv">Max stress ${sig3((sum.maxStress || {}).value || 0)} MPa · deflection ${sig3((sum.maxDeflection || {}).value || 0)} mm</div>
        ${sum.minSafetyAcrossLayers != null ? `<div class="sm-kv sm-layers">Safety in-layer ${fmtSF(sum.minSafetyInLayer)} · across layers ${fmtSF(sum.minSafetyAcrossLayers)}</div>` : ''}
        ${pi.layered ? `<div class="sm-kv sm-print">${esc(pi.layerSource === 'print' ? 'Layers from the PRINT tab' : `Layers along ${pi.layerSource || 'Z'}`)}${pi.infill != null && pi.infill < 99.99 ? `, ${sig3(pi.infill)} % ${esc(pi.pattern || '')} infill, ${pi.walls ?? 2} walls` : ', solid'}${pi.approximate ? ' (approximate)' : ''}</div>` : ''}
        ${pi.note ? `<div class="sm-est">${esc(pi.note)}</div>` : ''}
        <div class="sm-est">Estimate: linear check, typical ${esc(mat.name || '')} values${rec.res.mesh ? `, ${esc(rec.res.level || rec.res.mesh.level || '')} mesh` : ''}</div></div>
      </div>
      ${warns.length ? `<div class="sm-warns">${warns.map((w) => `<div class="sm-warn">${esc(w.message)}</div>`).join('')}</div>` : ''}
      <div class="sm-maps">${SIM_MAPS.filter((m) => m.key !== 'strain' || (rec.surf && rec.surf.fields.strain)).map((m) => `<button class="${m.key === this.map ? 'on' : ''}" data-map="${m.key}" title="${esc(m.title)}">${esc(m.label)}</button>`).join('')}</div>
      <div class="sm-orient"><button class="btn" data-a="orient" title="Run the check for the PRINT tab's candidate orientations and pick the strongest">Try print orientations</button></div>
      <div class="sm-orient sm-whatif"><button class="btn" data-a="report" title="One-page PDF: picture, answer and inputs">Report (PDF)</button><button class="btn" data-a="keep" title="Keep this result, change the design, run again and compare">Keep as reference</button><button class="btn" data-a="compare" title="Two results side by side">Compare…</button></div>
      <div class="sm-deform"><label title="Exaggerated deformed shape (0 = undeformed)">Deformed</label><input type="range" min="0" max="100" value="${this.deform}" data-a="deform"><span class="sm-dval">${this.deform <= 0 ? 'off' : '×' + sig3(this._deformScale || 0)}</span></div>`;
  }

  _renderPanel() {
    const el = document.querySelector('#sim-panel'); if (!el || !this.active) return;
    const s = this.sim();
    if (!s) {
      el.innerHTML = `<div class="pp-head"><span class="pp-title">Strength check</span></div>
        <div class="sm-empty">${this.sims().length ? 'Open a load case from the Simulations folder.' : 'Check how much load a part holds before you print it: pick where it is held, where the load goes, then Run.'}</div>
        <div class="pp-foot"><button class="btn primary" data-a="new">New Load Case</button></div>`;
      el.querySelector('[data-a=new]').onclick = () => this.openSettings(null);
      return;
    }
    const sups = s.supports || [], lds = s.loads || [];
    el.innerHTML = `
      <div class="pp-head"><span class="pp-title" title="${esc(s.name || s.id)}">${esc(s.name || s.id)}</span><span class="pp-printer" data-a="settings" title="Load case settings">${esc(this.partName(s))} · ${esc(this.materialName(s))}</span></div>
      ${this._editHtml()}
      <div class="pp-sec">Supports <span class="tcount">${sups.length}</span></div>
      <div class="sm-list">${sups.map((x) => this._row('supports', x)).join('') || '<div class="sm-none">None: add Fixed or Pin</div>'}</div>
      <div class="sm-adds"><button data-add="fixed">+ Fixed</button><button data-add="pin">+ Pin</button><button data-add="slider" title="Flat faces that rest on something: they slide but cannot move off it">+ Slider</button></div>
      <div class="pp-sec">Loads <span class="tcount">${lds.length}</span></div>
      <div class="sm-list">${lds.map((x) => this._row('loads', x)).join('') || '<div class="sm-none">None: add a force, pressure, torque or gravity</div>'}</div>
      <div class="sm-adds"><button data-add="force">+ Force</button><button data-add="pressure">+ Pressure</button><button data-add="torque">+ Torque</button><button data-add="gravity">+ Gravity</button><button data-add="deflect" title="Snap fit: push faces a set distance, read the strain at the root">+ Deflect</button></div>
      <div class="pp-sec">Result</div>
      <div class="sm-result">${this._resultHtml()}</div>
      <div class="pp-sec">What if <span class="tcount">${(s.sweeps || []).length || ''}</span></div>
      <div class="sm-adds"><button data-a="sweep" title="Run the load case over a range of one parameter (e.g. wall 1.2 to 3 mm) and find the smallest value that meets the safety target">Parameter sweep…</button><button data-a="compare" title="Two results side by side">Compare…</button></div>
      <div class="sm-result sm-sweeps">${sweepPanelHtml(this, s)}</div>
      <div class="pp-foot"><button class="btn primary" data-a="run"${this.job ? ' disabled' : ''}>Run</button><select data-a="level" title="Mesh: Draft is fast, Fine is more exact">${LEVELS.map(([v, l]) => `<option value="${v}"${((s.mesh && s.mesh.level) || 'draft') === v ? ' selected' : ''}>${l}</option>`).join('')}</select>
        <label class="sm-showl"><input type="checkbox" data-a="loads"${this.showLoads ? ' checked' : ''}> Loads</label></div>`;
    el.querySelectorAll('[data-a]').forEach((b) => {
      const a = b.dataset.a;
      if (a === 'deform') { b.oninput = () => { this.deform = +b.value; this._drawResult(); const v = el.querySelector('.sm-dval'); if (v) v.textContent = this.deform <= 0 ? 'off' : '×' + sig3(this._deformScale || 0); }; return; }
      if (a === 'level') { b.onchange = () => this.edit1(() => { s.mesh = { ...(s.mesh || {}), level: b.value }; }); return; }
      if (a === 'loads') { b.onchange = () => { this.showLoads = b.checked; this._drawGlyphs(); }; return; }
      if (b.classList.contains('sm-item')) return;
      b.onclick = (e) => {
        e.stopPropagation();
        if (a === 'run') this.runCase();
        else if (a === 'cancel-run') this.cancel();
        else if (a === 'settings') this.openSettings(s);
        else if (a === 'orient') this.tryOrient();
        else if (a === 'report') downloadReport(this);
        else if (a === 'keep') keepReference(this);
        else if (a === 'compare') openCompare(this);
        else if (a === 'sweep') openSweep(this);
        else if (a === 'sweep-use') useSweepValue(this);
        else if (a === 'sweep-del') deleteSweep(this);
        else if (a === 'ok') this.endEdit(true);
        else if (a === 'cancel') this.endEdit(false);
        else if (a === 'del' || a === 'sup') { const it = b.closest('.sm-item'); if (a === 'del') this.removeItem(it.dataset.l, it.dataset.id); else this.toggleSuppress(it.dataset.l, it.dataset.id); }
      };
    });
    el.querySelectorAll('[data-add]').forEach((b) => (b.onclick = () => this.run('sim_' + b.dataset.add)));
    el.querySelectorAll('.sm-item').forEach((r) => (r.onclick = () => { const x = (s[r.dataset.l] || []).find((y) => y.id === r.dataset.id); if (x) { if (x.kind === 'gravity') this.startEdit('loads', 'gravity', x.id); else this.startEdit(r.dataset.l, x.kind, x.id); } }));
    el.querySelectorAll('[data-sweepmetric]').forEach((b) => (b.onclick = () => { this.sweepMetric = b.dataset.sweepmetric; this._renderPanel(); }));
    el.querySelectorAll('[data-map]').forEach((b) => (b.onclick = () => { this.map = b.dataset.map; this._drawResult(); this._renderPanel(); }));
    const ed = el.querySelector('.sm-edit');
    if (ed) {
      ed.querySelectorAll('input, select').forEach((x) => x.addEventListener('keydown', (ev) => {
        ev.stopPropagation();
        if (ev.key === 'Enter') { ev.preventDefault(); this.endEdit(true); } else if (ev.key === 'Escape') this.endEdit(false);
      }));
      const vi = ed.querySelector('[data-e=value]');
      if (vi) vi.oninput = () => { this.edit.value = vi.value; clearTimeout(this._gt); this._gt = setTimeout(() => this._drawGlyphs(), 250); };
      const ii = ed.querySelector('[data-e=inner]');
      if (ii) ii.onchange = () => { this.edit.inner = ii.checked; this._renderPanel(); };
      const ax = ed.querySelector('[data-e=axis]');
      if (ax) ax.onchange = () => { this.edit.axis = ax.value.startsWith('w:') ? { world: ax.value.slice(2) } : ax.value === 'picked' ? this.edit.axis : null; this.edit.pickAxis = false; this._renderPanel(); this._drawGlyphs(); };
      const pa = ed.querySelector('[data-e=pickaxis]');
      if (pa) pa.onclick = () => { this.edit.pickAxis = !this.edit.pickAxis; this.edit.pickRoot = false; this.viewer.setPickMode(this.edit.pickAxis ? { faces: true, edges: true } : { faces: true }); this._renderPanel(); };
      const pr = ed.querySelector('[data-e=pickroot]');
      if (pr) pr.onclick = () => { this.edit.pickRoot = !this.edit.pickRoot; this._renderPanel(); };
      const cr = ed.querySelector('[data-e=clearroot]');
      if (cr) cr.onclick = () => { this.edit.root = []; this.edit.pickRoot = false; this._renderPanel(); };
      const di = ed.querySelector('[data-e=dir]');
      if (di) di.onchange = () => { this.edit.dir = di.value; this._drawGlyphs(); };
    }
  }

  // ---------------------------------------------------------------- browser folder (main.js renderBrowser)
  browserRows(node) {
    const app = this.app;
    return this.sims().map((s) => {
      const on = this.active && this.cur === s.id;
      const rec = this.results[s.id];
      const v = rec && rec.res ? (this.stale(s.id) ? 'stale' : (rec.res.summary || {}).verdict) : rec && rec.error ? 'fail' : '';
      const row = node(`<span class="tw"></span><span class="ticon sim">${SIM_ICON}</span><span class="name">${esc(s.name || s.id)}</span>${v ? `<span class="sm-tdot ${v}" title="${v === 'stale' ? 'Out of date' : v}"></span>` : ''}`, on ? 'selected' : '');
      row.dataset.sim = s.id;
      row.onclick = () => { if (app.tab !== 'simulate') app.setTab('simulate'); this.open(s.id); };
      row.oncontextmenu = (e) => { e.preventDefault(); this.simMenu(s, e.clientX, e.clientY); };
      return row;
    });
  }

  simMenu(s, x, y) {
    const app = this.app;
    const openIt = () => { if (app.tab !== 'simulate') app.setTab('simulate'); this.open(s.id); };
    app.popMenu([
      ['Open', openIt],
      ['Run', () => { openIt(); this.runCase(); }],
      ['Settings…', () => { openIt(); this.openSettings(s); }],
      ['Rename…', () => { const n = prompt('Load case name', s.name || s.id); if (n) this.edit1(() => { s.name = n; }); }],
      ['Duplicate', () => {
        const c = JSON.parse(JSON.stringify(s)); c.id = this._newId('sim', this.sims()); c.name = (s.name || s.id) + ' (copy)';
        this.edit1(() => { this.project.simulations = [...this.sims(), c]; });
      }],
      null,
      ['Delete load case', () => this.edit1(() => {
        this.project.simulations = this.sims().filter((z) => z !== s);
        if (!this.project.simulations.length) delete this.project.simulations;
        if (this.cur === s.id) { this.cur = null; this.edit = null; }
      })],
    ], x, y);
  }

  folderMenu(x, y) { this.app.popMenu([['New Load Case…', () => this.openSettings(null)]], x, y); }
}
