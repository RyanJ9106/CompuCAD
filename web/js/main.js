import * as THREE from 'three';
import { api, connectLive, decodeF32, decodeU32 } from './api.js';
import { Viewer, planeBasis, to3, entityPolyline, distSeg } from './viewer.js';
import { Sketcher, SKETCH_TOOLS } from './sketcher.js';
import { FEATURES, FeatureDialog, exprInput } from './dialogs/core.js';
import { SELECT_TYPES } from './dialogs/fields/index.js';
import { icon } from './icons.js';
import { placeTris, showDialogHandles } from './manipulators/registry.js';
import { PRESELECT, preselection } from './preselect.js';
import { pickSnapPoint } from './dialogs/snap.js';
import { facePlaneSpec, faceItem, setBodyEdgeSource, setPlacementSource, toComponentFrame } from './selection.js';
import { exportFlatDxf } from './drawing/flatdxf.js';
import { ComponentsPart } from './components.js';
import { JointsPart } from './joints.js';
import { MotionPart } from './assembly/motion.js';
import { LinkedPart } from './assembly/linked.js';
import { LibraryPart } from './assembly/library.js';
import { PrintMode } from './print.js';
import { DrawingMode } from './drawing/mode.js';
import { SimMode } from './sim/mode.js';
import { IS_MAC, isDeleteKey, isMultiSelect, keyLabel, localizeTitles, navMode } from './platform.js';
import { fillIcons, ui } from './ui-icons.js';
import { COMMAND_LABELS, COMMAND_PRESETS, CONSTRUCT_MODE_TOOLS, ID_PREFIXES, INSPECT_TOOLS, PRINT_TOOLS, DRAWING_TOOLS, SIM_TOOLS, MORE_TOOLS, SOLID_TOOLS, TYPE_NAMES } from './toolbar.js';

// every sketch-mode tool name (toolbar + ▾ menus) plus Finish; other commands picked mid-sketch are not sketch tools
const SKETCH_TOOL_NAMES = new Set(['finish', ...SKETCH_TOOLS.flatMap((g) => [...g.tools, ...(g.more || [])].map((t) => t[0]))]);

const $ = (s) => document.querySelector(s);
const concatF32 = (parts) => { if (!parts.length) return null; const n = parts.reduce((s, p) => s + p.length, 0); const out = new Float32Array(n); let o = 0; for (const p of parts) { out.set(p, o); o += p.length; } return out; };
const DRAG_REST_MS = 220;  // a handle drag that rests this long gets a backend preview (2I)
const esc = (s) => String(s ?? '').replace(/[&<>"]/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]));

class App {
  constructor() {
    this.api = api;
    this.project = null; this.path = null; this.payload = null;
    this.undoStack = []; this.redoStack = [];
    this.prefs = Object.assign({ gridSnap: false, gridStep: 1, bed: [256, 256], showBed: false, sketchFilletR: 2 }, JSON.parse(localStorage.getItem('compucad.prefs') || localStorage.getItem('vibecad.prefs') || localStorage.getItem('forgecad.prefs') || '{}'));
    this.tab = 'solid';
    this.dialog = null; this.sketchFeature = null; this.tool = null;
    this.selection = [];
    this.viewer = new Viewer($('#view'), $('#viewcube'), $('#labels'));
    setBodyEdgeSource((id) => { const b = this.viewer.bodies.get(id); return b && b.data && b.data.edges; });
    setPlacementSource((hit) => this.hitMatrix(hit));   // Stage 5.0: picks -> the picked component's frame (components.js)
    this.viewer.setBed(...this.prefs.bed); this.viewer.bed.visible = this.prefs.showBed;
    this.viewer.navMode = () => navMode(this.prefs);   // mouse | trackpad (platform.js)
    this.sketcher = new Sketcher(this);
    this.print = new PrintMode(this);   // PRINT tab (print.js)
    this.drawing = new DrawingMode(this);   // DRAWING tab (drawing/mode.js)
    this.sim = new SimMode(this);   // SIMULATE tab (sim/mode.js)
    this.viewer.onPointer = (type, e) => (this.sketcher.active ? this.sketcher.onPointer(type, e) : (this.jointDragEvent(type, e) || this.jointPointer(type, e)));   // 5A: joint origin snap hover
    this.viewer.onPick = (hit, e) => this.handlePick(hit, e);
    this.viewer.onHover = (hit) => this.onHover(hit);
    this.viewer.onContext = (hit, e) => this.viewportContext(hit, e);
    this.viewer.setPickMode({ faces: true });
    this.bindUI();
    this.renderToolbar();
    fillIcons();        // SVG icons for the static chrome (top bar, nav bar, timeline controls)
    localizeTitles();   // static tooltips: Ctrl+… -> ⌘… on a Mac
    this.live = connectLive((m) => this.onLive(m), (on) => { $('#live-state').classList.toggle('off', !on); $('#live-state').innerHTML = `<span class="dot"></span>${on ? 'Live' : 'Offline'}`; });
    this.open(null);
  }

  savePrefs() { localStorage.setItem('compucad.prefs', JSON.stringify(this.prefs)); }

  // ================================================================ project I/O
  async open(path) {
    try {
      const r = await api.load(path);
      this.path = r.path; this.project = r.project;
      this.undoStack = []; this.redoStack = [];
      // 8C: title, browser tree and timeline show at once, the cold rebuild runs behind a viewport spinner
      if (!this.payload) { try { this.updateTitle(); this.renderTimeline(); this.renderBrowser(); } catch (e) { console.warn('early render', e); } }
      this.closeDialog(false, true);
      if (this.sketcher.active) { this.sketcher.end(); this.sketchFeature = null; }
      this.viewer.bodies.forEach((b) => this.viewer._disposeBody(b)); this.viewer.bodies.clear();
      await this.rebuild();
      this.viewer.fit();
      this.updateTitle();
      if (this.drawing.active) { this.drawing.cur = null; this.drawing.enter(); }
      this.sim.reset(); if (this.sim.active) this.sim.enter();
    } catch (e) { this.toast('Open failed: ' + e.message, 'err'); }
  }

  async reloadFromDisk() {
    const r = await api.load(this.path);
    this.pushUndo();
    this.project = r.project;
    await this.rebuild();
    this.updateTitle();
    this.toast('Reloaded — project changed on disk', 'ok');
  }

  scheduleSave(ms = 600) {
    clearTimeout(this._saveT);
    $('#save-state').textContent = 'Unsaved changes'; $('#save-state').dataset.s = 'dirty';
    this._saveT = setTimeout(() => this.save(), ms);
  }

  async save() {
    clearTimeout(this._saveT);
    try { await api.save(this.path, this.project); $('#save-state').textContent = 'Saved'; $('#save-state').dataset.s = 'ok'; }
    catch (e) { $('#save-state').textContent = 'Save failed'; $('#save-state').dataset.s = 'err'; this.toast('Save failed: ' + e.message, 'err'); }
  }

  updateTitle() { $('#doc-title').textContent = this.project.name || 'Untitled'; document.title = `${this.project.name} — CompuCAD`; }

  onLive(m) {
    if (m.type === 'reload' && m.path === this.path) {
      if (this.dialog || this.sketcher.active) { this._pendingReload = true; this.toast('Project changed on disk — will reload when you finish this command'); return; }
      this.reloadFromDisk();
    } else if (m.type === 'open' && m.path) {
      this.open(m.path);
    } else if (m.type === 'screenshot') {
      const done = () => this.live.send({ type: 'screenshot', rid: m.rid, data: this.viewer.screenshot() });
      if (m.view) { this.setNamedView(m.view); setTimeout(() => { this.viewer.fit(); setTimeout(done, 450); }, 400); } else done();
    }
  }

  // ================================================================ undo
  pushUndo() {
    this.undoStack.push(JSON.stringify(this.project));
    if (this.undoStack.length > 150) this.undoStack.shift();
    this.redoStack = [];
    this.updateUndoButtons();
  }
  undo() {
    if (!this.undoStack.length) return;
    const before = this._modelKey(this.project);
    this.redoStack.push(JSON.stringify(this.project));
    this.project = JSON.parse(this.undoStack.pop());
    this.afterHistory(before !== this._modelKey(this.project));
  }
  redo() {
    if (!this.redoStack.length) return;
    const before = this._modelKey(this.project);
    this.undoStack.push(JSON.stringify(this.project));
    this.project = JSON.parse(this.redoStack.pop());
    this.afterHistory(before !== this._modelKey(this.project));
  }
  // the project without its drawings / load cases / print setting choices (fins too): a step that only changed those needs no rebuild (Stages 6, 7, 9)
  _modelKey(p) {
    const pr = { ...(p.print || {}), autoSettings: undefined, slicing: undefined, fins: undefined };
    return JSON.stringify({ ...p, drawings: undefined, simulations: undefined, print: Object.values(pr).some((v) => v !== undefined) ? pr : undefined });
  }
  afterHistory(modelChanged = true) {
    if (!modelChanged && !this.sketcher.active) {
      this.renderBrowser();
      this.drawing.afterHistory();
      this.sim.afterHistory();
      this.print.afterHistory();
      this.scheduleSave();
      this.updateUndoButtons();
      return;
    }
    if (this.sketcher.active) {
      const f = this.project.features.find((x) => x.id === this.sketchFeature.id);
      if (f) { this.sketchFeature = f; this.sketcher.f = f; this.sketcher.sel = []; this.sketcher.solve(); this.rebuild(); }
      else this.finishSketch();
    } else {
      this.rebuild();
    }
    this.scheduleSave();
    this.updateUndoButtons();
  }
  updateUndoButtons() { $('#btn-undo').disabled = !this.undoStack.length; $('#btn-redo').disabled = !this.redoStack.length; }

  // ================================================================ rebuild
  // One request in flight at a time (2I): calls made while one runs are coalesced into a single follow-up
  // rebuild of the then-current project (their promises resolve after it), so a drag or fast typing never
  // queues a backlog of stale rebuilds on the server's geometry lock.
  rebuild(upto) {
    if (this._rbBusy) {
      this._rbNext = { upto };
      if (!this._rbNextP) this._rbNextP = new Promise((res) => { this._rbNextRes = res; });
      return this._rbNextP;
    }
    return this._rebuildNow(upto);
  }

  async _rebuildNow(upto) {
    this._rbBusy = true;
    // spinner: at once while there is nothing on screen yet (cold open), else only when a rebuild takes long
    const busy = $('#vp-busy');
    clearTimeout(this._busyT);
    const showBusy = () => { if (busy) { busy.classList.add('on'); $('#vp-busy-text').textContent = this.payload ? 'Rebuilding…' : 'Building model…'; } };
    if (!this.payload) showBusy(); else this._busyT = setTimeout(showBusy, 400);
    try { await this._rebuildOnce(upto); } finally {
      this._rbBusy = false;
      clearTimeout(this._busyT); if (busy && !this._rbNext) busy.classList.remove('on');
      const nx = this._rbNext, res = this._rbNextRes;
      this._rbNext = this._rbNextP = this._rbNextRes = null;
      // mid-drag with a newer drag-rest preview already scheduled: that one will send the current value
      if (nx && this._pvT && this.viewer.isDragging && this.viewer.isDragging()) res();
      else if (nx) this._rebuildNow(nx.upto).then(res, res);
    }
  }

  async _rebuildOnce(upto) {
    if (upto === undefined) upto = this.currentUpto();
    const seq = this._rbSeq = (this._rbSeq || 0) + 1;
    const have = [...this.viewer.meshCache.keys()];
    const preview = this.previewId();
    this._lastUpto = upto;
    this.status('Rebuilding…');
    const t0 = performance.now();
    try {
      const p = await api.rebuild(this.project, have, upto, preview);
      if (seq !== this._rbSeq) return;
      const tr = performance.now();
      this.payload = p;
      this.applyPayload();
      if (this.sketcher.active && this.sketchFeature) { const sk = p.sketches && p.sketches[this.sketchFeature.id]; if (sk && sk.plane) this.sketcher.refreshLinked(sk.linked || null); }  // live linked geometry
      const t1 = performance.now();
      // client-side timing log (2I): round trip, server build_payload, applyPayload; see also GET /api/timing
      this.timings = this.timings || [];
      this.timings.push({ wall: Math.round(t1 - t0), server: p.timing ? p.timing.total : null, apply: Math.round(t1 - tr), preview: preview || null });
      if (this.timings.length > 300) this.timings.shift();
      const errs = p.features.filter((f) => f.status === 'error');
      this.status(errs.length ? `${errs.length} feature error(s): ${errs[0].message}` : `Rebuilt in ${Math.round(t1 - t0)} ms`, errs.length ? 8000 : 4000);
    } catch (e) {
      this.status('Rebuild failed: ' + e.message, 8000);
      this.toast('Rebuild failed: ' + e.message, 'err');
    }
  }

  currentUpto() {
    const feats = this.project.features;
    if (this.sketchFeature) return feats.indexOf(this.sketchFeature) + 1;
    if (this.dialog && !this.dialog.def.noFeature) {
      const i = feats.indexOf(this.dialog.f);
      // picking happens on the model *before* the edited feature; its result is shown as a preview (F3)
      if (i >= 0 && this.selectionFieldActive()) return i;
      if (i >= 0 && this.project.rollback != null && i >= this.project.rollback) return i + 1;
      if (i >= 0 && !this.dialog.isNew) return i + 1;
    }
    return undefined;
  }

  // ---------------------------------------------------------------- feature preview / inline status (F3)
  selectionFieldActive() {
    const d = this.dialog; if (!d || !d.activeField) return false;
    const fd = d.def.fields.find((x) => x.key === d.activeField);
    return !!fd && SELECT_TYPES.has(fd.type) && (!fd.show || fd.show(d.f));
  }
  previewId() { return this.dialog && !this.dialog.def.noFeature && !this.dialog.def.assembly ? this.dialog.f.id : null; }

  // red markers for references the feature reported as lost (st.lost: item indices, or {fieldKey: [indices]})
  // or as failing (st.badEdges: [{m}] / [[x,y,z]])
  featureIssues(st) {
    const out = []; if (!st || !this.dialog) return out;
    const f = this.dialog.f;
    const itemPoint = (it) => it && (it.m || it.q || it.p);
    if (st.lost) {
      const byKey = Array.isArray(st.lost) ? null : st.lost;
      const keys = byKey ? Object.keys(byKey) : this.dialog.def.fields.filter((fd) => SELECT_TYPES.has(fd.type) && f[fd.key] && Array.isArray(f[fd.key].items)).map((fd) => fd.key).slice(0, 1);
      for (const k of keys) {
        // key = field key, or a dotted path into the feature ("sets.1.edges", "edges.faces": a list of items)
        const c = k.split('.').reduce((o, x) => (o == null ? o : o[x]), f);
        const items = (Array.isArray(c) ? c : c && c.items) || [];
        for (const i of (byKey ? byKey[k] : st.lost) || []) { const p = itemPoint(items[i]); if (p) out.push({ p }); }
      }
    }
    for (const e of st.badEdges || []) {
      const m = Array.isArray(e) ? e : e && e.m; if (!m) continue;
      out.push(this.matchEdge({ m }) || { p: m });
    }
    return out;
  }

  applyPayload() {
    const p = this.payload;
    // before setBodies: it may trim mesh-cache entries the preview still needs
    const pv = this.dialog && p.preview && p.preview.id === this.dialog.f.id ? p.preview : null;
    const drawn = { ...(this.viewer.compPlace || {}) };   // 5A: where components were drawn (joint preview glides from there)
    if (!this.compMove && !this._jointPlay && !this.driveOpen && !this._jdrag) this._livePlace = null;   // the payload carries the captured placement now
    this.applyPlacements();   // Stage 5.0 component placements (components.js), before any drawing
    this.viewer.setPreviewBodies(pv);
    this.viewer.setBodies(this.viewerBodies());
    if (!this._warmed) { this._warmed = true; const warm = () => this.viewer.warmUp(); if (window.requestIdleCallback) window.requestIdleCallback(warm, { timeout: 200 }); else setTimeout(warm, 200); }   // 8C: shaders compiled while idle
    this.viewer.setCosmeticThreads(p.features);  // 2E: threads with Modeled off (viewer/cosmetic.js)
    this.refreshSketchDisplay();
    this.viewer.setConstruction(p, (id) => { const f = this.project.features.find((x) => x.id === id); return f && f.visible !== false; }, this.dialog && this.dialog.f.id, pv);
    this.updateMarkers();
    this.renderTimeline();
    this.renderBrowser();
    this.renderProps();
    this.updateWelcome();
    if (this.print && this.print.active) this.print.onPayload();
    if (this.drawing && this.drawing.active) this.drawing.onPayload();   // views follow the model (cache: unchanged views are free)
    if (this.sim && this.sim.active) this.sim.onPayload();   // glyphs follow the faces; results may be out of date
    if (this.dialog) {
      const st = this.dialog.def.assembly ? this.assemblyDialogStatus() : p.features.find((f) => f.id === this.dialog.f.id);   // 5A joints (joints.js)
      this.dialog.setStatus(st);
      const M = this.featureMatrix(this.dialog.f);   // stored points are in the feature's component frame
      this.viewer.setPreviewIssues(this.placePoints(this.featureIssues(st), M));
      this.viewer.setSelection(this.placePoints(this.dialog.selectionHighlights(), M));
    } else { this.viewer.setPreviewIssues([]); this.viewer.setSelection(this.selection); }
    // a drag ghost held at release stays until the payload of the released value arrives: not when this payload is
    // an older (drag-rest) one and a newer preview is still queued or debounced (2I)
    if (!this._rbNext && !this._pvT) this._ghostHold = false;
    this.updateManipulator();
    this.updateJointGlyphs();   // 5A joint glyphs / origin triads
    this.animateJointPlacements(drawn);   // 5A: the joint dialog's component glides to its new placement
  }

  refreshSketchDisplay() {
    const p = this.payload; if (!p) return;
    const vis = new Set(this.project.features.filter((f) => f.type === 'sketch' && f.visible !== false).map((f) => f.id));
    const showProfiles = new Set();
    if (this.dialog && this.dialog.activeField) {
      const fd = this.dialog.def.fields.find((x) => x.key === this.dialog.activeField);
      if (fd && (fd.type === 'profiles' || fd.type === 'sections')) for (const id of Object.keys(p.sketches)) showProfiles.add(id);
      if (fd && (fd.type === 'path' || fd.type === 'axis')) for (const id of Object.keys(p.sketches)) vis.add(id);
      // fields that pick through their pick mode (list rows, point, axis2, ...): show what they can pick
      const m = this._dialogMode || {};
      if (m.profiles) for (const id of Object.keys(p.sketches)) showProfiles.add(id);
      if (m.sketchLines || m.sketchCurves || (m.points && m.points.sketch)) for (const id of Object.keys(p.sketches)) vis.add(id);
    }
    this.viewer.setSketches(p.sketches, vis, this.sketchFeature ? this.sketchFeature.id : null, showProfiles);
  }

  updateMarkers() {
    let list = [];
    if (this.print && this.print.active) list = this.print.markers();
    else if (this.dialog && this.dialog.markers) list = this.placePoints(this.dialog.markers(), this.featureMatrix(this.dialog.f));
    else if (this.showCOM && this.payload) {
      for (const b of this.payload.bodies) if (b.visible && b.stats && b.stats.com) list.push(...this.placePoints([{ p: b.stats.com, color: 0xff4fa0, size: 3 }], this.bodyMatrix(b.id)));
    }
    if (this._interf) for (const it of this._interf) if (it.center) list.push({ p: it.center, color: 0xff3030, size: 4 });
    this.viewer.setMarkers(list);
  }

  // ================================================================ helpers used by dialogs / sketcher
  insertIndex() { const rb = this.project.rollback; return rb == null ? this.project.features.length : rb; }
  sketchesBefore() { const i = this.dialog ? this.project.features.indexOf(this.dialog.f) : -1; return this.project.features.slice(0, i < 0 ? this.insertIndex() : i).filter((f) => f.type === 'sketch'); }
  bodyName(id) { const b = this.payload && this.payload.bodies.find((x) => x.id === id); return b ? b.name : id; }
  evalExpr(s) {
    if (typeof s === 'number') return s;
    s = String(s).trim().replace(/°/g, 'deg').replace(/(\d|\))\s*(mm|deg)\b/g, '$1').replace(/(\d|\))\s*cm\b/g, '$1*10').replace(/(\d|\))\s*in\b/g, '$1*25.4');
    const params = (this.payload && this.payload.params) || {};
    const fn = { sqrt: 'Math.sqrt', abs: 'Math.abs', min: 'Math.min', max: 'Math.max', floor: 'Math.floor', ceil: 'Math.ceil', round: 'Math.round', hypot: 'Math.hypot', log: 'Math.log', exp: 'Math.exp',
      sin: '((d)=>Math.sin(d*Math.PI/180))', cos: '((d)=>Math.cos(d*Math.PI/180))', tan: '((d)=>Math.tan(d*Math.PI/180))', atan2: '((y,x)=>Math.atan2(y,x)*180/Math.PI)', pi: 'Math.PI', PI: 'Math.PI' };
    if (!/^[0-9A-Za-z_+\-*/%().,\s]*$/.test(s)) return NaN;
    let bad = false;
    const js = s.replace(/[A-Za-z_][A-Za-z0-9_]*/g, (id) => {
      if (/^\d/.test(id)) return id;
      if (id in params) return `(${params[id]})`;
      if (id in fn) return fn[id];
      if (id === 'e' || id === 'E') return id;
      bad = true; return id;
    });
    if (bad) return NaN;
    try { const v = Function(`"use strict";return (${js});`)(); return typeof v === 'number' ? v : NaN; } catch { return NaN; }
  }

  // the displayed edge / face a stored item names (its own `body` first: components may overlap in model coordinates)
  _itemBodies(it) {
    const own = it && it.body && this.viewer.bodies.get(it.body);
    return own ? [own] : [...this.viewer.bodies.values()];
  }
  matchEdge(it) {
    let best = null, bd = 0.5;
    for (const b of this._itemBodies(it)) b.data.edges.forEach((e, i) => { const d = Math.hypot(e.m[0] - it.m[0], e.m[1] - it.m[1], e.m[2] - it.m[2]); if (d < bd) { bd = d; best = { kind: 'edge', bodyId: b.id, index: i, info: e }; } });
    return best;
  }
  matchFace(it) {
    let best = null, bd = 1;
    for (const b of this._itemBodies(it)) b.data.faces.forEach((f, i) => {
      let d = Math.hypot(f.p[0] - it.p[0], f.p[1] - it.p[1], f.p[2] - it.p[2]);
      if (it.n && f.n) d += (1 - (f.n[0] * it.n[0] + f.n[1] * it.n[1] + f.n[2] * it.n[2])) * 5;
      if (d < bd) { bd = d; best = { kind: 'face', bodyId: b.id, index: i, info: f }; }
    });
    return best;
  }
  matchProfile(sketch, s) {
    if (s && !Array.isArray(s)) s = s.sample;  // profile item {sample, area, centroid} (selection.js)
    const sk = this.payload && this.payload.sketches[sketch]; if (!sk || !sk.regions || !s) return null;
    let bi = -1, bd = Infinity;
    sk.regions.forEach((r, i) => { const d = Math.hypot(r.sample[0] - s[0], r.sample[1] - s[1]); if (d < bd) { bd = d; bi = i; } });
    return bi >= 0 ? { kind: 'profile', sketch, index: bi } : null;
  }
  autoProfiles(sketch) {
    const sk = this.payload && this.payload.sketches[sketch]; if (!sk || !sk.regions) return [];
    return sk.regions.map((r, i) => ({ r, i })).filter(({ r }) => r.depth % 2 === 0).map(({ i }) => ({ kind: 'profile', sketch, index: i }));
  }

  pickSketchCurve(e) {
    const p = this.payload; if (!p) return null;
    const r = this.viewer.canvas.getBoundingClientRect();
    const mx = e.clientX - r.left, my = e.clientY - r.top;
    let best = null, bd = 7;
    for (const [fid, sk] of Object.entries(p.sketches)) {
      if (!sk.plane || !sk.entities) continue;
      const basis = planeBasis(this.worldPlane(fid, sk.plane));   // where the sketch is drawn (placed component)
      for (const ent of sk.entities) {
        if (ent.type === 'point') continue;
        const poly = entityPolyline(ent, sk.points);
        let prev = null;
        for (const q of poly) {
          if (!q) continue;
          const s = this.viewer.toScreen(to3(basis, q[0], q[1]));
          if (prev) { const d = distSeg(mx, my, prev.x, prev.y, s.x, s.y); if (d < bd) { bd = d; best = { sketch: fid, entity: ent.id, type: ent.type }; } }
          prev = s;
        }
      }
    }
    return best;
  }

  // ================================================================ picking
  handlePick(hit, e) {
    if (this.print.active) { this.print.onPick(hit, e); return; }
    if (this.sim.active) { this.sim.onPick(hit, e); return; }   // SIMULATE: faces for supports / loads
    if (this.measure) { this.measurePick(hit); return; }   // measures where things are drawn
    if (this.compMove) return;   // the component triad owns the canvas (components.js)
    hit = toComponentFrame(hit);   // Stage 5.0: picks are stored in the picked component's frame (selection.js)
    if (hit && (this.sketcher.active || (this.dialog && !this.dialog.def.noFeature)) && this.guardReadOnly(hit)) return;   // 5C: linked / instance bodies are read-only
    if (this.sketcher.active) {
      if (this.sketcher.tool === 'project' || this.sketcher.tool === 'intersect') this.sketcher.projectHit(hit, e);
      return;
    }
    if (this.dialog) {
      const mode = this._dialogMode || {};
      if (mode.points) {  // snap points (vertex / circle centre / sketch point / origin) for point-picking fields
        const sp = pickSnapPoint(this, e, mode.points);
        if (sp) { this.dialog.handlePick(sp, e); return; }
      }
      if (mode.sketchLines || mode.sketchCurves) {
        const c = this.pickSketchCurve(e);
        if (c && (mode.sketchCurves || c.type === 'line')) { this.dialog.handlePick({ kind: mode.sketchCurves ? 'sketchcurve' : 'sketchline', sketch: c.sketch, entity: c.entity }, e); return; }
      }
      this.dialog.handlePick(hit, e);
      return;
    }
    // plain selection
    if (!hit) { this.selection = []; }
    else if (isMultiSelect(e)) this.selection.push(hit);
    else this.selection = [hit];
    if (hit) this.rememberFace(hit);
    this.viewer.setSelection(this.selection);
    this.renderProps();
    this.updateManipulator();
  }

  // ================================================================ drag arrow (standard press pull / extrude)
  faceKey(p, n) { return [...p, ...(n || [0, 0, 0])].map((v) => (+v).toFixed(3)).join(','); }

  // remember where a face was clicked (arrow origin, local normal) and its triangles (ghost preview),
  // captured from the geometry *before* the feature changes it
  rememberFace(hit) {
    if (!hit || hit.kind !== 'face' || !hit.info) return;
    this._faceMem = this._faceMem || new Map();
    const planar = hit.info.t === 'plane';
    const n = planar && hit.info.n ? new THREE.Vector3(...hit.info.n) : (hit.nrm ? hit.nrm.clone() : new THREE.Vector3(...(hit.info.n || [0, 0, 1])));
    this._faceMem.set(this.faceKey(hit.info.p, hit.info.n), {
      o: hit.point ? hit.point.clone() : new THREE.Vector3(...hit.info.p), n: n.normalize(),
      tris: planar ? this.faceTris(hit.bodyId, hit.index) : null, planar,
    });
    if (this._faceMem.size > 200) this._faceMem.delete(this._faceMem.keys().next().value);
  }

  faceTris(bodyId, index) {
    const b = this.viewer.bodies.get(bodyId); if (!b) return null;
    const f = b.data.faces[index]; if (!f) return null;
    const pos = b.mesh.geometry.getAttribute('position').array, idx = b.mesh.geometry.index.array;
    const out = new Float32Array(f.c * 3);
    for (let i = 0; i < f.c; i++) { const v = idx[f.s + i] * 3; out[i * 3] = pos[v]; out[i * 3 + 1] = pos[v + 1]; out[i * 3 + 2] = pos[v + 2]; }
    return out;
  }

  // arrow frame + ghost triangles for a list of face items ({p, n})
  faceFrame(items) {
    if (!items || !items.length) return null;
    const mem = this._faceMem || new Map();
    const it0 = items[0], m0 = mem.get(this.faceKey(it0.p, it0.n));
    const o = m0 ? m0.o.clone() : new THREE.Vector3(...it0.p);
    const n = m0 ? m0.n.clone() : new THREE.Vector3(...it0.n);
    if (n.lengthSq() < 1e-9) return null;
    const parts = [];
    for (const it of items) {
      const m = mem.get(this.faceKey(it.p, it.n));
      if (m && m.tris && m.n.dot(n) > 0.999) parts.push(m.tris);
    }
    return { o, n, tris: concatF32(parts) };
  }

  updateManipulator() {
    const V = this.viewer;
    if (this.compMove && !this.sketcher.active && !this.dialog) { this._compTriad(); return; }   // component free move
    if (this.sketcher.active || this.sketchFeature || this.measure) { V.setManipulator(null); return; }
    const d = this.dialog;
    const fmt = (v) => String(+(+v).toFixed(3));
    if (!d) {
      const sel = (this.selection || []).filter((h) => h && h.kind);
      if (!sel.length || !sel.every((h) => h.kind === 'face' && V.bodies.has(h.bodyId))) { V.setManipulator(null); return; }
      const last = sel[sel.length - 1];
      const items = [last, ...sel.slice(0, -1)].map((h) => ({ p: h.info.p, n: h.info.n || [0, 0, 0] }));
      let fr = this.faceFrame(items); if (!fr) { V.setManipulator(null); return; }
      const PM = this.bodyMatrix(last.bodyId);   // the face's component placement (frames are in its frame)
      if (PM) fr = { o: fr.o.clone().applyMatrix4(PM), n: fr.n.clone().transformDirection(PM), tris: placeTris(fr.tris, PM) };
      const start = (dist) => {
        this.selection = sel;
        this.openFeatureDialog('press_pull', null, { distance: dist }, { noSwing: true });
        clearTimeout(this._pvT); this._pvT = null;
      };
      V.setManipulator({
        origin: fr.o, dir: fr.n, value: 0, ghost: fr.tris, fmt, isCut: (v) => v < 0,
        onStart: () => start('0'),
        onEnd: (v) => this.setManipDistance(fmt(v)),
        onText: (s) => { start(s); this.setManipDistance(s); },
      });
      return;
    }
    showDialogHandles(this, d);
  }

  // sketch-profile extrude: arrow at the first selected region, along the sketch normal
  profileFrame(f) {
    const sk = this.payload && f.sketch && this.payload.sketches[f.sketch];
    if (!sk || !sk.plane || !sk.regions) return null;
    const hs = Array.isArray(f.profiles) ? f.profiles.map((s) => this.matchProfile(f.sketch, s)).filter(Boolean) : this.autoProfiles(f.sketch);
    if (!hs.length) return null;
    const basis = planeBasis(sk.plane);
    const r0 = sk.regions[hs[0].index];
    const o = to3(basis, r0.sample[0], r0.sample[1]);
    const parts = [];
    for (const h of hs) {
      const r = sk.regions[h.index]; if (!r || !r.mesh) continue;
      const pos = decodeF32(r.mesh.pos), idx = decodeU32(r.mesh.idx);
      const t = new Float32Array(idx.length * 3);
      for (let i = 0; i < idx.length; i++) { const v = idx[i] * 3; t[i * 3] = pos[v]; t[i * 3 + 1] = pos[v + 1]; t[i * 3 + 2] = pos[v + 2]; }
      parts.push(t);
    }
    return { o, n: basis.n.clone().normalize(), tris: concatF32(parts) };
  }

  setManipDistance(s) {
    const d = this.dialog; if (!d || !s) return;
    if (!Number.isFinite(this.evalExpr(s))) { this.toast('Invalid distance: ' + s, 'err'); return; }
    d.f.distance = s;
    // dragging an extrude back into the body switches Join -> Cut (and back again)
    if (d.type === 'extrude') {
      const v = this.evalExpr(s);
      if (v < 0 && d.f.operation === 'join') { d.f.operation = 'cut'; d._autoCut = true; }
      else if (v >= 0 && d._autoCut && d.f.operation === 'cut') { d.f.operation = 'join'; d._autoCut = false; }
    }
    d.renderFields();
    this._ghostHold = true;
    this.updateManipulator();
    this.previewFeature();
  }

  onHover(hit) {
    if (this.print.active) { this.hoverStatus(hit && this.print.picking ? 'Click to lay this face on the bed' : ''); return; }
    if (this.sim.active) { this.hoverStatus(''); this.sim.onHover(hit); return; }
    if (!hit) { this.hoverStatus(''); return; }
    if (hit.kind === 'face') this.hoverStatus(`Face (${hit.info.t})  area ${hit.info.a.toFixed(2)} mm²` + (hit.info.r ? `  ⌀${(2 * hit.info.r).toFixed(3)}` : ''));
    else if (hit.kind === 'edge') this.hoverStatus(`Edge (${hit.info.t})  length ${hit.info.len.toFixed(3)} mm` + (hit.info.r ? `  R${hit.info.r.toFixed(3)} / ⌀${(2 * hit.info.r).toFixed(3)}` : ''));
    else if (hit.kind === 'profile') this.hoverStatus('Profile');
    else if (hit.kind === 'plane') this.hoverStatus(`${hit.name || hit.id} plane`);
    else if (hit.kind === 'axis') this.hoverStatus(hit.name ? `${hit.name} axis` : `Axis ${hit.id}`);
  }

  setDialogPickMode(mode) {
    this._dialogMode = mode;
    this.viewer.setPickMode({ faces: !!mode.faces, edges: !!mode.edges, bodies: !!mode.bodies, profiles: !!mode.profiles, planes: !!mode.planes, axes: !!mode.axes });
    this.viewer.originPlanes.forEach((p) => { p.visible = !!mode.planes || !!this._originVisibleState; });
    this.refreshSketchDisplay();
    if (this.dialog) this.viewer.setSelection(this.dialog.selectionHighlights());
    // switching between a selection field and none changes what is displayed (before / after the feature)
    if (this.dialog && !this.dialog.def.noFeature && this.payload && this.currentUpto() !== this._lastUpto) this.previewFeature(true);
  }

  // ================================================================ commands
  runTool(name) {
    if (this.sketcher.active && !SKETCH_TOOL_NAMES.has(name) && name !== 'params') {
      // a solid / inspect / print command picked from another tab while a sketch is open: finish the sketch, then run it
      this.finishSketch().then(() => this.runTool(name));
      return;
    }
    if (this.sketcher.active && name !== 'params') {
      if (name === 'finish') { this.finishSketch(); return; }
      this.sketcher.setTool(this.sketcher.tool === name ? null : name);
      if (this.sketcher.tool === null) this.sketcher.cancelTool();
      this.refreshToolbar();
      return;
    }
    if (name.startsWith('sim_')) { if (!this.sim.active) this.setTab('simulate'); this.sim.run(name); return; }   // SIMULATE tab (sim/mode.js)
    if (name.startsWith('print_')) { if (!this.print.active) this.setTab('print'); this.print.run(name); return; }
    if (name.startsWith('drawing_')) { this.drawing.run(name); return; }   // DRAWING tab (drawing/mode.js)
    if (this.print.active && name !== 'params' && name !== 'palette') this.setTab('solid');
    if (this.drawing.active && name !== 'params' && name !== 'palette') this.setTab('solid');
    if (this.sim.active && name !== 'params' && name !== 'palette') this.setTab('solid');
    if (name === 'params') { this.openParams(); return; }
    if (name === 'export') { this.openExport(); return; }
    if (name === 'measure') { this.toggleMeasure(); return; }
    if (name === 'section') { this.openSection(); return; }
    if (name === 'overhang') { this.toggleOverhang(); return; }
    if (name === 'interference') { if (this.hasComponents()) this.runComponentInterference(); else this.runInterference(); return; }
    if (name === 'bom') { this.openBom(); return; }
    if (name === 'library') { this.openLibrary(); return; }   // 5E parts library (assembly/library.js)
    if (name === 'library_save') { this.openSaveToLibrary(); return; }
    if (name === 'com') { this.toggleCOM(); return; }
    if (name === 'palette') { this.openPalette(); return; }
    if (this.isAssembleTool(name)) { this.runAssembleTool(name); return; }   // 5A joints (joints.js)
    const cp = COMMAND_PRESETS[name];
    if (cp) { this.openFeatureDialog(cp.feature, null, cp.values); return; }
    this.openFeatureDialog(name);
  }

  nextName(type) {
    const base = TYPE_NAMES[type] || type;
    const used = new Set(this.project.features.map((f) => f.name));
    let n = 1; while (used.has(base + n)) n++;
    return base + n;
  }
  nextId(type) {
    const base = ID_PREFIXES[type] || type.slice(0, 3);
    const used = new Set(this.project.features.map((f) => f.id));
    let n = 1; while (used.has(base + n)) n++;
    return base + n;
  }

  openFeatureDialog(type, existing, preset, opts = {}) {
    if (this.dialog) this.closeDialog(false);
    if (this.measure) this.toggleMeasure();
    const wel = $('#welcome'); if (wel) wel.remove();
    if (this.print.active || this.sim.active) this.setTab('solid');
    const def = FEATURES[type]; if (!def) return;
    if (def.assembly) { this.openAssemblyDialog(type, existing || null); return; }   // 5A joints / rigid groups (joints.js)
    let f, isNew = !existing;
    if (def.noFeature) f = { plane: 'XY', id: '__sketchpick' };
    else {
      this.pushUndo();
      if (existing) f = existing;
      else {
        f = { id: this.nextId(type), type, name: this.nextName(type), ...def.defaults(this), ...(preset || {}) };
        this.stampComponent(f);   // the active component (components.js)
        this.applyPreselection(type, f);
        const idx = this.insertIndex();
        this.project.features.splice(idx, 0, f);
        if (this.project.rollback != null) this.project.rollback++;
      }
    }
    this.dialog = new FeatureDialog(this, type, f, isNew);
    if (!def.noFeature) this.previewFeature(true);
    // looking straight down a sketch? swing to an iso view so the 3D result is visible
    const d = this.viewer.dir;
    if (!opts.noSwing && ['extrude', 'revolve', 'sweep', 'loft', 'hole', 'fillet', 'chamfer', 'shell', 'press_pull', 'draft', 'rib', 'coil'].includes(type) && Math.max(Math.abs(d.x), Math.abs(d.y), Math.abs(d.z)) > 0.97) {
      const iso = new THREE.Vector3(1, -1.2, 0.9).normalize();
      this.viewer.animateTo(iso, new THREE.Vector3(0, 0, 1));
    }
    this.refreshToolbar();
    this.updateManipulator();
  }

  // standard pre-selection: faces / edges / bodies picked before starting a command
  applyPreselection(type, f) {
    const sel = (this.selection || []).filter((h) => h && h.kind); if (!sel.length) return;
    sel.forEach((h) => { if (h.kind === 'face' && !(this._faceMem && this._faceMem.has(this.faceKey(h.info.p, h.info.n)))) this.rememberFace(h); });
    const fn = PRESELECT[type];
    if (fn) fn(f, preselection(sel), this);
    this.selection = [];
  }

  // re-preview the open dialog's feature. While a handle is being dragged the backend preview waits until the
  // pointer rests (the client-side ghost follows every step, viewer/manipulator.js); otherwise a short debounce
  // for typing. rebuild() itself runs one request at a time.
  // 8C: `now` (dialog open, switching the selection field) previews at once; the debounce stays for typing / dragging.
  previewFeature(now) {
    clearTimeout(this._pvT);
    const dragging = this.viewer.isDragging && this.viewer.isDragging();
    if (now && !dragging) { this._pvT = null; this.rebuild(); return; }
    this._pvT = setTimeout(() => { this._pvT = null; this.rebuild(); }, dragging ? DRAG_REST_MS : 120);
  }

  closeDialog(ok, silent) {
    const d = this.dialog; if (!d) return;
    if (ok && d.okBlocked && !d.def.noFeature) { this.toast(d.def.assembly ? 'Finish the selections first (or Cancel)' : 'Fix the error in the dialog first (or Cancel)', 'err'); return; }
    this.stopJointPlay(); this._jointHover = null;   // 5A
    this.dialog = null;
    this.viewer.setPreviewBodies(null);
    this.viewer.setPreviewIssues([]);
    $('#dialog').classList.add('hidden');
    $('#dialog').innerHTML = '';
    this._dialogMode = null;
    this.viewer.setPickMode({ faces: true });
    this.viewer.originPlanes.forEach((p) => { p.visible = !!this._originVisibleState; });
    if (!d.def.noFeature) {
      if (!ok) {
        // restore snapshot taken at open
        const snap = this.undoStack.pop();
        if (snap) this.project = JSON.parse(snap);
        this.updateUndoButtons();
      } else {
        delete d.f._cylPicked; delete d.f._pk;
        // hide consumed sketches
        const usesSketch = !(d.f.type === 'hole' && d.f.placement === 'face') && !(d.f.type === 'extrude' && d.f.profiles === 'none');
        const used = [usesSketch && d.f.sketch, d.f.path && d.f.path.sketch, d.f.rail && d.f.rail.sketch, ...(d.f.sections || []).map((s) => s.sketch)].filter(Boolean);
        for (const sid of used) { const sk = this.project.features.find((x) => x.id === sid); if (sk && d.isNew) sk.visible = false; }
        this.scheduleSave(200);
      }
    }
    if (!silent) this.rebuild(); else this.updateJointGlyphs();
    if (ok && !d.def.noFeature && d.def.afterOk) d.def.afterOk(this, d);  // schema hook (3A: press pull modify commit)
    this.refreshToolbar();
    if (this._pendingReload) { this._pendingReload = false; this.reloadFromDisk(); }
  }

  async createSketchOn(planeSpec) {
    this.closeDialog(false, true);
    this.pushUndo();
    const f = { id: this.nextId('sketch'), type: 'sketch', name: this.nextName('sketch'), plane: planeSpec, points: {}, entities: [], constraints: [] };
    this.stampComponent(f);
    const idx = this.insertIndex();
    this.project.features.splice(idx, 0, f);
    if (this.project.rollback != null) this.project.rollback++;
    await this.enterSketch(f, true);
  }

  async enterSketch(f, skipUndo) {
    if (this.dialog) this.closeDialog(false, true);
    if (this.measure) this.toggleMeasure();
    if (!skipUndo) this.pushUndo();
    this.sketchFeature = f;
    f.visible = true;
    await this.rebuild();
    const sk = this.payload.sketches[f.id];
    if (!sk || !sk.plane) {
      this.toast('Could not resolve the sketch plane: ' + ((this.payload.features.find((x) => x.id === f.id) || {}).message || ''), 'err');
      this.sketchFeature = null; return;
    }
    document.body.classList.add('sketching');
    $('#sketch-banner').classList.remove('hidden');
    $('#sketch-banner-text').textContent = `Editing ${f.name}`;
    this.sketcher.applyLinked(f, sk.linked);  // 4D: linked projected geometry at its re-projected position
    this.sketcher.begin(f, this.worldPlane(f.id, sk.plane));   // a sketch on a placed component: its drawn plane
    this.setTab('sketch');
  }

  async finishSketch() {
    if (!this.sketchFeature) return;
    this.sketcher.end();
    this.sketchFeature = null;
    document.body.classList.remove('sketching');
    $('#sketch-banner').classList.add('hidden');
    this.setTab('solid');
    this.scheduleSave(100);
    await this.rebuild();
    if (this._pendingReload) { this._pendingReload = false; this.reloadFromDisk(); }
  }

  onSketchChanged() { this.scheduleSave(1200); }
  onSketchSelection() {}
  updateSketchStatus(info) {
    const el = $('#sketch-dof');
    if (!info || info.dof == null) { el.textContent = info && info.error ? info.error : ''; el.className = info && info.error ? 'bad' : ''; return; }
    if (!info.ok) { el.textContent = info.error || 'Conflicting constraints'; el.className = 'bad'; return; }
    el.textContent = info.dof === 0 ? 'Fully constrained' : `${info.dof} DOF remaining`;
    el.className = info.dof === 0 ? 'full' : '';
  }

  // ================================================================ UI: toolbar
  setTab(t) {
    if ((t === 'drawing' || t === 'simulate') && this.sketcher.active) { this.finishSketch().then(() => this.setTab(t)); return; }
    if (t === 'simulate' && !this.sim.active) { this.closeDialog(false, true); if (this.measure) this.toggleMeasure(); }
    else if (t !== 'simulate' && this.sim.active) this.sim.exit();
    if (t === 'drawing' && !this.drawing.active) { this.closeDialog(false, true); if (this.measure) this.toggleMeasure(); }
    else if (t !== 'drawing' && this.drawing.active) this.drawing.exit();
    if (t === 'print' && !this.print.active) { this.closeDialog(false, true); if (this.measure) this.toggleMeasure(); this.print.enter(); }
    else if (t !== 'print' && this.print.active) this.print.exit();
    this.tab = t; this.renderToolbar();
    if (t === 'drawing' && !this.drawing.active) this.drawing.enter();
    if (t === 'simulate' && !this.sim.active) this.sim.enter();
  }

  renderToolbar() {
    document.querySelectorAll('.tab').forEach((b) => b.classList.toggle('active', b.dataset.tab === this.tab));
    const groups = this.tab === 'sketch' ? [...SKETCH_TOOLS, { group: 'FINISH', tools: [['finish', 'Finish Sketch']] }] : this.tab === 'inspect' ? INSPECT_TOOLS : this.tab === 'print' ? PRINT_TOOLS : this.tab === 'drawing' ? DRAWING_TOOLS : this.tab === 'simulate' ? SIM_TOOLS : SOLID_TOOLS;
    const el = $('#tool-groups'); el.innerHTML = '';
    for (const g of groups) {
      const ge = document.createElement('div'); ge.className = 'tgroup';
      const btns = document.createElement('div'); btns.className = 'tbtns';
      for (const [name, title, ic] of g.tools) {
        if (MORE_TOOLS.has(name) && this.tab !== 'sketch') continue;
        const b = document.createElement('button'); b.className = 'tbtn'; b.dataset.tool = name; b.title = keyLabel(title);
        b.innerHTML = icon(ic || name);
        if (name === 'finish') { b.classList.add('wide', 'finish'); b.innerHTML += 'FINISH SKETCH'; }
        b.onclick = () => this.runTool(name);
        btns.appendChild(b);
      }
      if ((this.tab !== 'sketch' && g.tools.length > 1) || g.more) {   // g.more: sketch tools only listed in the ▾ menu
        const more = document.createElement('button'); more.className = 'tbtn more'; more.title = `All ${g.group.toLowerCase()} commands`; more.textContent = '▾';
        if (g.more) more.dataset.more = g.more.map(([name]) => name).join(' ');
        more.onclick = (e) => { const r = e.currentTarget.getBoundingClientRect(); this.popMenu([...g.tools, ...(g.more || [])].map(([name, title, ic]) => [title, () => this.runTool(name), '', icon(ic || name)]), r.left, r.bottom + 2); };
        btns.appendChild(more);
      }
      const lab = document.createElement('div'); lab.className = 'tlabel'; lab.textContent = g.group;
      ge.append(btns, lab); el.appendChild(ge);
    }
    this.refreshToolbar();
  }

  refreshToolbar() {
    let active = this.drawing.active && this.drawing.tool ? 'drawing_' + this.drawing.tool : this.sim.active ? this.sim.tool : this.print.active && this.print.picking ? 'print_flat' : this.sketcher.active ? this.sketcher.tool : this.dialog ? this.dialog.type : this.measure ? 'measure' : this.section ? 'section' : this.viewer.overhang ? 'overhang' : null;
    if (this.dialog && CONSTRUCT_MODE_TOOLS[active]) active = CONSTRUCT_MODE_TOOLS[active][this.dialog.f.mode] || active;
    document.querySelectorAll('.tbtn').forEach((b) => b.classList.toggle('active', b.dataset.tool === active || (!!b.dataset.more && b.dataset.more.split(' ').includes(active)) || (b.dataset.tool === 'com' && !!this.showCOM) || (b.dataset.tool === 'interference' && !!this._interf) || (b.dataset.tool === 'library' && !!document.querySelector('#lib-panel'))));
  }

  setHint(t) { const h = $('#hint'); h.textContent = t || ''; h.classList.toggle('hidden', !t); }
  // status(t, hold): a message with `hold` ms stays visible while hover text (hoverStatus) comes and goes
  status(t, hold) {
    clearTimeout(this._stHold); this._stickyUntil = 0;
    $('#status').textContent = t || '';
    if (hold && t) { this._stickyUntil = performance.now() + hold; this._stHold = setTimeout(() => { this._stickyUntil = 0; $('#status').textContent = ''; }, hold); }
  }
  // busy(text): spinner + status text while a long task runs; call the returned function when done
  busy(text) {
    this._busyN = (this._busyN || 0) + 1; $('#st-spin').classList.remove('hidden'); this.status(text);
    let done = false;
    return () => { if (done) return; done = true; if (--this._busyN <= 0) { this._busyN = 0; $('#st-spin').classList.add('hidden'); } this.status(''); };
  }
  hoverStatus(t) { if (this._stickyUntil && performance.now() < this._stickyUntil) return; $('#status').textContent = t || ''; }
  // same text + kind while shown = one toast with a count; every toast fades out before it is removed
  toast(msg, kind) {
    const box = $('#toasts'), k = 'toast ' + (kind || '');
    this._toasts = this._toasts || new Map();
    const key = k + '|' + msg; let e = this._toasts.get(key);
    const life = kind === 'err' ? 6000 : 3000;
    const arm = (e) => {
      clearTimeout(e.t1); clearTimeout(e.t2); e.el.classList.remove('fade');
      e.t1 = setTimeout(() => e.el.classList.add('fade'), life);
      e.t2 = setTimeout(() => { e.el.remove(); this._toasts.delete(key); }, life + 400);
    };
    if (e && e.el.isConnected) {
      e.n++; e.el.textContent = `${msg}  (\u00d7${e.n})`; arm(e); return;
    }
    const el = document.createElement('div'); el.className = k; el.textContent = msg;
    box.appendChild(el); e = { el, n: 1 }; this._toasts.set(key, e); arm(e);
  }

  // ================================================================ timeline
  renderTimeline() {
    const el = $('#timeline'); el.innerHTML = '';
    const feats = this.project.features;
    const st = Object.fromEntries(((this.payload && this.payload.features) || []).map((s) => [s.id, s]));
    const rb = this.project.rollback;
    const marker = () => {
      const m = document.createElement('div'); m.className = 'tl-marker'; m.draggable = true; m.title = 'Rollback marker (drag)';
      m.ondragstart = (e) => { e.dataTransfer.setData('text/marker', '1'); };
      return m;
    };
    feats.forEach((f, i) => {
      if (rb != null && rb === i) el.appendChild(marker());
      const it = document.createElement('div');
      const s = st[f.id] || {};
      it.className = 'tl-item' + (s.status === 'error' ? ' error' : '') + (s.status === 'warning' ? ' warning' : '') + (f.suppressed ? ' suppressed' : '') + (rb != null && i >= rb ? ' rolled' : '') +
        ((this.dialog && this.dialog.f === f) || this.sketchFeature === f ? ' sel' : '');
      it.innerHTML = icon(f.type === 'sketch' ? 'sketch' : f.type);
      it.dataset.fid = f.id;
      it.title = `${f.name || f.id} (${f.type})` + (s.message ? `\n⚠ ${s.message}` : '') + (s.info ? `\nℹ ${s.info}` : '') + '\nDouble-click to edit · right-click for options';
      it.draggable = true;
      it.ondragstart = (e) => e.dataTransfer.setData('text/feature', String(i));
      it.ondragover = (e) => { e.preventDefault(); it.classList.add('drop-before'); };
      it.ondragleave = () => it.classList.remove('drop-before');
      it.ondrop = (e) => {
        e.preventDefault(); it.classList.remove('drop-before');
        if (e.dataTransfer.getData('text/marker')) { this.setRollback(i); return; }
        const from = +e.dataTransfer.getData('text/feature');
        if (!isNaN(from) && from !== i) this.moveFeature(from, i);
      };
      it.ondblclick = () => this.editFeature(f);
      it.oncontextmenu = (e) => { e.preventDefault(); this.timelineMenu(f, i, e); };
      it.onclick = () => {
        if (this.dialog && this.dialog.timelinePick && this.dialog.timelinePick(f)) return;   // 3B: pattern / mirror Features
        this.status(`${f.name} (${f.type})${s.message ? ' — ' + s.message : ''}`);
      };
      el.appendChild(it);
    });
    if (rb == null || rb >= feats.length) el.appendChild(marker());
    const end = document.createElement('div'); end.style.flex = '1'; end.style.alignSelf = 'stretch';
    end.ondragover = (e) => e.preventDefault();
    end.ondrop = (e) => { e.preventDefault(); if (e.dataTransfer.getData('text/marker')) this.setRollback(null); else { const from = +e.dataTransfer.getData('text/feature'); if (!isNaN(from)) this.moveFeature(from, feats.length); } };
    el.appendChild(end);
  }

  setRollback(i) {
    if (this.sketcher.active || this.dialog) return;
    this.pushUndo();
    this.project.rollback = i == null || i >= this.project.features.length ? null : i;
    this.rebuild(); this.scheduleSave();
  }

  moveFeature(from, to) {
    this.pushUndo();
    const feats = this.project.features;
    const [f] = feats.splice(from, 1);
    feats.splice(to > from ? to - 1 : to, 0, f);
    this.rebuild(); this.scheduleSave();
  }

  editFeature(f) {
    if (this.sketcher.active) return;
    if (f.type === 'sketch') { this.enterSketch(f); return; }
    if (!FEATURES[f.type]) { this.toast(`No editor for ${f.type} — edit the project file`, 'err'); return; }
    this.openFeatureDialog(f.type, f);
  }

  timelineMenu(f, i, e) {
    const items = [
      [f.type === 'sketch' ? 'Edit Sketch' : 'Edit Feature', () => this.editFeature(f)],
      ['Rename', () => { const n = prompt('Name', f.name); if (n) { this.pushUndo(); f.name = n; this.renderTimeline(); this.renderBrowser(); this.scheduleSave(); } }],
      [f.suppressed ? 'Unsuppress' : 'Suppress', () => { this.pushUndo(); f.suppressed = !f.suppressed; this.rebuild(); this.scheduleSave(); }],
      ['Roll back to here', () => this.setRollback(i)],
      ['Roll to end', () => this.setRollback(null)],
      null,
      ['Delete', () => this.deleteFeature(f)],
      ...this.presetMenuItems(f),   // 5E: features a library preset inserted
    ];
    if (f.type === 'sketch') items.splice(2, 0, [f.visible === false ? 'Show sketch' : 'Hide sketch', () => { f.visible = f.visible === false; this.refreshSketchDisplay(); this.renderBrowser(); this.scheduleSave(); }], ['Export Sketch as DXF', () => exportFlatDxf(this, { sketch: f.id })]);
    this.popMenu(items, e.clientX, e.clientY);
  }

  deleteFeature(f) {
    const deps = this.project.features.filter((x) => x !== f && JSON.stringify(x).includes(`"${f.id}"`));
    if (deps.length && !confirm(`${deps.map((d) => d.name).join(', ')} reference ${f.name}. Delete anyway?`)) return;
    this.pushUndo();
    const i = this.project.features.indexOf(f);
    this.project.features.splice(i, 1);
    if (this.project.rollback != null && i < this.project.rollback) this.project.rollback--;
    this.rebuild(); this.scheduleSave();
  }

  // ================================================================ browser tree
  renderBrowser() {
    const el = $('#browser-tree');
    const open = this._treeOpen = this._treeOpen || { origin: false, components: true, joints: true, bodies: true, sketches: true, planes: true, drawings: true, simulations: true };
    const node = (html, cls = '') => { const d = document.createElement('div'); d.className = 'tnode ' + cls; d.innerHTML = html; return d; };
    const eye = (on) => `<span class="eye ${on ? '' : 'off'}" title="${on ? 'Hide' : 'Show'}">${ui(on ? 'eye' : 'eyeOff')}</span>`;
    const badge = (st) => (st === 'error' ? `<span class="tbadge err" title="Error">${ui('warn')}</span>` : st === 'warning' ? `<span class="tbadge warn" title="Warning">${ui('warn')}</span>` : '');
    el.innerHTML = '';
    const section = (key, title, count, ico, children) => {
      const h = node(`<span class="tw${open[key] ? ' open' : ''}">${ui('caret')}</span><span class="ticon folder">${ui(ico)}</span><span class="name">${title}</span>${count === null ? '' : `<span class="tcount">${count}</span>`}`, 'tsection');
      h.onclick = () => { open[key] = !open[key]; this.renderBrowser(); };
      el.appendChild(h);
      if (open[key]) { const c = document.createElement('div'); c.className = 'tchildren'; children.forEach((x) => c.appendChild(x)); el.appendChild(c); }
    };
    const root = node(`<span class="tw"></span><span class="ticon">${ui('doc')}</span><span class="name"><b>${esc(this.project.name)}</b></span><span class="tcount">${esc(this.project.units || 'mm')}</span>`, 'troot');
    el.appendChild(root);
    // origin
    section('origin', 'Origin', null, 'origin', ['XY', 'XZ', 'YZ'].map((n, i) => {
      const p = this.viewer.originPlanes[i];
      const d = node(`${eye(p.visible)}<span class="ticon">${ui('plane')}</span><span class="name">${n} plane</span>`);
      d.querySelector('.eye').onclick = (e) => { e.stopPropagation(); p.visible = !p.visible; this._originVisibleState = this.viewer.originPlanes.some((q) => q.visible); this.renderBrowser(); };
      return d;
    }));
    // bodies
    const bodies = (this.payload && this.payload.bodies) || [];
    section('bodies', 'Bodies', bodies.length, 'folder', bodies.map((b) => {
      const sel = this.selection.some((s) => s.bodyId === b.id && s.kind === 'body');
      const d = node(`${eye(b.visible)}<span class="swatch" style="background:${b.color}" title="Colour"></span><span class="name">${esc(b.name)}</span>${b.stats && b.stats.valid === false ? `<span class="tbadge err" title="Invalid solid">${ui('warn')}</span>` : ''}`, (sel ? 'selected' : '') + (b.visible ? '' : ' tdim'));
      d.querySelector('.eye').onclick = (e) => { e.stopPropagation(); this.setBodyAppearance(b.id, { visible: !b.visible }); };
      d.querySelector('.swatch').onclick = (e) => {
        e.stopPropagation();
        const inp = document.createElement('input'); inp.type = 'color'; inp.value = b.color;
        inp.oninput = () => this.setBodyAppearance(b.id, { color: inp.value }); inp.click();
      };
      d.onclick = () => { this.selection = [{ kind: 'body', bodyId: b.id }]; this.viewer.setSelection(this.selection); this.renderBrowser(); this.renderProps(); };
      d.ondblclick = () => { const n = prompt('Body name', b.name); if (n) this.setBodyAppearance(b.id, { name: n }); };
      d.oncontextmenu = (e) => { e.preventDefault(); this.bodyMenu(b, e); };
      return d;
    }));
    // components (Stage 5.0, components.js): right-click the folder for New Component
    {
      const rows = this.componentRows(node, eye);
      section('components', 'Components', rows.length, 'folder', rows);
      const hdr = [...el.querySelectorAll('.tsection')].pop();
      hdr.dataset.section = 'components';
      hdr.oncontextmenu = (e) => { e.preventDefault(); this.componentsFolderMenu(e); };
    }
    // joints and rigid groups (5A, joints.js)
    {
      const rows = [...this.jointRows(node), ...this.motionLinkRows(node)];
      if (rows.length) { section('joints', 'Joints', rows.length, 'folder', rows); [...el.querySelectorAll('.tsection')].pop().dataset.section = 'joints'; }
    }
    // sketches
    const sketches = this.project.features.filter((f) => f.type === 'sketch');
    const st = Object.fromEntries(((this.payload && this.payload.features) || []).map((s) => [s.id, s]));
    section('sketches', 'Sketches', sketches.length, 'folder', sketches.map((f) => {
      const d = node(`${eye(f.visible !== false)}<span class="ticon sk">${ui('sketch')}</span><span class="name">${esc(f.name || f.id)}</span>${badge(st[f.id] && st[f.id].status)}`, f.visible === false ? 'tdim' : '');
      d.querySelector('.eye').onclick = (e) => { e.stopPropagation(); f.visible = f.visible === false; this.refreshSketchDisplay(); this.renderBrowser(); this.scheduleSave(); };
      d.ondblclick = () => this.enterSketch(f);
      d.oncontextmenu = (e) => { e.preventDefault(); this.timelineMenu(f, this.project.features.indexOf(f), e); };
      return d;
    }));
    const planes = this.project.features.filter((f) => f.type === 'plane' || f.type === 'axis' || f.type === 'point');
    if (planes.length) section('planes', 'Construction', planes.length, 'folder', planes.map((f) => {
      const d = node(`${eye(f.visible !== false)}<span class="ticon cn">${ui(f.type === 'axis' ? 'axis' : f.type === 'point' ? 'point' : 'plane')}</span><span class="name">${esc(f.name || f.id)}</span>${badge(st[f.id] && st[f.id].status)}`, f.visible === false ? 'tdim' : '');
      d.querySelector('.eye').onclick = (e) => { e.stopPropagation(); f.visible = f.visible === false; this.applyPayload(); this.scheduleSave(); };
      d.ondblclick = () => this.editFeature(f);
      return d;
    }));
    // drawings (Stage 6, drawing/mode.js): click opens the DRAWING tab; right-click the folder for New Drawing
    {
      const rows = this.drawing.browserRows(node);
      section('drawings', 'Drawings', rows.length, 'folder', rows);
      const hdr = [...el.querySelectorAll('.tsection')].pop();
      hdr.dataset.section = 'drawings';
      hdr.oncontextmenu = (e) => { e.preventDefault(); this.drawing.folderMenu(e.clientX, e.clientY); };
    }
    // simulations (Stage 7A, sim/mode.js): click opens the SIMULATE tab; right-click the folder for New Load Case
    if (this.sim.sims().length || this.sim.active) {
      const rows = this.sim.browserRows(node);
      section('simulations', 'Simulations', rows.length, 'folder', rows);
      const hdr = [...el.querySelectorAll('.tsection')].pop();
      hdr.dataset.section = 'simulations';
      hdr.oncontextmenu = (e) => { e.preventDefault(); this.sim.folderMenu(e.clientX, e.clientY); };
    }
    // parameters quick view
    const params = Object.entries(this.project.parameters || {});
    section('params', 'Parameters', params.length, 'param', [
      ...params.map(([k, v]) => node(`<span class="tw"></span><span class="name"><span class="pname">${esc(k)}</span> <span class="muted">= ${esc(typeof v === 'object' ? v.expr : v)}</span></span><span class="pval">${this.payload && this.payload.params[k] !== undefined ? (+this.payload.params[k].toFixed(3)) : '⚠'}</span>`, 'tparam')),
      (() => { const d = node(`<span class="tw"></span><span class="name tlink">Edit parameters…</span>`); d.onclick = () => this.openParams(); return d; })(),
    ]);
  }

  setBodyAppearance(id, patch) {
    this.project.bodies = this.project.bodies || {};
    this.project.bodies[id] = { ...(this.project.bodies[id] || {}), ...patch };
    const b = this.payload.bodies.find((x) => x.id === id); Object.assign(b, patch);
    this.viewer.setBodies(this.viewerBodies());
    this.renderBrowser(); this.renderProps(); this.scheduleSave();
  }

  bodyMenu(b, e) {
    this.popMenu([
      [b.visible ? 'Hide' : 'Show', () => this.setBodyAppearance(b.id, { visible: !b.visible })],
      ['Isolate', () => { for (const x of this.payload.bodies) this.setBodyAppearance(x.id, { visible: x.id === b.id }); }],
      ['Show all', () => { for (const x of this.payload.bodies) this.setBodyAppearance(x.id, { visible: true }); }],
      ['Rename', () => { const n = prompt('Body name', b.name); if (n) this.setBodyAppearance(b.id, { name: n }); }],
      ['Export this body…', () => this.openExport([b.id])],
      null,
      ['Move / Copy…', () => { this.selection = [{ kind: 'body', bodyId: b.id }]; this.openFeatureDialog('move'); }],
      ['Scale…', () => { this.selection = [{ kind: 'body', bodyId: b.id }]; this.openFeatureDialog('scale'); }],
      ['Split…', () => { this.selection = [{ kind: 'body', bodyId: b.id }]; this.openFeatureDialog('split_body'); }],
      ['Remove (timeline)', () => { this.selection = [{ kind: 'body', bodyId: b.id }]; this.openFeatureDialog('remove'); }],
    ], e.clientX, e.clientY);
  }

  renderProps() {
    const el = $('#props');
    const p = this.payload; if (!p) { el.innerHTML = ''; return; }
    const sel = this.selection[0];
    let body = sel && sel.bodyId ? p.bodies.find((b) => b.id === sel.bodyId) : null;
    const rows = [];
    const fmt = (v, d = 2) => (+v).toFixed(d);
    if (sel && sel.kind === 'face') {
      rows.push(['Face', sel.info.t], ['Area', fmt(sel.info.a) + ' mm²']);
      if (sel.info.r) rows.push(['Diameter', fmt(2 * sel.info.r, 3) + ' mm']);
      if (sel.info.n && sel.info.t === 'plane') rows.push(['Normal', sel.info.n.map((v) => fmt(v, 3)).join(', ')]);
    } else if (sel && sel.kind === 'edge') {
      rows.push(['Edge', sel.info.t], ['Length', fmt(sel.info.len, 3) + ' mm']);
      if (sel.info.r) rows.push(['Radius', fmt(sel.info.r, 3) + ' mm']);
    }
    const mat = this.project.material || 'PLA';
    if (body && body.stats && !body.stats.error) {
      const s = body.stats;
      rows.unshift(['Body', body.name]);
      rows.push(['Volume', fmt(s.volume / 1000, 3) + ' cm³'], [`Mass (${mat})`, fmt(s.mass, 2) + ' g'], ['Size', s.size.map((v) => fmt(v, 2)).join(' × ')], ['Surface', fmt(s.area / 100, 2) + ' cm²']);
      if (s.com) rows.push(['Centre of mass', s.com.map((v) => fmt(v, 2)).join(', ')]);
      if (this.prefs.showBed) { const fits = s.size[0] <= this.prefs.bed[0] && s.size[1] <= this.prefs.bed[1]; rows.push(['Fits bed', fits ? '✔' : '✖ too large']); }
    } else if (!sel) {
      const tot = p.bodies.filter((b) => b.visible && b.stats && !b.stats.error);
      if (tot.length) {
        const vol = tot.reduce((a, b) => a + b.stats.volume, 0), mass = tot.reduce((a, b) => a + b.stats.mass, 0);
        rows.push(['Visible bodies', tot.length], ['Volume', fmt(vol / 1000, 3) + ' cm³'], [`Mass (${mat})`, fmt(mass, 2) + ' g']);
      }
    }
    const matSel = `<select id="mat-sel" style="width:100%;margin-top:6px">${Object.keys(p.materials || {}).map((m) => `<option ${m === mat ? 'selected' : ''}>${m}</option>`).join('')}</select>`;
    el.innerHTML = `<div class="muted" style="font-size:11px;font-weight:700;letter-spacing:.8px;margin-bottom:4px">PROPERTIES</div><table>${rows.map(([a, b]) => `<tr><td class="muted">${esc(a)}</td><td>${esc(b)}</td></tr>`).join('')}</table>${matSel}`;
    $('#mat-sel').onchange = (e) => { this.pushUndo(); this.project.material = e.target.value; this.rebuild(); this.scheduleSave(); };
  }

  // ================================================================ menus & modals
  popMenu(items, x, y) {
    const m = $('#ctx-menu'); m.innerHTML = '';
    for (const it of items) {
      if (!it) { m.appendChild(document.createElement('hr')); continue; }
      const b = document.createElement('button'); b.innerHTML = (it[3] || '') + esc(it[0]) + (it[2] ? `<span class="k">${keyLabel(it[2])}</span>` : '');
      b.onclick = () => { m.classList.add('hidden'); it[1](); };
      m.appendChild(b);
    }
    m.classList.remove('hidden');
    const r = m.getBoundingClientRect();
    m.style.left = Math.min(x, innerWidth - r.width - 4) + 'px'; m.style.top = Math.min(y, innerHeight - r.height - 4) + 'px';
  }

  modal(title, bodyEl, buttons) {
    const w = $('#modal-wrap'), m = $('#modal');
    m.innerHTML = `<div class="m-head">${esc(title)}</div><div class="m-body"></div><div class="m-foot"></div>`;
    m.querySelector('.m-body').appendChild(bodyEl);
    const foot = m.querySelector('.m-foot');
    for (const [label, fn, cls] of buttons) {
      const b = document.createElement('button'); b.className = 'btn ' + (cls || ''); b.textContent = label;
      b.onclick = async () => { if ((await fn()) !== false) w.classList.add('hidden'); };
      foot.appendChild(b);
    }
    w.classList.remove('hidden');
  }

  viewportContext(hit, e) {
    if (this.sketcher.active) {
      if (this.sketcher.tool) { this.sketcher.cancelTool(); this.sketcher.render(); return; }
      this.popMenu([['Finish Sketch', () => this.finishSketch()], ['Look at sketch', () => this.sketcher.begin(this.sketchFeature, this.sketcher.plane)],
        ['Toggle construction (X)', () => this.sketcher.toggleConstruction()], ['Delete selected', () => this.sketcher.deleteSelection()],
        ...(this.sketcher.linkedForMenu().length ? [null, ['Break link', () => this.sketcher.breakLink()]] : [])], e.clientX, e.clientY);
      return;
    }
    if (this.dialog) { this.popMenu([['OK', () => this.closeDialog(true)], ['Cancel', () => this.closeDialog(false)]], e.clientX, e.clientY); return; }
    if (this.sim.active) { this.sim.contextMenu(hit, e); return; }
    hit = toComponentFrame(hit);   // Stage 5.0: the commands below store it
    const items = [];
    const withSel = (tool) => () => { this.selection = [hit]; this.openFeatureDialog(tool); };
    if (hit && hit.kind === 'face') {
      items.push(['Press Pull', withSel('press_pull'), 'Q']);
      if (hit.info.t === 'plane') items.push(['Extrude this face', withSel('extrude'), 'E'], ['Hole here', withSel('hole'), 'H'], ['Text on this face', withSel('text')]);
      items.push(['Fillet face edges', withSel('fillet'), 'F'], ['Draft', withSel('draft')], ['Delete face', withSel('delete_face')]);
      if (hit.info.t === 'cylinder') items.push(['Axis through this cylinder', withSel('axis')]);
      items.push(null);
    }
    if (hit && hit.kind === 'edge') items.push(['Fillet', withSel('fillet'), 'F'], ['Chamfer', withSel('chamfer')], null);
    if (hit && hit.kind === 'face' && hit.info.t === 'plane') {
      items.push(['Create sketch on this face', () => this.createSketchOn(facePlaneSpec(hit))]);
      items.push(['Export Face as DXF', () => exportFlatDxf(this, { face: faceItem(hit) })]);
      items.push(['Look at', () => { const n = new THREE.Vector3(...hit.info.n); const LM = this.bodyMatrix(hit.bodyId); if (LM) n.transformDirection(LM); this.viewer.animateTo(n, Math.abs(n.z) > 0.99 ? new THREE.Vector3(0, 1, 0) : new THREE.Vector3(0, 0, 1)); }]);
    }
    if (hit && hit.bodyId) {
      const b = this.payload.bodies.find((x) => x.id === hit.bodyId);
      if (b) {
        const bodySel = (tool) => () => { this.selection = [{ kind: 'body', bodyId: b.id }]; this.openFeatureDialog(tool); };
        items.push([`New Component from ${b.name}`, () => this.newComponent(this.selectedBodyIds().includes(b.id) ? this.selectedBodyIds() : [b.id])]);
        items.push([`Hide ${b.name}`, () => this.setBodyAppearance(b.id, { visible: false })], [`Move / copy ${b.name}`, bodySel('move'), 'M'], [`Split ${b.name}`, bodySel('split_body')], [`Scale ${b.name}`, bodySel('scale')]);
      }
    }
    items.push(['Show all bodies', () => { for (const x of this.payload.bodies) if (!x.visible) this.setBodyAppearance(x.id, { visible: true }); }]);
    items.push(null, ['Fit (Shift+F)', () => this.viewer.fit()], ['Home view', () => this.viewer.home()]);
    this.popMenu(items, e.clientX, e.clientY);
  }

  fileMenu(x, y) {
    this.popMenu([
      ['New project…', () => this.newProject(), 'Ctrl+N'],
      ['Open project…', () => this.openProjectDialog(), 'Ctrl+O'],
      ['Save', () => this.save(), 'Ctrl+S'],
      null,
      ['Export STL / 3MF / STEP…', () => this.openExport(), 'Ctrl+E'],
      ['Change parameters…', () => this.openParams()],
      ['Preferences…', () => this.openPrefs()],
      null,
      ['Keyboard shortcuts', () => this.showShortcuts()],
    ], x, y);
  }

  async newProject() {
    const name = prompt('Project name', 'New Part'); if (!name) return;
    const r = await api.create(name);
    await this.open(r.path);
  }

  // start screen: shown over the viewport while the open project is empty and no command runs
  updateWelcome() {
    const want = this.project && !(this.project.features || []).length && !this.dialog && !this.sketcher.active && this._welcomeFor !== this.path + '#x';
    let el = $('#welcome');
    if (!want) { if (el) el.remove(); return; }
    if (el && this._welcomeFor === this.path) return;
    if (!el) { el = document.createElement('div'); el.id = 'welcome'; $('#viewport').appendChild(el); }
    this._welcomeFor = this.path;
    el.innerHTML = `<button class="wclose" title="Close" data-ui-icon="close"></button>
      <h2><span class="wlogo"></span>CompuCAD</h2>
      <div class="sub">Parametric modelling for engineering and 3D-printed parts. <b>${esc(this.project.name || 'Untitled')}</b> is empty: start a sketch or open a project.</div>
      <div class="wactions">
        <button class="btn primary" data-a="sketch">Create sketch</button>
        <button class="btn" data-a="box">Box</button>
        <button class="btn" data-a="new">New project…</button>
        <button class="btn" data-a="open">Open…</button>
      </div>
      <div class="wlabel">Recent projects</div><div class="wlist"><div class="muted">Loading…</div></div>
      <div class="wfoot">Tip: <b>S</b> starts a sketch, <b>/</b> searches every command, <b>${keyLabel('Ctrl+O')}</b> opens a project.</div>`;
    fillIcons(el);
    const act = { sketch: () => this.runTool('sketch_new'), box: () => this.runTool('box'), new: () => this.newProject(), open: () => this.openProjectDialog() };
    el.querySelectorAll('[data-a]').forEach((b) => { b.onclick = () => act[b.dataset.a](); });
    el.querySelector('.wclose').onclick = () => { this._welcomeFor = this.path + '#x'; el.remove(); };
    api.projects().then((r) => {
      const list = el.querySelector('.wlist'); if (!list) return;
      const ps = r.projects.filter((p) => p.path !== this.path).sort((a, b) => b.mtime - a.mtime).slice(0, 8);
      list.innerHTML = ps.length ? '' : '<div class="muted">No other projects yet.</div>';
      for (const p of ps) {
        const d = document.createElement('div'); d.className = 'proj-item';
        d.innerHTML = `<span class="pi-name">${ui('doc')}${esc(p.name)}</span><span class="muted">${new Date(p.mtime * 1000).toLocaleDateString()}</span>`;
        d.onclick = () => this.open(p.path);
        list.appendChild(d);
      }
    }).catch(() => {});
  }

  async openProjectDialog() {
    const r = await api.projects();
    const body = document.createElement('div');
    if (!r.projects.length) body.innerHTML = '<div class="muted">No projects yet.</div>';
    for (const p of r.projects.sort((a, b) => b.mtime - a.mtime)) {
      const d = document.createElement('div'); d.className = 'proj-item';
      d.innerHTML = `<span>${esc(p.name)}</span><span class="muted">${new Date(p.mtime * 1000).toLocaleString()}</span>`;
      d.onclick = () => { $('#modal-wrap').classList.add('hidden'); this.open(p.path); };
      body.appendChild(d);
    }
    this.modal('Open project', body, [['New…', () => this.newProject()], ['Close', () => true]]);
  }

  openParams() {
    const body = document.createElement('div');
    const params = this.project.parameters = this.project.parameters || {};
    const draft = Object.entries(params).map(([k, v]) => ({ name: k, expr: typeof v === 'object' ? v.expr : String(v), comment: typeof v === 'object' ? v.comment || '' : '' }));
    const render = () => {
      body.innerHTML = '<table class="grid params-tbl"><thead><tr><th>Name</th><th>Expression</th><th>Value</th><th>Comment</th><th></th></tr></thead><tbody></tbody></table><div style="margin-top:8px" class="dlg-note">Use parameter names in any dimension or feature field, e.g. <b>width/2 + wall</b>. Units: mm and degrees.</div>';
      const tb = body.querySelector('tbody');
      draft.forEach((p, i) => {
        const tr = document.createElement('tr');
        tr.innerHTML = `<td><input value="${esc(p.name)}"></td><td><input value="${esc(p.expr)}"></td><td class="val">${this.payload && this.payload.params[p.name] !== undefined ? +this.payload.params[p.name].toFixed(4) : ''}</td><td><input value="${esc(p.comment)}"></td><td><button class="btn" title="Delete">✕</button></td>`;
        const [n, ex, cm] = tr.querySelectorAll('input');
        n.oninput = () => { p.name = n.value.trim(); }; ex.oninput = () => { p.expr = ex.value; }; cm.oninput = () => { p.comment = cm.value; };
        [n, ex, cm].forEach((x) => x.addEventListener('keydown', (e) => e.stopPropagation()));
        tr.querySelector('button').onclick = () => { draft.splice(i, 1); render(); };
        tb.appendChild(tr);
      });
    };
    render();
    const apply = async () => {
      const bad = draft.find((p) => p.name && !/^[A-Za-z_][A-Za-z0-9_]*$/.test(p.name));
      if (bad) { this.toast(`Invalid parameter name "${bad.name}"`, 'err'); return false; }
      this.pushUndo();
      this.project.parameters = Object.fromEntries(draft.filter((p) => p.name).map((p) => [p.name, p.comment ? { expr: p.expr, comment: p.comment } : { expr: p.expr }]));
      await this.rebuild(); this.scheduleSave();
      if (this.sketcher.active) this.sketcher.solve();
      if (Object.keys(this.payload.paramErrors || {}).length) this.toast('Parameter errors: ' + JSON.stringify(this.payload.paramErrors), 'err');
      return true;
    };
    this.modal('Parameters', body, [['+ Add', () => { draft.push({ name: 'p' + (draft.length + 1), expr: '10', comment: '' }); render(); return false; }], ['Apply', async () => { await apply(); render(); return false; }], ['OK', apply, 'primary'], ['Cancel', () => true]]);
  }

  openExport(bodyIds) {
    const bodies = this.payload.bodies;
    const body = document.createElement('div');
    body.innerHTML = `
      <div class="field"><label>Format</label><div class="seg" id="ex-fmt"><button data-v="stl" class="on">STL</button><button data-v="3mf">3MF</button><button data-v="step">STEP</button></div></div>
      <div class="field" style="margin-top:8px"><label>Quality</label><div class="seg" id="ex-q"><button data-v="0.05">Coarse</button><button data-v="0.01" class="on">Normal</button><button data-v="0.002">Fine</button></div></div>
      <div class="field" style="margin-top:8px"><label>File name</label><input type="text" id="ex-name" value="${esc(this.project.name)}"></div>
      ${(this.project.components && Object.keys(this.project.components).length) ? `<div class="field" style="margin-top:8px" id="ex-split-f"><label>Components</label><div class="seg" id="ex-split"><button data-v="" class="on" title="One file with every component at its placement. STEP keeps the component structure, names and colours.">Assembly (placed)</button><button data-v="component" title="One file per component, each in its own frame (a zip when downloaded).">One file per component</button></div></div>` : ''}
      <div class="field" style="margin-top:8px;align-items:start"><label>Bodies</label><div class="checklist" id="ex-bodies"></div></div>
      <div class="dlg-note" style="margin-top:8px">Files download through the browser and are also saved to the <b>exports/</b> folder. 3MF keeps units (mm) for slicers; STEP is exact B-rep geometry for other CAD.</div>`;
    const list = body.querySelector('#ex-bodies');
    for (const b of bodies) {
      const l = document.createElement('label');
      l.innerHTML = `<input type="checkbox" value="${esc(b.id)}" ${(bodyIds ? bodyIds.includes(b.id) : b.visible) ? 'checked' : ''}> ${esc(b.name)}`;
      list.appendChild(l);
    }
    const segs = (sel) => { const s = body.querySelector(sel); s.querySelectorAll('button').forEach((b) => (b.onclick = () => { s.querySelectorAll('button').forEach((x) => x.classList.remove('on')); b.classList.add('on'); })); };
    segs('#ex-fmt'); segs('#ex-q'); if (body.querySelector('#ex-split')) segs('#ex-split');
    this.modal('Export', body, [['Cancel', () => true], ['Export', async () => {
      const fmt = body.querySelector('#ex-fmt .on').dataset.v, tol = +body.querySelector('#ex-q .on').dataset.v;
      const ids = [...list.querySelectorAll('input:checked')].map((i) => i.value);
      if (!ids.length) { this.toast('Select at least one body', 'err'); return false; }
      try {
        const r = await api.exportFile(this.project, fmt, ids, tol, tol < 0.005 ? 0.05 : 0.1, body.querySelector('#ex-name').value, body.querySelector('#ex-split .on')?.dataset.v || null);
        const a = document.createElement('a'); a.href = URL.createObjectURL(r.blob); a.download = r.filename; a.click();
        this.toast(`Exported ${r.filename} (saved to ${r.saved})`, 'ok');
      } catch (e) { this.toast('Export failed: ' + e.message, 'err'); return false; }
      return true;
    }, 'primary']]);
  }

  openPrefs() {
    const body = document.createElement('div');
    body.innerHTML = `
      <div class="field"><label>Printer bed (mm)</label><div class="row"><input type="text" id="pf-bw" value="${this.prefs.bed[0]}"><input type="text" id="pf-bd" value="${this.prefs.bed[1]}"></div></div>
      <div class="field" style="margin-top:8px"><label>Presets</label><select id="pf-preset"><option value="">—</option><option value="256,256">Bambu X1/P1 (256×256)</option><option value="180,180">Bambu A1 mini (180×180)</option><option value="250,210">Prusa MK4 (250×210)</option><option value="220,220">Ender 3 (220×220)</option><option value="350,350">Voron 350</option></select></div>
      <div class="field" style="margin-top:8px"><label>Show bed</label><input type="checkbox" id="pf-show" ${this.prefs.showBed ? 'checked' : ''}></div>
      <div class="field" style="margin-top:8px"><label>Sketch grid snap</label><div class="row"><input type="checkbox" id="pf-snap" ${this.prefs.gridSnap ? 'checked' : ''}><input type="text" id="pf-step" value="${this.prefs.gridStep}" style="width:60px"> mm</div></div>
      <div class="field" style="margin-top:8px"><label>Stop component drags at contact</label><input type="checkbox" id="pf-dcol" ${this.prefs.dragCollide !== false ? 'checked' : ''}></div>
      <div class="field" style="margin-top:8px"><label>Load unit (strength check)</label><select id="pf-simu"><option value="kg">kg (g below 1 kg), N in brackets</option><option value="N">N, kg in brackets</option><option value="lb">lb, N in brackets</option></select></div>
      <div class="field" style="margin-top:8px"><label>Navigation</label><select id="pf-nav">
        <option value="auto">Automatic (${IS_MAC ? 'trackpad on this Mac' : 'mouse on this PC'})</option>
        <option value="mouse">Mouse: wheel zooms, right-drag orbits, middle-drag pans</option>
        <option value="trackpad">Trackpad: swipe pans, Shift+swipe orbits, pinch zooms</option></select></div>`;
    body.querySelector('#pf-nav').value = this.prefs.nav || 'auto';
    body.querySelector('#pf-simu').value = this.prefs.simUnit || 'kg';
    body.querySelector('#pf-preset').onchange = (e) => { if (e.target.value) { const [w, d] = e.target.value.split(','); body.querySelector('#pf-bw').value = w; body.querySelector('#pf-bd').value = d; } };
    this.modal('Preferences', body, [['Cancel', () => true], ['OK', () => {
      this.prefs.bed = [+body.querySelector('#pf-bw').value || 256, +body.querySelector('#pf-bd').value || 256];
      this.prefs.showBed = body.querySelector('#pf-show').checked;
      this.prefs.gridSnap = body.querySelector('#pf-snap').checked;
      this.prefs.gridStep = +body.querySelector('#pf-step').value || 1;
      this.prefs.nav = body.querySelector('#pf-nav').value;
      this.prefs.dragCollide = body.querySelector('#pf-dcol').checked;
      this.prefs.simUnit = body.querySelector('#pf-simu').value;
      this.viewer.setBed(...this.prefs.bed); this.viewer.bed.visible = this.prefs.showBed;
      this.savePrefs(); this.renderProps();
      if (this.sim.active) this.sim.redraw();
    }, 'primary']]);
  }

  showShortcuts() {
    const body = document.createElement('div');
    // Mac rows use the key symbols directly (keyLabel would turn the Control key of "Ctrl+click" into ⌘)
    const rc = IS_MAC ? 'Right-drag (or ⌃ Control + click-drag)' : 'Right-drag';
    const alt = IS_MAC ? '⌥ Option + drag' : 'Alt+drag', altSh = IS_MAC ? '⌥⇧ Option+Shift + drag' : 'Alt+Shift+drag';
    const nav = navMode(this.prefs) === 'trackpad'
      ? [['Orbit', `⇧ Shift + two-finger swipe · ${rc} · ${alt}`], ['Pan', `Two-finger swipe · ${altSh} · middle-drag`],
        ['Zoom', 'Pinch (zooms to cursor)'], ['Navigation style', 'Trackpad — change in File ▸ Preferences']]
      : [['Orbit', `${rc} · Shift + middle-drag · ${alt}`], ['Pan', `Middle-drag · ${altSh}`],
        ['Zoom', 'Wheel or pinch (zooms to cursor)'], ['Navigation style', 'Mouse — change in File ▸ Preferences']];
    const raw = (s) => ({ raw: s });   // shown as written, not passed through keyLabel
    body.innerHTML = `<table class="grid">${[
      ...nav.map(([a, b]) => [a, raw(b)]), ['Fit all', 'Shift+F'],
      ['Multi-select', raw(IS_MAC ? '⇧ Shift + click or ⌘ Cmd + click' : 'Shift+click or Ctrl+click')],
      ['Context menu', raw(IS_MAC ? 'Right-click · two-finger click · ⌃ Control + click' : 'Right-click')],
      ['Sketch', 'S'], ['Extrude', 'E'], ['Press Pull', 'Q'], ['Hole', 'H'], ['Fillet', 'F'], ['Move', 'M'], ['Measure', 'I'], ['Command search', 'Ctrl+K or /'],
      ['Pre-select', 'Click faces / edges / bodies first, then start a command — they are used as its input'],
      ['Sketch: line / rect / circle / arc', 'L / R / C / A'], ['Sketch: dimension / trim / project', 'D / T / P'], ['Sketch: construction', 'X'],
      ['While drawing', 'Type a value + Enter to set length / size'], ['Undo / Redo', IS_MAC ? 'Ctrl+Z / Ctrl+Shift+Z' : 'Ctrl+Z / Ctrl+Y'],
      ['Save', 'Ctrl+S'], ['Cancel', 'Esc'], ['Delete', 'Del'],
    ].map(([a, b]) => `<tr><td>${a}</td><td class="muted">${b && b.raw ? b.raw : keyLabel(b)}</td></tr>`).join('')}</table>`;
    this.modal('Keyboard & mouse', body, [['Close', () => true, 'primary']]);
  }

  // ================================================================ inspect tools
  toggleMeasure() {
    if (this.measure) {
      this.measure = null; $('#dialog').classList.add('hidden'); this.viewer.setPickMode({ faces: true }); this.viewer.setSelection([]); this.refreshToolbar(); return;
    }
    if (this.dialog) this.closeDialog(false);
    this.measure = { picks: [] };
    this.viewer.setManipulator(null);
    this.viewer.setPickMode({ faces: true, edges: true });
    this.renderMeasure();
    this.refreshToolbar();
  }

  measurePick(hit) {
    if (!hit) return;
    const m = this.measure;
    if (m.picks.length >= 2) m.picks = [];
    // Stage 5.0: measure where things are drawn (the hit's info is in its component's frame)
    const M = hit.bodyId ? this.bodyMatrix(hit.bodyId) : null;
    if (M && hit.info) {
      const P = (a) => (Array.isArray(a) ? new THREE.Vector3(...a).applyMatrix4(M).toArray() : a);
      const D = (a) => (Array.isArray(a) ? new THREE.Vector3(...a).transformDirection(M).toArray() : a);
      hit = { ...hit, info: { ...hit.info, p: P(hit.info.p), c: P(hit.info.c), m: P(hit.info.m), n: D(hit.info.n), axis: D(hit.info.axis), dir: D(hit.info.dir) } };
    }
    m.picks.push(hit);
    this.viewer.setSelection(m.picks);
    this.renderMeasure();
  }

  renderMeasure() {
    const el = $('#dialog'); el.classList.remove('hidden');
    const m = this.measure;
    const rows = [];
    const f3 = (v) => (+v).toFixed(3);
    const describe = (h) => {
      if (h.kind === 'edge') return `Edge (${h.info.t}) L=${f3(h.info.len)}` + (h.info.r ? ` R=${f3(h.info.r)} ⌀=${f3(2 * h.info.r)}` : '');
      if (h.kind === 'face') return `Face (${h.info.t}) A=${f3(h.info.a)} mm²` + (h.info.r ? ` ⌀=${f3(2 * h.info.r)}` : '');
      return h.kind;
    };
    m.picks.forEach((h, i) => rows.push([`Selection ${i + 1}`, describe(h)]));
    if (m.picks.length === 2) {
      const [a, b] = m.picks;
      const pa = this.samplePoints(a), pb = this.samplePoints(b);
      let best = Infinity, bp = null;
      for (const p of pa) for (const q of pb) { const d = p.distanceToSquared(q); if (d < best) { best = d; bp = [p, q]; } }
      rows.push(['Min distance', f3(Math.sqrt(best)) + ' mm']);
      if (bp) { const d = bp[1].clone().sub(bp[0]); rows.push(['ΔX / ΔY / ΔZ', `${f3(Math.abs(d.x))} / ${f3(Math.abs(d.y))} / ${f3(Math.abs(d.z))}`]); }
      if (a.kind === 'face' && b.kind === 'face' && a.info.n && b.info.n) {
        const na = new THREE.Vector3(...a.info.n), nb = new THREE.Vector3(...b.info.n);
        const ang = Math.acos(Math.max(-1, Math.min(1, na.dot(nb)))) * 180 / Math.PI;
        rows.push(['Angle', f3(ang) + '°']);
        if (a.info.t === 'plane' && b.info.t === 'plane' && Math.abs(Math.abs(na.dot(nb)) - 1) < 1e-6) rows.push(['Plane distance', f3(Math.abs(new THREE.Vector3(...b.info.p).sub(new THREE.Vector3(...a.info.p)).dot(na))) + ' mm']);
      }
      if (a.info && b.info && a.info.c && b.info.c) rows.push(['Centre distance', f3(new THREE.Vector3(...a.info.c).distanceTo(new THREE.Vector3(...b.info.c))) + ' mm']);
    }
    el.innerHTML = `<div class="dlg-head">${icon('measure')}<span>MEASURE</span></div><div class="dlg-body">
      ${rows.length ? `<table class="grid">${rows.map(([k, v]) => `<tr><td class="muted">${k}</td><td>${v}</td></tr>`).join('')}</table>` : '<div class="dlg-note">Click a face or edge, then a second one to measure between them.</div>'}
      </div><div class="dlg-foot"><button class="btn" id="m-clear">Clear</button><button class="btn primary" id="m-close">Close</button></div>`;
    $('#m-clear').onclick = () => { m.picks = []; this.viewer.setSelection([]); this.renderMeasure(); };
    $('#m-close').onclick = () => this.toggleMeasure();
  }

  samplePoints(h) {
    const b = this.viewer.bodies.get(h.bodyId); if (!b) return [];
    const out = [];
    if (h.kind === 'edge') { const e = h.info; for (let i = 0; i < e.n; i++) { const k = (e.o + i) * 3; out.push(new THREE.Vector3(b.ep[k], b.ep[k + 1], b.ep[k + 2])); } }
    else if (h.kind === 'face') {
      const pos = b.mesh.geometry.getAttribute('position'), idx = b.mesh.geometry.index.array;
      const f = h.info; const step = Math.max(1, Math.floor(f.c / 1500));
      for (let i = f.s; i < f.s + f.c; i += step) { const v = idx[i]; out.push(new THREE.Vector3(pos.getX(v), pos.getY(v), pos.getZ(v))); }
      for (const ei of f.fe || []) { const e = b.data.edges[ei]; for (let i = 0; i < e.n; i++) { const k = (e.o + i) * 3; out.push(new THREE.Vector3(b.ep[k], b.ep[k + 1], b.ep[k + 2])); } }
    }
    const M = this.bodyMatrix(h.bodyId);   // placed component: where it is drawn
    if (M) for (const v of out) v.applyMatrix4(M);
    return out;
  }

  openSection() {
    if (this.section) { this.section = null; this.viewer.setSection(null); $('#dialog').classList.add('hidden'); this.refreshToolbar(); return; }
    if (this.dialog) this.closeDialog(false);
    const box = this.viewer.visibleBox();
    this.section = { axis: 'X', flip: false, offset: box.isEmpty() ? 0 : +box.getCenter(new THREE.Vector3()).x.toFixed(2) };
    const el = $('#dialog'); el.classList.remove('hidden');
    const draw = () => {
      const s = this.section;
      const range = box.isEmpty() ? [-100, 100] : [box.min[s.axis.toLowerCase()] - 1, box.max[s.axis.toLowerCase()] + 1];
      el.innerHTML = `<div class="dlg-head">${icon('section')}<span>SECTION ANALYSIS</span></div><div class="dlg-body">
        <div class="field"><label>Plane normal</label><div class="seg">${['X', 'Y', 'Z'].map((a) => `<button data-a="${a}" class="${a === s.axis ? 'on' : ''}">${a}</button>`).join('')}</div></div>
        <div class="field"><label>Offset</label><input type="range" id="sec-r" min="${range[0]}" max="${range[1]}" step="0.1" value="${s.offset}"></div>
        <div class="field"><label></label><input type="text" id="sec-v" value="${s.offset}"></div>
        <div class="field"><label>Flip</label><input type="checkbox" id="sec-f" ${s.flip ? 'checked' : ''}></div></div>
        <div class="dlg-foot"><button class="btn primary" id="sec-close">Close</button></div>`;
      el.querySelectorAll('.seg button').forEach((b) => (b.onclick = () => { s.axis = b.dataset.a; s.offset = box.isEmpty() ? 0 : +box.getCenter(new THREE.Vector3())[s.axis.toLowerCase()].toFixed(2); draw(); }));
      $('#sec-r').oninput = (e) => { s.offset = +e.target.value; $('#sec-v').value = s.offset; apply(); };
      $('#sec-v').onchange = (e) => { s.offset = +e.target.value; apply(); };
      $('#sec-v').onkeydown = (e) => e.stopPropagation();
      $('#sec-f').onchange = (e) => { s.flip = e.target.checked; apply(); };
      $('#sec-close').onclick = () => this.openSection();
      apply();
    };
    const apply = () => {
      const s = this.section;
      const n = new THREE.Vector3(s.axis === 'X' ? 1 : 0, s.axis === 'Y' ? 1 : 0, s.axis === 'Z' ? 1 : 0).multiplyScalar(s.flip ? 1 : -1);
      this.viewer.setSection(new THREE.Plane(n, s.flip ? -s.offset : s.offset));
    };
    draw();
    this.refreshToolbar();
  }

  toggleOverhang() {
    if (this.viewer.overhang) { this.viewer.setOverhang(null); this.viewer.setBodies(this.viewerBodies()); this.toast('Overhang analysis off'); }
    else {
      const a = +(prompt('Max overhang angle from vertical (degrees)', '45') || 0);
      if (!a) return;
      this.viewer.setOverhang({ angle: a });
      this.toast(`Red: faces overhanging more than ${a}° (need support). Yellow: borderline.`);
    }
    this.refreshToolbar();
  }

  async runInterference() {
    if (this._interf) { this._interf = null; this.updateMarkers(); this.viewer.setSelection([]); this.toast('Interference markers cleared'); return; }
    this.status('Checking interference…');
    try {
      const r = await api.post('/api/interference', { project: this.project });
      this.status('');
      if (!r.pairs.length) { this.toast(`No interference between ${r.bodies} bodies`, 'ok'); return; }
      this._interf = r.pairs;
      this.updateMarkers();
      this.viewer.setSelection(r.pairs.flatMap((p) => [{ kind: 'body', bodyId: p.a }, { kind: 'body', bodyId: p.b }]));
      const body = document.createElement('div');
      body.innerHTML = `<table class="grid"><thead><tr><th>Body</th><th>Body</th><th>Overlap</th></tr></thead><tbody>${r.pairs.map((p) => `<tr><td>${esc(p.aName)}</td><td>${esc(p.bName)}</td><td>${p.volume < 0 ? 'error' : (+p.volume).toFixed(3) + ' mm³'}</td></tr>`).join('')}</tbody></table><div class="dlg-note" style="margin-top:6px">Red markers show where they overlap. Run again to clear.</div>`;
      this.modal('Interference', body, [['Close', () => true, 'primary']]);
    } catch (e) { this.status(''); this.toast('Interference failed: ' + e.message, 'err'); }
    this.refreshToolbar();
  }

  toggleCOM() {
    this.showCOM = !this.showCOM;
    this.updateMarkers();
    if (this.showCOM) {
      const vis = this.payload.bodies.filter((b) => b.visible && b.stats && b.stats.com);
      const tm = vis.reduce((a, b) => a + b.stats.mass, 0);
      if (tm > 0) {
        const c = [0, 1, 2].map((k) => vis.reduce((a, b) => a + b.stats.com[k] * b.stats.mass, 0) / tm);
        this.toast(`Centre of mass (visible bodies): ${c.map((v) => v.toFixed(2)).join(', ')} mm`, 'ok');
      }
    }
    this.refreshToolbar();
  }

  openPalette() {
    if (this.sketcher.active) return;
    const wrap = $('#modal-wrap'), m = $('#modal');
    m.innerHTML = '<div class="m-body palette"><input id="pal-q" placeholder="Search commands…  (Enter to run)" autocomplete="off"><div id="pal-list"></div></div>';
    wrap.classList.remove('hidden');
    const q = $('#pal-q'), list = $('#pal-list');
    const all = Object.entries(COMMAND_LABELS);
    let hits = all, cur = 0;
    const run = (name) => { wrap.classList.add('hidden'); this.runTool(name); };
    const draw = () => {
      const t = q.value.trim().toLowerCase();
      hits = !t ? all : all.filter(([k, l]) => l.toLowerCase().includes(t) || k.includes(t)).sort((a, b) => a[1].toLowerCase().indexOf(t) - b[1].toLowerCase().indexOf(t));
      cur = Math.min(cur, Math.max(0, hits.length - 1));
      list.innerHTML = '';
      hits.slice(0, 14).forEach(([k, l], i) => {
        const d = document.createElement('div'); d.className = 'pal-item' + (i === cur ? ' on' : '');
        d.innerHTML = `${icon(COMMAND_PRESETS[k] ? k : k === 'sketch_new' ? 'sketch' : k)}<span>${esc(l)}</span>`;
        d.onclick = () => run(k); list.appendChild(d);
      });
    };
    q.oninput = () => { cur = 0; draw(); };
    q.onkeydown = (e) => {
      e.stopPropagation();
      if (e.key === 'ArrowDown') { cur = Math.min(cur + 1, Math.min(hits.length, 14) - 1); draw(); e.preventDefault(); }
      else if (e.key === 'ArrowUp') { cur = Math.max(cur - 1, 0); draw(); e.preventDefault(); }
      else if (e.key === 'Enter' && hits[cur]) run(hits[cur][0]);
      else if (e.key === 'Escape') wrap.classList.add('hidden');
    };
    draw(); setTimeout(() => q.focus(), 20);
  }

  setNamedView(v) {
    const views = { top: [0, 0, 1], bottom: [0, 0, -1], front: [0, -1, 0], back: [0, 1, 0], right: [1, 0, 0], left: [-1, 0, 0], iso: [1, -1.2, 0.9] };
    const d = views[v] || views.iso;
    const dir = new THREE.Vector3(...d);
    const up = Math.abs(dir.z) > 0.99 ? new THREE.Vector3(0, dir.z > 0 ? 1 : -1, 0) : new THREE.Vector3(0, 0, 1);
    this.viewer.animateTo(dir, up, null, null, 200);
  }

  // ================================================================ bindings
  bindUI() {
    $('#btn-undo').onclick = () => this.undo();
    $('#btn-redo').onclick = () => this.redo();
    $('#btn-save').onclick = () => this.save();
    $('#btn-finish-sketch').onclick = () => this.finishSketch();
    document.querySelectorAll('.tab').forEach((t) => (t.onclick = () => { if (t.dataset.tab !== 'sketch' || this.sketcher.active) this.setTab(t.dataset.tab); }));
    document.querySelector('[data-menu=file]').onclick = (e) => { const r = e.currentTarget.getBoundingClientRect(); this.fileMenu(r.left, r.bottom + 2); };
    $('#doc-title').onclick = () => { const n = prompt('Project name', this.project.name); if (n) { this.pushUndo(); this.project.name = n; this.updateTitle(); this.renderBrowser(); this.scheduleSave(); } };
    document.addEventListener('pointerdown', (e) => { if (!e.target.closest('.popmenu')) $('#ctx-menu').classList.add('hidden'); });
    document.querySelectorAll('#navbar button').forEach((b) => (b.onclick = () => {
      const n = b.dataset.nav;
      if (n === 'fit') this.viewer.fit();
      if (n === 'home') this.viewer.home();
      if (n === 'proj') { this.viewer.setProjection(!this.viewer.useOrtho); b.classList.toggle('on', this.viewer.useOrtho); }
      if (n === 'display') { this.viewer.displayMode = (this.viewer.displayMode + 1) % 3; this.viewer.applyDisplayMode(); }
      if (n === 'grid') { this.viewer.grid.visible = !this.viewer.grid.visible; b.classList.toggle('on', !this.viewer.grid.visible); }
      if (n === 'bed') { this.prefs.showBed = !this.prefs.showBed; this.viewer.bed.visible = this.prefs.showBed; this.savePrefs(); this.renderProps(); }
    }));
    document.querySelectorAll('[data-tl]').forEach((b) => (b.onclick = () => {
      const n = this.project.features.length, rb = this.project.rollback ?? n;
      const t = b.dataset.tl;
      this.setRollback(t === 'start' ? 0 : t === 'end' ? null : t === 'prev' ? Math.max(0, rb - 1) : rb + 1 >= n ? null : rb + 1);
    }));
    window.addEventListener('keydown', (e) => this.onKey(e));
    window.addEventListener('beforeunload', () => { if (this._saveT) this.save(); });
  }

  onKey(e) {
    if (e.target.closest && e.target.closest('input, textarea, select')) return;
    if (!$('#modal-wrap').classList.contains('hidden')) { if (e.key === 'Escape') $('#modal-wrap').classList.add('hidden'); return; }
    const k = e.key.toLowerCase();
    if (e.ctrlKey || e.metaKey) {
      if (k === 'z') { e.preventDefault(); e.shiftKey ? this.redo() : this.undo(); }
      else if (k === 'y') { e.preventDefault(); this.redo(); }
      else if (k === 's') { e.preventDefault(); this.save(); }
      else if (k === 'o') { e.preventDefault(); this.openProjectDialog(); }
      else if (k === 'e') { e.preventDefault(); this.openExport(); }
      else if (k === 'k') { e.preventDefault(); this.openPalette(); }
      return;
    }
    if (e.key === '/' && !this.sketcher.active) { e.preventDefault(); this.openPalette(); return; }
    if (this.print.active && !this.dialog && this.print.onKey(e)) { e.preventDefault(); return; }
    if (this.drawing.active && !this.dialog && this.drawing.onKey(e)) { e.preventDefault(); return; }
    if (this.sim.active && !this.dialog && this.sim.onKey(e)) { e.preventDefault(); return; }
    if (this.sketcher.active && this.sketcher.onKey(e)) { this.refreshToolbar(); return; }
    if (e.key === 'Escape') {
      if (this.libDialog) { this.closePresetDialog(false); return; }   // 5E preset dialog
      if (this.driveOpen) { if (this.driveOpen.anim) this.stopDriveAnimation(); else this.closeDriveJoints(false); }
      else if (this.compMove) this.endComponentMove(true);
      else if (this.dialog) this.closeDialog(false);
      else if (this.measure) this.toggleMeasure();
      else if (this.sketcher.active) this.finishSketch();
      else { this.selection = []; this.viewer.setSelection([]); this.renderProps(); this.updateManipulator(); }
      return;
    }
    if (e.key === 'Enter' && this.dialog && !this.dialog.def.noFeature) { this.closeDialog(true); return; }
    if (e.shiftKey && k === 'f') { this.viewer.fit(); return; }
    if (this.sketcher.active) return;
    const map = { s: 'sketch_new', e: 'extrude', h: 'hole', f: 'fillet', m: 'move', i: 'measure', q: 'press_pull', j: 'joint' };
    if (map[k] && !e.altKey) { this.runTool(map[k]); return; }
    if (isDeleteKey(e) && this.selection.length) {
      const b = this.selection.find((s) => s.bodyId);
      if (b) this.toast('Use Remove Body (Modify) to delete bodies in the timeline');
    }
  }
}

Object.assign(App.prototype, LibraryPart);   // Stage 5E parts library (assembly/library.js)
Object.assign(App.prototype, LinkedPart);   // Stage 5C linked components, instances, BOM (assembly/linked.js)
Object.assign(App.prototype, ComponentsPart);   // Stage 5.0 components (components.js)
Object.assign(App.prototype, MotionPart);   // Stage 5B motion: limits, drag, drive, links, interference (assembly/motion.js)
Object.assign(App.prototype, JointsPart);   // Stage 5A joints (joints.js)

window.app = new App();
void exprInput;
