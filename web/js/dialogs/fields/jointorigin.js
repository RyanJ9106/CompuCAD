// Joint origin pick (Stage 5A, cad/assembly/joints.py). Hovering a face shows snap points with a preview triad
// (App.jointPointer): the face centre (axis point for cylinders / cones), circle centres of its round edges,
// edge midpoints and vertices; the one nearest the cursor (within 18 px) is taken, else the face centre.
// The stored origin is in the picked component's frame (picks go through selection.js toComponentFrame):
//   {kind: 'face_center' | 'circle_center' | 'edge_mid' | 'vertex', face: face item, edge?: edge item, p?: [x,y,z]}
// (face / edge items carry their Stage 3 names, so the origin follows parameter changes).
// Schema options:
//   side: true          the value is {component, origin} (a joint's a / b); otherwise the origin spec itself
//   other: 'b'          key of the other side: picking the same component there is refused
//   componentOnly: true only the component is picked (as-built joint's moving component): {component, origin: null}
//   next: 'b'           field activated after a pick
import { PICKED } from '../../joints.js';

const KIND_LABEL = { face_center: 'Face centre', circle_center: 'Circle centre', edge_mid: 'Edge midpoint', vertex: 'Vertex', point: 'Point', joint_origin: 'Joint origin' };

function compName(app, cid) {
  if (cid === '') return 'Root';
  const c = app.project.components && app.project.components[cid];
  return (c && c.name) || cid;
}

export default {
  select: true,
  summary(dlg, fd) {
    const v = dlg.f[fd.key];
    if (fd.side) {
      if (!v || v.component == null) return fd.componentOnly ? 'Select a component' : 'Select a snap point';
      if (fd.componentOnly) return compName(dlg.app, v.component);
      if (!v.origin) return 'Select a snap point';
      return `${KIND_LABEL[v.origin.kind] || 'Origin'} · ${compName(dlg.app, v.component)}`;
    }
    return v ? KIND_LABEL[v.kind] || 'Origin' : 'Select a snap point';
  },
  clear(dlg, fd) {
    if (fd.side) dlg.f[fd.key] = { component: null, origin: null };
    else delete dlg.f[fd.key];
  },
  pickMode(dlg) { return { faces: true }; },
  pick(dlg, fd, hit, e) {
    const app = dlg.app, f = dlg.f;
    if (!hit || hit.kind !== 'face' || !hit.bodyId) { app.toast(fd.componentOnly ? 'Click a body of the component' : 'Click a face: its centre, a circle centre, an edge midpoint or a vertex', 'err'); return false; }
    const comp = app.bodyComp(hit.bodyId);
    if (fd.side && fd.other && f[fd.other] && f[fd.other].component === comp) {
      app.toast('Pick a point on the other component (a joint connects two components)', 'err'); return false;
    }
    let origin = null;
    if (!fd.componentOnly) {
      const s = app.jointSnapAt(hit, e);
      if (!s) return false;
      origin = s.spec;
      PICKED.set(origin, s.frame);
    }
    if (fd.side) f[fd.key] = { component: comp, origin };
    else f[fd.key] = origin;
    if (dlg.type === 'joint_asbuilt') app.captureDrawnPositions([f.a && f.a.component, f.b && f.b.component]);
    app._jointHover = null; app._jointHoverKey = '';
    const next = fd.next && dlg.def.fields.find((x) => x.key === fd.next);
    if (next) {
      const v = f[fd.next];
      if (!v || v.component == null || (!next.componentOnly && !v.origin)) dlg.activeField = fd.next;
    }
    return true;
  },
  highlights() {},
};
