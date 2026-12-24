// Break-away fins in the PRINT panel (backend cad/fins.py): the tick box with its status and options, and the fins drawn on the print bed.
// Only choices are stored (project.print.fins), each edit is one undo step and never a rebuild. The layout is shown without waiting: the
// fins come in when /api/print/fins answers, with the layout that has room for them. They are part of the print, never of the model, and
// can't be picked.
import * as THREE from 'three';
import { api, decodeF32, decodeU32 } from '../api.js';
import { disposeObject } from '../viewer/dispose.js';

const esc = (s) => String(s ?? '').replace(/[&<>"]/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]));
const COLOR = 0x17c9bb;

export class Fins {
  constructor(mode) {
    this.mode = mode;
    this.data = null;        // last /api/print/fins answer (without its meshes)
    this.loading = false;
    this.error = '';
    this.group = null;
    this._seq = 0;
  }

  get app() { return this.mode.app; }
  get block() { return (this.app.project.print && this.app.project.print.fins) || {}; }
  get on() { return !!this.block.on; }
  key() { return JSON.stringify((this.app.project.print || {}).fins || null); }

  // the project as the first layout sees it: the fins follow when they are worked out
  without() {
    const p = this.app.project;
    if (!this.on) return p;
    return { ...p, print: { ...p.print, fins: undefined } };
  }

  // ---------------------------------------------------------------- the fins of the current layout
  async load() {
    const seq = ++this._seq;
    this.drawn = this.key();
    if (!this.on) { this.data = null; this.loading = false; this.error = ''; this.clear(); return; }
    this.loading = true; this.error = '';
    this.mode._renderPanel();
    let r = null, error = '';
    try { r = await api.post('/api/print/fins', { project: this.app.project }); } catch (e) { error = e.message; }
    if (seq !== this._seq) return;       // something changed meanwhile: a newer request is on its way
    this.loading = false;
    if (!this.mode.active) return;
    this.error = error;
    this.clear();
    if (r) {
      const { meshes, layout, ...rest } = r;
      this.data = rest;
      this.mode._show(layout);
      this.draw(meshes);
    }
    this.mode._renderPanel();
  }

  draw(meshes) {
    if (!meshes.length) return;
    this.group = new THREE.Group();
    for (const m of meshes) {
      const g = new THREE.BufferGeometry();
      g.setAttribute('position', new THREE.BufferAttribute(decodeF32(m.pos), 3));
      g.setIndex(new THREE.BufferAttribute(decodeU32(m.idx), 1));
      const mesh = new THREE.Mesh(g, new THREE.MeshPhongMaterial({ color: COLOR, flatShading: true, side: THREE.DoubleSide }));
      mesh.raycast = () => {};
      this.group.add(mesh);
    }
    this.app.viewer.scene.add(this.group);
    this.app.viewer.requestRender();
  }

  clear() {
    if (!this.group) return;
    this.app.viewer.scene.remove(this.group);
    disposeObject(this.group);
    this.group = null;
    this.app.viewer.requestRender();
  }

  exit() { this._seq++; this.loading = false; this.clear(); }

  // ---------------------------------------------------------------- choices
  _commit(fn) {
    this.app.pushUndo();
    const pb = this.mode.printBlock(), f = (pb.fins = pb.fins || {});
    fn(f);
    if (f.bodies && !Object.keys(f.bodies).length) delete f.bodies;
    if (!f.on) { delete f.on; if (!Object.keys(f).length) delete pb.fins; }
    this.app.scheduleSave();
    this.mode.refresh();
    this.mode._renderStale();
  }

  // ---------------------------------------------------------------- panel
  html() {
    const on = this.on, d = on ? this.data : null, f = this.block;
    let under = '';
    if (on && this.error) under = `<div class="as-reason as-bad">Could not make fins: ${esc(this.error)}</div>`;
    else if (on && !d) under = '<div class="as-reason"><span class="as-dot"></span>Working out the fins…</div>';
    else if (d) {
      const many = d.parts.length > 1 || d.parts.some((p) => p.off);
      const rows = d.parts.map((p) => {
        const name = many ? `<label class="fn-name"><input type="checkbox" data-fin="part" data-id="${esc(p.id)}"${p.off ? '' : ' checked'}> ${esc(p.name)}</label>` : '';
        return many || p.text !== d.text ? `<div class="fn-part${p.left || p.off ? ' left' : ''}">${name}<span>${esc(p.text)}</span></div>` : '';
      }).join('');
      const left = d.parts.some((p) => p.left || p.off), under_ = d.parts.some((p) => p.fins);
      const auto = this.mode.auto.on && !this.mode.auto.unavailable();
      const note = auto || !under_ ? '' : left ? 'In your slicer, add supports only at the spots that still need them.'
        : 'Switch supports off in your slicer: the fins take their place.';
      const opt = (v, l) => `<option value="${v}"${String(f.gap || '') === v ? ' selected' : ''}>${l}</option>`;
      under = `<div class="fn-box"><div class="fn-status">${this.loading ? '<span class="as-dot"></span>' : ''}<b>${esc(d.text)}</b></div>${rows}
        ${note ? `<div class="fn-note">${note}</div>` : ''}
        ${d.fins || f.gap ? `<div class="fn-opt"><label>Gap under the part</label><select data-fin="gap" data-fk="fin-gap" title="Empty layers between a fin and the part. More = comes off more easily, but the underside gets rougher">${
          opt('', 'Automatic')}${opt('1', '1 layer')}${opt('2', '2 layers')}${opt('3', '3 layers')}</select></div>` : ''}
        ${d.side || f.steady === false ? `<label class="fn-opt" title="Fins on both sides of a tall thin part. It can lean on them, but they are not joined"><input type="checkbox" data-fin="steady"${f.steady === false ? '' : ' checked'}> Steady tall, thin parts</label>` : ''}
      </div>`;
    }
    return `<label class="pp-toggle" title="Thin walls are printed under the overhangs, with a small gap. They pull off by hand; the model is not changed"><input type="checkbox" data-fin="on" data-fk="fin-on"${on ? ' checked' : ''}> Use break-away fins instead of supports</label>${under}`;
  }

  bind(el) {
    el.querySelectorAll('[data-fin]').forEach((c) => {
      const a = c.dataset.fin;
      c.onchange = () => this._commit((f) => {
        if (a === 'on') f.on = c.checked;
        else if (a === 'gap') { if (c.value) f.gap = +c.value; else delete f.gap; }
        else if (a === 'steady') { if (c.checked) delete f.steady; else f.steady = false; }
        else if (a === 'part') { const b = (f.bodies = f.bodies || {}); if (c.checked) delete b[c.dataset.id]; else b[c.dataset.id] = false; }
      });
    });
  }
}
