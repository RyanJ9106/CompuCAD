// Dialog schema: Hole ("Hole"). Sizes / fits / thread sizes come from the ISO metric table
// (GET /api/threads, ../iso.js).
// Placement: single holes clicked on a flat face (concentric snap to circular edges, up to two reference edges
// with distances = the hole follows the part) or points picked from a sketch.
// Hole type simple / counterbore / countersink; tap type simple (diameter) / clearance (ISO 273 size + fit) /
// tapped (tap drill + ISO thread, modelled groove or cosmetic). Drill point flat / angle. Extents: distance |
// through next wall | through all (the target body only) | to a face / plane (toFace + toOffset).
// Objects to cut: Auto = the body of the clicked face, or an explicit body list (targets).
// On-canvas handles (manipulators/hole.js): depth arrow, diameter knob (simple), reference-distance arrows.
import { planeBasis, to3 } from '../../viewer.js';
import { selectedSketchPoints } from '../fields/sketchpoints.js';
import { lastSketch, sketchHasPoints } from './common.js';

// tap type of a hole written before Stage 2E (no tapType): ISO size -> clearance, else simple
export const tapType = (f) => f.tapType || (f.standard ? 'clearance' : 'simple');
// drill point of an older hole: tipAngle 0 / absent = flat
export const drillPoint = (f) => f.drillPoint || (f.tipAngle && +f.tipAngle > 0 ? 'angle' : 'flat');
const onFace = (f) => f.placement !== 'sketch';
const tapped = (f) => tapType(f) === 'tapped';
const blind = (f) => ['distance', 'to'].includes(f.extent || 'distance');

// the hole's status in the last rebuild payload (holePoints / holeDir / holeRefs / holeDiameter / cosmetic)
export function holeStatus(app, f) {
  const p = app.payload;
  return (p && p.features && p.features.find((s) => s.id === f.id)) || null;
}

export default {
  hole: {
    title: 'HOLE', icon: 'hole',
    defaults: (app) => ({
      placement: sketchHasPoints(app) ? 'sketch' : 'face', sketch: lastSketch(app), points: 'all', face: null, points3d: [],
      holeType: 'simple', tapType: 'clearance', standard: { size: 'M3', fit: 'clearance' }, threadSize: 'M3', threadModeled: true,
      fullTapDepth: true, diameter: '5', drillPoint: 'angle', tipAngle: '118', extent: 'all', depth: '10', operation: 'cut',
    }),
    fields: [
      { key: 'placement', type: 'seg', label: 'Placement', options: [['face', 'On face'], ['sketch', 'From sketch']] },
      { key: 'points3d', type: 'facepoints', label: 'Positions', show: onFace, tip: 'Click a flat face to drop hole centres; click a circular edge to place a hole concentric with it.' },
      { key: 'refs', type: 'holerefs', label: 'References', show: (f) => onFace(f) && !!f.face, tip: 'Dimension the first hole from one or two straight edges: the hole keeps these distances when the part changes.' },
      { key: 'sketch', type: 'sketchsel', label: 'Sketch', show: (f) => !onFace(f) },
      { key: 'points', type: 'sketchpoints', label: 'Points', show: (f) => !onFace(f) },
      { key: 'useCircleCenters', type: 'check', label: 'Circle centres too', show: (f) => !onFace(f) && !Array.isArray(f.points) },
      { key: 'extent', type: 'seg', label: 'Extents', options: [['distance', 'Distance'], ['throughNext', 'Next'], ['all', 'All'], ['to', 'To']],
        tip: 'Distance = blind hole; Next = through the first wall it meets; All = through the whole target body; To = up to a face / plane.' },
      { key: 'depth', type: 'expr', label: 'Depth', show: (f) => (f.extent || 'distance') === 'distance' },
      { key: 'toFace', type: 'plane', label: 'To face', nullable: true, show: (f) => f.extent === 'to' },
      { key: 'toOffset', type: 'expr', label: 'Offset', show: (f) => f.extent === 'to', placeholder: '0' },
      { key: 'holeType', type: 'seg', label: 'Hole type', options: [['simple', 'Simple'], ['counterbore', 'C-bore'], ['countersink', 'C-sink']] },
      { key: 'tapType', type: 'seg', label: 'Tap type', value: tapType, options: [['simple', 'Simple'], ['clearance', 'Clearance'], ['tapped', 'Tapped']] },
      { key: 'standard', type: 'holestd', label: 'Size', show: (f) => tapType(f) === 'clearance' },
      { key: 'diameter', type: 'expr', label: 'Diameter', show: (f) => tapType(f) === 'simple' || (tapType(f) === 'clearance' && !f.standard), def: '5' },
      { key: 'threadSize', type: 'threadsize', label: 'Thread', show: tapped },
      { key: 'threadModeled', type: 'check', label: 'Modeled', def: true, show: tapped, tip: 'On: the helical thread groove is cut (prints a real thread). Off: cosmetic thread (tap drill only, the thread is drawn as a marking).' },
      { key: 'fullTapDepth', type: 'check', label: 'Full tap depth', def: true, show: tapped },
      { key: 'tapDepth', type: 'expr', label: 'Tap depth', show: (f) => tapped(f) && f.fullTapDepth === false, def: '8' },
      { key: 'leftHand', type: 'check', label: 'Left-hand', show: tapped },
      { key: 'threadClearance', type: 'expr', label: 'Print clearance', show: (f) => tapped(f) && f.threadModeled !== false, placeholder: '0.15 (radial)' },
      { key: 'diameterOffset', type: 'expr', label: '⌀ allowance', show: (f) => tapped(f) || (tapType(f) === 'clearance' && !!f.standard), placeholder: '0 (e.g. 0.2 for FDM)' },
      { key: 'drillPoint', type: 'seg', label: 'Drill point', value: drillPoint, show: blind, options: [['flat', 'Flat'], ['angle', 'Angle']] },
      { key: 'tipAngle', type: 'expr', label: 'Drill angle (°)', show: (f) => blind(f) && drillPoint(f) === 'angle', def: '118' },
      { key: 'cbDiameter', type: 'expr', label: 'C-bore ⌀', show: (f) => f.holeType === 'counterbore', placeholder: 'auto' },
      { key: 'cbDepth', type: 'expr', label: 'C-bore depth', show: (f) => f.holeType === 'counterbore', placeholder: 'auto' },
      { key: 'csDiameter', type: 'expr', label: 'C-sink ⌀', show: (f) => f.holeType === 'countersink', placeholder: 'auto' },
      { key: 'csAngle', type: 'expr', label: 'C-sink angle', show: (f) => f.holeType === 'countersink', def: '90' },
      { key: 'flip', type: 'check', label: 'Flip direction' },
      { key: 'targets', type: 'participants', label: 'Objects to cut' },
    ],
    note: 'Click a flat face to drop hole centres (or a circular edge for a concentric hole), then optionally pick reference edges to dimension the hole. '
      + 'Clearance sizes follow ISO 273 (close / normal / loose). Tapped = tap drill plus an ISO thread (Modeled cuts the groove; off = cosmetic).',
    // keep the inputs of the chosen tap type / drill point consistent when the user switches them
    onChange(dlg) {
      const f = dlg.f;
      let changed = false;
      const t = tapType(f);
      if (dlg._lastTap !== undefined && dlg._lastTap !== t) {
        const m = /^M[\d.]+/i.exec(f.threadSize || '');
        if (t === 'clearance' && !f.standard) { f.standard = { size: m ? m[0].toUpperCase() : 'M3', fit: 'clearance' }; changed = true; }
        if (t === 'tapped' && !f.threadSize) { f.threadSize = (f.standard && f.standard.size) || 'M3'; changed = true; }
        if (t === 'simple' && (f.diameter == null || f.diameter === '')) { f.diameter = '5'; changed = true; }
      }
      dlg._lastTap = t;
      if (f.drillPoint === 'angle' && !(+dlg.app.evalExpr(f.tipAngle ?? '') > 0)) { f.tipAngle = '118'; changed = true; }
      return changed;
    },
    // orange markers at the hole centres: the resolved ones from the last rebuild (reference edges move them;
    // blue = the reference edges' foot points), else the clicked positions / the chosen sketch points
    markers: (dlg) => {
      const f = dlg.f, app = dlg.app, out = [];
      if (dlg._lastTap === undefined) dlg._lastTap = tapType(f);   // first call = dialog opened (see onChange)
      const st = holeStatus(app, f);
      const ev = (v) => app.evalExpr(v);
      if (st && st.status !== 'error' && Array.isArray(st.holePoints)) {
        st.holePoints.forEach((p) => out.push({ p, color: 0xf39c34, size: 2 }));
        (st.holeRefs || []).forEach((p) => out.push({ p, color: 0x4fa3ff, size: 1.5 }));
        return out;
      }
      if (onFace(f)) (f.points3d || []).forEach((p) => out.push({ p: p.map(ev), color: 0xf39c34, size: 2 }));
      else {
        const sk = app.payload && app.payload.sketches && app.payload.sketches[f.sketch];
        if (sk && sk.plane) {
          const b = planeBasis(sk.plane);
          for (const [u, v] of selectedSketchPoints(sk, f)) { const q = to3(b, u, v); out.push({ p: [q.x, q.y, q.z], color: 0xf39c34, size: 2 }); }
        }
      }
      return out;
    },
  },
};
