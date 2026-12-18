// DRAWING annotations (Stage 6B): dimensions, ordinate sets, hole callouts, notes, centre marks / lines, mixed onto
// DrawingMode (installDims). The server lays every annotation out on the projected lines (POST /api/drawing/annotate,
// cad/drawing/annotate.py documents the format), so the sheet, the tool preview and the PDF / DXF / SVG export are the
// same drawing. Annotations store the names of the lines they measure (edge `ft` / silhouette `tag`) plus a model-plane
// point `q`; after a model change they re-find their lines and show the new value, or turn red (orphaned) with
// "Reattach" in their context menu. Editing an annotation never rebuilds the model (one undo step each).
//
// Tools (this.tool): 'dim' (M) pick a line / point / circle, maybe a second one, move the label, click to place
// (Tab on a circle toggles radius / diameter); 'ordinate' pick the base edge / point, place its 0, then click points;
// 'callout' pick a hole circle (or a hole wall outline), click to place; 'note' click an edge for a leader or the
// sheet, then type the text; 'centermark' a circle = mark, two circles / lines = centre line; 'reattach' re-pick the
// geometry of an orphaned annotation. A new label position is sent as `at` (sheet mm); the server answers with the
// associative placement `off`, which replaces it (no extra undo step).
import { api } from '../api.js';
import { isDeleteKey } from '../platform.js';

const esc = (s) => String(s ?? '').replace(/[&<>"]/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]));
const ANN_TOOLS = new Set(['dim', 'ordinate', 'callout', 'note', 'centermark', 'reattach', 'balloon']);
const PV = '__pv';
const sub = (a, b) => [a[0] - b[0], a[1] - b[1]];
const len = (a) => Math.hypot(a[0], a[1]);
const unit = (a) => { const n = len(a); return n > 1e-12 ? [a[0] / n, a[1] / n] : [1, 0]; };
const r6 = (x) => Math.round(x * 1e6) / 1e6;
const HINTS = {
  dim: 'Dimension: pick a line, point or circle (then optionally a second one), move the label and click to place. Tab: radius / diameter. Esc: done',
  ordinate: 'Ordinate: pick the base edge or point, click to place its 0, then click the points to measure. Esc: done',
  callout: 'Hole callout: pick a hole edge, then click to place the text. Esc: done',
  note: 'Note: click an edge for a leader (or empty sheet for none), then where the text goes',
  centermark: 'Centre mark: pick a circle (mark) or two circles / lines (centre line). Esc: done',
  balloon: 'Balloon: click a component in a view, then click where the balloon goes. Esc: done',
  reattach: 'Reattach: pick the new geometry for the orphaned annotation (Esc: cancel)',
};
const TOL_KINDS = [['none', 'None'], ['sym', '± Symmetric'], ['dev', 'Deviation'], ['limits', 'Limits'], ['fit', 'Fit class (ISO 286)']];

export const DimsMixin = {
  // ---------------------------------------------------------------- data
  annotations() { const s = this.sheet(); return (s && s.annotations) || []; },
  annotation(id) { return this.annotations().find((a) => a.id === id) || null; },
  annRes(id) {
    if (!this.ann) return null;
    if (id && id.startsWith('auto:')) return (this.ann.auto || []).find((m) => m.id === id) || null;
    return (this.ann.annotations || {})[id] || null;
  },
  nextAnnId() { const used = new Set(this.annotations().map((a) => a.id)); let k = 1; while (used.has('n' + k)) k++; return 'n' + k; },

  async requestAnnots() {
    if (!this.active || !this.cur || !this.sheet()) return;
    const seq = this._annSeq = (this._annSeq || 0) + 1;
    const cur = { ...this.cur };
    try {
      const r = await api.post('/api/drawing/annotate', { project: this.project, drawing: cur.did, sheet: cur.sid, asm: this.tool === 'balloon' });
      if (seq !== this._annSeq || !this.active || !this.cur || this.cur.did !== cur.did) return;
      this.ann = r;
      // a label placed with `at` gets its associative placement `off` from the server (same undo step)
      let dirty = false;
      for (const a of this.annotations()) {
        const x = r.annotations[a.id];
        if (x && x.off && a.at && (a.kind === 'dim' || a.kind === 'callout' || a.kind === 'balloon')) { a.off = x.off; delete a.at; dirty = true; }
      }
      if (dirty) this.app.scheduleSave();
    } catch (e) { this.app.toast('Annotations failed: ' + e.message, 'err'); }
    this.render();
  },

  // tool / drag preview: the server lays out the annotation as it would be placed (one request in flight)
  previewAnnot(a) {
    this._pvWant = a;
    if (this._pvBusy) return;
    const run = async () => {
      const want = this._pvWant; this._pvWant = null;
      if (!want) { this._pvBusy = false; return; }
      this._pvBusy = true;
      try {
        const r = await api.post('/api/drawing/annotate', { project: this.project, drawing: this.cur.did, sheet: this.cur.sid, extra: [want] });
        if (this._pvCancel) { this._pvCancel = false; } else { this.annPv = r.annotations[want.id] || null; this._pvDraw(); }
      } catch { /* ignore: next move retries */ }
      this._pvBusy = false;
      if (this._pvWant) run();
    };
    run();
  },
  clearPreview() { this.annPv = null; this._pvWant = null; if (this._pvBusy) this._pvCancel = true; this._pvDraw(); },

  // ---------------------------------------------------------------- picking projected geometry
  viewCtx(vid) {
    const r = this.res[vid];
    if (!r || r.error || !r.c2) return null;
    return { at: r.at, s: r.scale, c2: r.c2, toModel: (p) => [r6((p[0] - r.at[0]) / r.scale + r.c2[0]), r6((p[1] - r.at[1]) / r.scale + r.c2[1])] };
  },

  // nearest named line / circle / end point / centre at sheet point p: {vid, ln, on, p, geo}
  pickGeo(p, want) {
    const ok = (on) => !want || want.includes(on);
    const tol = 7 / this.pxPerMm();
    let pt = null, cv = null;
    for (const v of this.views()) {
      const r = this.res[v.id]; if (!r || r.error || !r.c2) continue;
      for (const k of ['visible', 'hidden', 'tangent']) {
        for (const ln of r[k] || []) {
          if (!ln.ft && !ln.tag) continue;
          const g = ln.g;
          if (g && (g.t === 'circle' || g.t === 'arc')) {
            const dc = len(sub(p, g.c));
            if (ok('center') && dc < tol && (!pt || dc < pt.d)) pt = { d: dc, vid: v.id, ln, on: 'center', p: g.c };
            let inSpan = true;
            if (g.t === 'arc') { const a = (Math.atan2(p[1] - g.c[1], p[0] - g.c[0]) * 180 / Math.PI - g.a0 + 720) % 360; inSpan = a <= ((g.a1 - g.a0) % 360 + 360) % 360 + 1e-6; }
            const dr = Math.abs(dc - g.r);
            if (ok('circle') && inSpan && dr < tol && (!cv || dr < cv.d)) cv = { d: dr, vid: v.id, ln, on: 'circle', p };
            continue;
          }
          if (ln.p.length !== 2 && !(g && g.t === 'line')) continue;
          const a = ln.p[0], b = ln.p[ln.p.length - 1];
          if (ok('end')) for (const e of [a, b]) { const de = len(sub(p, e)); if (de < tol && (!pt || de < pt.d)) pt = { d: de, vid: v.id, ln, on: 'end', p: e }; }
          if (ok('line')) {
            const ab = sub(b, a), L2 = ab[0] * ab[0] + ab[1] * ab[1];
            const t = L2 < 1e-12 ? 0 : Math.max(0, Math.min(1, ((p[0] - a[0]) * ab[0] + (p[1] - a[1]) * ab[1]) / L2));
            const dl = len(sub(p, [a[0] + ab[0] * t, a[1] + ab[1] * t]));
            if (dl < tol && (!cv || dl < cv.d - 1e-9 || (cv.on === 'circle' && dl < cv.d))) cv = { d: dl, vid: v.id, ln, on: 'line', p };
          }
        }
      }
    }
    const hit = pt || cv;
    if (!hit) return null;
    hit.geo = this.geoOf(hit);
    return hit;
  },

  geoOf(h) {
    const g = h.ln.g;
    if (h.on === 'circle') return { t: 'circle', c: g.c, r: g.r, arc: g.t === 'arc' };
    if (h.on === 'center') return { t: 'point', p: g.c, circle: true };
    if (h.on === 'end') return { t: 'point', p: h.p };
    const a = h.ln.p[0], b = h.ln.p[h.ln.p.length - 1];
    let d = unit(sub(b, a)); if (d[0] < -1e-9 || (Math.abs(d[0]) < 1e-9 && d[1] < 0)) d = [-d[0], -d[1]];
    return { t: 'line', a, b, d };
  },

  // the stored reference of a pick (cad/drawing/annotate.make_ref does the same)
  makeRef(h) {
    const vc = this.viewCtx(h.vid), ln = h.ln, g = ln.g;
    const ref = ln.ft ? { ft: [...ln.ft] } : { tag: ln.tag };
    ref.on = h.on;
    if ((h.on === 'circle' || h.on === 'center') && g && g.c) { ref.q = vc.toModel(g.c); ref.r = r6(g.r / vc.s); return ref; }
    let a = ln.p[0], b = ln.p[ln.p.length - 1];
    const ka = [Math.round(a[0] * 100), Math.round(a[1] * 100)], kb = [Math.round(b[0] * 100), Math.round(b[1] * 100)];
    if (ka[0] > kb[0] || (ka[0] === kb[0] && ka[1] > kb[1])) [a, b] = [b, a];
    const m = [(a[0] + b[0]) / 2, (a[1] + b[1]) / 2];
    ref.q = vc.toModel(m);
    const qa = vc.toModel(a); ref.qd = [r6(ref.q[0] - qa[0]), r6(ref.q[1] - qa[1])];
    if (h.on === 'end') {
      ref.end = len(sub(h.p, a)) <= len(sub(h.p, b)) ? 0 : 1;
      ref.q = vc.toModel(ref.end ? b : a); delete ref.qd;
    }
    return ref;
  },

  // ---------------------------------------------------------------- tools
  runAnnot(name) {
    if (name === 'drawing_partslist') { this.addPartsList(); return true; }
    if (name === 'drawing_balloon') { this.startBalloon(); return true; }
    if (name === 'drawing_autoballoon') { this.autoBalloon(); return true; }
    const t = { drawing_dim: 'dim', drawing_ordinate: 'ordinate', drawing_callout: 'callout', drawing_note: 'note', drawing_centermark: 'centermark' }[name];
    if (!t) return false;
    if (this.tool === t) { this.setTool(null); return true; }
    this.annSel = null;
    this.setTool(t, { picks: [] });
    return true;
  },
  annotHint(t) { return HINTS[t] || ''; },
  isAnnTool() { return ANN_TOOLS.has(this.tool); },

  // the annotation the current dimension picks would make (null = not enough picks yet)
  dimFromPicks(picks, cursor) {
    const st = this.toolState || {};
    const vid = picks[0].vid;
    const base = { kind: 'dim', view: vid };
    const g0 = picks[0].geo;
    if (picks.length === 1) {
      if (g0.t === 'circle') {
        const type = st.radial || (g0.arc ? 'radius' : 'diameter');
        return { ...base, type, refs: [this.makeRef({ ...picks[0], on: 'circle' })] };
      }
      if (g0.t !== 'line') return null;
      const o = this.orientFor([g0.a, g0.b], cursor, g0);
      return { ...base, ...o, refs: [this.makeRef(picks[0])] };
    }
    const g1 = picks[1].geo;
    const refs = picks.map((h) => this.makeRef(h.on === 'circle' ? { ...h, on: 'center' } : h));
    if (g0.t === 'line' && g1.t === 'line') {
      const cr = g0.d[0] * g1.d[1] - g0.d[1] * g1.d[0];
      if (Math.abs(cr) > 0.01) return { ...base, type: 'angle', refs };
      return { ...base, ...this.orientOfLine(g0), refs };
    }
    const ln = g0.t === 'line' ? g0 : g1.t === 'line' ? g1 : null;
    if (ln) return { ...base, ...this.orientOfLine(ln), refs };
    const P = (g) => (g.t === 'circle' ? g.c : g.p);
    return { ...base, ...this.orientFor([P(g0), P(g1)], cursor), refs };
  },
  orientOfLine(g) {
    if (Math.abs(g.d[0]) < 0.01) return { type: 'linear', orient: 'h' };
    if (Math.abs(g.d[1]) < 0.01) return { type: 'linear', orient: 'v' };
    return { type: 'aligned' };
  },
  // horizontal / vertical / aligned from where the cursor is (beside the points: vertical; above / below: horizontal)
  orientFor(pts, c, line) {
    if (line && Math.abs(line.d[1]) < 0.01) return { type: 'linear', orient: 'h' };
    if (line && Math.abs(line.d[0]) < 0.01) return { type: 'linear', orient: 'v' };
    if (!c) return { type: 'aligned' };
    const xs = pts.map((p) => p[0]), ys = pts.map((p) => p[1]);
    const inX = c[0] > Math.min(...xs) && c[0] < Math.max(...xs), inY = c[1] > Math.min(...ys) && c[1] < Math.max(...ys);
    if (inX && !inY) return { type: 'linear', orient: 'h' };
    if (inY && !inX) return { type: 'linear', orient: 'v' };
    if (Math.abs(ys[0] - ys[1]) < 0.01) return { type: 'linear', orient: 'h' };
    if (Math.abs(xs[0] - xs[1]) < 0.01) return { type: 'linear', orient: 'v' };
    return { type: 'aligned' };
  },

  // the annotation under construction for the cursor position (preview / commit)
  toolAnnotation(cursor) {
    const st = this.toolState || {}, picks = st.picks || [];
    if (!picks.length) return null;
    const at = [r6(cursor[0]), r6(cursor[1])];
    if (this.tool === 'dim') { const a = this.dimFromPicks(picks, cursor); return a && { ...a, at }; }
    if (this.tool === 'callout') return { kind: 'callout', view: picks[0].vid, ref: this.makeRef({ ...picks[0], on: picks[0].on === 'center' ? 'circle' : picks[0].on }), at };
    if (this.tool === 'ordinate') {
      const b = picks[0];
      const orient = st.orient || this.ordOrient(b.geo, cursor);
      const a = { kind: 'dim', type: 'ordinate', view: b.vid, orient, refs: [this.makeRef(b)] };
      return { ...a, at };
    }
    return null;
  },
  ordOrient(g, c) {
    if (g.t === 'line') { if (Math.abs(g.d[0]) < 0.01) return 'h'; if (Math.abs(g.d[1]) < 0.01) return 'v'; }
    const p = g.t === 'line' ? [(g.a[0] + g.b[0]) / 2, (g.a[1] + g.b[1]) / 2] : g.t === 'circle' ? g.c : g.p;
    return Math.abs(c[1] - p[1]) >= Math.abs(c[0] - p[0]) ? 'h' : 'v';
  },

  addAnnotation(a) {
    const id = this.nextAnnId();
    this.edit(() => { const s = this.sheet(); s.annotations = [...(s.annotations || []), { id, ...a }]; this.annSel = id; }, 'annots');
    return id;
  },

  // pointer down on the sheet: tools first, then annotation selection / drag. true = handled
  annotDown(e, p) {
    if (this.isAnnTool()) { this.toolClick(p, e); return true; }
    if (this.tool) return false;
    const hit = this.hitAnnot(p);
    if (!hit) { if (this.annSel) { this.annSel = null; this.render(); } return false; }
    this.annSel = hit; this.sel = null; this.render();
    const a = this.annotation(hit), r = this.annRes(hit);
    if (a && r && (a.kind === 'note' || (r.anchors && r.anchors.label))) {
      this._adrag = { id: hit, p0: p, moved: false, label: a.kind === 'note' ? (a.at || [0, 0]) : r.anchors.label };
      this.svg.setPointerCapture(e.pointerId);
    }
    return true;
  },

  toolClick(p, e) {
    const st = this.toolState || (this.toolState = { picks: [] });
    st.picks = st.picks || [];
    const t = this.tool;
    if (t === 'reattach') { this.reattachPick(p); return; }
    if (t === 'balloon') { this.balloonClick(p); return; }
    if (t === 'note') {
      if (!st.leader && !st.placed) {
        const h = this.pickGeo(p);
        if (h) { st.leader = h; this.app.setHint('Note: click where the text goes'); this.render(); return; }
      }
      this.noteDialog(null, p, st.leader);
      return;
    }
    if (t === 'centermark') {
      const h = this.pickGeo(p, ['circle', 'line']);
      if (!h) return;
      if (h.on === 'circle' && !st.picks.length) { this.addAnnotation({ kind: 'centermark', view: h.vid, ref: this.makeRef(h) }); return; }
      if (st.picks.length && st.picks[0].vid !== h.vid) return;
      st.picks.push(h);
      if (st.picks.length === 2) {
        const refs = st.picks.map((x) => this.makeRef(x.on === 'circle' ? { ...x, on: 'center' } : x));
        this.addAnnotation({ kind: 'centerline', view: h.vid, refs });
        st.picks = [];
      }
      this.render();
      return;
    }
    if (t === 'ordinate') {
      if (!st.picks.length) {
        const h = this.pickGeo(p, ['line', 'end', 'center']);
        if (h) { st.picks = [h]; this.app.setHint('Ordinate: click to place the base (0) label'); this.render(); }
        return;
      }
      if (!st.level) {   // the base's 0: sets the level of the whole set
        const a = this.toolAnnotation(p);
        st.orient = a.orient; st.set = this.addAnnotation(a);
        st.level = true; this.clearPreview();
        this.app.setHint('Ordinate: click the points to measure from the base (Esc: done)');
        return;
      }
      const h = this.pickGeo(p, ['end', 'center', 'line']);
      if (!h || h.vid !== st.picks[0].vid) return;
      const baseAnn = this.annotation(st.set);
      const ref = this.makeRef(h.on === 'line' ? { ...h, on: 'mid' } : h);
      const a = { kind: 'dim', type: 'ordinate', view: h.vid, orient: st.orient, refs: [baseAnn.refs[0], ref] };
      if (baseAnn.off) a.off = [...baseAnn.off]; else a.at = baseAnn.at;
      this.addAnnotation(a);
      return;
    }
    // dim / callout
    const want = t === 'callout' ? ['circle', 'line'] : null;
    const h = this.pickGeo(p, want);
    const picks = st.picks;
    if (t === 'callout') {
      if (!picks.length) { if (h) { st.picks = [h]; this.render(); } return; }
      this.addAnnotation(this.toolAnnotation(p)); st.picks = []; this.clearPreview(); return;
    }
    if (!picks.length) { if (h) { picks.push(h); this.render(); this.toolPreview(p); } return; }
    const g0 = picks[0].geo;
    const canSecond = h && h.vid === picks[0].vid && picks.length === 1 && g0.t !== 'circle' && !(h.ln === picks[0].ln && h.on === picks[0].on);
    if (canSecond) { picks.push(h); this.render(); this.toolPreview(p); return; }
    const a = this.toolAnnotation(p);
    if (!a) return;   // a single point: needs a second pick
    this.addAnnotation(a);
    this.toolState = { picks: [] }; this.clearPreview(); this.render();
  },

  toolPreview(p) {
    const a = this.toolAnnotation(p);
    if (a) this.previewAnnot({ ...a, id: PV }); else this.clearPreview();
  },

  annotMove(e, p) {
    if (this._adrag && p) {
      const g = this._adrag, d = [p[0] - g.p0[0], p[1] - g.p0[1]];
      if (!g.moved && len(d) * this.pxPerMm() < 3) return true;
      g.moved = true; g.d = d;
      const a = this.annotation(g.id); if (!a) return true;
      const el = this.svg.querySelector(`g.dann[data-aid="${g.id}"]`); if (el) el.classList.add('dragging');
      const np = [r6(g.label[0] + d[0]), r6(g.label[1] + d[1])];
      if (a.kind === 'note') { const x = { ...a, at: np }; this.previewAnnot(x); }
      else { const x = { ...a, at: np }; delete x.off; this.previewAnnot(x); }
      return true;
    }
    if (!this.isAnnTool() || !p) return false;
    if (this.tool === 'balloon') return this.balloonMove(p);
    const st = this.toolState || {};
    this._cursor = p;
    // hover highlight of what a click would pick
    let want = null;
    if (this.tool === 'callout' && !(st.picks || []).length) want = ['circle', 'line'];
    if (this.tool === 'centermark') want = ['circle', 'line'];
    const placing = (this.tool === 'callout' && (st.picks || []).length) || (this.tool === 'ordinate' && (st.picks || []).length && !st.level);
    this._hover = placing ? null : this.pickGeo(p, want);
    this._hoverDraw();
    if (this.tool === 'dim' || placing) this.toolPreview(p);
    return true;
  },

  annotUp() {
    const g = this._adrag; if (!g) return false;
    this._adrag = null;
    if (!g.moved) return true;
    const np = [r6(g.label[0] + g.d[0]), r6(g.label[1] + g.d[1])];
    this.clearPreview();
    this.edit(() => {
      const a = this.annotation(g.id); if (!a) return;
      a.at = np;
      if (a.kind !== 'note') { delete a.off; if (a.kind === 'dim' || a.kind === 'callout') a.manual = true; }   // dragged by hand: never moved by the automatic label separation
    }, 'annots');
    return true;
  },

  // annotation under sheet point p (smallest box first); automatic centre marks only when `auto` (context menu), so a
  // click inside a view still drags the view
  hitAnnot(p, auto) {
    if (!this.ann) return null;
    let best = null, ba = Infinity;
    const all = [...Object.values(this.ann.annotations || {}), ...(auto ? this.ann.auto || [] : [])];
    for (const r of all) {
      const bb = r.bbox; if (!bb) continue;
      if (p[0] < bb[0] - 1 || p[0] > bb[2] + 1 || p[1] < bb[1] - 1 || p[1] > bb[3] + 1) continue;
      // centre marks: only near their lines
      if (r.auto || r.kind === 'centermark' || r.kind === 'centerline') {
        const near = (r.items || []).some((it) => it.p && it.p.length === 2 && segDist(p, it.p[0], it.p[1]) < 4 / this.pxPerMm());
        if (!near) continue;
      }
      const area = (bb[2] - bb[0] + 2) * (bb[3] - bb[1] + 2);
      if (area < ba) { ba = area; best = r.id; }
    }
    return best;
  },

  annotKey(e) {
    if (e.key === 'Escape' && this.isAnnTool()) {
      const st = this.toolState || {};
      if (this.tool === 'dim' && (st.picks || []).length) { this.toolState = { picks: [], radial: st.radial }; this.clearPreview(); this.render(); return true; }
      this.setTool(null); this.clearPreview(); return true;
    }
    if (e.key === 'Tab' && this.tool === 'dim') {
      const st = this.toolState || {}; const g = st.picks && st.picks[0] && st.picks[0].geo;
      if (g && g.t === 'circle') {
        const cur = st.radial || (g.arc ? 'radius' : 'diameter');
        st.radial = cur === 'radius' ? 'diameter' : 'radius';
        if (this._cursor) this.toolPreview(this._cursor);
      }
      return true;
    }
    if (this.annSel && isDeleteKey(e)) { this.deleteAnnot(this.annSel); return true; }
    if (e.key === 'Escape' && this.annSel) { this.annSel = null; this.render(); return true; }
    const k = e.key.toLowerCase();
    if (k === 'm' && !e.altKey && !e.ctrlKey && !e.metaKey && this.sheet()) { this.run('drawing_dim'); return true; }
    return false;
  },

  deleteAnnot(id) {
    if (id.startsWith('auto:')) {
      const m = this.annRes(id); if (!m) return;
      this.edit(() => { const s = this.sheet(); s.annotations = [...(s.annotations || []), { id: this.nextAnnId(), kind: 'centermark', view: m.view, key: m.key, hidden: true }]; this.annSel = null; }, 'annots');
      return;
    }
    this.edit(() => { const s = this.sheet(); s.annotations = (s.annotations || []).filter((a) => a.id !== id); this.annSel = null; }, 'annots');
  },

  // ---------------------------------------------------------------- context menus, dialogs
  annotContext(e, p) {
    const id = this.hitAnnot(p, true); if (!id) return false;
    this.annSel = id; this.sel = null; this.render();
    const a = this.annotation(id), r = this.annRes(id);
    const items = [];
    if (id.startsWith('auto:')) {
      items.push(['Remove centre mark', () => this.deleteAnnot(id), 'Delete']);
      items.push(['Centre marks in this view: off', () => this.setStyle(r.view, 'centerMarks', false)]);
    } else {
      if (a.kind === 'dim') items.push(['Edit dimension…', () => this.dimDialog(id)]);
      if (a.kind === 'callout') items.push(['Edit callout text…', () => this.calloutDialog(id)]);
      if (a.kind === 'note') items.push(['Edit note…', () => this.noteDialog(id)]);
      if (a.kind === 'balloon') {
        items.push(['Add a component to this balloon…', () => this.startStack(id)]);
        if ((a.stack || []).length) items.push(['Remove the last component from the stack', () => this.edit(() => { a.stack = a.stack.slice(0, -1); if (!a.stack.length) delete a.stack; }, 'annots')]);
      }
      if (a.kind !== 'balloon' && a.kind !== 'partslist' && (a.kind !== 'note' || a.leader)) items.push([r && r.status === 'orphaned' ? 'Reattach (orphaned)…' : 'Reattach…', () => this.startReattach(id)]);
      items.push(null, ['Delete', () => this.deleteAnnot(id), 'Delete']);
    }
    this.app.popMenu(items, e.clientX, e.clientY);
    return true;
  },

  annotViewItems(id) {
    const v = this.view(id); if (!v) return [];
    const st = this.inheritedStyle(v);
    const pict = v.kind === 'iso' || (v.kind === 'projected' && !['right', 'left', 'top', 'bottom'].includes(v.side));
    const on = st.centerMarks === undefined ? !pict : !!st.centerMarks;
    const hidden = this.annotations().filter((a) => a.kind === 'centermark' && a.hidden && a.view === id);
    const out = [[`Centre marks: ${on ? 'on' : 'off'}`, () => this.setStyle(id, 'centerMarks', !on)]];
    if (hidden.length) out.push([`Restore ${hidden.length} removed centre mark${hidden.length > 1 ? 's' : ''}`, () => this.edit(() => { const s = this.sheet(); s.annotations = s.annotations.filter((a) => !hidden.includes(a)); }, 'annots')]);
    return out;
  },

  dimDialog(id) {
    const a = this.annotation(id), r = this.annRes(id); if (!a) return;
    const tol = a.tol || { kind: 'none' };
    const body = document.createElement('div'); body.className = 'dw-dimdlg';
    body.innerHTML = `
      <div class="field"><label>Value</label><input type="text" readonly value="${esc(r && r.value != null ? (+r.value.toFixed(4)) : '')}"></div>
      <div class="field"><label>Text</label><input type="text" data-k="text" value="${esc(a.text || '<>')}" title="&lt;&gt; = the measured value"></div>
      <div class="field"><label>Precision</label><select data-k="prec"><option value="">Auto</option>${[0, 1, 2, 3].map((n) => `<option value="${n}"${a.prec === n ? ' selected' : ''}>${n} decimals</option>`).join('')}</select></div>
      <div class="field"><label>Tolerance</label><select data-k="tol">${TOL_KINDS.map(([k, l]) => `<option value="${k}"${(tol.kind || 'none') === k ? ' selected' : ''}>${l}</option>`).join('')}</select></div>
      <div class="field" data-show="sym dev limits"><label>Upper</label><input type="text" data-k="upper" value="${esc(tol.upper ?? '0.1')}"></div>
      <div class="field" data-show="dev limits"><label>Lower</label><input type="text" data-k="lower" value="${esc(tol.lower ?? '-0.1')}"></div>
      <div class="field" data-show="fit"><label>Fit class</label><input type="text" data-k="fit" value="${esc(tol.fit || 'H7')}" placeholder="H7, g6, K7 …"></div>
      <div class="dlg-note">&lt;&gt; stands for the measured value (with Ø / R). The value always comes from the model.</div>`;
    const q = (k) => body.querySelector(`[data-k="${k}"]`);
    const sync = () => body.querySelectorAll('[data-show]').forEach((el) => el.classList.toggle('hidden', !el.dataset.show.split(' ').includes(q('tol').value)));
    q('tol').onchange = sync; sync();
    this.app.modal('Dimension', body, [['Cancel', () => true], ['OK', () => {
      this.edit(() => {
        const t = q('text').value.trim();
        if (!t || t === '<>') delete a.text; else a.text = t;
        const pr = q('prec').value; if (pr === '') delete a.prec; else a.prec = +pr;
        const k = q('tol').value;
        if (k === 'none') delete a.tol;
        else a.tol = { kind: k, ...(k !== 'fit' ? { upper: q('upper').value.trim() } : {}), ...(k === 'dev' || k === 'limits' ? { lower: q('lower').value.trim() } : {}), ...(k === 'fit' ? { fit: q('fit').value.trim() } : {}) };
      }, 'annots');
      return true;
    }, 'primary']]);
  },

  calloutDialog(id) {
    const a = this.annotation(id), r = this.annRes(id); if (!a) return;
    const body = document.createElement('div');
    body.innerHTML = `<div class="field"><label>Text</label><textarea data-k="text" rows="3" style="width:100%">${esc(a.text || '<>')}</textarea></div>
      <div class="dlg-note">&lt;&gt; = the text from the hole feature: ${esc(r && r.lines ? r.lines.join(' / ') : '')}</div>`;
    this.app.modal('Hole Callout', body, [['Cancel', () => true], ['OK', () => {
      const t = body.querySelector('[data-k=text]').value.trim();
      this.edit(() => { if (!t || t === '<>') delete a.text; else a.text = t; }, 'annots');
      return true;
    }, 'primary']]);
  },

  noteDialog(id, p, leader) {
    const a = id ? this.annotation(id) : null;
    const body = document.createElement('div');
    body.innerHTML = `<div class="field"><label>Text</label><textarea id="dw-note-text" rows="3" style="width:100%">${esc(a ? a.text : '')}</textarea></div>`;
    const done = () => { if (!id) { this.toolState = { picks: [] }; this.setTool(null); } };
    this.app.modal(id ? 'Edit Note' : 'Note', body, [['Cancel', () => { done(); return true; }], ['OK', () => {
      const t = body.querySelector('#dw-note-text').value;
      if (id) this.edit(() => { a.text = t; }, 'annots');
      else if (t.trim()) this.addAnnotation({ kind: 'note', text: t, at: [r6(p[0]), r6(p[1])], leader: leader ? { view: leader.vid, ref: this.makeRef(leader) } : null });
      done();
      return true;
    }, 'primary']]);
    setTimeout(() => { const ta = body.querySelector('#dw-note-text'); if (ta) ta.focus(); }, 30);
  },

  // ---------------------------------------------------------------- reattach
  startReattach(id) {
    const a = this.annotation(id); if (!a) return;
    const n = a.kind === 'note' ? 1 : (a.refs ? a.refs.length : 1);
    this.setTool('reattach', { id, n, picks: [] });
  },
  reattachPick(p) {
    const st = this.toolState, a = this.annotation(st.id); if (!a) { this.setTool(null); return; }
    const old = a.kind === 'note' ? a.leader.ref : (a.refs ? a.refs[st.picks.length] : a.ref);
    const want = old && (old.on === 'circle' ? ['circle'] : old.on === 'center' ? ['center', 'circle'] : old.on === 'end' || old.on === 'mid' ? ['end', 'center'] : ['line']);
    const h = this.pickGeo(p, want);
    if (!h) return;
    if (st.picks.length && h.vid !== st.picks[0].vid) return;
    st.picks.push(h);
    if (st.picks.length < st.n) { this.render(); return; }
    const refs = st.picks.map((x, i) => {
      const o = a.kind === 'note' ? a.leader.ref : (a.refs ? a.refs[i] : a.ref);
      const on = o && o.on === 'center' && x.on === 'circle' ? 'center' : (o && o.on === 'mid' && x.on === 'line') ? 'mid' : x.on;
      return this.makeRef({ ...x, on });
    });
    this.edit(() => {
      if (a.kind === 'note') a.leader = { view: st.picks[0].vid, ref: refs[0] };
      else { a.view = st.picks[0].vid; if (a.refs) a.refs = refs; else a.ref = refs[0]; }
    }, 'annots');
    this.setTool(null);
    this.app.toast('Reattached', 'ok');
  },

  // ---------------------------------------------------------------- drawing
  annItemSvg(it, Y) {
    const col = it.color ? ` style="stroke:${it.color};fill:${it.t === 'text' || it.t === 'poly' ? it.color : 'none'}"` : '';
    if (it.t === 'dim') return '';
    if (it.t === 'text') {
      const rot = it.rot ? ` transform="rotate(${-it.rot} ${it.p[0]} ${Y(it.p[1])})"` : '';
      return `<text x="${it.p[0]}" y="${Y(it.p[1])}" font-size="${(it.h / 0.716).toFixed(3)}" text-anchor="${it.anchor || 'start'}"${rot}${it.color ? ` style="fill:${it.color};stroke:none"` : ''}>${esc(it.s)}</text>`;
    }
    if (it.t === 'circle') return `<circle cx="${it.c[0]}" cy="${Y(it.c[1])}" r="${it.r}" stroke-width="${it.w}"${it.fill ? ` style="fill:${it.color || 'currentColor'}"` : (it.color ? ` style="stroke:${it.color};fill:none"` : '')}/>`;
    if (it.t === 'poly') return `<polygon class="a-fill" points="${it.p.map((q) => `${q[0]},${Y(q[1])}`).join(' ')}"${col}/>`;
    const da = it.dash === 'center' ? ' stroke-dasharray="8 1 1 1"' : '';
    if (it.t === 'geo' && it.g && it.g.t === 'arc') {
      const g = it.g, a0 = g.a0 * Math.PI / 180, a1 = g.a1 * Math.PI / 180, sw = ((g.a1 - g.a0) % 360 + 360) % 360;
      const p0 = [g.c[0] + g.r * Math.cos(a0), g.c[1] + g.r * Math.sin(a0)], p1 = [g.c[0] + g.r * Math.cos(a1), g.c[1] + g.r * Math.sin(a1)];
      return `<path d="M ${p0[0].toFixed(4)} ${Y(p0[1])} A ${g.r} ${g.r} 0 ${sw > 180 ? 1 : 0} 0 ${p1[0].toFixed(4)} ${Y(p1[1])}" stroke-width="${it.w}"${da}${col}/>`;
    }
    return `<polyline points="${it.p.map((q) => `${q[0]},${Y(q[1])}`).join(' ')}" stroke-width="${it.w}"${da}${col}/>`;
  },

  annotSvg() {
    if (!this.ann) return '<g id="dw-ann"></g><g id="dw-annpv"></g><g id="dw-hover"></g>';
    const H = this.sheetSize()[1], Y = (y) => +(H - y).toFixed(4);
    const out = ['<g id="dw-ann">'];
    const known = new Set(this.views().map((v) => v.id));
    const group = (r, extra) => {
      const cls = ['dann', extra || '', r.status !== 'ok' ? 'orph' : '', r.id === this.annSel ? 'sel' : ''].join(' ');
      const tip = r.status !== 'ok' ? `Orphaned: ${r.msg || 'reference lost'} (right-click: Reattach / Delete)` : r.text ? r.text : r.kind;
      out.push(`<g class="${cls}" data-aid="${esc(r.id)}" data-vid="${esc(r.view || '')}" data-kind="${esc(r.kind)}"><title>${esc(tip)}</title>`);
      for (const it of r.items || []) out.push(this.annItemSvg(it, Y));
      if (r.bbox) out.push(`<rect class="dw-abox" x="${r.bbox[0] - 0.8}" y="${Y(r.bbox[3] + 0.8)}" width="${r.bbox[2] - r.bbox[0] + 1.6}" height="${r.bbox[3] - r.bbox[1] + 1.6}"/>`);
      out.push('</g>');
    };
    for (const m of this.ann.auto || []) if (known.has(m.view)) group(m, 'auto');
    for (const a of this.annotations()) { const r = this.ann.annotations[a.id]; if (r) group(r); }
    out.push('</g><g id="dw-annpv"></g><g id="dw-hover"></g>');
    return out.join('');
  },

  _pvDraw() {
    const g = this.svg && this.svg.querySelector('#dw-annpv'); if (!g) return;
    const H = this.sheetSize()[1], Y = (y) => +(H - y).toFixed(4);
    const r = this.annPv;
    if (!r || (!this.isAnnTool() && !this._adrag)) { g.innerHTML = ''; return; }
    g.innerHTML = (r.items || []).map((it) => this.annItemSvg(it, Y)).join('');
  },

  _hoverDraw() {
    const g = this.svg && this.svg.querySelector('#dw-hover'); if (!g) return;
    const H = this.sheetSize()[1], Y = (y) => +(H - y).toFixed(4);
    const out = [];
    const mark = (h, cls) => {
      if (!h) return;
      const ge = h.geo;
      if (ge.t === 'circle') out.push(`<circle class="${cls}" cx="${ge.c[0]}" cy="${Y(ge.c[1])}" r="${ge.r}"/>`);
      else if (ge.t === 'line') out.push(`<line class="${cls}" x1="${ge.a[0]}" y1="${Y(ge.a[1])}" x2="${ge.b[0]}" y2="${Y(ge.b[1])}"/>`);
      else out.push(`<circle class="${cls} pt" cx="${ge.p[0]}" cy="${Y(ge.p[1])}" r="${(3.5 / this.pxPerMm()).toFixed(3)}"/>`);
    };
    const st = this.toolState || {};
    for (const h of st.picks || []) mark(h, 'dw-picked');
    if (st.leader) mark(st.leader, 'dw-picked');
    if (this.isAnnTool()) mark(this._hover, 'dw-hov');
    g.innerHTML = out.join('');
  },
};

function segDist(p, a, b) {
  const ab = sub(b, a), L2 = ab[0] * ab[0] + ab[1] * ab[1];
  const t = L2 < 1e-12 ? 0 : Math.max(0, Math.min(1, ((p[0] - a[0]) * ab[0] + (p[1] - a[1]) * ab[1]) / L2));
  return len(sub(p, [a[0] + ab[0] * t, a[1] + ab[1] * t]));
}

export function installDims(cls) {
  for (const [k, fn] of Object.entries(DimsMixin)) {
    if (k in cls.prototype) throw new Error(`DrawingMode.${k} defined twice`);
    cls.prototype[k] = fn;
  }
}
