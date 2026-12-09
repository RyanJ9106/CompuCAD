// Loft sections: a list field (./list.js) of section rows ({sketch, profiles} | {faces} | {point}), in loft
// order, with ▲ ▼ ✕ per row. Sub-field: `section` (./section.js). While no row is active ("+ Add section"), a
// click on a profile / flat face / point adds a section; a profile of a sketch that already has a section is
// added to (or, when picked again, removed from) that section instead, and a picked face / point removes its
// section.
//
// Schema options: the list options (fields, addLabel, rowLabel, empty, ...).
import list, { listState } from './list.js';
import { sameFace } from '../../selection.js';
import { samePoint, toggleProfile } from './section.js';

const rowsOf = (dlg, fd) => (Array.isArray(dlg.f[fd.key]) ? dlg.f[fd.key] : (dlg.f[fd.key] = []));

export default {
  select: true,
  full: true,
  control: (dlg, fd, wrap) => list.control(dlg, fd, wrap),
  summary(dlg, fd) { const k = rowsOf(dlg, fd).length; return `${k} section${k === 1 ? '' : 's'}`; },
  clear: (dlg, fd) => list.clear(dlg, fd),
  pickMode: (dlg, fd) => list.pickMode(dlg, fd),
  highlights: (dlg, fd, out) => list.highlights(dlg, fd, out),
  pick(dlg, fd, hit, e) {
    const rows = rowsOf(dlg, fd);
    const s = listState(dlg, fd);
    if (s.row < 0 || s.row >= rows.length) {
      if (hit.kind === 'profile') {
        const k = rows.findIndex((r) => r.sketch === hit.sketch && !r.faces);
        if (k >= 0) {
          if (!toggleProfile(dlg.app, rows[k], hit)) rows.splice(k, 1);   // its last profile picked again: drop the section
          return true;
        }
      }
      if (hit.kind === 'face') {
        const k = rows.findIndex((r) => r.faces && (r.faces.items || []).some((it) => sameFace(it, hit.info)));
        if (k >= 0) { rows.splice(k, 1); return true; }
      }
      if (hit.kind === 'point') {   // a point section picked again: drop it
        const k = rows.findIndex((r) => samePoint(dlg.app, r, hit));
        if (k >= 0) { rows.splice(k, 1); return true; }
      }
    }
    return list.pick(dlg, fd, hit, e);
  },
};
