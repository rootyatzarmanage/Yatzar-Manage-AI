import React, { useState } from 'react';
import {
  CheckCircle2,
  XCircle,
  HelpCircle,
  Copy,
  ExternalLink,
  ZoomIn,
  X,
  Image as ImageIcon,
  ShieldAlert,
  Sparkles,
  Clock,
  Globe,
  Search,
  Layers,
} from 'lucide-react';
import { getReconstructionEligibility } from '../../utils/selectionState';

const STATUS_BADGE = {
  VERIFIED: 'bg-emerald-600 text-white border-emerald-700',
  UNCERTAIN: 'bg-amber-500 text-white border-amber-600',
  PENDING_VLM: 'bg-amber-500 text-white border-amber-600',
  REJECTED: 'bg-rose-600 text-white border-rose-700',
  DUPLICATE: 'bg-slate-600 text-white border-slate-700',
};

function formatDims(dims) {
  if (!dims) return null;
  if (Array.isArray(dims) && dims.length === 2 && dims[0] > 0 && dims[1] > 0) {
    return `${dims[0]}×${dims[1]}`;
  }
  if (typeof dims === 'object' && dims.width > 0 && dims.height > 0) {
    return `${dims.width}×${dims.height}`;
  }
  return null;
}

function getPreviewUrl(candidate, imgError) {
  if (!candidate) return '';
  return (
    (!imgError && candidate.url) ||
    candidate.thumbnail_url ||
    candidate.original_image_url ||
    candidate.source_url ||
    ''
  );
}

const VIEWPOINT_CHOICES = [
  'FRONT_0',
  'THREE_QUARTER',
  'SIDE_90',
  'SIDE_270',
  'BACK_180',
  'TOP',
  'BOTTOM',
];

function normalizeSelectViewpoint(cand) {
  const raw = String(
    cand?.user_corrected_viewpoint ||
    cand?.verified_viewpoint ||
    cand?.viewpoint ||
    cand?.view ||
    cand?.angle ||
    'FRONT_0'
  ).trim().toUpperCase().replace(/-/g, '_').replace(/ /g, '_');

  if (VIEWPOINT_CHOICES.includes(raw)) return raw;
  if (raw.includes('BACK') || raw.includes('REAR')) return 'BACK_180';
  if (raw.includes('LEFT')) return 'SIDE_270';
  if (raw.includes('RIGHT') || raw === 'SIDE' || raw === 'SIDE_PROFILE') return 'SIDE_90';
  if (raw.includes('THREE_QUARTER') || raw.includes('ISOMETRIC') || raw.includes('3_4')) return 'THREE_QUARTER';
  if (raw.includes('TOP')) return 'TOP';
  if (raw.includes('BOTTOM')) return 'BOTTOM';
  return 'FRONT_0';
}

function getCandKey(c) {
  return String(c?.id || c?.url || c?.original_image_url || '');
}

function ReadOnlyCandidateCard({
  candidate,
  bucket,
  isPassedToModel,
  passedIndex = -1,
  selectionMode = null,
  isManualSelected = false,
  manualIndex = -1,
  onToggleSelect = null,
  onInspect,
}) {
  const [imgError, setImgError] = useState(false);
  const previewUrl = getPreviewUrl(candidate, imgError);
  const sourcePageUrl = candidate.source_page_url || candidate.original_image_url || candidate.source_url || candidate.url || '';
  const origImgUrl = candidate.original_image_url || candidate.source_url || candidate.url || '';
  const rawSim = candidate.visual_sim_to_seed ?? candidate.dino_similarity;
  const hasSim = rawSim !== undefined && rawSim !== null && !Number.isNaN(Number(rawSim));
  const prodConf = candidate.product_confidence ?? candidate.product_match_confidence;
  const hasConf = prodConf !== undefined && prodConf !== null && !Number.isNaN(Number(prodConf));
  const dimsText = formatDims(candidate.image_dimensions);
  const recElig = getReconstructionEligibility(candidate);
  const statusKey = bucket || candidate.validation_status || candidate.status || 'VERIFIED';
  const viewpoint = candidate.verified_viewpoint || candidate.view || candidate.angle;

  const reasonText =
    statusKey === 'REJECTED'
      ? (candidate.rejection_reason || candidate.explanation || 'Rejected during verification')
      : statusKey === 'UNCERTAIN'
      ? (candidate.uncertainty_reason || candidate.explanation || 'Unconfirmed identity')
      : statusKey === 'DUPLICATE'
      ? (candidate.suppression_reason || candidate.explanation || `Duplicate of ${candidate.duplicate_of || 'canonical view'}`)
      : (candidate.explanation || candidate.recommendation_reason || 'Verified product candidate');

  return (
    <div
      className={`rounded-2xl border p-3 bg-white dark:bg-[#131E3D] flex flex-col justify-between transition-all ${
        isPassedToModel
          ? 'border-indigo-500 ring-2 ring-indigo-500/20'
          : 'border-[#E2E8F0] dark:border-[#1E2C52]'
      }`}
    >
      <div>
        <div className="relative h-40 w-full rounded-xl overflow-hidden bg-[#F8FAFC] dark:bg-[#0B1120] mb-2.5 flex items-center justify-center border border-[#E2E8F0]/70 dark:border-[#1E2C52]">
          {previewUrl ? (
            <img
              src={previewUrl}
              alt={candidate.title || 'Candidate thumbnail'}
              onError={() => setImgError(true)}
              className="max-w-full max-h-full w-auto h-auto object-contain p-1.5"
            />
          ) : (
            <div className="flex flex-col items-center text-[#94A3B8] text-[11px] p-3">
              <ImageIcon className="w-5 h-5 mb-1" />
              <span>Preview unavailable</span>
            </div>
          )}

          <div className="absolute top-2 left-2 flex flex-wrap gap-1 max-w-[78%]">
            <span className={`px-2 py-0.5 rounded-md text-[10px] font-bold border flex items-center gap-1 ${STATUS_BADGE[statusKey] || STATUS_BADGE.DUPLICATE}`}>
              {statusKey === 'VERIFIED' && <CheckCircle2 className="w-2.5 h-2.5" />}
              {(statusKey === 'UNCERTAIN' || statusKey === 'PENDING_VLM') && <HelpCircle className="w-2.5 h-2.5" />}
              {statusKey === 'REJECTED' && <XCircle className="w-2.5 h-2.5" />}
              {statusKey === 'DUPLICATE' && <Copy className="w-2.5 h-2.5" />}
              <span>{statusKey}</span>
            </span>
            {isPassedToModel && (
              <span className="px-2 py-0.5 rounded-md text-[10px] font-bold bg-indigo-600 text-white flex items-center gap-1 shadow-xs">
                <Sparkles className="w-2.5 h-2.5" />
                <span>{passedIndex >= 0 ? `Chosen #${passedIndex + 1}` : 'Chosen for Model'}</span>
              </span>
            )}
            {selectionMode && isManualSelected && (
              <span className="px-2 py-0.5 rounded-md text-[10px] font-bold bg-brand-600 text-white flex items-center gap-1 shadow-xs">
                <CheckCircle2 className="w-2.5 h-2.5" />
                <span>{selectionMode === 'wf2_anchor' ? 'Picked' : `Picked #${manualIndex + 1}`}</span>
              </span>
            )}
            {statusKey === 'VERIFIED' && !recElig.eligible && (
              <span className="px-2 py-0.5 rounded-md text-[10px] font-bold bg-amber-600 text-white" title={recElig.reason}>
                RESEARCH ONLY
              </span>
            )}
          </div>

          <button
            type="button"
            onClick={() => onInspect(candidate, statusKey, isPassedToModel)}
            title="Inspect full metadata & full-size image"
            className="absolute top-2 right-2 p-1.5 rounded-lg bg-black/65 hover:bg-black/85 text-white cursor-pointer"
          >
            <ZoomIn className="w-3.5 h-3.5" />
          </button>

          {viewpoint && (
            <span className="absolute bottom-2 left-2 px-2 py-0.5 rounded-md text-[10px] font-semibold bg-black/75 text-white truncate max-w-[88%]">
              View: {viewpoint}
            </span>
          )}
        </div>

        <p className="text-xs font-semibold text-[#1C2434] dark:text-white line-clamp-2 min-h-[2rem]" title={candidate.title}>
          {candidate.title || 'Candidate Image'}
        </p>

        <div className="mt-1.5 flex items-center justify-between gap-2 text-[10px] text-[#64748B] dark:text-[#94A3B8]">
          <span className="truncate font-medium" title={candidate.source_domain}>
            {candidate.source_domain || candidate.source || 'Web Source'}
          </span>
          <div className="flex items-center gap-2 flex-shrink-0">
            {sourcePageUrl && (
              <a
                href={sourcePageUrl}
                target="_blank"
                rel="noreferrer"
                className="inline-flex items-center gap-0.5 text-brand-600 dark:text-brand-400 font-semibold hover:underline"
                title={sourcePageUrl}
              >
                <span>Source</span>
                <ExternalLink className="w-2.5 h-2.5" />
              </a>
            )}
            {origImgUrl && origImgUrl !== sourcePageUrl && (
              <a
                href={origImgUrl}
                target="_blank"
                rel="noreferrer"
                className="inline-flex items-center gap-0.5 text-slate-600 dark:text-slate-300 font-semibold hover:underline"
                title={origImgUrl}
              >
                <span>Image URL</span>
                <ExternalLink className="w-2.5 h-2.5" />
              </a>
            )}
          </div>
        </div>

        <div className="mt-2 flex flex-wrap gap-1 text-[10px]">
          {hasSim && (
            <span className="px-1.5 py-0.5 rounded bg-sky-50 dark:bg-sky-950/40 text-sky-700 dark:text-sky-300 border border-sky-200 dark:border-sky-800/60 font-mono">
              DINOv2: {Number(rawSim).toFixed(3)}
            </span>
          )}
          {hasConf && (
            <span className="px-1.5 py-0.5 rounded bg-emerald-50 dark:bg-emerald-950/40 text-emerald-700 dark:text-emerald-300 border border-emerald-200 dark:border-emerald-800/60 font-mono">
              VLM Conf: {Number(prodConf).toFixed(2)}
            </span>
          )}
          {candidate.product_match && (
            <span className="px-1.5 py-0.5 rounded bg-slate-100 dark:bg-slate-800 text-slate-700 dark:text-slate-300 font-mono">
              {candidate.product_match}
            </span>
          )}
          {dimsText && (
            <span className="px-1.5 py-0.5 rounded bg-slate-100 dark:bg-slate-800 text-slate-600 dark:text-slate-400 font-mono">
              {dimsText}
            </span>
          )}
        </div>

        <p className="mt-2 text-[11px] leading-snug text-[#475569] dark:text-[#94A3B8] line-clamp-3" title={reasonText}>
          {reasonText}
        </p>
        {statusKey === 'VERIFIED' && !recElig.eligible && recElig.reason && (
          <p className="mt-1 text-[10px] text-amber-700 dark:text-amber-300 font-medium line-clamp-2">
            3D Blocked: {recElig.reason}
          </p>
        )}
      </div>

      {selectionMode && onToggleSelect && (statusKey === 'VERIFIED' || statusKey === 'UNCERTAIN' || statusKey === 'PENDING_VLM') && (
        <button
          type="button"
          onClick={() => onToggleSelect({ ...candidate, status: statusKey, validation_status: statusKey })}
          className={`mt-2.5 w-full py-1.5 px-2.5 rounded-xl text-[11px] font-bold border transition-all cursor-pointer flex items-center justify-center gap-1.5 ${
            isManualSelected
              ? 'bg-brand-600 hover:bg-brand-700 text-white border-brand-700'
              : 'bg-[#F8FAFC] hover:bg-brand-50 dark:bg-[#0B1120] dark:hover:bg-brand-950/40 text-[#1C2434] dark:text-white border-[#CBD5E1] dark:border-[#1E2C52]'
          }`}
        >
          <CheckCircle2 className="w-3.5 h-3.5" />
          <span>
            {selectionMode === 'wf2_anchor'
              ? (isManualSelected ? 'Selected WF2 Anchor' : 'Pick as WF2 Anchor')
              : (isManualSelected ? `Selected for WF4 (#${manualIndex + 1})` : 'Select for WF4')}
          </span>
        </button>
      )}
    </div>
  );
}

export default function ResearchResultsView({
  verified = [],
  uncertain = [],
  rejected = [],
  duplicates = [],
  rawDiscoveries = [],
  queryLog = [],
  sources = [],
  passedReferences = [],
  validationStatusInfo = null,
  summary = null,
  elapsedSec = null,
  isPartial = false,
  currentPhase = null,
  selectionMode = null,
  manualSelection = [],
  onToggleSelect = null,
  onViewpointChange = null,
}) {
  const [activeTab, setActiveTab] = useState('verified');
  const [inspected, setInspected] = useState(null);

  const getPassedIndex = (cand) => {
    if (!cand || !Array.isArray(passedReferences)) return -1;
    const ck = getCandKey(cand);
    return passedReferences.findIndex((ref) => (
      (cand.id && ref?.id && String(cand.id) === String(ref.id)) ||
      (cand.url && ref?.url && String(cand.url) === String(ref.url)) ||
      (cand.original_image_url && ref?.original_image_url && String(cand.original_image_url) === String(ref.original_image_url)) ||
      (ck && getCandKey(ref) === ck)
    ));
  };

  const getManualIndex = (cand) => {
    if (!cand || !Array.isArray(manualSelection)) return -1;
    const ck = getCandKey(cand);
    return manualSelection.findIndex((sel) => (
      (cand.id && sel?.id && String(cand.id) === String(sel.id)) ||
      (cand.url && sel?.url && String(cand.url) === String(sel.url)) ||
      (ck && getCandKey(sel) === ck)
    ));
  };

  const tabItems = [
    { key: 'verified', label: `Verified (${verified.length})`, items: verified, bucket: 'VERIFIED' },
    { key: 'uncertain', label: `Uncertain (${uncertain.length})`, items: uncertain, bucket: 'UNCERTAIN' },
    { key: 'rejected', label: `Rejected (${rejected.length})`, items: rejected, bucket: 'REJECTED' },
    { key: 'duplicates', label: `Duplicates (${duplicates.length})`, items: duplicates, bucket: 'DUPLICATE' },
    { key: 'queries', label: `Queries & Sources (${queryLog.length})`, items: [], bucket: null },
  ];

  const currentTab = tabItems.find((t) => t.key === activeTab) || tabItems[0];
  const totalDiscovered =
    summary?.total_discovered ??
    summary?.raw_discovered ??
    (rawDiscoveries?.length || (verified.length + uncertain.length + rejected.length + duplicates.length));
  const vlmDegraded = Boolean(validationStatusInfo && validationStatusInfo.available === false);

  return (
    <div className="space-y-4">
      {/* Research Telemetry Strip */}
      <div className="grid grid-cols-2 sm:grid-cols-6 gap-2.5">
        <div className="rounded-xl border border-[#E2E8F0] dark:border-[#1E2C52] bg-[#F8FAFC] dark:bg-[#0B1120] p-2.5">
          <span className="text-[10px] uppercase font-semibold text-[#64748B] dark:text-[#8D9CB8]">Discovered</span>
          <p className="text-base font-bold text-[#1C2434] dark:text-white">{totalDiscovered}</p>
        </div>
        <div className="rounded-xl border border-emerald-200 dark:border-emerald-900/50 bg-emerald-50/70 dark:bg-emerald-950/20 p-2.5">
          <span className="text-[10px] uppercase font-semibold text-emerald-700 dark:text-emerald-300">Verified</span>
          <p className="text-base font-bold text-emerald-700 dark:text-emerald-300">{verified.length}</p>
        </div>
        <div className="rounded-xl border border-amber-200 dark:border-amber-900/50 bg-amber-50/70 dark:bg-amber-950/20 p-2.5">
          <span className="text-[10px] uppercase font-semibold text-amber-700 dark:text-amber-300">Uncertain</span>
          <p className="text-base font-bold text-amber-700 dark:text-amber-300">{uncertain.length}</p>
        </div>
        <div className="rounded-xl border border-rose-200 dark:border-rose-900/50 bg-rose-50/70 dark:bg-rose-950/20 p-2.5">
          <span className="text-[10px] uppercase font-semibold text-rose-700 dark:text-rose-300">Rejected</span>
          <p className="text-base font-bold text-rose-700 dark:text-rose-300">{rejected.length}</p>
        </div>
        <div className="rounded-xl border border-[#E2E8F0] dark:border-[#1E2C52] bg-[#F8FAFC] dark:bg-[#0B1120] p-2.5">
          <span className="text-[10px] uppercase font-semibold text-[#64748B] dark:text-[#8D9CB8]">Duplicates</span>
          <p className="text-base font-bold text-[#475569] dark:text-[#CBD5E1]">{duplicates.length}</p>
        </div>
        <div className="rounded-xl border border-[#E2E8F0] dark:border-[#1E2C52] bg-[#F8FAFC] dark:bg-[#0B1120] p-2.5">
          <span className="text-[10px] uppercase font-semibold text-[#64748B] dark:text-[#8D9CB8] flex items-center gap-1">
            <Clock className="w-3 h-3" />
            <span>{isPartial ? 'Live Elapsed' : 'Duration'}</span>
          </span>
          <p className="text-base font-bold font-mono text-[#1C2434] dark:text-white">
            {elapsedSec != null ? `${Number(elapsedSec).toFixed(1)}s` : '—'}
          </p>
        </div>
      </div>

      {isPartial && (
        <div className="rounded-xl border border-brand-200 dark:border-brand-800/60 bg-brand-50/70 dark:bg-brand-950/25 px-3.5 py-2 text-xs text-brand-700 dark:text-brand-300 flex items-center justify-between gap-2">
          <span>
            Live research snapshot ({currentPhase || 'Running'}): inspecting partial results without interrupting the running job.
          </span>
        </div>
      )}

      {vlmDegraded && (
        <div className="rounded-xl border border-amber-200 dark:border-amber-800/60 bg-amber-50 dark:bg-amber-950/20 px-3.5 py-2 text-xs text-amber-800 dark:text-amber-200 flex items-center gap-2">
          <ShieldAlert className="w-4 h-4 flex-shrink-0 text-amber-600" />
          <span>
            Degraded validation mode: VLM semantic check was unavailable ({validationStatusInfo?.reason || 'offline'}); deterministic heuristics &amp; DINOv2 filtering applied.
          </span>
        </div>
      )}

      {/* Selected / Actually Passed Into Downstream Model Strip */}
      {passedReferences && passedReferences.length > 0 && (
        <div className="rounded-2xl border border-indigo-200 dark:border-indigo-900/60 bg-indigo-50/50 dark:bg-indigo-950/20 p-3.5 space-y-2.5">
          <div className="flex items-center justify-between gap-2">
            <div className="flex items-center gap-2">
              <Layers className="w-4 h-4 text-indigo-600 dark:text-indigo-400" />
              <span className="text-xs font-bold text-[#1C2434] dark:text-white">
                Chosen Scraped Image(s) Used in Workflow ({passedReferences.length})
              </span>
            </div>
          </div>
          <div className="grid grid-cols-1 sm:grid-cols-2 md:grid-cols-4 gap-2.5">
            {passedReferences.map((ref, idx) => (
              <div
                key={ref.id || ref.url || idx}
                className="flex items-center gap-2.5 rounded-xl border border-indigo-200 dark:border-indigo-800/60 bg-white dark:bg-[#131E3D] p-2"
              >
                <div className="w-12 h-12 rounded-lg bg-[#F8FAFC] dark:bg-[#0B1120] border border-[#E2E8F0] dark:border-[#1E2C52] flex items-center justify-center overflow-hidden flex-shrink-0">
                  {getPreviewUrl(ref, false) ? (
                    <img src={getPreviewUrl(ref, false)} alt={ref.title || `Ref ${idx + 1}`} className="w-full h-full object-contain" />
                  ) : (
                    <ImageIcon className="w-4 h-4 text-[#94A3B8]" />
                  )}
                </div>
                <div className="min-w-0 flex-1">
                  <p className="text-[11px] font-bold text-[#1C2434] dark:text-white truncate">
                    #{idx + 1} • {ref.verified_viewpoint || ref.viewpoint || ref.view || ref.angle || 'Reference'}
                  </p>
                  <p className="text-[10px] text-[#64748B] dark:text-[#94A3B8] truncate">
                    {ref.title || ref.source_domain || ref.id || 'Selected Reference'}
                  </p>
                </div>
              </div>
            ))}
          </div>
        </div>
      )}

      {/* Interactive Manual Override Bar (when opened for WF2/WF4 picking) */}
      {selectionMode && manualSelection.length > 0 && (
        <div className="rounded-2xl border border-brand-200 dark:border-brand-800/70 bg-brand-50/60 dark:bg-brand-950/20 p-3.5 space-y-2">
          <div className="flex items-center justify-between gap-2">
            <span className="text-xs font-bold text-brand-700 dark:text-brand-300">
              {selectionMode === 'wf2_anchor'
                ? 'Manual Anchor Queue (1 Image Selected for Zero123++)'
                : `Manual Multi-View Queue (${manualSelection.length}/4 Views Selected for Pixal3D-MV)`}
            </span>
          </div>
          <div className="grid grid-cols-1 sm:grid-cols-2 md:grid-cols-4 gap-2">
            {manualSelection.map((sel, idx) => (
              <div
                key={getCandKey(sel) || idx}
                className="flex items-center gap-2 rounded-xl border border-brand-200 dark:border-brand-800/60 bg-white dark:bg-[#131E3D] p-2"
              >
                <div className="w-10 h-10 rounded-lg bg-[#F8FAFC] dark:bg-[#0B1120] overflow-hidden flex items-center justify-center flex-shrink-0">
                  {getPreviewUrl(sel, false) ? (
                    <img src={getPreviewUrl(sel, false)} alt={sel.title || `Pick ${idx + 1}`} className="w-full h-full object-contain" />
                  ) : (
                    <ImageIcon className="w-4 h-4 text-slate-400" />
                  )}
                </div>
                <div className="min-w-0 flex-1 space-y-1">
                  <p className="text-[10px] font-bold text-[#1C2434] dark:text-white truncate">
                    #{idx + 1} • {sel.title || sel.source_domain || 'Selected'}
                  </p>
                  {selectionMode === 'wf4_multiview' && onViewpointChange ? (
                    <select
                      value={normalizeSelectViewpoint(sel)}
                      onChange={(e) => onViewpointChange(getCandKey(sel), e.target.value)}
                      className="w-full text-[10px] font-mono rounded border border-slate-200 dark:border-slate-700 bg-[#F8FAFC] dark:bg-[#0B1120] px-1 py-0.5 text-[#1C2434] dark:text-white"
                    >
                      {VIEWPOINT_CHOICES.map((vp) => (
                        <option key={vp} value={vp}>{vp}</option>
                      ))}
                    </select>
                  ) : (
                    <p className="text-[10px] text-[#64748B] truncate">
                      {sel.verified_viewpoint || sel.view || sel.status || 'Anchor'}
                    </p>
                  )}
                </div>
              </div>
            ))}
          </div>
        </div>
      )}

      {/* Mutually Exclusive Bucket Tabs */}
      <div className="flex flex-wrap items-center gap-2 border-b border-[#E2E8F0] dark:border-[#1E2C52] pb-2.5">
        {tabItems.map((tab) => (
          <button
            key={tab.key}
            type="button"
            onClick={() => setActiveTab(tab.key)}
            className={`px-3 py-1.5 rounded-xl text-xs font-semibold transition-all cursor-pointer ${
              activeTab === tab.key
                ? 'bg-brand-500 text-white shadow-xs'
                : 'bg-[#F1F5F9] dark:bg-[#172449] text-[#475569] dark:text-[#CBD5E1] hover:bg-slate-200 dark:hover:bg-[#1E2C52]'
            }`}
          >
            {tab.label}
          </button>
        ))}
      </div>

      {/* Tab Content */}
      {activeTab === 'queries' ? (
        <div className="space-y-4">
          <div className="space-y-2">
            <h4 className="text-xs font-bold text-[#1C2434] dark:text-white flex items-center gap-1.5">
              <Search className="w-3.5 h-3.5 text-brand-500" />
              <span>Executed Search Queries ({queryLog.length})</span>
            </h4>
            {queryLog.length === 0 ? (
              <p className="text-xs text-[#64748B] dark:text-[#94A3B8]">No queries recorded yet.</p>
            ) : (
              <div className="space-y-1.5 max-h-60 overflow-y-auto pr-1">
                {queryLog.map((q, idx) => (
                  <div
                    key={idx}
                    className="rounded-xl border border-[#E2E8F0] dark:border-[#1E2C52] bg-[#F8FAFC] dark:bg-[#0B1120] px-3 py-2 text-[11px] flex flex-wrap items-center justify-between gap-2"
                  >
                    <span className="font-mono text-[#1C2434] dark:text-white break-all">{q.query || q.original_query}</span>
                    <span className="text-[10px] font-mono text-[#64748B] dark:text-[#94A3B8]">
                      Found: {q.raw_results_found ?? 0} • {q.duration_ms != null ? `${q.duration_ms}ms` : q.status}
                    </span>
                  </div>
                ))}
              </div>
            )}
          </div>

          <div className="space-y-2">
            <h4 className="text-xs font-bold text-[#1C2434] dark:text-white flex items-center gap-1.5">
              <Globe className="w-3.5 h-3.5 text-brand-500" />
              <span>Discovered Sources ({sources.length})</span>
            </h4>
            <div className="grid grid-cols-1 md:grid-cols-2 gap-2">
              {sources.map((src, idx) => (
                <div
                  key={idx}
                  className="rounded-xl border border-[#E2E8F0] dark:border-[#1E2C52] bg-[#F8FAFC] dark:bg-[#0B1120] px-3 py-2 text-[11px] flex items-center justify-between gap-2"
                >
                  <a
                    href={src.url}
                    target="_blank"
                    rel="noreferrer"
                    className="text-brand-600 dark:text-brand-400 hover:underline truncate font-medium"
                  >
                    {src.url}
                  </a>
                  <span className="text-[10px] font-mono text-[#64748B] dark:text-[#94A3B8] flex-shrink-0">
                    {src.source_type} ({src.media_count ?? 0})
                  </span>
                </div>
              ))}
            </div>
          </div>
        </div>
      ) : currentTab.items.length === 0 ? (
        <div className="py-10 text-center rounded-2xl border border-dashed border-[#CBD5E1] dark:border-[#1E2C52] text-xs text-[#64748B] dark:text-[#94A3B8]">
          No {currentTab.key} candidates recorded for this research session yet.
        </div>
      ) : (
        <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-3 gap-3.5">
          {currentTab.items.map((cand, idx) => {
            const pIdx = getPassedIndex(cand);
            const mIdx = getManualIndex(cand);
            return (
              <ReadOnlyCandidateCard
                key={cand.id || cand.url || `${currentTab.key}-${idx}`}
                candidate={cand}
                bucket={currentTab.bucket}
                isPassedToModel={pIdx >= 0}
                passedIndex={pIdx}
                selectionMode={selectionMode}
                isManualSelected={mIdx >= 0}
                manualIndex={mIdx}
                onToggleSelect={onToggleSelect}
                onInspect={(c, st, passed) => setInspected({ candidate: c, status: st, isPassedToModel: passed })}
              />
            );
          })}
        </div>
      )}

      {/* Full-size Candidate Metadata & Image Inspector */}
      {inspected && (
        <div
          className="fixed inset-0 z-[70] bg-black/75 backdrop-blur-xs flex items-center justify-center p-4"
          onClick={() => setInspected(null)}
        >
          <div
            className="bg-white dark:bg-[#131E3D] border border-[#E2E8F0] dark:border-[#1E2C52] rounded-2xl max-w-3xl w-full max-h-[90vh] overflow-y-auto p-5 space-y-4 shadow-2xl"
            onClick={(e) => e.stopPropagation()}
          >
            <div className="flex items-start justify-between gap-3">
              <div>
                <h4 className="text-sm font-bold text-[#1C2434] dark:text-white">
                  {inspected.candidate.title || 'Candidate Inspection'}
                </h4>
                <p className="text-[11px] text-[#64748B] dark:text-[#94A3B8]">
                  Status: {inspected.status} • View: {inspected.candidate.verified_viewpoint || inspected.candidate.view || 'UNKNOWN'}
                </p>
              </div>
              <button
                type="button"
                onClick={() => setInspected(null)}
                className="p-1.5 rounded-lg bg-[#F1F5F9] dark:bg-[#172449] text-[#475569] dark:text-[#CBD5E1] hover:bg-rose-500 hover:text-white cursor-pointer"
              >
                <X className="w-4 h-4" />
              </button>
            </div>

            <div className="rounded-xl bg-[#F8FAFC] dark:bg-[#0B1120] border border-[#E2E8F0] dark:border-[#1E2C52] flex items-center justify-center max-h-[45vh] p-3">
              <img
                src={getPreviewUrl(inspected.candidate, false)}
                alt={inspected.candidate.title || 'Full view'}
                className="max-h-[42vh] w-auto object-contain"
              />
            </div>

            <div className="grid grid-cols-1 sm:grid-cols-2 gap-3 text-xs">
              <div className="rounded-xl border border-[#E2E8F0] dark:border-[#1E2C52] p-3 space-y-1">
                <p className="font-bold text-[#1C2434] dark:text-white">Verification &amp; Reasoning</p>
                <p className="text-[#475569] dark:text-[#94A3B8]">
                  {inspected.candidate.rejection_reason ||
                    inspected.candidate.uncertainty_reason ||
                    inspected.candidate.suppression_reason ||
                    inspected.candidate.explanation ||
                    'No reasoning notes'}
                </p>
              </div>
              <div className="rounded-xl border border-[#E2E8F0] dark:border-[#1E2C52] p-3 space-y-1 font-mono text-[11px]">
                <p className="font-sans font-bold text-[#1C2434] dark:text-white">Telemetry &amp; Provenance</p>
                <div>DINOv2 sim: {inspected.candidate.visual_sim_to_seed ?? inspected.candidate.dino_similarity ?? 'N/A'}</div>
                <div>VLM match: {inspected.candidate.product_match || 'N/A'}</div>
                <div>Query: {inspected.candidate.query || 'N/A'}</div>
                <div>Passed to Model: {inspected.isPassedToModel ? 'YES' : 'NO'}</div>
              </div>
            </div>
          </div>
        </div>
      )}
    </div>
  );
}
