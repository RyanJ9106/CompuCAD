// Motion (Stage 5B): joint limits, constrained dragging, Drive Joints, Motion Links, Interference. Mixed into App
// (main.js `Object.assign`) next to JointsPart (joints.js) / ComponentsPart (components.js).
//
// Client-side motion never asks the backend: the payload's joint reports carry `pre` / `post` / `inv` / `parent` /
// `order` / `values` / `limits` / `linked`, from which `jointSolveClient(overrides)` recomputes the placements of every
// component a joint moves (limits and motion links applied, as in cad/assembly/joints.py). Dragging a body, the Move
// triad of a jointed component, the Drive Joints sliders and play all use it; only the collision stop calls the server
// (POST /api/motion/collide, cad/assembly/motion.py) and the Interference command (POST /api/interference).
//
// Pointer drag collision stop (pref `dragCollide`, default on): the drag handler only compares bounding boxes (the
// moving components' bodies against the still ones, all boxes taken once at drag start). While they are apart the pose
// is free; when they overlap the path from the last free pose to the wanted one is checked by /api/motion/collide (at most
// one request in flight, the newest wanted pose queued) and the drag is held at the contact: a one-parameter drag is
// clamped on the client at the contact value in the direction it was blocked. Release re-checks the whole path from the
// drag start to the final value and commits the contact pose if it hits (touching bodies tinted red for a moment).
//
// Format: joint `limits` {key: {min, max, rest}} (expressions, see joints.py) and top-level
// `motionLinks: [{id, name, a: {joint, key}, b: {joint, key}, ratio, offset?, suppressed?}]` (b = a * ratio + offset).
import * as THREE from 'three';
import { api } from '../api.js';
import { jointDof, jointMotion, DOF_LABEL } from '../joints.js';

const $ = (s) => document.querySelector(s);
const esc = (s) => String(s ?? '').replace(/[&<>"]/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]));
const M4 = (a) => new THREE.Matrix4().set(...a);
const r3 = (v) => +(+v).toFixed(3);
const usable = (r) => r && (r.status === 'ok' || r.status === 'warning') && r.pre && r.post && r.child && Number.isFinite(r.order);
export const jointOk = (r) => !!r && (r.status === 'ok' || r.status === 'warning');

function clampTo(v, L) {
  if (!L) return v;
  if (L.min != null && v < L.min) v = L.min;
  if (L.max != null && v > L.max) v = L.max;
  return v;
}

// solve the (<= 3) x (<= 3) normal equations A d = b (Gaussian elimination with pivoting)
function solveSmall(A, b) {
  const n = b.length, M = A.map((r, i) => [...r, b[i]]);
  for (let c = 0; c < n; c++) {
    let p = c;
    for (let r = c + 1; r < n; r++) if (Math.abs(M[r][c]) > Math.abs(M[p][c])) p = r;
    if (Math.abs(M[p][c]) < 1e-14) return null;
    [M[c], M[p]] = [M[p], M[c]];
    for (let r = c + 1; r < n; r++) { const f = M[r][c] / M[c][c]; for (let k = c; k <= n; k++) M[r][k] -= f * M[c][k]; }
  }
  const x = new Array(n).fill(0);
  for (let r = n - 1; r >= 0; r--) { let s = M[r][n]; for (let k = r + 1; k < n; k++) s -= M[r][k] * x[k]; x[r] = s / M[r][r]; }
  return x;
}

// Levenberg-Marquardt: minimise |fn(x)|^2 from x0 (numerical Jacobian, per-parameter finite-difference step and
// maximum step per iteration). Starting at the previous solution keeps a drag continuous.
export function lmFit(fn, x0, steps, caps, maxIter = 12) {
  let x = x0.slice(), r = fn(x), c = r.reduce((a, v) => a + v * v, 0), lam = 1e-3;
  const n = x.length;
  for (let it = 0; it < maxIter; it++) {
    const J = x.map((_, k) => { const y = x.slice(); y[k] += steps[k]; const r2 = fn(y); return r2.map((v, i) => (v - r[i]) / steps[k]); });   // J[k][i]
    const A = Array.from({ length: n }, (_, a) => Array.from({ length: n }, (__, b) => J[a].reduce((s, v, i) => s + v * J[b][i], 0)));
    const g = J.map((col) => col.reduce((s, v, i) => s + v * r[i], 0));
    let moved = false;
    for (let tries = 0; tries < 6 && !moved; tries++) {
      const Al = A.map((row, i) => row.map((v, j) => v + (i === j ? lam * (A[i][i] + 1e-9) : 0)));
      const d = solveSmall(Al, g.map((v) => -v));
      if (!d) { lam *= 10; continue; }
      const dd = d.map((v, k) => Math.max(-caps[k], Math.min(caps[k], v)));
      const y = x.map((v, k) => v + dd[k]), r2 = fn(y), c2 = r2.reduce((a, v) => a + v * v, 0);
      if (c2 < c) { x = y; r = r2; c = c2; lam = Math.max(lam / 3, 1e-9); moved = true; if (dd.every((v, k) => Math.abs(v) < steps[k] * 0.05)) return x; } else lam *= 5;
    }
    if (!moved) break;
  }
  return x;
}

export const MotionPart = {
  // ---------------------------------------------------------------- client solver (mirrors cad/assembly/joints.py)
  jointReps() {
    const p = this.payload || {};
    if (this._jrowsFor === p && this._jrowsProj === this.project.joints) return this._jrows;
    const base = (cid) => { const pl = cid && p.placements && p.placements[cid]; return pl ? M4(pl) : new THREE.Matrix4(); };
    const rows = (p.joints || []).filter(usable).sort((a, b) => a.order - b.order).map((r) => {
      const j = (this.project.joints || []).find((x) => x.id === r.id);
      return j ? { r, j, preRel: base(r.parent).invert().multiply(M4(r.pre)), post: M4(r.post) } : null;
    }).filter(Boolean);
    this._jrowsFor = p; this._jrowsProj = this.project.joints; this._jrows = rows;
    this._jbase = base;
    return rows;
  },

  // the active links [{id, a: [jid, key], b: [jid, key], ratio, offset}] (ok in the payload), in dependency order
  jointLinks() {
    const st = Object.fromEntries(((this.payload && this.payload.motionLinks) || []).map((r) => [r.id, r.status]));
    const out = [];
    for (const [k, l] of (this.project.motionLinks || []).entries()) {
      const id = l.id || `ml${k + 1}`;
      if (st[id] !== 'ok' || !l.a || !l.b) continue;
      out.push({ id, a: [l.a.joint, l.a.key], b: [l.b.joint, l.b.key], ratio: this.evalExpr(l.ratio ?? '1'), offset: this.evalExpr(l.offset ?? '0') || 0, name: l.name || id });
    }
    const done = [], pending = out.slice();
    for (let g = 0; g < 1000 && pending.length; g++) {
      const i = pending.findIndex((l) => !pending.some((o) => o !== l && o.b[0] === l.a[0] && o.b[1] === l.a[1]));
      if (i < 0) break;
      done.push(...pending.splice(i, 1));
    }
    return done;
  },

  // joint values after `overrides` {jid: {key: v}}, links and (opts.clamp !== false) limits: {jid: {key: v}}
  jointValuesWith(overrides, opts = {}) {
    const rows = this.jointReps(), vals = {}, clampOn = opts.clamp !== false;
    for (const { r } of rows) vals[r.id] = { ...(r.values || {}) };
    for (const [jid, o] of Object.entries(overrides || {})) if (vals[jid]) for (const [k, v] of Object.entries(o)) if (k in vals[jid]) vals[jid][k] = +v;
    const links = this.jointLinks(), driven = new Set(links.map((l) => `${l.b[0]}|${l.b[1]}`));
    const lim = (jid, k) => { const row = rows.find((x) => x.r.id === jid); return row && row.r.limits && row.r.limits[k]; };
    if (clampOn) for (const jid of Object.keys(vals)) for (const k of Object.keys(vals[jid])) if (!driven.has(`${jid}|${k}`)) vals[jid][k] = clampTo(vals[jid][k], lim(jid, k));
    for (const l of links) {
      if (!vals[l.a[0]] || !vals[l.b[0]]) continue;
      let v = vals[l.a[0]][l.a[1]] * l.ratio + l.offset;
      if (clampOn) v = clampTo(v, lim(l.b[0], l.b[1]));
      vals[l.b[0]][l.b[1]] = v;
    }
    return vals;
  },

  // placements {cid: Matrix4} of every component the joints move, with `overrides` applied (no backend)
  jointSolveClient(overrides, opts = {}) {
    const rows = this.jointReps();
    if (!rows.length) return {};
    const vals = this.jointValuesWith(overrides, opts), place = {};
    const get = (cid) => place[cid] || (cid && this.compMatrixPayload(cid)) || new THREE.Matrix4();
    for (const { r, j, preRel, post } of rows) {
      let M = jointMotion(j, vals[r.id] || {});
      if (r.inv) M = M.invert();
      place[r.child] = get(r.parent).clone().multiply(preRel).multiply(M).multiply(post);
    }
    return place;
  },

  // the placement the payload (not a live drag) carries for a component
  compMatrixPayload(cid) {
    const pl = this.payload && this.payload.placements && this.payload.placements[cid];
    return pl ? M4(pl) : new THREE.Matrix4();
  },

  // limits of a DOF as numbers {min, max, rest} (from the solved report)
  jointLimit(jid, key) { const r = this.jointReport(jid); return (r && r.limits && r.limits[key]) || null; },

  // ---------------------------------------------------------------- showing a pose
  showPose(pl) {
    this._livePlace = pl && Object.keys(pl).length ? pl : null;
    this.applyPlacements();
    this.viewer.renderHighlights();
  },

  // ---------------------------------------------------------------- constrained drag (pointer on a body)
  // which joint parameters a drag of component cid may change: {params: [{jid, key, kind}], groups: [[idx...]]} | {fixed: why} | null
  dragPlan(cid) {
    const rows = this.jointReps();
    const cand = rows.filter((x) => (x.r.moves || []).includes(cid)).sort((a, b) => (a.r.moves || []).length - (b.r.moves || []).length);
    if (!cand.length) return null;
    const links = this.jointLinks();
    const masterOf = (jid, key) => { let cur = [jid, key], n = 0, l; while ((l = links.find((o) => o.b[0] === cur[0] && o.b[1] === cur[1])) && n++ < 20) cur = l.a; return cur; };
    for (const x of cand) {
      const dof = jointDof(x.j);
      if (!dof.length) continue;
      const params = [];
      for (const [key, kind] of dof) {
        const [mj, mk] = masterOf(x.r.id, key);
        if (params.some((p) => p.jid === mj && p.key === mk)) continue;
        const mrow = rows.find((y) => y.r.id === mj);
        const k = mrow ? (jointDof(mrow.j).find((d) => d[0] === mk) || [mk, kind])[1] : kind;
        params.push({ jid: mj, key: mk, kind: k });
      }
      let groups = params.map((_, i) => [i]);
      if (x.j.type === 'planar') groups = [params.map((p, i) => (p.key === 'slide' || p.key === 'slide2' ? i : -1)).filter((i) => i >= 0), params.map((p, i) => (p.key === 'rot' ? i : -1)).filter((i) => i >= 0)].filter((g) => g.length);
      else if (x.j.type === 'ball') groups = [params.map((_, i) => i)];
      return { params, groups, joint: x.r.id };
    }
    return { fixed: `${(this.project.components[cid] && this.project.components[cid].name) || cid} is held rigidly by its joints` };
  },

  _jdrag: null,

  _jointDragOk() {
    return !this.dialog && !this.sketcher.active && !this.compMove && !this.measure && !(this.print && this.print.active) && !this.driveOpen
      && !this.section && !this._jointPlay && !this._jdragBusy && this.hasComponents() && ((this.payload && this.payload.joints) || []).length > 0;
  },

  // viewer pointer events (joints.js jointPointer calls this first): down on a body of a jointed component starts a drag
  jointDragEvent(type, e) {
    if (type === 'down') {
      if (e.button !== 0 || e.altKey || !this._jointDragOk()) return false;
      const hit = this.viewer.pickAt(e);
      if (!hit || !hit.bodyId || !hit.point) return false;
      const cid = this.bodyComp(hit.bodyId);
      if (!cid) return false;
      const plan = this.dragPlan(cid);
      if (!plan) return false;
      this._jdrag = { cid, plan, hit, e0: { x: e.clientX, y: e.clientY }, moving: false, group: null, grab: hit.point.clone(), times: [] };
      return true;
    }
    const d = this._jdrag;
    if (!d) return false;
    if (type === 'drag') {
      if (!d.moving && Math.hypot(e.clientX - d.e0.x, e.clientY - d.e0.y) < 4) return true;
      if (!d.moving) { if (d.plan.fixed) { d.moving = true; return true; } this._jdragBegin(d); }
      if (!d.plan.fixed) this._jdragMove(d, e);
      return true;
    }
    if (type === 'up') {
      this._jdrag = null;
      if (!d.moving) { this.viewer.onPick && this.viewer.onPick(d.hit, e); return true; }
      if (d.plan.fixed) { this.toast(d.plan.fixed + ': edit or suppress a joint to move it', 'err'); return true; }
      this._jdragEnd(d);
      return true;
    }
    return false;
  },

  _jdragBegin(d) {
    d.moving = true;
    const rows = this.jointReps();
    d.u = {};
    for (const { r } of rows) d.u[r.id] = { ...(r.values || {}) };
    const M0 = this.compMatrix(d.cid) || new THREE.Matrix4();
    d.local = d.grab.clone().applyMatrix4(M0.clone().invert());   // the grabbed point in its component's frame
    d.start = JSON.stringify(d.u);
    this._glyph0 = this._glyphSize();
    clearTimeout(this._contactTimer);
    this.viewer.setContactTint && this.viewer.setContactTint(null);
    d.col = this.prefs.dragCollide === false ? null : this._dragCollideSetup(d);
  },

  // ---------------------------------------------------------------- collision stop while dragging
  // local bounding boxes of every visible body by component + the start placements (taken once per drag)
  _dragCollideSetup(d) {
    const V = this.viewer, boxes = [];
    for (const [id, e] of V.bodies || []) {
      if (!e.mesh || !e.mesh.visible || !e.mesh.geometry) continue;
      const g = e.mesh.geometry;
      if (!g.boundingBox) g.computeBoundingBox();
      if (!g.boundingBox || g.boundingBox.isEmpty()) continue;
      boxes.push({ id, cid: this.bodyComp(id) || '', box: g.boundingBox.clone().expandByScalar(-0.02) });
    }
    if (boxes.length < 2) return null;
    const pl0 = this.jointSolveClient(d.u, { clamp: true });
    const mat = (pl, cid) => pl[cid] || (cid ? this.compMatrix(cid) : null) || new THREE.Matrix4();
    for (const b of boxes) b.M0 = mat(pl0, b.cid).clone();
    return { boxes, pl0, mat, safe: null, want: null, block: null, busy: false, again: false, checks: 0, pairs: null };
  },

  // the group's values in d.u-like overrides -> {jid: {key: v}} of only the dragged parameters
  _groupVals(d, ov) {
    const P = d.plan, g = P.groups[d.group == null ? 0 : d.group], o = {};
    for (const pi of g) { const p = P.params[pi]; (o[p.jid] ||= {})[p.key] = clampTo(ov[p.jid][p.key], this.jointLimit(p.jid, p.key)); }
    return o;
  },

  // do the boxes of the components this pose moves overlap a box that stays put?
  _boxesMeet(c, pl) {
    const moving = [], still = [];
    for (const b of c.boxes) {
      const M = c.mat(pl, b.cid);
      if (M.equals(b.M0)) still.push(b); else moving.push(b.box.clone().applyMatrix4(M));
    }
    if (!moving.length || !still.length) return false;
    for (const s of still) { const w = s.wbox || (s.wbox = s.box.clone().applyMatrix4(s.M0)); if (moving.some((m) => m.intersectsBox(w))) return true; }
    return false;
  },

  // is `want` (group values) past the contact the drag was stopped at? (one parameter: the side it was blocked on)
  _pastBlock(c, want) {
    const b = c.block; if (!b) return false;
    const ks = Object.entries(want).flatMap(([jid, o]) => Object.keys(o).map((k) => [jid, k]));
    if (ks.length !== 1) return true;
    const [jid, k] = ks[0], v = want[jid][k], vb = b.vals[jid][k];
    return (v - vb) * b.dir > 0;
  },

  _contactNote(pairs) { return pairs.map((p) => `${p.aName} / ${p.bName}`).join(', '); },

  _contactTint(pairs, hold) {
    const ids = new Set(); for (const p of pairs || []) { ids.add(p.bodyA); ids.add(p.bodyB); }
    this.viewer.setContactTint && this.viewer.setContactTint(ids.size ? [...ids] : null);
    clearTimeout(this._contactTimer);
    if (ids.size && hold) this._contactTimer = setTimeout(() => this.viewer.setContactTint && this.viewer.setContactTint(null), hold);
  },

  // the values to draw for the fitted pose d.u (collision stop applied); starts a path check when the boxes meet
  _dragCollide(d) {
    const c = d.col, want = this._groupVals(d, d.u);
    if (!c.safe) c.safe = this._groupVals(d, JSON.parse(d.start));
    const merged = (gv) => { const ov = {}; for (const [jid, o] of Object.entries(d.u)) ov[jid] = { ...o, ...(gv[jid] || {}) }; return ov; };
    if (c.block && this._pastBlock(c, want)) return merged(c.block.vals);
    const ov = merged(want);
    if (!this._boxesMeet(c, this.jointSolveClient(ov, { clamp: true }))) {
      c.safe = want; c.want = null;
      if (c.block) { c.block = null; this._contactTint(null); }
      return ov;
    }
    c.want = want;
    this._dragCheck(d);
    return c.block ? merged(c.block.vals) : ov;   // shown optimistically until the server answers
  },

  async _dragCheck(d) {
    const c = d.col;
    if (c.busy) { c.again = true; return; }
    c.busy = true;
    try {
      do {
        c.again = false;
        const from = c.safe, to = c.want;
        if (!to || JSON.stringify(from) === JSON.stringify(to)) break;
        let r;
        try { r = await api.post('/api/motion/collide', { project: this.project, spec: { from, to, steps: 12, tolerance: 0.25 } }); } catch (e) { break; }
        c.checks++;
        if (this._jdrag !== d || d.ending) break;
        if (r.hit) {
          const ks = Object.entries(to).flatMap(([jid, o]) => Object.keys(o).map((k) => [jid, k]));
          const dir = ks.length === 1 ? Math.sign(to[ks[0][0]][ks[0][1]] - from[ks[0][0]][ks[0][1]]) || 1 : 0;
          c.block = { vals: r.poses, dir };
          c.safe = r.poses;
          c.pairs = r.pairs;
          this._contactTint(r.pairs);
          this.status('Contact: ' + this._contactNote(r.pairs));
          const want = c.want;
          if (!want || this._pastBlock(c, want)) {
            const ov = {}; for (const [jid, o] of Object.entries(d.u)) ov[jid] = { ...o, ...(r.poses[jid] || {}) };
            d.shown = ov;
            this.showPose(this.jointSolveClient(ov, { clamp: true }));
          }
        } else {
          c.safe = to;
          if (c.block) { c.block = null; this._contactTint(null); }
        }
      } while (c.again);
    } finally { c.busy = false; }
  },

  _jdragMove(d, e) {
    const t0 = performance.now();
    const V = this.viewer, rect = V.canvas.getBoundingClientRect();
    const mx = e.clientX - rect.left, my = e.clientY - rect.top;
    const P = d.plan;
    const place = (ov) => this.jointSolveClient(ov, { clamp: false })[d.cid] || this.compMatrix(d.cid) || new THREE.Matrix4();
    const mk = (group, x) => { const ov = {}; for (const [jid, o] of Object.entries(d.u)) ov[jid] = { ...o }; group.forEach((pi, k) => { const p = P.params[pi]; ov[p.jid][p.key] = x[k]; }); return ov; };
    const resid = (group) => (x) => {
      const w = d.local.clone().applyMatrix4(place(mk(group, x)));
      const s = V.toScreen(w);
      return [s.x - mx, s.y - my];
    };
    const fit = (group) => {
      const x0 = group.map((pi) => d.u[P.params[pi].jid][P.params[pi].key]);
      const steps = group.map((pi) => (P.params[pi].kind === 'rot' ? 0.05 : Math.max(0.002, this._glyph0 * 0.002)));
      const caps = group.map((pi) => (P.params[pi].kind === 'rot' ? 40 : this._glyph0 * 20));
      const x = lmFit(resid(group), x0, steps, caps);
      const rs = resid(group)(x);
      return { x, err: Math.hypot(rs[0], rs[1]) };
    };
    if (d.group == null) {
      // first move: the group of parameters whose motion follows the pointer best (e.g. slide vs turn)
      let best = null;
      P.groups.forEach((g, gi) => { const f = fit(g); if (!best || f.err < best.f.err - 1e-6) best = { gi, f }; });
      d.group = best ? best.gi : 0;
    }
    const g = P.groups[d.group], f = fit(g);
    g.forEach((pi, k) => { d.u[P.params[pi].jid][P.params[pi].key] = f.x[k]; });
    d.shown = d.col ? this._dragCollide(d) : d.u;
    const pl = this.jointSolveClient(d.shown, { clamp: true });
    this.showPose(pl);
    if (d.col && d.col.block) { this.status('Contact: ' + this._contactNote(d.col.pairs || [])); d.times.push(performance.now() - t0); this._jdragTimes = d.times; return; }
    const hitLimit = g.some((pi) => { const p = P.params[pi], L = this.jointLimit(p.jid, p.key); return L && d.u[p.jid][p.key] !== clampTo(d.u[p.jid][p.key], L); });
    this.status(hitLimit ? 'Joint limit reached' : g.map((pi) => { const p = P.params[pi]; return `${DOF_LABEL[p.key] || p.key} ${r3(clampTo(d.u[p.jid][p.key], this.jointLimit(p.jid, p.key)))}${p.kind === 'rot' ? '°' : ' mm'}`; }).join('   '));
    d.times.push(performance.now() - t0);
    this._jdragTimes = d.times;
  },

  async _jdragEnd(d) {
    const P = d.plan;
    let u = d.shown || d.u;
    if (d.col) {
      // the whole path from the drag start to the released value: stop at the first contact on it
      d.ending = true;
      u = d.u;   // the wanted value: the path to it decides (a contact seen during the drag is found again)
      const from = this._groupVals(d, JSON.parse(d.start)), to = this._groupVals(d, u);
      if (JSON.stringify(from) !== JSON.stringify(to)) {
        this._jdragBusy = true;
        let r = null;
        try { r = await api.post('/api/motion/collide', { project: this.project, spec: { from, to, steps: 24, tolerance: 0.25 } }); } catch (e) { r = null; }
        this._jdragBusy = false;
        if (r) d.col.checks++;
        if (r && r.hit) {
          const ov = {}; for (const [jid, o] of Object.entries(u)) ov[jid] = { ...o, ...(r.poses[jid] || {}) };
          u = ov;
          this._contactTint(r.pairs, 1800);
          this.toast('Stopped at contact: ' + this._contactNote(r.pairs));
        } else this._contactTint(null);
      } else if (d.col.block) this._contactTint(d.col.pairs, 1800);
      this._jdragLastCol = { checks: d.col.checks };
    }
    const vals = this.jointValuesWith(u, { clamp: true });
    const g = P.groups[d.group == null ? 0 : d.group];
    const changed = [];
    for (const pi of g) {
      const p = P.params[pi];
      const j = (this.project.joints || []).find((x) => x.id === p.jid);
      const v = clampTo(u[p.jid][p.key], this.jointLimit(p.jid, p.key));
      const old = this.evalExpr((j.value || {})[p.key] ?? '0');
      if (!j || Math.abs(v - old) < 1e-9) continue;
      changed.push([j, p.key, v]);
    }
    if (!changed.length) { this._livePlace = null; this.applyPlacements(); this.viewer.renderHighlights(); this.status(''); return; }
    this.pushUndo();
    for (const [j, key, v] of changed) { j.value = j.value || {}; j.value[key] = String(r3(v)); }
    this._jointVals = vals;
    this.scheduleSave();
    this.status('');
    this.rebuild();   // placements only: every feature comes from the rebuild cache
  },

  // ---------------------------------------------------------------- Move triad on a jointed component
  // the Move triad of a jointed component: the dragged placement is projected onto what the joint allows
  startJointedMove(cid, plan) {
    if (plan.fixed) { this.toast(plan.fixed + ': edit or suppress a joint to move it', 'err'); return false; }
    return true;
  },

  // best placements for the component at the wanted placement T (4 reference points), only along the joint's DOF
  jointFitTo(m, T) {
    const P = m.jplan, all = P.groups.flat();
    const half = Math.max(1, this._glyphSize());
    const ref = [new THREE.Vector3(), new THREE.Vector3(half, 0, 0), new THREE.Vector3(0, half, 0), new THREE.Vector3(0, 0, half)].map((v) => v.add(m.center));
    const want = ref.map((v) => v.clone().applyMatrix4(T));
    const mk = (x) => { const ov = {}; for (const [jid, o] of Object.entries(m.u)) ov[jid] = { ...o }; all.forEach((pi, k) => { const p = P.params[pi]; ov[p.jid][p.key] = x[k]; }); return ov; };
    const place = (x) => this.jointSolveClient(mk(x), { clamp: false })[m.cid] || m.base;
    const resid = (x) => { const M = place(x); const out = []; ref.forEach((v, i) => { const w = v.clone().applyMatrix4(M); out.push(w.x - want[i].x, w.y - want[i].y, w.z - want[i].z); }); return out; };
    const x0 = all.map((pi) => m.u[P.params[pi].jid][P.params[pi].key]);
    const steps = all.map((pi) => (P.params[pi].kind === 'rot' ? 0.05 : Math.max(0.002, half * 0.01)));
    const caps = all.map((pi) => (P.params[pi].kind === 'rot' ? 60 : half * 40));
    const x = lmFit(resid, x0, steps, caps);
    all.forEach((pi, k) => { m.u[P.params[pi].jid][P.params[pi].key] = x[k]; });
    return this.jointSolveClient(m.u, { clamp: true });
  },

  // commit the jointed Move: write the joint values (one undo step)
  commitJointedMove(m) {
    const P = m.jplan, changed = [];
    for (const pi of P.groups.flat()) {
      const p = P.params[pi], j = (this.project.joints || []).find((x) => x.id === p.jid);
      const v = clampTo(m.u[p.jid][p.key], this.jointLimit(p.jid, p.key));
      if (j && Math.abs(v - this.evalExpr((j.value || {})[p.key] ?? '0')) > 1e-9) changed.push([j, p.key, v]);
    }
    this.endComponentMove(false);
    if (!changed.length) return;
    this.pushUndo();
    for (const [j, key, v] of changed) { j.value = j.value || {}; j.value[key] = String(r3(v)); }
    this.scheduleSave();
    this.rebuild();
    this.toast('Joint position captured', 'ok');
  },

  // ---------------------------------------------------------------- Drive Joints panel
  // joints that can be driven: free DOF, not driven by a link
  driveRows() {
    const out = [];
    const linked = (r, k) => r && r.linked && r.linked[k];
    for (const r of (this.payload && this.payload.joints) || []) {
      if (!jointOk(r) || !r.child) continue;
      const j = (this.project.joints || []).find((x) => x.id === r.id);
      if (!j) continue;
      const dof = jointDof(j).map(([k, kind]) => ({ key: k, kind, linked: linked(r, k), limit: this.jointLimit(r.id, k) }));
      if (dof.length) out.push({ r, j, dof });
    }
    return out;
  },

  openDriveJoints(preset) {
    if (!this.hasComponents() || !(this.payload.joints || []).length) { this.toast('Drive Joints needs joints: add a joint between components first', 'err'); return; }
    this.closeDriveJoints(false);
    if (this.dialog) this.closeDialog(false);
    if (this.compMove) this.endComponentMove(true);
    this.driveOpen = { vals: {}, collide: false, anim: null, sel: new Set(preset ? [preset] : []), contact: null };
    for (const row of this.driveRows()) for (const d of row.dof) { (this.driveOpen.vals[row.r.id] ||= {})[d.key] = (row.r.values || {})[d.key] ?? 0; }
    this.renderDrivePanel();
    this.refreshToolbar();
  },

  closeDriveJoints(commit) {
    const d = this.driveOpen; if (!d) return;
    this.stopDriveAnimation();
    this.driveOpen = null;
    const el = $('#drive-panel'); if (el) el.remove();
    this.viewer.setContactTint && this.viewer.setContactTint(null);
    if (commit) {
      const changed = [];
      for (const [jid, o] of Object.entries(d.vals)) {
        const j = (this.project.joints || []).find((x) => x.id === jid); if (!j) continue;
        for (const [k, v] of Object.entries(o)) {
          const rep = this.jointReport(jid);
          if (rep && rep.linked && rep.linked[k]) continue;
          if (Math.abs(v - this.evalExpr((j.value || {})[k] ?? '0')) > 1e-9) changed.push([j, k, v]);
        }
      }
      if (changed.length) {
        this.pushUndo();
        for (const [j, k, v] of changed) { j.value = j.value || {}; j.value[k] = String(r3(v)); }
        this.scheduleSave();
        this.rebuild();
        this.toast('Joint positions applied', 'ok');
        this.refreshToolbar();
        return;
      }
    }
    this._livePlace = null; this.applyPlacements(); this.viewer.renderHighlights();
    this.refreshToolbar();
  },

  _driveOverrides() {
    const d = this.driveOpen, out = {};
    for (const [jid, o] of Object.entries(d.vals)) out[jid] = { ...o };
    return out;
  },

  driveShow(vals) {
    const pl = this.jointSolveClient(vals || this._driveOverrides(), { clamp: true });
    this.showPose(pl);
    this._driveSyncInputs();
  },

  _driveSyncInputs() {
    const d = this.driveOpen, el = $('#drive-panel'); if (!d || !el) return;
    const vals = this.jointValuesWith(d.vals, { clamp: true });   // links / limits applied: what is drawn
    el.querySelectorAll('[data-dj]').forEach((row) => {
      const v = (vals[row.dataset.dj] || {})[row.dataset.dk];
      if (v == null) return;
      const sl = row.querySelector('input[type=range]'), nb = row.querySelector('input[type=text]');
      if (sl && document.activeElement !== sl) sl.value = v;
      if (nb && document.activeElement !== nb) nb.value = String(r3(v));
    });
  },

  renderDrivePanel() {
    const d = this.driveOpen; if (!d) return;
    let el = $('#drive-panel');
    if (!el) { el = document.createElement('div'); el.id = 'drive-panel'; document.body.appendChild(el); }
    const rows = this.driveRows();
    const sel = d.sel;
    const rowHtml = rows.map(({ r, j, dof }) => `<div class="dj" data-j="${esc(r.id)}"><div class="dj-h"><label><input type="checkbox" data-pick="${esc(r.id)}" ${sel.size === 0 || sel.has(r.id) ? 'checked' : ''}> <b>${esc(r.name || r.id)}</b></label><span class="muted">${esc(j.type)}</span></div>${dof.map((x) => {
      const L = x.limit || {};
      const lo = L.min != null ? L.min : (x.kind === 'rot' ? -180 : -(this._glyphSize() * 4));
      const hi = L.max != null ? L.max : (x.kind === 'rot' ? 180 : this._glyphSize() * 4);
      const v = (d.vals[r.id] || {})[x.key] ?? 0;
      return `<div class="djr" data-dj="${esc(r.id)}" data-dk="${esc(x.key)}"><span class="muted lab">${esc(DOF_LABEL[x.key] || x.key)}</span><input type="range" min="${lo}" max="${hi}" step="${x.kind === 'rot' ? 0.5 : 0.1}" value="${v}" ${x.linked ? 'disabled' : ''}><input type="text" value="${r3(v)}" ${x.linked ? 'disabled' : ''}><span class="muted unit">${x.kind === 'rot' ? '°' : 'mm'}</span>${x.linked ? `<span class="muted" title="driven by a motion link">linked</span>` : `<button class="btn mini" data-rest title="back to the rest value">rest</button>`}</div>`;
    }).join('')}</div>`).join('');
    el.innerHTML = `<div class="dp-head"><b>Drive Joints</b><button class="btn mini" data-close title="Close and keep the positions in the file">Apply</button><button class="btn mini" data-cancel>Cancel</button></div>
      <div class="dp-body">${rowHtml || '<div class="muted">No joint has a free motion.</div>'}</div>
      <div class="dp-foot"><label><input type="checkbox" data-collide ${d.collide ? 'checked' : ''}> Collision stop</label>
      <button class="btn" data-anim="to" title="Move the picked joints from where they are to the values above">Animate to values</button>
      <button class="btn" data-anim="loop" title="Move each picked motion from its minimum to its maximum and back">Min to max</button>
      <button class="btn" data-stop style="display:none">Stop</button></div>
      <div class="dp-note muted" id="drive-note">${d.contact ? esc(d.contact) : 'Drag a slider or type a value; the parts follow.'}</div>`;
    el.querySelector('[data-close]').onclick = () => this.closeDriveJoints(true);
    el.querySelector('[data-cancel]').onclick = () => this.closeDriveJoints(false);
    el.querySelector('[data-collide]').onchange = (e) => { d.collide = e.target.checked; };
    el.querySelectorAll('[data-pick]').forEach((c) => { c.onchange = () => { const picked = [...el.querySelectorAll('[data-pick]')].filter((x) => x.checked).map((x) => x.dataset.pick); d.sel = new Set(picked.length === rows.length ? [] : picked); }; });
    el.querySelectorAll('.djr').forEach((row) => {
      const jid = row.dataset.dj, key = row.dataset.dk;
      const sl = row.querySelector('input[type=range]'), nb = row.querySelector('input[type=text]');
      const set = (v) => { if (!Number.isFinite(v)) return; (d.vals[jid] ||= {})[key] = v; d.contact = null; this._driveNote(''); this.viewer.setContactTint && this.viewer.setContactTint(null); this.driveShow(); };
      if (sl) sl.oninput = () => { set(+sl.value); };
      if (nb) { nb.onkeydown = (e) => { e.stopPropagation(); if (e.key === 'Enter') set(this.evalExpr(nb.value)); }; nb.onchange = () => set(this.evalExpr(nb.value)); }
      const rest = row.querySelector('[data-rest]');
      if (rest) rest.onclick = () => { const L = this.jointLimit(jid, key); set(L && L.rest != null ? L.rest : 0); };
    });
    el.querySelectorAll('[data-anim]').forEach((b) => { b.onclick = () => this.driveAnimate(b.dataset.anim); });
    el.querySelector('[data-stop]').onclick = () => this.stopDriveAnimation();
  },

  _driveNote(t) { const n = $('#drive-note'); if (n) n.textContent = t; },

  stopDriveAnimation() {
    const d = this.driveOpen; if (!d || !d.anim) return;
    d.anim.stop = true; cancelAnimationFrame(d.anim.f); d.anim = null;
    const el = $('#drive-panel'); if (el) { el.querySelectorAll('[data-anim]').forEach((b) => { b.style.display = ''; }); el.querySelector('[data-stop]').style.display = 'none'; }
  },

  // legs: [{from, to}] of {jid: {key: v}}; picked = the joints ticked (none ticked = all)
  _driveLegs(mode) {
    const d = this.driveOpen, rows = this.driveRows();
    const picked = rows.filter((x) => d.sel.size === 0 || d.sel.has(x.r.id));
    const cur = this._driveOverrides();
    const pick = (src) => { const o = {}; for (const { r, dof } of picked) for (const x of dof) if (!x.linked) (o[r.id] ||= {})[x.key] = src(r, x); return o; };
    if (mode === 'to') {
      const from = pick((r, x) => (r.values || {})[x.key] ?? 0), to = pick((r, x) => cur[r.id][x.key]);
      return [{ from, to }];
    }
    const lo = pick((r, x) => (x.limit && x.limit.min != null ? x.limit.min : (x.kind === 'rot' ? 0 : 0)));
    const hi = pick((r, x) => (x.limit && x.limit.max != null ? x.limit.max : (x.kind === 'rot' ? 90 : this._glyphSize() * 3)));
    return [{ from: pick((r, x) => (r.values || {})[x.key] ?? 0), to: hi }, { from: hi, to: lo }, { from: lo, to: pick((r, x) => (r.values || {})[x.key] ?? 0) }];
  },

  async driveAnimate(mode) {
    const d = this.driveOpen; if (!d || d.anim) return;
    const legs = this._driveLegs(mode);
    if (!legs.length || !Object.keys(legs[0].to).length) { this.toast('Pick a joint with a free motion', 'err'); return; }
    const el = $('#drive-panel');
    el.querySelectorAll('[data-anim]').forEach((b) => { b.style.display = 'none'; }); el.querySelector('[data-stop]').style.display = '';
    const anim = d.anim = { stop: false, f: 0 };
    d.contact = null; this._driveNote('');
    this.viewer.setContactTint && this.viewer.setContactTint(null);
    const finish = (stopAt) => { if (d.anim === anim) { d.anim = null; el.querySelectorAll('[data-anim]').forEach((b) => { b.style.display = ''; }); const st = el.querySelector('[data-stop]'); if (st) st.style.display = 'none'; } if (stopAt) { d.vals = stopAt; this._driveSyncInputs(); } };
    for (const leg of legs) {
      let tStop = 1, stopInfo = null;
      if (d.collide) {
        this._driveNote('Checking the path for contact…');
        const t0 = performance.now();
        let r;
        try { r = await api.post('/api/motion/collide', { project: this.project, spec: { from: leg.from, to: leg.to, steps: 24, tolerance: 0.25 } }); } catch (e) { this.toast('Collision check failed: ' + e.message, 'err'); finish(); return; }
        if (anim.stop) { finish(); return; }
        d.lastCollide = { ms: performance.now() - t0, stats: r.stats };
        if (r.hit) { tStop = r.t; stopInfo = r; }
        this._driveNote(r.hit ? `Contact: ${r.pairs.map((p) => `${p.aName} / ${p.bName}`).join(', ')}` : 'No contact on this path');
      }
      const dur = 1400, t0 = performance.now();
      await new Promise((resolve) => {
        const step = () => {
          if (anim.stop) { resolve(); return; }
          const u = Math.min(1, (performance.now() - t0) / dur) * tStop;
          const ov = {};
          for (const [jid, o] of Object.entries(leg.to)) { ov[jid] = {}; for (const [k, v] of Object.entries(o)) ov[jid][k] = ((leg.from[jid] || {})[k] ?? v) + (v - ((leg.from[jid] || {})[k] ?? v)) * u; }
          this.driveShow(ov); d.vals = { ...d.vals, ...Object.fromEntries(Object.entries(ov).map(([jid, o]) => [jid, { ...(d.vals[jid] || {}), ...o }])) };
          if ((performance.now() - t0) / dur < 1) anim.f = requestAnimationFrame(step); else resolve();
        };
        anim.f = requestAnimationFrame(step);
      });
      if (anim.stop) { finish(); return; }
      if (stopInfo) {
        d.contact = `Stopped at first contact: ${stopInfo.pairs.map((p) => `${p.aName} / ${p.bName}`).join(', ')}`;
        d.lastStop = stopInfo;
        this.driveShow(stopInfo.poses);
        d.vals = { ...d.vals, ...Object.fromEntries(Object.entries(stopInfo.poses).map(([jid, o]) => [jid, { ...(d.vals[jid] || {}), ...o }])) };
        this._driveSyncInputs();
        this._driveNote(d.contact);
        const ids = new Set(); for (const p of stopInfo.pairs) { ids.add(p.bodyA); ids.add(p.bodyB); }
        this.viewer.setContactTint && this.viewer.setContactTint([...ids]);
        finish();
        return;
      }
    }
    finish();
  },

  // ---------------------------------------------------------------- Motion Links (project.motionLinks)
  openMotionLink(item = null) {
    if (!this.hasComponents() || (this.project.joints || []).filter((j) => jointDof(j).length).length < 2) { this.toast('A motion link needs two joints with a free motion', 'err'); return; }
    this.openAssemblyDialog('motion_link', item);
  },

  _links() { return (this.project.motionLinks = this.project.motionLinks || []); },

  motionLinkRows(node) {
    const rows = [];
    const p = this.payload || {};
    const jn = (id) => { const j = (this.project.joints || []).find((x) => x.id === id); return j ? (j.name || j.id) : id || '?'; };
    for (const [k, l] of (this.project.motionLinks || []).entries()) {
      const id = l.id || `ml${k + 1}`;
      const r = (p.motionLinks || []).find((x) => x.id === id);
      const bad = r && r.status === 'error' ? `<span class="tbadge err" title="${esc(r.message || 'Error')}">!</span>` : '';
      const d = node(`<span class="tw"></span><span class="ticon jnt">&#8646;</span><span class="name">${esc(l.name || id)} <span class="muted">Motion link: ${esc(jn(l.a && l.a.joint))} ${esc((l.a && l.a.key) || '')} &times; ${esc(String(l.ratio ?? 1))} &rarr; ${esc(jn(l.b && l.b.joint))} ${esc((l.b && l.b.key) || '')}</span></span>${bad}`, 'tjoint' + (l.suppressed ? ' tdim' : ''));
      d.dataset.link = id;
      if (r && r.message) d.title = r.message;
      d.ondblclick = () => this.openMotionLink(l);
      d.oncontextmenu = (e) => { e.preventDefault(); e.stopPropagation(); this.popMenu([
        ['Edit Motion Link', () => this.openMotionLink(l)],
        [l.suppressed ? 'Unsuppress' : 'Suppress', () => this._jointEdit(() => { if (l.suppressed) delete l.suppressed; else l.suppressed = true; })],
        null,
        ['Delete Motion Link', () => this._jointEdit(() => { this.project.motionLinks = this.project.motionLinks.filter((x) => x !== l); if (!this.project.motionLinks.length) delete this.project.motionLinks; })],
      ], e.clientX, e.clientY); };
      rows.push(d);
    }
    return rows;
  },

  // ---------------------------------------------------------------- Interference (components)
  async runComponentInterference() {
    if (this._interf) { this.clearInterference(); this.toast('Interference markers cleared'); return; }
    this.status('Checking interference…');
    let r;
    try { r = await api.post('/api/interference', { project: this.project }); } catch (e) { this.status(''); this.toast('Interference failed: ' + e.message, 'err'); return; }
    this.status('');
    if (!r.pairs.length) { this.toast(`No interference between ${Object.keys(this.project.components || {}).length} components`, 'ok'); return; }
    this._interf = r.pairs;
    this.updateMarkers();
    const body = document.createElement('div');
    body.innerHTML = `<table class="grid interf"><thead><tr><th>Component</th><th>Component</th><th>Overlap</th></tr></thead><tbody>${r.pairs.map((p, i) => `<tr data-i="${i}" style="cursor:pointer"><td>${esc(p.aName)}</td><td>${esc(p.bName)}</td><td>${p.volume < 0 ? 'error' : (+p.volume).toFixed(3) + ' mm³'}</td></tr>`).join('')}</tbody></table><div class="dlg-note" style="margin-top:6px">Click a row to see where the two parts overlap (red). Close and run the command again to clear.</div>`;
    const show = (i) => {
      body.querySelectorAll('tr[data-i]').forEach((tr) => tr.classList.toggle('sel', +tr.dataset.i === i));
      const p = r.pairs[i];
      this.viewer.setOverlapMeshes && this.viewer.setOverlapMeshes(p.meshes || []);
      this._interfShown = p.id;
      this.viewer.setSelection((p.bodies || []).flatMap((b) => [{ kind: 'body', bodyId: b.a }, { kind: 'body', bodyId: b.b }]));
    };
    body.querySelectorAll('tr[data-i]').forEach((tr) => { tr.onclick = () => show(+tr.dataset.i); });
    this.modal('Interference', body, [['Close', () => true, 'primary']]);
    show(0);
    this.refreshToolbar();
  },

  clearInterference() {
    this._interf = null; this._interfShown = null;
    this.updateMarkers();
    this.viewer.setSelection([]);
    this.viewer.setOverlapMeshes && this.viewer.setOverlapMeshes([]);
    this.refreshToolbar();
  },
};
