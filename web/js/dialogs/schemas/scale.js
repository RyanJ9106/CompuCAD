// Dialog schema: Scale.
//   bodies (required), factor | nonUniform + factors [x, y, z] (all > 0), origin = scale point
//   (F5 point field: pick a vertex / circle centre / sketch point / origin, or type X Y Z), copy.

export default {
  scale: {
    title: 'SCALE', icon: 'scale',
    defaults: () => ({ bodies: [], factor: '1', origin: ['0', '0', '0'], nonUniform: false, factors: ['1', '1', '1'] }),
    fields: [
      { key: 'bodies', type: 'bodies', label: 'Bodies' },
      { key: 'origin', type: 'point', label: 'Point' },
      { key: 'nonUniform', type: 'check', label: 'Non-uniform' },
      { key: 'factor', type: 'expr', label: 'Scale factor', show: (f) => !f.nonUniform },
      { key: 'factors', type: 'vec3', label: 'Factors X/Y/Z', show: (f) => f.nonUniform },
      { key: 'copy', type: 'check', label: 'Create copy' },
    ],
    note: 'E.g. 1.004 to compensate PETG / ABS shrinkage. Factors must be > 0 (use Mirror to flip).',
  },
};
