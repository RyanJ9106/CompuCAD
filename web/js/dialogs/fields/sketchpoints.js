// Hole centres picked from a sketch (Hole "From sketch"): f[key] = 'all' (every Point entity of
// f.sketch, the default) or a list of sketch point ids picked in the viewport. Clicking a point of another
// sketch switches f.sketch to it. Clicking a picked point again removes it; ✕ goes back to "all points".
// Picks come from the snap layer (../snap.js, pickMode points.sketch), so the sketch is shown while active;
// the chosen points are drawn by the schema's markers hook (selectedSketchPoints).

function sketchData(dlg) {
  const p = dlg.app.payload;
  return (p && p.sketches && dlg.f.sketch && p.sketches[dlg.f.sketch]) || null;
}

function pointEntities(sk, useCircles) {
  const out = [];
  for (const e of (sk && sk.entities) || []) {
    if (e.type === 'point' && e.p) out.push(e.p);
    if (useCircles && e.type === 'circle' && e.c) out.push(e.c);
  }
  return out;
}

export default {
  select: true,
  summary(dlg, fd) {
    const v = dlg.f[fd.key];
    if (Array.isArray(v)) return v.length ? `${v.length} sketch point${v.length > 1 ? 's' : ''} — click to add / remove` : 'Click sketch points';
    const k = pointEntities(sketchData(dlg), dlg.f.useCircleCenters).length;
    return `All points of the sketch (${k}) — or click points`;
  },
  clear(dlg, fd) { dlg.f[fd.key] = 'all'; },
  pickMode: () => ({ points: { sketch: true } }),
  pick(dlg, fd, hit) {
    const f = dlg.f, app = dlg.app;
    if (!hit || hit.kind !== 'point' || hit.src !== 'sketch' || !hit.pointId) {
      app.toast('Click a sketch point', 'err');
      return false;
    }
    if (hit.sketch !== f.sketch) {
      if (!app.sketchesBefore().some((s) => s.id === hit.sketch)) { app.toast('That sketch comes after this hole in the timeline', 'err'); return false; }
      f.sketch = hit.sketch; f[fd.key] = [];
    }
    const cur = Array.isArray(f[fd.key]) ? f[fd.key] : [];
    const i = cur.indexOf(hit.pointId);
    if (i >= 0) cur.splice(i, 1); else cur.push(hit.pointId);
    f[fd.key] = cur;
    return true;
  },
};

// [u, v] of the hole centres the field currently selects (for markers before the rebuild answers)
export function selectedSketchPoints(sk, f, key = 'points') {
  if (!sk || !sk.points) return [];
  const v = f[key];
  const ids = Array.isArray(v) ? v : pointEntities(sk, f.useCircleCenters);
  return ids.map((id) => sk.points[id]).filter(Boolean);
}
