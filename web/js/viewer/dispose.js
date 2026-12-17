// Freeing GPU resources of scene objects. Every group that is rebuilt (highlights, sketch / profile display, the
// sketcher's drawing, previews) must go through clearGroup() / disposeObject(), or geometries and materials
// pile up on the GPU and the JS heap (8C).
//
// Flags on an object's userData:
//   shared    - its geometry belongs to someone else (a body mesh, an origin plane): only the material is freed
//   sharedPos - the geometry reuses a body's `position` attribute: only its own buffers (index) are freed
function freeMaterial(m) {
  if (!m) return;
  for (const k of ['map', 'alphaMap', 'envMap']) if (m[k] && m[k].dispose && !m[k].userData?.keep) m[k].dispose();
  m.dispose();
}

export function disposeObject(root) {
  root.traverse((o) => {
    if (o.geometry && !(o.userData && o.userData.shared)) {
      if (o.userData && o.userData.sharedPos) o.geometry.deleteAttribute('position');
      o.geometry.dispose();
    }
    if (o.material) (Array.isArray(o.material) ? o.material : [o.material]).forEach(freeMaterial);
  });
}

// remove every child of a group and free it (the group itself stays)
export function clearGroup(g) {
  const kids = g.children.slice();
  for (const k of kids) g.remove(k);
  for (const k of kids) disposeObject(k);
  return g;
}

// remove the children without freeing them (they are re-added by the caller)
export function detachChildren(g) {
  const kids = g.children.slice();
  for (const k of kids) g.remove(k);
  return kids;
}
