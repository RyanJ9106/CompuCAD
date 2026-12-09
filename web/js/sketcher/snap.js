// Sketcher part: cursor -> sketch coordinates, hit testing, snapping and inferred constraints. Mixed onto Sketcher.prototype by sketcher.js.
//
// snap() result (read by create.js commits and by the heads-up input of package 4B; field names are stable):
//   { u, v,                 snapped sketch position
//     pointId?,             an existing point was hit (reused; 'O' = origin -> new point + coincident)
//     on?, on2?,            curve(s) the new point lies on (on2: second curve of an intersection)
//     mid?,                 line whose midpoint was hit
//     hv?,                  'horizontal' | 'vertical' relative to the previous point (line / rect3 / ellipse)
//     dir?,                 unit direction the rubber band was snapped to (parallel / perpendicular / tangent / H / V)
//     infer: [constraint],  exactly the constraints the click adds: '$p' = the new point, '$e' = the new entity
//     glyph,                text of the cursor glyph (lists infer)
//     guides?, ref?, mark?, centre?, ix?, quadrant?, free? }   drawing aids (render.js); free = Ctrl / Cmd held
import * as THREE from 'three';
import { to3, entityPolyline, distSeg } from '../viewer.js';
import { isSnapSuspend } from '../platform.js';
import { nearestOnPolyline, intersections, infIntersect, curveOf, onArc, sub2, norm2 } from './shared.js';

const DEG = Math.PI / 180;
const DIR_TOL = 3 * DEG;      // parallel / perpendicular / H / V
const TAN_TOL = 5 * DEG;      // tangent leaving a curve end
const PT_PX = 8;              // intersection / quadrant / midpoint capture radius (px)
const GUIDE_PX = 6;           // alignment guide capture (px)
const AXES = { XAXIS: [[-1e5, 0], [1e5, 0]], YAXIS: [[0, -1e5], [0, 1e5]] };
const KEYS = ['a', 'b', 'p', 'e', 'e1', 'e2'];

const TYPE_LABEL = {
  horizontal: '— horizontal', vertical: '| vertical', parallel: '∥ parallel', perpendicular: '⊥ perpendicular',
  tangent: 'T tangent', midpoint: '▲ midpoint', coincident: '● coincident',
};

export class SnapPart {
  uvFromEvent(e) {
    const rc = this.viewer.ray(e);
    const p = new THREE.Vector3();
    if (!rc.ray.intersectPlane(this.three, p)) return null;
    const d = p.sub(this.basis.o);
    return [d.dot(this.basis.x), d.dot(this.basis.y)];
  }
  screenOf(u, v) { return this.viewer.toScreen(to3(this.basis, u, v)); }
  _mouse(e) { const r = this.viewer.canvas.getBoundingClientRect(); return [e.clientX - r.left, e.clientY - r.top]; }
  _scrDist(p, mx, my) { const s = this.screenOf(p[0], p[1]); return Math.hypot(s.x - mx, s.y - my); }

  // find item under cursor: points first, then entities, then constraint glyphs (handled by DOM)
  hitTest(e, opts = {}) {
    const [mx, my] = this._mouse(e);
    let best = null, bd = 9;
    const pointIds = new Set(Object.keys(this.f.points));
    if (!opts.noOrigin) pointIds.add('O');
    for (const id of pointIds) {
      if (opts.exclude && opts.exclude.has(id)) continue;
      const p = this.P(id); if (!p) continue;
      const s = this.screenOf(p[0], p[1]);
      const d = Math.hypot(s.x - mx, s.y - my);
      if (d < bd) { bd = d; best = { type: 'point', id }; }
    }
    if (best) return best;
    bd = 6;
    for (const ent of this.f.entities) {
      if (ent.type === 'point') continue;
      if (opts.excludeEntities && opts.excludeEntities.has(ent.id)) continue;
      const poly = entityPolyline(ent, this.f.points);
      let prev = null;
      for (const q of poly) {
        if (!q) continue;
        const s = this.screenOf(q[0], q[1]);
        if (prev) { const d = distSeg(mx, my, prev.x, prev.y, s.x, s.y); if (d < bd) { bd = d; best = { type: 'entity', id: ent.id }; } }
        prev = s;
      }
    }
    if (best) return best;
    if (opts.axes) {
      const ax = this.screenOf(1000, 0), ay = this.screenOf(0, 1000);
      const bx = this.screenOf(-1000, 0), by = this.screenOf(0, -1000);
      if (distSeg(mx, my, bx.x, bx.y, ax.x, ax.y) < 5) return { type: 'entity', id: 'XAXIS' };
      if (distSeg(mx, my, by.x, by.y, ay.x, ay.y) < 5) return { type: 'entity', id: 'YAXIS' };
    }
    return null;
  }

  // ------------------------------------------------------------- snapping for creation tools
  // prev: [u, v] of the previous point when the tool infers a direction (line, rect3 / ellipse axis)
  snap(e, prev, excludeIds) {
    const uv = this.uvFromEvent(e);
    if (!uv) return null;
    if (isSnapSuspend(e)) return { u: uv[0], v: uv[1], glyph: '', hv: null, infer: [], free: true };
    const hit = this.hitTest(e, { exclude: excludeIds, axes: true, excludeEntities: this.ts && this.ts.excludeEntities });
    this._noteHover(hit);
    const [mx, my] = this._mouse(e);
    const centre = hit && hit.type === 'entity' && this._isCurve(hit.id) && this.E(hit.id).c ? this.P(this.E(hit.id).c) : null;
    const done = (s) => { s.infer = s.infer || []; if (centre && !s.centre) s.centre = centre; s.glyph = this._glyphFor(s); return s; };

    // 1. existing points (and the origin)
    if (hit && hit.type === 'point') {
      const p = this.P(hit.id);
      return done({ u: p[0], v: p[1], pointId: hit.id, infer: hit.id === 'O' ? [{ type: 'coincident', a: '$p', b: 'O' }] : [] });
    }
    const near = this._nearCurves(mx, my, 14);
    // 2. intersections of two curves
    const ix = this._intersectionSnap(near, mx, my);
    if (ix) return done(ix);
    // 3. quadrant points of circles / arcs
    const qd = this._quadrantSnap(near, mx, my);
    if (qd) return done(qd);
    // 4. line midpoints
    for (const ent of this.f.entities) {
      if (ent.type !== 'line') continue;
      const a = this.P(ent.p1), b = this.P(ent.p2);
      const m = [(a[0] + b[0]) / 2, (a[1] + b[1]) / 2];
      if (this._scrDist(m, mx, my) < PT_PX) return done({ u: m[0], v: m[1], mid: ent.id, infer: [{ type: 'midpoint', p: '$p', e: ent.id }] });
    }
    // 5. direction inference from the previous point (H / V, tangent, parallel / perpendicular)
    let u = uv[0], v = uv[1];
    const res = { infer: [], hv: null };
    let dir = null;
    const prevSnap = prev && this.ts && this.ts.pts.length ? this.ts.pts[this.ts.pts.length - 1] : null;
    if (prev) {
      const dv = [u - prev[0], v - prev[1]];
      if (Math.hypot(dv[0], dv[1]) > 1e-6) {
        const ang = Math.abs(Math.atan2(dv[1], dv[0]));
        if (ang < DIR_TOL || ang > Math.PI - DIR_TOL) { dir = [Math.sign(dv[0]) || 1, 0]; res.hv = 'horizontal'; }
        else if (Math.abs(ang - Math.PI / 2) < DIR_TOL) { dir = [0, Math.sign(dv[1]) || 1]; res.hv = 'vertical'; }
        if (this.tool === 'line') {
          const t = this._tangentInfer(prevSnap, dv);
          if (t) { dir = t.dir; res.hv = null; res.ref = t.id; res.infer.push({ type: 'tangent', e1: t.id, e2: '$e' }); }
          else if (!dir) {
            const pp = this._parallelInfer(dv, mx, my);
            if (pp) { dir = pp.dir; res.ref = pp.id; res.infer.push({ type: pp.type, e1: '$e', e2: pp.id }); }
          }
        }
        if (res.hv) res.infer.push({ type: res.hv, e: '$e' });
        if (dir) {
          const t = (u - prev[0]) * dir[0] + (v - prev[1]) * dir[1];
          u = prev[0] + t * dir[0]; v = prev[1] + t * dir[1];
        }
      }
    }
    const dropDir = () => { dir = null; res.hv = null; delete res.ref; res.infer = res.infer.filter((c) => !this._refs(c, '$e')); u = uv[0]; v = uv[1]; };
    // 6. on a curve (keeping the inferred direction when its ray meets the curve near the cursor)
    let onCurve = false;
    if (hit && hit.type === 'entity') {
      let q = null;
      if (dir) {
        const cv = this._infCurve(hit.id);
        if (cv && cv.kind === 'line') {
          const ld = norm2(sub2(cv.b, cv.a));
          if (Math.abs(ld[0] * dir[1] - ld[1] * dir[0]) < 1e-9) {   // the ray runs along the line: fine if it lies on it
            const pr = this._projectOnEntity(hit.id, [u, v]);
            if (pr && Math.hypot(pr[0] - u, pr[1] - v) < 1e-6) q = pr;
          }
        }
        if (!q && cv) {
          const ray = { kind: 'line', a: prev, b: [prev[0] + dir[0], prev[1] + dir[1]] };
          for (const x of infIntersect(ray, cv)) if (this._scrDist(x, mx, my) < 10 && (!q || this._scrDist(x, mx, my) < this._scrDist(q, mx, my))) q = x;
        }
        if (!q) dropDir();
      }
      if (!q) q = this._projectOnEntity(hit.id, [u, v]);
      if (q) {
        u = q[0]; v = q[1]; onCurve = true;
        res.on = hit.id;
        const oc = this._onConstraint(hit.id);
        if (oc) res.infer.push(oc);
      }
    }
    // 7. alignment guides from recently hovered points (dotted; snapping onto one adds a two-point H / V)
    let guided = { u: false, v: false };
    if (!onCurve) {
      const g = this._guideSnap(u, v, mx, my, dir, prev, prevSnap);
      if (g) {
        u = g.u; v = g.v; guided = g.guided;
        res.guides = g.guides;
        res.infer.push(...g.infer);
      }
    }
    // 8. grid (not along a slanted inferred direction)
    if (!onCurve && this.app.prefs.gridSnap && (!dir || res.hv)) {
      const gs = this.app.prefs.gridStep || 1;
      if (res.hv !== 'vertical' && !guided.u) u = Math.round(u / gs) * gs;
      if (res.hv !== 'horizontal' && !guided.v) v = Math.round(v / gs) * gs;
    }
    res.u = u; res.v = v;
    if (dir) res.dir = dir;
    // drop redundant / duplicate constraints before showing them
    res.infer = this._pruneInfer(res.infer, prevSnap);
    if (res.hv && !res.infer.some((c) => c.type === res.hv && c.e === '$e')) res.hv = null;
    return done(res);
  }

  // ------------------------------------------------------------- snap helpers
  _noteHover(hit) {
    if (!hit) return;
    if (hit.type === 'point') this._pushRecent(hit.id);
    else if (hit.id !== 'XAXIS' && hit.id !== 'YAXIS') {
      const ent = this.E(hit.id); if (!ent) return;
      if (ent.type === 'line') this._hoverLine = hit.id;
      else if (ent.c && this._isCurve(hit.id)) this._pushRecent(ent.c);
    }
  }
  _pushRecent(id) {
    const r = (this._recentPts || []).filter((k) => k !== id);
    r.unshift(id);
    this._recentPts = r.slice(0, 6);
  }

  _refs(c, id) { return KEYS.some((k) => c[k] === id); }

  // curve ids (line / circle / arc, and the sketch axes) whose drawing passes within px of the cursor
  _nearCurves(mx, my, px) {
    const out = [];
    const ex = this.ts && this.ts.excludeEntities;
    for (const ent of this.f.entities) {
      if (!['line', 'circle', 'arc'].includes(ent.type) || (ex && ex.has(ent.id))) continue;
      const poly = entityPolyline(ent, this.f.points);
      let prev = null, ok = false;
      for (const q of poly) {
        if (!q) continue;
        const s = this.screenOf(q[0], q[1]);
        if (prev && distSeg(mx, my, prev.x, prev.y, s.x, s.y) < px) { ok = true; break; }
        prev = s;
      }
      if (ok) out.push(ent.id);
    }
    for (const id of ['XAXIS', 'YAXIS']) {
      const sa = this.screenOf(...(id === 'XAXIS' ? [-1000, 0] : [0, -1000])), sb = this.screenOf(...(id === 'XAXIS' ? [1000, 0] : [0, 1000]));
      if (distSeg(mx, my, sa.x, sa.y, sb.x, sb.y) < px) out.push(id);
    }
    return out;
  }

  _ptsWithAxes() { return { ...this.f.points, O: [0, 0], __xa: AXES.XAXIS[0], __xb: AXES.XAXIS[1], __ya: AXES.YAXIS[0], __yb: AXES.YAXIS[1] }; }
  _entOrAxis(id) {
    if (id === 'XAXIS') return { id, type: 'line', p1: '__xa', p2: '__xb' };
    if (id === 'YAXIS') return { id, type: 'line', p1: '__ya', p2: '__yb' };
    return this.E(id);
  }
  // unbounded curve of an entity ({kind: line, a, b} | {kind: circle, c, r}); null for splines / ellipses
  _infCurve(id) {
    const e = this._entOrAxis(id); if (!e || !['line', 'circle', 'arc'].includes(e.type)) return null;
    const cv = curveOf(e, this._ptsWithAxes());
    return cv.kind === 'line' ? { kind: 'line', a: cv.a, b: cv.b } : { kind: 'circle', c: cv.c, r: cv.r };
  }
  _onConstraint(id) {
    if (id === 'XAXIS' || id === 'YAXIS') return { type: 'pointOnLine', p: '$p', e: id };
    const e = this.E(id); if (!e || e.type === 'spline') return null;   // splines: no point-on constraint in the solver
    return { type: e.type === 'line' ? 'pointOnLine' : 'pointOnCircle', p: '$p', e: id };
  }
  _atExistingPoint(x) { return Object.values(this.f.points).some((p) => Math.hypot(p[0] - x[0], p[1] - x[1]) < 1e-7) || Math.hypot(x[0], x[1]) < 1e-7; }

  _intersectionSnap(near, mx, my) {
    if (near.length < 2) return null;
    const pts = this._ptsWithAxes();
    let best = null, bd = PT_PX;
    for (let i = 0; i < near.length; i++) for (let j = i + 1; j < near.length; j++) {
      const A = this._entOrAxis(near[i]), B = this._entOrAxis(near[j]);
      if (!A || !B) continue;
      for (const x of intersections(A, B, pts)) {
        const d = this._scrDist(x, mx, my);
        if (d < bd && !this._atExistingPoint(x)) { bd = d; best = { x, a: near[i], b: near[j] }; }
      }
    }
    if (!best) return null;
    return { u: best.x[0], v: best.x[1], on: best.a, on2: best.b, mark: best.x, ix: true,
      infer: [this._onConstraint(best.a), this._onConstraint(best.b)].filter(Boolean) };
  }

  _quadrantSnap(near, mx, my) {
    let best = null, bd = PT_PX;
    for (const id of near) {
      const e = this.E(id); if (!e || (e.type !== 'circle' && e.type !== 'arc')) continue;
      const cv = curveOf(e, this.f.points);
      for (let k = 0; k < 4; k++) {
        const q = [cv.c[0] + cv.r * Math.cos(k * Math.PI / 2), cv.c[1] + cv.r * Math.sin(k * Math.PI / 2)];
        if (!onArc(cv, q) || this._atExistingPoint(q)) continue;
        const d = this._scrDist(q, mx, my);
        if (d < bd) { bd = d; best = { q, id }; }
      }
    }
    if (!best) return null;
    return { u: best.q[0], v: best.q[1], on: best.id, quadrant: true, mark: best.q, infer: [this._onConstraint(best.id)] };
  }

  // curves ending at point pid, with their outgoing tangent direction there (pointing away from the curve)
  _endTangents(pid) {
    const out = [];
    const P = pid && this.P(pid); if (!P) return out;
    for (const e of this.f.entities) {
      if (e.type === 'line' && (e.p1 === pid || e.p2 === pid)) {
        const o = this.P(e.p1 === pid ? e.p2 : e.p1);
        if (Math.hypot(P[0] - o[0], P[1] - o[1]) > 1e-9) out.push({ id: e.id, type: 'line', dir: norm2(sub2(P, o)) });
      } else if (e.type === 'arc' && (e.p1 === pid || e.p2 === pid)) {
        const r = norm2(sub2(P, this.P(e.c)));
        const ccw = [-r[1], r[0]];
        out.push({ id: e.id, type: 'arc', dir: e.p2 === pid ? ccw : [-ccw[0], -ccw[1]] });
      }
    }
    return out;
  }

  // a line leaving the end of an arc within TAN_TOL of its tangent
  _tangentInfer(prevSnap, dv) {
    if (!prevSnap || !prevSnap.pointId) return null;
    const d = norm2(dv);
    let best = null, ba = TAN_TOL;
    for (const s of this._endTangents(prevSnap.pointId)) {
      if (s.type !== 'arc') continue;
      const a = Math.acos(Math.max(-1, Math.min(1, d[0] * s.dir[0] + d[1] * s.dir[1])));
      if (a < ba) { ba = a; best = s; }
    }
    return best;
  }

  // parallel / perpendicular to an existing line: the last hovered line first, else the nearest matching one
  _parallelInfer(dv, mx, my) {
    const d = norm2(dv);
    const cands = [];
    for (const e of this.f.entities) {
      if (e.type !== 'line') continue;
      const a = this.P(e.p1), b = this.P(e.p2);
      if (!a || !b || Math.hypot(b[0] - a[0], b[1] - a[1]) < 1e-9) continue;
      const ld = norm2(sub2(b, a));
      const cross = Math.abs(d[0] * ld[1] - d[1] * ld[0]), dot = d[0] * ld[0] + d[1] * ld[1];
      let type = null, sdir = null;
      if (cross < Math.sin(DIR_TOL)) { type = 'parallel'; sdir = dot >= 0 ? ld : [-ld[0], -ld[1]]; }
      else if (Math.abs(dot) < Math.sin(DIR_TOL)) { type = 'perpendicular'; const n = [-ld[1], ld[0]]; sdir = n[0] * d[0] + n[1] * d[1] >= 0 ? n : [-n[0], -n[1]]; }
      if (!type) continue;
      const sa = this.screenOf(a[0], a[1]), sb = this.screenOf(b[0], b[1]);
      cands.push({ id: e.id, type, dir: sdir, dist: distSeg(mx, my, sa.x, sa.y, sb.x, sb.y), hovered: e.id === this._hoverLine });
    }
    if (!cands.length) return null;
    cands.sort((x, y) => (y.hovered - x.hovered) || (x.dist - y.dist));
    return cands[0];
  }

  // alignment guides: same u / v as a recently hovered point, the chain start or a point of the current tool
  _guideSnap(u, v, mx, my, dir, prev, prevSnap) {
    const ts = this.ts || {};
    const ids = [...(this._recentPts || [])];
    if (ts.chainStart && !ids.includes(ts.chainStart)) ids.push(ts.chainStart);
    for (const s of ts.pts || []) if (s.pointId && !ids.includes(s.pointId)) ids.push(s.pointId);
    const skip = prevSnap && prevSnap.pointId;
    const cands = ids.filter((id) => id !== skip && this.P(id) && !(ts.excludePts && ts.excludePts.has(id)));
    if (!cands.length) return null;
    const out = { u, v, guided: { u: false, v: false }, guides: [], infer: [] };
    if (dir) {
      // a guide crossing the inferred direction: the crossing becomes the point
      let best = null, bd = PT_PX;
      for (const id of cands) {
        const q = this.P(id);
        for (const axis of [0, 1]) {
          if (Math.abs(dir[axis]) < 0.2) continue;
          const t = (q[axis] - prev[axis]) / dir[axis];
          const x = [prev[0] + t * dir[0], prev[1] + t * dir[1]];
          const d = this._scrDist(x, mx, my);
          if (d < bd) { bd = d; best = { id, axis, x }; }
        }
      }
      if (!best) return null;
      out.u = best.x[0]; out.v = best.x[1];
      out.guided = { u: best.axis === 0, v: best.axis === 1 };
      out.guides.push({ a: this.P(best.id), b: best.x });
      out.infer.push(this._alignC(best.axis === 0 ? 'vertical' : 'horizontal', best.id));
      return out;
    }
    const pick = (axis) => {   // axis 0: vertical guide (same u), 1: horizontal guide (same v)
      let best = null, bd = GUIDE_PX;
      for (const id of cands) {
        const q = this.P(id);
        const d = this._scrDist(axis === 0 ? [q[0], v] : [u, q[1]], mx, my);
        if (d < bd) { bd = d; best = id; }
      }
      return best;
    };
    const gu = pick(0), gv = pick(1);
    if (!gu && !gv) return null;
    if (gu) { out.u = this.P(gu)[0]; out.guided.u = true; }
    if (gv) { out.v = this.P(gv)[1]; out.guided.v = true; }
    if (gu) { out.guides.push({ a: this.P(gu), b: [out.u, out.v] }); out.infer.push(this._alignC('vertical', gu)); }
    if (gv) { out.guides.push({ a: this.P(gv), b: [out.u, out.v] }); out.infer.push(this._alignC('horizontal', gv)); }
    return out;
  }

  // alignment with point id: two-point H / V (aligned with the origin = on the sketch axis)
  _alignC(type, id) {
    if (id === 'O') return { type: 'pointOnLine', p: '$p', e: type === 'vertical' ? 'YAXIS' : 'XAXIS' };
    return { type, a: '$p', b: id };
  }

  // the 3-point arc tool's third point: snap the arc tangent to a curve ending at one of its end points
  _arcTangentSnap(s) {
    const ts = this.ts;
    if (!s || s.free || this.tool !== 'arc' || !ts || ts.pts.length !== 2) return s;
    const [A, B] = ts.pts;
    const m = [s.u, s.v];
    const c = this._circleFrom3(A, B, s); if (!c) return s;
    const N = (x) => ((x % (2 * Math.PI)) + 2 * Math.PI) % (2 * Math.PI);
    const ang = (p) => Math.atan2(p[1] - c[1], p[0] - c[0]);
    const pa = [A.u, A.v], pb = [B.u, B.v];
    const ccw = N(ang(m) - ang(pa)) < N(ang(pb) - ang(pa));
    for (const [end, other, sign] of [[A, pb, 1], [B, pa, -1]]) {
      if (!end.pointId) continue;
      const P = [end.u, end.v];
      const r = norm2(sub2(P, c));
      const k = (ccw ? 1 : -1) * sign;
      const T = [-r[1] * k, r[0] * k];   // direction the arc leaves this end
      for (const src of this._endTangents(end.pointId)) {
        const a = Math.acos(Math.max(-1, Math.min(1, T[0] * src.dir[0] + T[1] * src.dir[1])));
        if (a >= TAN_TOL) continue;
        const g = this._tangentArcGeom(P, src.dir, other); if (!g) continue;
        const R = Math.hypot(P[0] - g.c[0], P[1] - g.c[1]);
        const am = Math.atan2(m[1] - g.c[1], m[0] - g.c[0]);
        const q = [g.c[0] + R * Math.cos(am), g.c[1] + R * Math.sin(am)];
        const out = { u: q[0], v: q[1], ref: src.id, hv: null, infer: [{ type: 'tangent', e1: src.id, e2: '$e' }] };
        out.glyph = this._glyphFor(out);
        return out;
      }
    }
    return s;
  }

  // ------------------------------------------------------------- inferred constraints: redundancy + apply
  // is a point (id, or a pending snap object) held on the given axis (on it, at the origin, or fixed)?
  _pinned(ref, axis) {
    if (!ref) return false;
    if (typeof ref === 'object') {
      if (ref.pointId) return this._pinned(ref.pointId, axis);
      return (ref.infer || []).some((c) => (c.type === 'coincident' && (c.a === 'O' || c.b === 'O')) || (c.type === 'pointOnLine' && c.e === axis));
    }
    if (ref === 'O') return true;
    return this.f.constraints.some((c) => (c.type === 'coincident' && ((c.a === ref && c.b === 'O') || (c.b === ref && c.a === 'O'))) ||
      (c.type === 'pointOnLine' && c.p === ref && c.e === axis) || (c.type === 'fix' && c.p === ref));
  }

  _sameRefs(c, k) {
    if (c.type !== k.type) return false;
    const set = (x) => KEYS.map((q) => x[q]).filter(Boolean).sort().join('|');
    return set(c) === set(k);
  }

  // would H / V between points A and B (ids or pending snaps) be implied already?
  _hvRedundant(type, A, B) {
    const axis = type === 'horizontal' ? 'XAXIS' : 'YAXIS';
    if (this._pinned(A, axis) && this._pinned(B, axis)) return true;
    const ida = typeof A === 'object' ? A && A.pointId : A, idb = typeof B === 'object' ? B && B.pointId : B;
    if (!ida || !idb) return false;
    if (ida === idb) return true;
    return this.f.constraints.some((c) => {
      if (c.type !== type) return false;
      let a = c.a, b = c.b;
      if (c.e) { const e = this.E(c.e); if (!e || e.type !== 'line') return false; a = e.p1; b = e.p2; }
      return (a === ida && b === idb) || (a === idb && b === ida);
    });
  }

  // prune a snap's infer list (placeholders '$p' / '$e'); prevSnap = the start point of the '$e' line
  _pruneInfer(list, prevSnap) {
    const self = { infer: list.filter((c) => !this._refs(c, '$e')) };
    const out = [];
    for (const c of list) {
      if (out.some((k) => this._sameRefs(k, c))) continue;
      if (c.type === 'horizontal' || c.type === 'vertical') {
        if (c.e === '$e' && this._hvRedundant(c.type, prevSnap, self)) continue;
        if (c.a === '$p' && this._hvRedundant(c.type, self, c.b)) continue;
      }
      out.push(c);
    }
    return out;
  }

  // add an inferred constraint (real ids) unless it duplicates / is implied by existing ones
  _addInferred(c) {
    if (this.f.constraints.some((k) => this._sameRefs(k, c))) return null;
    if (c.type === 'horizontal' || c.type === 'vertical') {
      let A = c.a, B = c.b;
      if (c.e) { const e = this.E(c.e); if (!e) return null; A = e.p1; B = e.p2; }
      if (this._hvRedundant(c.type, A, B)) return null;
    }
    if ((c.type === 'parallel' || c.type === 'perpendicular' || c.type === 'tangent') && c.e1 === c.e2) return null;
    return this.addConstraint(c);
  }

  // apply a snap's inferred constraints of one kind: 'point' (refs '$p' only) or 'entity' (refs '$e')
  _applyInfer(s, kind, ids) {
    if (!s || !s.infer) return;
    for (const c of s.infer) {
      if ((kind === 'entity') !== this._refs(c, '$e')) continue;
      const k = { ...c };
      for (const key of KEYS) {
        if (k[key] === '$p') k[key] = ids.p;
        else if (k[key] === '$e') k[key] = ids.e;
      }
      if (KEYS.some((key) => key in k && !k[key])) continue;
      this._addInferred(k);
    }
  }

  _glyphFor(s) {
    const parts = [];
    if (s.pointId && s.pointId !== 'O') parts.push('● coincident');
    for (const c of s.infer || []) {
      if (c.type === 'coincident' && (c.a === 'O' || c.b === 'O')) parts.push('⊙ origin');
      else if (c.type === 'pointOnLine' || c.type === 'pointOnCircle') {
        const name = c.e === 'XAXIS' ? 'X axis' : c.e === 'YAXIS' ? 'Y axis' : ((this.E(c.e) || {}).type || 'curve');
        parts.push('⊙ on ' + name);
      } else if ((c.type === 'horizontal' || c.type === 'vertical') && c.a) parts.push('┆ aligned ' + (c.type === 'horizontal' ? 'H' : 'V'));
      else parts.push(TYPE_LABEL[c.type] || c.type);
    }
    const head = s.ix ? '✕ ' : s.quadrant ? '◔ ' : '';
    return head + parts.join(' + ');
  }

  _projectOnEntity(id, p) {
    if (id === 'XAXIS') return [p[0], 0];
    if (id === 'YAXIS') return [0, p[1]];
    const e = this.E(id); if (!e) return null;
    if (e.type === 'spline' || e.type === 'ellipse') return nearestOnPolyline(entityPolyline(e, this.f.points), p);
    if (e.type === 'line') {
      const a = this.P(e.p1), b = this.P(e.p2);
      const dx = b[0] - a[0], dy = b[1] - a[1], l2 = dx * dx + dy * dy || 1;
      const t = ((p[0] - a[0]) * dx + (p[1] - a[1]) * dy) / l2;
      return [a[0] + t * dx, a[1] + t * dy];
    }
    const c = this.P(e.c);
    const r = e.type === 'circle' ? e.r : Math.hypot(this.P(e.p1)[0] - c[0], this.P(e.p1)[1] - c[1]);
    const ang = Math.atan2(p[1] - c[1], p[0] - c[0]);
    return [c[0] + r * Math.cos(ang), c[1] + r * Math.sin(ang)];
  }

  // create (or reuse) a point from a snap result, adding its inferred point constraints
  pointFromSnap(s) {
    if (s.pointId && s.pointId !== 'O') return s.pointId;
    const id = this.addPoint(s.u, s.v);
    if (s.infer) { this._applyInfer(s, 'point', { p: id }); return id; }
    // snaps built by hand (typed values, older callers): the legacy fields
    if (s.pointId === 'O') this.addConstraint({ type: 'coincident', a: id, b: 'O' });
    if (s.on && !(this.E(s.on) && this.E(s.on).type === 'spline')) {
      const t = s.on === 'XAXIS' || s.on === 'YAXIS' || this.E(s.on).type === 'line' ? 'pointOnLine' : 'pointOnCircle';
      this.addConstraint({ type: t, p: id, e: s.on });
    }
    if (s.mid) this.addConstraint({ type: 'midpoint', p: id, e: s.mid });
    return id;
  }
}
