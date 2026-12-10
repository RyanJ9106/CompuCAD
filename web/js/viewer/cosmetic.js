// Cosmetic threads ("Modeled" off): a thread that has no geometry is drawn on its cylindrical face as a
// gold helix (one line per pitch) with a ring at each end. Mixed into Viewer (viewer.js mixin list).
// The data comes from the feature statuses of the rebuild payload (`cosmetic` lists, written by the Thread and
// Hole features in cad/features/{thread_coil,hole}.py):
//   {kind: 'thread', origin, dir (unit, into the thread), length, rMajor, rMinor, pitch, internal, designation, body}
// Internal threads are drawn just inside the hole wall (rMinor = the drilled face), external ones just outside
// the shaft (rMajor). Threads of hidden bodies are not drawn; the lines are not pickable.
import * as THREE from 'three';

const COLOR = 0xe0b040;
const SEG_PER_TURN = 24;
const MAX_TURNS = 240;   // a very fine / long thread is drawn with fewer, wider turns (it is only a marking)

function basis(dir) {
  const z = new THREE.Vector3(...dir).normalize();
  const x = Math.abs(z.x) < 0.9 ? new THREE.Vector3(1, 0, 0) : new THREE.Vector3(0, 1, 0);
  x.sub(z.clone().multiplyScalar(x.dot(z))).normalize();
  const y = new THREE.Vector3().crossVectors(z, x);
  return { x, y, z };
}

export class CosmeticPart {
  // statuses: payload.features (only ok / warning statuses with a `cosmetic` list are drawn)
  setCosmeticThreads(statuses) {
    if (!this.cosmeticGroup) { this.cosmeticGroup = new THREE.Group(); this.cosmeticGroup.name = 'cosmetic'; this.world.add(this.cosmeticGroup); }
    const g = this.cosmeticGroup;
    for (const c of [...g.children]) { g.remove(c); c.geometry.dispose(); c.material.dispose(); }
    this.cosmeticThreads = [];
    for (const st of statuses || []) {
      if (!st || !Array.isArray(st.cosmetic) || !['ok', 'warning'].includes(st.status)) continue;
      for (const t of st.cosmetic) {
        if (!t || t.kind !== 'thread' || !(t.length > 0) || !(t.pitch > 0)) continue;
        const b = t.body ? this.bodies.get(t.body) : null;
        if (t.body && (!b || !b.mesh.visible)) continue;
        this.cosmeticThreads.push({ feature: st.id, ...t });
        const o = this._cosmeticThreadLines(t);
        if (b) this._followBody(o, b);   // the body's component placement
        g.add(o);
      }
    }
  }

  // current cosmetic threads as plain data (tests)
  getCosmeticThreads() { return (this.cosmeticThreads || []).map((t) => ({ ...t })); }

  _cosmeticThreadLines(t) {
    const { x, y, z } = basis(t.dir);
    const o = new THREE.Vector3(...t.origin);
    const r = t.internal ? t.rMinor * 0.97 : t.rMajor * 1.03;
    const turns = Math.min(t.length / t.pitch, MAX_TURNS);
    const n = Math.max(8, Math.ceil(turns * SEG_PER_TURN));
    const pts = [];
    const at = (ang, h) => o.clone().addScaledVector(z, h).addScaledVector(x, r * Math.cos(ang)).addScaledVector(y, r * Math.sin(ang));
    // helix as a segment list (LineSegments: helix + end rings in one draw call)
    let prev = at(0, 0);
    for (let i = 1; i <= n; i++) {
      const s = i / n, cur = at(2 * Math.PI * turns * s, t.length * s);
      pts.push(prev, cur); prev = cur;
    }
    for (const h of [0, t.length]) {
      let p0 = at(0, h);
      for (let i = 1; i <= 48; i++) { const p1 = at(2 * Math.PI * i / 48, h); pts.push(p0, p1); p0 = p1; }
    }
    const geo = new THREE.BufferGeometry().setFromPoints(pts);
    const ln = new THREE.LineSegments(geo, new THREE.LineBasicMaterial({ color: COLOR, transparent: true, opacity: 0.9 }));
    ln.renderOrder = 5;
    ln.userData = { kind: 'cosmetic', designation: t.designation };
    return ln;
  }
}
