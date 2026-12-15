// Flat DXF of a planar face or a sketch (Stage 6D): the outline (outer + inner loops, true arcs / circles) or the sketch's
// non-construction curves at 1:1 in mm, in the plane of the face / sketch, for laser cutters and CNC.
// POST /api/export/dxf2d {project, face: face item | sketch: feature id} (cad/drawing/dxf2d.py); the file is downloaded and also
// saved under exports/dxf/.
export async function exportFlatDxf(app, what) {
  app.status('Exporting DXF…');
  try {
    const res = await fetch('/api/export/dxf2d', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ project: app.project, ...what }) });
    if (!res.ok) { let m = res.statusText; try { m = (await res.json()).error || m; } catch { /* ignore */ } throw new Error(m); }
    const blob = await res.blob();
    const m = (res.headers.get('Content-Disposition') || '').match(/filename="([^"]+)"/);
    const name = m ? m[1] : 'export.dxf';
    app.lastFlatDxf = { name, size: blob.size, saved: res.headers.get('X-Saved-Path'), what: Object.keys(what)[0] };
    const a = document.createElement('a'); a.href = URL.createObjectURL(blob); a.download = name; a.click();
    app.toast(`Exported ${name} (saved to ${app.lastFlatDxf.saved})`, 'ok');
  } catch (e) { app.toast('DXF export failed: ' + e.message, 'err'); }
  app.status('');
}
