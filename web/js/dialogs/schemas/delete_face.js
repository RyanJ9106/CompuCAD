// Dialog schema: Delete Face.

export default {
  delete_face: {
    title: 'DELETE FACE', icon: 'delete_face',
    defaults: () => ({ faces: { items: [] } }),
    fields: [{ key: 'faces', type: 'faces', label: 'Faces' }],
    note: 'Removes holes, fillets, chamfers, bosses or text and heals the body (great for imported STEP parts). '
      + 'Select every face of the feature (e.g. a boss side and its top); a face the neighbours cannot close over '
      + '(like the top of a plain box) is an error.',
  },
};
