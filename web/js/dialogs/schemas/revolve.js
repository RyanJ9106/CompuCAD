// Dialog schema: Revolve (Profile, Axis, Type Angle / Full / To, Direction One / Two / Symmetric).
// Backend: cad/features/revolve.py (validates the axis against the profile plane, the angle range and a profile
// crossing the axis). The axis is the F5 axis2 field: it never defaults to an axis, a cleared axis is null.
// Drag handle: manipulators/revolve.js (angle ring on the axis). Type To = "To Object": `toObject` is an F5
// object ref (face / plane / body / vertex); the direction is automatic (the shorter way round), Flip takes the
// long way. Old files keep their `toFace` plane spec (shown only while no object is picked).
import { opField, lastSketch, defaultOp } from './common.js';

// Run on every render (from a show hook): old files store `symmetric: true` instead of `direction` (shown as the
// Symmetric segment); Two sides gets an explicit angle2 so the box and the backend agree.
const normalize = (f) => {
  if (f.direction == null && f.symmetric) { f.direction = 'symmetric'; delete f.symmetric; }
  if (f.direction === 'two' && (f.angle2 == null || f.angle2 === '')) f.angle2 = '90';
};
const angleExtent = (f) => (f.extent || 'angle') === 'angle';

export default {
  revolve: {
    title: 'REVOLVE', icon: 'revolve',
    defaults: (app) => ({ sketch: lastSketch(app), profiles: 'auto', axis: null, extent: 'angle', direction: 'one', angle: '360', operation: defaultOp(app) }),
    fields: [
      { key: 'profiles', type: 'profiles', label: 'Profile', faces: true },
      { key: 'axis', type: 'axis2', label: 'Axis' },
      { key: 'extent', type: 'seg', label: 'Type', options: [['angle', 'Angle'], ['full', 'Full'], ['to', 'To']] },
      { key: 'direction', type: 'seg', label: 'Direction', options: [['one', 'One side'], ['two', 'Two sides'], ['symmetric', 'Symmetric']],
        show: (f) => { normalize(f); return angleExtent(f); } },
      { key: 'angle', type: 'expr', label: (f) => (f.direction === 'symmetric' ? 'Total angle (°)' : 'Angle (°)'), show: angleExtent },
      { key: 'angle2', type: 'expr', label: 'Angle 2 (°)', show: (f) => angleExtent(f) && f.direction === 'two' },
      { key: 'toObject', type: 'object', label: 'Object', accept: ['face', 'plane', 'body', 'vertex'], show: (f) => f.extent === 'to',
        tip: 'Revolve until the profile reaches this face, plane, body or vertex.' },
      { key: 'toFace', type: 'plane', label: 'Up to (old)', show: (f) => f.extent === 'to' && !!f.toFace && !f.toObject },
      { key: 'projectAxis', type: 'check', label: 'Project axis' },
      { key: 'flip', type: 'check', label: (f) => (f.extent === 'to' && f.toObject ? 'Flip (long way round)' : 'Flip direction'),
        show: (f) => f.extent !== 'full' },
      opField,
    ],
    note: 'Axis: pick a sketch line, a body edge, a cylinder or an origin / construction axis, or choose one from the list. '
      + 'A tilted axis is projected onto the profile plane; Project axis also projects an axis that is parallel to it.',
  },
};
