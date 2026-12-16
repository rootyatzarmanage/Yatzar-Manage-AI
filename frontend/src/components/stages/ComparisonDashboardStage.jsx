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
    <div className="max-w-7xl mx-auto p-4 md:p-6 space-y-6">
      
      {/* 1. Top Header Banner */}
      <div className="tailadmin-card p-5 bg-white dark:bg-[#131E3D] border border-[#E2E8F0] dark:border-[#1E2C52] rounded-2xl shadow-xs">
        <div className="flex flex-col lg:flex-row lg:items-center justify-between gap-4">
          <div className="space-y-1">
            <div className="flex items-center gap-2">
              <button
                onClick={() => setCurrentStage(0)}
                className="flex items-center gap-1.5 px-3 py-1 rounded-xl text-xs font-semibold bg-slate-100 hover:bg-slate-200 dark:bg-slate-800 dark:hover:bg-slate-700 text-slate-700 dark:text-slate-300 transition-colors"
              >
                <ArrowLeft className="w-3.5 h-3.5" />
                <span>Product Input</span>
              </button>
              <span className="px-2.5 py-0.5 rounded-full text-[11px] font-bold bg-brand-500/10 text-brand-600 dark:text-brand-400 border border-brand-500/20">
                Phase 6: 5-Workflow Evaluation
              </span>
            </div>
            <h1 className="text-xl font-bold text-[#1C2434] dark:text-white">
              Automated Five-Workflow Comparison Dashboard
            </h1>
            <p className="text-xs text-[#64748B] dark:text-[#8D9CB8]">
              Comparing Image → Image (±Scraping), Image → 3D (±Scraping), and 3D → Snapshots → Multi-View 3D for <strong className="text-slate-800 dark:text-slate-200">{activeProduct?.name || 'Active Product'}</strong> ({activeProduct?.modelNumber || activeProduct?.id}).
            </p>
          </div>

          <div className="flex items-center gap-3">
            <button
              onClick={handleDownloadReport}
              className="flex items-center gap-1.5 px-4 py-2.5 rounded-xl text-xs font-bold text-slate-700 dark:text-slate-200 bg-white dark:bg-[#131E3D] hover:bg-slate-100 dark:hover:bg-[#1A284F] border border-slate-300 dark:border-slate-700 shadow-sm transition-all hover:scale-[1.02] active:scale-[0.98] cursor-pointer"
              title="Download comprehensive 4-pipeline comparison audit report"
            >
              <FileText className="w-4 h-4 text-brand-500" />
              <span>Download 4-Pipeline Report</span>
            </button>

            <button
              onClick={handleRunAll}
              disabled={isRunning}
              className={`flex items-center gap-2 px-5 py-2.5 rounded-xl text-xs font-bold text-white transition-all shadow-md ${
                isRunning
                  ? 'bg-slate-400 cursor-not-allowed opacity-75'
                  : 'bg-brand-500 hover:bg-brand-600 hover:scale-[1.02] active:scale-[0.98] shadow-brand-500/25'
              }`}
            >
              <RotateCw className={`w-4 h-4 ${isRunning ? 'animate-spin' : ''}`} />
              <span>{isRunning ? 'Running Pipelines...' : 'Run All 5 Workflows'}</span>
            </button>
          </div>
        </div>

        {/* Live Overall Pipeline Status Banner */}
        <div className="mt-4 pt-4 border-t border-[#E2E8F0] dark:border-[#1E2C52]">
          {isRunning ? (
            <div className="p-3.5 rounded-xl bg-brand-500/10 border border-brand-500/30 flex flex-col md:flex-row md:items-center justify-between gap-3">
              <div className="flex items-center gap-3">
                <div className="w-8 h-8 rounded-lg bg-brand-500 text-white flex items-center justify-center font-bold text-sm">
                  {currentStep}
                </div>
                <div>
                  <div className="flex items-center gap-2">
                    <span className="text-xs font-bold text-brand-600 dark:text-brand-400 uppercase tracking-wider">
                      Executing Step {currentStep} of 5
                    </span>
                    <span className="w-2 h-2 rounded-full bg-brand-500 animate-ping"></span>
                  </div>
                  <p className="text-xs text-slate-700 dark:text-slate-300 font-medium">
                    {currentStep === 1 && 'Running Workflow 1: Single image novel view synthesis via Zero123++ diffusion...'}
                    {currentStep === 2 && 'Running Workflow 2: Researching web for authentic product photos & specs...'}
                    {currentStep === 3 && 'Running Workflow 3: Direct single-view Pixal3D neural reconstruction...'}
                    {currentStep === 4 && 'Running Workflow 4: Pixal3D multi-view sequential worker & manifold validation...'}
                    {currentStep === 5 && 'Running Workflow 5: Auto-capturing 4 canonical 3D snapshots → Multi-View Pixal3D...'}
                  </p>
                </div>
              </div>
              <OverallElapsedTimer
                isRunning={isRunning}
                startedAt={startedAt}
                totalDurationSec={totalDurationSec}
              />
            </div>
          ) : backendUnreachable ? (
            <div className="p-3 rounded-xl bg-rose-500/10 border border-rose-500/30 flex flex-col sm:flex-row sm:items-center justify-between gap-2">
              <div className="flex items-center gap-2 text-xs font-bold text-rose-600 dark:text-rose-400">
                <XCircle className="w-4 h-4 flex-shrink-0" />
                <span>Backend Unreachable ({backendError || 'localhost:5000 connection failed'}). Execution stopped without submitting remaining jobs.</span>
              </div>
              <span className="font-mono text-[11px] font-semibold text-rose-700 dark:text-rose-300">
                Succeeded: {outcomeSummary.succeeded} • Failed: {failedCount} • Paused: {outcomeSummary.paused} • Not started: {outcomeSummary.notStarted}
              </span>
            </div>
          ) : completedCount === 4 ? (
            <div className="p-3 rounded-xl bg-emerald-500/10 border border-emerald-500/30 flex items-center justify-between">
              <div className="flex items-center gap-2 text-xs font-bold text-emerald-600 dark:text-emerald-400">
                <CheckCircle className="w-4 h-4" />
                <span>All 4 workflows completed successfully! Ready for technical review.</span>
              </div>
              {totalDurationSec > 0 && (
                <span className="text-xs font-mono font-bold text-emerald-600 dark:text-emerald-400">
                  Total Execution: {totalDurationSec}s
                </span>
              )}
            </div>
          ) : (failedCount > 0 || outcomeSummary.paused > 0 || completedCount > 0) ? (
            <div className="p-3 rounded-xl bg-amber-500/10 border border-amber-500/30 flex flex-col sm:flex-row sm:items-center justify-between gap-2">
              <div className="flex items-center gap-2 text-xs font-bold text-amber-600 dark:text-amber-400">
                <AlertTriangle className="w-4 h-4 flex-shrink-0" />
                <span>
                  Succeeded: {outcomeSummary.succeeded} • Failed: {failedCount} • Paused: {outcomeSummary.paused} • Not started: {outcomeSummary.notStarted}
                </span>
              </div>
              {totalDurationSec > 0 && (
                <span className="text-xs font-mono font-semibold text-amber-700 dark:text-amber-300">
                  Elapsed: {totalDurationSec}s
                </span>
              )}
            </div>
          ) : (
            <div className="p-3 rounded-xl bg-slate-50 dark:bg-slate-900/40 border border-slate-200 dark:border-slate-800 text-xs text-slate-500 dark:text-slate-400 flex items-center justify-between">
              <span>Click "Run All 5 Workflows" to execute the complete automated demo sequentially.</span>
              <span className="font-mono text-[11px]">5 Workflows Ready</span>
            </div>
          )}
        </div>
      </div>

      {/* 2. 1-by-1 Workflow Showcase Bar (Mounts ONLY 1 Active Card / WebGL Canvas at a Time) */}
      <div className="tailadmin-card p-3.5 bg-white dark:bg-[#131E3D] border border-[#E2E8F0] dark:border-[#1E2C52] rounded-2xl shadow-xs space-y-3">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div className="grid grid-cols-2 lg:grid-cols-5 gap-2 flex-1">
            {[
              { key: 'wf1', num: 'WF1', title: 'Image → Image (Direct)', wfObj: wf1, accent: 'indigo' },
              { key: 'wf2', num: 'WF2', title: 'Image → Image (Scraped)', wfObj: wf2, accent: 'amber' },
              { key: 'wf3', num: 'WF3', title: 'Image → 3D (Direct)', wfObj: wf3, accent: 'blue' },
              { key: 'wf4', num: 'WF4', title: 'Image → 3D (Multi-View)', wfObj: wf4, accent: 'emerald' },
              { key: 'wf5', num: 'WF5', title: '3D → Snapshots → MV 3D', wfObj: wf5, accent: 'purple' },
            ].map((item) => {
              const st = item.wfObj?.status || 'IDLE';
              const isSelectedTab = activeTab === item.key;
              return (
                <button
                  key={item.key}
                  type="button"
                  data-testid={`showcase-tab-${item.key}`}
                  onClick={() => setManualTab(item.key)}
                  className={`text-left px-3 py-2.5 rounded-xl border transition-all cursor-pointer flex items-center justify-between gap-2 ${
                    isSelectedTab
                      ? 'border-brand-500 bg-brand-50/70 dark:bg-brand-500/15 ring-1 ring-brand-500/25 shadow-xs'
                      : 'border-[#E2E8F0] dark:border-[#1E2C52] bg-[#F8FAFC] dark:bg-[#0B1120] hover:border-brand-400/50'
                  }`}
                >
                  <div className="min-w-0">
                    <div className="flex items-center gap-1.5">
                      <span className="text-[10px] font-mono font-bold text-brand-600 dark:text-brand-400">
                        {item.num}
                      </span>
                      <span className="text-xs font-bold text-[#1C2434] dark:text-white truncate">
                        {item.title}
                      </span>
                    </div>
                    <span className="text-[10px] font-mono text-[#64748B] dark:text-[#8D9CB8]">
                      {st === 'INSUFFICIENT_VIEWS' ? 'NEEDS DECISION' : st}
                      {item.wfObj?.durationSec > 0 ? ` • ${item.wfObj.durationSec}s` : ''}
                    </span>
                  </div>
                  <span
                    className={`w-2.5 h-2.5 rounded-full flex-shrink-0 ${
                      st === 'COMPLETED'
                        ? 'bg-emerald-500'
                        : st === 'RUNNING'
                        ? 'bg-brand-500 animate-ping'
                        : st === 'PAUSED' || st === 'INSUFFICIENT_VIEWS'
                        ? 'bg-amber-500'
                        : st === 'FAILED'
                        ? 'bg-rose-500'
                        : 'bg-slate-300 dark:bg-slate-600'
                    }`}
                  />
                </button>
              );
            })}
          </div>

          <div className="flex items-center gap-1.5 flex-shrink-0">
            <button
              type="button"
              onClick={() => setManualTab(workflowOrder[Math.max(0, activeTabIdx - 1)])}
              disabled={activeTabIdx <= 0}
              className="p-2 rounded-xl border border-[#CBD5E1] dark:border-[#1E2C52] bg-[#F8FAFC] dark:bg-[#0B1120] text-[#334155] dark:text-[#CBD5E1] disabled:opacity-40 hover:border-brand-500 cursor-pointer"
              title="Previous workflow"
            >
              <ChevronLeft className="w-4 h-4" />
            </button>
            <span className="text-[11px] font-mono font-bold text-[#64748B] dark:text-[#8D9CB8] px-1">
              {activeTabIdx + 1}/5
            </span>
            <button
              type="button"
              onClick={() => setManualTab(workflowOrder[Math.min(workflowOrder.length - 1, activeTabIdx + 1)])}
              disabled={activeTabIdx >= workflowOrder.length - 1}
              className="p-2 rounded-xl border border-[#CBD5E1] dark:border-[#1E2C52] bg-[#F8FAFC] dark:bg-[#0B1120] text-[#334155] dark:text-[#CBD5E1] disabled:opacity-40 hover:border-brand-500 cursor-pointer"
              title="Next workflow"
            >
              <ChevronRight className="w-4 h-4" />
            </button>
          </div>
        </div>
      </div>

      {/* Focused Single-Workflow Display (1-by-1 Showcase — zero simultaneous WebGL contexts) */}
      <div className="space-y-6">

        {/* ============================================================== */}
        {/* CARD 1: Image → Image Without Scraping                         */}
        {/* ============================================================== */}
        {activeTab === 'wf1' && (
        <div className="tailadmin-card p-5 bg-white dark:bg-[#131E3D] border border-[#E2E8F0] dark:border-[#1E2C52] rounded-2xl flex flex-col justify-between shadow-xs">
          <div>
            {/* Header */}
            <div className="flex items-start justify-between gap-2 mb-3">
              <div>
                <div className="flex items-center gap-2 mb-1">
                  <span className="px-2 py-0.5 rounded text-[10px] font-mono font-bold bg-indigo-50 dark:bg-indigo-950/60 text-indigo-600 dark:text-indigo-400 border border-indigo-200 dark:border-indigo-800">
                    WORKFLOW 1
                  </span>
                  <span className="px-2 py-0.5 rounded text-[10px] font-mono font-bold bg-slate-100 dark:bg-slate-800 text-slate-600 dark:text-slate-400">
                    DIFFUSION ONLY
                  </span>
                </div>
                <h2 className="text-base font-bold text-[#1C2434] dark:text-white">
                  Image → Image (No Scraping)
                </h2>
                <p className="text-xs text-[#64748B] dark:text-[#8D9CB8] mt-0.5">
                  Single reference image → Zero123++ diffusion → 6 orbital viewpoints
                </p>
              </div>

              {/* Status Pill */}
              <div className="flex items-center gap-2">
                {wf1.durationSec > 0 && (
                  <span className="text-xs font-mono font-bold text-slate-500 dark:text-slate-400">
                    {wf1.durationSec}s
                  </span>
                )}
                <span className={`inline-flex items-center gap-1 px-2.5 py-1 rounded-full text-[10px] font-bold border ${
                  wf1.status === 'COMPLETED'
                    ? 'bg-emerald-50 dark:bg-emerald-950/50 text-emerald-600 dark:text-emerald-400 border-emerald-200 dark:border-emerald-800'
                    : wf1.status === 'RUNNING'
                    ? 'bg-brand-50 dark:bg-brand-950/50 text-brand-600 dark:text-brand-400 border-brand-200 dark:border-brand-800 animate-pulse'
                    : wf1.status === 'FAILED'
                    ? 'bg-rose-50 dark:bg-rose-950/50 text-rose-600 dark:text-rose-400 border-rose-200 dark:border-rose-800'
                    : 'bg-slate-100 dark:bg-slate-800 text-slate-500 border-slate-200 dark:border-slate-700'
                }`}>
                  {wf1.status === 'COMPLETED' && <CheckCircle className="w-3 h-3" />}
                  {wf1.status === 'RUNNING' && <Clock className="w-3 h-3 animate-spin" />}
                  {wf1.status === 'FAILED' && <XCircle className="w-3 h-3" />}
                  <span>{wf1.status}</span>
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

          {/* Footer Controls & Specs */}
          <div className="mt-4 pt-3 border-t border-slate-100 dark:border-slate-800/80 flex flex-wrap items-center justify-between gap-2">
            <div className="text-[11px] text-slate-500">
              <span>Web Scraping: </span><strong className="text-slate-700 dark:text-slate-300">No</strong> | 
              <span> Model: </span><strong className="text-slate-700 dark:text-slate-300">Zero123++</strong>
            </div>
            <div className="flex items-center gap-2">
              {(wf1.cleanupPreview || activeProduct?.generatedViewsCleanupPreview || wf1.status === 'COMPLETED') && (
                <button
                  type="button"
                  onClick={() => setCleanupModalWf('wf1')}
                  className="px-2.5 py-1.5 rounded-lg text-xs font-semibold bg-indigo-50 hover:bg-indigo-100 dark:bg-indigo-950/50 dark:hover:bg-indigo-900/50 text-indigo-700 dark:text-indigo-300 border border-indigo-200 dark:border-indigo-800 flex items-center gap-1 cursor-pointer"
                  title="Check finalized reference image & Before/After text/fragment cleanup"
                >
                  <Scissors className="w-3 h-3" />
                  <span>Input Cleanup</span>
                </button>
              )}
              <button
                onClick={() => runSingleAutomatedWorkflow('wf1', activeProduct)}
                disabled={isRunning}
                className="px-3 py-1.5 rounded-lg text-xs font-semibold bg-slate-100 hover:bg-slate-200 dark:bg-slate-800 dark:hover:bg-slate-700 text-slate-700 dark:text-slate-300 transition-colors flex items-center gap-1.5"
              >
                <Play className="w-3 h-3" />
                <span>Run Only 1</span>
              </button>
            </div>
          </div>
        </div>
        )}

        {/* ============================================================== */}
        {/* CARD 2: Image → Image With Scraping                            */}
        {/* ============================================================== */}
        {activeTab === 'wf2' && (
        <div className="tailadmin-card p-5 bg-white dark:bg-[#131E3D] border border-[#E2E8F0] dark:border-[#1E2C52] rounded-2xl flex flex-col justify-between shadow-xs">
          <div>
            {/* Header */}
            <div className="flex items-start justify-between gap-2 mb-3">
              <div>
                <div className="flex items-center gap-2 mb-1">
                  <span className="px-2 py-0.5 rounded text-[10px] font-mono font-bold bg-amber-50 dark:bg-amber-950/60 text-amber-600 dark:text-amber-400 border border-amber-200 dark:border-amber-800">
                    WORKFLOW 2
                  </span>
                  <span className="px-2 py-0.5 rounded text-[10px] font-mono font-bold bg-slate-100 dark:bg-slate-800 text-slate-600 dark:text-slate-400">
                    RESEARCH + ZERO123++
                  </span>
                </div>
                <h2 className="text-base font-bold text-[#1C2434] dark:text-white">
                  Image → Image (With Scraping)
                </h2>
                <p className="text-xs text-[#64748B] dark:text-[#8D9CB8] mt-0.5">
                  Web research → verified eligible anchor → Zero123++ 6-view synthesis
                </p>
              </div>

              {/* Status Pill */}
              <div className="flex items-center gap-2">
                {wf2.durationSec > 0 && (
                  <span className="text-xs font-mono font-bold text-slate-500 dark:text-slate-400">
                    {wf2.durationSec}s
                  </span>
                )}
                <span className={`inline-flex items-center gap-1 px-2.5 py-1 rounded-full text-[10px] font-bold border ${
                  wf2.status === 'COMPLETED'
                    ? 'bg-emerald-50 dark:bg-emerald-950/50 text-emerald-600 dark:text-emerald-400 border-emerald-200 dark:border-emerald-800'
                    : wf2.status === 'RUNNING'
                    ? 'bg-brand-50 dark:bg-brand-950/50 text-brand-600 dark:text-brand-400 border-brand-200 dark:border-brand-800 animate-pulse'
                    : wf2.status === 'PAUSED'
                    ? 'bg-amber-50 dark:bg-amber-950/50 text-amber-700 dark:text-amber-300 border-amber-200 dark:border-amber-800'
                    : wf2.status === 'FAILED' || wf2.status === 'INTERRUPTED' || wf2.status === 'DISCONNECTED'
                    ? 'bg-rose-50 dark:bg-rose-950/50 text-rose-600 dark:text-rose-400 border-rose-200 dark:border-rose-800'
                    : 'bg-slate-100 dark:bg-slate-800 text-slate-500 border-slate-200 dark:border-slate-700'
                }`}>
                  {wf2.status === 'COMPLETED' && <CheckCircle className="w-3 h-3" />}
                  {wf2.status === 'RUNNING' && <Clock className="w-3 h-3 animate-spin" />}
                  {wf2.status === 'PAUSED' && <AlertTriangle className="w-3 h-3" />}
                  {(wf2.status === 'FAILED' || wf2.status === 'INTERRUPTED' || wf2.status === 'DISCONNECTED') && <XCircle className="w-3 h-3" />}
                  <span>{wf2.status === 'PAUSED' ? 'PAUSED' : wf2.status}</span>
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

          {/* Footer Controls & Specs */}
          <div className="mt-4 pt-3 border-t border-slate-100 dark:border-slate-800/80 flex flex-wrap items-center justify-between gap-2">
            <div className="text-[11px] text-slate-500">
              <span>Pipeline: </span><strong className="text-slate-700 dark:text-slate-300">Research → Zero123++</strong> | 
              <span> Views: </span><strong className="text-slate-700 dark:text-slate-300">6 Novel Angles (320×320)</strong>
            </div>
            <div className="flex flex-wrap items-center gap-2">
              {(wf2.cleanupPreview || wf2.status === 'COMPLETED') && (
                <button
                  type="button"
                  onClick={() => setCleanupModalWf('wf2')}
                  className="px-2.5 py-1.5 rounded-lg text-xs font-semibold bg-indigo-50 hover:bg-indigo-100 dark:bg-indigo-950/50 dark:hover:bg-indigo-900/50 text-indigo-700 dark:text-indigo-300 border border-indigo-200 dark:border-indigo-800 flex items-center gap-1 cursor-pointer"
                  title="Check finalized anchor & Before/After text/fragment cleanup"
                >
                  <Scissors className="w-3 h-3" />
                  <span>Input Cleanup</span>
                </button>
              )}
              {(hasStoredResearch || wf2.status !== 'IDLE') && (
                <button
                  type="button"
                  data-testid="wf2-view-research-btn"
                  onClick={() => setResearchModalWf('wf2')}
                  className="px-2.5 py-1.5 rounded-lg text-xs font-semibold bg-amber-50 hover:bg-amber-100 dark:bg-amber-950/50 dark:hover:bg-amber-900/50 text-amber-700 dark:text-amber-300 border border-amber-200 dark:border-amber-800 transition-colors flex items-center gap-1 cursor-pointer"
                  title="See chosen scraped anchor, inspect all scraped images, or manually pick another"
                >
                  <Search className="w-3 h-3" />
                  <span>Scraped (Chosen / Pick)</span>
                </button>
              )}
              <button
                onClick={() => runSingleAutomatedWorkflow('wf2', activeProduct)}
                disabled={isRunning}
                className="px-3 py-1.5 rounded-lg text-xs font-semibold bg-slate-100 hover:bg-slate-200 dark:bg-slate-800 dark:hover:bg-slate-700 text-slate-700 dark:text-slate-300 transition-colors flex items-center gap-1.5"
              >
                <Play className="w-3 h-3" />
                <span>Run Only 2</span>
              </button>
            </div>
          </div>
        </div>
        )}

        {/* ============================================================== */}
        {/* CARD 3: Image → 3D Without Scraping                            */}
        {/* ============================================================== */}
        {activeTab === 'wf3' && (
        <div className="tailadmin-card p-5 bg-white dark:bg-[#131E3D] border border-[#E2E8F0] dark:border-[#1E2C52] rounded-2xl flex flex-col justify-between shadow-xs">
          <div>
            {/* Header */}
            <div className="flex items-start justify-between gap-2 mb-3">
              <div>
                <div className="flex items-center gap-2 mb-1">
                  <span className="px-2 py-0.5 rounded text-[10px] font-mono font-bold bg-blue-50 dark:bg-blue-950/60 text-blue-600 dark:text-blue-400 border border-blue-200 dark:border-blue-800">
                    WORKFLOW 3
                  </span>
                  <span className="px-2 py-0.5 rounded text-[10px] font-mono font-bold bg-slate-100 dark:bg-slate-800 text-slate-600 dark:text-slate-400">
                    SINGLE-VIEW 3D
                  </span>
                </div>
                <h2 className="text-base font-bold text-[#1C2434] dark:text-white">
                  Image → 3D (No Scraping)
                </h2>
                <p className="text-xs text-[#64748B] dark:text-[#8D9CB8] mt-0.5">
                  Direct single image input → Pixal3D neural reconstruction → 3D GLB
                </p>
              </div>

              {/* Status Pill */}
              <div className="flex items-center gap-2">
                {wf3.durationSec > 0 && (
                  <span className="text-xs font-mono font-bold text-slate-500 dark:text-slate-400">
                    {wf3.durationSec}s
                  </span>
                )}
                <span className={`inline-flex items-center gap-1 px-2.5 py-1 rounded-full text-[10px] font-bold border ${
                  wf3.status === 'COMPLETED'
                    ? 'bg-emerald-50 dark:bg-emerald-950/50 text-emerald-600 dark:text-emerald-400 border-emerald-200 dark:border-emerald-800'
                    : wf3.status === 'RUNNING'
                    ? 'bg-brand-50 dark:bg-brand-950/50 text-brand-600 dark:text-brand-400 border-brand-200 dark:border-brand-800 animate-pulse'
                    : wf3.status === 'FAILED'
                    ? 'bg-rose-50 dark:bg-rose-950/50 text-rose-600 dark:text-rose-400 border-rose-200 dark:border-rose-800'
                    : 'bg-slate-100 dark:bg-slate-800 text-slate-500 border-slate-200 dark:border-slate-700'
                }`}>
                  {wf3.status === 'COMPLETED' && <CheckCircle className="w-3 h-3" />}
                  {wf3.status === 'RUNNING' && <Clock className="w-3 h-3 animate-spin" />}
                  {wf3.status === 'FAILED' && <XCircle className="w-3 h-3" />}
                  <span>{wf3.status}</span>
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

          {/* Footer Controls & Specs */}
          <div className="mt-4 pt-3 border-t border-slate-100 dark:border-slate-800/80 flex items-center justify-between">
            <div className="text-[11px] text-slate-500">
              <span>Engine: </span><strong className="text-slate-700 dark:text-slate-300">Pixal3D (Single-View)</strong>
            </div>
            <div className="flex flex-wrap items-center gap-2">
              {(wf3.cleanupPreview || activeProduct?.directCleanupPreview || wf3.modelUrl) && (
                <button
                  type="button"
                  onClick={() => setCleanupModalWf('wf3')}
                  className="px-2.5 py-1.5 rounded-lg text-xs font-semibold bg-indigo-50 hover:bg-indigo-100 dark:bg-indigo-950/50 dark:hover:bg-indigo-900/50 text-indigo-700 dark:text-indigo-300 border border-indigo-200 dark:border-indigo-800 flex items-center gap-1 cursor-pointer"
                  title="Check finalized single-view reference & Before/After cleanup"
                >
                  <Scissors className="w-3 h-3" />
                  <span>Input Cleanup</span>
                </button>
              )}
              {wf3.modelUrl && (
                <>
                  <button
                    type="button"
                    onClick={() => setCurrentStage(5)}
                    className="px-2.5 py-1.5 rounded-lg text-xs font-semibold bg-brand-50 dark:bg-brand-950/50 text-brand-700 dark:text-brand-300 border border-brand-200 dark:border-brand-800 flex items-center gap-1 cursor-pointer"
                    title="Inspect 8 orthographic and corner views on the Reference Sheet"
                  >
                    <Layers className="w-3 h-3" />
                    <span>8-View Spec Sheet</span>
                  </button>
                  <a
                    href={resolveImageUrl(wf3.modelUrl)}
                    download={sanitizeDownloadFilename(`${activeProduct?.name || 'asset'}_direct`, 'glb')}
                    className="px-2.5 py-1.5 rounded-lg text-xs font-semibold bg-blue-50 dark:bg-blue-950/60 text-blue-600 dark:text-blue-400 border border-blue-200 dark:border-blue-800 flex items-center gap-1"
                  >
                    <Download className="w-3 h-3" />
                    <span>GLB</span>
                  </a>
                </>
              )}
              <button
                onClick={() => runSingleAutomatedWorkflow('wf3', activeProduct)}
                disabled={isRunning}
                className="px-3 py-1.5 rounded-lg text-xs font-semibold bg-slate-100 hover:bg-slate-200 dark:bg-slate-800 dark:hover:bg-slate-700 text-slate-700 dark:text-slate-300 transition-colors flex items-center gap-1.5"
              >
                <Play className="w-3 h-3" />
                <span>Run Only 3</span>
              </button>
            </div>
          </div>
        </div>
        )}

        {/* ============================================================== */}
        {/* CARD 4: Image → 3D With Scraping (Multi-View)                  */}
        {/* ============================================================== */}
        {activeTab === 'wf4' && (
        <div className="tailadmin-card p-5 bg-white dark:bg-[#131E3D] border border-[#E2E8F0] dark:border-[#1E2C52] rounded-2xl flex flex-col justify-between shadow-xs">
          <div>
            {/* Header */}
            <div className="flex items-start justify-between gap-2 mb-3">
              <div>
                <div className="flex items-center gap-2 mb-1">
                  <span className="px-2 py-0.5 rounded text-[10px] font-mono font-bold bg-emerald-50 dark:bg-emerald-950/60 text-emerald-600 dark:text-emerald-400 border border-emerald-200 dark:border-emerald-800">
                    WORKFLOW 4
                  </span>
                  <span className="px-2 py-0.5 rounded text-[10px] font-mono font-bold bg-slate-100 dark:bg-slate-800 text-slate-600 dark:text-slate-400">
                    MULTI-VIEW PRODUCTION
                  </span>
                </div>
                <h2 className="text-base font-bold text-[#1C2434] dark:text-white">
                  Image → 3D (With Scraping)
                </h2>
                <p className="text-xs text-[#64748B] dark:text-[#8D9CB8] mt-0.5">
                  Multi-view real reference alignment → Pixal3D sequential worker → Textured GLB
                </p>
              </div>

              {/* Status Pill */}
              <div className="flex items-center gap-2">
                {wf4.durationSec > 0 && (
                  <span className="text-xs font-mono font-bold text-slate-500 dark:text-slate-400">
                    {wf4.durationSec}s
                  </span>
                )}
                <span className={`inline-flex items-center gap-1 px-2.5 py-1 rounded-full text-[10px] font-bold border ${
                  wf4.status === 'COMPLETED'
                    ? 'bg-emerald-50 dark:bg-emerald-950/50 text-emerald-600 dark:text-emerald-400 border-emerald-200 dark:border-emerald-800'
                    : wf4.status === 'RUNNING'
                    ? 'bg-brand-50 dark:bg-brand-950/50 text-brand-600 dark:text-brand-400 border-brand-200 dark:border-brand-800 animate-pulse'
                    : wf4.status === 'INSUFFICIENT_VIEWS'
                    ? 'bg-amber-50 dark:bg-amber-950/50 text-amber-700 dark:text-amber-300 border-amber-200 dark:border-amber-800'
                    : wf4.status === 'FAILED'
                    ? 'bg-rose-50 dark:bg-rose-950/50 text-rose-600 dark:text-rose-400 border-rose-200 dark:border-rose-800'
                    : 'bg-slate-100 dark:bg-slate-800 text-slate-500 border-slate-200 dark:border-slate-700'
                }`}>
                  {wf4.status === 'COMPLETED' && <CheckCircle className="w-3 h-3" />}
                  {wf4.status === 'RUNNING' && <Clock className="w-3 h-3 animate-spin" />}
                  {(wf4.status === 'FAILED' || wf4.status === 'INSUFFICIENT_VIEWS') && <XCircle className="w-3 h-3" />}
                  <span>{wf4.status === 'INSUFFICIENT_VIEWS' ? 'NEEDS DECISION' : wf4.status}</span>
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

          {/* Footer Controls & Specs */}
          <div className="mt-4 pt-3 border-t border-slate-100 dark:border-slate-800/80 flex items-center justify-between">
            <div className="text-[11px] text-slate-500">
              <span>Engine: </span><strong className="text-slate-700 dark:text-slate-300">{wf4.engineUsed || 'Multi-View Pixal3D (pixal3d-mv)'}</strong>
              {wf4.telemetry?.peak_vram_mb ? (
                <span className="ml-2 font-mono text-[10px] text-slate-400">| Peak VRAM: {wf4.telemetry.peak_vram_mb} MB</span>
              ) : null}
            </div>
            <div className="flex flex-wrap items-center gap-2">
              {availableGeneratedViews.length >= 2 && wf4.status !== 'INSUFFICIENT_VIEWS' && (
                <button
                  type="button"
                  data-testid="wf4-toggle-gen-picker-btn"
                  onClick={() => setShowWf4GenPicker((prev) => !prev)}
                  className="px-2.5 py-1.5 rounded-lg text-xs font-semibold bg-purple-50 hover:bg-purple-100 dark:bg-purple-950/50 text-purple-700 dark:text-purple-300 border border-purple-200 dark:border-purple-800 flex items-center gap-1 cursor-pointer"
                >
                  <Layers className="w-3 h-3" />
                  <span>{showWf4GenPicker ? 'View 3D Model' : 'Choose Generated Views'}</span>
                </button>
              )}
              {(wf4.cleanupPreview || (wf4.cleanupComparisons && wf4.cleanupComparisons.length > 0) || wf4.modelUrl || activeProduct?.modelUrl) && (
                <button
                  type="button"
                  onClick={() => setCleanupModalWf('wf4')}
                  className="px-2.5 py-1.5 rounded-lg text-xs font-semibold bg-indigo-50 hover:bg-indigo-100 dark:bg-indigo-950/50 dark:hover:bg-indigo-900/50 text-indigo-700 dark:text-indigo-300 border border-indigo-200 dark:border-indigo-800 flex items-center gap-1 cursor-pointer"
                  title="Inspect finalized multi-view inputs & Before/After cleanup per view"
                >
                  <Scissors className="w-3 h-3" />
                  <span>Input Cleanup</span>
                </button>
              )}
              {(hasStoredResearch || wf4.status !== 'IDLE') && (
                <button
                  type="button"
                  data-testid="wf4-view-research-btn"
                  onClick={() => setResearchModalWf('wf4')}
                  className="px-2.5 py-1.5 rounded-lg text-xs font-semibold bg-emerald-50 hover:bg-emerald-100 dark:bg-emerald-950/50 dark:hover:bg-emerald-900/50 text-emerald-700 dark:text-emerald-300 border border-emerald-200 dark:border-emerald-800 flex items-center gap-1 cursor-pointer"
                  title="See chosen scraped views, inspect all scraped images, or manually pick 2–4 views"
                >
                  <Search className="w-3 h-3" />
                  <span>Scraped (Chosen / Pick)</span>
                </button>
              )}
              {(wf4.modelUrl || activeProduct?.modelUrl) && (
                <a
                  href={resolveImageUrl(wf4.modelUrl || activeProduct?.modelUrl)}
                  download={sanitizeDownloadFilename(`${activeProduct?.name || 'asset'}_multiview`, 'glb')}
                  className="px-2.5 py-1.5 rounded-lg text-xs font-semibold bg-emerald-50 dark:bg-emerald-950/60 text-emerald-600 dark:text-emerald-400 border border-emerald-200 dark:border-emerald-800 flex items-center gap-1"
                >
                  <Download className="w-3 h-3" />
                  <span>GLB</span>
                </a>
              )}
              <button
                onClick={() => runSingleAutomatedWorkflow('wf4', activeProduct)}
                disabled={isRunning}
                className="px-3 py-1.5 rounded-lg text-xs font-semibold bg-slate-100 hover:bg-slate-200 dark:bg-slate-800 dark:hover:bg-slate-700 text-slate-700 dark:text-slate-300 transition-colors flex items-center gap-1.5"
              >
                <Play className="w-3 h-3" />
                <span>Run Only 4</span>
              </button>
            </div>
          </div>
        </div>
        )}

        {/* ============================================================== */}
        {/* CARD 5: 3D -> Auto-Snapshots -> Multi-View 3D (No Scraping)     */}
        {/* ============================================================== */}
        {activeTab === 'wf5' && (
        <div className="tailadmin-card p-5 bg-white dark:bg-[#131E3D] border border-[#E2E8F0] dark:border-[#1E2C52] rounded-2xl flex flex-col justify-between shadow-xs">
          <div>
            {/* Header */}
            <div className="flex items-start justify-between gap-2 mb-3">
              <div>
                <div className="flex items-center gap-2 mb-1">
                  <span className="px-2 py-0.5 rounded text-[10px] font-mono font-bold bg-purple-50 dark:bg-purple-950/60 text-purple-600 dark:text-purple-400 border border-purple-200 dark:border-purple-800">
                    WORKFLOW 5
                  </span>
                  <span className="px-2 py-0.5 rounded text-[10px] font-mono font-bold bg-slate-100 dark:bg-slate-800 text-slate-600 dark:text-slate-400">
                    3D SNAPSHOTS → PIXAL3D-MV (NO SCRAPING)
                  </span>
                </div>
                <h2 className="text-base font-bold text-[#1C2434] dark:text-white">
                  3D → Auto-Snapshots → Multi-View 3D
                </h2>
                <p className="text-xs text-[#64748B] dark:text-[#8D9CB8] mt-0.5">
                  Renders 4 canonical orthogonal angles from Single-View 3D GLB → Multi-View Pixal3D reconstruction (zero web scraping)
                </p>
              </div>

              {/* Status Pill */}
              <div className="flex items-center gap-2">
                {wf5.durationSec > 0 && (
                  <span className="text-xs font-mono font-bold text-slate-500 dark:text-slate-400">
                    {wf5.durationSec}s
                  </span>
                )}
                <span className={`inline-flex items-center gap-1 px-2.5 py-1 rounded-full text-[10px] font-bold border ${
                  wf5.status === 'COMPLETED'
                    ? 'bg-emerald-50 dark:bg-emerald-950/50 text-emerald-600 dark:text-emerald-400 border-emerald-200 dark:border-emerald-800'
                    : wf5.status === 'RUNNING'
                    ? 'bg-purple-50 dark:bg-purple-950/50 text-purple-600 dark:text-purple-400 border-purple-200 dark:border-purple-800 animate-pulse'
                    : wf5.status === 'FAILED'
                    ? 'bg-rose-50 dark:bg-rose-950/50 text-rose-600 dark:text-rose-400 border-rose-200 dark:border-rose-800'
                    : 'bg-slate-100 dark:bg-slate-800 text-slate-500 border-slate-200 dark:border-slate-700'
                }`}>
                  {wf5.status === 'COMPLETED' && <CheckCircle className="w-3 h-3" />}
                  {wf5.status === 'RUNNING' && <Clock className="w-3 h-3 animate-spin" />}
                  {wf5.status === 'FAILED' && <XCircle className="w-3 h-3" />}
                  <span>{wf5.status || 'IDLE'}</span>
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

          {/* Footer Controls & Specs */}
          <div className="mt-4 pt-3 border-t border-slate-100 dark:border-slate-800/80 flex flex-wrap items-center justify-between gap-2">
            <div className="text-[11px] text-slate-500">
              <span>Engine: </span><strong className="text-slate-700 dark:text-slate-300">{wf5.engineUsed || 'Single-View → 4 Snapshots → Pixal3D-MV'}</strong>
              {wf5.telemetry?.peak_vram_mb ? (
                <span className="ml-2 font-mono text-[10px] text-slate-400">| Peak VRAM: {wf5.telemetry.peak_vram_mb} MB</span>
              ) : null}
            </div>
            <div className="flex flex-wrap items-center gap-2">
              {(wf5.cleanupPreview || (wf5.cleanupComparisons && wf5.cleanupComparisons.length > 0) || wf5.modelUrl || activeProduct?.wf5ModelUrl) && (
                <button
                  type="button"
                  onClick={() => setCleanupModalWf('wf5')}
                  className="px-2.5 py-1.5 rounded-lg text-xs font-semibold bg-indigo-50 hover:bg-indigo-100 dark:bg-indigo-950/50 dark:hover:bg-indigo-900/50 text-indigo-700 dark:text-indigo-300 border border-indigo-200 dark:border-indigo-800 flex items-center gap-1 cursor-pointer"
                  title="Inspect 4 snapshot inputs & Before/After cleanup per view"
                >
                  <Scissors className="w-3 h-3" />
                  <span>Input Cleanup</span>
                </button>
              )}
              {(wf5.modelUrl || activeProduct?.wf5ModelUrl) && (
                <a
                  href={resolveImageUrl(wf5.modelUrl || activeProduct?.wf5ModelUrl)}
                  download={sanitizeDownloadFilename(`${activeProduct?.name || 'asset'}_3d_snapshots_mv`, 'glb')}
                  className="px-2.5 py-1.5 rounded-lg text-xs font-semibold bg-purple-50 dark:bg-purple-950/60 text-purple-600 dark:text-purple-400 border border-purple-200 dark:border-purple-800 flex items-center gap-1"
                >
                  <Download className="w-3 h-3" />
                  <span>GLB</span>
                </a>
              )}
              <button
                onClick={() => runSingleAutomatedWorkflow('wf5', activeProduct)}
                disabled={isRunning}
                className="px-3 py-1.5 rounded-lg text-xs font-semibold bg-slate-100 hover:bg-slate-200 dark:bg-slate-800 dark:hover:bg-slate-700 text-slate-700 dark:text-slate-300 transition-colors flex items-center gap-1.5"
              >
                <Play className="w-3 h-3" />
                <span>Run Only 5</span>
              </button>
            </div>
          </div>
        </div>
        )}

      </div>

      {/* 3. Detailed Engineering Trade-off & Comparison Matrix */}
      <div className="tailadmin-card p-5 bg-white dark:bg-[#131E3D] border border-[#E2E8F0] dark:border-[#1E2C52] rounded-2xl shadow-xs">
        <h3 className="text-sm font-bold text-[#1C2434] dark:text-white mb-3">
          Pipeline Comparison & Technical Trade-off Matrix
        </h3>
        <div className="overflow-x-auto">
          <table className="w-full text-left text-xs border-collapse">
            <thead>
              <tr className="border-b border-[#E2E8F0] dark:border-[#1E2C52] text-[#64748B] dark:text-[#8D9CB8] font-bold">
                <th className="py-2.5 px-3">Pipeline Workflow</th>
                <th className="py-2.5 px-3">Primary Inputs</th>
                <th className="py-2.5 px-3">External Web Dependency</th>
                <th className="py-2.5 px-3">Output Type</th>
                <th className="py-2.5 px-3">3D Geometric Completeness</th>
                <th className="py-2.5 px-3">Ideal Industry Use Case</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-[#E2E8F0] dark:divide-[#1E2C52]">
              <tr className="hover:bg-slate-50 dark:hover:bg-[#152347]">
                <td className="py-2.5 px-3 font-semibold text-slate-800 dark:text-slate-200">
                  1. Image → Image (No Scraping)
                </td>
                <td className="py-2.5 px-3 text-slate-600 dark:text-slate-400">1 Reference Photo</td>
                <td className="py-2.5 px-3 text-emerald-600 font-semibold">None (Offline Diffusion)</td>
                <td className="py-2.5 px-3 text-slate-600 dark:text-slate-400">6 Orbital 2D Images</td>
                <td className="py-2.5 px-3 text-slate-500">N/A (Visual Plausibility)</td>
                <td className="py-2.5 px-3 text-slate-600 dark:text-slate-400">Quick concept angle validation, e-commerce thumbnails</td>
              </tr>
              <tr className="hover:bg-slate-50 dark:hover:bg-[#152347]">
                <td className="py-2.5 px-3 font-semibold text-slate-800 dark:text-slate-200">
                  2. Image → Image (With Scraping)
                </td>
                <td className="py-2.5 px-3 text-slate-600 dark:text-slate-400">SKU / Brand / Image</td>
                <td className="py-2.5 px-3 text-amber-600 font-semibold">Research + Zero123++</td>
                <td className="py-2.5 px-3 text-slate-600 dark:text-slate-400">Verified Anchor + 6 Novel Views</td>
                <td className="py-2.5 px-3 text-slate-500">N/A (Q1 Anchor + View Gate)</td>
                <td className="py-2.5 px-3 text-slate-600 dark:text-slate-400">Verified reference discovery + multi-angle novel views</td>
              </tr>
              <tr className="hover:bg-slate-50 dark:hover:bg-[#152347]">
                <td className="py-2.5 px-3 font-semibold text-slate-800 dark:text-slate-200">
                  3. Image → 3D (No Scraping)
                </td>
                <td className="py-2.5 px-3 text-slate-600 dark:text-slate-400">1 Reference Photo</td>
                <td className="py-2.5 px-3 text-emerald-600 font-semibold">None (Direct Fast Track)</td>
                <td className="py-2.5 px-3 text-slate-600 dark:text-slate-400">3D GLB (Single-View DiT)</td>
                <td className="py-2.5 px-3 text-amber-600">Plausible posterior inference</td>
                <td className="py-2.5 px-3 text-slate-600 dark:text-slate-400">Fast 3D mockup, single photo archival, prototyping</td>
              </tr>
              <tr className="hover:bg-slate-50 dark:hover:bg-[#152347]">
                <td className="py-2.5 px-3 font-semibold text-slate-800 dark:text-slate-200">
                  4. Image → 3D (With Scraping)
                </td>
                <td className="py-2.5 px-3 text-slate-600 dark:text-slate-400">Multi-Angle Approved Real Photos (2+)</td>
                <td className="py-2.5 px-3 text-amber-600 font-semibold">Active Web Harvester</td>
                <td className="py-2.5 px-3 text-slate-600 dark:text-slate-400">Textured Multi-View GLB</td>
                <td className="py-2.5 px-3 text-emerald-600 font-semibold">Multi-view geometry + measured mesh QA</td>
                <td className="py-2.5 px-3 text-slate-600 dark:text-slate-400">Multi-angle reference reconstruction (inspect mesh topology before CAD/print)</td>
              </tr>
              <tr className="hover:bg-slate-50 dark:hover:bg-[#152347]">
                <td className="py-2.5 px-3 font-semibold text-slate-800 dark:text-slate-200">
                  5. 3D → Snapshots → Multi-View 3D
                </td>
                <td className="py-2.5 px-3 text-slate-600 dark:text-slate-400">Base 3D GLB → 4 Orthogonal Snapshots</td>
                <td className="py-2.5 px-3 text-emerald-600 font-semibold">None (Self-Contained 3D Loop)</td>
                <td className="py-2.5 px-3 text-slate-600 dark:text-slate-400">Re-projected Multi-View GLB</td>
                <td className="py-2.5 px-3 text-purple-600 font-semibold">Exact 0°/90°/180°/270° camera poses</td>
                <td className="py-2.5 px-3 text-slate-600 dark:text-slate-400">Offline multi-view re-projection without external web photos</td>
              </tr>
            </tbody>
          </table>
        </div>
      </div>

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
