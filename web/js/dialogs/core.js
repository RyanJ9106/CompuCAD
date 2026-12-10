// Feature dialog runtime. Field types live in ./fields/ (one module each, see fields/index.js for the
// interface) and the per-tool dialog schemas in ./schemas/ (one module per tool family).
import { icon } from '../icons.js';
import { ui } from '../ui-icons.js';
import { FIELDS, SELECT_TYPES } from './fields/index.js';
import { FEATURES } from './schemas/index.js';

export { FEATURES };
export { exprInput } from './util.js';

export class FeatureDialog {
  constructor(app, type, feature, isNew) {
    this.app = app;
    this.type = type;
    this.def = FEATURES[type];
    this.f = feature;
    this.isNew = isNew;
    this.activeField = null;
    this.el = document.getElementById('dialog');
    this.build();
  }

  build() {
    const d = this.def, el = this.el;
    el.classList.remove('hidden');
    el.innerHTML = `<div class="dlg-head">${icon(d.icon)}<span class="dlg-title">${d.title}</span><span class="spacer"></span>${d.note ? `<button class="dlg-hbtn${FeatureDialog.showHelp ? ' on' : ''}" data-a="help" title="About this command">${ui('info')}</button>` : ''}<button class="dlg-hbtn" data-a="close" title="Cancel (Esc)">${ui('close')}</button></div><div class="dlg-body"></div>
      <div class="dlg-status hidden"></div><div class="dlg-foot"><button class="btn" data-a="cancel">Cancel</button><button class="btn primary" data-a="ok">OK</button></div>`;
    el.querySelector('[data-a=cancel]').onclick = () => this.app.closeDialog(false);
    el.querySelector('[data-a=close]').onclick = () => this.app.closeDialog(false);
    const hb = el.querySelector('[data-a=help]');
    if (hb) hb.onclick = () => { FeatureDialog.showHelp = !FeatureDialog.showHelp; hb.classList.toggle('on', FeatureDialog.showHelp); const n = this.body.querySelector('.dlg-note.help'); if (n) n.classList.toggle('hidden', !FeatureDialog.showHelp); };
    el.querySelector('[data-a=ok]').onclick = () => this.app.closeDialog(true);
    if (d.noFeature) el.querySelector('[data-a=ok]').style.display = 'none';
    this.body = el.querySelector('.dlg-body');
    this.errEl = el.querySelector('.dlg-status');
    this.renderFields();
  }

  renderFields() {
    const body = this.body;
    body.innerHTML = '';
    let firstSel = null, activeShown = false;
    for (const fd of this.def.fields) {
      if (fd.show && !fd.show(this.f)) continue;
      if (fd.key === this.activeField && SELECT_TYPES.has(fd.type)) activeShown = true;
      const row = document.createElement('div');
      row.className = 'field' + (FIELDS[fd.type] && FIELDS[fd.type].full ? ' full' : '');
      row.dataset.field = fd.key;   // lets a handle drag refresh the row's value box live (manipulators/registry.js)
      const lab = document.createElement('label'); lab.textContent = typeof fd.label === 'function' ? fd.label(this.f) : fd.label; row.appendChild(lab);
      if (fd.tip) row.title = fd.tip;  // schema option: hover help for the row
      const ctl = this.control(fd);
      row.appendChild(ctl);
      body.appendChild(row);
      if (!firstSel && SELECT_TYPES.has(fd.type)) firstSel = fd;
    }
    if (this.def.note) { const n = document.createElement('div'); n.className = 'dlg-note help' + (FeatureDialog.showHelp ? '' : ' hidden'); n.textContent = this.def.note; body.appendChild(n); }
    if (this.activeField && !activeShown) this.activeField = null;   // the active selection field was hidden
    if (!this.activeField && firstSel) this.activate(firstSel.key);
    else if (this.activeField) this.activate(this.activeField);
  }

  change(rerender) {
    // schema hook onChange(dlg) -> true when it changed other fields (they are re-rendered)
    if (this.def.onChange && this.def.onChange(this)) rerender = true;
    if (rerender) this.renderFields();
    this.app.previewFeature();
  }

  // inline feature status above OK/Cancel: st = payload.features[id]; red on error (OK disabled), yellow on warning,
  // blue note for an ok status with `info` (Stage 3: a reference followed its face by name after the geometry moved)
  setStatus(st) {
    const kind = st && st.status === 'error' ? 'err' : st && st.status === 'warning' ? 'warn' : st && st.info ? 'info' : '';
    this.okBlocked = kind === 'err' || !!(st && st.block);   // block: an incomplete selection (5A joints)
    this.errEl.className = 'dlg-status' + (kind ? ' ' + kind : ' hidden');
    this.errEl.textContent = kind === 'info' ? st.info : kind ? (st.message || (kind === 'err' ? 'This feature failed' : 'Warning')) : '';
    const ok = this.el.querySelector('[data-a=ok]');
    ok.disabled = this.okBlocked;
    ok.title = this.okBlocked ? 'Fix the error shown above first' : '';
    // some summaries read the rebuild status (participants: "Auto (2 bodies)")
    this.body.querySelectorAll('.selbox').forEach((b) => b._summary && b._summary());
  }

  setError(msg) { this.setStatus(msg ? { status: 'error', message: msg } : null); }

  control(fd) {
    const wrap = document.createElement('div');
    const ft = FIELDS[fd.type];
    if (ft && ft.control) return ft.control(this, fd, wrap);
    if (SELECT_TYPES.has(fd.type)) return this.selBox(fd);
    return wrap;
  }

  selBox(fd) {
    const box = document.createElement('div');
    box.className = 'selbox';
    box.dataset.key = fd.key;
    const label = document.createElement('span');
    label.textContent = this.selSummary(fd);
    box._summary = () => { label.textContent = this.selSummary(fd); };  // refreshed by setStatus
    const clr = document.createElement('span'); clr.className = 'clr'; clr.textContent = '✕'; clr.title = 'Clear selection';
    clr.onclick = (e) => { e.stopPropagation(); this.clearSel(fd); };
    box.append(label, clr);
    box.onclick = () => this.activate(fd.key);
    return box;
  }

  selSummary(fd) {
    const ft = FIELDS[fd.type];
    return ft && ft.summary ? ft.summary(this, fd) : '';
  }

  clearSel(fd) {
    const ft = FIELDS[fd.type];
    if (ft && ft.clear) ft.clear(this, fd);
    this.change(true);
  }

  activate(key) {
    this.activeField = key;
    const fd = this.def.fields.find((x) => x.key === key);
    this.body.querySelectorAll('.selbox').forEach((b) => b.classList.toggle('active', b.dataset.key === key));
    const ft = fd && FIELDS[fd.type];
    const mode = (ft && ft.pickMode && ft.pickMode(this)) || {};
    this.app.setDialogPickMode(mode, fd);
  }

  // called by app with a viewer hit or a sketch-curve hit
  handlePick(hit, e) {
    const fd = this.def.fields.find((x) => x.key === this.activeField);
    if (!fd || !hit) return;
    if (hit.kind === 'face') this.app.rememberFace(hit);
    const ft = FIELDS[fd.type];
    if (!ft || !ft.pick) return;
    if (ft.pick(this, fd, hit, e)) this.change(true);
  }

  // a feature clicked in the timeline (3B: pattern / mirror Features): the active field takes it if its type has
  // timelinePick(dlg, fd, feature), else the first shown field that has one. Returns true when it was used.
  timelinePick(feat) {
    const shown = (fd) => !fd.show || fd.show(this.f);
    const can = (fd) => fd && FIELDS[fd.type] && FIELDS[fd.type].timelinePick && shown(fd);
    let fd = this.def.fields.find((x) => x.key === this.activeField);
    if (!can(fd)) fd = this.def.fields.find(can);
    if (!fd) return false;
    if (FIELDS[fd.type].timelinePick(this, fd, feat)) this.change(true);
    return true;
  }

  // 3D markers to draw while the dialog is open (hole positions, picked points): schema hook `markers(dlg)`
  markers() {
    const out = this.def.markers ? this.def.markers(this) : [];
    return out.filter((m) => m.p.every(Number.isFinite));
  }

  // what should be highlighted for the active field
  selectionHighlights() {
    const fd = this.def.fields.find((x) => x.key === this.activeField);
    if (!fd) return [];
    const out = [];
    const ft = FIELDS[fd.type];
    if (ft && ft.highlights) ft.highlights(this, fd, out);
    return out;
  }
}
