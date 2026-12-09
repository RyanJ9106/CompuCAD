// Sketcher part: creation tool clicks and commits (line, rect, circle, arc, spline, ellipse, polygon, slot, point). Mixed onto Sketcher.prototype by sketcher.js.
import { sub2, norm2 } from './shared.js';
import { isSnapSuspend } from '../platform.js';

export class CreatePart {
  // ------------------------------------------------------------- tool clicks
  _move(e) {
    if (!this.tool) return;
    if (this._modMove && this._modMove(e)) return;   // Stage 4E tools (modify.js)
    if (this.tool === 'dimension' || this._isConstraintTool(this.tool) || ['trim', 'sk_fillet', 'extend', 'sk_mirror', 'sk_pattern_rect'].includes(this.tool) ||
        (this.tool === 'offset' && !this.ts.chain) || (this.tool === 'sk_pattern_circ' && this.ts.phase !== 2)) {
      this._hoverMove(e);
      if (this.tool === 'dimension' && this.ts.items.length) { this.ts.cursor = this.uvFromEvent(e); this.renderPreview(); }
      return;
    }
    if (this.tool === 'offset') { const uv = this.uvFromEvent(e); if (uv) { this.ts.cursor = { u: uv[0], v: uv[1] }; this.renderPreview(); } return; }
    const prev = this.ts.pts.length ? this.ts.pts[this.ts.pts.length - 1] : null;
    const hvTool = this.tool === 'line' || (['rect3', 'ellipse'].includes(this.tool) && this.ts.pts.length === 1);
    let s = this.snap(e, hvTool && prev ? [prev.u, prev.v] : null, this.ts.excludePts);
    if (!s) return;
    s = this._restrictSnap(this._arcTangentSnap(s));
    this.ts.raw = s;
    this.ts.cursor = this._hudApply(s);  // typed (locked) heads-up values hold the cursor (hud.js)
    this._snapGlyph(this.ts.cursor.glyph, e);
    this.renderPreview();
  }

  _click(e) {
    const t = this.tool, ts = this.ts;
    if (this._modClick && this._modClick(e)) return;   // Stage 4E tools (modify.js)
    if (this._isConstraintTool(t)) {
      const hit = this.hitTest(e, { axes: true });
      if (!hit) return;
      ts.items.push(hit);
      this.sel = [...ts.items];
      if (this._tryConstraint(t, ts.items)) { ts.items = []; this.sel = []; }
      this.render();
      return;
    }
    if (t === 'dimension') { this._dimClick(e); return; }
    if (t === 'trim') { const hit = this.hitTest(e); if (hit && hit.type === 'entity') this.trim(hit.id, this.uvFromEvent(e)); return; }
    if (t === 'sk_fillet') { const hit = this.hitTest(e); if (hit && hit.type === 'point') this.filletCorner(hit.id, this.app.prefs.sketchFilletR || 2); return; }
    if (t === 'extend') {
      const hit = this.hitTest(e, { noOrigin: true });
      if (hit && hit.type === 'entity') this.extend(hit.id, this.uvFromEvent(e));
      else if (hit && hit.type === 'point') this._extendAtPoint(hit.id); // clicked right on a curve end
      return;
    }
    if (t === 'offset') { this._offsetClick(e); return; }
    if (t === 'sk_mirror' || t === 'sk_pattern_rect' || t === 'sk_pattern_circ') { this._multiClick(e); return; }

    // line tool: pressing on the chain's last point and dragging draws a tangent arc (released in _arcDragEnd)
    if (t === 'line' && this._arcDragBegin(e)) return;
    let s = ts.cursor;
    if (!s || (isSnapSuspend(e) && !s.free)) {   // no move yet, or Ctrl / Cmd pressed since: snap here
      const prev = ts.pts.length ? ts.pts[ts.pts.length - 1] : null;
      const hvTool = t === 'line' || (['rect3', 'ellipse'].includes(t) && ts.pts.length === 1);
      s = this.snap(e, hvTool && prev ? [prev.u, prev.v] : null, ts.excludePts);
      if (s) s = this._restrictSnap(this._arcTangentSnap(s));
    }
    if (!s) return;
    this._placePoint(s);
  }

  // place the next point of a creation tool (a click, or Enter in the heads-up boxes); typed box values become dims
  _placePoint(s) {
    const t = this.tool, ts = this.ts;
    this._hudTake();
    const n0 = this.f.entities.length, c0 = this.f.constraints.length;
    if (t === 'spline') {
      // clicking the first point again closes the spline; a repeated click (double-click) is ignored
      const last = ts.pts[ts.pts.length - 1];
      if (last && Math.hypot(last.u - s.u, last.v - s.v) < 1e-9) return;
      if (ts.pts.length >= 2 && s.pointId && s.pointId === ts.pts[0].pointId) { this._finishSpline(true); return; }
      const f0 = ts.pts[0];
      if (ts.pts.length >= 2 && !f0.pointId) { const a = this.screenOf(f0.u, f0.v), b = this.screenOf(s.u, s.v); if (Math.hypot(a.x - b.x, a.y - b.y) < 8) { this._finishSpline(true); return; } }
      ts.pts.push(s); this.renderPreview(); return;
    }
    if (t === 'arc_tangent' && !ts.pts.length) {
      const src = s.pointId && this._tangentSource(s.pointId);
      if (!src) { this.app.toast('Start the tangent arc on the end point of a line or arc', 'err'); return; }
      ts.src = src;
    }
    ts.pts.push(s);
    const n = ts.pts.length;
    if (t === 'point') {
      this.app.pushUndo();
      const pid = this.pointFromSnap(s);
      this.addEntity({ type: 'point', p: pid });
      ts.pts = [];
      this.solve();
    } else if (t === 'line') {
      if (n >= 2) this._commitLine(ts.pts[n - 2], ts.pts[n - 1]);
    } else if ((t === 'rect' || t === 'rect_center') && n === 2) {
      this._commitRect(ts.pts[0], ts.pts[1], t === 'rect_center'); ts.pts = [];
    } else if (t === 'circle' && n === 2) {
      this._commitCircle(ts.pts[0], Math.hypot(ts.pts[1].u - ts.pts[0].u, ts.pts[1].v - ts.pts[0].v)); ts.pts = [];
    } else if (t === 'arc' && n === 3) {
      this._commitArc3(ts.pts[0], ts.pts[1], ts.pts[2]); ts.pts = [];
    } else if (t === 'arc_center' && n === 3) {
      this._commitArcCenter(ts.pts[0], ts.pts[1], ts.pts[2]); ts.pts = [];
    } else if (t === 'polygon' && n === 2) {
      this._commitPolygon(ts.pts[0], ts.pts[1]); ts.pts = [];
    } else if (t === 'slot' && n === 3) {
      this._commitSlot(ts.pts[0], ts.pts[1], ts.pts[2]); ts.pts = [];
    } else if (t === 'rect3' && n === 3) {
      this._commitRect3(ts.pts[0], ts.pts[1], ts.pts[2]); ts.pts = [];
    } else if (t === 'circle2' && n === 2) {
      this._commitCircleThrough([ts.pts[0], ts.pts[1]]); ts.pts = [];
    } else if (t === 'circle3' && n === 3) {
      this._commitCircleThrough([ts.pts[0], ts.pts[1], ts.pts[2]]); ts.pts = [];
    } else if (t === 'ellipse' && n === 3) {
      this._commitEllipse(ts.pts[0], ts.pts[1], ts.pts[2]); ts.pts = [];
    } else if (t === 'arc_tangent' && n === 2) {
      this._commitTangentArc(ts.pts[0], ts.pts[1]);
    }
    this._hudAfterCommit(t, n0, c0);
    this.renderPreview();
  }

  // ------------------------------------------------------------- new creation tools
  _finishSpline(closed = false) {
    const ts = this.ts; if (!ts) return;
    const snaps = ts.pts.filter((s, i) => i === 0 || Math.hypot(s.u - ts.pts[i - 1].u, s.v - ts.pts[i - 1].v) > 1e-9);
    ts.pts = [];
    this.viewer.previewGroup.clear();
    if (snaps.length < (closed ? 3 : 2)) { this.renderPreview(); return; }
    this.app.pushUndo();
    const ids = snaps.map((s) => this.pointFromSnap(s));
    this.addEntity(closed ? { type: 'spline', pts: ids, closed: true } : { type: 'spline', pts: ids });
    this.app.setHint(this._toolHint());
    this.solve();
  }

  // the curve (line / arc) ending at point pid, with the outgoing tangent direction there
  _tangentSource(pid) {
    const P = this.P(pid);
    for (const e of this.f.entities) {
      if (e.type === 'line' && (e.p1 === pid || e.p2 === pid)) {
        const o = this.P(e.p1 === pid ? e.p2 : e.p1);
        const d = norm2(sub2(P, o)); return { id: e.id, dir: d };
      }
      if (e.type === 'arc' && (e.p1 === pid || e.p2 === pid)) {
        const c = this.P(e.c); const r = norm2(sub2(P, c));
        const ccw = [-r[1], r[0]];
        return { id: e.id, dir: e.p2 === pid ? ccw : [-ccw[0], -ccw[1]] };
      }
    }
    return null;
  }

  // arc from P (tangent to dir) to Q: returns {c, ccw} or null
  _tangentArcGeom(P, dir, Q) {
    const n = [-dir[1], dir[0]];
    const d = sub2(Q, P);
    const den = 2 * (d[0] * n[0] + d[1] * n[1]);
    if (Math.abs(den) < 1e-9) return null;
    const s = (d[0] * d[0] + d[1] * d[1]) / den;
    return { c: [P[0] + n[0] * s, P[1] + n[1] * s], ccw: s > 0 };
  }

  // arc from point pid leaving tangent to src ({id, dir}) to the snap b; returns {arc, pb} or null
  _addTangentArc(pid, src, b) {
    const P = this.P(pid);
    const g = this._tangentArcGeom(P, src.dir, [b.u, b.v]);
    if (!g || Math.hypot(b.u - P[0], b.v - P[1]) < 1e-6) return null;
    this.app.pushUndo();
    const pb = this.pointFromSnap(b);
    const cid = this.addPoint(g.c[0], g.c[1]);
    const arc = this.addEntity(g.ccw ? { type: 'arc', c: cid, p1: pid, p2: pb } : { type: 'arc', c: cid, p1: pb, p2: pid });
    this._addInferred({ type: 'tangent', e1: src.id, e2: arc });
    return { arc, pb };
  }

  _commitTangentArc(a, b) {
    const ts = this.ts;
    const r = this._addTangentArc(a.pointId, ts.src, b);
    if (!r) { ts.pts.pop(); return; }
    const { arc, pb } = r;
    // continue the chain from the new end
    ts.src = this._tangentSourceOf(arc, pb);
    ts.pts = [{ u: this.P(pb)[0], v: this.P(pb)[1], pointId: pb }];
    this.solve();
  }

  _tangentSourceOf(arcId, pid) {
    const e = this.E(arcId); const c = this.P(e.c), P = this.P(pid); const r = norm2(sub2(P, c));
    const ccw = [-r[1], r[0]];
    return { id: arcId, dir: e.p2 === pid ? ccw : [-ccw[0], -ccw[1]] };
  }

  _commitRect3(a, b, c) {
    const d = sub2([b.u, b.v], [a.u, a.v]); const L = Math.hypot(d[0], d[1]); if (L < 1e-6) return;
    const n = [-d[1] / L, d[0] / L];
    const h = (c.u - a.u) * n[0] + (c.v - a.v) * n[1];
    if (Math.abs(h) < 1e-6) return;
    this.app.pushUndo();
    const p0 = this.pointFromSnap(a), p1 = this.pointFromSnap(b);
    const A = this.P(p0), B = this.P(p1);
    const p2 = this.addPoint(B[0] + n[0] * h, B[1] + n[1] * h), p3 = this.addPoint(A[0] + n[0] * h, A[1] + n[1] * h);
    const ids = [p0, p1, p2, p3];
    const L4 = [0, 1, 2, 3].map((i) => this.addEntity({ type: 'line', p1: ids[i], p2: ids[(i + 1) % 4] }));
    if (a.hv || Math.abs(d[1]) < 1e-9) this.addConstraint({ type: 'horizontal', e: L4[0] });
    else if (Math.abs(d[0]) < 1e-9) this.addConstraint({ type: 'vertical', e: L4[0] });
    this.addConstraint({ type: 'perpendicular', e1: L4[0], e2: L4[1] });
    this.addConstraint({ type: 'parallel', e1: L4[0], e2: L4[2] });
    this.addConstraint({ type: 'parallel', e1: L4[1], e2: L4[3] });
    this.solve();
  }

  _commitCircleThrough(snaps) {
    let c, r;
    if (snaps.length === 2) {
      const [a, b] = snaps; c = [(a.u + b.u) / 2, (a.v + b.v) / 2]; r = Math.hypot(b.u - a.u, b.v - a.v) / 2;
    } else {
      c = this._circleFrom3(snaps[0], snaps[1], snaps[2]); if (!c) return;
      r = Math.hypot(snaps[0].u - c[0], snaps[0].v - c[1]);
    }
    if (!(r > 1e-6)) return;
    this.app.pushUndo();
    const cid = this.addPoint(c[0], c[1]);
    const id = this.addEntity({ type: 'circle', c: cid, r });
    // keep it attached to existing points that were snapped to
    const pinned = snaps.filter((s) => s.pointId);
    for (const s of pinned) {
      if (s.pointId === 'O') this.addConstraint({ type: 'pointOnCircle', p: 'O', e: id });
      else this.addConstraint({ type: 'pointOnCircle', p: s.pointId, e: id });
    }
    if (snaps.length === 2 && pinned.length === 2) {
      // both diameter ends are existing points: center at their midpoint
      const ln = this.addEntity({ type: 'line', p1: snaps[0].pointId, p2: snaps[1].pointId, construction: true });
      this.f.constraints = this.f.constraints.filter((k) => !(k.e === id && k.type === 'pointOnCircle' && k.p === snaps[1].pointId));
      this.addConstraint({ type: 'midpoint', p: cid, e: ln });
    }
    this.solve();
  }

  _commitEllipse(c, m, q) {
    const a = Math.hypot(m.u - c.u, m.v - c.v); if (a < 1e-6) return;
    const d = [(m.u - c.u) / a, (m.v - c.v) / a];
    const r2 = Math.abs((q.u - c.u) * -d[1] + (q.v - c.v) * d[0]);
    if (r2 < 1e-6) return;
    this.app.pushUndo();
    const cid = this.pointFromSnap(c), mid = this.pointFromSnap(m);
    this.addEntity({ type: 'ellipse', c: cid, p1: mid, r2 });
    const ax = this.addEntity({ type: 'line', p1: cid, p2: mid, construction: true });
    if (m.hv) this.addConstraint({ type: m.hv, e: ax });
    this.solve();
  }

  cancelChain() {
    if (this.ts) { this.ts.pts = []; this.ts.chainStart = null; this.ts.lastPid = null; this.ts.lastEnt = null; this.ts.arcDrag = null; }
    this._snapGlyph('');
    this.viewer.previewGroup.clear();
    this._typeinClose();
  }

  _commitLine(a, b, lengthValue) {
    if (Math.hypot(b.u - a.u, b.v - a.v) < 1e-6) { this.ts.pts.pop(); return; }
    this.app.pushUndo();
    const ts = this.ts;
    const pa = ts.lastPid && ts.pts.length > 2 ? ts.lastPid : this.pointFromSnap(a);
    if (!ts.chainStart) ts.chainStart = pa;
    const pb = this.pointFromSnap(b);
    const lid = this.addEntity({ type: 'line', p1: pa, p2: pb });
    if (b.infer) this._applyInfer(b, 'entity', { e: lid });   // H / V, parallel, perpendicular, tangent
    else if (b.hv) this._addInferred({ type: b.hv, e: lid });
    if (lengthValue !== undefined) this.addConstraint({ type: 'length', e: lid, value: lengthValue, off: [0, 0] });
    ts.lastPid = pb; ts.lastEnt = lid;
    ts.pts[ts.pts.length - 1] = { ...b, pointId: pb };
    if (pb === ts.chainStart) this.cancelChain();
    this.solve();
  }

  _commitRect(a, b, centered, dims) {
    this.app.pushUndo();
    let u0, v0, u1, v1;
    if (centered) { const du = Math.abs(b.u - a.u), dv = Math.abs(b.v - a.v); u0 = a.u - du; u1 = a.u + du; v0 = a.v - dv; v1 = a.v + dv; }
    else { u0 = Math.min(a.u, b.u); u1 = Math.max(a.u, b.u); v0 = Math.min(a.v, b.v); v1 = Math.max(a.v, b.v); }
    if (dims) {
      const [w, h] = dims;
      if (centered) { u0 = a.u - w / 2; u1 = a.u + w / 2; v0 = a.v - h / 2; v1 = a.v + h / 2; }
      else { const su = b.u >= a.u ? 1 : -1, sv = b.v >= a.v ? 1 : -1; u0 = a.u; u1 = a.u + su * w; v0 = a.v; v1 = a.v + sv * h; }
    }
    if (Math.abs(u1 - u0) < 1e-6 || Math.abs(v1 - v0) < 1e-6) return;
    let ids;
    if (!centered) {
      // keep the first corner's snap (coincident etc.)
      const cornerA = this.pointFromSnap({ ...a, u: a.u, v: a.v });
      const pts = [[u0, v0], [u1, v0], [u1, v1], [u0, v1]];
      const ai = pts.findIndex((p) => Math.abs(p[0] - a.u) < 1e-9 && Math.abs(p[1] - a.v) < 1e-9);
      ids = pts.map((p, i) => (i === ai ? cornerA : this.addPoint(p[0], p[1])));
      if (!dims && (b.pointId || b.on || b.mid || (b.infer && b.infer.length))) {
        const bi = (ai + 2) % 4;
        const old = ids[bi];
        delete this.f.points[old];
        ids[bi] = this.pointFromSnap({ ...b, u: pts[bi][0], v: pts[bi][1] });
      }
    } else {
      ids = [[u0, v0], [u1, v0], [u1, v1], [u0, v1]].map((p) => this.addPoint(p[0], p[1]));
    }
    const L = [0, 1, 2, 3].map((i) => this.addEntity({ type: 'line', p1: ids[i], p2: ids[(i + 1) % 4] }));
    this.addConstraint({ type: 'horizontal', e: L[0] }); this.addConstraint({ type: 'horizontal', e: L[2] });
    this.addConstraint({ type: 'vertical', e: L[1] }); this.addConstraint({ type: 'vertical', e: L[3] });
    if (centered) {
      const cp = this.pointFromSnap(a);
      const d1 = this.addEntity({ type: 'line', p1: ids[0], p2: ids[2], construction: true });
      this.addEntity({ type: 'line', p1: ids[1], p2: ids[3], construction: true });
      this.addConstraint({ type: 'midpoint', p: cp, e: d1 });
    }
    if (dims) {
      this.addConstraint({ type: 'length', e: L[0], value: String(dims[0]), off: [0, -4] });
      this.addConstraint({ type: 'length', e: L[1], value: String(dims[1]), off: [4, 0] });
    }
    this.solve();
  }

  _commitCircle(c, r, diaValue) {
    if (r < 1e-6 && diaValue === undefined) return;
    this.app.pushUndo();
    const cid = this.pointFromSnap(c);
    const id = this.addEntity({ type: 'circle', c: cid, r: diaValue !== undefined ? parseFloat(diaValue) / 2 || r : r });
    if (diaValue !== undefined) this.addConstraint({ type: 'diameter', e: id, value: String(diaValue), off: [r * 0.8, r * 0.8] });
    this.solve();
  }

  _circleFrom3(a, b, m) {
    const ax = a.u, ay = a.v, bx = b.u, by = b.v, cx = m.u, cy = m.v;
    const d = 2 * (ax * (by - cy) + bx * (cy - ay) + cx * (ay - by));
    if (Math.abs(d) < 1e-12) return null;
    const ux = ((ax * ax + ay * ay) * (by - cy) + (bx * bx + by * by) * (cy - ay) + (cx * cx + cy * cy) * (ay - by)) / d;
    const uy = ((ax * ax + ay * ay) * (cx - bx) + (bx * bx + by * by) * (ax - cx) + (cx * cx + cy * cy) * (bx - ax)) / d;
    return [ux, uy];
  }

  _commitArc3(a, b, m) {
    const c = this._circleFrom3(a, b, m); if (!c) return;
    this.app.pushUndo();
    // CCW from start to end must pass through m
    const ang = (p) => Math.atan2(p[1] - c[1], p[0] - c[0]);
    const norm = (x) => ((x % (2 * Math.PI)) + 2 * Math.PI) % (2 * Math.PI);
    const a1 = ang([a.u, a.v]), a2 = ang([b.u, b.v]), am = ang([m.u, m.v]);
    const ccw = norm(am - a1) < norm(a2 - a1);
    const pa = this.pointFromSnap(a), pb = this.pointFromSnap(b);
    const cid = this.addPoint(c[0], c[1]);
    const arc = this.addEntity(ccw ? { type: 'arc', c: cid, p1: pa, p2: pb } : { type: 'arc', c: cid, p1: pb, p2: pa });
    this._applyInfer(m, 'entity', { e: arc });   // tangent to a curve ending at one of its ends (_arcTangentSnap)
    this.solve();
  }

  _commitArcCenter(c, a, b) {
    this.app.pushUndo();
    const cid = this.pointFromSnap(c), pa = this.pointFromSnap(a);
    const r = Math.hypot(a.u - c.u, a.v - c.v);
    const ang = Math.atan2(b.v - c.v, b.u - c.u);
    let pb;
    if (b.pointId) pb = b.pointId; else pb = this.addPoint(c.u + r * Math.cos(ang), c.v + r * Math.sin(ang));
    this.addEntity({ type: 'arc', c: cid, p1: pa, p2: pb });
    this.solve();
  }

  _commitPolygon(c, v) {
    this.app.pushUndo();
    const n = this.polygonSides;
    const cid = this.pointFromSnap(c);
    const r = Math.hypot(v.u - c.u, v.v - c.v), a0 = Math.atan2(v.v - c.v, v.u - c.u);
    const circ = this.addEntity({ type: 'circle', c: cid, r, construction: true });
    const ids = [];
    for (let i = 0; i < n; i++) ids.push(this.addPoint(c.u + r * Math.cos(a0 + i * 2 * Math.PI / n), c.v + r * Math.sin(a0 + i * 2 * Math.PI / n)));
    const L = ids.map((id, i) => this.addEntity({ type: 'line', p1: id, p2: ids[(i + 1) % n] }));
    ids.forEach((id) => this.addConstraint({ type: 'pointOnCircle', p: id, e: circ }));
    for (let i = 1; i < n; i++) this.addConstraint({ type: 'equal', e1: L[0], e2: L[i] });
    this.solve();
  }

  _commitSlot(a, b, w) {
    const dx = b.u - a.u, dy = b.v - a.v, L = Math.hypot(dx, dy); if (L < 1e-6) return;
    this.app.pushUndo();
    const nx = -dy / L, ny = dx / L;
    const r = Math.max(Math.abs((w.u - a.u) * nx + (w.v - a.v) * ny), 0.1);
    const c1 = this.pointFromSnap(a), c2 = this.pointFromSnap(b);
    const P = this.f.points;
    const A = P[c1] || [a.u, a.v], B = P[c2] || [b.u, b.v];
    const p1 = this.addPoint(A[0] + nx * r, A[1] + ny * r), p2 = this.addPoint(B[0] + nx * r, B[1] + ny * r);
    const p3 = this.addPoint(B[0] - nx * r, B[1] - ny * r), p4 = this.addPoint(A[0] - nx * r, A[1] - ny * r);
    const l1 = this.addEntity({ type: 'line', p1, p2 });
    const l2 = this.addEntity({ type: 'line', p1: p3, p2: p4 });
    const a2 = this.addEntity({ type: 'arc', c: c2, p1: p3, p2: p2 });
    const a1 = this.addEntity({ type: 'arc', c: c1, p1: p1, p2: p4 });
    this.addEntity({ type: 'line', p1: c1, p2: c2, construction: true });
    for (const l of [l1, l2]) for (const ar of [a1, a2]) this.addConstraint({ type: 'tangent', e1: l, e2: ar });
    this.addConstraint({ type: 'equal', e1: a1, e2: a2 });
    this.solve();
  }
  // ------------------------------------------------------------- inference roles + line tool tangent arc (4A)
  // what the click being made does with its snap: 'point' (creates / reuses a point), 'pin' (only an existing point
  // counts), 'none' (a size / direction pick: only entity-level inference such as the 3-point arc's tangent applies)
  _snapRole() {
    const t = this.tool, n = this.ts ? this.ts.pts.length : 0;
    if (['circle2', 'circle3'].includes(t) || (t === 'arc_center' && n === 2) || (t === 'arc_tangent' && n === 0)) return 'pin';
    if ((t === 'rect_center' && n === 1) || (['circle', 'polygon'].includes(t) && n === 1) ||
        (['rect3', 'arc', 'ellipse', 'slot'].includes(t) && n === 2)) return 'none';
    return 'point';
  }

  // make the snap's infer / glyph match what the click will really add
  _restrictSnap(s) {
    if (!s || s.free) return s;
    const role = this._snapRole();
    if (role === 'point') return s;
    const keep = role === 'none' ? (s.infer || []).filter((c) => this._refs(c, '$e')) : [];
    const out = { ...s, infer: keep };
    if (role === 'pin') out.glyph = s.pointId ? '● coincident' : '';
    else out.glyph = this._glyphFor({ infer: keep });
    return out;
  }

  // the source curve at the line chain's last point: the last segment drawn, else a line / arc ending there
  _chainTangentSource() {
    const ts = this.ts, last = ts.pts[ts.pts.length - 1];
    const pid = last && last.pointId;
    if (!pid || pid === 'O') return null;
    const ends = this._endTangents(pid);
    return { pid, src: ends.find((x) => x.id === ts.lastEnt) || (ends.length === 1 ? ends[0] : null) };
  }

  _arcDragBegin(e) {
    const ts = this.ts;
    if (!ts.pts.length || isSnapSuspend(e)) return false;
    const c = this._chainTangentSource();
    if (!c || !c.src) return false;
    const P = this.P(c.pid), [mx, my] = this._mouse(e);
    if (this._scrDist(P, mx, my) > 8) return false;
    ts.arcDrag = { pid: c.pid, src: c.src, x: mx, y: my, moved: false };
    return true;
  }

  _arcDragMove(e) {
    const ts = this.ts, d = ts && ts.arcDrag; if (!d) return;
    const [mx, my] = this._mouse(e);
    if (!d.moved && Math.hypot(mx - d.x, my - d.y) < 5) return;
    d.moved = true;
    const s = this.snap(e, null, new Set([d.pid]));
    if (!s) return;
    ts.cursor = s;
    this._snapGlyph('◠ tangent arc' + (s.glyph ? ' + ' + s.glyph : ''), e);
    this.renderPreview();
  }

  _arcDragEnd() {
    const ts = this.ts, d = ts && ts.arcDrag; if (!d) return;
    ts.arcDrag = null;
    if (!d.moved || !ts.cursor) { this.renderPreview(); return; }   // a plain click on the last point: nothing to add
    const r = this._addTangentArc(d.pid, d.src, ts.cursor);
    if (!r) { this.renderPreview(); return; }
    if (!ts.chainStart) ts.chainStart = d.pid;
    ts.lastPid = r.pb; ts.lastEnt = r.arc;
    const Q = this.P(r.pb);
    ts.pts.push({ u: Q[0], v: Q[1], pointId: r.pb });
    if (r.pb === ts.chainStart) this.cancelChain();
    this._snapGlyph('');
    this.solve();
    this.renderPreview();
  }
}
