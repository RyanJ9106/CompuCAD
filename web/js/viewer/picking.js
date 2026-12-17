// Picking (profiles, planes, edges, faces, bodies), hover and selection highlights. Mixed into Viewer.
import * as THREE from 'three';
import { COLORS } from './constants.js';
import { distSeg } from './sketchgeom.js';

export class PickingPart {
  // ---------------------------------------------------------------- picking
  setPickMode(opts) { this.pick = { faces: false, edges: false, bodies: false, profiles: false, planes: false, axes: false, ...opts }; this.hover = null; this.renderHighlights(); }

  pickAt(e) {
    const ndc = this.ndc(e);
    const rc = this.ray(ndc);
    const P = this.pick;
    // one raycast against the visible bodies, shared by every test below (8C)
    let bh = null;
    const bodyHits = () => bh || (bh = rc.intersectObjects([...this.bodies.values()].filter((b) => b.mesh.visible).map((b) => b.mesh), false));
    // origin / construction axes: thin, so they win over the profiles, planes and faces they lie on
    if (P.axes) {
      const ah = this._pickAxis(e, rc, bodyHits);
      if (ah) return ah;
    }
    // profiles first (sketch regions)
    if (P.profiles) {
      const hits = rc.intersectObjects(this.profileGroup.children.filter((o) => o.visible), false);
      // a field that also takes faces (press pull): a profile hidden behind a body face does not win over that face
      // (a profile lying on the face is at the same depth and still wins)
      let occl = null;
      if (hits.length && P.faces && this.displayMode !== 2) {
        occl = bodyHits().filter((h) => !this.sectionPlane || this.sectionPlane.distanceToPoint(h.point) >= 0)[0];
      }
      if (hits.length && !(occl && hits[0].distance > occl.distance + Math.max(this.pixelSize() * 6, 0.01))) {
        const o = hits[0].object;
        return { kind: 'profile', sketch: o.userData.sketch, index: o.userData.index, sample: o.userData.sample, point: hits[0].point };
      }
    }
    if (P.planes) {
      const objs = [...this.originPlanes, ...this.constructionPlanes.children].filter((o) => o.visible);
      const hits = rc.intersectObjects(objs, false);
      const bodyHit = bodyHits()[0];
      if (hits.length && (!bodyHit || hits[0].distance < bodyHit.distance || !P.faces)) {
        return { kind: 'plane', name: hits[0].object.userData.name, id: hits[0].object.userData.id, point: hits[0].point };
      }
    }
    if (P.edges) {
      const eh = this._pickEdge(e, rc, bodyHits);
      if (eh) return eh;
    }
    if (P.faces || P.bodies) {
      const hits = bodyHits().filter((h) => !this.sectionPlane || this.sectionPlane.distanceToPoint(h.point) >= 0);
      if (hits.length) {
        const h = hits[0];
        const body = this.bodies.get(h.object.userData.bodyId);
        if (P.bodies && !P.faces) return { kind: 'body', bodyId: body.id, point: h.point };
        const fi = this._faceFromTri(body, h.faceIndex);
        // local outward normal at the hit (averaged vertex normals of the hit triangle)
        const na = body.mesh.geometry.getAttribute('normal'), nrm = new THREE.Vector3();
        if (h.face) for (const k of [h.face.a, h.face.b, h.face.c]) nrm.add(new THREE.Vector3(na.getX(k), na.getY(k), na.getZ(k)));
        return { kind: 'face', bodyId: body.id, index: fi, info: body.data.faces[fi], point: h.point, nrm: nrm.lengthSq() ? nrm.normalize() : null };
      }
    }
    return null;
  }

  // axes segments: [{a, b, name|id}] of the origin axes and the visible construction axes
  _axisSegments() {
    const out = [];
    for (const o of this.originAxes.children) out.push({ a: o.userData.a, b: o.userData.b, name: o.userData.name });
    for (const o of (this.constructionAxes ? this.constructionAxes.children : [])) {
      if (!o.visible || !o.userData || o.userData.kind !== 'axis') continue;
      const pa = o.geometry.getAttribute('position');
      out.push({ a: new THREE.Vector3().fromBufferAttribute(pa, 0), b: new THREE.Vector3().fromBufferAttribute(pa, 1), id: o.userData.id });
    }
    return out;
  }

  // nearest axis within 7 px of the mouse (a fat pick cylinder around the axis line), unless a body is in front
  _pickAxis(e, rc, bodyHits) {
    const r = this.canvas.getBoundingClientRect();
    const mx = e.clientX - r.left, my = e.clientY - r.top;
    const ray = rc.ray;
    const occl = bodyHits()[0];
    let best = null, bd = 7;
    for (const s of this._axisSegments()) {
      const p = new THREE.Vector3();
      ray.distanceSqToSegment(s.a, s.b, null, p);
      if (p.clone().sub(ray.origin).dot(ray.direction) <= 0) continue;  // behind the camera
      const q = this.toScreen(p), d = Math.hypot(q.x - mx, q.y - my);
      if (d >= bd) continue;
      if (occl && this.displayMode !== 2 && p.distanceTo(this.camera.position) > occl.distance + this.pixelSize() * 12) continue;
      bd = d;
      best = { kind: 'axis', name: s.name || null, id: s.id || null, point: p };
    }
    return best;
  }

  _faceFromTri(body, tri) {
    const s = tri * 3;
    const fs = body.faceStarts;
    let lo = 0, hi = fs.length - 1;
    while (lo < hi) { const mid = (lo + hi + 1) >> 1; if (fs[mid] <= s) lo = mid; else hi = mid - 1; }
    return lo;
  }

  // bounding spheres of a body's edges (model frame), built once per body: [cx, cy, cz, r] per edge
  _edgeSpheres(b) {
    if (b.edgeSph) return b.edgeSph;
    const ep = b.ep, eds = b.data.edges, out = new Float32Array(eds.length * 4);
    eds.forEach((ed, ei) => {
      let x0 = Infinity, y0 = Infinity, z0 = Infinity, x1 = -Infinity, y1 = -Infinity, z1 = -Infinity;
      for (let i = 0; i < ed.n; i++) {
        const k = (ed.o + i) * 3, x = ep[k], y = ep[k + 1], z = ep[k + 2];
        if (x < x0) x0 = x; if (x > x1) x1 = x; if (y < y0) y0 = y; if (y > y1) y1 = y; if (z < z0) z0 = z; if (z > z1) z1 = z;
      }
      const cx = (x0 + x1) / 2, cy = (y0 + y1) / 2, cz = (z0 + z1) / 2;
      out.set([cx, cy, cz, Math.hypot(x1 - x0, y1 - y0, z1 - z0) / 2], ei * 4);
    });
    return (b.edgeSph = out);
  }

  _pickEdge(e, rc0, bodyHits) {
    const r = this.canvas.getBoundingClientRect();
    const mx = e.clientX - r.left, my = e.clientY - r.top;
    let best = null, bd = 7;
    const v = new THREE.Vector3(), c = new THREE.Vector3(), pj = new THREE.Vector3();
    const rc = rc0 || this.ray(this.ndc(e));
    const occl = (bodyHits ? bodyHits() : rc.intersectObjects([...this.bodies.values()].filter((b) => b.mesh.visible).map((b) => b.mesh), false))[0];
    const ortho = this.camera.isOrthographicCamera, camPos = this.camera.position;
    const tanH = 2 * Math.tan(THREE.MathUtils.degToRad(this.persp.fov / 2)) / this.height;
    for (const b of this.bodies.values()) {
      if (!b.mesh.visible) continue;
      const ep = b.ep;
      const M = b.mesh.matrixAutoUpdate ? null : b.mesh.matrix;   // component placement / print layout
      const sph = this._edgeSpheres(b);
      b.data.edges.forEach((ed, ei) => {
        // cheap reject: the ray passes farther from the edge's bounding sphere than the pick tolerance (7 px + margin)
        c.set(sph[ei * 4], sph[ei * 4 + 1], sph[ei * 4 + 2]);
        if (M) c.applyMatrix4(M);
        const rad = sph[ei * 4 + 3], px = ortho ? this.pixelSize() : tanH * (c.distanceTo(camPos) + rad);
        if (rc.ray.distanceToPoint(c) > rad + 9 * px) return;
        let prev = null, prevW = null;
        for (let i = 0; i < ed.n; i++) {
          const k = (ed.o + i) * 3;
          v.set(ep[k], ep[k + 1], ep[k + 2]);
          if (M) v.applyMatrix4(M);
          pj.copy(v).project(this.camera);
          const s = { x: (pj.x + 1) / 2 * this.width, y: (1 - pj.y) / 2 * this.height };
          if (prev) {
            const d = distSeg(mx, my, prev.x, prev.y, s.x, s.y);
            if (d < bd) {
              // occlusion test: the edge point under the cursor (not the segment's end, which on a long
              // straight edge may lie far behind the surface at the cursor) must be near the front surface.
              // Closest point of the 3D segment to the pick ray: perspective-correct, unlike a screen-space lerp.
              const wp = new THREE.Vector3();
              rc.ray.distanceSqToSegment(prevW, v, null, wp);
              const camDist = wp.distanceTo(this.camera.position);
              if (!occl || camDist <= occl.distance + this.pixelSize() * 12 || this.displayMode === 2) {
                bd = d; best = { kind: 'edge', bodyId: b.id, index: ei, info: ed, point: wp };
              }
            }
          }
          prev = s; prevW = v.clone();
        }
      });
    }
    return best;
  }

  _hover(e) {
    const any = Object.values(this.pick).some(Boolean);
    const hit = any ? this.pickAt(e) : null;
    const key = (h) => h ? `${h.kind}:${h.bodyId || h.sketch || h.name || h.id}:${h.index}` : '';
    if (key(hit) !== key(this.hover)) {
      this.hover = hit;
      this.renderHighlights();
      this.onHover && this.onHover(hit, e);
    }
  }

  // a highlight drawn from a body's geometry takes the body's placement (component / print view, viewer/bodies.js)
  _followBody(o, b) { if (!b.mesh.matrixAutoUpdate) { o.matrixAutoUpdate = false; o.matrix.copy(b.mesh.matrix); } }

  setSelection(list) { this.selection = list || []; this.renderHighlights(); }

  renderHighlights() {
    this.hlGroup.clear();
    const items = [...(this.selection || []).map((s) => ({ ...s, sel: true }))];
    if (this.hover) items.push({ ...this.hover, sel: false });
    for (const it of items) {
      if (it.kind === 'face') {
        const b = this.bodies.get(it.bodyId); if (!b) continue;
        const f = b.data.faces[it.index]; if (!f) continue;
        const src = b.mesh.geometry;
        const g = new THREE.BufferGeometry();
        g.setAttribute('position', src.getAttribute('position'));
        g.setIndex(new THREE.BufferAttribute(src.index.array.slice(f.s, f.s + f.c), 1));
        const m = new THREE.Mesh(g, new THREE.MeshBasicMaterial({ color: it.sel ? COLORS.selFace : COLORS.hoverFace, transparent: true, opacity: it.sel ? 0.6 : 0.35, depthTest: true, polygonOffset: true, polygonOffsetFactor: -1, polygonOffsetUnits: -1, side: THREE.DoubleSide }));
        m.userData.sharedPos = true;   // reuses the body's position buffer (freed with the body)
        this._followBody(m, b); this.hlGroup.add(m);
      } else if (it.kind === 'edge') {
        const b = this.bodies.get(it.bodyId); if (!b) continue;
        const ed = b.data.edges[it.index]; if (!ed) continue;
        const pts = [];
        for (let i = 0; i < ed.n; i++) { const k = (ed.o + i) * 3; pts.push(new THREE.Vector3(b.ep[k], b.ep[k + 1], b.ep[k + 2])); }
        const ln = new THREE.Line(new THREE.BufferGeometry().setFromPoints(pts), new THREE.LineBasicMaterial({ color: it.sel ? COLORS.selEdge : COLORS.hoverEdge, depthTest: false }));
        ln.renderOrder = 10;
        this._followBody(ln, b); this.hlGroup.add(ln);
        // fat-ish: duplicate offset in screen space not available; add points at vertices
        const pg = new THREE.Points(new THREE.BufferGeometry().setFromPoints(pts), new THREE.PointsMaterial({ color: it.sel ? COLORS.selEdge : COLORS.hoverEdge, size: 3, sizeAttenuation: false, depthTest: false }));
        pg.renderOrder = 10;
        this._followBody(pg, b); this.hlGroup.add(pg);
      } else if (it.kind === 'body') {
        const b = this.bodies.get(it.bodyId); if (!b) continue;
        const m = new THREE.Mesh(b.mesh.geometry, new THREE.MeshBasicMaterial({ color: it.sel ? COLORS.selFace : COLORS.hoverFace, transparent: true, opacity: 0.3, depthTest: true, polygonOffset: true, polygonOffsetFactor: -1, polygonOffsetUnits: -1 }));
        m.userData.shared = true;
        this._followBody(m, b); this.hlGroup.add(m);
      } else if (it.kind === 'profile') {
        const o = this.profileGroup.children.find((p) => p.userData.sketch === it.sketch && p.userData.index === it.index);
        if (o) {
          const m = new THREE.Mesh(o.geometry, new THREE.MeshBasicMaterial({ color: it.sel ? COLORS.profileSel : COLORS.profile, transparent: true, opacity: it.sel ? 0.55 : 0.35, side: THREE.DoubleSide, depthWrite: false, polygonOffset: true, polygonOffsetFactor: -2 }));
          m.userData.shared = true;
          if (!o.matrixAutoUpdate) { m.matrixAutoUpdate = false; m.matrix.copy(o.matrix); }   // placed sketch (display.js)
          this.hlGroup.add(m);
        }
      } else if (it.kind === 'axis') {
        const s = this._axisSegments().find((x) => (it.name && x.name === it.name) || (it.id && x.id === it.id));
        if (s) {
          // tube a few pixels thick (sized for the current zoom)
          const len = s.a.distanceTo(s.b), mid = s.a.clone().add(s.b).multiplyScalar(0.5);
          const rad = this.pixelSize() * (it.sel ? 2.5 : 2);
          const m = new THREE.Mesh(new THREE.CylinderGeometry(rad, rad, len, 8, 1, true), new THREE.MeshBasicMaterial({ color: it.sel ? COLORS.selEdge : COLORS.hoverEdge, transparent: true, opacity: 0.85 }));
          m.position.copy(mid); m.quaternion.setFromUnitVectors(new THREE.Vector3(0, 1, 0), s.b.clone().sub(s.a).normalize());
          m.renderOrder = 10;
          this.hlGroup.add(m);
        }
      } else if (it.kind === 'point' && it.p) {  // picked point (dialog point / vertex fields)
        // a pick converted to its component's frame (selection.js toComponentFrame) is drawn where it was clicked
        const g = new THREE.BufferGeometry().setFromPoints([new THREE.Vector3(...((it.world && it.world.p) || it.p))]);
        const pt = new THREE.Points(g, new THREE.PointsMaterial({ color: it.sel ? COLORS.selEdge : COLORS.hoverEdge, size: 9, sizeAttenuation: false, depthTest: false }));
        pt.renderOrder = 11;
        this.hlGroup.add(pt);
      } else if (it.kind === 'plane') {
        const o = [...this.originPlanes, ...this.constructionPlanes.children].find((p) => (it.name && p.userData.name === it.name) || (it.id && p.userData.id === it.id));
        if (o) {
          const m = new THREE.Mesh(o.geometry, new THREE.MeshBasicMaterial({ color: it.sel ? COLORS.selFace : COLORS.plane, transparent: true, opacity: 0.35, side: THREE.DoubleSide, depthWrite: false }));
          m.userData.shared = true;
          m.position.copy(o.position); m.quaternion.copy(o.quaternion); m.scale.copy(o.scale);
          this.hlGroup.add(m);
        }
      }
    }
  }
}
