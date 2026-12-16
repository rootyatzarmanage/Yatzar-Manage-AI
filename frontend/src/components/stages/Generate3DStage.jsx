import React, { useState, useEffect, useRef } from 'react';
import confetti from 'canvas-confetti';
import { useProducts } from '../../context/productContextCore';
import { downloadPipelineReport } from '../../services/reportGenerator';
import { getGpuHealth } from '../../services/api';
import {
  getEligibleMultiViewInputs,
  validateMultiViewSet,
  PIXAL3D_SV_UI_PROFILES,
  PIXAL3D_SV_DEFAULT_PROFILE,
} from '../../utils/workflowPayloads';
import { extractArtifactLineageUrls, resolveAssetUrl, sanitizeDownloadFilename } from '../../utils/urlUtils';
import ThreeCADViewer from '../viewport/ThreeCADViewer';
import ExecutionTimerBadge from '../common/ExecutionTimerBadge';
import ResearchResultsModal from '../research/ResearchResultsModal';
import CleanupComparisonModal from '../common/CleanupComparisonModal';
import ReconstructionLoader from '../common/ReconstructionLoader';
import {
  Box,
  Sparkles,
  CheckCircle,
  CheckCircle2,
  ArrowLeft,
  ArrowRight,
  Cpu,
  ShieldCheck,
  Clock,
  AlertCircle,
  Loader2,
  RefreshCw,
  Zap,
  Layers,
  Ban,
  RotateCcw,
  Lock,
  FileText,
  Download,
  Search,
  SlidersHorizontal,
  Scissors,
} from 'lucide-react';

export default function Generate3DStage() {
  const { 
    activeProduct, 
    activeResearchJob,
    updateActiveProduct, 
    setCurrentStage, 
    activeReconstructionJob, 
    startReconstruction, 
    cancelReconstruction,
    workflowMode,
    automatedRunState
  } = useProducts();

  const [pixal3dProfileId, setPixal3dProfileId] = useState(
    activeProduct?.pixal3d_profile_id || PIXAL3D_SV_DEFAULT_PROFILE
  );
  const [showAdvancedProfile, setShowAdvancedProfile] = useState(false);
  const [inspectRawGlb, setInspectRawGlb] = useState(false);
  const [showResearchModal, setShowResearchModal] = useState(false);
  const [showCleanupModal, setShowCleanupModal] = useState(false);

  const [gpuHealth, setGpuHealth] = useState(null);
  useEffect(() => {
    let active = true;
    getGpuHealth().then((info) => {
      if (active && info) setGpuHealth(info);
    });
    return () => { active = false; };
  }, []);

  const executionDeviceLabel = (() => {
    const devTele = activeProduct?.reconstructionTelemetry?.device_telemetry || activeReconstructionJob?.telemetry?.device_telemetry;
    if (devTele) {
      return devTele.cpu_fallback ? 'CPU Fallback (GPU Unavailable)' : (devTele.gpu_device || devTele.execution_device || 'Local CUDA GPU');
    }
    if (gpuHealth) {
      if (!gpuHealth.gpu_available) return 'CPU Fallback (GPU Unavailable)';
      return gpuHealth.cuda_info?.device_name || 'Local CUDA GPU';
    }
    return 'Local Execution Device';
  })();

  const handleDownloadReport = () => {
    downloadPipelineReport({
      product: activeProduct,
      workflowMode: activeProduct?.workflowMode || workflowMode || 'img23d_scraped',
      pipelineMode: activeProduct?.workflowMode === 'all_4' ? 'automated' : 'single',
      automatedRunState,
      validationResult: activeProduct?.validationResult,
      renderedViews: activeProduct?.renderedViews
    });
  };

  const getCleanRef = () => {
    // 1. Strictly prioritize user's accepted/selected reference image (including confirmed overrides)
    const sel = activeProduct?.selected_reference;
    if (sel?.url && (sel?.target_evidence !== 'TECHNICAL_DRAWING' || sel?.manual_override_confirmed) && sel?.angle !== 'Technical View') {
      return sel;
    }
    const selList = activeProduct?.selected_references;
    if (Array.isArray(selList) && selList.length > 0 && selList[0]?.url) {
      return selList[0];
    }
    const best = activeProduct?.best_reference;
    if (best?.url && best?.target_evidence !== 'TECHNICAL_DRAWING' && best?.angle !== 'Technical View') {
      return best;
    }
    // 2. Previous model reference url if no active selection
    if (activeProduct?.model_reference_url) {
      const matchInScraped = (activeProduct?.scrapedImages || []).find(i => i.url === activeProduct.model_reference_url);
      if (matchInScraped) return matchInScraped;
      return { url: activeProduct.model_reference_url, title: activeProduct?.name || 'Reconstruction Reference' };
    }
    const photoCandidate = (activeProduct?.scrapedImages || []).find(
      i => i?.url && i?.status === 'VERIFIED' && i?.target_evidence !== 'TECHNICAL_DRAWING' && i?.angle !== 'Technical View'
    );
    if (photoCandidate) return photoCandidate;
    return sel || best || (activeProduct?.scrapedImages && activeProduct.scrapedImages.length > 0 ? activeProduct.scrapedImages[0] : null) ||
      { url: activeProduct?.thumbnail || '', title: activeProduct?.name };
  };

  const selectedRef = getCleanRef();

  const verifiedViews = React.useMemo(() => {
    const selRefs = activeProduct?.selected_references;
    if (Array.isArray(selRefs) && selRefs.length > 0) {
      return selRefs;
    }
    const scraped = (activeProduct?.scrapedImages || []).filter(
      (img) => img?.status === 'VERIFIED' && img?.target_evidence !== 'TECHNICAL_DRAWING'
    );
    const generated = (activeProduct?.generatedViews || []).map((v) => ({
      ...v,
      status: 'VERIFIED',
      angle: v.angle || v.label,
    }));
    return [...generated, ...scraped];
  }, [activeProduct?.selected_references, activeProduct?.scrapedImages, activeProduct?.generatedViews]);

  const activeWf = activeProduct?.workflowMode || workflowMode;
  const allowGeneratedForMv = React.useMemo(() => {
    const sel = activeProduct?.selected_references || [];
    const app = activeProduct?.approved_views || [];
    return Boolean(
      activeProduct?.allow_generated_views ||
      activeProduct?.selected_reference?.synthetic_opt_in_confirmed ||
      sel.some((v) => v?.is_generated) ||
      app.some((v) => v?.is_generated)
    );
  }, [activeProduct]);
  const mvEligibleViews = React.useMemo(
    () => getEligibleMultiViewInputs(activeProduct, null, { allowGeneratedViews: allowGeneratedForMv }),
    [activeProduct, allowGeneratedForMv]
  );
  const mvReadiness = React.useMemo(() => {
    if (activeWf !== 'multiview_explicit') return null;
    return validateMultiViewSet(mvEligibleViews, { allowGeneratedViews: allowGeneratedForMv });
  }, [activeWf, mvEligibleViews, allowGeneratedForMv]);
  const isMultiView = (activeWf === 'multiview_explicit' && Boolean(mvReadiness?.ready))
    || Boolean(activeReconstructionJob?.is_multiview)
    || Boolean(activeProduct?.reconstructionEngine?.toLowerCase().includes('multi-view'));
  const insufficientMv = (activeWf === 'multiview_explicit' && !mvReadiness?.ready)
    || activeReconstructionJob?.error_code === 'INSUFFICIENT_MULTIVIEW_VIEWS'
    || activeReconstructionJob?.error_code === 'MISSING_ORTHOGONAL_COMPLEMENT'
    || activeReconstructionJob?.error_code === 'MISSING_FRONT_ANCHOR'
    || activeReconstructionJob?.error_code === 'AMBIGUOUS_SIDE_POLARITY'
    || activeReconstructionJob?.error_code === 'UNKNOWN_VIEWPOINT_PRESENT'
    || activeReconstructionJob?.error_code === 'MULTIVIEW_NOT_READY';

  const reconStatusUpper = String(activeReconstructionJob?.status || '').toUpperCase();
  const isQueued = reconStatusUpper === 'QUEUED' || reconStatusUpper === 'SUBMITTED' || reconStatusUpper === 'VALIDATING';
  const isCancelling = reconStatusUpper === 'CANCELLING';
  const isReconstructing = reconStatusUpper === 'RECONSTRUCTING' || reconStatusUpper === 'RUNNING' || isCancelling;
  const isFailed = reconStatusUpper === 'FAILED' || reconStatusUpper === 'INTERRUPTED' || reconStatusUpper === 'DISCONNECTED';
  const isBusy = isQueued || isReconstructing;

  // Resilient model URL & raw/cleaned artifact extraction (CR3-018)
  const artifactLineage = React.useMemo(
    () => extractArtifactLineageUrls(activeProduct),
    [activeProduct]
  );
  const activeModelUrl = artifactLineage.cleanedUrl || activeProduct?.modelUrl || activeProduct?.model_3d || null;
  const rawModelUrl = artifactLineage.rawUrl || null;
  const viewedModelUrl = (inspectRawGlb && rawModelUrl) ? rawModelUrl : activeModelUrl;

  const getBaseName = (url) => {
    if (!url) return '';
    try {
      const parts = String(url).split('?')[0].split(/[\\/]/);
      return parts[parts.length - 1] || '';
    } catch {
      return '';
    }
  };

  const isReferenceChanged = Boolean(
    activeModelUrl &&
    activeProduct?.model_reference_url &&
    selectedRef?.url &&
    activeProduct.model_reference_url !== selectedRef.url &&
    getBaseName(activeProduct.model_reference_url) !== getBaseName(selectedRef.url)
  );

  const prevBusyRef = useRef(isBusy);

  // Trigger celebration confetti when reconstruction transitions from busy to complete
  useEffect(() => {
    if (prevBusyRef.current && !isBusy && activeModelUrl) {
      try {
        confetti({
          particleCount: 85,
          spread: 75,
          origin: { y: 0.6 }
        });
      } catch (e) {
        console.debug('Confetti error:', e);
      }
    }
    prevBusyRef.current = isBusy;
  }, [isBusy, activeModelUrl]);

  const handleGenerateClick = () => {
    const chosenRef = selectedRef?.url ? selectedRef : (activeProduct?.selected_reference || activeProduct?.best_reference);
    const chosenUrl = chosenRef?.prepared_rgba_url || chosenRef?.prepared_url || chosenRef?.url || chosenRef?.local_path || chosenRef?.path || (typeof chosenRef === 'string' ? chosenRef : '');
    const approvedViews = activeWf === 'multiview_explicit'
      ? mvEligibleViews
      : (Array.isArray(activeProduct?.selected_references) && activeProduct.selected_references.length > 0
          ? activeProduct.selected_references
          : (chosenRef ? [chosenRef] : []));

    // Explicitly pass chosen reference image, exact IDs, viewpoint, and selection source downstream
    startReconstruction({
      ...activeProduct,
      pixal3d_profile_id: pixal3dProfileId,
      profile_id: pixal3dProfileId,
      selected_reference: chosenRef,
      selected_references: approvedViews,
      approved_views: approvedViews,
      selected_image_id: chosenRef?.id || approvedViews[0]?.id || '',
      selected_image_ids: approvedViews.map((v) => v?.id).filter(Boolean),
      selection_source: activeProduct?.selection_source || chosenRef?.selection_source || 'ai_recommended',
      best_reference: chosenRef,
      reference_image: chosenUrl,
      prepared_path: chosenRef?.prepared_path || '',
      model_reference_url: chosenRef?.url || chosenUrl,
      force_multiview: activeWf === 'multiview_explicit',
      allow_generated_views: Boolean(chosenRef?.synthetic_opt_in_confirmed || allowGeneratedForMv || activeProduct?.allow_generated_views),
    });
  };

  const handleProceedToApproval = () => {
    updateActiveProduct({
      currentStage: 4
    });
    setCurrentStage(4); // Go to 3D Approval Stage
  };

  if (!selectedRef?.url) {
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
              Approved Reference Image Required
            </h2>
            <p className="text-xs text-[#64748B] dark:text-[#8D9CB8] max-w-md mx-auto mt-1">
              3D Reconstruction requires a verified product reference image. Please review and select an approved reference in Stage 2 (Image Approval) before generating the 3D model.
            </p>
          </div>
          <button
            type="button"
            onClick={() => setCurrentStage(2)}
            className="px-5 py-2.5 text-xs font-bold text-white bg-brand-500 hover:bg-brand-600 rounded-xl shadow-sm transition-all hover:scale-[1.02] cursor-pointer"
          >
            ← Return to Stage 2: Image Approval
          </button>
        </div>
      </div>
    );
  }

  return (
    <div className="max-w-6xl mx-auto p-4 md:p-6 space-y-5">
      {/* 1. Top Header Card */}
      <div className="tailadmin-card p-5 bg-white dark:bg-[#131E3D] border-brand-500/20 shadow-xs">
        <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-3">
          <div>
            <div className="flex items-center gap-2 mb-1">
              <span className={`px-2.5 py-0.5 rounded-full text-xs font-bold uppercase tracking-wider border ${
                isMultiView
                  ? 'bg-emerald-50 text-emerald-600 dark:bg-emerald-500/20 dark:text-emerald-400 border-emerald-200 dark:border-emerald-500/30'
                  : 'bg-brand-50 text-brand-600 dark:bg-brand-500/20 dark:text-brand-400 border-brand-200 dark:border-brand-500/30'
              }`}>
                Phase 4: 3D Generate
              </span>
              <h1 className="text-base font-bold text-[#1C2434] dark:text-white">
                {isMultiView ? 'Multi-View Pixal3D Neural Reconstruction' : 'Pixal3D Pixel-Aligned Neural 3D Reconstruction'}
              </h1>
            </div>
            <p className="text-xs text-[#64748B] dark:text-[#8D9CB8]">
              {isMultiView
                ? `Direct Posed Multi-View Pixal3D (${verifiedViews.length} Approved Views • 4-Stage DiT + NAF 1024 + 2048px PBR UVs • ${executionDeviceLabel})`
                : `Serialized single-slot execution queue (${executionDeviceLabel}). 1536 HR Shape Cascade + 1024 Texture Model + 2048px PBR Texture Baking.`}
            </p>
          </div>

          <div className="flex flex-wrap items-center gap-2">
            {((activeProduct?.verifiedImages?.length || 0) > 0 || (activeProduct?.scrapedImages?.length || 0) > 0 || (activeProduct?.rejectedImages?.length || 0) > 0 || activeResearchJob) && (
              <button
                type="button"
                onClick={() => setShowResearchModal(true)}
                className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-xl bg-emerald-50 hover:bg-emerald-100 dark:bg-emerald-950/40 text-emerald-700 dark:text-emerald-300 text-xs font-semibold border border-emerald-200 dark:border-emerald-800 cursor-pointer transition-colors"
              >
                <Search className="w-3.5 h-3.5" />
                <span>View Research Results</span>
              </button>
            )}
            <span className={`inline-flex items-center gap-1.5 px-3 py-1.5 rounded-xl text-xs font-semibold border ${
              isMultiView
                ? 'bg-emerald-50 dark:bg-emerald-950/40 text-emerald-700 dark:text-emerald-300 border-emerald-200 dark:border-emerald-800'
                : 'bg-purple-50 dark:bg-purple-950/40 text-purple-700 dark:text-purple-300 border-purple-200 dark:border-purple-800'
            }`}>
              <Cpu className="w-3.5 h-3.5" /> Engine: {isMultiView ? 'Multi-View Pixal3D (TencentARC)' : 'Pixal3D (TencentARC)'}
            </span>
          </div>
        </div>

        {/* Predecessor Output Consumption Badge */}
        <div className="mt-3 pt-3 border-t border-[#E2E8F0] dark:border-[#1E2C52] flex flex-wrap items-center gap-2 text-xs text-brand-600 dark:text-brand-400">
          <span className="font-semibold text-[#1C2434] dark:text-white">Consuming Predecessor Output:</span>
          <span className="px-2 py-0.5 rounded bg-brand-50 dark:bg-brand-950/40 border border-brand-200 dark:border-brand-800 font-mono text-[11px]">
            ID: {selectedRef.id || 'seed'} • View: {selectedRef.verified_viewpoint || selectedRef.view || selectedRef.angle || 'UNKNOWN'} • Source: {activeProduct?.selection_source || selectedRef.selection_source || 'ai_recommended'} {isMultiView ? `(+ ${verifiedViews.length} Multi-View refs)` : '(Single-View)'}
          </span>
        </div>
      </div>

      {/* 2. Main 3D Viewport Layout */}
      <div className="grid grid-cols-1 lg:grid-cols-3 gap-6">
        {/* Viewport Canvas (Left 2 cols) */}
        <div className="lg:col-span-2 space-y-4">
          {/* Active busy reconstruction state takes precedence */}
          {isBusy ? (
            <div className="h-[520px] rounded-2xl border-2 border-dashed border-purple-300 dark:border-purple-800/60 bg-white dark:bg-[#0B1120] flex flex-col items-center justify-center p-8 text-center space-y-4">
              {isQueued ? (
                <div className="space-y-4 max-w-lg w-full">
                  <div className="w-12 h-12 rounded-2xl bg-amber-50 dark:bg-amber-950/50 text-amber-600 border border-amber-200 dark:border-amber-800 flex items-center justify-center mx-auto">
                    <Clock className="w-6 h-6 animate-pulse" />
                  </div>
                  <h3 className="text-sm font-bold text-[#1C2434] dark:text-white">
                    Queued in GPU Slot (#{activeReconstructionJob?.queue_position || 1})
                  </h3>
                  <ExecutionTimerBadge
                    job={activeReconstructionJob}
                    statusOverride={reconStatusUpper || 'QUEUED'}
                    className="text-left"
                  />
                  <button
                    onClick={() => cancelReconstruction(activeProduct?.id)}
                    className="flex items-center gap-1.5 px-4 py-2 text-xs font-semibold text-rose-600 bg-rose-50 dark:bg-rose-950/40 hover:bg-rose-100 rounded-xl border border-rose-200 dark:border-rose-800 transition-colors mx-auto cursor-pointer"
                  >
                    <Ban className="w-3.5 h-3.5" />
                    <span>Cancel Queued Request</span>
                  </button>
                </div>
              ) : (
                <ReconstructionLoader
                  accent="purple"
                  title="Synthesizing 3D Asset on CUDA..."
                  subtitle={
                    isMultiView
                      ? 'TencentARC Pixal3D Multi-View Sequential Worker (4-Stage DiT + NAF + PBR Bake)'
                      : 'TencentARC Pixal3D Single-View Cascade (Shape + Texture + 2048px PBR)'
                  }
                  currentPhase={activeReconstructionJob?.current_phase}
                  progress={activeReconstructionJob?.progress}
                  job={activeReconstructionJob}
                  statusOverride={reconStatusUpper || 'RUNNING'}
                />
              )}
            </div>
          ) : (insufficientMv || isFailed) ? (
            <div
              data-testid={insufficientMv ? 'insufficient-mv-decision' : undefined}
              className={`h-[520px] rounded-2xl border-2 border-dashed ${
                insufficientMv
                  ? 'border-amber-300 dark:border-amber-700/70'
                  : 'border-rose-300 dark:border-rose-800/60'
              } bg-white dark:bg-[#0B1120] flex flex-col items-center justify-center p-8 text-center space-y-4`}
            >
              <div className={`w-12 h-12 rounded-2xl border flex items-center justify-center mx-auto ${
                insufficientMv
                  ? 'bg-amber-50 dark:bg-amber-950/50 text-amber-600 border-amber-200 dark:border-amber-800'
                  : 'bg-rose-50 dark:bg-rose-950/50 text-rose-600 border-rose-200 dark:border-rose-800'
              }`}>
                <AlertCircle className="w-6 h-6" />
              </div>
              <h3 className={`text-sm font-bold ${insufficientMv ? 'text-amber-700 dark:text-amber-300' : 'text-rose-600 dark:text-rose-400'}`}>
                {insufficientMv ? `Multi-View Set ${mvReadiness?.readiness_status || 'NOT_READY'}` : 'Reconstruction Failed'}
              </h3>
              <p className="text-xs text-[#64748B] dark:text-[#8D9CB8] max-w-md">
                {insufficientMv
                  ? (activeReconstructionJob?.error || mvReadiness?.summary_message || `Currently ${mvEligibleViews.length} usable distinct real photo(s) selected. Multi-View Pixal3D will not silently downgrade to Single-View.`)
                  : (activeReconstructionJob?.error || 'Pixal3D encountered an error during inference.')}
              </p>
              {insufficientMv && mvReadiness?.missing_slots?.length > 0 && (
                <p className="text-[11px] font-semibold text-amber-800 dark:text-amber-200 max-w-md">
                  Missing canonical viewpoints: {mvReadiness.missing_slots.join(', ')}
                </p>
              )}
              {insufficientMv ? (
                <div className="flex flex-wrap items-center justify-center gap-2">
                  <button
                    onClick={() => setCurrentStage(1)}
                    className="flex items-center gap-1.5 px-4 py-2 text-xs font-semibold text-white bg-brand-500 hover:bg-brand-600 rounded-xl shadow-sm cursor-pointer"
                  >
                    <ArrowLeft className="w-3.5 h-3.5" />
                    <span>Add / Select More Views</span>
                  </button>
                  <button
                    onClick={() => updateActiveProduct({ workflowMode: 'img23d_scraped' })}
                    className="flex items-center gap-1.5 px-4 py-2 text-xs font-semibold text-amber-800 dark:text-amber-200 bg-amber-100 hover:bg-amber-200 dark:bg-amber-900/50 border border-amber-300 dark:border-amber-700 rounded-xl cursor-pointer"
                  >
                    <span>Switch Explicitly to Single-View Pixal3D</span>
                  </button>
                </div>
              ) : (
                <button
                  onClick={handleGenerateClick}
                  className="flex items-center gap-1.5 px-5 py-2.5 text-xs font-semibold text-white bg-brand-500 hover:bg-brand-600 rounded-xl shadow-md transition-all mx-auto cursor-pointer"
                >
                  <RotateCcw className="w-3.5 h-3.5" />
                  <span>Retry 3D Generation</span>
                </button>
              )}
            </div>
          ) : activeModelUrl ? (
            /* Model is generated and ready: SUCCESS STATE UI */
            <div className="space-y-4">
              {/* Celebratory Success Banner */}
              <div className="p-4 rounded-2xl bg-gradient-to-r from-emerald-500/15 via-emerald-500/5 to-purple-500/10 border border-emerald-500/30 dark:border-emerald-500/40 shadow-xs flex flex-col sm:flex-row sm:items-center justify-between gap-3 animate-in fade-in duration-300">
                <div className="flex items-center gap-3">
                  <div className="w-11 h-11 rounded-xl bg-emerald-500 text-white flex items-center justify-center shadow-lg shadow-emerald-500/25 flex-shrink-0">
                    <CheckCircle className="w-6 h-6 stroke-[2.5]" />
                  </div>
                  <div>
                    <div className="flex items-center gap-2">
                      <h3 className="text-sm font-bold text-emerald-950 dark:text-emerald-100">
                        3D Reconstruction Complete!
                      </h3>
                      <span className="px-2 py-0.5 rounded-full text-[10px] font-bold bg-emerald-100 dark:bg-emerald-950 text-emerald-700 dark:text-emerald-300 border border-emerald-300 dark:border-emerald-700">
                        Model Ready
                      </span>
                    </div>
                    <p className="text-xs text-[#475569] dark:text-[#94A3B8] mt-0.5">
                      Synthesized with TencentARC Pixal3D
                      {activeProduct?.reconstructionDuration ? (
                        <>
                          {' in '}
                          <span className="font-semibold text-emerald-700 dark:text-emerald-300">
                            {activeProduct.reconstructionDuration}
                          </span>
                        </>
                      ) : null}
                      {(activeProduct?.meshStats?.vertex_count || activeProduct?.meshStats?.vertices) ? (
                        <>
                          {' • '}
                          <span className="font-semibold text-emerald-700 dark:text-emerald-300">
                            {(activeProduct.meshStats.vertex_count || activeProduct.meshStats.vertices).toLocaleString()} Vertices
                          </span>
                        </>
                      ) : null}
                      {' • 2048px PBR UV Textures'}
                    </p>
                  </div>
                </div>

                <div className="flex items-center gap-2 self-end sm:self-center">
                  <button
                    onClick={handleDownloadReport}
                    className="flex items-center gap-1.5 px-3.5 py-2 text-xs font-semibold text-brand-600 dark:text-brand-300 bg-brand-50 dark:bg-brand-950/40 hover:bg-brand-100 dark:hover:bg-brand-900/50 border border-brand-200 dark:border-brand-800 rounded-xl transition-all cursor-pointer"
                    title="Download pipeline audit report"
                  >
                    <FileText className="w-3.5 h-3.5" />
                    <span>Download Report</span>
                  </button>

                  <button
                    onClick={handleProceedToApproval}
                    className="flex items-center gap-2 px-4 py-2 text-xs font-bold text-white bg-emerald-600 hover:bg-emerald-500 active:scale-[0.98] rounded-xl shadow-md shadow-emerald-600/25 transition-all cursor-pointer"
                  >
                    <span>Proceed to 3D Approval</span>
                    <ArrowRight className="w-3.5 h-3.5" />
                  </button>
                </div>
              </div>

              {isReferenceChanged && (
                <div className="p-3 rounded-xl bg-amber-50 dark:bg-amber-950/40 border border-amber-200 dark:border-amber-800 text-xs text-amber-800 dark:text-amber-200 flex items-center justify-between">
                  <span>
                    Current model was generated with a prior reference image. Click below to regenerate with the new reference.
                  </span>
                  <button
                    onClick={handleGenerateClick}
                    disabled={isBusy}
                    className="px-3 py-1 rounded-lg bg-amber-200 dark:bg-amber-800 font-semibold text-amber-900 dark:text-amber-100 hover:bg-amber-300 cursor-pointer"
                  >
                    Re-generate
                  </button>
                </div>
              )}

              {/* Three.js CAD Viewport */}
              {rawModelUrl && (
                <div className="flex flex-wrap items-center justify-between gap-2 p-2.5 rounded-xl bg-slate-50 dark:bg-[#0F1832] border border-[#E2E8F0] dark:border-[#1E2C52] text-[11px]">
                  <div className="flex items-center gap-2">
                    <span className="font-bold text-[#1C2434] dark:text-white">GLB Artifact Inspector:</span>
                    <button
                      type="button"
                      onClick={() => setInspectRawGlb(false)}
                      className={`px-2.5 py-1 rounded-lg font-semibold cursor-pointer ${!inspectRawGlb ? 'bg-brand-600 text-white' : 'bg-white dark:bg-slate-800 text-slate-600 dark:text-slate-300 border border-slate-200 dark:border-slate-700'}`}
                    >
                      Final Cleaned GLB
                    </button>
                    <button
                      type="button"
                      onClick={() => setInspectRawGlb(true)}
                      className={`px-2.5 py-1 rounded-lg font-semibold cursor-pointer ${inspectRawGlb ? 'bg-amber-600 text-white' : 'bg-white dark:bg-slate-800 text-slate-600 dark:text-slate-300 border border-slate-200 dark:border-slate-700'}`}
                    >
                      Raw Uncleaned GLB
                    </button>
                  </div>
                  <div className="flex items-center gap-2">
                    <a
                      href={resolveAssetUrl(rawModelUrl)}
                      download={sanitizeDownloadFilename(`${activeProduct?.name || 'model'}_raw`, 'glb')}
                      className="inline-flex items-center gap-1 px-2.5 py-1 rounded-lg bg-amber-50 dark:bg-amber-950/40 text-amber-800 dark:text-amber-300 border border-amber-200 dark:border-amber-800 font-semibold"
                    >
                      <Download className="w-3 h-3" />
                      <span>Download Raw</span>
                    </a>
                  </div>
                </div>
              )}

              <div className="rounded-2xl overflow-hidden border border-[#CBD5E1] dark:border-[#1E2C52] shadow-sm">
                <ThreeCADViewer
                  modelUrl={viewedModelUrl}
                  productName={`${activeProduct?.name || '3D Product Model'}${inspectRawGlb && rawModelUrl ? ' (Raw Uncleaned)' : ''}`}
                  meshStats={activeProduct?.meshStats}
                />
              </div>

              {/* Quick Actions Strip */}
              <div className="flex items-center justify-between p-3 rounded-xl bg-white dark:bg-[#131E3D] border border-[#E2E8F0] dark:border-[#1E2C52] text-xs">
                <div className="flex items-center gap-2 text-[#64748B] dark:text-[#8D9CB8]">
                  <Sparkles className="w-4 h-4 text-emerald-500" />
                  <span>Interactive 3D viewport: click & drag to rotate, right-click to pan, scroll to zoom.</span>
                </div>
                <div className="flex items-center gap-2">
                  <button
                    onClick={handleGenerateClick}
                    disabled={isBusy}
                    className="flex items-center gap-1.5 px-3 py-1.5 rounded-lg border border-[#CBD5E1] dark:border-[#1E2C52] text-[#64748B] dark:text-[#8D9CB8] hover:text-[#1C2434] dark:hover:text-white hover:bg-slate-50 dark:hover:bg-slate-800 transition-colors cursor-pointer"
                  >
                    <RefreshCw className="w-3 h-3" />
                    <span>Re-run Generation</span>
                  </button>
                  <button
                    onClick={handleProceedToApproval}
                    className="flex items-center gap-1.5 px-3.5 py-1.5 rounded-lg bg-emerald-600 hover:bg-emerald-500 font-semibold text-white shadow-xs transition-colors cursor-pointer"
                  >
                    <ShieldCheck className="w-3.5 h-3.5" />
                    <span>Validate in Phase 5</span>
                    <ArrowRight className="w-3 h-3" />
                  </button>
                </div>
              </div>
            </div>
          ) : (
            /* Un-generated state */
            <div className="h-[520px] rounded-2xl border-2 border-dashed border-[#CBD5E1] dark:border-[#1E2C52] bg-white dark:bg-[#0B1120] flex flex-col items-center justify-center p-8 text-center space-y-4">
              <div className="space-y-3 max-w-sm">
                <div className="w-12 h-12 rounded-2xl bg-brand-50 dark:bg-brand-950/50 text-brand-600 border border-brand-200 dark:border-brand-800 flex items-center justify-center mx-auto">
                  <Box className="w-6 h-6 stroke-[2.2]" />
                </div>
                <h3 className="text-sm font-bold text-[#1C2434] dark:text-white">
                  Ready for 3D Reconstruction
                </h3>
                <p className="text-xs text-[#64748B] dark:text-[#8D9CB8]">
                  Primary reference approved. Click below to enqueue into the Pixal3D GPU pipeline.
                </p>
                <button
                  onClick={handleGenerateClick}
                  className="flex items-center gap-2 px-6 py-2.5 text-xs font-semibold text-white bg-brand-500 hover:bg-brand-600 rounded-xl shadow-md shadow-brand-500/25 transition-all hover:scale-[1.02] active:scale-[0.98] mx-auto cursor-pointer"
                >
                  <Sparkles className="w-3.5 h-3.5" />
                  <span>Generate 3D with Pixal3D</span>
                </button>
              </div>
            </div>
          )}
        </div>

        {/* Sidebar Controls & Telemetry (Right col) */}
        <div className="space-y-4">
          {/* Reference Card */}
          <div className="tailadmin-card p-5 bg-white dark:bg-[#131E3D]">
            <div className="flex items-center justify-between mb-3">
              <h2 className="text-xs font-bold uppercase tracking-wider text-[#1C2434] dark:text-white">
                Reconstruction Input
              </h2>
              <button
                onClick={() => setCurrentStage(2)}
                className="text-[11px] font-semibold text-brand-600 dark:text-brand-400 hover:underline cursor-pointer"
              >
                Change Reference
              </button>
            </div>

            <div className="flex items-center gap-3 p-3 rounded-xl bg-[#F8FAFC] dark:bg-[#0F1832] border border-[#E2E8F0] dark:border-[#1E2C52]">
              <div className="w-14 h-14 rounded-lg overflow-hidden bg-slate-900 flex-shrink-0 border border-[#CBD5E1] dark:border-[#1E2C52]">
                {(selectedRef?.prepared_rgba_url || selectedRef?.prepared_url || selectedRef?.url) ? (
                  <img
                    src={selectedRef.prepared_rgba_url || selectedRef.prepared_url || selectedRef.url}
                    alt="Prepared Reference"
                    className="w-full h-full object-contain"
                  />
                ) : (
                  <Box className="w-6 h-6 text-slate-500 m-auto mt-4" />
                )}
              </div>
              <div className="min-w-0 flex-1">
                <p className="text-xs font-semibold text-[#1C2434] dark:text-white truncate" title={selectedRef?.title || activeProduct?.name}>
                  {selectedRef?.title || activeProduct?.name || 'Product Reference'}
                </p>
                <div className="flex flex-wrap items-center gap-1.5 mt-1">
                  {selectedRef?.angle && (
                    <span className="inline-block px-1.5 py-0.5 text-[9px] font-bold rounded bg-slate-200 dark:bg-slate-800 text-slate-700 dark:text-slate-300">
                      {selectedRef.angle}
                    </span>
                  )}
                  <span className={`inline-block px-1.5 py-0.5 text-[9px] font-bold rounded ${
                    selectedRef?.is_generated
                      ? 'bg-purple-100 dark:bg-purple-950 text-purple-700 dark:text-purple-300'
                      : 'bg-emerald-100 dark:bg-emerald-950 text-emerald-700 dark:text-emerald-400'
                  }`}>
                    {selectedRef?.is_generated ? 'AI-SYNTHESIZED (Zero123++)' : (selectedRef?.source === 'user_upload' ? 'USER UPLOAD' : 'REAL PHOTO')}
                  </span>
                  {(selectedRef?.prepared_rgba_url || selectedRef?.prepared_path) && (
                    <span className="inline-block px-1.5 py-0.5 text-[9px] font-bold rounded bg-sky-100 dark:bg-sky-950 text-sky-700 dark:text-sky-300">
                      Prepared RGBA
                    </span>
                  )}
                </div>
              </div>
            </div>

            {/* Approved Multi-View Evidence Strip + CR3-023 Consistency Warnings */}
            {isMultiView && mvEligibleViews.length > 0 && (
              <div className="mt-3 pt-3 border-t border-[#E2E8F0] dark:border-[#1E2C52]">
                <div className="flex items-center justify-between mb-2">
                  <span className="text-[11px] font-bold text-[#1C2434] dark:text-white flex items-center gap-1.5">
                    <Layers className="w-3.5 h-3.5 text-emerald-500" />
                    Prepared Views ({mvEligibleViews.length})
                  </span>
                  <span className="text-[10px] font-semibold text-emerald-600 dark:text-emerald-400">
                    Multi-View Real Photos
                  </span>
                </div>
                <div className="grid grid-cols-4 gap-1.5">
                  {mvEligibleViews.slice(0, 4).map((vImg, vIdx) => (
                    <div key={vImg.id || vIdx} className="group relative rounded-lg overflow-hidden border border-[#CBD5E1] dark:border-[#1E2C52] bg-slate-900 aspect-square">
                      <img src={resolveAssetUrl(vImg.prepared_rgba_url || vImg.prepared_url || vImg.url)} alt={vImg.angle || `View ${vIdx + 1}`} className="w-full h-full object-contain" />
                      <div className="absolute inset-x-0 bottom-0 bg-black/75 px-1 py-0.5 text-center">
                        <span className="text-[8px] font-bold text-white truncate block">
                          {vImg.verified_viewpoint || vImg.angle?.split(' ')[0] || `V${vIdx + 1}`}
                        </span>
                      </div>
                    </div>
                  ))}
                </div>
                {Array.isArray(mvReadiness?.warnings) && mvReadiness.warnings.length > 0 && (
                  <div className="mt-2 p-2 rounded-lg bg-amber-50 dark:bg-amber-950/30 border border-amber-200 dark:border-amber-800 text-[10px] text-amber-800 dark:text-amber-300 space-y-0.5">
                    {mvReadiness.warnings.map((w, i) => (
                      <div key={i}>• {w.message || w}</div>
                    ))}
                  </div>
                )}
              </div>
            )}

            {/* Collapsible Pixal3D SV Profile Selector (CR3-022) */}
            {!isMultiView && (
              <div className="mt-3 pt-3 border-t border-[#E2E8F0] dark:border-[#1E2C52]">
                <button
                  type="button"
                  onClick={() => setShowAdvancedProfile((p) => !p)}
                  className="w-full flex items-center justify-between text-[11px] font-semibold text-[#64748B] dark:text-[#8D9CB8] hover:text-[#1C2434] dark:hover:text-white cursor-pointer"
                >
                  <span className="flex items-center gap-1.5">
                    <SlidersHorizontal className="w-3.5 h-3.5 text-brand-500" />
                    <span>Inference Profile: <strong className="font-mono">{pixal3dProfileId}</strong></span>
                  </span>
                  <span>{showAdvancedProfile ? 'Hide' : 'Customize'}</span>
                </button>
                {showAdvancedProfile && (
                  <div className="mt-2 space-y-1.5">
                    <select
                      aria-label="Pixal3D reconstruction profile"
                      value={pixal3dProfileId}
                      onChange={(e) => {
                        setPixal3dProfileId(e.target.value);
                        updateActiveProduct({ pixal3d_profile_id: e.target.value });
                      }}
                      className="w-full px-2.5 py-1.5 rounded-lg text-[11px] bg-[#F8FAFC] dark:bg-[#0F1832] border border-[#CBD5E1] dark:border-[#1E2C52] text-[#1C2434] dark:text-white"
                    >
                      {PIXAL3D_SV_UI_PROFILES.map((prof) => (
                        <option key={prof.id} value={prof.id}>{prof.label}</option>
                      ))}
                    </select>
                    <p className="text-[10px] text-[#64748B] dark:text-[#8D9CB8]">
                      {(PIXAL3D_SV_UI_PROFILES.find((p) => p.id === pixal3dProfileId) || PIXAL3D_SV_UI_PROFILES[0]).notes}
                    </p>
                  </div>
                )}
              </div>
            )}
          </div>

          {/* Engine Status & High-Resolution Telemetry */}
          <div className="tailadmin-card p-5 bg-white dark:bg-[#131E3D]">
            <div className="flex items-center justify-between mb-3">
              <h2 className="text-xs font-bold uppercase tracking-wider text-[#1C2434] dark:text-white">
                {isMultiView ? 'Multi-View Telemetry' : 'Pixal3D Telemetry'}
              </h2>
              {activeModelUrl && (
                <button
                  onClick={handleGenerateClick}
                  disabled={isBusy}
                  className="text-[11px] font-semibold text-brand-600 dark:text-brand-400 hover:underline flex items-center gap-1 cursor-pointer"
                >
                  <RefreshCw className={`w-3 h-3 ${isBusy ? 'animate-spin' : ''}`} />
                  <span>Re-run</span>
                </button>
              )}
            </div>

            {isBusy ? (
              <div className="p-4 rounded-xl bg-purple-50 dark:bg-purple-950/40 border border-purple-200 dark:border-purple-800 text-center space-y-2">
                <Loader2 className="w-6 h-6 text-purple-600 animate-spin mx-auto" />
                <p className="text-xs font-bold text-purple-900 dark:text-purple-200">
                  {isQueued ? `Queued (Slot #${activeReconstructionJob?.queue_position || 1})` : (activeReconstructionJob?.current_phase || 'Synthesizing 3D Model...')}
                </p>
                <p className="text-[10px] text-purple-700 dark:text-purple-300">
                  {isMultiView
                    ? `Sequential 4-Stage Multi-View Pipeline (${executionDeviceLabel}).`
                    : `Serialized queue (${executionDeviceLabel}). Low-VRAM 1536 cascade synthesis.`}
                </p>
              </div>
            ) : (
              <div className="space-y-3">
                {activeModelUrl && (
                  <div className="p-2.5 rounded-xl bg-emerald-50 dark:bg-emerald-950/40 border border-emerald-200 dark:border-emerald-800/80 flex items-center justify-between">
                    <span className="flex items-center gap-1.5 text-xs font-bold text-emerald-800 dark:text-emerald-300">
                      <CheckCircle2 className="w-4 h-4 text-emerald-600" />
                      3D Asset Generated
                    </span>
                    <span className="text-[10px] font-bold px-2 py-0.5 rounded-md bg-emerald-200/80 dark:bg-emerald-800 text-emerald-900 dark:text-emerald-100">
                      Phase 4 Done
                    </span>
                  </div>
                )}

                <div className="space-y-2 text-xs">
                  <div className="flex justify-between p-2 rounded-lg bg-[#F8FAFC] dark:bg-[#0F1832] border border-[#E2E8F0] dark:border-[#1E2C52]">
                    <span className="text-[#64748B] dark:text-[#8D9CB8]">Execution Mode</span>
                    <span className="inline-flex items-center gap-1 font-bold text-purple-600 dark:text-purple-400">
                      <Zap className="w-3 h-3 text-emerald-500" /> {isMultiView ? 'Multi-View Pixal3D (Slot 1/1)' : 'Serialized Queue (Slot 1/1)'}
                    </span>
                  </div>
                  <div className="flex justify-between p-2 rounded-lg bg-[#F8FAFC] dark:bg-[#0F1832] border border-[#E2E8F0] dark:border-[#1E2C52]">
                    <span className="text-[#64748B] dark:text-[#8D9CB8]">Engine</span>
                    <span className="font-semibold text-[#1C2434] dark:text-white">
                      {activeProduct?.reconstructionEngine || (isMultiView ? 'Multi-View Pixal3D' : 'TencentARC/Pixal3D')}
                    </span>
                  </div>
                  <div className="flex justify-between p-2 rounded-lg bg-[#F8FAFC] dark:bg-[#0F1832] border border-[#E2E8F0] dark:border-[#1E2C52]">
                    <span className="text-[#64748B] dark:text-[#8D9CB8]">Output Format</span>
                    <span className="font-mono text-[11px] text-brand-600 dark:text-brand-400">2048px PBR WebP .GLB</span>
                  </div>
                  <div className="flex justify-between p-2 rounded-lg bg-[#F8FAFC] dark:bg-[#0F1832] border border-[#E2E8F0] dark:border-[#1E2C52]">
                    <span className="text-[#64748B] dark:text-[#8D9CB8]">Duration</span>
                    <span className="font-mono text-[11px] text-[#1C2434] dark:text-white">
                      {activeProduct?.reconstructionDuration || '—'}
                    </span>
                  </div>
                  <div className="flex justify-between p-2 rounded-lg bg-[#F8FAFC] dark:bg-[#0F1832] border border-[#E2E8F0] dark:border-[#1E2C52]">
                    <span className="text-[#64748B] dark:text-[#8D9CB8]">Geometry</span>
                    <span className="font-semibold text-[#1C2434] dark:text-white">
                      {(activeProduct?.meshStats?.vertex_count || activeProduct?.meshStats?.vertices)
                        ? `${(activeProduct.meshStats.vertex_count || activeProduct.meshStats.vertices).toLocaleString()} Verts`
                        : '—'}
                    </span>
                  </div>
                  <div className="flex justify-between p-2 rounded-lg bg-[#F8FAFC] dark:bg-[#0F1832] border border-[#E2E8F0] dark:border-[#1E2C52]">
                    <span className="text-[#64748B] dark:text-[#8D9CB8]">Triangles</span>
                    <span className="font-semibold text-[#1C2434] dark:text-white">
                      {(activeProduct?.meshStats?.face_count || activeProduct?.meshStats?.faces || activeProduct?.meshStats?.triangles)
                        ? `${(activeProduct.meshStats.face_count || activeProduct.meshStats.faces || activeProduct.meshStats.triangles).toLocaleString()} Faces`
                        : '—'}
                    </span>
                  </div>
                  {(activeProduct?.meshStats?.geometric_components !== undefined || activeProduct?.meshStats?.components !== undefined) && (
                    <div className="flex justify-between p-2 rounded-lg bg-[#F8FAFC] dark:bg-[#0F1832] border border-[#E2E8F0] dark:border-[#1E2C52]">
                      <span className="text-[#64748B] dark:text-[#8D9CB8]">Topological Shells</span>
                      <span className="font-mono text-[11px] text-[#1C2434] dark:text-white">
                        {activeProduct.meshStats.geometric_components ?? activeProduct.meshStats.components} geom
                        {activeProduct.meshStats.raw_indexed_components != null && activeProduct.meshStats.raw_indexed_components !== (activeProduct.meshStats.geometric_components ?? activeProduct.meshStats.components)
                          ? ` (${activeProduct.meshStats.raw_indexed_components} raw UV)`
                          : ''}
                      </span>
                    </div>
                  )}
                  {activeProduct?.meshStats?.largest_component_face_ratio != null && (
                    <div className="flex justify-between p-2 rounded-lg bg-[#F8FAFC] dark:bg-[#0F1832] border border-[#E2E8F0] dark:border-[#1E2C52]">
                      <span className="text-[#64748B] dark:text-[#8D9CB8]">Main Shell Ratio</span>
                      <span className="font-mono text-[11px] text-[#1C2434] dark:text-white">
                        {Math.round(Number(activeProduct.meshStats.largest_component_face_ratio) * 100)}% faces
                      </span>
                    </div>
                  )}
                  <div className="flex justify-between p-2 rounded-lg bg-[#F8FAFC] dark:bg-[#0F1832] border border-[#E2E8F0] dark:border-[#1E2C52]">
                    <span className="text-[#64748B] dark:text-[#8D9CB8]">Watertight Check</span>
                    <span className="font-mono text-[11px] text-[#1C2434] dark:text-white">
                      {activeProduct?.meshStats?.watertight === true
                        ? 'Yes (Manifold)'
                        : activeProduct?.meshStats?.watertight === false
                        ? 'No (Open Boundaries)'
                        : 'Unverified'}
                    </span>
                  </div>
                  <div className="flex justify-between p-2 rounded-lg bg-[#F8FAFC] dark:bg-[#0F1832] border border-[#E2E8F0] dark:border-[#1E2C52]">
                    <span className="text-[#64748B] dark:text-[#8D9CB8]">Peak VRAM</span>
                    <span className="font-mono text-[11px] text-[#1C2434] dark:text-white">
                      {activeProduct?.reconstructionTelemetry?.peak_vram_mb
                        ? `${activeProduct.reconstructionTelemetry.peak_vram_mb} MB`
                        : 'Not measured'}
                    </span>
                  </div>
                </div>
                {Array.isArray(activeProduct?.qaWarnings) && activeProduct.qaWarnings.length > 0 && (
                  <div className="p-2.5 rounded-xl bg-amber-50 dark:bg-amber-950/40 border border-amber-200 dark:border-amber-800 text-[11px] text-amber-800 dark:text-amber-300 space-y-1">
                    <div className="font-bold">Mesh QA Notices:</div>
                    {activeProduct.qaWarnings.map((w, idx) => (
                      <div key={idx}>• {w}</div>
                    ))}
                  </div>
                )}

                {activeModelUrl && (
                  <div className="space-y-2 mt-2">
                    <button
                      type="button"
                      onClick={() => setShowCleanupModal(true)}
                      className="w-full flex items-center justify-center gap-2 p-2 rounded-xl font-semibold text-xs text-indigo-700 dark:text-indigo-300 bg-indigo-50 hover:bg-indigo-100 dark:bg-indigo-950/50 dark:hover:bg-indigo-900/50 border border-indigo-200 dark:border-indigo-800 transition-colors cursor-pointer"
                    >
                      <Scissors className="w-3.5 h-3.5" />
                      <span>Inspect Input Cleanup (Before / After)</span>
                    </button>
                    <button
                      onClick={handleProceedToApproval}
                      className="w-full flex items-center justify-center gap-2 p-2.5 rounded-xl font-bold text-xs text-white bg-emerald-600 hover:bg-emerald-500 shadow-md shadow-emerald-600/25 transition-all cursor-pointer"
                    >
                      <ShieldCheck className="w-4 h-4" />
                      <span>Proceed to 3D Approval</span>
                      <ArrowRight className="w-3.5 h-3.5" />
                    </button>
                  </div>
                )}
              </div>
            )}
          </div>
        </div>
      </div>

      {/* 3. Footer Navigation */}
      <div className="flex items-center justify-between pt-4 border-t border-[#E2E8F0] dark:border-[#1E2C52]">
        <button
          onClick={() => setCurrentStage(2)}
          className="flex items-center gap-2 px-4 py-2 text-xs font-semibold text-[#64748B] dark:text-[#8D9CB8] bg-white dark:bg-[#131E3D] hover:bg-[#F1F5F9] dark:hover:bg-[#172449] border border-[#CBD5E1] dark:border-[#1E2C52] rounded-xl transition-colors cursor-pointer"
        >
          <ArrowLeft className="w-3.5 h-3.5" />
          <span>Back to Image Approval</span>
        </button>

        <button
          onClick={handleProceedToApproval}
          disabled={!activeModelUrl || isBusy}
          className={`flex items-center gap-2 px-6 py-2.5 text-xs font-bold rounded-xl shadow-md transition-all ${
            activeModelUrl && !isBusy
              ? 'text-white bg-emerald-600 hover:bg-emerald-500 shadow-emerald-600/30 hover:scale-[1.02] active:scale-[0.98] ring-2 ring-emerald-400/30 cursor-pointer'
              : 'text-[#94A3B8] dark:text-[#475569] bg-[#E2E8F0] dark:bg-[#1E2C52] cursor-not-allowed shadow-none'
          }`}
        >
          <ShieldCheck className="w-4 h-4" />
          <span>Proceed to 3D Approval Validation</span>
          <ArrowRight className="w-3.5 h-3.5" />
        </button>
      </div>

      <ResearchResultsModal
        isOpen={showResearchModal}
        onClose={() => setShowResearchModal(false)}
        title="Product Research & Reconstruction Inputs"
        workflowLabel={isMultiView ? 'WORKFLOW 4 • PIXAL3D-MV' : 'STAGE 3 • PIXAL3D'}
        productId={activeProduct?.id}
        productName={activeProduct?.name}
        jobId={activeResearchJob?.job_id || activeProduct?.id}
        isJobRunning={Boolean(activeResearchJob && ['QUEUED', 'RUNNING'].includes(String(activeResearchJob.status || '').toUpperCase()))}
        passedReferences={mvEligibleViews.length > 0 ? mvEligibleViews : (selectedRef ? [selectedRef] : [])}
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
        title="3D Reconstruction Input Cleanup & Finalized References"
        workflowLabel={isMultiView ? 'PIXAL3D-MV' : 'PIXAL3D SV'}
        productName={activeProduct?.name || ''}
        finalizedReferences={mvEligibleViews.length > 0 ? mvEligibleViews : (selectedRef ? [selectedRef] : [])}
        cleanupComparisons={
          activeProduct?.cleanupComparisons?.length
            ? activeProduct.cleanupComparisons
            : (activeProduct?.cleanupPreview ? [activeProduct.cleanupPreview] : [])
        }
      />
    </div>
  );
}
