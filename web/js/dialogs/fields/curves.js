// Open sketch curves of one sketch (rib profile): f.sketch + f.entities (curve ids; [] = every non-construction
// open curve of the sketch). Clicking a curve of another sketch starts over in that sketch; clicking a picked
// curve again removes it. Construction curves and closed curves (circles, closed splines) are refused.
//
// Schema options:
//   closed: true   also accept closed curves (circles, ellipses, closed splines) - splitting tools (Split Face / Body)
export const isOpenCurve = (ent) => ent && ['line', 'arc', 'spline'].includes(ent.type) && !(ent.type === 'spline' && ent.closed);

export default {
  select: true,
  summary(dlg, fd) {
    const f = dlg.f, app = dlg.app;
    if (!f.sketch) return fd && fd.closed ? 'Select sketch curves' : 'Select open sketch curves';
    const sk = app.project.features.find((x) => x.id === f.sketch);
    const nm = sk ? (sk.name || sk.id) : f.sketch;
    const k = (f.entities || []).length;
    return k ? `${k} curve${k === 1 ? '' : 's'} — ${nm}` : `All ${fd && fd.closed ? '' : 'open '}curves — ${nm}`;
  },
  clear(dlg) { dlg.f.entities = []; },
  pickMode: () => ({ sketchCurves: true }),
  pick(dlg, fd, hit) {
    const f = dlg.f, app = dlg.app;
    if (hit.kind !== 'sketchcurve') {
      if (hit.kind === 'face' || hit.kind === 'edge') app.toast('Pick lines / arcs of a sketch', 'err');
      return false;
    }
    const sk = app.project.features.find((x) => x.id === hit.sketch);
    const ent = sk && (sk.entities || []).find((x) => x.id === hit.entity);
    if (!ent || (!fd.closed && !isOpenCurve(ent))) { app.toast('A rib needs open curves (lines, arcs or splines)', 'err'); return false; }
    if (ent.construction) { app.toast('Construction curves are not used — pick normal curves', 'err'); return false; }
    if (f.sketch !== hit.sketch) { f.sketch = hit.sketch; f.entities = []; }
    f.entities = f.entities || [];
    const k = f.entities.indexOf(hit.entity);
    if (k >= 0) f.entities.splice(k, 1); else f.entities.push(hit.entity);
    return true;
  },
};
