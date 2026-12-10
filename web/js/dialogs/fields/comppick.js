// Component list picked on the canvas (Stage 5A rigid group): clicking a body adds its component, clicking one
// already listed removes it. f[key] = [component ids].
export default {
  select: true,
  summary(dlg, fd) {
    const v = dlg.f[fd.key] || [];
    const comps = dlg.app.project.components || {};
    return v.length ? v.map((c) => (c === '' ? 'Root' : (comps[c] && comps[c].name) || c)).join(', ') : 'Select components';
  },
  clear(dlg, fd) { dlg.f[fd.key] = []; },
  pickMode() { return { faces: true, bodies: true }; },
  pick(dlg, fd, hit) {
    if (!hit || !hit.bodyId) return false;
    const c = dlg.app.bodyComp(hit.bodyId);
    const v = dlg.f[fd.key] = dlg.f[fd.key] || [];
    const i = v.indexOf(c);
    if (i >= 0) v.splice(i, 1); else v.push(c);
    return true;
  },
  highlights(dlg, fd, out) {
    const v = new Set(dlg.f[fd.key] || []);
    for (const b of (dlg.app.payload && dlg.app.payload.bodies) || []) if (v.has(dlg.app.bodyComp(b.id))) out.push({ kind: 'body', bodyId: b.id });
  },
};
