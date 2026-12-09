// Dialog schema: Thicken (Solid > Create > Thicken).
//   faces (tangentChain adds the faces tangent to a picked one), thickness (+ outwards along the face normal,
//   − into the body; flip reverses), direction one | symmetric, kind sharp | rounded,
//   operation new (default) | join | cut | intersect; targets / allowConsume as for other features.
import { OPS, consumeField } from './common.js';

export default {
  thicken: {
    title: 'THICKEN', icon: 'thicken',
    defaults: () => ({ faces: { items: [] }, thickness: '2', direction: 'one', kind: 'sharp', tangentChain: true, operation: 'new' }),
    fields: [
      { key: 'faces', type: 'faces', label: 'Faces' },
      { key: 'tangentChain', type: 'check', label: 'Tangent chain' },
      { key: 'thickness', type: 'expr', label: 'Thickness' },
      { key: 'direction', type: 'seg', label: 'Direction', options: [['one', 'One side'], ['symmetric', 'Symmetric']] },
      { key: 'flip', type: 'check', label: 'Flip side', show: (f) => f.direction !== 'symmetric' },
      { key: 'kind', type: 'seg', label: 'Thicken type', options: [['sharp', 'Sharp'], ['rounded', 'Rounded']] },
      { key: 'operation', type: 'select', label: 'Operation', options: OPS },
      consumeField,
    ],
    note: 'Turns faces into a solid skin of the given thickness, e.g. a cylinder side into a tube or a curved top into '
      + 'a cover plate. + grows out of the body, − into it (or Flip). Drag the arrow to change the thickness.',
  },
};
