// Sketcher part: drawing the sketch, previews, constraint / dimension labels. Mixed onto Sketcher.prototype by sketcher.js.
import * as THREE from 'three';
import { to3, entityPolyline, regionMesh, arcPoints, splinePoints, ellipsePoints, entityPointIds } from '../viewer.js';
import { isMultiSelect } from '../platform.js';
import { C, GLYPH, DIM_TYPES, fmt, sub2, norm2 } from './shared.js';

export class RenderPart {
  render() {
    if (!this.active) return;
    const grp = this.viewer.activeSketchGroup;
    grp.clear();
    const info = this.info || {};
    const fullE = info.entityConstrained || {}, fullP = info.pointConstrained || {};
    const selE = new Set(this.sel.filter((s) => s.type === 'entity').map((s) => s.id));
    const selP = new Set(this.sel.filter((s) => s.type === 'point').map((s) => s.id));
    const hv = this.hoverItem;
    // profiles
    for (const r of info.regions || []) if (r.mesh) grp.add(regionMesh(r, 0x3d9df3, 0.13));
    for (const e of this.f.entities) {
      if (e.type === 'point') continue;
      const poly = entityPolyline(e, this.f.points);
      if (poly.some((p) => !p)) continue;
      if (e.projected && !this._palOn('projected')) continue;   // sketch palette
      let color = e.projected ? this.projectedColor(e) : e.construction ? C.constr : (fullE[e.id] ? C.fixed : C.free);
      if (hv && hv.type === 'entity' && hv.id === e.id) color = C.hover;
      if (selE.has(e.id)) color = C.sel;
      const g = new THREE.BufferGeometry().setFromPoints(poly.map((p) => to3(this.basis, p[0], p[1])));
      const mat = e.construction ? new THREE.LineDashedMaterial({ color, dashSize: this.viewer.pixelSize() * 6, gapSize: this.viewer.pixelSize() * 4, depthTest: false })
        : new THREE.LineBasicMaterial({ color, depthTest: false });
      const ln = new THREE.Line(g, mat); ln.renderOrder = 5;
      if (e.construction) ln.computeLineDistances();
      grp.add(ln);
    }
    // points
    const used = new Set();
    for (const e of this.f.entities) entityPointIds(e).forEach((k) => used.add(k));
    const groups = {};
    for (const id of used) {
      const p = this.P(id); if (!p) continue;
      let col = fullP[id] ? C.fixed : C.free;
      if (hv && hv.type === 'point' && hv.id === id) col = C.hover;
      if (selP.has(id)) col = C.sel;
      (groups[col] = groups[col] || []).push(to3(this.basis, p[0], p[1]));
    }
    if (this._palOn('points')) for (const [col, list] of Object.entries(groups)) {
      const pts = new THREE.Points(new THREE.BufferGeometry().setFromPoints(list), new THREE.PointsMaterial({ color: +col, size: 6, sizeAttenuation: false, depthTest: false }));
      pts.renderOrder = 6; grp.add(pts);
    }
    // origin marker
    const o = new THREE.Points(new THREE.BufferGeometry().setFromPoints([to3(this.basis, 0, 0)]), new THREE.PointsMaterial({ color: 0xf39c34, size: 7, sizeAttenuation: false, depthTest: false }));
    o.renderOrder = 6; grp.add(o);
    // sketch axes
    const L = 2000;
    for (const [a, b, col] of [[[-L, 0], [L, 0], 0xd9534f], [[0, -L], [0, L], 0x5cb85c]]) {
      const ln = new THREE.Line(new THREE.BufferGeometry().setFromPoints([to3(this.basis, ...a), to3(this.basis, ...b)]), new THREE.LineBasicMaterial({ color: col, transparent: true, opacity: 0.45, depthTest: false }));
      grp.add(ln);
    }
    if (this._palOn('dims')) this._dimLines(grp);
    this._syncLabels();
    this.app.updateSketchStatus(info);
    this._renderFree(grp); // core.js (4C): under-constrained markers
  }

  _dimLines(grp, list = this.f.constraints, color = C.dim) {
    const segs = [];
    for (const c of list) {
      if (!DIM_TYPES.has(c.type)) continue;
      try { segs.push(...this._dimSegs(c)); } catch { /* entity missing */ }
    }
    if (!segs.length) return;
    const g = new THREE.BufferGeometry().setFromPoints(segs.map((p) => to3(this.basis, p[0], p[1])));
    const ls = new THREE.LineSegments(g, new THREE.LineBasicMaterial({ color, depthTest: false, transparent: true, opacity: 0.8 }));
    ls.renderOrder = 4; grp.add(ls);
  }

  // extension / dimension line segments (pairs of sketch points) of one dimension constraint
  _dimSegs(c) {
    const segs = [];
    const P = (id) => this.P(id);
    const anchor = this.dimAnchor(c); const off = c.off || [0, 0];
    const L = [anchor[0] + off[0], anchor[1] + off[1]];
    if ((c.type === 'length' || (c.type === 'distance' && c.a))) {
      const [A, B] = c.type === 'length' ? [P(this.E(c.e).p1), P(this.E(c.e).p2)] : [P(c.a), P(c.b)];
      const d = norm2(sub2(B, A)); const n = [-d[1], d[0]];
      const k = off[0] * n[0] + off[1] * n[1];
      const A2 = [A[0] + n[0] * k, A[1] + n[1] * k], B2 = [B[0] + n[0] * k, B[1] + n[1] * k];
      segs.push(A, A2, B, B2, A2, B2);
    } else if (c.type === 'hdistance' || c.type === 'vdistance') {
      const A = P(c.a), B = P(c.b);
      if (c.type === 'hdistance') { segs.push(A, [A[0], L[1]], B, [B[0], L[1]], [A[0], L[1]], [B[0], L[1]]); }
      else { segs.push(A, [L[0], A[1]], B, [L[0], B[1]], [L[0], A[1]], [L[0], B[1]]); }
    } else if (c.type === 'radius' || c.type === 'diameter') {
      const e = this.E(c.e); const ctr = P(e.c);
      const r = this._radius(e.id);
      const d = norm2(sub2(L, ctr));
      const far = [ctr[0] + d[0] * r, ctr[1] + d[1] * r];
      segs.push(c.type === 'diameter' ? [ctr[0] - d[0] * r, ctr[1] - d[1] * r] : ctr, far, far, L);
    } else if (c.type === 'distance' && c.p) {
      const p = P(c.p);
      const ln = c.e === 'XAXIS' ? [[0, 0], [1, 0]] : c.e === 'YAXIS' ? [[0, 0], [0, 1]] : [P(this.E(c.e).p1), P(this.E(c.e).p2)];
      const d = norm2(sub2(ln[1], ln[0]));
      const t = (p[0] - ln[0][0]) * d[0] + (p[1] - ln[0][1]) * d[1];
      const foot = [ln[0][0] + d[0] * t, ln[0][1] + d[1] * t];
      segs.push(p, foot, [(p[0] + foot[0]) / 2, (p[1] + foot[1]) / 2], L);
    } else if (c.type === 'angle' && this._angleArc(c, L, segs)) {
      // arc between the two lines, through the label
    } else {
      segs.push(anchor, L);
    }
    return segs;
  }

  // angle dimension: an arc about the lines' intersection through the label, from one line to the other
  _angleArc(c, L, segs) {
    const lp = (id) => (id === 'XAXIS' ? [[0, 0], [1, 0]] : id === 'YAXIS' ? [[0, 0], [0, 1]] : [this.P(this.E(id).p1), this.P(this.E(id).p2)]);
    const [a1, b1] = lp(c.e1), [a2, b2] = lp(c.e2);
    const d1 = norm2(sub2(b1, a1)), d2 = norm2(sub2(b2, a2));
    const den = d1[0] * d2[1] - d1[1] * d2[0];
    if (Math.abs(den) < 1e-9) return false;
    const q = sub2(a2, a1), t = (q[0] * d2[1] - q[1] * d2[0]) / den;
    const X = [a1[0] + d1[0] * t, a1[1] + d1[1] * t];
    const lv = sub2(L, X), r = Math.hypot(lv[0], lv[1]);
    if (r < 1e-9) return false;
    // the sector the label is in: each line's ray on the label's side
    const s1 = (d1[0] * lv[0] + d1[1] * lv[1]) < 0 ? [-d1[0], -d1[1]] : d1, s2 = (d2[0] * lv[0] + d2[1] * lv[1]) < 0 ? [-d2[0], -d2[1]] : d2;
    const t1 = Math.atan2(s1[1], s1[0]), t2 = Math.atan2(s2[1], s2[0]);
    let sw = t2 - t1; while (sw > Math.PI) sw -= 2 * Math.PI; while (sw < -Math.PI) sw += 2 * Math.PI;
    const N = 24; let prev = null;
    for (let i = 0; i <= N; i++) {
      const a = t1 + sw * i / N, p = [X[0] + r * Math.cos(a), X[1] + r * Math.sin(a)];
      if (prev) segs.push(prev, p);
      prev = p;
    }
    // extension lines from the lines' nearer ends to the arc when the arc runs past them
    for (const [a, b, s] of [[a1, b1, s1], [a2, b2, s2]]) {
      const end = [X[0] + s[0] * r, X[1] + s[1] * r];
      const ta = (a[0] - X[0]) * s[0] + (a[1] - X[1]) * s[1], tb = (b[0] - X[0]) * s[0] + (b[1] - X[1]) * s[1];
      const far = Math.max(ta, tb);
      if (far < r) { const f = [X[0] + s[0] * Math.max(far, 0), X[1] + s[1] * Math.max(far, 0)]; segs.push(f, end); }
    }
    return true;
  }

  renderPreview() {
    const grp = this.viewer.previewGroup; grp.clear();
    this._hudUpdate();  // heads-up dimension boxes (hud.js)
    if (!this.active || !this.tool || !this.ts) return;
    if (this._modPreview && this._modPreview()) return;   // Stage 4E tools (modify.js)
    const ts = this.ts, cur = ts.cursor;
    const add = (pts2, dashed) => {
      if (pts2.length < 2) return;
      const g = new THREE.BufferGeometry().setFromPoints(pts2.map((p) => to3(this.basis, p[0], p[1])));
      const mat = dashed ? new THREE.LineDashedMaterial({ color: C.preview, dashSize: this.viewer.pixelSize() * 5, gapSize: this.viewer.pixelSize() * 4, depthTest: false }) : new THREE.LineBasicMaterial({ color: C.preview, depthTest: false });
      const l = new THREE.Line(g, mat); if (dashed) l.computeLineDistances(); l.renderOrder = 7; grp.add(l);
    };
    if (this.tool === 'dimension' && ts.items.length && ts.cursor) {
      const c = this._dimFromItems(ts.items, ts.cursor);
      if (c) {
        // the dimension as it will be placed: its lines and value label follow the cursor
        const a = this.dimAnchor(c); c.off = [ts.cursor[0] - a[0], ts.cursor[1] - a[1]];
        this._dimLines(grp, [c], C.preview);
        this._dimPreview(c);
        const rd = c.type === 'radius' || c.type === 'diameter' ? (this.E(c.e).type === 'ellipse' ? '' : ' (Tab: radius / diameter)') : '';
        this.app.setHint(`${c.type}: ${fmt(this.measure(c))} — click to place${rd}`);
      }
      return;
    }
    if (!cur) return;
    const p = ts.pts.map((q) => [q.u, q.v]);
    const c = [cur.u, cur.v];
    const t = this.tool;
    if (!p.length) this.app.setHint(this._toolHint());
    if (t === 'line' && p.length && ts.arcDrag && ts.arcDrag.moved) {
      const P0 = this.P(ts.arcDrag.pid), g = this._tangentArcGeom(P0, ts.arcDrag.src.dir, c);
      if (g) add(g.ccw ? arcPoints(g.c, P0, c) : arcPoints(g.c, c, P0)); else add([P0, c]);
      this.app.setHint('Tangent arc — release to place it');
    } else if (t === 'line' && p.length) {
      add([p[p.length - 1], c]);
      const L = Math.hypot(c[0] - p[p.length - 1][0], c[1] - p[p.length - 1][1]);
      this.app.setHint(`Length ${fmt(L)} mm — type a length, Tab for the angle, Enter to place`);
    } else if ((t === 'rect' || t === 'rect_center') && p.length) {
      let [u0, v0] = p[0], [u1, v1] = c;
      if (t === 'rect_center') { const du = Math.abs(c[0] - p[0][0]), dv = Math.abs(c[1] - p[0][1]); u0 = p[0][0] - du; u1 = p[0][0] + du; v0 = p[0][1] - dv; v1 = p[0][1] + dv; }
      add([[u0, v0], [u1, v0], [u1, v1], [u0, v1], [u0, v0]]);
      this.app.setHint(`${fmt(Math.abs(u1 - u0))} × ${fmt(Math.abs(v1 - v0))} mm — type the width, Tab, the height, Enter`);
    } else if (t === 'circle' && p.length) {
      const r = Math.hypot(c[0] - p[0][0], c[1] - p[0][1]);
      add(entityPolyline({ type: 'circle', c: 'x', r }, { x: p[0] }));
      this.app.setHint(`Diameter ${fmt(2 * r)} mm — type a value + Enter`);
    } else if (t === 'arc' && p.length === 1) add([p[0], c], true);
    else if (t === 'arc' && p.length === 2) {
      const ctr = this._circleFrom3({ u: p[0][0], v: p[0][1] }, { u: p[1][0], v: p[1][1] }, cur);
      if (ctr) {
        const N = (x) => ((x % (2 * Math.PI)) + 2 * Math.PI) % (2 * Math.PI);
        const ang = (q) => Math.atan2(q[1] - ctr[1], q[0] - ctr[0]);
        const ccw = N(ang(c) - ang(p[0])) < N(ang(p[1]) - ang(p[0]));
        add(ccw ? arcPoints(ctr, p[0], p[1]) : arcPoints(ctr, p[1], p[0]));
      }
    } else if (t === 'arc_center' && p.length === 1) add([p[0], c], true);
    else if (t === 'arc_center' && p.length === 2) {
      const r = Math.hypot(p[1][0] - p[0][0], p[1][1] - p[0][1]); const a = Math.atan2(c[1] - p[0][1], c[0] - p[0][0]);
      add(arcPoints(p[0], p[1], [p[0][0] + r * Math.cos(a), p[0][1] + r * Math.sin(a)]));
    } else if (t === 'polygon' && p.length) {
      const r = Math.hypot(c[0] - p[0][0], c[1] - p[0][1]), a0 = Math.atan2(c[1] - p[0][1], c[0] - p[0][0]);
      const pts = []; for (let i = 0; i <= this.polygonSides; i++) pts.push([p[0][0] + r * Math.cos(a0 + i * 2 * Math.PI / this.polygonSides), p[0][1] + r * Math.sin(a0 + i * 2 * Math.PI / this.polygonSides)]);
      add(pts);
    } else if (t === 'slot' && p.length === 1) add([p[0], c], true);
    else if (t === 'slot' && p.length === 2) {
      const [a, b] = p; const d = norm2(sub2(b, a)); const n = [-d[1], d[0]];
      const r = Math.abs((c[0] - a[0]) * n[0] + (c[1] - a[1]) * n[1]);
      const pts = [];
      const base = Math.atan2(d[1], d[0]);
      for (let i = 0; i <= 24; i++) { const t2 = base + Math.PI / 2 - Math.PI * i / 24; pts.push([b[0] + r * Math.cos(t2), b[1] + r * Math.sin(t2)]); }
      for (let i = 0; i <= 24; i++) { const t2 = base - Math.PI / 2 - Math.PI * i / 24; pts.push([a[0] + r * Math.cos(t2), a[1] + r * Math.sin(t2)]); }
      pts.push(pts[0]);
      add(pts);
    } else if (t === 'spline' && p.length) {
      add(splinePoints([...p, c], false));
      this.app.setHint(`${p.length} fit point${p.length > 1 ? 's' : ''} — Enter / double-click to finish, click the first point to close`);
    } else if ((t === 'rect3' || t === 'circle3' || t === 'ellipse') && p.length === 1) add([p[0], c], t !== 'rect3');
    else if (t === 'rect3' && p.length === 2) {
      const d = norm2(sub2(p[1], p[0])), n = [-d[1], d[0]];
      const h = (c[0] - p[0][0]) * n[0] + (c[1] - p[0][1]) * n[1];
      const q = (pt) => [pt[0] + n[0] * h, pt[1] + n[1] * h];
      add([p[0], p[1], q(p[1]), q(p[0]), p[0]]);
      this.app.setHint(`${fmt(Math.hypot(p[1][0] - p[0][0], p[1][1] - p[0][1]))} × ${fmt(Math.abs(h))} mm`);
    } else if (t === 'circle2' && p.length === 1) {
      const m = [(p[0][0] + c[0]) / 2, (p[0][1] + c[1]) / 2], r = Math.hypot(c[0] - p[0][0], c[1] - p[0][1]) / 2;
      add(entityPolyline({ type: 'circle', c: 'x', r }, { x: m }));
      this.app.setHint(`Diameter ${fmt(2 * r)} mm`);
    } else if (t === 'circle3' && p.length === 2) {
      const ctr = this._circleFrom3({ u: p[0][0], v: p[0][1] }, { u: p[1][0], v: p[1][1] }, cur);
      if (ctr) add(entityPolyline({ type: 'circle', c: 'x', r: Math.hypot(c[0] - ctr[0], c[1] - ctr[1]) }, { x: ctr }));
    } else if (t === 'ellipse' && p.length === 2) {
      const a = Math.hypot(p[1][0] - p[0][0], p[1][1] - p[0][1]) || 1e-9; const d = [(p[1][0] - p[0][0]) / a, (p[1][1] - p[0][1]) / a];
      const r2 = Math.abs((c[0] - p[0][0]) * -d[1] + (c[1] - p[0][1]) * d[0]);
      add(ellipsePoints(p[0], p[1], r2)); add([p[0], p[1]], true);
      this.app.setHint(`Major radius ${fmt(a)}, minor radius ${fmt(r2)} mm`);
    } else if (t === 'arc_tangent' && p.length === 1 && ts.src) {
      const g = this._tangentArcGeom(p[0], ts.src.dir, c);
      if (g) add(g.ccw ? arcPoints(g.c, p[0], c) : arcPoints(g.c, c, p[0])); else add([p[0], c]);
    } else if (t === 'offset' && ts.chain) {
      const d = this._offsetDistAt(c);
      const g = this._offsetGeom(ts.chain, d);
      if (g && g.circle) add(entityPolyline({ type: 'circle', c: 'x', r: g.r }, { x: this.P(this.E(ts.chain.circle).c) }));
      else if (g) {
        const n = g.segs.length;
        g.segs.forEach((s, i) => {
          const A = g.joints[i], B = ts.chain.closed ? g.joints[(i + 1) % n] : g.joints[i + 1];
          if (s.kind === 'line') add([A, B]);
          else { const it = ts.chain.items[i]; const [x, y] = it.rev ? [B, A] : [A, B]; const r = s.r; const a1 = Math.atan2(x[1] - s.c[1], x[0] - s.c[0]), a2 = Math.atan2(y[1] - s.c[1], y[0] - s.c[0]); add(arcPoints(s.c, [s.c[0] + r * Math.cos(a1), s.c[1] + r * Math.sin(a1)], [s.c[0] + r * Math.cos(a2), s.c[1] + r * Math.sin(a2)])); }
        });
      }
      this.app.setHint(`Offset ${fmt(Math.abs(d))} mm — click to place, or type a distance + Enter`);
    }
    this._drawSnapAids(grp, cur);
    const dot =new THREE.Points(new THREE.BufferGeometry().setFromPoints([to3(this.basis, c[0], c[1])]), new THREE.PointsMaterial({ color: C.sel, size: 7, sizeAttenuation: false, depthTest: false }));
    dot.renderOrder = 8; grp.add(dot);
  }

  // snap aids (4A): dotted alignment guides, the reference line of a parallel / perpendicular / tangent inference,
  // the centre of a hovered circle / arc and the intersection / quadrant marker
  _drawSnapAids(grp, cur) {
    if (!cur || cur.free) return;
    const px = this.viewer.pixelSize();
    const seg = (pts2, color, dashed, order = 7) => {
      const g = new THREE.BufferGeometry().setFromPoints(pts2.map((q) => to3(this.basis, q[0], q[1])));
      const mat = dashed ? new THREE.LineDashedMaterial({ color, dashSize: px * 2, gapSize: px * 4, depthTest: false, transparent: true, opacity: 0.9 })
        : new THREE.LineBasicMaterial({ color, depthTest: false, transparent: true, opacity: 0.55 });
      const l = new THREE.Line(g, mat); if (dashed) l.computeLineDistances(); l.renderOrder = order; grp.add(l);
    };
    for (const gd of cur.guides || []) seg([gd.a, gd.b], C.hover, true);
    if (cur.ref && this.E(cur.ref)) {
      const poly = entityPolyline(this.E(cur.ref), this.f.points);
      if (!poly.some((q) => !q)) seg(poly, C.hover, false, 6);
    }
    const marks = [];
    if (cur.centre) marks.push(cur.centre);
    if (cur.mark) marks.push(cur.mark);
    for (const m of marks) {
      const r = px * 5;
      seg([[m[0] - r, m[1]], [m[0] + r, m[1]]], C.hover, false, 8);
      seg([[m[0], m[1] - r], [m[0], m[1] + r]], C.hover, false, 8);
    }
  }

  _snapGlyph(text, e) {
    let el = document.getElementById('snap-glyph');
    if (!el) { el = document.createElement('div'); el.id = 'snap-glyph'; el.className = 'snap-glyph'; this.viewer.labels.appendChild(el); }
    el.textContent = text || '';
    if (e) { const [mx, my] = this._mouse(e); el.style.left = mx + 'px'; el.style.top = my + 'px'; }
  }

  // ------------------------------------------------------------- DOM labels (dimensions & glyphs)
  _syncLabels() {
    const want = new Set();
    const conflicts = new Set((this.info && this.info.conflicts) || []);
    const selC = new Set(this.sel.filter((s) => s.type === 'constraint').map((s) => s.id));
    this.f.constraints.forEach((c, ci) => {
      const isDim = DIM_TYPES.has(c.type);
      if (!isDim && !GLYPH[c.type]) return;
      const key = c.id || 'c' + ci;
      want.add(key);
      let el = this.labelEls.get(key);
      if (!el) {
        el = document.createElement('div');
        el.addEventListener('pointerdown', (ev) => {
          ev.stopPropagation();
          if (ev.button !== 0) return;
          const item = { type: 'constraint', id: c.id };
          if (isMultiSelect(ev)) this.sel.push(item); else this.sel = [item];
          this.render(); this.app.onSketchSelection();
        });
        el.addEventListener('dblclick', (ev) => { ev.stopPropagation(); if (DIM_TYPES.has(c.type)) this.editDimension(c.id); });
        el.addEventListener('pointerenter', () => { this.hoverDim = isDim ? c.id : null; });
        this.viewer.labels.appendChild(el);
        this.labelEls.set(key, el);
      }
      el._c = c;
      el.className = (isDim ? 'dim' : 'glyph') + (selC.has(c.id) ? ' sel' : '') + (conflicts.has(ci) ? ' bad' : '') +
        (isDim && isNaN(Number(c.value)) ? ' expr' : '');
      if (isDim) {
        const v = c.value;
        const num = isNaN(Number(v)) ? `${v} = ${fmt(this.measure(c))}` : fmt(Number(v));
        const txt = (c.type === 'diameter' ? '⌀' : c.type === 'radius' ? 'R' : '') + (c.driven ? fmt(this.measure(c)) : num) + (c.type === 'angle' ? '°' : '');
        el.textContent = c.driven ? `(${txt})` : txt; // driven (reference) dimension: the measured value in parentheses
        if (c.driven) el.className += ' driven';
        el.title = c.driven ? `${c.type}: driven (reference) dimension, shows the measured value (Delete to remove)` : `${c.type}: ${v}  (double-click to edit, Delete to remove)`;
      } else {
        el.textContent = GLYPH[c.type];
        el.title = c.type;
      }
    });
    for (const [k, el] of this.labelEls) if (!want.has(k)) { el.remove(); this.labelEls.delete(k); }
  }

  _updateLabels() {
    if (!this.active) return;
    const glyphCount = {};
    for (const el of this.labelEls.values()) {
      const c = el._c; if (!c) continue;
      let pos = null;
      try {
        if (DIM_TYPES.has(c.type)) {
          const a = this.dimAnchor(c); const o = c.off || [0, 0];
          pos = [a[0] + o[0], a[1] + o[1]];
        } else {
          const eid = c.e || c.e1;
          const e = eid && this.E(eid);
          if (e && e.type === 'line') {
            const A = this.P(e.p1), B = this.P(e.p2);
            pos = [(A[0] + B[0]) / 2, (A[1] + B[1]) / 2];
          } else if (e && (e.type === 'circle' || e.type === 'arc' || e.type === 'ellipse')) {
            const ctr = this.P(e.c); const r = this._radius(e.id);
            pos = [ctr[0] + r * 0.7, ctr[1] + r * 0.7];
          } else if (c.p || c.a) pos = this.P(c.p || c.a);
          if (c.type === 'equal' || c.type === 'parallel' || c.type === 'perpendicular' || c.type === 'collinear' || c.type === 'tangent' || c.type === 'concentric') {
            // show glyph on both entities: place on the second one too by alternating
          }
        }
      } catch { pos = null; }
      if (!pos) { el.style.display = 'none'; continue; }
      const s = this.screenOf(pos[0], pos[1]);
      if (!DIM_TYPES.has(c.type)) {
        const key = Math.round(s.x / 6) + ',' + Math.round(s.y / 6);
        const k = glyphCount[key] = (glyphCount[key] || 0) + 1;
        s.x += 10 + (k - 1) * 16; s.y -= 10;
      }
      el.style.display = '';
      el.style.left = s.x + 'px'; el.style.top = s.y + 'px';
    }
  }
}
