// Joint glyphs (Stage 5A) and joint-origin triads. Mixed into Viewer.
//   setJointGlyphs(glyphs, triads)
//     glyphs: [{m: THREE.Matrix4 (world joint frame), dof: [{key, kind: 'rot'|'slide', axis}], status, size, hl}]
//             a ring around each rotation axis, a double arrow along each slide axis, a small square for rigid;
//             red when the joint has an error, brighter when highlighted (selected / being edited)
//     triads: [{m: Matrix4 (world frame), size, hover?, dim?, side?: 'a'|'b'}] X red, Y green, Z blue + a dot
// Drawn on top of the bodies (no depth test); not pickable.
import * as THREE from 'three';

const COL = { ok: 0xffb347, err: 0xff4d4d, hl: 0xffe08a };

function lineMat(color, opacity = 1) { return new THREE.LineBasicMaterial({ color, depthTest: false, transparent: true, opacity }); }

export class JointsViewPart {
  _jointGroup() {
    if (!this._jg) { this._jg = new THREE.Group(); this._jg.renderOrder = 40; this.world.add(this._jg); }
    return this._jg;
  }

  setJointGlyphs(glyphs, triads) {
    const g = this._jointGroup();
    for (const o of [...g.children]) { g.remove(o); o.traverse((x) => { if (x.geometry) x.geometry.dispose(); if (x.material) x.material.dispose(); }); }
    this.jointGlyphData = (glyphs || []).map((x) => ({ status: x.status, hl: !!x.hl, o: new THREE.Vector3().setFromMatrixPosition(x.m).toArray() }));
    for (const j of glyphs || []) g.add(this._jointGlyph(j));
    for (const t of triads || []) g.add(this._jointTriad(t));
  }

  _jointGlyph(j) {
    const grp = new THREE.Group();
    grp.matrixAutoUpdate = false; grp.matrix.copy(j.m);
    const s = j.size || 5;
    const color = j.status === 'error' ? COL.err : j.hl ? COL.hl : COL.ok;
    const add = (pts, op = 1) => { const ln = new THREE.Line(new THREE.BufferGeometry().setFromPoints(pts), lineMat(color, op)); ln.renderOrder = 41; grp.add(ln); };
    const dof = j.dof || [];
    if (!dof.length) {   // rigid: a small square + Z tick
      const q = s * 0.35;
      add([[-q, -q], [q, -q], [q, q], [-q, q], [-q, -q]].map(([x, y]) => new THREE.Vector3(x, y, 0)));
      add([new THREE.Vector3(0, 0, 0), new THREE.Vector3(0, 0, s * 0.6)]);
    }
    for (const d of dof) {
      const a = new THREE.Vector3(...d.axis).normalize();
      const u = Math.abs(a.x) < 0.9 ? new THREE.Vector3(1, 0, 0) : new THREE.Vector3(0, 1, 0);
      u.addScaledVector(a, -u.dot(a)).normalize();
      const w = new THREE.Vector3().crossVectors(a, u);
      if (d.kind === 'rot') {
        const pts = [], r = s * 0.55;
        for (let i = 0; i <= 40; i++) { const t = (i / 40) * Math.PI * 1.7; pts.push(u.clone().multiplyScalar(r * Math.cos(t)).addScaledVector(w, r * Math.sin(t))); }
        add(pts);
        const end = pts[pts.length - 1], tan = end.clone().sub(pts[pts.length - 2]).normalize();
        add([end.clone().addScaledVector(tan, -s * 0.15).addScaledVector(end.clone().normalize(), s * 0.08), end, end.clone().addScaledVector(tan, -s * 0.15).addScaledVector(end.clone().normalize(), -s * 0.08)]);
        add([a.clone().multiplyScalar(-s * 0.8), a.clone().multiplyScalar(s * 0.8)], 0.6);
      } else {
        const L = s * 0.9, h = s * 0.18;
        add([a.clone().multiplyScalar(-L), a.clone().multiplyScalar(L)]);
        for (const sg of [1, -1]) {
          const tip = a.clone().multiplyScalar(sg * L);
          add([tip.clone().addScaledVector(a, -sg * h).addScaledVector(u, h), tip, tip.clone().addScaledVector(a, -sg * h).addScaledVector(u, -h)]);
        }
      }
    }
    const dot = new THREE.Points(new THREE.BufferGeometry().setFromPoints([new THREE.Vector3()]), new THREE.PointsMaterial({ color, size: 7, sizeAttenuation: false, depthTest: false }));
    dot.renderOrder = 42; grp.add(dot);
    return grp;
  }

  _jointTriad(t) {
    const grp = new THREE.Group();
    grp.matrixAutoUpdate = false; grp.matrix.copy(t.m);
    const s = (t.size || 5) * (t.hover ? 1.1 : 1);
    const op = t.dim ? 0.55 : 1;
    const axes = [[1, 0, 0, 0xe05555], [0, 1, 0, 0x55c060], [0, 0, 1, 0x4a90e2]];
    for (const [x, y, z, c] of axes) {
      const ln = new THREE.Line(new THREE.BufferGeometry().setFromPoints([new THREE.Vector3(), new THREE.Vector3(x * s, y * s, z * s)]), lineMat(c, op));
      ln.renderOrder = 43; grp.add(ln);
      const cone = new THREE.Mesh(new THREE.ConeGeometry(s * 0.07, s * 0.22, 10), new THREE.MeshBasicMaterial({ color: c, depthTest: false, transparent: true, opacity: op }));
      cone.position.set(x * s, y * s, z * s);
      cone.quaternion.setFromUnitVectors(new THREE.Vector3(0, 1, 0), new THREE.Vector3(x, y, z));
      cone.renderOrder = 43; grp.add(cone);
    }
    const dot = new THREE.Points(new THREE.BufferGeometry().setFromPoints([new THREE.Vector3()]),
      new THREE.PointsMaterial({ color: t.hover ? 0xffffff : t.side === 'a' ? 0xffb347 : 0x8fd0ff, size: t.hover ? 9 : 8, sizeAttenuation: false, depthTest: false }));
    dot.renderOrder = 44; grp.add(dot);
    grp.userData = { triad: true, hover: !!t.hover, side: t.side || null };
    return grp;
  }

  // triads drawn now (tests): [{o: [x,y,z], z: [..], hover, side}]
  getJointTriads() {
    return (this._jg ? this._jg.children : []).filter((o) => o.userData.triad).map((o) => {
      const e = o.matrix.elements;
      return { o: [e[12], e[13], e[14]], x: [e[0], e[1], e[2]], z: [e[8], e[9], e[10]], hover: o.userData.hover, side: o.userData.side };
    });
  }
}
