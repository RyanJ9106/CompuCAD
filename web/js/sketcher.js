// Sketcher: the 2D sketch editor. The class keeps only its state; its methods live in web/js/sketcher/*.js
// (core, snap, create, constraints, typein, hud, modify, project, render; Stage 4E: xform, tangent, palette), mixed onto the
// prototype below like viewer/*.
import { CorePart } from './sketcher/core.js';
import { SnapPart } from './sketcher/snap.js';
import { CreatePart } from './sketcher/create.js';
import { ConstraintsPart } from './sketcher/constraints.js';
import { TypeinPart } from './sketcher/typein.js';
import { HudPart } from './sketcher/hud.js';
import { ModifyPart } from './sketcher/modify.js';
import { ProjectPart } from './sketcher/project.js';
import { RenderPart } from './sketcher/render.js';
import { XformPart } from './sketcher/xform.js';
import { TangentPart } from './sketcher/tangent.js';
import { PalettePart } from './sketcher/palette.js';

// group.more: tools only in the group's ▾ menu (keeps the sketch toolbar inside a 1500 px window)
export const SKETCH_TOOLS = [
  { group: 'CREATE', tools: [
    ['line', 'Line (L)'], ['rect', '2-Point Rectangle (R)'], ['rect_center', 'Center Rectangle'], ['rect3', '3-Point Rectangle'],
    ['circle', 'Center Circle (C)'], ['circle2', '2-Point Circle'], ['circle3', '3-Point Circle'],
    ['arc', '3-Point Arc (A)'], ['arc_center', 'Center Point Arc'], ['arc_tangent', 'Tangent Arc'], ['ellipse', 'Ellipse'], ['spline', 'Fit Point Spline (S)'],
    ['polygon', 'Polygon (+/- sides)'], ['slot', 'Slot'], ['point', 'Point (holes)'],
  ], more: [['circle_2tan', '2-Tangent Circle'], ['circle_3tan', '3-Tangent Circle'], ['line_tangent', 'Tangent Line (two circles)']] },
  { group: 'MODIFY', tools: [['sk_fillet', 'Sketch Fillet'], ['sk_chamfer', 'Sketch Chamfer'], ['trim', 'Trim (T)'], ['extend', 'Extend (E)'],
    ['offset', 'Offset (O)'],
    ['sk_mirror', 'Mirror'], ['sk_pattern_rect', 'Rectangular Pattern'], ['sk_pattern_circ', 'Circular Pattern'],
    ['project', 'Project (linked): body edges / faces, axes, points, other sketches (P)'], ['construction', 'Toggle Construction (X)']],
    more: [['intersect', 'Intersect: where a face / body (Shift+click) cuts the sketch plane (linked)'], ['break', 'Break'], ['sk_move', 'Move / Copy'], ['sk_scale', 'Sketch Scale']] },
  { group: 'CONSTRAINTS', tools: [
    ['coincident', 'Coincident / Point on curve'], ['horizontal', 'Horizontal'], ['vertical', 'Vertical'], ['parallel', 'Parallel'],
    ['perpendicular', 'Perpendicular'], ['tangent', 'Tangent'], ['equal', 'Equal'], ['concentric', 'Concentric'],
    ['midpoint', 'Midpoint'], ['collinear', 'Collinear'], ['symmetric', 'Symmetric (2 points + line)'], ['fix', 'Fix'],
  ] },
  { group: 'DIMENSION', tools: [['dimension', 'Sketch Dimension (D)']] },
];

export { intersections } from './sketcher/shared.js';

export class Sketcher {
  constructor(app) {
    this.app = app;
    this.viewer = app.viewer;
    this.active = false;
    this.tool = null;
    this.sel = [];
    this.hoverItem = null;
    this.labelEls = new Map();
    this.polygonSides = 6;
    this.viewer.addOverlay(() => this._updateLabels());
    this.viewer.addOverlay(() => this._hudPlace());
    this.solveSeq = 0;
  }
}

function mixin(target, ...parts) {
  for (const part of parts) {
    for (const name of Object.getOwnPropertyNames(part.prototype)) {
      if (name === 'constructor') continue;
      if (Object.prototype.hasOwnProperty.call(target.prototype, name)) throw new Error(`Sketcher.${name} is defined twice`);
      Object.defineProperty(target.prototype, name, Object.getOwnPropertyDescriptor(part.prototype, name));
    }
  }
}

mixin(Sketcher, CorePart, SnapPart, CreatePart, ConstraintsPart, TypeinPart, HudPart, ModifyPart, ProjectPart, RenderPart, XformPart, TangentPart, PalettePart);
