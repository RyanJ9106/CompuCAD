// Construction plane / point handles (2H), from the frame cad/features/construct.py puts in
// payload.preview.handles ({kind: 'plane' | 'axis' | 'point', ...}):
//   Offset plane          distance arrow from the reference (offsetFrom, along normal), value = offset
//   Plane at angle /      angle ring about rot.axis (rot = {origin, axis, ref (angle-0 direction), radius}),
//   Tangent plane         value = angle
//   Plane / Point along   arrow along the path tangent ending at the current position (path = {point, tangent,
//   path                  length, s (mm from the start), kind}); Proportional shows and stores s / length,
//                         Physical mm, To object drags the offset from the reference. Dragging past an end works
//                        (the backend continues along the end tangent).
// The last good frame is kept while the feature shows an error, as long as its selections are unchanged.
const fmt = (v, n = 3) => String(+(+v).toFixed(n));
const VALUE_KEYS = new Set(['offset', 'angle', 'distance', 'toOffset', 'name']);

function frameFor(app, d) {
  const f = d.f;
  const key = JSON.stringify(Object.keys(f).filter((k) => !VALUE_KEYS.has(k)).sort().map((k) => [k, f[k]]));
  const pv = app.payload && app.payload.preview;
  if (pv && pv.id === f.id && pv.handles && ['plane', 'axis', 'point'].includes(pv.handles.kind)) {
    d._cFrame = { key, fr: pv.handles };
    return pv.handles;
  }
  return d._cFrame && d._cFrame.key === key ? d._cFrame.fr : null;
}

const sub = (a, b, s) => a.map((x, i) => x - b[i] * s);

export default function constructManipulator(app, d) {
  const f = d.f, h = frameFor(app, d);
  if (!h) return null;
  const ev = (v, dflt = 0) => { const x = app.evalExpr(v ?? dflt); return Number.isFinite(x) ? x : 0; };
  const handles = [];
  const mode = f.mode || (d.type === 'plane' ? 'offset' : 'at');
  if (d.type === 'plane' && mode === 'offset' && h.offsetFrom && h.normal) {
    handles.push({ key: 'offset', kind: 'linear', origin: h.offsetFrom, dir: h.normal, value: ev(f.offset), fmt: (v) => fmt(v) });
  }
  if (d.type === 'plane' && (mode === 'angle' || mode === 'tangent') && h.rot) {
    handles.push({ key: 'angle', kind: 'angle', origin: h.rot.origin, axis: h.rot.axis, ref: h.rot.ref, worldRadius: h.rot.radius,
      value: ev(f.angle), min: -360, max: 360, snap: 15, fmt: (v) => fmt(v, 2) + '°' });
  }
  const P = h.path;
  if (mode === 'along_path' && P && P.point && P.tangent) {
    const kind = P.kind || 'proportional';
    if (kind === 'to') {
      const off = ev(f.toOffset);
      handles.push({ key: 'toOffset', kind: 'linear', origin: sub(P.point, P.tangent, off), dir: P.tangent, value: off, fmt: (v) => fmt(v) });
    } else {
      const L = P.length || 1;
      handles.push({ key: 'distance', kind: 'linear', origin: sub(P.point, P.tangent, P.s), dir: P.tangent, value: P.s,
        fmt: (v) => (kind === 'proportional' ? fmt(v / L, 4) : fmt(v)) });
    }
  }
  if (!handles.length) return null;
  const set = (key, s) => {
    s = String(s).replace(/°|mm/g, '').trim();
    if (!Number.isFinite(app.evalExpr(s))) { app.toast('Invalid value: ' + s, 'err'); return; }
    f[key] = s;
    d.renderFields();
    app.updateManipulator();
    app.previewFeature();
  };
  const proportional = () => (P && (P.kind || 'proportional') === 'proportional');
  return {
    handles,
    onDrag: (key, v) => { f[key] = key === 'distance' && proportional() ? fmt(v / (P.length || 1), 4) : key === 'angle' ? fmt(v, 2) : fmt(v); app.previewFeature(); },   // preview when the drag rests (2I)
    // dragged values are in model units: Proportional stores the fraction of the path
    onEnd: (key, v) => set(key, key === 'distance' && proportional() ? fmt(v / (P.length || 1), 4) : key === 'angle' ? fmt(v, 2) : fmt(v)),
    // typed text is in the dialog's units already (fraction for Proportional)
    onText: (key, s) => set(key, s),
  };
}
