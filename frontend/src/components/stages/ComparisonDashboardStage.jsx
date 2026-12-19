import React, { useState, useEffect } from 'react';
import { useProducts } from '../../context/productContextCore';
import { downloadPipelineReport } from '../../services/reportGenerator';
import { summarizeAutomatedRunOutcomes } from '../../utils/automatedRunner';
import { validateMultiViewSet } from '../../utils/workflowPayloads';
import { resolveAssetUrl, sanitizeDownloadFilename } from '../../utils/urlUtils';
import ThreeCADViewer from '../viewport/ThreeCADViewer';
import ExecutionTimerBadge from '../common/ExecutionTimerBadge';
import ResearchResultsModal from '../research/ResearchResultsModal';
import CleanupComparisonModal from '../common/CleanupComparisonModal';
import ReconstructionLoader from '../common/ReconstructionLoader';
import { formatDurationSec } from '../../hooks/useJobTimer';
import {
  Search,
  Box,
  Layers,
  ArrowLeft,
  RotateCw,
  CheckCircle,
  XCircle,
  Clock,
  Download,
  AlertTriangle,
  Play,
  FileText,
  ChevronLeft,
  ChevronRight,
  Scissors,
} from 'lucide-react';

const resolveImageUrl = (imgUrl) => resolveAssetUrl(imgUrl);

const OverallElapsedTimer = React.memo(function OverallElapsedTimer({ isRunning, startedAt, totalDurationSec }) {
  const [nowMs, setNowMs] = useState(() => Date.now());
  useEffect(() => {
    if (!isRunning || !startedAt) return undefined;
    const id = setInterval(() => setNowMs(Date.now()), 500);
    return () => clearInterval(id);
  }, [isRunning, startedAt]);

  const sec = isRunning && startedAt ? Math.max(0, (nowMs - startedAt) / 1000) : totalDurationSec;
  return (
    <div className="flex items-center gap-2 text-xs font-mono font-semibold text-brand-600 dark:text-brand-400 bg-white/60 dark:bg-slate-900/60 px-3 py-1.5 rounded-lg border border-brand-500/20">
      <Clock className="w-3.5 h-3.5 animate-pulse" />
      <span>Overall Elapsed: {formatDurationSec(sec)} • GPU-Sequential Safe Queue</span>
    </div>
  );
});

export default function ComparisonDashboardStage() {
  const {
    activeProduct,
    activeResearchJob,
    updateActiveProduct,
    setCurrentStage,
    setWorkflowMode,
    setPipelineMode,
    automatedRunState,
    runAutomatedFourWorkflows,
    runSingleAutomatedWorkflow,
    addNotification
  } = useProducts();

  const handlePickReference = (img) => {
    if (!img) return;
    updateActiveProduct({
      selected_reference: img,
      best_reference: img,
      is_manual_selection: true
    });
    if (addNotification) {
      addNotification(`🎯 Picked "${img.angle || img.title || 'Selected View'}" as primary reference for 3D model!`, 'success');
    }
  };

  const [selectedZoomImage, setSelectedZoomImage] = useState(null);
  const [researchModalWf, setResearchModalWf] = useState(null);
  const [cleanupModalWf, setCleanupModalWf] = useState(null);
  const [manualTab, setManualTab] = useState(null);
  const [genMvSelectionByProduct, setGenMvSelectionByProduct] = useState({});
  const [showWf4GenPicker, setShowWf4GenPicker] = useState(false);

  useEffect(() => {
    setResearchModalWf(null);
    setCleanupModalWf(null);
    setShowWf4GenPicker(false);
    setManualTab(null);
  }, [activeProduct?.id]);

  const scopedRun = (!automatedRunState?.activeProductId || automatedRunState.activeProductId === activeProduct?.id)
    ? automatedRunState
    : {
        isRunning: false,
        currentStep: 0,
        totalDurationSec: activeProduct?.automatedRunMeta?.totalDurationSec || 0,
        startedAt: activeProduct?.automatedRunMeta?.startedAt || null,
        backendUnreachable: false,
        backendError: null,
        workflows: activeProduct?.automatedResults || automatedRunState.workflows,
      };
  const { isRunning, currentStep, totalDurationSec, startedAt, backendUnreachable, backendError, workflows } = scopedRun;
  const wf1 = workflows.wf1 || {};
  const wf2 = workflows.wf2 || {};
  const wf3 = workflows.wf3 || {};
  const wf4 = workflows.wf4 || {};
  const wf5 = workflows.wf5 || {};

  const prodKey = activeProduct?.id || '__default__';
  const availableGeneratedViews = React.useMemo(() => {
    const tagged = [];
    const seenIds = new Set();
    const pushList = (list, origin) => {
      if (!Array.isArray(list)) return;
      for (const item of list) {
        if (!item?.url) continue;
        const vid = item.id || `${origin}-${item.viewpoint || item.angle || tagged.length}`;
        if (seenIds.has(vid)) continue;
        seenIds.add(vid);
        tagged.push({ ...item, id: vid, is_generated: true, _genOrigin: origin });
      }
    };
    pushList(wf2?.views, 'WF2');
    pushList(activeProduct?.wf2GeneratedViews, 'WF2');
    pushList(wf1?.views, 'WF1');
    pushList(activeProduct?.generatedViews, 'WF1');
    return tagged;
  }, [wf1?.views, wf2?.views, activeProduct?.wf2GeneratedViews, activeProduct?.generatedViews]);

  const defaultGenMvIds = React.useMemo(() => {
    const primarySource = (Array.isArray(wf2?.views) && wf2.views.length >= 2)
      ? wf2.views
      : (Array.isArray(wf1?.views) && wf1.views.length >= 2
          ? wf1.views
          : availableGeneratedViews);
    const usable = (primarySource || []).filter(
      (v) => v?.id && String(v.quality_gate_status || '').toUpperCase() !== 'REJECTED'
    );
    const picked = [];
    for (const idx of [0, 1, 2, 4, 3, 5]) {
      if (usable[idx] && picked.length < 4) picked.push(usable[idx].id);
    }
    return picked;
  }, [wf1?.views, wf2?.views, availableGeneratedViews]);

  const selectedGenMvIds = genMvSelectionByProduct[prodKey] ?? defaultGenMvIds;

  const toggleGenMvSelection = (viewObj) => {
    if (!viewObj?.id || String(viewObj.quality_gate_status || '').toUpperCase() === 'REJECTED') return;
    setGenMvSelectionByProduct((prev) => {
      const current = prev[prodKey] ?? defaultGenMvIds;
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

  const selectedGenMvViews = React.useMemo(() => {
    const byId = new Map(availableGeneratedViews.map((v) => [v.id, v]));
    return selectedGenMvIds
      .map((id) => byId.get(id))
      .filter(Boolean)
      .map((v) => ({ ...v, synthetic_opt_in_confirmed: true }));
  }, [availableGeneratedViews, selectedGenMvIds]);

  const genMvReadiness = React.useMemo(() => {
    if (selectedGenMvViews.length === 0) return null;
    return validateMultiViewSet(selectedGenMvViews, { allowGeneratedViews: true });
  }, [selectedGenMvViews]);

  const handleRunWf4WithGeneratedViews = () => {
    if (!genMvReadiness?.ready || selectedGenMvViews.length < 2) {
      if (addNotification) {
        addNotification(genMvReadiness?.summary_message || 'Select 2 to 4 non-rejected generated views for Multi-View 3D.', 'warning');
      }
      return;
    }
    const ordered = genMvReadiness.ordered_views.map((v) => ({
      ...v,
      synthetic_opt_in_confirmed: true,
    }));
    const updatedProd = {
      ...activeProduct,
      workflowMode: 'multiview_explicit',
      pipelineMode: 'automated',
      allow_generated_views: true,
      allow_single_view_fallback: false,
      selected_references: ordered,
      approved_views: ordered,
      best_reference: ordered[0],
      selected_reference: ordered[0],
    };
    setShowWf4GenPicker(false);
    setManualTab('wf4');
    updateActiveProduct(updatedProd);
    runSingleAutomatedWorkflow('wf4', updatedProd);
  };

  const handleApplyManualResearchPick = (pickedList, modalResearchMeta = {}) => {
    if (!Array.isArray(pickedList) || pickedList.length === 0) return;
    if (researchModalWf === 'wf2') {
      const anchor = pickedList[0];
      const scrapedPool = (
        wf2.scrapedImages?.length
          ? wf2.scrapedImages
          : (activeProduct?.scrapedImages?.length
              ? activeProduct.scrapedImages
              : [...(modalResearchMeta.verified || []), ...(modalResearchMeta.uncertain || [])])
      );
      const updatedProd = {
        ...activeProduct,
        selected_reference: anchor,
        best_reference: anchor,
        is_manual_selection: true,
        reuse_existing_research: scrapedPool.length > 0,
        override_anchor: anchor,
        researchJobId: wf2.researchJobId || activeResearchJob?.job_id || activeProduct?.id,
        researchDurationSec: wf2.researchDurationSec || activeProduct?.research_duration_sec || 0,
        scrapedImages: scrapedPool,
      };
      setManualTab('wf2');
      updateActiveProduct({ selected_reference: anchor, best_reference: anchor, is_manual_selection: true });
      runSingleAutomatedWorkflow('wf2', updatedProd);
      if (addNotification) {
        addNotification(`Running WF2 Zero123++ on manually picked anchor "${anchor.title || anchor.view || 'Candidate'}".`, 'info');
      }
      return;
    }

    if (researchModalWf === 'wf4') {
      const ordered = pickedList.slice(0, 4).map((v) => ({
        ...v,
        is_generated: false,
        is_manual_selection: true,
      }));
      const updatedProd = {
        ...activeProduct,
        workflowMode: 'multiview_explicit',
        pipelineMode: 'automated',
        manual_multiview_override: true,
        allow_generated_views: false,
        allow_single_view_fallback: false,
        selected_references: ordered,
        approved_views: ordered,
        best_reference: ordered[0],
        selected_reference: ordered[0],
      };
      setManualTab('wf4');
      updateActiveProduct(updatedProd);
      runSingleAutomatedWorkflow('wf4', updatedProd);
      if (addNotification) {
        addNotification(`Running WF4 Pixal3D-MV with ${ordered.length} manually picked scraped views.`, 'info');
      }
    }
  };

  const activeTab = manualTab || (isRunning && currentStep >= 1 && currentStep <= 5 ? `wf${currentStep}` : 'wf1');
  const workflowOrder = ['wf1', 'wf2', 'wf3', 'wf4', 'wf5'];
  const activeTabIdx = Math.max(0, workflowOrder.indexOf(activeTab));

  const hasStoredResearch = Boolean(
    wf2.researchJobId ||
    wf4.researchJobId ||
    activeResearchJob?.job_id ||
    (activeProduct?.verifiedImages?.length || 0) > 0 ||
    (activeProduct?.scrapedImages?.length || 0) > 0 ||
    (activeProduct?.rejectedImages?.length || 0) > 0 ||
    (activeProduct?.uncertainImages?.length || 0) > 0
  );

  const handleRunAll = () => {
    setManualTab(null);
    runAutomatedFourWorkflows(activeProduct);
  };

  const handleDownloadReport = () => {
    downloadPipelineReport({
      product: activeProduct,
      workflowMode: activeProduct?.workflowMode || 'img23d_scraped',
      pipelineMode: 'automated',
      automatedRunState,
      validationResult: activeProduct?.validationResult,
      renderedViews: activeProduct?.renderedViews
    });
  };

  const outcomeSummary = summarizeAutomatedRunOutcomes(workflows, totalDurationSec, {
    backendUnreachable,
    backendError
  });
  const completedCount = outcomeSummary.succeeded;
  const failedCount = outcomeSummary.failed;

  return (
    <div className="max-w-6xl mx-auto p-4 md:p-6 space-y-4">
      
      {/* 1. Minimalist Workspace Header */}
      <div className="tailadmin-card px-5 py-4 bg-white dark:bg-[#12151D] space-y-3">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div className="flex items-center gap-3 min-w-0">
            <button
              onClick={() => setCurrentStage(0)}
              className="flex items-center gap-1.5 px-2.5 py-1.5 rounded-lg text-xs font-medium bg-[#F4F4F5] hover:bg-[#E4E4E7] dark:bg-white/[0.06] dark:hover:bg-white/10 text-[#09090B] dark:text-zinc-200 transition-colors cursor-pointer"
            >
              <ArrowLeft className="w-3.5 h-3.5" />
              <span>Inputs</span>
            </button>
            <div className="min-w-0">
              <h1 className="text-sm font-semibold text-[#09090B] dark:text-white truncate">
                {activeProduct?.name || 'Active Product'}
              </h1>
              <p className="text-[11px] font-mono text-[#71717A] dark:text-[#9CA3AF]">
                {activeProduct?.modelNumber || activeProduct?.id}
              </p>
            </div>
          </div>

          <div className="flex items-center gap-2">
            <button
              onClick={handleDownloadReport}
              className="flex items-center gap-1.5 px-3 py-1.5 rounded-lg text-xs font-medium text-[#09090B] dark:text-zinc-200 bg-white dark:bg-[#161922] hover:bg-[#F4F4F5] dark:hover:bg-white/[0.06] border border-[#E4E4E7] dark:border-white/[0.1] transition-colors cursor-pointer"
              title="Download pipeline report"
            >
              <FileText className="w-3.5 h-3.5 text-[#71717A]" />
              <span>Report</span>
            </button>

            <button
              onClick={handleRunAll}
              disabled={isRunning}
              className="flex items-center gap-1.5 px-3.5 py-1.5 rounded-lg text-xs font-medium text-white dark:text-[#09090B] bg-[#09090B] hover:bg-[#27272A] dark:bg-white dark:hover:bg-[#E4E4E7] disabled:opacity-50 transition-colors cursor-pointer"
            >
              <RotateCw className={`w-3.5 h-3.5 ${isRunning ? 'animate-spin' : ''}`} />
              <span>{isRunning ? 'Running...' : 'Run All 5'}</span>
            </button>
          </div>
        </div>

        {/* Inline Status Notice (only rendered when active or outcome exists) */}
        {(isRunning || backendUnreachable || completedCount > 0 || failedCount > 0 || outcomeSummary.paused > 0) && (
          <div className="pt-2.5 border-t border-[#E4E4E7] dark:border-white/[0.08] flex flex-wrap items-center justify-between gap-2 text-xs">
            {isRunning ? (
              <>
                <span className="inline-flex items-center gap-2 font-medium text-brand-600 dark:text-brand-400">
                  <span className="w-2 h-2 rounded-full bg-brand-500 animate-ping" />
                  <span>
                    Step {currentStep}/5 ·{' '}
                    {currentStep === 1 && 'Zero123++ Direct Views'}
                    {currentStep === 2 && 'Research + Zero123++'}
                    {currentStep === 3 && 'Single-View 3D'}
                    {currentStep === 4 && 'Multi-View 3D'}
                    {currentStep === 5 && '3D Snapshots → Multi-View 3D'}
                  </span>
                </span>
                <OverallElapsedTimer
                  isRunning={isRunning}
                  startedAt={startedAt}
                  totalDurationSec={totalDurationSec}
                />
              </>
            ) : backendUnreachable ? (
              <span className="inline-flex items-center gap-1.5 font-medium text-rose-600 dark:text-rose-400">
                <XCircle className="w-3.5 h-3.5" />
                <span>Backend unreachable ({backendError || 'localhost:5000'})</span>
              </span>
            ) : (
              <>
                <span className="text-[#71717A] dark:text-[#9CA3AF]">
                  <strong className="text-[#09090B] dark:text-white">{outcomeSummary.succeeded}</strong> completed
                  {failedCount > 0 ? ` · ${failedCount} failed` : ''}
                  {outcomeSummary.paused > 0 ? ` · ${outcomeSummary.paused} paused` : ''}
                </span>
                {totalDurationSec > 0 && (
                  <span className="font-mono text-[11px] text-[#71717A]">
                    Total {totalDurationSec}s
                  </span>
                )}
              </>
            )}
          </div>
        )}
      </div>

      {/* 2. Clean 5-Workflow Tabs */}
      <div className="flex items-center gap-2">
        <div className="grid grid-cols-2 lg:grid-cols-5 gap-1.5 flex-1 p-1 rounded-xl bg-white dark:bg-[#12151D] border border-[#E4E4E7] dark:border-white/[0.08]">
          {[
            { key: 'wf1', num: 'WF1', title: 'Direct Views', wfObj: wf1 },
            { key: 'wf2', num: 'WF2', title: 'Scraped Views', wfObj: wf2 },
            { key: 'wf3', num: 'WF3', title: 'Single 3D', wfObj: wf3 },
            { key: 'wf4', num: 'WF4', title: 'Multi-View', wfObj: wf4 },
            { key: 'wf5', num: 'WF5', title: '3D → MV 3D', wfObj: wf5 },
          ].map((item) => {
            const st = item.wfObj?.status || 'IDLE';
            const isSelectedTab = activeTab === item.key;
            return (
              <button
                key={item.key}
                type="button"
                data-testid={`showcase-tab-${item.key}`}
                onClick={() => setManualTab(item.key)}
                className={`text-left px-2.5 py-2 rounded-lg transition-colors cursor-pointer flex items-center justify-between gap-1.5 ${
                  isSelectedTab
                    ? 'bg-[#F4F4F5] dark:bg-white/[0.08] text-[#09090B] dark:text-white'
                    : 'text-[#71717A] dark:text-[#9CA3AF] hover:text-[#09090B] dark:hover:text-white hover:bg-[#F8F9FB] dark:hover:bg-white/[0.04]'
                }`}
              >
                <div className="min-w-0 flex items-center gap-1.5">
                  <span
                    className={`w-1.5 h-1.5 rounded-full flex-shrink-0 ${
                      st === 'COMPLETED'
                        ? 'bg-emerald-500'
                        : st === 'RUNNING'
                        ? 'bg-brand-500 animate-ping'
                        : st === 'PAUSED' || st === 'INSUFFICIENT_VIEWS'
                        ? 'bg-amber-500'
                        : st === 'FAILED'
                        ? 'bg-rose-500'
                        : 'bg-[#D4D4D8] dark:bg-zinc-600'
                    }`}
                  />
                  <span className="text-xs font-medium truncate">
                    {item.num} · {item.title}
                  </span>
                </div>
                {item.wfObj?.durationSec > 0 && (
                  <span className="text-[10px] font-mono opacity-75 flex-shrink-0">
                    {item.wfObj.durationSec}s
                  </span>
                )}
              </button>
            );
          })}
        </div>

        <div className="hidden sm:flex items-center gap-1 flex-shrink-0">
          <button
            type="button"
            onClick={() => setManualTab(workflowOrder[Math.max(0, activeTabIdx - 1)])}
            disabled={activeTabIdx <= 0}
            className="p-2 rounded-lg border border-[#E4E4E7] dark:border-white/[0.08] bg-white dark:bg-[#12151D] text-[#71717A] hover:text-[#09090B] dark:hover:text-white disabled:opacity-40 cursor-pointer"
            title="Previous workflow"
          >
            <ChevronLeft className="w-4 h-4" />
          </button>
          <button
            type="button"
            onClick={() => setManualTab(workflowOrder[Math.min(workflowOrder.length - 1, activeTabIdx + 1)])}
            disabled={activeTabIdx >= workflowOrder.length - 1}
            className="p-2 rounded-lg border border-[#E4E4E7] dark:border-white/[0.08] bg-white dark:bg-[#12151D] text-[#71717A] hover:text-[#09090B] dark:hover:text-white disabled:opacity-40 cursor-pointer"
            title="Next workflow"
          >
            <ChevronRight className="w-4 h-4" />
          </button>
        </div>
      </div>

      {/* Focused Single-Workflow Display (1-by-1 Showcase) */}
      <div className="space-y-4">

        {/* ============================================================== */}
        {/* CARD 1: Image → Image Without Scraping                         */}
        {/* ============================================================== */}
        {activeTab === 'wf1' && (
        <div className="tailadmin-card p-5 bg-white dark:bg-[#12151D] flex flex-col justify-between">
          <div>
            <div className="flex items-center justify-between gap-2 mb-3">
              <div>
                <h2 className="text-sm font-semibold text-[#09090B] dark:text-white">
                  WF1 · Image → Image (Direct)
                </h2>
                <p className="text-[11px] text-[#71717A] dark:text-[#9CA3AF]">
                  Single photo → Zero123++ (6 angles)
                </p>
              </div>
              <div className="flex items-center gap-2 text-[11px] font-mono text-[#71717A]">
                {wf1.durationSec > 0 && <span>{wf1.durationSec}s</span>}
                <span className={`px-2 py-0.5 rounded-md font-sans font-medium border ${
                  wf1.status === 'COMPLETED'
                    ? 'text-emerald-600 dark:text-emerald-400 border-emerald-500/20 bg-emerald-500/10'
                    : wf1.status === 'RUNNING'
                    ? 'text-brand-600 dark:text-brand-400 border-brand-500/20 bg-brand-500/10'
                    : wf1.status === 'FAILED'
                    ? 'text-rose-600 dark:text-rose-400 border-rose-500/20 bg-rose-500/10'
                    : 'text-[#71717A] border-[#E4E4E7] dark:border-white/10'
                }`}>
                  {wf1.status}
                </span>
              </div>
            </div>

            {/* Content Display */}
            <div className="min-h-[260px] rounded-xl bg-slate-50 dark:bg-[#0B1120] border border-slate-200 dark:border-slate-800/80 p-3 flex flex-col justify-center">
              {wf1.status === 'RUNNING' ? (
                <div className="text-center py-10 space-y-3">
                  <div className="w-10 h-10 mx-auto rounded-full border-2 border-brand-500 border-t-transparent animate-spin"></div>
                  <p className="text-xs font-bold text-slate-800 dark:text-slate-200">
                    Zero123++ Diffusion Generating 6 Views...
                  </p>
                  <p className="text-[11px] text-slate-500 font-mono">
                    30 steps flow matching • GPU ~3.8 GB VRAM
                  </p>
                  <ExecutionTimerBadge
                    compact
                    job={wf1.job}
                    statusOverride={wf1.status}
                    fallbackDurationSec={wf1.durationSec}
                    className="max-w-sm mx-auto text-left"
                  />
                </div>
              ) : wf1.views && wf1.views.length > 0 ? (
                <div className="space-y-2">
                  <div className="flex items-center justify-between text-[11px] text-slate-500 px-1">
                    <span>Generated 6 Canonical Viewpoints (click &quot;+ MV&quot; to use in 3D)</span>
                    <span className="font-mono text-indigo-500 font-semibold">Zero123++ v1.2</span>
                  </div>
                  <div className="grid grid-cols-3 gap-2">
                    {wf1.views.map((v, i) => {
                      const mvIdx = selectedGenMvIds.indexOf(v.id);
                      const inMv = mvIdx !== -1;
                      const isGateRejected = String(v.quality_gate_status || '').toUpperCase() === 'REJECTED';
                      return (
                        <div
                          key={v.id || i}
                          onClick={() => setSelectedZoomImage(v.url)}
                          className={`group relative rounded-lg overflow-hidden border bg-white dark:bg-slate-900 cursor-pointer aspect-square ${
                            inMv
                              ? 'border-emerald-500 ring-2 ring-emerald-500/40'
                              : 'border-slate-200 dark:border-slate-700'
                          }`}
                        >
                          <img
                            src={resolveImageUrl(v.url)}
                            alt={v.angle || `View ${i + 1}`}
                            className="w-full h-full object-contain p-1 group-hover:scale-105 transition-transform"
                          />
                          {!isGateRejected && (
                            <button
                              type="button"
                              onClick={(e) => {
                                e.stopPropagation();
                                toggleGenMvSelection({ ...v, is_generated: true });
                              }}
                              className={`absolute top-1 right-1 px-1.5 py-0.5 rounded text-[8px] font-mono font-bold cursor-pointer ${
                                inMv ? 'bg-emerald-600 text-white' : 'bg-black/70 text-slate-200 hover:bg-emerald-600'
                              }`}
                              title="Select this view for Multi-View 3D (WF4)"
                            >
                              {inMv ? `MV #${mvIdx + 1}` : '+ MV'}
                            </button>
                          )}
                          <span className="absolute bottom-1 right-1 px-1.5 py-0.5 rounded text-[9px] font-mono font-bold bg-black/75 text-white">
                            {v.azimuth !== undefined ? `${v.azimuth}°` : v.angle}
                          </span>
                        </div>
                      );
                    })}
                  </div>
                  {selectedGenMvViews.length >= 2 && (
                    <div className="flex flex-wrap items-center justify-between gap-2 pt-2 px-2.5 py-2 rounded-lg bg-emerald-500/10 border border-emerald-500/30 text-[11px]">
                      <span className="font-semibold text-emerald-700 dark:text-emerald-300">
                        {selectedGenMvViews.length} generated views selected for Multi-View 3D
                      </span>
                      <button
                        type="button"
                        disabled={isRunning || !genMvReadiness?.ready}
                        onClick={handleRunWf4WithGeneratedViews}
                        className="px-2.5 py-1 rounded-md text-[11px] font-bold bg-emerald-600 hover:bg-emerald-700 disabled:opacity-50 text-white cursor-pointer"
                      >
                        Send to WF4 Multi-View 3D →
                      </button>
                    </div>
                  )}
                </div>
              ) : wf1.status === 'FAILED' ? (
                <div className="p-4 text-center space-y-2">
                  <XCircle className="w-8 h-8 text-rose-500 mx-auto" />
                  <p className="text-xs font-bold text-rose-600 dark:text-rose-400">Generation Failed</p>
                  <p className="text-[11px] text-slate-500 font-mono max-h-20 overflow-y-auto">{wf1.error}</p>
                </div>
              ) : (
                <div className="text-center py-12 text-slate-400 space-y-2">
                  <Layers className="w-8 h-8 mx-auto opacity-40" />
                  <p className="text-xs">Workflow 1 Pending Execution</p>
                </div>
              )}
            </div>
          </div>

          {/* Footer Controls */}
          <div className="mt-4 pt-3 border-t border-[#E4E4E7] dark:border-white/[0.08] flex flex-wrap items-center justify-between gap-2">
            <span className="text-[11px] font-mono text-[#71717A]">Zero123++</span>
            <div className="flex items-center gap-2">
              {(wf1.cleanupPreview || activeProduct?.generatedViewsCleanupPreview || wf1.status === 'COMPLETED') && (
                <button
                  type="button"
                  onClick={() => setCleanupModalWf('wf1')}
                  className="px-2.5 py-1.5 rounded-lg text-xs font-medium bg-[#F4F4F5] hover:bg-[#E4E4E7] dark:bg-white/[0.06] dark:hover:bg-white/10 text-[#09090B] dark:text-zinc-200 flex items-center gap-1 cursor-pointer"
                >
                  <Scissors className="w-3 h-3 text-[#71717A]" />
                  <span>Cleanup</span>
                </button>
              )}
              <button
                onClick={() => runSingleAutomatedWorkflow('wf1', activeProduct)}
                disabled={isRunning}
                className="px-3 py-1.5 rounded-lg text-xs font-medium bg-[#09090B] hover:bg-[#27272A] dark:bg-white dark:hover:bg-[#E4E4E7] text-white dark:text-[#09090B] disabled:opacity-50 transition-colors flex items-center gap-1.5 cursor-pointer"
              >
                <Play className="w-3 h-3" />
                <span>Run WF1</span>
              </button>
            </div>
          </div>
        </div>
        )}

        {/* ============================================================== */}
        {/* CARD 2: Image → Image With Scraping                            */}
        {/* ============================================================== */}
        {activeTab === 'wf2' && (
        <div className="tailadmin-card p-5 bg-white dark:bg-[#12151D] flex flex-col justify-between">
          <div>
            <div className="flex items-center justify-between gap-2 mb-3">
              <div>
                <h2 className="text-sm font-semibold text-[#09090B] dark:text-white">
                  WF2 · Image → Image (Scraped)
                </h2>
                <p className="text-[11px] text-[#71717A] dark:text-[#9CA3AF]">
                  Web search anchor → Zero123++ (6 angles)
                </p>
              </div>
              <div className="flex items-center gap-2 text-[11px] font-mono text-[#71717A]">
                {wf2.durationSec > 0 && <span>{wf2.durationSec}s</span>}
                <span className={`px-2 py-0.5 rounded-md font-sans font-medium border ${
                  wf2.status === 'COMPLETED'
                    ? 'text-emerald-600 dark:text-emerald-400 border-emerald-500/20 bg-emerald-500/10'
                    : wf2.status === 'RUNNING'
                    ? 'text-brand-600 dark:text-brand-400 border-brand-500/20 bg-brand-500/10'
                    : wf2.status === 'PAUSED'
                    ? 'text-amber-600 dark:text-amber-400 border-amber-500/20 bg-amber-500/10'
                    : (wf2.status === 'FAILED' || wf2.status === 'INTERRUPTED' || wf2.status === 'DISCONNECTED')
                    ? 'text-rose-600 dark:text-rose-400 border-rose-500/20 bg-rose-500/10'
                    : 'text-[#71717A] border-[#E4E4E7] dark:border-white/10'
                }`}>
                  {wf2.status}
                </span>
              </div>
            </div>

            {/* Content Display */}
            <div className="min-h-[260px] rounded-xl bg-slate-50 dark:bg-[#0B1120] border border-slate-200 dark:border-slate-800/80 p-3 flex flex-col justify-center">
              {wf2.status === 'RUNNING' ? (
                <div className="text-center py-10 space-y-3">
                  <div className="w-10 h-10 mx-auto rounded-full border-2 border-amber-500 border-t-transparent animate-spin"></div>
                  <p className="text-xs font-bold text-slate-800 dark:text-slate-200">
                    {wf2.current_phase || 'Searching & Synthesizing Authentic References...'}
                  </p>
                  <div className="w-48 mx-auto bg-slate-200 dark:bg-slate-700 h-2 rounded-full overflow-hidden">
                    <div
                      className="bg-amber-500 h-full transition-all duration-300"
                      style={{ width: `${wf2.progress || 25}%` }}
                    ></div>
                  </div>
                  <p className="text-[11px] text-slate-500 font-mono">
                    Research → Anchor Q1 Gate → Zero123++
                  </p>
                  <ExecutionTimerBadge
                    compact
                    job={wf2.generationJob || wf2.researchJob}
                    statusOverride={wf2.status}
                    fallbackDurationSec={wf2.durationSec}
                    className="max-w-sm mx-auto text-left"
                  />
                </div>
              ) : wf2.status === 'PAUSED' ? (
                <div className="p-5 text-center space-y-3" data-testid="wf2-paused-card">
                  <AlertTriangle className="w-8 h-8 text-amber-500 mx-auto" />
                  <p className="text-xs font-bold text-amber-700 dark:text-amber-300">
                    WF2 Paused — No Eligible Verified Photographic Anchor Found
                  </p>
                  <p className="text-[11px] text-slate-600 dark:text-slate-300 max-w-md mx-auto">
                    {wf2.pauseReason || wf2.error}
                  </p>
                  <div className="flex items-center justify-center gap-2 pt-1">
                    <button
                      type="button"
                      onClick={() => setCurrentStage(1)}
                      className="px-3 py-1.5 rounded-lg text-xs font-semibold bg-brand-600 hover:bg-brand-700 text-white cursor-pointer"
                    >
                      Select / Override Anchor in Stage 1
                    </button>
                  </div>
                </div>
              ) : Array.isArray(wf2.views) && wf2.views.length > 0 ? (
                <div className="space-y-3">
                  <div className="flex items-center justify-between text-[11px] text-slate-500 px-1">
                    <span>
                      Synthesized <strong className="text-emerald-500">{wf2.views.length} Canonical Views</strong> (click &quot;+ MV&quot; to use in 3D)
                    </span>
                    <span className="font-mono text-amber-500 font-semibold">
                      Seed {wf2.qualitySummary?.seed ?? 42} • {wf2.qualitySummary?.profile_id || 'balanced_baseline_v1'}
                    </span>
                  </div>

                  <div className="grid grid-cols-3 gap-2">
                    {wf2.views.map((v, i) => {
                      const mvIdx = selectedGenMvIds.indexOf(v.id);
                      const inMv = mvIdx !== -1;
                      const isGateRejected = String(v.quality_gate_status || '').toUpperCase() === 'REJECTED';
                      return (
                        <div
                          key={v.id || i}
                          onClick={() => setSelectedZoomImage(v.url)}
                          className={`group relative rounded-lg overflow-hidden border bg-white dark:bg-slate-900 cursor-pointer aspect-square ${
                            inMv
                              ? 'border-emerald-500 ring-2 ring-emerald-500/40'
                              : 'border-slate-200 dark:border-slate-700'
                          }`}
                        >
                          <img
                            src={resolveImageUrl(v.url)}
                            alt={v.intended_viewpoint || v.angle || `View ${i + 1}`}
                            className="w-full h-full object-contain p-1 group-hover:scale-105 transition-transform"
                          />
                          {v.quality_gate_status && (
                            <span className={`absolute top-1 left-1 px-1 py-0.5 rounded text-[8px] font-mono font-bold ${
                              v.quality_gate_status === 'ACCEPTED'
                                ? 'bg-emerald-600 text-white'
                                : v.quality_gate_status === 'REJECTED'
                                ? 'bg-rose-600 text-white'
                                : 'bg-amber-600 text-white'
                            }`}>
                              {v.quality_gate_status}
                            </span>
                          )}
                          {!isGateRejected && (
                            <button
                              type="button"
                              onClick={(e) => {
                                e.stopPropagation();
                                toggleGenMvSelection({ ...v, is_generated: true });
                              }}
                              className={`absolute top-1 right-1 px-1.5 py-0.5 rounded text-[8px] font-mono font-bold cursor-pointer ${
                                inMv ? 'bg-emerald-600 text-white' : 'bg-black/70 text-slate-200 hover:bg-emerald-600'
                              }`}
                              title="Select this view for Multi-View 3D (WF4)"
                            >
                              {inMv ? `MV #${mvIdx + 1}` : '+ MV'}
                            </button>
                          )}
                          <span className="absolute bottom-1 right-1 px-1.5 py-0.5 rounded text-[9px] font-mono font-bold bg-black/75 text-white">
                            {v.azimuth !== undefined ? `${v.azimuth}°` : (v.angle || `V${i + 1}`)}
                          </span>
                        </div>
                      );
                    })}
                  </div>
                  {selectedGenMvViews.length >= 2 && (
                    <div className="flex flex-wrap items-center justify-between gap-2 pt-2 px-2.5 py-2 rounded-lg bg-emerald-500/10 border border-emerald-500/30 text-[11px]">
                      <span className="font-semibold text-emerald-700 dark:text-emerald-300">
                        {selectedGenMvViews.length} generated views selected for Multi-View 3D
                      </span>
                      <button
                        type="button"
                        disabled={isRunning || !genMvReadiness?.ready}
                        onClick={handleRunWf4WithGeneratedViews}
                        className="px-2.5 py-1 rounded-md text-[11px] font-bold bg-emerald-600 hover:bg-emerald-700 disabled:opacity-50 text-white cursor-pointer"
                      >
                        Send to WF4 Multi-View 3D →
                      </button>
                    </div>
                  )}
                </div>
              ) : wf2.scrapedImages && wf2.scrapedImages.length > 0 ? (
                <div className="space-y-3">
                  <div className="p-2 rounded-xl bg-amber-500/10 border border-amber-500/25 text-[11px] text-amber-700 dark:text-amber-300 font-semibold">
                    Research complete ({wf2.scrapedImages.length} candidates). Zero123++ synthesis not run yet — run WF2 or select an anchor in Stage 2.
                  </div>

                  <div className="grid grid-cols-3 gap-2.5">
                    {wf2.scrapedImages.slice(0, 6).map((img, i) => {
                      const isSelected = (activeProduct?.selected_reference?.url === img.url || activeProduct?.selected_reference?.id === img.id)
                        || (!activeProduct?.selected_reference?.url && (activeProduct?.best_reference?.url === img.url || i === 0));

                      return (
                        <div
                          key={img.id || i}
                          onClick={() => handlePickReference(img)}
                          className={`group relative rounded-xl overflow-hidden border-2 transition-all cursor-pointer aspect-square ${
                            isSelected
                              ? 'border-emerald-500 shadow-md ring-2 ring-emerald-500/30 bg-emerald-50/10'
                              : 'border-slate-200 dark:border-slate-700 bg-white dark:bg-slate-900 hover:border-amber-400'
                          }`}
                          title={`Click to pick reference (${img.angle || 'Reference'})`}
                        >
                          <img
                            src={resolveImageUrl(img.url)}
                            alt={img.title || `Candidate ${i + 1}`}
                            className="w-full h-full object-contain p-1 group-hover:scale-105 transition-transform"
                          />
                          {isSelected && (
                            <div className="absolute top-1 left-1">
                              <span className="px-1.5 py-0.5 rounded text-[8px] font-mono font-bold bg-emerald-600 text-white shadow-xs flex items-center gap-0.5">
                                <CheckCircle className="w-2.5 h-2.5" />
                                <span>PICKED</span>
                              </span>
                            </div>
                          )}
                          <span className={`absolute bottom-1 right-1 px-1.5 py-0.5 rounded text-[9px] font-mono font-bold ${
                            isSelected ? 'bg-emerald-600 text-white' : 'bg-slate-800/80 text-white'
                          }`}>
                            {img.angle || 'Reference'}
                          </span>
                        </div>
                      );
                    })}
                  </div>
                </div>
              ) : wf2.status === 'FAILED' ? (
                <div className="p-4 text-center space-y-2">
                  <XCircle className="w-8 h-8 text-rose-500 mx-auto" />
                  <p className="text-xs font-bold text-rose-600 dark:text-rose-400">Workflow 2 Failed</p>
                  <p className="text-[11px] text-slate-500 font-mono max-h-20 overflow-y-auto">{wf2.error}</p>
                </div>
              ) : (
                <div className="text-center py-12 text-slate-400 space-y-2">
                  <Search className="w-8 h-8 mx-auto opacity-40" />
                  <p className="text-xs">Workflow 2 Pending Execution</p>
                </div>
              )}
            </div>
          </div>

          {/* Footer Controls */}
          <div className="mt-4 pt-3 border-t border-[#E4E4E7] dark:border-white/[0.08] flex flex-wrap items-center justify-between gap-2">
            <span className="text-[11px] font-mono text-[#71717A]">Research → Zero123++</span>
            <div className="flex flex-wrap items-center gap-2">
              {(wf2.cleanupPreview || wf2.status === 'COMPLETED') && (
                <button
                  type="button"
                  onClick={() => setCleanupModalWf('wf2')}
                  className="px-2.5 py-1.5 rounded-lg text-xs font-medium bg-[#F4F4F5] hover:bg-[#E4E4E7] dark:bg-white/[0.06] dark:hover:bg-white/10 text-[#09090B] dark:text-zinc-200 flex items-center gap-1 cursor-pointer"
                >
                  <Scissors className="w-3 h-3 text-[#71717A]" />
                  <span>Cleanup</span>
                </button>
              )}
              {(hasStoredResearch || wf2.status !== 'IDLE') && (
                <button
                  type="button"
                  data-testid="wf2-view-research-btn"
                  onClick={() => setResearchModalWf('wf2')}
                  className="px-2.5 py-1.5 rounded-lg text-xs font-medium bg-[#F4F4F5] hover:bg-[#E4E4E7] dark:bg-white/[0.06] dark:hover:bg-white/10 text-[#09090B] dark:text-zinc-200 flex items-center gap-1 cursor-pointer"
                >
                  <Search className="w-3 h-3 text-[#71717A]" />
                  <span>Scraped Images</span>
                </button>
              )}
              <button
                onClick={() => runSingleAutomatedWorkflow('wf2', activeProduct)}
                disabled={isRunning}
                className="px-3 py-1.5 rounded-lg text-xs font-medium bg-[#09090B] hover:bg-[#27272A] dark:bg-white dark:hover:bg-[#E4E4E7] text-white dark:text-[#09090B] disabled:opacity-50 transition-colors flex items-center gap-1.5 cursor-pointer"
              >
                <Play className="w-3 h-3" />
                <span>Run WF2</span>
              </button>
            </div>
          </div>
        </div>
        )}

        {/* ============================================================== */}
        {/* CARD 3: Image → 3D Without Scraping                            */}
        {/* ============================================================== */}
        {activeTab === 'wf3' && (
        <div className="tailadmin-card p-5 bg-white dark:bg-[#12151D] flex flex-col justify-between">
          <div>
            <div className="flex items-center justify-between gap-2 mb-3">
              <div>
                <h2 className="text-sm font-semibold text-[#09090B] dark:text-white">
                  WF3 · Image → 3D (Direct)
                </h2>
                <p className="text-[11px] text-[#71717A] dark:text-[#9CA3AF]">
                  Single photo → Pixal3D GLB
                </p>
              </div>
              <div className="flex items-center gap-2 text-[11px] font-mono text-[#71717A]">
                {wf3.durationSec > 0 && <span>{wf3.durationSec}s</span>}
                <span className={`px-2 py-0.5 rounded-md font-sans font-medium border ${
                  wf3.status === 'COMPLETED'
                    ? 'text-emerald-600 dark:text-emerald-400 border-emerald-500/20 bg-emerald-500/10'
                    : wf3.status === 'RUNNING'
                    ? 'text-brand-600 dark:text-brand-400 border-brand-500/20 bg-brand-500/10'
                    : wf3.status === 'FAILED'
                    ? 'text-rose-600 dark:text-rose-400 border-rose-500/20 bg-rose-500/10'
                    : 'text-[#71717A] border-[#E4E4E7] dark:border-white/10'
                }`}>
                  {wf3.status}
                </span>
              </div>
            </div>

            {/* Content Display */}
            <div className={`${(wf4.status === 'INSUFFICIENT_VIEWS' || showWf4GenPicker) ? 'min-h-[380px]' : 'min-h-[380px] h-[400px]'} rounded-xl bg-slate-50 dark:bg-[#080B11] border border-slate-200 dark:border-white/10 overflow-hidden relative flex flex-col justify-center`}>
              {wf3.status === 'RUNNING' ? (
                <ReconstructionLoader
                  compact
                  accent="blue"
                  title="Pixal3D Single-View Reconstructing..."
                  subtitle="1536 Cascade • Flexible Dual Grid 300k faces"
                  currentPhase={wf3.current_phase || wf3.job?.current_phase}
                  progress={wf3.job?.progress ?? (wf3.progress ? wf3.progress / 100 : null)}
                  job={wf3.job}
                  statusOverride={wf3.status}
                  fallbackDurationSec={wf3.durationSec}
                />
              ) : wf3.modelUrl ? (
                <div className="w-full h-full relative">
                  <ThreeCADViewer
                    modelUrl={wf3.modelUrl}
                    productName={`${activeProduct?.name || 'Asset'} (Single-View)`}
                    meshStats={wf3.meshStats}
                    className="w-full h-full"
                  />
                </div>
              ) : wf3.status === 'FAILED' ? (
                <div className="p-4 text-center space-y-2">
                  <XCircle className="w-8 h-8 text-rose-500 mx-auto" />
                  <p className="text-xs font-bold text-rose-600 dark:text-rose-400">Reconstruction Failed</p>
                  <p className="text-[11px] text-slate-500 font-mono max-h-20 overflow-y-auto">{wf3.error}</p>
                </div>
              ) : (
                <div className="text-center py-12 text-slate-400 space-y-2">
                  <Box className="w-8 h-8 mx-auto opacity-40" />
                  <p className="text-xs">Workflow 3 Pending Execution</p>
                </div>
              )}
            </div>
          </div>

          {/* Footer Controls */}
          <div className="mt-4 pt-3 border-t border-[#E4E4E7] dark:border-white/[0.08] flex flex-wrap items-center justify-between gap-2">
            <span className="text-[11px] font-mono text-[#71717A]">Pixal3D Single-View</span>
            <div className="flex flex-wrap items-center gap-2">
              {(wf3.cleanupPreview || activeProduct?.directCleanupPreview || wf3.modelUrl) && (
                <button
                  type="button"
                  onClick={() => setCleanupModalWf('wf3')}
                  className="px-2.5 py-1.5 rounded-lg text-xs font-medium bg-[#F4F4F5] hover:bg-[#E4E4E7] dark:bg-white/[0.06] dark:hover:bg-white/10 text-[#09090B] dark:text-zinc-200 flex items-center gap-1 cursor-pointer"
                >
                  <Scissors className="w-3 h-3 text-[#71717A]" />
                  <span>Cleanup</span>
                </button>
              )}
              {wf3.modelUrl && (
                <>
                  <button
                    type="button"
                    onClick={() => setCurrentStage(5)}
                    className="px-2.5 py-1.5 rounded-lg text-xs font-medium bg-[#F4F4F5] hover:bg-[#E4E4E7] dark:bg-white/[0.06] dark:hover:bg-white/10 text-[#09090B] dark:text-zinc-200 flex items-center gap-1 cursor-pointer"
                  >
                    <Layers className="w-3 h-3 text-[#71717A]" />
                    <span>8-View Sheet</span>
                  </button>
                  <a
                    href={resolveImageUrl(wf3.modelUrl)}
                    download={sanitizeDownloadFilename(`${activeProduct?.name || 'asset'}_direct`, 'glb')}
                    className="px-2.5 py-1.5 rounded-lg text-xs font-medium bg-[#F4F4F5] hover:bg-[#E4E4E7] dark:bg-white/[0.06] dark:hover:bg-white/10 text-[#09090B] dark:text-zinc-200 flex items-center gap-1"
                  >
                    <Download className="w-3 h-3 text-[#71717A]" />
                    <span>GLB</span>
                  </a>
                </>
              )}
              <button
                onClick={() => runSingleAutomatedWorkflow('wf3', activeProduct)}
                disabled={isRunning}
                className="px-3 py-1.5 rounded-lg text-xs font-medium bg-[#09090B] hover:bg-[#27272A] dark:bg-white dark:hover:bg-[#E4E4E7] text-white dark:text-[#09090B] disabled:opacity-50 transition-colors flex items-center gap-1.5 cursor-pointer"
              >
                <Play className="w-3 h-3" />
                <span>Run WF3</span>
              </button>
            </div>
          </div>
        </div>
        )}

        {/* ============================================================== */}
        {/* CARD 4: Image → 3D With Scraping (Multi-View)                  */}
        {/* ============================================================== */}
        {activeTab === 'wf4' && (
        <div className="tailadmin-card p-5 bg-white dark:bg-[#12151D] flex flex-col justify-between">
          <div>
            <div className="flex items-center justify-between gap-2 mb-3">
              <div>
                <h2 className="text-sm font-semibold text-[#09090B] dark:text-white">
                  WF4 · Image → 3D (Multi-View)
                </h2>
                <p className="text-[11px] text-[#71717A] dark:text-[#9CA3AF]">
                  Curated views → Pixal3D-MV GLB
                </p>
              </div>
              <div className="flex items-center gap-2 text-[11px] font-mono text-[#71717A]">
                {wf4.durationSec > 0 && <span>{wf4.durationSec}s</span>}
                <span className={`px-2 py-0.5 rounded-md font-sans font-medium border ${
                  wf4.status === 'COMPLETED'
                    ? 'text-emerald-600 dark:text-emerald-400 border-emerald-500/20 bg-emerald-500/10'
                    : wf4.status === 'RUNNING'
                    ? 'text-brand-600 dark:text-brand-400 border-brand-500/20 bg-brand-500/10'
                    : wf4.status === 'INSUFFICIENT_VIEWS'
                    ? 'text-amber-600 dark:text-amber-400 border-amber-500/20 bg-amber-500/10'
                    : wf4.status === 'FAILED'
                    ? 'text-rose-600 dark:text-rose-400 border-rose-500/20 bg-rose-500/10'
                    : 'text-[#71717A] border-[#E4E4E7] dark:border-white/10'
                }`}>
                  {wf4.status === 'INSUFFICIENT_VIEWS' ? 'NEEDS DECISION' : wf4.status}
                </span>
              </div>
            </div>

            {/* Content Display */}
            <div className={`${(wf4.status === 'INSUFFICIENT_VIEWS' || showWf4GenPicker) ? 'min-h-[380px]' : 'min-h-[380px] h-[400px]'} rounded-xl bg-slate-50 dark:bg-[#080B11] border border-slate-200 dark:border-white/10 overflow-hidden relative flex flex-col justify-center`}>
              {wf4.status === 'RUNNING' ? (
                <ReconstructionLoader
                  compact
                  accent="emerald"
                  title="Pixal3D Multi-View Worker Executing..."
                  subtitle="Multi-stage DiT inference • UV texture bake • GLB export"
                  currentPhase={wf4.current_phase || wf4.job?.current_phase}
                  progress={wf4.job?.progress ?? (wf4.progress ? wf4.progress / 100 : null)}
                  job={wf4.job}
                  statusOverride={wf4.status}
                  fallbackDurationSec={wf4.durationSec}
                />
              ) : (wf4.status === 'INSUFFICIENT_VIEWS' || showWf4GenPicker) ? (
                <div className="p-4 md:p-5 space-y-3 overflow-y-auto h-full" data-testid="wf4-insufficient-views-card">
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <div className="flex items-center gap-2">
                      <AlertTriangle className="w-5 h-5 text-amber-500 flex-shrink-0" />
                      <div>
                        <p className="text-xs font-bold text-amber-700 dark:text-amber-300">
                          {wf4.status === 'INSUFFICIENT_VIEWS'
                            ? 'Multi-View 3D Needs 2–4 Compatible Views (Real Photos or Generated Zero123++ Views)'
                            : 'Select Zero123++ Generated Views for Multi-View 3D'}
                        </p>
                        {wf4.error && wf4.status === 'INSUFFICIENT_VIEWS' && (
                          <p className="text-[11px] text-slate-500 dark:text-slate-400">{wf4.error}</p>
                        )}
                      </div>
                    </div>
                    {showWf4GenPicker && wf4.status !== 'INSUFFICIENT_VIEWS' && (
                      <button
                        type="button"
                        onClick={() => setShowWf4GenPicker(false)}
                        className="px-2 py-1 rounded text-[11px] font-semibold text-slate-500 hover:text-slate-800 dark:hover:text-white"
                      >
                        Close Picker
                      </button>
                    )}
                  </div>

                  {availableGeneratedViews.length >= 2 && (
                    <div className="p-3 rounded-xl bg-white/80 dark:bg-slate-900/70 border border-emerald-500/30 space-y-2.5" data-testid="wf4-generated-view-picker">
                      <div className="flex flex-wrap items-center justify-between gap-2 text-[11px]">
                        <span className="font-bold text-slate-800 dark:text-slate-200">
                          Choose from Generated Views ({selectedGenMvViews.length}/4 selected)
                        </span>
                        <button
                          type="button"
                          onClick={() => setGenMvSelectionByProduct((prev) => ({ ...prev, [prodKey]: defaultGenMvIds }))}
                          className="text-emerald-600 dark:text-emerald-400 font-semibold hover:underline cursor-pointer"
                        >
                          Auto-Pick 4 Views
                        </button>
                      </div>
                      <div className="grid grid-cols-3 sm:grid-cols-6 gap-2">
                        {availableGeneratedViews.slice(0, 12).map((v, idx) => {
                          const orderIdx = selectedGenMvIds.indexOf(v.id);
                          const isPicked = orderIdx !== -1;
                          const isRejected = String(v.quality_gate_status || '').toUpperCase() === 'REJECTED';
                          return (
                            <button
                              key={v.id || idx}
                              type="button"
                              disabled={isRejected}
                              data-testid={`wf4-pick-gen-view-${idx}`}
                              onClick={() => toggleGenMvSelection(v)}
                              className={`relative rounded-lg overflow-hidden border p-1 bg-white dark:bg-slate-950 aspect-square transition-all cursor-pointer disabled:opacity-40 disabled:cursor-not-allowed ${
                                isPicked
                                  ? 'border-emerald-500 ring-2 ring-emerald-500/60 shadow-sm'
                                  : 'border-slate-200 dark:border-slate-700 hover:border-emerald-400'
                              }`}
                            >
                              <img
                                src={resolveImageUrl(v.url)}
                                alt={v.intended_viewpoint || v.angle || `View ${idx + 1}`}
                                className="w-full h-full object-contain"
                              />
                              <span className="absolute top-1 left-1 px-1 py-0.5 rounded text-[8px] font-mono font-bold bg-indigo-600/85 text-white">
                                {v._genOrigin}
                              </span>
                              <span className={`absolute top-1 right-1 px-1 py-0.5 rounded text-[8px] font-mono font-bold ${
                                isPicked ? 'bg-emerald-600 text-white' : 'bg-black/65 text-slate-200'
                              }`}>
                                {isPicked ? `#${orderIdx + 1}` : '+'}
                              </span>
                              <span className="absolute bottom-1 left-1 right-1 px-1 py-0.5 rounded text-[8px] font-mono font-bold bg-black/75 text-white truncate">
                                {v.azimuth !== undefined ? `${v.azimuth}°` : (v.intended_viewpoint || v.angle)}
                              </span>
                            </button>
                          );
                        })}
                      </div>
                      <div className="flex flex-wrap items-center justify-between gap-2 pt-1">
                        <span className="text-[10px] text-slate-500 dark:text-slate-400">
                          {genMvReadiness?.ready
                            ? genMvReadiness.summary_message
                            : 'Select 2–4 non-rejected generated angles to reconstruct a multi-view 3D mesh.'}
                        </span>
                        <button
                          type="button"
                          data-testid="wf4-run-generated-mv-btn"
                          disabled={isRunning || !genMvReadiness?.ready}
                          onClick={handleRunWf4WithGeneratedViews}
                          className="px-3.5 py-1.5 rounded-lg text-xs font-bold bg-emerald-600 hover:bg-emerald-700 disabled:bg-slate-400 disabled:cursor-not-allowed text-white cursor-pointer"
                        >
                          Run WF4 Multi-View ({selectedGenMvViews.length} Generated Views)
                        </button>
                      </div>
                    </div>
                  )}

                  <div className="flex flex-wrap items-center justify-center gap-2 pt-1">
                    <button
                      type="button"
                      onClick={() => {
                        setPipelineMode('automated');
                        setWorkflowMode('multiview_explicit');
                        updateActiveProduct({ workflowMode: 'multiview_explicit', pipelineMode: 'automated' });
                        setCurrentStage(1);
                      }}
                      className="px-3 py-1.5 rounded-lg text-xs font-semibold bg-brand-600 hover:bg-brand-700 text-white cursor-pointer"
                    >
                      Add / Select More Real Views
                    </button>
                    <button
                      onClick={() => runSingleAutomatedWorkflow('wf4', { ...activeProduct, allow_single_view_fallback: true })}
                      className="px-3 py-1.5 rounded-lg text-xs font-semibold bg-amber-100 hover:bg-amber-200 dark:bg-amber-900/50 text-amber-800 dark:text-amber-200 border border-amber-300 dark:border-amber-700"
                    >
                      Run Single-View Pixal3D Explicitly
                    </button>
                  </div>
                </div>
              ) : (wf4.modelUrl || activeProduct?.modelUrl) ? (
                <div className="w-full h-full relative">
                  <ThreeCADViewer
                    modelUrl={wf4.modelUrl || activeProduct?.modelUrl}
                    productName={`${activeProduct?.name || 'Asset'} (Multi-View)`}
                    meshStats={wf4.meshStats || activeProduct?.meshStats}
                    className="w-full h-full"
                  />
                </div>
              ) : wf4.status === 'FAILED' ? (
                <div className="p-4 text-center space-y-2">
                  <XCircle className="w-8 h-8 text-rose-500 mx-auto" />
                  <p className="text-xs font-bold text-rose-600 dark:text-rose-400">Reconstruction Failed</p>
                  <p className="text-[11px] text-slate-500 font-mono max-h-20 overflow-y-auto">{wf4.error}</p>
                </div>
              ) : (
                <div className="text-center py-12 text-slate-400 space-y-2">
                  <Box className="w-8 h-8 mx-auto opacity-40" />
                  <p className="text-xs">Workflow 4 Pending Execution</p>
                </div>
              )}
            </div>
          </div>

          {/* Footer Controls */}
          <div className="mt-4 pt-3 border-t border-[#E4E4E7] dark:border-white/[0.08] flex flex-wrap items-center justify-between gap-2">
            <span className="text-[11px] font-mono text-[#71717A]">
              {wf4.engineUsed || 'Pixal3D-MV'}
              {wf4.telemetry?.peak_vram_mb ? ` · ${wf4.telemetry.peak_vram_mb} MB` : ''}
            </span>
            <div className="flex flex-wrap items-center gap-2">
              {availableGeneratedViews.length >= 2 && wf4.status !== 'INSUFFICIENT_VIEWS' && (
                <button
                  type="button"
                  data-testid="wf4-toggle-gen-picker-btn"
                  onClick={() => setShowWf4GenPicker((prev) => !prev)}
                  className="px-2.5 py-1.5 rounded-lg text-xs font-medium bg-[#F4F4F5] hover:bg-[#E4E4E7] dark:bg-white/[0.06] dark:hover:bg-white/10 text-[#09090B] dark:text-zinc-200 flex items-center gap-1 cursor-pointer"
                >
                  <Layers className="w-3 h-3 text-[#71717A]" />
                  <span>{showWf4GenPicker ? 'View 3D Model' : 'Generated Views'}</span>
                </button>
              )}
              {(wf4.cleanupPreview || (wf4.cleanupComparisons && wf4.cleanupComparisons.length > 0) || wf4.modelUrl || activeProduct?.modelUrl) && (
                <button
                  type="button"
                  onClick={() => setCleanupModalWf('wf4')}
                  className="px-2.5 py-1.5 rounded-lg text-xs font-medium bg-[#F4F4F5] hover:bg-[#E4E4E7] dark:bg-white/[0.06] dark:hover:bg-white/10 text-[#09090B] dark:text-zinc-200 flex items-center gap-1 cursor-pointer"
                >
                  <Scissors className="w-3 h-3 text-[#71717A]" />
                  <span>Cleanup</span>
                </button>
              )}
              {(hasStoredResearch || wf4.status !== 'IDLE') && (
                <button
                  type="button"
                  data-testid="wf4-view-research-btn"
                  onClick={() => setResearchModalWf('wf4')}
                  className="px-2.5 py-1.5 rounded-lg text-xs font-medium bg-[#F4F4F5] hover:bg-[#E4E4E7] dark:bg-white/[0.06] dark:hover:bg-white/10 text-[#09090B] dark:text-zinc-200 flex items-center gap-1 cursor-pointer"
                >
                  <Search className="w-3 h-3 text-[#71717A]" />
                  <span>Scraped Views</span>
                </button>
              )}
              {(wf4.modelUrl || activeProduct?.modelUrl) && (
                <a
                  href={resolveImageUrl(wf4.modelUrl || activeProduct?.modelUrl)}
                  download={sanitizeDownloadFilename(`${activeProduct?.name || 'asset'}_multiview`, 'glb')}
                  className="px-2.5 py-1.5 rounded-lg text-xs font-medium bg-[#F4F4F5] hover:bg-[#E4E4E7] dark:bg-white/[0.06] dark:hover:bg-white/10 text-[#09090B] dark:text-zinc-200 flex items-center gap-1"
                >
                  <Download className="w-3 h-3 text-[#71717A]" />
                  <span>GLB</span>
                </a>
              )}
              <button
                onClick={() => runSingleAutomatedWorkflow('wf4', activeProduct)}
                disabled={isRunning}
                className="px-3 py-1.5 rounded-lg text-xs font-medium bg-[#09090B] hover:bg-[#27272A] dark:bg-white dark:hover:bg-[#E4E4E7] text-white dark:text-[#09090B] disabled:opacity-50 transition-colors flex items-center gap-1.5 cursor-pointer"
              >
                <Play className="w-3 h-3" />
                <span>Run WF4</span>
              </button>
            </div>
          </div>
        </div>
        )}

        {/* ============================================================== */}
        {/* CARD 5: 3D -> Auto-Snapshots -> Multi-View 3D (No Scraping)     */}
        {/* ============================================================== */}
        {activeTab === 'wf5' && (
        <div className="tailadmin-card p-5 bg-white dark:bg-[#12151D] flex flex-col justify-between">
          <div>
            <div className="flex items-center justify-between gap-2 mb-3">
              <div>
                <h2 className="text-sm font-semibold text-[#09090B] dark:text-white">
                  WF5 · 3D → 4 Snapshots → Multi-View 3D
                </h2>
                <p className="text-[11px] text-[#71717A] dark:text-[#9CA3AF]">
                  4 orthogonal renders from Single-View 3D → Pixal3D-MV GLB
                </p>
              </div>
              <div className="flex items-center gap-2 text-[11px] font-mono text-[#71717A]">
                {wf5.durationSec > 0 && <span>{wf5.durationSec}s</span>}
                <span className={`px-2 py-0.5 rounded-md font-sans font-medium border ${
                  wf5.status === 'COMPLETED'
                    ? 'text-emerald-600 dark:text-emerald-400 border-emerald-500/20 bg-emerald-500/10'
                    : wf5.status === 'RUNNING'
                    ? 'text-brand-600 dark:text-brand-400 border-brand-500/20 bg-brand-500/10'
                    : wf5.status === 'FAILED'
                    ? 'text-rose-600 dark:text-rose-400 border-rose-500/20 bg-rose-500/10'
                    : 'text-[#71717A] border-[#E4E4E7] dark:border-white/10'
                }`}>
                  {wf5.status || 'IDLE'}
                </span>
              </div>
            </div>

            {/* Content Display */}
            <div className="min-h-[380px] h-[400px] rounded-xl bg-slate-50 dark:bg-[#080B11] border border-slate-200 dark:border-white/10 overflow-hidden relative flex flex-col justify-center">
              {wf5.status === 'RUNNING' ? (
                <ReconstructionLoader
                  compact
                  accent="purple"
                  title="Running 3D → Snapshots → Multi-View Pipeline..."
                  subtitle="Base 3D GLB → 4 Orthogonal Renders → Pixal3D-MV"
                  currentPhase={wf5.current_phase || wf5.job?.current_phase}
                  progress={wf5.job?.progress ?? (wf5.progress ? wf5.progress / 100 : null)}
                  job={wf5.job}
                  statusOverride={wf5.status}
                  fallbackDurationSec={wf5.durationSec}
                />
              ) : (wf5.modelUrl || activeProduct?.wf5ModelUrl) ? (
                <div className="w-full h-full relative">
                  <ThreeCADViewer
                    modelUrl={wf5.modelUrl || activeProduct?.wf5ModelUrl}
                    productName={`${activeProduct?.name || 'Asset'} (3D Snapshots Multi-View)`}
                    meshStats={wf5.meshStats || activeProduct?.wf5MeshStats}
                    className="w-full h-full"
                  />
                </div>
              ) : wf5.status === 'FAILED' ? (
                <div className="p-4 text-center space-y-2">
                  <XCircle className="w-8 h-8 text-rose-500 mx-auto" />
                  <p className="text-xs font-bold text-rose-600 dark:text-rose-400">Workflow 5 Failed</p>
                  <p className="text-[11px] text-slate-500 font-mono max-h-20 overflow-y-auto">{wf5.error}</p>
                </div>
              ) : (
                <div className="text-center py-12 text-slate-400 space-y-2">
                  <Layers className="w-8 h-8 mx-auto opacity-40" />
                  <p className="text-xs">Workflow 5 Ready — Auto-snapshots 4 angles from Single-View 3D &amp; runs Pixal3D-MV</p>
                </div>
              )}
            </div>

            {/* Auto-Captured 4 Canonical Snapshots Preview Strip */}
            {((wf5.snapshotViews && wf5.snapshotViews.length > 0) || (activeProduct?.wf5SnapshotViews?.length > 0)) && (
              <div className="mt-3 p-3 rounded-xl bg-purple-50/50 dark:bg-purple-950/20 border border-purple-200 dark:border-purple-900/50">
                <div className="flex items-center justify-between mb-2">
                  <span className="text-[11px] font-bold text-purple-800 dark:text-purple-200">
                    Auto-Captured 3D Orthogonal Snapshots Passed Into Pixal3D-MV
                  </span>
                  <span className="text-[10px] font-mono text-purple-600 dark:text-purple-300">
                    0° / 90° / 180° / 270°
                  </span>
                </div>
                <div className="grid grid-cols-4 gap-2">
                  {(wf5.snapshotViews?.length ? wf5.snapshotViews : activeProduct?.wf5SnapshotViews || []).map((snap, idx) => (
                    <div
                      key={snap.id || idx}
                      onClick={() => setSelectedZoomImage(snap.url)}
                      className="rounded-lg border border-purple-200 dark:border-purple-800/60 bg-white dark:bg-[#0B1120] p-1.5 cursor-pointer hover:border-purple-500 transition-colors"
                    >
                      <div className="h-20 flex items-center justify-center overflow-hidden rounded bg-[#F8FAFC] dark:bg-[#080B11]">
                        <img src={resolveImageUrl(snap.url)} alt={snap.angle || `Snap ${idx + 1}`} className="max-h-full max-w-full object-contain" />
                      </div>
                      <span className="mt-1 block text-center text-[10px] font-mono font-bold text-[#1C2434] dark:text-white truncate">
                        {snap.angle || snap.verified_viewpoint}
                      </span>
                    </div>
                  ))}
                </div>
              </div>
            )}
          </div>

          {/* Footer Controls */}
          <div className="mt-4 pt-3 border-t border-[#E4E4E7] dark:border-white/[0.08] flex flex-wrap items-center justify-between gap-2">
            <span className="text-[11px] font-mono text-[#71717A]">
              {wf5.engineUsed || '3D Snapshots → Pixal3D-MV'}
              {wf5.telemetry?.peak_vram_mb ? ` · ${wf5.telemetry.peak_vram_mb} MB` : ''}
            </span>
            <div className="flex flex-wrap items-center gap-2">
              {(wf5.cleanupPreview || (wf5.cleanupComparisons && wf5.cleanupComparisons.length > 0) || wf5.modelUrl || activeProduct?.wf5ModelUrl) && (
                <button
                  type="button"
                  onClick={() => setCleanupModalWf('wf5')}
                  className="px-2.5 py-1.5 rounded-lg text-xs font-medium bg-[#F4F4F5] hover:bg-[#E4E4E7] dark:bg-white/[0.06] dark:hover:bg-white/10 text-[#09090B] dark:text-zinc-200 flex items-center gap-1 cursor-pointer"
                >
                  <Scissors className="w-3 h-3 text-[#71717A]" />
                  <span>Cleanup</span>
                </button>
              )}
              {(wf5.modelUrl || activeProduct?.wf5ModelUrl) && (
                <a
                  href={resolveImageUrl(wf5.modelUrl || activeProduct?.wf5ModelUrl)}
                  download={sanitizeDownloadFilename(`${activeProduct?.name || 'asset'}_3d_snapshots_mv`, 'glb')}
                  className="px-2.5 py-1.5 rounded-lg text-xs font-medium bg-[#F4F4F5] hover:bg-[#E4E4E7] dark:bg-white/[0.06] dark:hover:bg-white/10 text-[#09090B] dark:text-zinc-200 flex items-center gap-1"
                >
                  <Download className="w-3 h-3 text-[#71717A]" />
                  <span>GLB</span>
                </a>
              )}
              <button
                onClick={() => runSingleAutomatedWorkflow('wf5', activeProduct)}
                disabled={isRunning}
                className="px-3 py-1.5 rounded-lg text-xs font-medium bg-[#09090B] hover:bg-[#27272A] dark:bg-white dark:hover:bg-[#E4E4E7] text-white dark:text-[#09090B] disabled:opacity-50 transition-colors flex items-center gap-1.5 cursor-pointer"
              >
                <Play className="w-3 h-3" />
                <span>Run WF5</span>
              </button>
            </div>
          </div>
        </div>
        )}

      </div>

      {/* 3. Collapsible Workflow Comparison Matrix */}
      <details className="tailadmin-card bg-white dark:bg-[#12151D] group">
        <summary className="px-5 py-3.5 text-xs font-semibold text-[#09090B] dark:text-white cursor-pointer flex items-center justify-between list-none">
          <span>Workflow Comparison Reference</span>
          <ChevronRight className="w-4 h-4 text-[#71717A] transition-transform group-open:rotate-90" />
        </summary>
        <div className="px-5 pb-4 pt-1 border-t border-[#E4E4E7] dark:border-white/[0.08] overflow-x-auto">
          <table className="w-full text-left text-xs border-collapse">
            <thead>
              <tr className="border-b border-[#E4E4E7] dark:border-white/[0.08] text-[#71717A] dark:text-[#9CA3AF] font-medium">
                <th className="py-2 pr-3">Workflow</th>
                <th className="py-2 px-3">Inputs</th>
                <th className="py-2 px-3">Web Scraping</th>
                <th className="py-2 pl-3">Output</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-[#E4E4E7] dark:divide-white/[0.06]">
              <tr>
                <td className="py-2 pr-3 font-medium text-[#09090B] dark:text-white">WF1 · Image → Image</td>
                <td className="py-2 px-3 text-[#71717A]">1 Photo</td>
                <td className="py-2 px-3 text-[#71717A]">None</td>
                <td className="py-2 pl-3 text-[#71717A]">6 Zero123++ Views</td>
              </tr>
              <tr>
                <td className="py-2 pr-3 font-medium text-[#09090B] dark:text-white">WF2 · Research → Image</td>
                <td className="py-2 px-3 text-[#71717A]">Query / SKU</td>
                <td className="py-2 px-3 text-[#71717A]">Anchor Discovery</td>
                <td className="py-2 pl-3 text-[#71717A]">6 Zero123++ Views</td>
              </tr>
              <tr>
                <td className="py-2 pr-3 font-medium text-[#09090B] dark:text-white">WF3 · Image → 3D</td>
                <td className="py-2 px-3 text-[#71717A]">1 Photo</td>
                <td className="py-2 px-3 text-[#71717A]">None</td>
                <td className="py-2 pl-3 text-[#71717A]">Single-View Pixal3D GLB</td>
              </tr>
              <tr>
                <td className="py-2 pr-3 font-medium text-[#09090B] dark:text-white">WF4 · Multi-View 3D</td>
                <td className="py-2 px-3 text-[#71717A]">2–4 Distinct Views</td>
                <td className="py-2 px-3 text-[#71717A]">Web / Generated</td>
                <td className="py-2 pl-3 text-[#71717A]">Pixal3D-MV GLB</td>
              </tr>
              <tr>
                <td className="py-2 pr-3 font-medium text-[#09090B] dark:text-white">WF5 · 3D → Snapshots → 3D</td>
                <td className="py-2 px-3 text-[#71717A]">Base 3D GLB</td>
                <td className="py-2 px-3 text-[#71717A]">None</td>
                <td className="py-2 pl-3 text-[#71717A]">4 Orthogonal Snapshots → Pixal3D-MV GLB</td>
              </tr>
            </tbody>
          </table>
        </div>
      </details>

      {/* Lightbox / Zoom Modal for inspection */}
      {selectedZoomImage && (
        <div 
          className="fixed inset-0 z-50 flex items-center justify-center p-4 bg-black/80 backdrop-blur-xs animate-in fade-in"
          onClick={() => setSelectedZoomImage(null)}
        >
          <div 
            className="max-w-2xl max-h-[85vh] bg-white dark:bg-[#131E3D] rounded-2xl p-4 shadow-2xl overflow-hidden flex flex-col items-center"
            onClick={(e) => e.stopPropagation()}
          >
            <img
              src={resolveImageUrl(selectedZoomImage)}
              alt="Enlarged Reference"
              className="max-w-full max-h-[70vh] object-contain rounded-xl"
            />
            <button
              onClick={() => setSelectedZoomImage(null)}
              className="mt-4 px-4 py-1.5 rounded-xl text-xs font-semibold bg-slate-200 dark:bg-slate-700 text-slate-800 dark:text-white"
            >
              Close Preview
            </button>
          </div>
        </div>
      )}

      <ResearchResultsModal
        isOpen={Boolean(researchModalWf)}
        onClose={() => setResearchModalWf(null)}
        title={researchModalWf === 'wf4' ? 'WF4 Research & Multi-View Inputs' : 'WF2 Research & Anchor Discovery'}
        workflowLabel={researchModalWf === 'wf4' ? 'WORKFLOW 4 • PIXAL3D-MV' : 'WORKFLOW 2 • ZERO123++'}
        productId={activeProduct?.id}
        productName={activeProduct?.name}
        jobId={
          (researchModalWf === 'wf4' ? wf4.researchJobId : null) ||
          wf2.researchJobId ||
          activeResearchJob?.job_id ||
          activeProduct?.id
        }
        isJobRunning={Boolean(
          (wf2.status === 'RUNNING' && (!wf2.researchJob || ['QUEUED', 'RUNNING'].includes(String(wf2.researchJob?.status || '').toUpperCase()))) ||
          (activeResearchJob && ['QUEUED', 'RUNNING'].includes(String(activeResearchJob.status || '').toUpperCase()))
        )}
        passedReferences={
          researchModalWf === 'wf4'
            ? (wf4.passedReferences?.length ? wf4.passedReferences : (activeProduct?.selected_references || []))
            : (wf2.passedReferences?.length ? wf2.passedReferences : (wf2.anchorCandidate ? [wf2.anchorCandidate] : []))
        }
        selectionMode={researchModalWf === 'wf4' ? 'wf4_multiview' : researchModalWf === 'wf2' ? 'wf2_anchor' : null}
        onApplyManualSelection={handleApplyManualResearchPick}
        isWorkflowRunning={isRunning}
        storedData={{
          verified: activeProduct?.verifiedImages?.length ? activeProduct.verifiedImages : (wf2.scrapedImages || activeProduct?.scrapedImages || []),
          uncertain: activeProduct?.uncertainImages || [],
          rejected: activeProduct?.rejectedImages || [],
          duplicates: activeProduct?.duplicateImages || [],
          rawDiscoveries: activeProduct?.rawDiscoveries || [],
          queryLog: activeProduct?.queryLog || [],
          sources: activeProduct?.sources || [],
          validationStatusInfo: activeProduct?.validationStatusInfo || null,
          researchSummary: activeProduct?.researchSummary || null,
          durationSec: wf2.researchDurationSec || activeProduct?.research_duration_sec || null,
        }}
      />

      <CleanupComparisonModal
        isOpen={Boolean(cleanupModalWf)}
        onClose={() => setCleanupModalWf(null)}
        title={
          cleanupModalWf === 'wf1'
            ? 'WF1 • Finalized Seed & Image Cleanup'
            : cleanupModalWf === 'wf2'
            ? 'WF2 • Finalized Scraped Anchor & Cleanup'
            : cleanupModalWf === 'wf3'
            ? 'WF3 • Finalized Single-View Input & Cleanup'
            : cleanupModalWf === 'wf5'
            ? 'WF5 • Finalized 3D Snapshots & Cleanup'
            : 'WF4 • Finalized Multi-View Inputs & Cleanup'
        }
        workflowLabel={cleanupModalWf ? cleanupModalWf.toUpperCase() : ''}
        productName={activeProduct?.name || ''}
        finalizedReferences={
          cleanupModalWf === 'wf1'
            ? (wf1.passedReferences || (activeProduct?.thumbnail ? [{ url: activeProduct.thumbnail, title: activeProduct?.name }] : []))
            : cleanupModalWf === 'wf2'
            ? (wf2.passedReferences || (wf2.anchorCandidate ? [wf2.anchorCandidate] : []))
            : cleanupModalWf === 'wf3'
            ? (wf3.passedReferences || (activeProduct?.thumbnail ? [{ url: activeProduct.thumbnail, title: activeProduct?.name }] : []))
            : cleanupModalWf === 'wf5'
            ? (wf5.passedReferences || wf5.snapshotViews || activeProduct?.wf5SnapshotViews || [])
            : (wf4.passedReferences || activeProduct?.selected_references || [])
        }
        cleanupComparisons={
          cleanupModalWf === 'wf1'
            ? [wf1.cleanupPreview || activeProduct?.generatedViewsCleanupPreview].filter(Boolean)
            : cleanupModalWf === 'wf2'
            ? [wf2.cleanupPreview].filter(Boolean)
            : cleanupModalWf === 'wf3'
            ? [wf3.cleanupPreview || activeProduct?.directCleanupPreview].filter(Boolean)
            : cleanupModalWf === 'wf5'
            ? (
                wf5.cleanupComparisons?.length
                  ? wf5.cleanupComparisons
                  : (wf5.cleanupPreview ? [wf5.cleanupPreview] : [])
              )
            : (
                wf4.cleanupComparisons?.length
                  ? wf4.cleanupComparisons
                  : (wf4.cleanupPreview ? [wf4.cleanupPreview] : (activeProduct?.cleanupComparisons || []))
              )
        }
      />
    </div>
  );
}
