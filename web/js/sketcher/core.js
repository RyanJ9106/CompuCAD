// Sketcher part: lifecycle, tool switching, ids, pointer dispatch, solve, delete / construction toggle. Mixed onto Sketcher.prototype by sketcher.js.
import * as THREE from 'three';
import { planeBasis, to3, entityPointIds, entityPolyline } from '../viewer.js';
import { isMultiSelect } from '../platform.js';
import { DIM_TYPES } from './shared.js';

export class CorePart {
  // ------------------------------------------------------------- lifecycle
  begin(feature, plane) {
    this._chk = new Set();
    this.f = feature;
    this.f.points = this.f.points || {};
    this.f.entities = this.f.entities || [];
    this.f.constraints = this.f.constraints || [];
    this.plane = plane;
    this.basis = planeBasis(plane);
    this.active = true;
    this.tool = null; this.ts = null; this.sel = [];
    this.info = null;
    this.three = new THREE.Plane().setFromNormalAndCoplanarPoint(this.basis.n, this.basis.o);
    // frame the sketch content (or a ~120 mm area around the origin for an empty sketch)
    const pts = Object.values(this.f.points);
    let cu = 0, cv = 0, span = 120;
    if (pts.length) {
      const us = pts.map((p) => p[0]), vs = pts.map((p) => p[1]);
      for (const e of this.f.entities) if (e.type === 'circle' && this.f.points[e.c]) { const c = this.f.points[e.c]; us.push(c[0] - e.r, c[0] + e.r); vs.push(c[1] - e.r, c[1] + e.r); }
      const [u0, u1, v0, v1] = [Math.min(...us, 0), Math.max(...us, 0), Math.min(...vs, 0), Math.max(...vs, 0)];
      cu = (u0 + u1) / 2; cv = (v0 + v1) / 2; span = Math.max(u1 - u0, v1 - v0, 20) * 1.6;
    }
    const dist = span / 2 / Math.tan(THREE.MathUtils.degToRad(this.viewer.persp.fov / 2));
    this.viewer.animateTo(this.basis.n, this.basis.y, to3(this.basis, cu, cv), dist);
    this.viewer.setPickMode({});
    this._bindDofToggle();
    if (this._palOpen) this._palOpen();   // Stage 4E sketch palette
    this.solve();
  }

  end() {
    this.active = false;
    this.tool = null; this.ts = null; this.sel = [];
    this._boxEnd();
    this.viewer.activeSketchGroup.clear();
    this.viewer.previewGroup.clear();
    for (const el of this.labelEls.values()) el.remove();
    this.labelEls.clear();
    this.app.setHint('');
    this._snapGlyph('');
    if (this._modCancel) this._modCancel();
    if (this._palClose) this._palClose();
  }

  setTool(name) {
    if (name === 'construction') { this.toggleConstruction(); return; }
    this.cancelTool();
    this.tool = name;
    this.ts = { pts: [], items: [] };
    if (this._modSetTool) this._modSetTool(name);   // Stage 4E tools (modify.js)
    // constraint tools act immediately on pre-selection
    if (this._isConstraintTool(name) && this.sel.length) {
      if (this._tryConstraint(name, this.sel.map((s) => s))) { this.sel = []; this.tool = null; this.render(); return; }
    }
    if (['sk_mirror', 'sk_pattern_rect', 'sk_pattern_circ'].includes(name)) {
      this.ts.phase = 1;
      if (this._selEntities().length) this._advance();
    } else if (name === 'offset' && this._selEntities().length) {
      this.ts.chain = this._buildChain(this._selEntities(), this._selEntities().length === 1);
      if (this.ts.chain) this.sel = this.ts.chain.items.map((it) => ({ type: 'entity', id: it.id }));
    }
    if (name === 'project') this.viewer.setPickMode({ edges: true, faces: true, axes: true });
    else if (name === 'intersect') this.viewer.setPickMode({ faces: true });
    else this.viewer.setPickMode({});
    this.app.setHint(this._toolHint());
    this.app.refreshToolbar();
    this.render();
  }

  cancelTool() {
    this.tool = null; this.ts = null;
    this.viewer.previewGroup.clear();
    this._typeinClose();
    this.viewer.setPickMode({});
    this.app.setHint('');
    this._snapGlyph('');
    if (this._modCancel) this._modCancel();
    this.app.refreshToolbar();
  }

  _toolHint() {
    const h = {
      line: 'Click to place points; drag from the last point for a tangent arc. Type a length + Enter. Hold Ctrl (Cmd) for no snaps. Esc / double-click ends.',
      rect: 'Click two opposite corners. Type "w,h" + Enter.', rect_center: 'Click center, then a corner. Type "w,h" + Enter.',
      circle: 'Click center, then radius. Type a diameter + Enter.', arc: 'Click start, end, then a point on the arc.',
      arc_center: 'Click center, start, then end (counter-clockwise).', polygon: `Click center then a vertex. Sides: ${this.polygonSides} (+/- to change).`,
      slot: 'Click the two arc centers, then the width.', point: 'Click to place points (used by the Hole feature).',
      sk_fillet: 'Click a corner point shared by two lines. Type the radius first to change it.', trim: 'Click the part of a curve to remove.',
      project: 'Click body edges / faces, axes, vertices or curves of other sketches: linked copies that follow the model.',
      intersect: 'Click a face to add the curves where it cuts the sketch plane (Shift+click: the whole body). Linked.', dimension: 'Select a line, circle, two points, point+line or two lines, then click to place.',
      rect3: 'Click two corners of the first edge, then the opposite side.', circle2: 'Click the two ends of a diameter.',
      circle3: 'Click three points on the circle.', arc_tangent: 'Click the end point of a line or arc, then the arc end. Esc / double-click ends.',
      ellipse: 'Click center, then the end of the major axis, then a point for the minor radius.',
      spline: 'Click fit points. Enter / double-click finishes, click the first point to close. Esc cancels.',
      extend: 'Click near the end of a line to extend it to the nearest curve.',
      offset: 'Click a curve (its connected chain is used) or pre-select curves; then click the side / type a distance + Enter.',
      sk_mirror: 'Click curves to mirror, press Enter, then click the mirror line.',
      sk_pattern_rect: 'Click curves to pattern, press Enter, then type "count, spacing[, count2, spacing2]" (along sketch X / Y).',
      sk_pattern_circ: 'Click curves to pattern, press Enter, click the center, then type "count[, angle]".',
    };
    const ts = this.ts || {};
    if (this.tool === 'sk_mirror' && ts.phase === 2) return 'Click the mirror line (a sketch line or axis).';
    if (this.tool === 'sk_pattern_circ' && ts.phase === 2) return 'Click the pattern center point.';
    if (this.tool === 'offset' && ts.chain) return 'Move to choose the side and click, or type a distance + Enter.';
    if (this._isConstraintTool(this.tool)) return `Select geometry for the ${this.tool} constraint.`;
    const x = this._modHint ? this._modHint() : ''; if (x) return x;
    return h[this.tool] || '';
  }

  _isCurve(id) { const e = this.E(id); return !!e && ['circle', 'arc', 'ellipse'].includes(e.type); }

  _isConstraintTool(t) {
    return ['coincident', 'horizontal', 'vertical', 'parallel', 'perpendicular', 'tangent', 'equal', 'concentric', 'midpoint', 'collinear', 'symmetric', 'fix'].includes(t);
  }

  // ------------------------------------------------------------- ids & geometry helpers
  _id(prefix) {
    const used = new Set([...Object.keys(this.f.points), ...this.f.entities.map((e) => e.id), ...this.f.constraints.map((c) => c.id).filter(Boolean)]);
    let n = 1; while (used.has(prefix + n)) n++;
    return prefix + n;
  }
  addPoint(u, v) { const id = this._id('p'); this.f.points[id] = [u, v]; return id; }
  addEntity(e) { e.id = e.id || this._id({ line: 'l', circle: 'c', arc: 'a', point: 'h', spline: 'sp', ellipse: 'el' }[e.type] || 'e'); this.f.entities.push(e); return e.id; }
  /** Add a constraint. Unless it is driven or was already checked (this._noChk), it is queued for the batch conflict
   *  check that the next solve() runs (_flushChecks): redundant / conflicting ones are dropped (dimensions become
   *  driven) so a tool commit never leaves the sketch over-constrained. */
  addConstraint(c) {
    c.id = this._id('k'); this.f.constraints.push(c);
    if (!c.driven && !this._noChk) (this._chk || (this._chk = new Set())).add(c.id);
    return c.id;
  }

  /** One /api/solve check call for every constraint queued by addConstraint since the last solve (Stage 4 polish). */
  async _flushChecks() {
    const ids = this._chk;
    if (!ids || !ids.size) return;
    this._chk = new Set();
    const sk = this.f;
    const cs = sk.constraints.filter((c) => ids.has(c.id) && !c.driven);
    if (!cs.length) return;
    let res = null;
    try {
      res = await this.app.api.checkConstraints({ id: sk.id, points: sk.points, entities: sk.entities, constraints: sk.constraints },
        this.app.project.parameters, cs.map((c) => c.id));
    } catch (err) { return; }
    if (!this.active || this.f !== sk || !res || !res.check) return;
    // a tangent that already holds at its shared end point is first-order singular for the solver (reads as
    // redundant although it constrains the shape), so only a real conflict drops a tangent
    const bad = cs.filter((c) => res.check[c.id] === 'conflict' || (res.check[c.id] === 'redundant' && c.type !== 'tangent'));
    if (!bad.length) return;
    const dims = bad.filter((c) => DIM_TYPES.has(c.type));
    for (const c of dims) c.driven = true;
    const drop = new Set(bad.filter((c) => !DIM_TYPES.has(c.type)).map((c) => c.id));
    if (drop.size) sk.constraints = sk.constraints.filter((c) => !drop.has(c.id));
    if (dims.length) this.app.toast('A typed dimension would over-constrain the sketch: it was made a driven (reference) dimension', 'err');
  }
  P(id) { if (id === 'O') return [0, 0]; return this.f.points[id]; }
  _radius(id) { const e = this.E(id); if (!e) return 0; if (e.type === 'circle') return e.r; if (e.type === 'ellipse') return +e.r2 || 0; const c = this.P(e.c), a = this.P(e.p1); return Math.hypot(a[0] - c[0], a[1] - c[1]); }
  E(id) { return this.f.entities.find((e) => e.id === id); }

  // ------------------------------------------------------------- pointer handling (called by app)
  onPointer(type, e) {
    if (!this.active) return false;
    if (this.tool === 'project' || this.tool === 'intersect') {
      if (type === 'down') return false; // let viewer pick body edges
      return false;
    }
    if (type === 'move') { this._move(e); return !!this.tool || this._hoverMove(e); }
    if (type === 'down') return this._down(e);
    if ((type === 'drag' || type === 'up') && this._modPointer && this._modPointer(type, e)) return true;
    if (type === 'drag') { this._drag(e); return true; }
    if (type === 'up') { this._up(e); return true; }
    if (type === 'dblclick') {
      if (this.tool === 'line' || this.tool === 'arc_tangent') { this.cancelChain(); return true; }
      if (this.tool === 'spline') { this._finishSpline(); return true; }
      const hit = this.hitTest(e);
      if (!hit && this.hoverDim) { this.editDimension(this.hoverDim); }
      return true;
    }
    return false;
  }

  _hoverMove(e) {
    const hit = this.hitTest(e);
    const key = hit ? hit.type + hit.id : '';
    const old = this.hoverItem ? this.hoverItem.type + this.hoverItem.id : '';
    if (key !== old) { this.hoverItem = hit; this.render(); }
    return true;
  }

  _down(e) {
    if (!this.tool) {
      const hit = this.hitTest(e);
      if (!hit) {
        // empty space: click clears the selection, a drag draws a selection box (window L->R / crossing R->L)
        const add = isMultiSelect(e);
        const [mx, my] = this._mouse(e);
        this.boxSel = { x: mx, y: my, add, base: add ? [...this.sel] : [], moved: false };
        if (!add) { this.sel = []; this.render(); this.app.onSketchSelection(); }
        return true;
      }
      const exists = this.sel.findIndex((s) => s.type === hit.type && s.id === hit.id);
      if (isMultiSelect(e)) { if (exists >= 0) this.sel.splice(exists, 1); else this.sel.push(hit); }
      else if (exists < 0) this.sel = [hit];
      // begin drag
      if (hit.id !== 'O' && hit.id !== 'XAXIS' && hit.id !== 'YAXIS') {
        const uv = this.uvFromEvent(e);
        this.dragging = { hit, start: uv, moved: false, orig: JSON.parse(JSON.stringify(this.f.points)), origEnt: JSON.parse(JSON.stringify(this.f.entities)) };
      }
      this.render(); this.app.onSketchSelection();
      return true;
    }
    this._click(e);
    return true;
  }

  _drag(e) {
    if (this.boxSel) { this._boxMove(e); return; }
    if (this.ts && this.ts.arcDrag) { this._arcDragMove(e); return; }   // line tool: tangent arc from the chain end
    const d = this.dragging; if (!d) return;
    const uv = this.uvFromEvent(e); if (!uv) return;
    const du = uv[0] - d.start[0], dv = uv[1] - d.start[1];
    if (!d.moved && Math.hypot(...this._mouseDelta(e, d)) < 3) return;
    if (!d.moved) { this.app.pushUndo(); d.moved = true; }
    const hit = d.hit;
    let drag;
    if (hit.type === 'point') drag = { points: { [hit.id]: [d.orig[hit.id][0] + du, d.orig[hit.id][1] + dv] } };
    else {
      const ent = this.E(hit.id);
      if (ent.type === 'circle') {
        const c = this.P(ent.c);
        drag = { radius: ent.id, value: Math.max(Math.hypot(uv[0] - c[0], uv[1] - c[1]), 0.01) };
      } else {
        const ids = entityPointIds(ent);
        drag = { points: Object.fromEntries(ids.map((id) => [id, [d.orig[id][0] + du, d.orig[id][1] + dv]])) };
      }
    }
    this.solve(drag);
  }
  _mouseDelta(e, d) { const s = this.screenOf(d.start[0], d.start[1]); const [mx, my] = this._mouse(e); return [mx - s.x, my - s.y]; }

  _up(e) {
    if (this.boxSel) { this._boxFinish(e); return; }
    if (this.ts && this.ts.arcDrag) { this._arcDragEnd(e); return; }
    if (this.dragging && this.dragging.moved) this.solve();
    this.dragging = null;
  }

  // ------------------------------------------------------------- box selection (Stage 4C)
  // Drag on empty space with no tool: left -> right = window (items entirely inside), right -> left = crossing
  // (items inside or touching the box). Shift / Ctrl (Cmd) adds to the selection. Points are the sketch points
  // used by curves (not the origin); curves are tested on their drawn polyline, in screen space (any view).
  _boxMove(e) {
    const b = this.boxSel;
    const [mx, my] = this._mouse(e);
    if (!b.moved && Math.hypot(mx - b.x, my - b.y) < 4) return;
    b.moved = true;
    let el = this._boxEl;
    if (!el) {
      el = this._boxEl = document.createElement('div');
      el.id = 'sketch-box';
      el.style.cssText = 'position:absolute;pointer-events:none;z-index:5;box-sizing:border-box;';
      this.viewer.labels.appendChild(el);
    }
    const crossing = mx < b.x;
    el.style.left = Math.min(mx, b.x) + 'px'; el.style.top = Math.min(my, b.y) + 'px';
    el.style.width = Math.abs(mx - b.x) + 'px'; el.style.height = Math.abs(my - b.y) + 'px';
    el.style.border = crossing ? '1px dashed #5cd68a' : '1px solid #6cb4ff';
    el.style.background = crossing ? 'rgba(92,214,138,0.10)' : 'rgba(108,180,255,0.10)';
    el.dataset.mode = crossing ? 'crossing' : 'window';
    this.sel = this._boxMerge(b.base, this._boxItems(b.x, b.y, mx, my, crossing));
    this.render();
  }

  _boxFinish(e) {
    const b = this.boxSel;
    if (b && b.moved && e) {
      const [mx, my] = this._mouse(e);
      this.sel = this._boxMerge(b.base, this._boxItems(b.x, b.y, mx, my, mx < b.x));
    }
    this._boxEnd();
    this.render(); this.app.onSketchSelection();
  }

  _boxEnd() {
    this.boxSel = null;
    if (this._boxEl) { this._boxEl.remove(); this._boxEl = null; }
  }

  _boxMerge(base, items) {
    const out = [...base];
    for (const it of items) if (!out.some((s) => s.type === it.type && s.id === it.id)) out.push(it);
    return out;
  }

  /** Items in the screen rectangle (x0, y0)-(x1, y1): window = entirely inside, crossing = inside or touching. */
  _boxItems(x0, y0, x1, y1, crossing) {
    const L = Math.min(x0, x1), R = Math.max(x0, x1), T = Math.min(y0, y1), B = Math.max(y0, y1);
    const inside = (s) => s.x >= L && s.x <= R && s.y >= T && s.y <= B;
    const segHits = (a, b) => {
      if (inside(a) || inside(b)) return true;
      // segment against the 4 box edges
      const cross = (p, q, r, t) => {
        const d = (q.x - p.x) * (t.y - r.y) - (q.y - p.y) * (t.x - r.x); if (Math.abs(d) < 1e-12) return false;
        const u = ((r.x - p.x) * (t.y - r.y) - (r.y - p.y) * (t.x - r.x)) / d, v = ((r.x - p.x) * (q.y - p.y) - (r.y - p.y) * (q.x - p.x)) / d;
        return u >= 0 && u <= 1 && v >= 0 && v <= 1;
      };
      const c = [{ x: L, y: T }, { x: R, y: T }, { x: R, y: B }, { x: L, y: B }];
      for (let i = 0; i < 4; i++) if (cross(a, b, c[i], c[(i + 1) % 4])) return true;
      return false;
    };
    const out = [];
    const used = new Set();
    for (const e of this.f.entities) entityPointIds(e).forEach((k) => used.add(k));
    for (const id of used) {
      const p = this.P(id); if (!p) continue;
      if (inside(this.screenOf(p[0], p[1]))) out.push({ type: 'point', id });
    }
    for (const e of this.f.entities) {
      if (e.type === 'point') continue;
      const poly = entityPolyline(e, this.f.points);
      if (!poly.length || poly.some((q) => !q)) continue;
      const sp = poly.map((q) => this.screenOf(q[0], q[1]));
      let hit;
      if (crossing) { hit = sp.length === 1 ? inside(sp[0]) : false; for (let i = 1; i < sp.length && !hit; i++) hit = segHits(sp[i - 1], sp[i]); }
      else hit = sp.every(inside);
      if (hit) out.push({ type: 'entity', id: e.id });
    }
    // dimension labels and constraint glyphs: their drawn rectangle (window = entirely inside, crossing = overlapping)
    const host = this.viewer.labels.getBoundingClientRect();
    for (const el of this.labelEls.values()) {
      const c = el._c;
      if (!c || !c.id || el.style.display === 'none' || el.offsetParent === null) continue;
      const r = el.getBoundingClientRect();
      const l = r.left - host.left, rr = r.right - host.left, t = r.top - host.top, bb = r.bottom - host.top;
      const hit = crossing ? (rr >= L && l <= R && bb >= T && t <= B) : (l >= L && rr <= R && t >= T && bb <= B);
      if (hit) out.push({ type: 'constraint', id: c.id });
    }
    return out;
  }

  // ------------------------------------------------------------- show under-constrained (Stage 4C)
  // Clicking the DOF status (#sketch-dof) toggles markers on the points that can still move.
  _bindDofToggle() {
    const el = document.getElementById('sketch-dof');
    if (!el || el._freeToggle) return;
    el._freeToggle = true;
    el.addEventListener('click', () => { if (this.active) this.toggleShowFree(); });
  }

  toggleShowFree() { this.showFree = !this.showFree; this.render(); }

  /** Extra drawing of this part, called at the end of render(): under-constrained point markers + DOF status link. */
  _renderFree(grp) {
    const info = this.info || {};
    const el = document.getElementById('sketch-dof');
    const free = info.ok && info.dof > 0;
    if (el) {
      el.title = free ? (this.showFree ? 'Click to hide the under-constrained points' : 'Click to show the under-constrained points') : '';
      el.style.cursor = free ? 'pointer' : '';
      if (free) {
        const s = document.createElement('span'); s.className = 'dof-show';
        s.textContent = this.showFree ? 'hide free' : 'show free';
        el.append(' · ', s);
      }
    }
    if (!this.showFree || !free) return;
    const fullP = info.pointConstrained || {};
    const used = new Set();
    for (const e of this.f.entities) entityPointIds(e).forEach((k) => used.add(k));
    const list = [];
    this.freePoints = [];
    for (const id of used) { const p = this.P(id); if (p && fullP[id] === false) { list.push(to3(this.basis, p[0], p[1])); this.freePoints.push(id); } }
    if (!list.length) return;
    const pts = new THREE.Points(new THREE.BufferGeometry().setFromPoints(list),
      new THREE.PointsMaterial({ color: 0xff7a2f, size: 13, sizeAttenuation: false, depthTest: false, transparent: true, opacity: 0.55 }));
    pts.renderOrder = 5; pts.name = 'free-points'; grp.add(pts);
  }

  // ------------------------------------------------------------- edit operations
  deleteSelection() {
    this.app.pushUndo();
    const delPts = new Set(this.sel.filter((s) => s.type === 'point').map((s) => s.id));
    const delEnts = new Set(this.sel.filter((s) => s.type === 'entity').map((s) => s.id));
    const delCons = new Set(this.sel.filter((s) => s.type === 'constraint').map((s) => s.id));
    // entities using deleted points are deleted
    for (const e of this.f.entities) if (entityPointIds(e).some((k) => delPts.has(k))) delEnts.add(e.id);
    this.f.entities = this.f.entities.filter((e) => !delEnts.has(e.id));
    this._gc(delCons);
    this.sel = [];
    this.solve();
  }

  _gc(delCons = new Set()) {
    const used = new Set();
    for (const e of this.f.entities) entityPointIds(e).forEach((k) => used.add(k));
    for (const id of Object.keys(this.f.points)) if (!used.has(id)) delete this.f.points[id];
    const entIds = new Set([...this.f.entities.map((e) => e.id), 'XAXIS', 'YAXIS']);
    const ptIds = new Set([...Object.keys(this.f.points), 'O']);
    this.f.constraints = this.f.constraints.filter((c) => {
      if (delCons.has(c.id)) return false;
      for (const k of ['a', 'b', 'p']) if (c[k] && !ptIds.has(c[k])) return false;
      for (const k of ['e', 'e1', 'e2']) if (c[k] && !entIds.has(c[k])) return false;
      return true;
    });
  }

  toggleConstruction() {
    const ents = this.sel.filter((s) => s.type === 'entity' && this.E(s.id));
    if (!ents.length) { this.app.toast('Select sketch curves first, then press X'); return; }
    this.app.pushUndo();
    ents.forEach((s) => { const e = this.E(s.id); e.construction = !e.construction; });
    this.solve();
  }

  _selEntities() { return this.sel.filter((s) => s.type === 'entity' && this.E(s.id) && this.E(s.id).type !== 'point').map((s) => s.id); }

  // ------------------------------------------------------------- solve & render
  async solve(drag) {
    const seq = ++this.solveSeq;
    if (this._inflight) { this._queued = { drag }; return; }
    this._inflight = true;
    try {
      if (!drag) await this._flushChecks();
      const res = await this.app.api.solve({ id: this.f.id, points: this.f.points, entities: this.f.entities, constraints: this.f.constraints },
        this.app.project.parameters, this.plane, drag);
      if (!this.active) return;
      if (res.points) {
        // only accept positions if user hasn't modified the topology in the meantime
        for (const [k, v] of Object.entries(res.points)) if (this.f.points[k]) this.f.points[k] = v;
        for (const e of res.entities || []) { const mine = this.E(e.id); if (mine && e.type === 'circle' && mine.type === 'circle') mine.r = e.r; if (mine && e.type === 'ellipse' && mine.type === 'ellipse') mine.r2 = e.r2; }
      }
      this.info = res;
      void seq;
    } catch (err) {
      this.app.toast('Solve failed: ' + err.message, 'err');
    } finally {
      this._inflight = false;
    }
    if (this._queued) { const q = this._queued; this._queued = null; this.solve(q.drag); return; }
    this.render();
    this.app.onSketchChanged();
  }
}
