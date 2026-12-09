// Dialog schemas: Move / Copy and Align (backend: cad/features/pattern_mirror_move.py, references in pmm_refs.py).
// Move types (Move/Copy):
//   Free Move          X / Y / Z distance and X / Y / Z angle about the pivot (default: the selection's centre);
//                      the canvas triad (manipulators/move.js) drags / turns the selection
//   Translate          X / Y / Z distance (triad arrows and plane squares)
//   Rotate             axis (axis2 pick: world / construction axis, edge, sketch line, cylinder) + angle (ring)
//   Point to Point     origin point -> target point (vertex, circle centre, sketch point, origin), re-found on
//                      every rebuild so the move follows parameter changes
//   Point to Position  origin point -> typed X / Y / Z
// Legacy moves (no moveType: rotate first, then translate) keep both rows until another type is chosen.
// Align: From geometry -> To geometry (face, edge, circle, vertex, sketch point, plane), Flip, Angle.

// legacy `rotate: {axis, angle, origin}` -> the flat keys the dialog edits (same meaning in the backend)
function normMove(f) {
  if (f.rotate && typeof f.rotate === 'object') {
    const r = f.rotate;
    if (f.rotateAxis === undefined) f.rotateAxis = r.axis ?? 'Z';
    if (f.rotateAngle === undefined) f.rotateAngle = r.angle ?? '0';
    if (f.pivot === undefined && Array.isArray(r.origin)) { f.pivot = 'point'; f.pivotPoint = r.origin.map(String); }
    delete f.rotate;
  }
  if (!f.pivot) {
    const a = f.rotateAxis;
    const world = typeof a === 'string' ? ['X', 'Y', 'Z'].includes(a.toUpperCase()) : !!(a && a.world);
    f.pivot = world || a == null ? 'center' : 'axis';
  }
  return true;
}

const mt = (f) => f.moveType || '';
const is = (...types) => (f) => types.includes(mt(f));
const POINT_REF = ['vertex', 'center', 'sketch', 'origin'];
// Align geometry (no origin planes: they would cover the part while picking; files may still use {kind: 'plane'})
const ALIGN_REF = ['vertex', 'center', 'edge', 'face', 'sketch', 'origin'];

// switching type: give the new type's keys sensible values (the old keys stay; the backend ignores them)
const LAST = new WeakMap();   // feature -> move type seen at the last change (UI state, not saved)
function onChange(dlg) {
  const f = dlg.f;
  const last = LAST.has(f) ? LAST.get(f) : null;
  LAST.set(f, mt(f));
  if (last === mt(f)) return false;
  if (mt(f) === 'free') {
    if (!['center', 'point', 'origin'].includes(f.pivot)) f.pivot = 'center';
    if (!Array.isArray(f.angles)) f.angles = ['0', '0', '0'];
    if (!Array.isArray(f.translate)) f.translate = ['0', '0', '0'];
  }
  if (mt(f) === 'translate' && !Array.isArray(f.translate)) f.translate = ['0', '0', '0'];
  if (mt(f) === 'rotate') {
    if (f.rotateAxis == null) f.rotateAxis = { world: 'Z' };
    if (f.rotateAngle == null) f.rotateAngle = '0';
  }
  if (mt(f) === 'point_to_position' && !Array.isArray(f.position)) f.position = ['0', '0', '0'];
  return true;
}

export default {
  move: {
    title: 'MOVE / COPY', icon: 'move',
    defaults: () => ({ bodies: [], moveType: 'free', translate: ['0', '0', '0'], angles: ['0', '0', '0'], rotateAxis: { world: 'Z' },
      rotateAngle: '0', pivot: 'center', copy: false }),
    onChange,
    fields: [
      { key: 'bodies', type: 'bodies', label: 'Bodies', show: normMove },
      { key: 'moveType', type: 'select', label: 'Move type',
        options: [['free', 'Free move'], ['translate', 'Translate'], ['rotate', 'Rotate'], ['point_to_point', 'Point to Point'],
          ['point_to_position', 'Point to Position'], ['', 'Rotate, then translate (old)']] },
      { key: 'translate', type: 'vec3', label: (f) => (mt(f) === '' ? 'Translate (after rotating)' : 'X / Y / Z distance'), show: is('', 'free', 'translate') },
      { key: 'angles', type: 'vec3', label: 'X / Y / Z angle (°)', show: is('free') },
      { key: 'rotateAxis', type: 'axis2', label: 'Axis', noSketch: true, show: is('', 'rotate') },
      { key: 'rotateAngle', type: 'expr', label: 'Angle (°)', show: is('', 'rotate') },
      { key: 'pivot', type: 'seg', label: 'Pivot', options: [['center', 'Centre'], ['axis', 'On axis'], ['point', 'Point']], show: is('', 'rotate') },
      { key: 'pivot', type: 'seg', label: 'Pivot', options: [['center', 'Centre'], ['origin', 'Origin'], ['point', 'Point']], show: is('free') },
      { key: 'pivotPoint', type: 'point', label: 'Pivot point', show: (f) => is('', 'free', 'rotate')(f) && f.pivot === 'point' },
      { key: 'from', type: 'pointref', label: 'Origin point', accept: POINT_REF, show: is('point_to_point', 'point_to_position') },
      { key: 'to', type: 'pointref', label: 'Target point', accept: POINT_REF, show: is('point_to_point') },
      { key: 'position', type: 'vec3', label: 'Position X / Y / Z', show: is('point_to_position') },
      { key: 'copy', type: 'check', label: 'Create copy' },
    ],
    note: 'Free / Translate / Rotate: drag the triad arrows, squares or rings in the canvas, or type the values. '
      + 'Point to Point: the origin point lands on the target point; both are re-found when parameters change. '
      + 'Old moves without a type rotate first, then translate.',
  },
  align: {
    title: 'ALIGN', icon: 'align',
    defaults: () => ({ bodies: [], flip: false, angle: '0', copy: false }),
    fields: [
      { key: 'bodies', type: 'bodies', label: 'Bodies' },
      { key: 'from', type: 'pointref', label: 'From', accept: ALIGN_REF },
      { key: 'to', type: 'pointref', label: 'To', accept: ALIGN_REF },
      { key: 'flip', type: 'check', label: 'Flip' },
      { key: 'angle', type: 'expr', label: 'Angle (°)' },
      { key: 'copy', type: 'check', label: 'Create copy' },
    ],
    note: 'Moves the bodies so the From geometry lands on the To geometry: faces mate (opposed normals), edges and '
      + 'axes line up. Flip reverses the direction, Angle turns about it.',
  },
};
