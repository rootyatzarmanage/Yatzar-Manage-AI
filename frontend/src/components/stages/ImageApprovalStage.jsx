import React, { useState } from 'react';
import { useProducts } from '../../context/productContextCore';
import {
  validateMultiViewSet,
  ZERO123_UI_PROFILES,
  ZERO123_DEFAULT_PROFILE,
  ZERO123_DEFAULT_SEED,
} from '../../utils/workflowPayloads';
import { getReconstructionEligibility } from '../../utils/selectionState';
import { prepareReferenceImage, cropReferenceImage } from '../../services/api';
import { resolveAssetUrl } from '../../utils/urlUtils';
import ManualCropModal from './ManualCropModal';
import ExecutionTimerBadge from '../common/ExecutionTimerBadge';
import ResearchResultsModal from '../research/ResearchResultsModal';
import CleanupComparisonModal from '../common/CleanupComparisonModal';
import {
  CheckCircle,
  Sparkles,
  ArrowLeft,
  ArrowRight,
  ShieldCheck,
  Box,
  Check,
  Image as ImageIcon,
  Cpu,
  XCircle,
  ChevronDown,
  ChevronUp,
  AlertTriangle,
  Ban,
  Crop,
  RotateCcw,
  Wand2,
  Loader2,
  Lock,
  Search,
  SlidersHorizontal,
  Scissors,
} from 'lucide-react';

export default function ImageApprovalStage() {
  const { 
    activeProduct, 
    activeResearchJob,
    updateActiveProduct, 
    setCurrentStage,
    workflowMode,
    setWorkflowMode,
    isGeneratingViews,
    synthesizeProductViews,
    addNotification
  } = useProducts();

  const candidatePool = React.useMemo(() => {
    const scraped = activeProduct?.scrapedImages || [];
    const selRefs = activeProduct?.selected_references;
    const selRef = activeProduct?.selected_reference;
    const thumb = activeProduct?.thumbnail;
    const pName = activeProduct?.name;

    const baseList = [...scraped].filter(
      (img) => (img.status !== 'REJECTED' && img.status !== 'MANUALLY_REJECTED') || img.manual_override_confirmed
    );
    const list = [...baseList];

    const extraOverrides = [
      ...(Array.isArray(selRefs) ? selRefs : []),
      ...(selRef ? [selRef] : []),
    ];
    for (const extra of extraOverrides) {
      if (extra && (extra.manual_override_confirmed || extra.is_custom_upload) && extra.url) {
        if (!list.some((item) => item.id === extra.id || item.url === extra.url)) {
          list.unshift(extra);
        }
      }
    }

    if (thumb && !list.some((img) => img.url === thumb)) {
      list.unshift({
        id: 'seed-input-0',
        url: thumb,
        title: pName ? `${pName} (Seed Image)` : 'Seed Product Image',
        source: 'User Upload / Seed Input',
        angle: 'Front / Canonical',
        status: 'VERIFIED',
        is_seed: true,
      });
    }

    return list;
  }, [activeProduct]);

  // Separate Authentic Real Photos from AI-Synthesized Novel Views
  const realPhotoCandidates = React.useMemo(() => {
    return candidatePool.filter(img => !img.is_generated);
  }, [candidatePool]);

  const generatedViewCandidates = React.useMemo(() => {
    const fromPool = candidatePool.filter(img => img.is_generated);
    if (fromPool.length > 0) return fromPool;
    return activeProduct?.generatedViews || [];
  }, [candidatePool, activeProduct?.generatedViews]);

  const mvReadiness = React.useMemo(() => {
    if (workflowMode !== 'multiview_explicit') return null;
    const activeSet = Array.isArray(activeProduct?.selected_references) && activeProduct.selected_references.length > 0
      ? activeProduct.selected_references
      : (activeProduct?.selected_reference ? [activeProduct.selected_reference] : []);
    return validateMultiViewSet(activeSet, { allowGeneratedViews: false });
  }, [workflowMode, activeProduct?.selected_references, activeProduct?.selected_reference]);

  const selectedEligibility = React.useMemo(() => {
    const ref = activeProduct?.selected_reference || null;
    return ref
      ? getReconstructionEligibility(ref, {
          allowGeneratedViews: Boolean(ref.synthetic_opt_in_confirmed),
        })
      : null;
  }, [activeProduct?.selected_reference]);

  const initialSelection = React.useMemo(() => {
    const selRef = activeProduct?.selected_reference;
    const bestRef = activeProduct?.best_reference;
    if (selRef) {
      const match = candidatePool.find(
        (c) => c.url === selRef.url || c.id === selRef.id
      );
      if (match) return match;
    }
    if (bestRef) {
      const match = candidatePool.find(
        (c) => c.url === bestRef.url || c.id === bestRef.id
      );
      if (match) return match;
    }
    const verified = candidatePool.find((c) => c.status === 'VERIFIED' || c.is_selected_reference);
    if (verified) return verified;
    return candidatePool[0] || null;
  }, [activeProduct?.selected_reference, activeProduct?.best_reference, candidatePool]);

  const [selectedCandidate, setSelectedCandidate] = useState(initialSelection);
  const [showRejectedAudit, setShowRejectedAudit] = useState(false);

  // CR3-021 / CR3-022: Zero123++ seed/profile controls & synthetic view opt-in
  const [zero123Seed, setZero123Seed] = useState(
    activeProduct?.seed !== undefined && activeProduct?.seed !== null ? activeProduct.seed : ZERO123_DEFAULT_SEED
  );
  const [zero123ProfileId, setZero123ProfileId] = useState(
    activeProduct?.zero123_profile_id || ZERO123_DEFAULT_PROFILE
  );
  const [showSynthesisOptions, setShowSynthesisOptions] = useState(false);
  const [syntheticOptInConfirmed, setSyntheticOptInConfirmed] = useState(false);
  const [stageError, setStageError] = useState(null);
  const [synthJob, setSynthJob] = useState(null);
  const [showResearchModal, setShowResearchModal] = useState(false);
  const [showCleanupModal, setShowCleanupModal] = useState(false);
  const [multiGenIdsByProduct, setMultiGenIdsByProduct] = useState({});

  const prodKey = activeProduct?.id || '__default__';
  const storedGenIds = React.useMemo(() => {
    const sel = activeProduct?.selected_references || [];
    return sel.filter((item) => item?.is_generated && item?.id).map((item) => item.id);
  }, [activeProduct?.selected_references]);
  const selectedGenMvIds = multiGenIdsByProduct[prodKey] ?? storedGenIds;

  const toggleGeneratedMultiView = (viewObj) => {
    if (!viewObj?.id || String(viewObj.quality_gate_status || '').toUpperCase() === 'REJECTED') return;
    setMultiGenIdsByProduct((prev) => {
      const current = prev[prodKey] ?? storedGenIds;
      const exists = current.includes(viewObj.id);
      let next;
      if (exists) {
        next = current.filter((id) => id !== viewObj.id);
      } else if (current.length >= 4) {
        next = [...current.slice(1), viewObj.id];
      } else {
        next = [...current, viewObj.id];
      }
      return { ...prev, [prodKey]: next };
    });
  };

  const handleAutoPickGeneratedMv = () => {
    const usable = generatedViewCandidates.filter(
      (v) => v?.id && String(v.quality_gate_status || '').toUpperCase() !== 'REJECTED'
    );
    const preferredOrder = [0, 1, 2, 4, 3, 5];
    const picked = [];
    for (const idx of preferredOrder) {
      if (usable[idx] && picked.length < 4) picked.push(usable[idx].id);
    }
    for (const v of usable) {
      if (!picked.includes(v.id) && picked.length < 4) picked.push(v.id);
    }
    setMultiGenIdsByProduct((prev) => ({ ...prev, [prodKey]: picked }));
  };

  const selectedGenMvViews = React.useMemo(() => {
    const byId = new Map(generatedViewCandidates.map((v) => [v.id, v]));
    return selectedGenMvIds
      .map((id) => byId.get(id))
      .filter(Boolean)
      .map((v) => ({ ...v, synthetic_opt_in_confirmed: true }));
  }, [generatedViewCandidates, selectedGenMvIds]);

  const generatedMvReadiness = React.useMemo(() => {
    if (selectedGenMvViews.length === 0) return null;
    return validateMultiViewSet(selectedGenMvViews, { allowGeneratedViews: true });
  }, [selectedGenMvViews]);

  const handleProceedGeneratedMultiView3D = () => {
    if (!generatedMvReadiness?.ready || selectedGenMvViews.length < 2) {
      const msg = generatedMvReadiness?.summary_message || 'Select at least 2 non-rejected generated viewpoints for Multi-View 3D.';
      setStageError(msg);
      addNotification(msg, 'error');
      return;
    }
    const ordered = generatedMvReadiness.ordered_views.map((v) => ({
      ...v,
      synthetic_opt_in_confirmed: true,
    }));
    const primary = ordered[0];
    setWorkflowMode('multiview_explicit');
    updateActiveProduct({
      currentStage: 3,
      workflowMode: 'multiview_explicit',
      selected_reference: primary,
      selected_references: ordered,
      approved_views: ordered,
      best_reference: primary,
      allow_generated_views: true,
      is_manual_selection: true,
      modelUrl: null,
      model_3d: null,
      modelPath: null,
      model_reference_url: null,
      meshStats: null,
      reconstructionDuration: null,
      reconstruction_duration_sec: null,
      validationResult: null,
      renderedViews: null,
      renderedDimensions: null,
      referenceSheetGeneratedAt: null,
    });
    setCurrentStage(3);
  };

  // Manual crop and automated preparation state
  const [showCropModal, setShowCropModal] = useState(false);
  const [isCropping, setIsCropping] = useState(false);
  const [isPreparing, setIsPreparing] = useState(false);

  const handleApplyCrop = async (cropBox) => {
    if (!selectedCandidate) return;
    setIsCropping(true);
    setStageError(null);
    try {
      const data = await cropReferenceImage({
        image_path: selectedCandidate.path || selectedCandidate.local_path || selectedCandidate.url,
        image_url: selectedCandidate.url,
        crop_box: cropBox,
        view: selectedCandidate.view || selectedCandidate.angle || 'UNKNOWN',
        view_confidence: selectedCandidate.view_confidence || 0.0,
        candidate_id: selectedCandidate.id,
      });
      if (data.success) {
        const updatedCandidate = {
          ...selectedCandidate,
          original_url: selectedCandidate.original_url || selectedCandidate.url,
          original_path: selectedCandidate.original_path || selectedCandidate.local_path || selectedCandidate.path,
          url: data.prepared_url,
          prepared_path: data.prepared_path,
          local_path: data.prepared_path,
          path: data.prepared_path,
          manual_adjustment: true,
          manual_adjustment_type: 'CROP',
          crop_box: cropBox,
          reconstruction_eligible: data.reconstruction_eligible !== undefined ? data.reconstruction_eligible : true,
          reconstruction_eligibility_reason: data.reconstruction_eligibility_reason || null,
          reconstruction_eligibility_flags: data.reconstruction_eligibility_flags || [],
        };
        setSelectedCandidate(updatedCandidate);
        updateActiveProduct({
          selected_reference: updatedCandidate,
          is_manual_selection: true,
          modelUrl: null,
          model_3d: null,
        });
        setShowCropModal(false);
      }
    } catch (err) {
      console.error('Manual crop failed:', err);
      const msg = err.message || 'Manual crop failed.';
      setStageError(msg);
      addNotification(msg, 'error');
    } finally {
      setIsCropping(false);
    }
  };

  const handleResetToOriginal = () => {
    if (!selectedCandidate?.original_url) return;
    const reverted = {
      ...selectedCandidate,
      url: selectedCandidate.original_url,
      local_path: selectedCandidate.original_path,
      path: selectedCandidate.original_path,
      prepared_path: null,
      manual_adjustment: false,
      manual_adjustment_type: null,
      crop_box: null,
    };
    setSelectedCandidate(reverted);
    updateActiveProduct({
      selected_reference: reverted,
      is_manual_selection: true,
    });
  };

  const handleAutomatedPrepare = async () => {
    if (!selectedCandidate) return;
    setIsPreparing(true);
    setStageError(null);
    try {
      const data = await prepareReferenceImage({
        image_path: selectedCandidate.path || selectedCandidate.local_path || selectedCandidate.url,
        image_url: selectedCandidate.url,
        view: selectedCandidate.view || selectedCandidate.angle || 'UNKNOWN',
        view_confidence: selectedCandidate.view_confidence || 0.0,
        candidate_id: selectedCandidate.id,
      });
      if (data.success) {
        const updatedCandidate = {
          ...selectedCandidate,
          original_url: selectedCandidate.original_url || selectedCandidate.url,
          original_path: selectedCandidate.original_path || selectedCandidate.local_path || selectedCandidate.path,
          url: data.prepared_url,
          prepared_path: data.prepared_path,
          local_path: data.prepared_path,
          path: data.prepared_path,
          prepared_rgba_url: data.prepared_rgba_url,
          mask_url: data.mask_url,
          segmentation_status: data.segmentation_status,
          mask_quality: data.mask_quality,
        };
        setSelectedCandidate(updatedCandidate);
        updateActiveProduct({
          selected_reference: updatedCandidate,
          is_manual_selection: true,
        });
        addNotification('Foreground isolation & RGBA preparation completed.', 'success');
      }
    } catch (err) {
      console.error('Automated preparation failed:', err);
      const msg = err.message || 'Automated background removal failed.';
      setStageError(msg);
      addNotification(msg, 'error');
    } finally {
      setIsPreparing(false);
    }
  };

  const [lastSyncedPid, setLastSyncedPid] = useState(activeProduct?.id || '');
  if ((activeProduct?.id || '') !== lastSyncedPid) {
    setLastSyncedPid(activeProduct?.id || '');
    setSelectedCandidate(initialSelection);
    setSyntheticOptInConfirmed(Boolean(initialSelection?.synthetic_opt_in_confirmed));
    setStageError(null);
  }

  const handleSelectCandidate = (candidate) => {
    if (!candidate) return;
    if ((candidate.status === 'REJECTED' || candidate.status === 'MANUALLY_REJECTED') && !candidate.manual_override_confirmed) {
      return;
    }
    
    setSelectedCandidate(candidate);
    setSyntheticOptInConfirmed(Boolean(candidate?.synthetic_opt_in_confirmed));
    setStageError(null);
    
    const prevRefUrl = activeProduct?.model_reference_url || activeProduct?.selected_reference?.url;
    const newUrl = candidate?.url;
    const isDifferent = prevRefUrl !== newUrl;

    updateActiveProduct({
      selected_reference: candidate,
      best_reference: candidate,
      is_manual_selection: true,
      ...(isDifferent ? {
        modelUrl: null,
        model_3d: null,
        modelPath: null,
        model_reference_url: null,
        meshStats: null,
        reconstructionDuration: null,
        reconstruction_duration_sec: null,
        validationResult: null,
        renderedViews: null,
        renderedDimensions: null,
        referenceSheetGeneratedAt: null
      } : {})
    });
  };

  const handleRejectCandidate = (candidateToReject, e) => {
    if (e) e.stopPropagation();
    if (!candidateToReject) return;

    const rejectedItem = {
      ...candidateToReject,
      status: 'MANUALLY_REJECTED',
      rejection_reason: 'manual rejection',
      rejected_by: 'user',
      rejected_at: new Date().toISOString()
    };

    const remainingCurated = (activeProduct?.scrapedImages || []).filter(
      img => img.id !== candidateToReject.id && img.url !== candidateToReject.url
    );
    const updatedRejected = [...(activeProduct?.rejectedImages || []), rejectedItem];

    let nextSelection = selectedCandidate;
    if (selectedCandidate?.id === candidateToReject.id || selectedCandidate?.url === candidateToReject.url) {
      nextSelection = remainingCurated.find(c => c.status === 'VERIFIED') || remainingCurated[0] || null;
      setSelectedCandidate(nextSelection);
    }

    updateActiveProduct({
      scrapedImages: remainingCurated,
      rejectedImages: updatedRejected,
      imagesCount: remainingCurated.length,
      selected_reference: nextSelection,
      is_manual_selection: true
    });
  };

  // Trigger Zero123++ Viewpoint Synthesis with CR2 Seed & Profile
  const handleTriggerSynthesis = async () => {
    setStageError(null);
    const targetRef = selectedCandidate?.url || activeProduct?.selected_reference?.url || activeProduct?.thumbnail;
    if (!targetRef) {
      const msg = 'Please select or upload a reference image first.';
      setStageError(msg);
      addNotification(msg, 'error');
      return;
    }
    const parsedSeed = parseInt(zero123Seed, 10);
    const cleanSeed = Number.isInteger(parsedSeed) && parsedSeed >= 0 ? parsedSeed : ZERO123_DEFAULT_SEED;
    await synthesizeProductViews(activeProduct.id, targetRef, activeProduct.prompt, {
      selected_reference: selectedCandidate,
      seed: cleanSeed,
      profile_id: zero123ProfileId || ZERO123_DEFAULT_PROFILE,
      onJobSubmitted: (jobObj) => setSynthJob(jobObj),
      onProgress: (jobObj) => setSynthJob(jobObj),
    });
  };

  const handleProceedTo3D = () => {
    if (!selectedCandidate) return;
    setStageError(null);
    if ((selectedCandidate.status === 'REJECTED' || selectedCandidate.status === 'MANUALLY_REJECTED') && !selectedCandidate.manual_override_confirmed) return;

    if (selectedCandidate.is_generated && selectedCandidate.quality_gate_status === 'REJECTED') {
      const msg = selectedCandidate.quality_gate_reason || 'This generated view failed the Zero123++ quality gate and cannot be used for 3D reconstruction.';
      setStageError(msg);
      addNotification(msg, 'error');
      return;
    }

    if (selectedCandidate.is_generated && !syntheticOptInConfirmed && !selectedCandidate.synthetic_opt_in_confirmed) {
      const msg = 'Synthesized views require explicit opt-in confirmation below before dispatching to 3D reconstruction.';
      setStageError(msg);
      addNotification(msg, 'error');
      return;
    }

    if (selectedCandidate.is_composite && !selectedCandidate.manual_adjustment && !selectedCandidate.derived_from_composite) {
      setStageError('Composite multi-view image detected: crop to isolate a single viewpoint before 3D reconstruction.');
      setShowCropModal(true);
      return;
    }

    const enrichedCandidate = selectedCandidate.is_generated
      ? { ...selectedCandidate, synthetic_opt_in_confirmed: true }
      : selectedCandidate;

    const prevRefUrl = activeProduct?.model_reference_url || activeProduct?.selected_reference?.url;
    const newUrl = enrichedCandidate.url;
    const isDifferent = prevRefUrl !== newUrl;

    const existingMulti = Array.isArray(activeProduct?.selected_references) && activeProduct.selected_references.length > 0
      ? activeProduct.selected_references.map((item) => (item.id === enrichedCandidate.id ? enrichedCandidate : item))
      : [enrichedCandidate];

    updateActiveProduct({
      currentStage: 3,
      selected_reference: enrichedCandidate,
      selected_references: existingMulti,
      approved_views: existingMulti,
      best_reference: enrichedCandidate,
      allow_generated_views: Boolean(enrichedCandidate.is_generated || activeProduct?.allow_generated_views),
      is_manual_selection: Boolean(activeProduct?.is_manual_selection || enrichedCandidate.manual_override_confirmed || enrichedCandidate.is_generated),
      ...(isDifferent ? {
        modelUrl: null,
        model_3d: null,
        modelPath: null,
        model_reference_url: null,
        meshStats: null,
        reconstructionDuration: null,
        reconstruction_duration_sec: null,
        validationResult: null,
        renderedViews: null,
        renderedDimensions: null,
        referenceSheetGeneratedAt: null
      } : {})
    });

    setCurrentStage(3); // Go to 3D Generate
  };

  const rejectedList = activeProduct?.rejectedImages || [];
  const isDirectMode = workflowMode === 'img2img_direct' || workflowMode === 'img23d_direct';

  if (candidatePool.length === 0) {
    return (
      <div className="max-w-4xl mx-auto p-6 space-y-6">
        <div className="tailadmin-card p-8 bg-white dark:bg-[#131E3D] border border-amber-300 dark:border-amber-800 rounded-2xl text-center space-y-4">
          <div className="w-16 h-16 rounded-2xl bg-amber-100 dark:bg-amber-950/60 text-amber-600 dark:text-amber-400 mx-auto flex items-center justify-center">
            <Lock className="w-8 h-8" />
          </div>
          <div>
            <span className="px-2.5 py-0.5 rounded-full text-xs font-bold uppercase tracking-wider bg-amber-100 dark:bg-amber-900/60 text-amber-800 dark:text-amber-300 border border-amber-300 dark:border-amber-700">
              Phase Locked: Upstream Dependency Required
            </span>
            <h2 className="text-lg font-bold text-[#1C2434] dark:text-white mt-2">
              {isDirectMode ? 'Direct Reference Image Required' : 'Web Research Candidates Required'}
            </h2>
            <p className="text-xs text-[#64748B] dark:text-[#8D9CB8] max-w-md mx-auto mt-1">
              {isDirectMode 
                ? 'Image Approval requires an initial product reference image. Please return to Stage 0 (Input) and upload a reference image.'
                : 'Image Approval requires genuine candidate images retrieved from the web. Please return to Stage 1 (Research) to execute web discovery.'}
            </p>
          </div>
          <button
            type="button"
            onClick={() => setCurrentStage(isDirectMode ? 0 : 1)}
            className="px-5 py-2.5 text-xs font-bold text-white bg-brand-500 hover:bg-brand-600 rounded-xl shadow-sm transition-all hover:scale-[1.02] cursor-pointer"
          >
            {isDirectMode ? '← Return to Stage 0: Input' : '← Return to Stage 1: Research'}
          </button>
        </div>
      </div>
    );
  }

  return (
    <div className="max-w-6xl mx-auto p-4 md:p-6 space-y-6">
      
      {/* 1. Header Card with Active Pipeline Mode */}
      <div className="tailadmin-card p-5 bg-white dark:bg-[#131E3D] border border-brand-500/20 shadow-xs">
        <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-3">
          <div>
            <div className="flex items-center gap-2 mb-1">
              <span className="px-2.5 py-0.5 rounded-full text-xs font-bold uppercase tracking-wider bg-brand-50 text-brand-600 dark:bg-brand-950/60 dark:text-brand-400 border border-brand-200 dark:border-brand-800">
                Phase 3: Image Review &amp; Synthesis
              </span>
              <h1 className="text-base font-bold text-[#1C2434] dark:text-white">
                Reference Review &amp; Novel Viewpoint Synthesis
              </h1>
            </div>
            <p className="text-xs text-[#64748B] dark:text-[#8D9CB8]">
              Inspect authentic reference photographs and synthesize orthogonal viewpoints using Zero123++ diffusion conditioning.
            </p>
          </div>

          <div className="flex items-center gap-2">
            {(candidatePool.length > 0 || (activeProduct?.rejectedImages?.length || 0) > 0 || activeResearchJob) && (
              <button
                type="button"
                onClick={() => setShowResearchModal(true)}
                className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-xl bg-amber-50 hover:bg-amber-100 dark:bg-amber-950/40 text-amber-700 dark:text-amber-300 text-xs font-semibold border border-amber-200 dark:border-amber-800 cursor-pointer transition-colors"
              >
                <Search className="w-3.5 h-3.5" />
                <span>View Research Results</span>
              </button>
            )}
            <span className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-xl bg-purple-50 dark:bg-purple-950/40 text-purple-700 dark:text-purple-300 text-xs font-semibold border border-purple-200 dark:border-purple-800">
              <Cpu className="w-3.5 h-3.5" /> Zero123++ (CUDA Ready)
            </span>
          </div>
        </div>

        {/* Predecessor Output Consumption Badge */}
        <div className="mt-3 pt-3 border-t border-[#E2E8F0] dark:border-[#1E2C52] flex items-center gap-2 text-xs text-brand-600 dark:text-brand-400">
          <span className="font-semibold text-[#1C2434] dark:text-white">Consuming Predecessor Output:</span>
          <span className="px-2 py-0.5 rounded bg-brand-50 dark:bg-brand-950/40 border border-brand-200 dark:border-brand-800 font-mono text-[11px]">
            {isDirectMode ? `Stage 0 (Direct Input Image: ${activeProduct.thumbnail ? 'Uploaded' : 'Seed'})` : `Stage 1 Research (${candidatePool.length} verified candidates)`}
          </span>
        </div>
      </div>

      {/* 2. Top Selected Reference Hero Card */}
      {selectedCandidate ? (
        <div className="tailadmin-card p-6 bg-white dark:bg-[#131E3D] border-2 border-brand-500/40 shadow-md">
          <div className="grid grid-cols-1 md:grid-cols-12 gap-6 items-center">
            {/* Primary Reference Image Preview */}
            <div className="md:col-span-5 relative aspect-4/3 rounded-2xl overflow-hidden bg-slate-900 border border-[#E2E8F0] dark:border-[#1E2C52] shadow-sm flex items-center justify-center group">
              <img
                src={selectedCandidate.url}
                alt={selectedCandidate.title || 'Selected Reference'}
                className="w-full h-full object-contain p-2 transition-transform duration-300 group-hover:scale-105"
              />

              <div className="absolute top-3 left-3 flex flex-wrap gap-1.5">
                {selectedCandidate.is_generated ? (
                  <span className="px-2.5 py-1 rounded-lg text-xs font-bold bg-purple-600 text-white shadow-xs flex items-center gap-1.5">
                    <Wand2 className="w-3.5 h-3.5" /> AI Generated View (Zero123++)
                  </span>
                ) : selectedCandidate.manual_adjustment ? (
                  <span className="px-2.5 py-1 rounded-lg text-xs font-bold bg-amber-600 text-white shadow-xs flex items-center gap-1.5">
                    <Crop className="w-3.5 h-3.5" /> Manually Cropped Reference
                  </span>
                ) : (
                  <span className="px-2.5 py-1 rounded-lg text-xs font-bold bg-emerald-600 text-white shadow-xs flex items-center gap-1.5">
                    <CheckCircle className="w-3.5 h-3.5" /> Authentic Real Photograph
                  </span>
                )}
              </div>

              {selectedCandidate.angle && (
                <div className="absolute bottom-3 right-3">
                  <span className="px-2 py-0.5 rounded-md text-[11px] font-semibold bg-black/80 text-white backdrop-blur-xs">
                    View: {selectedCandidate.angle}
                  </span>
                </div>
              )}
            </div>

            {/* Target Product & Selection Status */}
            <div className="md:col-span-7 space-y-4">
              <div>
                <span className="text-[11px] uppercase font-bold text-[#64748B] dark:text-[#8D9CB8] tracking-wider block">
                  Authoritative Input for Synthesis &amp; Pixal3D
                </span>
                <h2 className="text-lg font-bold text-[#1C2434] dark:text-white mt-0.5">
                  {selectedCandidate.title || activeProduct?.name || 'Product Asset'}
                </h2>
                <p className="text-xs font-mono text-brand-600 dark:text-brand-400 mt-0.5">
                  SKU / Model: {activeProduct?.modelNumber || activeProduct?.id || 'PROD-01'}
                </p>
              </div>

              {/* Viewpoint Synthesis Trigger Strip + Seed/Profile Control (CR3-022) */}
              <div className="p-4 rounded-xl bg-purple-50/60 dark:bg-purple-950/20 border border-purple-200 dark:border-purple-800/60 space-y-3">
                <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-3">
                  <div>
                    <div className="flex items-center gap-2">
                      <Wand2 className="w-4 h-4 text-purple-600 dark:text-purple-400" />
                      <span className="text-xs font-bold text-[#1C2434] dark:text-white">
                        Zero123++ Novel View Synthesis
                      </span>
                    </div>
                    <p className="text-[11px] text-[#64748B] dark:text-[#8D9CB8] mt-0.5">
                      Synthesizes 6 synthetic views (30° elevation, azimuth schedule 30°–330°). Profile: <strong className="font-mono">{zero123ProfileId}</strong> • Seed: <strong className="font-mono">{zero123Seed}</strong>
                    </p>
                  </div>

                  <div className="flex items-center gap-2 flex-wrap">
                    {(activeProduct?.generatedViewsCleanupPreview || (activeProduct?.generatedViews?.length || 0) > 0) && (
                      <button
                        type="button"
                        onClick={() => setShowCleanupModal(true)}
                        className="px-2.5 py-2 text-[11px] font-semibold rounded-xl border border-indigo-300 dark:border-indigo-700 text-indigo-700 dark:text-indigo-300 hover:bg-indigo-100 dark:hover:bg-indigo-900/40 cursor-pointer flex items-center gap-1"
                        title="Inspect finalized input & Before/After text/fragment cleanup"
                      >
                        <Scissors className="w-3.5 h-3.5" />
                        <span>Before / After Cleanup</span>
                      </button>
                    )}
                    <button
                      type="button"
                      onClick={() => setShowSynthesisOptions((prev) => !prev)}
                      className="px-2.5 py-2 text-[11px] font-semibold rounded-xl border border-purple-300 dark:border-purple-700 text-purple-700 dark:text-purple-300 hover:bg-purple-100 dark:hover:bg-purple-900/40 cursor-pointer flex items-center gap-1"
                    >
                      <SlidersHorizontal className="w-3.5 h-3.5" />
                      <span>{showSynthesisOptions ? 'Hide Settings' : 'Seed & Profile'}</span>
                    </button>

                    <button
                      type="button"
                      onClick={handleTriggerSynthesis}
                      disabled={isGeneratingViews}
                      className="flex items-center gap-2 px-4 py-2 text-xs font-bold text-white bg-purple-600 hover:bg-purple-700 disabled:bg-purple-400 rounded-xl shadow-xs transition-colors whitespace-nowrap cursor-pointer"
                    >
                      {isGeneratingViews ? (
                        <>
                          <Loader2 className="w-3.5 h-3.5 animate-spin" />
                          <span>Synthesizing 6 Views...</span>
                        </>
                      ) : (
                        <>
                          <Sparkles className="w-3.5 h-3.5" />
                          <span>Synthesize Novel Views</span>
                        </>
                      )}
                    </button>
                  </div>
                </div>

                {(isGeneratingViews || synthJob) && (
                  <ExecutionTimerBadge
                    job={synthJob}
                    statusOverride={isGeneratingViews ? (synthJob?.status || 'RUNNING') : synthJob?.status}
                  />
                )}

                {showSynthesisOptions && (
                  <div className="pt-2 border-t border-purple-200/70 dark:border-purple-800/50 grid grid-cols-1 sm:grid-cols-3 gap-2.5 text-[11px]">
                    <div className="sm:col-span-2">
                      <label className="block font-semibold text-[#1C2434] dark:text-white mb-1">
                        Diffusion Profile
                      </label>
                      <select
                        value={zero123ProfileId}
                        onChange={(e) => {
                          setZero123ProfileId(e.target.value);
                          updateActiveProduct({ zero123_profile_id: e.target.value });
                        }}
                        className="w-full px-2.5 py-1.5 rounded-lg bg-white dark:bg-[#0F1832] border border-purple-200 dark:border-purple-800 text-[#1C2434] dark:text-white"
                      >
                        {ZERO123_UI_PROFILES.map((prof) => (
                          <option key={prof.id} value={prof.id}>{prof.label}</option>
                        ))}
                      </select>
                    </div>
                    <div>
                      <label className="block font-semibold text-[#1C2434] dark:text-white mb-1">
                        Deterministic Seed
                      </label>
                      <input
                        type="number"
                        min={0}
                        max={4294967295}
                        value={zero123Seed}
                        onChange={(e) => {
                          setZero123Seed(e.target.value);
                          const parsed = parseInt(e.target.value, 10);
                          if (Number.isInteger(parsed) && parsed >= 0) {
                            updateActiveProduct({ seed: parsed });
                          }
                        }}
                        className="w-full px-2.5 py-1.5 rounded-lg font-mono bg-white dark:bg-[#0F1832] border border-purple-200 dark:border-purple-800 text-[#1C2434] dark:text-white"
                      />
                    </div>
                  </div>
                )}
              </div>

              {stageError && (
                <div role="alert" className="p-2.5 rounded-xl bg-rose-50 dark:bg-rose-950/40 border border-rose-300 dark:border-rose-800 text-xs text-rose-700 dark:text-rose-300">
                  {stageError}
                </div>
              )}

              {selectedCandidate.is_generated && (
                <label className="flex items-start gap-2 p-3 rounded-xl bg-purple-50 dark:bg-purple-950/30 border border-purple-300 dark:border-purple-800 text-[11px] text-purple-900 dark:text-purple-200 cursor-pointer">
                  <input
                    type="checkbox"
                    checked={syntheticOptInConfirmed}
                    onChange={(e) => setSyntheticOptInConfirmed(e.target.checked)}
                    className="mt-0.5 rounded"
                  />
                  <span>
                    <strong>Synthetic Opt-In Required:</strong> Confirm using this Zero123++ AI-generated view (unverified synthetic angle) for 3D reconstruction.
                  </span>
                </label>
              )}

              {/* Crop & Preparation Controls */}
              <div className="flex flex-wrap items-center gap-2 pt-1">
                <button
                  type="button"
                  onClick={() => setShowCropModal(true)}
                  disabled={isCropping}
                  className="flex items-center gap-1.5 px-3 py-1.5 text-xs font-semibold rounded-lg border border-[#CBD5E1] dark:border-[#1E2C52] text-[#1C2434] dark:text-white hover:bg-slate-50 dark:hover:bg-slate-800 transition-colors"
                >
                  <Crop className="w-3.5 h-3.5" />
                  <span>Manual Crop &amp; Isolate</span>
                </button>

                <button
                  type="button"
                  onClick={handleAutomatedPrepare}
                  disabled={isPreparing}
                  className="flex items-center gap-1.5 px-3 py-1.5 text-xs font-semibold rounded-lg bg-emerald-50 dark:bg-emerald-950/40 text-emerald-700 dark:text-emerald-300 border border-emerald-200 dark:border-emerald-800 hover:bg-emerald-100 transition-colors"
                >
                  {isPreparing ? <Loader2 className="w-3.5 h-3.5 animate-spin" /> : <ShieldCheck className="w-3.5 h-3.5" />}
                  <span>Automated Background Removal (rembg)</span>
                </button>

                {selectedCandidate.manual_adjustment && (
                  <button
                    type="button"
                    onClick={handleResetToOriginal}
                    className="flex items-center gap-1.5 px-3 py-1.5 text-xs font-semibold rounded-lg text-rose-600 dark:text-rose-400 hover:bg-rose-50 dark:hover:bg-rose-950/40 transition-colors"
                  >
                    <RotateCcw className="w-3.5 h-3.5" />
                    <span>Reset to Original</span>
                  </button>
                )}
              </div>
            </div>
          </div>
        </div>
      ) : null}

      {/* 3. GALLERY 1: Verified Real Product Photographs */}
      <div className="tailadmin-card p-6 bg-white dark:bg-[#131E3D] space-y-4">
        <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-3 pb-3 border-b border-[#E2E8F0] dark:border-[#1E2C52]">
          <div>
            <h3 className="text-sm font-bold text-[#1C2434] dark:text-white flex items-center gap-2">
              <span className="w-2.5 h-2.5 rounded-full bg-emerald-500"></span>
              <span>Authentic Real Product Photographs</span>
              <span className="text-xs font-normal text-[#64748B] dark:text-[#8D9CB8]">
                ({realPhotoCandidates.length} authentic references)
              </span>
            </h3>
            <p className="text-xs text-[#64748B] dark:text-[#8D9CB8]">
              Genuine product imagery retrieved from manufacturer/retailer web research or user upload.
            </p>
          </div>

          <span className="px-2.5 py-1 rounded-md text-[11px] font-bold bg-emerald-50 dark:bg-emerald-950/40 text-emerald-700 dark:text-emerald-300 border border-emerald-200 dark:border-emerald-800">
            Real Photographs Only
          </span>
        </div>

        {realPhotoCandidates.length === 0 ? (
          <div className="p-8 text-center border-2 border-dashed border-[#CBD5E1] dark:border-[#1E2C52] rounded-2xl bg-[#F8FAFC]/50 dark:bg-[#0F1832]/40">
            <ImageIcon className="w-8 h-8 text-[#94A3B8] mx-auto mb-2" />
            <p className="text-xs font-semibold text-[#1C2434] dark:text-white">
              No authentic product photographs available.
            </p>
          </div>
        ) : (
          <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-3 xl:grid-cols-4 gap-4 pt-2">
            {realPhotoCandidates.map((candidate, idx) => {
              const isSelected = selectedCandidate?.url === candidate.url || selectedCandidate?.id === candidate.id;
              return (
                <div
                  key={candidate.id || idx}
                  onClick={() => handleSelectCandidate(candidate)}
                  className={`group relative rounded-2xl border p-3 flex flex-col justify-between cursor-pointer transition-all duration-200 select-none ${
                    isSelected
                      ? 'border-emerald-500 bg-emerald-50/20 dark:bg-emerald-950/20 ring-2 ring-emerald-500 shadow-md'
                      : 'border-[#E2E8F0] dark:border-[#1E2C52] bg-white dark:bg-[#0F1832]/60 hover:border-emerald-300'
                  }`}
                >
                  <div>
                    <div className="relative aspect-4/3 rounded-xl overflow-hidden bg-[#F8FAFC] dark:bg-[#0B1120] mb-2.5 flex items-center justify-center border border-[#E2E8F0]/80 dark:border-[#1E2C52]/80">
                      <img
                        src={candidate.url}
                        alt={candidate.title || `Candidate ${idx + 1}`}
                        className="w-full h-full object-cover group-hover:scale-105 transition-transform duration-200"
                        loading="lazy"
                      />
                      <div className="absolute top-2 left-2 flex items-center gap-1">
                        <span className="px-2 py-0.5 rounded text-[10px] font-bold bg-emerald-600 text-white shadow-xs">
                          Real Photo
                        </span>
                      </div>
                      {candidate.angle && (
                        <div className="absolute bottom-2 left-2">
                          <span className="px-2 py-0.5 rounded text-[10px] font-semibold bg-black/75 text-white">
                            {candidate.angle}
                          </span>
                        </div>
                      )}
                      <button
                        type="button"
                        onClick={(e) => handleRejectCandidate(candidate, e)}
                        className="absolute bottom-2 right-2 p-1 rounded-md bg-rose-600/85 hover:bg-rose-600 text-white text-[10px] opacity-0 group-hover:opacity-100 transition-opacity"
                        title="Dismiss reference"
                      >
                        <XCircle className="w-3 h-3" />
                      </button>
                    </div>

                    <h4 className="text-xs font-bold text-[#1C2434] dark:text-white truncate">
                      {candidate.title || `Photograph ${idx + 1}`}
                    </h4>
                    <p className="text-[11px] text-[#64748B] dark:text-[#8D9CB8] truncate mt-0.5">
                      {candidate.source || 'Manufacturer / Web'}
                    </p>
                  </div>

                  <div className="pt-3 mt-2 border-t border-[#E2E8F0] dark:border-[#1E2C52] flex items-center justify-between">
                    <span className="text-[10px] font-mono text-[#64748B] dark:text-[#8D9CB8]">
                      #{idx + 1}
                    </span>
                    <button
                      type="button"
                      onClick={(e) => {
                        e.stopPropagation();
                        handleSelectCandidate(candidate);
                      }}
                      className={`text-[11px] font-semibold px-2.5 py-1 rounded-lg transition-all ${
                        isSelected
                          ? 'bg-emerald-600 text-white shadow-xs'
                          : 'bg-[#F1F5F9] dark:bg-[#172449] text-[#64748B] dark:text-[#8D9CB8] group-hover:bg-emerald-600 group-hover:text-white'
                      }`}
                    >
                      {isSelected ? 'Active Reference' : 'Use as Reference'}
                    </button>
                  </div>
                </div>
              );
            })}
          </div>
        )}
      </div>

      {/* 4. GALLERY 2: AI-Generated Novel Viewpoints (Zero123++) */}
      <div className="tailadmin-card p-6 bg-white dark:bg-[#131E3D] space-y-4 border border-purple-500/20">
        <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-3 pb-3 border-b border-[#E2E8F0] dark:border-[#1E2C52]">
          <div>
            <h3 className="text-sm font-bold text-[#1C2434] dark:text-white flex items-center gap-2">
              <span className="w-2.5 h-2.5 rounded-full bg-purple-500 animate-pulse"></span>
              <span>AI-Generated Novel Viewpoints (Zero123++)</span>
              <span className="text-xs font-normal text-purple-600 dark:text-purple-400">
                ({generatedViewCandidates.length} synthesized views)
              </span>
            </h3>
            <p className="text-xs text-[#64748B] dark:text-[#8D9CB8]">
              Plausible multi-angle viewpoints synthesized for 3D geometric guidance. Clearly separated from authentic photographs.
            </p>
          </div>

          <div className="flex flex-wrap items-center gap-2">
            {generatedViewCandidates.length >= 2 && (
              <button
                type="button"
                data-testid="auto-pick-gen-mv-btn"
                onClick={handleAutoPickGeneratedMv}
                className="px-2.5 py-1 rounded-md text-[11px] font-bold bg-emerald-50 hover:bg-emerald-100 dark:bg-emerald-950/40 text-emerald-700 dark:text-emerald-300 border border-emerald-200 dark:border-emerald-800 cursor-pointer transition-colors"
              >
                Auto-Pick 4 Views for MV 3D
              </button>
            )}
            <span className="px-2.5 py-1 rounded-md text-[11px] font-bold bg-purple-50 dark:bg-purple-950/40 text-purple-700 dark:text-purple-300 border border-purple-200 dark:border-purple-800">
              [AI GENERATED VIEW]
            </span>
          </div>
        </div>

        {/* Warning Banner Required by Spec */}
        <div className="p-3 rounded-xl bg-amber-50 dark:bg-amber-950/30 border border-amber-200 dark:border-amber-800 text-xs text-amber-800 dark:text-amber-200 flex items-start gap-2.5">
          <AlertTriangle className="w-4 h-4 text-amber-600 flex-shrink-0 mt-0.5" />
          <div>
            <span className="font-bold">Synthetic Viewpoint Notice: </span>
            <span>
              The images below are generated viewpoints produced by Zero123++ diffusion model (elevation 30°, azimuth angles 30°, 90°, 150°, 210°, 270°, 330°). 
              They are not authentic manufacturer photographs and must be reviewed before inclusion in 3D multi-view reconstruction.
            </span>
          </div>
        </div>

        {generatedViewCandidates.length === 0 ? (
          <div className="p-8 text-center border-2 border-dashed border-purple-200 dark:border-purple-900/60 rounded-2xl bg-purple-50/20 dark:bg-purple-950/10">
            <Wand2 className="w-8 h-8 text-purple-400 mx-auto mb-2" />
            <p className="text-xs font-semibold text-[#1C2434] dark:text-white">
              No novel viewpoints generated yet.
            </p>
            <p className="text-[11px] text-[#64748B] dark:text-[#8D9CB8] mt-1">
              Select an authentic photograph above and click &quot;Synthesize Novel Views&quot; to generate 6 canonical angles.
            </p>
            <button
              type="button"
              onClick={handleTriggerSynthesis}
              disabled={isGeneratingViews}
              className="mt-3 inline-flex items-center gap-1.5 px-4 py-2 text-xs font-bold text-white bg-purple-600 hover:bg-purple-700 rounded-xl transition-colors"
            >
              <Sparkles className="w-3.5 h-3.5" />
              <span>Generate Novel Views Now</span>
            </button>
          </div>
        ) : (
          <>
          <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-3 xl:grid-cols-6 gap-3.5 pt-2">
            {generatedViewCandidates.map((view, idx) => {
              const isSelected = selectedCandidate?.url === view.url || selectedCandidate?.id === view.id;
              const mvOrderIdx = selectedGenMvIds.indexOf(view.id);
              const isSelectedMv = mvOrderIdx !== -1;
              const qGate = String(view.quality_gate_status || '').toUpperCase();
              const isGateRejected = qGate === 'REJECTED';
              return (
                <div
                  key={view.id || idx}
                  onClick={() => handleSelectCandidate(view)}
                  className={`group relative rounded-xl border p-2.5 flex flex-col justify-between cursor-pointer transition-all duration-200 select-none ${
                    isSelectedMv
                      ? 'border-emerald-500 bg-emerald-50/30 dark:bg-emerald-950/25 ring-2 ring-emerald-500 shadow-md'
                      : isSelected
                      ? 'border-purple-500 bg-purple-50/40 dark:bg-purple-950/30 ring-2 ring-purple-500 shadow-md'
                      : 'border-[#E2E8F0] dark:border-[#1E2C52] bg-white dark:bg-[#0F1832]/60 hover:border-purple-400'
                  }`}
                >
                  <div>
                    <div className="relative aspect-square rounded-lg overflow-hidden bg-slate-900 mb-2 flex items-center justify-center border border-purple-200/50 dark:border-purple-900/40">
                      <img
                        src={resolveAssetUrl(view.url)}
                        alt={view.intended_viewpoint || view.angle || `Angle ${idx + 1}`}
                        className="w-full h-full object-contain p-1 group-hover:scale-105 transition-transform duration-200"
                        loading="lazy"
                      />
                      {!isGateRejected && (
                        <button
                          type="button"
                          data-testid={`toggle-gen-mv-${idx}`}
                          onClick={(e) => {
                            e.stopPropagation();
                            toggleGeneratedMultiView(view);
                          }}
                          className={`absolute top-1.5 right-1.5 px-1.5 py-0.5 rounded text-[9px] font-bold shadow-xs cursor-pointer transition-colors ${
                            isSelectedMv
                              ? 'bg-emerald-600 text-white'
                              : 'bg-black/70 text-slate-200 hover:bg-emerald-600 hover:text-white'
                          }`}
                          title="Include this generated view in Multi-View Pixal3D (max 4)"
                        >
                          {isSelectedMv ? `MV #${mvOrderIdx + 1}` : '+ MV'}
                        </button>
                      )}
                      <div className="absolute top-1.5 left-1.5 flex flex-col gap-1">
                        <span className="px-1.5 py-0.5 rounded text-[9px] font-bold bg-purple-600 text-white shadow-xs">
                          {view.intended_viewpoint || view.angle || `View ${idx + 1}`}
                        </span>
                        {qGate && (
                          <span
                            title={view.quality_gate_reason || qGate}
                            className={`px-1.5 py-0.5 rounded text-[8px] font-mono font-bold shadow-xs ${
                              qGate === 'ACCEPTED'
                                ? 'bg-emerald-600 text-white'
                                : qGate === 'REJECTED'
                                ? 'bg-rose-600 text-white'
                                : 'bg-amber-600 text-white'
                            }`}
                          >
                            Gate: {qGate}
                          </span>
                        )}
                      </div>
                    </div>

                    <h4 className="text-[11px] font-bold text-[#1C2434] dark:text-white truncate">
                      {view.intended_viewpoint || view.angle}
                    </h4>
                    <p className="text-[10px] text-purple-600 dark:text-purple-400 font-semibold truncate">
                      Synthetic Schedule • Unverified Angle
                    </p>
                  </div>

                  <div className="pt-2 mt-2 border-t border-[#E2E8F0] dark:border-[#1E2C52] flex items-center justify-between gap-1">
                    <span className="text-[9px] font-mono text-[#64748B] dark:text-[#8D9CB8]">
                      {view.azimuth !== undefined ? `${view.azimuth}°` : `#${idx + 1}`}
                    </span>
                    <button
                      type="button"
                      onClick={(e) => {
                        e.stopPropagation();
                        handleSelectCandidate(view);
                      }}
                      className={`text-[10px] font-semibold px-2 py-0.5 rounded transition-all ${
                        isSelected
                          ? 'bg-purple-600 text-white shadow-xs'
                          : 'bg-[#F1F5F9] dark:bg-[#172449] text-[#64748B] dark:text-[#8D9CB8] group-hover:bg-purple-600 group-hover:text-white'
                      }`}
                    >
                      {isSelected ? 'Selected' : 'Use View'}
                    </button>
                  </div>
                </div>
              );
            })}
          </div>
          {selectedGenMvViews.length > 0 && (
            <div className="mt-3 p-3.5 rounded-xl bg-emerald-50/70 dark:bg-emerald-950/30 border border-emerald-300 dark:border-emerald-800 flex flex-wrap items-center justify-between gap-3">
              <div className="text-xs">
                <span className="font-bold text-emerald-800 dark:text-emerald-300 block">
                  {selectedGenMvViews.length} / 4 Generated Views Queued for Multi-View 3D (Pixal3D-MV)
                </span>
                <span className="text-[11px] text-emerald-700 dark:text-emerald-400">
                  {generatedMvReadiness?.ready
                    ? generatedMvReadiness.summary_message
                    : 'Select at least 2 non-rejected viewpoints using "+ MV" pills to enable Multi-View 3D.'}
                </span>
              </div>
              <div className="flex items-center gap-2">
                <button
                  type="button"
                  onClick={() => setMultiGenIdsByProduct((prev) => ({ ...prev, [prodKey]: [] }))}
                  className="px-2.5 py-1.5 rounded-lg text-xs font-semibold text-slate-600 dark:text-slate-300 hover:bg-white/60 dark:hover:bg-slate-800"
                >
                  Clear
                </button>
                <button
                  type="button"
                  data-testid="use-gen-views-mv-btn"
                  disabled={!generatedMvReadiness?.ready}
                  onClick={handleProceedGeneratedMultiView3D}
                  className="px-4 py-2 rounded-xl text-xs font-bold bg-emerald-600 hover:bg-emerald-700 disabled:bg-slate-400 disabled:cursor-not-allowed text-white flex items-center gap-1.5 cursor-pointer"
                >
                  <span>Use Selected ({selectedGenMvViews.length}) in Multi-View 3D</span>
                  <ArrowRight className="w-3.5 h-3.5" />
                </button>
              </div>
            </div>
          )}
          </>
        )}
      </div>

      {/* 5. Collapsible Rejected Candidates Audit Section */}
      {rejectedList.length > 0 && (
        <div className="tailadmin-card p-4 bg-[#F8FAFC] dark:bg-[#0F1832] border border-[#E2E8F0] dark:border-[#1E2C52] rounded-2xl">
          <button
            onClick={() => setShowRejectedAudit(!showRejectedAudit)}
            className="w-full flex items-center justify-between text-xs font-bold text-[#64748B] dark:text-[#8D9CB8] hover:text-[#1C2434] dark:hover:text-white transition-colors cursor-pointer"
          >
            <div className="flex items-center gap-2">
              <Ban className="w-4 h-4 text-rose-500" />
              <span>Rejected Candidates Audit ({rejectedList.length} preserved)</span>
              <span className="text-[11px] font-normal text-slate-400">
                (Excluded from initial showcase &amp; 3D generation)
              </span>
            </div>
            <div className="flex items-center gap-1">
              <span>{showRejectedAudit ? 'Hide Audit' : 'Show Audit'}</span>
              {showRejectedAudit ? <ChevronUp className="w-4 h-4" /> : <ChevronDown className="w-4 h-4" />}
            </div>
          </button>

          {showRejectedAudit && (
            <div className="mt-4 pt-3 border-t border-[#E2E8F0] dark:border-[#1E2C52] grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-3 gap-3">
              {rejectedList.map((rej, idx) => (
                <div
                  key={rej.id || idx}
                  className="p-2.5 rounded-xl bg-white dark:bg-[#131E3D] border border-rose-200/60 dark:border-rose-900/40 flex items-center gap-3 text-xs"
                >
                  <div className="w-12 h-12 rounded-lg bg-slate-900 overflow-hidden flex-shrink-0 border border-slate-200 dark:border-slate-800">
                    <img src={rej.url} alt="Rejected" className="w-full h-full object-cover opacity-60" />
                  </div>
                  <div className="min-w-0 flex-1">
                    <p className="font-semibold text-[#1C2434] dark:text-white truncate" title={rej.title || rej.rejection_reason}>
                      {rej.title || `Rejected Candidate ${idx + 1}`}
                    </p>
                    <span className="inline-block px-1.5 py-0.5 mt-0.5 rounded text-[10px] font-mono bg-rose-50 dark:bg-rose-950/60 text-rose-600 dark:text-rose-400 border border-rose-200 dark:border-rose-900/60">
                      Reason: {rej.rejection_reason || rej.explanation || 'Filtered during quality evaluation'}
                    </span>
                  </div>
                </div>
              ))}
            </div>
          )}
        </div>
      )}

      {/* Q1 / Q2 Multi-View Readiness & Eligibility Advisory */}
      {(mvReadiness || (selectedEligibility && !selectedEligibility.eligible)) && (
        <div
          data-testid="stage2-readiness-banner"
          className={`tailadmin-card p-4 rounded-2xl border text-xs space-y-1.5 ${
            mvReadiness && !mvReadiness.ready
              ? 'bg-rose-50/70 dark:bg-rose-950/30 border-rose-300 dark:border-rose-800 text-rose-900 dark:text-rose-200'
              : mvReadiness?.readiness_status === 'READY_WITH_WARNING' || (selectedEligibility && !selectedEligibility.eligible)
              ? 'bg-amber-50/70 dark:bg-amber-950/30 border-amber-300 dark:border-amber-800 text-amber-900 dark:text-amber-200'
              : 'bg-emerald-50/70 dark:bg-emerald-950/30 border-emerald-300 dark:border-emerald-800 text-emerald-900 dark:text-emerald-200'
          }`}
        >
          {mvReadiness ? (
            <>
              <div className="flex items-center justify-between gap-2 font-bold">
                <span>Multi-View Readiness: {mvReadiness.readiness_status}</span>
                <span className="font-mono">{mvReadiness.view_count} selected</span>
              </div>
              <p>{mvReadiness.summary_message}</p>
              {mvReadiness.missing_slots?.length > 0 && (
                <p className="text-[11px] font-semibold">
                  Missing canonical viewpoints: {mvReadiness.missing_slots.join(', ')}
                </p>
              )}
            </>
          ) : selectedEligibility && !selectedEligibility.eligible ? (
            <>
              <p className="font-bold">Research Verified Only — Ineligible for Direct 3D Reconstruction</p>
              <p>{selectedEligibility.reason} Use Manual Crop to isolate the single product before reconstruction.</p>
            </>
          ) : null}
        </div>
      )}

      {/* 6. Action Navigation Footer */}
      <div className="tailadmin-card p-4 bg-white dark:bg-[#131E3D] flex items-center justify-between border border-[#E2E8F0] dark:border-[#1E2C52] rounded-2xl">
        <button
          onClick={() => setCurrentStage(workflowMode === 'img2img_direct' || workflowMode === 'img23d_direct' ? 0 : 1)}
          className="flex items-center gap-2 px-4 py-2.5 text-xs font-semibold text-[#64748B] dark:text-[#8D9CB8] bg-white dark:bg-[#131E3D] hover:bg-[#F1F5F9] dark:hover:bg-[#172449] border border-[#CBD5E1] dark:border-[#1E2C52] rounded-xl transition-colors cursor-pointer"
        >
          <ArrowLeft className="w-3.5 h-3.5" />
          <span>{workflowMode === 'img2img_direct' || workflowMode === 'img23d_direct' ? 'Back to Input' : 'Back to Research'}</span>
        </button>

        <div className="flex items-center gap-3">
          {(workflowMode === 'img2img_direct' || workflowMode === 'img2img_scraped') && (
            <>
              {generatedViewCandidates.length === 0 ? (
                <button
                  type="button"
                  onClick={handleTriggerSynthesis}
                  disabled={isGeneratingViews || !selectedCandidate}
                  className="flex items-center gap-2 px-5 py-2.5 text-xs font-bold text-white bg-purple-600 hover:bg-purple-700 disabled:bg-purple-400 rounded-xl shadow-md shadow-purple-500/25 transition-all hover:scale-[1.01] active:scale-[0.99] cursor-pointer"
                >
                  {isGeneratingViews ? (
                    <>
                      <Loader2 className="w-3.5 h-3.5 animate-spin" />
                      <span>Synthesizing 6 Views (Zero123++)...</span>
                    </>
                  ) : (
                    <>
                      <Wand2 className="w-3.5 h-3.5" />
                      <span>Synthesize Novel Views from Selected Photo</span>
                      <ArrowRight className="w-3.5 h-3.5" />
                    </>
                  )}
                </button>
              ) : (
                <button
                  type="button"
                  onClick={() => {
                    addNotification('Image-to-Image workflow completed. Selected viewpoints approved!', 'success');
                    setCurrentStage(6); // Jump to comparison dashboard
                  }}
                  className="flex items-center gap-1.5 px-4 py-2.5 text-xs font-bold text-emerald-700 dark:text-emerald-300 bg-emerald-50 dark:bg-emerald-950/40 hover:bg-emerald-100 border border-emerald-200 dark:border-emerald-800 rounded-xl transition-all cursor-pointer"
                >
                  <Check className="w-3.5 h-3.5" />
                  <span>Complete Image → Image &amp; View Dashboard</span>
                  <ArrowRight className="w-3.5 h-3.5" />
                </button>
              )}
            </>
          )}

          <button
            type="button"
            onClick={handleProceedTo3D}
            disabled={!selectedCandidate || selectedCandidate.status === 'REJECTED' || selectedCandidate.status === 'MANUALLY_REJECTED'}
            className={`flex items-center gap-2 px-6 py-2.5 text-xs font-semibold rounded-xl shadow-md transition-all hover:scale-[1.01] active:scale-[0.99] cursor-pointer disabled:bg-slate-400 dark:disabled:bg-slate-700 ${
              (workflowMode === 'img23d_direct' || workflowMode === 'img23d_scraped')
                ? 'bg-brand-500 hover:bg-brand-600 text-white shadow-brand-500/25'
                : 'bg-slate-100 dark:bg-slate-800 text-slate-700 dark:text-slate-300 border border-slate-300 dark:border-slate-700 hover:bg-slate-200'
            }`}
          >
            <Box className="w-3.5 h-3.5" />
            <span>Generate 3D Model with Pixal3D</span>
            <ArrowRight className="w-3.5 h-3.5" />
          </button>
        </div>
      </div>

      {/* Manual Human-In-The-Loop Crop Modal */}
      <ManualCropModal
        isOpen={showCropModal}
        onClose={() => setShowCropModal(false)}
        candidate={selectedCandidate}
        onApplyCrop={handleApplyCrop}
        isApplying={isCropping}
      />

      {/* Floating Sticky Quick Action (Compact arrow button that expands on hover) */}
      {selectedCandidate && (
        <div className="fixed bottom-6 right-6 z-40 animate-fade-in">
          {(workflowMode === 'img2img_direct' || workflowMode === 'img2img_scraped') && generatedViewCandidates.length === 0 ? (
            <button
              type="button"
              onClick={handleTriggerSynthesis}
              disabled={isGeneratingViews}
              className="group relative flex items-center h-12 rounded-full bg-purple-600 hover:bg-purple-700 disabled:opacity-50 text-white shadow-xl shadow-purple-500/30 border border-white/20 backdrop-blur-md transition-all duration-300 ease-out hover:shadow-2xl hover:scale-105 active:scale-95 cursor-pointer ring-2 ring-purple-500/20"
              title="Synthesize Views (Zero123++)"
            >
              <div className="flex items-center justify-center w-12 h-12 flex-shrink-0 relative">
                {isGeneratingViews ? (
                  <Loader2 className="w-5 h-5 animate-spin" />
                ) : (
                  <ArrowRight className="w-5 h-5 transition-transform duration-300 group-hover:translate-x-0.5" />
                )}
                <span className="absolute top-2.5 right-2.5 w-2 h-2 rounded-full bg-purple-300 ring-2 ring-purple-600 animate-pulse"></span>
              </div>
              <div className="max-w-0 overflow-hidden whitespace-nowrap opacity-0 group-hover:max-w-xs group-hover:opacity-100 group-hover:pr-5 transition-all duration-300 ease-out">
                <span className="text-xs font-bold tracking-wide">
                  {isGeneratingViews ? 'Synthesizing Views...' : 'Synthesize Views (Zero123++) →'}
                </span>
              </div>
            </button>
          ) : (
            <button
              type="button"
              onClick={handleProceedTo3D}
              disabled={selectedCandidate.status === 'REJECTED' || selectedCandidate.status === 'MANUALLY_REJECTED'}
              className="group relative flex items-center h-12 rounded-full bg-brand-500 hover:bg-brand-600 disabled:opacity-50 text-white shadow-xl shadow-brand-500/30 border border-white/20 backdrop-blur-md transition-all duration-300 ease-out hover:shadow-2xl hover:scale-105 active:scale-95 cursor-pointer ring-2 ring-brand-500/20"
              title="Generate 3D Model (Pixal3D)"
            >
              <div className="flex items-center justify-center w-12 h-12 flex-shrink-0 relative">
                <ArrowRight className="w-5 h-5 transition-transform duration-300 group-hover:translate-x-0.5" />
                <span className="absolute top-2.5 right-2.5 w-2 h-2 rounded-full bg-emerald-400 ring-2 ring-brand-500 animate-pulse"></span>
              </div>
              <div className="max-w-0 overflow-hidden whitespace-nowrap opacity-0 group-hover:max-w-xs group-hover:opacity-100 group-hover:pr-5 transition-all duration-300 ease-out">
                <span className="text-xs font-bold tracking-wide">
                  Generate 3D Model (Pixal3D) →
                </span>
              </div>
            </button>
          )}
        </div>
      )}
      <ResearchResultsModal
        isOpen={showResearchModal}
        onClose={() => setShowResearchModal(false)}
        title="Product Research Results & Reference Selection"
        workflowLabel={workflowMode === 'img2img_scraped' ? 'WORKFLOW 2 • ZERO123++' : 'STAGE 2 • RESEARCH'}
        productId={activeProduct?.id}
        productName={activeProduct?.name}
        jobId={activeResearchJob?.job_id || activeProduct?.id}
        isJobRunning={Boolean(activeResearchJob && ['QUEUED', 'RUNNING'].includes(String(activeResearchJob.status || '').toUpperCase()))}
        passedReferences={selectedCandidate ? [selectedCandidate] : []}
        storedData={{
          verified: activeProduct?.verifiedImages?.length ? activeProduct.verifiedImages : (activeProduct?.scrapedImages || []),
          uncertain: activeProduct?.uncertainImages || [],
          rejected: activeProduct?.rejectedImages || [],
          duplicates: activeProduct?.duplicateImages || [],
          rawDiscoveries: activeProduct?.rawDiscoveries || [],
          queryLog: activeProduct?.queryLog || [],
          sources: activeProduct?.sources || [],
          validationStatusInfo: activeProduct?.validationStatusInfo || null,
          researchSummary: activeProduct?.researchSummary || null,
          durationSec: activeProduct?.research_duration_sec || null,
        }}
      />

      <CleanupComparisonModal
        isOpen={showCleanupModal}
        onClose={() => setShowCleanupModal(false)}
        title="Zero123++ Input Cleanup & Finalized Reference"
        workflowLabel="IMAGE SYNTHESIS"
        productName={activeProduct?.name || ''}
        finalizedReferences={selectedCandidate ? [selectedCandidate] : []}
        cleanupComparisons={[activeProduct?.generatedViewsCleanupPreview].filter(Boolean)}
      />
    </div>
  );
}
