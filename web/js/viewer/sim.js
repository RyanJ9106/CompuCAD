// Strength check display (SIMULATE tab, web/js/sim/mode.js): support / load glyphs drawn on the model, the result
// colour map on the solver's boundary mesh (optionally deformed), hover probe. Mixed into Viewer.
// Everything is built in the body's own (component) frame and drawn with the body's placement matrix M.
import * as THREE from 'three';

// colour map stops (blue -> cyan -> green -> yellow -> red); t in 0..1
const STOPS = [[0, 0x2f5bff], [0.25, 0x22c4e8], [0.5, 0x3fd25c], [0.75, 0xf2d33c], [1, 0xe5342b]].map(([t, c]) => [t, new THREE.Color(c)]);
export function simColor(t, out = new THREE.Color()) {
  t = Math.min(1, Math.max(0, Number.isFinite(t) ? t : 1));
  for (let i = 1; i < STOPS.length; i++) {
    if (t <= STOPS[i][0]) { const [t0, c0] = STOPS[i - 1], [t1, c1] = STOPS[i]; return out.copy(c0).lerp(c1, (t - t0) / (t1 - t0)); }
  }
  return out.copy(STOPS[STOPS.length - 1][1]);
}
export const SIM_GRADIENT = STOPS.map(([t, c]) => `#${c.getHexString()} ${Math.round(t * 100)}%`).join(', ');

// text sprite (screen-sized): white text on a dark rounded box with a coloured edge
function textSprite(text, color = 0xffffff, h = 0.024) {
  const cv = document.createElement('canvas');
  const fs = 30, pad = 10;
  const cx = cv.getContext('2d');
  cx.font = `600 ${fs}px sans-serif`;
  const w = Math.ceil(cx.measureText(text).width) + pad * 2, hh = fs + pad * 1.4;
  cv.width = w; cv.height = hh;
  const c2 = cv.getContext('2d');
  c2.fillStyle = 'rgba(20,24,30,0.85)';
  c2.strokeStyle = '#' + new THREE.Color(color).getHexString(); c2.lineWidth = 3;
  const r = 9;
  c2.beginPath(); c2.moveTo(r, 1.5); c2.lineTo(w - r, 1.5); c2.quadraticCurveTo(w - 1.5, 1.5, w - 1.5, r); c2.lineTo(w - 1.5, hh - r); c2.quadraticCurveTo(w - 1.5, hh - 1.5, w - r, hh - 1.5);
  c2.lineTo(r, hh - 1.5); c2.quadraticCurveTo(1.5, hh - 1.5, 1.5, hh - r); c2.lineTo(1.5, r); c2.quadraticCurveTo(1.5, 1.5, r, 1.5); c2.fill(); c2.stroke();
  c2.fillStyle = '#fff'; c2.font = `600 ${fs}px sans-serif`; c2.textBaseline = 'middle'; c2.fillText(text, pad, hh / 2 + 1);
  const tex = new THREE.CanvasTexture(cv);
  const sp = new THREE.Sprite(new THREE.SpriteMaterial({ map: tex, depthTest: false, sizeAttenuation: false }));
  sp.scale.set(h * w / hh, h, 1); sp.center.set(0, 0); sp.renderOrder = 12;
  return sp;
}

function arrowMesh(tail, tip, color, len) {
  const g = new THREE.Group();
  const d = tip.clone().sub(tail); const L = d.length(); if (L < 1e-9) return g;
  d.normalize();
  const hl = Math.min(L * 0.4, len * 0.3), hr = len * 0.09, sr = len * 0.035;
  const mat = new THREE.MeshLambertMaterial({ color, emissive: new THREE.Color(color).multiplyScalar(0.35) });
  const shaft = new THREE.Mesh(new THREE.CylinderGeometry(sr, sr, L - hl, 10), mat);
  const head = new THREE.Mesh(new THREE.ConeGeometry(hr, hl, 14), mat);
  const q = new THREE.Quaternion().setFromUnitVectors(new THREE.Vector3(0, 1, 0), d);
  shaft.quaternion.copy(q); head.quaternion.copy(q);
  shaft.position.copy(tail).addScaledVector(d, (L - hl) / 2);
  head.position.copy(tip).addScaledVector(d, -hl / 2);
  g.add(shaft, head);
  return g;
}

export class SimViewPart {
  _simG(key) {
    if (!this[key]) { this[key] = new THREE.Group(); this.world.add(this[key]); }
    return this[key];
  }

  _simClear(g) {
    g.traverse((o) => { if (o.geometry && !o.userData.shared) o.geometry.dispose(); if (o.material) { if (o.material.map) o.material.map.dispose(); o.material.dispose(); } });
    g.clear();
  }

  // triangles of a body face: {pts: [Vector3 centroids], nrm: [Vector3], area: [n], idx: Uint32Array, geo}
  simFaceTris(bodyId, index) {
    const b = this.bodies.get(bodyId); if (!b) return null;
    const f = b.data.faces[index]; if (!f) return null;
    const g = b.mesh.geometry, P = g.getAttribute('position'), N = g.getAttribute('normal'), I = g.index.array;
    const pts = [], nrm = [], area = [];
    const a = new THREE.Vector3(), c = new THREE.Vector3(), e = new THREE.Vector3();
    for (let k = f.s; k < f.s + f.c; k += 3) {
      const i0 = I[k], i1 = I[k + 1], i2 = I[k + 2];
      a.fromBufferAttribute(P, i0); c.fromBufferAttribute(P, i1); e.fromBufferAttribute(P, i2);
      const cen = a.clone().add(c).add(e).multiplyScalar(1 / 3);
      const ar = c.clone().sub(a).cross(e.clone().sub(a)).length() / 2;
      const n = new THREE.Vector3().fromBufferAttribute(N, i0).add(new THREE.Vector3().fromBufferAttribute(N, i1)).add(new THREE.Vector3().fromBufferAttribute(N, i2)).normalize();
      pts.push(cen); nrm.push(n); area.push(ar);
    }
    return { pts, nrm, area, idx: I.slice(f.s, f.s + f.c), geo: g, info: f };
  }

  // spread sample triangles of a face (farthest point sampling from the one nearest the area centre)
  _simSamples(ft, n) {
    if (!ft.pts.length) return [];
    let tot = 0; const cen = new THREE.Vector3();
    ft.pts.forEach((p, i) => { cen.addScaledVector(p, ft.area[i]); tot += ft.area[i]; });
    if (tot > 0) cen.multiplyScalar(1 / tot);
    const cand = ft.pts.length > 400 ? ft.pts.map((p, i) => i).filter((i) => i % Math.ceil(ft.pts.length / 400) === 0) : ft.pts.map((p, i) => i);
    let first = cand[0], bd = Infinity;
    for (const i of cand) { const d = ft.pts[i].distanceToSquared(cen); if (d < bd) { bd = d; first = i; } }
    const out = [first];
    const dmin = cand.map((i) => ft.pts[i].distanceToSquared(ft.pts[first]));
    while (out.length < n) {
      let bi = -1, bv = 0;
      cand.forEach((i, k) => { if (dmin[k] > bv) { bv = dmin[k]; bi = k; } });
      if (bi < 0 || bv < 1e-6) break;
      const i = cand[bi]; out.push(i);
      cand.forEach((j, k) => { dmin[k] = Math.min(dmin[k], ft.pts[j].distanceToSquared(ft.pts[i])); });
    }
    return out;
  }

  // glyphs = [{kind: support|load, type, color, faces: [{bodyId, index}], dir: 'normal' | [x,y,z] (world) | null,
  //   pull?: bool, label, axis?: {o, d} (component frame), center?: [x,y,z] (component frame, gravity), M: Matrix4 | null}]
  // size = arrow length (mm)
  setSimGlyphs(glyphs, size) {
    const G = this._simG('simGlyphs');
    this._simClear(G);
    for (const gl of glyphs || []) {
      const grp = new THREE.Group();
      const M = gl.M || null;
      const rot = M ? new THREE.Matrix3().setFromMatrix4(M) : null;
      const W = (p) => (M ? p.clone().applyMatrix4(M) : p.clone());
      const Wn = (n) => (rot ? n.clone().applyMatrix3(rot).normalize() : n.clone());
      let labelAt = null;
      for (const fr of gl.faces || []) {
        const ft = this.simFaceTris(fr.bodyId, fr.index); if (!ft) continue;
        // tint the face (not over a colour map)
        if (gl.tint !== false) {
          const tg = new THREE.BufferGeometry();
          tg.setAttribute('position', ft.geo.getAttribute('position'));
          tg.setIndex(new THREE.BufferAttribute(ft.idx, 1));
          const tint = new THREE.Mesh(tg, new THREE.MeshBasicMaterial({ color: gl.color, transparent: true, opacity: 0.5, polygonOffset: true, polygonOffsetFactor: -2, polygonOffsetUnits: -2, side: THREE.DoubleSide, depthWrite: false }));
          tint.userData.shared = true;   // its position attribute is the body mesh's: never dispose it
          if (M) { tint.matrixAutoUpdate = false; tint.matrix.copy(M); }
          grp.add(tint);
        }
        const isCyl = ft.info && (ft.info.t === 'cylinder' || ft.info.t === 'cone');
        if (gl.type === 'pin' || (gl.type === 'torque' && isCyl)) {
          // ring round the cylinder axis at the face centre (pin) / curved arrow (torque)
          const ax = gl.axis || null;
          let tot = 0; const c = new THREE.Vector3();
          ft.pts.forEach((p, i) => { c.addScaledVector(p, ft.area[i]); tot += ft.area[i]; }); if (tot) c.multiplyScalar(1 / tot);
          const d = ax ? new THREE.Vector3(...ax.d).normalize() : new THREE.Vector3(...((ft.info && ft.info.axis) || [0, 0, 1])).normalize();
          if (ax) { const o = new THREE.Vector3(...ax.o); c.copy(o.addScaledVector(d, c.clone().sub(o).dot(d))); }
          const r = (ft.info && ft.info.r) || size * 0.25;
          const R = gl.type === 'pin' ? r * 1.25 + size * 0.04 : r * 1.5 + size * 0.1;
          const arc = gl.type === 'pin' ? Math.PI * 2 : Math.PI * 1.5;
          const tor = new THREE.Mesh(new THREE.TorusGeometry(R, size * (gl.type === 'pin' ? 0.03 : 0.035), 8, 48, arc), new THREE.MeshLambertMaterial({ color: gl.color, emissive: new THREE.Color(gl.color).multiplyScalar(0.35) }));
          tor.quaternion.setFromUnitVectors(new THREE.Vector3(0, 0, 1), Wn(d));
          tor.position.copy(W(c));
          grp.add(tor);
          if (gl.type === 'torque') {
            // arrow head at the end of the arc (torus arcs start on +x of its own frame and turn about +z)
            const loc = new THREE.Vector3(Math.cos(arc) * R, Math.sin(arc) * R, 0), tan = new THREE.Vector3(-Math.sin(arc), Math.cos(arc), 0);
            const head = new THREE.Mesh(new THREE.ConeGeometry(size * 0.09, size * 0.25, 14), tor.material);
            head.quaternion.setFromUnitVectors(new THREE.Vector3(0, 1, 0), tan.clone().applyQuaternion(tor.quaternion));
            head.position.copy(loc.applyQuaternion(tor.quaternion).add(tor.position)).addScaledVector(tan.clone().applyQuaternion(tor.quaternion), size * 0.1);
            grp.add(head);
          }
          if (!labelAt) labelAt = W(c).addScaledVector(Wn(d), size * 0.15);
          continue;
        }
        const n = gl.kind === 'support' ? 3 : 5;
        for (const i of this._simSamples(ft, n)) {
          const p = W(ft.pts[i]), nOut = Wn(ft.nrm[i]);
          if (gl.kind === 'support') {
            // cone touching the face from outside + a ground plate
            const h = size * 0.22;
            const cone = new THREE.Mesh(new THREE.ConeGeometry(size * 0.1, h, 4), new THREE.MeshLambertMaterial({ color: gl.color, emissive: new THREE.Color(gl.color).multiplyScalar(0.3) }));
            cone.quaternion.setFromUnitVectors(new THREE.Vector3(0, -1, 0), nOut.clone().negate());
            cone.position.copy(p).addScaledVector(nOut, h / 2);
            const plate = new THREE.Mesh(new THREE.CylinderGeometry(size * 0.15, size * 0.15, size * 0.025, 16), cone.material);
            plate.quaternion.setFromUnitVectors(new THREE.Vector3(0, 1, 0), nOut);
            plate.position.copy(p).addScaledVector(nOut, h);
            grp.add(cone, plate);
            if (!labelAt) labelAt = p.clone().addScaledVector(nOut, h * 1.3);
          } else {
            const dir = gl.dir === 'normal' || !gl.dir ? nOut.clone().negate() : new THREE.Vector3(...gl.dir).normalize();
            const L = size * (gl.type === 'pressure' ? 0.55 : 1);
            const pull = dir.dot(nOut) > 0.05;   // pulls away from the face: the arrow starts on it
            const tail = pull ? p.clone() : p.clone().addScaledVector(dir, -L), tip = pull ? p.clone().addScaledVector(dir, L) : p.clone();
            grp.add(arrowMesh(tail, tip, gl.color, size));
            if (!labelAt) labelAt = pull ? tip.clone() : tail.clone();
          }
        }
      }
      if (gl.type === 'pressure' && gl.inner && gl.center) {   // all inner faces: arrows pushing outwards from the middle
        const c = W(new THREE.Vector3(...gl.center));
        for (const d of [[1, 0, 0], [-1, 0, 0], [0, 1, 0], [0, -1, 0], [0, 0, 1], [0, 0, -1]]) {
          const dv = Wn(new THREE.Vector3(...d));
          grp.add(arrowMesh(c.clone().addScaledVector(dv, size * 0.1), c.clone().addScaledVector(dv, size * 0.55), gl.color, size));
        }
        labelAt = c.clone();
      }
      if (gl.type === 'gravity' && gl.center) {
        const c = W(new THREE.Vector3(...gl.center));
        const dir = new THREE.Vector3(...(gl.dir && gl.dir !== 'normal' ? gl.dir : [0, 0, -1])).normalize();
        grp.add(arrowMesh(c.clone().addScaledVector(dir, -size * 0.5), c.clone().addScaledVector(dir, size * 0.7), gl.color, size));
        labelAt = c.clone().addScaledVector(dir, -size * 0.5);
      }
      if (gl.label && labelAt) { const sp = textSprite(gl.label, gl.color); sp.position.copy(labelAt); grp.add(sp); }
      G.add(grp);
    }
  }

  // result colour map: r = {p: Float32Array xyz, tri: Uint32Array, values: Float32Array per node, disp: Float32Array xyz,
  //   scale (deformation factor), range: [lo, hi], invert (high = blue), M (Matrix4 | null), weakest?: {p, label}} | null
  setSimResult(r) {
    const G = this._simG('simResult');
    this._simClear(G);
    this.simRes = r || null;
    if (!r) return;
    const n = r.p.length / 3;
    const pos = new Float32Array(r.p.length);
    for (let i = 0; i < r.p.length; i++) pos[i] = r.p[i] + (r.scale || 0) * r.disp[i];
    const col = new Float32Array(n * 3), c = new THREE.Color();
    const [lo, hi] = r.range, span = hi - lo || 1;
    for (let i = 0; i < n; i++) {
      let t = (r.values[i] - lo) / span; if (r.invert) t = 1 - t;
      simColor(t, c); col[i * 3] = c.r; col[i * 3 + 1] = c.g; col[i * 3 + 2] = c.b;
    }
    const g = new THREE.BufferGeometry();
    g.setAttribute('position', new THREE.BufferAttribute(pos, 3));
    g.setAttribute('color', new THREE.BufferAttribute(col, 3));
    g.setIndex(new THREE.BufferAttribute(r.tri, 1));
    g.computeVertexNormals(); g.computeBoundingSphere();
    const mesh = new THREE.Mesh(g, new THREE.MeshLambertMaterial({ vertexColors: true, side: THREE.DoubleSide, emissive: 0x222222 }));
    mesh.userData = { simResult: true };
    if (r.M) { mesh.matrixAutoUpdate = false; mesh.matrix.copy(r.M); }
    G.add(mesh);
    this.simMesh = mesh;
    if (r.weakest) {
      const p = new THREE.Vector3(...r.weakest.p);
      const k = r.weakest.k;
      if (k != null && k >= 0 && k < n) p.set(pos[k * 3], pos[k * 3 + 1], pos[k * 3 + 2]);
      if (r.M) p.applyMatrix4(r.M);
      const s = r.weakest.size || 2;
      const dot = new THREE.Mesh(new THREE.SphereGeometry(s, 16, 10), new THREE.MeshBasicMaterial({ color: 0xffffff, depthTest: false }));
      const ring = new THREE.Mesh(new THREE.SphereGeometry(s * 0.6, 16, 10), new THREE.MeshBasicMaterial({ color: 0xe5342b, depthTest: false }));
      dot.position.copy(p); ring.position.copy(p); dot.renderOrder = 11; ring.renderOrder = 12;
      G.add(dot, ring);
      if (r.weakest.label) { const sp = textSprite(r.weakest.label, 0xe5342b, 0.024); sp.position.copy(p); G.add(sp); }
    }
  }

  // value of the shown result under the mouse: {value, point (world), k (nearest node)} | null
  simProbe(e) {
    const r = this.simRes, m = this.simMesh;
    if (!r || !m || !m.parent) return null;
    const hit = this.ray(this.ndc(e)).intersectObject(m, false)[0];
    if (!hit || !hit.face) return null;
    const P = m.geometry.getAttribute('position');
    const a = new THREE.Vector3().fromBufferAttribute(P, hit.face.a).applyMatrix4(m.matrixWorld);
    const b = new THREE.Vector3().fromBufferAttribute(P, hit.face.b).applyMatrix4(m.matrixWorld);
    const c = new THREE.Vector3().fromBufferAttribute(P, hit.face.c).applyMatrix4(m.matrixWorld);
    const w = new THREE.Vector3();
    new THREE.Triangle(a, b, c).getBarycoord(hit.point, w);
    const v = r.values;
    const value = w.x * v[hit.face.a] + w.y * v[hit.face.b] + w.z * v[hit.face.c];
    const k = w.x >= w.y && w.x >= w.z ? hit.face.a : w.y >= w.z ? hit.face.b : hit.face.c;
    return { value, point: hit.point, k, tri: hit.faceIndex };
  }
}
