// Motion checks (Stage 5B): red overlays for the interference command and the collision stop. Mixed into Viewer.
//   setOverlapMeshes([mesh data {pos, idx}])  the overlap volumes of the selected interference pair, in assembly
//                                              coordinates (drawn red, translucent, not pickable); [] clears
//   setContactTint([body ids] | null)          the bodies that touch at a collision stop are drawn red (a translucent
//                                              copy of each body's mesh at its placement)
import * as THREE from 'three';

const RED = 0xff2d2d;

export class MotionViewPart {
  _motionGroup() {
    if (!this._mg) { this._mg = new THREE.Group(); this._mg.name = 'motionOverlay'; this._mg.renderOrder = 6; this.world.add(this._mg); }
    return this._mg;
  }

  _clearMotion(tag) {
    const g = this._motionGroup();
    for (const o of [...g.children]) if (o.userData.motion === tag) { g.remove(o); if (o.userData.own) o.geometry.dispose(); o.material.dispose(); }
  }

  setOverlapMeshes(list) {
    this._clearMotion('overlap');
    const g = this._motionGroup();
    for (const data of list || []) {
      const m = this._previewMesh(data, RED, 0.85, 'overlap', null);
      for (const o of m) { o.userData.motion = 'overlap'; o.userData.own = true; o.raycast = () => {}; g.add(o); }
    }
    this.renderHighlights && this.renderHighlights();
  }

  setContactTint(ids) {
    this._clearMotion('contact');
    const g = this._motionGroup();
    for (const id of ids || []) {
      const b = this.bodies.get(id);
      if (!b || !b.mesh.visible) continue;
      const mat = new THREE.MeshBasicMaterial({ color: RED, transparent: true, opacity: 0.55, depthWrite: false, side: THREE.DoubleSide, polygonOffset: true, polygonOffsetFactor: -2, polygonOffsetUnits: -2 });
      const mesh = new THREE.Mesh(b.mesh.geometry, mat);
      mesh.matrixAutoUpdate = false;
      mesh.matrix.copy(b.mesh.matrix);
      mesh.userData = { kind: 'preview', role: 'contact', motion: 'contact', own: false };
      mesh.raycast = () => {};
      mesh.renderOrder = 7;
      g.add(mesh);
    }
  }
}
