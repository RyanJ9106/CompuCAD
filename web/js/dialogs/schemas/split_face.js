// Dialog schema: Split Face (Solid > Modify > Split Face).
//   faces = faces to split; toolType 'object' -> tool (plane / face / body, F5 object ref) |
//   'sketch' -> sketch + entities (sketch curves, open or closed; [] = every curve of the sketch).
//   splitType surface (default) | vector (sketch curves pushed along `direction`, default the sketch normal) |
//   closest (sketch curves projected onto the faces). extendTool (default on) grows a finite tool across the faces.
// The body keeps its volume; only its faces are divided (set up a draft / press pull on part of a face).
const bySketch = (f) => f.toolType === 'sketch';

export default {
  split_face: {
    title: 'SPLIT FACE', icon: 'split_face',
    defaults: () => ({ faces: { items: [] }, toolType: 'object', tool: null, splitType: 'surface', extendTool: true }),
    fields: [
      { key: 'faces', type: 'faces', label: 'Faces to split' },
      { key: 'toolType', type: 'seg', label: 'Splitting tool', options: [['object', 'Plane / face / body'], ['sketch', 'Sketch curves']] },
      { key: 'tool', type: 'object', label: 'Splitting tool', accept: ['plane', 'face', 'body'], show: (f) => !bySketch(f) },
      { key: 'curves', type: 'curves', label: 'Sketch curves', closed: true, show: bySketch },
      { key: 'splitType', type: 'seg', label: 'Split type', show: bySketch,
        options: [['surface', 'Split with surface'], ['vector', 'Along vector'], ['closest', 'Closest point']] },
      { key: 'direction', type: 'axis2', label: 'Direction', show: (f) => bySketch(f) && f.splitType === 'vector' },
      { key: 'extendTool', type: 'check', label: 'Extend splitting tool' },
    ],
    note: 'Divides faces without changing the solid, e.g. to draft or press-pull only part of a face. '
      + 'Sketch curves: Split with surface extrudes them along the sketch normal, Along vector along the chosen direction, '
      + 'Closest point projects them onto the faces.',
  },
};
