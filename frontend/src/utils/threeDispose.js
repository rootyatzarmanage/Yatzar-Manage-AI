const TEXTURE_MAP_KEYS = [
  'map',
  'alphaMap',
  'aoMap',
  'bumpMap',
  'displacementMap',
  'emissiveMap',
  'envMap',
  'lightMap',
  'metalnessMap',
  'normalMap',
  'roughnessMap',
  'clearcoatMap',
  'clearcoatNormalMap',
  'clearcoatRoughnessMap',
  'sheenColorMap',
  'sheenRoughnessMap',
  'specularColorMap',
  'specularIntensityMap',
  'thicknessMap',
  'transmissionMap',
];

export function disposeObject3DTree(root) {
  if (!root || typeof root.traverse !== 'function') return;
  const disposedTextures = new Set();
  const disposedMaterials = new Set();
  const disposedGeometries = new Set();

  root.traverse((child) => {
    if (child.geometry && !disposedGeometries.has(child.geometry)) {
      disposedGeometries.add(child.geometry);
      try { child.geometry.dispose(); } catch { /* ignore */ }
    }
    if (child.skeleton && typeof child.skeleton.dispose === 'function') {
      try { child.skeleton.dispose(); } catch { /* ignore */ }
    }
    if (child.material) {
      const mats = Array.isArray(child.material) ? child.material : [child.material];
      for (const mat of mats) {
        if (!mat || disposedMaterials.has(mat)) continue;
        disposedMaterials.add(mat);
        for (const key of TEXTURE_MAP_KEYS) {
          const tex = mat[key];
          if (tex && !disposedTextures.has(tex)) {
            disposedTextures.add(tex);
            try { tex.dispose(); } catch { /* ignore */ }
          }
        }
        try { mat.dispose(); } catch { /* ignore */ }
      }
    }
  });
}
