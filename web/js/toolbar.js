// Solid / Inspect toolbar and command palette as one data table: one row per command.
//   name   command id (runTool) — usually a feature type with a dialog schema
//   group  toolbar group; groups are shown in SOLID_GROUPS / INSPECT_GROUPS order, rows in table order
//   title  button tooltip
//   label  command-palette name (rows without a label are not in the palette)
//   icon   icon name (default: name)
//   more   only listed in the group's ▾ menu, not as a button
//   preset {feature, values}: open that feature's dialog with preset values instead of `name`
// The Sketch tab has its own table (SKETCH_TOOLS in sketcher.js).
export const COMMANDS = [
  { name: 'sketch_new', group: 'CREATE', title: 'Create Sketch (S)', label: 'Create Sketch', icon: 'sketch' },
  { name: 'extrude', group: 'CREATE', title: 'Extrude (E) — sketch profiles or body faces', label: 'Extrude' },
  { name: 'revolve', group: 'CREATE', title: 'Revolve', label: 'Revolve' },
  { name: 'sweep', group: 'CREATE', title: 'Sweep', label: 'Sweep' },
  { name: 'loft', group: 'CREATE', title: 'Loft', label: 'Loft' },
  { name: 'rib', group: 'CREATE', title: 'Rib', label: 'Rib', more: true },
  { name: 'thicken', group: 'CREATE', title: 'Thicken', label: 'Thicken', more: true },
  { name: 'hole', group: 'CREATE', title: 'Hole (H)', label: 'Hole' },
  { name: 'thread', group: 'CREATE', title: 'Thread', label: 'Thread' },
  { name: 'coil', group: 'CREATE', title: 'Coil / Spring', label: 'Coil / Spring', more: true },
  { name: 'text', group: 'CREATE', title: 'Text (emboss / engrave)', label: 'Text', more: true },
  { name: 'box', group: 'CREATE', title: 'Box', label: 'Box' },
  { name: 'cylinder', group: 'CREATE', title: 'Cylinder', label: 'Cylinder' },
  { name: 'sphere', group: 'CREATE', title: 'Sphere', label: 'Sphere', more: true },
  { name: 'torus', group: 'CREATE', title: 'Torus', label: 'Torus', more: true },
  { name: 'cone', group: 'CREATE', title: 'Cone', label: 'Cone', more: true },
  { name: 'press_pull', group: 'MODIFY', title: 'Press Pull / Offset Face (Q)', label: 'Press Pull / Offset Face' },
  { name: 'fillet', group: 'MODIFY', title: 'Fillet (F)', label: 'Fillet' },
  { name: 'chamfer', group: 'MODIFY', title: 'Chamfer', label: 'Chamfer' },
  { name: 'shell', group: 'MODIFY', title: 'Shell', label: 'Shell' },
  { name: 'draft', group: 'MODIFY', title: 'Draft', label: 'Draft', more: true },
  { name: 'delete_face', group: 'MODIFY', title: 'Delete Face', label: 'Delete Face', more: true },
  { name: 'split_body', group: 'MODIFY', title: 'Split Body', label: 'Split Body', more: true },
  { name: 'split_face', group: 'MODIFY', title: 'Split Face', label: 'Split Face', more: true },
  { name: 'scale', group: 'MODIFY', title: 'Scale', label: 'Scale', more: true },
  { name: 'combine', group: 'MODIFY', title: 'Combine', label: 'Combine' },
  { name: 'move', group: 'MODIFY', title: 'Move / Copy (M)', label: 'Move / Copy' },
  { name: 'align', group: 'MODIFY', title: 'Align — move bodies so one face / edge / point lands on another', label: 'Align', more: true },
  { name: 'remove', group: 'MODIFY', title: 'Remove Body', label: 'Remove Body', more: true },
  { name: 'params', group: 'MODIFY', title: 'Change Parameters', label: 'Change Parameters' },
  // ASSEMBLE (5A, web/js/joints.js): joints / rigid groups are assembly items; Joint Origin is a timeline feature
  { name: 'joint', group: 'ASSEMBLE', title: 'Joint (J): position a component on another and leave its motion free', label: 'Joint' },
  { name: 'joint_asbuilt', group: 'ASSEMBLE', title: 'As-built Joint: add motion between components where they are now', label: 'As-built Joint' },
  { name: 'drive_joints', group: 'ASSEMBLE', title: 'Drive Joints: move joints with sliders or animate them, optionally stopping at the first contact', label: 'Drive Joints' },
  { name: 'motion_link', group: 'ASSEMBLE', title: 'Motion Link: one joint motion follows another by a ratio', label: 'Motion Link', more: true },
  { name: 'rigid_group', group: 'ASSEMBLE', title: 'Rigid Group: lock components together', label: 'Rigid Group', more: true },
  { name: 'library', group: 'ASSEMBLE', title: 'Parts Library: drag a preset (print-in-place hinge, insert boss, lid lip, screws ...) onto the model', label: 'Parts Library' },
  { name: 'library_save', group: 'ASSEMBLE', title: 'Save to Library: this project as a part preset', label: 'Save to Library', more: true },
  { name: 'joint_origin', group: 'ASSEMBLE', title: 'Joint Origin: a named frame on a component for joints', label: 'Joint Origin', more: true },
  { name: 'pattern_rect', group: 'PATTERN', title: 'Rectangular Pattern', label: 'Rectangular Pattern' },
  { name: 'pattern_circ', group: 'PATTERN', title: 'Circular Pattern', label: 'Circular Pattern' },
  { name: 'pattern_path', group: 'PATTERN', title: 'Pattern on Path', label: 'Pattern on Path' },
  { name: 'mirror', group: 'PATTERN', title: 'Mirror', label: 'Mirror' },
  // Construct (2H): the usual command list; each opens the plane / axis / point dialog with its Type preset and
  // nothing picked yet (the dialog asks for the selections in order)
  { name: 'plane', group: 'CONSTRUCT', title: 'Offset Plane', label: 'Offset Plane', preset: { feature: 'plane', values: { mode: 'offset', base: null, offset: '10' } } },
  { name: 'plane_angle', group: 'CONSTRUCT', title: 'Plane at Angle', label: 'Plane at Angle', more: true, preset: { feature: 'plane', values: { mode: 'angle', axis: null, angle: '45', offset: undefined } } },
  { name: 'plane_tangent', group: 'CONSTRUCT', title: 'Tangent Plane', label: 'Tangent Plane', more: true, preset: { feature: 'plane', values: { mode: 'tangent', face: null, angle: '0', offset: undefined } } },
  { name: 'plane_mid', group: 'CONSTRUCT', title: 'Midplane', label: 'Midplane', more: true, preset: { feature: 'plane', values: { mode: 'midplane', base: null, base2: null, offset: undefined } } },
  { name: 'plane_2edges', group: 'CONSTRUCT', title: 'Plane Through Two Edges', label: 'Plane Through Two Edges', more: true, preset: { feature: 'plane', values: { mode: 'two_edges', edge1: null, edge2: null, offset: undefined } } },
  { name: 'plane_3pt', group: 'CONSTRUCT', title: 'Plane Through Three Points', label: 'Plane Through Three Points', more: true, preset: { feature: 'plane', values: { mode: 'points', p1: null, p2: null, p3: null, offset: undefined } } },
  { name: 'plane_tanpt', group: 'CONSTRUCT', title: 'Plane Tangent to Face at Point', label: 'Plane Tangent to Face at Point', more: true, preset: { feature: 'plane', values: { mode: 'tangent_at_point', face: null, offset: undefined } } },
  { name: 'plane_path', group: 'CONSTRUCT', title: 'Plane Along Path', label: 'Plane Along Path', more: true, preset: { feature: 'plane', values: { mode: 'along_path', path: null, extentType: 'proportional', distance: '0.5', offset: undefined } } },
  { name: 'axis', group: 'CONSTRUCT', title: 'Axis Through Cylinder/Cone/Torus or Edge', label: 'Axis Through Cylinder/Cone/Torus', preset: { feature: 'axis', values: { mode: 'ref', ref: null } } },
  { name: 'axis_perp', group: 'CONSTRUCT', title: 'Axis Perpendicular at Point', label: 'Axis Perpendicular at Point', more: true, preset: { feature: 'axis', values: { mode: 'perp_at_point', face: null } } },
  { name: 'axis_2planes', group: 'CONSTRUCT', title: 'Axis Through Two Planes', label: 'Axis Through Two Planes', more: true, preset: { feature: 'axis', values: { mode: 'two_planes', base: null, base2: null } } },
  { name: 'axis_2pt', group: 'CONSTRUCT', title: 'Axis Through Two Points', label: 'Axis Through Two Points', more: true, preset: { feature: 'axis', values: { mode: 'points', p1: null, p2: null } } },
  { name: 'axis_edge', group: 'CONSTRUCT', title: 'Axis Through Edge', label: 'Axis Through Edge', more: true, preset: { feature: 'axis', values: { mode: 'ref', ref: null } } },
  { name: 'axis_ptface', group: 'CONSTRUCT', title: 'Axis Perpendicular to Face at Point', label: 'Axis Perpendicular to Face at Point', more: true, preset: { feature: 'axis', values: { mode: 'point_face', face: null, point: null } } },
  { name: 'cpoint', group: 'CONSTRUCT', title: 'Point at Vertex', label: 'Point at Vertex', preset: { feature: 'point', values: { mode: 'at', point: null } } },
  { name: 'point_2edges', group: 'CONSTRUCT', title: 'Point Through Two Edges', label: 'Point Through Two Edges', more: true, preset: { feature: 'point', values: { mode: 'two_edges', edge1: null, edge2: null } } },
  { name: 'point_3planes', group: 'CONSTRUCT', title: 'Point Through Three Planes', label: 'Point Through Three Planes', more: true, preset: { feature: 'point', values: { mode: 'three_planes', base: null, base2: null, base3: null } } },
  { name: 'point_center', group: 'CONSTRUCT', title: 'Point at Center of Circle/Sphere/Torus', label: 'Point at Center of Circle/Sphere/Torus', more: true, preset: { feature: 'point', values: { mode: 'center', point: null } } },
  { name: 'point_edgeplane', group: 'CONSTRUCT', title: 'Point at Edge and Plane', label: 'Point at Edge and Plane', more: true, preset: { feature: 'point', values: { mode: 'edge_plane', edge: null, plane: null } } },
  { name: 'point_path', group: 'CONSTRUCT', title: 'Point Along Path', label: 'Point Along Path', more: true, preset: { feature: 'point', values: { mode: 'along_path', path: null, extentType: 'proportional', distance: '0.5' } } },
  { name: 'script', group: 'ADVANCED', title: 'Script feature (CadQuery Python)', label: 'Script (CadQuery)' },
  { name: 'import', group: 'ADVANCED', title: 'Import STEP', label: 'Import STEP' },
  { name: 'export', group: 'MAKE', title: 'Export STL / 3MF / STEP', label: 'Export STL / 3MF / STEP' },
  { name: 'drawing_new', group: 'MAKE', title: 'New Drawing: a 2D sheet with views of the model (PDF / DXF)', label: 'New Drawing' },
  { name: 'drawing_quick', group: 'MAKE', title: 'Quick Drawing: front / top / right / isometric views, overall dimensions, hole callouts and title block on the smallest sheet that fits', label: 'Quick Drawing' },
  { name: 'palette', group: 'SEARCH', title: 'Command search (Ctrl+K or /)' },
  { name: 'measure', group: 'INSPECT', title: 'Measure (I)', label: 'Measure' },
  { name: 'section', group: 'INSPECT', title: 'Section Analysis', label: 'Section Analysis' },
  { name: 'overhang', group: 'INSPECT', title: 'Overhang Analysis (3D printing)', label: 'Overhang Analysis' },
  { name: 'interference', group: 'INSPECT', title: 'Interference check', label: 'Interference Check' },
  { name: 'bom', group: 'INSPECT', title: 'Bill of materials (components, count, material, mass) with CSV export', label: 'Bill of Materials' },
  { name: 'com', group: 'INSPECT', title: 'Centre of Mass', label: 'Centre of Mass' },
  // PRINT tab (web/js/print.js): the model laid out on the printer bed, print orientation per body (model unchanged)
  { name: 'print_setup', group: 'SETUP', title: 'Printer & slicer setup', label: 'Print: Printer & Slicer Setup' },
  { name: 'print_orient', group: 'ORIENT', title: 'Auto orient all bodies (least support, flat base, fits the bed)', label: 'Print: Auto Orient' },
  { name: 'print_flat', group: 'ORIENT', title: 'Lay flat: click a face to put it on the bed (F)', label: 'Print: Lay Flat on Face' },
  { name: 'print_check', group: 'CHECK', title: 'Printability check: bed fit, overhangs, thin walls, small holes, first layer', label: 'Print: Printability Check' },
  { name: 'print_fits', group: 'CHECK', title: 'Add fit clearance parameters (press / snug / slip / loose, holes, magnets)', label: 'Print: Add Fit Parameters' },
  { name: 'print_send', group: 'OUTPUT', title: 'Send to slicer (opens the laid-out plate in your slicer)', label: 'Print: Send to Slicer' },
  { name: 'print_3mf', group: 'OUTPUT', title: 'Download the print layout as 3MF', label: 'Print: Download 3MF' },
  // DRAWING tab (web/js/drawing/mode.js): 2D sheets with views of the model; never part of the timeline
  { name: 'drawing_create', group: 'SHEET', title: 'New Drawing (sheet size, first view)', label: 'Drawing: New Drawing', icon: 'drawing_new' },
  { name: 'drawing_quick', group: 'SHEET', title: 'Quick Drawing: views, overall dimensions, hole callouts and title block in one click', label: 'Drawing: Quick Drawing' },
  { name: 'drawing_sheet_add', group: 'SHEET', title: 'Add a sheet to this drawing (tabs at the bottom of the sheet)', label: 'Drawing: Add Sheet', more: true },
  { name: 'drawing_props', group: 'SHEET', title: 'Sheet & title block: size, orientation, projection, title fields', label: 'Drawing: Sheet & Title Block' },
  { name: 'drawing_base', group: 'VIEWS', title: 'Base View: a view of the model from a direction, at a scale', label: 'Drawing: Base View' },
  { name: 'drawing_projected', group: 'VIEWS', title: 'Projected View (P): click a view, move the mouse to a side, click', label: 'Drawing: Projected View' },
  { name: 'drawing_section', group: 'VIEWS', title: 'Section View (S): click a view, click the cutting line (2 points; Shift+click adds a bend), move to place', label: 'Drawing: Section View' },
  { name: 'drawing_detail', group: 'VIEWS', title: 'Detail View (D): click the centre on a view, set the radius, place the enlarged view', label: 'Drawing: Detail View' },
  { name: 'drawing_fit', group: 'VIEWS', title: 'Fit the sheet (F)', label: 'Drawing: Fit Sheet' },
  // ANNOTATE (web/js/drawing/dims.js, Stage 6B): dimensions, callouts, notes, centre marks on the sheet
  { name: 'drawing_dim', group: 'ANNOTATE', title: 'Dimension (M): pick lines / points / circles, move the label, click to place', label: 'Drawing: Dimension' },
  { name: 'drawing_ordinate', group: 'ANNOTATE', title: 'Ordinate Dimensions: pick a base edge or point, then the points to measure from it', label: 'Drawing: Ordinate Dimensions' },
  { name: 'drawing_callout', group: 'ANNOTATE', title: 'Hole Callout: pick a hole edge, click to place (size, depth, thread from the hole feature)', label: 'Drawing: Hole Callout' },
  { name: 'drawing_note', group: 'ANNOTATE', title: 'Note: click an edge for a leader (optional), click to place the text', label: 'Drawing: Note' },
  { name: 'drawing_centermark', group: 'ANNOTATE', title: 'Centre Mark: pick a circle (mark) or two lines / circles (centre line)', label: 'Drawing: Centre Mark', more: true },
  { name: 'drawing_partslist', group: 'ANNOTATE', title: 'Parts List: the bill of materials as a table on the sheet (drag to move)', label: 'Drawing: Parts List' },
  { name: 'drawing_balloon', group: 'ANNOTATE', title: 'Balloon: click a component in a view, click where the balloon goes', label: 'Drawing: Balloon' },
  { name: 'drawing_autoballoon', group: 'ANNOTATE', title: 'Auto Balloon: one balloon per component in the selected view', label: 'Drawing: Auto Balloon', more: true },
  { name: 'drawing_pdf', group: 'EXPORT', title: 'Export PDF (vector, true scale)', label: 'Drawing: Export PDF' },
  { name: 'drawing_dxf', group: 'EXPORT', title: 'Export DXF (layers, 1:1 paper size)', label: 'Drawing: Export DXF' },
  { name: 'drawing_print', group: 'EXPORT', title: 'Print the sheet: opens the PDF (true scale) in a new tab', label: 'Drawing: Print Sheet' },
  { name: 'drawing_svg', group: 'EXPORT', title: 'Export SVG', label: 'Drawing: Export SVG', more: true },
  { name: 'drawing_png', group: 'EXPORT', title: 'Export PNG image', label: 'Drawing: Export PNG', more: true },
  // SIMULATE tab (web/js/sim/mode.js, Stage 7A): strength check load cases; never part of the timeline
  { name: 'sim_new', group: 'STUDY', title: 'New Load Case: the part, its material and how it is printed', label: 'Simulate: New Load Case' },
  { name: 'sim_settings', group: 'STUDY', title: 'Load case settings: part, material, print layers, mesh, safety target', label: 'Simulate: Load Case Settings' },
  { name: 'sim_fixed', group: 'SUPPORTS', title: 'Fixed support: click the faces that are held (screwed, glued, clamped)', label: 'Simulate: Fixed Support' },
  { name: 'sim_pin', group: 'SUPPORTS', title: 'Pin support: click hole or shaft faces (held in place, free to turn)', label: 'Simulate: Pin Support' },
  { name: 'sim_slider', group: 'SUPPORTS', title: 'Slider support: click flat faces that rest on something (they slide but cannot move off it)', label: 'Simulate: Slider Support' },
  { name: 'sim_force', group: 'LOADS', title: 'Force: click the faces the load acts on (5 kg, 20 N, ...)', label: 'Simulate: Force / Weight' },
  { name: 'sim_pressure', group: 'LOADS', title: 'Pressure: click the faces under pressure (2 bar, 0.1 MPa)', label: 'Simulate: Pressure' },
  { name: 'sim_torque', group: 'LOADS', title: 'Torque: click a shaft or hole face (1.5 N*m about its axis)', label: 'Simulate: Torque' },
  { name: 'sim_gravity', group: 'LOADS', title: 'Gravity: the part\'s own weight', label: 'Simulate: Gravity' },
  { name: 'sim_deflect', group: 'LOADS', title: 'Deflect (snap fit): click the faces that are pushed a set distance; reads the strain at the root and the force needed', label: 'Simulate: Deflection (Snap Fit)' },
  { name: 'sim_sweep', group: 'WHAT IF', title: 'Parameter sweep: run the load case over a range of one parameter and find the smallest value that meets the target', label: 'Simulate: Parameter Sweep' },
  { name: 'sim_compare', group: 'WHAT IF', title: 'Compare two results side by side (load cases, or a kept reference before a design change)', label: 'Simulate: Compare' },
  { name: 'sim_report', group: 'WHAT IF', title: 'Report: one-page PDF with the picture, the answer and the inputs', label: 'Simulate: Report (PDF)' },
  { name: 'sim_run', group: 'SOLVE', title: 'Run the check: how much load the part holds before it breaks (estimate)', label: 'Simulate: Run' },
];

export const SOLID_GROUPS = ['CREATE', 'MODIFY', 'ASSEMBLE', 'PATTERN', 'CONSTRUCT', 'ADVANCED', 'MAKE', 'SEARCH'];
export const INSPECT_GROUPS = ['INSPECT'];
export const PRINT_GROUPS = ['SETUP', 'ORIENT', 'CHECK', 'OUTPUT'];
export const DRAWING_GROUPS = ['SHEET', 'VIEWS', 'ANNOTATE', 'EXPORT'];
export const SIM_GROUPS = ['STUDY', 'SUPPORTS', 'LOADS', 'SOLVE', 'WHAT IF'];

// toolbar groups in the [{group, tools: [[name, title, icon?], ...]}] shape used by renderToolbar
const toolGroups = (groups) => groups.map((group) => ({
  group, tools: COMMANDS.filter((c) => c.group === group).map((c) => (c.icon ? [c.name, c.title, c.icon] : [c.name, c.title])),
}));
export const SOLID_TOOLS = toolGroups(SOLID_GROUPS);
export const INSPECT_TOOLS = toolGroups(INSPECT_GROUPS);
export const PRINT_TOOLS = toolGroups(PRINT_GROUPS);
export const DRAWING_TOOLS = toolGroups(DRAWING_GROUPS);
export const SIM_TOOLS = toolGroups(SIM_GROUPS);
// tools listed here only appear in the group's ▾ dropdown (keeps the toolbar compact)
export const MORE_TOOLS = new Set(COMMANDS.filter((c) => c.more).map((c) => c.name));
export const COMMAND_PRESETS = Object.fromEntries(COMMANDS.filter((c) => c.preset).map((c) => [c.name, c.preset]));
export const COMMAND_LABELS = Object.fromEntries(COMMANDS.filter((c) => c.label).map((c) => [c.name, c.label]));
// open construct dialog -> the toolbar command to light up: {type: {mode: command}} (2H)
export const CONSTRUCT_MODE_TOOLS = {};
for (const c of COMMANDS) {
  const p = c.preset;
  if (!p || !['plane', 'axis', 'point'].includes(p.feature)) continue;
  const m = CONSTRUCT_MODE_TOOLS[p.feature] || (CONSTRUCT_MODE_TOOLS[p.feature] = {});
  if (!m[p.values.mode]) m[p.values.mode] = c.name;
}

// default feature names (Extrude1, ...) and ids (ex1, ...) per feature type
export const TYPE_NAMES = { sketch: 'Sketch', extrude: 'Extrude', revolve: 'Revolve', sweep: 'Sweep', loft: 'Loft', hole: 'Hole', fillet: 'Fillet', chamfer: 'Chamfer', shell: 'Shell', box: 'Box', cylinder: 'Cylinder', sphere: 'Sphere', torus: 'Torus', cone: 'Cone', thread: 'Thread', pattern_rect: 'RectPattern', pattern_circ: 'CircPattern', pattern_path: 'PathPattern', mirror: 'Mirror', align: 'Align', combine: 'Combine', move: 'Move', remove: 'Remove', plane: 'Plane', axis: 'Axis', point: 'Point', script: 'Script', import: 'Import', press_pull: 'PressPull', draft: 'Draft', split_body: 'Split', scale: 'Scale', coil: 'Coil', text: 'Text', delete_face: 'DeleteFace', rib: 'Rib', split_face: 'SplitFace', thicken: 'Thicken', joint_origin: 'JointOrigin' };
export const ID_PREFIXES = { sketch: 'sk', extrude: 'ex', revolve: 'rv', fillet: 'fl', chamfer: 'ch', hole: 'ho', press_pull: 'pp', delete_face: 'df', split_body: 'sp', draft: 'dr', split_face: 'sf', thicken: 'tk', joint_origin: 'jo' };
