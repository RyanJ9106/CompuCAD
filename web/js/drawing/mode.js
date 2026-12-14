// DRAWING tab (Stage 6.0): 2D drawing sheets of the model, drawn as SVG over the 3D viewport (the 3D view is left as it
// is and comes back unchanged when the tab is left). Data: project.drawings (cad/drawing/model.py documents the format);
// the server projects the views (POST /api/drawing/view, hidden-line removal, cached) and draws the frame and title
// block (/api/drawing/sheet); this file only places them on the page, so the PDF / DXF / SVG / PNG export
// (/api/drawing/export) matches the screen. Editing a drawing never rebuilds the model: changes are saved, one undo
// step each, and only the touched views are asked for again (a moved view is a cache hit on the server).
import { api } from '../api.js';
import { navMode, isDeleteKey } from '../platform.js';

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
    if (changed) { this.res = {}; this.sel = null; this.vb = null; }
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
    if (ids.length) await this.requestViews(ids);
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
  }

  _status() {
    const el = this.host && this.host.querySelector('#dw-status'); if (!el) return;
    const approx = Object.entries(this.res).filter(([id, r]) => r.approx && this.view(id)).length;
    const errs = Object.entries(this.res).filter(([id, r]) => r.error && this.view(id));
    const t = this.busy.size ? `Computing ${this.busy.size} view${this.busy.size > 1 ? 's' : ''}…` : errs.length ? `View ${errs[0][0]}: ${errs[0][1].error}` : approx ? `${approx} view${approx > 1 ? 's' : ''} approximate (exact projection took too long)` : '';
    el.textContent = t; el.classList.toggle('hidden', !t); el.classList.toggle('err', !!errs.length && !this.busy.size);
  }

  // ---------------------------------------------------------------- edits (one undo step each, never a rebuild)
  edit(fn, viewIds) {
    this.app.pushUndo();
    fn();
    this.app.scheduleSave();
    this.app.renderBrowser();
    if (viewIds === 'frame') this.refreshFrame();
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
    this.edit(() => { const s = this.sheet(); s.views = s.views.filter((x) => !gone.includes(x.id)); for (const g of gone) delete this.res[g]; this.sel = null; }, 'frame');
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
    if (!this.active) app.setTab('drawing');
    if (!this.sheet()) { app.toast('Create a drawing first (New Drawing)'); return; }
    if (name === 'drawing_props') this.openSheetSetup();
    else if (name === 'drawing_base') this.openBaseView();
    else if (name === 'drawing_projected') this.startProjected();
    else if (name === 'drawing_fit') this.fit();
    else if (name.startsWith('drawing_') && ['pdf', 'dxf', 'svg', 'png'].includes(name.slice(8))) this.exportAs(name.slice(8));
    app.refreshToolbar();
  }

  setTool(t, state) {
    this.tool = t; this.toolState = state || null;
    this.app.setHint(t === 'projected' ? (state && state.parent ? 'Move the mouse to a side of the view and click to place a projected view (Esc: done)' : 'Click the view to project from') : t === 'base' ? 'Click on the sheet to place the base view (Esc: cancel)' : '');
    this.app.refreshToolbar();
    this.render();
  }

  startProjected() {
    const base = this.sel && this.view(this.sel) ? this.sel : null;
    this.setTool('projected', { parent: base });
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
    app.modal('Sheet & Title Block', body, [['Cancel', () => true], ['Save', () => {
      const v = (k) => body.querySelector(`[data-k="${k}"]`).value;
      const projChanged = v('projection') !== (d.projection || 'first');
      this.edit(() => {
        d.name = v('name'); s.size = v('size'); s.orientation = v('orientation'); d.projection = v('projection');
        s.title = { ...(s.title || {}) };
        body.querySelectorAll('[data-t]').forEach((i) => { s.title[i.dataset.t] = i.value; });
        this.vb = null;
      }, projChanged ? s.views.map((x) => x.id) : 'frame');
      return true;
    }, 'primary']]);
  }

  editField(key) {
    const s = this.sheet(); const f = (this.frame && this.frame.fields || []).find((x) => x.key === key);
    const val = prompt(`${f ? f.label : key} (title block)`, f ? f.value : '');
    if (val === null) return;
    this.edit(() => { s.title = { ...(s.title || {}), [key]: val }; }, 'frame');
  }

  async exportAs(fmt) {
    const app = this.app;
    app.status(`Exporting ${fmt.toUpperCase()}…`);
    try {
      const res = await fetch('/api/drawing/export', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ project: app.project, drawing: this.cur.did, sheet: this.cur.sid, format: fmt }) });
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
    this.app.popMenu([['PDF (vector, true scale)', () => this.exportAs('pdf')], ['DXF (layers, 1:1 paper size)', () => this.exportAs('dxf')], ['SVG', () => this.exportAs('svg')], ['PNG image', () => this.exportAs('png')]], x, y);
  }

  viewMenu(id, x, y) {
    const v = this.view(id); if (!v) return;
    const st = { hidden: !(v.kind === 'iso' || (v.kind === 'projected' && !ALIGNED.has(v.side))), tangent: false, ...this.inheritedStyle(v) };
    const items = [];
    if (!isAligned(v)) items.push(['Scale…', () => this.scaleDialog(id)]);
    items.push([`Hidden lines: ${st.hidden ? 'on' : 'off'}`, () => this.setStyle(id, 'hidden', !st.hidden)]);
    items.push([`Tangent edges: ${st.tangent ? 'on' : 'off'}`, () => this.setStyle(id, 'tangent', !st.tangent)]);
    items.push(['Projected view from here', () => { this.sel = id; this.setTool('projected', { parent: id }); }]);
    items.push(null, ['Delete view', () => this.deleteView(id), 'Delete']);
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
    if (this.tool === 'projected') {
      const st = this.toolState || {};
      if (!st.parent) { const id = this.hitView(p); if (id) { this.sel = id; this.setTool('projected', { parent: id }); } return; }
      this.placeProjected(st.parent, p); return;
    }
    const fld = e.target.closest && e.target.closest('[data-field]');
    if (fld) { this.editField(fld.dataset.field); return; }
    const id = this.hitView(p);
    this.sel = id; this.render();
    if (id) { this._drag = { id, p0: p, d: [0, 0], moved: false }; this.svg.setPointerCapture(e.pointerId); }
    else { this._pan = { x: e.clientX, y: e.clientY }; this.svg.setPointerCapture(e.pointerId); }
  }

  _move(e) {
    if (this._pan) { this.pan(e.clientX - this._pan.x, e.clientY - this._pan.y); this._pan = { x: e.clientX, y: e.clientY }; return; }
    const p = this.vb ? this.toSheet(e) : null;
    if (this._drag && p) {
      const g = this._drag, v = this.view(g.id);
      let d = [p[0] - g.p0[0], p[1] - g.p0[1]];
      if (isAligned(v)) d = (v.side === 'left' || v.side === 'right') ? [d[0], 0] : [0, d[1]];
      if (!g.moved && Math.hypot(d[0], d[1]) * this.pxPerMm() < 3) return;
      g.moved = true; g.d = d;
      this._dragShow();
      return;
    }
    if (this.tool === 'projected' && this.toolState && this.toolState.parent && p) { this.toolState.cursor = p; this._ghost(); }
    else if (this.tool === 'base' && p) { this.toolState.cursor = p; this._ghost(); }
  }

  _up(e) {
    if (this._pan) { this._pan = null; return; }
    const g = this._drag; this._drag = null;
    if (!g || !g.moved) return;
    const v = this.view(g.id);
    const moving = [g.id, ...this.descendants(g.id).filter((c) => this._followsParentMove(c, g.id))];
    this.edit(() => {
      const a = this.atOf(v);
      v.at = [+(a[0] + g.d[0]).toFixed(2), +(a[1] + g.d[1]).toFixed(2)];
      // shift the local results too, so nothing jumps while the server answers
      for (const id of moving) this._shiftRes(id, id === g.id || !isAligned(this.view(id)) ? g.d : this._alignedShift(this.view(id), g.d));
    }, moving);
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
    if (r.caption) r.caption.p = mv(r.caption.p);
  }

  _dragShow() {
    const g = this._drag; if (!g) return;
    const moving = [g.id, ...this.descendants(g.id).filter((c) => this._followsParentMove(c, g.id))];
    for (const id of moving) {
      const el = this.svg.querySelector(`g.dview[data-vid="${id}"]`); if (!el) continue;
      const d = id === g.id ? g.d : this._alignedShift(this.view(id), g.d);
      el.setAttribute('transform', `translate(${d[0]} ${-d[1]})`);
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
    if (e.key === 'Escape') {
      if (this.tool) { this.setTool(null); return true; }
      if (this.sel) { this.sel = null; this.render(); return true; }
      return true;
    }
    if (isDeleteKey(e) && this.sel) { this.deleteView(this.sel); return true; }
    const k = e.key.toLowerCase();
    if (k === 'f' && !e.altKey) { this.fit(); return true; }
    if (k === 'p' && !e.altKey) { this.run('drawing_projected'); return true; }
    if (k.length === 1 && !e.altKey) return true;   // the solid shortcuts (E, H, F ...) don't apply on a sheet
    return false;
  }

  // ---------------------------------------------------------------- drawing the sheet
  render() {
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
      const tip = r ? `${v.kind === 'base' ? 'Base' : v.kind === 'iso' ? 'Isometric' : 'Projected'} view ${v.id}, ${r.scaleText || ''}${r.approx ? ' (approximate: the exact projection took too long)' : ''}${r.error ? ' - ' + r.error : ''}` : v.id;
      out.push(`<g class="${cls}" data-vid="${esc(v.id)}"><title>${esc(tip)}</title>`);
      if (r && !r.error) {
        for (const k of ['thread', 'tangent', 'hidden', 'visible']) {
          const st = LINE[k];
          for (const ln of r[k] || []) out.push(geo(ln, 'l-' + k, st.w, st.dash));
        }
        if (r.caption) out.push(`<text x="${r.caption.p[0]}" y="${Y(r.caption.p[1])}" font-size="${(r.caption.h / 0.716).toFixed(3)}" text-anchor="middle">${esc(r.caption.s)}</text>`);
      }
      const bb = r && r.bbox ? r.bbox : (() => { const a = this.atOf(v); return [a[0] - 25, a[1] - 18, a[0] + 25, a[1] + 18]; })();
      out.push(`<rect class="dw-vbox" x="${bb[0] - 2}" y="${Y(bb[3] + 2)}" width="${bb[2] - bb[0] + 4}" height="${bb[3] - bb[1] + 4}"/>`);
      if (busy) out.push(`<text class="dw-busy" x="${(bb[0] + bb[2]) / 2}" y="${Y((bb[1] + bb[3]) / 2)}" text-anchor="middle" font-size="4">computing…</text>`);
      if (r && r.error && !busy) out.push(`<text class="dw-err" x="${(bb[0] + bb[2]) / 2}" y="${Y((bb[1] + bb[3]) / 2)}" text-anchor="middle" font-size="3.5">${esc(r.error.slice(0, 80))}</text>`);
      out.push('</g>');
    }
    out.push('<g id="dw-ghost"></g>');
    this.svg.innerHTML = out.join('');
    this._ghost();
    this._status();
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
      ['Export PDF', () => { if (app.tab !== 'drawing') app.setTab('drawing'); this.open(d.id); this.exportAs('pdf'); }],
      null,
      ['Delete drawing', () => this.editDrawing(() => { app.project.drawings = this.drawings().filter((x) => x !== d); if (!app.project.drawings.length) delete app.project.drawings; if (this.cur && this.cur.did === d.id) { this.cur = null; this.res = {}; } })],
    ], x, y);
  }

  editDrawing(fn) {
    this.app.pushUndo(); fn(); this.app.scheduleSave(); this.app.renderBrowser();
    if (this.active) { if (this.cur && this.drawing()) this.refreshFrame(); else this.enter(); }
  }

  folderMenu(x, y) { this.app.popMenu([['New Drawing…', () => this.openNew()]], x, y); }

  // undo / redo touched only drawings: redraw from the restored data (no rebuild)
  afterHistory() {
    if (!this.active) return;
    if (!this.drawing()) { this.cur = null; this.enter(); return; }
    this.refresh();
  }
}

export const DRAWING_ICON = '<svg class="ui-ic" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.4" stroke-linecap="round" stroke-linejoin="round"><rect x="1.5" y="2.5" width="13" height="11" rx=".5"/><path d="M9 13.5v-3h5.5M4 5h4v4H4z"/></svg>';
