// Dialog schema: Extrude (backend: cad/features/extrude.py). Layout:
//   Type (Extrude | Thin), Profiles (Thin: also open / closed sketch curves), Start (Profile plane | Offset | Object),
//   Extent (One side | Symmetric | Two sides | To object | All) with its inputs, Flip, Taper, Thin wall (location +
//   thickness), Operation, Objects.
import { OPS, consumeField, lastSketch, defaultOp } from './common.js';
import { FIELDS, SELECT_TYPES } from '../fields/index.js';

const num = (app, s) => { const v = app.evalExpr(s); return Number.isFinite(v) ? v : null; };
const TAPER_TIP = 'Taper angle in degrees: positive narrows the profile along the extrude (draft inward), negative widens it.';
const itemSketch = (f, it) => (it && !Array.isArray(it) && it.sketch) || f.sketch;

// ---------------------------------------------------------------------------------------------------------------
// Extrude's profile selector: the shared `profiles` field (regions of coplanar sketches + flat body faces) plus,
// for a Thin extrude, sketch curves (a thin extrude takes open curves too). Picked curves go to
// f.entities of f.sketch (the backend's thin `entities`); with neither picked profiles nor curves the thin wall
// follows every non-construction curve of the sketch. Registered here (not in fields/) because only Extrude uses
// it; the shared field code stays untouched.
const base = FIELDS.profiles;
const thinCurves = (f) => (f.thin && Array.isArray(f.entities) ? f.entities : []);

const extrudeProfiles = {
  ...base,
  summary(dlg, fd) {
    const f = dlg.f, ents = thinCurves(f);
    if (!f.thin) return base.summary(dlg, fd);
    const sk = dlg.app.project.features.find((x) => x.id === f.sketch);
    const nm = sk ? (sk.name || sk.id) : 'no sketch';
    const other = (Array.isArray(f.profiles) && f.profiles.length) || (f.faces && f.faces.items && f.faces.items.length);
    if (!ents.length) return other ? base.summary(dlg, fd) : `All curves — ${nm}`;
    const c = `${ents.length} curve${ents.length === 1 ? '' : 's'}`;
    return other ? `${base.summary(dlg, fd)} + ${c}` : `${c} — ${nm}`;
  },
  clear(dlg, fd) { base.clear(dlg, fd); delete dlg.f.entities; },
  pickMode(dlg) { return { ...base.pickMode(dlg), sketchCurves: !!dlg.f.thin }; },
  pick(dlg, fd, hit, e) {
    const f = dlg.f, app = dlg.app;
    if (hit.kind !== 'sketchcurve') return base.pick(dlg, fd, hit, e);
    if (!f.thin) return false;
    const sk = app.project.features.find((x) => x.id === hit.sketch);
    const ent = sk && (sk.entities || []).find((x) => x.id === hit.entity);
    if (!ent || ent.type === 'point') return false;
    if (ent.construction) { app.toast('Construction curves are not used — pick normal curves', 'err'); return false; }
    if (f.sketch !== hit.sketch) {
      // curves come from one sketch: profiles already picked keep their own sketch explicitly
      if (Array.isArray(f.profiles)) f.profiles = f.profiles.map((s) => (Array.isArray(s) ? { sample: s, sketch: itemSketch(f, s) } : { ...s, sketch: itemSketch(f, s) }));
      f.sketch = hit.sketch;
      f.entities = [];
    }
    f.entities = Array.isArray(f.entities) ? f.entities : [];
    const k = f.entities.indexOf(hit.entity);
    if (k >= 0) f.entities.splice(k, 1); else f.entities.push(hit.entity);
    return true;
  },
  highlights(dlg, fd, out) {
    const f = dlg.f;
    // picked curves without picked profiles: the sketch's auto profiles are not used, only body faces
    if (!thinCurves(f).length || Array.isArray(f.profiles)) { base.highlights(dlg, fd, out); return; }
    if (f.faces && f.faces.items) f.faces.items.forEach((it) => { const h = dlg.app.matchFace(it); if (h) out.push(h); });
  },
};
if (!FIELDS.extrudeprofiles) { FIELDS.extrudeprofiles = extrudeProfiles; SELECT_TYPES.add('extrudeprofiles'); }

// ---------------------------------------------------------------------------------------------------------------
const EXTEND_FACE = [['selected', 'To selected face'], ['adjacent', 'To adjacent faces']];
const EXTEND_BODY = [['body', 'To body'], ['through', 'Through body']];
const toKind = (f) => f.extent === 'to' && f.toObject && f.toObject.kind;

// Old files: no `start` key but a start offset = Offset start (the backend reads them the same way)
function normStart(f) {
  if (!f.start && f.startOffset != null && Number(f.startOffset) !== 0 && String(f.startOffset).trim() !== '') f.start = 'offset';
}

// a negative distance turns Join into Cut (and back when it is positive again). The dialog remembers
// that it made the switch, so a Cut the user chose stays a Cut. An unticked Flip means "auto direction".
function onChange(dlg) {
  const f = dlg.f, app = dlg.app;
  let changed = false;
  if (f.flip === false) delete f.flip;
  normStart(f);
  const v = num(app, f.distance);
  if (v != null && (f.extent || 'distance') === 'distance') {
    if (v < 0 && f.operation === 'join') { f.operation = 'cut'; dlg._autoCut = true; changed = true; }
    else if (v > 0 && dlg._autoCut && f.operation === 'cut') { f.operation = 'join'; dlg._autoCut = false; changed = true; }
  }
  if (f.operation !== 'cut') dlg._autoCut = false;
  // To Object: the Extend choice must match the kind of object (face: selected / adjacent, body: to / through)
  if (f.toObject && f.toObject.kind) {
    delete f.toFace;
    const ok = f.toObject.kind === 'face' ? EXTEND_FACE : f.toObject.kind === 'body' ? EXTEND_BODY : [];
    if (f.toExtend && !ok.some(([k]) => k === f.toExtend)) { delete f.toExtend; changed = true; }
  }
  if (f.thin) {
    if (f.thickness == null) f.thickness = '2';
    if (!f.wallLocation) f.wallLocation = 'side1';
  }
  // extent, start and operation decide which rows show (and some labels); their drop-downs do not re-render
  const want = dlg.def.fields.filter((fd) => !fd.show || fd.show(f)).map((fd) => (typeof fd.label === 'function' ? fd.label(f) : fd.label)).join('|');
  const have = dlg.body ? [...dlg.body.querySelectorAll(':scope > .field > label')].map((l) => l.textContent).join('|') : want;
  if (want !== have) changed = true;
  return changed;
}

export default {
  extrude: {
    title: 'EXTRUDE', icon: 'extrude',
    defaults: (app) => ({ sketch: lastSketch(app), profiles: 'auto', extent: 'distance', distance: '10', operation: defaultOp(app) }),
    onChange,
    fields: [
      { key: 'thin', type: 'seg', label: 'Type', options: [[false, 'Extrude'], [true, 'Thin']], tip: 'Thin extrude: a wall of the given thickness along the profile outline or along open sketch curves.' },
      { key: 'profiles', type: 'extrudeprofiles', label: (f) => (f.thin ? 'Profiles / curves' : 'Profiles'), multiSketch: true },
      // show() also upgrades old files (start offset without a `start` key) before the drop-down renders
      { key: 'start', type: 'select', label: 'Start', show: (f) => { normStart(f); return true; }, options: [['profile', 'Profile plane'], ['offset', 'Offset'], ['object', 'Object']], tip: 'Where the extrude starts: on the profile plane, offset from it, or on a face / plane / vertex (the profile is projected onto it).' },
      { key: 'startObject', type: 'object', label: 'Start object', accept: ['face', 'plane', 'vertex'], show: (f) => f.start === 'object' },
      { key: 'startOffset', type: 'expr', label: 'Start offset', def: '0', show: (f) => f.start === 'offset' || f.start === 'object' },
      { key: 'extent', type: 'select', label: 'Extent', options: [['distance', 'One side'], ['symmetric', 'Symmetric'], ['two', 'Two sides'], ['to', 'To object'], ['all', 'All']] },
      { key: 'distance', type: 'expr', label: (f) => (f.extent === 'symmetric' && !f.halfLength ? 'Total distance' : 'Distance'), show: (f) => !['all', 'to'].includes(f.extent) },
      { key: 'halfLength', type: 'check', label: 'Measure half length', show: (f) => f.extent === 'symmetric', tip: 'Off: Distance is the total length, centred on the profile. On: Distance is measured to each side.' },
      { key: 'distance2', type: 'expr', label: 'Distance 2', show: (f) => f.extent === 'two', def: '10', tip: 'Length on the other side of the profile (same sign as Distance).' },
      { key: 'toObject', type: 'object', label: 'Object', show: (f) => f.extent === 'to' && !(f.toFace && !f.toObject), tip: 'Extrude up to a face (flat or curved), a plane, a body or a vertex.' },
      { key: 'toFace', type: 'plane', label: 'Up to', show: (f) => f.extent === 'to' && !!f.toFace && !f.toObject, tip: 'Older plane / face reference — clear it to pick any object.' },
      { key: 'toExtend', type: 'select', label: 'Extend', options: EXTEND_FACE, show: (f) => toKind(f) === 'face', tip: 'To selected face: the face is extended (a flat face acts as its plane, a cylinder as the full cylinder). To adjacent faces: the face and its neighbours as they are.' },
      { key: 'toExtend', type: 'select', label: 'Extend', options: EXTEND_BODY, show: (f) => toKind(f) === 'body', tip: 'To body: stop where the extrude meets the body. Through body: stop where it leaves the body.' },
      { key: 'toOffset', type: 'expr', label: 'Offset', def: '0', show: (f) => f.extent === 'to', tip: 'Moves the end along the extrude direction (negative = stop short of the object).' },
      { key: 'bothSides', type: 'check', label: 'Both sides', show: (f) => f.extent === 'all' },
      { key: 'flip', type: 'check', label: 'Flip direction', tip: 'Unticked = automatic: a Cut / Intersect that would miss the body goes into the material, and To object goes towards the object.' },
      { key: 'taper', type: 'expr', label: (f) => (f.extent === 'two' ? 'Taper 1' : 'Taper angle'), def: '0', show: (f) => f.extent !== 'all', tip: TAPER_TIP },
      { key: 'taper2', type: 'expr', label: 'Taper 2', def: '0', show: (f) => f.extent === 'two', tip: TAPER_TIP },
      { key: 'wallLocation', type: 'seg', label: 'Wall location', options: [['side1', 'Side 1'], ['side2', 'Side 2'], ['center', 'Center']], show: (f) => !!f.thin, tip: 'Closed loops: Side 1 = inside, Side 2 = outside. Open curves: Side 1 = the inside of a bend (left of a straight line).' },
      { key: 'thickness', type: 'expr', label: 'Wall thickness', def: '2', show: (f) => !!f.thin },
      { key: 'operation', type: 'select', label: 'Operation', options: [...OPS, ['auto', 'Auto']], tip: 'Auto: Cut when the extrude goes into a body, Join when it touches one, otherwise a new body.' },
      { key: 'targets', type: 'participants', label: 'Objects', show: (f) => ['join', 'cut', 'intersect', 'auto'].includes(f.operation) },
      consumeField,
    ],
    note: 'Profiles: click sketch regions (also from other coplanar sketches) and/or flat body faces; Thin also takes sketch curves. A negative distance turns Join into Cut.',
  },
};
