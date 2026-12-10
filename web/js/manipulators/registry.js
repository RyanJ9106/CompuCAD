// On-canvas manipulators of the open feature dialog, keyed by feature type.
// Add a tool by writing manipulators/<type>.js and listing it here. An entry is (app, dialog) => spec | null:
//   generic:  {handles: [handle specs, see viewer/manipulator.js setHandles], onStart?, onDrag?, onEnd?, onText?}
//             (callbacks get (key, value, spec); building blocks: linear.js, rotary.js, triad.js triadHandles())
//   distance arrow (Extrude / Press Pull):  {frame: {o, n, tris} | null, value, isCut(v)}: the arrow starts at
//             frame.o, points along frame.n, shows `value`, sweeps frame.tris as the ghost preview (red when isCut)
//             and writes the dragged / typed value into the dialog's `distance` (app.setManipDistance).
import * as THREE from 'three';
import extrude from './extrude.js';
import pressPull from './press_pull.js';
import fillet from './fillet.js';
import hole from './hole.js';
import coil from './coil.js';
import thread from './thread.js';
import revolve from './revolve.js';
import construct from './construct.js';
import shell from './shell.js';
import draft from './draft.js';
import scale from './scale.js';
import thicken from './thicken.js';
import sweep from './sweep.js';
import loft from './loft.js';
import pattern from './pattern.js';
import move from './move.js';
import joint from './joint.js';

export const MANIPULATORS = {
  press_pull: pressPull,
  extrude,
  fillet,
  chamfer: fillet,
  hole,
  coil,
  thread,
  revolve,
  plane: construct,  // 2H: offset arrow, angle ring, along-path arrow
  point: construct,
  shell,
  draft,
  scale,
  thicken,
  sweep,
  loft,
  pattern_rect: pattern,
  pattern_circ: pattern,
  pattern_path: pattern,
  move,
  joint,  // 5A: first free DOF of the joint (world frame)
  joint_asbuilt: joint,
};

const fmt = (v) => String(+(+v).toFixed(3));

// refresh the dialog's expression boxes from d.f (top-level fields, not the one being typed in) without
// re-rendering the dialog or triggering its change handlers
export function syncValueBoxes(d) {
  if (!d || !d.body) return;
  for (const inp of d.body.querySelectorAll('.field[data-field] input.expr')) {
    const row = inp.closest('.field'), v = d.f[row.dataset.field];
    if (inp === document.activeElement || (typeof v !== 'string' && typeof v !== 'number')) continue;
    if (inp.value === String(v)) continue;
    inp.value = String(v);
    inp.classList.remove('bad');
    const ev = inp.parentElement && inp.parentElement.querySelector('.expr-val');
    if (ev) ev.textContent = '';
  }
}

// Stage 5.0 components: manipulators build their frames in the frame of the feature's component (the payload's
// frames, face items and sketch planes all are); M (component -> assembly) moves them to where the component is
// drawn. Rigid, so dragged distances and angles are unchanged.
const _pt = (v, M) => { const w = (v && v.isVector3 ? v.clone() : new THREE.Vector3(...v)).applyMatrix4(M); return v && v.isVector3 ? w : w.toArray(); };
const _dir = (v, M) => { const w = (v && v.isVector3 ? v.clone() : new THREE.Vector3(...v)).transformDirection(M); return v && v.isVector3 ? w : w.toArray(); };
export function placeTris(tris, M) {
  if (!tris || !M) return tris;
  const out = new Float32Array(tris.length), v = new THREE.Vector3();
  for (let i = 0; i + 2 < tris.length; i += 3) { v.set(tris[i], tris[i + 1], tris[i + 2]).applyMatrix4(M); out[i] = v.x; out[i + 1] = v.y; out[i + 2] = v.z; }
  return out;
}
export function placeHandleSpec(h, M) {
  if (!M || !h) return h;
  const out = { ...h };
  if (h.origin) out.origin = _pt(h.origin, M);
  for (const k of ['dir', 'axis', 'ref', 'u', 'v']) if (h[k] && (h[k].isVector3 || Array.isArray(h[k]))) out[k] = _dir(h[k], M);
  if (h.ghost instanceof Float32Array) out.ghost = placeTris(h.ghost, M);
  if (h.kind === 'ghost' && Array.isArray(h.matrices)) {   // instance matrices (3x4 row-major): M * m
    out.matrices = h.matrices.map((m) => {
      const a = new THREE.Matrix4().set(...m, 0, 0, 0, 1).premultiply(M).elements;   // column-major
      return [a[0], a[4], a[8], a[12], a[1], a[5], a[9], a[13], a[2], a[6], a[10], a[14]];
    });
  }
  return out;
}

// show the handles of dialog `d` in app.viewer (or none)
export function showDialogHandles(app, d) {
  const V = app.viewer;
  const entry = MANIPULATORS[d.type];
  const m = entry ? entry(app, d) : null;
  const M = app.featureMatrix ? app.featureMatrix(d.f) : null;
  if (m && m.handles && M) m.handles = m.handles.map((h) => placeHandleSpec(h, M));
  if (m && m.frame && M) m.frame = { ...m.frame, o: _pt(m.frame.o, M), n: _dir(m.frame.n, M), tris: placeTris(m.frame.tris, M) };
  if (m && m.handles) {
    // drag end: keep the client ghost up until the backend preview of the new value arrives (applyPayload)
    const cbs = {
      ...m,
      onEnd: m.onEnd && ((k, v, h) => { app._ghostHold = true; m.onEnd(k, v, h); }),
      // the dialog's value boxes follow the drag live (onDrag wrote the value into d.f)
      onDrag: m.onDrag && ((k, v, h) => { m.onDrag(k, v, h); syncValueBoxes(d); }),
    };
    V.setHandles(m.handles, cbs);
    if (app._ghostHold) V._setGhost(0);
    return;
  }
  const fr = m && m.frame, value = m ? m.value : 0;
  if (!fr || !Number.isFinite(value)) { V.setHandles(null); return; }
  V.setManipulator({
    origin: fr.o, dir: fr.n, value, ghost: fr.tris, fmt, isCut: m.isCut || ((v) => v < 0),
    onEnd: (v) => app.setManipDistance(fmt(v)),
    onText: (s) => app.setManipDistance(s),
  });
  if (app._ghostHold) V._setGhost(value);
}
