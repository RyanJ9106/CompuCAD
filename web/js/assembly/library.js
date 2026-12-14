// Parts library (Stage 5E, cad/assembly/presets.py). Mixed into App (main.js `Object.assign`).
//
// The Library panel (#lib-panel) lists the presets of library/**/*.preset.json. A card is dragged onto the model with
// the pointer (pointer events, not HTML5 drag and drop): the edge / face under the pointer is highlighted with a snap
// glyph (#lib-glyph), and once the pointer rests the backend preview (/api/library/preview) draws what the preset adds
// (viewer.setPreviewBodies: the preset's pieces as translucent tool bodies, blue = added, red = removed; the backend
// does not cut / join them into the part, so it stays fast on big parts). Only one preview request is in flight: a newer
// one supersedes the older (the latest wanted preview is sent when the running one returns; stale answers are dropped). Releasing on a valid target opens the preset dialog (#lib-dialog) with the defaults for
// that place (/api/library/defaults: 3D printing values, sizes from the hole, hinge length = edge length); every
// change re-previews. OK asks /api/library/insert for the new project and applies it as ONE undo step: ordinary
// timeline features (+ joints with limits / linked components), all marked `preset: <group>` so the group can be
// removed again (timeline menu "Remove preset"). Save to Library writes the open project as a user part preset.
import { api } from '../api.js';
import { edgeItem, faceItem } from '../selection.js';

const $ = (s) => document.querySelector(s);
const esc = (s) => String(s ?? '').replace(/[&<>"]/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]));
const REST_MS = 300;        // the pointer rests this long on a target -> backend preview
const ANCHOR_TEXT = { edge: 'Drop on an edge', face: 'Drop on a flat face', hole: 'Drop on a hole', point: 'Drop anywhere' };

export const LibraryPart = {
  // ---------------------------------------------------------------- panel
  async openLibrary(force) {
    if ($('#lib-panel') && !force) { this.closeLibrary(); return; }
    if (this.dialog) this.closeDialog(false);
    if (this.driveOpen) this.closeDriveJoints(false);
    let el = $('#lib-panel');
    if (!el) { el = document.createElement('div'); el.id = 'lib-panel'; document.body.appendChild(el); }
    el.innerHTML = '<div class="lp-head"><b>Parts Library</b><button class="btn mini" data-close title="Close">✕</button></div><div class="lp-body muted">Loading…</div>';
    el.querySelector('[data-close]').onclick = () => this.closeLibrary();
    try { this.libPresets = (await api.get('/api/library')).presets || []; }
    catch (e) { this.libPresets = []; this.toast('Library: ' + e.message, 'err'); }
    this.renderLibrary();
    this.refreshToolbar();
  },

  closeLibrary() {
    this._libCancelDrag();
    const el = $('#lib-panel'); if (el) el.remove();
    this.refreshToolbar();
  },

  renderLibrary() {
    const el = $('#lib-panel'); if (!el) return;
    const body = el.querySelector('.lp-body'); body.classList.remove('muted');
    const groups = {};
    for (const p of this.libPresets || []) (groups[p.category] ||= []).push(p);
    body.innerHTML = Object.entries(groups).map(([cat, list]) => `<div class="lp-cat">${esc(cat)}</div>${list.map((p) =>
      `<div class="lp-card" data-preset="${esc(p.id)}" title="${esc(p.description)}"><div class="lp-name">${esc(p.name)}</div><div class="lp-sub muted">${esc(p.kind === 'part' ? 'Part · ' : '')}${esc(ANCHOR_TEXT[p.anchor] || '')}</div></div>`).join('')}`).join('')
      + '<div class="lp-foot"><button class="btn" data-save>Save to Library…</button></div>';
    if (!(this.libPresets || []).length) body.insertAdjacentHTML('afterbegin', '<div class="muted">No presets found in library/.</div>');
    body.querySelectorAll('.lp-card').forEach((c) => {
      c.onpointerdown = (e) => { if (e.button === 0) { e.preventDefault(); this._libStartDrag(e, this.libPresets.find((p) => p.id === c.dataset.preset)); } };
    });
    body.querySelector('[data-save]').onclick = () => this.openSaveToLibrary();
  },

  // ---------------------------------------------------------------- drag and drop (pointer events)
  _libStartDrag(e, preset) {
    if (!preset) return;
    if (this.sketcher.active) { this.toast('Finish the sketch first', 'err'); return; }
    if (this.libDialog) this.closePresetDialog(false);
    this._libCancelDrag();
    const d = this.libDrag = { preset, x0: e.clientX, y0: e.clientY, moved: false, key: '', hit: null, drop: null, pv: null, seq: 0 };
    d.move = (ev) => this._libMove(ev);
    d.up = (ev) => this._libUp(ev);
    d.key_ = (ev) => { if (ev.key === 'Escape') this._libCancelDrag(); };
    window.addEventListener('pointermove', d.move, true);
    window.addEventListener('pointerup', d.up, true);
    window.addEventListener('keydown', d.key_, true);
  },

  _libCancelDrag(keepPreview) {
    const d = this.libDrag; if (!d) return;
    clearTimeout(d.rest);
    window.removeEventListener('pointermove', d.move, true);
    window.removeEventListener('pointerup', d.up, true);
    window.removeEventListener('keydown', d.key_, true);
    const g = $('#lib-ghost'); if (g) g.remove();
    const gl = $('#lib-glyph'); if (gl) gl.remove();
    this.libDrag = null;
    if (d.oldPick) this.viewer.setPickMode(d.oldPick);
    this.viewer.hover = null; this.viewer.renderHighlights();
    if (!keepPreview) this.viewer.setPreviewBodies(null);
  },

  _libPickMode(anchor) {
    if (anchor === 'edge') return { edges: true };
    if (anchor === 'hole') return { edges: true, faces: true };
    return { faces: true };
  },

  // the target under the pointer: a viewer hit the preset accepts, or null (+ why)
  _libTarget(ev, preset) {
    const r = this.viewer.canvas.getBoundingClientRect();
    if (ev.clientX < r.left || ev.clientX > r.right || ev.clientY < r.top || ev.clientY > r.bottom) return { hit: null };
    const old = this.viewer.pick;
    this.viewer.pick = { faces: false, edges: false, bodies: false, profiles: false, planes: false, axes: false, ...this._libPickMode(preset.anchor) };
    let hit = null;
    try { hit = this.viewer.pickAt({ clientX: ev.clientX, clientY: ev.clientY }); } finally { this.viewer.pick = old; }
    if (!hit || !hit.bodyId) return { hit: null };
    if (this.isDerivedBody && this.isDerivedBody(hit.bodyId)) return { hit, bad: 'Linked / instance bodies are read-only' };
    const t = hit.info && hit.info.t;
    if (preset.anchor === 'edge' && !(hit.kind === 'edge' && t === 'line')) return { hit, bad: 'Drop it on a straight edge' };
    if (preset.anchor === 'face' && !(hit.kind === 'face' && t === 'plane')) return { hit, bad: 'Drop it on a flat face' };
    if (preset.anchor === 'hole' && !((hit.kind === 'edge' && t === 'circle') || (hit.kind === 'face' && t === 'cylinder'))) return { hit, bad: 'Drop it on a hole (rim or wall)' };
    return { hit };
  },

  _libDrop(hit) {
    if (hit.kind === 'edge') return { kind: 'edge', body: hit.bodyId, item: edgeItem(hit.info, hit.bodyId) };
    const it = faceItem(hit);   // component frame (toComponentFrame)
    return { kind: 'face', body: hit.bodyId, item: it, point: it.q || it.p };
  },

  _libGlyph(ev, state, text) {
    let g = $('#lib-glyph');
    if (!g) { g = document.createElement('div'); g.id = 'lib-glyph'; document.body.appendChild(g); }
    g.className = state;
    g.style.left = ev.clientX + 'px'; g.style.top = ev.clientY + 'px';
    g.dataset.text = text || '';
    g.innerHTML = text ? `<span>${esc(text)}</span>` : '';
  },

  _libMove(ev) {
    const d = this.libDrag; if (!d) return;
    if (!d.moved && Math.hypot(ev.clientX - d.x0, ev.clientY - d.y0) < 4) return;
    d.moved = true;
    ev.stopPropagation();   // the viewer's own hover / orbit must not see the drag
    let gh = $('#lib-ghost');
    if (!gh) { gh = document.createElement('div'); gh.id = 'lib-ghost'; gh.textContent = d.preset.name; document.body.appendChild(gh); }
    gh.style.left = (ev.clientX + 14) + 'px'; gh.style.top = (ev.clientY + 12) + 'px';
    const { hit, bad } = this._libTarget(ev, d.preset);
    const key = hit ? `${hit.kind}:${hit.bodyId}:${hit.index}` : '';
    this.viewer.hover = hit && !bad ? hit : null; this.viewer.renderHighlights();
    if (!hit) { const g = $('#lib-glyph'); if (g) g.remove(); } else this._libGlyph(ev, bad ? 'bad' : (d.pvBad && key === d.key ? 'bad' : 'ok'), bad || (key === d.key ? d.pvMsg : ''));
    if (key === d.key) { d.lastEv = ev; if (d.pvBusy && hit && !bad) this._libGlyph(ev, 'ok', 'Building preview…'); return; }
    d.key = key; d.hit = bad ? null : hit; d.drop = d.hit ? this._libDrop(d.hit) : null; d.pvBad = false; d.pvMsg = '';
    clearTimeout(d.rest);
    d.seq = (d.seq || 0) + 1; d.want = null;   // whatever is still running is for another target now
    this.viewer.setPreviewBodies(null);
    if (d.drop) d.rest = setTimeout(() => this._libPreview(d), REST_MS);
  },

  // the preview for the drag / dialog `d`: resolves with the answer, or null when a newer request superseded it
  _libPreview(d, params, opts) {
    const seq = d.seq = (d.seq || 0) + 1;
    d.want = { seq, drop: d.drop, params: params || {}, opts: opts || {} };
    d.pvBusy = true;
    if (this.libDrag === d && d.lastEv) this._libGlyph(d.lastEv, 'ok', 'Building preview…');
    if (!d.running) d.running = this._libPvRun(d);
    return d.running.then(() => (d.lastPv && d.lastPv.seq === seq ? d.lastPv.pv : null));
  },

  async _libPvRun(d) {
    try {
      while (d.want) {
        const w = d.want; d.want = null;
        if (!w.drop) continue;
        const have = [...this.viewer.meshCache.keys()].filter((k) => k.startsWith('pv:'));
        let pv;
        try { pv = await api.post('/api/library/preview', { project: this.project, preset: d.preset.id, drop: w.drop, params: w.params, opts: w.opts, have }); }
        catch (e) { pv = { status: 'error', message: e.message }; }
        if (this.libDrag !== d && this.libDialog !== d) return;   // dropped / closed meanwhile
        if (w.seq !== d.seq) continue;                             // superseded while it ran: send the newer one
        d.lastPv = { seq: w.seq, pv };
        d.pvBad = pv.status === 'error'; d.pvMsg = pv.status === 'error' ? pv.message : '';
        if (pv.bodies) this.viewer.setPreviewBodies({ ...pv, component: null, modified: pv.modified || [] });
        else this.viewer.setPreviewBodies(null);
        this.viewer.requestRender && this.viewer.requestRender();
      }
    } finally {
      d.running = null; d.pvBusy = false;
      if (this.libDrag === d && d.lastEv) this._libGlyph(d.lastEv, d.pvBad ? 'bad' : 'ok', d.pvMsg);
    }
  },

  _libUp(ev) {
    const d = this.libDrag; if (!d) return;
    ev.stopPropagation();
    if (!d.moved) { this._libCancelDrag(); this.toast(`Drag “${d.preset.name}” onto the model: ${ANCHOR_TEXT[d.preset.anchor] || ''}`.trim()); return; }
    const { hit, bad } = this._libTarget(ev, d.preset);
    const ok = hit && !bad;
    if (ok && (!d.drop || `${hit.kind}:${hit.bodyId}:${hit.index}` !== d.key)) { d.hit = hit; d.drop = this._libDrop(hit); }
    this._libCancelDrag(true);
    if (!ok) { this.viewer.setPreviewBodies(null); if (bad) this.toast(bad, 'err'); return; }
    this.openPresetDialog(d.preset, d.drop);
  },

  // ---------------------------------------------------------------- preset dialog
  async openPresetDialog(preset, drop) {
    this.closePresetDialog(false);
    const D = this.libDialog = { preset, drop, params: {}, opts: {}, info: {}, seq: 0, defs: null };
    let r;
    try { r = await api.post('/api/library/defaults', { project: this.project, preset: preset.id, drop }); }
    catch (e) { this.libDialog = null; this.viewer.setPreviewBodies(null); this.toast(e.message, 'err'); return; }
    if (this.libDialog !== D) return;
    D.defs = r.preset; D.params = { ...r.params }; D.info = r.info || {};
    for (const o of r.preset.options || []) D.opts[o.name] = o.default;
    this._renderPresetDialog();
    this._presetPreview();
  },

  _renderPresetDialog() {
    const D = this.libDialog; if (!D) return;
    let el = $('#lib-dialog');
    if (!el) { el = document.createElement('div'); el.id = 'lib-dialog'; document.body.appendChild(el); }
    const info = D.info || {};
    const infoText = [info.baseName && info.lidName ? `Base: ${info.baseName} · Lid: ${info.lidName}` : '', info.bodyName ? `On ${info.bodyName}` : '',
      info.holeDiameter ? `Hole ⌀${info.holeDiameter} mm, ${info.holeDepth} mm deep` : '', info.wall ? `Wall ${info.wall} mm` : '',
      info.edgeLength ? `Edge ${info.edgeLength} mm` : ''].filter(Boolean).join(' · ');
    const field = (p) => {
      const v = D.params[p.name] ?? p.default ?? '';
      const input = p.type === 'choice'
        ? `<select data-p="${esc(p.name)}">${(p.choices || []).map((c) => `<option ${String(c) === String(v) ? 'selected' : ''}>${esc(c)}</option>`).join('')}</select>`
        : `<input type="text" data-p="${esc(p.name)}" value="${esc(v)}">`;
      return `<label class="ld-row" title="${esc(p.hint || '')}"><span>${esc(p.label || p.name)}</span>${input}<span class="muted">${esc(p.unit || '')}</span></label>`;
    };
    const opt = (o) => {
      const v = D.opts[o.name];
      if (o.type === 'bool') return `<label class="ld-row"><span>${esc(o.label)}</span><input type="checkbox" data-o="${esc(o.name)}" ${v ? 'checked' : ''}><span></span></label>`;
      return `<label class="ld-row"><span>${esc(o.label)}</span><select data-o="${esc(o.name)}">${(o.choices || []).map((c) => `<option ${String(c) === String(v) ? 'selected' : ''}>${esc(c)}</option>`).join('')}</select><span></span></label>`;
    };
    el.innerHTML = `<div class="ld-head"><b>${esc(D.preset.name)}</b></div><div class="ld-desc muted">${esc(D.preset.description || '')}</div>`
      + (infoText ? `<div class="ld-info">${esc(infoText)}</div>` : '')
      + `<div class="ld-fields">${(D.defs.params || []).map(field).join('')}${(D.defs.options || []).map(opt).join('')}</div>`
      + `<div class="ld-status muted"></div><div class="ld-foot"><button class="btn primary" data-ok>OK</button><button class="btn" data-cancel>Cancel</button></div>`;
    el.querySelectorAll('[data-p]').forEach((inp) => {
      const on = () => this._presetParamChanged(inp.dataset.p, inp.value);
      inp.oninput = on; inp.onchange = on;
    });
    el.querySelectorAll('[data-o]').forEach((inp) => { inp.onchange = () => { D.opts[inp.dataset.o] = inp.type === 'checkbox' ? inp.checked : (Number.isFinite(+inp.value) ? +inp.value : inp.value); this._presetPreview(); }; });
    el.querySelector('[data-ok]').onclick = () => this.commitPresetDialog();
    el.querySelector('[data-cancel]').onclick = () => this.closePresetDialog(false);
  },

  async _presetParamChanged(name, value) {
    const D = this.libDialog; if (!D) return;
    D.params[name] = value;
    const pdef = (D.defs.params || []).find((p) => p.name === name);
    if (pdef && pdef.type === 'choice' && name === 'size') {   // a new ISO size sets the sized values
      try {
        const r = D.preset.kind === 'part'
          ? await api.post('/api/library/size', { preset: D.preset.id, size: value, hole: D.info.holeDepth ? { depth: D.info.holeDepth } : null })
          : (await api.post('/api/library/defaults', { project: this.project, preset: D.preset.id, drop: D.drop, params: { size: value } })).params;
        if (this.libDialog !== D) return;
        Object.assign(D.params, r);
        const el = $('#lib-dialog');
        for (const [k, v] of Object.entries(r)) { const inp = el && el.querySelector(`[data-p="${k}"]`); if (inp && inp.value !== String(v)) inp.value = v; }
      } catch (e) { this.toast(e.message, 'err'); }
    }
    clearTimeout(D.t);
    D.t = setTimeout(() => this._presetPreview(), REST_MS);
  },

  async _presetPreview() {
    const D = this.libDialog; if (!D) return;
    const st = $('#lib-dialog .ld-status');
    if (st) { st.textContent = 'Building preview…'; st.className = 'ld-status muted busy'; }
    const pv = await this._libPreview(D, D.params, D.opts);
    if (!pv || this.libDialog !== D) return;
    D.status = pv.status; D.message = pv.message || '';
    const el = $('#lib-dialog'); if (!el) return;
    const s = el.querySelector('.ld-status');
    s.textContent = pv.status === 'error' ? pv.message : (pv.added ? `Adds ${(pv.added.features || []).length} features${(pv.added.joints || []).length ? `, ${(pv.added.joints || []).length} joint` : ''}${(pv.added.components || []).length ? `, ${(pv.added.components || []).length} component` : ''}` : '');
    s.className = 'ld-status ' + (pv.status === 'error' ? 'err' : 'muted');
    el.querySelector('[data-ok]').disabled = pv.status === 'error';
  },

  closePresetDialog(keep) {
    const D = this.libDialog; if (!D) return;
    clearTimeout(D.t);
    this.libDialog = null;
    const el = $('#lib-dialog'); if (el) el.remove();
    if (!keep) this.viewer.setPreviewBodies(null);
  },

  async commitPresetDialog() {
    const D = this.libDialog; if (!D || D.committing) return;
    const el = $('#lib-dialog');
    const btn = el && el.querySelector('[data-ok]'), cancel = el && el.querySelector('[data-cancel]');
    const st = el && el.querySelector('.ld-status');
    // the insert + the rebuild of the part can take a while on a big part: say so (the dialog stays up until done)
    const busy = (on) => {
      D.committing = on;
      if (btn) btn.disabled = on; if (cancel) cancel.disabled = on;
      if (el) el.classList.toggle('committing', on);
      if (st && on) { st.textContent = `Inserting ${D.preset.name.toLowerCase()}…`; st.className = 'ld-status muted busy'; }
      this.status(on ? `Inserting ${D.preset.name.toLowerCase()}…` : '');
    };
    busy(true);
    let r;
    try { r = await api.post('/api/library/insert', { project: this.project, preset: D.preset.id, drop: D.drop, params: D.params, opts: D.opts }); }
    catch (e) { busy(false); this.toast(e.message, 'err'); if (st) { st.textContent = e.message; st.className = 'ld-status err'; } return; }
    if (this.libDialog !== D) return;
    this.pushUndo();   // one undo step for the whole insert
    this.project = r.project;
    this.scheduleSave();
    if (st) st.textContent = `Inserting ${D.preset.name.toLowerCase()}: rebuilding the model…`;
    await this.rebuild();
    D.committing = false;
    this.closePresetDialog(false);
    this.lastPresetGroup = r.group;
    const bad = (this.payload.features || []).filter((f) => f.status === 'error' && (r.added.features || []).includes(f.id));
    this.toast(bad.length ? `${D.preset.name} inserted with ${bad.length} failing feature(s): ${bad[0].message}` : `${D.preset.name} inserted (${r.group})`, bad.length ? 'err' : 'ok');
  },

  // ---------------------------------------------------------------- groups: remove again
  presetGroups() { return this.project.presets || {}; },

  async removePresetGroup(gid) {
    let r;
    try { r = await api.post('/api/library/remove', { project: this.project, group: gid }); }
    catch (e) { this.toast(e.message, 'err'); return; }
    this.pushUndo();
    this.project = r.project;
    this.scheduleSave();
    await this.rebuild();
    this.toast(`Preset ${gid} removed`, 'ok');
  },

  // timeline row menu: features inserted by a preset
  presetMenuItems(f) {
    if (!f || !f.preset || !(this.project.presets || {})[f.preset]) return [];
    const g = this.project.presets[f.preset];
    return [null, [`Remove preset “${g.name || f.preset}” (${f.preset})`, () => this.removePresetGroup(f.preset)]];
  },

  // ---------------------------------------------------------------- save to library
  openSaveToLibrary() {
    const body = document.createElement('div');
    body.id = 'lib-save';
    const jos = (this.project.features || []).filter((f) => f.type === 'joint_origin' && !f.preset);
    const params = Object.keys(this.project.parameters || {});
    body.innerHTML = `<label class="ld-row"><span>Name</span><input type="text" data-name value="${esc(this.project.name || 'Part')}"></label>`
      + `<label class="ld-row"><span>Anchor</span><select data-anchor><option value="">Origin (Z down onto the face)</option>${jos.map((f) => `<option value="${esc(f.id)}">${esc(f.name || f.id)}</option>`).join('')}</select></label>`
      + `<div class="muted" style="margin:6px 0 2px">Parameters shown in the dialog</div>`
      + (params.length ? params.map((p) => `<label class="ld-chk"><input type="checkbox" data-param="${esc(p)}" checked> ${esc(p)}</label>`).join('') : '<div class="muted">This project has no parameters.</div>');
    this.modal('Save to Library', body, [['Save', async () => {
      const name = body.querySelector('[data-name]').value.trim() || 'Part';
      const anchor = body.querySelector('[data-anchor]').value || null;
      const exposed = [...body.querySelectorAll('[data-param]')].filter((x) => x.checked).map((x) => x.dataset.param);
      try {
        const r = await api.post('/api/library/save', { project: this.project, name, anchor, exposed });
        this.toast(`Saved to the library: ${r.file}`, 'ok');
        if ($('#lib-panel')) this.openLibrary(true);
      } catch (e) { this.toast(e.message, 'err'); return false; }
      return true;
    }, 'primary'], ['Cancel', () => true]]);
  },
};
