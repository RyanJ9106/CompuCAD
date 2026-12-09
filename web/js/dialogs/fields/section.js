// One loft section (a row of the `sections` list): sketch profiles of one sketch ({sketch, profiles: [items]}),
// planar body faces ({faces: {items}}) or a point ({point: {sketch, id}} for a sketch point, {point: [x, y, z]}
// for the origin / a body vertex; a point may be the first or last section). dlg.f is the row.
// Clicking a profile of another sketch, a face or a point replaces the row's content; clicking a picked
// profile / face / point again removes it.
import { faceItem, profileItem, profileSample, sameFace, sameProfile } from '../../selection.js';
import { planeBasis, to3 } from '../../viewer/sketchgeom.js';
import { r4s } from '../util.js';

// kind of a section row: 'point' | 'face' | 'profile' | null (empty)
export function sectionKind(row) {
  if (!row) return null;
  if (row.point != null) return 'point';
  if (row.faces && row.faces.items && row.faces.items.length) return 'face';
  return row.sketch ? 'profile' : null;
}

// 3D position of a point section ([x, y, z] numbers) or null
export function sectionPoint(app, row) {
  const p = row && row.point;
  if (Array.isArray(p)) { const v = p.map((x) => app.evalExpr(x)); return v.every(Number.isFinite) ? v : null; }
  if (p && p.sketch) {
    const sk = app.payload && app.payload.sketches && app.payload.sketches[p.sketch];
    const uv = sk && sk.points && sk.points[p.id];
    if (!sk || !sk.plane || !uv) return null;
    const v = to3(planeBasis(sk.plane), uv[0], uv[1]);
    return [v.x, v.y, v.z];
  }
  return null;
}

// same point selection (sketch point id, or the same coordinates)
export function samePoint(app, row, hit) {
  const p = row && row.point;
  if (p == null) return false;
  if (p.sketch) return hit.src === 'sketch' && hit.sketch === p.sketch && hit.pointId === p.id;
  const q = sectionPoint(app, row);
  return !!q && hit.src !== 'sketch' && Math.hypot(q[0] - hit.p[0], q[1] - hit.p[1], q[2] - hit.p[2]) < 1e-6;
}

export function sectionLabel(app, row) {
  const p = row.point;
  if (p != null) {
    if (p.sketch) {
      const sk = app.project.features.find((x) => x.id === p.sketch);
      return `Point · ${sk ? (sk.name || sk.id) : p.sketch}`;
    }
    const v = sectionPoint(app, row);
    return v && v.every((x) => Math.abs(x) < 1e-9) ? 'Point · origin' : 'Point';
  }
  if (row.faces && row.faces.items && row.faces.items.length) { const k = row.faces.items.length; return k === 1 ? 'Body face' : `${k} body faces`; }
  if (!row.sketch) return 'Select a profile, a flat face or a point';
  const sk = app.project.features.find((x) => x.id === row.sketch);
  const nm = sk ? (sk.name || sk.id) : row.sketch;
  const k = Array.isArray(row.profiles) ? row.profiles.length : 0;
  return k ? `${nm} · ${k} profile${k === 1 ? '' : 's'}` : `${nm} · auto`;
}

// toggle a profile hit in a row; returns false when the row became empty
export function toggleProfile(app, row, hit) {
  delete row.faces; delete row.point;
  if (row.sketch !== hit.sketch || !Array.isArray(row.profiles)) { row.sketch = hit.sketch; row.profiles = []; }
  const k = row.profiles.findIndex((s) => sameProfile(s, hit.sample));
  if (k >= 0) row.profiles.splice(k, 1); else row.profiles.push(profileItem(hit, app.payload && app.payload.sketches));
  return row.profiles.length > 0;
}

// set a point hit ({kind: 'point', p, src, sketch?, pointId?}) as the row's point
export function setPoint(row, hit) {
  delete row.sketch; delete row.profiles; delete row.faces;
  row.point = hit.src === 'sketch' && hit.sketch && hit.pointId ? { sketch: hit.sketch, id: hit.pointId } : hit.p.map((x) => +r4s(x));
}

export default {
  select: true,
  summary(dlg) { return sectionLabel(dlg.app, dlg.f); },
  clear(dlg) { const r = dlg.f; delete r.sketch; delete r.profiles; delete r.faces; delete r.point; },
  // points: sketch points, body vertices and the origin (snapped within a few pixels of the cursor)
  pickMode: () => ({ profiles: true, faces: true, points: { sketch: true, vertex: true, origin: true } }),
  pick(dlg, fd, hit) {
    const row = dlg.f, app = dlg.app;
    if (hit.kind === 'point') {
      if (samePoint(app, row, hit)) { delete row.point; return true; }
      setPoint(row, hit);
      return true;
    }
    if (hit.kind === 'profile') { toggleProfile(app, row, hit); return true; }
    if (hit.kind === 'face') {
      if (hit.info.t !== 'plane') { app.toast('Only flat faces can be loft sections', 'err'); return false; }
      delete row.sketch; delete row.profiles; delete row.point;
      row.faces = row.faces || { items: [] };
      const items = row.faces.items;
      const k = items.findIndex((it) => sameFace(it, hit.info));
      if (k >= 0) items.splice(k, 1); else items.push(faceItem(hit));
      if (!items.length) delete row.faces;
      return true;
    }
    return false;
  },
  highlights(dlg, fd, out) {
    const row = dlg.f, app = dlg.app;
    if (row.point != null) { const p = sectionPoint(app, row); if (p) out.push({ kind: 'point', p }); }
    else if (row.faces) (row.faces.items || []).forEach((it) => { const h = app.matchFace(it); if (h) out.push(h); });
    else if (row.sketch && Array.isArray(row.profiles) && row.profiles.length) row.profiles.forEach((s) => { const h = app.matchProfile(row.sketch, profileSample(s)); if (h) out.push(h); });
    else if (row.sketch) app.autoProfiles(row.sketch).forEach((h) => out.push(h));
  },
};
