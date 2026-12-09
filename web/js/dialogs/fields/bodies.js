// List of body ids, toggled by clicking bodies.
import { count as n } from '../util.js';

export default {
  select: true,
  summary(dlg, fd) { const f = dlg.f, app = dlg.app; return n(f[fd.key]) ? f[fd.key].map((b) => app.bodyName(b)).join(', ') : 'Select bodies'; },
  clear(dlg, fd) { dlg.f[fd.key] = []; },
  pickMode: () => ({ bodies: true }),
  pick(dlg, fd, hit) {
    const f = dlg.f;
    if (!hit.bodyId) return false;
    const list = f[fd.key] = f[fd.key] || [];
    const k = list.indexOf(hit.bodyId);
    if (k >= 0) list.splice(k, 1); else list.push(hit.bodyId);
    if (fd.key === 'bodies' && list.length) f.features = [];
    return true;
  },
  highlights(dlg, fd, out) { (dlg.f[fd.key] || []).forEach((b) => out.push({ kind: 'body', bodyId: b })); },
};
