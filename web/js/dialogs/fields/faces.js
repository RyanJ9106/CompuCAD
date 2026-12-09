// Body faces (f[key].items = face items, see selection.js; key defaults to 'faces'), toggled by clicking.
// Schema options: max: 1 -> a single face (a new pick replaces it); empty: summary text when nothing is picked.
import { count as n } from '../util.js';
import { faceItem, sameFace } from '../../selection.js';

const keyOf = (fd) => (fd && fd.key) || 'faces';

export default {
  select: true,
  summary(dlg, fd) {
    const v = dlg.f[keyOf(fd)], k = n(v && v.items);
    return !k && fd && fd.empty ? fd.empty : `${k} face(s)`;
  },
  clear(dlg, fd) { dlg.f[keyOf(fd)] = { items: [] }; },
  pickMode: () => ({ faces: true }),
  pick(dlg, fd, hit) {
    const f = dlg.f, key = keyOf(fd);
    if (hit.kind !== 'face') return false;
    if (!f[key] || !Array.isArray(f[key].items)) f[key] = { items: [] };
    const items = f[key].items;
    const k = items.findIndex((it) => sameFace(it, hit.info));
    if (k >= 0) items.splice(k, 1);
    else {
      if (fd && fd.max && items.length >= fd.max) items.splice(0, items.length - fd.max + 1);
      items.push(faceItem(hit));
    }
    return true;
  },
  highlights(dlg, fd, out) {
    const v = dlg.f[keyOf(fd)], app = dlg.app;
    if (v && Array.isArray(v.items)) v.items.forEach((it) => { const h = app.matchFace(it); if (h) out.push(h); });
  },
};
