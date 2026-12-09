// Sketcher part: heads-up dimension boxes while drawing (Stage 4B). Mixed onto Sketcher.prototype by sketcher.js.
// While a creation tool has a first point, value boxes sit next to the rubber band (line: length + angle, rect: width +
// height, circle: diameter, ...). Typing a digit / '-' / '(' / a letter focuses the first box, Tab / Shift+Tab / ','
// move between boxes, a valid typed value LOCKS that value (the rubber band only follows the cursor in the remaining
// freedom), Enter places the point, Esc clears the typing first and then cancels. Locked values become dimension
// constraints with the exact text typed (expressions and parameter names stay text).
import * as THREE from 'three';
import { to3 } from '../viewer.js';
import { fmt, sub2, C } from './shared.js';

const D2R = Math.PI / 180;
const dot = (a, b) => a[0] * b[0] + a[1] * b[1];
const rot = (d, a) => [d[0] * Math.cos(a) - d[1] * Math.sin(a), d[0] * Math.sin(a) + d[1] * Math.cos(a)];
const add = (a, b, k = 1) => [a[0] + b[0] * k, a[1] + b[1] * k];
const mid = (a, b) => [(a[0] + b[0]) / 2, (a[1] + b[1]) / 2];
const unit = (d, dflt = [1, 0]) => { const l = Math.hypot(d[0], d[1]); return l > 1e-12 ? [d[0] / l, d[1] / l] : dflt; };
const perp = (d) => [-d[1], d[0]];
const angDeg = (a, b) => Math.abs(Math.atan2(a[0] * b[1] - a[1] * b[0], dot(a, b))) / D2R;
const ccwDeg = (a, b) => { const x = Math.atan2(a[0] * b[1] - a[1] * b[0], dot(a, b)) / D2R; return x <= 1e-9 ? x + 360 : x; };
const show = (v) => String(Math.round(v * 100) / 100);
const LOCK_SVG = '<svg class="lk" viewBox="0 0 10 12" width="9" height="11"><rect x="1" y="5" width="8" height="6" rx="1" fill="currentColor"/>' +
  '<path d="M3 5V3.5a2 2 0 0 1 4 0V5" fill="none" stroke="currentColor" stroke-width="1.4"/></svg>';

// box kinds: [prefix, suffix, title]
const FIELD = {
  len: ['', '', 'Length'], ang: ['∠', '°', 'Angle'], w: ['↔', '', 'Width'], h: ['↕', '', 'Height'], dia: ['⌀', '', 'Diameter'],
  rad: ['R', '', 'Radius'], sweep: ['∠', '°', 'Sweep angle'], wid: ['↕', '', 'Width'], maj: ['a', '', 'Major radius'], min: ['b', '', 'Minor radius'],
};

export class HudPart {
  // boxes for the current tool and number of placed points ('!' = display only)
  _hudSpec() {
    const t = this.tool, n = this.ts ? this.ts.pts.length : 0;
    const S = {
      line: n >= 1 && ['len', 'ang'], rect: n === 1 && ['w', 'h'], rect_center: n === 1 && ['w', 'h'],
      rect3: n === 1 ? ['len', 'ang'] : n === 2 && ['h'],
      circle: n === 1 && ['dia'], circle2: n === 1 && ['dia'], circle3: n === 2 && ['dia!'], arc: n === 2 && ['rad!'],
      arc_center: n === 1 ? ['rad'] : n === 2 && ['sweep'], slot: n === 1 ? ['len'] : n === 2 && ['wid'],
      polygon: n === 1 && ['dia'], ellipse: n === 1 ? ['maj'] : n === 2 && ['min'],
    };
    return S[t] || null;
  }
  _hudSig() { return this.tool + ':' + (this.ts ? this.ts.pts.length : 0); }

  // the line a chained line's angle is measured from (the previous line of the chain), else null (= sketch X axis)
  _hudRefLine() {
    const ts = this.ts;
    if (this.tool !== 'line' || !ts || !ts.prevLine || !ts.lastPid || ts.pts.length < 2) return null;
    const e = this.E(ts.prevLine);
    return e && e.type === 'line' && e.p2 === ts.lastPid ? e.id : null;
  }
  _hudRefDir() {
    const id = this._hudRefLine();
    if (!id) return [1, 0];
    const e = this.E(id);
    return unit(sub2(this.P(e.p1), this.P(e.p2)));
  }

  // current values and box anchors from the placed points and the (locked) cursor c
  _hudGeom(c) {
    const t = this.tool, p = this.ts.pts.map((q) => [q.u, q.v]), n = p.length, A = p[n - 1], g = {};
    if (t === 'line' || (t === 'rect3' && n === 1)) {
      const d = sub2(c, A), L = Math.hypot(d[0], d[1]), u = unit(d), r = this._hudRefDir();
      const R = this.viewer.pixelSize() * 54, b = unit(add(r, u), perp(r));
      g.len = { val: L, at: mid(A, c), nd: perp(u) };
      g.ang = { val: L > 1e-9 ? angDeg(r, u) : 0, at: add(A, b, R), nd: b, px: 30 };
      if (L > 1e-9) g.arc = { c: A, r: R, from: r, to: u, ref: this._hudRefLine() ? null : r };
    } else if (t === 'rect' || t === 'rect_center') {
      const a = p[0]; let u0, u1, v0, v1;
      if (t === 'rect_center') { const du = Math.abs(c[0] - a[0]), dv = Math.abs(c[1] - a[1]); u0 = a[0] - du; u1 = a[0] + du; v0 = a[1] - dv; v1 = a[1] + dv; }
      else { u0 = Math.min(a[0], c[0]); u1 = Math.max(a[0], c[0]); v0 = Math.min(a[1], c[1]); v1 = Math.max(a[1], c[1]); }
      g.w = { val: u1 - u0, at: [(u0 + u1) / 2, v0], nd: [0, -1] };
      g.h = { val: v1 - v0, at: [u1, (v0 + v1) / 2], nd: [1, 0], px: 44 };
    } else if ((t === 'rect3' || t === 'slot' || t === 'ellipse') && n === 2) {
      const d = unit(sub2(p[1], p[0])), nr = perp(d), h = dot(sub2(c, p[0]), nr);
      if (t === 'rect3') g.h = { val: Math.abs(h), at: add(p[1], nr, h / 2), nd: d, px: 44 };
      else if (t === 'slot') g.wid = { val: 2 * Math.abs(h), at: add(p[1], d, Math.abs(h)), nd: d, px: 44 };
      else g.min = { val: Math.abs(h), at: add(p[0], nr, h / 2), nd: d, px: 34 };
    } else if (n === 1 && ['circle', 'circle2', 'polygon', 'arc_center', 'slot', 'ellipse'].includes(t)) {
      const d = sub2(c, A), L = Math.hypot(d[0], d[1]);
      const [key, val] = { circle: ['dia', 2 * L], polygon: ['dia', 2 * L], circle2: ['dia', L], arc_center: ['rad', L], slot: ['len', L], ellipse: ['maj', L] }[t];
      g[key] = { val, at: mid(A, c), nd: perp(unit(d)) };
    } else if ((t === 'circle3' || t === 'arc') && n === 2) {
      const ctr = this._circleFrom3({ u: p[0][0], v: p[0][1] }, { u: p[1][0], v: p[1][1] }, { u: c[0], v: c[1] });
      if (ctr) {
        const r = Math.hypot(c[0] - ctr[0], c[1] - ctr[1]);
        g[t === 'arc' ? 'rad' : 'dia'] = { val: t === 'arc' ? r : 2 * r, at: ctr, nd: null };
      }
    } else if (t === 'arc_center' && n === 2) {
      const C = p[0], r = Math.hypot(p[1][0] - C[0], p[1][1] - C[1]), s = unit(sub2(p[1], C)), e = unit(sub2(c, C), s);
      const sw = ccwDeg(s, e), m = rot(s, sw / 2 * D2R);
      g.sweep = { val: sw, at: add(C, m, r * 0.55), nd: null };
    }
    return g;
  }

  // ------------------------------------------------------------- locks
  _hudLocks() {
    const h = this.hud;
    if (!h || !this.ts || h.sig !== this._hudSig()) return null;
    const L = {}; let any = false;
    for (const f of h.fields) if (!f.ro && Number.isFinite(f.lock)) { L[f.key] = f.lock; any = true; }
    return any ? L : null;
  }

  // the snap result s moved so that every locked value holds (snaps that no longer hold are dropped)
  _hudApply(s) {
    const L = this._hudLocks();
    if (!L || !s) return s;
    const t = this.tool, p = this.ts.pts.map((q) => [q.u, q.v]), n = p.length, c = [s.u, s.v], A = p[n - 1];
    const has = (k) => Number.isFinite(L[k]);
    let o = null;
    if (t === 'line' || (t === 'rect3' && n === 1)) {
      const r = this._hudRefDir();
      let d = unit(sub2(c, A), r);
      if (has('ang')) { const c1 = rot(r, L.ang * D2R), c2 = rot(r, -L.ang * D2R); d = dot(c1, d) >= dot(c2, d) ? c1 : c2; }
      const len = has('len') ? L.len : Math.max(dot(sub2(c, A), d), this.viewer.pixelSize() * 4);
      o = add(A, d, len);
    } else if (t === 'rect' || t === 'rect_center') {
      const a = p[0], k = t === 'rect_center' ? 0.5 : 1; o = [...c];
      if (has('w')) o[0] = a[0] + (c[0] < a[0] ? -1 : 1) * L.w * k;
      if (has('h')) o[1] = a[1] + (c[1] < a[1] ? -1 : 1) * L.h * k;
    } else if ((t === 'rect3' || t === 'slot' || t === 'ellipse') && n === 2) {
      const v = t === 'rect3' ? L.h : t === 'slot' ? L.wid / 2 : L.min;
      if (Number.isFinite(v)) {
        const nr = perp(unit(sub2(p[1], p[0]))), h = dot(sub2(c, p[0]), nr);
        o = add(c, nr, (h < 0 ? -1 : 1) * v - h);
      }
    } else if (n === 1) {
      const r = { circle: L.dia / 2, polygon: L.dia / 2, circle2: L.dia, arc_center: L.rad, slot: L.len, ellipse: L.maj }[t];
      if (Number.isFinite(r)) o = add(A, unit(sub2(c, A)), r);
    } else if (t === 'arc_center' && n === 2 && has('sweep')) {
      const C = p[0], r = Math.hypot(p[1][0] - C[0], p[1][1] - C[1]);
      o = add(C, rot(unit(sub2(p[1], C)), L.sweep * D2R), r);
    }
    if (!o || Math.hypot(o[0] - c[0], o[1] - c[1]) < 1e-9) return s;
    return { u: o[0], v: o[1], hv: has('ang') ? null : s.hv, glyph: '', locked: true };
  }

  _hudParse(key, text) {
    if (!text) return null;
    const v = this.app.evalExpr(text);
    if (!Number.isFinite(v)) return NaN;
    if (key === 'ang') return Math.abs(v) <= 360 ? v : NaN;
    if (key === 'sweep') return v > 0 && v <= 360 ? v : NaN;
    return v > 1e-9 ? v : NaN;
  }

  _hudSetText(f, text) {
    f.text = String(text).trim();
    f.lock = this._hudParse(f.key, f.text);
    f.el.classList.toggle('locked', Number.isFinite(f.lock));
    f.el.classList.toggle('bad', !!f.text && !Number.isFinite(f.lock));
  }

  _hudReapply() {
    const ts = this.ts; if (!ts) return;
    const raw = ts.raw || ts.cursor; if (!raw) return;
    ts.cursor = this._hudApply(raw);
    this.renderPreview();
  }

  // ------------------------------------------------------------- DOM
  _hudRoot() {
    let root = document.getElementById('sk-hud');
    if (!root) { root = document.createElement('div'); root.id = 'sk-hud'; this.viewer.labels.appendChild(root); }
    return root;
  }

  _hudBuild(sig, keys) {
    this._hudHide();
    const root = this._hudRoot();
    root.style.display = '';
    const fields = keys.map((k0) => {
      const ro = k0.endsWith('!'), key = ro ? k0.slice(0, -1) : k0;
      const [pre, suf, title] = FIELD[key];
      const el = document.createElement('div');
      el.className = 'sk-hud-box' + (ro ? ' ro' : '');
      el.dataset.key = key;
      el.title = ro ? title : `${title}: type a value or expression (Tab: next box, Enter: place, Esc: clear)`;
      if (pre) { const sp = document.createElement('span'); sp.className = 'pre'; sp.textContent = pre; el.appendChild(sp); }
      const inp = document.createElement('input');
      inp.spellcheck = false; inp.autocomplete = 'off'; inp.readOnly = ro; inp.dataset.key = key;
      if (ro) inp.tabIndex = -1;
      el.appendChild(inp);
      if (suf) { const sp = document.createElement('span'); sp.className = 'suf'; sp.textContent = suf; el.appendChild(sp); }
      const lk = document.createElement('span'); lk.className = 'lock'; lk.innerHTML = LOCK_SVG; el.appendChild(lk);
      el.addEventListener('pointerdown', (ev) => ev.stopPropagation());
      el.addEventListener('wheel', (ev) => ev.stopPropagation(), { passive: true });
      root.appendChild(el);
      const f = { key, ro, el, inp, text: '', lock: null, val: 0, at: null, nd: null, px: 26 };
      if (!ro) this._hudWire(f);
      return f;
    });
    this.hud = { sig, fields };
  }

  _hudWire(f) {
    const inp = f.inp;
    inp.addEventListener('input', () => this._hudInput(f));
    inp.addEventListener('keydown', (ev) => {
      ev.stopPropagation();
      if (ev.key === 'Tab') { ev.preventDefault(); this._hudFocus(this._hudNext(f, ev.shiftKey ? -1 : 1)); }
      else if (ev.key === 'Enter') { ev.preventDefault(); this._hudEnter(); }
      else if (ev.key === 'Escape') { ev.preventDefault(); this._hudEscape(); }
    });
  }

  _hudSize(f) { f.inp.style.width = (Math.max(3, f.inp.value.length) + 1) + 'ch'; }

  _hudTypable() { return this.hud ? this.hud.fields.filter((f) => !f.ro) : []; }
  _hudNext(f, step) { const list = this._hudTypable(); const i = list.indexOf(f); return list[(i + step + list.length) % list.length]; }

  _hudFocus(f, initial) {
    if (!f) return;
    const inp = f.inp;
    inp.focus();
    if (initial !== undefined) {
      inp.value = initial; this._hudSetText(f, initial);
      inp.setSelectionRange(inp.value.length, inp.value.length);
      this._hudReapply();
    } else inp.select();
  }

  // a ',' moves on to the next box (keeps the old "w,h" typing for rectangles)
  _hudInput(f) {
    const v = f.inp.value;
    if (v.includes(',')) {
      const parts = v.split(','), list = this._hudTypable();
      let i = list.indexOf(f), last = f;
      f.inp.value = parts[0]; this._hudSetText(f, parts[0]);
      for (const part of parts.slice(1)) {
        const g = list[++i]; if (!g) break;
        g.inp.value = part; this._hudSetText(g, part); last = g;
      }
      if (last !== f) { last.inp.focus(); last.inp.setSelectionRange(last.inp.value.length, last.inp.value.length); }
    } else this._hudSetText(f, v);
    this._hudSize(f);
    this._hudReapply();
  }

  _hudBlur() {
    const ae = document.activeElement;
    if (ae && ae.closest && ae.closest('#sk-hud')) ae.blur();
  }

  // Enter: place the point with every locked value (untyped boxes follow the cursor)
  _hudEnter() {
    const ts = this.ts; if (!ts || !this.tool) return;
    const raw = ts.raw || ts.cursor;
    if (!raw) return;
    const s = this._hudApply(raw);
    this._hudBlur();
    this._placePoint(s);
    if (this.ts && this.tool) { this.ts.cursor = raw; this.renderPreview(); }
  }

  _hudEscape() {
    if (this._hudClear()) { this._hudBlur(); return; }
    this._hudBlur();
    this.onKey({ key: 'Escape', preventDefault() {} });
    this.app.refreshToolbar();
  }

  // clear the typed values of the current boxes; true when there was something to clear
  _hudClear() {
    const h = this.hud;
    if (!h || !h.fields.some((f) => f.text)) return false;
    for (const f of h.fields) { if (f.ro) continue; this._hudSetText(f, ''); f.inp.value = show(f.val); }
    this._hudReapply();
    return true;
  }

  // typing while drawing: a digit / '-' / '(' / '.' / a letter (parameter name) focuses the first box
  _hudKey(e) {
    if (e.ctrlKey || e.metaKey || e.altKey || !e.key || e.key.length !== 1 || !/[0-9.\-(A-Za-z_]/.test(e.key)) return false;
    const h = this.hud;
    if (!h || h.sig !== this._hudSig()) return false;
    const f = h.fields.find((x) => !x.ro);
    if (!f) return false;
    if (e.preventDefault) e.preventDefault();
    this._hudFocus(f, e.key);
    return true;
  }

  // called at the top of renderPreview: builds / refreshes the boxes for the current tool stage
  _hudUpdate() {
    const ts = this.ts;
    const spec = this.active && this.tool && ts && ts.pts && ts.pts.length ? this._hudSpec() : null;
    if (!spec) { if (this.hud) this._hudHide(); return; }
    const sig = this._hudSig();
    if (!this.hud || this.hud.sig !== sig) this._hudBuild(sig, spec);
    const last = ts.pts[ts.pts.length - 1];
    const cur = ts.cursor || last;
    const g = this._hudGeom([cur.u, cur.v]);
    for (const f of this.hud.fields) {
      const gg = g[f.key];
      if (!gg) { f.at = null; continue; }
      f.at = gg.at; f.nd = gg.nd; f.px = gg.px || 26; f.val = gg.val;
      if (f.text) continue;
      const focused = document.activeElement === f.inp;
      f.inp.value = show(gg.val);
      if (focused) f.inp.select();
    }
    for (const f of this.hud.fields) this._hudSize(f);
    if (g.arc) this._hudArc(g.arc);
    this._hudPlace();
  }

  // angle preview: dashed reference ray (X axis direction) and an arc from it to the rubber band
  _hudArc({ c, r, from, to, ref }) {
    const pts = [];
    const a0 = Math.atan2(from[1], from[0]);
    let sw = Math.atan2(to[1], to[0]) - a0;
    while (sw > Math.PI) sw -= 2 * Math.PI;
    while (sw < -Math.PI) sw += 2 * Math.PI;
    for (let i = 0; i <= 24; i++) { const a = a0 + sw * i / 24; pts.push(to3(this.basis, c[0] + r * Math.cos(a), c[1] + r * Math.sin(a))); }
    const grp = this.viewer.previewGroup;
    const mat = () => new THREE.LineDashedMaterial({ color: C.dim, dashSize: this.viewer.pixelSize() * 4, gapSize: this.viewer.pixelSize() * 3, depthTest: false });
    const arc = new THREE.Line(new THREE.BufferGeometry().setFromPoints(pts), mat());
    arc.computeLineDistances(); arc.renderOrder = 7; grp.add(arc);
    if (ref) {
      const ln = new THREE.Line(new THREE.BufferGeometry().setFromPoints([to3(this.basis, c[0], c[1]), to3(this.basis, c[0] + ref[0] * r * 1.3, c[1] + ref[1] * r * 1.3)]), mat());
      ln.computeLineDistances(); ln.renderOrder = 7; grp.add(ln);
    }
  }

  _hudHide() {
    if (this.hud) { this._hudBlur(); for (const f of this.hud.fields) f.el.remove(); }
    this.hud = null;
    const root = document.getElementById('sk-hud');
    if (root) root.style.display = 'none';
  }

  // screen placement (also called every frame by the viewer overlay, so the boxes follow zoom / pan)
  _hudPlace() {
    const h = this.hud;
    const pv = document.getElementById('sk-dim-preview');
    if (pv && !(this.active && this.tool === 'dimension' && this.ts && this.ts.items && this.ts.items.length)) pv.style.display = 'none';
    if (!h) return;
    if (!this.active || !this.tool || !this.ts) { this._hudHide(); return; }
    const eps = this.viewer.pixelSize() * 20;
    const placed = [];
    for (const f of h.fields) {
      if (!f.at) { f.el.style.display = 'none'; continue; }
      const s = this.screenOf(f.at[0], f.at[1]);
      let x = s.x, y = s.y;
      if (f.nd) {
        const s2 = this.screenOf(f.at[0] + f.nd[0] * eps, f.at[1] + f.nd[1] * eps);
        const dx = s2.x - s.x, dy = s2.y - s.y, l = Math.hypot(dx, dy);
        if (l > 1e-6) { x += dx / l * f.px; y += dy / l * f.px; }
      }
      // keep boxes from covering each other
      for (const q of placed) if (Math.abs(q[0] - x) < 84 && Math.abs(q[1] - y) < 24) y = q[1] + (y >= q[1] ? 26 : -26);
      placed.push([x, y]);
      f.el.style.display = '';
      f.el.style.left = x + 'px'; f.el.style.top = y + 'px';
    }
  }

  // ------------------------------------------------------------- commits
  // merge the locked values of the current stage into ts.typed (called before a point is placed)
  _hudTake() {
    const ts = this.ts; if (!ts) return;
    const L = this._hudLocks();
    if (!L) return;
    ts.typed = ts.typed || {};
    for (const f of this.hud.fields) if (!f.ro && Number.isFinite(f.lock)) ts.typed[f.key] = f.text;
    if ('ang' in L) ts.typed.angRef = this._hudRefLine() || 'XAXIS';
  }

  // after a placement: typed values become dimensions on the entities the commit made (entities from index n0,
  // constraints from index c0)
  _hudAfterCommit(t, n0, c0) {
    const ts = this.ts;
    const newE = this.f.entities.slice(n0);
    if (!newE.length) { if (ts && (t === 'line' || !ts.pts.length)) ts.typed = null; return; }
    const ty = (ts && ts.typed) || {};
    if (ts) ts.typed = null;
    const k = 22 * this.viewer.pixelSize();
    const P = (id) => this.P(id);
    const lines = newE.filter((e) => e.type === 'line' && !e.construction);
    const cl = newE.filter((e) => e.type === 'line' && e.construction);
    const dims = [];
    const dirOf = (e) => unit(sub2(P(e.p2), P(e.p1)));
    const lenDim = (e, value, side, extra = 0) => { const n = perp(dirOf(e)); dims.push({ type: 'length', e: e.id, value, off: [n[0] * (k + extra) * side, n[1] * (k + extra) * side] }); };
    const angDim = (e1, e2, value, at, bis, dist) => {
      const c = { type: 'angle', e1, e2, value };
      const a = this.dimAnchor(c);
      c.off = sub2(add(at, bis, dist || 2.4 * k), a);
      dims.push(c);
    };
    const dropHV = (lid) => { this.f.constraints = this.f.constraints.filter((c, i) => !(i >= c0 && (c.type === 'horizontal' || c.type === 'vertical') && c.e === lid)); };
    const circDim = (e, type, value) => { const r = this._radius(e.id); dims.push({ type, e: e.id, value, off: [r * 0.8, r * 0.8] }); };
    if (t === 'line' && lines.length) {
      const ln = lines[0], A = P(ln.p1), d = dirOf(ln);
      if (ty.len) lenDim(ln, ty.len, 1);
      if (ty.ang) {
        const ref = ty.angRef && ty.angRef !== 'XAXIS' && this.E(ty.angRef) ? ty.angRef : 'XAXIS';
        const r = ref === 'XAXIS' ? [1, 0] : unit(sub2(P(this.E(ref).p1), P(this.E(ref).p2)));
        dropHV(ln.id);
        if (ref === 'XAXIS') angDim(ln.id, 'XAXIS', ty.ang, A, unit(add(r, d), perp(r)));
        else angDim(ref, ln.id, ty.ang, A, unit(add(r, d), perp(r)));
      }
      if (ts) ts.prevLine = ln.id;
    } else if ((t === 'rect' || t === 'rect_center') && lines.length >= 4) {
      if (ty.w) lenDim(lines[0], ty.w, -1);
      if (ty.h) lenDim(lines[1], ty.h, -1);
    } else if (t === 'rect3' && lines.length >= 4) {
      const d0 = dirOf(lines[0]), sh = dot(sub2(P(lines[1].p2), P(lines[1].p1)), perp(d0)) < 0 ? -1 : 1;
      if (ty.len) lenDim(lines[0], ty.len, -sh);
      if (ty.h) lenDim(lines[1], ty.h, -sh);
      if (ty.ang) { dropHV(lines[0].id); angDim(lines[0].id, 'XAXIS', ty.ang, P(lines[0].p1), unit(add([1, 0], d0), [0, 1])); }
    } else if ((t === 'circle' || t === 'circle2') && ty.dia) {
      const c = newE.find((e) => e.type === 'circle' && !e.construction);
      if (c) circDim(c, 'diameter', ty.dia);
    } else if (t === 'polygon' && ty.dia) {
      const c = newE.find((e) => e.type === 'circle' && e.construction);
      if (c) circDim(c, 'diameter', ty.dia);
    } else if (t === 'arc_center') {
      const arc = newE.find((e) => e.type === 'arc');
      if (arc) {
        const C = P(arc.c), s = unit(sub2(P(arc.p1), C)), e2 = unit(sub2(P(arc.p2), C)), r = this._radius(arc.id);
        const m = rot(s, ccwDeg(s, e2) / 2 * D2R);
        if (ty.rad) dims.push({ type: 'radius', e: arc.id, value: ty.rad, off: [m[0] * r * 1.25, m[1] * r * 1.25] });
        if (ty.sweep) {
          const l1 = this.addEntity({ type: 'line', p1: arc.c, p2: arc.p1, construction: true });
          const l2 = this.addEntity({ type: 'line', p1: arc.c, p2: arc.p2, construction: true });
          angDim(l1, l2, ty.sweep, C, m, r * 0.55);
        }
      }
    } else if (t === 'slot' && cl.length && lines.length >= 2) {
      const ax = cl[0], L = Math.hypot(...sub2(P(ax.p2), P(ax.p1))), w = Math.abs(dot(sub2(P(lines[0].p1), P(ax.p1)), perp(dirOf(ax))));
      if (ty.len) lenDim(ax, ty.len, 1, w);
      if (ty.wid) { const c = { type: 'distance', e1: lines[0].id, e2: lines[1].id, value: ty.wid }; const a = this.dimAnchor(c); const d = dirOf(ax); c.off = sub2(add(mid(P(ax.p1), P(ax.p2)), d, L / 2 + w + 2 * k), a); dims.push(c); }
    } else if (t === 'ellipse') {
      const el = newE.find((e) => e.type === 'ellipse');
      if (el && cl.length && ty.maj) lenDim(cl[0], ty.maj, 1);
      if (el && ty.min) { const d = perp(unit(sub2(P(el.p1), P(el.c)))), r2 = +el.r2 || 0; dims.push({ type: 'radius', e: el.id, value: ty.min, off: [d[0] * (r2 + k), d[1] * (r2 + k)] }); }
    }
    if (!dims.length) return;
    dims.forEach((c) => this.addConstraint(c));
    this.solve();
  }

  // ------------------------------------------------------------- dimension tool: label that follows the cursor
  _dimPreview(c) {
    let el = document.getElementById('sk-dim-preview');
    if (!el) { el = document.createElement('div'); el.id = 'sk-dim-preview'; this.viewer.labels.appendChild(el); }
    el.className = 'dim preview';
    const v = this.measure(c);
    el.textContent = (c.type === 'diameter' ? '⌀' : c.type === 'radius' ? 'R' : '') + fmt(v) + (c.type === 'angle' ? '°' : '');
    const a = this.dimAnchor(c), o = c.off || [0, 0];
    const s = this.screenOf(a[0] + o[0], a[1] + o[1]);
    el.style.display = ''; el.style.left = s.x + 'px'; el.style.top = s.y + 'px';
  }
}
