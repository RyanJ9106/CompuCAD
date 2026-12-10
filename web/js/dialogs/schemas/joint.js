// Dialog schemas: Joint, As-built Joint, Rigid Group (Stage 5A assembly items, kept in project.joints /
// project.rigidGroups, not in the timeline: `assembly: true`, opened by App.openAssemblyDialog in joints.js) and
// the Joint Origin timeline feature (backend: cad/assembly/joints.py).
// Joint: pick a snap point on component 1 (it moves), then on component 2; component 1 glides onto component 2
// (animated preview). Motion type buttons, alignment (flip, angle about Z, offset in component 2's joint frame),
// the motion axis for revolute / slider / cylindrical, one value per free DOF and a play button.
// As-built joint: component 1 is only clicked (it keeps where it is), the joint origin is picked on component 2.
import { JOINT_TYPES } from '../../joints.js';

const AXIS_TYPES = ['revolute', 'slider', 'cylindrical'];
const motionFields = [
  { key: 'type', type: 'seg', label: 'Motion', options: JOINT_TYPES },
  { key: 'axis', type: 'seg', label: 'Axis', options: [['z', 'Z'], ['x', 'X'], ['y', 'Y']], show: (f) => AXIS_TYPES.includes(f.type) },
  { key: 'value', type: 'jointmotion', label: 'Position' },
  { key: 'limits', type: 'jointlimits', label: 'Limits' },   // 5B
];

// a revolute / slider between two edge midpoints usually turns / slides along the edge (joint X): default the axis
// to X when both origins are edge midpoints and the axis was never chosen
function onChange(dlg) {
  const f = dlg.f;
  if (f.axis == null && AXIS_TYPES.includes(f.type) && f.a && f.a.origin && f.b && f.b.origin && f.a.origin.kind === 'edge_mid' && f.b.origin.kind === 'edge_mid') {
    f.axis = 'x';
    return true;
  }
  return false;
}

const NOTE = 'A joint positions component 1 on component 2: their joint origins meet (faces mate face to face; Flip turns component 1 over). '
  + 'The joint leaves the free motion of its type open (Revolute: one rotation, Slider: one slide, ...). '
  + 'Joints change placements only: the parts themselves are not rebuilt.';

export default {
  joint: {
    title: 'JOINT', icon: 'joint', assembly: true, note: NOTE, onChange,
    fields: [
      { key: 'a', type: 'jointorigin', label: 'Component 1 (moves)', side: true, other: 'b', next: 'b' },
      { key: 'b', type: 'jointorigin', label: 'Component 2', side: true, other: 'a' },
      ...motionFields.slice(0, 2),
      { key: 'flip', type: 'check', label: 'Flip' },
      { key: 'angle', type: 'expr', label: 'Angle', def: '0' },
      { key: 'offset', type: 'vec3', label: 'Offset X / Y / Z' },
      motionFields[2],
      motionFields[3],
    ],
  },
  joint_asbuilt: {
    title: 'AS-BUILT JOINT', icon: 'joint_asbuilt', assembly: true, onChange,
    note: 'An as-built joint keeps both components where they are now and only adds the motion about the joint origin picked on component 2.',
    fields: [
      { key: 'a', type: 'jointorigin', label: 'Component 1 (moves)', side: true, other: 'b', next: 'b', componentOnly: true },
      { key: 'b', type: 'jointorigin', label: 'Joint origin (component 2)', side: true, other: 'a' },
      ...motionFields,
    ],
  },
  rigid_group: {
    title: 'RIGID GROUP', icon: 'rigid_group', assembly: true,
    note: 'Components in a rigid group keep their current positions relative to each other: moving one moves all.',
    fields: [{ key: 'components', type: 'comppick', label: 'Components' }],
  },
  motion_link: {
    title: 'MOTION LINK', icon: 'motion_link', assembly: true,
    note: 'A motion link makes one joint motion follow another: B = A x ratio + offset (a gear pair is ratio 2, a rack and pinion converts degrees to mm). '
      + 'The driven motion cannot be moved on its own any more; links must not form a loop.',
    fields: [
      { key: 'a', type: 'jointkey', label: 'A (drives)' },
      { key: 'b', type: 'jointkey', label: 'B (driven)' },
      { key: 'ratio', type: 'expr', label: 'Ratio', def: '1' },
      { key: 'offset', type: 'expr', label: 'Offset', def: '0' },
    ],
  },
  joint_origin: {
    title: 'JOINT ORIGIN', icon: 'joint_origin',
    note: 'A named frame on a component for joints where no face centre, circle centre, edge midpoint or vertex is in the right place.',
    defaults: () => ({ origin: null, offset: ['0', '0', '0'], angle: '0' }),
    fields: [
      { key: 'origin', type: 'jointorigin', label: 'Origin' },
      { key: 'offset', type: 'vec3', label: 'Offset X / Y / Z' },
      { key: 'angle', type: 'expr', label: 'Angle', def: '0' },
    ],
  },
};
