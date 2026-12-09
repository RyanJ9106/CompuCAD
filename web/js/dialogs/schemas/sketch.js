// Dialog schema: Create Sketch (pick a plane / face; no feature of its own).

export default {
  sketch_new: {
    title: 'CREATE SKETCH', icon: 'sketch', noFeature: true,
    fields: [{ key: 'plane', type: 'plane', label: 'Plane / Face' }],
    note: 'Pick an origin plane (XY / XZ / YZ), a construction plane or a planar face of a body.',
  },
};
