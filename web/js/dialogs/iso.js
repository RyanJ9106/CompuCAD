// ISO metric thread / clearance-hole table for the Hole and Thread dialogs.
// Source of truth: cad/data/iso_metric.py, served by GET /api/threads and cached here. Until the request returns
// a small built-in fallback (coarse sizes only) is used; `isoTable(cb)` calls cb once the real table is in.
const FALLBACK = [
  ['M2', 2, 0.4], ['M2.5', 2.5, 0.45], ['M3', 3, 0.5], ['M4', 4, 0.7], ['M5', 5, 0.8], ['M6', 6, 1.0],
  ['M8', 8, 1.25], ['M10', 10, 1.5], ['M12', 12, 1.75], ['M16', 16, 2.0], ['M20', 20, 2.5],
].map(([size, D, P]) => ({ size, D, P, fine: [], D1: +(D - 1.082532 * P).toFixed(4), d3: +(D - 1.226869 * P).toFixed(4), tap: +(D - P).toFixed(2) }));
const FALLBACK_FITS = [['clearance', 'Clearance (normal)'], ['close', 'Close fit'], ['loose', 'Loose fit'], ['tap', 'Tap drill'], ['insert', 'Heat-set insert']];

let TABLE = null;
let LOADING = null;
const WAIT = [];

export function isoTable(onLoad) {
  if (TABLE) return TABLE;
  if (onLoad) WAIT.push(onLoad);
  if (!LOADING) {
    LOADING = fetch('/api/threads').then((r) => (r.ok ? r.json() : null)).then((t) => {
      if (t && Array.isArray(t.sizes) && t.sizes.length) {
        TABLE = { sizes: t.sizes, fits: t.fits || FALLBACK_FITS, bySize: Object.fromEntries(t.sizes.map((r) => [r.size, r])) };
        WAIT.splice(0).forEach((cb) => { try { cb(TABLE); } catch (e) { console.error(e); } });
      }
    }).catch(() => {});
  }
  return { sizes: FALLBACK, fits: FALLBACK_FITS, bySize: Object.fromEntries(FALLBACK.map((r) => [r.size, r])), fallback: true };
}

// 'm8x1' -> {size: 'M8', pitch: 1} | {size: 'M8', pitch: null} | null
export function parseDesignation(s) {
  if (!s) return null;
  const m = /^\s*m?\s*([\d.]+)\s*(?:x\s*([\d.]+))?\s*$/i.exec(String(s));
  if (!m) return null;
  return { size: 'M' + String(+m[1]), pitch: m[2] ? +m[2] : null };
}

// Nearest ISO size for a cylindrical face of diameter d (port of iso_metric.detect_size):
// external: the face is the major diameter (or an undersized shaft at the minor diameter);
// internal: the hole is the tap drill or the minor diameter.
export function detectSize(d, internal, tbl = isoTable()) {
  let best = null, bestErr = null;
  if (internal) {
    for (const r of tbl.sizes) {
      const err = Math.min(Math.abs(d - r.tap), Math.abs(d - r.D1));
      if (err <= 0.25 * r.P + 1e-9 && (bestErr == null || err < bestErr)) { best = r.size; bestErr = err; }
    }
    return best;
  }
  for (const r of tbl.sizes) {
    const err = Math.abs(d - r.D);
    if (err <= 0.15 * r.D && (bestErr == null || err < bestErr)) { best = r.size; bestErr = err; }
  }
  if (best != null && bestErr <= 0.25 * tbl.bySize[best].P) return best;
  for (const r of tbl.sizes) {
    const err = Math.min(Math.abs(d - r.d3), Math.abs(d - r.D1));
    if (err <= 0.15 * r.P && err < (bestErr != null ? bestErr : 1e9)) return r.size;
  }
  return best;
}
