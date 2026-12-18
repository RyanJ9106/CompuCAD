// DRAWING sheets and Quick Drawing (Stage 6D), mixed onto DrawingMode (installSheets).
// Quick Drawing: POST /api/drawing/quick builds a whole drawing (front / right / top + isometric view on the smallest ISO sheet
// that fits at a standard scale, overall dimensions, hole callouts, centre marks, title block: cad/drawing/auto.py); the client
// adds it as one undo step. Sheets: tabs at the bottom of the sheet area (click = switch, double-click = rename, right-click =
// menu, + = add); every edit goes through POST /api/drawing/sheetop (cad/drawing/sheets.py: add / delete / rename / move /
// resize / transfer) which returns the edited drawing, and is one undo step, never a model rebuild. A view moves or is copied
// to another sheet together with its family (the views projected from it and the annotations attached to them).
// Export: current sheet, or every sheet (one multi-page PDF; zip of files for DXF / SVG / PNG). Print opens the PDF (page =
// sheet size, true scale) in a new tab.
import { api } from '../api.js';

const esc = (s) => String(s ?? '').replace(/[&<>"]/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]));

export const SheetsMixin = {
  // ---------------------------------------------------------------- Quick Drawing
  async quickDrawing() {
    const app = this.app;
    const done = app.busy('Building quick drawing…');
    try {
      const r = await api.post('/api/drawing/quick', { project: app.project, projection: 'first' });
      const d = r.drawing;
      const used = new Set(this.drawings().map((x) => x.id)); let k = 1; while (used.has('d' + k)) k++;
      if (used.has(d.id)) d.id = 'd' + k;
      app.pushUndo();
      app.project.drawings = [...this.drawings(), d];
      app.scheduleSave();
      this.cur = null;
      if (app.tab !== 'drawing') app.setTab('drawing');
      this.open(d.id);
      app.renderBrowser();
      const w = (r.report && r.report.warnings) || [];
      app.toast(w.length ? `Quick drawing made (${w[0]})` : `Quick drawing made: ${d.sheets[0].size}, scale ${d.sheets[0].views[0].scale}`, w.length ? '' : 'ok');
    } catch (e) { app.toast('Quick drawing failed: ' + e.message, 'err'); }
    done();
  },

  runSheets(name) {
    if (name === 'drawing_sheet_add') { this.addSheet(); return true; }
    if (name === 'drawing_print') { this.printSheet(); return true; }
    return false;
  },

  // ---------------------------------------------------------------- sheet data edits (server side, one undo step)
  async sheetOp(op, args, opt = {}) {
    const app = this.app;
    const r = await api.post('/api/drawing/sheetop', { project: app.project, drawing: this.cur.did, op, args });
    if (opt.undo !== false) app.pushUndo();
    const i = this.drawings().findIndex((x) => x.id === this.cur.did);
    app.project.drawings = this.drawings().map((x, j) => (j === i ? r.drawing : x));
    app.scheduleSave();
    app.renderBrowser();
    return r.result;
  },

  sheetLabel(s, k) { return s.name || `Sheet ${k + 1}`; },

  switchSheet(sid) {
    const d = this.drawing(); if (!d || !(d.sheets || []).some((s) => s.id === sid)) return;
    if (this.cur.sid === sid) return;
    if (this.tool) this.setTool(null);
    this.cur.sid = sid; this.res = {}; this.sel = null; this.ann = null; this.annSel = null; this.vb = null; this.frame = null;
    this.app.renderBrowser();
    this.render();
    this.refresh();
  },

  async addSheet() {
    const s = this.sheet(); if (!s) return;
    try {
      const r = await this.sheetOp('add', { size: s.size, orientation: s.orientation });
      this.switchSheet(r.sheet);
    } catch (e) { this.app.toast('Add sheet failed: ' + e.message, 'err'); }
  },

  async renameSheet(sid) {
    const d = this.drawing(); const k = d.sheets.findIndex((s) => s.id === sid); if (k < 0) return;
    const n = prompt('Sheet name', this.sheetLabel(d.sheets[k], k));
    if (n === null) return;
    try { await this.sheetOp('rename', { sheet: sid, name: n }); this.renderTabs(true); this.refreshFrame(); } catch (e) { this.app.toast(e.message, 'err'); }
  },

  async deleteSheet(sid) {
    const d = this.drawing(); const s = (d.sheets || []).find((x) => x.id === sid); if (!s) return;
    if ((d.sheets || []).length < 2) { this.app.toast('A drawing needs at least one sheet'); return; }
    if ((s.views || []).length && !confirm(`Delete ${s.name || s.id} and its ${s.views.length} view(s)?`)) return;
    const next = (d.sheets.find((x) => x.id !== sid)).id;
    try {
      await this.sheetOp('delete', { sheet: sid });
      if (this.cur.sid === sid) { this.cur.sid = null; this.switchSheet(next); } else { this.renderTabs(true); this.refreshFrame(); }
    } catch (e) { this.app.toast(e.message, 'err'); }
  },

  async moveSheet(sid, delta) {
    const d = this.drawing(); const k = d.sheets.findIndex((s) => s.id === sid); const j = k + delta;
    if (k < 0 || j < 0 || j >= d.sheets.length) return;
    try { await this.sheetOp('move', { sheet: sid, index: j }); this.renderTabs(true); this.refreshFrame(); } catch (e) { this.app.toast(e.message, 'err'); }
  },

  // resize: views stay put, the ones that would leave the frame are moved in (server side, from their boxes)
  async resizeSheet(size, orientation, opt) {
    return this.sheetOp('resize', { sheet: this.cur.sid, size, orientation }, opt);
  },

  async transferView(vid, to, copy) {
    try {
      const from = this.cur.sid;
      const r = await this.sheetOp('transfer', { sheet: from, to, view: vid, copy: !!copy });
      this.sel = null;
      const d = this.drawing();
      const dest = d.sheets.find((s) => s.id === (to === 'new' ? r.sheet : to));
      this.res = {}; this.ann = null;
      this.renderTabs(true);
      this.refresh();
      this.app.toast(`${copy ? 'Copied' : 'Moved'} ${Object.keys(r.views).length} view${Object.keys(r.views).length > 1 ? 's' : ''} (with the views projected from it) to ${dest ? (dest.name || dest.id) : to}`, 'ok');
    } catch (e) { this.app.toast('Failed: ' + e.message, 'err'); }
  },

  sheetViewItems(id) {
    const d = this.drawing(); const out = [];
    if (!d) return out;
    const others = (d.sheets || []).map((s, k) => [s, k]).filter(([s]) => s.id !== this.cur.sid);
    for (const [s, k] of others) out.push([`Move to ${this.sheetLabel(s, k)}`, () => this.transferView(id, s.id, false)]);
    out.push(['Move to a new sheet', () => this.transferView(id, 'new', false)]);
    for (const [s, k] of others) out.push([`Copy to ${this.sheetLabel(s, k)}`, () => this.transferView(id, s.id, true)]);
    return out;
  },

  // ---------------------------------------------------------------- tabs
  renderTabs(force) {
    if (!this.host) return;
    const d = this.drawing();
    let bar = this.host.querySelector('#dw-tabs');
    if (!bar) { bar = document.createElement('div'); bar.id = 'dw-tabs'; this.host.appendChild(bar); }
    if (!d) { bar.innerHTML = ''; this._tabSig = ''; return; }
    const sig = JSON.stringify([this.cur.sid, (d.sheets || []).map((s) => [s.id, s.name, s.size, s.orientation])]);
    if (!force && sig === this._tabSig) return;
    this._tabSig = sig;
    bar.innerHTML = (d.sheets || []).map((s, k) => `<button class="dw-tab${s.id === this.cur.sid ? ' on' : ''}" data-sid="${esc(s.id)}" title="${esc(s.size)} ${esc(s.orientation || 'landscape')} (double-click: rename, right-click: more)">${esc(this.sheetLabel(s, k))}</button>`).join('')
      + '<button class="dw-tab add" data-add="1" title="Add a sheet">+</button>';
    bar.querySelectorAll('.dw-tab[data-sid]').forEach((b) => {
      const sid = b.dataset.sid;
      b.onclick = () => this.switchSheet(sid);
      b.ondblclick = () => this.renameSheet(sid);
      b.oncontextmenu = (e) => { e.preventDefault(); e.stopPropagation(); this.sheetMenu(sid, e.clientX, e.clientY); };
    });
    bar.querySelector('[data-add]').onclick = () => this.addSheet();
  },

  sheetMenu(sid, x, y) {
    const d = this.drawing(); const k = d.sheets.findIndex((s) => s.id === sid);
    const items = [['Rename…', () => this.renameSheet(sid)]];
    if (sid !== this.cur.sid) items.unshift(['Open', () => this.switchSheet(sid)]);
    items.push(['Sheet & title block…', () => { this.switchSheet(sid); this.openSheetSetup(); }]);
    if (k > 0) items.push(['Move left', () => this.moveSheet(sid, -1)]);
    if (k < d.sheets.length - 1) items.push(['Move right', () => this.moveSheet(sid, 1)]);
    items.push(['Add sheet', () => this.addSheet()], null, ['Delete sheet', () => this.deleteSheet(sid)]);
    this.app.popMenu(items, x, y);
  },

  // ---------------------------------------------------------------- export of every sheet, print
  async fetchExport(fmt, sheet) {
    const res = await fetch('/api/drawing/export', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ project: this.app.project, drawing: this.cur.did, sheet, format: fmt }) });
    if (!res.ok) { let m = res.statusText; try { m = (await res.json()).error || m; } catch { /* ignore */ } throw new Error(m); }
    const blob = await res.blob();
    const m = (res.headers.get('Content-Disposition') || '').match(/filename="([^"]+)"/);
    return { blob, name: m ? m[1] : 'drawing.' + fmt, saved: res.headers.get('X-Saved-Path') };
  },

  // the sheet (or every sheet) as a PDF in a new browser tab: page = sheet size, so printing it at 100 % is true scale
  async printSheet(all) {
    const app = this.app;
    app.status('Preparing the PDF…');
    try {
      const r = await this.fetchExport('pdf', all ? 'all' : this.cur.sid);
      const url = URL.createObjectURL(new Blob([r.blob], { type: 'application/pdf' }));
      this.lastPrint = { url, name: r.name, saved: r.saved, all: !!all };
      const w = window.open(url, '_blank');
      if (!w) { const a = document.createElement('a'); a.href = url; a.target = '_blank'; a.rel = 'noopener'; a.click(); }
      app.toast(`Opened ${r.name} (print it at 100 % for true scale)`, 'ok');
    } catch (e) { app.toast('Print failed: ' + e.message, 'err'); }
    app.status('');
  },
};

export function installSheets(cls) {
  for (const [k, fn] of Object.entries(SheetsMixin)) {
    if (k in cls.prototype) throw new Error(`DrawingMode.${k} defined twice`);
    cls.prototype[k] = fn;
  }
}
