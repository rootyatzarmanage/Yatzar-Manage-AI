import React, { useEffect, useState } from 'react';
import { X, Loader2, Search, RefreshCw } from 'lucide-react';
import { getResearchResults } from '../../services/api';
import { autoCurateMultiViewSet, validateMultiViewSet } from '../../utils/workflowPayloads';
import ResearchResultsView from './ResearchResultsView';

/**
 * Pure read-only Research Results Modal for WF2 & WF4 (and Stage 2/3 individual views).
 * Strictly scoped by `(productId, workflowLabel, jobId)` and NEVER starts, restarts,
 * or cancels any active research/workflow execution.
 */
export default function ResearchResultsModal({
  isOpen,
  onClose,
  title = 'Research Results',
  workflowLabel = '',
  productId = null,
  productName = '',
  jobId = null,
  isJobRunning = false,
  storedData = null,
  passedReferences = [],
  selectionMode = null,
  onApplyManualSelection = null,
  isWorkflowRunning = false,
}) {
  const [livePartial, setLivePartial] = useState(null);
  const [isLoading, setIsLoading] = useState(false);
  const [manualSelection, setManualSelection] = useState([]);

  // Reset modal transient fetch buffer & manual draft whenever product, jobId, or workflow scope changes
  useEffect(() => {
    setLivePartial(null);
  }, [productId, jobId, workflowLabel]);

  useEffect(() => {
    if (!isOpen || !selectionMode) return;
    const rawRefs = Array.isArray(passedReferences) ? passedReferences.map((r) => ({ ...r })) : [];
    if (selectionMode === 'wf4_multiview' && rawRefs.length > 4) {
      const curated = autoCurateMultiViewSet(rawRefs, { maxViews: 4 });
      setManualSelection(curated.length >= 2 ? curated : rawRefs.slice(0, 4));
    } else {
      setManualSelection(rawRefs);
    }
  }, [isOpen, selectionMode, productId, workflowLabel]);

  useEffect(() => {
    if (!isOpen) return undefined;
    const lookupKey = jobId || productId;
    if (!lookupKey) return undefined;

    let cancelled = false;
    const hasStoredBuckets = Boolean(
      (storedData?.verified?.length || 0) +
        (storedData?.rejected?.length || 0) +
        (storedData?.uncertain?.length || 0) >
        0
    );

    const fetchOnce = async () => {
      if (!hasStoredBuckets) setIsLoading(true);
      try {
        const res = await getResearchResults(lookupKey, { partial: true });
        if (!cancelled && res && res.success) {
          setLivePartial(res);
        }
      } catch {
        // Non-fatal read-only fetch
      } finally {
        if (!cancelled) setIsLoading(false);
      }
    };

    if (!hasStoredBuckets || isJobRunning) {
      fetchOnce();
    }

    if (isJobRunning) {
      const iv = setInterval(fetchOnce, 2500);
      return () => {
        cancelled = true;
        clearInterval(iv);
      };
    }
    return () => {
      cancelled = true;
    };
  }, [isOpen, jobId, productId, isJobRunning, storedData?.verified?.length, storedData?.rejected?.length, storedData?.uncertain?.length]);

  if (!isOpen) return null;

  // Prefer final stored product buckets when complete; fall back cleanly to read-only partial snapshot
  const useLive = Boolean(isJobRunning || !storedData || ((storedData.verified?.length || 0) === 0 && livePartial));
  const src = useLive && livePartial ? livePartial : {};

  const verified = (useLive ? src.verified_candidates : null) ?? storedData?.verified ?? [];
  const uncertain = (useLive ? src.uncertain_candidates : null) ?? storedData?.uncertain ?? [];
  const rejected = (useLive ? src.rejected_candidates : null) ?? storedData?.rejected ?? [];
  const duplicates = (useLive ? src.duplicate_candidates : null) ?? storedData?.duplicates ?? [];
  const rawDiscoveries = (useLive ? src.raw_discoveries : null) ?? storedData?.rawDiscoveries ?? [];
  const queryLog = (useLive ? src.query_log : null) ?? storedData?.queryLog ?? [];
  const sources = (useLive ? src.sources : null) ?? storedData?.sources ?? [];
  const validationStatusInfo = src.validation_status_info ?? storedData?.validationStatusInfo ?? null;
  const summary = src.research_summary ?? storedData?.researchSummary ?? null;
  const elapsedSec = src.elapsed_time_sec ?? src.research_duration_sec ?? storedData?.durationSec ?? null;

  const getKey = (c) => String(c?.id || c?.url || c?.original_image_url || '');

  const handleToggleSelect = (cand) => {
    if (!selectionMode || !cand) return;
    const ck = getKey(cand);
    setManualSelection((prev) => {
      const exists = prev.some((x) => getKey(x) === ck);
      if (selectionMode === 'wf2_anchor') {
        return exists ? [] : [{ ...cand }];
      }
      if (exists) {
        return prev.filter((x) => getKey(x) !== ck);
      }
      if (prev.length >= 4) {
        return [...prev.slice(1), { ...cand }];
      }
      return [...prev, { ...cand }];
    });
  };

  const handleViewpointChange = (candKey, nextViewpoint) => {
    setManualSelection((prev) =>
      prev.map((item) =>
        getKey(item) === candKey
          ? {
              ...item,
              verified_viewpoint: nextViewpoint,
              viewpoint: nextViewpoint,
              angle: nextViewpoint,
              user_corrected_viewpoint: nextViewpoint,
              manual_viewpoint_corrected: true,
              manual_override_confirmed: true,
              is_manual_viewpoint: true,
            }
          : item
      )
    );
  };

  const wf4Validation = selectionMode === 'wf4_multiview' && manualSelection.length >= 2
    ? validateMultiViewSet(manualSelection, { allowGeneratedViews: false })
    : null;

  const canApplySelection =
    selectionMode === 'wf2_anchor'
      ? manualSelection.length === 1
      : selectionMode === 'wf4_multiview'
      ? manualSelection.length >= 2 && manualSelection.length <= 4 && Boolean(wf4Validation?.ready)
      : false;

  return (
    <div
      className="fixed inset-0 z-50 bg-black/60 backdrop-blur-xs flex items-center justify-center p-4"
      onClick={onClose}
    >
      <div
        className="bg-white dark:bg-[#131E3D] border border-[#E2E8F0] dark:border-[#1E2C52] rounded-2xl max-w-5xl w-full max-h-[88vh] flex flex-col shadow-2xl"
        onClick={(e) => e.stopPropagation()}
      >
        <div className="px-6 py-4 border-b border-[#E2E8F0] dark:border-[#1E2C52] flex items-center justify-between gap-3">
          <div className="flex items-center gap-3 min-w-0">
            <div className="w-9 h-9 rounded-xl bg-brand-500/10 text-brand-500 flex items-center justify-center flex-shrink-0">
              <Search className="w-4 h-4" />
            </div>
            <div className="min-w-0">
              <div className="flex items-center gap-2 flex-wrap">
                <h3 className="text-base font-bold text-[#1C2434] dark:text-white truncate">{title}</h3>
                {workflowLabel && (
                  <span className="px-2 py-0.5 rounded-md bg-indigo-500/10 text-indigo-600 dark:text-indigo-400 text-[10px] font-bold">
                    {workflowLabel}
                  </span>
                )}
                {isJobRunning && (
                  <span className="px-2 py-0.5 rounded-md bg-brand-500/10 text-brand-600 dark:text-brand-400 text-[10px] font-semibold flex items-center gap-1">
                    <RefreshCw className="w-2.5 h-2.5 animate-spin" />
                    <span>Live Updating</span>
                  </span>
                )}
              </div>
              <p className="text-xs text-[#64748B] dark:text-[#94A3B8] truncate">
                {productName || productId || 'Product'} {jobId ? `• Job ${jobId}` : ''}
              </p>
            </div>
          </div>

          <button
            type="button"
            onClick={onClose}
            className="p-2 rounded-xl bg-[#F1F5F9] dark:bg-[#172449] text-[#475569] dark:text-[#CBD5E1] hover:bg-rose-500 hover:text-white transition-colors cursor-pointer"
            title="Close without interrupting workflow"
          >
            <X className="w-4 h-4" />
          </button>
        </div>

        <div className="p-6 overflow-y-auto flex-1">
          {isLoading && verified.length === 0 && uncertain.length === 0 && rejected.length === 0 ? (
            <div className="py-16 flex flex-col items-center justify-center gap-3 text-xs text-[#64748B] dark:text-[#94A3B8]">
              <Loader2 className="w-6 h-6 animate-spin text-brand-500" />
              <span>Loading research candidates...</span>
            </div>
          ) : (
            <ResearchResultsView
              verified={verified}
              uncertain={uncertain}
              rejected={rejected}
              duplicates={duplicates}
              rawDiscoveries={rawDiscoveries}
              queryLog={queryLog}
              sources={sources}
              passedReferences={passedReferences}
              validationStatusInfo={validationStatusInfo}
              summary={summary}
              elapsedSec={elapsedSec}
              isPartial={Boolean(isJobRunning || src.partial)}
              currentPhase={src.current_phase}
              selectionMode={selectionMode}
              manualSelection={manualSelection}
              onToggleSelect={handleToggleSelect}
              onViewpointChange={handleViewpointChange}
            />
          )}
        </div>

        {selectionMode && onApplyManualSelection && (
          <div className="px-6 py-3.5 border-t border-[#E2E8F0] dark:border-[#1E2C52] bg-[#F8FAFC] dark:bg-[#0B1120] rounded-b-2xl flex flex-wrap items-center justify-between gap-3">
            <div className="text-xs text-[#475569] dark:text-[#94A3B8] space-y-0.5 max-w-xl">
              {selectionMode === 'wf2_anchor' ? (
                <span>
                  Pick <strong>1 anchor image</strong> from the scraped gallery to synthesize 6 Zero123++ views.
                </span>
              ) : (
                <>
                  <span>
                    Pick <strong>2–4 distinct complementary views</strong> ({manualSelection.length}/4 selected, 1 per angle).
                  </span>
                  {wf4Validation && !wf4Validation.ready && (
                    <p className="text-[11px] font-semibold text-amber-600 dark:text-amber-400">
                      ⚠️ {wf4Validation.summary_message}
                    </p>
                  )}
                </>
              )}
            </div>
            <div className="flex flex-wrap items-center gap-2">
              {selectionMode === 'wf4_multiview' && verified.length >= 2 && (
                <button
                  type="button"
                  onClick={() => {
                    const pool = [...verified, ...uncertain.filter((u) => u.reconstruction_eligible !== false)];
                    const autoSet = autoCurateMultiViewSet(pool, { maxViews: 4 });
                    setManualSelection(autoSet.length >= 2 ? autoSet : pool.slice(0, 4));
                  }}
                  className="px-3 py-1.5 rounded-xl text-xs font-semibold bg-emerald-50 hover:bg-emerald-100 dark:bg-emerald-950/50 text-emerald-700 dark:text-emerald-300 border border-emerald-200 dark:border-emerald-800 cursor-pointer"
                >
                  Auto-Pick Best 2–4 Angles
                </button>
              )}
              {manualSelection.length > 0 && (
                <button
                  type="button"
                  onClick={() => setManualSelection([])}
                  className="px-3 py-1.5 rounded-xl text-xs font-semibold bg-slate-200 hover:bg-slate-300 dark:bg-slate-800 dark:hover:bg-slate-700 text-slate-700 dark:text-slate-200 cursor-pointer"
                >
                  Clear Pick
                </button>
              )}
              <button
                type="button"
                disabled={!canApplySelection || isWorkflowRunning}
                onClick={() => {
                  onApplyManualSelection(manualSelection, {
                    verified,
                    uncertain,
                    rejected,
                    queryLog,
                    sources,
                  });
                  onClose();
                }}
                className="px-4 py-2 rounded-xl text-xs font-bold bg-brand-600 hover:bg-brand-700 disabled:opacity-50 disabled:cursor-not-allowed text-white shadow-xs transition-colors cursor-pointer"
              >
                {isWorkflowRunning
                  ? 'Active Workflow Running...'
                  : selectionMode === 'wf2_anchor'
                  ? 'Run WF2 With Selected Anchor →'
                  : `Run WF4 With ${manualSelection.length} Selected View${manualSelection.length === 1 ? '' : 's'} →`}
              </button>
            </div>
          </div>
        )}
      </div>
    </div>
  );
}
