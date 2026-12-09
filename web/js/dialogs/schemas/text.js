// Dialog schema: Text (emboss / engrave).

export default {
  text: {
    title: 'TEXT (EMBOSS / ENGRAVE)', icon: 'text',
    defaults: () => ({ plane: 'XY', text: 'Text', size: '8', depth: '1', position: ['0', '0'], angle: '0', font: 'Arial', halign: 'center', operation: 'join' }),
    fields: [
      { key: 'plane', type: 'plane', label: 'Plane / Face' },
      { key: 'text', type: 'text', label: 'Text' },
      { key: 'size', type: 'expr', label: 'Height' }, { key: 'depth', type: 'expr', label: 'Depth' },
      { key: 'position', type: 'vec2', label: 'Position U/V' }, { key: 'angle', type: 'expr', label: 'Angle (°)' },
      { key: 'halign', type: 'seg', label: 'Align', options: [['left', 'Left'], ['center', 'Centre'], ['right', 'Right']] },
      { key: 'font', type: 'text', label: 'Font' }, { key: 'bold', type: 'check', label: 'Bold' },
      { key: 'operation', type: 'select', label: 'Operation', options: [['join', 'Emboss (join)'], ['cut', 'Engrave (cut)'], ['new', 'New Body']] },
      { key: 'flip', type: 'check', label: 'Flip direction' },
    ],
    note: 'Position is measured on the plane from the projection of the origin. For FDM keep strokes ≥ 0.8 mm and use bold fonts.',
  },
};
