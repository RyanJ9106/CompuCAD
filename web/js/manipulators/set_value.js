// Write a handle's value into the open dialog's feature, re-render the fields and re-preview.
export function setDialogValue(app, d, key, s) {
  if (!d || app.dialog !== d || s == null || s === '') return;
  if (!Number.isFinite(app.evalExpr(s))) { app.toast(`Invalid value: ${s}`, 'err'); return; }
  d.f[key] = s;
  d.renderFields();
  app.updateManipulator();
  app.previewFeature();
}
