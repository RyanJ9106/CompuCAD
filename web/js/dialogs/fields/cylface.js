// Thread: one cylindrical body face ("Faces"), stored as a face item (selection.js faceItem) under
// fd.key (default 'face'); the backend re-finds it on rebuild and takes axis / radius / length / internal from
// it, so the thread follows the face when the part changes.
// On pick the ISO size is detected (external: major Ø; internal: tap drill / minor Ø) and written to f.size;
// the legacy absolute keys (position / direction / diameter / pitch / internal) are removed.
// Schema options: key (default 'face').
import { faceItem, sameFace } from '../../selection.js';
import { detectSize, isoTable } from '../iso.js';

const keyOf = (fd) => (fd && fd.key) || 'face';
const LEGACY = ['position', 'direction', 'diameter', 'pitch', 'internal', '_cyl', '_cylPicked'];

// is the picked cylinder face internal (a hole: the surface normal at the clicked point points to the axis)?
// Uses the clicked point and the mesh normal there (the face's info.p is its centroid, which lies on the axis
// of a full cylinder).
export function faceIsInternal(hit) {
  const info = hit.info || {}, o = info.o, ax = info.axis;
  const q = hit.point ? [hit.point.x, hit.point.y, hit.point.z] : info.p;
  const n = hit.nrm ? [hit.nrm.x, hit.nrm.y, hit.nrm.z] : info.n;
  if (!o || !ax || !n || !q) return false;
  const t = (q[0] - o[0]) * ax[0] + (q[1] - o[1]) * ax[1] + (q[2] - o[2]) * ax[2];
  const radial = [0, 1, 2].map((k) => q[k] - (o[k] + ax[k] * t));
  return radial[0] * n[0] + radial[1] * n[1] + radial[2] * n[2] < 0;
}

export default {
  select: true,
  summary(dlg, fd) {
    const it = dlg.f[keyOf(fd)];
    if (!it) return 'Select a cylindrical face';
    const d = Number.isFinite(it.r) ? ` ⌀${(2 * it.r).toFixed(2)}` : '';
    return `${it.internal ? 'Hole' : 'Shaft'} face${d}`;
  },
  clear(dlg, fd) { dlg.f[keyOf(fd)] = null; },
  pickMode: () => ({ faces: true }),
  pick(dlg, fd, hit) {
    const f = dlg.f, app = dlg.app, k = keyOf(fd);
    if (hit.kind !== 'face' || !hit.info) return false;
    if (hit.info.t !== 'cylinder') { app.toast('Pick a cylindrical face (a shaft or a hole)', 'err'); return false; }
    if (f[k] && sameFace(f[k], hit.info)) { f[k] = null; return true; }
    const it = faceItem(hit);
    const internal = faceIsInternal(hit);
    if (internal) it.internal = true;   // UI label only (the backend re-derives it from the face)
    f[k] = it;
    for (const x of LEGACY) delete f[x];
    if (Number.isFinite(hit.info.r)) {
      const s = detectSize(2 * hit.info.r, internal, isoTable());
      if (s) f.size = s;
      else { delete f.size; app.toast(`No ISO metric size fits ⌀${(2 * hit.info.r).toFixed(3)} – choose a size`, 'err'); }
    }
    return true;
  },
  highlights(dlg, fd, out) {
    const it = dlg.f[keyOf(fd)];
    if (it) { const h = dlg.app.matchFace(it); if (h) out.push(h); }
  },
};
