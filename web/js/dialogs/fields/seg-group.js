// Collapsible field group. Fields stay flat in the schema (so FeatureDialog finds, activates and picks into
// them as usual); the header row toggles the visibility of the fields that follow it. Use the helper:
//
//   import { group } from '../fields/seg-group.js';
//   fields: [ ..., ...group('extrude.adv', 'Advanced', [ {key: 'taper', ...}, ... ], { collapsed: true }) ]
//
// The key must be unique across all schemas: the open / closed state is remembered per key for the session.
// opts.show(f) hides the header and every child; a child's own `show` still applies inside an open group.
// Works inside list rows too (fields/list.js honours `show` with the row as f).
const OPEN = new Map();  // group key -> open?

export const groupOpen = (key, dflt = true) => (OPEN.has(key) ? OPEN.get(key) : dflt);

export function group(key, label, fields, opts = {}) {
  const dflt = !opts.collapsed;
  const vis = (f) => (opts.show ? opts.show(f) : true);
  const header = { key, type: 'group', label: '', title: label, groupDefault: dflt, children: fields.map((x) => x.key) };
  if (opts.show) header.show = vis;
  const kids = fields.map((fd) => ({ ...fd, groupKey: key, show: (f) => vis(f) && groupOpen(key, dflt) && (fd.show ? fd.show(f) : true) }));
  return [header, ...kids];
}

export default {
  full: true,
  control(dlg, fd, wrap) {
    const open = groupOpen(fd.key, fd.groupDefault !== false);
    wrap.className = 'dlg-group' + (open ? ' open' : '');
    wrap.dataset.group = fd.key;
    wrap.tabIndex = 0;
    const chev = document.createElement('span'); chev.className = 'chev'; chev.textContent = open ? '▾' : '▸';
    const t = document.createElement('span'); t.textContent = fd.title || fd.key;
    wrap.append(chev, t);
    const toggle = () => {
      OPEN.set(fd.key, !open);
      // collapsing the group that holds the active selection field: hand activation to the first visible one
      const root = dlg.root || dlg;
      if (open && fd.children && fd.children.includes(root.activeField)) root.activeField = null;
      dlg.renderFields();
    };
    wrap.onclick = toggle;
    wrap.onkeydown = (e) => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); e.stopPropagation(); toggle(); } };
    return wrap;
  },
};
