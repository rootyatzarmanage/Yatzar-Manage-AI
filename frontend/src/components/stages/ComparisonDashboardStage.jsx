import React, { useState } from 'react';
import { useProducts } from '../../context/productContextCore';
import { downloadPipelineReport } from '../../services/reportGenerator';
import { summarizeAutomatedRunOutcomes } from '../../utils/automatedRunner';
import { resolveAssetUrl, sanitizeDownloadFilename } from '../../utils/urlUtils';
import ThreeCADViewer from '../viewport/ThreeCADViewer';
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
} from 'lucide-react';

const resolveImageUrl = (imgUrl) => resolveAssetUrl(imgUrl);

export default function ComparisonDashboardStage() {
  const { 
    activeProduct, 
    updateActiveProduct,
    setCurrentStage, 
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

  const { isRunning, currentStep, totalDurationSec, backendUnreachable, backendError, workflows } = automatedRunState;
  const wf1 = workflows.wf1;
  const wf2 = workflows.wf2;
  const wf3 = workflows.wf3;
  const wf4 = workflows.wf4;

  const handleRunAll = () => {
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
                Phase 6: 4-Workflow Evaluation
              </span>
            </div>
            <h1 className="text-xl font-bold text-[#1C2434] dark:text-white">
              Automated Four-Workflow Comparison Dashboard
            </h1>
            <p className="text-xs text-[#64748B] dark:text-[#8D9CB8]">
              Comparing Image → Image (±Scraping) and Image → 3D (±Scraping) for <strong className="text-slate-800 dark:text-slate-200">{activeProduct?.name || 'Active Product'}</strong> ({activeProduct?.modelNumber || activeProduct?.id}).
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
              <span>{isRunning ? 'Running Pipelines...' : 'Run All 4 Workflows'}</span>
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
                      Executing Step {currentStep} of 4
                    </span>
                    <span className="w-2 h-2 rounded-full bg-brand-500 animate-ping"></span>
                  </div>
                  <p className="text-xs text-slate-700 dark:text-slate-300 font-medium">
                    {currentStep === 1 && 'Running Workflow 1: Single image novel view synthesis via Zero123++ diffusion...'}
                    {currentStep === 2 && 'Running Workflow 2: Researching web for authentic product photos & specs...'}
                    {currentStep === 3 && 'Running Workflow 3: Direct single-view Pixal3D neural reconstruction...'}
                    {currentStep === 4 && 'Running Workflow 4: Pixal3D multi-view sequential worker & manifold validation...'}
                  </p>
                </div>
              </div>
              <div className="flex items-center gap-2 text-xs font-mono font-semibold text-brand-600 dark:text-brand-400 bg-white/60 dark:bg-slate-900/60 px-3 py-1.5 rounded-lg border border-brand-500/20">
                <Clock className="w-3.5 h-3.5" />
                <span>GPU-Sequential Safe Queue</span>
              </div>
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
              <span>Click "Run All 4 Workflows" to execute the complete automated demo sequentially.</span>
              <span className="font-mono text-[11px]">4 Workflows Ready</span>
            </div>
          )}
        </div>
      </div>

      {/* 2. Four-Workflow Comparison Grid (2 x 2) */}
      <div className="grid grid-cols-1 lg:grid-cols-2 gap-6">

        {/* ============================================================== */}
        {/* CARD 1: Image → Image Without Scraping                         */}
        {/* ============================================================== */}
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
                </div>
              ) : wf1.views && wf1.views.length > 0 ? (
                <div className="space-y-2">
                  <div className="flex items-center justify-between text-[11px] text-slate-500 px-1">
                    <span>Generated 6 Canonical Viewpoints</span>
                    <span className="font-mono text-indigo-500 font-semibold">Zero123++ v1.2</span>
                  </div>
                  <div className="grid grid-cols-3 gap-2">
                    {wf1.views.map((v, i) => (
                      <div
                        key={v.id || i}
                        onClick={() => setSelectedZoomImage(v.url)}
                        className="group relative rounded-lg overflow-hidden border border-slate-200 dark:border-slate-700 bg-white dark:bg-slate-900 cursor-pointer aspect-square"
                      >
                        <img
                          src={resolveImageUrl(v.url)}
                          alt={v.angle || `View ${i + 1}`}
                          className="w-full h-full object-contain p-1 group-hover:scale-105 transition-transform"
                        />
                        <span className="absolute bottom-1 right-1 px-1.5 py-0.5 rounded text-[9px] font-mono font-bold bg-black/75 text-white">
                          {v.azimuth !== undefined ? `${v.azimuth}°` : v.angle}
                        </span>
                      </div>
                    ))}
                  </div>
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
          <div className="mt-4 pt-3 border-t border-slate-100 dark:border-slate-800/80 flex items-center justify-between">
            <div className="text-[11px] text-slate-500">
              <span>Web Scraping: </span><strong className="text-slate-700 dark:text-slate-300">No</strong> | 
              <span> Model: </span><strong className="text-slate-700 dark:text-slate-300">Zero123++</strong>
            </div>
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

        {/* ============================================================== */}
        {/* CARD 2: Image → Image With Scraping                            */}
        {/* ============================================================== */}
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
                      Synthesized <strong className="text-emerald-500">{wf2.views.length} Canonical Views</strong> from Verified Anchor
                    </span>
                    <span className="font-mono text-amber-500 font-semibold">
                      Seed {wf2.qualitySummary?.seed ?? 42} • {wf2.qualitySummary?.profile_id || 'balanced_baseline_v1'}
                    </span>
                  </div>

                  <div className="grid grid-cols-3 gap-2">
                    {wf2.views.map((v, i) => (
                      <div
                        key={v.id || i}
                        onClick={() => setSelectedZoomImage(v.url)}
                        className="group relative rounded-lg overflow-hidden border border-slate-200 dark:border-slate-700 bg-white dark:bg-slate-900 cursor-pointer aspect-square"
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
                        <span className="absolute bottom-1 right-1 px-1.5 py-0.5 rounded text-[9px] font-mono font-bold bg-black/75 text-white">
                          {v.azimuth !== undefined ? `${v.azimuth}°` : (v.angle || `V${i + 1}`)}
                        </span>
                      </div>
                    ))}
                  </div>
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
          <div className="mt-4 pt-3 border-t border-slate-100 dark:border-slate-800/80 flex items-center justify-between">
            <div className="text-[11px] text-slate-500">
              <span>Pipeline: </span><strong className="text-slate-700 dark:text-slate-300">Research → Zero123++</strong> | 
              <span> Views: </span><strong className="text-slate-700 dark:text-slate-300">6 Novel Angles (320×320)</strong>
            </div>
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

        {/* ============================================================== */}
        {/* CARD 3: Image → 3D Without Scraping                            */}
        {/* ============================================================== */}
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
            <div className="min-h-[380px] h-[400px] rounded-xl bg-slate-50 dark:bg-[#080B11] border border-slate-200 dark:border-white/10 overflow-hidden relative flex flex-col justify-center">
              {wf3.status === 'RUNNING' ? (
                <div className="text-center py-10 space-y-3">
                  <div className="w-10 h-10 mx-auto rounded-full border-2 border-blue-500 border-t-transparent animate-spin"></div>
                  <p className="text-xs font-bold text-slate-800 dark:text-slate-200">
                    Pixal3D Single-View Reconstructing...
                  </p>
                  <p className="text-[11px] text-slate-500 font-mono">
                    1536 Cascade • Flexible Dual Grid 300k faces
                  </p>
                </div>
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
            <div className="flex items-center gap-2">
              {wf3.modelUrl && (
                <a
                  href={resolveImageUrl(wf3.modelUrl)}
                  download={sanitizeDownloadFilename(`${activeProduct?.name || 'asset'}_direct`, 'glb')}
                  className="px-2.5 py-1.5 rounded-lg text-xs font-semibold bg-blue-50 dark:bg-blue-950/60 text-blue-600 dark:text-blue-400 border border-blue-200 dark:border-blue-800 flex items-center gap-1"
                >
                  <Download className="w-3 h-3" />
                  <span>GLB</span>
                </a>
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

        {/* ============================================================== */}
        {/* CARD 4: Image → 3D With Scraping (Multi-View)                  */}
        {/* ============================================================== */}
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
            <div className="min-h-[380px] h-[400px] rounded-xl bg-slate-50 dark:bg-[#080B11] border border-slate-200 dark:border-white/10 overflow-hidden relative flex flex-col justify-center">
              {wf4.status === 'RUNNING' ? (
                <div className="text-center py-10 space-y-3">
                  <div className="w-10 h-10 mx-auto rounded-full border-2 border-emerald-500 border-t-transparent animate-spin"></div>
                  <p className="text-xs font-bold text-slate-800 dark:text-slate-200">
                    Pixal3D Multi-View Worker Executing...
                  </p>
                  <p className="text-[11px] text-slate-500 font-mono">
                    Multi-stage DiT inference • UV texture bake • Live GLB export
                  </p>
                </div>
              ) : wf4.status === 'INSUFFICIENT_VIEWS' ? (
                <div className="p-6 text-center space-y-3" data-testid="wf4-insufficient-views-card">
                  <AlertTriangle className="w-8 h-8 text-amber-500 mx-auto" />
                  <p className="text-xs font-bold text-amber-700 dark:text-amber-300">
                    Multi-View Requires 2+ Usable Distinct Real Views
                  </p>
                  <p className="text-[11px] text-slate-600 dark:text-slate-300 max-w-md mx-auto">
                    {wf4.error}
                  </p>
                  <div className="flex flex-wrap items-center justify-center gap-2 pt-2">
                    <button
                      onClick={() => setCurrentStage(1)}
                      className="px-3 py-1.5 rounded-lg text-xs font-semibold bg-brand-600 hover:bg-brand-700 text-white"
                    >
                      Add / Select More Views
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
            <div className="flex items-center gap-2">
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

    </div>
  );
}
