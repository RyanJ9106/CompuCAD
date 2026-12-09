// On-canvas handles (drag arrows, angle rings, radius knobs, plane squares) and the extrude ghost preview.
// Mixed into Viewer. The handle widgets live in ../manipulators/{linear,rotary,triad}.js.
import * as THREE from 'three';
import { niceStep } from '../manipulators/base.js';
import { LinearHandle } from '../manipulators/linear.js';
import { RotaryHandle } from '../manipulators/rotary.js';
import { PlanarHandle } from '../manipulators/triad.js';
import { DotHandle, GhostHandle } from '../manipulators/dot.js';

const WIDGETS = { linear: LinearHandle, radial: LinearHandle, angle: RotaryHandle, planar: PlanarHandle,
  dot: DotHandle, ghost: GhostHandle };  // dot: click-only marker (cbs.onClick), ghost: instanced preview (2G)
const fmtNum = (v) => String(+(+v).toFixed(3));

export class ManipulatorPart {
  // ---------------------------------------------------------------- handles
  // setHandles(specs, cbs): show several handles at once (replaces the previous set; null / [] clears).
  // spec = {key, kind: 'linear'|'radial'|'angle'|'planar', value, min?, max?, snap?, color?, fmt?(v), isCut?(v),
  //         label?: true (default) | 'active' (only while hovered / dragged / focused) | false,
  //         linear/radial: origin, dir   angle: origin, axis, ref?, radius? (px) | worldRadius   planar: origin, u, v
  //         ghost?: Float32Array of world triangles swept along dir by the value (linear only)}
  // cbs = {onStart(key, h), onDrag(key, value, h), onEnd(key, value, h), onText(key, str, h)}
  // Dragging snaps to a step a few pixels wide (linear) or 1° (angle); with Shift it snaps to spec.snap
  // (angle default 15°; linear without snap: a finer step, as the old extrude arrow did). Values are clamped
  // to [min, max]. Tab / Shift+Tab in a value box cycles through the boxes; Enter calls onText.
  setHandles(specs, cbs) {
    if (this._mdrag) { this._manipPending = { specs, cbs }; return; }
    this._buildManip();
    this._clearHandles();
    this._manipGen = (this._manipGen || 0) + 1;
    const list = (specs || []).filter((h) => h && WIDGETS[h.kind || 'linear']);
    const keep = new Set();
    this.manip = list.length ? { handles: [], cbs: cbs || {} } : null;
    for (const h of list) {
      const w = new WIDGETS[h.kind || 'linear'](h);
      w.kind = h.kind || 'linear';
      if (w.kind === 'linear' && h.ghost) w.ghostEdges = boundaryEdges(h.ghost, w.dir);
      if (h.label !== false) { w.label = this._labelFor(w); keep.add(w.key); }
      this.manipGroup.add(w.group);
      this.manip.handles.push(w);
    }
    // value boxes are reused by key, so a box being typed in keeps its focus and text across updates
    for (const [k, lab] of this._mlabels) if (!keep.has(k)) { lab.remove(); this._mlabels.delete(k); }
    this._manipOver = null;
    if (!this.manip) { this.canvas.style.cursor = ''; return; }
    this._manipColor();
  }

  // current handles as plain data (for dialogs and tests)
  getHandles() {
    return this.manip ? this.manip.handles.map((w) => ({ key: w.key, kind: w.kind, value: Array.isArray(w.value) ? w.value.slice() : w.value })) : [];
  }

  // legacy single drag arrow (Press Pull / Extrude): m = {origin, dir, value, ghost, isCut(v), fmt(v), onStart(), onEnd(v), onText(str)}
  setManipulator(m) {
    if (!m) { this.setHandles(null); return; }
    this.setHandles([{ key: 'distance', kind: 'linear', origin: m.origin, dir: m.dir, value: m.value, ghost: m.ghost, isCut: m.isCut, fmt: m.fmt }], {
      onStart: () => m.onStart && m.onStart(),
      onEnd: (k, v) => m.onEnd && m.onEnd(v),
      onText: (k, s) => m.onText && m.onText(s),
    });
  }

  _buildManip() {
    if (this.manipGroup) return;
    this.manipGroup = new THREE.Group(); this.scene.add(this.manipGroup);
    this.ghostGroup = new THREE.Group(); this.scene.add(this.ghostGroup);  // preview of the new material
    this._mlabels = new Map();  // handle key -> value box
  }

  _clearHandles() {
    this._setGhost(null);
    if (!this.manip) return;
    for (const w of this.manip.handles) { this.manipGroup.remove(w.group); w.dispose(); }
    this.manip = null;
  }

  _handleByKey(k) { return this.manip ? this.manip.handles.find((x) => x.key === k) : null; }

  // editable value box that follows the handle
  _labelFor(w) {
    let lab = this._mlabels.get(w.key);
    if (!lab) {
      lab = document.createElement('input');
      lab.className = 'manip-label'; lab.dataset.key = w.key;
      lab.onkeydown = (e) => {
        e.stopPropagation();
        const cur = this._handleByKey(lab.dataset.key);
        if (e.key === 'Enter') { const s = lab.value.trim(), cbs = this.manip && this.manip.cbs; lab.blur(); if (cur && cbs && cbs.onText) cbs.onText(cur.key, s, cur.h); }
        else if (e.key === 'Escape') { lab.blur(); if (cur) lab.value = this._fmtHandle(cur, cur.value); }
        else if (e.key === 'Tab') {
          e.preventDefault();
          const labs = this.manip ? this.manip.handles.filter((x) => x.label).map((x) => x.label) : [];
          const i = labs.indexOf(lab);
          const nx = labs[(i + (e.shiftKey ? labs.length - 1 : 1)) % labs.length];
          if (nx && nx !== lab) { nx.style.display = ''; nx.focus(); }
        }
      };
      lab.onpointerdown = (e) => e.stopPropagation();
      lab.onfocus = () => setTimeout(() => lab.select(), 0);
      this.labels.appendChild(lab);
      this._mlabels.set(w.key, lab);
      if (w.h.label === 'active') lab.style.display = 'none';  // until hovered (see _placeManip)
    }
    if (document.activeElement !== lab) lab.value = this._fmtHandle(w, w.value);
    return lab;
  }

  _fmtHandle(w, v) {
    if (w.h.fmt) return w.h.fmt(v);
    return Array.isArray(v) ? v.map(fmtNum).join(', ') : fmtNum(v);
  }

  _manipColor() {
    const m = this.manip; if (!m) return;
    const drag = this._mdrag && this._mdrag.started ? this._mdrag.w : null;
    for (const w of m.handles) w.setColor(w === this._manipOver || w === drag, !!(w.h.isCut && w.h.isCut(w.value)));
  }

  _wpp(p) { // world units per pixel at a point
    if (this.useOrtho) return this.pixelSize();
    const fwd = this.target.clone().sub(this.camera.position).normalize();
    const d = Math.max(p.clone().sub(this.camera.position).dot(fwd), 1e-3);
    return 2 * d * Math.tan(THREE.MathUtils.degToRad(this.persp.fov / 2)) / this.height;
  }

  // called every frame while handles are shown: size / place the widgets and their value boxes
  _placeManip() {
    const m = this.manip; if (!m) return;
    const drag = this._mdrag && this._mdrag.w;
    for (const w of m.handles) {
      const s = w.place(this);
      const lab = w.label; if (!lab) continue;
      const show = w.h.label !== 'active' || w === this._manipOver || w === drag || document.activeElement === lab;
      lab.style.display = show ? '' : 'none';
      lab.style.left = s.x + 'px'; lab.style.top = s.y + 'px';
    }
  }

  // handle under the mouse (null if none); remembered for _manipBegin
  _manipHit(e) {
    const m = this.manip; if (!m) return null;
    this._placeManip();
    const hits = this.ray(e).intersectObjects(m.handles.flatMap((w) => w.hits), false);
    this._mhit = hits.length ? m.handles.find((x) => x.hits.includes(hits[0].object)) || null : null;
    return this._mhit;
  }

  _manipBegin(e) {
    const w = this._mhit || this._manipHit(e); if (!w) return;
    this._mdrag = { w, st: w.beginDrag(this, e), started: false, gen: this._manipGen };
  }

  _snap(w, v, shift) {
    const h = w.h;
    let step;
    if (w.kind === 'angle') step = shift ? (h.snap || 15) : 1;
    else step = shift && h.snap ? h.snap : niceStep(this._wpp(w.origin) * (shift ? 0.5 : 4));
    const one = (x) => {
      x = Math.round(x / step) * step;
      if (h.min != null && x < h.min) x = h.min;
      if (h.max != null && x > h.max) x = h.max;
      return +x.toFixed(4);
    };
    return Array.isArray(v) ? v.map(one) : one(v);
  }

  _manipMove(e) {
    const md = this._mdrag, m = this.manip; if (!md || !m) return;
    const w = md.w;
    if (w.clickOnly) return;   // dots: a click, never a drag
    if (!md.started) { md.started = true; this.canvas.style.cursor = 'grabbing'; this._manipColor(); m.cbs.onStart && m.cbs.onStart(w.key, w.h); }
    const raw = w.dragValue(this, e, md.st); if (raw == null) return;
    const v = this._snap(w, raw, e.shiftKey);
    if (Array.isArray(v) ? v.every((x, i) => x === w.value[i]) : v === w.value) return;
    w.setValue(v);
    if (w.label) w.label.value = this._fmtHandle(w, v);
    // handles bound to the same field (the two arrows of a symmetric extrude) follow the dragged one
    if (w.h.field != null) {
      for (const o of m.handles) {
        if (o === w || o.h.field !== w.h.field || o.kind !== w.kind) continue;
        o.setValue(v);
        if (o.label) o.label.value = this._fmtHandle(o, v);
      }
    }
    this._manipColor();
    m.cbs.onDrag && m.cbs.onDrag(w.key, v, w.h);
    this._setGhost(v);   // cheap client-side ghost every step; the backend preview follows when the drag rests (2I)
  }

  isDragging() { return !!(this._mdrag && this._mdrag.started); }

  _manipEnd() {
    const md = this._mdrag, m = this.manip;
    this._mdrag = null;
    this.canvas.style.cursor = this._manipOver ? 'grab' : '';
    const p = this._manipPending; this._manipPending = null;
    if (md && m && md.w.clickOnly) { if (m.cbs.onClick) m.cbs.onClick(md.w.key, md.w.h); }
    else if (md && md.started && m) m.cbs.onEnd && m.cbs.onEnd(md.w.key, md.w.value, md.w.h);  // onEnd usually re-sets the handles
    else this._setGhost(null);
    // a set deferred during the drag still applies unless onEnd already replaced the handles
    if (p && (!md || this._manipGen === md.gen)) this.setHandles(p.specs, p.cbs);
    this._manipColor();
  }

  // Client-side ghosts (roadmap 2I): drawn on every drag step from data the client already has, so a drag stays
  // continuous however slow the backend preview is. v == null clears them; otherwise every handle of the set
  // that has a ghost is drawn at its current value:
  //   linear + spec.ghost (world triangles at offset 0): prism swept along the handle direction by the value;
  //     spec.ghostTaper (degrees, + = shrinks; a number, or the key of the angle handle that drives it) tapers
  //     the far cap and the side walls (boundary vertices move inward along their in-plane miter)
  //   any kind + spec.ghostFn(value) -> {tris: Float32Array world triangles, lines?: Float32Array segment
  //     pairs, cut?: bool} | null (e.g. the revolve sweep, manipulators/ghost.js)
  // While ghosts show, the backend preview's tool mesh (still at the previous value) is hidden.
  _setGhost(v) {
    const g = this.ghostGroup; if (!g) return;
    g.children.slice().forEach((c) => { g.remove(c); c.geometry.dispose(); c.material.dispose(); });
    const m = this.manip;
    let drawn = false;
    if (v != null && m) {
      for (const w of m.handles) {
        let gh = null;
        try { gh = w.h.ghostFn ? w.h.ghostFn(w.value) : w.ghostEdges ? this._prismGhost(w) : null; } catch { gh = null; }
        if (!gh || !gh.tris || !gh.tris.length) continue;
        this._addGhostMesh(gh.tris, gh.lines, gh.cut != null ? gh.cut : !!(w.h.isCut && w.h.isCut(w.value)));
        drawn = true;
      }
    }
    this._ghostShown = drawn;
    this._hidePreviewTool(drawn);
  }

  _hidePreviewTool(hide) {
    const grp = this.featurePreview; if (!grp) return;
    for (const o of grp.children) if (o.userData && /^tool/.test(o.userData.role || '')) o.visible = !hide;
  }

  _addGhostMesh(tris, lines, cut) {
    const g = this.ghostGroup;
    const geo = new THREE.BufferGeometry(); geo.setAttribute('position', new THREE.BufferAttribute(tris, 3));
    const mesh = new THREE.Mesh(geo, new THREE.MeshBasicMaterial({ color: cut ? 0xe5534b : 0x6fb6ff, transparent: true, opacity: 0.28, side: THREE.DoubleSide, depthTest: false, depthWrite: false }));
    mesh.renderOrder = 25; mesh.userData = { kind: 'ghost' }; g.add(mesh);
    if (lines && lines.length) {
      const lg = new THREE.BufferGeometry(); lg.setAttribute('position', new THREE.BufferAttribute(lines, 3));
      const ln = new THREE.LineSegments(lg, new THREE.LineBasicMaterial({ color: cut ? 0xff8a80 : 0xbfe3ff, depthTest: false }));
      ln.renderOrder = 26; ln.userData = { kind: 'ghost-lines' }; g.add(ln);
    }
  }

  // what _setGhost drew (for tests): [{verts, min: [x,y,z], max: [x,y,z]}] per ghost mesh
  getGhosts() {
    const g = this.ghostGroup; if (!g) return [];
    return g.children.filter((c) => c.userData.kind === 'ghost').map((c) => {
      c.geometry.computeBoundingBox();
      const b = c.geometry.boundingBox;
      return { verts: c.geometry.getAttribute('position').count, min: b.min.toArray(), max: b.max.toArray() };
    });
  }

  // (tapered) prism of a linear handle's ghost triangles at the handle's value
  _prismGhost(w) {
    const v = +w.value;
    if (!Number.isFinite(v) || Math.abs(v) < 1e-6) return null;
    const tri = w.h.ghost, n = w.dir, gd = w.ghostEdges;
    let taper = w.h.ghostTaper;
    if (typeof taper === 'string') { const t = this._handleByKey(taper); taper = t ? +t.value : 0; }
    taper = Number.isFinite(+taper) ? +taper : 0;
    const s = Math.abs(taper) > 1e-9 && Math.abs(taper) < 89.9 ? Math.abs(v) * Math.tan(taper * Math.PI / 180) : 0;  // inward shift
    const far = (p, k) => {
      const mv = s ? gd.miter.get(k) : null;
      return mv ? [p[0] + n.x * v - mv[0] * s, p[1] + n.y * v - mv[1] * s, p[2] + n.z * v - mv[2] * s]
        : [p[0] + n.x * v, p[1] + n.y * v, p[2] + n.z * v];
    };
    const out = new Float32Array(tri.length + gd.edges.length * 18), lines = new Float32Array(gd.edges.length * 12);
    let o = 0, l = 0;
    const put = (arr, p, i) => { arr[i] = p[0]; arr[i + 1] = p[1]; arr[i + 2] = p[2]; return i + 3; };
    for (let i = 0; i < tri.length; i += 3) o = put(out, far([tri[i], tri[i + 1], tri[i + 2]], vkey(tri, i)), o);
    for (const e of gd.edges) {
      const a1 = far(e.a, e.ka), b1 = far(e.b, e.kb);
      for (const p of [e.a, e.b, b1, e.a, b1, a1]) o = put(out, p, o);
      for (const p of [a1, b1, e.a, a1]) l = put(lines, p, l);   // far outline + the side edges
    }
    return { tris: out, lines };
  }
}

const vkey = (tri, i) => `${tri[i].toFixed(4)},${tri[i + 1].toFixed(4)},${tri[i + 2].toFixed(4)}`;

// Boundary edges of a planar triangle soup (edges used by exactly one triangle) and, per boundary vertex, its
// outward in-plane miter vector (moving the vertex by miter * s moves both adjacent edges outward by s):
// {edges: [{a, b, ka, kb}], miter: Map(vertex key -> [x, y, z])}. n = the plane normal (THREE.Vector3-like).
export function boundaryEdges(tri, n) {
  const map = new Map();
  for (let t = 0; t < tri.length; t += 9) {
    for (const [i, j, c] of [[t, t + 3, t + 6], [t + 3, t + 6, t], [t + 6, t, t + 3]]) {
      const ki = vkey(tri, i), kj = vkey(tri, j);
      if (ki === kj) continue;
      const k = ki < kj ? ki + '|' + kj : kj + '|' + ki;
      const e = map.get(k);
      if (e) e.n++;
      else map.set(k, { n: 1, ka: ki, kb: kj, a: [tri[i], tri[i + 1], tri[i + 2]], b: [tri[j], tri[j + 1], tri[j + 2]], c: [tri[c], tri[c + 1], tri[c + 2]] });
    }
  }
  const edges = [...map.values()].filter((e) => e.n === 1);
  const acc = new Map();
  const N = n ? new THREE.Vector3(n.x, n.y, n.z).normalize() : null;
  if (N) {
    for (const e of edges) {
      const a = new THREE.Vector3(...e.a);
      const out = new THREE.Vector3(...e.b).sub(a).cross(N);
      if (out.lengthSq() < 1e-18) continue;
      out.normalize();
      if (new THREE.Vector3(...e.c).sub(a).dot(out) > 0) out.negate();   // away from the triangle's third vertex
      for (const k of [e.ka, e.kb]) { const l = acc.get(k) || []; l.push(out); acc.set(k, l); }
    }
  }
  const miter = new Map();
  for (const [k, l] of acc) {
    let mv = l[0].clone();
    if (l.length >= 2) {
      const dd = l[0].dot(l[1]);
      if (dd > -0.95) mv = l[0].clone().add(l[1]).multiplyScalar(1 / (1 + dd));
      if (mv.length() > 4) mv.setLength(4);   // very sharp corners: limit the spike
    }
    miter.set(k, [mv.x, mv.y, mv.z]);
  }
  return { edges, miter };
}
