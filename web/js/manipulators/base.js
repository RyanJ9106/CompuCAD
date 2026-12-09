// Shared pieces of the on-canvas handle widgets (linear.js, rotary.js, triad.js).
//
// A widget wraps one handle spec `h` (see viewer/manipulator.js `setHandles`) and owns a THREE.Group that the
// viewer adds to its handle root. Widgets are built in "pixel" units and scaled to world-per-pixel every frame,
// so they keep a constant on-screen size. Interface used by the viewer:
//   group                     THREE.Group (added to the scene by the viewer)
//   hits                      meshes to raycast for hover / grab
//   value                     current value (number, or [a, b] for planar handles)
//   place(V) -> {x, y, behind} | null   position the group for this frame; returns where the value box goes
//   setColor(active, cut)     hover / drag / cut colouring
//   beginDrag(V, e) -> state  remember what the drag needs
//   dragValue(V, e, state)    raw (unsnapped) value under the mouse, or null when it cannot be computed
//   setValue(v)               update geometry that depends on the value
//   dispose()
import * as THREE from 'three';

export const BLUE = 0x3d9df3, BLUE_HI = 0x8fd0ff, RED = 0xe5534b, RED_HI = 0xff7a72;
export const AXIS_COLORS = { X: 0xd9534f, Y: 0x5cb85c, Z: 0x428bca };

export const v3 = (a, fallback) => {
  if (a && a.isVector3) return a.clone();
  if (Array.isArray(a) && a.length === 3) return new THREE.Vector3(+a[0], +a[1], +a[2]);
  return fallback ? fallback.clone() : new THREE.Vector3();
};

// any unit vector perpendicular to n
export function perpendicular(n) {
  const t = Math.abs(n.z) < 0.9 ? new THREE.Vector3(0, 0, 1) : new THREE.Vector3(1, 0, 0);
  return new THREE.Vector3().crossVectors(t, n).normalize();
}

export const handleMat = (color = BLUE) => new THREE.MeshBasicMaterial({ color, depthTest: false, transparent: true });
export const hitMat = () => new THREE.MeshBasicMaterial({ visible: false, side: THREE.DoubleSide });

// smallest "nice" step at least `want` wide
export function niceStep(want, steps = [0.01, 0.02, 0.05, 0.1, 0.2, 0.5, 1, 2, 5, 10, 20, 50]) {
  return steps.find((s) => s >= want) || steps[steps.length - 1];
}

export function disposeTree(obj) {
  obj.traverse((o) => {
    if (o.geometry) o.geometry.dispose();
    if (o.material) (Array.isArray(o.material) ? o.material : [o.material]).forEach((m) => m.dispose());
  });
}

// point where the mouse ray meets the plane (point p, normal n); null when the ray is (nearly) parallel
export function rayPlane(V, e, p, n, minCos = 0.05) {
  const r = V.ray(e).ray;
  if (Math.abs(r.direction.dot(n)) < minCos) return null;
  const out = new THREE.Vector3();
  return r.intersectPlane(new THREE.Plane().setFromNormalAndCoplanarPoint(n, p), out) ? out : null;
}

export class Handle {
  constructor(h) {
    this.h = h;
    this.key = h.key;
    this.value = h.value;
    this.group = new THREE.Group();
    this.hits = [];
    this.parts = [];  // coloured meshes
  }

  setColor(active, cut) {
    const base = this.h.color != null ? this.h.color : BLUE;
    const col = cut ? (active ? RED_HI : RED) : (active ? (this.h.color != null ? new THREE.Color(base).lerp(new THREE.Color(0xffffff), 0.45) : BLUE_HI) : base);
    this.parts.forEach((o) => o.material.color.set(col));
  }

  setValue(v) { this.value = v; }

  dispose() { disposeTree(this.group); }
}
