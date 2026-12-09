// Sketch profiles (regions); for extrude also planar body faces (f.faces).
// Schema options:
//   faces: true   planar body faces may be picked too (Revolve / Sweep); Extrude always allows them
//   multiSketch: true -> a profile picked in another sketch that is coplanar with f.sketch is added as
//   {sketch, sample, area, centroid} (see cad/core/profiles.py) instead of replacing the selection; a pick in a
//   sketch that is not coplanar is rejected with a toast. Without it, picking in another sketch starts over.
import { activeField, count as n } from '../util.js';
import { faceItem, profileItem, profileSample, sameFace, sameProfile } from '../../selection.js';

const itemSketch = (f, it) => (it && !Array.isArray(it) && it.sketch) || f.sketch;

function coplanar(app, a, b) {
  const sk = app.payload && app.payload.sketches;
  const pa = sk && sk[a] && sk[a].plane, pb = sk && sk[b] && sk[b].plane;
  if (!pa || !pb) return false;
  const na = pa.normal, nb = pb.normal;
  const dot = na[0] * nb[0] + na[1] * nb[1] + na[2] * nb[2];
  if (Math.abs(dot) < 1 - 1e-9) return false;
  const gap = (pb.origin[0] - pa.origin[0]) * na[0] + (pb.origin[1] - pa.origin[1]) * na[1] + (pb.origin[2] - pa.origin[2]) * na[2];
  return Math.abs(gap) < 1e-6 * Math.max(1, Math.hypot(...pa.origin), Math.hypot(...pb.origin));
}

export default {
  select: true,
  summary(dlg) {
    const f = dlg.f, app = dlg.app;
    const sk = app.project.features.find((x) => x.id === f.sketch);
    const nm = sk ? (sk.name || sk.id) : 'no sketch';
    const nf = n(f.faces && f.faces.items);
    if (nf && !Array.isArray(f.profiles)) return `${nf} body face${nf === 1 ? '' : 's'}`;
    let base;
    if (f.profiles === 'auto' || !f.profiles) base = `Auto — ${nm}`;
    else {
      const sks = new Set(f.profiles.map((it) => itemSketch(f, it)));
      base = `${n(f.profiles)} profile${n(f.profiles) === 1 ? '' : 's'} — ${sks.size > 1 ? sks.size + ' sketches' : nm}`;
    }
    return nf ? `${base} + ${nf} face(s)` : base;
  },
  clear(dlg) { const f = dlg.f; f.profiles = 'auto'; delete f.faces; },
  pickMode: (dlg) => ({ profiles: true, faces: dlg.type === 'extrude' || !!activeField(dlg).faces }),
  pick(dlg, fd, hit) {
    const f = dlg.f, app = dlg.app;
    if (hit.kind === 'face' && (dlg.type === 'extrude' || fd.faces)) {
      if (hit.info.t !== 'plane') { app.toast(dlg.type === 'extrude' ? 'Only flat faces can be extruded — use Press Pull (Q) for curved faces' : 'Only flat faces can be used as a profile', 'err'); return false; }
      f.faces = f.faces || { items: [] };
      const items = f.faces.items;
      const k = items.findIndex((it) => sameFace(it, hit.info));
      if (k >= 0) items.splice(k, 1); else items.push(faceItem(hit));
      if (!items.length) { delete f.faces; if (f.profiles === 'none') f.profiles = 'auto'; }
      else if (f.profiles === 'auto') f.profiles = 'none';
      return true;
    }
    if (hit.kind !== 'profile') return false;
    if (f.profiles === 'none') f.profiles = 'auto';
    const list = Array.isArray(f.profiles) && f.profiles.length ? f.profiles : null;
    const other = !!(list && f.sketch && hit.sketch !== f.sketch);
    if (other && fd && fd.multiSketch) {
      if (!coplanar(app, f.sketch, hit.sketch)) {
        app.toast('Profiles must lie in one plane — that sketch is not coplanar with the selected profiles', 'err');
        return false;
      }
    } else if (other || !list) { f.sketch = hit.sketch; f.profiles = []; }
    const k = f.profiles.findIndex((s) => itemSketch(f, s) === hit.sketch && sameProfile(s, hit.sample));
    if (k >= 0) f.profiles.splice(k, 1);
    else {
      const it = profileItem(hit, app.payload && app.payload.sketches);
      if (hit.sketch !== f.sketch) it.sketch = hit.sketch;
      f.profiles.push(it);
    }
    if (!f.profiles.length) f.profiles = 'auto';
    else if (!f.profiles.some((s) => itemSketch(f, s) === f.sketch)) {
      // the main sketch lost its last profile: the first remaining item's sketch becomes the main one
      const ns = itemSketch(f, f.profiles[0]);
      f.profiles = f.profiles.map((s) => {
        const sid = itemSketch(f, s);
        if (sid !== ns) return { ...s, sketch: sid };
        const { sketch, ...rest } = s;  // eslint-disable-line no-unused-vars
        return rest;
      });
      f.sketch = ns;
    }
    return true;
  },
  highlights(dlg, fd, out) {
    const f = dlg.f, app = dlg.app;
    if (Array.isArray(f.profiles)) f.profiles.forEach((s) => { const h = app.matchProfile(itemSketch(f, s), profileSample(s)); if (h) out.push(h); });
    if (f.profiles === 'auto' && f.sketch && !(f.faces && f.faces.items.length)) app.autoProfiles(f.sketch).forEach((h) => out.push(h));
    if (f.faces) f.faces.items.forEach((it) => { const h = app.matchFace(it); if (h) out.push(h); });
  },
};
