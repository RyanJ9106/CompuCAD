// Dialog schema: Remove Body.

export default {
  remove: {
    title: 'REMOVE BODY', icon: 'remove', defaults: () => ({ bodies: [] }),
    fields: [{ key: 'bodies', type: 'bodies', label: 'Bodies' }],
  },
};
