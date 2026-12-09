// Interface icons (16x16 strokes, currentColor) for the chrome: top bar, navigation bar, timeline controls, browser tree.
// Feature/tool icons stay in icons.js. Usage: ui('save') -> SVG string; fillIcons(root) fills every [data-ui-icon] element.
const I = (body, vb = 16) =>
  `<svg class="ui-ic" viewBox="0 0 ${vb} ${vb}" fill="none" stroke="currentColor" stroke-width="1.4" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">${body}</svg>`;

export const UI = {
  save: I('<path d="M3 2.5h8l2.5 2.5v8.5h-10.5z"/><path d="M5.5 2.5v3.5h5v-3.5M5 13.5v-4.5h6v4.5"/>'),
  undo: I('<path d="M5.5 4L2.5 7l3 3"/><path d="M2.5 7h7a4 4 0 0 1 0 8h-2"/>'),
  redo: I('<path d="M10.5 4l3 3-3 3"/><path d="M13.5 7h-7a4 4 0 0 0 0 8h2"/>'),
  chevron: I('<path d="M4.5 6.5l3.5 3.5 3.5-3.5"/>'),
  caret: I('<path d="M6 4.5l3.5 3.5-3.5 3.5"/>'),
  eye: I('<path d="M1.5 8s2.4-4.5 6.5-4.5 6.5 4.5 6.5 4.5-2.4 4.5-6.5 4.5S1.5 8 1.5 8z"/><circle cx="8" cy="8" r="2"/>'),
  eyeOff: I('<path d="M1.5 8s2.4-4.5 6.5-4.5c1.3 0 2.4.4 3.3 1M14.5 8s-2.4 4.5-6.5 4.5c-1.3 0-2.4-.4-3.3-1"/><path d="M2.5 13.5l11-11"/>'),
  fit: I('<path d="M2.5 6V2.5H6M10 2.5h3.5V6M13.5 10v3.5H10M6 13.5H2.5V10"/><rect x="5.5" y="5.5" width="5" height="5" rx=".5"/>'),
  home: I('<path d="M2.5 7.5L8 3l5.5 4.5"/><path d="M4 6.5v7h8v-7"/><path d="M6.8 13.5v-3.5h2.4v3.5"/>'),
  persp: I('<path d="M2.5 4.5l5.5-2 5.5 2v7l-5.5 2-5.5-2z"/><path d="M2.5 4.5l5.5 2 5.5-2M8 6.5v7"/>'),
  display: I('<path d="M2.5 5l5.5-2.5 5.5 2.5v6l-5.5 2.5-5.5-2.5z" fill="currentColor" fill-opacity=".25"/><path d="M2.5 5l5.5 2.5 5.5-2.5M8 7.5v6"/>'),
  grid: I('<path d="M2.5 5.5h11M2.5 10.5h11M5.5 2.5v11M10.5 2.5v11"/><rect x="2.5" y="2.5" width="11" height="11" rx="1"/>'),
  bed: I('<path d="M1.5 10.5l6.5-3 6.5 3-6.5 3z"/><path d="M1.5 10.5v1.2l6.5 3 6.5-3v-1.2"/>'),
  first: I('<path d="M3.5 3v10M12.5 3.5L7 8l5.5 4.5z" fill="currentColor"/>'),
  prev: I('<path d="M11 3.5L5.5 8l5.5 4.5z" fill="currentColor"/>'),
  next: I('<path d="M5 3.5L10.5 8 5 12.5z" fill="currentColor"/>'),
  last: I('<path d="M12.5 3v10M3.5 3.5L9 8l-5.5 4.5z" fill="currentColor"/>'),
  doc: I('<path d="M4 1.5h5.5l3 3v10h-8.5z"/><path d="M9.5 1.5v3h3"/>'),
  folder: I('<path d="M1.5 4.5v8.5h13v-7.5h-6.5l-1.5-1.5h-5z"/>'),
  body: I('<path d="M2.5 5l5.5-2.5 5.5 2.5v6l-5.5 2.5-5.5-2.5z"/><path d="M2.5 5l5.5 2.5 5.5-2.5M8 7.5v6"/>'),
  sketch: I('<rect x="2" y="6" width="8" height="8" rx=".5"/><path d="M7 11l6.5-6.5 1.5 1.5-6.5 6.5-2 .5z"/>'),
  plane: I('<path d="M1.5 10.5l4-6h9l-4 6z"/>'),
  axis: I('<path d="M3 13L13 3"/><circle cx="3" cy="13" r="1" fill="currentColor"/>'),
  point: I('<circle cx="8" cy="8" r="2.2" fill="currentColor"/><circle cx="8" cy="8" r="5"/>'),
  param: I('<path d="M5 2.5c-1.5 0-2 1-2 2.5v1.5L1.8 8 3 9.5V11c0 1.5.5 2.5 2 2.5M11 2.5c1.5 0 2 1 2 2.5v1.5L14.2 8 13 9.5V11c0 1.5-.5 2.5-2 2.5"/><path d="M6.5 6l3 4M9.5 6l-3 4"/>'),
  origin: I('<circle cx="8" cy="8" r="1.6" fill="currentColor"/><path d="M8 8h6M8 8V2M8 8l-5 4"/>'),
  info: I('<circle cx="8" cy="8" r="6.5"/><path d="M8 7.3V11.5"/><circle cx="8" cy="4.9" r=".6" fill="currentColor"/>'),
  close: I('<path d="M4 4l8 8M12 4l-8 8"/>'),
  warn: I('<path d="M8 2l6.5 11.5h-13z"/><path d="M8 6.5v3.2"/><circle cx="8" cy="11.6" r=".5" fill="currentColor"/>'),
  plus: I('<path d="M8 3v10M3 8h10"/>'),
  open: I('<path d="M1.5 4.5v8.5h11l2-6h-11l-2 6"/><path d="M1.5 4.5h4.5l1.5 1.5h5v1"/>'),
};

export const ui = (name) => UI[name] || '';

/** Fill every element with data-ui-icon="name" under root (keeps any text after the icon). */
export function fillIcons(root = document) {
  root.querySelectorAll('[data-ui-icon]').forEach((el) => {
    if (el.querySelector(':scope > svg.ui-ic')) return;
    el.insertAdjacentHTML('afterbegin', ui(el.dataset.uiIcon));
  });
}
