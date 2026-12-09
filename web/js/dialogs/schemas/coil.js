// Dialog schema: Coil / spring ("Coil"). Base plane (optional: an origin / construction plane or a flat
// face; the coil axis is its normal and the centre is projected onto it) + centre point (vertex, circle centre,
// sketch point, origin), or a typed axis. Coil types: revolutions + height, revolutions + pitch, height + pitch,
// spiral (flat; the pitch is the radial growth per turn). Taper angle widens (+) / narrows (-) the coil.
// On-canvas handles (manipulators/coil.js): height arrow along the axis, diameter knob.
import { opField } from './common.js';

// coil type of a coil written before Stage 2E (no coilType): a height wins over the revolutions
export const coilType = (f) => f.coilType || (f.height != null && f.height !== '' ? 'heightPitch' : 'revPitch');
const uses = (f, k) => ({ turns: ['revHeight', 'revPitch', 'spiral'], height: ['revHeight', 'heightPitch'], pitch: ['revPitch', 'heightPitch', 'spiral'] }[k].includes(coilType(f)));

export default {
  coil: {
    title: 'COIL', icon: 'coil',
    defaults: () => ({ coilType: 'revHeight', shape: 'circle', sectionPosition: 'center', diameter: '20', pitch: '5', turns: '5', height: '25', section: '2', position: ['0', '0', '0'], direction: ['0', '0', '1'], operation: 'new' }),
    fields: [
      { key: 'plane', type: 'plane', label: 'Base plane', nullable: true, tip: 'Optional: the coil stands on this plane / flat face (axis = its normal). Clear it to type an axis.' },
      { key: 'position', type: 'point', label: 'Centre' },
      { key: 'direction', type: 'vec3', label: 'Axis', show: (f) => !f.plane },
      { key: 'flip', type: 'check', label: 'Flip axis' },
      { key: 'coilType', type: 'seg', label: 'Type', value: coilType, options: [['revHeight', 'Rev + H'], ['revPitch', 'Rev + P'], ['heightPitch', 'H + P'], ['spiral', 'Spiral']],
        tip: 'Revolutions and height / revolutions and pitch / height and pitch / flat spiral' },
      { key: 'diameter', type: 'expr', label: 'Diameter' },
      { key: 'turns', type: 'expr', label: 'Revolutions', show: (f) => uses(f, 'turns') },
      { key: 'height', type: 'expr', label: 'Height', show: (f) => uses(f, 'height') },
      { key: 'pitch', type: 'expr', label: (f) => (coilType(f) === 'spiral' ? 'Pitch (radial)' : 'Pitch'), show: (f) => uses(f, 'pitch') },
      { key: 'angle', type: 'expr', label: 'Taper angle', show: (f) => coilType(f) !== 'spiral', placeholder: '0°' },
      { key: 'shape', type: 'seg', label: 'Section', options: [['circle', 'Circle'], ['square', 'Square'], ['triangle', 'Tri (ext)'], ['triangleInt', 'Tri (int)']] },
      { key: 'sectionPosition', type: 'seg', label: 'Position', options: [['inside', 'Inside'], ['center', 'On centre'], ['outside', 'Outside']] },
      { key: 'section', type: 'expr', label: 'Section size' },
      { key: 'leftHand', type: 'check', label: 'Left-handed' }, opField,
    ],
    // switching the coil type: fill the inputs the new type needs from the current shape of the coil
    onChange(dlg) {
      const f = dlg.f, t = coilType(f);
      if (dlg._lastCoil !== undefined && dlg._lastCoil !== t) {
        const ev = (x) => dlg.app.evalExpr(x);
        const P = ev(f.pitch ?? 5), N = ev(f.turns ?? 5), H = ev(f.height ?? '');
        const r3 = (v) => String(+(+v).toFixed(3));
        if (uses(f, 'height') && (f.height == null || f.height === '') && Number.isFinite(P * N)) f.height = r3(P * N);
        if (uses(f, 'turns') && (f.turns == null || f.turns === '') && Number.isFinite(H / P)) f.turns = r3(H / P);
        if (uses(f, 'pitch') && (f.pitch == null || f.pitch === '')) f.pitch = '5';
      }
      const changed = dlg._lastCoil !== undefined && dlg._lastCoil !== t;
      dlg._lastCoil = t;
      return changed;
    },
    markers: (dlg) => { if (dlg._lastCoil === undefined) dlg._lastCoil = coilType(dlg.f); return []; },
    note: 'Section position puts the section inside, on or outside the coil diameter (Cut + On centre on a cylinder of the same ⌀ makes a groove).',
  },
};
