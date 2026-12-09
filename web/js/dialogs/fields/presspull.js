// Press Pull selection (one command, the selection decides what it does):
//   face    -> toggled in f.faces like the `faces` field (offset face)
//   edge    -> the dialog turns into a Fillet of that edge (the distance becomes the radius when > 0)
//   profile -> the dialog turns into an Extrude of that sketch profile (same distance)
// Schema options: none.
import faces from './faces.js';
import { edgeItem, profileItem } from '../../selection.js';

// close the Press Pull dialog (discarding the new feature) and open `type` with `preset`
export function switchTool(app, type, preset) {
  setTimeout(() => {
    app.closeDialog(false, true);
    app.selection = [];
    app.openFeatureDialog(type, null, preset, { noSwing: true });
  }, 0);
}

export default {
  ...faces,
  pickMode: (dlg) => ({ faces: true, edges: !!dlg.isNew, profiles: !!dlg.isNew }),
  pick(dlg, fd, hit, e) {
    const app = dlg.app, f = dlg.f;
    const d = app.evalExpr(f.distance);
    const hasFaces = !!(f.faces && f.faces.items && f.faces.items.length);
    if (dlg.isNew && !hasFaces && hit.kind === 'edge') {
      const preset = { edges: { items: [edgeItem(hit.info, hit.bodyId)] } };
      if (Number.isFinite(d) && d > 0) preset.radius = String(f.distance);
      app.toast('Press Pull on an edge: Fillet', 'ok');
      switchTool(app, 'fillet', preset);
      return false;
    }
    if (dlg.isNew && !hasFaces && hit.kind === 'profile') {
      const preset = { sketch: hit.sketch, profiles: [profileItem(hit, app.payload && app.payload.sketches)] };
      if (Number.isFinite(d) && d !== 0) preset.distance = String(f.distance);
      app.toast('Press Pull on a profile: Extrude', 'ok');
      switchTool(app, 'extrude', preset);
      return false;
    }
    if (hit.kind === 'edge' || hit.kind === 'profile') {
      app.toast('Press Pull: clear the selected faces first to fillet an edge or extrude a profile', 'err');
      return false;
    }
    return faces.pick(dlg, fd, hit, e);
  },
};
