// A single body id.
export default {
  select: true,
  summary(dlg, fd) { const f = dlg.f; return f[fd.key] ? dlg.app.bodyName(f[fd.key]) : 'Select a body'; },
  clear(dlg, fd) { dlg.f[fd.key] = null; },
  pickMode: () => ({ bodies: true }),
  pick(dlg, fd, hit) {
    if (hit.bodyId) dlg.f[fd.key] = hit.bodyId;
    return true;
  },
  highlights(dlg, fd, out) { const f = dlg.f; if (f[fd.key]) out.push({ kind: 'body', bodyId: f[fd.key] }); },
};
