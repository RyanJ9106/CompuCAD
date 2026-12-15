// Linked components, instances and the bill of materials (Stage 5C, cad/assembly/linked.py). Mixed into App next
// to ComponentsPart (main.js `Object.assign`); components.js calls the hooks at the end of its menus / delete.
//
// Project format: a linked component `{name, source: {file, parameters?}, position}` (read-only geometry built
// from another project file; its bodies are `<cid>:<source body id>`), an instance `{name, instanceOf: cid,
// position}` (same geometry, own placement; its bodies are `<cid>:<local id>`). The payload's `components[i]`
// carries `source`, `instanceOf`, `status` / `message` (error / warning of the link).
import { api } from '../api.js';

const $ = (s) => document.querySelector(s);
const esc = (s) => String(s ?? '').replace(/[&<>"]/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]));

export const LinkedPart = {
  // ---------------------------------------------------------------- lookups
  payloadComp(cid) { return ((this.payload && this.payload.components) || []).find((c) => c.id === cid) || null; },
  isLinked(cid) { const c = this.project.components && this.project.components[cid]; return !!(c && c.source && c.source.file && !c.instanceOf); },
  isInstance(cid) { const c = this.project.components && this.project.components[cid]; return !!(c && c.instanceOf); },
  // the original an instance chain ends at
  instanceRoot(cid) {
    const comps = this.project.components || {};
    let cur = cid, n = 0;
    while (comps[cur] && comps[cur].instanceOf && n++ < 50) cur = comps[cur].instanceOf;
    return cur;
  },
  instancesOf(cid) { return Object.keys(this.project.components || {}).filter((k) => k !== cid && this.instanceRoot(k) === cid && this.project.components[k].instanceOf); },
  // bodies of linked components / instances are read-only: features can not use them
  isDerivedBody(bid) {
    const cid = this.bodyComp(bid);
    return !!cid && (this.isLinked(cid) || this.isInstance(cid));
  },
  guardReadOnly(hit) {
    if (!hit || !hit.bodyId || !this.isDerivedBody(hit.bodyId)) return false;
    const cid = this.bodyComp(hit.bodyId), inst = this.isInstance(cid);
    this.toast(inst ? 'This is an instance: edit the original component instead' : 'This body is linked from another file (read-only): use Open Source or Break Link', 'err');
    return true;
  },

  // ---------------------------------------------------------------- insert / duplicate / paste
  async insertLinkedComponent() {
    const r = await api.projects();
    const body = document.createElement('div');
    body.id = 'link-pick';
    const list = r.projects.filter((p) => p.path !== this.path).sort((a, b) => b.mtime - a.mtime);
    if (!list.length) body.innerHTML = '<div class="muted">No other projects to insert.</div>';
    for (const p of list) {
      const d = document.createElement('div'); d.className = 'proj-item'; d.dataset.file = p.path;
      d.innerHTML = `<span>${esc(p.name)}</span><span class="muted">${new Date(p.mtime * 1000).toLocaleString()}</span>`;
      d.onclick = () => { $('#modal-wrap').classList.add('hidden'); this.addLinkedComponent(p.path, p.name); };
      body.appendChild(d);
    }
    this.modal('Insert Component from File', body, [['Close', () => true]]);
  },

  addLinkedComponent(file, name) {
    const cid = this._newCompId();
    const used = new Set(Object.values(this.project.components || {}).map((c) => c.name));
    let nm = name || 'Part', n = 1; while (used.has(nm)) nm = `${name || 'Part'} (${++n})`;
    this._compEdit((comps) => { comps[cid] = { name: nm, source: { file }, grounded: false, position: { t: [0, 0, 0], r: [0, 0, 0] } }; });
    this.toast(`${nm} linked from ${file.split('/').pop()}`, 'ok');
    return cid;
  },

  // size along X of a component's bodies in its own frame (to place a duplicate beside the original)
  _compWidth(cid) {
    let w = 0, lo = Infinity, hi = -Infinity;
    for (const b of this.viewer.bodies.values()) {
      if (this.bodyComp(b.id) !== cid || !b.mesh.geometry.boundingBox) continue;
      lo = Math.min(lo, b.mesh.geometry.boundingBox.min.x); hi = Math.max(hi, b.mesh.geometry.boundingBox.max.x);
    }
    if (hi > lo) w = hi - lo;
    return w;
  },

  // a new instance of component `cid` (the original when `cid` is itself an instance), placed beside it
  duplicateComponent(cid) {
    const comps = this.project.components || {};
    const src = comps[cid]; if (!src) return null;
    const root = this.instanceRoot(cid);
    const nid = this._newCompId();
    const base = (comps[root] && comps[root].name) || root;
    const used = new Set(Object.values(comps).map((c) => c.name));
    let k = 2; while (used.has(`${base} (${k})`)) k++;
    const pos = JSON.parse(JSON.stringify(src.position || { t: [0, 0, 0], r: [0, 0, 0] }));
    const step = this._compWidth(root) + 10;
    if (pos.t && typeof pos.t[0] === 'number') {   // beside the right-most occurrence of this part
      const xs = [root, ...this.instancesOf(root)].map((k) => comps[k].position && comps[k].position.t && comps[k].position.t[0]).filter((x) => typeof x === 'number');
      pos.t[0] = +(Math.max(pos.t[0], ...xs) + step).toFixed(6);
    }
    this._compEdit((cs) => { cs[nid] = { name: `${base} (${k})`, instanceOf: root, grounded: false, position: pos }; });
    this.toast(`${base} (${k}): instance of ${base}`, 'ok');
    return nid;
  },

  copyComponent(cid) { this._compClip = this.instanceRoot(cid); this.toast('Component copied: Paste makes an instance', 'ok'); },
  pasteComponent() {
    const c = this._compClip;
    if (!c || !(this.project.components || {})[c]) { this.toast('Nothing to paste: Copy a component first', 'err'); return null; }
    return this.duplicateComponent(c);
  },

  // ---------------------------------------------------------------- source link
  openComponentSource(cid) {
    const c = this.project.components[cid];
    if (!c || !c.source || !c.source.file) return;
    this.open(c.source.file);
  },

  async breakLink(cid) {
    const c = this.project.components[cid];
    if (!c || !c.source) return;
    if (!confirm(`Break the link of ${c.name || cid} to ${c.source.file}?\nThe bodies are copied into this project (as imported bodies) and no longer follow the source file.`)) return;
    try {
      const r = await api.post('/api/component/break_link', { project: this.project, component: cid });
      this.pushUndo();
      this.project = r.project;
      this.scheduleSave();
      await this.rebuild();
      this.toast(`${c.name || cid}: link broken, bodies copied in`, 'ok');
    } catch (e) { this.toast('Break link failed: ' + e.message, 'err'); }
  },

  // parameter overrides of the source (shown as a small table)
  async linkedParameters(cid) {
    const c = this.project.components[cid];
    if (!c || !c.source) return;
    let params;
    try { params = (await (await fetch('/api/source/params?file=' + encodeURIComponent(c.source.file))).json()).parameters || {}; } catch { params = {}; }
    const ov = { ...(c.source.parameters || {}) };
    const body = document.createElement('div');
    body.id = 'link-params';
    const names = Object.keys(params);
    body.innerHTML = names.length
      ? `<table class="grid"><thead><tr><th>Parameter</th><th>Source value</th><th>Override</th></tr></thead><tbody>${names.map((k) => `<tr><td>${esc(k)}</td><td class="muted">${esc(params[k])}</td><td><input data-p="${esc(k)}" value="${esc(ov[k] ?? '')}" placeholder="(none)" style="width:100%"></td></tr>`).join('')}</tbody></table>`
      : '<div class="muted">The source file has no parameters.</div>';
    this.modal(`Linked parameters: ${c.name || cid}`, body, [['Cancel', () => true], ['OK', () => {
      const out = {};
      body.querySelectorAll('input[data-p]').forEach((i) => { if (i.value.trim()) out[i.dataset.p] = i.value.trim(); });
      this._compEdit((comps) => { if (Object.keys(out).length) comps[cid].source.parameters = out; else delete comps[cid].source.parameters; });
      return true;
    }, 'primary']]);
  },

  // ---------------------------------------------------------------- delete
  // Deleting an original that has instances: a linked original hands its source to the first instance (the
  // instances keep their geometry); an in-project original asks, and then deletes its instances too.
  confirmDeleteComponent(cid) {
    const inst = this.instancesOf(cid);
    if (!inst.length || this.isInstance(cid) || this.isLinked(cid)) return true;
    const names = inst.map((k) => this.project.components[k].name || k).join(', ');
    return confirm(`${this.project.components[cid].name || cid} has ${inst.length} instance${inst.length > 1 ? 's' : ''} (${names}).\nDeleting it deletes them as well. Continue?`);
  },
  deleteInstancesOf(comps, cid) {
    const inst = Object.keys(comps).filter((k) => comps[k].instanceOf && this.instanceRoot(k) === cid);
    if (!inst.length) return;
    if (comps[cid].source) {   // promote the first instance: it becomes the linked original
      const first = inst[0];
      comps[first].source = JSON.parse(JSON.stringify(comps[cid].source));
      delete comps[first].instanceOf;
      for (const k of inst.slice(1)) comps[k].instanceOf = first;
    } else for (const k of inst) { delete comps[k]; if (this.project.activeComponent === k) delete this.project.activeComponent; }
  },

  // ---------------------------------------------------------------- browser tree / menus
  // extra text for a component row: tags + error badge
  componentRowExtra(cid, c) {
    const pc = this.payloadComp(cid) || {};
    const tags = [];
    if (c.instanceOf) tags.push(`<span class="muted ctag" title="Instance of ${esc((this.project.components[c.instanceOf] || {}).name || c.instanceOf)}">instance</span>`);
    else if (c.source && c.source.file) tags.push(`<span class="muted ctag" title="${esc(c.source.file)}">linked</span>`);
    if (pc.status === 'error' || pc.status === 'warning') tags.push(`<span class="tbadge ${pc.status === 'error' ? 'err' : 'warn'} cbadge" title="${esc(pc.message || pc.status)}">&#9888;</span>`);
    return tags.join(' ');
  },

  componentMenuItems(cid) {
    const c = this.project.components[cid];
    const items = [['Duplicate (instance)', () => this.duplicateComponent(cid)], ['Copy', () => this.copyComponent(cid)], ['Drawing of this Component', () => this.drawing.newComponentDrawing(cid)]];
    if (c.source && c.source.file && !c.instanceOf) items.push(['Open Source', () => this.openComponentSource(cid)], ['Linked Parameters…', () => this.linkedParameters(cid)], ['Break Link', () => this.breakLink(cid)]);
    if (c.instanceOf) items.push(['Select Original', () => { const o = this.instanceRoot(cid); const p = this.payloadComp(o); if (p) { this.selection = p.bodies.map((b) => ({ kind: 'body', bodyId: b })); this.viewer.setSelection(this.selection); this.renderBrowser(); this.renderProps(); } }]);
    return items;
  },

  componentsFolderItems() {
    const items = [['Insert Component from File…', () => this.insertLinkedComponent()]];
    if (this._compClip && (this.project.components || {})[this._compClip]) items.push(['Paste Component (instance)', () => this.pasteComponent()]);
    items.push(['Bill of Materials…', () => this.openBom()]);
    return items;
  },

  // ---------------------------------------------------------------- bill of materials
  async openBom() {
    let data;
    try { data = await api.post('/api/bom', { project: this.project }); } catch (e) { this.toast('BOM failed: ' + e.message, 'err'); return null; }
    const fmt = (v, d = 2) => (+v).toLocaleString(undefined, { maximumFractionDigits: d });
    const body = document.createElement('div');
    body.id = 'bom';
    body.innerHTML = `<table class="grid bom"><thead><tr><th>Component</th><th>Count</th><th>Material</th><th>Volume (mm³)</th><th>Mass each (g)</th><th>Total (g)</th><th>Source</th></tr></thead><tbody>${data.rows.map((r) => `<tr data-comp="${esc(r.component)}"><td>${esc(r.name)}${r.status ? ` <span class="tbadge ${r.status === 'error' ? 'err' : 'warn'}" title="${esc(r.message)}">&#9888;</span>` : ''}</td><td class="bom-count">${r.count}</td><td>${esc(r.material)}</td><td>${fmt(r.volume, 1)}</td><td>${fmt(r.mass)}</td><td>${fmt(r.totalMass)}</td><td class="muted">${esc((r.source || '').split(/[\\/]/).pop())}</td></tr>`).join('')}</tbody><tfoot><tr><td><b>Total</b></td><td class="bom-count"><b>${data.totals.count}</b></td><td></td><td>${fmt(data.totals.volume, 1)}</td><td></td><td><b>${fmt(data.totals.mass)}</b></td><td></td></tr></tfoot></table>`;
    this.modal('Bill of Materials', body, [['Export CSV', () => {
      const blob = new Blob([data.csv], { type: 'text/csv' });
      const a = document.createElement('a'); a.href = URL.createObjectURL(blob);
      a.download = `${(this.project.name || 'project').replace(/[^\w\- ]/g, '')} BOM.csv`; a.click();
      setTimeout(() => URL.revokeObjectURL(a.href), 2000);
      this.toast('BOM exported as CSV', 'ok');
      return false;
    }], ['Close', () => true, 'primary']]);
    return data;
  },
};
