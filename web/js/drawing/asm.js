// DRAWING assembly features (Stage 6C): parts list table, balloons (manual + auto), per-view component options.
// Mixed onto DrawingMode (installAsm). The server (cad/drawing/asm.py documents the format) lays the table and the balloons
// out like the 6B annotations: `ann.annotations[id]` carries their render items and `ann.asm` = {rows, occ: {occurrence id:
// row key}, items: {row key: item number}}. Balloons store the component (not a line name) and a model-plane point; their
// number always follows the parts list. Edits never rebuild the model (one undo step each).
import { api } from '../api.js';

const r6 = (x) => Math.round(x * 1e6) / 1e6;
const esc = (s) => String(s ?? '').replace(/[&<>"]/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]));
const ROOT_KINDS = new Set(['projected', 'iso', 'section', 'detail']);

export const AsmMixin = {
  // ---------------------------------------------------------------- parts list
  addPartsList() {
    const have = this.annotations().find((a) => a.kind === 'partslist');
    if (have) { this.annSel = have.id; this.render(); this.app.toast('This sheet already has a parts list (drag it to move it)'); return; }
    const id = this.addAnnotation({ kind: 'partslist', at: null });
    this.annSel = id;
  },

  // ---------------------------------------------------------------- component under a sheet point (balloon tool)
  pickComp(p) {
    const asm = this.ann && this.ann.asm; if (!asm) return null;
    const tol = 8 / this.pxPerMm();
    let best = null;
    for (const v of this.views()) {
      const r = this.res[v.id]; if (!r || r.error || !r.c2) continue;
      const boxes = {};
      for (const ln of r.visible || []) {
        const key = asm.occ[ln.b]; if (!key) continue;
        const pts = ln.p;
        for (let i = 0; i + 1 < pts.length; i++) {
          const a = pts[i], b = pts[i + 1], ab = [b[0] - a[0], b[1] - a[1]], L2 = ab[0] * ab[0] + ab[1] * ab[1];
          const t = L2 < 1e-12 ? 0 : Math.max(0, Math.min(1, ((p[0] - a[0]) * ab[0] + (p[1] - a[1]) * ab[1]) / L2));
          const d = Math.hypot(p[0] - a[0] - ab[0] * t, p[1] - a[1] - ab[1] * t);
          if (d < tol && (!best || d < best.d)) best = { d, vid: v.id, key };
        }
        const bb = boxes[key] || (boxes[key] = [1e18, 1e18, -1e18, -1e18]);
        for (const q of pts) { bb[0] = Math.min(bb[0], q[0]); bb[1] = Math.min(bb[1], q[1]); bb[2] = Math.max(bb[2], q[0]); bb[3] = Math.max(bb[3], q[1]); }
        const g = ln.g; if (g && g.c) { bb[0] = Math.min(bb[0], g.c[0] - g.r); bb[1] = Math.min(bb[1], g.c[1] - g.r); bb[2] = Math.max(bb[2], g.c[0] + g.r); bb[3] = Math.max(bb[3], g.c[1] + g.r); }
      }
      if (best && best.vid === v.id) continue;
      // inside the outline: the smallest component box containing the point
      let ba = 1e18, bk = null;
      for (const [key, bb] of Object.entries(boxes)) {
        if (p[0] < bb[0] || p[0] > bb[2] || p[1] < bb[1] || p[1] > bb[3]) continue;
        const a = (bb[2] - bb[0]) * (bb[3] - bb[1]); if (a < ba) { ba = a; bk = key; }
      }
      if (bk && !best) best = { d: 1e9, vid: v.id, key: bk };
    }
    return best;
  },

  targetOfKey(key) { return String(key).startsWith('body:') ? { body: String(key).slice(5) } : { component: key }; },

  balloonFrom(st, cursor) {
    const vc = this.viewCtx(st.vid); if (!vc) return null;
    const tip = st.tip;
    return { kind: 'balloon', view: st.vid, target: this.targetOfKey(st.key), q: vc.toModel(tip), n: this.ann.asm.items[st.key], at: [r6(cursor[0]), r6(cursor[1])] };
  },

  // stacked balloons: several components in one balloon group (the annotation's `stack` list)
  startStack(id) {
    this.annSel = null;
    this.setTool('balloon', { stackFor: id });
    this.app.setHint('Click a component in a view to add it to this balloon (Esc: done)');
    this.requestAnnots();
  },

  balloonClick(p) {
    const st = this.toolState || (this.toolState = {});
    if (st.stackFor) {
      const h = this.pickComp(p), a = this.annotation(st.stackFor);
      if (!h || !a) { this.app.toast('Click a component in a view'); return; }
      const t = this.targetOfKey(h.key), same = (x) => JSON.stringify(x) === JSON.stringify(t);
      if (same(a.target) || (a.stack || []).some(same)) { this.app.toast('That component is already in this balloon'); return; }
      this.edit(() => { a.stack = [...(a.stack || []), t]; }, 'annots');
      this.annSel = a.id; this.setTool(null);
      return;
    }
    if (!st.key) {
      const h = this.pickComp(p);
      if (!h) { this.app.toast('Click a component in a view'); return; }
      Object.assign(st, { key: h.key, vid: h.vid, tip: p });
      this.app.setHint('Balloon: click where the balloon goes (Esc: back)');
      this.render(); return;
    }
    const a = this.balloonFrom(st, p);
    if (a) this.addAnnotation(a);
    this.toolState = {}; this.clearPreview(); this.app.setHint('Balloon: click a component in a view');
    this.render();
  },

  balloonMove(p) {
    const st = this.toolState || {};
    this._cursor = p;
    if (st.key && !st.stackFor) { const a = this.balloonFrom(st, p); if (a) this.previewAnnot({ ...a, id: '__pv' }); }
    return true;
  },

  startBalloon() {
    if (this.tool === 'balloon') { this.setTool(null); return; }
    this.annSel = null;
    this.setTool('balloon', {});
    this.requestAnnots();   // asks for the parts info
  },

  async autoBalloon() {
    const vs = this.views();
    const id = this.sel && this.view(this.sel) ? this.sel : (vs.find((v) => (v.kind || 'base') === 'base') || vs[0] || {}).id;
    if (!id) { this.app.toast('Add a view first'); return; }
    try {
      const r = await api.post('/api/drawing/balloons', { project: this.project, drawing: this.cur.did, sheet: this.cur.sid, balloon_view: id });
      if (!r.balloons.length) { this.app.toast('Every component in this view already has a balloon'); return; }
      this.edit(() => {
        const s = this.sheet(); const list = [...(s.annotations || [])];
        const used = new Set(list.map((a) => a.id)); let k = 1;
        for (const b of r.balloons) { while (used.has('n' + k)) k++; used.add('n' + k); list.push({ id: 'n' + k, ...b }); }
        s.annotations = list;
      }, 'annots');
      this.app.toast(`${r.balloons.length} balloon${r.balloons.length > 1 ? 's' : ''} added`, 'ok');
    } catch (e) { this.app.toast('Auto balloon failed: ' + e.message, 'err'); }
  },

  // ---------------------------------------------------------------- per-view component options
  rootView(v) { let x = v, n = 0; while (x && ROOT_KINDS.has(x.kind) && x.parent && n++ < 20) x = this.view(x.parent) || x; return x; },

  componentsDialog(id) {
    const root = this.rootView(this.view(id)); if (!root) return;
    const comps = this.app.project.components || {};
    const pb = (this.app.payload && this.app.payload.bodyComponent) || {};
    const list = Object.entries(comps).map(([cid, c]) => [cid, c.name || cid]);
    if (Object.values(pb).includes('') || !list.length) list.unshift(['', '(no component)']);
    const src = root.source || {};
    const on = (cid) => (src.components ? src.components.includes(cid) : true) && !(src.hideComponents || []).includes(cid);
    const body = document.createElement('div');
    body.innerHTML = `<div class="dlg-note">Components drawn in this view (and the views made from it).</div>` +
      list.map(([cid, nm]) => `<label class="chk" style="display:block;margin:4px 0"><input type="checkbox" data-c="${esc(cid)}"${on(cid) ? ' checked' : ''}> ${esc(nm)}</label>`).join('') +
      `<label class="chk" style="display:block;margin-top:8px"><input type="checkbox" id="dc-unplaced"${src.unplaced ? ' checked' : ''}> Unplaced (each part in its own frame)</label>`;
    this.app.modal('View Components', body, [['Cancel', () => true], ['OK', () => {
      const off = [...body.querySelectorAll('[data-c]')].filter((i) => !i.checked).map((i) => i.dataset.c);
      const unplaced = body.querySelector('#dc-unplaced').checked;
      this.edit(() => {
        const s = { ...(root.source || {}) }; delete s.components;
        if (off.length) s.hideComponents = off; else delete s.hideComponents;
        if (unplaced) s.unplaced = true; else delete s.unplaced;
        root.source = s;
      }, [root.id, ...this.descendants(root.id)]);
      return true;
    }, 'primary']]);
  },

  // ---------------------------------------------------------------- component drawing (browser row menu)
  async newComponentDrawing(cid) {
    const app = this.app;
    try {
      const r = await api.post('/api/drawing/new', { project: app.project, component: cid, size: 'A3', orientation: 'landscape', projection: 'first' });
      const d = r.drawing;
      const used = new Set(this.drawings().map((x) => x.id)); let k = 1; while (used.has('d' + k)) k++; d.id = 'd' + k;
      app.pushUndo();
      app.project.drawings = [...this.drawings(), d];
      app.scheduleSave();
      this.cur = null;
      if (app.tab !== 'drawing') app.setTab('drawing');
      this.open(d.id);
      app.renderBrowser();
    } catch (e) { app.toast('Drawing failed: ' + e.message, 'err'); }
  },
};

export function installAsm(cls) {
  for (const [k, fn] of Object.entries(AsmMixin)) {
    if (k in cls.prototype) throw new Error(`DrawingMode.${k} defined twice`);
    cls.prototype[k] = fn;
  }
}
