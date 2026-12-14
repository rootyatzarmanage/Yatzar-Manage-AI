/**
 * Centralized API Base URL & Asset URL Resolution Utilities (CR3-012 / CR3-013 / CR3-018)
 * Avoids scattered hardcoded localhost URLs across components and services.
 */

const DEFAULT_DEV_API_BASE = 'http://127.0.0.1:5000';

/**
 * Resolves the configured backend API base URL dynamically.
 */
export function getApiBaseUrl() {
  try {
    const envBase = typeof import.meta !== 'undefined' && import.meta.env
      ? import.meta.env.VITE_API_BASE_URL
      : undefined;
    if (envBase && String(envBase).trim()) {
      return String(envBase).trim().replace(/\/+$/, '');
    }
  } catch {
    // Non-Vite Node environment
  }

  try {
    if (typeof process !== 'undefined' && process.env?.VITE_API_BASE_URL) {
      return String(process.env.VITE_API_BASE_URL).trim().replace(/\/+$/, '');
    }
  } catch {
    // Browser environment
  }

  try {
    if (typeof window !== 'undefined' && window.location) {
      const { protocol, hostname, port, origin } = window.location;
      // In Vite dev server (port 3000/5173/4173), backend API typically runs on same host :5000 unless proxied
      if (['3000', '5173', '4173'].includes(String(port))) {
        return `${protocol}//${hostname || '127.0.0.1'}:5000`;
      }
      if (origin && origin !== 'null' && protocol.startsWith('http')) {
        return origin.replace(/\/+$/, '');
      }
    }
  } catch {
    // Fallback below
  }

  return DEFAULT_DEV_API_BASE;
}

/**
 * Normalizes any candidate/model/asset path or URL into a browser-fetchable HTTP(S)/data/blob URL.
 */
export function resolveAssetUrl(rawUrl, apiBaseOverride = null) {
  if (!rawUrl) return null;
  const str = String(rawUrl).trim();
  if (!str) return null;

  if (
    str.startsWith('data:') ||
    str.startsWith('blob:') ||
    str.startsWith('http://') ||
    str.startsWith('https://')
  ) {
    return str;
  }

  const normalized = str.replace(/\\/g, '/');
  let relativePath = normalized;

  const cacheIdx = normalized.toLowerCase().indexOf('/cache/');
  if (cacheIdx !== -1) {
    relativePath = normalized.slice(cacheIdx);
  } else {
    relativePath = normalized
      .replace(/^backend\//i, '')
      .replace(/^[A-Za-z]:\/.*?\/cache\//i, '/cache/');
    if (!relativePath.startsWith('/')) {
      relativePath = `/${relativePath}`;
    }
  }

  const base = (apiBaseOverride || getApiBaseUrl()).replace(/\/+$/, '');
  return `${base}${relativePath}`;
}

/**
 * Resolves raw uncleaned GLB artifact metadata (`glb_model_raw`) and cleaned GLB (`glb_model`)
 * cleanly from a product object and optional artifact list.
 */
export function extractArtifactLineageUrls(product, artifactsList = null) {
  const list = Array.isArray(artifactsList)
    ? artifactsList
    : (Array.isArray(product?.reconstructionArtifacts) ? product.reconstructionArtifacts : []);

  const rawArtifact = list.find((a) => a && a.artifact_type === 'glb_model_raw') || null;
  const cleanedArtifact = list.find((a) => a && a.artifact_type === 'glb_model') || null;

  const rawPathOrUrl =
    rawArtifact?.canonical_url ||
    rawArtifact?.model_url ||
    product?.rawModelUrl ||
    product?.reconstructionTelemetry?.raw_artifact_path ||
    null;

  const cleanedPathOrUrl =
    cleanedArtifact?.canonical_url ||
    cleanedArtifact?.model_url ||
    product?.modelUrl ||
    product?.model_3d ||
    null;

  return {
    cleanedUrl: resolveAssetUrl(cleanedPathOrUrl),
    cleanedSha256: cleanedArtifact?.sha256 || product?.reconstructionTelemetry?.artifact_sha256 || null,
    rawUrl: resolveAssetUrl(rawPathOrUrl),
    rawSha256: rawArtifact?.sha256 || product?.reconstructionTelemetry?.raw_artifact_sha256 || null,
    jobId: cleanedArtifact?.job_id || rawArtifact?.job_id || product?.reconstructionJobId || null,
    artifactId: cleanedArtifact?.artifact_id || null,
  };
}

export function sanitizeDownloadFilename(rawName, ext = 'glb') {
  const base = String(rawName || 'product_model')
    .toLowerCase()
    .replace(/[^a-z0-9_-]+/g, '_')
    .replace(/^_+|_+$/g, '')
    .slice(0, 64) || 'product_model';
  return `${base}.${ext}`;
}
