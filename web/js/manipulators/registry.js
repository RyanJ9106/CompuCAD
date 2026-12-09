// On-canvas manipulators of the open feature dialog, keyed by feature type.
// Add a tool by writing manipulators/<type>.js and listing it here. An entry is (app, dialog) => spec | null:
//   generic:  {handles: [handle specs, see viewer/manipulator.js setHandles], onStart?, onDrag?, onEnd?, onText?}
//             (callbacks get (key, value, spec); building blocks: linear.js, rotary.js, triad.js triadHandles())
//   distance arrow (Extrude / Press Pull):  {frame: {o, n, tris} | null, value, isCut(v)}: the arrow starts at
//             frame.o, points along frame.n, shows `value`, sweeps frame.tris as the ghost preview (red when isCut)
//             and writes the dragged / typed value into the dialog's `distance` (app.setManipDistance).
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

// show the handles of dialog `d` in app.viewer (or none)
export function showDialogHandles(app, d) {
  const V = app.viewer;
  const entry = MANIPULATORS[d.type];
  const m = entry ? entry(app, d) : null;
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
