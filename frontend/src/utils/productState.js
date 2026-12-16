/**
 * Pure Product State Templates, Stage Gating, and Initial Storage Hydration Helpers.
 * Extracted from ProductContext.jsx so both React state management and automated Node tests
 * share a single authoritative implementation.
 */

import { resolveAssetUrl } from './urlUtils.js';
import { POLLING_ACTIVE_STATUSES } from './automatedRunner.js';
import { createEmptyUserSelection } from './selectionState.js';

export const PRODUCT_STORAGE_KEYS = {
  PRODUCTS: 'yatzar_products_v3',
  ACTIVE_ID: 'yatzar_active_product_id_v3',
  STAGE: 'yatzar_current_stage_v3',
  DELETED_IDS: 'yatzar_deleted_product_ids_v1',
};

export function createCleanProduct(customId = null) {
  const id = customId || `PROD-${Date.now().toString().slice(-4)}`;
  return {
    id,
    name: '',
    slug: '',
    brand: '',
    modelNumber: '',
    articleNumber: '',
    partNumber: '',
    status: 'IN_PROGRESS',
    category: 'General',
    prompt: '',
    description: '',
    color: '',
    finish: '',
    width: '',
    height: '',
    depth: '',
    currentStage: 0,
    executionTime: '',
    imagesCount: 0,
    confidenceScore: 0.0,
    thumbnail: '',
    imageFile: null,
    sourceUrls: [],
    scrapedImages: [],
    verifiedImages: [],
    rejectedImages: [],
    uncertainImages: [],
    duplicateImages: [],
    rawDiscoveries: [],
    candidateCounts: null,
    queryLog: [],
    plannedQueries: [],
    sources: [],
    recommendations: [],
    validationStatusInfo: null,
    fallbackAttempted: false,
    failureMode: null,
    failureExplanation: null,
    evidenceMatrix: null,
    curationTelemetry: null,
    aiRecommendation: null,
    userSelection: createEmptyUserSelection([]),
    customUploads: [],
    selected_references: [],
    approved_views: [],
    selection_source: 'none',
    best_reference: null,
    selected_reference: null,
    relatedUrls: [],
    triage: null,
    modelUrl: null,
    modelPath: null,
    rawModelUrl: null,
    reconstructionArtifacts: [],
    reconstructionJobId: null,
    meshStats: null,
    directModelUrl: null,
    directMeshStats: null,
    reconstructionDuration: null,
    workflowMode: 'img23d_scraped',
    pipelineMode: 'single',
    generatedViews: [],
    wf2GeneratedViews: [],
    wf2Completed: false,
    seed: 42,
    zero123_profile_id: 'balanced_baseline_v1',
    pixal3d_profile_id: 'baseline_1536',
    allow_generated_views: false,
    is_test_product: false,
    is_isolated_test: false,
  };
}

export function createIsolatedTestProduct() {
  const testId = `TEST-ISOLATED-${Date.now().toString().slice(-4)}`;
  const testImg = resolveAssetUrl('/cache/test_assets/test_single_view.jpg');
  return {
    ...createCleanProduct(testId),
    name: '[TEST] Isolated Pipeline Validation Asset',
    brand: 'PipelineTestLab',
    modelNumber: 'TEST-VAL-01',
    category: 'Industrial Calibration',
    prompt: 'Precision industrial calibration sample for complete pipeline verification',
    is_test_product: true,
    is_isolated_test: true,
    status: 'IN_PROGRESS',
    currentStage: 0,
    seed_image: testImg,
    thumbnail: testImg,
    imageFile: null,
  };
}

export function computeStageStates(activeProduct, activeResearchJob, activeReconstructionJob, isGeneratingViews = false) {
  if (!activeProduct) {
    return {
      0: { status: 'READY', canAccess: true, reason: 'Provide product input' },
      1: { status: 'LOCKED', canAccess: false, reason: 'Requires product details' },
      2: { status: 'LOCKED', canAccess: false, reason: 'Requires candidate images' },
      3: { status: 'LOCKED', canAccess: false, reason: 'Requires approved reference' },
      4: { status: 'LOCKED', canAccess: false, reason: 'Requires generated 3D model' },
      5: { status: 'LOCKED', canAccess: false, reason: 'Requires approved 3D model' },
      6: { status: 'READY', canAccess: true, reason: 'Sequential comparison dashboard' },
    };
  }

  const isScraped = activeProduct.workflowMode !== 'img2img_direct' && activeProduct.workflowMode !== 'img23d_direct';
  const hasInput = Boolean(activeProduct.name || activeProduct.modelNumber || activeProduct.prompt || activeProduct.thumbnail || activeProduct.seed_image);
  const hasInputImage = Boolean(activeProduct.thumbnail || activeProduct.seed_image || activeProduct.imageFile);

  const stage0 = {
    status: hasInput ? 'COMPLETED' : 'READY',
    canAccess: true,
    reason: hasInput ? 'Product identity specified' : 'Provide product details',
  };

  const resStatus = String(activeResearchJob?.status || '').toUpperCase();
  const isResearchRunning = POLLING_ACTIVE_STATUSES.has(resStatus);
  const isResearchFailed = resStatus === 'FAILED' || resStatus === 'INTERRUPTED' || resStatus === 'DISCONNECTED';
  const hasScraped = (activeProduct.scrapedImages || []).length > 0;
  let stage1;
  if (isResearchRunning) {
    stage1 = { status: 'RUNNING', canAccess: true, reason: resStatus === 'CANCELLING' ? 'Stopping research worker...' : 'Autonomous research in progress' };
  } else if (hasScraped) {
    stage1 = { status: 'COMPLETED', canAccess: true, reason: `${activeProduct.scrapedImages.length} candidates retrieved` };
  } else if (isResearchFailed) {
    stage1 = { status: 'FAILED', canAccess: true, reason: 'Research failed - retry required' };
  } else if (!isScraped) {
    stage1 = {
      status: 'BYPASSED',
      canAccess: true,
      reason: 'Direct workflow (Click to view or launch research)',
    };
  } else {
    stage1 = {
      status: 'READY',
      canAccess: true,
      reason: hasInput ? 'Ready to launch autonomous research' : 'Web Discovery',
    };
  }

  let stage2CanAccess = false;
  let stage2Status = 'LOCKED';
  let stage2Reason = '';
  const hasApproved = Boolean(activeProduct.selected_reference || activeProduct.best_reference);
  if (isGeneratingViews) {
    stage2CanAccess = true;
    stage2Status = 'RUNNING';
    stage2Reason = 'Synthesizing novel views via Zero123++...';
  } else if (hasScraped || hasInputImage || hasApproved || activeProduct.thumbnail) {
    stage2CanAccess = true;
    stage2Status = hasApproved ? 'COMPLETED' : 'READY';
    stage2Reason = hasApproved ? 'Reference approved' : (hasScraped ? `${activeProduct.scrapedImages.length} references ready for selection` : 'Reference image available');
  } else if (isResearchRunning) {
    stage2CanAccess = true;
    stage2Status = 'RUNNING';
    stage2Reason = 'Researching reference candidates...';
  } else {
    stage2CanAccess = hasInput;
    stage2Status = hasInput ? 'READY' : 'LOCKED';
    stage2Reason = hasInput ? 'Ready to select image' : 'Locked: Provide product details or image in Stage 0 first';
  }
  const stage2 = { status: stage2Status, canAccess: stage2CanAccess, reason: stage2Reason };

  const hasApprovedRef = Boolean(
    activeProduct.model_reference_url ||
    activeProduct.selected_reference?.url ||
    activeProduct.best_reference?.url ||
    hasInputImage ||
    hasScraped
  );
  const recStatus = String(activeReconstructionJob?.status || '').toUpperCase();
  const isReconRunning = POLLING_ACTIVE_STATUSES.has(recStatus);
  const isReconFailed = ['FAILED', 'INTERRUPTED', 'DISCONNECTED'].includes(recStatus);
  const hasModel = Boolean(
    activeProduct.modelUrl ||
    activeProduct.model_3d ||
    activeProduct.directModelUrl ||
    activeProduct.automatedResults?.wf4?.modelUrl ||
    activeProduct.automatedResults?.wf3?.modelUrl
  );

  let stage3;
  if (isReconRunning) {
    stage3 = { status: 'RUNNING', canAccess: true, reason: recStatus === 'CANCELLING' ? 'Cancelling GPU worker...' : 'Pixal3D neural reconstruction running' };
  } else if (isReconFailed) {
    stage3 = { status: 'FAILED', canAccess: true, reason: 'Reconstruction failed' };
  } else if (hasModel) {
    stage3 = { status: 'COMPLETED', canAccess: true, reason: '3D model generated' };
  } else if (hasApprovedRef) {
    stage3 = { status: 'READY', canAccess: true, reason: 'Ready for 3D reconstruction' };
  } else {
    stage3 = {
      status: 'LOCKED',
      canAccess: false,
      reason: 'Provide reference image in Stage 0 or Stage 2 first',
    };
  }

  let stage4;
  if (hasModel) {
    const isApproved = activeProduct.status === 'APPROVED' || activeProduct.validationResult?.valid;
    stage4 = {
      status: isApproved ? 'COMPLETED' : 'READY',
      canAccess: true,
      reason: isApproved ? '3D mesh verified & approved' : 'Inspect & approve 3D mesh',
    };
  } else {
    stage4 = {
      status: 'LOCKED',
      canAccess: false,
      reason: isReconRunning ? 'Locked: 3D generation currently running' : 'Locked: Execute 3D Reconstruction (Stage 3) first',
    };
  }

  const stage5 = hasModel
    ? { status: 'COMPLETED', canAccess: true, reason: 'Spec sheet available' }
    : { status: 'LOCKED', canAccess: false, reason: 'Locked: Requires completed 3D model' };

  const stage6 = {
    status: 'READY',
    canAccess: true,
    reason: 'Sequential workflow comparison',
  };

  return {
    0: stage0,
    1: stage1,
    2: stage2,
    3: stage3,
    4: stage4,
    5: stage5,
    6: stage6,
  };
}

export const defaultAutomatedRunState = {
  isRunning: false,
  currentStep: 0,
  totalDurationSec: 0,
  startedAt: null,
  activeProductId: null,
  backendUnreachable: false,
  backendError: null,
  workflows: {
    wf1: {
      id: 'img2img_direct',
      name: 'Image → Image (No Scraping)',
      badge: 'DIFFUSION ONLY',
      desc: 'Generates 6 orbital viewpoints directly from single seed image via Zero123++.',
      status: 'IDLE',
      progress: 0,
      durationSec: 0,
      views: [],
      error_code: null,
      error: null,
    },
    wf2: {
      id: 'img2img_scraped',
      name: 'Image → Image (With Scraping)',
      badge: 'RESEARCH + ZERO123++',
      desc: 'Researches authentic product photos, selects an eligible verified anchor, and synthesizes 6 canonical views via Zero123++.',
      status: 'IDLE',
      progress: 0,
      durationSec: 0,
      researchDurationSec: 0,
      synthesisDurationSec: 0,
      scrapedImages: [],
      views: [],
      authenticCount: 0,
      candidateCount: 0,
      anchorCandidate: null,
      pauseReason: null,
      qualitySummary: null,
      error_code: null,
      error: null,
    },
    wf3: {
      id: 'img23d_direct',
      name: 'Image → 3D (No Scraping)',
      badge: 'SINGLE-VIEW 3D',
      desc: 'Direct single-image Pixal3D reconstruction bypassing web scraping.',
      status: 'IDLE',
      progress: 0,
      durationSec: 0,
      modelUrl: null,
      meshStats: null,
      error_code: null,
      error: null,
    },
    wf4: {
      id: 'img23d_scraped',
      name: 'Image → 3D (With Scraping)',
      badge: 'MULTI-VIEW PRODUCTION',
      desc: 'Multi-view real reference alignment and Pixal3D sequential worker reconstruction.',
      status: 'IDLE',
      progress: 0,
      durationSec: 0,
      modelUrl: null,
      meshStats: null,
      telemetry: null,
      qaWarnings: [],
      error_code: null,
      error: null,
    },
    wf5: {
      id: 'sv3d_to_mv3d',
      name: '3D → Snapshots → Multi-View 3D',
      badge: '3D RE-PROJECTION (NO SCRAPING)',
      desc: 'Auto-renders 4 canonical views (Front, Right, Back, Left) from Single-View 3D GLB and reconstructs Multi-View Pixal3D.',
      status: 'IDLE',
      progress: 0,
      durationSec: 0,
      baseModelUrl: null,
      snapshotViews: [],
      modelUrl: null,
      meshStats: null,
      telemetry: null,
      qaWarnings: [],
      passedReferences: [],
      job: null,
      error_code: null,
      error: null,
    },
  },
};
