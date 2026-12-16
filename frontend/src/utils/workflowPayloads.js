/**
 * Shared deterministic workflow payload builders for Yatzar's 4 reconstruction paths.
 * Guarantees frontend workflow labels/UI match actual backend engine dispatch and
 * prevents silent downgrades from Multi-View Pixal3D to Single-View Pixal3D.
 */

import { getReconstructionEligibility } from './selectionState.js';

export const ZERO123_DEFAULT_SEED = 42;
export const ZERO123_DEFAULT_PROFILE = 'balanced_baseline_v1';
export const PIXAL3D_SV_DEFAULT_PROFILE = 'baseline_1536';

export const ZERO123_UI_PROFILES = [
  {
    id: 'balanced_baseline_v1',
    label: 'Balanced Baseline v1 (Default • 30 steps, CFG 4.0)',
    experimental: false,
    steps: 30,
    guidance_scale: 4.0,
    notes: 'Preserved RTX 4060 8GB production baseline.',
  },
  {
    id: 'fast_draft_20',
    label: 'Fast Draft 20 [Experimental] (20 steps, CFG 3.5)',
    experimental: true,
    steps: 20,
    guidance_scale: 3.5,
    notes: 'Faster screening for multi-seed checks.',
  },
  {
    id: 'high_detail_50',
    label: 'High Detail 50 [Experimental] (50 steps, CFG 4.0)',
    experimental: true,
    steps: 50,
    guidance_scale: 4.0,
    notes: 'Extended step budget for finer silhouette evaluation.',
  },
  {
    id: 'sharper_cfg_5',
    label: 'Sharper CFG 5 [Experimental] (30 steps, CFG 5.0)',
    experimental: true,
    steps: 30,
    guidance_scale: 5.0,
    notes: 'Stronger conditioning guidance.',
  },
];

export const PIXAL3D_SV_UI_PROFILES = [
  {
    id: 'baseline_1536',
    label: 'Baseline 1536 Cascade (Default • 300k faces, 2048px PBR)',
    experimental: false,
    notes: 'Preserved production high-resolution 1536 baseline.',
  },
  {
    id: 'cascade_1024',
    label: '1024 Cascade [Experimental] (200k faces, 2048px PBR)',
    experimental: true,
    notes: 'Experimental lower-token cascade.',
  },
  {
    id: 'detail_mesh_400k',
    label: 'Detail Mesh 400k [Experimental] (400k faces, 2048px PBR)',
    experimental: true,
    notes: 'Experimental higher decimation budget.',
  },
];

export function extractReferenceUrl(val) {
  if (!val) return '';
  if (typeof val === 'string') return val;
  if (typeof val === 'object') {
    return val.prepared_rgba_url || val.prepared_url || val.url || val.local_path || val.path || '';
  }
  return '';
}

const CANONICAL_SLOT_SPECS = {
  FRONT_0: { azimuth_deg: 0.0, elevation_deg: 0.0, rank: 0 },
  GEN_AZIM_30: { azimuth_deg: 30.0, elevation_deg: 20.0, rank: 1 },
  RIGHT_90: { azimuth_deg: 90.0, elevation_deg: 0.0, rank: 2 },
  GEN_AZIM_150: { azimuth_deg: 150.0, elevation_deg: 20.0, rank: 3 },
  BACK_180: { azimuth_deg: 180.0, elevation_deg: 0.0, rank: 4 },
  GEN_AZIM_210: { azimuth_deg: 210.0, elevation_deg: -10.0, rank: 5 },
  LEFT_270: { azimuth_deg: 270.0, elevation_deg: 0.0, rank: 6 },
  GEN_AZIM_330: { azimuth_deg: 330.0, elevation_deg: -10.0, rank: 7 },
  OBLIQUE_45: { azimuth_deg: 45.0, elevation_deg: 30.0, rank: 8 },
  OBLIQUE_315: { azimuth_deg: 315.0, elevation_deg: 30.0, rank: 9 },
  TOP_ELEV: { azimuth_deg: 0.0, elevation_deg: 65.0, rank: 10 },
  BOTTOM_ELEV: { azimuth_deg: 0.0, elevation_deg: -65.0, rank: 11 },
};

function normalizeViewpointToken(raw) {
  let token = String(raw || 'UNKNOWN').trim().toUpperCase();
  if (!token) return 'UNKNOWN';
  token = token.replace(/-/g, '_').replace(/ /g, '_');
  if (token.endsWith('_VIEW')) token = token.slice(0, -5);
  return token || 'UNKNOWN';
}

function resolveViewpointPoseJS(item) {
  if (!item || typeof item !== 'object') {
    return {
      effective_viewpoint: 'UNKNOWN',
      canonical_slot: null,
      azimuth_deg: null,
      pose_source: 'unverified',
      pose_certainty: 'NONE',
      is_generated: false,
    };
  }
  const isGen = Boolean(item.is_generated);
  const rawOrig = isGen
    ? (item.intended_viewpoint || item.generated_viewpoint || item.original_viewpoint || item.verified_viewpoint || item.view || item.angle)
    : (item.original_viewpoint || item.verified_viewpoint || item.view || item.angle);
  const origVp = normalizeViewpointToken(rawOrig);
  const correctedVp = item.user_corrected_viewpoint ? normalizeViewpointToken(item.user_corrected_viewpoint) : null;
  const effectiveVp = correctedVp || origVp;

  const mapTokenToSlot = {
    FRONT: 'FRONT_0',
    FRONT_FACING: 'FRONT_0',
    FRONT_30: 'GEN_AZIM_30',
    'FRONT_/_30°_RIGHT': 'GEN_AZIM_30',
    RIGHT: 'RIGHT_90',
    RIGHT_SIDE: 'RIGHT_90',
    RIGHT_PROFILE: 'RIGHT_90',
    RIGHT_90: 'RIGHT_90',
    'RIGHT_PROFILE_(90°)': 'RIGHT_90',
    REAR_150: 'GEN_AZIM_150',
    'REAR_/_150°_RIGHT': 'GEN_AZIM_150',
    BACK: 'BACK_180',
    REAR: 'BACK_180',
    BACK_210: 'GEN_AZIM_210',
    'BACK_/_210°_LEFT': 'GEN_AZIM_210',
    LEFT: 'LEFT_270',
    LEFT_SIDE: 'LEFT_270',
    LEFT_PROFILE: 'LEFT_270',
    LEFT_270: 'LEFT_270',
    'LEFT_PROFILE_(270°)': 'LEFT_270',
    FRONT_330: 'GEN_AZIM_330',
    'FRONT_/_330°_LEFT': 'GEN_AZIM_330',
    THREE_QUARTER: 'OBLIQUE_45',
    '3_4': 'OBLIQUE_45',
    ISOMETRIC: 'OBLIQUE_45',
    TOP_RIGHT_CORNER: 'OBLIQUE_45',
    TOP_LEFT_CORNER: 'OBLIQUE_315',
    TOP: 'TOP_ELEV',
    BOTTOM: 'BOTTOM_ELEV',
  };

  let slot = mapTokenToSlot[effectiveVp] || null;
  let ambiguity = null;
  if (!slot && isGen && (item.azimuth_deg !== undefined || item.azimuth !== undefined)) {
    const rawAz = Number(item.azimuth_deg ?? item.azimuth);
    if (!Number.isNaN(rawAz)) {
      const normAz = ((Math.round(rawAz) % 360) + 360) % 360;
      slot = normAz === 90 ? 'RIGHT_90' : normAz === 270 ? 'LEFT_270' : `GEN_AZIM_${normAz}`;
    }
  }
  if (!slot) {
    if (['SIDE', 'SIDE_PROFILE', 'PROFILE', 'LATERAL'].includes(effectiveVp)) {
      ambiguity = 'AMBIGUOUS_SIDE_POLARITY';
    } else if (['UNKNOWN', 'DETAIL', 'CLOSEUP', 'TECHNICAL'].includes(effectiveVp)) {
      ambiguity = 'UNKNOWN_VIEWPOINT';
    } else if (effectiveVp.includes('LEFT')) {
      slot = 'LEFT_270';
    } else if (effectiveVp.includes('RIGHT')) {
      slot = 'RIGHT_90';
    } else if (effectiveVp.includes('BACK') || effectiveVp.includes('REAR')) {
      slot = 'BACK_180';
    } else if (effectiveVp.includes('THREE_QUARTER') || effectiveVp.includes('ISOMETRIC') || effectiveVp.includes('QUARTER')) {
      slot = 'OBLIQUE_45';
    } else if (effectiveVp.includes('FRONT')) {
      slot = 'FRONT_0';
    } else if (effectiveVp.includes('TOP')) {
      slot = 'TOP_ELEV';
    } else if (effectiveVp.includes('BOTTOM')) {
      slot = 'BOTTOM_ELEV';
    } else {
      ambiguity = 'UNKNOWN_VIEWPOINT';
    }
  }

  const slotSpec = slot && CANONICAL_SLOT_SPECS[slot] ? CANONICAL_SLOT_SPECS[slot] : null;
  const resolvedAzim = (item.azimuth_deg !== undefined && item.azimuth_deg !== null)
    ? Number(item.azimuth_deg)
    : ((isGen && item.azimuth !== undefined && item.azimuth !== null) ? Number(item.azimuth) : (slotSpec ? slotSpec.azimuth_deg : null));
  const resolvedElev = (item.elevation_deg !== undefined && item.elevation_deg !== null)
    ? Number(item.elevation_deg)
    : ((isGen && item.elevation !== undefined && item.elevation !== null) ? Number(item.elevation) : (slotSpec ? slotSpec.elevation_deg : null));

  return {
    original_viewpoint: origVp,
    user_corrected_viewpoint: correctedVp,
    effective_viewpoint: effectiveVp,
    canonical_slot: slot,
    azimuth_deg: resolvedAzim,
    elevation_deg: resolvedElev,
    pose_source: correctedVp ? 'user_manual_correction' : (item.pose_source || (isGen ? 'zero123pp_canonical' : (slot ? 'metadata_or_vlm' : 'unverified'))),
    pose_certainty: correctedVp ? 'HIGH' : (item.pose_certainty || (isGen ? 'HIGH' : (slot ? 'MEDIUM' : 'NONE'))),
    ambiguity,
    is_generated: isGen,
  };
}

export function validateMultiViewSet(candidates, { allowGeneratedViews = false } = {}) {
  const items = Array.isArray(candidates) ? candidates : [];
  const reasons = [];
  const warnings = [];
  const deduped = [];
  const seenKeys = new Set();
  const seenHashes = new Set();
  const duplicatePairs = [];

  for (let idx = 0; idx < items.length; idx++) {
    const raw = items[idx];
    if (!raw || typeof raw !== 'object') continue;
    const cid = raw.id || `view-${idx + 1}`;
    const url = extractReferenceUrl(raw);
    const md5 = raw.md5 || '';
    const phash = raw.phash || '';
    const dedupeKey = String(raw.id || phash || url).trim();

    if (dedupeKey && seenKeys.has(dedupeKey)) {
      duplicatePairs.push({ duplicate_id: cid, reason: 'duplicate_key_or_id' });
      continue;
    }
    if ((md5 && seenHashes.has(`md5:${md5}`)) || (phash && seenHashes.has(`phash:${phash}`))) {
      duplicatePairs.push({ duplicate_id: cid, reason: 'duplicate_image_hash' });
      continue;
    }
    if (dedupeKey) seenKeys.add(dedupeKey);
    if (md5) seenHashes.add(`md5:${md5}`);
    if (phash) seenHashes.add(`phash:${phash}`);

    const pose = resolveViewpointPoseJS(raw);
    deduped.push({ raw, cid, pose });
  }

  if (duplicatePairs.length > 0) {
    reasons.push({
      code: 'DUPLICATE_VIEWS_DETECTED',
      message: `${duplicatePairs.length} duplicate image(s) removed; identical photographs cannot occupy separate camera angles.`,
      duplicates: duplicatePairs,
    });
  }

  if (deduped.length < 2) {
    reasons.push({
      code: 'INSUFFICIENT_DISTINCT_VIEWS',
      message: `Multi-View Pixal3D requires at least 2 distinct compatible views (currently ${deduped.length}).`,
    });
  }

  const slotBuckets = new Map();
  const currentViewpoints = [];

  for (const entry of deduped) {
    const { raw, cid, pose } = entry;
    currentViewpoints.push({
      id: cid,
      viewpoint: pose.effective_viewpoint,
      canonical_slot: pose.canonical_slot,
      is_generated: pose.is_generated,
      pose_source: pose.pose_source,
      pose_certainty: pose.pose_certainty,
    });

    if (pose.is_generated && !allowGeneratedViews) {
      reasons.push({
        code: 'AI_GENERATED_VIEW_DISALLOWED',
        id: cid,
        message: `Candidate ${cid} is an AI-generated Zero123++ view; genuine multi-view workflow accepts authentic photographs only unless explicitly opted in.`,
      });
    }
    const elig = getReconstructionEligibility(raw, { allowGeneratedViews });
    if (!elig.eligible && !raw.manual_adjustment && !raw.manual_override_confirmed) {
      reasons.push({
        code: 'INELIGIBLE_RECONSTRUCTION_INPUT',
        id: cid,
        message: elig.reason || `Candidate ${cid} is ineligible for 3D reconstruction.`,
      });
    }
    const isUnsplit = (Boolean(raw.is_composite) || raw.candidate_type === 'COMPOSITE_IMAGE_UNSPLIT')
      && !raw.manual_adjustment && !raw.derived_from_composite;
    if (isUnsplit) {
      reasons.push({
        code: 'UNSPLIT_COMPOSITE_INPUT',
        id: cid,
        message: `Candidate ${cid} is an unsplit multi-view composite and cannot be assigned a single camera pose.`,
      });
    }
    if (raw.segmentation_status === 'FAILED' || raw.mask_quality === 'EMPTY') {
      warnings.push({
        code: 'SEGMENTATION_QUALITY_WARNING',
        id: cid,
        message: `Candidate ${cid} has weak/failed segmentation (${raw.segmentation_status || raw.mask_quality}); check background framing before MV inference.`,
      });
    }
    if (!pose.canonical_slot) {
      if (pose.ambiguity === 'AMBIGUOUS_SIDE_POLARITY') {
        reasons.push({
          code: 'AMBIGUOUS_SIDE_POLARITY',
          id: cid,
          message: `Candidate ${cid} is labelled generic 'SIDE'. Assign explicit 'RIGHT_SIDE' (90°) or 'LEFT_SIDE' (270°) polarity before Pixal3D-MV.`,
        });
      } else {
        reasons.push({
          code: 'UNKNOWN_VIEWPOINT_PRESENT',
          id: cid,
          message: `Candidate ${cid} has viewpoint '${pose.effective_viewpoint}' which cannot be mapped safely to a canonical camera angle.`,
        });
      }
    } else {
      const arr = slotBuckets.get(pose.canonical_slot) || [];
      arr.push(cid);
      slotBuckets.set(pose.canonical_slot, arr);
      if (pose.canonical_slot === 'OBLIQUE_45' || pose.canonical_slot === 'TOP_ELEV' || pose.canonical_slot === 'BOTTOM_ELEV') {
        warnings.push({
          code: 'NON_ORTHOGONAL_CANONICAL_APPROXIMATION',
          id: cid,
          message: `Candidate ${cid} (${pose.effective_viewpoint}) approximates canonical slot ${pose.canonical_slot}; uncalibrated oblique angles can introduce geometric drift.`,
        });
      }
    }
  }

  const slotArray = Array.from(slotBuckets.keys());
  const anyGenerated = deduped.some((d) => d.pose.is_generated);
  const hasSyntheticAnchor = Boolean(allowGeneratedViews && anyGenerated && slotBuckets.size >= 2);
  if (deduped.length >= 2 && !slotBuckets.has('FRONT_0') && !hasSyntheticAnchor) {
    reasons.push({
      code: 'MISSING_FRONT_ANCHOR',
      message: 'Multi-View Pixal3D requires a canonical FRONT anchor (0°) as Frame 0.',
    });
  }

  for (const [slot, ids] of slotBuckets.entries()) {
    if (ids.length > 1) {
      reasons.push({
        code: 'DUPLICATE_CANONICAL_SLOT',
        slot,
        ids,
        message: `Multiple images (${ids.join(', ')}) occupy canonical slot ${slot}. Select one image per viewpoint angle.`,
      });
    }
  }

  const hasOrthogonalComplement = ['RIGHT_90', 'BACK_180', 'LEFT_270'].some((s) => slotBuckets.has(s));
  const missingSlots = [];
  if (!hasSyntheticAnchor) {
    if (!slotBuckets.has('FRONT_0')) missingSlots.push('FRONT (0°)');
    if (!hasOrthogonalComplement) missingSlots.push('RIGHT_SIDE (90°), BACK (180°), or LEFT_SIDE (270°)');
  }

  if (deduped.length >= 2 && slotBuckets.has('FRONT_0') && !hasOrthogonalComplement && !hasSyntheticAnchor) {
    const vpListStr = currentViewpoints.map((v) => v.viewpoint).join(' + ');
    reasons.push({
      code: 'MISSING_ORTHOGONAL_COMPLEMENT',
      message: `Multi-view reconstruction requires at least one compatible orthogonal side or rear view (RIGHT_SIDE 90°, BACK 180°, or LEFT_SIDE 270°). Current set contains: ${vpListStr}.`,
    });
  }
  if (hasSyntheticAnchor) {
    warnings.push({
      code: 'SYNTHETIC_MULTIVIEW_OPT_IN',
      message: 'Using opted-in Zero123++ AI-generated orbital views for Pixal3D-MV reconstruction.',
    });
  }

  // CR3-023: Aspect ratio / framing consistency advisory across views (non-blocking)
  const aspects = deduped
    .map((d) => {
      const dims = d.raw?.image_dimensions || {};
      const w = Number(dims.width || d.raw?.width || 0);
      const h = Number(dims.height || d.raw?.height || 0);
      return (w > 0 && h > 0) ? (w / h) : null;
    })
    .filter((a) => a !== null);
  if (aspects.length >= 2) {
    const minA = Math.min(...aspects);
    const maxA = Math.max(...aspects);
    if (maxA / Math.max(0.01, minA) > 1.75) {
      warnings.push({
        code: 'MV_ASPECT_RATIO_SPREAD',
        message: `Selected views have large source aspect-ratio variance (${minA.toFixed(2)}–${maxA.toFixed(2)}); equatorial framing normalization (1024×1024, 10% padding) will harmonize scale.`,
      });
    }
  }

  const orderedEntries = [...deduped].sort((a, b) => {
    const rA = a.pose.canonical_slot ? (CANONICAL_SLOT_SPECS[a.pose.canonical_slot]?.rank ?? 99) : 99;
    const rB = b.pose.canonical_slot ? (CANONICAL_SLOT_SPECS[b.pose.canonical_slot]?.rank ?? 99) : 99;
    return rA - rB;
  });

  const orderedViews = orderedEntries.map(({ raw, pose }) => ({
    ...raw,
    original_viewpoint: pose.original_viewpoint,
    user_corrected_viewpoint: pose.user_corrected_viewpoint,
    verified_viewpoint: pose.effective_viewpoint,
    canonical_slot: pose.canonical_slot,
    azimuth_deg: pose.azimuth_deg,
    elevation_deg: pose.elevation_deg,
    pose_source: pose.pose_source,
    pose_certainty: pose.pose_certainty,
    is_generated: pose.is_generated,
  }));

  let readinessStatus = 'READY';
  let summaryMessage = `Multi-view set is READY with ${orderedViews.length} ordered views (${slotArray.join(', ')}).`;
  if (reasons.length > 0) {
    readinessStatus = 'NOT_READY';
    summaryMessage = reasons[0].message;
  } else if (warnings.length > 0) {
    readinessStatus = 'READY_WITH_WARNING';
    summaryMessage = `${orderedViews.length} compatible views ready with caution: ${warnings[0].message}`;
  }

  return {
    readiness_status: readinessStatus,
    ready: readinessStatus !== 'NOT_READY',
    reasons,
    warnings,
    missing_slots: missingSlots,
    current_viewpoints: currentViewpoints,
    ordered_views: orderedViews,
    view_count: orderedViews.length,
    summary_message: summaryMessage,
  };
}

/**
 * CR3-006: Validates workflow submission inputs before dispatching backend jobs.
 */
export function validateWorkflowSubmissionPayload(payload, workflowMode) {
  if (!payload || typeof payload !== 'object') {
    return { ok: false, error_code: 'VALIDATION_ERROR', error: 'Product payload is missing.' };
  }
  const pid = String(payload.id || payload.product_id || '').trim();
  if (!pid) {
    return { ok: false, error_code: 'MISSING_PRODUCT_ID', error: 'Product ID is required before running a workflow.' };
  }

  const mode = String(workflowMode || payload.workflowMode || 'img23d_scraped').trim();
  const hasQuery = Boolean(
    String(payload.name || '').trim() ||
    String(payload.modelNumber || '').trim() ||
    String(payload.prompt || payload.description || '').trim()
  );
  const seedUrl = extractReferenceUrl(payload.reference_image) ||
    extractReferenceUrl(payload.selected_reference) ||
    extractReferenceUrl(payload.best_reference) ||
    extractReferenceUrl(payload.thumbnail) ||
    extractReferenceUrl(payload.seed_image);

  if (mode === 'img2img_direct' || mode === 'img23d_direct') {
    if (!seedUrl && !(payload.imageFile instanceof File)) {
      return {
        ok: false,
        error_code: 'MISSING_REFERENCE_IMAGE',
        error: 'A reference image is required for direct workflow execution.',
      };
    }
  } else if (mode === 'research' || mode === 'img2img_scraped' || mode === 'img23d_scraped') {
    if (!hasQuery && !seedUrl) {
      return {
        ok: false,
        error_code: 'MISSING_PRODUCT_INPUT',
        error: 'Provide a product name, SKU/model number, prompt, or seed image before starting research.',
      };
    }
  }

  if (payload.seed !== undefined && payload.seed !== null && payload.seed !== '') {
    const s = Number(payload.seed);
    if (!Number.isInteger(s) || s < 0 || s > 4294967295) {
      return {
        ok: false,
        error_code: 'INVALID_SEED',
        error: 'Inference seed must be an integer between 0 and 4294967295.',
      };
    }
  }

  return { ok: true };
}

export function getEligibleMultiViewInputs(payload, wf2Verified = null, { allowGeneratedViews = false } = {}) {
  const candidatesPool = [
    ...(Array.isArray(payload?.scrapedImages) ? payload.scrapedImages : []),
    ...(Array.isArray(payload?.customUploads) ? payload.customUploads : []),
    ...(Array.isArray(payload?.custom_references) ? payload.custom_references : []),
    ...(Array.isArray(payload?.generatedViews) ? payload.generatedViews : []),
    ...(Array.isArray(payload?.wf2GeneratedViews) ? payload.wf2GeneratedViews : []),
  ];
  const byId = new Map();
  for (const c of candidatesPool) {
    if (c && c.id) byId.set(c.id, c);
  }

  let sourceList = [];
  if (Array.isArray(payload?.approved_views) && payload.approved_views.length > 0) {
    sourceList = payload.approved_views;
  } else if (Array.isArray(payload?.selected_references) && payload.selected_references.length > 0) {
    sourceList = payload.selected_references
      .map((entry) => (typeof entry === 'string' ? byId.get(entry) : entry))
      .filter(Boolean);
  } else if (Array.isArray(wf2Verified) && wf2Verified.length > 0) {
    sourceList = wf2Verified;
  } else if (Array.isArray(payload?.scrapedImages)) {
    sourceList = payload.scrapedImages.filter((img) => img && (img.validation_status || img.status) === 'VERIFIED');
  }

  const seenKeys = new Set();
  const eligible = [];
  for (const item of sourceList) {
    if (!item) continue;
    if (typeof item === 'object') {
      if (item.is_generated) {
        if (!allowGeneratedViews) continue;
        if (item.quality_gate_status === 'REJECTED') continue;
      } else if (
        item.reconstruction_eligible === false &&
        !item.manual_adjustment &&
        !item.manual_override_confirmed
      ) {
        continue;
      }
      if (item.technical_usable === false) continue;
      if (item.is_composite && !item.manual_adjustment && !item.derived_from_composite) continue;
    }
    const url = extractReferenceUrl(item);
    if (!url) continue;
    const dedupeKey = typeof item === 'object'
      ? String(item.id || item.phash || url).trim()
      : String(item).trim();
    if (seenKeys.has(dedupeKey)) continue;
    seenKeys.add(dedupeKey);
    eligible.push(item);
  }

  return eligible;
}

/**
 * Automatically selects up to `maxViews` (default 4) complementary views from a pool,
 * strictly picking at most 1 highest-ranked image per canonical camera slot so duplicate
 * viewpoint angles (e.g. multiple THREE_QUARTER photos) never block automated WF4.
 */
export function autoCurateMultiViewSet(candidates, { allowGeneratedViews = false, maxViews = 4 } = {}) {
  const eligible = Array.isArray(candidates) ? candidates : [];
  const slotBest = new Map();

  for (const item of eligible) {
    const pose = resolveViewpointPoseJS(item);
    const slot = pose.canonical_slot;
    if (!slot) continue;
    if (pose.is_generated && !allowGeneratedViews) continue;

    const specRank = CANONICAL_SLOT_SPECS[slot]?.rank ?? 99;
    const simScore = Number(item?.visual_sim_to_seed ?? item?.dino_similarity ?? item?.product_confidence ?? 0);
    const isPrimBoost = (item?.is_best_reference || item?.is_primary_recommendation || item?.ai_recommended) ? 1 : 0;

    const prev = slotBest.get(slot);
    if (!prev || isPrimBoost > prev.isPrimBoost || (isPrimBoost === prev.isPrimBoost && simScore > prev.simScore)) {
      slotBest.set(slot, { item, slot, specRank, simScore, isPrimBoost });
    }
  }

  return Array.from(slotBest.values())
    .sort((a, b) => a.specRank - b.specRank)
    .slice(0, maxViews)
    .map((entry) => entry.item);
}

export function buildWorkflow4QueuePayload({
  payload,
  targetId,
  wf2Verified = null,
  seedImage = '',
  allowSingleViewFallback = false,
  allowGeneratedViews = false,
}) {
  const rawEligibleViews = getEligibleMultiViewInputs(payload, wf2Verified, { allowGeneratedViews });
  const isManualOverride = Boolean(payload?.manual_multiview_override || allowGeneratedViews);
  const autoCurated = !isManualOverride ? autoCurateMultiViewSet(rawEligibleViews, { allowGeneratedViews, maxViews: 4 }) : [];
  const authenticViews = (!isManualOverride && autoCurated.length >= 2) ? autoCurated : rawEligibleViews;
  const readiness = validateMultiViewSet(authenticViews, { allowGeneratedViews });

  if (!allowSingleViewFallback && !readiness.ready) {
    const primaryCode = readiness.reasons?.[0]?.code || 'INSUFFICIENT_MULTIVIEW_VIEWS';
    return {
      ok: false,
      error_code: authenticViews.length < 2 ? 'INSUFFICIENT_MULTIVIEW_VIEWS' : primaryCode,
      readiness_status: readiness.readiness_status,
      readiness,
      view_count: authenticViews.length,
      eligible_views: authenticViews,
      error: readiness.summary_message || `Multi-View Pixal3D is NOT_READY (${authenticViews.length} views). Add compatible views or explicitly switch to Single-View Pixal3D.`,
    };
  }

  if (allowSingleViewFallback) {
    const picked = authenticViews[0] || payload?.selected_reference || seedImage;
    const refUrl = extractReferenceUrl(picked) || seedImage;
    const wf4Title = (typeof picked === 'object' && picked?.title) || payload?.name || 'Product Asset';
    return {
      ok: true,
      is_multiview: false,
      view_count: 1,
      eligible_views: typeof picked === 'object' && picked ? [picked] : [],
      payload: {
        product_id: targetId,
        product_title: `${wf4Title} (Single-View Fallback)`,
        product_sku: `${payload?.modelNumber || payload?.id || targetId}-SCRAPED-1V`,
        reference_image: refUrl,
        prepared_path: (typeof picked === 'object' && picked?.prepared_path) || '',
        selected_reference: picked,
        selected_image_id: (typeof picked === 'object' && picked?.id) || payload?.selected_image_id || '',
        selected_image_ids: ((typeof picked === 'object' && picked?.id) || payload?.selected_image_id)
          ? [((typeof picked === 'object' && picked?.id) || payload?.selected_image_id)]
          : [],
        selection_source: payload?.selection_source || 'manual_fallback',
        reference_viewpoint: (typeof picked === 'object' && (picked?.verified_viewpoint || picked?.view)) || 'UNKNOWN',
        manual_overrides: payload?.manual_overrides || [],
        profile_id: payload?.profile_id || payload?.pixal3d_profile_id || PIXAL3D_SV_DEFAULT_PROFILE,
        seed: payload?.seed ?? ZERO123_DEFAULT_SEED,
        workflow_mode: 'img23d_scraped',
        engine: 'Pixal3D',
        single_view_only: true,
        force_multiview: false,
        allow_single_view_fallback: true,
      },
    };
  }

  const orderedViews = readiness.ordered_views.length >= 2 ? readiness.ordered_views : authenticViews;
  const primary = orderedViews[0];
  const wf4Title = (typeof primary === 'object' && primary?.title) || payload?.name || 'Product Asset';
  const primaryUrl = extractReferenceUrl(primary) || seedImage;

  return {
    ok: true,
    is_multiview: true,
    readiness_status: readiness.readiness_status,
    readiness,
    view_count: orderedViews.length,
    eligible_views: orderedViews,
    payload: {
      product_id: targetId,
      product_title: `${wf4Title} (Multi-View ${orderedViews.length}V)`,
      product_sku: `${payload?.modelNumber || payload?.id || targetId}-MV`,
      reference_image: primaryUrl,
      prepared_path: (typeof primary === 'object' && primary?.prepared_path) || '',
      selected_reference: primary,
      selected_image_id: (typeof primary === 'object' && primary?.id) || payload?.selected_image_id || '',
      selected_image_ids: orderedViews
        .map((v) => (typeof v === 'object' ? v?.id : null))
        .filter(Boolean),
      selection_source: payload?.selection_source || 'ai_recommended',
      reference_viewpoint: (typeof primary === 'object' && (primary?.verified_viewpoint || primary?.view)) || 'UNKNOWN',
      manual_overrides: payload?.manual_overrides || [],
      allow_generated_views: Boolean(allowGeneratedViews),
      workflow_mode: 'multiview_explicit',
      engine: 'pixal3d-mv',
      single_view_only: false,
      force_multiview: true,
      approved_views: orderedViews,
    },
  };
}
