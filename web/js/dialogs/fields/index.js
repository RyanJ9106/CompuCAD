// Dialog field types, one module per type. A field type is an object with any of:
//   select: true            it is a canvas-selection field (selection box, activatable, gets picks)
//   full: true              the row spans the full dialog width
//   control(dlg, fd, wrap)  -> the input element for the row (wrap is an empty <div> it may use);
//                              without it a select field renders dlg.selBox(fd)
//   summary(dlg, fd)        -> text of the selection box
//   clear(dlg, fd)          reset the value when the box's ✕ is clicked
//   pickMode(dlg)           -> what the viewer may pick while the field is active ({faces, edges, ...})
//   pick(dlg, fd, hit, e)   apply a viewer / sketch hit; return true to re-render and preview
//   highlights(dlg, fd, out) push what to highlight for the current value
// pickMode may also ask for snap points: {points: {vertex, center, sketch, origin}} (see ../snap.js); the hit is
// then {kind: 'point', p, src}. FeatureDialog.activate calls pickMode(dlg) without fd: use util.activeField(dlg).
// Inside a list row (list.js) dlg is a proxy whose f is the row; dlg.root is the real FeatureDialog.
// `dlg` is the FeatureDialog (dlg.f = feature being edited, dlg.app = App, dlg.type = feature type).
import axis from './axis.js';
import axis2 from './axis2.js';
import body from './body.js';
import bodies from './bodies.js';
import check from './check.js';
import code from './code.js';
import cref from './cref.js';
import cylface from './cylface.js';
import edges from './edges.js';
import expr from './expr.js';
import facepoints from './facepoints.js';
import faces from './faces.js';
import features from './features.js';
import featsel from './featsel.js';
import holestd from './holestd.js';
import holerefs from './holerefs.js';
import list from './list.js';
import object from './object.js';
import participants from './bodies-participants.js';
import path from './path.js';
import pickpoints from './pickpoints.js';
import plane from './plane.js';
import point from './point.js';
import presspull from './presspull.js';
import pointref from './pointref.js';
import profiles from './profiles.js';
import rotate from './rotate.js';
import sections from './sections.js';
import section from './section.js';
import curves from './curves.js';
import seg from './seg.js';
import group from './seg-group.js';
import select from './select.js';
import sketchsel from './sketchsel.js';
import sketchpoints from './sketchpoints.js';
import skip from './skip.js';
import text from './text.js';
import threadsize from './threadsize.js';
import vec2 from './vec2.js';
import vec3 from './vec3.js';
import jointorigin from './jointorigin.js';
import jointmotion from './jointmotion.js';
import comppick from './comppick.js';
import jointlimits from './jointlimits.js';
import jointkey from './jointkey.js';

export const FIELDS = {
  expr, text, code, check, seg, select, vec3, vec2, facepoints, rotate, holestd, sketchsel, features, axis,
  profiles, edges, faces, bodies, body, plane, path, sections, cylface, pickpoints,
  // shared field types for Stage 1/2 tools (F5): see each module's header for its schema options
  object, participants, list, group, point, axis2,
  threadsize,  // 1D: ISO metric thread size + designation
  holerefs, sketchpoints,  // 2E: hole reference edges + distances, hole centres picked from a sketch
  // loft section row (sub-field of `sections`) and rib curves (1F)
  section, curves,
  cref,  // 2H: construction plane / axis / point references
  presspull,  // 2F: Press Pull faces / edge -> fillet / profile -> extrude
  pointref, skip,  // 2G: Move point-to-point / Align references, suppressed pattern instances
  featsel,  // 3C: Fillet / Chamfer feature selection (faces found by their persistent names)
  jointorigin, jointmotion, comppick,  // 5A: joint origins (snap points), joint values + play, rigid group components
  jointlimits, jointkey,  // 5B: joint limits (min / max / rest per motion), motion link ends (joint + motion)
};

export const SELECT_TYPES = new Set(Object.keys(FIELDS).filter((k) => FIELDS[k].select));
