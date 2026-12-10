// Sketcher part: Project / Intersect (Stage 4D). Mixed onto Sketcher.prototype by sketcher.js.
// Picked geometry becomes fixed sketch curves with `projected: true` and a link `ref` (cad/features/sketch_link.py):
//   {edge: edge item} | {axis: axis spec, len} | {point: point ref} | {sketch, entity} | {section: {face}|{body}, tag, m, t}
// The backend (/api/sketch/project) turns the refs into 2D curves on this sketch's plane, against the model before the
// sketch; every rebuild re-projects them (payload sketches[id].linked holds the moved positions, applyLinked() copies
// them into the feature when the sketch is entered). "Break link" drops the ref: a static fixed copy (old projections).
import { api } from '../api.js';
import { pickSnapPoint } from '../dialogs/snap.js';
import { edgeItem, faceItem } from '../selection.js';
import { entityPointIds } from '../viewer.js';
import { fmt } from './shared.js';

const LINKED = 0xc58ae0, UNLINKED = 0x8c84a8, LOST = 0xff6b6b;
const AXIS_LEN = 100;

export class ProjectPart {
  // colour of a projected entity: linked / link broken (static copy) / reference lost on the last rebuild
  projectedColor(e) {
    if (!e.ref) return UNLINKED;
    const lk = this.linkState || {};
    if ((lk.lost || []).includes(e.id) || (lk.changed || []).includes(e.id)) return LOST;
    return LINKED;
  }

  // payload sketches[id].linked -> the feature's points / radii / radius dimensions (called on entering the sketch)
  applyLinked(f, linked) {
    this.linkState = linked || null;
    if (!linked || !f) return;
    for (const [pid, uv] of Object.entries(linked.points || {})) if (f.points && f.points[pid]) f.points[pid] = [uv[0], uv[1]];
    for (const [eid, v] of Object.entries(linked.entities || {})) {
      const e = (f.entities || []).find((x) => x.id === eid);
      if (e) Object.assign(e, v);
    }
    for (const [kid, v] of Object.entries(linked.constraints || {})) {
      const c = (f.constraints || []).find((x) => x.id === kid);
      if (c) c.value = fmt(+v);
    }
  }

  // a rebuild finished while this sketch is open (parameter edit, undo, ...): move the linked geometry to its new
  // position and re-solve so dimensions to it follow. Selection, active tool and the sketch's own edits are untouched.
  refreshLinked(linked) {
    if (!this.active || !this.f) return;
    const had = !!(this.linkState && (this.linkState.lost || this.linkState.changed || []).length);
    this.applyLinked(this.f, linked);
    if (linked || had) this.solve();
  }

  // the link source(s) of a click with the Project / Intersect tool, or a message
  _linkSources(hit, e) {
    const app = this.app;
    if (this.tool === 'intersect') {
      if (!hit || hit.kind !== 'face') return { msg: 'Click a body face (Shift+click: the whole body)' };
      return { sources: [e && e.shiftKey ? { section: { body: hit.bodyId } } : { section: { face: faceItem(hit) } }] };
    }
    // construction points / body vertices / other sketches' points first (they sit on edges)
    const shown = (sid) => { const x = app.project.features.find((g) => g.id === sid); return sid !== this.f.id && x && x.visible !== false; };
    const sp = e ? pickSnapPoint(app, e, { vertex: true, cpoint: true, sketch: true }) : null;
    if (sp && !(sp.src === 'sketch' && !shown(sp.sketch))) {
      if (sp.src === 'vertex') return { sources: [{ point: { kind: 'vertex', p: sp.p.map((x) => +x.toFixed(6)), body: sp.bodyId } }] };
      if (sp.src === 'cpoint') return { sources: [{ point: { kind: 'cpoint', id: sp.id } }] };
      if (sp.src === 'sketch') return { sources: [{ point: { kind: 'sketch', sketch: sp.sketch, point: sp.pointId } }] };
    }
    if (hit && hit.kind === 'axis') {
      const axis = hit.id ? { axis: hit.id } : { world: hit.name };
      return { sources: [{ axis, len: AXIS_LEN }], construction: true };
    }
    if (hit && hit.kind === 'edge') return { sources: [{ edge: edgeItem(hit.info, hit.bodyId) }] };
    if (hit && hit.kind === 'face') {
      const body = this.viewer.bodies.get(hit.bodyId);
      const edges = body ? (hit.info.fe || []).map((i) => body.data.edges[i]).filter(Boolean) : [];
      if (!edges.length) return { msg: 'That face has no edges to project' };
      return { sources: edges.map((ed) => ({ edge: edgeItem(ed, hit.bodyId) })) };
    }
    const sc = e ? app.pickSketchCurve(e) : null;
    if (sc && shown(sc.sketch)) return { sources: [{ sketch: sc.sketch, entity: sc.entity }] };
    return { msg: 'Click a body edge / face, an axis, a vertex / point or a curve of another sketch' };
  }

  // Project / Intersect tool click (App.handlePick)
  async projectHit(hit, e) {
    const pick = this._linkSources(hit, e);
    if (!pick.sources) { if (pick.msg) this.app.toast(pick.msg); return; }
    const f = this.f, tool = this.tool;
    const have = new Set(f.entities.filter((x) => x.ref).map((x) => JSON.stringify(x.ref)));
    const sources = pick.sources.filter((s) => !have.has(JSON.stringify(s)));
    if (!sources.length) { this.app.toast('Already projected'); return; }
    let res;
    try {
      res = await api.post('/api/sketch/project', { project: this.app.project, sketch: f.id, sources });
    } catch (err) { this.app.toast('Project failed: ' + err.message, 'err'); return; }
    if (!this.active || this.f !== f) return;
    if (res.error) { this.app.toast(res.error, 'err'); return; }
    const results = res.results || [];
    const errs = results.filter((r) => r.error).map((r) => r.error);
    const items = [];
    results.forEach((r, i) => { for (const cur of r.curves || []) items.push({ cur, ref: cur.ref || sources[i] }); });
    const fresh = items.filter((it) => !have.has(JSON.stringify(it.ref)));
    if (!fresh.length) {
      const why = errs[0] || (items.length ? 'Already projected' : 'Nothing to project');
      this.app.toast(/not found|no longer exists/.test(why) ? `${why} (only geometry made before this sketch can be projected)` : why, errs.length ? 'err' : undefined);
      return;
    }
    this.app.pushUndo();
    let n = 0;
    for (const it of fresh) if (this._addLinkedCurve(it.cur, it.ref, pick.construction)) n++;
    const word = tool === 'intersect' ? 'Intersected' : 'Projected';
    this.app.toast(`${word} ${n} curve${n === 1 ? '' : 's'}` + (errs.length ? ` (${errs.length} failed: ${errs[0]})` : ''));
    this.solve();
  }

  // one 2D curve from the backend -> fixed, linked sketch entity
  _addLinkedCurve(cur, ref, construction) {
    const fixedPt = (q) => {
      for (const [id, v] of Object.entries(this.f.points)) if (Math.hypot(v[0] - q[0], v[1] - q[1]) < 1e-6 && this.f.constraints.some((c) => c.type === 'fix' && c.p === id)) return id;
      const id = this.addPoint(q[0], q[1]); this.addConstraint({ type: 'fix', p: id }); return id;
    };
    const base = { projected: true, ref };
    if (construction) base.construction = true;
    const t = cur.t;
    if (t === 'line') { this.addEntity({ type: 'line', p1: fixedPt(cur.a), p2: fixedPt(cur.b), ...base }); return true; }
    if (t === 'arc') { this.addEntity({ type: 'arc', c: fixedPt(cur.c), p1: fixedPt(cur.a), p2: fixedPt(cur.b), ...base }); return true; }
    if (t === 'circle') {
      const id = this.addEntity({ type: 'circle', c: fixedPt(cur.c), r: cur.r, ...base });
      this.addConstraint({ type: 'radius', e: id, value: fmt(cur.r), off: [cur.r, cur.r], driven: true });
      return true;
    }
    if (t === 'ellipse') {
      const id = this.addEntity({ type: 'ellipse', c: fixedPt(cur.c), p1: fixedPt(cur.p1), r2: cur.r2, ...base });
      this.addConstraint({ type: 'radius', e: id, value: fmt(cur.r2), off: [cur.r2, cur.r2], driven: true });
      return true;
    }
    if (t === 'spline') { this.addEntity({ type: 'spline', pts: cur.pts.map((q) => fixedPt(q)), closed: !!cur.closed, ...base }); return true; }
    if (t === 'point') { this.addEntity({ type: 'point', p: fixedPt(cur.p), ...base }); return true; }
    return false;
  }

  // linked projected entities the context menu's "Break link" acts on: the selection, else the hovered entity
  linkedForMenu() {
    const ids = this.sel.filter((s) => s.type === 'entity').map((s) => s.id);
    const hv = this.hoverItem && this.hoverItem.type === 'entity' ? [this.hoverItem.id] : [];
    const pick = (list) => list.filter((id) => { const e = this.E(id); return e && e.projected && e.ref; });
    const a = pick(ids);
    return a.length ? a : pick(hv);
  }

  // "Break link": keep the curves where they are as plain fixed (projected) geometry
  breakLink(ids) {
    ids = (ids || this.linkedForMenu()).filter((id) => { const e = this.E(id); return e && e.ref; });
    if (!ids.length) { this.app.toast('Select linked projected curves first'); return; }
    this.app.pushUndo();
    const broken = new Set(ids);
    for (const id of ids) delete this.E(id).ref;
    // a point shared with a curve that stays linked would still move with it: the static copy gets its own fixed point
    const linkedPts = new Set();
    for (const e of this.f.entities) if (e.ref && !broken.has(e.id)) entityPointIds(e).forEach((k) => linkedPts.add(k));
    const copies = {};
    const own = (pid) => {
      if (!pid || !linkedPts.has(pid)) return pid;
      if (!copies[pid]) { const q = this.f.points[pid]; copies[pid] = this.addPoint(q[0], q[1]); this.addConstraint({ type: 'fix', p: copies[pid] }); }
      return copies[pid];
    };
    for (const id of ids) {
      const e = this.E(id);
      for (const key of ['p1', 'p2', 'c', 'p']) if (e[key]) e[key] = own(e[key]);
      if (Array.isArray(e.pts)) e.pts = e.pts.map(own);
    }
    this.app.toast(`Link broken on ${ids.length} curve${ids.length === 1 ? '' : 's'}`);
    this.render();
    this.app.onSketchChanged();
  }
}
