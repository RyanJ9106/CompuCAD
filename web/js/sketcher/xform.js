// Sketcher part (Stage 4E): Move / Copy and Scale of selected sketch geometry. Mixed onto Sketcher.prototype by sketcher.js.
// Move: pick a base point and a target point (two clicks or a drag), or type dX / dY / angle in the panel; Copy keeps the
// originals. Constraints among the moved items are kept; any constraint or dimension that the move would break (to geometry
// that stays) is removed. Scale: pick a base point and type a factor; dimensions on the scaled items scale too.
import { entityPolyline, entityPointIds } from '../viewer.js';
import { C, DIM_TYPES, fmt, sub2, norm2 } from './shared.js';

const TOL = 1e-5;
const dist2 = (a, b) => Math.hypot(a[0] - b[0], a[1] - b[1]);

export class XformPart {
  _xfSel() {
    const ents = this.sel.filter((s) => s.type === 'entity' && this.E(s.id) && !this.E(s.id).projected).map((s) => s.id);
    const pts = this.sel.filter((s) => s.type === 'point' && s.id !== 'O' && this.f.points[s.id]).map((s) => s.id);
    return { ents, pts };
  }

  // point ids that move: every point of the selected curves plus selected points
  _xfMovedPoints(sel = this._xfSel()) {
    const M = new Set(sel.pts);
    for (const id of sel.ents) entityPointIds(this.E(id)).forEach((k) => M.add(k));
    M.delete('O');
    return M;
  }

  _xfStart() {
    const ts = this.ts;
    Object.assign(ts, { phase: 1, dx: 0, dy: 0, ang: 0, k: 1, copy: false, base: null, items: [] });
    const s = this._xfSel();
    if (s.ents.length || (this.tool === 'sk_move' && s.pts.length)) this._xfAdvance();
  }

  _xfAdvance() {
    const ts = this.ts, sel = this._xfSel();
    if (!sel.ents.length && !(this.tool === 'sk_move' && sel.pts.length)) { this.app.toast('Select sketch curves first', 'err'); return; }
    ts.phase = 2;
    // pivot (rotation centre) = centre of the selection's bounding box
    const P = [...this._xfMovedPoints(sel)].map((id) => this.P(id));
    for (const id of sel.ents) { const e = this.E(id); if (e.type === 'circle') { const c = this.P(e.c); P.push([c[0] - e.r, c[1] - e.r], [c[0] + e.r, c[1] + e.r]); } }
    const us = P.map((p) => p[0]), vs = P.map((p) => p[1]);
    ts.pivot = [(Math.min(...us) + Math.max(...us)) / 2, (Math.min(...vs) + Math.max(...vs)) / 2];
    if (this.tool === 'sk_move') {
      this._panelOpen('Move / Copy', [
        { key: 'dx', label: 'ΔX', value: '0' }, { key: 'dy', label: 'ΔY', value: '0' }, { key: 'ang', label: 'Angle (°)', value: '0' },
        { key: 'copy', label: 'Create copy', type: 'check', value: false },
      ], { onInput: (v) => this._xfFromPanel(v), onOk: () => this._xfApply(), onCancel: () => { this.sel = []; this.cancelTool(); this.render(); } });
    } else {
      this._panelOpen('Scale', [
        { key: 'k', label: 'Scale factor', value: '1' },
        { key: 'base', label: 'Point', type: 'note', value: 'click a base point' },
      ], { onInput: (v) => this._xfFromPanel(v), onOk: () => this._xfApply(), onCancel: () => { this.sel = []; this.cancelTool(); this.render(); } });
    }
    this.app.setHint(this._toolHint());
    this.renderPreview();
  }

  _xfFromPanel(v) {
    const ts = this.ts; if (!ts) return;
    const num = (s, d) => { const x = this.app.evalExpr(String(s || '').trim() || String(d)); return Number.isFinite(x) ? x : null; };
    if (this.tool === 'sk_move') {
      const dx = num(v.dx, 0), dy = num(v.dy, 0), ang = num(v.ang, 0);
      if (dx !== null) ts.dx = dx; if (dy !== null) ts.dy = dy; if (ang !== null) ts.ang = ang;
      ts.copy = !!v.copy;
    } else { const k = num(v.k, 1); if (k !== null && k > 0) ts.k = k; }
    this.renderPreview();
  }

  // the transform as a function of a point, from the tool state
  _xfFn() {
    const ts = this.ts;
    if (this.tool === 'sk_scale') { const b = ts.scaleBase || ts.pivot, k = ts.k; return (p) => [b[0] + (p[0] - b[0]) * k, b[1] + (p[1] - b[1]) * k]; }
    const a = ts.ang * Math.PI / 180, ca = Math.cos(a), sa = Math.sin(a), c = ts.pivot;
    return (p) => { const x = p[0] - c[0], y = p[1] - c[1]; return [c[0] + ca * x - sa * y + ts.dx, c[1] + sa * x + ca * y + ts.dy]; };
  }

  _xfHint() {
    const ts = this.ts || {};
    const n = this._xfSel().ents.length + this._xfSel().pts.length;
    if ((ts.phase || 1) === 1) return `Select the curves${this.tool === 'sk_move' ? ' / points' : ''} to ${this.tool === 'sk_move' ? 'move' : 'scale'} (${n} selected), then press Enter.`;
    if (this.tool === 'sk_move') {
      return ts.base ? 'Click the target point (or release the drag). Enter / OK applies, Esc cancels.'
        : 'Click a base point and then a target point, or drag, or type ΔX / ΔY / angle. Enter / OK applies, Esc cancels.';
    }
    return ts.scaleBase ? 'Type the scale factor. Enter / OK applies, Esc cancels.' : 'Click the base point of the scale (it stays in place).';
  }

  _xfClick(e) {
    const ts = this.ts;
    if (ts.phase === 1) {
      const hit = this.hitTest(e, { noOrigin: true });
      if (!hit || (hit.type !== 'entity' && hit.type !== 'point')) return true;
      if (hit.type === 'point' && this.tool !== 'sk_move') return true;
      const i = this.sel.findIndex((s) => s.type === hit.type && s.id === hit.id);
      if (i >= 0) this.sel.splice(i, 1); else this.sel.push(hit);
      this.app.setHint(this._toolHint()); this.render(); return true;
    }
    const s = this._xfSnap(e);
    if (!s) return true;
    if (this.tool === 'sk_scale') {
      ts.scaleBase = [s.u, s.v];
      this._panelSet('base', `${fmt(s.u)}, ${fmt(s.v)}`);
      this._panelFocusFirst();
      this.app.setHint(this._toolHint()); this.renderPreview(); return true;
    }
    if (!ts.base) { ts.base = [s.u, s.v]; ts.base0 = [ts.dx, ts.dy]; ts.downXY = this._mouse(e); ts.excludeEntities = new Set(this._xfSel().ents); }
    else { this._xfTarget(s); ts.base = null; ts.excludeEntities = null; }
    this.app.setHint(this._toolHint());
    this.renderPreview();
    return true;
  }

  // base points snap to anything (also the moved geometry); the target snaps to the rest, with H / V inference from the base
  _xfSnap(e) {
    const ts = this.ts;
    return ts.base ? this.snap(e, ts.base, this._xfMovedPoints()) : this.snap(e, null);
  }

  _xfTarget(s) {
    const ts = this.ts;
    ts.dx = ts.base0[0] + s.u - ts.base[0]; ts.dy = ts.base0[1] + s.v - ts.base[1];
    this._panelSet('dx', fmt(ts.dx)); this._panelSet('dy', fmt(ts.dy));
  }

  _xfMove(e) {
    const ts = this.ts;
    if (ts.phase === 1) { this._hoverMove(e); return true; }
    const s = this._xfSnap(e);
    if (!s) return true;
    ts.cursor = s;
    this._snapGlyph(s.glyph, e);
    if (this.tool === 'sk_move' && ts.base) this._xfTarget(s);
    this.renderPreview();
    return true;
  }

  // drag after the base point click: the release is the target
  _xfPointer(type, e) {
    const ts = this.ts;
    if (!ts || ts.phase !== 2 || !ts.base) return false;
    if (type === 'drag') { this._xfMove(e); return true; }
    if (type === 'up') {
      const [mx, my] = this._mouse(e);
      if (ts.downXY && Math.hypot(mx - ts.downXY[0], my - ts.downXY[1]) > 5) {
        const s = this._xfSnap(e);
        if (s) this._xfTarget(s);
        ts.base = null; ts.excludeEntities = null;
        this.app.setHint(this._toolHint()); this.renderPreview();
      }
      return true;
    }
    return false;
  }

  _xfEnter() {
    const ts = this.ts;
    if (ts.phase === 1) { this._xfAdvance(); return; }
    this._xfApply();
  }

  _xfPreview() {
    const ts = this.ts;
    if (ts.phase === 1) return;
    if (this.tool === 'sk_scale' && !ts.scaleBase) { if (ts.cursor) this._pvDot([ts.cursor.u, ts.cursor.v]); return; }
    const xf = this._xfFn(), k = this.tool === 'sk_scale' ? ts.k : 1;
    const sel = this._xfSel(), M = this._xfMovedPoints(sel), selE = new Set(sel.ents);
    const pts = { ...this.f.points };
    for (const id of M) pts[id] = xf(this.P(id));
    for (const id of sel.ents) {
      const e = this.E(id); const tmp = { ...e };
      if (e.type === 'circle') tmp.r = e.r * k; if (e.type === 'ellipse') tmp.r2 = +e.r2 * k;
      this._pvAdd(entityPolyline(tmp, pts), !!e.construction);
    }
    // connected curves stretch with a move (not with a copy)
    if (!ts.copy) {
      for (const e of this.f.entities) {
        if (selE.has(e.id) || e.type === 'point' || !entityPointIds(e).some((q) => M.has(q))) continue;
        this._pvAdd(entityPolyline(e, pts), true);
      }
    }
    if (this.tool === 'sk_move') { this._pvDot(xf(ts.pivot), C.hover, 8); if (ts.base) this._pvDot(ts.base, C.sel); }
    else this._pvDot(ts.scaleBase, C.hover, 9);
  }

  // residual of a geometric constraint in the current state (null = unknown type)
  _cResidual(c) {
    const P = (id) => this.P(id);
    const L = (id) => { if (id === 'XAXIS') return [[0, 0], [1, 0]]; if (id === 'YAXIS') return [[0, 0], [0, 1]]; const e = this.E(id); return e && e.type === 'line' ? [P(e.p1), P(e.p2)] : null; };
    const dir = (l) => norm2(sub2(l[1], l[0]));
    const dl = (p, l) => { const d = dir(l), v = sub2(p, l[0]); return Math.abs(v[0] * d[1] - v[1] * d[0]); };
    const ctr = (id) => P(this.E(id).c);
    const R = (id) => this._radius(id);
    const mid = (a, b) => [(a[0] + b[0]) / 2, (a[1] + b[1]) / 2];
    try {
      switch (c.type) {
        case 'coincident': return dist2(P(c.a), P(c.b));
        case 'horizontal': case 'vertical': { const k = c.type === 'horizontal' ? 1 : 0; const [a, b] = c.e ? L(c.e) : [P(c.a), P(c.b)]; return Math.abs(a[k] - b[k]); }
        case 'parallel': { const d1 = dir(L(c.e1)), d2 = dir(L(c.e2)); return Math.abs(d1[0] * d2[1] - d1[1] * d2[0]); }
        case 'perpendicular': { const d1 = dir(L(c.e1)), d2 = dir(L(c.e2)); return Math.abs(d1[0] * d2[0] + d1[1] * d2[1]); }
        case 'collinear': { const l1 = L(c.e1), l2 = L(c.e2); return Math.max(dl(l2[0], l1), dl(l2[1], l1)); }
        case 'equal': { const l1 = L(c.e1), l2 = L(c.e2); return l1 && l2 ? Math.abs(dist2(...l1) - dist2(...l2)) : Math.abs(R(c.e1) - R(c.e2)); }
        case 'concentric': return dist2(ctr(c.e1), ctr(c.e2));
        case 'pointOnLine': return dl(P(c.p), L(c.e));
        case 'pointOnCircle': {
          const e = this.E(c.e);
          if (e.type === 'ellipse') { const cp = this._cparam(e); return dist2(cp.at(cp.tOf(P(c.p))), P(c.p)); }
          return Math.abs(dist2(P(c.p), ctr(c.e)) - R(c.e));
        }
        case 'midpoint': return dist2(P(c.p), mid(...L(c.e)));
        case 'symmetric': { const l = L(c.e), a = P(c.a), b = P(c.b), d = dir(l), ab = sub2(b, a); return dl(mid(a, b), l) + Math.abs(ab[0] * d[0] + ab[1] * d[1]); }
        case 'tangent': {
          const l1 = L(c.e1), l2 = L(c.e2);
          if (l1 || l2) { const [l, cv] = l1 ? [l1, c.e2] : [l2, c.e1]; return Math.abs(dl(ctr(cv), l) - R(cv)); }
          const d = dist2(ctr(c.e1), ctr(c.e2)), r1 = R(c.e1), r2 = R(c.e2);
          return Math.min(Math.abs(d - (r1 + r2)), Math.abs(d - Math.abs(r1 - r2)));
        }
        default: return null;
      }
    } catch { return null; }
  }

  _xfApply() {
    const ts = this.ts;
    if (!ts || ts.phase !== 2) return;
    const scale = this.tool === 'sk_scale';
    if (scale && !ts.scaleBase) { this.app.toast('Click the base point of the scale first', 'err'); return; }
    const k = scale ? ts.k : 1, rot = scale ? 0 : ts.ang * Math.PI / 180;
    if (!(k > 0)) { this.app.toast('The scale factor must be > 0', 'err'); return; }
    const sel = this._xfSel();
    if (!scale && Math.abs(ts.dx) < 1e-12 && Math.abs(ts.dy) < 1e-12 && Math.abs(ts.ang) < 1e-12) { this.app.toast('Nothing to move: pick a target or type ΔX / ΔY / angle', 'err'); return; }
    if (scale && Math.abs(k - 1) < 1e-12) { this.app.toast('Scale factor 1 changes nothing', 'err'); return; }
    const xf = this._xfFn();
    this.app.pushUndo();
    const scaleVal = (c) => { const v = String(c.value).trim(); c.value = isNaN(Number(v)) ? `(${v}) * ${fmt(k)}` : fmt(Number(v) * k); };
    const offXf = (c) => { if (!c.off) return; const [x, y] = c.off, ca = Math.cos(rot), sa = Math.sin(rot); c.off = [(ca * x - sa * y) * k, (sa * x + ca * y) * k]; };
    let newSel = this.sel;
    if (ts.copy && !scale) {
      const before = this.f.constraints.slice();
      const { pts: pmap, ents: pairs } = this._copyEntities(sel.ents, xf, false);
      const emap = Object.fromEntries(pairs.map(([e, nid]) => [e.id, nid]));
      const GLOBAL = new Set(['O', 'XAXIS', 'YAXIS']);
      for (const c of before) {
        if (c.type === 'fix') continue;
        const pk = ['a', 'b', 'p'].filter((x) => c[x]), ek = ['e', 'e1', 'e2'].filter((x) => c[x]);
        const mapped = pk.filter((x) => pmap[c[x]] && pmap[c[x]] !== c[x]).length + ek.filter((x) => emap[c[x]]).length;
        if (!mapped || !pk.every((x) => pmap[c[x]] || GLOBAL.has(c[x])) || !ek.every((x) => emap[c[x]] || GLOBAL.has(c[x]))) continue;
        const isDim = DIM_TYPES.has(c.type);
        if (isDim && [...pk, ...ek].some((x) => GLOBAL.has(c[x]))) continue;
        const n = JSON.parse(JSON.stringify(c)); delete n.id;
        pk.forEach((x) => { if (pmap[c[x]]) n[x] = pmap[c[x]]; });
        ek.forEach((x) => { if (emap[c[x]]) n[x] = emap[c[x]]; });
        if (isDim) offXf(n);
        this.addConstraint(n);
        if (!isDim) { const r = this._cResidual(n); if (r !== null && r > TOL && (this._cResidual(c) ?? 0) < TOL) this.f.constraints = this.f.constraints.filter((q) => q !== n); }
      }
      newSel = pairs.map(([, nid]) => ({ type: 'entity', id: nid }));
    } else {
      const M = this._xfMovedPoints(sel), selE = new Set(sel.ents);
      const before = new Map(this.f.constraints.map((c) => [c, DIM_TYPES.has(c.type) ? this.measure(c) : this._cResidual(c)]));
      for (const id of M) this.f.points[id] = xf(this.P(id));
      for (const id of sel.ents) { const e = this.E(id); if (e.type === 'circle') e.r *= k; if (e.type === 'ellipse') e.r2 = +e.r2 * k; }
      const inside = (c) => ['a', 'b', 'p'].every((x) => !c[x] || M.has(c[x])) &&
        ['e', 'e1', 'e2'].every((x) => !c[x] || selE.has(c[x]) || (this.E(c[x]) && this.E(c[x]).type === 'line' && entityPointIds(this.E(c[x])).every((q) => M.has(q))));
      this.f.constraints = this.f.constraints.filter((c) => {
        if (c.type === 'fix') return true;
        const b = before.get(c);
        if (DIM_TYPES.has(c.type)) {
          const inner = inside(c);
          if (inner) offXf(c);
          if (k !== 1 && inner && c.type !== 'angle') { scaleVal(c); return true; }
          return Math.abs(this.measure(c) - b) <= 1e-6 * Math.max(1, Math.abs(b));
        }
        const a = this._cResidual(c);
        if (a === null || b === null || b === undefined) return true;
        return !(b < TOL && a > TOL);
      });
    }
    this.sel = newSel;
    this.cancelTool();
    this.solve();
  }
}
