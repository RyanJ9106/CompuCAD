// Dialog schema: Sweep (Type Single path / Path + Guide rail, Profile, Path, Guide rail, Chain selection,
// Distance 0..1, Taper angle, Twist angle, Profile scaling, Orientation, Operation). Backend: cad/features/sweep.py
// (requires a path, checks that the path / rail curves form one chain, places the profile on the path, errors for
// a profile parallel to the path, warns when the result intersects itself or the path had to be moved to the
// profile). Drag handles: manipulators/sweep.js (a distance arrow at the end of each swept side).
import { opField, lastSketch, defaultOp } from './common.js';
import { sweepSides } from '../../manipulators/sweep.js';

const rail = (f) => (f.sweepType || (f.rail ? 'rail' : 'single')) === 'rail';
const perpendicular = (f) => (f.orientation || 'perpendicular') === 'perpendicular';
const set = (v) => v != null && v !== '';
// Distance 2 only exists when the profile sits in the middle of the path (the sweep goes both ways); before the
// first preview a stored distance2 decides
const twoSides = (f) => { const n = sweepSides(f.id); return n ? n === 2 : set(f.distance2); };

export default {
  sweep: {
    title: 'SWEEP', icon: 'sweep',
    defaults: (app) => ({ sketch: lastSketch(app), profiles: 'auto', path: null, sweepType: 'single', chain: true,
      distance: '1', orientation: 'perpendicular', operation: defaultOp(app) }),
    fields: [
      { key: 'sweepType', type: 'seg', label: 'Type', options: [['single', 'Single path'], ['rail', 'Path + Guide rail']] },
      { key: 'profiles', type: 'profiles', label: 'Profile', faces: true },
      { key: 'path', type: 'path', label: 'Path', edges: true },
      { key: 'rail', type: 'path', label: 'Guide rail', edges: true, noun: 'rail', show: rail,
        tip: 'The rail sets how the profile turns (it always points from the path to the rail) and, with Scale / Stretch, its size.' },
      { key: 'chain', type: 'check', label: 'Chain selection', tip: 'Picking a curve or edge also adds the ones that continue it tangentially.' },
      { key: 'distance', type: 'expr', label: (f) => (twoSides(f) ? 'Distance 1' : 'Distance'),
        tip: 'Fraction of the path swept from the profile: 0 < d <= 1 (1 = to the end of the path).' },
      { key: 'distance2', type: 'expr', label: 'Distance 2', show: twoSides,
        tip: 'The profile is in the middle of the path: fraction of the other side swept, 0 <= d <= 1.' },
      { key: 'taper', type: 'expr', label: 'Taper angle (°)', show: (f) => !rail(f),
        tip: '+ shrinks the profile along the path, − grows it.' },
      { key: 'twist', type: 'expr', label: 'Twist angle (°)', show: (f) => !rail(f) && perpendicular(f),
        tip: 'Total turn of the profile about the path (right-hand rule about the sweep direction).' },
      { key: 'profileScaling', type: 'seg', label: 'Profile scaling', show: rail,
        options: [['scale', 'Scale'], ['stretch', 'Stretch'], ['none', 'None']],
        tip: 'Scale: the whole profile follows the path–rail distance. Stretch: only towards the rail. None: the rail only turns it.' },
      { key: 'orientation', type: 'seg', label: 'Orientation', options: [['perpendicular', 'Perpendicular'], ['parallel', 'Parallel']] },
      { key: 'frenet', type: 'check', label: 'Frenet (helix-like)', show: (f) => perpendicular(f) && !rail(f) },
      { key: 'transition', type: 'select', label: 'Corners', options: [['right', 'Sharp'], ['round', 'Round'], ['transformed', 'Transformed']] },
      opField,
    ],
    // switching Type drops the other type's inputs: Single path -> no rail (the backend would keep using it);
    // Path + Guide rail -> no taper / twist (hidden, the rail sets size and turn)
    onChange: (dlg) => {
      const f = dlg.f;
      let changed = false;
      if (f.sweepType === 'single' && f.rail) { f.rail = null; changed = true; }
      if (f.sweepType === 'rail') for (const k of ['taper', 'twist']) if (set(f[k])) { delete f[k]; changed = true; }
      return changed;
    },
    note: 'Path: click sketch curves or body edges (click again to remove). Chain selection adds the curves that '
      + 'continue tangentially. The profile may sit at either end of the path, in the middle of it (Distance 1 / 2 '
      + 'per side), or away from it (the path is then moved to start at the profile, with a warning). '
      + 'Drag the arrows at the sweep ends to change the distance.',
  },
};
