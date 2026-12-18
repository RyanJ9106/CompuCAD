// Sketcher part: constraint tools and dimensions. Mixed onto Sketcher.prototype by sketcher.js.
import { entityPointIds } from '../viewer.js';
import { fmt, ANALYTIC } from './shared.js';

export class ConstraintsPart {
  // ------------------------------------------------------------- constraints
  _tryConstraint(t, items) {
    const pts = items.filter((i) => i.type === 'point').map((i) => i.id);
    const ents = items.filter((i) => i.type === 'entity').map((i) => i.id);
    const kind = (id) => (id === 'XAXIS' || id === 'YAXIS' ? 'line' : (this.E(id) || {}).type);
    const lines = ents.filter((id) => kind(id) === 'line');
    const curves = ents.filter((id) => ['circle', 'arc'].includes(kind(id)));
    let cs = null;
    switch (t) {
      case 'coincident':
        if (pts.length === 2) cs = [{ type: 'coincident', a: pts[0], b: pts[1] }];
        else if (pts.length === 1 && ents.length === 1 && kind(ents[0]) !== 'spline') cs = [{ type: kind(ents[0]) === 'line' ? 'pointOnLine' : 'pointOnCircle', p: pts[0], e: ents[0] }];
        break;
      case 'horizontal': case 'vertical':
        if (lines.length >= 1 && !pts.length) cs = lines.map((l) => ({ type: t, e: l }));
        else if (pts.length === 2) cs = [{ type: t, a: pts[0], b: pts[1] }];
        else if (items.length === 1 && pts.length) return false;
        break;
      case 'parallel': case 'perpendicular': case 'collinear':
        if (lines.length === 2) cs = [{ type: t, e1: lines[0], e2: lines[1] }];
        break;
      case 'tangent':
        if (ents.length === 2 && curves.length >= 1 && ents.every((id) => ANALYTIC.has(kind(id)))) cs = [{ type: 'tangent', e1: ents[0], e2: ents[1] }];
        break;
      case 'equal':
        if (lines.length === 2 || curves.length === 2) cs = [{ type: 'equal', e1: ents[0], e2: ents[1] }];
        break;
      case 'concentric':
        { const cc = ents.filter((id) => ['circle', 'arc', 'ellipse'].includes(kind(id))); if (cc.length === 2) cs = [{ type: 'concentric', e1: cc[0], e2: cc[1] }]; }
        break;
      case 'midpoint':
        if (pts.length === 1 && lines.length === 1) cs = [{ type: 'midpoint', p: pts[0], e: lines[0] }];
        break;
      case 'symmetric':
        if (pts.length === 2 && lines.length === 1) cs = [{ type: 'symmetric', a: pts[0], b: pts[1], e: lines[0] }];
        break;
      case 'fix':
        if (pts.length) cs = pts.filter((p) => p !== 'O').map((p) => ({ type: 'fix', p }));
        else if (ents.length) {
          const ids = new Set(); ents.forEach((id) => { const e = this.E(id); if (e) entityPointIds(e).forEach((k) => ids.add(k)); });
          cs = [...ids].map((p) => ({ type: 'fix', p }));
        }
        break;
      default: break;
    }
    if (!cs) {
      if (items.length >= 3) { this.app.toast('Invalid selection for ' + t, 'err'); items.length = 0; this.sel = []; }
      return false;
    }
    this._addChecked(cs, t);
    return true;
  }

  /** Ask the solver whether constraints would over-constrain the sketch (Stage 4C). cs = constraint objects not in
   *  the sketch yet; resolves to one status per constraint: 'ok' | 'redundant' | 'conflict' (null = check failed). */
  async _checkConstraints(cs) {
    const ids = cs.map((_, i) => `_chk${i}`);
    const feature = { id: this.f.id, points: this.f.points, entities: this.f.entities,
      constraints: [...this.f.constraints, ...cs.map((c, i) => ({ ...c, id: ids[i] }))] };
    try {
      const res = await this.app.api.checkConstraints(feature, this.app.project.parameters, ids);
      return ids.map((id) => (res.check || {})[id] || 'ok');
    } catch (err) {
      return cs.map(() => null);
    }
  }

  /** Add geometric constraints, refusing those that would over-constrain / conflict (toast) instead of turning the
   *  sketch red. */
  async _addChecked(cs, t) {
    const sk = this.f;
    const st = await this._checkConstraints(cs);
    if (!this.active || this.f !== sk) return;
    // a tangent that already holds at a shared end point (line to arc) is first-order singular for the solver and reads as
    // 'redundant' although it constrains the shape: only a real conflict refuses a tangent (same rule as _flushChecks)
    const keep = cs.filter((c, i) => st[i] !== 'conflict' && (st[i] !== 'redundant' || c.type === 'tangent'));
    const refused = cs.length - keep.length;
    if (refused) {
      const what = cs.length > 1 ? `${refused} of ${cs.length} ${t} constraints` : `The ${t} constraint`;
      this.app.toast(`${what} would over-constrain the sketch (not added)`, 'err');
    }
    if (!keep.length) { this.render(); return; }
    this.app.pushUndo();
    this._noChk = true;
    try { keep.forEach((c) => this.addConstraint(c)); } finally { this._noChk = false; }
    this.solve();
  }

  // ------------------------------------------------------------- dimensions
  _dimClick(e) {
    const ts = this.ts;
    const hit = this.hitTest(e, { axes: true });
    if (hit && ts.items.length < 2 && !(ts.items.length === 1 && ts.items[0].id === hit.id)) {
      ts.items.push(hit); this.sel = [...ts.items]; this.render(); return;
    }
    if (!ts.items.length) return;
    const uv = this.uvFromEvent(e);
    const c = this._dimFromItems(ts.items, uv);
    if (!c) { this.app.toast('Cannot dimension that selection', 'err'); ts.items = []; this.sel = []; this.render(); return; }
    const cur = this.measure(c);
    c.value = fmt(cur);
    const anchor = this.dimAnchor(c);
    c.off = [uv[0] - anchor[0], uv[1] - anchor[1]];
    ts.items = []; this.sel = []; ts.dimAlt = false;
    this.viewer.previewGroup.clear();
    this.render();
    this._placeDimension(c);
  }

  /** Add a new dimension: a driving one when the sketch can take it (then edit its value), else the usual prompt to
   *  create a driven (reference) dimension instead (Stage 4C). */
  async _placeDimension(c) {
    const sk = this.f;
    const [st] = await this._checkConstraints([c]);
    if (!this.active || this.f !== sk) return;
    if (st === 'redundant' || st === 'conflict') {
      this._askDriven(c);
      return;
    }
    this.app.pushUndo();
    this._noChk = true;
    try { this.addConstraint(c); } finally { this._noChk = false; }
    this.render();
    this.editDimension(c.id, true);
  }

  _askDriven(c) {
    const body = document.createElement('div');
    body.className = 'driven-prompt';
    body.textContent = 'This dimension would over-constrain the sketch. Create a driven (reference) dimension instead?';
    const sk = this.f;
    this.app.modal('Over-constrained sketch', body, [
      ['Cancel', () => { this.render(); return true; }],
      ['Create driven dimension', () => {
        if (!this.active || this.f !== sk) return true;
        this.app.pushUndo();
        c.driven = true;
        this.addConstraint(c);
        this.solve();
        return true;
      }, 'primary'],
    ]);
  }

  _dimFromItems(items, uv) {
    const pts = items.filter((i) => i.type === 'point').map((i) => i.id);
    const ents = items.filter((i) => i.type === 'entity').map((i) => i.id);
    const kind = (id) => (id === 'XAXIS' || id === 'YAXIS' ? 'line' : (this.E(id) || {}).type);
    if (ents.some((id) => kind(id) === 'spline')) return null;
    if (items.length === 1 && ents.length === 1) {
      const k = kind(ents[0]);
      if (k === 'line') return this._linearDim(this.E(ents[0]).p1, this.E(ents[0]).p2, uv, ents[0]);
      const alt = !!(this.ts && this.ts.dimAlt);  // Tab while placing toggles diameter / radius
      if (k === 'circle') return { type: alt ? 'radius' : 'diameter', e: ents[0] };
      if (k === 'arc') return { type: alt ? 'diameter' : 'radius', e: ents[0] };
      if (k === 'ellipse') return { type: 'radius', e: ents[0] };
    }
    if (pts.length === 2) return this._linearDim(pts[0], pts[1], uv);
    if (pts.length === 1 && ents.length === 1) {
      const k = kind(ents[0]);
      if (k === 'line') return { type: 'distance', p: pts[0], e: ents[0] };
      return this._linearDim(pts[0], this.E(ents[0]).c, uv);
    }
    if (ents.length === 2) {
      const [k1, k2] = ents.map(kind);
      if (k1 === 'line' && k2 === 'line') {
        const d = (id) => { if (id === 'XAXIS') return [1, 0]; if (id === 'YAXIS') return [0, 1]; const e = this.E(id); const a = this.P(e.p1), b = this.P(e.p2); const l = Math.hypot(b[0] - a[0], b[1] - a[1]) || 1; return [(b[0] - a[0]) / l, (b[1] - a[1]) / l]; };
        const d1 = d(ents[0]), d2 = d(ents[1]);
        if (Math.abs(d1[0] * d2[1] - d1[1] * d2[0]) < 0.02) return ents[0] === 'XAXIS' || ents[0] === 'YAXIS' ? { type: 'distance', p: this.E(ents[1]).p1, e: ents[0] } : { type: 'distance', e1: ents[0], e2: ents[1] };
        return { type: 'angle', e1: ents[0], e2: ents[1] };
      }
      if (k1 !== 'line' && k2 !== 'line') return this._linearDim(this.E(ents[0]).c, this.E(ents[1]).c, uv);
      const line = k1 === 'line' ? ents[0] : ents[1], circ = k1 === 'line' ? ents[1] : ents[0];
      return { type: 'distance', p: this.E(circ).c, e: line };
    }
    return null;
  }

  _linearDim(a, b, uv, lineId) {
    const A = this.P(a), B = this.P(b);
    const minU = Math.min(A[0], B[0]), maxU = Math.max(A[0], B[0]), minV = Math.min(A[1], B[1]), maxV = Math.max(A[1], B[1]);
    const axisAligned = Math.abs(A[0] - B[0]) < 1e-6 || Math.abs(A[1] - B[1]) < 1e-6;
    if (uv && !axisAligned) {
      if (uv[0] > maxU || uv[0] < minU) { if (uv[1] <= maxV && uv[1] >= minV) return { type: 'vdistance', a, b }; }
      if (uv[1] > maxV || uv[1] < minV) { if (uv[0] <= maxU && uv[0] >= minU) return { type: 'hdistance', a, b }; }
    }
    if (lineId) return { type: 'length', e: lineId };
    return { type: 'distance', a, b };
  }

  measure(c) {
    const P = (id) => this.P(id);
    const lineDir = (id) => { if (id === 'XAXIS') return [[0, 0], [1, 0]]; if (id === 'YAXIS') return [[0, 0], [0, 1]]; const e = this.E(id); return [P(e.p1), P(e.p2)]; };
    switch (c.type) {
      case 'length': { const [a, b] = lineDir(c.e); return Math.hypot(b[0] - a[0], b[1] - a[1]); }
      case 'distance':
        if (c.a) { const a = P(c.a), b = P(c.b); return Math.hypot(b[0] - a[0], b[1] - a[1]); }
        if (c.p) { const [a, b] = lineDir(c.e); const p = P(c.p); const l = Math.hypot(b[0] - a[0], b[1] - a[1]) || 1; return Math.abs(((p[0] - a[0]) * (b[1] - a[1]) - (p[1] - a[1]) * (b[0] - a[0])) / l); }
        if (c.e1 && this._isCurve(c.e1)) return Math.abs(this._radius(c.e1) - this._radius(c.e2));
        if (c.e1) { const [a, b] = lineDir(c.e1); const [p] = lineDir(c.e2); const l = Math.hypot(b[0] - a[0], b[1] - a[1]) || 1; return Math.abs(((p[0] - a[0]) * (b[1] - a[1]) - (p[1] - a[1]) * (b[0] - a[0])) / l); }
        return 0;
      case 'hdistance': return Math.abs(P(c.b)[0] - P(c.a)[0]);
      case 'vdistance': return Math.abs(P(c.b)[1] - P(c.a)[1]);
      case 'radius': case 'diameter': {
        const r = this._radius(c.e);
        return c.type === 'diameter' ? 2 * r : r;
      }
      case 'angle': {
        const [a1, b1] = lineDir(c.e1), [a2, b2] = lineDir(c.e2);
        const d1 = [b1[0] - a1[0], b1[1] - a1[1]], d2 = [b2[0] - a2[0], b2[1] - a2[1]];
        let ang = Math.abs(Math.atan2(d1[0] * d2[1] - d1[1] * d2[0], d1[0] * d2[0] + d1[1] * d2[1])) * 180 / Math.PI;
        return ang;
      }
      default: return 0;
    }
  }

  dimAnchor(c) {
    const P = (id) => this.P(id);
    const mid = (a, b) => [(a[0] + b[0]) / 2, (a[1] + b[1]) / 2];
    const lp = (id) => (id === 'XAXIS' ? [[0, 0], [1, 0]] : id === 'YAXIS' ? [[0, 0], [0, 1]] : [P(this.E(id).p1), P(this.E(id).p2)]);
    if (c.type === 'length') return mid(...lp(c.e));
    if (c.a && c.b) return mid(P(c.a), P(c.b));
    if (c.p && c.e) return P(c.p);
    if (c.e1 && c.e2 && this._isCurve(c.e1)) { const ctr = P(this.E(c.e1).c), r = Math.max(this._radius(c.e1), this._radius(c.e2)); return [ctr[0] + r * 0.7071, ctr[1] + r * 0.7071]; }
    if (c.e1 && c.e2) { const [a] = lp(c.e1); const [b] = lp(c.e2); return mid(a, b); }
    if (c.type === 'radius' || c.type === 'diameter') return P(this.E(c.e).c);
    return [0, 0];
  }

  editDimension(cid, isNew) {
    const c = this.f.constraints.find((k) => k.id === cid); if (!c) return;
    if (c.driven) { this.app.toast('Driven (reference) dimension: it shows the measured value and cannot be edited'); return; }
    const anchor = this.dimAnchor(c);
    const off = c.off || [0, 0];
    const s = this.screenOf(anchor[0] + off[0], anchor[1] + off[1]);
    this._typeinOpen(s.x, s.y, String(c.value), (val) => {
      if (val === null) { if (isNew) this.solve(); return; }
      this._applyDimValue(c, val.trim(), isNew);
    });
  }

  /** Set a dimension's value only when the sketch still solves with it; otherwise keep the old value and say so. */
  async _applyDimValue(c, value, isNew) {
    const sk = this.f, old = c.value;
    if (value === String(old) && !isNew) return;
    let ok = true;
    const wasOk = !(this.info && this.info.ok === false);
    if (wasOk) {
      try {
        const cons = this.f.constraints.map((k) => (k === c ? { ...k, value } : k));
        const res = await this.app.api.solve({ id: sk.id, points: sk.points, entities: sk.entities, constraints: cons },
          this.app.project.parameters, this.plane);
        ok = res.ok !== false;
      } catch (err) { ok = false; }
      if (!this.active || this.f !== sk) return;
    }
    if (!ok) {
      this.app.toast("That value can't be reached with the other constraints", 'err');
      this.render();
      return;
    }
    if (!isNew) this.app.pushUndo();
    c.value = value;
    this.solve();
  }
}
