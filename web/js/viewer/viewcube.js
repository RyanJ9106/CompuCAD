// Navigation view cube (top-right corner).
import * as THREE from 'three';

export class ViewCube {
  constructor(canvas, viewer) {
    this.viewer = viewer;
    this.renderer = new THREE.WebGLRenderer({ canvas, antialias: true, alpha: true });
    this.renderer.setPixelRatio(window.devicePixelRatio);
    this.renderer.setSize(120, 120, false);
    this.scene = new THREE.Scene();
    this.camera = new THREE.OrthographicCamera(-1.6, 1.6, 1.6, -1.6, 0.1, 10);
    const labels = ['RIGHT', 'LEFT', 'BACK', 'FRONT', 'TOP', 'BOTTOM']; // +x -x +y -y +z -z
    const mats = labels.map((t) => {
      const c = document.createElement('canvas'); c.width = c.height = 128;
      const g = c.getContext('2d');
      g.fillStyle = '#d6dde6'; g.fillRect(0, 0, 128, 128);
      g.strokeStyle = '#7d8896'; g.lineWidth = 4; g.strokeRect(2, 2, 124, 124);
      g.fillStyle = '#2b313a'; g.font = 'bold 24px Segoe UI, sans-serif'; g.textAlign = 'center'; g.textBaseline = 'middle';
      g.fillText(t, 64, 64);
      const tex = new THREE.CanvasTexture(c);
      tex.colorSpace = THREE.SRGBColorSpace;
      return new THREE.MeshBasicMaterial({ map: tex });
    });
    this.cube = new THREE.Mesh(new THREE.BoxGeometry(1.6, 1.6, 1.6), mats);
    // BoxGeometry material order: +x,-x,+y,-y,+z,-z. Text orientation fix for Z-up:
    this.scene.add(this.cube);
    const ax = (d, c) => { const g = new THREE.BufferGeometry().setFromPoints([new THREE.Vector3(-0.8, -0.8, -0.8), new THREE.Vector3(-0.8, -0.8, -0.8).add(d)]); return new THREE.Line(g, new THREE.LineBasicMaterial({ color: c })); };
    this.scene.add(ax(new THREE.Vector3(2.0, 0, 0), 0xd9534f), ax(new THREE.Vector3(0, 2.0, 0), 0x5cb85c), ax(new THREE.Vector3(0, 0, 2.0), 0x428bca));
    this.hl = new THREE.Mesh(new THREE.BoxGeometry(0.5, 0.5, 0.5), new THREE.MeshBasicMaterial({ color: 0x3d9df3, transparent: true, opacity: 0.6, depthTest: false }));
    this.hl.visible = false; this.scene.add(this.hl);
    canvas.addEventListener('pointermove', (e) => { this._move(e); this.viewer.requestRender(); });
    canvas.addEventListener('pointerleave', () => { this.hl.visible = false; this.viewer.requestRender(); });
    canvas.addEventListener('click', (e) => this._click(e));
    this.canvas = canvas;
    this._fixTextures();
  }

  _fixTextures() {
    // rotate textures so labels read upright with Z up
    const rot = [Math.PI / 2, -Math.PI / 2, Math.PI, 0, 0, Math.PI];
    this.cube.material.forEach((m, i) => { m.map.center.set(0.5, 0.5); m.map.rotation = rot[i]; });
  }

  _dirAt(e) {
    const r = this.canvas.getBoundingClientRect();
    const ndc = new THREE.Vector2(((e.clientX - r.left) / r.width) * 2 - 1, -((e.clientY - r.top) / r.height) * 2 + 1);
    const rc = new THREE.Raycaster(); rc.setFromCamera(ndc, this.camera);
    const h = rc.intersectObject(this.cube, false)[0];
    if (!h) return null;
    const p = h.point.clone().divideScalar(0.8);
    const d = new THREE.Vector3(Math.abs(p.x) > 0.6 ? Math.sign(p.x) : 0, Math.abs(p.y) > 0.6 ? Math.sign(p.y) : 0, Math.abs(p.z) > 0.6 ? Math.sign(p.z) : 0);
    return d.lengthSq() ? d : null;
  }

  _move(e) {
    const d = this._dirAt(e);
    this.hl.visible = !!d;
    if (d) {
      this.hl.position.copy(d).multiplyScalar(0.8);
      this.hl.scale.set(d.x ? 0.1 : 2.6, d.y ? 0.1 : 2.6, d.z ? 0.1 : 2.6).multiplyScalar(1);
      const nz = [d.x, d.y, d.z].filter((v) => v !== 0).length;
      if (nz >= 2) this.hl.scale.set(d.x ? 0.5 : 2.6, d.y ? 0.5 : 2.6, d.z ? 0.5 : 2.6);
      if (nz === 3) this.hl.scale.set(0.5, 0.5, 0.5);
      if (nz === 1) this.hl.scale.set(d.x ? 0.05 : 1.6, d.y ? 0.05 : 1.6, d.z ? 0.05 : 1.6);
    }
  }

  _click(e) {
    const d = this._dirAt(e);
    if (!d) return;
    let up = new THREE.Vector3(0, 0, 1);
    if (Math.abs(d.z) > 0 && d.x === 0 && d.y === 0) up = new THREE.Vector3(0, d.z > 0 ? 1 : -1, 0).multiplyScalar(d.z > 0 ? 1 : -1).set(0, 1, 0);
    if (d.z < 0 && d.x === 0 && d.y === 0) up = new THREE.Vector3(0, -1, 0);
    this.viewer.animateTo(d, up);
  }

  render() {
    const v = this.viewer;
    this.camera.position.copy(v.dir).multiplyScalar(4);
    this.camera.up.copy(v.up);
    this.camera.lookAt(0, 0, 0);
    this.renderer.render(this.scene, this.camera);
  }
}
