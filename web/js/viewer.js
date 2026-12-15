// Three.js viewport. The Viewer class is assembled from section modules in ./viewer/ (each one owns a
// group of methods, mixed into Viewer.prototype below), so separate features can be worked on in
// separate files. Shared sketch-geometry helpers are re-exported from here for existing imports.
import * as THREE from 'three';
import { BodiesPart } from './viewer/bodies.js';
import { CameraPart } from './viewer/camera.js';
import { ConstructionPart } from './viewer/construction.js';
import { CosmeticPart } from './viewer/cosmetic.js';
import { DisplayPart } from './viewer/display.js';
import { EventsPart } from './viewer/events.js';
import { ManipulatorPart } from './viewer/manipulator.js';
import { PickingPart } from './viewer/picking.js';
import { PreviewPart } from './viewer/preview.js';
import { JointsViewPart } from './viewer/joints.js';
import { MotionViewPart } from './viewer/motion.js';
import { SimViewPart } from './viewer/sim.js';
import { ViewCube } from './viewer/viewcube.js';

export {
  arcPoints, buildSketchLines, distSeg, ellipsePoints, entityPointIds, entityPolyline, planeBasis, regionMesh,
  splineBeziers, splinePoints, to3,
} from './viewer/sketchgeom.js';

export class Viewer {
  constructor(canvas, cubeCanvas, labels) {
    this.canvas = canvas;
    this.labels = labels;
    this.renderer = new THREE.WebGLRenderer({ canvas, antialias: true, preserveDrawingBuffer: true });
    this.renderer.setPixelRatio(window.devicePixelRatio);
    this.renderer.localClippingEnabled = true;
    this.scene = new THREE.Scene();
    this.persp = new THREE.PerspectiveCamera(35, 1, 0.1, 100000);
    this.ortho = new THREE.OrthographicCamera(-1, 1, 1, -1, -100000, 100000);
    this.useOrtho = false;
    this.camera = this.persp;
    this.target = new THREE.Vector3(0, 0, 0);
    this.dist = 300;
    this.dir = new THREE.Vector3(1, -1.2, 0.9).normalize(); // from target to camera
    this.up = new THREE.Vector3(0, 0, 1);
    this.displayMode = 0; // 0 shaded+edges, 1 shaded, 2 wireframe
    this.bodies = new Map(); // id -> {mesh, edges, data}
    this.meshCache = new Map(); // key -> geometry data
    this.pick = { faces: false, edges: false, bodies: false, profiles: false, planes: false, axes: false };
    this.onPick = null; this.onHover = null; this.onContext = null; this.onPointer = null;
    this.overlayFns = [];
    this.sectionPlane = null;
    this.overhang = null;

    this._setupScene();
    this._setupEvents();
    this.cube = new ViewCube(cubeCanvas, this);
    this.resize();
    new ResizeObserver(() => this.resize()).observe(canvas.parentElement);
    this.applyCamera();
    const loop = () => { this.render(); requestAnimationFrame(loop); };
    requestAnimationFrame(loop);
  }

  _setupScene() {
    const s = this.scene;
    // studio lighting: sky/ground fill, a key light above the camera, a cooler rim light from behind (camera.js places both)
    s.add(new THREE.HemisphereLight(0xf4f7ff, 0x3a4250, 1.0));
    this.keyLight = new THREE.DirectionalLight(0xfffaf2, 1.7);
    s.add(this.keyLight);
    s.add(this.keyLight.target);
    this.rimLight = new THREE.DirectionalLight(0xbfd4ff, 0.45);
    s.add(this.rimLight);
    s.add(this.rimLight.target);
    // viewport background: soft vertical gradient (opaque, so screenshots keep it)
    const bg = document.createElement('canvas'); bg.width = 2; bg.height = 256;
    const gx = bg.getContext('2d'), gr = gx.createLinearGradient(0, 0, 0, 256);
    gr.addColorStop(0, '#3c4552'); gr.addColorStop(0.55, '#2b313a'); gr.addColorStop(1, '#1d2127');
    gx.fillStyle = gr; gx.fillRect(0, 0, 2, 256);
    const tex = new THREE.CanvasTexture(bg);
    if ('SRGBColorSpace' in THREE) tex.colorSpace = THREE.SRGBColorSpace;
    s.background = tex;
    this.world = new THREE.Group(); s.add(this.world);
    this.bodyGroup = new THREE.Group(); this.world.add(this.bodyGroup);
    this.hlGroup = new THREE.Group(); this.world.add(this.hlGroup);
    this.sketchGroup = new THREE.Group(); this.world.add(this.sketchGroup);
    this.profileGroup = new THREE.Group(); this.world.add(this.profileGroup);
    this.activeSketchGroup = new THREE.Group(); this.world.add(this.activeSketchGroup);
    this.previewGroup = new THREE.Group(); this.world.add(this.previewGroup);
    this.planeGroup = new THREE.Group(); this.world.add(this.planeGroup);
    // grid (XY plane, Z up)
    this.grid = new THREE.Group();
    const g1 = new THREE.GridHelper(500, 50, 0x55606e, 0x3a424c); g1.rotation.x = Math.PI / 2;
    const g2 = new THREE.GridHelper(500, 500, 0x313840, 0x313840); g2.rotation.x = Math.PI / 2; g2.position.z = -0.01;
    g2.material.transparent = true; g2.material.opacity = 0.35;
    g1.material.transparent = true; g1.material.opacity = 0.8;
    this.grid.add(g2, g1);
    const axis = (a, b, c) => { const g = new THREE.BufferGeometry().setFromPoints([a, b]); return new THREE.Line(g, new THREE.LineBasicMaterial({ color: c })); };
    this.grid.add(axis(new THREE.Vector3(0, 0, 0), new THREE.Vector3(250, 0, 0), 0xd9534f));
    this.grid.add(axis(new THREE.Vector3(0, 0, 0), new THREE.Vector3(0, 250, 0), 0x5cb85c));
    this.grid.add(axis(new THREE.Vector3(0, 0, 0), new THREE.Vector3(0, 0, 60), 0x428bca));
    this.world.add(this.grid);
    // printer bed
    this.bed = new THREE.Group(); this.bed.visible = false; this.world.add(this.bed);
    this.setBed(256, 256);
    // origin planes
    this.originPlanes = [];
    const mk = (name, quat, color) => {
      const m = new THREE.Mesh(new THREE.PlaneGeometry(60, 60), new THREE.MeshBasicMaterial({ color, transparent: true, opacity: 0.12, side: THREE.DoubleSide, depthWrite: false }));
      m.quaternion.copy(quat); m.position.set(0, 0, 0);
      const edges = new THREE.LineSegments(new THREE.EdgesGeometry(m.geometry), new THREE.LineBasicMaterial({ color, transparent: true, opacity: 0.6 }));
      m.add(edges);
      m.userData = { kind: 'plane', name };
      m.visible = false;
      this.planeGroup.add(m); this.originPlanes.push(m);
    };
    mk('XY', new THREE.Quaternion(), 0x428bca);
    mk('XZ', new THREE.Quaternion().setFromAxisAngle(new THREE.Vector3(1, 0, 0), Math.PI / 2), 0x5cb85c);
    mk('YZ', new THREE.Quaternion().setFromAxisAngle(new THREE.Vector3(0, 1, 0), Math.PI / 2), 0xd9534f);
    this.constructionPlanes = new THREE.Group(); this.world.add(this.constructionPlanes);
    // origin axes for picking ({kind:'axis', name}); drawn by the grid, so these segments stay invisible.
    // pickAt() tests them (and construction axes) with a fat screen-space tolerance, see PickingPart._pickAxis
    this.originAxes = new THREE.Group(); this.world.add(this.originAxes);
    for (const [name, end] of [['X', [250, 0, 0]], ['Y', [0, 250, 0]], ['Z', [0, 0, 60]]]) {
      const a = new THREE.Vector3(), b = new THREE.Vector3(...end);
      const ln = new THREE.Line(new THREE.BufferGeometry().setFromPoints([a, b]), new THREE.LineBasicMaterial());
      ln.visible = false; ln.userData = { kind: 'axis', name, a, b };
      this.originAxes.add(ln);
    }
  }

  setBed(w, d) {
    this.bed.clear();
    this.bedSize = [w, d];
    const pts = [[0, 0], [w, 0], [w, d], [0, d], [0, 0]].map(([x, y]) => new THREE.Vector3(x - w / 2, y - d / 2, 0));
    const ln = new THREE.Line(new THREE.BufferGeometry().setFromPoints(pts), new THREE.LineBasicMaterial({ color: 0xf39c34 }));
    const fill = new THREE.Mesh(new THREE.PlaneGeometry(w, d), new THREE.MeshBasicMaterial({ color: 0xf39c34, transparent: true, opacity: 0.05, depthWrite: false }));
    fill.position.z = -0.02;
    this.bed.add(ln, fill);
  }

  // ---------------------------------------------------------------- render
  addOverlay(fn) { this.overlayFns.push(fn); }

  render() {
    if (this.manip) this._placeManip();
    this.renderer.setClearColor(0x2b313a);
    this.renderer.render(this.scene, this.camera);
    for (const fn of this.overlayFns) fn();
    this.cube.render();
  }

  screenshot() { this.render(); return this.renderer.domElement.toDataURL('image/png'); }
}

// copy the section methods onto Viewer.prototype (same descriptors as class methods: non-enumerable)
function mixin(target, ...parts) {
  for (const part of parts) {
    for (const name of Object.getOwnPropertyNames(part.prototype)) {
      if (name === 'constructor') continue;
      if (Object.prototype.hasOwnProperty.call(target.prototype, name)) throw new Error(`Viewer.${name} is defined twice`);
      Object.defineProperty(target.prototype, name, Object.getOwnPropertyDescriptor(part.prototype, name));
    }
  }
}

mixin(Viewer, CameraPart, EventsPart, BodiesPart, PickingPart, DisplayPart, ManipulatorPart);
mixin(Viewer, PreviewPart); // feature preview while a dialog is open (F3)
mixin(Viewer, ConstructionPart); // construction planes / axes / points (2H)
mixin(Viewer, CosmeticPart); // cosmetic threads (2E)
mixin(Viewer, JointsViewPart); // joint glyphs and joint-origin triads (5A)
mixin(Viewer, MotionViewPart); // interference overlap / collision contact overlays (5B)
mixin(Viewer, SimViewPart); // strength check glyphs, colour map, probe (7A)
