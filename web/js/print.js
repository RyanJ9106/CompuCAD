// PRINT tab: the visible bodies laid out on the printer bed in their print orientation (the model itself is never
// changed). Orientation per body lives in project.print.bodies[id].rot (3x3 row-major, model -> print); printer /
// slicer settings in project.print.printer. Backend: cad/printing.py via /api/print/*. Parts joined by a print-in-place
// joint (`printPose`) come back as one group (same size, `inPlace` group id) unless project.print.inPlace is false.
import * as THREE from 'three';
import { api } from './api.js';
import { AutoSettings } from './print/settings.js';
import { Fins } from './print/fins.js';
import { disposeObject } from './viewer/dispose.js';

const esc = (s) => String(s ?? '').replace(/[&<>"]/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]));
const fmt = (v, d = 1) => (+v).toFixed(d).replace(/\.0+$/, '');
const SEV = { error: 0xe5534b, warning: 0xe6b74a, info: 0x5a96e6 };

export class PrintMode {
  constructor(app) {
    this.app = app;
    this.active = false;
    this.picking = false;      // lay-flat: next face click puts that face on the bed
    this.layout = null;        // last /api/print/layout result
    this.check = null;         // last /api/print/check result (stale = layout changed since)
    this.focus = -1;           // highlighted issue index
    this.info = null;          // /api/print/slicers (slicers, printer presets, fit parameters)
    this._seq = 0;
    this.auto = new AutoSettings(this);   // automatic print settings (print/settings.js)
    this.fins = new Fins(this);           // break-away fins (print/fins.js)
  }

  get project() { return this.app.project; }
  get viewer() { return this.app.viewer; }
  printBlock() { return (this.project.print = this.project.print || {}); }

  // ---------------------------------------------------------------- enter / leave
  async enter() {
    if (this.active) return;
    this.active = true;
    const V = this.viewer;
    this._saved = { grid: V.grid.visible, bed: V.bed.visible, bedSize: V.bedSize.slice(), overhang: V.overhang,
      groups: [V.sketchGroup, V.profileGroup, V.planeGroup, V.constructionPlanes, V.originAxes].map((g) => [g, g.visible]) };
    for (const [g] of this._saved.groups) g.visible = false;
    V.grid.visible = false;
    this.app.selection = []; V.setSelection([]);
    V.setPickMode({});
    this._buildPanel();
    // the slicer list loads beside the layout (never ahead of it); the check only runs when asked for
    const inf = this.info ? null : fetch('/api/print/slicers').then((r) => r.json()).catch(() => null).then((i) => { this.info = i; if (this.active && this.layout) this._renderPanel(); });
    await this.refresh(true);
    if (inf) await inf;
  }

  exit() {
    if (!this.active) return;
    this.active = false; this.picking = false;
    const V = this.viewer, s = this._saved;
    V.setPrintLayout(null);
    this.fins.exit();
    if (this.plates) { V.scene.remove(this.plates); disposeObject(this.plates); this.plates = null; }
    V.setBed(...s.bedSize); V.bed.visible = s.bed; V.grid.visible = s.grid;
    for (const [g, vis] of s.groups) g.visible = vis;
    V.setOverhang(s.overhang || null);
    if (!s.overhang) V.setBodies(this.app.payload.bodies);
    V.setPickMode({ faces: true });
    const p = document.querySelector('#print-panel'); if (p) p.remove();
    this.auto.compare.close();
    this.app.setHint('');
    this.app.updateMarkers();
    V.fit();
  }

  // the model was rebuilt (edit, undo, reload from disk): new meshes and maybe sizes -> lay out again
  onPayload() { clearTimeout(this._pt); this._pt = setTimeout(() => this.refresh(), 120); }

  // ---------------------------------------------------------------- layout
  async refresh(fit) {
    if (!this.active) return;
    const seq = ++this._seq;
    this._setBusy('Laying out…');
    try {
      const r = await api.post('/api/print/layout', { project: this.fins.without() });
      if (seq !== this._seq || !this.active) return;
      this.fins.clear();
      this._show(r);
      if (this.check) this.check.stale = true;
      this._renderPanel();
      if (fit) this.fitPlates();
      this.fins.load();     // in the background too: they arrive with the layout that has room for them
      this.auto.load();     // in the background: the layout never waits for the presets
    } catch (e) { this.app.toast('Print layout failed: ' + e.message, 'err'); }
    this._setBusy('');
  }

  // draw a layout: the parts on the plates (called again with the one that has room for the fins)
  _show(r) {
    this.layout = r;
    const V = this.viewer, pr = r.printer;
    V.setPrintLayout(Object.fromEntries(Object.entries(r.bodies).map(([id, b]) => [id, b.m])));
    this._drawPlates(r);
    V.setOverhang(this.showOverhang === false ? null : { angle: pr.overhang + 2, floor: Math.max(pr.layer, 0.2) * 1.5 });
    if (this.showOverhang === false) V.setBodies(this.app.payload.bodies);
    this.app.updateMarkers();
  }

  // undo / redo of a step that only changed the print settings: no new layout, only the panel
  afterHistory() {
    if (!this.active) return;
    this.auto.errors = {};
    this.auto.note = '';
    if (this.fins.key() !== this.fins.drawn) { this.refresh(); return; }
    this._renderPanel();
    this.auto.load();
  }

  // a choice was just stored: an estimate shown below is out of date at once, without redrawing the controls
  _renderStale() {
    this.auto.compare.render();
    const r = document.querySelector('#print-panel .as-result');
    if (r && !r.classList.contains('stale') && this.auto.stale()) {
      r.classList.add('stale');
      r.insertAdjacentHTML('afterbegin', '<div class="as-stale">Out of date: something changed since this estimate.</div>');
    }
  }

  _drawPlates(r) {
    const V = this.viewer, [W, D] = r.bed;
    V.setBed(W, D); V.bed.visible = true;
    if (this.plates) { V.scene.remove(this.plates); disposeObject(this.plates); }
    this.plates = new THREE.Group();
    for (let k = 1; k < r.plates; k++) {
      const x0 = k * (W + r.plateGap);
      const pts = [[0, 0], [W, 0], [W, D], [0, D], [0, 0]].map(([x, y]) => new THREE.Vector3(x0 + x - W / 2, y - D / 2, 0));
      this.plates.add(new THREE.Line(new THREE.BufferGeometry().setFromPoints(pts), new THREE.LineBasicMaterial({ color: 0xf39c34 })));
      const fill = new THREE.Mesh(new THREE.PlaneGeometry(W, D), new THREE.MeshBasicMaterial({ color: 0xf39c34, transparent: true, opacity: 0.05, depthWrite: false }));
      fill.position.set(x0, 0, -0.02); this.plates.add(fill);
    }
    // build volume of plate 1 (faint box)
    const box = new THREE.LineSegments(new THREE.EdgesGeometry(new THREE.BoxGeometry(W, D, r.bed[2])), new THREE.LineBasicMaterial({ color: 0x8a96a6, transparent: true, opacity: 0.25 }));
    box.position.set(0, 0, r.bed[2] / 2); this.plates.add(box);
    V.scene.add(this.plates);
  }

  fitPlates() {
    const r = this.layout; if (!r) return;
    const [W, D] = r.bed, n = r.plates;
    const box = new THREE.Box3(new THREE.Vector3(-W / 2, -D / 2, 0), new THREE.Vector3(-W / 2 + n * W + (n - 1) * r.plateGap, D / 2, 20));
    box.expandByObject(this.viewer.bodyGroup);
    this.viewer.fit(box);
  }

  // ---------------------------------------------------------------- commands
  run(name) {
    if (name === 'print_setup') return this.openSetup();
    if (name === 'print_orient') return this.orient('auto');
    if (name === 'print_flat') return this.togglePick();
    if (name === 'print_check') return this.runCheck();
    if (name === 'print_fits') return this.addFits();
    if (name === 'print_send') return this.send();
    if (name === 'print_3mf') return this.download();
  }

  async orient(mode, bodies, extra = {}) {
    this._setBusy(mode === 'auto' ? 'Finding the best orientation…' : 'Orienting…');
    try {
      const r = await api.post('/api/print/orient', { project: this.project, mode, bodies, ...extra });
      this.app.pushUndo();
      const pb = this.printBlock(); pb.bodies = pb.bodies || {};
      for (const [id, rot] of Object.entries(r.rot)) pb.bodies[id] = { ...(pb.bodies[id] || {}), rot };
      this.app.scheduleSave();
      if (mode === 'auto') {
        const n = Object.keys(r.rot).length;
        const sup = Object.values(r.info || {}).reduce((a, m) => a + m.support, 0);
        this.app.toast(`Oriented ${n} bod${n === 1 ? 'y' : 'ies'}` + (sup > 1 ? ` (some support still needed)` : ' – no support needed'), 'ok');
      }
      await this.refresh(mode === 'auto');
    } catch (e) { this.app.toast('Orient failed: ' + e.message, 'err'); }
    this._setBusy('');
  }

  togglePick(on = !this.picking) {
    this.picking = on;
    this.viewer.setPickMode(on ? { faces: true } : {});
    this.app.setHint(on ? 'Click a face to lay it flat on the bed (Esc to stop)' : '');
    this.app.refreshToolbar();
    this._renderPanel();
  }

  onPick(hit) {
    if (!this.picking) return;
    if (!hit || hit.kind !== 'face' || !hit.nrm) return;
    const n = hit.nrm;   // model-space outward normal of the clicked face
    this.togglePick(false);
    this.orient('flat', [hit.bodyId], { normal: [n.x, n.y, n.z] });
  }

  onKey(e) {
    if (e.key === 'Escape' && this.picking) { this.togglePick(false); return true; }
    if (e.key === 'Escape' && this.auto.compare.open) { this.auto.compare.close(); return true; }
    if (!e.ctrlKey && !e.metaKey && !e.altKey && e.key.toLowerCase() === 'f' && !e.shiftKey) { this.togglePick(); return true; }
    return false;
  }

  // ---------------------------------------------------------------- printability check
  async runCheck() {
    this._setBusy('Checking printability…');
    try {
      this.check = await api.post('/api/print/check', { project: this.project });
      this.focus = -1;
      const c = this.check.issues;
      const e = c.filter((i) => i.severity === 'error').length, w = c.filter((i) => i.severity === 'warning').length;
      this.app.toast(e || w ? `Printability: ${e} error(s), ${w} warning(s)` : 'Printability: no problems found', e ? 'err' : w ? '' : 'ok');
      this._renderPanel();
      this.app.updateMarkers();
    } catch (err) { this.app.toast('Check failed: ' + err.message, 'err'); }
    this._setBusy('');
  }

  markers() {
    if (!this.check || this.check.stale) return [];
    return this.check.issues.map((i, k) => (i.body ? { p: i.pp, color: SEV[i.severity] || 0xffffff, size: k === this.focus ? 3 : 1.5, label: String(k + 1), labelSize: k === this.focus ? 0.032 : 0.024 } : null)).filter(Boolean);
  }

  focusIssue(k) {
    const i = this.check && this.check.issues[k]; if (!i || !i.body) return;
    this.focus = k;
    this.app.updateMarkers();
    const V = this.viewer, p = new THREE.Vector3(...i.pp);
    V.animateTo(V.dir, V.up, p, Math.min(V.dist, 160), 300);
    this._renderPanel();
  }

  // ---------------------------------------------------------------- output
  async send() {
    const pr = (this.layout && this.layout.printer) || {};
    const sl = this._slicer(pr);
    if (!sl) { this.app.toast('No slicer found: set one in Print setup', 'err'); this.openSetup(); return; }
    this._setBusy(`Sending to ${sl.label}…`);
    try {
      const r = await api.post('/api/print/send', { project: this.project });
      const a = r.auto, n = `${r.bodies} bod${r.bodies === 1 ? 'y' : 'ies'}${a && a.used ? ' with automatic settings' : ''}`;
      this.app.toast(`Opened in ${r.slicer.label} (${n}); file saved as ${r.path}`, 'ok');
      this._autoNote(a && !a.used ? a.message : '');
    } catch (e) { this.app.toast('Send failed: ' + e.message, 'err'); }
    this._setBusy('');
  }

  async download() {
    this._setBusy('Writing 3MF…');
    try {
      const res = await fetch('/api/print/3mf', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ project: this.project }) });
      if (!res.ok) { let m = res.statusText; try { m = (await res.json()).error || m; } catch { /* */ } throw new Error(m); }
      const blob = await res.blob();
      const cd = res.headers.get('Content-Disposition') || ''; const m = cd.match(/filename="([^"]+)"/);
      const a = document.createElement('a'); a.href = URL.createObjectURL(blob); a.download = m ? m[1] : 'print.3mf'; a.click();
      this.app.toast(`3MF saved (${res.headers.get('X-Saved-Path') || ''})`, 'ok');
      this._autoNote(res.headers.get('X-Print-Auto') === '0' ? res.headers.get('X-Print-Note') || 'Saved without automatic print settings' : '');
    } catch (e) { this.app.toast('3MF failed: ' + e.message, 'err'); }
    this._setBusy('');
  }

  // the file went out without the automatic settings: say why (toast and, until the next change, in the panel)
  _autoNote(msg) {
    this.auto.note = msg;
    if (msg) this.app.toast(msg);
    this._renderPanel();
  }

  _slicer(pr) {
    const list = (this.info && this.info.slicers) || [];
    if (pr.slicer === 'custom' && pr.slicerPath) return { key: 'custom', label: pr.slicerPath.split(/[\\/]/).pop().replace(/\.(exe|app)$/i, ''), path: pr.slicerPath };
    return list.find((s) => s.key === pr.slicer) || list[0] || null;
  }

  // ---------------------------------------------------------------- fit parameters
  addFits() {
    const fits = (this.info && this.info.fits) || [];
    const params = this.project.parameters = this.project.parameters || {};
    const add = fits.filter((f) => !(f.name in params));
    if (!add.length) { this.app.toast('Fit parameters are already in this project (Change parameters to edit them)'); return; }
    this.app.pushUndo();
    for (const f of add) params[f.name] = { expr: f.expr, comment: f.comment };
    this.app.scheduleSave();
    this.app.rebuild();
    this.app.toast(`Added ${add.length} fit parameters (${add.map((f) => f.name).join(', ')}): use them in dimensions, e.g. pw + 2*fit_slip`, 'ok');
  }

  // ---------------------------------------------------------------- setup dialog
  openSetup() {
    const pb = this.printBlock();
    const pr = Object.assign({}, (this.info && this.info.default) || {}, pb.printer || {});
    const presets = (this.info && this.info.printers) || {};
    const slicers = (this.info && this.info.slicers) || [];
    const body = document.createElement('div');
    body.className = 'print-setup';
    const opt = (v, l, sel) => `<option value="${esc(v)}"${sel ? ' selected' : ''}>${esc(l)}</option>`;
    body.innerHTML = `
      <div class="ps-row"><label>Printer</label><select data-k="name">${Object.keys(presets).map((n) => opt(n, n, n === pr.name)).join('')}</select></div>
      <div class="ps-row"><label>Build volume</label><span class="ps-xyz"><input data-k="bx" type="number" value="${pr.bed[0]}"> × <input data-k="by" type="number" value="${pr.bed[1]}"> × <input data-k="bz" type="number" value="${pr.bed[2]}"> mm</span></div>
      <div class="ps-row"><label>Nozzle</label><span><input data-k="nozzle" type="number" step="0.05" value="${pr.nozzle}"> mm</span></div>
      <div class="ps-row"><label>Layer height</label><span><input data-k="layer" type="number" step="0.02" value="${pr.layer}"> mm</span></div>
      <div class="ps-row"><label>Max overhang</label><span><input data-k="overhang" type="number" step="1" value="${pr.overhang}"> ° from vertical</span></div>
      <div class="ps-row"><label>Min wall</label><span><input data-k="minWall" type="number" step="0.05" placeholder="${fmt(2 * pr.nozzle, 2)}" value="${pr.minWall ?? ''}"> mm (empty = 2 × nozzle)</span></div>
      <div class="ps-row"><label>Slicer</label><select data-k="slicer">${opt('auto', slicers.length ? `Auto (${slicers[0].label})` : 'Auto (none found)', pr.slicer === 'auto')}${slicers.map((s) => opt(s.key, s.label, s.key === pr.slicer)).join('')}${opt('custom', 'Other program…', pr.slicer === 'custom')}</select></div>
      <div class="ps-row ps-path${pr.slicer === 'custom' ? '' : ' hidden'}"><label>Program</label><input data-k="slicerPath" type="text" placeholder="C:\\Program Files\\…\\slicer.exe" value="${esc(pr.slicerPath || '')}"></div>
      <div class="ps-row"><label>Part spacing</label><span><input data-k="spacing" type="number" step="1" value="${pb.spacing ?? 6}"> mm</span></div>
      <div class="dlg-note">Found on this computer: ${slicers.length ? slicers.map((s) => esc(s.label)).join(', ') : 'no slicer'}. Settings are saved in the project.</div>`;
    const q = (k) => body.querySelector(`[data-k="${k}"]`);
    q('name').onchange = () => { const p = presets[q('name').value]; if (p) { q('bx').value = p.bed[0]; q('by').value = p.bed[1]; q('bz').value = p.bed[2]; } };
    q('slicer').onchange = () => body.querySelector('.ps-path').classList.toggle('hidden', q('slicer').value !== 'custom');
    this.app.modal('Printer & slicer', body, [['Save', () => {
      const num = (k, d) => { const v = parseFloat(q(k).value); return Number.isFinite(v) && v > 0 ? v : d; };
      this.app.pushUndo();
      pb.printer = { name: q('name').value, bed: [num('bx', 256), num('by', 256), num('bz', 256)], nozzle: num('nozzle', 0.4), layer: num('layer', 0.2),
        overhang: num('overhang', 45), minWall: q('minWall').value ? num('minWall', null) : null, slicer: q('slicer').value, slicerPath: q('slicerPath').value.trim() };
      const sp = parseFloat(q('spacing').value); pb.spacing = Number.isFinite(sp) && sp >= 0 ? sp : 6;
      this.app.scheduleSave();
      this.refresh(true);
      return true;
    }, 'primary'], ['Cancel', () => true]]);
  }

  // ---------------------------------------------------------------- side panel
  _buildPanel() {
    let el = document.querySelector('#print-panel');
    if (!el) { el = document.createElement('div'); el.id = 'print-panel'; document.querySelector('#viewport').appendChild(el); }
    this._renderPanel();
  }

  _setBusy(t) { this._busy = t; const b = document.querySelector('#print-panel .pp-busy'); if (b) { b.textContent = t; b.classList.toggle('hidden', !t); } }

  _renderPanel() {
    const el = document.querySelector('#print-panel'); if (!el || !this.active) return;
    const r = this.layout, pr = (r && r.printer) || {};
    const names = Object.fromEntries((this.app.payload ? this.app.payload.bodies : []).map((b) => [b.id, b]));
    const sl = this._slicer(pr);
    const order = (this.app.payload ? this.app.payload.bodies : []).map((b) => b.id);
    const bodies = r ? Object.entries(r.bodies).sort((a, b) => order.indexOf(a[0]) - order.indexOf(b[0])) : [];
    const ck = this.check && !this.check.stale ? this.check : null;
    const row = ([id, b]) => {
      const nb = names[id] || {};
      const sum = ck && ck.bodies[id];
      const st = !b.fits ? '<span class="pp-bad">too big</span>' : sum ? (sum.errors ? `<span class="pp-bad">${sum.errors} error${sum.errors > 1 ? 's' : ''}</span>` : sum.warnings ? `<span class="pp-warn">${sum.warnings} warning${sum.warnings > 1 ? 's' : ''}</span>` : '<span class="pp-ok">OK</span>') : '';
      return `<div class="pp-body" data-id="${esc(id)}">
        <div class="pp-bname"><span class="swatch" style="background:${nb.color || '#888'}"></span><span class="nm">${esc(nb.name || id)}</span>${b.inPlace ? `<span class="pp-plate pp-inplace" title="${esc(inPlaceTip(b.inPlace))}">in place</span>` : ''}${r.plates > 1 ? `<span class="pp-plate">plate ${b.plate + 1}</span>` : ''}${st}</div>
        <div class="pp-bsize">${b.size.map((v) => fmt(v)).join(' × ')} mm</div>
        <div class="pp-bbtns"><button data-a="auto" title="Auto orient this body">Auto</button><button data-a="flat" title="Click one of its faces to lay it on the bed">Lay flat</button><button data-a="rx" title="Turn 90° about X">↻X</button><button data-a="ry" title="Turn 90° about Y">↻Y</button><button data-a="rz" title="Turn 90° about Z">↻Z</button><button data-a="reset" title="As modelled">Reset</button></div>
      </div>`;
    };
    const issues = ck ? ck.issues : [];
    const hasComps = !!(this.project.components && Object.keys(this.project.components).length);
    // print in place: joints with a print pose (hinge presets) lay their parts out together at that pose
    const hasPip = (this.project.joints || []).some((j) => j && j.printPose && !j.suppressed);
    const groups = Object.fromEntries(((r && r.inPlace) || []).map((g) => [g.id, g]));
    const inPlaceTip = (gid) => { const g = groups[gid]; if (!g) return ''; return `Printed in place with ${g.members.map((m) => g.names[m] || m).join(' + ')} (${g.joints.map((j) => `${j.name} at ${Object.entries(j.pose).map(([k, v]) => `${k} ${fmt(v)}`).join(', ')}`).join('; ')}): oriented and placed together`; };
    // a redraw (answer from the server, layout) keeps the scroll position and the box being typed in
    const old = el.querySelector('.pp-scroll'), top = old ? old.scrollTop : 0;
    const act = document.activeElement, fk = act && el.contains(act) ? act.dataset.fk : null;
    const typed = fk && act.tagName === 'INPUT' && act.type !== 'checkbox' && act.value !== act.defaultValue ? act.value : null;
    el.innerHTML = `
      <div class="pp-head"><span class="pp-title">Print</span><span class="pp-printer" title="Printer & slicer setup">${esc(pr.name || '')} · ${pr.bed ? pr.bed.map((v) => fmt(v, 0)).join('×') : ''} · ${fmt(pr.nozzle || 0.4, 2)} mm</span></div>
      <div class="pp-busy${this._busy ? '' : ' hidden'}">${esc(this._busy || '')}</div>
      <div class="pp-actions">
        <button class="btn" data-g="orient">Auto orient all</button>
        <button class="btn${this.picking ? ' on' : ''}" data-g="flat">${this.picking ? 'Click a face…' : 'Lay flat'}</button>
        <button class="btn" data-g="check">Check</button>
      </div>
      <div class="pp-scroll">
      <label class="pp-toggle"><input type="checkbox" data-g="overhang"${this.showOverhang === false ? '' : ' checked'}> Show overhangs (red = needs support)</label>
      ${hasPip ? `<label class="pp-toggle" title="Parts joined by a print-in-place joint (hinge) are laid out together, open at the joint's print pose, and print as one job"><input type="checkbox" data-g="inplace"${(this.project.print || {}).inPlace === false ? '' : ' checked'}> Print hinged parts in place</label>` : ''}
      ${hasComps ? `<label class="pp-toggle" title="Parts of one component are placed next to each other on the plate"><input type="checkbox" data-g="group"${(this.project.print || {}).groupBy === 'component' ? ' checked' : ''}> Group by component</label>` : ''}
      ${this.fins.html()}
      ${this.auto.toggleHtml()}
      ${this.auto.sectionHtml()}
      <div class="pp-sec">Bodies <span class="tcount">${bodies.length}</span>${r && r.plates > 1 ? `<span class="pp-note">${r.plates} plates</span>` : ''}</div>
      <div class="pp-list">${bodies.length ? bodies.map(row).join('') : '<div class="muted">No visible bodies. Show a body in the browser to print it.</div>'}</div>
      ${ck ? `<div class="pp-sec">Printability <span class="tcount">${issues.length}</span></div>
      <div class="pp-issues">${issues.length ? issues.map((i, k) => `<div class="pp-issue ${i.severity}${k === this.focus ? ' focus' : ''}" data-k="${k}"><span class="pp-num">${i.body ? k + 1 : '·'}</span><span class="pp-msg">${i.name ? `<b>${esc(i.name)}</b>: ` : ''}${esc(i.message)}</span></div>`).join('') : '<div class="pp-ok">No problems found.</div>'}</div>`
        : this.check && this.check.stale ? '<div class="pp-note pp-stale">Layout changed: run Check again.</div>' : ''}
      </div>
      ${this.auto.footHtml()}
      <div class="pp-foot">
        <button class="btn primary" data-g="send" ${sl ? '' : 'disabled'}>${sl ? `Send to ${esc(sl.label)}` : 'No slicer found'}</button>
        <button class="btn" data-g="3mf" title="Download the layout as 3MF">3MF</button>
        <button class="btn" data-g="setup" title="Printer & slicer setup">Setup</button>
      </div>`;
    el.querySelectorAll('[data-g]').forEach((b) => {
      const g = b.dataset.g;
      if (g === 'inplace') { b.onchange = () => { this.app.pushUndo(); const pb = this.printBlock(); if (b.checked) delete pb.inPlace; else pb.inPlace = false; this.app.scheduleSave(); this.refresh(true); }; return; }
      if (g === 'group') { b.onchange = () => { this.app.pushUndo(); this.printBlock().groupBy = b.checked ? 'component' : 'none'; this.app.scheduleSave(); this.refresh(true); }; return; }
      if (g === 'overhang') { b.onchange = () => { this.showOverhang = b.checked; this.refresh(); }; return; }
      b.onclick = () => ({ orient: () => this.orient('auto'), flat: () => this.togglePick(), check: () => this.runCheck(), send: () => this.send(), '3mf': () => this.download(), setup: () => this.openSetup() }[g])();
    });
    el.querySelector('.pp-printer').onclick = () => this.openSetup();
    el.querySelectorAll('.pp-body').forEach((d) => {
      const id = d.dataset.id;
      d.querySelectorAll('button[data-a]').forEach((b) => (b.onclick = () => {
        const a = b.dataset.a;
        if (a === 'auto') this.orient('auto', [id]);
        else if (a === 'reset') this.orient('reset', [id]);
        else if (a === 'flat') this.togglePick(true);
        else this.orient('rotate', [id], { axis: a[1].toUpperCase(), angle: 90 });
      }));
    });
    el.querySelectorAll('.pp-issue').forEach((d) => (d.onclick = () => this.focusIssue(+d.dataset.k)));
    this.fins.bind(el);
    this.auto.bind(el);
    this.auto.compare.render();
    el.querySelector('.pp-scroll').scrollTop = top;
    if (fk) {
      const n = el.querySelector(`[data-fk="${CSS.escape(fk)}"]`);
      if (n) { n.focus({ preventScroll: true }); if (typed !== null) n.value = typed; }
    }
  }
}
