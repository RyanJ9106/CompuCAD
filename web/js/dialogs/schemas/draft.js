// Dialog schema: Draft (Solid > Modify > Draft).
//   draftType fixed (the pull-direction plane is the neutral plane) | parting (partingTool = plane / planar face
//   is the neutral plane); plane = pull direction (its normal; flip reverses it); faces = faces to tilt;
//   sides one | two (angle above, angle2 below the neutral plane) | symmetric; angle in (-89°, 89°), not 0;
//   tangentChain (default on) also drafts faces tangent to a picked face.
const parting = (f) => f.draftType === 'parting';

export default {
  draft: {
    title: 'DRAFT', icon: 'draft',
    defaults: () => ({ draftType: 'fixed', faces: { items: [] }, plane: 'XY', angle: '3', sides: 'one', tangentChain: true }),
    fields: [
      { key: 'draftType', type: 'seg', label: 'Type', options: [['fixed', 'Fixed plane'], ['parting', 'Parting line']] },
      { key: 'plane', type: 'plane', label: 'Pull direction' },
      { key: 'partingTool', type: 'object', label: 'Parting tool', accept: ['plane', 'face'], show: parting },
      { key: 'faces', type: 'faces', label: 'Faces' },
      { key: 'flip', type: 'check', label: 'Flip pull direction' },
      { key: 'tangentChain', type: 'check', label: 'Tangent chain' },
      { key: 'sides', type: 'seg', label: 'Draft side', options: [['one', 'One side'], ['two', 'Two side'], ['symmetric', 'Symmetric']] },
      { key: 'angle', type: 'expr', label: 'Angle (°)' },
      { key: 'angle2', type: 'expr', label: 'Angle 2 (°)', placeholder: 'angle', show: (f) => f.sides === 'two' },
    ],
    note: 'The neutral plane keeps its size; picked faces tilt by the angle. Two side / Symmetric split the faces at '
      + 'the neutral plane and tilt each half away from it. Tangent chain drafts faces that blend into a picked face '
      + '(fillets) too. Use Split Face to draft only part of a face. Drag the ring to change the angle.',
  },
};
