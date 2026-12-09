// Sketcher part (Stage 4E): 2-tangent circle (two lines + radius), 3-tangent circle (three lines) and the tangent line between
// two circles / arcs. Results are ordinary circles / lines held by tangent (+ point-on-circle) constraints.
// Mixed onto Sketcher.prototype by sketcher.js.
import { entityPolyline } from '../viewer.js';
import { fmt, sub2, norm2 } from './shared.js';

const dist2 = (a, b) => Math.hypot(a[0] - b[0], a[1] - b[1]);

export class TangentPart {
  // infinite line of a sketch line / axis: point a, unit direction d, unit normal n, offset c = n·a
  _tanLine(id) {
    let a, b;
    if (id === 'XAXIS') [a, b] = [[0, 0], [1, 0]];
    else if (id === 'YAXIS') [a, b] = [[0, 0], [0, 1]];
    else { const e = this.E(id); if (!e || e.type !== 'line') return null; a = this.P(e.p1); b = this.P(e.p2); }
    const d = norm2(sub2(b, a)), n = [-d[1], d[0]];
    return { a, d, n, c: n[0] * a[0] + n[1] * a[1] };
  }
  _isTanLine(id) { return id === 'XAXIS' || id === 'YAXIS' || (this.E(id) || {}).type === 'line'; }
  _isTanCircle(id) { const e = this.E(id); return !!e && (e.type === 'circle' || e.type === 'arc'); }

  _tanHint() {
    const t = this.tool, ts = this.ts || {}, k = (ts.items || []).length;
    if (t === 'circle_2tan') return k < 2 ? `Click two lines the circle touches (${k}/2).` : 'Move to choose the side and size, click to place. Type a radius + Enter for an exact size.';
    if (t === 'circle_3tan') return k < 3 ? `Click three lines the circle touches (${k}/3).` : 'Move to choose one of the tangent circles, click to place it.';
    if (t === 'line_tangent') return k ? 'Click the second circle or arc near the side the line touches.' : 'Click the first circle or arc near the side the line touches.';
    return '';
  }

  _tanClick(e) {
    const t = this.tool, ts = this.ts;
    const need = t === 'circle_2tan' ? 2 : t === 'circle_3tan' ? 3 : 2;
    if (t === 'line_tangent') {
      const hit = this.hitTest(e, { noOrigin: true });
      if (!hit || hit.type !== 'entity' || !this._isTanCircle(hit.id)) { this.app.toast('Pick a circle or an arc', 'err'); return true; }
      if (ts.items.length && ts.items[0].id === hit.id) return true;
      ts.items.push({ id: hit.id, uv: this.uvFromEvent(e) });
      this.sel = ts.items.map((it) => ({ type: 'entity', id: it.id }));
      if (ts.items.length === 2) { this._commitTanLine(ts.items[0], ts.items[1]); ts.items = []; this.sel = []; }
      this.app.setHint(this._toolHint()); this.render(); return true;
    }
    if (ts.items.length < need) {
      const hit = this.hitTest(e, { axes: true, noOrigin: true });
      if (!hit || hit.type !== 'entity' || !this._isTanLine(hit.id)) { this.app.toast('Pick a line (or a sketch axis)', 'err'); return true; }
      if (ts.items.includes(hit.id)) return true;
      ts.items.push(hit.id);
      this.sel = ts.items.map((id) => ({ type: 'entity', id }));
      ts.cursor = this.uvFromEvent(e);
      this.app.setHint(this._toolHint()); this.render(); this.renderPreview(); return true;
    }
    const uv = this.uvFromEvent(e); if (!uv) return true;
    const g = t === 'circle_2tan' ? this._tan2Geom(uv) : this._tan3Geom(uv);
    if (!g) { this.app.toast(t === 'circle_2tan' ? 'No tangent circle there: move between the lines' : 'These lines have no tangent circle', 'err'); return true; }
    this._commitTanCircle(ts.items, g);
    return true;
  }

  _tanMove(e) {
    const ts = this.ts, need = this.tool === 'circle_3tan' ? 3 : 2;
    if (this.tool === 'line_tangent' || ts.items.length < need) { this._hoverMove(e); return true; }
    ts.cursor = this.uvFromEvent(e);
    this.renderPreview();
    return true;
  }

  _tanPreview() {
    const ts = this.ts, t = this.tool, uv = ts.cursor;
    if (!uv || t === 'line_tangent') return;
    if ((t === 'circle_2tan' && ts.items.length === 2) || (t === 'circle_3tan' && ts.items.length === 3)) {
      const g = t === 'circle_2tan' ? this._tan2Geom(uv) : this._tan3Geom(uv);
      if (g) {
        this._pvAdd(entityPolyline({ type: 'circle', c: 'x', r: g.r }, { x: g.c }));
        this._pvDot(g.c);
        this.app.setHint(`Radius ${fmt(g.r)} mm — click to place` + (t === 'circle_2tan' ? ', or type a radius + Enter' : ''));
      }
    }
  }

  // circle tangent to the two picked lines on the cursor's side; radius from the cursor unless given
  _tan2Geom(uv, R) {
    const [L1, L2] = this.ts.items.map((id) => this._tanLine(id));
    if (!L1 || !L2) return null;
    const s1 = L1.n[0] * uv[0] + L1.n[1] * uv[1] - L1.c, s2 = L2.n[0] * uv[0] + L2.n[1] * uv[1] - L2.c;
    const g1 = s1 >= 0 ? 1 : -1, g2 = s2 >= 0 ? 1 : -1;
    const cross = L1.d[0] * L2.d[1] - L1.d[1] * L2.d[0];
    if (Math.abs(cross) < 1e-9) { // parallel: the radius is half the gap, centre on the mid line under the cursor
      const dn = L1.n[0] * L2.n[0] + L1.n[1] * L2.n[1];
      const gap = Math.abs(L2.c * dn - L1.c);   // L2's offset expressed along L1's normal
      const r = gap / 2;
      if (r < 1e-9 || Math.abs(s1) > gap || Math.abs(s2) > gap) return null;
      if (R !== undefined && Math.abs(R - r) > 1e-6) return null;
      const off = (L1.c + L2.c * dn) / 2 - (L1.n[0] * uv[0] + L1.n[1] * uv[1]);
      return { c: [uv[0] + L1.n[0] * off, uv[1] + L1.n[1] * off], r };
    }
    if (R !== undefined) { // n1·x = c1 + g1 R, n2·x = c2 + g2 R
      const b1 = L1.c + g1 * R, b2 = L2.c + g2 * R, det = L1.n[0] * L2.n[1] - L1.n[1] * L2.n[0];
      return { c: [(b1 * L2.n[1] - L1.n[1] * b2) / det, (L1.n[0] * b2 - b1 * L2.n[0]) / det], r: R };
    }
    // centre on the bisector g1 s1(x) = g2 s2(x) nearest to the cursor
    const m = [g1 * L1.n[0] - g2 * L2.n[0], g1 * L1.n[1] - g2 * L2.n[1]], k = g1 * L1.c - g2 * L2.c;
    const mm = m[0] * m[0] + m[1] * m[1]; if (mm < 1e-12) return null;
    const f = (m[0] * uv[0] + m[1] * uv[1] - k) / mm;
    const c = [uv[0] - m[0] * f, uv[1] - m[1] * f];
    const r = g1 * (L1.n[0] * c[0] + L1.n[1] * c[1] - L1.c);
    return r > 1e-6 ? { c, r } : null;
  }

  _tan2Typed(val) {
    const R = this.app.evalExpr(val);
    if (!(R > 0)) { this.app.toast('Enter a positive radius', 'err'); return; }
    const g = this._tan2Geom(this.ts.cursor || [0, 0], R);
    if (!g) { this.app.toast('No tangent circle with that radius here', 'err'); return; }
    this._commitTanCircle(this.ts.items, g, val);
  }

  // all circles tangent to three lines; the one whose centre is nearest the cursor
  _tan3Geom(uv) {
    const L = this.ts.items.map((id) => this._tanLine(id));
    if (L.some((l) => !l)) return null;
    const sols = [];
    for (const g of [[1, 1, 1], [1, 1, -1], [1, -1, 1], [-1, 1, 1]]) {
      // n_i · x - g_i r = c_i  (and the mirrored sign set gives the same circle with -r)
      const A = L.map((l, i) => [l.n[0], l.n[1], -g[i]]), b = L.map((l) => l.c);
      const det = (M) => M[0][0] * (M[1][1] * M[2][2] - M[1][2] * M[2][1]) - M[0][1] * (M[1][0] * M[2][2] - M[1][2] * M[2][0]) + M[0][2] * (M[1][0] * M[2][1] - M[1][1] * M[2][0]);
      const D = det(A); if (Math.abs(D) < 1e-12) continue;
      const col = (j) => A.map((row, i) => row.map((v, k) => (k === j ? b[i] : v)));
      const x = det(col(0)) / D, y = det(col(1)) / D, r = det(col(2)) / D;
      if (Math.abs(r) > 1e-6) sols.push({ c: [x, y], r: Math.abs(r) });
    }
    if (!sols.length) return null;
    return sols.reduce((best, s) => (dist2(s.c, uv) < dist2(best.c, uv) ? s : best));
  }

  _commitTanCircle(lines, g, radiusValue) {
    this.app.pushUndo();
    const cid = this.addPoint(g.c[0], g.c[1]);
    const id = this.addEntity({ type: 'circle', c: cid, r: g.r });
    for (const l of lines) this.addConstraint({ type: 'tangent', e1: l, e2: id });
    if (radiusValue !== undefined) this.addConstraint({ type: 'radius', e: id, value: String(radiusValue), off: [g.r * 0.8, g.r * 0.8] });
    this.ts.items = []; this.ts.cursor = null; this.sel = [];
    this.viewer.previewGroup.clear();
    this.app.setHint(this._toolHint());
    this.solve();
  }

  // the common tangent of two circles whose touch points are nearest the two clicks
  _commitTanLine(i1, i2) {
    const e1 = this.E(i1.id), e2 = this.E(i2.id);
    const c1 = this.P(e1.c), c2 = this.P(e2.c), r1 = this._radius(e1.id), r2 = this._radius(e2.id);
    const D = sub2(c1, c2), d = Math.hypot(D[0], D[1]);
    if (d < 1e-9) { this.app.toast('Concentric circles have no common tangent', 'err'); return; }
    const u = [D[0] / d, D[1] / d], w = [-u[1], u[0]];
    let best = null;
    for (const s1 of [1, -1]) for (const s2 of [1, -1]) {
      const m = (s1 * r1 - s2 * r2) / d;   // n·(c1 - c2) = s1 r1 - s2 r2 for the tangent line n·x = k
      if (Math.abs(m) > 1) continue;
      const h = Math.sqrt(Math.max(0, 1 - m * m));
      for (const sg of h > 1e-12 ? [1, -1] : [1]) {
        const n = [u[0] * m + w[0] * h * sg, u[1] * m + w[1] * h * sg];
        const T1 = [c1[0] - s1 * r1 * n[0], c1[1] - s1 * r1 * n[1]], T2 = [c2[0] - s2 * r2 * n[0], c2[1] - s2 * r2 * n[1]];
        if (dist2(T1, T2) < 1e-6) continue;
        const score = dist2(T1, i1.uv) + dist2(T2, i2.uv);
        if (!best || score < best.score) best = { T1, T2, score };
      }
    }
    if (!best) { this.app.toast('One circle lies inside the other: no tangent line', 'err'); return; }
    this.app.pushUndo();
    const p1 = this.addPoint(...best.T1), p2 = this.addPoint(...best.T2);
    const lid = this.addEntity({ type: 'line', p1, p2 });
    this.addConstraint({ type: 'pointOnCircle', p: p1, e: e1.id });
    this.addConstraint({ type: 'pointOnCircle', p: p2, e: e2.id });
    this.addConstraint({ type: 'tangent', e1: lid, e2: e1.id });
    this.addConstraint({ type: 'tangent', e1: lid, e2: e2.id });
    this.solve();
  }
}
