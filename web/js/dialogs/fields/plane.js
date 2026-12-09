// Plane reference: origin plane name, construction plane {ref:'plane', id} or planar face {ref:'face', ...}.
// In a dialog without a feature (Create Sketch) a pick immediately creates the sketch.
import { facePlaneSpec } from '../../selection.js';

function planeLabel(p) {
  if (!p) return 'Select plane';
  if (typeof p === 'string') return `${p} plane`;
  if (p.ref === 'face') return 'Face of ' + (p.body || 'body');
  if (p.ref === 'plane') return 'Plane ' + p.id;
  if (p.ref) return `${p.ref} plane` + (p.offset ? ` +${p.offset}` : '');
  return 'Custom plane';
}

export default {
  select: true,
  summary(dlg, fd) { return planeLabel(dlg.f[fd.key]); },
  // schema option nullable: ✕ clears the value ("Select plane") instead of resetting it to the XY plane
  clear(dlg, fd) { dlg.f[fd.key] = fd.nullable ? null : 'XY'; },
  pickMode: () => ({ planes: true, faces: true }),
  pick(dlg, fd, hit) {
    const f = dlg.f, app = dlg.app;
    if (hit.kind === 'plane') f[fd.key] = hit.name ? hit.name : { ref: 'plane', id: hit.id };
    else if (hit.kind === 'face' && hit.info.t === 'plane') f[fd.key] = facePlaneSpec(hit);
    else { app.toast('Pick a planar face or a plane', 'err'); return false; }
    if (dlg.def.noFeature) { app.createSketchOn(f[fd.key]); return false; }
    return true;
  },
  highlights(dlg, fd, out) {
    const p = dlg.f[fd.key];
    if (typeof p === 'string') out.push({ kind: 'plane', name: p });
    else if (p && p.ref === 'plane') out.push({ kind: 'plane', id: p.id });
    else if (p && p.ref === 'face') { const h = dlg.app.matchFace({ p: p.point, n: p.normal }); if (h) out.push(h); }
  },
};
