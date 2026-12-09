// Dialog schema: Shell.
//   mode 'open'   -> faces = faces to remove (open shell); tangentChain (default on in the dialog) also
//                    removes faces tangent to a picked one (e.g. the fillet ring around a top face)
//   mode 'closed' -> body  = body hollowed with no opening (internal void)
//   direction inside | outside | both (insideThickness / outsideThickness, `thickness` is the fallback)
//   kind 'intersection' (sharp outer corners, default) | 'arc' (rounded)
//   faceThickness [{face: face object ref, thickness}] walls with their own thickness (open shell only)
import { group } from '../fields/seg-group.js';

const both = (f) => f.direction === 'both';
const isClosed = (f) => f.mode === 'closed';

export default {
  shell: {
    title: 'SHELL', icon: 'shell',
    defaults: () => ({ mode: 'open', faces: { items: [] }, body: null, tangentChain: true, thickness: '2', direction: 'inside', kind: 'intersection' }),
    fields: [
      { key: 'mode', type: 'seg', label: 'Type', options: [['open', 'Remove faces'], ['closed', 'Hollow body']] },
      { key: 'faces', type: 'faces', label: 'Faces to remove', show: (f) => !isClosed(f) },
      { key: 'tangentChain', type: 'check', label: 'Tangent chain', show: (f) => !isClosed(f) },
      { key: 'body', type: 'body', label: 'Body', show: isClosed },
      { key: 'direction', type: 'seg', label: 'Direction', options: [['inside', 'Inside'], ['outside', 'Outside'], ['both', 'Both']] },
      { key: 'thickness', type: 'expr', label: 'Thickness', show: (f) => !both(f) },
      { key: 'insideThickness', type: 'expr', label: 'Inside thickness', placeholder: 'thickness', show: both },
      { key: 'outsideThickness', type: 'expr', label: 'Outside thickness', placeholder: 'thickness', show: both },
      { key: 'kind', type: 'seg', label: 'Shell type', options: [['intersection', 'Sharp'], ['arc', 'Rounded']] },
      ...group('shell.perface', 'Per-face thickness', [
        { key: 'faceThickness', type: 'list', label: 'Walls', addLabel: 'Add wall', addOnPick: true,
          newRow: (dlg) => ({ face: null, thickness: (dlg.root || dlg).f.thickness || '2' }),
          fields: [
            { key: 'face', type: 'object', label: 'Wall face', accept: ['face'] },
            { key: 'thickness', type: 'expr', label: 'Thickness' },
          ] },
      ], { collapsed: true, show: (f) => !isClosed(f) }),
    ],
    note: 'Remove faces: click the faces to open (e.g. the top). Hollow body: click a body to make a closed shell. '
      + 'Per-face thickness gives single walls their own thickness. A wall that is too thick reports the largest '
      + 'thickness that still works. Drag the arrow to change the thickness.',
  },
};
