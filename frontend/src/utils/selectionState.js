/**
 * Shared AI Recommendation, User Selection & Manual Override state utilities (Milestone D).
 * Enforces strict separation between backend AI recommendations and manual user selections,
 * polling/reranking immunity, technical usability checks, and honest evidence rationales.
 */

export const VIEWPOINT_OPTIONS = [
  'FRONT',
  'THREE_QUARTER',
  'RIGHT_SIDE',
  'LEFT_SIDE',
  'BACK',
  'TOP',
  'BOTTOM',
  'ISOMETRIC',
  'DETAIL',
  'SIDE',
  'UNKNOWN'
];

const CANONICAL_SLOT_FROM_VP = {
  FRONT: 'FRONT_0',
  FRONT_VIEW: 'FRONT_0',
  RIGHT: 'RIGHT_90',
  RIGHT_SIDE: 'RIGHT_90',
  RIGHT_PROFILE: 'RIGHT_90',
  BACK: 'BACK_180',
  REAR: 'BACK_180',
  REAR_VIEW: 'BACK_180',
  LEFT: 'LEFT_270',
  LEFT_SIDE: 'LEFT_270',
  LEFT_PROFILE: 'LEFT_270',
  THREE_QUARTER: 'OBLIQUE_45',
  ISOMETRIC: 'OBLIQUE_45',
  TOP: 'TOP_ELEV',
  BOTTOM: 'BOTTOM_ELEV'
};

export function getReconstructionEligibility(candidate, { allowGeneratedViews = false } = {}) {
  const tech = isCandidateTechnicallyUsable(candidate);
  if (!tech.usable) {
    return {
      eligible: false,
      reason: tech.reason,
      flags: candidate?.reconstruction_eligibility_flags || ['technical_unusable']
    };
  }
  if (candidate?.is_generated) {
    const qGate = String(candidate.quality_gate_status || '').toUpperCase();
    if (qGate === 'REJECTED') {
      return {
        eligible: false,
        reason: candidate.quality_gate_reason || 'Synthetic view failed Zero123++ quality gate.',
        flags: candidate?.reconstruction_eligibility_flags || ['synthetic_quality_rejected']
      };
    }
    if (!allowGeneratedViews && !candidate?.synthetic_opt_in_confirmed && !candidate?.manual_override_confirmed) {
      return {
        eligible: false,
        reason: 'AI-generated Zero123++ view requires explicit user opt-in before 3D reconstruction.',
        flags: candidate?.reconstruction_eligibility_flags || ['synthetic_requires_opt_in']
      };
    }
  }
  if (candidate?.reconstruction_eligible === false && !candidate?.is_generated) {
    return {
      eligible: false,
      reason:
        candidate.reconstruction_eligibility_reason ||
        'Marked research-only: unsuitable for clean 3D reconstruction.',
      flags: candidate.reconstruction_eligibility_flags || ['reconstruction_ineligible']
    };
  }
  if (
    candidate?.target_evidence === 'TECHNICAL_DRAWING' ||
    candidate?.verified_viewpoint === 'TECHNICAL' ||
    candidate?.angle === 'Technical View' ||
    candidate?.is_product_photo === false
  ) {
    return {
      eligible: false,
      reason: 'Technical drawing, brochure graphic, or non-photographic asset.',
      flags: candidate?.reconstruction_eligibility_flags || ['non_photographic']
    };
  }
  return {
    eligible: true,
    reason: candidate?.reconstruction_eligibility_reason || null,
    flags: candidate?.reconstruction_eligibility_flags || []
  };
}

const WORKFLOW_SELECTION_SPECS = {
  img23d_scraped: {
    mode: 'img23d_scraped',
    label: 'Workflow D — Image → 3D (Pixal3D Single-View)',
    shortLabel: 'Single-View 3D (Pixal3D)',
    multiSelect: false,
    maxSelect: 1,
    engine: 'Pixal3D',
    engineNote: 'Consumes 1 primary reference image for Single-View Pixal3D reconstruction.'
  },
  img2img_scraped: {
    mode: 'img2img_scraped',
    label: 'Workflow B — Image → Image (Zero123++ View Synthesis)',
    shortLabel: 'Single Seed → Zero123++',
    multiSelect: false,
    maxSelect: 1,
    engine: 'Zero123++',
    engineNote: 'Consumes 1 primary seed reference image to synthesize 6 canonical viewpoints.'
  },
  multiview_explicit: {
    mode: 'multiview_explicit',
    label: 'Multi-View Pixal3D Reconstruction',
    shortLabel: 'Multi-View Set (Pixal3D-MV)',
    multiSelect: true,
    maxSelect: 6,
    engine: 'Multi-View Pixal3D',
    engineNote: 'Consumes an ordered multi-view reference set (up to 6 views; #1 acts as primary anchor).'
  },
  img23d_direct: {
    mode: 'img23d_direct',
    label: 'Workflow C — Direct Image → 3D (No Scraping)',
    shortLabel: 'Direct 3D (Pixal3D)',
    multiSelect: false,
    maxSelect: 1,
    engine: 'Pixal3D',
    engineNote: 'Uses direct uploaded seed image for Single-View Pixal3D.'
  },
  img2img_direct: {
    mode: 'img2img_direct',
    label: 'Workflow A — Direct View Synthesis (No Scraping)',
    shortLabel: 'Direct View Synthesis (Zero123++)',
    multiSelect: false,
    maxSelect: 1,
    engine: 'Zero123++',
    engineNote: 'Uses direct uploaded seed image for Zero123++ view synthesis.'
  }
};

export function getWorkflowSelectionSpec(workflowMode) {
  return WORKFLOW_SELECTION_SPECS[workflowMode] || WORKFLOW_SELECTION_SPECS.img23d_scraped;
}

/**
 * Evaluates whether a candidate is technically usable for downstream preparation/reconstruction.
 * Corrupted, unreadable, sub-80px, extreme-banner, failed-download, or unsplit composite images
 * MUST NOT bypass technical validation even via manual override.
 */
export function isCandidateTechnicallyUsable(candidate) {
  if (!candidate || typeof candidate !== 'object') {
    return { usable: false, reason: 'Candidate record is empty.' };
  }
  if (candidate.technical_usable === false) {
    return {
      usable: false,
      reason:
        candidate.technical_unusable_reason ||
        candidate.rejection_reason ||
        'Image failed backend technical usability validation.'
    };
  }
  if (candidate.prefilter_status === 'rejected' || candidate.prefilter_status === 'skipped_duplicate') {
    return {
      usable: false,
      reason: candidate.rejection_reason || 'Rejected by technical image quality pre-filter.'
    };
  }
  if (['download_failed', 'download_budget_skipped', 'invalid_url', 'prefilter_rejected'].includes(candidate.discovery_status)) {
    return {
      usable: false,
      reason: `Asset was not downloaded/validated (${candidate.discovery_status}).`
    };
  }
  const hasUrl = Boolean(candidate.local_path || candidate.path || candidate.url);
  if (!hasUrl) {
    return { usable: false, reason: 'No local cached file or accessible image URL exists.' };
  }
  const isUnsplitComposite =
    (Boolean(candidate.is_composite) ||
      candidate.candidate_type === 'COMPOSITE_IMAGE_UNSPLIT' ||
      String(candidate.rejection_reason || '').includes('COMPOSITE_IMAGE_UNSPLIT')) &&
    !candidate.manual_adjustment &&
    !candidate.derived_from_composite;
  if (isUnsplitComposite) {
    return {
      usable: false,
      reason: 'Unsplit multi-view composite image; cannot be used directly without cropping or splitting.'
    };
  }
  const dims = candidate.image_dimensions || {};
  const w = Number(dims.width || candidate.width || 0);
  const h = Number(dims.height || candidate.height || 0);
  if (w > 0 && h > 0) {
    if (w < 80 || h < 80) {
      return {
        usable: false,
        reason: `Image dimensions ${w}×${h} px are below the minimum 80×80 px requirement.`
      };
    }
    const aspect = Math.max(w, h) / Math.max(1, Math.min(w, h));
    if (aspect >= 6.0) {
      return {
        usable: false,
        reason: `Extreme aspect ratio (${w}×${h} px) is unsuitable as a 3D reference.`
      };
    }
  }
  return { usable: true, reason: null };
}

/**
 * Computes structured AI Recommendation state solely from verified usable candidates
 * and backend recommendation metadata.
 */
export function deriveAiRecommendation(resultsOrProduct, workflowMode = 'img23d_scraped') {
  const spec = getWorkflowSelectionSpec(workflowMode);
  const verifiedList = Array.isArray(resultsOrProduct?.verified_candidates)
    ? resultsOrProduct.verified_candidates
    : Array.isArray(resultsOrProduct?.verifiedImages)
    ? resultsOrProduct.verifiedImages
    : Array.isArray(resultsOrProduct?.scrapedImages)
    ? resultsOrProduct.scrapedImages.filter((i) => (i.validation_status || i.status) === 'VERIFIED')
    : [];

  const usableVerified = verifiedList.filter((c) => getReconstructionEligibility(c).eligible);

  // Q1 Guarantee: Never fall back to reconstruction-ineligible catalog tables, brochures, or collages
  const pool = usableVerified;
  const backendSummary = resultsOrProduct?.ai_recommendation_summary || resultsOrProduct?.aiRecommendation || null;
  const backendRecs = Array.isArray(resultsOrProduct?.recommendations) ? resultsOrProduct.recommendations : [];

  const explanationsById = { ...(backendSummary?.explanations_by_id || {}) };
  backendRecs.forEach((r) => {
    if (r?.id && r?.reason && !explanationsById[r.id]) {
      explanationsById[r.id] = r.reason;
    }
  });

  // Resolve primary ID cleanly from backend best_reference / summary / pool
  const bestRef = resultsOrProduct?.best_reference;
  let primaryId = null;
  if (bestRef?.id && pool.some((c) => c.id === bestRef.id)) {
    primaryId = bestRef.id;
  } else if (backendSummary?.primary_id && pool.some((c) => c.id === backendSummary.primary_id)) {
    primaryId = backendSummary.primary_id;
  } else if (pool.length > 0) {
    const flagged = pool.find((c) => c.is_best_reference || c.is_primary_recommendation || c.ai_recommended) || pool[0];
    primaryId = flagged?.id || null;
  }

  let recommendedIds = [];
  if (spec.multiSelect) {
    const candidateIds = (backendSummary?.multi_view_ids || backendSummary?.recommended_ids || [])
      .filter((id) => pool.some((c) => c.id === id));
    recommendedIds = [...candidateIds];
    if (primaryId && !recommendedIds.includes(primaryId)) {
      recommendedIds.unshift(primaryId);
    }
    for (const c of pool) {
      if (recommendedIds.length >= spec.maxSelect) break;
      if (!recommendedIds.includes(c.id)) {
        // Favor viewpoint diversity if available
        const existingVps = new Set(
          recommendedIds.map((rid) => pool.find((x) => x.id === rid)?.verified_viewpoint || 'UNKNOWN')
        );
        const vp = c.verified_viewpoint || 'UNKNOWN';
        if (!existingVps.has(vp) || vp === 'UNKNOWN' || recommendedIds.length < 2) {
          recommendedIds.push(c.id);
        }
      }
    }
    for (const c of pool) {
      if (recommendedIds.length >= spec.maxSelect) break;
      if (!recommendedIds.includes(c.id)) {
        recommendedIds.push(c.id);
      }
    }
  } else if (primaryId) {
    recommendedIds = [primaryId];
  }

  // Ensure every recommended ID has an honest, evidence-based explanation (never fake probabilities)
  for (const id of recommendedIds) {
    if (!explanationsById[id]) {
      const card = pool.find((c) => c.id === id);
      if (card) {
        const reasons = [];
        if (card.product_match === 'EXACT_ID_MATCH') reasons.push('exact model/SKU match');
        else if (card.product_match === 'TARGET_PRODUCT') reasons.push('verified target product metadata');
        const w = card.image_dimensions?.width;
        const h = card.image_dimensions?.height;
        if (w && h) reasons.push(`${w}×${h} px resolution`);
        reasons.push(`viewpoint=${card.verified_viewpoint || card.view || 'UNKNOWN'}`);
        if (card.visual_sim_to_seed !== null && card.visual_sim_to_seed !== undefined) {
          reasons.push(`DINOv2 sim=${Number(card.visual_sim_to_seed).toFixed(3)}`);
        }
        const prefix = id === primaryId ? 'Primary AI recommendation' : 'Supporting diverse-view recommendation';
        explanationsById[id] = `${prefix}: ${reasons.join(', ')}.${card.selection_reason ? ` (${card.selection_reason})` : ''}`;
      }
    }
  }

  return {
    primary_id: primaryId,
    recommended_ids: recommendedIds,
    mode: spec.multiSelect ? 'multi' : 'single',
    workflow_mode: workflowMode,
    verified_photo_count: pool.length,
    explanations_by_id: explanationsById,
    selection_factors: backendSummary?.selection_factors || [
      'Verified product identity & model/SKU match',
      'Photographic subject clarity & resolution',
      'Minimal occlusion / unobstructed framing',
      'Viewpoint coverage & duplicate avoidance',
      `Workflow fit (${spec.shortLabel})`
    ],
    summary_reason:
      (primaryId && explanationsById[primaryId]) ||
      backendSummary?.summary_reason ||
      'No verified photographic candidate available for automatic recommendation.'
  };
}

export function createEmptyUserSelection(defaultIds = []) {
  const cleanIds = Array.isArray(defaultIds) ? defaultIds.filter(Boolean) : [];
  return {
    is_manual_override: false,
    accepted_ai_recommendation: false,
    selected_ids: cleanIds,
    selection_source: cleanIds.length > 0 ? 'ai_recommended' : 'none',
    overrides_by_id: {},
    viewpoint_overrides: {},
    custom_uploads: []
  };
}

/**
 * Finds a candidate by ID across verified, uncertain, rejected, and custom uploaded pools
 * without mutating original bucket status.
 */
function findCandidateById(product, candidateId) {
  if (!product || !candidateId) return null;
  const pools = [
    product.customUploads || [],
    product.verifiedImages || product.scrapedImages || [],
    product.uncertainImages || [],
    product.rejectedImages || []
  ];
  for (const list of pools) {
    const found = (list || []).find((c) => c && (c.id === candidateId || c.url === candidateId));
    if (found) return found;
  }
  return null;
}

/**
 * Resolves the exact ordered list of selected references, applying user viewpoint overrides
 * and recording original validation status + manual override metadata cleanly.
 */
export function resolveSelectedReferences(product) {
  const aiRec = product?.aiRecommendation || deriveAiRecommendation(product, product?.workflowMode);
  const userSel = product?.userSelection;
  const spec = getWorkflowSelectionSpec(product?.workflowMode);

  let orderedIds = [];
  if (userSel && Array.isArray(userSel.selected_ids) && userSel.is_manual_override) {
    orderedIds = userSel.selected_ids;
  } else if (userSel && Array.isArray(userSel.selected_ids) && userSel.selected_ids.length > 0 && !userSel.is_manual_override) {
    orderedIds = userSel.selected_ids;
  } else if (aiRec.recommended_ids.length > 0) {
    orderedIds = aiRec.recommended_ids;
  } else if (product?.selected_reference?.id) {
    orderedIds = [product.selected_reference.id];
  }

  if (!spec.multiSelect && orderedIds.length > 1) {
    orderedIds = [orderedIds[0]];
  }

  const overridesById = userSel?.overrides_by_id || {};
  const viewpointOverrides = userSel?.viewpoint_overrides || {};

  const resolvedList = [];
  const seen = new Set();

  for (const cid of orderedIds) {
    if (!cid || seen.has(cid)) continue;
    const raw = findCandidateById(product, cid) ||
      (product?.selected_reference?.id === cid ? product.selected_reference : null);
    if (!raw) continue;
    seen.add(cid);

    const overrideMeta = overridesById[cid] || null;
    const correctedVp = viewpointOverrides[cid] || null;
    const origStatus = overrideMeta?.original_validation_status || raw.original_validation_status || raw.validation_status || raw.status || 'VERIFIED';
    const isFromNonVerified = origStatus === 'REJECTED' || origStatus === 'UNCERTAIN';
    const isManualRejectedOrUncertain = Boolean(isFromNonVerified && overrideMeta?.warning_acknowledged);

    // Block unconfirmed rejected/uncertain candidates from ever entering resolved selection
    if (isFromNonVerified && !isManualRejectedOrUncertain) {
      continue;
    }

    const origVp = raw.original_viewpoint || raw.verified_viewpoint || raw.view || 'UNKNOWN';
    const effectiveVp = correctedVp || raw.user_corrected_viewpoint || origVp;
    const effectiveVpKey = String(effectiveVp).toUpperCase().trim().replace(/[\s-]+/g, '_');
    const manuallyEditedVp = Boolean((correctedVp && correctedVp !== origVp) || (raw.user_corrected_viewpoint && raw.user_corrected_viewpoint !== origVp));
    const slot = CANONICAL_SLOT_FROM_VP[effectiveVpKey] || null;
    const recElig = getReconstructionEligibility(raw);

    resolvedList.push({
      ...raw,
      original_validation_status: origStatus,
      validation_status: raw.validation_status || raw.status || origStatus,
      original_viewpoint: origVp,
      user_corrected_viewpoint: manuallyEditedVp ? effectiveVp : (raw.user_corrected_viewpoint || null),
      view: effectiveVp,
      verified_viewpoint: effectiveVp,
      pose_source: manuallyEditedVp
        ? 'user_manual_correction'
        : (raw.pose_source || (effectiveVpKey === 'UNKNOWN' ? 'unverified' : 'metadata_or_vlm')),
      pose_certainty: manuallyEditedVp
        ? 'HIGH'
        : (raw.pose_certainty || (effectiveVpKey === 'UNKNOWN' ? 'NONE' : (effectiveVpKey === 'SIDE' ? 'LOW' : 'MEDIUM'))),
      canonical_slot: slot,
      is_generated: Boolean(raw.is_generated),
      reconstruction_eligible: recElig.eligible,
      reconstruction_eligibility_reason: recElig.reason,
      reconstruction_eligibility_flags: recElig.flags,
      angle: `${effectiveVp.replace(/_/g, ' ').replace(/\b\w/g, (ch) => ch.toUpperCase())} View`,
      manual_viewpoint_corrected: manuallyEditedVp,
      manual_override_confirmed: isManualRejectedOrUncertain,
      override_reason: overrideMeta?.override_reason || null,
      warning_acknowledged: Boolean(overrideMeta?.warning_acknowledged),
      acknowledged_at: overrideMeta?.acknowledged_at || null,
      selection_source: raw.is_custom_upload
        ? 'custom_upload'
        : isManualRejectedOrUncertain
        ? origStatus === 'REJECTED'
          ? 'manual_rejected_override'
          : 'manual_uncertain_override'
        : userSel?.is_manual_override
        ? 'manual_selection'
        : 'ai_recommended'
    });
  }

  // Compute human-readable overall selection source
  let selectionSource = 'none';
  if (resolvedList.length > 0) {
    const sources = new Set(resolvedList.map((r) => r.selection_source));
    if (!userSel?.is_manual_override && sources.size === 1 && sources.has('ai_recommended')) {
      selectionSource = userSel?.accepted_ai_recommendation ? 'manual_accepted_ai' : 'ai_recommended';
    } else if (sources.has('manual_rejected_override')) {
      selectionSource = 'manual_rejected_override';
    } else if (sources.has('manual_uncertain_override')) {
      selectionSource = 'manual_uncertain_override';
    } else if (sources.has('custom_upload') && sources.size === 1) {
      selectionSource = 'custom_upload';
    } else {
      selectionSource = 'manual_selection';
    }
  }

  const SELECTION_SOURCE_LABELS = {
    ai_recommended: 'AI Recommended',
    manual_accepted_ai: 'User Accepted AI Recommendation',
    manual_selection: 'User Selected (Manual Override)',
    manual_uncertain_override: 'Manual Override (From Uncertain Review)',
    manual_rejected_override: 'Manual Override (From Rejected Archive)',
    custom_upload: 'Custom User Upload',
    none: 'No Reference Selected'
  };

  return {
    selectedList: resolvedList,
    primaryReference: resolvedList[0] || null,
    selectedIds: resolvedList.map((r) => r.id),
    isManualOverride: Boolean(userSel?.is_manual_override),
    selectionSource,
    selectionSourceLabel: SELECTION_SOURCE_LABELS[selectionSource] || 'User Selected'
  };
}

/**
 * Reconciles AI Recommendation & User Selection when backend polling or research completes.
 * Guarantee: Manual user selections NEVER get overwritten by background polling or reranking.
 */
export function reconcileSelectionOnResearchUpdate(existingProd, nextFields) {
  const mergedPreviewProd = {
    ...existingProd,
    ...nextFields,
    customUploads: existingProd?.customUploads || []
  };
  const nextAiRec = deriveAiRecommendation(mergedPreviewProd, mergedPreviewProd.workflowMode);
  const prevUserSel = existingProd?.userSelection;

  let nextUserSel;
  if (prevUserSel?.is_manual_override) {
    // Strictly preserve user's manual selections, order, viewpoint edits, and overrides
    nextUserSel = {
      ...prevUserSel,
      custom_uploads: prevUserSel.custom_uploads || existingProd?.customUploads || []
    };
  } else {
    nextUserSel = createEmptyUserSelection(nextAiRec.recommended_ids);
    nextUserSel.custom_uploads = existingProd?.customUploads || [];
  }

  const tempProd = {
    ...mergedPreviewProd,
    aiRecommendation: nextAiRec,
    userSelection: nextUserSel
  };
  const resolved = resolveSelectedReferences(tempProd);

  return {
    aiRecommendation: nextAiRec,
    userSelection: nextUserSel,
    selected_reference: resolved.primaryReference,
    selected_references: resolved.selectedList,
    approved_views: resolved.selectedList,
    selection_source: resolved.selectionSource,
    is_manual_selection: nextUserSel.is_manual_override
  };
}

export function hasDownstreamOutputs(product) {
  if (!product) return false;
  return Boolean(
    product.modelUrl ||
      product.model_3d ||
      product.directModelUrl ||
      (Array.isArray(product.generatedViews) && product.generatedViews.length > 0) ||
      product.selected_reference?.prepared_path ||
      product.selected_reference?.mask_url ||
      product.validationResult ||
      (Array.isArray(product.renderedViews) && product.renderedViews.length > 0)
  );
}
