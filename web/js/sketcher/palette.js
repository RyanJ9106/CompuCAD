// Sketcher part (Stage 4E): the Sketch Palette (display toggles, look at, slice, grid snap) shown while sketching, and the small
// tool option panel used by chamfer / move-copy / scale. Mixed onto Sketcher.prototype by sketcher.js.
// Palette state persists in app.prefs.skPal = {dims, glyphs, points, projected, slice} (absent / true = shown) and app.prefs.gridSnap.
import * as THREE from 'three';
import { to3 } from '../viewer.js';

const PAL_ROWS = [
  ['dims', 'Show dimensions'], ['glyphs', 'Show constraints'], ['points', 'Show points'], ['projected', 'Show projected geometry'],
];

export class PalettePart {
  _palOn(key) { const p = this.app.prefs.skPal; return !p || p[key] !== false; }

  _palSet(key, on) {
    const p = this.app.prefs.skPal = Object.assign({}, this.app.prefs.skPal || {});
    p[key] = !!on;
    this.app.savePrefs();
    this._palApply();
  }

  _palOpen() {
    this._palClose(true);
    const host = this.viewer.canvas.parentElement;
    const el = document.createElement('div');
    el.id = 'sk-palette'; el.className = 'sk-panel sk-palette' + (this.app.prefs.skPalCollapsed ? ' collapsed' : '');
    const rows = PAL_ROWS.map(([k, label]) => `<label class="sk-row sk-check"><input type="checkbox" data-pal="${k}"${this._palOn(k) ? ' checked' : ''}><span>${label}</span></label>`).join('');
    el.innerHTML = `<div class="sk-panel-head" title="Click to collapse / expand"><span>SKETCH PALETTE</span><span class="sk-chev">▾</span></div>
      <div class="sk-panel-body">${rows}
        <label class="sk-row sk-check"><input type="checkbox" data-pal="slice"${this.app.prefs.skPal && this.app.prefs.skPal.slice ? ' checked' : ''}><span>Slice</span></label>
        <label class="sk-row sk-check"><input type="checkbox" data-pal="snap"${this.app.prefs.gridSnap ? ' checked' : ''}><span>Snap to grid</span>
          <input type="text" class="sk-step" data-pal="step" value="${this.app.prefs.gridStep || 1}" title="Grid step (mm)"></label>
        <button class="sk-btn" data-pal="look">Look At</button>
      </div>`;
    el.querySelector('.sk-panel-head').onclick = () => {
      el.classList.toggle('collapsed'); this.app.prefs.skPalCollapsed = el.classList.contains('collapsed'); this.app.savePrefs();
    };
    el.querySelectorAll('input[type=checkbox]').forEach((inp) => {
      inp.onchange = () => {
        const k = inp.dataset.pal;
        if (k === 'snap') { this.app.prefs.gridSnap = inp.checked; this.app.savePrefs(); return; }
        this._palSet(k, inp.checked);
      };
    });
    const step = el.querySelector('[data-pal=step]');
    step.onchange = () => { const v = this.app.evalExpr(step.value); if (v > 0) { this.app.prefs.gridStep = v; this.app.savePrefs(); } else step.value = this.app.prefs.gridStep || 1; };
    el.querySelector('[data-pal=look]').onclick = () => this.lookAt();
    el.addEventListener('keydown', (ev) => { ev.stopPropagation(); if (ev.key === 'Enter' || ev.key === 'Escape') ev.target.blur(); });
    el.addEventListener('pointerdown', (ev) => ev.stopPropagation());
    host.appendChild(el);
    this._palEl = el;
    this._palApply();
  }

  // keepSlice: re-opening (Look at sketch) keeps the slice state
  _palClose(keepSlice) {
    if (this._palEl) { this._palEl.remove(); this._palEl = null; }
    this.viewer.labels.classList.remove('pal-hide-dims', 'pal-hide-glyphs');
    if (!keepSlice) this._palSlice(false);
  }

  _palApply() {
    if (!this.active) return;
    this.viewer.labels.classList.toggle('pal-hide-dims', !this._palOn('dims'));
    this.viewer.labels.classList.toggle('pal-hide-glyphs', !this._palOn('glyphs'));
    this._palSlice(!!(this.app.prefs.skPal && this.app.prefs.skPal.slice));
    this.render();
  }

  // Slice: clip the bodies in front of the sketch plane (a three.js clipping plane on the body materials, like Section)
  _palSlice(on) {
    const V = this.viewer;
    if (on && this.basis) {
      if (!this._sliceOn) { this._sliceSaved = V.sectionPlane || null; this._sliceOn = true; }
      const n = this.basis.n.clone().normalize();
      // keep n·(p - o) <= 0 (behind the sketch plane, seen from its front); a hair of slack keeps faces lying on the plane
      V.setSection(new THREE.Plane(n.clone().negate(), n.dot(this.basis.o) + 1e-4));
    } else if (this._sliceOn) {
      this._sliceOn = false;
      V.setSection(this._sliceSaved || null);
      this._sliceSaved = null;
    }
  }

  // camera normal to the sketch, framing its content
  lookAt() {
    if (!this.active) return;
    const pts = Object.values(this.f.points);
    let cu = 0, cv = 0, span = 120;
    if (pts.length) {
      const us = pts.map((p) => p[0]), vs = pts.map((p) => p[1]);
      for (const e of this.f.entities) if (e.type === 'circle' && this.f.points[e.c]) { const c = this.f.points[e.c]; us.push(c[0] - e.r, c[0] + e.r); vs.push(c[1] - e.r, c[1] + e.r); }
      const [u0, u1, v0, v1] = [Math.min(...us, 0), Math.max(...us, 0), Math.min(...vs, 0), Math.max(...vs, 0)];
      cu = (u0 + u1) / 2; cv = (v0 + v1) / 2; span = Math.max(u1 - u0, v1 - v0, 20) * 1.6;
    }
    const dist = span / 2 / Math.tan(THREE.MathUtils.degToRad(this.viewer.persp.fov / 2));
    this.viewer.animateTo(this.basis.n, this.basis.y, to3(this.basis, cu, cv), dist);
  }

  // ---------------------------------------------------------------- tool option panel (chamfer, move / copy, scale)
  // rows: {key, label, type: 'text' (default) | 'check' | 'select' | 'note', value, options: [[v, label]], show(values)}
  // handlers: {onInput(values), onOk(), onCancel(), buttons: ['ok', 'cancel'] (default) | ['close']}
  _panelOpen(title, rows, handlers = {}) {
    this._panelClose();
    const host = this.viewer.canvas.parentElement;
    const el = document.createElement('div');
    el.id = 'sk-tool-panel'; el.className = 'sk-panel sk-tool-panel';
    const values = Object.fromEntries(rows.map((r) => [r.key, r.value]));
    const btns = handlers.buttons || ['ok', 'cancel'];
    el.innerHTML = `<div class="sk-panel-head"><span>${title.toUpperCase()}</span></div><div class="sk-panel-body"></div>
      <div class="sk-panel-btns">${btns.map((b) => `<button class="sk-btn${b === 'ok' ? ' primary' : ''}" data-b="${b}">${b === 'ok' ? 'OK' : b === 'cancel' ? 'Cancel' : 'Close'}</button>`).join('')}</div>`;
    const body = el.querySelector('.sk-panel-body');
    for (const r of rows) {
      const row = document.createElement('label');
      row.className = 'sk-row' + (r.type === 'check' ? ' sk-check' : '');
      row.dataset.key = r.key;
      let inp;
      if (r.type === 'check') { inp = document.createElement('input'); inp.type = 'checkbox'; inp.checked = !!r.value; }
      else if (r.type === 'select') { inp = document.createElement('select'); inp.innerHTML = r.options.map(([v, l]) => `<option value="${v}">${l}</option>`).join(''); inp.value = r.value; }
      else if (r.type === 'note') { inp = document.createElement('span'); inp.className = 'sk-note'; inp.textContent = r.value; }
      else { inp = document.createElement('input'); inp.type = 'text'; inp.value = r.value; }
      inp.dataset.k = r.key;
      const lab = document.createElement('span'); lab.textContent = r.label;
      if (r.type === 'check') row.append(inp, lab); else row.append(lab, inp);
      body.appendChild(row);
      if (r.type === 'note') continue;
      const upd = () => {
        values[r.key] = r.type === 'check' ? inp.checked : inp.value;
        this._panelShowRows();
        if (handlers.onInput) handlers.onInput({ ...values });
      };
      inp.addEventListener(r.type === 'check' || r.type === 'select' ? 'change' : 'input', upd);
    }
    el.addEventListener('keydown', (ev) => {
      ev.stopPropagation();
      if (ev.key === 'Enter') { ev.preventDefault(); if (ev.target.blur) ev.target.blur(); if (handlers.onOk) handlers.onOk(); }
      else if (ev.key === 'Escape') { ev.preventDefault(); if (handlers.onCancel) handlers.onCancel(); }
    });
    el.addEventListener('pointerdown', (ev) => ev.stopPropagation());
    el.querySelectorAll('[data-b]').forEach((b) => {
      b.onclick = () => { if (b.dataset.b === 'ok') { if (handlers.onOk) handlers.onOk(); } else if (handlers.onCancel) handlers.onCancel(); };
    });
    host.appendChild(el);
    this._panel = { el, rows, values };
    this._panelShowRows();
    return el;
  }

  _panelShowRows() {
    const p = this._panel; if (!p) return;
    for (const r of p.rows) if (r.show) p.el.querySelector(`.sk-row[data-key="${r.key}"]`).style.display = r.show(p.values) ? '' : 'none';
  }

  // set a field from code (not while the user is typing in it)
  _panelSet(key, value) {
    const p = this._panel; if (!p) return;
    const inp = p.el.querySelector(`[data-k="${key}"]`); if (!inp) return;
    if (inp.tagName === 'SPAN') { inp.textContent = value; return; }
    if (document.activeElement === inp) return;
    if (inp.type === 'checkbox') inp.checked = !!value; else inp.value = value;
    p.values[key] = value;
  }

  // focus the first text field (optionally replacing its text by a typed character); false when there is no panel
  _panelFocusFirst(ch) {
    const p = this._panel; if (!p) return false;
    const inp = [...p.el.querySelectorAll('input[type=text]')].find((i) => i.closest('.sk-row').style.display !== 'none');
    if (!inp) return false;
    inp.focus();
    if (ch !== undefined) { inp.value = ch; inp.dispatchEvent(new Event('input')); inp.setSelectionRange(1, 1); } else inp.select();
    return true;
  }

  _panelClose() {
    if (this._panel) { this._panel.el.remove(); this._panel = null; }
  }
}
