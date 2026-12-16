/**
 * API Client Service for Independent Background Research Jobs,
 * Novel View Synthesis (Zero123++), Image Preparation, and Serialized Pixal3D Queue.
 */

import { pollAuthoritativeJobUntilTerminal } from '../utils/automatedRunner.js';
import { getApiBaseUrl } from '../utils/urlUtils.js';

const DEFAULT_TIMEOUT_MS = 20000;
const UPLOAD_TIMEOUT_MS = 60000;
const STATUS_TIMEOUT_MS = 25000;

/**
 * Parses structured CR1/CR2 backend JSON errors without exposing stack traces or secrets.
 */
function buildBackendError(res, body, fallbackMessage) {
  const err = new Error(body?.error || body?.message || fallbackMessage || `HTTP ${res?.status || 500}`);
  err.status = res?.status ?? 0;
  err.error_code = body?.error_code || (res?.status === 409 ? 'CONFLICT' : res?.status === 503 ? 'SERVICE_UNAVAILABLE' : null);
  err.correlation_id = body?.correlation_id || null;
  err.recoverable = Boolean(body?.recoverable);
  err.retryable = Boolean(body?.retryable);
  err.partial_failure = Boolean(body?.partial_failure);
  err.failed_cleanups = body?.failed_cleanups || [];
  err.quarantine = body?.quarantine || null;
  err.memory_telemetry = body?.memory_telemetry || body?.memory_snapshot || null;
  err.readiness = body?.readiness || null;
  return err;
}

function linkTimeoutSignal(externalSignal, timeoutMs) {
  const controller = typeof AbortController !== 'undefined' ? new AbortController() : null;
  if (!controller) return { signal: externalSignal || undefined, cleanup: () => {} };

  let timeoutId = null;
  const onExternalAbort = () => {
    try { controller.abort(externalSignal?.reason); } catch { controller.abort(); }
  };

  if (externalSignal) {
    if (externalSignal.aborted) {
      onExternalAbort();
    } else {
      externalSignal.addEventListener('abort', onExternalAbort, { once: true });
    }
  }

  if (timeoutMs > 0) {
    timeoutId = setTimeout(() => {
      try {
        const timeoutErr = typeof DOMException !== 'undefined' ? new DOMException('Request timeout', 'TimeoutError') : new Error('Request timeout');
        controller.abort(timeoutErr);
      } catch {
        controller.abort();
      }
    }, timeoutMs);
  }

  const cleanup = () => {
    if (timeoutId) clearTimeout(timeoutId);
    if (externalSignal) externalSignal.removeEventListener('abort', onExternalAbort);
  };

  return { signal: controller.signal, cleanup };
}

async function fetchWithDeadline(pathOrUrl, options = {}, timeoutMs = DEFAULT_TIMEOUT_MS) {
  const apiBase = getApiBaseUrl();
  const url = pathOrUrl.startsWith('http://') || pathOrUrl.startsWith('https://')
    ? pathOrUrl
    : `${apiBase}${pathOrUrl.startsWith('/') ? '' : '/'}${pathOrUrl}`;

  const { signal: externalSignal, ...restOpts } = options || {};
  const { signal, cleanup } = linkTimeoutSignal(externalSignal, timeoutMs);

  try {
    return await fetch(url, { ...restOpts, signal });
  } finally {
    cleanup();
  }
}

/**
 * Bounded idempotent retry ONLY for safe read-only GET endpoints.
 */
async function getWithIdempotentRetry(path, { timeoutMs = STATUS_TIMEOUT_MS, retries = 1, signal = null } = {}) {
  let lastErr = null;
  for (let attempt = 0; attempt <= retries; attempt++) {
    try {
      const res = await fetchWithDeadline(path, { method: 'GET', signal }, timeoutMs);
      if (res.status >= 502 && res.status <= 504 && attempt < retries) {
        await new Promise((r) => setTimeout(r, 400));
        continue;
      }
      return res;
    } catch (err) {
      lastErr = err;
      if (signal?.aborted || attempt >= retries) throw err;
      await new Promise((r) => setTimeout(r, 400));
    }
  }
  throw lastErr || new Error('GET request failed');
}

// ==========================================
// RESEARCH JOB APIS (CONCURRENT)
// ==========================================

export async function startResearchJob(data, options = {}) {
  let response;
  if (data.seed_image instanceof File || data.image instanceof File || data.imageFile instanceof File) {
    const formData = new FormData();
    formData.append('image', data.seed_image || data.image || data.imageFile);
    formData.append('product_title', data.product_title || data.name || '');
    formData.append('product_sku', data.product_sku || data.modelNumber || '');
    formData.append('product_id', data.product_id || data.id || '');
    formData.append('model_number', data.model_number || data.modelNumber || '');
    formData.append('article_number', data.article_number || data.articleNumber || '');
    formData.append('part_number', data.part_number || data.partNumber || '');
    formData.append('brand', data.brand || '');
    formData.append('category', data.category || 'General');
    formData.append('prompt', data.prompt || data.user_prompt || data.description || '');
    const rawUrls = data.sourceUrls || data.dynamic_urls;
    const normalizedUrls = Array.isArray(rawUrls)
      ? rawUrls
      : (typeof rawUrls === 'string' && rawUrls.trim() ? rawUrls.split(/[\r\n,]+/).map((s) => s.trim()).filter(Boolean) : []);
    if (data.target_queries) {
      formData.append('target_queries', JSON.stringify(Array.isArray(data.target_queries) ? data.target_queries : []));
    }
    if (normalizedUrls.length > 0 || rawUrls !== undefined) {
      formData.append('sourceUrls', JSON.stringify(normalizedUrls));
    }
    if (data.force_restart !== undefined) {
      formData.append('force_restart', String(Boolean(data.force_restart)));
    }

    response = await fetchWithDeadline('/api/research/start', {
      method: 'POST',
      body: formData,
      signal: options.signal,
    }, UPLOAD_TIMEOUT_MS);
  } else {
    response = await fetchWithDeadline('/api/research/start', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      signal: options.signal,
      body: JSON.stringify({
        id: data.id || data.product_id,
        product_id: data.product_id || data.id,
        name: data.name || data.product_title,
        product_title: data.product_title || data.name,
        modelNumber: data.modelNumber || data.model_number,
        articleNumber: data.articleNumber || data.article_number,
        partNumber: data.partNumber || data.part_number,
        brand: data.brand || '',
        category: data.category || 'General',
        prompt: data.prompt || data.user_prompt || data.description || '',
        thumbnail: data.thumbnail || data.seed_image,
        seed_image: data.seed_image || data.thumbnail,
        target_queries: data.target_queries,
        sourceUrls: data.sourceUrls || data.dynamic_urls || [],
        force_restart: Boolean(data.force_restart),
      }),
    }, DEFAULT_TIMEOUT_MS);
  }

  const body = await response.json().catch(() => ({}));
  if (!response.ok) {
    throw buildBackendError(response, body, `Research start failed: ${response.statusText}`);
  }
  return body;
}

export async function getResearchStatus(productIdOrJobId, options = {}) {
  try {
    const res = await getWithIdempotentRetry(
      `/api/research/status/${encodeURIComponent(productIdOrJobId)}`,
      { timeoutMs: STATUS_TIMEOUT_MS, retries: 1, signal: options.signal }
    );
    if (!res.ok) {
      if (res.status === 404) return { success: false, status: 'NOT_FOUND' };
      if (res.status >= 502 && res.status <= 504) {
        return { success: false, status: 'TRANSIENT_ERROR', transient: true, error: `Gateway busy (${res.status})` };
      }
      const errBody = await res.json().catch(() => ({}));
      return {
        success: false,
        status: 'ERROR',
        error_code: errBody.error_code || null,
        error: errBody.error || `Failed to fetch research status: ${res.statusText}`,
      };
    }
    return await res.json();
  } catch (error) {
    const isTransient = error?.name === 'TimeoutError'
      || error?.name === 'AbortError'
      || /fetch|network|timeout/i.test(error?.message || '');
    return {
      success: false,
      status: isTransient ? 'TRANSIENT_ERROR' : 'ERROR',
      transient: isTransient,
      error: error.message,
    };
  }
}

export async function getResearchResults(productIdOrJobId, options = {}) {
  const qs = options?.partial ? '?partial=true' : '';
  const res = await getWithIdempotentRetry(
    `/api/research/results/${encodeURIComponent(productIdOrJobId)}${qs}`,
    { timeoutMs: STATUS_TIMEOUT_MS, retries: 1, signal: options?.signal }
  );
  if (!res.ok) {
    if (res.status === 404) return { success: false, status: 'NOT_FOUND' };
    const body = await res.json().catch(() => ({}));
    throw buildBackendError(res, body, `Failed to fetch research results: ${res.statusText}`);
  }
  return await res.json();
}

export async function cancelResearchJob(productIdOrJobId) {
  const res = await fetchWithDeadline(`/api/research/cancel/${encodeURIComponent(productIdOrJobId)}`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ reason: 'User cancelled' }),
  }, DEFAULT_TIMEOUT_MS);
  const body = await res.json().catch(() => ({}));
  if (!res.ok) {
    throw buildBackendError(res, body, `Cancel research failed (${res.status})`);
  }
  return body;
}

export async function retryResearchJob(productIdOrJobId) {
  const res = await fetchWithDeadline(`/api/research/retry/${encodeURIComponent(productIdOrJobId)}`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
  }, DEFAULT_TIMEOUT_MS);
  const body = await res.json().catch(() => ({}));
  if (!res.ok) {
    throw buildBackendError(res, body, `Retry research failed (${res.status})`);
  }
  return body;
}

export async function uploadCustomReferenceImage(productId, fileOrDataUrl, view = 'UNKNOWN') {
  let response;
  if (fileOrDataUrl instanceof File || fileOrDataUrl instanceof Blob) {
    const formData = new FormData();
    formData.append('image', fileOrDataUrl);
    if (productId) formData.append('product_id', productId);
    formData.append('view', view || 'UNKNOWN');
    response = await fetchWithDeadline('/api/research/upload-reference', {
      method: 'POST',
      body: formData,
    }, UPLOAD_TIMEOUT_MS);
  } else {
    response = await fetchWithDeadline('/api/research/upload-reference', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        product_id: productId || '',
        view: view || 'UNKNOWN',
        image_data: fileOrDataUrl,
      }),
    }, UPLOAD_TIMEOUT_MS);
  }

  const data = await response.json().catch(() => ({}));
  if (!response.ok || !data.success) {
    throw buildBackendError(response, data, `Reference image upload rejected (${response.status})`);
  }
  return data;
}

// ==========================================
// REFERENCE PREPARATION & CROP APIS (CR3-012 / CR3-024)
// ==========================================

export async function prepareReferenceImage(payload) {
  const res = await fetchWithDeadline('/api/reference/prepare', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(payload || {}),
  }, UPLOAD_TIMEOUT_MS);
  const data = await res.json().catch(() => ({}));
  if (!res.ok || !data.success) {
    throw buildBackendError(res, data, `Automated preparation failed (${res.status})`);
  }
  return data;
}

export async function cropReferenceImage(payload) {
  const res = await fetchWithDeadline('/api/reference/crop', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(payload || {}),
  }, UPLOAD_TIMEOUT_MS);
  const data = await res.json().catch(() => ({}));
  if (!res.ok || !data.success) {
    throw buildBackendError(res, data, `Manual crop failed (${res.status})`);
  }
  return data;
}

// ==========================================
// RECONSTRUCTION QUEUE APIS (SERIALIZED)
// ==========================================

export async function queueReconstruction(data) {
  const extractImgUrl = (val) => {
    if (!val) return '';
    if (typeof val === 'string') return val;
    if (typeof val === 'object') return val.prepared_rgba_url || val.prepared_url || val.url || val.local_path || val.path || '';
    return '';
  };

  const resolvedRef = extractImgUrl(data.reference_image) ||
    extractImgUrl(data.selected_reference) ||
    extractImgUrl(data.best_reference) ||
    extractImgUrl(data.image) ||
    extractImgUrl(data.thumbnail);

  const selectedObj = typeof data.selected_reference === 'object' && data.selected_reference ? data.selected_reference : null;
  const rawApproved = Array.isArray(data.approved_views) && data.approved_views.length > 0
    ? data.approved_views
    : (Array.isArray(data.selected_references) && data.selected_references.length > 0
        ? data.selected_references
        : (Array.isArray(data.multi_view_images) && data.multi_view_images.length > 0
            ? data.multi_view_images
            : (selectedObj ? [selectedObj] : [])));

  const selectedImageIds = Array.isArray(data.selected_image_ids) && data.selected_image_ids.length > 0
    ? data.selected_image_ids
    : rawApproved.map((v) => v?.id).filter(Boolean);

  const selectedImageId = data.selected_image_id || selectedObj?.id || selectedImageIds[0] || '';

  const manualOverrides = Array.isArray(data.manual_overrides)
    ? data.manual_overrides
    : rawApproved
        .filter((v) => v?.manual_override_confirmed || v?.manual_viewpoint_corrected || v?.is_custom_upload)
        .map((v) => ({
          id: v.id,
          original_validation_status: v.original_validation_status || v.validation_status || 'VERIFIED',
          selection_source: v.selection_source || 'manual_selection',
          override_reason: v.override_reason || null,
          original_viewpoint: v.original_viewpoint || null,
          corrected_viewpoint: v.verified_viewpoint || v.view || null,
          warning_acknowledged: Boolean(v.warning_acknowledged),
          acknowledged_at: v.acknowledged_at || null,
          is_custom_upload: Boolean(v.is_custom_upload),
        }));

  const bodyPayload = {
    reference_image: resolvedRef,
    prepared_path: data.prepared_path || selectedObj?.prepared_path || '',
    selected_reference: selectedObj || resolvedRef,
    selected_image_id: selectedImageId,
    selected_image_ids: selectedImageIds,
    reference_viewpoint: data.reference_viewpoint || selectedObj?.verified_viewpoint || selectedObj?.view || 'UNKNOWN',
    selection_source: data.selection_source || selectedObj?.selection_source || 'ai_recommended',
    manual_overrides: manualOverrides,
    technical_usable: data.technical_usable !== undefined ? data.technical_usable : selectedObj?.technical_usable,
    technical_unusable_reason: data.technical_unusable_reason || selectedObj?.technical_unusable_reason || null,
    is_composite: Boolean(data.is_composite || selectedObj?.is_composite),
    manual_adjustment: Boolean(data.manual_adjustment || selectedObj?.manual_adjustment),
    derived_from_composite: Boolean(data.derived_from_composite || selectedObj?.derived_from_composite),
    is_generated: Boolean(data.is_generated || selectedObj?.is_generated),
    allow_generated_views: Boolean(data.allow_generated_views),
    workflow_mode: data.workflow_mode || data.workflowMode || '',
    force_multiview: Boolean(data.force_multiview),
    product_title: data.product_title || data.name || '',
    product_sku: data.product_sku || data.modelNumber || '',
    product_id: data.product_id || data.id || '',
    engine: data.engine || data.reconstruction_engine || 'Pixal3D',
    approved_views: rawApproved,
    single_view_only: Boolean(data.single_view_only),
    profile_id: data.profile_id || data.pixal3d_profile_id || undefined,
    seed: data.seed !== undefined && data.seed !== null ? Number(data.seed) : undefined,
  };

  const response = await fetchWithDeadline('/api/reconstruct/queue', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(bodyPayload),
  }, DEFAULT_TIMEOUT_MS);

  const errOrBody = await response.json().catch(() => ({}));
  if (!response.ok) {
    throw buildBackendError(response, errOrBody, `Reconstruction queue failed: ${response.statusText}`);
  }
  return errOrBody;
}

export async function getReconstructionStatus(productIdOrJobId, options = {}) {
  try {
    const res = await getWithIdempotentRetry(
      `/api/reconstruct/status/${encodeURIComponent(productIdOrJobId)}`,
      { timeoutMs: STATUS_TIMEOUT_MS, retries: 1, signal: options.signal }
    );
    if (!res.ok) {
      if (res.status === 404) return { success: false, status: 'NOT_FOUND' };
      if (res.status >= 502 && res.status <= 504) {
        return { success: false, status: 'TRANSIENT_ERROR', transient: true, error: `Gateway busy (${res.status})` };
      }
      const errBody = await res.json().catch(() => ({}));
      return {
        success: false,
        status: 'ERROR',
        error_code: errBody.error_code || null,
        error: errBody.error || `Failed to fetch reconstruction status: ${res.statusText}`,
      };
    }
    return await res.json();
  } catch (error) {
    const isTransient = error?.name === 'TimeoutError'
      || error?.name === 'AbortError'
      || /fetch|network|timeout/i.test(error?.message || '');
    return {
      success: false,
      status: isTransient ? 'TRANSIENT_ERROR' : 'ERROR',
      transient: isTransient,
      error: error.message,
    };
  }
}

export async function cancelReconstruction(productIdOrJobId) {
  const res = await fetchWithDeadline(`/api/reconstruct/cancel/${encodeURIComponent(productIdOrJobId)}`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
  }, DEFAULT_TIMEOUT_MS);
  const body = await res.json().catch(() => ({}));
  if (!res.ok) {
    throw buildBackendError(res, body, `Cancel reconstruction failed (${res.status})`);
  }
  return body;
}

export async function getJobArtifacts(jobOrProductId) {
  try {
    const res = await getWithIdempotentRetry(
      `/api/artifacts/${encodeURIComponent(jobOrProductId)}`,
      { timeoutMs: 10000, retries: 1 }
    );
    if (!res.ok) return { success: false, artifacts: [] };
    return await res.json();
  } catch {
    return { success: false, artifacts: [] };
  }
}

// ==========================================
// PRODUCT CATALOG APIS
// ==========================================

export async function getProducts() {
  try {
    const res = await getWithIdempotentRetry('/api/products', { timeoutMs: 10000, retries: 1 });
    if (!res.ok) throw new Error('Failed to fetch products');
    return await res.json();
  } catch (err) {
    console.error('Failed to get products:', err);
    return { success: false, products: [] };
  }
}

export async function createProductApi(productData) {
  const res = await fetchWithDeadline('/api/products', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(productData || {}),
  }, DEFAULT_TIMEOUT_MS);
  const data = await res.json().catch(() => ({}));
  if (!res.ok) {
    throw buildBackendError(res, data, `Failed to create product (${res.status})`);
  }
  return data;
}

function sanitizeProductForServer(productData) {
  const seen = new WeakSet();
  const cleanVal = (val, depth = 0) => {
    if (val === undefined || typeof val === 'function') return undefined;
    if (val === null || typeof val !== 'object') {
      if (typeof val === 'string' && val.startsWith('data:image/') && val.length > 393216) {
        return null;
      }
      return val;
    }
    if (typeof File !== 'undefined' && val instanceof File) return undefined;
    if (typeof Blob !== 'undefined' && val instanceof Blob) return undefined;
    if (seen.has(val) || depth > 8) return undefined;
    seen.add(val);
    if (Array.isArray(val)) {
      return val.map((item) => cleanVal(item, depth + 1)).filter((x) => x !== undefined);
    }
    const out = {};
    for (const [k, v] of Object.entries(val)) {
      if (k === 'imageFile' || k === '_allow_tombstone_override') continue;
      const cv = cleanVal(v, depth + 1);
      if (cv !== undefined) out[k] = cv;
    }
    return out;
  };
  return cleanVal(productData || {}, 0);
}

export async function saveProductState(productId, productData) {
  if (!productId) return null;
  const cleaned = sanitizeProductForServer(productData);
  const res = await fetchWithDeadline(`/api/products/${encodeURIComponent(productId)}`, {
    method: 'PUT',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(cleaned || {}),
  }, DEFAULT_TIMEOUT_MS);
  const data = await res.json().catch(() => ({}));
  if (!res.ok) {
    throw buildBackendError(res, data, `Failed to save product (${res.status})`);
  }
  return data;
}

export async function getEtaBaselines() {
  try {
    const res = await getWithIdempotentRetry('/api/system/eta-baselines', { timeoutMs: 6000, retries: 1 });
    if (!res.ok) return null;
    return await res.json();
  } catch {
    return null;
  }
}

export async function validate3D(data) {
  const response = await fetchWithDeadline('/api/v1/validate-3d', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({
      model_url: data.model_url || data.modelUrl,
      model_path: data.model_path || data.modelPath,
      job_id: data.job_id || undefined,
      product_id: data.product_id || undefined,
    }),
  }, UPLOAD_TIMEOUT_MS);

  const body = await response.json().catch(() => ({}));
  if (!response.ok) {
    throw buildBackendError(response, body, `Validation failed: ${response.statusText}`);
  }
  return body;
}

export async function getGpuHealth() {
  try {
    const res = await fetchWithDeadline('/api/health/gpu', { method: 'GET' }, 6000);
    if (!res.ok) return null;
    return await res.json();
  } catch {
    return null;
  }
}

export async function deleteProduct(productId, _metadata = {}) {
  const response = await fetchWithDeadline(`/api/products/${encodeURIComponent(productId)}`, {
    method: 'DELETE',
  }, DEFAULT_TIMEOUT_MS);
  const body = await response.json().catch(() => ({}));
  if (!response.ok) {
    throw buildBackendError(response, body, `Failed to delete product: ${response.statusText}`);
  }
  return body;
}

// ==========================================
// NOVEL VIEW SYNTHESIS & IMAGE GENERATION
// ==========================================

export async function getImageGenerationStatus() {
  try {
    const res = await getWithIdempotentRetry('/api/image-generation/status', { timeoutMs: 8000, retries: 1 });
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    return await res.json();
  } catch (err) {
    console.error('Failed to fetch image generation status:', err);
    return { success: false, error: err.message };
  }
}

export async function checkBackendHealth(timeoutMs = 6000) {
  try {
    const res = await getWithIdempotentRetry('/api/health', {
      timeoutMs: Math.max(Number(timeoutMs) || 6000, 6000),
      retries: 1,
    });
    if (!res.ok) {
      return {
        reachable: false,
        status: res.status,
        error: `Backend health check returned HTTP ${res.status}`,
        is_connectivity_error: false,
      };
    }
    const data = await res.json().catch(() => ({}));
    return { reachable: true, status: res.status, data };
  } catch (err) {
    return {
      reachable: false,
      status: 0,
      error: err?.message || 'Backend connection refused or unreachable',
      is_connectivity_error: true,
    };
  }
}

async function getImageGenerationJobStatus(jobOrProductId, options = {}) {
  try {
    const res = await getWithIdempotentRetry(
      `/api/image-generation/status/${encodeURIComponent(jobOrProductId)}`,
      { timeoutMs: STATUS_TIMEOUT_MS, retries: 1, signal: options.signal }
    );
    if (!res.ok) {
      if (res.status === 404) return { success: false, status: 'NOT_FOUND' };
      if (res.status >= 502 && res.status <= 504) {
        return { success: false, status: 'TRANSIENT_ERROR', transient: true, error: `Gateway busy (${res.status})` };
      }
      const errBody = await res.json().catch(() => ({}));
      return {
        success: false,
        status: 'ERROR',
        error_code: errBody.error_code || null,
        error: errBody.error || `Failed to fetch generation status: ${res.statusText}`,
      };
    }
    return await res.json();
  } catch (error) {
    return {
      success: false,
      status: 'TRANSIENT_ERROR',
      transient: true,
      error: error.message,
    };
  }
}

/**
 * Generates 6 canonical multi-view product viewpoints via Zero123++.
 * Forwards CR2 seed & profile_id cleanly (default seed=42, profile_id='balanced_baseline_v1').
 * Submits async job (HTTP 202) and polls exact submitted job_id until terminal state.
 */
export async function synthesizeNovelViews(payload, options = {}) {
  const enrichedPayload = {
    ...(payload || {}),
    seed: payload?.seed !== undefined && payload?.seed !== null && payload?.seed !== ''
      ? Number(payload.seed)
      : 42,
    profile_id: payload?.profile_id || 'balanced_baseline_v1',
  };

  const res = await fetchWithDeadline('/api/image-generation/synthesize-views', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    signal: options.signal,
    body: JSON.stringify(enrichedPayload),
  }, DEFAULT_TIMEOUT_MS);

  if (!res.ok) {
    const errBody = await res.json().catch(() => ({}));
    throw buildBackendError(res, errBody, `Synthesis failed: ${res.statusText}`);
  }

  const submitData = await res.json();
  if (submitData.views) {
    return submitData;
  }

  const jobId = submitData.job_id || submitData.job?.job_id;
  if (!jobId) {
    throw new Error(submitData.error || 'Synthesis job submission did not return a job_id');
  }

  if (options.onJobSubmitted) {
    options.onJobSubmitted(submitData.job || submitData);
  }

  const outcome = await pollAuthoritativeJobUntilTerminal({
    fetchStatus: () => getImageGenerationJobStatus(jobId, { signal: options.signal }),
    onProgress: options.onProgress || null,
    intervalMs: options.intervalMs || 1500,
    signal: options.signal,
  });

  if (outcome.state === 'COMPLETED') {
    const st = outcome.statusResponse;
    const resultPayload = st.result || st;
    return {
      ...resultPayload,
      job_id: jobId,
      seed: resultPayload.seed ?? st.seed ?? enrichedPayload.seed,
      profile_id: resultPayload.profile_id ?? st.profile_id ?? enrichedPayload.profile_id,
    };
  }

  const failErr = new Error(outcome.error || `Zero123++ generation ended with ${outcome.state}`);
  failErr.error_code = outcome.error_code || outcome.state;
  failErr.recoverable = Boolean(outcome.recoverable);
  failErr.jobState = outcome.state;
  failErr.jobId = jobId;
  throw failErr;
}
