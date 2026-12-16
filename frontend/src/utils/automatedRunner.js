/**
 * Pure helper utilities for Yatzar's Automated 4-Workflow Runner, Authoritative Polling,
 * WF2 End-to-End Chaining, Backend Connectivity Recovery, and Product Reconciliation.
 */

import { getReconstructionEligibility } from './selectionState.js';

export const POLLING_ACTIVE_STATUSES = new Set([
  'SUBMITTED',
  'VALIDATING',
  'QUEUED',
  'RUNNING',
  'RECONSTRUCTING',
  'CANCELLING',
]);

const TERMINAL_JOB_STATUSES = new Set([
  'COMPLETED',
  'FAILED',
  'CANCELLED',
  'INTERRUPTED',
]);

export function isConnectivityFailure(errOrMsg) {
  const msg = String(errOrMsg?.message || errOrMsg || '').toLowerCase();
  return (
    msg.includes('failed to fetch') ||
    msg.includes('networkerror') ||
    msg.includes('load failed') ||
    msg.includes('err_connection_refused') ||
    msg.includes('econnrefused') ||
    msg.includes('network request failed') ||
    msg.includes('backend unreachable') ||
    msg.includes('connection refused') ||
    errOrMsg?.is_connectivity_error === true
  );
}

function waitWithAbort(ms, signal) {
  return new Promise((resolve) => {
    if (signal?.aborted) {
      resolve(false);
      return;
    }
    const timer = setTimeout(() => {
      if (signal && onAbort) {
        signal.removeEventListener('abort', onAbort);
      }
      resolve(true);
    }, ms);
    const onAbort = () => {
      clearTimeout(timer);
      resolve(false);
    };
    if (signal) {
      signal.addEventListener('abort', onAbort, { once: true });
    }
  });
}

/**
 * Polls an authoritative backend job status endpoint sequentially while active.
 * Distinguishes:
 * - COMPLETED
 * - FAILED (including bounded unknown-status protection so unrecognized statuses don't spin forever)
 * - CANCELLED (when backend confirms cancellation; keeps polling during CANCELLING)
 * - INTERRUPTED (backend restarted mid-job)
 * - DISCONNECTED (connectivity errors beyond threshold)
 * - CLIENT_ABORTED (local AbortSignal triggered without cancelling backend worker)
 */
export async function pollAuthoritativeJobUntilTerminal({
  fetchStatus,
  onProgress = null,
  intervalMs = 2000,
  maxConsecutiveErrors = 12,
  maxUnknownStatuses = 5,
  signal = null,
}) {
  let consecutiveErrors = 0;
  let consecutiveUnknown = 0;

  while (true) {
    if (signal?.aborted) {
      return { state: 'CLIENT_ABORTED', clientAborted: true, error: 'Client stopped local polling.' };
    }

    const waited = await waitWithAbort(intervalMs, signal);
    if (!waited || signal?.aborted) {
      return { state: 'CLIENT_ABORTED', clientAborted: true, error: 'Client stopped local polling.' };
    }

    let st = null;
    try {
      st = await fetchStatus();
    } catch (err) {
      st = {
        success: false,
        status: 'TRANSIENT_ERROR',
        transient: true,
        is_connectivity_error: isConnectivityFailure(err),
        error: err?.message || 'Network polling error',
      };
    }

    const rawStatus = String(st?.job?.status || st?.status || '').toUpperCase();

    if (st && st.success && (POLLING_ACTIVE_STATUSES.has(rawStatus) || TERMINAL_JOB_STATUSES.has(rawStatus) || st?.job)) {
      consecutiveErrors = 0;

      if (TERMINAL_JOB_STATUSES.has(rawStatus)) {
        consecutiveUnknown = 0;
        if (onProgress && st.job) {
          onProgress(st.job, st);
        }
        if (rawStatus === 'COMPLETED') {
          return { state: 'COMPLETED', statusResponse: st };
        }
        if (rawStatus === 'FAILED') {
          return {
            state: 'FAILED',
            error: st.job?.error || st.error || 'Backend job failed',
            error_code: st.job?.error_code || st.error_code || null,
            recoverable: st.job?.recoverable ?? st.recoverable ?? false,
            statusResponse: st,
          };
        }
        if (rawStatus === 'CANCELLED') {
          return {
            state: 'CANCELLED',
            cancellation_confirmed: true,
            error: st.job?.error || st.error || 'Job was cancelled by backend worker',
            statusResponse: st,
          };
        }
        if (rawStatus === 'INTERRUPTED') {
          return {
            state: 'INTERRUPTED',
            error: st.job?.error || st.error || 'Job was interrupted by backend restart',
            statusResponse: st,
          };
        }
      }

      if (POLLING_ACTIVE_STATUSES.has(rawStatus)) {
        consecutiveUnknown = 0;
        if (onProgress && st.job) {
          onProgress(st.job, st);
        }
        continue;
      }

      // Unrecognized non-terminal status string returned by backend
      consecutiveUnknown += 1;
      if (consecutiveUnknown >= maxUnknownStatuses) {
        return {
          state: 'FAILED',
          error_code: 'UNKNOWN_JOB_STATUS',
          recoverable: true,
          error: `Backend returned unrecognized job status '${rawStatus || 'EMPTY'}' ${consecutiveUnknown} times.`,
          statusResponse: st,
        };
      }
      continue;
    }

    if (rawStatus === 'NOT_FOUND') {
      return {
        state: 'FAILED',
        error: st?.message || st?.error || 'Job not found on backend',
        error_code: 'JOB_NOT_FOUND',
        recoverable: false,
        statusResponse: st,
      };
    }

    // Transient HTTP 5xx / timeout / connection loss
    consecutiveErrors += 1;
    if (consecutiveErrors >= maxConsecutiveErrors) {
      return {
        state: 'DISCONNECTED',
        error: st?.error || 'Lost connectivity while polling backend job status.',
        isConnectivityError: isConnectivityFailure(st?.error) || Boolean(st?.transient),
        statusResponse: st,
      };
    }
  }
}

/**
 * Selects a verified, reconstruction-eligible photographic anchor candidate from research results
 * for automated WF2 (Research -> Zero123++ View Synthesis).
 * Never selects UNCERTAIN, REJECTED, composite, technical-drawing, or reconstruction-ineligible items.
 */
export function selectEligibleWf2Anchor(results) {
  if (!results || typeof results !== 'object') {
    return {
      anchor: null,
      eligibleCount: 0,
      verifiedCount: 0,
      reason: 'Research did not return structured results.',
    };
  }

  const verifiedList = Array.isArray(results.verified_candidates)
    ? results.verified_candidates
    : (Array.isArray(results.images)
        ? results.images.filter((i) => i && (i.validation_status || i.status) === 'VERIFIED')
        : []);

  const eligiblePool = verifiedList.filter((cand) => {
    if (!cand || cand.is_generated) return false;
    return getReconstructionEligibility(cand).eligible;
  });

  if (eligiblePool.length === 0) {
    return {
      anchor: null,
      eligibleCount: 0,
      verifiedCount: verifiedList.length,
      reason: verifiedList.length > 0
        ? `Found ${verifiedList.length} verified candidate(s), but none passed Q1 reconstruction-anchor eligibility (catalog/diagram/unusable). Select or crop an anchor manually.`
        : 'Web research found no verified product photograph suitable as a Zero123++ anchor. Select an uncertain candidate manually or upload a clean photo.',
    };
  }

  const bestRefId = results.best_reference?.id;
  const primaryRecId = results.ai_recommendation_summary?.primary_id;
  const preferred =
    (bestRefId && eligiblePool.find((c) => c.id === bestRefId)) ||
    (primaryRecId && eligiblePool.find((c) => c.id === primaryRecId)) ||
    eligiblePool.find((c) => c.is_best_reference || c.is_primary_recommendation || c.ai_recommended) ||
    eligiblePool[0];

  return {
    anchor: preferred,
    eligibleCount: eligiblePool.length,
    verifiedCount: verifiedList.length,
    reason: null,
  };
}

function isWorkflow2ProductComplete(product) {
  if (!product || typeof product !== 'object') return false;
  const hasResearch = Array.isArray(product.scrapedImages) && product.scrapedImages.length > 0;
  const hasWf2Views = Array.isArray(product.wf2GeneratedViews) && product.wf2GeneratedViews.length > 0;
  return Boolean(hasResearch && (hasWf2Views || product.wf2Completed === true));
}

export function buildIdleAutomatedWorkflowsForProduct(product) {
  const hasWf1 = Array.isArray(product?.generatedViews) && product.generatedViews.length > 0;
  const hasWf2 = isWorkflow2ProductComplete(product);
  const wf2Views = Array.isArray(product?.wf2GeneratedViews) ? product.wf2GeneratedViews : [];
  const hasWf3 = Boolean(product?.directModelUrl);
  const hasWf4 = Boolean(product?.modelUrl);
  const scraped = Array.isArray(product?.scrapedImages) ? product.scrapedImages : [];
  const saved = (product?.automatedResults && typeof product.automatedResults === 'object')
    ? product.automatedResults
    : {};

  const mergeSaved = (key, fallbackObj) => {
    const prev = saved[key];
    if (!prev || typeof prev !== 'object') return fallbackObj;
    const prevSt = String(prev.status || '').toUpperCase();
    // Never leave an orphaned spinner from a dead browser session on reload
    const safeStatus = ['COMPLETED', 'FAILED', 'PAUSED', 'INSUFFICIENT_VIEWS', 'CANCELLED', 'INTERRUPTED', 'NOT_STARTED'].includes(prevSt)
      ? prevSt
      : fallbackObj.status;
    return {
      ...fallbackObj,
      ...prev,
      status: safeStatus,
      progress: safeStatus === 'COMPLETED' ? 100 : (safeStatus === 'IDLE' ? fallbackObj.progress : (prev.progress || 0)),
      views: Array.isArray(prev.views) && prev.views.length > 0 ? prev.views : fallbackObj.views,
      modelUrl: prev.modelUrl || fallbackObj.modelUrl,
      meshStats: prev.meshStats || fallbackObj.meshStats,
      scrapedImages: scraped.length > 0 ? scraped : (Array.isArray(prev.scrapedImages) ? prev.scrapedImages : []),
    };
  };

  return {
    wf1: mergeSaved('wf1', {
      id: 'img2img_direct',
      name: 'Image → Image (No Scraping)',
      badge: 'DIFFUSION ONLY',
      desc: 'Generates 6 orbital viewpoints directly from single seed image via Zero123++.',
      status: hasWf1 ? 'COMPLETED' : 'IDLE',
      progress: hasWf1 ? 100 : 0,
      durationSec: 0,
      views: hasWf1 ? product.generatedViews : [],
      passedReferences: [],
      job: null,
      error_code: null,
      error: null,
    }),
    wf2: mergeSaved('wf2', {
      id: 'img2img_scraped',
      name: 'Image → Image (With Scraping)',
      badge: 'RESEARCH + ZERO123++',
      desc: 'Researches authentic product images, selects an eligible verified anchor, and synthesizes 6 canonical views via Zero123++.',
      status: hasWf2 ? 'COMPLETED' : 'IDLE',
      progress: hasWf2 ? 100 : 0,
      durationSec: 0,
      researchDurationSec: product?.research_duration_sec || 0,
      synthesisDurationSec: 0,
      researchJobId: null,
      generationJobId: null,
      researchJob: null,
      generationJob: null,
      scrapedImages: scraped,
      views: wf2Views,
      authenticCount: scraped.filter((i) => (i?.validation_status || i?.status) === 'VERIFIED').length,
      candidateCount: scraped.length,
      anchorCandidate: null,
      passedReferences: [],
      pauseReason: null,
      error_code: null,
      error: null,
    }),
    wf3: mergeSaved('wf3', {
      id: 'img23d_direct',
      name: 'Image → 3D (No Scraping)',
      badge: 'SINGLE-VIEW 3D',
      desc: 'Direct single-image Pixal3D reconstruction bypassing web scraping.',
      status: hasWf3 ? 'COMPLETED' : 'IDLE',
      progress: hasWf3 ? 100 : 0,
      durationSec: 0,
      modelUrl: hasWf3 ? product.directModelUrl : null,
      meshStats: hasWf3 ? product.directMeshStats : null,
      passedReferences: [],
      job: null,
      error_code: null,
      error: null,
    }),
    wf4: mergeSaved('wf4', {
      id: 'img23d_scraped',
      name: 'Image → 3D (With Scraping)',
      badge: 'MULTI-VIEW PRODUCTION',
      desc: 'Multi-view real reference alignment and Pixal3D sequential worker reconstruction.',
      status: hasWf4 ? 'COMPLETED' : 'IDLE',
      progress: hasWf4 ? 100 : 0,
      durationSec: product?.reconstruction_duration_sec || 0,
      modelUrl: hasWf4 ? product.modelUrl : null,
      meshStats: hasWf4 ? product.meshStats : null,
      telemetry: hasWf4 ? (product.reconstructionTelemetry || null) : null,
      qaWarnings: hasWf4 ? (product.qaWarnings || []) : [],
      passedReferences: [],
      job: null,
      error_code: null,
      error: null,
    }),
    wf5: mergeSaved('wf5', {
      id: 'sv3d_to_mv3d',
      name: '3D → Snapshots → Multi-View 3D',
      badge: '3D RE-PROJECTION (NO SCRAPING)',
      desc: 'Auto-renders 4 canonical views (Front, Right, Back, Left) from Single-View 3D GLB and reconstructs Multi-View Pixal3D.',
      status: product?.wf5ModelUrl ? 'COMPLETED' : 'IDLE',
      progress: product?.wf5ModelUrl ? 100 : 0,
      durationSec: 0,
      baseModelUrl: product?.directModelUrl || null,
      snapshotViews: Array.isArray(product?.wf5SnapshotViews) ? product.wf5SnapshotViews : [],
      modelUrl: product?.wf5ModelUrl || null,
      meshStats: product?.wf5MeshStats || null,
      telemetry: null,
      qaWarnings: [],
      passedReferences: [],
      job: null,
      error_code: null,
      error: null,
    }),
  };
}

function classifyWorkflowOutcomeStatus(status) {
  const st = String(status || '').toUpperCase();
  if (st === 'COMPLETED') return 'succeeded';
  if (st === 'FAILED' || st === 'INTERRUPTED' || st === 'DISCONNECTED') return 'failed';
  if (st === 'INSUFFICIENT_VIEWS' || st === 'PAUSED' || st === 'CANCELLED' || st === 'CANCELLING') return 'paused';
  return 'notStarted';
}

export function summarizeAutomatedRunOutcomes(
  workflows,
  totalDurationSec = 0,
  { backendUnreachable = false, backendError = null } = {}
) {
  const keys = Object.keys(workflows || {}).filter((k) => ['wf1', 'wf2', 'wf3', 'wf4', 'wf5'].includes(k));
  const evalKeys = keys.length > 0 ? keys : ['wf1', 'wf2', 'wf3', 'wf4', 'wf5'];
  let succeeded = 0;
  let failed = 0;
  let paused = 0;
  let notStarted = 0;

  for (const k of evalKeys) {
    const bucket = classifyWorkflowOutcomeStatus(workflows?.[k]?.status);
    if (bucket === 'succeeded') succeeded += 1;
    else if (bucket === 'failed') failed += 1;
    else if (bucket === 'paused') paused += 1;
    else notStarted += 1;
  }

  return {
    total: evalKeys.length,
    succeeded,
    failed,
    paused,
    notStarted,
    totalDurationSec: Number(totalDurationSec || 0),
    backendUnreachable: Boolean(backendUnreachable),
    backendError: backendError || null,
  };
}

export function formatAutomatedRunNotification(summary) {
  const countsText = `Succeeded: ${summary.succeeded}, Failed: ${summary.failed}, Paused: ${summary.paused}, Not started: ${summary.notStarted}`;
  if (summary.backendUnreachable) {
    return {
      level: 'error',
      message: `Automated run stopped — backend unreachable (${summary.backendError || 'API server connection failed'}). ${countsText}. Verify the backend server and retry.`,
    };
  }
  if (summary.succeeded === summary.total && summary.failed === 0 && summary.paused === 0 && summary.notStarted === 0) {
    return {
      level: 'success',
      message: `${summary.total}-Workflow automated run complete in ${summary.totalDurationSec}s! (${countsText})`,
    };
  }
  if (summary.failed > 0 && summary.succeeded === 0) {
    return {
      level: 'error',
      message: `Automated run finished in ${summary.totalDurationSec}s with failures — ${countsText}.`,
    };
  }
  return {
    level: 'warning',
    message: `Automated run finished in ${summary.totalDurationSec}s with partial results — ${countsText}.`,
  };
}

/**
 * Reconciles local browser products with authoritative SQLite backend state.
 * Prevents deleted products from resurrecting across browser reloads, multi-tab deletes,
 * or stale localStorage hydration.
 */
function hasMeaningfulProductProgress(p) {
  if (!p || typeof p !== 'object') return false;
  return Boolean(
    (p.name && p.name.trim()) ||
    (p.modelNumber && p.modelNumber.trim()) ||
    (p.thumbnail && p.thumbnail.trim()) ||
    (p.seed_image && p.seed_image.trim()) ||
    (Array.isArray(p.scrapedImages) && p.scrapedImages.length > 0) ||
    (Array.isArray(p.generatedViews) && p.generatedViews.length > 0) ||
    (Array.isArray(p.wf2GeneratedViews) && p.wf2GeneratedViews.length > 0) ||
    p.modelUrl ||
    p.directModelUrl ||
    p.automatedResults
  );
}

export function reconcileProductsWithBackend({
  localProducts = [],
  serverProducts = [],
  deletedProductIds = [],
  localTombstones = [],
} = {}) {
  const tombstoneSet = new Set([
    ...(Array.isArray(deletedProductIds) ? deletedProductIds : []),
    ...(Array.isArray(localTombstones) ? localTombstones : []),
  ]);

  const byId = new Map();
  const serverIds = new Set();

  for (const srv of (Array.isArray(serverProducts) ? serverProducts : [])) {
    if (!srv?.id || tombstoneSet.has(srv.id)) continue;
    serverIds.add(srv.id);
    byId.set(srv.id, srv);
  }

  for (const local of (Array.isArray(localProducts) ? localProducts : [])) {
    if (!local?.id || tombstoneSet.has(local.id)) continue;
    if (serverIds.has(local.id)) {
      const srv = byId.get(local.id);
      const srvTs = Number(srv?.updated_at || 0);
      const locTs = Number(local?.updated_at || 0);
      byId.set(local.id, srvTs > locTs ? { ...local, ...srv } : { ...srv, ...local });
    } else if (local._unsyncedDraft === true || hasMeaningfulProductProgress(local)) {
      byId.set(local.id, local);
    }
  }

  return Array.from(byId.values());
}
