// Strength check (SIMULATE tab): number / unit formatting and face names for people.
// Loads and answers are shown in the user's preferred unit first (prefs.simUnit: kg | N | lb; kg also gives g below
// 1 kg) with N in brackets; pressure in bar with MPa in brackets; torque in N*m.
export const G0 = 9.81;
const LB = 0.45359237;

// 3 significant digits, no trailing zeros
export const sig3 = (v) => {
  if (!Number.isFinite(v)) return String(v);
  const a = Math.abs(v);
  if (a >= 1000) return String(Math.round(v));
  return String(+v.toPrecision(3));
};

// force in N -> "12.4 kg (122 N)" (unit kg), "122 N (12.4 kg)" (N), "27.4 lb (122 N)" (lb)
export function fmtForce(newton, unit = 'kg') {
  const n = `${sig3(newton)} N`;
  const kg = newton / G0;
  const mass = Math.abs(kg) < 1 ? `${sig3(kg * 1000)} g` : `${sig3(kg)} kg`;
  if (unit === 'N') return `${n} (${mass})`;
  if (unit === 'lb') return `${sig3(kg / LB)} lb (${n})`;
  return `${mass} (${n})`;
}

export const fmtPressure = (mpa) => `${sig3(mpa * 10)} bar (${sig3(mpa)} MPa)`;
export const fmtTorque = (nmm) => `${sig3(nmm / 1000)} N*m`;

// safety factor: 2 significant digits below 10, whole numbers above
export const fmtSF = (v) => (v == null || !Number.isFinite(v) ? 'very high' : v < 10 ? String(+v.toPrecision(2)) : v >= 1e5 ? 'very high' : String(Math.round(v)));

// a face name (Stage 3 tag) in words: "<feature name> (fillet)", "<feature name> side face" ...
export function faceLabel(tag, features) {
  if (!tag) return '';
  const t = String(tag).split('@')[0].split('#')[0];
  const fid = t.split('/')[0];
  const f = (features || []).find((x) => x.id === fid);
  const fname = f ? (f.name || f.id) : fid;
  const role = t.slice(fid.length + 1);
  const words = (() => {
    if (role.startsWith('blend(')) return 'fillet';
    if (role.startsWith('chamfer(')) return 'chamfer';
    if (role.startsWith('inner(')) return 'inner wall';
    if (role.startsWith('side')) return 'side face';
    if (role === 'start') return 'start face';
    if (role === 'end') return 'end face';
    if (/^(top|bottom|left|right|front|back)$/.test(role)) return `${role} face`;
    if (/wall|floor|tip|cbore|csink|thread/.test(role)) return 'hole ' + role.split('/').pop().replace(/\(.*/, '');
    return role.replace(/\(.*/, '') || 'face';
  })();
  return `${fname} ${words}`;
}
