// DRAWING tab (Stage 6.0): 2D drawing sheets of the model, drawn as SVG over the 3D viewport (the 3D view is left as it
// is and comes back unchanged when the tab is left). Data: project.drawings (cad/drawing/model.py documents the format);
// the server projects the views (POST /api/drawing/view, hidden-line removal, cached) and draws the frame and title
// block (/api/drawing/sheet); this file only places them on the page, so the PDF / DXF / SVG / PNG export
// (/api/drawing/export) matches the screen. Editing a drawing never rebuilds the model: changes are saved, one undo
// step each, and only the touched views are asked for again (a moved view is a cache hit on the server).
import { api } from '../api.js';
import { navMode, isDeleteKey } from '../platform.js';
import { installDims } from './dims.js';
import { installAsm } from './asm.js';
import { installSheets } from './sheets.js';

const NS = 'http://www.w3.org/2000/svg';
const esc = (s) => String(s ?? '').replace(/[&<>"]/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]));
export const SCALES = ['50:1', '20:1', '10:1', '5:1', '2:1', '1:1', '1:2', '1:5', '1:10', '1:20', '1:50', '1:100', '1:200', '1:500', '1:1000'];
export const SIZES = ['A4', 'A3', 'A2', 'A1', 'A0'];
const DIRS = [['front', 'Front'], ['back', 'Back'], ['top', 'Top'], ['bottom', 'Bottom'], ['left', 'Left'], ['right', 'Right'], ['iso', 'Isometric'], ['iso2', 'Isometric (front left)']];
// ISO 128 line group 0.5 (same as cad/drawing/export.py)
const LINE = { visible: { w: 0.5 }, hidden: { w: 0.25, dash: '3 1' }, tangent: { w: 0.18 }, thread: { w: 0.25 } };
const SIDE_ANGLES = [['right', 0], ['top-right', 45], ['top', 90], ['top-left', 135], ['left', 180], ['bottom-left', 225], ['bottom', 270], ['bottom-right', 315]];
const ALIGNED = new Set(['right', 'left', 'top', 'bottom']);

const isAligned = (v) => v && v.kind === 'projected' && ALIGNED.has(v.side);
// a view a section line can be drawn on: base / orthographic projected views (not isometric, not a section or detail)
const isOrtho = (v) => v && ((v.kind === 'base' && !(typeof v.dir === 'string' && v.dir.startsWith('iso'))) || isAligned(v));
const parseScale = (t) => { const m = String(t || '').split(':'); const v = m.length === 2 ? parseFloat(m[0]) / parseFloat(m[1]) : parseFloat(t); return v > 0 ? v : 1; };
const LETTERS = 'ABCDEFGHJKLMNPRSTUVWYZ';

export class DrawingMode {
  constructor(app) {
    this.app = app;
    this.active = false;
    this.cur = null;            // {did, sid}
    this.frame = null;          // /api/drawing/sheet result
    this.res = {};              // vid -> /api/drawing/view result (sheet mm)
    this.busy = new Set();      // views being computed
    this.sel = null;            // selected view id
    this.tool = null;           // null | 'projected' | 'base'
    this.toolState = null;
    this.vb = null;             // svg viewBox [x, y, w, h] (svg coords: y down)
    this._seq = 0;
  }

  get project() { return this.app.project; }
  drawings() { return Array.isArray(this.project.drawings) ? this.project.drawings : []; }
  drawing() { return this.cur && this.drawings().find((d) => d.id === this.cur.did) || null; }
  sheet() { const d = this.drawing(); return d && ((d.sheets || []).find((s) => s.id === this.cur.sid) || (d.sheets || [])[0]) || null; }
  views() { const s = this.sheet(); return (s && s.views) || []; }
  view(id) { return this.views().find((v) => v.id === id) || null; }

  // ---------------------------------------------------------------- enter / leave
  enter(did) {
    if (!this.active) {
      this.active = true;
      const host = document.createElement('div'); host.id = 'drawing-host';
      host.innerHTML = `<svg id="dw-svg" xmlns="${NS}"></svg><div id="dw-empty" class="hidden"></div><div id="dw-status" class="hidden"></div>`;
      document.querySelector('#viewport').appendChild(host);
      this.host = host; this.svg = host.querySelector('#dw-svg');
      this._bind();
      this._ro = new ResizeObserver(() => this._applyVB()); this._ro.observe(host);
    }
    const ds = this.drawings();
    const want = did || (this.cur && ds.some((d) => d.id === this.cur.did) ? this.cur.did : ds[0] && ds[0].id);
    if (want) this.open(want); else { this.cur = null; this.render(); }
  }

  exit() {
    if (!this.active) return;
    this.active = false; this.tool = null; this.toolState = null;
    if (this._ro) this._ro.disconnect();
    if (this.host) this.host.remove();
    this.host = this.svg = null;
    this.app.setHint('');
  }

  open(did, sid) {
    const d = this.drawings().find((x) => x.id === did);
    if (!d) return;
    const changed = !this.cur || this.cur.did !== did;
    this.cur = { did, sid: sid || ((d.sheets || [])[0] || {}).id };
    if (changed) { this.res = {}; this.sel = null; this.vb = null; this.ann = null; this.annSel = null; }
    this.app.renderBrowser();
    this.refresh();
  }

  // the model was rebuilt (parameter change, undo, reload from disk): ask for every view again (unchanged ones are
  // cache hits on the server)
  onPayload() { if (!this.active) return; clearTimeout(this._pt); this._pt = setTimeout(() => this.refresh(), 60); }

  async refresh(viewIds) {
    if (!this.active) return;
    const s = this.sheet();
    if (!s) { this.render(); return; }
    this.refreshFrame();
    const ids = viewIds || s.views.map((v) => v.id);
    if (ids.length) await this.requestViews(ids); else this.requestAnnots();
  }

  async refreshFrame() {
    const seq = ++this._seq;
    try {
      const f = await api.post('/api/drawing/sheet', { project: this.project, drawing: this.cur.did, sheet: this.cur.sid });
      if (seq !== this._seq || !this.active) return;
      this.frame = f;
    } catch (e) { this.app.toast('Sheet failed: ' + e.message, 'err'); }
    this.render();
  }

  async requestViews(ids) {
    const cur = { ...this.cur };
    const tok = {};
    for (const id of ids) { this.busy.add(id); this._tok = this._tok || {}; this._tok[id] = tok; }
    this.render();
    this._status();
    try {
      const r = await api.post('/api/drawing/view', { project: this.project, drawing: cur.did, sheet: cur.sid, views: ids });
      if (!this.active || !this.cur || this.cur.did !== cur.did) return;
      for (const id of ids) {
        if (this._tok[id] !== tok) continue;   // a newer request for this view is on its way
        this.busy.delete(id);
        if (r.views[id]) this.res[id] = r.views[id];
      }
    } catch (e) {
      for (const id of ids) if (this._tok[id] === tok) this.busy.delete(id);
      this.app.toast('Drawing view failed: ' + e.message, 'err');
    }
    this.render();
    this._status();
    if (!this.busy.size) this.requestAnnots();   // 6B: annotations follow the views
  }

  _status() {
    const el = this.host && this.host.querySelector('#dw-status'); if (!el) return;
    const approx = Object.entries(this.res).filter(([id, r]) => r.approx && this.view(id)).length;
    const errs = Object.entries(this.res).filter(([id, r]) => r.error && this.view(id));
    const t = this.busy.size ? `Computing ${this.busy.size} view${this.busy.size > 1 ? 's' : ''}…` : errs.length ? `View ${errs[0][0]}: ${errs[0][1].error}` : approx ? `${approx} view${approx > 1 ? 's' : ''} approximate (exact projection took too long)` : '';
    el.textContent = t; el.classList.toggle('busy', !!this.busy.size); el.classList.toggle('hidden', !t); el.classList.toggle('err', !!errs.length && !this.busy.size);
  }

  // ---------------------------------------------------------------- edits (one undo step each, never a rebuild)
  edit(fn, viewIds) {
    this.app.pushUndo();
    fn();
    this.app.scheduleSave();
    this.app.renderBrowser();
    if (viewIds === 'frame') this.refreshFrame();
    else if (viewIds === 'annots') { this.render(); this.requestAnnots(); }
    else if (viewIds) { this.refreshFrame(); this.requestViews(viewIds); }
    else this.render();
  }

  descendants(id) {
    const out = []; const walk = (p) => { for (const v of this.views()) if (v.parent === p && !out.includes(v.id)) { out.push(v.id); walk(v.id); } };
    walk(id); return out;
  }

  // sheet position of a view's reference point, aligned projected views follow their parent (as cad/drawing/model.at_of)
  atOf(v, depth = 0) {
    const at = (v.at || [100, 100]).slice(0, 2).map(Number);
    if (isAligned(v) && depth < 20) {
      const p = this.view(v.parent);
      if (p) { const pa = this.atOf(p, depth + 1); if (v.side === 'left' || v.side === 'right') at[1] = pa[1]; else at[0] = pa[0]; }
    }
    return at;
  }

  nextViewId() { const used = new Set(this.views().map((v) => v.id)); let k = 1; while (used.has('v' + k)) k++; return 'v' + k; }

  deleteView(id) {
    const v = this.view(id); if (!v) return;
    const gone = [id, ...this.descendants(id)];
    this.edit(() => { const s = this.sheet(); s.views = s.views.filter((x) => !gone.includes(x.id)); for (const g of gone) delete this.res[g]; this.sel = null; if (s.annotations) s.annotations = s.annotations.filter((a) => !gone.includes(a.view)); }, 'frame');
    this.requestAnnots();
    if (gone.length > 1) this.app.toast(`Deleted ${gone.length} views (with the views projected from it)`);
  }

  setViewScale(id, sc) {
    this.edit(() => { this.view(id).scale = sc; }, [id, ...this.descendants(id)]);
  }

  setStyle(id, key, val) {
    this.edit(() => { const v = this.view(id); v.style = { ...(v.style || {}), [key]: val }; }, [id, ...this.descendants(id)]);
  }

  // ---------------------------------------------------------------- commands
  run(name) {
    const app = this.app;
    if (name === 'drawing_new' || name === 'drawing_create') { this.openNew(); return; }
    if (name === 'drawing_quick') { this.quickDrawing(); return; }   // 6D (sheets.js)
    if (!this.active) app.setTab('drawing');
    if (!this.sheet()) { app.toast('Create a drawing first (New Drawing)'); return; }
    if (name === 'drawing_props') this.openSheetSetup();
    else if (name === 'drawing_base') this.openBaseView();
    else if (name === 'drawing_projected') this.startProjected();
    else if (name === 'drawing_section') this.startSection();
    else if (name === 'drawing_detail') this.startDetail();
    else if (name === 'drawing_fit') this.fit();
    else if (this.runAnnot(name)) { /* 6B annotation tools (dims.js) */ }
    else if (this.runSheets(name)) { /* 6D sheets, print (sheets.js) */ }
    else if (name.startsWith('drawing_') && ['pdf', 'dxf', 'svg', 'png'].includes(name.slice(8))) this.exportAs(name.slice(8));
    app.refreshToolbar();
  }

  setTool(t, state) {
    this.tool = t; this.toolState = state || null;
    this.app.setHint(t === 'projected' ? (state && state.parent ? 'Move the mouse to a side of the view and click to place a projected view (Esc: done)' : 'Click the view to project from') : t === 'base' ? 'Click on the sheet to place the base view (Esc: cancel)' : (this._hint6a(t, state) || this.annotHint(t)));
    if (!this.isAnnTool()) { this.annPv = null; this._hover = null; }
    this.app.refreshToolbar();
    this.render();
  }

  startProjected() {
    const base = this.sel && this.view(this.sel) ? this.sel : null;
    this.setTool('projected', { parent: base });
  }

  // ---------------------------------------------------------------- section / detail tools (6A)
  _hint6a(t, st) {
    if (t === 'section') {
      if (!st || !st.parent) return 'Section View: click the view to cut (front, top or side view)';
      if (st.phase === 'line') return st.pts.length ? 'Click the end of the cutting line (Shift+click adds a bend, Enter finishes; Esc cancels)' : 'Click the start of the cutting line (snaps to hole centres, centre lines, corners)';
      return 'Move the mouse along the viewing direction and click to place the section (Esc cancels)';
    }
    if (t === 'detail') {
      if (!st || st.phase === 'centre') return 'Detail View: click the centre of the area on a view';
      if (st.phase === 'radius') return 'Drag or click to set the radius of the detail circle (Esc cancels)';
      return 'Move the mouse and click to place the enlarged detail view (Esc cancels)';
    }
    return '';
  }

  _okParent(id, kind) {
    const v = this.view(id); if (!v) return false;
    if (kind === 'section') return isOrtho(v);
    return v.kind !== 'detail';
  }

  startSection() {
    const id = this.sel && this._okParent(this.sel, 'section') ? this.sel : null;
    this.setTool('section', { parent: id, pts: [], sheet: [], phase: 'line' });
  }

  startDetail() {
    const id = this.sel && this._okParent(this.sel, 'detail') ? this.sel : null;
    this.setTool('detail', { parent: id, phase: 'centre' });
  }

  // model plane (u, v of the parent's view) <-> sheet mm, from the parent's last result
  _frame(id) { const r = this.res[id]; return r && r.c2 && r.at ? { at: r.at, s: r.scale, c2: r.c2 } : null; }
  toSheetPt(id, m) { const f = this._frame(id); return [f.at[0] + (m[0] - f.c2[0]) * f.s, f.at[1] + (m[1] - f.c2[1]) * f.s]; }
  toModel(id, p) { const f = this._frame(id); return [f.c2[0] + (p[0] - f.at[0]) / f.s, f.c2[1] + (p[1] - f.at[1]) / f.s]; }

  nextLabel() {
    const used = new Set(this.views().filter((v) => (v.kind === 'section' || v.kind === 'detail') && v.label).map((v) => v.label));
    return LETTERS.split('').find((c) => !used.has(c)) || 'Z';
  }

  // snap a sheet point on view `id`: hole / arc centres, line ends and mid points, centre lines (x / y of a centre or of the
  // view's reference point), horizontal / vertical to `ref`
  snapIn(id, p, ref) {
    const r = this.res[id]; const tol = 8 / this.pxPerMm();
    let best = null, bd = tol; const xs = [], ys = [];
    const f = this._frame(id);
    if (f) { xs.push(f.at[0]); ys.push(f.at[1]); }
    for (const k of ['visible', 'hidden']) for (const ln of (r && r[k]) || []) {
      const g = ln.g;
      if (g && (g.t === 'circle' || g.t === 'arc')) {
        const d = Math.hypot(g.c[0] - p[0], g.c[1] - p[1]); if (d < bd) { bd = d; best = { p: g.c.slice(), kind: 'centre' }; }
        xs.push(g.c[0]); ys.push(g.c[1]);
      } else {
        const a = ln.p[0], b = ln.p[ln.p.length - 1];
        for (const q of [a, b, [(a[0] + b[0]) / 2, (a[1] + b[1]) / 2]]) { const d = Math.hypot(q[0] - p[0], q[1] - p[1]); if (d < bd * 0.8) { bd = d * 1.25; best = { p: q.slice(), kind: q === a || q === b ? 'end' : 'mid' }; } }
      }
    }
    if (best) return best;
    const q = p.slice(); let kind = '';
    const near = (arr, v) => { let m = null, d = tol * 0.7; for (const a of arr) if (Math.abs(a - v) < d) { d = Math.abs(a - v); m = a; } return m; };
    const nx = near(xs, p[0]), ny = near(ys, p[1]);
    if (nx !== null) { q[0] = nx; kind = 'axis'; }
    if (ny !== null) { q[1] = ny; kind = 'axis'; }
    if (ref) {
      if (nx === null && Math.abs(p[0] - ref[0]) < tol * 0.7) { q[0] = ref[0]; kind = 'align'; }
      if (ny === null && Math.abs(p[1] - ref[1]) < tol * 0.7) { q[1] = ref[1]; kind = 'align'; }
    }
    return { p: q, kind };
  }

  sectionClick(p, e) {
    const st = this.toolState;
    if (!st.parent) {
      const id = this.hitView(p);
      if (id && this._okParent(id, 'section')) { this.sel = id; this.setTool('section', { parent: id, pts: [], sheet: [], phase: 'line' }); }
      else if (id) this.app.toast('A section line needs a front, top or side view (not an isometric, section or detail view)');
      return;
    }
    if (st.phase === 'line') {
      const last = st.sheet[st.sheet.length - 1];
      const q = this.snapIn(st.parent, p, last).p;
      if (last && Math.hypot(q[0] - last[0], q[1] - last[1]) < 0.5) return;
      if (!this._frame(st.parent)) { this.app.toast('The view is still being computed'); return; }
      st.sheet.push(q); st.pts.push(this.toModel(st.parent, q));
      if (st.pts.length >= 2 && !e.shiftKey) st.phase = 'place';
      this.setTool('section', st);
      return;
    }
    this.placeSection(p);
  }

  // ---- draggable cutting lines (8D): handles on the parent view for the selected section (or the selected parent's sections)
  _slSections() {
    if (!this.sel || this.tool) return [];
    return this.views().filter((v) => v.kind === 'section' && Array.isArray(v.line) && v.line.length >= 2 && (v.id === this.sel || v.parent === this.sel) && this._frame(v.parent));
  }

  sectionHandlesSvg(Y) {
    const secs = this._slSections(); if (!secs.length) return '';
    const g = this._sldrag;
    let h = '<g id="dw-slh">';
    for (const v of secs) {
      const pts = g && g.id === v.id ? g.pts : v.line.map((m) => this.toSheetPt(v.parent, m));
      const poly = pts.map((a) => `${a[0]},${Y(a[1])}`).join(' ');
      h += `<polyline class="dw-slseg" data-slseg="${esc(v.id)}" points="${poly}"><title>Drag to move the cutting line</title></polyline>`;
      pts.forEach((a, k) => { h += `<rect class="dw-slpt" data-slpt="${k}" data-slid="${esc(v.id)}" x="${a[0] - 1.1}" y="${Y(a[1]) - 1.1}" width="2.2" height="2.2"><title>Drag to move this end of the cutting line</title></rect>`; });
    }
    return h + '</g>';
  }

  _slDown(e, p) {
    const t = e.target && e.target.closest ? e.target.closest('[data-slpt],[data-slseg]') : null; if (!t) return false;
    const id = t.dataset.slid || t.dataset.slseg, v = this.view(id); if (!v) return false;
    const pts0 = v.line.map((m) => this.toSheetPt(v.parent, m));
    this._sldrag = { id, k: t.dataset.slpt !== undefined ? +t.dataset.slpt : -1, p0: p, pts0, pts: pts0, moved: false };
    this.svg.setPointerCapture(e.pointerId);
    return true;
  }

  _slMove(p) {
    const g = this._sldrag; if (!g) return false;
    const v = this.view(g.id); if (!v) return true;
    const d = [p[0] - g.p0[0], p[1] - g.p0[1]];
    if (!g.moved && Math.hypot(d[0], d[1]) * this.pxPerMm() < 3) return true;
    g.moved = true;
    if (g.k >= 0) {
      const ref = g.pts0[g.k === 0 ? 1 : g.k - 1];
      g.pts = g.pts0.map((a, i) => (i === g.k ? this.snapIn(v.parent, p, ref).p : a));
    } else g.pts = g.pts0.map((a) => [a[0] + d[0], a[1] + d[1]]);
    this.render();
    return true;
  }

  _slUp() {
    const g = this._sldrag; if (!g) return false;
    this._sldrag = null;
    const v = this.view(g.id);
    if (!g.moved || !v) { this.render(); return true; }
    const line = g.pts.map((q) => { const m = this.toModel(v.parent, q); return [+m[0].toFixed(3), +m[1].toFixed(3)]; });
    if (Math.hypot(line[1][0] - line[0][0], line[1][1] - line[0][1]) < 0.5) { this.app.toast('The cutting line is too short'); this.render(); return true; }
    this.edit(() => { v.line = line; }, [v.id, ...this.descendants(v.id)]);
    return true;
  }

  _sectionAxis(st) {
    const a = st.sheet[0], b = st.sheet[1]; const L = Math.hypot(b[0] - a[0], b[1] - a[1]) || 1;
    const d = [(b[0] - a[0]) / L, (b[1] - a[1]) / L];
    return { A: a, w: [-d[1], d[0]] };
  }

  placeSection(p) {
    const st = this.toolState; const { A, w } = this._sectionAxis(st);
    const t = (p[0] - A[0]) * w[0] + (p[1] - A[1]) * w[1];
    const third = (this.drawing() || {}).projection === 'third';
    const flip = third ? t >= 0 : t < 0;   // the section sits on the side of the arrows (first angle) / opposite (third angle)
    const at = [A[0] + t * w[0], A[1] + t * w[1]];
    const id = this.nextViewId();
    const v = { id, kind: 'section', parent: st.parent, line: st.pts.map((q) => [+q[0].toFixed(3), +q[1].toFixed(3)]), label: this.nextLabel(), at: [+at[0].toFixed(2), +at[1].toFixed(2)] };
    if (flip) v.flip = true;
    this.edit(() => { this.sheet().views.push(v); this.sel = id; }, [id]);
    this.setTool(null);
  }

  detailDown(p, e) {
    const st = this.toolState;
    if (st.phase === 'centre') {
      const id = this.hitView(p);
      if (!id) return;
      if (!this._okParent(id, 'detail')) { this.app.toast('A detail view cannot be taken from a detail view'); return; }
      if (!this._frame(id)) { this.app.toast('The view is still being computed'); return; }
      this.sel = id;
      this.setTool('detail', { parent: id, phase: 'radius', c: this.snapIn(id, p, null).p, down: { x: e.clientX, y: e.clientY } });
      return;
    }
    if (st.phase === 'radius') { this.setDetailRadius(p); return; }
    this.placeDetail(p);
  }

  setDetailRadius(p) {
    const st = this.toolState; const r = Math.hypot(p[0] - st.c[0], p[1] - st.c[1]);
    if (r < 1) return;
    this.setTool('detail', { ...st, phase: 'place', r, down: null, cursor: p });
  }

  placeDetail(p) {
    const st = this.toolState; const f = this._frame(st.parent);
    const parent = this.view(st.parent);
    const target = f.s * 2;
    const std = SCALES.map(parseScale).filter((x) => x >= target - 1e-9).sort((a, b) => a - b)[0] || target;
    const scale = SCALES.find((x) => Math.abs(parseScale(x) - std) < 1e-9) || '2:1';
    const c = this.toModel(st.parent, st.c);
    const id = this.nextViewId();
    const v = { id, kind: 'detail', parent: st.parent, circle: { c: [+c[0].toFixed(3), +c[1].toFixed(3)], r: +(st.r / f.s).toFixed(3) }, label: this.nextLabel(), scale, at: [+p[0].toFixed(2), +p[1].toFixed(2)] };
    void parent;
    this.edit(() => { this.sheet().views.push(v); this.sel = id; }, [id]);
    this.setTool(null);
  }

  flipSection(id) {
    const v = this.view(id), r = this.res[id];
    this.edit(() => {
      v.flip = !v.flip;
      if (r && r.plan && r.at) v.at = [+(2 * r.plan.origin[0] - r.at[0]).toFixed(2), +(2 * r.plan.origin[1] - r.at[1]).toFixed(2)];   // to the other side of the line
    }, [id]);
  }

  setLabel(id) {
    const v = this.view(id); const cur = (this.res[id] && this.res[id].label) || v.label || '';
    const val = prompt('View label (letter)', cur);
    if (val === null || !val.trim()) return;
    this.edit(() => { v.label = val.trim().toUpperCase(); }, [id]);
  }

  setHatch(id) {
    const v = this.view(id); const h = (this.res[id] && this.res[id].hatch && this.res[id].hatch[0]) || {};
    const val = prompt('Hatch angle in degrees (empty = automatic)', (v.hatch && v.hatch.angle) ?? h.angle ?? 45);
    if (val === null) return;
    this.edit(() => { if (val.trim() === '') delete v.hatch; else v.hatch = { ...(v.hatch || {}), angle: parseFloat(val) }; }, [id]);
  }

  openNew() {
    const app = this.app;
    const body = document.createElement('div');
    const n = this.drawings().length + 1;
    body.innerHTML = `
      <div class="field"><label>Name</label><input type="text" id="dn-name" value="${esc((app.project.name || 'Part') + (n > 1 ? ' ' + n : ''))}"></div>
      <div class="field"><label>Sheet size</label><select id="dn-size">${SIZES.map((s) => `<option${s === 'A3' ? ' selected' : ''}>${s}</option>`).join('')}</select></div>
      <div class="field"><label>Orientation</label><select id="dn-or"><option value="landscape">Landscape</option><option value="portrait">Portrait</option></select></div>
      <div class="field"><label>Projection</label><select id="dn-proj"><option value="first">First angle (ISO)</option><option value="third">Third angle (US)</option></select></div>
      <div class="field"><label>First view</label><select id="dn-view">${[['front', 'Front'], ['top', 'Top'], ['right', 'Right'], ['iso', 'Isometric']].map(([k, l]) => `<option value="${k}">${l}</option>`).join('')}</select></div>
      <div class="dlg-note" style="margin-top:8px">The scale is picked to fit the view and its projected views on the sheet. Add projected views with <b>Projected View</b>: click the view, move the mouse to a side, click.</div>`;
    app.modal('New Drawing', body, [['Cancel', () => true], ['Create', async () => {
      const q = (s) => body.querySelector(s).value;
      try {
        const r = await api.post('/api/drawing/new', { project: app.project, size: q('#dn-size'), orientation: q('#dn-or'), view: q('#dn-view'), projection: q('#dn-proj'), name: q('#dn-name') });
        const d = r.drawing;
        const used = new Set(this.drawings().map((x) => x.id)); let k = 1; while (used.has('d' + k)) k++; d.id = 'd' + k;
        app.pushUndo();
        app.project.drawings = [...this.drawings(), d];
        app.scheduleSave();
        this.cur = null;
        if (app.tab !== 'drawing') app.setTab('drawing');
        this.open(d.id);
        app.renderBrowser();
      } catch (e) { app.toast('New drawing failed: ' + e.message, 'err'); return false; }
      return true;
    }, 'primary']]);
  }

  openBaseView() {
    const app = this.app;
    const body = document.createElement('div');
    const sc = this.res && Object.values(this.res)[0] ? Object.values(this.res)[0].scaleText : '1:1';
    body.innerHTML = `
      <div class="field"><label>Direction</label><select id="db-dir">${DIRS.map(([k, l]) => `<option value="${k}">${l}</option>`).join('')}</select></div>
      <div class="field"><label>Scale</label><select id="db-scale">${SCALES.map((s) => `<option${s === sc ? ' selected' : ''}>${s}</option>`).join('')}</select></div>`;
    app.modal('Base View', body, [['Cancel', () => true], ['Place', () => {
      this.setTool('base', { dir: body.querySelector('#db-dir').value, scale: body.querySelector('#db-scale').value });
      return true;
    }, 'primary']]);
  }

  openSheetSetup() {
    const app = this.app, d = this.drawing(), s = this.sheet();
    const f = this.frame || { fields: [] };
    const body = document.createElement('div'); body.className = 'dw-setup';
    body.innerHTML = `
      <div class="field"><label>Drawing name</label><input type="text" data-k="name" value="${esc(d.name || '')}"></div>
      <div class="field"><label>Sheet size</label><select data-k="size">${SIZES.map((x) => `<option${x === s.size ? ' selected' : ''}>${x}</option>`).join('')}</select></div>
      <div class="field"><label>Orientation</label><select data-k="orientation"><option value="landscape"${s.orientation !== 'portrait' ? ' selected' : ''}>Landscape</option><option value="portrait"${s.orientation === 'portrait' ? ' selected' : ''}>Portrait</option></select></div>
      <div class="field"><label>Projection</label><select data-k="projection"><option value="first"${d.projection !== 'third' ? ' selected' : ''}>First angle (ISO)</option><option value="third"${d.projection === 'third' ? ' selected' : ''}>Third angle (US)</option></select></div>
      <div class="dlg-sub">Title block <span class="muted">(=name, =material, =today, =viewScale fill themselves in)</span></div>
      ${f.fields.map((x) => `<div class="field"><label>${esc(x.label)}</label><input type="text" data-t="${esc(x.key)}" value="${esc(x.value)}"></div>`).join('')}`;
    app.modal('Sheet & Title Block', body, [['Cancel', () => true], ['Save', async () => {
      const v = (k) => body.querySelector(`[data-k="${k}"]`).value;
      const projChanged = v('projection') !== (d.projection || 'first');
      const resized = v('size') !== s.size || v('orientation') !== (s.orientation || 'landscape');
      const sid = s.id;
      app.pushUndo();
      d.name = v('name'); d.projection = v('projection');
      s.title = { ...(s.title || {}) };
      body.querySelectorAll('[data-t]').forEach((i) => { s.title[i.dataset.t] = i.value; });
      this.vb = null;
      try {
        // 6D: a new size / orientation keeps the views in place, those that would leave the frame are moved in
        if (resized) await this.sheetOp('resize', { sheet: sid, size: v('size'), orientation: v('orientation') }, { undo: false });
      } catch (e) { app.toast('Resize failed: ' + e.message, 'err'); }
      app.scheduleSave(); app.renderBrowser();
      if (resized || projChanged) this.refresh(); else this.refreshFrame();
      return true;
    }, 'primary']]);
  }

  editField(key) {
    const s = this.sheet(); const f = (this.frame && this.frame.fields || []).find((x) => x.key === key);
    const val = prompt(`${f ? f.label : key} (title block)`, f ? f.value : '');
    if (val === null) return;
    this.edit(() => { s.title = { ...(s.title || {}), [key]: val }; }, 'frame');
  }

  async exportAs(fmt, sheet) {
    const app = this.app;
    app.status(`Exporting ${fmt.toUpperCase()}…`);
    try {
      const res = await fetch('/api/drawing/export', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ project: app.project, drawing: this.cur.did, sheet: sheet || this.cur.sid, format: fmt }) });
      if (!res.ok) { let m = res.statusText; try { m = (await res.json()).error || m; } catch { /* ignore */ } throw new Error(m); }
      const blob = await res.blob();
      const m = (res.headers.get('Content-Disposition') || '').match(/filename="([^"]+)"/);
      const name = m ? m[1] : 'drawing.' + fmt;
      this.lastExport = { fmt, name, size: blob.size, saved: res.headers.get('X-Saved-Path') };
      const a = document.createElement('a'); a.href = URL.createObjectURL(blob); a.download = name; a.click();
      app.toast(`Exported ${name} (saved to ${this.lastExport.saved})`, 'ok');
      app.status('');
    } catch (e) { app.toast('Export failed: ' + e.message, 'err'); app.status(''); }
  }

  exportMenu(x, y) {
    const multi = ((this.drawing() || {}).sheets || []).length > 1;   // 6D: every sheet = one multi-page PDF / a zip of files
    this.app.popMenu([['PDF (vector, true scale)', () => this.exportAs('pdf')], ['DXF (layers, 1:1 paper size)', () => this.exportAs('dxf')], ['SVG', () => this.exportAs('svg')], ['PNG image', () => this.exportAs('png')],
      ...(multi ? [null, ['PDF of all sheets (one page each)', () => this.exportAs('pdf', 'all')], ['DXF of all sheets (zip)', () => this.exportAs('dxf', 'all')], ['PNG of all sheets (zip)', () => this.exportAs('png', 'all')]] : []),
      null, ['Print this sheet…', () => this.printSheet()], ...(multi ? [['Print all sheets…', () => this.printSheet(true)]] : [])], x, y);
  }

  viewMenu(id, x, y) {
    const v = this.view(id); if (!v) return;
    const st = { hidden: !(v.kind === 'iso' || (v.kind === 'projected' && !ALIGNED.has(v.side))), tangent: false, ...this.inheritedStyle(v) };
    const items = [];
    if (v.kind === 'section') items.push(['Flip viewing direction', () => this.flipSection(id)], ['Hatch angle…', () => this.setHatch(id)]);
    if (v.kind === 'section' || v.kind === 'detail') items.push(['Label…', () => this.setLabel(id)]);
    if (!isAligned(v)) items.push(['Scale…', () => this.scaleDialog(id)]);
    items.push([`Hidden lines: ${st.hidden ? 'on' : 'off'}`, () => this.setStyle(id, 'hidden', !st.hidden)]);
    items.push([`Tangent edges: ${st.tangent ? 'on' : 'off'}`, () => this.setStyle(id, 'tangent', !st.tangent)]);
    if (isOrtho(v)) items.push(['Projected view from here', () => { this.sel = id; this.setTool('projected', { parent: id }); }], ['Section view from here', () => { this.sel = id; this.setTool('section', { parent: id, pts: [], sheet: [], phase: 'line' }); }]);
    if (v.kind !== 'detail') items.push(['Detail view from here', () => { this.sel = id; this.setTool('detail', { parent: id, phase: 'centre' }); }]);
    items.push(['Components…', () => this.componentsDialog(id)]);
    items.push(...this.annotViewItems(id));
    items.push(null, ...this.sheetViewItems(id), null, ['Delete view', () => this.deleteView(id), 'Delete']);   // 6D: move / copy to another sheet
    this.app.popMenu(items, x, y);
  }

  inheritedStyle(v) {
    const chain = []; let x = v, n = 0;
    while (x && n++ < 20) { chain.unshift(x); x = x.parent ? this.view(x.parent) : null; }
    const st = {}; for (const c of chain) Object.assign(st, c.style || {});
    const pict = v.kind === 'iso' || (v.kind === 'projected' && !ALIGNED.has(v.side));
    if (pict && (v.style || {}).hidden === undefined) st.hidden = false;
    return st;
  }

  scaleDialog(id) {
    const v = this.view(id), r = this.res[id];
    const body = document.createElement('div');
    const cur = v.scale || (r && r.scaleText) || '1:1';
    body.innerHTML = `<div class="field"><label>Scale</label><select id="ds-scale">${SCALES.map((s) => `<option${s === cur ? ' selected' : ''}>${s}</option>`).join('')}</select></div>`;
    this.app.modal('View Scale', body, [['Cancel', () => true], ['OK', () => { this.setViewScale(id, body.querySelector('#ds-scale').value); return true; }, 'primary']]);
  }

  // ---------------------------------------------------------------- coordinates
  sheetSize() { return this.frame ? [this.frame.w, this.frame.h] : [420, 297]; }
  // client px -> sheet mm (y up)
  toSheet(e) {
    const r = this.svg.getBoundingClientRect(); const [vx, vy, vw, vh] = this.vb;
    const k = Math.min(r.width / vw, r.height / vh);
    const ox = r.left + (r.width - vw * k) / 2, oy = r.top + (r.height - vh * k) / 2;
    const x = vx + (e.clientX - ox) / k, y = vy + (e.clientY - oy) / k;
    return [x, this.sheetSize()[1] - y];
  }
  pxPerMm() { const r = this.svg.getBoundingClientRect(); return Math.min(r.width / this.vb[2], r.height / this.vb[3]); }

  fit() {
    const [w, h] = this.sheetSize(); const m = Math.max(w, h) * 0.03;
    this.vb = [-m, -m, w + 2 * m, h + 2 * m]; this._applyVB();
  }
  _applyVB() {
    if (!this.svg) return;
    if (!this.vb) { const [w, h] = this.sheetSize(); const m = Math.max(w, h) * 0.03; this.vb = [-m, -m, w + 2 * m, h + 2 * m]; }
    this.svg.setAttribute('viewBox', this.vb.join(' '));
  }
  zoomAt(e, f) {
    const [vx, vy, vw, vh] = this.vb; const p = this.toSheet(e); const H = this.sheetSize()[1];
    const sx = p[0], sy = H - p[1];
    const nw = Math.min(Math.max(vw * f, 10), 6000), k = nw / vw;
    this.vb = [sx - (sx - vx) * k, sy - (sy - vy) * k, vw * k, vh * k]; this._applyVB();
  }
  pan(dxPx, dyPx) { const k = this.pxPerMm(); this.vb[0] -= dxPx / k; this.vb[1] -= dyPx / k; this._applyVB(); }

  // the view under a sheet point (bbox + 2 mm), topmost first
  hitView(p) {
    const vs = [...this.views()].reverse();
    for (const v of vs) {
      const r = this.res[v.id]; const bb = r && r.bbox; if (!bb) continue;
      if (p[0] >= bb[0] - 2 && p[0] <= bb[2] + 2 && p[1] >= bb[1] - 2 && p[1] <= bb[3] + 2) return v.id;
    }
    return null;
  }

  sideFor(parent, p) {
    const a = this.atOf(parent);
    const ang = (Math.atan2(p[1] - a[1], p[0] - a[0]) * 180 / Math.PI + 360) % 360;
    let best = SIDE_ANGLES[0], bd = 1e9;
    for (const s of SIDE_ANGLES) { const d = Math.min(Math.abs(ang - s[1]), 360 - Math.abs(ang - s[1])); if (d < bd) { bd = d; best = s; } }
    return best[0];
  }

  // ---------------------------------------------------------------- pointer / keys
  _bind() {
    const svg = this.svg;
    svg.addEventListener('wheel', (e) => {
      e.preventDefault();
      const dy = e.deltaMode === 1 ? e.deltaY * 16 : e.deltaY;
      if (!e.ctrlKey && navMode(this.app.prefs) === 'trackpad') { this.pan(-e.deltaX, -dy); return; }
      this.zoomAt(e, Math.exp(dy * (e.ctrlKey ? 0.01 : 0.0015)));
    }, { passive: false });
    svg.addEventListener('contextmenu', (e) => {
      e.preventDefault();
      if (this.tool) { this.setTool(null); return; }
      if (this.annotContext(e, this.toSheet(e))) return;
      const id = this.hitView(this.toSheet(e));
      if (id) { this.sel = id; this.render(); this.viewMenu(id, e.clientX, e.clientY); }
    });
    svg.addEventListener('pointerdown', (e) => this._down(e));
    svg.addEventListener('pointermove', (e) => this._move(e));
    svg.addEventListener('pointerup', (e) => this._up(e));
    svg.addEventListener('dblclick', (e) => { const id = this.hitView(this.toSheet(e)); if (!id) this.fit(); });
  }

  _down(e) {
    if (!this.vb) return;
    if (e.button === 1 || (e.button === 0 && e.shiftKey && !this.tool)) { this._pan = { x: e.clientX, y: e.clientY }; this.svg.setPointerCapture(e.pointerId); return; }
    if (e.button !== 0) return;
    const p = this.toSheet(e);
    if (this.tool === 'base') { this.placeBase(p); return; }
    if (this.tool === 'section') { this.sectionClick(p, e); return; }
    if (this.tool === 'detail') { this.detailDown(p, e); return; }
    if (!this.tool && this._slDown(e, p)) return;
    if (this.tool === 'projected') {
      const st = this.toolState || {};
      if (!st.parent) { const id = this.hitView(p); if (id) { this.sel = id; this.setTool('projected', { parent: id }); } return; }
      this.placeProjected(st.parent, p); return;
    }
    if (this.isAnnTool()) { this.annotDown(e, p); return; }
    const fld = e.target.closest && e.target.closest('[data-field]');
    if (fld) { this.editField(fld.dataset.field); return; }
    if (this.annotDown(e, p)) return;
    const id = this.hitView(p);
    this.sel = id; this.render();
    if (id) { this._drag = { id, p0: p, d: [0, 0], moved: false }; this.svg.setPointerCapture(e.pointerId); }
    else { this._pan = { x: e.clientX, y: e.clientY }; this.svg.setPointerCapture(e.pointerId); }
  }

  _move(e) {
    if (this._pan) { this.pan(e.clientX - this._pan.x, e.clientY - this._pan.y); this._pan = { x: e.clientX, y: e.clientY }; return; }
    const p = this.vb ? this.toSheet(e) : null;
    if (this._sldrag && p) { this._slMove(p); return; }
    if (this.annotMove(e, p)) return;
    if (this._drag && p) {
      const g = this._drag, v = this.view(g.id);
      let d = [p[0] - g.p0[0], p[1] - g.p0[1]];
      if (isAligned(v)) d = (v.side === 'left' || v.side === 'right') ? [d[0], 0] : [0, d[1]];
      else if (v.kind === 'section' && this.res[v.id] && this.res[v.id].plan) { const w = this.res[v.id].plan.w; const k = d[0] * w[0] + d[1] * w[1]; d = [k * w[0], k * w[1]]; }   // stays in line with its cutting line
      if (!g.moved && Math.hypot(d[0], d[1]) * this.pxPerMm() < 3) return;
      g.moved = true; g.d = d;
      this._dragShow();
      return;
    }
    if (this.tool === 'projected' && this.toolState && this.toolState.parent && p) { this.toolState.cursor = p; this._ghost(); }
    else if (this.tool === 'base' && p) { this.toolState.cursor = p; this._ghost(); }
    else if ((this.tool === 'section' || this.tool === 'detail') && p && this.toolState) { this.toolState.cursor = p; this._ghost(); }
  }

  _up(e) {
    if (this._pan) { this._pan = null; return; }
    if (this._sldrag) { this._slUp(); return; }
    if (this.annotUp(e)) return;
    const ts = this.toolState;
    if (this.tool === 'detail' && ts && ts.phase === 'radius' && ts.down) {   // press at the centre, drag, release = radius
      const moved = Math.hypot(e.clientX - ts.down.x, e.clientY - ts.down.y); ts.down = null;
      if (moved > 4) this.setDetailRadius(this.toSheet(e));
      return;
    }
    const g = this._drag; this._drag = null;
    if (!g || !g.moved) return;
    const v = this.view(g.id);
    const moving = [g.id, ...this.descendants(g.id).filter((c) => this._followsParentMove(c, g.id))];
    // sections / details projected from a moved view are asked for again (cutting line, circle and alignment follow): cache hits
    const again = this.descendants(g.id).filter((c) => !moving.includes(c) && ['section', 'detail'].includes((this.view(c) || {}).kind));
    this.edit(() => {
      const a = v.kind === 'section' && this.res[g.id] ? this.res[g.id].at : this.atOf(v);
      v.at = [+(a[0] + g.d[0]).toFixed(2), +(a[1] + g.d[1]).toFixed(2)];
      // shift the local results too, so nothing jumps while the server answers
      for (const id of moving) this._shiftRes(id, id === g.id || !isAligned(this.view(id)) ? g.d : this._alignedShift(this.view(id), g.d));
    }, [...moving, ...again]);
  }

  // does view c move when its ancestor `root` is dragged? aligned projected views follow in their aligned coordinate
  _followsParentMove(c, root) {
    let v = this.view(c);
    while (v && v.parent) { if (!isAligned(v)) return false; if (v.parent === root) return true; v = this.view(v.parent); }
    return false;
  }
  _alignedShift(v, d) { return (v.side === 'left' || v.side === 'right') ? [0, d[1]] : [d[0], 0]; }

  _shiftRes(id, d) {
    const r = this.res[id]; if (!r) return;
    const mv = (p) => [p[0] + d[0], p[1] + d[1]];
    for (const k of ['visible', 'hidden', 'tangent', 'thread']) for (const ln of r[k] || []) { ln.p = ln.p.map(mv); if (ln.g && ln.g.c) ln.g.c = mv(ln.g.c); }
    r.bbox = [r.bbox[0] + d[0], r.bbox[1] + d[1], r.bbox[2] + d[0], r.bbox[3] + d[1]];
    r.at = mv(r.at);
    for (const h of r.hatch || []) h.lines = h.lines.map((l) => l.map(mv));
    for (const it of r.extra || []) { if (it.p) it.p = Array.isArray(it.p[0]) ? it.p.map(mv) : mv(it.p); if (it.c) it.c = mv(it.c); }
    if (r.plan) { if (r.plan.origin) r.plan.origin = mv(r.plan.origin); }
    if (r.caption) r.caption.p = mv(r.caption.p);
  }

  _dragShow() {
    const g = this._drag; if (!g) return;
    const moving = [g.id, ...this.descendants(g.id).filter((c) => this._followsParentMove(c, g.id))];
    for (const id of moving) {
      const el = this.svg.querySelector(`g.dview[data-vid="${id}"]`); if (!el) continue;
      const d = id === g.id ? g.d : this._alignedShift(this.view(id), g.d);
      el.setAttribute('transform', `translate(${d[0]} ${-d[1]})`);
      this.svg.querySelectorAll(`g.dann[data-vid="${id}"]`).forEach((a) => a.setAttribute('transform', `translate(${d[0]} ${-d[1]})`));
    }
  }

  placeBase(p) {
    const st = this.toolState || {};
    const id = this.nextViewId();
    this.edit(() => {
      this.sheet().views.push({ id, kind: 'base', source: { bodies: null, components: null }, dir: st.dir || 'front', at: [+p[0].toFixed(2), +p[1].toFixed(2)], scale: st.scale || '1:1', style: { hidden: true, tangent: false, threads: 'cosmetic' } });
      this.sel = id;
    }, [id]);
    this.setTool(null);
  }

  placeProjected(parentId, p) {
    const parent = this.view(parentId); if (!parent) { this.setTool(null); return; }
    const side = this.sideFor(parent, p);
    const id = this.nextViewId();
    const pa = this.atOf(parent);
    const at = ALIGNED.has(side) ? ((side === 'left' || side === 'right') ? [p[0], pa[1]] : [pa[0], p[1]]) : p;
    const v = { id, kind: 'projected', parent: parentId, side, at: [+at[0].toFixed(2), +at[1].toFixed(2)] };
    if (!ALIGNED.has(side)) { const pr = this.res[parentId]; v.scale = (parent.scale || (pr && pr.scaleText) || '1:1'); }
    this.edit(() => { this.sheet().views.push(v); }, [id]);
    this.toolState = { parent: parentId };
    this.render();
  }

  onKey(e) {
    if (this.annotKey(e)) return true;
    if (e.key === 'Escape') {
      if (this.tool) { this.setTool(null); return true; }
      if (this.sel) { this.sel = null; this.render(); return true; }
      return true;
    }
    if (isDeleteKey(e) && this.sel) { this.deleteView(this.sel); return true; }
    const k = e.key.toLowerCase();
    if (k === 'f' && !e.altKey) { this.fit(); return true; }
    if (k === 'p' && !e.altKey) { this.run('drawing_projected'); return true; }
    if (k === 's' && !e.altKey && !e.ctrlKey && !e.metaKey) { this.run('drawing_section'); return true; }
    if (k === 'd' && !e.altKey && !e.ctrlKey && !e.metaKey) { this.run('drawing_detail'); return true; }
    if (e.key === 'Enter' && this.tool === 'section' && this.toolState && this.toolState.phase === 'line' && this.toolState.pts.length >= 2) { this.toolState.phase = 'place'; this.setTool('section', this.toolState); return true; }
    if (k.length === 1 && !e.altKey) return true;   // the solid shortcuts (E, H, F ...) don't apply on a sheet
    return false;
  }

  // ---------------------------------------------------------------- drawing the sheet
  // 8C: any number of render() calls in one frame draw the sheet once; renderNow() draws immediately
  render() {
    if (this._rqF) return;
    this._rqF = requestAnimationFrame(() => { this._rqF = 0; this.renderNow(); });
  }

  renderNow() {
    if (this._rqF) { cancelAnimationFrame(this._rqF); this._rqF = 0; }
    if (!this.active || !this.svg) return;
    const empty = this.host.querySelector('#dw-empty');
    if (!this.sheet()) {
      this.svg.innerHTML = '';
      empty.classList.remove('hidden');
      empty.innerHTML = `<div class="dw-e-title">No drawing yet</div><div class="muted">A drawing is a sheet with views of the model (front, top, side, isometric), exported to PDF or DXF.</div><button class="btn primary" data-a="new">New Drawing</button>`;
      empty.querySelector('[data-a=new]').onclick = () => this.openNew();
      return;
    }
    empty.classList.add('hidden');
    const [W, H] = this.sheetSize();
    if (!this.vb) this.fit(); else this._applyVB();
    const Y = (y) => +(H - y).toFixed(4);
    const out = [`<rect class="dw-paper" x="0" y="0" width="${W}" height="${H}"/>`];
    const geo = (it, cls, w, dash) => {
      const g = it.g, da = dash ? ` stroke-dasharray="${dash}"` : '';
      if (g && g.t === 'circle') return `<circle class="${cls}" cx="${g.c[0]}" cy="${Y(g.c[1])}" r="${g.r}" stroke-width="${w}"${da}/>`;
      if (g && g.t === 'arc') {
        const a0 = g.a0 * Math.PI / 180, a1 = g.a1 * Math.PI / 180, sw = ((g.a1 - g.a0) % 360 + 360) % 360;
        const p0 = [g.c[0] + g.r * Math.cos(a0), g.c[1] + g.r * Math.sin(a0)], p1 = [g.c[0] + g.r * Math.cos(a1), g.c[1] + g.r * Math.sin(a1)];
        return `<path class="${cls}" d="M ${p0[0].toFixed(4)} ${Y(p0[1])} A ${g.r} ${g.r} 0 ${sw > 180 ? 1 : 0} 0 ${p1[0].toFixed(4)} ${Y(p1[1])}" stroke-width="${w}"${da}/>`;
      }
      const pts = it.p.map((p) => `${p[0]},${Y(p[1])}`).join(' ');
      return `<${it.closed ? 'polygon' : 'polyline'} class="${cls}" points="${pts}" stroke-width="${w}"${da}/>`;
    };
    if (this.frame) {
      out.push('<g class="dw-frame">');
      for (const it of this.frame.items) {
        if (it.t === 'text') {
          const anchor = it.anchor || 'start';
          out.push(`<text x="${it.p[0]}" y="${Y(it.p[1])}" font-size="${(it.h / 0.716).toFixed(3)}" text-anchor="${anchor}"${it.field ? ` class="dw-field" data-field="${esc(it.field)}"` : ''}>${esc(it.s)}</text>`);
          if (it.field) { const tw = Math.max(20, it.s.length * it.h * 0.7); const x0 = anchor === 'middle' ? it.p[0] - tw / 2 : anchor === 'end' ? it.p[0] - tw : it.p[0]; out.push(`<rect class="dw-fieldhit" data-field="${esc(it.field)}" x="${x0 - 1}" y="${Y(it.p[1] + it.h + 1)}" width="${tw + 2}" height="${it.h + 2.5}"><title>Click to edit</title></rect>`); }
        } else if (it.t === 'circle') out.push(`<circle cx="${it.c[0]}" cy="${Y(it.c[1])}" r="${it.r}" stroke-width="${it.w}"/>`);
        else out.push(geo(it, it.dash === 'center' ? 'dw-center' : '', it.w, it.dash === 'center' ? '8 1 1 1' : null));
      }
      out.push('</g>');
    }
    for (const v of this.views()) {
      const r = this.res[v.id];
      const busy = this.busy.has(v.id);
      const cls = ['dview', v.id === this.sel ? 'sel' : '', busy ? 'busy' : '', r && r.approx ? 'approx' : '', r && r.error ? 'err' : ''].join(' ');
      const tip = r ? `${v.kind === 'base' ? 'Base' : v.kind === 'iso' ? 'Isometric' : v.kind === 'section' ? 'Section' : v.kind === 'detail' ? 'Detail' : 'Projected'} view ${v.id}, ${r.scaleText || ''}${r.approx ? ' (approximate: the exact projection took too long)' : ''}${r.error ? ' - ' + r.error : ''}` : v.id;
      out.push(`<g class="${cls}" data-vid="${esc(v.id)}"><title>${esc(tip)}</title>`);
      if (r && !r.error) {
        for (const h of r.hatch || []) for (const l of h.lines || []) out.push(`<polyline class="l-hatch" points="${l.map((q) => `${q[0]},${Y(q[1])}`).join(' ')}" stroke-width="0.18"/>`);
        for (const k of ['thread', 'tangent', 'hidden', 'visible']) {
          const st = LINE[k];
          for (const ln of r[k] || []) out.push(geo(ln, 'l-' + k, st.w, st.dash));
        }
        for (const it of r.extra || []) {   // 6A: cutting line, arrows, letters, detail circles (same render items as the sheet frame)
          if (it.t === 'text') out.push(`<text x="${it.p[0]}" y="${Y(it.p[1])}" font-size="${(it.h / 0.716).toFixed(3)}" text-anchor="${it.anchor || 'start'}">${esc(it.s)}</text>`);
          else if (it.t === 'circle') out.push(`<circle cx="${it.c[0]}" cy="${Y(it.c[1])}" r="${it.r}" stroke-width="${it.w}"/>`);
          else out.push(geo(it, it.fill ? 'dw-fill' : it.dash === 'center' ? 'dw-center' : '', it.w, it.dash === 'center' ? '8 1 1 1' : null));
        }
        if (r.caption) out.push(`<text x="${r.caption.p[0]}" y="${Y(r.caption.p[1])}" font-size="${(r.caption.h / 0.716).toFixed(3)}" text-anchor="middle">${esc(r.caption.s)}</text>`);
      }
      const bb = r && r.bbox ? r.bbox : (() => { const a = this.atOf(v); return [a[0] - 25, a[1] - 18, a[0] + 25, a[1] + 18]; })();
      out.push(`<rect class="dw-vbox" x="${bb[0] - 2}" y="${Y(bb[3] + 2)}" width="${bb[2] - bb[0] + 4}" height="${bb[3] - bb[1] + 4}"/>`);
      if (busy) out.push(`<text class="dw-busy" x="${(bb[0] + bb[2]) / 2}" y="${Y((bb[1] + bb[3]) / 2)}" text-anchor="middle" font-size="4">computing…</text>`);
      if (r && r.error && !busy) out.push(`<text class="dw-err" x="${(bb[0] + bb[2]) / 2}" y="${Y((bb[1] + bb[3]) / 2)}" text-anchor="middle" font-size="3.5">${esc(r.error.slice(0, 80))}</text>`);
      out.push('</g>');
    }
    out.push(this.annotSvg());
    out.push(this.sectionHandlesSvg(Y));
    out.push('<g id="dw-ghost"></g>');
    this.svg.innerHTML = out.join('');
    this._pvDraw(); this._hoverDraw();
    this._ghost();
    this._status();
    this.renderTabs();   // 6D sheet tabs
  }

  _ghost() {
    const g = this.svg && this.svg.querySelector('#dw-ghost'); if (!g) return;
    const H = this.sheetSize()[1]; const Y = (y) => H - y;
    const st = this.toolState;
    if (this.tool === 'projected' && st && st.parent && st.cursor) {
      const parent = this.view(st.parent), pr = this.res[st.parent]; if (!parent || !pr) { g.innerHTML = ''; return; }
      const side = this.sideFor(parent, st.cursor), pa = this.atOf(parent);
      const c = ALIGNED.has(side) ? ((side === 'left' || side === 'right') ? [st.cursor[0], pa[1]] : [pa[0], st.cursor[1]]) : st.cursor;
      const w = pr.bbox[2] - pr.bbox[0], h = pr.bbox[3] - pr.bbox[1];
      const gw = side === 'left' || side === 'right' ? Math.min(w, h) : w, gh = side === 'top' || side === 'bottom' ? Math.min(w, h) : h;
      g.innerHTML = `<line class="dw-gline" x1="${pa[0]}" y1="${Y(pa[1])}" x2="${c[0]}" y2="${Y(c[1])}"/><rect class="dw-ghost" x="${c[0] - gw / 2}" y="${Y(c[1] + gh / 2)}" width="${gw}" height="${gh}"/><text class="dw-glabel" x="${c[0]}" y="${Y(c[1]) + 1.5}" text-anchor="middle" font-size="4">${side}</text>`;
      g.dataset.side = side;
    } else if (this.tool === 'base' && st && st.cursor) {
      const c = st.cursor;
      g.innerHTML = `<rect class="dw-ghost" x="${c[0] - 25}" y="${Y(c[1] + 18)}" width="50" height="36"/><text class="dw-glabel" x="${c[0]}" y="${Y(c[1]) + 1.5}" text-anchor="middle" font-size="4">${esc(st.dir || 'front')}</text>`;
    } else if (this.tool === 'section' && st && st.parent) {
      const f = this._frame(st.parent);
      let h = '';
      const cur = st.cursor;
      const pts = st.sheet.slice();
      if (st.phase === 'line' && cur && f) {
        const sn = this.snapIn(st.parent, cur, pts[pts.length - 1]); const q = sn.p;
        const all = [...pts, q];
        h += `<polyline class="dw-gline" style="stroke-dasharray:3 1.5 1 1.5;stroke-width:.4" points="${all.map((a) => `${a[0]},${Y(a[1])}`).join(' ')}"/>`;
        h += `<rect class="dw-ghost" style="fill:#3d9df3" x="${q[0] - 0.8}" y="${Y(q[1]) - 0.8}" width="1.6" height="1.6"/>`;
        if (sn.kind) h += `<text class="dw-glabel" x="${q[0] + 2.5}" y="${Y(q[1]) - 2.5}" font-size="3">${esc({ centre: 'centre', end: 'end', mid: 'mid', axis: 'centre line', align: 'aligned' }[sn.kind] || '')}</text>`;
      } else if (st.phase === 'place' && st.sheet.length >= 2) {
        const { A, w } = this._sectionAxis(st);
        h += `<polyline class="dw-gline" style="stroke-dasharray:3 1.5 1 1.5;stroke-width:.4" points="${pts.map((a) => `${a[0]},${Y(a[1])}`).join(' ')}"/>`;
        if (cur) {
          const t = (cur[0] - A[0]) * w[0] + (cur[1] - A[1]) * w[1]; const sg = t >= 0 ? 1 : -1;
          const c = [A[0] + t * w[0], A[1] + t * w[1]];
          const L = Math.hypot(pts[1][0] - pts[0][0], pts[1][1] - pts[0][1]);
          const dx = (pts[1][0] - pts[0][0]) / L, dy = (pts[1][1] - pts[0][1]) / L;
          const ctr = [c[0] + dx * L / 2, c[1] + dy * L / 2];
          const hw = Math.abs(dx) * L / 2 + Math.abs(dy) * 16, hh = Math.abs(dy) * L / 2 + Math.abs(dx) * 16;
          h += `<line class="dw-gline" x1="${A[0]}" y1="${Y(A[1])}" x2="${c[0]}" y2="${Y(c[1])}"/>`;
          h += `<rect class="dw-ghost" x="${ctr[0] - hw}" y="${Y(ctr[1] + hh)}" width="${2 * hw}" height="${2 * hh}"/>`;
          const a2 = pts[pts.length - 1], tip = [a2[0] + sg * w[0] * 9, a2[1] + sg * w[1] * 9];
          h += `<line class="dw-gline" style="stroke-width:.6;stroke-dasharray:none" x1="${a2[0]}" y1="${Y(a2[1])}" x2="${tip[0]}" y2="${Y(tip[1])}"/><text class="dw-glabel" x="${ctr[0]}" y="${Y(ctr[1])}" text-anchor="middle" font-size="4">view direction</text>`;
        }
      }
      g.innerHTML = h;
    } else if (this.tool === 'detail' && st && st.parent && st.phase !== 'centre') {
      const f = this._frame(st.parent); let h = '';
      if (st.phase === 'radius' && st.cursor) {
        const r = Math.hypot(st.cursor[0] - st.c[0], st.cursor[1] - st.c[1]);
        h += `<circle class="dw-ghost" cx="${st.c[0]}" cy="${Y(st.c[1])}" r="${r}"/><line class="dw-gline" x1="${st.c[0]}" y1="${Y(st.c[1])}" x2="${st.cursor[0]}" y2="${Y(st.cursor[1])}"/>`;
      } else if (st.phase === 'place' && st.cursor && f) {
        const std = Math.max(f.s * 2, 1e-6);
        h += `<circle class="dw-ghost" cx="${st.c[0]}" cy="${Y(st.c[1])}" r="${st.r}"/><circle class="dw-ghost" cx="${st.cursor[0]}" cy="${Y(st.cursor[1])}" r="${st.r * std / f.s}"/><line class="dw-gline" x1="${st.c[0]}" y1="${Y(st.c[1])}" x2="${st.cursor[0]}" y2="${Y(st.cursor[1])}"/>`;
      }
      g.innerHTML = h;
    } else g.innerHTML = '';
  }

  // ---------------------------------------------------------------- browser folder (main.js renderBrowser)
  browserRows(node) {
    const app = this.app;
    return this.drawings().map((d) => {
      const on = this.active && this.cur && this.cur.did === d.id;
      const nv = (d.sheets || []).reduce((n, s) => n + (s.views || []).length, 0);
      const row = node(`<span class="tw"></span><span class="ticon dw">${DRAWING_ICON}</span><span class="name">${esc(d.name || d.id)}</span><span class="tcount" title="views">${nv}</span>`, on ? 'selected' : '');
      row.dataset.drawing = d.id;
      row.onclick = () => { if (app.tab !== 'drawing') app.setTab('drawing'); this.open(d.id); };
      row.oncontextmenu = (e) => { e.preventDefault(); this.drawingMenu(d, e.clientX, e.clientY); };
      return row;
    });
  }

  drawingMenu(d, x, y) {
    const app = this.app;
    app.popMenu([
      ['Open', () => { if (app.tab !== 'drawing') app.setTab('drawing'); this.open(d.id); }],
      ['Rename…', () => { const n = prompt('Drawing name', d.name || d.id); if (n) this.editDrawing(() => { d.name = n; }); }],
      ['Export PDF', () => { if (app.tab !== 'drawing') app.setTab('drawing'); this.open(d.id); this.exportAs('pdf', (d.sheets || []).length > 1 ? 'all' : undefined); }],
      null,
      ['Delete drawing', () => this.editDrawing(() => { app.project.drawings = this.drawings().filter((x) => x !== d); if (!app.project.drawings.length) delete app.project.drawings; if (this.cur && this.cur.did === d.id) { this.cur = null; this.res = {}; } })],
    ], x, y);
  }

  editDrawing(fn) {
    this.app.pushUndo(); fn(); this.app.scheduleSave(); this.app.renderBrowser();
    if (this.active) { if (this.cur && this.drawing()) this.refreshFrame(); else this.enter(); }
  }

  folderMenu(x, y) { this.app.popMenu([['Quick Drawing', () => this.quickDrawing()], ['New Drawing…', () => this.openNew()]], x, y); }

  // undo / redo touched only drawings: redraw from the restored data (no rebuild)
  afterHistory() {
    if (!this.active) return;
    if (!this.drawing()) { this.cur = null; this.enter(); return; }
    if (!(this.drawing().sheets || []).some((x) => x.id === this.cur.sid)) { this.cur.sid = ((this.drawing().sheets || [])[0] || {}).id; this.res = {}; this.ann = null; }   // 6D: the open sheet was undone away
    this.refresh();
  }
}

installAsm(DrawingMode);   // 6C parts list / balloons (asm.js)
installDims(DrawingMode);   // 6B dimensions / annotations (dims.js)
installSheets(DrawingMode);   // 6D quick drawing, sheets, print (sheets.js)

export const DRAWING_ICON = '<svg class="ui-ic" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.4" stroke-linecap="round" stroke-linejoin="round"><rect x="1.5" y="2.5" width="13" height="11" rx=".5"/><path d="M9 13.5v-3h5.5M4 5h4v4H4z"/></svg>';
