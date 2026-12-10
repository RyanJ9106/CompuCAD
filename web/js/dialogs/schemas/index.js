// Dialog schemas of every feature type, merged from one module per tool family.
// A schema: { title, icon, fields: [{key, type, label, show?, def?, placeholder?, options?}], defaults(app)?,
//   note?, noFeature?, markers(dlg)? }. Field types are in ../fields/.
import sketch from './sketch.js';
import extrude from './extrude.js';
import presspull from './press_pull.js';
import draft from './draft.js';
import splitbody from './split_body.js';
import splitface from './split_face.js';
import thicken from './thicken.js';
import scale from './scale.js';
import coil from './coil.js';
import text from './text.js';
import deleteface from './delete_face.js';
import rib from './rib.js';
import revolve from './revolve.js';
import sweep from './sweep.js';
import loft from './loft.js';
import hole from './hole.js';
import filletchamfer from './fillet_chamfer.js';
import shell from './shell.js';
import primitives from './primitives.js';
import thread from './thread.js';
import pattern from './pattern.js';
import mirror from './mirror.js';
import combine from './combine.js';
import move from './move.js';
import remove from './remove.js';
import construct from './construct.js';
import script from './script.js';
import importStep from './import.js';
import joint from './joint.js';

// schema modules in toolbar order (FEATURES keeps this key order); a type defined twice is an error
const MODULES = [
  sketch,
  extrude,
  presspull,
  draft,
  splitbody,
  splitface,
  thicken,
  scale,
  coil,
  text,
  deleteface,
  rib,
  revolve,
  sweep,
  loft,
  hole,
  filletchamfer,
  shell,
  primitives,
  thread,
  pattern,
  mirror,
  combine,
  move,
  remove,
  construct,
  script,
  importStep,
  joint,
];

export const FEATURES = {};
for (const mod of MODULES) {
  for (const [type, schema] of Object.entries(mod)) {
    if (type in FEATURES) throw new Error(`Dialog schema '${type}' is defined twice`);
    FEATURES[type] = schema;
  }
}
