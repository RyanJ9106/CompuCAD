// Sketcher part: mirror / pattern / offset / extend / fillet / chamfer / trim / break. Mixed onto Sketcher.prototype by sketcher.js.
// Also the dispatch hooks (_mod*) that core / create / typein / render call for the Stage 4E tools (chamfer, break, move / copy,
// scale, tangent circles / line), whose code lives here, in xform.js and in tangent.js.
import { entityPolyline, distSeg, entityPointIds, splineBeziers, to3 } from '../viewer.js';
import * as THREE from 'three';
import { C, fmt, sub2, norm2, infIntersect, rayHits, intersections, ANALYTIC } from './shared.js';

const TAU = 2 * Math.PI;
const N2PI = (x) => ((x % TAU) + TAU) % TAU;
const dist2 = (a, b) => Math.hypot(a[0] - b[0], a[1] - b[1]);
// Stage 4E tools handled through the _mod* hooks
export const MOD_TOOLS = new Set(['sk_chamfer', 'break', 'sk_move', 'sk_scale', 'circle_2tan', 'circle_3tan', 'line_tangent']);

export class ModifyPart {
  // ---- selection phase for mirror / patterns: Enter (or pre-selection) advances
  _multiClick(e) {
    const t = this.tool, ts = this.ts;
    if ((ts.phase || 1) === 1) {
      const hit = this.hitTest(e);
      if (!hit || hit.type !== 'entity') return;
      const i = this.sel.findIndex((s) => s.type === 'entity' && s.id === hit.id);
      if (i >= 0) this.sel.splice(i, 1); else this.sel.push(hit);
      this.app.setHint(`${this._selEntities().length} selected — Enter to continue. ` + this._toolHint());
      this.render(); return;
    }
    if (t === 'sk_mirror') {
      const hit = this.hitTest(e, { axes: true });
      const isLine = hit && hit.type === 'entity' && (hit.id === 'XAXIS' || hit.id === 'YAXIS' || (this.E(hit.id) || {}).type === 'line');
      if (!isLine) { this.app.toast('Pick a line or a sketch axis as the mirror line', 'err'); return; }
      this.mirror(this._selEntities().filter((id) => id !== hit.id), hit.id);
      this.sel = []; this.cancelTool(); return;
    }
    if (t === 'sk_pattern_circ') {
      const s = ts.cursor || this.snap(e, null); if (!s) return;
      ts.center = [s.u, s.v];
      const sc = this.screenOf(s.u, s.v);
      this._typeinOpen(sc.x + 20, sc.y + 20, '6, 360', (val) => {
        if (val === null || !val.trim()) { this.cancelTool(); this.render(); return; }
        const parts = val.split(/[,; ]+/).filter(Boolean);
        const n = Math.round(this.app.evalExpr(parts[0])), ang = parts[1] !== undefined ? this.app.evalExpr(parts[1]) : 360;
        if (!(n >= 2) || !isFinite(ang)) { this.app.toast('Enter "count[, angle]"', 'err'); return; }
        this.patternCirc(this._selEntities(), ts.center, n, ang);
        this.sel = []; this.cancelTool();
      });
    }
  }

  _advance() {
    const t = this.tool, ts = this.ts;
    const ids = this._selEntities();
    if (!ids.length) { this.app.toast('Select sketch curves first', 'err'); return; }
    ts.phase = 2;
    this.app.setHint(this._toolHint());
    if (t === 'sk_pattern_rect') {
      const P = ids.flatMap((id) => entityPolyline(this.E(id), this.f.points)).filter(Boolean);
      const u = P.reduce((s, p) => s + p[0], 0) / (P.length || 1), v = P.reduce((s, p) => s + p[1], 0) / (P.length || 1);
      const sc = this.screenOf(u, v);
      const us = P.map((p) => p[0]); const w = Math.max(...us) - Math.min(...us);
      this._typeinOpen(sc.x, sc.y, `3, ${fmt(Math.max(w * 1.5, 5))}`, (val) => {
        if (val === null || !val.trim()) { this.cancelTool(); this.render(); return; }
        const parts = val.split(/[,; ]+/).filter(Boolean).map((s) => this.app.evalExpr(s));
        const [n1, d1, n2 = 1, d2 = 0] = parts;
        if (!(n1 >= 1) || !isFinite(d1) || !(n2 >= 1) || !isFinite(d2)) { this.app.toast('Enter "count, spacing[, count2, spacing2]"', 'err'); return; }
        this.patternRect(ids, Math.round(n1), d1, Math.round(n2), d2);
        this.sel = []; this.cancelTool();
      });
    }
    this.render();
  }

  // copy entities through a point transform; returns { pts: origId -> newId, ents: [[orig, newId]] }
  _copyEntities(ids, xf, flip, opts = {}) {
    const map = {};
    const mp = (pid) => {
      if (map[pid]) return map[pid];
      const p = this.P(pid);
      if (opts.reuse && opts.reuse(p)) { map[pid] = pid; return pid; }
      const q = xf(p);
      const nid = this.addPoint(q[0], q[1]); map[pid] = nid;
      if (opts.onPoint) opts.onPoint(pid, nid);
      return nid;
    };
    const out = [];
    for (const id of ids) {
      const e = this.E(id); if (!e) continue;
      const ne = { type: e.type };
      if (e.construction) ne.construction = true;
      if (e.type === 'line') Object.assign(ne, { p1: mp(e.p1), p2: mp(e.p2) });
      else if (e.type === 'circle') Object.assign(ne, { c: mp(e.c), r: e.r });
      else if (e.type === 'arc') Object.assign(ne, flip ? { c: mp(e.c), p1: mp(e.p2), p2: mp(e.p1) } : { c: mp(e.c), p1: mp(e.p1), p2: mp(e.p2) });
      else if (e.type === 'ellipse') Object.assign(ne, { c: mp(e.c), p1: mp(e.p1), r2: e.r2 });
      else if (e.type === 'spline') { ne.pts = e.pts.map(mp); if (e.closed) ne.closed = true; }
      else if (e.type === 'point') ne.p = mp(e.p);
      else continue;
      const nid = this.addEntity(ne);
      out.push([e, nid]);
      if (opts.onEntity) opts.onEntity(e, nid);
    }
    return { pts: map, ents: out };
  }

  _lineEnds(id) { return id === 'XAXIS' ? [[0, 0], [1, 0]] : id === 'YAXIS' ? [[0, 0], [0, 1]] : [this.P(this.E(id).p1), this.P(this.E(id).p2)]; }

  mirror(ids, lineId) {
    if (!ids.length) { this.app.toast('Nothing to mirror', 'err'); return; }
    const [A, B] = this._lineEnds(lineId);
    const d = norm2(sub2(B, A));
    const refl = (p) => { const v = sub2(p, A); const t = v[0] * d[0] + v[1] * d[1]; const f = [A[0] + d[0] * t, A[1] + d[1] * t]; return [2 * f[0] - p[0], 2 * f[1] - p[1]]; };
    const onLine = (p) => { const v = sub2(p, A); return Math.abs(v[0] * d[1] - v[1] * d[0]) < 1e-6; };
    this.app.pushUndo();
    this._copyEntities(ids, refl, true, {
      reuse: onLine,
      onPoint: (a, b) => this.addConstraint({ type: 'symmetric', a, b, e: lineId }),
      onEntity: (e, nid) => { if (e.type === 'circle' || e.type === 'ellipse') this.addConstraint({ type: 'equal', e1: e.id, e2: nid }); },
    });
    this.solve();
  }

  patternRect(ids, n1, d1, n2, d2) {
    this.app.pushUndo();
    for (let i = 0; i < n1; i++) for (let j = 0; j < n2; j++) {
      if (!i && !j) continue;
      const du = i * d1, dv = j * d2;
      this._copyEntities(ids, (p) => [p[0] + du, p[1] + dv], false, {
        onEntity: (e, nid) => { if (e.type === 'circle' || e.type === 'arc') this.addConstraint({ type: 'equal', e1: e.id, e2: nid }); },
      });
    }
    this.solve();
  }

  patternCirc(ids, c, n, ang) {
    const step = (Math.abs(Math.abs(ang) - 360) < 1e-9 ? ang / n : ang / (n - 1)) * Math.PI / 180;
    this.app.pushUndo();
    for (let i = 1; i < n; i++) {
      const a = step * i, ca = Math.cos(a), sa = Math.sin(a);
      this._copyEntities(ids, (p) => { const x = p[0] - c[0], y = p[1] - c[1]; return [c[0] + ca * x - sa * y, c[1] + sa * x + ca * y]; }, false, {
        onEntity: (e, nid) => { if (e.type === 'circle' || e.type === 'arc') this.addConstraint({ type: 'equal', e1: e.id, e2: nid }); },
      });
    }
    this.solve();
  }

  // ---- offset
  // ordered chain of connected lines/arcs (or a single circle). items: [{id, rev}] in traversal order
  _buildChain(seedIds, grow) {
    const ok = (e) => e && ['line', 'arc'].includes(e.type);
    const seed = this.E(seedIds[0]);
    if (!seed) return null;
    if (seed.type === 'circle') return { circle: seed.id, items: [{ id: seed.id }] };
    if (!ok(seed)) { this.app.toast('Offset supports lines, arcs and circles', 'err'); return null; }
    // points joined by coincident constraints count as connected
    const parent = {};
    const root = (p) => { while (parent[p] && parent[p] !== p) p = parent[p]; return p; };
    for (const c of this.f.constraints) if (c.type === 'coincident') { const a = root(c.a), b = root(c.b); if (a !== b) parent[a] = b; }
    const pool = (grow ? this.f.entities.filter((e) => ok(e) && !!e.construction === !!seed.construction) : seedIds.map((id) => this.E(id)).filter(ok));
    const used = new Set([seed.id]);
    const items = [{ id: seed.id, rev: false }];
    const endOf = (it) => { const e = this.E(it.id); return root(it.rev ? e.p1 : e.p2); };
    const startOf = (it) => { const e = this.E(it.id); return root(it.rev ? e.p2 : e.p1); };
    const nextAt = (pid) => {
      const c = pool.filter((e) => !used.has(e.id) && (root(e.p1) === pid || root(e.p2) === pid));
      return c.length === 1 ? c[0] : null;
    };
    let closed = false;
    for (;;) { // forward
      const pid = endOf(items[items.length - 1]);
      if (items.length > 1 && pid === startOf(items[0])) { closed = true; break; }
      if (items.length === 1 && pid === startOf(items[0])) { closed = true; break; }
      const e = nextAt(pid); if (!e) break;
      used.add(e.id); items.push({ id: e.id, rev: root(e.p2) === pid });
    }
    if (!closed) for (;;) { // backward
      const pid = startOf(items[0]);
      const e = nextAt(pid); if (!e) break;
      used.add(e.id); items.unshift({ id: e.id, rev: root(e.p1) === pid });
    }
    return { items, closed };
  }

  _offsetGeom(chain, d) {
    const P = (id) => this.P(id);
    if (chain.circle) { const r = this.E(chain.circle).r + d; return r > 1e-6 ? { circle: true, r } : null; }
    const segs = chain.items.map((it) => {
      const e = this.E(it.id);
      const s = P(it.rev ? e.p2 : e.p1), t = P(it.rev ? e.p1 : e.p2);
      if (e.type === 'line') {
        const dir = norm2(sub2(t, s)); const n = [-dir[1], dir[0]];
        return { kind: 'line', a: [s[0] + n[0] * d, s[1] + n[1] * d], b: [t[0] + n[0] * d, t[1] + n[1] * d] };
      }
      const c = P(e.c); const r0 = Math.hypot(s[0] - c[0], s[1] - c[1]); const r = it.rev ? r0 + d : r0 - d;
      if (r <= 1e-6) return null;
      const pa = norm2(sub2(s, c)), pb = norm2(sub2(t, c));
      return { kind: 'circle', c, r, a: [c[0] + pa[0] * r, c[1] + pa[1] * r], b: [c[0] + pb[0] * r, c[1] + pb[1] * r] };
    });
    if (segs.some((s) => !s)) return null;
    const n = segs.length;
    const join = (s1, s2) => {
      if (Math.hypot(s1.b[0] - s2.a[0], s1.b[1] - s2.a[1]) < 1e-7) return s1.b;
      const m = [(s1.b[0] + s2.a[0]) / 2, (s1.b[1] + s2.a[1]) / 2];
      const cands = infIntersect(s1, s2);
      if (!cands.length) return m;
      return cands.reduce((best, p) => (Math.hypot(p[0] - m[0], p[1] - m[1]) < Math.hypot(best[0] - m[0], best[1] - m[1]) ? p : best));
    };
    const joints = [chain.closed ? join(segs[n - 1], segs[0]) : segs[0].a];
    for (let i = 1; i < n; i++) joints.push(join(segs[i - 1], segs[i]));
    if (!chain.closed) joints.push(segs[n - 1].b);
    return { segs, joints };
  }

  // signed offset distance (+ = left of the chain direction / outside a circle) for a cursor position
  _offsetDistAt(uv) {
    const chain = this.ts.chain;
    let best = null;
    for (const it of chain.items) {
      const e = this.E(it.id);
      let dist, sign;
      // metric = distance to the bounded curve (which item is under the cursor); dist = offset magnitude
      const poly = entityPolyline(e, this.f.points);
      let metric = Infinity;
      for (let k = 1; k < poly.length; k++) metric = Math.min(metric, distSeg(uv[0], uv[1], poly[k - 1][0], poly[k - 1][1], poly[k][0], poly[k][1]));
      if (e.type === 'circle' || e.type === 'arc') {
        const c = this.P(e.c), r = this._radius(e.id); const q = Math.hypot(uv[0] - c[0], uv[1] - c[1]);
        dist = Math.abs(q - r);
        const inside = q < r;
        sign = e.type === 'circle' ? (inside ? -1 : 1) : ((inside !== !!it.rev) ? 1 : -1);
      } else {
        const s = this.P(it.rev ? e.p2 : e.p1), t = this.P(it.rev ? e.p1 : e.p2);
        const dir = norm2(sub2(t, s)); const v = sub2(uv, s);
        const cr = dir[0] * v[1] - dir[1] * v[0];
        dist = Math.abs(cr); sign = cr >= 0 ? 1 : -1;
      }
      if (!best || metric < best.metric) best = { metric, dist, sign };
    }
    return best ? best.sign * best.dist : 0;
  }

  _offsetClick(e) {
    const ts = this.ts;
    if (!ts.chain) {
      const hit = this.hitTest(e);
      if (!hit || hit.type !== 'entity') return;
      const chain = this._buildChain([hit.id], true);
      if (!chain) return;
      ts.chain = chain;
      this.sel = chain.items.map((it) => ({ type: 'entity', id: it.id }));
      this.app.setHint(this._toolHint());
      this.render(); return;
    }
    const uv = this.uvFromEvent(e); if (!uv) return;
    const d = this._offsetDistAt(uv);
    if (Math.abs(d) < 1e-6) return;
    this._commitOffset(d, fmt(Math.abs(d)));
  }

  _commitOffset(d, valStr) {
    const chain = this.ts.chain;
    const g = this._offsetGeom(chain, d);
    if (!g) { this.app.toast('Offset distance too large for an arc in the chain', 'err'); return; }
    this.app.pushUndo();
    const placeDim = (c, at) => { const id = this.addConstraint(c); try { const a = this.dimAnchor(c); c.off = [at[0] - a[0], at[1] - a[1]]; } catch { c.off = [0, 0]; } return id; };
    if (g.circle) {
      const e = this.E(chain.circle);
      const nid = this.addEntity({ type: 'circle', c: e.c, r: g.r, ...(e.construction ? { construction: true } : {}) });
      const c = this.P(e.c), rr = Math.max(e.r, g.r) + 3;
      placeDim({ type: 'distance', e1: e.id, e2: nid, value: valStr }, [c[0] + rr * 0.7071, c[1] + rr * 0.7071]);
    } else {
      const n = g.segs.length;
      const jid = g.joints.map((p) => this.addPoint(p[0], p[1]));
      chain.items.forEach((it, i) => {
        const e = this.E(it.id);
        const S = jid[i], E = chain.closed ? jid[(i + 1) % n] : jid[i + 1];
        const [p1, p2] = it.rev ? [E, S] : [S, E];
        const cons = e.construction ? { construction: true } : {};
        let nid;
        if (e.type === 'line') { nid = this.addEntity({ type: 'line', p1, p2, ...cons }); this.addConstraint({ type: 'parallel', e1: e.id, e2: nid }); }
        else nid = this.addEntity({ type: 'arc', c: e.c, p1, p2, ...cons });
        const mid = entityPolyline(this.E(nid), this.f.points); const at = mid[Math.floor(mid.length / 2)];
        const o = e.type === 'line' ? [(this.P(e.p1)[0] + this.P(e.p2)[0]) / 2, (this.P(e.p1)[1] + this.P(e.p2)[1]) / 2] : at;
        placeDim({ type: 'distance', e1: e.id, e2: nid, value: valStr }, e.type === 'line' ? [(o[0] + at[0]) / 2, (o[1] + at[1]) / 2] : at);
      });
    }
    this.sel = [];
    this.cancelTool();
    this.solve();
  }

  // ---- extend a line / arc / open spline end to the nearest curve it would hit
  extend(eid, uv) {
    const e = this.E(eid); if (!e || !uv) return;
    if (e.type === 'arc') { this._extendArc(e, uv); return; }
    if (e.type === 'spline' && !e.closed) { this._extendSpline(e, uv); return; }
    if (e.type !== 'line') { this.app.toast('Extend works on lines, arcs and open splines', 'err'); return; }
    const A = this.P(e.p1), B = this.P(e.p2);
    const key = Math.hypot(uv[0] - A[0], uv[1] - A[1]) < Math.hypot(uv[0] - B[0], uv[1] - B[1]) ? 'p1' : 'p2';
    const pid = e[key], from = this.P(pid), other = this.P(e[key === 'p1' ? 'p2' : 'p1']);
    const dir = norm2(sub2(from, other));
    if (this.f.entities.some((o) => o.id !== eid && entityPointIds(o).includes(pid))) { this.app.toast('That end is connected to other geometry', 'err'); return; }
    let best = null;
    for (const o of this.f.entities) {
      if (o.id === eid || o.type === 'point') continue;
      for (const t of rayHits(from, dir, o, this.f.points)) if (t > 1e-6 && (!best || t < best.t)) best = { t, id: o.id };
    }
    if (!best) { this.app.toast('No curve to extend to', 'err'); return; }
    this.app.pushUndo();
    const target = [from[0] + dir[0] * best.t, from[1] + dir[1] * best.t];
    this.f.points[pid] = target;
    this.f.constraints = this.f.constraints.filter((c) => !(c.type === 'length' && c.e === eid));
    const o = this.E(best.id);
    if (o.type === 'line') this.addConstraint({ type: 'pointOnLine', p: pid, e: o.id });
    else if (o.type !== 'spline') this.addConstraint({ type: 'pointOnCircle', p: pid, e: o.id });
    // solve with the new end pinned (a stale in-flight solve result could otherwise pull it back)
    this.solve({ points: { [pid]: target } });
  }

  filletCorner(pid, r) {
    const lines = this.f.entities.filter((e) => e.type === 'line' && !e.construction && (e.p1 === pid || e.p2 === pid));
    if (lines.length !== 2) { this.app.toast('Pick a corner shared by exactly two lines', 'err'); return; }
    const P = this.P(pid);
    const other = (l) => this.P(l.p1 === pid ? l.p2 : l.p1);
    const u1 = norm2(sub2(other(lines[0]), P)), u2 = norm2(sub2(other(lines[1]), P));
    const cos = u1[0] * u2[0] + u1[1] * u2[1];
    const th = Math.acos(Math.max(-1, Math.min(1, cos)));
    if (th < 1e-3 || Math.abs(th - Math.PI) < 1e-3) { this.app.toast('Lines are parallel', 'err'); return; }
    const t = r / Math.tan(th / 2);
    const bis = norm2([u1[0] + u2[0], u1[1] + u2[1]]);
    const h = r / Math.sin(th / 2);
    this.app.pushUndo();
    const T1 = this.addPoint(P[0] + u1[0] * t, P[1] + u1[1] * t);
    const T2 = this.addPoint(P[0] + u2[0] * t, P[1] + u2[1] * t);
    const Cc = this.addPoint(P[0] + bis[0] * h, P[1] + bis[1] * h);
    lines[0][lines[0].p1 === pid ? 'p1' : 'p2'] = T1;
    lines[1][lines[1].p1 === pid ? 'p1' : 'p2'] = T2;
    const c = this.P(Cc), a = this.P(T1), b = this.P(T2);
    const cross = (a[0] - c[0]) * (b[1] - c[1]) - (a[1] - c[1]) * (b[0] - c[0]);
    const arc = this.addEntity(cross > 0 ? { type: 'arc', c: Cc, p1: T1, p2: T2 } : { type: 'arc', c: Cc, p1: T2, p2: T1 });
    this.addConstraint({ type: 'tangent', e1: lines[0].id, e2: arc });
    this.addConstraint({ type: 'tangent', e1: lines[1].id, e2: arc });
    this.addConstraint({ type: 'radius', e: arc, value: fmt(r), off: [bis[0] * r, bis[1] * r] });
    // re-point constraints that referenced the old corner when it is no longer used
    this._gc();
    this.solve();
  }

  trim(eid, uv) {
    const e = this.E(eid); if (!e || !uv) return;
    if (e.type === 'spline' || e.type === 'ellipse') { this._trimCurve(e, uv); return; }
    if (!ANALYTIC.has(e.type)) { this.app.toast(`Trim is not supported for ${e.type}s (delete it instead)`, 'err'); return; }
    const others = this.f.entities.filter((o) => o.id !== eid && o.type !== 'point');
    const P = (id) => this.P(id);
    const inter = []; // parameters on e
    const lineParam = (a, b, p) => { const dx = b[0] - a[0], dy = b[1] - a[1]; return ((p[0] - a[0]) * dx + (p[1] - a[1]) * dy) / (dx * dx + dy * dy); };
    const pts = (o) => intersections(o, e, this.f.points);
    for (const o of others) for (const p of pts(o)) inter.push({ p, with: o.id });
    this.app.pushUndo();
    const onConstraint = (pid, other) => {
      const o = this.E(other);
      if (o.type === 'spline') return;
      this.addConstraint({ type: o.type === 'line' ? 'pointOnLine' : 'pointOnCircle', p: pid, e: other });
    };
    if (e.type === 'line') {
      const a = P(e.p1), b = P(e.p2);
      const tc = lineParam(a, b, uv);
      const ts = inter.map((i) => ({ ...i, t: lineParam(a, b, i.p) })).filter((i) => i.t > 1e-6 && i.t < 1 - 1e-6).sort((x, y) => x.t - y.t);
      const lo = ts.filter((i) => i.t < tc).pop(), hi = ts.find((i) => i.t > tc);
      if (!lo && !hi) { this.f.entities = this.f.entities.filter((x) => x.id !== eid); }
      else if (lo && hi) {
        const pl = this.addPoint(...lo.p), ph = this.addPoint(...hi.p);
        const oldP2 = e.p2; e.p2 = pl;
        const nl = this.addEntity({ type: 'line', p1: ph, p2: oldP2, construction: e.construction });
        onConstraint(pl, lo.with); onConstraint(ph, hi.with);
        // copy orientation constraints to the new piece
        for (const c of [...this.f.constraints]) if (['horizontal', 'vertical'].includes(c.type) && c.e === eid) this.addConstraint({ type: c.type, e: nl });
        this.f.constraints = this.f.constraints.filter((c) => !(c.type === 'length' && c.e === eid));
      } else if (lo) { const pl = this.addPoint(...lo.p); e.p2 = pl; onConstraint(pl, lo.with); }
      else { const ph = this.addPoint(...hi.p); e.p1 = ph; onConstraint(ph, hi.with); }
    } else {
      const c = P(e.c);
      const ang = (p) => Math.atan2(p[1] - c[1], p[0] - c[0]);
      const N = (x) => ((x % (2 * Math.PI)) + 2 * Math.PI) % (2 * Math.PI);
      if (e.type === 'circle') {
        const as = inter.map((i) => ({ ...i, a: N(ang(i.p)) })).sort((x, y) => x.a - y.a);
        if (as.length < 2) { this.f.entities = this.f.entities.filter((x) => x.id !== eid); }
        else {
          const ac = N(ang(uv));
          let k = as.findIndex((i) => i.a > ac); if (k < 0) k = 0;
          const hi = as[k], lo = as[(k - 1 + as.length) % as.length];
          // remove lo→hi (ccw); keep arc from hi to lo
          const ph = this.addPoint(...hi.p), pl = this.addPoint(...lo.p);
          e.type = 'arc'; e.p1 = ph; e.p2 = pl; delete e.r;
          onConstraint(ph, hi.with); onConstraint(pl, lo.with);
          this.f.constraints = this.f.constraints.filter((q) => !(q.type === 'diameter' && q.e === eid));
        }
      } else {
        const a1 = ang(P(e.p1));
        const rel = (p) => N(ang(p) - a1);
        const span = rel(P(e.p2)) || 2 * Math.PI;
        const tc = rel(uv);
        const ts = inter.map((i) => ({ ...i, t: rel(i.p) })).filter((i) => i.t > 1e-6 && i.t < span - 1e-6).sort((x, y) => x.t - y.t);
        const lo = ts.filter((i) => i.t < tc).pop(), hi = ts.find((i) => i.t > tc);
        if (!lo && !hi) this.f.entities = this.f.entities.filter((x) => x.id !== eid);
        else if (lo && hi) {
          const pl = this.addPoint(...lo.p), ph = this.addPoint(...hi.p);
          const oldP2 = e.p2; e.p2 = pl;
          this.addEntity({ type: 'arc', c: e.c, p1: ph, p2: oldP2, construction: e.construction });
          onConstraint(pl, lo.with); onConstraint(ph, hi.with);
        } else if (lo) { const pl = this.addPoint(...lo.p); e.p2 = pl; onConstraint(pl, lo.with); }
        else { const ph = this.addPoint(...hi.p); e.p1 = ph; onConstraint(ph, hi.with); }
      }
    }
    this._gc();
    this.solve();
  }

  // ================================================================ Stage 4E: tool dispatch hooks
  // (called by core.setTool / cancelTool / _toolHint / onPointer, create._click / _move, typein.onKey and render.renderPreview)
  _modSetTool(name) {
    if (!MOD_TOOLS.has(name)) return;
    if (name === 'sk_chamfer') this._chamferPanel();
    else if (name === 'sk_move' || name === 'sk_scale') this._xfStart();
  }

  _modCancel() { this._panelClose(); }

  _modClick(e) {
    if (!MOD_TOOLS.has(this.tool)) return false;
    const t = this.tool;
    if (t === 'sk_chamfer') {
      const hit = this.hitTest(e, { noOrigin: true });
      if (hit && hit.type === 'point') this.chamferCorner(hit.id, this._chamferOpts());
      else if (hit && hit.type === 'entity' && (this.E(hit.id) || {}).type === 'line') this._chamferLinePick(hit.id);
      return true;
    }
    if (t === 'break') {
      const hit = this.hitTest(e);
      if (hit && hit.type === 'entity') this.breakCurve(hit.id, this.uvFromEvent(e));
      return true;
    }
    if (t === 'sk_move' || t === 'sk_scale') return this._xfClick(e);
    return this._tanClick(e);
  }

  _modMove(e) {
    if (!MOD_TOOLS.has(this.tool)) return false;
    if (this.tool === 'sk_move' || this.tool === 'sk_scale') return this._xfMove(e);
    if (this.tool === 'circle_2tan' || this.tool === 'circle_3tan' || this.tool === 'line_tangent') return this._tanMove(e);
    this._hoverMove(e);
    return true;
  }

  _modPointer(type, e) {
    if (this.tool === 'sk_move') return this._xfPointer(type, e);
    return false;
  }

  _modPreview() {
    if (!MOD_TOOLS.has(this.tool)) return false;
    if (this.tool === 'sk_move' || this.tool === 'sk_scale') this._xfPreview();
    else if (this.tool === 'circle_2tan' || this.tool === 'circle_3tan' || this.tool === 'line_tangent') this._tanPreview();
    return true;
  }

  _modKey(e) {
    if (!MOD_TOOLS.has(this.tool)) return false;
    const t = this.tool, ts = this.ts || {};
    if (e.key === 'Escape') {
      if ((t === 'circle_2tan' || t === 'circle_3tan' || t === 'line_tangent' || t === 'sk_chamfer') && ts.items && ts.items.length) {
        ts.items = []; ts.cursor = null; this.sel = [];
        this.viewer.previewGroup.clear(); this.app.setHint(this._toolHint()); this.render(); return true;
      }
      if (t === 'sk_move' || t === 'sk_scale') this.sel = [];
      this.cancelTool(); this.render(); return true;
    }
    if (e.key === 'Enter') { if (t === 'sk_move' || t === 'sk_scale') this._xfEnter(); return true; }
    if (/^[0-9.]$/.test(e.key)) {
      if (t === 'circle_2tan' && ts.items.length === 2) {
        const cur = ts.cursor; const s = cur ? this.screenOf(cur[0], cur[1]) : { x: 200, y: 200 };
        this._typeinOpen(s.x + 20, s.y + 20, e.key, (val) => { if (val !== null && val.trim()) this._tan2Typed(val.trim()); }, true);
        e.preventDefault(); return true;
      }
      if (this._panelFocusFirst(e.key)) { e.preventDefault(); return true; }
    }
    return false;
  }

  _modHint() {
    const t = this.tool, ts = this.ts || {};
    if (!MOD_TOOLS.has(t)) return '';
    if (t === 'sk_chamfer') {
      const o = this._chamferOpts();
      const what = o.type === 'equal' ? `equal distance ${o.d1}` : o.type === 'two' ? `distances ${o.d1} / ${o.d2}` : `distance ${o.d1}, angle ${o.angle}°`;
      return `Click a corner shared by two lines (or the two lines) to chamfer it: ${what}. Change the type and sizes in the panel.`;
    }
    if (t === 'break') return 'Click a curve to break it at the nearest intersections on each side of the click (no intersection: at the clicked point).';
    if (t === 'sk_move' || t === 'sk_scale') return this._xfHint();
    return this._tanHint();
  }

  // small preview helper: polyline (sketch uv) into the preview group
  _pvAdd(pts2, dashed, color = C.preview) {
    if (!pts2 || pts2.length < 2 || pts2.some((p) => !p)) return;
    const g = new THREE.BufferGeometry().setFromPoints(pts2.map((p) => to3(this.basis, p[0], p[1])));
    const mat = dashed ? new THREE.LineDashedMaterial({ color, dashSize: this.viewer.pixelSize() * 5, gapSize: this.viewer.pixelSize() * 4, depthTest: false })
      : new THREE.LineBasicMaterial({ color, depthTest: false });
    const l = new THREE.Line(g, mat); if (dashed) l.computeLineDistances(); l.renderOrder = 7;
    this.viewer.previewGroup.add(l);
  }
  _pvDot(p, color = C.sel, size = 7) {
    const d = new THREE.Points(new THREE.BufferGeometry().setFromPoints([to3(this.basis, p[0], p[1])]), new THREE.PointsMaterial({ color, size, sizeAttenuation: false, depthTest: false }));
    d.renderOrder = 8; this.viewer.previewGroup.add(d);
  }

  // ================================================================ sketch chamfer
  _chamferOpts() {
    const o = Object.assign({ type: 'equal', d1: '2', d2: '2', angle: '45' }, this.app.prefs.skChamfer || {});
    return o;
  }

  _chamferPanel() {
    const o = this._chamferOpts();
    this._panelOpen('Chamfer', [
      { key: 'type', label: 'Type', type: 'select', value: o.type, options: [['equal', 'Equal distance'], ['two', 'Two distances'], ['angle', 'Distance and angle']] },
      { key: 'd1', label: 'Distance', value: o.d1 },
      { key: 'd2', label: 'Distance 2', value: o.d2, show: (v) => v.type === 'two' },
      { key: 'angle', label: 'Angle (°)', value: o.angle, show: (v) => v.type === 'angle' },
    ], {
      onInput: (v) => { this.app.prefs.skChamfer = { type: v.type, d1: v.d1, d2: v.d2, angle: v.angle }; this.app.savePrefs(); this.app.setHint(this._toolHint()); },
      onCancel: () => { this.cancelTool(); this.render(); },
      buttons: ['close'],
    });
  }

  // two picked lines: the corner they share
  _chamferLinePick(lid) {
    const ts = this.ts; ts.items = ts.items || [];
    if (ts.items.includes(lid)) return;
    ts.items.push(lid);
    this.sel = ts.items.map((id) => ({ type: 'entity', id }));
    if (ts.items.length === 2) {
      const [a, b] = ts.items.map((id) => this.E(id));
      const shared = [a.p1, a.p2].find((p) => p === b.p1 || p === b.p2);
      ts.items = []; this.sel = [];
      if (!shared) this.app.toast('The two lines must share a corner point', 'err');
      else this.chamferCorner(shared, this._chamferOpts(), [a.id, b.id]);
    }
    this.render();
  }

  // chamfer the corner pid of two lines. The corner point stays as a construction corner (two construction lines along the
  // trimmed lines, held collinear), so constraints / dimensions to it keep working; the setbacks are dimensioned on those lines.
  chamferCorner(pid, o, pick) {
    let lines = this.f.entities.filter((e) => e.type === 'line' && !e.construction && (e.p1 === pid || e.p2 === pid));
    if (pick) lines = pick.map((id) => this.E(id));
    if (lines.length !== 2) { this.app.toast('Pick a corner shared by exactly two lines', 'err'); return false; }
    const P = this.P(pid);
    const other = (l) => this.P(l.p1 === pid ? l.p2 : l.p1);
    const len = lines.map((l) => dist2(other(l), P));
    const u = lines.map((l) => norm2(sub2(other(l), P)));
    const th = Math.acos(Math.max(-1, Math.min(1, u[0][0] * u[1][0] + u[0][1] * u[1][1])));
    if (th < 1e-3 || Math.abs(th - Math.PI) < 1e-3) { this.app.toast('Lines are parallel', 'err'); return false; }
    const ev = (s) => this.app.evalExpr(s);
    const d1 = ev(o.d1);
    let d2 = o.type === 'two' ? ev(o.d2) : d1;
    const ang = ev(o.angle);
    if (o.type === 'angle') {
      const a = ang * Math.PI / 180;
      if (!(a > 0) || a + th >= Math.PI - 1e-6) { this.app.toast('Chamfer angle too large for this corner', 'err'); return false; }
      d2 = d1 * Math.sin(a) / Math.sin(th + a);
    }
    if (!(d1 > 0) || !(d2 > 0)) { this.app.toast('Enter positive chamfer distances', 'err'); return false; }
    if (d1 >= len[0] - 1e-6 || d2 >= len[1] - 1e-6) { this.app.toast('Chamfer is larger than the lines', 'err'); return false; }
    this.app.pushUndo();
    const T1 = this.addPoint(P[0] + u[0][0] * d1, P[1] + u[0][1] * d1);
    const T2 = this.addPoint(P[0] + u[1][0] * d2, P[1] + u[1][1] * d2);
    // dimensions / constraints that measure the full lines move to their virtual (corner-to-end) span
    const ends = lines.map((l) => (l.p1 === pid ? l.p2 : l.p1));
    const virt = [null, null];
    const virtLine = (k) => virt[k] || (virt[k] = this.addEntity({ type: 'line', p1: ends[k], p2: pid, construction: true }));
    for (const c of [...this.f.constraints]) {
      lines.forEach((l, k) => {
        if (c.type === 'length' && c.e === l.id) { delete c.e; c.type = 'distance'; c.a = ends[k]; c.b = pid; }
        else if ((c.type === 'midpoint' && c.e === l.id) || (c.type === 'equal' && (c.e1 === l.id || c.e2 === l.id))) {
          const v = virtLine(k);
          if (c.e === l.id) c.e = v; if (c.e1 === l.id) c.e1 = v; if (c.e2 === l.id) c.e2 = v;
        }
      });
    }
    lines[0][lines[0].p1 === pid ? 'p1' : 'p2'] = T1;
    lines[1][lines[1].p1 === pid ? 'p1' : 'p2'] = T2;
    const ch = this.addEntity({ type: 'line', p1: T1, p2: T2 });
    const cl1 = this.addEntity({ type: 'line', p1: pid, p2: T1, construction: true });
    const cl2 = this.addEntity({ type: 'line', p1: pid, p2: T2, construction: true });
    this.addConstraint({ type: 'collinear', e1: lines[0].id, e2: cl1 });
    this.addConstraint({ type: 'collinear', e1: lines[1].id, e2: cl2 });
    // dimension labels outside the corner
    const bis = norm2([u[0][0] + u[1][0], u[0][1] + u[1][1]]);
    const s = Math.max(d1, d2) * 0.5 + 3;
    const offFor = (uk) => { let n = [-uk[1], uk[0]]; if (n[0] * bis[0] + n[1] * bis[1] > 0) n = [-n[0], -n[1]]; return [n[0] * s, n[1] * s]; };
    this.addConstraint({ type: 'length', e: cl1, value: String(o.d1).trim(), off: offFor(u[0]) });
    if (o.type === 'equal') this.addConstraint({ type: 'equal', e1: cl1, e2: cl2 });
    else if (o.type === 'two') this.addConstraint({ type: 'length', e: cl2, value: String(o.d2).trim(), off: offFor(u[1]) });
    else this.addConstraint({ type: 'angle', e1: lines[0].id, e2: ch, value: String(o.angle).trim(), off: [bis[0] * s * 0.6 + u[0][0] * d1, bis[1] * s * 0.6 + u[0][1] * d1] });
    this.solve();
    return true;
  }

  // ================================================================ curve parameterisation (break, spline / ellipse trim)
  // {closed, span, at(t) -> [u,v], tOf(p) -> t}; line t in [0,1], arc / circle / ellipse = angle, spline = segment index + fraction
  _cparam(e) {
    const P = (id) => this.P(id);
    if (e.type === 'line') {
      const a = P(e.p1), b = P(e.p2), d = sub2(b, a), l2 = d[0] * d[0] + d[1] * d[1] || 1;
      return { closed: false, span: 1, at: (t) => [a[0] + d[0] * t, a[1] + d[1] * t], tOf: (p) => ((p[0] - a[0]) * d[0] + (p[1] - a[1]) * d[1]) / l2 };
    }
    if (e.type === 'arc' || e.type === 'circle') {
      const c = P(e.c), r = this._radius(e.id);
      const a1 = e.type === 'arc' ? Math.atan2(P(e.p1)[1] - c[1], P(e.p1)[0] - c[0]) : 0;
      const span = e.type === 'arc' ? (N2PI(Math.atan2(P(e.p2)[1] - c[1], P(e.p2)[0] - c[0]) - a1) || TAU) : TAU;
      return { closed: e.type === 'circle', span, at: (t) => [c[0] + r * Math.cos(a1 + t), c[1] + r * Math.sin(a1 + t)], tOf: (p) => N2PI(Math.atan2(p[1] - c[1], p[0] - c[0]) - a1) };
    }
    if (e.type === 'ellipse') {
      const c = P(e.c), m = P(e.p1), a = dist2(m, c) || 1e-9, d = [(m[0] - c[0]) / a, (m[1] - c[1]) / a], q = [-d[1], d[0]], r2 = +e.r2 || 1e-9;
      return {
        closed: true, span: TAU, step: TAU / 96,
        at: (t) => [c[0] + d[0] * a * Math.cos(t) + q[0] * r2 * Math.sin(t), c[1] + d[1] * a * Math.cos(t) + q[1] * r2 * Math.sin(t)],
        tOf: (p) => { const v = sub2(p, c); return N2PI(Math.atan2((v[0] * q[0] + v[1] * q[1]) / r2, (v[0] * d[0] + v[1] * d[1]) / a)); },
      };
    }
    if (e.type === 'spline') {
      const segs = splineBeziers(e.pts.map(P), !!e.closed); const n = segs.length;
      if (!n) return null;
      const at = (t) => {
        let i = Math.floor(t); if (i >= n) i = n - 1; if (i < 0) i = 0;
        const x = t - i, s = 1 - x, b = segs[i].b, w = [s * s * s, 3 * s * s * x, 3 * s * x * x, x * x * x];
        return [0, 1].map((k) => w[0] * b[0][k] + w[1] * b[1][k] + w[2] * b[2][k] + w[3] * b[3][k]);
      };
      const f = (p) => (t) => { const q = at(t); return (q[0] - p[0]) ** 2 + (q[1] - p[1]) ** 2; };
      const tOf = (p) => {
        const g = f(p); let bt = 0, bd = Infinity;
        for (let j = 0; j <= n * 32; j++) { const v = g(j / 32); if (v < bd) { bd = v; bt = j / 32; } }
        let lo = Math.max(0, bt - 1 / 32), hi = Math.min(n, bt + 1 / 32);
        for (let k = 0; k < 50; k++) { const m1 = lo + (hi - lo) / 3, m2 = hi - (hi - lo) / 3; if (g(m1) < g(m2)) hi = m2; else lo = m1; }
        return (lo + hi) / 2;
      };
      return { closed: !!e.closed, span: n, step: 1 / 16, at, tOf, nFit: e.closed ? n : n + 1 };
    }
    return null;
  }

  // signed distance to an analytic curve (for refining polyline intersections), or null
  _sdist(o) {
    if (o.type === 'line') { const a = this.P(o.p1), b = this.P(o.p2), d = norm2(sub2(b, a)); return (p) => (p[0] - a[0]) * d[1] - (p[1] - a[1]) * d[0]; }
    if (o.type === 'circle' || o.type === 'arc') { const c = this.P(o.c), r = this._radius(o.id); return (p) => dist2(p, c) - r; }
    return null;
  }

  // intersections of entity e with every other curve: [{p, with, t}] sorted by t
  _hitsOn(e, cp) {
    const out = [];
    for (const o of this.f.entities) {
      if (o.id === e.id || o.type === 'point') continue;
      const g = !ANALYTIC.has(e.type) ? this._sdist(o) : null;
      for (const p0 of intersections(o, e, this.f.points)) {
        let t = cp.tOf(p0), p = p0;
        if (g && cp.step) { // polyline approximation -> refine on the exact curve
          const h = cp.step * 1.5;
          let lo = t - h, hi = t + h;
          if (!cp.closed) { lo = Math.max(lo, 0); hi = Math.min(hi, cp.span); }
          let glo = g(cp.at(cp.closed ? N2PI(lo) : lo)), ghi = g(cp.at(cp.closed ? N2PI(hi) : hi));
          if (glo * ghi < 0) {
            for (let k = 0; k < 60; k++) { const m = (lo + hi) / 2, gm = g(cp.at(cp.closed ? N2PI(m) : m)); if (gm * glo <= 0) { hi = m; ghi = gm; } else { lo = m; glo = gm; } }
            t = (lo + hi) / 2; if (cp.closed) t = N2PI(t);
            p = cp.at(t);
          }
        }
        out.push({ p, with: o.id, t });
      }
    }
    out.sort((a, b) => a.t - b.t);
    return out.filter((h, i) => i === 0 || Math.abs(h.t - out[i - 1].t) > 1e-7);
  }

  // point / curve attachment of a new end point to the curve it meets
  _attach(pid, other) {
    if (other === 'XAXIS' || other === 'YAXIS') { this.addConstraint({ type: 'pointOnLine', p: pid, e: other }); return; }
    const o = this.E(other);
    if (!o || o.type === 'spline' || o.type === 'point') return;
    this.addConstraint({ type: o.type === 'line' ? 'pointOnLine' : 'pointOnCircle', p: pid, e: other });
  }

  // a point for a break at parameter b.t: an existing spline fit point when the break sits on one, else a new attached point
  _breakPoint(e, cp, b) {
    if (e.type === 'spline') {
      const k = Math.round(b.t);
      if (Math.abs(b.t - k) < 1e-6) { const pid = e.pts[cp.closed ? k % e.pts.length : k]; if (pid) return pid; }
    }
    const pid = this.addPoint(b.p[0], b.p[1]);
    if (b.with) this._attach(pid, b.with);
    return pid;
  }

  // fit point ids of the piece tA..tB (tB > tA; closed curves may wrap past span) of a spline / ellipse. The piece is a
  // new fit-point spline: the old fit points in the range plus the two cut points, with extra points sampled from the
  // original curve wherever the new spline would drift away from it (see _refineFit), so the shape is kept.
  _pieceIds(e, cp, tA, tB, idA, idB) {
    const wrap = (t) => (cp.closed ? ((t % cp.span) + cp.span) % cp.span : t);
    const items = [{ t: tA, id: idA, p: this.P(idA) }];
    if (e.type === 'spline') {
      const n = e.pts.length;
      const cand = [];
      for (let k = 0; k < cp.nFit; k++) { cand.push([k, k]); if (cp.closed) cand.push([k + cp.span, k]); }
      cand.sort((a, b) => a[0] - b[0]);
      for (const [t, k] of cand) if (t > tA + 0.02 && t < tB - 0.02) items.push({ t, id: e.pts[k % n], p: this.P(e.pts[k % n]) });
    } else { // ellipse: sampled fit points (the piece becomes a fit-point spline)
      const m = Math.max(2, Math.round((tB - tA) / TAU * 24));
      for (let j = 1; j <= m; j++) { const t = tA + (tB - tA) * j / (m + 1); items.push({ t, id: null, p: cp.at(wrap(t)) }); }
    }
    items.push({ t: tB, id: idB, p: this.P(idB) });
    this._refineFit(cp, items, wrap);
    return items.map((it) => it.id || (it.id = this.addPoint(it.p[0], it.p[1])));
  }

  // insert fit points (sampled from the original curve, by halving the worst interval) until the centripetal spline
  // through `items` stays within tol of the original over the range
  _refineFit(cp, items, wrap, tol = 0.005) {
    const tA = items[0].t, tB = items[items.length - 1].t;
    const stepO = (cp.step || 1 / 16) / 8;
    const no = Math.max(8, Math.ceil((tB - tA) / stepO));
    const orig = [];
    for (let k = 0; k <= no; k++) { const t = tA + (tB - tA) * k / no; orig.push({ t, p: cp.at(wrap(t)) }); }
    const dseg = (p, a, b) => {
      const dx = b[0] - a[0], dy = b[1] - a[1], l2 = dx * dx + dy * dy;
      const u = l2 > 1e-18 ? Math.max(0, Math.min(1, ((p[0] - a[0]) * dx + (p[1] - a[1]) * dy) / l2)) : 0;
      return Math.hypot(p[0] - a[0] - dx * u, p[1] - a[1] - dy * u);
    };
    const dpoly = (p, poly) => { let d = Infinity; for (let k = 0; k + 1 < poly.length; k++) d = Math.min(d, dseg(p, poly[k].p, poly[k + 1].p)); return d; };
    const oPoly = orig;
    for (let iter = 0; iter < 80 && items.length < 400; iter++) {
      const segs = splineBeziers(items.map((it) => it.p), false);
      const nw = [];
      for (const { b } of segs) for (let k = nw.length ? 1 : 0; k <= 48; k++) {
        const x = k / 48, s = 1 - x, w = [s * s * s, 3 * s * s * x, 3 * s * x * x, x * x * x];
        nw.push({ p: [0, 1].map((c) => w[0] * b[0][c] + w[1] * b[1][c] + w[2] * b[2][c] + w[3] * b[3][c]) });
      }
      let worst = 0, wt = null;
      for (const o of orig) { const d = dpoly(o.p, nw); if (d > worst) { worst = d; wt = o.t; } }
      for (const q of nw) { // new-curve sample -> nearest original sample gives the parameter
        const d = dpoly(q.p, oPoly);
        if (d > worst) { worst = d; let bt = tA, bd = Infinity; for (const o of orig) { const dd = Math.hypot(o.p[0] - q.p[0], o.p[1] - q.p[1]); if (dd < bd) { bd = dd; bt = o.t; } } wt = bt; }
      }
      if (worst <= tol || wt == null) break;
      let k = items.findIndex((it, i) => i + 1 < items.length && wt >= it.t && wt <= items[i + 1].t);
      if (k < 0) break;
      const t = (items[k].t + items[k + 1].t) / 2;
      if (items[k + 1].t - items[k].t < 1e-6) break;
      items.splice(k + 1, 0, { t, id: null, p: cp.at(wrap(t)) });
    }
  }

  // replace a spline / ellipse by spline pieces (the first keeps the entity id)
  _setPieces(e, pieces) {
    if (e.type === 'ellipse') {
      this.f.constraints = this.f.constraints.filter((c) => c.e !== e.id && c.e1 !== e.id && c.e2 !== e.id);
      delete e.c; delete e.p1; delete e.r2; e.type = 'spline';
    }
    delete e.closed;
    e.pts = pieces[0];
    const out = [e.id];
    for (const pts of pieces.slice(1)) out.push(this.addEntity({ type: 'spline', pts, ...(e.construction ? { construction: true } : {}) }));
    return out;
  }

  // ---- trim of splines and ellipses: the clicked span between the nearest intersections is removed. Splines are cut
  // at the exact intersection points; the kept piece is a new fit-point spline that follows the original curve (extra fit
  // points are added near the cut where needed); a trimmed ellipse becomes a fit-point spline sampled on it.
  _trimCurve(e, uv) {
    const cp = this._cparam(e); if (!cp) return;
    const eps = 1e-6 * cp.span;
    const hits = this._hitsOn(e, cp).filter((h) => cp.closed || (h.t > eps && h.t < cp.span - eps));
    const tc = cp.tOf(uv);
    this.app.pushUndo();
    let pieces = null;
    if (!cp.closed) {
      const lo = hits.filter((h) => h.t < tc).pop(), hi = hits.find((h) => h.t > tc);
      if (lo || hi) {
        pieces = [];
        const first = e.pts[0], last = e.pts[e.pts.length - 1];
        if (lo) pieces.push(this._pieceIds(e, cp, 0, lo.t, first, this._breakPoint(e, cp, lo)));
        if (hi) pieces.push(this._pieceIds(e, cp, hi.t, cp.span, this._breakPoint(e, cp, hi), last));
      }
    } else if (hits.length >= 2) {
      let k = hits.findIndex((h) => h.t > tc); if (k < 0) k = 0;
      const hi = hits[k], lo = hits[(k - 1 + hits.length) % hits.length];
      const tB = lo.t <= hi.t ? lo.t + cp.span : lo.t;
      pieces = [this._pieceIds(e, cp, hi.t, tB, this._breakPoint(e, cp, hi), this._breakPoint(e, cp, lo))];
    }
    if (!pieces) this.f.entities = this.f.entities.filter((x) => x.id !== e.id);
    else this._setPieces(e, pieces);
    this._gc();
    this.solve();
  }

  // ---- break: split a curve at the nearest intersections on each side of the click, or at the clicked point when
  // it crosses nothing. Pieces share the break points; lines stay collinear (H / V copied), arcs keep their centre.
  breakCurve(eid, uv) {
    const e = this.E(eid); if (!e || !uv || e.type === 'point') return false;
    const cp = this._cparam(e); if (!cp) return false;
    const eps = 1e-6 * cp.span;
    const hits = this._hitsOn(e, cp).filter((h) => cp.closed || (h.t > eps && h.t < cp.span - eps));
    let tc = cp.tOf(uv);
    if (!cp.closed) tc = Math.min(Math.max(tc, eps * 10), cp.span - eps * 10);
    let br;
    if (!cp.closed) {
      const lo = hits.filter((h) => h.t < tc).pop(), hi = hits.find((h) => h.t > tc);
      br = [lo, hi].filter(Boolean);
      if (!br.length) br = [{ t: tc, p: cp.at(tc) }];
    } else {
      if (hits.length >= 2) { let k = hits.findIndex((h) => h.t > tc); if (k < 0) k = 0; br = [hits[(k - 1 + hits.length) % hits.length], hits[k]]; }
      else if (hits.length === 1) br = [hits[0], { t: tc, p: cp.at(tc) }];
      else { const t2 = N2PI(tc + cp.span / 2); br = [{ t: tc, p: cp.at(tc) }, { t: t2, p: cp.at(t2) }]; }
      br.sort((a, b) => a.t - b.t);
      if (Math.abs(br[1].t - br[0].t) < 1e-4) { this.app.toast('Click away from the intersection to break a closed curve there', 'err'); return false; }
    }
    this.app.pushUndo();
    const ids = br.map((b) => this._breakPoint(e, cp, b));
    const ts = br.map((b) => b.t);
    const cons = e.construction ? { construction: true } : {};
    if (e.type === 'line') {
      const p1 = e.p1, p2 = e.p2;
      const chain = [p1, ...ids, p2];
      const hv = this.f.constraints.filter((c) => (c.type === 'horizontal' || c.type === 'vertical') && c.e === eid).map((c) => c.type);
      e.p2 = chain[1];
      for (let k = 1; k < chain.length - 1; k++) {
        const nid = this.addEntity({ type: 'line', p1: chain[k], p2: chain[k + 1], ...cons });
        if (hv.length) hv.forEach((t) => this.addConstraint({ type: t, e: nid }));
        else this.addConstraint({ type: 'collinear', e1: eid, e2: nid });
      }
      // the full length is still the distance between the old end points; length-based relations of the old line go
      for (const c of this.f.constraints) if (c.type === 'length' && c.e === eid) { delete c.e; c.type = 'distance'; c.a = p1; c.b = p2; }
      this.f.constraints = this.f.constraints.filter((c) => !((c.type === 'midpoint' && c.e === eid) || (c.type === 'equal' && (c.e1 === eid || c.e2 === eid))));
    } else if (e.type === 'arc') {
      const chain = [e.p1, ...ids, e.p2];
      e.p2 = chain[1];
      for (let k = 1; k < chain.length - 1; k++) this.addEntity({ type: 'arc', c: e.c, p1: chain[k], p2: chain[k + 1], ...cons });
    } else if (e.type === 'circle') {
      e.type = 'arc'; delete e.r; e.p1 = ids[0]; e.p2 = ids[1];
      this.addEntity({ type: 'arc', c: e.c, p1: ids[1], p2: ids[0], ...cons });
    } else { // spline / ellipse
      const pieces = [];
      if (!cp.closed) {
        const fit = [e.pts[0], ...ids, e.pts[e.pts.length - 1]], tt = [0, ...ts, cp.span];
        for (let k = 0; k < fit.length - 1; k++) pieces.push(this._pieceIds(e, cp, tt[k], tt[k + 1], fit[k], fit[k + 1]));
      } else {
        pieces.push(this._pieceIds(e, cp, ts[0], ts[1], ids[0], ids[1]));
        pieces.push(this._pieceIds(e, cp, ts[1], ts[0] + cp.span, ids[1], ids[0]));
      }
      this._setPieces(e, pieces);
    }
    this._gc();
    this.solve();
    return true;
  }

  // ---- extend helpers
  _endConnected(pid, eid) { return this.f.entities.some((o) => o.id !== eid && entityPointIds(o).includes(pid)); }

  // clicked right on a free end point: extend the curve that ends there
  _extendAtPoint(pid) {
    const ends = (x) => (x.type === 'line' || x.type === 'arc' ? [x.p1, x.p2] : x.type === 'spline' && !x.closed ? [x.pts[0], x.pts[x.pts.length - 1]] : []);
    const ls = this.f.entities.filter((x) => ends(x).includes(pid));
    if (ls.length === 1) this.extend(ls[0].id, this.P(pid)); else this.app.toast('Click near the free end of a line, arc or spline', 'err');
  }

  _extendArc(e, uv) {
    const c = this.P(e.c), r = this._radius(e.id);
    const ang = (p) => Math.atan2(p[1] - c[1], p[0] - c[0]);
    const a1 = ang(this.P(e.p1)), a2 = ang(this.P(e.p2)), span = N2PI(a2 - a1) || TAU;
    const atP2 = dist2(uv, this.P(e.p2)) <= dist2(uv, this.P(e.p1));
    const pid = atP2 ? e.p2 : e.p1;
    if (this._endConnected(pid, e.id)) { this.app.toast('That end is connected to other geometry', 'err'); return; }
    const tmp = { id: '__ext', type: 'circle', c: e.c, r };
    let best = null;
    for (const o of this.f.entities) {
      if (o.id === e.id || o.type === 'point') continue;
      for (const x of intersections(o, tmp, this.f.points)) {
        const adv = atP2 ? N2PI(ang(x) - a2) : N2PI(a1 - ang(x));
        if (adv > 1e-6 && adv < TAU - span - 1e-6 && (!best || adv < best.adv)) best = { adv, id: o.id };
      }
    }
    if (!best) { this.app.toast('No curve to extend to', 'err'); return; }
    this.app.pushUndo();
    const ta = atP2 ? a2 + best.adv : a1 - best.adv;
    const target = [c[0] + r * Math.cos(ta), c[1] + r * Math.sin(ta)];
    this.f.points[pid] = target;
    this._attach(pid, best.id);
    this.solve({ points: { [pid]: target } });
  }

  _extendSpline(e, uv) {
    const first = e.pts[0], last = e.pts[e.pts.length - 1];
    const atStart = dist2(uv, this.P(first)) < dist2(uv, this.P(last));
    const pid = atStart ? first : last;
    if (this._endConnected(pid, e.id)) { this.app.toast('That end is connected to other geometry', 'err'); return; }
    const segs = splineBeziers(e.pts.map((id) => this.P(id)), false);
    if (!segs.length) return;
    const b = atStart ? segs[0].b : segs[segs.length - 1].b;
    let dir = atStart ? sub2(b[0], b[1]) : sub2(b[3], b[2]);
    if (Math.hypot(dir[0], dir[1]) < 1e-12) dir = atStart ? sub2(b[0], b[3]) : sub2(b[3], b[0]);
    dir = norm2(dir);
    const from = this.P(pid);
    let best = null;
    for (const o of this.f.entities) {
      if (o.id === e.id || o.type === 'point') continue;
      for (const t of rayHits(from, dir, o, this.f.points)) if (t > 1e-6 && (!best || t < best.t)) best = { t, id: o.id };
    }
    if (!best) { this.app.toast('No curve to extend to', 'err'); return; }
    this.app.pushUndo();
    const target = [from[0] + dir[0] * best.t, from[1] + dir[1] * best.t];
    const nid = this.addPoint(target[0], target[1]);
    if (atStart) e.pts.unshift(nid); else e.pts.push(nid);
    this._attach(nid, best.id);
    this.solve({ points: { [nid]: target } });
  }
}
