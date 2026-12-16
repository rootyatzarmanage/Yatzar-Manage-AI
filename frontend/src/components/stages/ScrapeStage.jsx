import React, { useState, useEffect, useMemo, useRef } from 'react';
import { useProducts } from '../../context/productContextCore';
import {
  VIEWPOINT_OPTIONS,
  getWorkflowSelectionSpec,
  isCandidateTechnicallyUsable,
  getReconstructionEligibility,
  deriveAiRecommendation,
  createEmptyUserSelection,
  resolveSelectedReferences,
  hasDownstreamOutputs
} from '../../utils/selectionState';
import { validateMultiViewSet } from '../../utils/workflowPayloads';
import ExecutionTimerBadge from '../common/ExecutionTimerBadge';
import {
  Search,
  CheckCircle2,
  XCircle,
  Sparkles,
  ArrowLeft,
  ArrowRight,
  ArrowUp,
  ArrowDown,
  ShieldCheck,
  ShieldAlert,
  Clock,
  Check,
  Image as ImageIcon,
  ExternalLink,
  Loader2,
  AlertTriangle,
  RotateCcw,
  Ban,
  Lock,
  ChevronDown,
  ChevronUp,
  ZoomIn,
  X,
  HelpCircle,
  Copy,
  Activity,
  Database,
  UploadCloud,
  SlidersHorizontal
} from 'lucide-react';

const STATUS_BADGE_STYLES = {
  VERIFIED: 'bg-emerald-600 text-white border-emerald-700',
  UNCERTAIN: 'bg-amber-500 text-white border-amber-600',
  REJECTED: 'bg-rose-600 text-white border-rose-700',
  DUPLICATE: 'bg-slate-600 text-white border-slate-700'
};

function formatDimensions(dims) {
  if (!dims) return null;
  if (Array.isArray(dims) && dims.length === 2 && dims[0] > 0 && dims[1] > 0) {
    return `${dims[0]}×${dims[1]} px`;
  }
  if (typeof dims === 'object' && dims.width > 0 && dims.height > 0) {
    return `${dims.width}×${dims.height} px`;
  }
  return null;
}

function CandidateCard({
  candidate,
  index,
  mode, // 'VERIFIED' | 'UNCERTAIN' | 'REJECTED' | 'DUPLICATE'
  isSelected,
  selectionOrderIndex = -1,
  isMultiSelectMode = false,
  isPrimaryAiRec = false,
  isAiRecommended = false,
  effectiveViewpoint = null,
  isManualOverrideEntry = false,
  onSelect,
  onInspect,
  onRequestOverride
}) {
  const [imgError, setImgError] = useState(false);

  const previewUrl =
    (!imgError && candidate.url) ||
    candidate.thumbnail_url ||
    candidate.original_image_url ||
    '';
  const sourcePageUrl = candidate.source_page_url || candidate.original_image_url || candidate.url || '';
  const domainLabel = candidate.source_domain || 'Unknown source domain';
  const rawSim =
    candidate.visual_sim_to_seed !== undefined && candidate.visual_sim_to_seed !== null
      ? candidate.visual_sim_to_seed
      : candidate.dino_similarity;
  const hasSimScore = rawSim !== undefined && rawSim !== null && !Number.isNaN(Number(rawSim));
  const simFormatted = hasSimScore ? Number(rawSim).toFixed(3) : null;
  const dimsText = formatDimensions(candidate.image_dimensions);

  const statusKey = mode || candidate.validation_status || candidate.status || 'VERIFIED';
  const badgeClass = STATUS_BADGE_STYLES[statusKey] || STATUS_BADGE_STYLES.DUPLICATE;
  const techCheck = isCandidateTechnicallyUsable(candidate);
  const recElig = getReconstructionEligibility(candidate);
  const viewLabel = effectiveViewpoint || candidate.verified_viewpoint || candidate.view || candidate.angle;

  const reasonText =
    statusKey === 'REJECTED'
      ? (candidate.rejection_reason || candidate.explanation || 'Rejected during verification')
      : statusKey === 'UNCERTAIN'
      ? (candidate.uncertainty_reason || candidate.rejection_reason || candidate.explanation || 'Identity unconfirmed — manual review required')
      : statusKey === 'DUPLICATE'
      ? `${candidate.duplicate_type || 'Duplicate'}${candidate.duplicate_of ? ` of ${candidate.duplicate_of}` : ''}${candidate.duplicate_similarity != null ? ` (cos=${Number(candidate.duplicate_similarity).toFixed(3)})` : ''}`
      : (candidate.recommendation_reason || candidate.selection_reason || candidate.explanation || 'Verified product match');

  const handleCardClick = () => {
    if (statusKey === 'VERIFIED' && onSelect) {
      onSelect(candidate);
    } else if (onInspect) {
      onInspect(candidate, statusKey);
    }
  };

  return (
    <div
      onClick={handleCardClick}
      data-testid={`candidate-card-${statusKey.toLowerCase()}`}
      className={`rounded-2xl border-2 p-3 flex flex-col justify-between transition-all cursor-pointer group ${
        isSelected && statusKey === 'VERIFIED'
          ? 'border-emerald-500 bg-emerald-50/20 dark:bg-emerald-950/20 ring-2 ring-emerald-500/30 shadow-md'
          : statusKey === 'REJECTED'
          ? 'border-rose-200 dark:border-rose-900/50 bg-rose-50/10 dark:bg-rose-950/10 hover:border-rose-400'
          : statusKey === 'UNCERTAIN'
          ? 'border-amber-200 dark:border-amber-900/50 bg-amber-50/10 dark:bg-amber-950/10 hover:border-amber-400'
          : statusKey === 'DUPLICATE'
          ? 'border-slate-200 dark:border-slate-800 bg-slate-50/40 dark:bg-slate-900/40 hover:border-slate-400'
          : 'border-[#E2E8F0] dark:border-[#1E2C52] bg-white dark:bg-[#0F1832]/60 hover:border-brand-400'
      }`}
    >
      <div>
        {/* Preview Frame */}
        <div className="relative h-48 w-full rounded-xl overflow-hidden bg-[#F8FAFC] dark:bg-[#0B1120] mb-2.5 flex items-center justify-center border border-[#E2E8F0]/70 dark:border-[#1E2C52]">
          {previewUrl ? (
            <img
              src={previewUrl}
              alt={candidate.title || 'Candidate Image'}
              onError={() => setImgError(true)}
              className="max-w-full max-h-full w-auto h-auto object-contain p-1.5 group-hover:scale-105 transition-transform duration-200"
            />
          ) : (
            <div className="flex flex-col items-center justify-center text-[#94A3B8] text-[11px] p-4 text-center">
              <ImageIcon className="w-6 h-6 mb-1" />
              <span>Preview unavailable</span>
            </div>
          )}

          {/* Top-Left Validation & AI Recommendation Badges */}
          <div className="absolute top-2 left-2 flex flex-wrap items-center gap-1 max-w-[72%]">
            <span className={`px-2 py-0.5 rounded-md text-[10px] font-bold border shadow-xs flex items-center gap-1 ${badgeClass}`}>
              {statusKey === 'VERIFIED' && <CheckCircle2 className="w-2.5 h-2.5" />}
              {statusKey === 'UNCERTAIN' && <HelpCircle className="w-2.5 h-2.5" />}
              {statusKey === 'REJECTED' && <XCircle className="w-2.5 h-2.5" />}
              {statusKey === 'DUPLICATE' && <Copy className="w-2.5 h-2.5" />}
              <span>{statusKey}</span>
            </span>
            {candidate.is_custom_upload && (
              <span className="px-2 py-0.5 rounded-md text-[10px] font-bold bg-sky-600 text-white shadow-xs">
                UPLOAD
              </span>
            )}
            {(isPrimaryAiRec || (isMultiSelectMode && isAiRecommended)) && statusKey === 'VERIFIED' && (
              <span className="px-2 py-0.5 rounded-md text-[10px] font-bold bg-indigo-600 text-white shadow-xs flex items-center gap-1">
                <Sparkles className="w-2.5 h-2.5" />
                <span>{isPrimaryAiRec ? 'AI Primary' : 'AI Rec'}</span>
              </span>
            )}
            {isManualOverrideEntry && statusKey !== 'VERIFIED' && (
              <span className="px-2 py-0.5 rounded-md text-[10px] font-bold bg-purple-600 text-white shadow-xs">
                OVERRIDDEN
              </span>
            )}
            {statusKey === 'VERIFIED' && !recElig.eligible && (
              <span
                data-testid="research-only-ineligible-badge"
                title={recElig.reason || 'Unsuitable for 3D reconstruction'}
                className="px-2 py-0.5 rounded-md text-[10px] font-bold bg-amber-600 text-white shadow-xs"
              >
                RESEARCH ONLY • NO 3D
              </span>
            )}
          </div>

          {/* Top-Right Selected Rank & Zoom Inspect */}
          <div className="absolute top-2 right-2 flex items-center gap-1">
            {isSelected && (
              <span className="px-2 py-0.5 rounded-md text-[10px] font-bold bg-emerald-600 text-white shadow-xs flex items-center gap-1">
                <Check className="w-3 h-3" />
                <span>
                  {selectionOrderIndex > 0
                    ? `#${selectionOrderIndex + 1} IN SET`
                    : selectionOrderIndex === 0 && isMultiSelectMode
                    ? '#1 PRIMARY'
                    : 'SELECTED'}
                </span>
              </span>
            )}
            <button
              type="button"
              data-testid="inspect-candidate-btn"
              title="Inspect full-size image & metadata"
              onClick={(e) => {
                e.stopPropagation();
                if (onInspect) onInspect(candidate, statusKey);
              }}
              className="p-1.5 rounded-lg bg-black/65 hover:bg-black/85 text-white transition-colors cursor-pointer"
            >
              <ZoomIn className="w-3.5 h-3.5" />
            </button>
          </div>

          {/* Bottom Tags: Viewpoint & Type */}
          <div className="absolute bottom-2 left-2 right-2 flex items-center justify-between gap-1 pointer-events-none">
            {viewLabel && (
              <span className="px-2 py-0.5 rounded-md text-[10px] font-semibold bg-black/75 text-white backdrop-blur-xs truncate">
                View: {viewLabel}{effectiveViewpoint && effectiveViewpoint !== (candidate.verified_viewpoint || candidate.view) ? ' (Edited)' : ''}
              </span>
            )}
            {candidate.candidate_type && statusKey !== 'VERIFIED' && (
              <span className="px-1.5 py-0.5 rounded-md text-[9px] font-mono font-bold bg-slate-900/80 text-slate-200 truncate">
                {candidate.candidate_type}
              </span>
            )}
          </div>
        </div>

        {/* Title & Source Metadata */}
        <p className="text-xs font-semibold text-[#1C2434] dark:text-white line-clamp-2 min-h-[2rem]" title={candidate.title}>
          {candidate.title || 'Candidate Image'}
        </p>

        <div className="mt-1.5 flex items-center justify-between gap-2 text-[11px] text-[#64748B] dark:text-[#8D9CB8]">
          <span className="truncate font-medium text-[#334155] dark:text-[#CBD5E1]" title={domainLabel}>
            {domainLabel}
          </span>
          {sourcePageUrl && (
            <a
              href={sourcePageUrl}
              target="_blank"
              rel="noreferrer"
              onClick={(e) => e.stopPropagation()}
              className="inline-flex items-center gap-1 text-[10px] font-semibold text-brand-600 dark:text-brand-400 hover:underline flex-shrink-0"
              title={sourcePageUrl}
            >
              <span>Source</span>
              <ExternalLink className="w-2.5 h-2.5" />
            </a>
          )}
        </div>

        {/* Actual Scores & Dimensions (Never Fabricated) */}
        <div className="mt-2 flex flex-wrap items-center gap-1.5 text-[10px]">
          {simFormatted !== null && (
            <span
              className="px-2 py-0.5 rounded-md bg-sky-50 dark:bg-sky-950/40 text-sky-700 dark:text-sky-300 border border-sky-200 dark:border-sky-800/60 font-mono"
              title="DINOv2 cosine similarity to seed image (visual similarity only, not calibrated identity probability)"
            >
              DINO sim: {simFormatted}
            </span>
          )}
          {candidate.product_match && (
            <span className="px-2 py-0.5 rounded-md bg-slate-100 dark:bg-slate-800 text-slate-700 dark:text-slate-300 border border-slate-200 dark:border-slate-700 font-mono">
              {candidate.product_match}
            </span>
          )}
          {dimsText && (
            <span className="px-1.5 py-0.5 rounded-md bg-slate-100 dark:bg-slate-800 text-slate-600 dark:text-slate-400 font-mono">
              {dimsText}
            </span>
          )}
          {candidate.is_fallback && (
            <span className="px-1.5 py-0.5 rounded-md bg-amber-100 dark:bg-amber-900/40 text-amber-800 dark:text-amber-300 font-semibold">
              Fallback
            </span>
          )}
        </div>

        {/* Reason Line */}
        <p className="mt-2 text-[11px] leading-snug text-[#475569] dark:text-[#94A3B8] line-clamp-2" title={reasonText}>
          {reasonText}
        </p>
        {statusKey === 'VERIFIED' && !recElig.eligible && recElig.reason && (
          <p className="mt-1 text-[10px] leading-snug font-medium text-amber-700 dark:text-amber-300 line-clamp-2" title={recElig.reason}>
            3D Blocked: {recElig.reason}
          </p>
        )}
      </div>

      {/* Footer Action */}
      <div className="pt-2.5 mt-2.5 border-t border-[#E2E8F0] dark:border-[#1E2C52] flex items-center justify-between gap-2">
        <span className="text-[10px] font-mono text-[#64748B] dark:text-[#8D9CB8]">
          #{index + 1}
        </span>

        {statusKey === 'VERIFIED' ? (
          <button
            type="button"
            onClick={(e) => {
              e.stopPropagation();
              if (onSelect) onSelect(candidate);
            }}
            className={`text-[10px] font-bold px-3 py-1 rounded-lg transition-all cursor-pointer flex items-center gap-1 ${
              isSelected
                ? 'bg-emerald-600 hover:bg-rose-600 text-white shadow-xs'
                : 'bg-[#F1F5F9] dark:bg-[#172449] text-[#475569] dark:text-[#CBD5E1] hover:bg-emerald-600 hover:text-white'
            }`}
            title={isSelected ? 'Click to deselect this reference' : isMultiSelectMode ? 'Add to ordered multi-view set' : 'Select as primary reference'}
          >
            {isSelected ? (
              <>
                <Check className="w-3 h-3" />
                <span>{isMultiSelectMode ? `Selected (#${selectionOrderIndex + 1}) • Remove` : 'Selected • Deselect'}</span>
              </>
            ) : (
              <span>{isMultiSelectMode ? '+ Add to Set' : 'Select Reference'}</span>
            )}
          </button>
        ) : (statusKey === 'UNCERTAIN' || statusKey === 'REJECTED') ? (
          <div className="flex items-center gap-1.5">
            <button
              type="button"
              onClick={(e) => {
                e.stopPropagation();
                if (onInspect) onInspect(candidate, statusKey);
              }}
              className="text-[10px] font-semibold px-2 py-1 rounded-lg bg-[#F1F5F9] dark:bg-[#172449] text-[#475569] dark:text-[#CBD5E1] hover:bg-slate-200 dark:hover:bg-slate-700 transition-colors cursor-pointer flex items-center gap-1"
            >
              <ZoomIn className="w-3 h-3" />
              <span>Inspect</span>
            </button>
            {techCheck.usable ? (
              <button
                type="button"
                data-testid="override-candidate-btn"
                onClick={(e) => {
                  e.stopPropagation();
                  if (onRequestOverride) onRequestOverride(candidate, statusKey);
                }}
                className={`text-[10px] font-bold px-2.5 py-1 rounded-lg transition-colors cursor-pointer flex items-center gap-1 ${
                  isSelected
                    ? 'bg-purple-600 text-white'
                    : 'bg-amber-100 dark:bg-amber-950/60 text-amber-800 dark:text-amber-300 border border-amber-300 dark:border-amber-700 hover:bg-amber-200'
                }`}
                title="Requires acknowledging validation warning before using"
              >
                <AlertTriangle className="w-3 h-3" />
                <span>{isSelected ? 'Selected Override' : 'Override & Use'}</span>
              </button>
            ) : (
              <span
                data-testid="unusable-candidate-badge"
                title={techCheck.reason || 'Fails technical image validation'}
                className="text-[10px] font-semibold px-2 py-1 rounded-lg bg-slate-100 dark:bg-slate-800 text-slate-500 border border-slate-200 dark:border-slate-700 cursor-not-allowed"
              >
                Unusable
              </span>
            )}
          </div>
        ) : (
          <button
            type="button"
            onClick={(e) => {
              e.stopPropagation();
              if (onInspect) onInspect(candidate, statusKey);
            }}
            className="text-[10px] font-semibold px-2.5 py-1 rounded-lg bg-[#F1F5F9] dark:bg-[#172449] text-[#475569] dark:text-[#CBD5E1] hover:bg-slate-200 dark:hover:bg-slate-700 transition-colors cursor-pointer flex items-center gap-1"
          >
            <ZoomIn className="w-3 h-3" />
            <span>Inspect Details</span>
          </button>
        )}
      </div>
    </div>
  );
}

function ImageInspectModal({
  inspection,
  effectiveViewpoint,
  onChangeViewpoint,
  onRequestOverride,
  onClose
}) {
  useEffect(() => {
    if (!inspection) return undefined;
    const onKeyDown = (e) => {
      if (e.key === 'Escape') onClose();
    };
    window.addEventListener('keydown', onKeyDown);
    return () => window.removeEventListener('keydown', onKeyDown);
  }, [inspection, onClose]);

  if (!inspection) return null;
  const { candidate, mode } = inspection;
  const previewUrl = candidate.url || candidate.thumbnail_url || candidate.original_image_url || '';
  const dimsText = formatDimensions(candidate.image_dimensions);
  const rawSim =
    candidate.visual_sim_to_seed !== undefined && candidate.visual_sim_to_seed !== null
      ? candidate.visual_sim_to_seed
      : candidate.dino_similarity;
  const currentVp = effectiveViewpoint || candidate.verified_viewpoint || candidate.view || 'UNKNOWN';
  const techCheck = isCandidateTechnicallyUsable(candidate);

  return (
    <div
      className="fixed inset-0 z-50 flex items-center justify-center bg-black/75 backdrop-blur-xs p-4"
      onClick={onClose}
      data-testid="image-inspect-modal"
    >
      <div
        className="bg-white dark:bg-[#131E3D] border border-[#E2E8F0] dark:border-[#1E2C52] rounded-2xl max-w-4xl w-full max-h-[90vh] overflow-hidden shadow-2xl flex flex-col md:flex-row"
        onClick={(e) => e.stopPropagation()}
      >
        {/* Left: Full-Size Preview */}
        <div className="md:w-3/5 bg-[#0B1120] flex items-center justify-center p-4 min-h-[260px] max-h-[60vh] md:max-h-[90vh]">
          {previewUrl ? (
            <img
              src={previewUrl}
              alt={candidate.title || 'Full Size Reference Preview'}
              className="max-w-full max-h-[78vh] object-contain rounded-lg"
            />
          ) : (
            <div className="text-slate-400 text-xs flex flex-col items-center">
              <ImageIcon className="w-10 h-10 mb-2" />
              <span>Full-size image not available</span>
            </div>
          )}
        </div>

        {/* Right: Forensic Candidate Details */}
        <div className="md:w-2/5 p-5 overflow-y-auto space-y-3 text-xs">
          <div className="flex items-start justify-between gap-2 pb-3 border-b border-[#E2E8F0] dark:border-[#1E2C52]">
            <div className="space-y-1">
              <span className={`inline-flex items-center gap-1 px-2 py-0.5 rounded-md text-[10px] font-bold border ${STATUS_BADGE_STYLES[mode] || STATUS_BADGE_STYLES.DUPLICATE}`}>
                <span>{mode}</span>
              </span>
              <h3 className="text-sm font-bold text-[#1C2434] dark:text-white leading-snug">
                {candidate.title || 'Candidate Asset'}
              </h3>
            </div>
            <button
              type="button"
              onClick={onClose}
              className="p-1.5 rounded-lg bg-slate-100 dark:bg-slate-800 text-[#64748B] hover:text-[#1C2434] dark:hover:text-white cursor-pointer"
              aria-label="Close inspection modal"
            >
              <X className="w-4 h-4" />
            </button>
          </div>

          <div className="space-y-2 text-[11px]">
            <div>
              <span className="text-[#64748B] dark:text-[#8D9CB8] block">Source Domain</span>
              <span className="font-semibold text-[#1C2434] dark:text-white">{candidate.source_domain || 'Not reported'}</span>
            </div>

            {candidate.source_page_url && (
              <div>
                <span className="text-[#64748B] dark:text-[#8D9CB8] block">Original Source Webpage</span>
                <a
                  href={candidate.source_page_url}
                  target="_blank"
                  rel="noreferrer"
                  className="text-brand-600 dark:text-brand-400 hover:underline break-all inline-flex items-center gap-1"
                >
                  <span>{candidate.source_page_url}</span>
                  <ExternalLink className="w-3 h-3 flex-shrink-0" />
                </a>
              </div>
            )}

            {candidate.original_image_url && (
              <div>
                <span className="text-[#64748B] dark:text-[#8D9CB8] block">Original Image URL</span>
                <a
                  href={candidate.original_image_url}
                  target="_blank"
                  rel="noreferrer"
                  className="text-brand-600 dark:text-brand-400 hover:underline break-all inline-flex items-center gap-1"
                >
                  <span>{candidate.original_image_url}</span>
                  <ExternalLink className="w-3 h-3 flex-shrink-0" />
                </a>
              </div>
            )}

            <div className="grid grid-cols-2 gap-2 pt-1">
              <div className="p-2 rounded-lg bg-[#F8FAFC] dark:bg-[#0F1832] border border-[#E2E8F0] dark:border-[#1E2C52]">
                <span className="text-[10px] text-[#64748B] dark:text-[#8D9CB8] block mb-0.5">
                  Viewpoint (Editable)
                </span>
                {onChangeViewpoint ? (
                  <select
                    data-testid="modal-viewpoint-select"
                    value={VIEWPOINT_OPTIONS.includes(currentVp) ? currentVp : 'UNKNOWN'}
                    onChange={(e) => onChangeViewpoint(candidate.id, e.target.value)}
                    className="w-full text-[11px] font-semibold bg-white dark:bg-[#131E3D] text-[#1C2434] dark:text-white border border-[#CBD5E1] dark:border-[#1E2C52] rounded px-1.5 py-0.5"
                  >
                    {VIEWPOINT_OPTIONS.map((vp) => (
                      <option key={vp} value={vp}>
                        {vp}
                      </option>
                    ))}
                  </select>
                ) : (
                  <span className="font-semibold text-[#1C2434] dark:text-white">
                    {currentVp}
                  </span>
                )}
              </div>
              <div className="p-2 rounded-lg bg-[#F8FAFC] dark:bg-[#0F1832] border border-[#E2E8F0] dark:border-[#1E2C52]">
                <span className="text-[10px] text-[#64748B] dark:text-[#8D9CB8] block">DINOv2 Cosine Sim</span>
                <span className="font-mono font-semibold text-[#1C2434] dark:text-white">
                  {rawSim !== null && rawSim !== undefined ? Number(rawSim).toFixed(3) : 'Not computed (no seed)'}
                </span>
              </div>
              <div className="p-2 rounded-lg bg-[#F8FAFC] dark:bg-[#0F1832] border border-[#E2E8F0] dark:border-[#1E2C52]">
                <span className="text-[10px] text-[#64748B] dark:text-[#8D9CB8] block">Classification Type</span>
                <span className="font-mono font-semibold text-[#1C2434] dark:text-white">
                  {candidate.candidate_type || candidate.product_match || 'UNKNOWN'}
                </span>
              </div>
              <div className="p-2 rounded-lg bg-[#F8FAFC] dark:bg-[#0F1832] border border-[#E2E8F0] dark:border-[#1E2C52]">
                <span className="text-[10px] text-[#64748B] dark:text-[#8D9CB8] block">Dimensions</span>
                <span className="font-mono font-semibold text-[#1C2434] dark:text-white">
                  {dimsText || 'Unreported'}
                </span>
              </div>
              <div className="p-2 rounded-lg bg-[#F8FAFC] dark:bg-[#0F1832] border border-[#E2E8F0] dark:border-[#1E2C52]">
                <span className="text-[10px] text-[#64748B] dark:text-[#8D9CB8] block">3D Eligibility (Q1)</span>
                <span className={`font-semibold ${getReconstructionEligibility(candidate).eligible ? 'text-emerald-600 dark:text-emerald-400' : 'text-amber-600 dark:text-amber-400'}`}>
                  {getReconstructionEligibility(candidate).eligible ? 'Eligible for 3D' : 'Research Only (Ineligible for 3D)'}
                </span>
              </div>
              <div className="p-2 rounded-lg bg-[#F8FAFC] dark:bg-[#0F1832] border border-[#E2E8F0] dark:border-[#1E2C52]">
                <span className="text-[10px] text-[#64748B] dark:text-[#8D9CB8] block">Pose Provenance (Q2)</span>
                <span className="font-mono font-semibold text-[#1C2434] dark:text-white">
                  {candidate.canonical_slot || 'UNMAPPED'} • {candidate.pose_source || 'unverified'} ({candidate.pose_certainty || 'NONE'}) • {candidate.is_generated ? 'AI-GENERATED' : 'REAL PHOTO'}
                </span>
              </div>
            </div>

            {candidate.query && (
              <div>
                <span className="text-[#64748B] dark:text-[#8D9CB8] block">Discovery Search Query</span>
                <span className="font-mono text-[#1C2434] dark:text-white bg-[#F8FAFC] dark:bg-[#0F1832] px-2 py-1 rounded block mt-0.5">
                  {candidate.query}
                </span>
              </div>
            )}

            {(candidate.rejection_reason || candidate.uncertainty_reason || candidate.suppression_reason || candidate.explanation) && (
              <div className="p-2.5 rounded-xl bg-[#F8FAFC] dark:bg-[#0F1832] border border-[#E2E8F0] dark:border-[#1E2C52]">
                <span className="text-[10px] uppercase font-bold text-[#64748B] dark:text-[#8D9CB8] block mb-1">
                  Classification Rationale
                </span>
                <p className="text-[#1C2434] dark:text-slate-200 leading-relaxed">
                  {candidate.rejection_reason || candidate.uncertainty_reason || candidate.suppression_reason || candidate.explanation}
                </p>
                {candidate.explanation && (candidate.rejection_reason || candidate.uncertainty_reason) && (
                  <p className="text-[#64748B] dark:text-[#8D9CB8] mt-1">
                    {candidate.explanation}
                  </p>
                )}
              </div>
            )}

            {candidate.duplicate_of && (
              <div className="p-2.5 rounded-xl bg-slate-100 dark:bg-slate-800/70 border border-slate-300 dark:border-slate-700">
                <span className="text-[10px] uppercase font-bold text-slate-600 dark:text-slate-300 block">
                  Duplicate Relationship
                </span>
                <p className="text-slate-700 dark:text-slate-200 font-mono mt-0.5">
                  {candidate.duplicate_type || 'duplicate'} → canonical candidate {candidate.duplicate_of}
                  {candidate.duplicate_similarity != null ? ` (cos=${Number(candidate.duplicate_similarity).toFixed(3)})` : ''}
                </p>
              </div>
            )}

            {(mode === 'UNCERTAIN' || mode === 'REJECTED') && onRequestOverride && (
              <div className="pt-2 border-t border-[#E2E8F0] dark:border-[#1E2C52] flex items-center justify-between gap-2">
                {techCheck.usable ? (
                  <button
                    type="button"
                    onClick={() => {
                      onClose();
                      onRequestOverride(candidate, mode);
                    }}
                    className="w-full py-2 px-3 rounded-xl text-xs font-bold bg-amber-500 hover:bg-amber-600 text-white cursor-pointer flex items-center justify-center gap-1.5"
                  >
                    <AlertTriangle className="w-3.5 h-3.5" />
                    <span>Manual Override (Requires Warning Confirmation)</span>
                  </button>
                ) : (
                  <p className="text-[11px] text-rose-600 dark:text-rose-400 font-medium">
                    Blocked from override: {techCheck.reason}
                  </p>
                )}
              </div>
            )}
          </div>
        </div>
      </div>
    </div>
  );
}

function OverrideWarningModal({ pendingOverride, onConfirm, onCancel }) {
  const [reasonNote, setReasonNote] = useState('');
  const [acknowledged, setAcknowledged] = useState(false);

  useEffect(() => {
    setReasonNote('');
    setAcknowledged(false);
  }, [pendingOverride?.candidate?.id]);

  if (!pendingOverride) return null;
  const { candidate, origStatus } = pendingOverride;
  const validationReason =
    candidate.rejection_reason ||
    candidate.uncertainty_reason ||
    candidate.explanation ||
    'Flagged during automated candidate validation.';

  return (
    <div
      className="fixed inset-0 z-50 flex items-center justify-center bg-black/75 backdrop-blur-xs p-4"
      onClick={onCancel}
      data-testid="override-confirm-modal"
    >
      <div
        className="bg-white dark:bg-[#131E3D] border-2 border-amber-400 dark:border-amber-600 rounded-2xl max-w-lg w-full p-5 shadow-2xl space-y-4 text-xs"
        onClick={(e) => e.stopPropagation()}
      >
        <div className="flex items-start justify-between gap-3">
          <div className="flex items-center gap-2.5">
            <div className="w-9 h-9 rounded-xl bg-amber-100 dark:bg-amber-950/60 text-amber-600 flex items-center justify-center flex-shrink-0">
              <AlertTriangle className="w-5 h-5" />
            </div>
            <div>
              <h3 className="text-sm font-bold text-[#1C2434] dark:text-white">
                Confirm Manual Override ({origStatus} Candidate)
              </h3>
              <p className="text-[11px] text-[#64748B] dark:text-[#8D9CB8]">
                Original validation status ({origStatus}) will remain preserved in audit logs.
              </p>
            </div>
          </div>
          <button
            type="button"
            onClick={onCancel}
            className="p-1 rounded-lg text-[#64748B] hover:text-[#1C2434] cursor-pointer"
          >
            <X className="w-4 h-4" />
          </button>
        </div>

        <div className="flex items-center gap-3 p-3 rounded-xl bg-[#F8FAFC] dark:bg-[#0F1832] border border-[#E2E8F0] dark:border-[#1E2C52]">
          <img
            src={candidate.url || candidate.thumbnail_url || ''}
            alt={candidate.title || 'Override target'}
            className="w-16 h-16 rounded-lg object-contain bg-white dark:bg-slate-900 border border-slate-200 dark:border-slate-700 flex-shrink-0"
          />
          <div className="min-w-0 space-y-1">
            <p className="font-bold text-[#1C2434] dark:text-white line-clamp-2">{candidate.title}</p>
            <p className="text-[11px] text-rose-700 dark:text-rose-300 font-medium">
              Flag Reason: {validationReason}
            </p>
          </div>
        </div>

        <div>
          <label className="block text-[11px] font-semibold text-[#1C2434] dark:text-white mb-1">
            Override Note (optional)
          </label>
          <input
            type="text"
            data-testid="override-reason-input"
            value={reasonNote}
            onChange={(e) => setReasonNote(e.target.value)}
            placeholder="e.g. Verified correct angle manually despite incomplete webpage title"
            className="w-full px-3 py-2 rounded-xl text-xs bg-[#F8FAFC] dark:bg-[#0F1832] border border-[#CBD5E1] dark:border-[#1E2C52] text-[#1C2434] dark:text-white"
          />
        </div>

        <label className="flex items-start gap-2 p-2.5 rounded-xl bg-amber-50/70 dark:bg-amber-950/30 border border-amber-200 dark:border-amber-800 cursor-pointer">
          <input
            type="checkbox"
            data-testid="override-ack-checkbox"
            checked={acknowledged}
            onChange={(e) => setAcknowledged(e.target.checked)}
            className="mt-0.5 rounded"
          />
          <span className="text-[11px] text-amber-900 dark:text-amber-200 leading-snug">
            I understand this image was marked <strong>{origStatus}</strong> and may reduce 3D geometry/identity accuracy if incorrect.
          </span>
        </label>

        <div className="flex items-center justify-end gap-2 pt-2 border-t border-[#E2E8F0] dark:border-[#1E2C52]">
          <button
            type="button"
            onClick={onCancel}
            className="px-4 py-2 rounded-xl text-xs font-semibold border border-[#CBD5E1] dark:border-[#1E2C52] text-[#475569] dark:text-[#CBD5E1] cursor-pointer"
          >
            Cancel
          </button>
          <button
            type="button"
            data-testid="confirm-override-btn"
            disabled={!acknowledged}
            onClick={() => onConfirm(candidate, origStatus, reasonNote.trim() || `Manual user override from ${origStatus}`)}
            className="px-4 py-2 rounded-xl text-xs font-bold bg-amber-600 hover:bg-amber-700 disabled:bg-slate-400 disabled:cursor-not-allowed text-white cursor-pointer"
          >
            Acknowledge Warning &amp; Select Reference
          </button>
        </div>
      </div>
    </div>
  );
}

function DownstreamInvalidationModal({ pendingAction, onConfirm, onCancel }) {
  if (!pendingAction) return null;
  return (
    <div
      className="fixed inset-0 z-50 flex items-center justify-center bg-black/75 backdrop-blur-xs p-4"
      onClick={onCancel}
      data-testid="invalidation-warning-modal"
    >
      <div
        className="bg-white dark:bg-[#131E3D] border-2 border-rose-400 dark:border-rose-700 rounded-2xl max-w-md w-full p-5 shadow-2xl space-y-4 text-xs"
        onClick={(e) => e.stopPropagation()}
      >
        <div className="flex items-start gap-3">
          <div className="w-9 h-9 rounded-xl bg-rose-100 dark:bg-rose-950/60 text-rose-600 flex items-center justify-center flex-shrink-0">
            <AlertTriangle className="w-5 h-5" />
          </div>
          <div>
            <h3 className="text-sm font-bold text-[#1C2434] dark:text-white">
              Downstream Outputs Will Be Invalidated
            </h3>
            <p className="text-[11px] text-[#64748B] dark:text-[#8D9CB8] mt-1 leading-relaxed">
              {pendingAction.message ||
                'Modifying the reference input will clear downstream Image Preparation, View Synthesis, or 3D Model (GLB) outputs generated from the previous reference.'}
            </p>
          </div>
        </div>
        <div className="flex items-center justify-end gap-2 pt-2 border-t border-[#E2E8F0] dark:border-[#1E2C52]">
          <button
            type="button"
            onClick={onCancel}
            className="px-4 py-2 rounded-xl text-xs font-semibold border border-[#CBD5E1] dark:border-[#1E2C52] text-[#475569] dark:text-[#CBD5E1] cursor-pointer"
          >
            Keep Existing Outputs
          </button>
          <button
            type="button"
            data-testid="confirm-invalidation-btn"
            onClick={onConfirm}
            className="px-4 py-2 rounded-xl text-xs font-bold bg-rose-600 hover:bg-rose-700 text-white cursor-pointer"
          >
            Clear Stale Outputs &amp; Continue
          </button>
        </div>
      </div>
    </div>
  );
}

export default function ScrapeStage() {
  const {
    activeProduct,
    updateActiveProduct,
    setCurrentStage,
    activeResearchJob,
    cancelResearch,
    retryResearch,
    workflowMode,
    pipelineMode,
    setPipelineMode,
    switchResearchWorkflowMode,
    applyUserSelectionUpdate,
    resetSelectionToAi,
    uploadReferenceForProduct,
    runSingleAutomatedWorkflow
  } = useProducts();

  // Collapsible disclosure states (Rejected hidden by default per transparency spec)
  const [isRejectedExpanded, setIsRejectedExpanded] = useState(false);
  const [isDuplicatesExpanded, setIsDuplicatesExpanded] = useState(false);
  const [isAuditExpanded, setIsAuditExpanded] = useState(false);
  const [inspectedItem, setInspectedItem] = useState(null);

  // Milestone D interactive states
  const [pendingOverride, setPendingOverride] = useState(null);
  const [pendingInvalidation, setPendingInvalidation] = useState(null);
  const [uploadViewpoint, setUploadViewpoint] = useState('FRONT');
  const [isUploadingRef, setIsUploadingRef] = useState(false);
  const [uploadError, setUploadError] = useState(null);
  const uploadInputRef = useRef(null);

  // Reset panels when active product switches
  useEffect(() => {
    setIsRejectedExpanded(false);
    setIsDuplicatesExpanded(false);
    setIsAuditExpanded(false);
    setInspectedItem(null);
    setPendingOverride(null);
    setPendingInvalidation(null);
    setUploadError(null);
  }, [activeProduct?.id]);

  // Verified candidates ONLY for default gallery & selection
  const verifiedImages = useMemo(() => {
    const base = activeProduct?.verifiedImages || activeProduct?.scrapedImages || [];
    return base.filter((img) => {
      const st = img?.validation_status || img?.status;
      return st !== 'REJECTED' && st !== 'UNCERTAIN' && st !== 'DUPLICATE';
    });
  }, [activeProduct?.verifiedImages, activeProduct?.scrapedImages]);

  const uncertainImages = useMemo(
    () => activeProduct?.uncertainImages || [],
    [activeProduct?.uncertainImages]
  );

  const rejectedImages = useMemo(
    () => activeProduct?.rejectedImages || [],
    [activeProduct?.rejectedImages]
  );

  const duplicateImages = useMemo(
    () => activeProduct?.duplicateImages || [],
    [activeProduct?.duplicateImages]
  );

  const rawDiscoveries = useMemo(
    () => activeProduct?.rawDiscoveries || [],
    [activeProduct?.rawDiscoveries]
  );

  const nonDownloadableDiscoveries = useMemo(
    () =>
      rawDiscoveries.filter((r) =>
        ['download_failed', 'download_budget_skipped', 'invalid_url'].includes(r.discovery_status)
      ),
    [rawDiscoveries]
  );

  const urls = useMemo(() => activeProduct?.relatedUrls || [], [activeProduct?.relatedUrls]);
  const queryLog = useMemo(() => {
    const pLog = activeProduct?.queryLog;
    const tLog = activeResearchJob?.stage_telemetry?.query_log;
    return (pLog && pLog.length > 0 ? pLog : tLog) || [];
  }, [activeProduct?.queryLog, activeResearchJob?.stage_telemetry]);
  const plannedQueries = useMemo(
    () => activeProduct?.plannedQueries || [],
    [activeProduct?.plannedQueries]
  );
  const sources = useMemo(
    () => activeProduct?.sources || [],
    [activeProduct?.sources]
  );

  const resStatusUpper = String(activeResearchJob?.status || '').toUpperCase();
  const isCancelling = resStatusUpper === 'CANCELLING';
  const isRunning = resStatusUpper === 'RUNNING' || resStatusUpper === 'QUEUED' || isCancelling;
  const isFailed = resStatusUpper === 'FAILED' || resStatusUpper === 'INTERRUPTED' || resStatusUpper === 'DISCONNECTED';
  const isCancelled = resStatusUpper === 'CANCELLED';

  const validationInfo =
    activeProduct?.validationStatusInfo ||
    activeResearchJob?.validation_status_info ||
    activeResearchJob?.stage_telemetry?.validation_status ||
    null;

  const isDegradedValidation = Boolean(
    validationInfo?.validation_degraded || activeProduct?.researchSummary?.validation_degraded
  );
  const degradedReason =
    validationInfo?.degraded_reason ||
    activeProduct?.researchSummary?.degraded_reason ||
    'VLM visual verification is unavailable; candidates were evaluated via deterministic metadata, DINOv2 similarity, and pixel heuristics.';

  const activeWfMode = activeProduct?.workflowMode || workflowMode || 'img23d_scraped';
  const wfSpec = useMemo(() => getWorkflowSelectionSpec(activeWfMode), [activeWfMode]);

  const aiRecommendation = useMemo(
    () => activeProduct?.aiRecommendation || deriveAiRecommendation(activeProduct, activeWfMode),
    [activeProduct, activeWfMode]
  );

  const resolvedSelection = useMemo(
    () => resolveSelectedReferences({ ...activeProduct, workflowMode: activeWfMode, aiRecommendation }),
    [activeProduct, activeWfMode, aiRecommendation]
  );

  const selectedList = resolvedSelection.selectedList;
  const selectedIds = resolvedSelection.selectedIds;
  const mvReadiness = useMemo(
    () => (activeWfMode === 'multiview_explicit' ? validateMultiViewSet(selectedList, { allowGeneratedViews: false }) : null),
    [activeWfMode, selectedList]
  );
  const userSelection = activeProduct?.userSelection || createEmptyUserSelection(aiRecommendation.recommended_ids);
  const viewpointOverrides = userSelection.viewpoint_overrides || {};
  const overridesById = userSelection.overrides_by_id || {};

  const counts = activeProduct?.candidateCounts || {};
  const splitAdded = Number(counts.composite_children_added || 0);
  const fetchFailedCount = Number(counts.download_failed || 0) + Number(counts.download_budget_skipped || 0) + Number(counts.invalid_urls || 0);
  const researchSummary = {
    total_discovered:
      counts.total_discovered ??
      activeProduct?.researchSummary?.total_discovered ??
      activeProduct?.researchSummary?.total_retrieved ??
      verifiedImages.length + rejectedImages.length + uncertainImages.length,
    split_added: splitAdded,
    fetch_failed: fetchFailedCount,
    verified_count: counts.verified ?? verifiedImages.length,
    uncertain_count: counts.uncertain ?? uncertainImages.length,
    rejected_count: counts.rejected ?? rejectedImages.length,
    duplicates_removed:
      counts.duplicates ??
      activeProduct?.researchSummary?.duplicates_removed ??
      duplicateImages.length,
    selected_reference: selectedList.length,
    reconciliation_delta: counts.reconciliation_delta
  };

  const displayedVerified = useMemo(() => {
    if (isRunning) return [];
    return verifiedImages;
  }, [isRunning, verifiedImages]);

  const isDirectMode = activeWfMode === 'img2img_direct' || activeWfMode === 'img23d_direct';
  const hasInput = Boolean(activeProduct?.name || activeProduct?.modelNumber || activeProduct?.prompt);
  const downstreamExists = hasDownstreamOutputs(activeProduct);

  const runWithDownstreamWarning = (message, actionFn) => {
    if (downstreamExists) {
      setPendingInvalidation({ message, execute: actionFn });
      return;
    }
    actionFn();
  };

  const handleRerunWithWarning = () => {
    runWithDownstreamWarning(
      'Re-running web research clears current Image Preparation, View Synthesis, and 3D GLB outputs for this product.',
      () => retryResearch(activeProduct?.id)
    );
  };

  const handleProceedToApproval = () => {
    if (selectedList.length === 0) return;
    const primary = selectedList[0];

    updateActiveProduct({
      currentStage: 2,
      best_reference: primary,
      selected_reference: primary,
      selected_references: selectedList,
      approved_views: selectedList,
      selection_source: resolvedSelection.selectionSource,
      is_manual_selection: resolvedSelection.isManualOverride
    });
    setCurrentStage(2);
  };

  const handleToggleSelectCandidate = (img) => {
    if (!img) return;
    const st = img.validation_status || img.status;
    if (st === 'REJECTED' || st === 'UNCERTAIN' || st === 'DUPLICATE') {
      return;
    }
    const tech = isCandidateTechnicallyUsable(img);
    if (!tech.usable) return;

    const alreadySelected = selectedIds.includes(img.id);
    const prevPrimaryId = selectedIds[0];

    let nextIds;
    if (wfSpec.multiSelect) {
      if (alreadySelected) {
        nextIds = selectedIds.filter((id) => id !== img.id);
      } else {
        if (selectedIds.length >= wfSpec.maxSelect) {
          nextIds = [...selectedIds.slice(0, wfSpec.maxSelect - 1), img.id];
        } else {
          nextIds = [...selectedIds, img.id];
        }
      }
    } else {
      nextIds = alreadySelected ? [] : [img.id];
    }

    const willChangePrimary = prevPrimaryId && nextIds[0] !== prevPrimaryId;
    const performUpdate = () => {
      applyUserSelectionUpdate(activeProduct?.id, (prevSel) => ({
        ...prevSel,
        is_manual_override: true,
        accepted_ai_recommendation: false,
        selected_ids: nextIds,
        selection_source: 'manual_selection'
      }), { clearDownstream: willChangePrimary });
    };

    if (willChangePrimary && downstreamExists) {
      runWithDownstreamWarning(
        `Switching the primary reference from "${selectedList[0]?.title || prevPrimaryId}" clears downstream prepared images and 3D outputs.`,
        performUpdate
      );
    } else {
      performUpdate();
    }
  };

  const handleAcceptAiRecommendation = () => {
    const recIds = aiRecommendation.recommended_ids || [];
    if (recIds.length === 0) return;
    const primaryChanging = selectedIds[0] && recIds[0] !== selectedIds[0];
    const performAccept = () => {
      applyUserSelectionUpdate(activeProduct?.id, (prevSel) => ({
        ...prevSel,
        is_manual_override: false,
        accepted_ai_recommendation: true,
        selected_ids: recIds,
        selection_source: 'manual_accepted_ai'
      }), { clearDownstream: primaryChanging });
    };
    if (primaryChanging && downstreamExists) {
      runWithDownstreamWarning(
        'Accepting the AI recommendation replaces your active reference and clears downstream prepared/3D outputs.',
        performAccept
      );
    } else {
      performAccept();
    }
  };

  const handleResetToAiClick = () => {
    const recIds = aiRecommendation.recommended_ids || [];
    const primaryChanging = selectedIds[0] && recIds[0] !== selectedIds[0];
    if (primaryChanging && downstreamExists) {
      runWithDownstreamWarning(
        'Resetting to the AI recommendation clears downstream prepared images, generated views, and 3D outputs.',
        () => resetSelectionToAi(activeProduct?.id)
      );
    } else {
      resetSelectionToAi(activeProduct?.id);
    }
  };

  const handleConfirmOverride = (cand, origStatus, overrideReason) => {
    const tech = isCandidateTechnicallyUsable(cand);
    if (!tech.usable) {
      setPendingOverride(null);
      return;
    }
    const prevPrimaryId = selectedIds[0];
    let nextIds;
    if (wfSpec.multiSelect) {
      const rest = selectedIds.filter((id) => id !== cand.id);
      nextIds = [cand.id, ...rest].slice(0, wfSpec.maxSelect);
    } else {
      nextIds = [cand.id];
    }

    const willChangePrimary = Boolean(prevPrimaryId && nextIds[0] !== prevPrimaryId);
    const commitOverride = () => {
      applyUserSelectionUpdate(activeProduct?.id, (prevSel) => ({
        ...prevSel,
        is_manual_override: true,
        accepted_ai_recommendation: false,
        selected_ids: nextIds,
        selection_source: origStatus === 'REJECTED' ? 'manual_rejected_override' : 'manual_uncertain_override',
        overrides_by_id: {
          ...(prevSel.overrides_by_id || {}),
          [cand.id]: {
            original_validation_status: origStatus,
            override_reason: overrideReason,
            warning_acknowledged: true,
            acknowledged_at: new Date().toISOString()
          }
        }
      }), { clearDownstream: willChangePrimary });
      setPendingOverride(null);
    };

    if (willChangePrimary && downstreamExists) {
      setPendingOverride(null);
      runWithDownstreamWarning(
        'Applying this manual override replaces the primary reference and clears downstream prepared/3D outputs.',
        commitOverride
      );
    } else {
      commitOverride();
    }
  };

  const handleRequestOverride = (cand, origStatus) => {
    const tech = isCandidateTechnicallyUsable(cand);
    if (!tech.usable) return;
    setPendingOverride({ candidate: cand, origStatus });
  };

  const handleViewpointChange = (candidateId, newViewpoint) => {
    if (!candidateId || !newViewpoint) return;
    applyUserSelectionUpdate(activeProduct?.id, (prevSel) => ({
      ...prevSel,
      is_manual_override: true,
      viewpoint_overrides: {
        ...(prevSel.viewpoint_overrides || {}),
        [candidateId]: newViewpoint
      }
    }));
  };

  const handleMoveSelection = (candidateId, direction) => {
    const idx = selectedIds.indexOf(candidateId);
    if (idx < 0) return;
    const nextIds = [...selectedIds];
    if (direction === 'primary' && idx > 0) {
      nextIds.splice(idx, 1);
      nextIds.unshift(candidateId);
    } else if (direction === 'up' && idx > 0) {
      [nextIds[idx - 1], nextIds[idx]] = [nextIds[idx], nextIds[idx - 1]];
    } else if (direction === 'down' && idx < nextIds.length - 1) {
      [nextIds[idx], nextIds[idx + 1]] = [nextIds[idx + 1], nextIds[idx]];
    } else {
      return;
    }

    const willChangePrimary = nextIds[0] !== selectedIds[0];
    const applyOrder = () => {
      applyUserSelectionUpdate(activeProduct?.id, (prevSel) => ({
        ...prevSel,
        is_manual_override: true,
        accepted_ai_recommendation: false,
        selected_ids: nextIds,
        selection_source: 'manual_selection'
      }), { clearDownstream: willChangePrimary });
    };

    if (willChangePrimary && downstreamExists) {
      runWithDownstreamWarning(
        'Reordering #1 primary reference changes the anchor input and clears downstream outputs.',
        applyOrder
      );
    } else {
      applyOrder();
    }
  };

  const handleUploadFileChange = async (e) => {
    const file = e.target.files?.[0];
    e.target.value = '';
    if (!file) return;
    setUploadError(null);
    setIsUploadingRef(true);
    try {
      await uploadReferenceForProduct(activeProduct?.id, file, uploadViewpoint, !wfSpec.multiSelect);
    } catch (err) {
      setUploadError(err.message || 'Custom upload failed technical validation.');
    } finally {
      setIsUploadingRef(false);
    }
  };

  if (isDirectMode && verifiedImages.length === 0 && !isRunning) {
    return (
      <div className="max-w-4xl mx-auto p-6 space-y-6">
        <div className="tailadmin-card p-8 bg-white dark:bg-[#131E3D] border border-slate-300 dark:border-slate-800 rounded-2xl text-center space-y-4">
          <div className="w-16 h-16 rounded-2xl bg-slate-100 dark:bg-slate-800 text-slate-500 mx-auto flex items-center justify-center">
            <Ban className="w-8 h-8" />
          </div>
          <div>
            <span className="px-2.5 py-0.5 rounded-full text-xs font-bold uppercase tracking-wider bg-slate-100 dark:bg-slate-800 text-slate-600 dark:text-slate-400 border border-slate-300 dark:border-slate-700">
              Direct Workflow Mode
            </span>
            <h2 className="text-lg font-bold text-[#1C2434] dark:text-white mt-2">
              Web Research Optional in Direct Mode
            </h2>
            <p className="text-xs text-[#64748B] dark:text-[#8D9CB8] max-w-md mx-auto mt-1">
              The current workflow uses direct reconstruction from your input image. You can proceed directly or launch web research to inspect multi-source references.
            </p>
          </div>
          <div className="flex items-center justify-center gap-3 pt-2">
            <button
              type="button"
              onClick={() => retryResearch(activeProduct.id)}
              className="px-5 py-2.5 text-xs font-bold text-white bg-sky-600 hover:bg-sky-700 rounded-xl shadow-sm transition-all cursor-pointer flex items-center gap-1.5"
            >
              <Search className="w-3.5 h-3.5" />
              <span>Launch Web Research Now</span>
            </button>
            <button
              type="button"
              onClick={() => setCurrentStage(2)}
              className="px-5 py-2.5 text-xs font-bold text-white bg-brand-500 hover:bg-brand-600 rounded-xl shadow-sm transition-all cursor-pointer"
            >
              Advance to Stage 2: Image Review →
            </button>
          </div>
        </div>
      </div>
    );
  }

  if (!hasInput) {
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
              Product Specification Required
            </h2>
            <p className="text-xs text-[#64748B] dark:text-[#8D9CB8] max-w-md mx-auto mt-1">
              Web reference discovery requires a product name, SKU/model number, or search prompt in Stage 0 before starting.
            </p>
          </div>
          <button
            type="button"
            onClick={() => setCurrentStage(0)}
            className="px-5 py-2.5 text-xs font-bold text-white bg-brand-500 hover:bg-brand-600 rounded-xl shadow-sm transition-all cursor-pointer"
          >
            ← Return to Stage 0: Input
          </button>
        </div>
      </div>
    );
  }

  return (
    <div className="max-w-6xl mx-auto p-4 md:p-6 space-y-5">
      {/* Focused 4-Workflow Demo Return Bar when curating WF4 Multi-View photos */}
      {pipelineMode === 'automated' && (
        <div className="tailadmin-card p-4 bg-brand-50/70 dark:bg-brand-950/30 border border-brand-300 dark:border-brand-700/60 rounded-2xl flex flex-wrap items-center justify-between gap-3">
          <div className="text-xs">
            <span className="font-bold text-brand-700 dark:text-brand-300 block">
              4-Workflow Demo • Multi-View Reference Selection for Workflow 4
            </span>
            <span className="text-[#475569] dark:text-[#94A3B8]">
              Select or upload 2+ distinct viewpoints below, then return directly to the 4-Workflow Comparison Dashboard.
            </span>
          </div>
          <div className="flex flex-wrap items-center gap-2">
            <button
              type="button"
              onClick={() => {
                updateActiveProduct({
                  selected_references: selectedList,
                  approved_views: selectedList,
                  best_reference: selectedList[0] || activeProduct?.best_reference,
                  selected_reference: selectedList[0] || activeProduct?.selected_reference,
                });
                setPipelineMode('automated');
                setCurrentStage(6);
              }}
              className="px-3.5 py-2 rounded-xl text-xs font-bold bg-white dark:bg-[#131E3D] text-[#1C2434] dark:text-white border border-brand-300 dark:border-brand-700 hover:border-brand-500 cursor-pointer flex items-center gap-1.5"
            >
              <ArrowLeft className="w-3.5 h-3.5" />
              <span>Return to 4-Workflow Demo</span>
            </button>
            <button
              type="button"
              disabled={selectedList.length < 2}
              onClick={() => {
                const updatedProd = {
                  ...activeProduct,
                  workflowMode: 'multiview_explicit',
                  pipelineMode: 'automated',
                  selected_references: selectedList,
                  approved_views: selectedList,
                  best_reference: selectedList[0] || activeProduct?.best_reference,
                  selected_reference: selectedList[0] || activeProduct?.selected_reference,
                };
                updateActiveProduct(updatedProd);
                runSingleAutomatedWorkflow('wf4', updatedProd);
              }}
              className="px-4 py-2 rounded-xl text-xs font-bold bg-brand-600 hover:bg-brand-700 disabled:bg-slate-400 disabled:cursor-not-allowed text-white cursor-pointer flex items-center gap-1.5"
            >
              <Sparkles className="w-3.5 h-3.5" />
              <span>Run WF4 Multi-View ({selectedList.length} selected)</span>
            </button>
          </div>
        </div>
      )}

      {/* 1. Research Overview & Reconciled Candidate Statistics */}
      <div className="tailadmin-card p-5 bg-white dark:bg-[#131E3D] border-brand-500/20 shadow-xs">
        <div className="flex flex-col lg:flex-row lg:items-center justify-between gap-4 pb-4 border-b border-[#E2E8F0] dark:border-[#1E2C52]">
          <div>
            <div className="flex flex-wrap items-center gap-2 mb-1">
              <span className="px-2.5 py-0.5 rounded-full text-xs font-bold uppercase tracking-wider bg-brand-50 text-brand-600 dark:bg-brand-500/20 dark:text-brand-400 border border-brand-200 dark:border-brand-500/30">
                Phase 2: Research
              </span>
              <h1 className="text-base font-bold text-[#1C2434] dark:text-white">
                Transparent Reference Discovery &amp; Validation
              </h1>
            </div>
            <p className="text-xs text-[#64748B] dark:text-[#8D9CB8]">
              Target: <strong className="text-[#1C2434] dark:text-white">{activeProduct?.name || 'Custom Asset'}</strong>
              {activeProduct?.modelNumber ? ` • Model/SKU: ${activeProduct.modelNumber}` : ''}
              {activeProduct?.category ? ` • Category: ${activeProduct.category}` : ''}
            </p>
          </div>

          <div className="flex flex-wrap items-center gap-2 text-xs">
            {isRunning ? (
              <div className="flex items-center gap-2 px-3 py-1.5 rounded-xl bg-brand-50 dark:bg-brand-950/40 border border-brand-200 dark:border-brand-800 text-brand-700 dark:text-brand-300 font-semibold">
                <Loader2 className="w-3.5 h-3.5 animate-spin text-brand-500" />
                <span>Active Job ({activeResearchJob?.executionTime || '0s'})</span>
              </div>
            ) : isFailed ? (
              <div className="flex items-center gap-2 px-3 py-1.5 rounded-xl bg-rose-50 dark:bg-rose-950/40 border border-rose-200 dark:border-rose-800 text-rose-700 dark:text-rose-300 font-semibold">
                <AlertTriangle className="w-3.5 h-3.5 text-rose-500" />
                <span>Job Failed</span>
              </div>
            ) : isCancelled ? (
              <div className="flex items-center gap-2 px-3 py-1.5 rounded-xl bg-slate-100 dark:bg-slate-800 border border-slate-300 dark:border-slate-700 text-slate-700 dark:text-slate-300 font-semibold">
                <Ban className="w-3.5 h-3.5 text-slate-500" />
                <span>Job Cancelled</span>
              </div>
            ) : (
              <div className="flex items-center gap-2 px-3 py-1.5 rounded-xl bg-emerald-50 dark:bg-emerald-950/40 border border-emerald-200 dark:border-emerald-800/60 text-emerald-800 dark:text-emerald-300 font-semibold">
                <Clock className="w-3.5 h-3.5 text-emerald-600 dark:text-emerald-400" />
                <span>{activeProduct?.executionTime ? `Completed in ${activeProduct.executionTime}` : 'Ready'}</span>
              </div>
            )}

            {!isRunning && (
              <button
                type="button"
                onClick={handleRerunWithWarning}
                className="flex items-center gap-1.5 px-3 py-1.5 rounded-xl text-xs font-semibold bg-[#F8FAFC] dark:bg-[#0F1832] border border-[#CBD5E1] dark:border-[#1E2C52] text-[#334155] dark:text-[#CBD5E1] hover:border-brand-500 transition-colors cursor-pointer"
                title="Run fresh backend research for this product"
              >
                <RotateCcw className="w-3.5 h-3.5" />
                <span>Re-run Research</span>
              </button>
            )}
          </div>
        </div>

        {/* Reconciled Candidate Statistics Strip */}
        {(isRunning || activeResearchJob) && (
          <ExecutionTimerBadge
            job={activeResearchJob}
            statusOverride={activeResearchJob?.status || (isRunning ? 'RUNNING' : null)}
            fallbackDurationSec={activeProduct?.research_duration_sec}
            className="mt-4"
          />
        )}

        <div className="pt-4 grid grid-cols-2 sm:grid-cols-3 lg:grid-cols-6 gap-3">
          <div className="p-3 rounded-xl bg-[#F8FAFC] dark:bg-[#0F1832] border border-[#E2E8F0] dark:border-[#1E2C52]">
            <span className="text-[11px] text-[#64748B] dark:text-[#8D9CB8] block">Total Discovered</span>
            <span className="text-lg font-bold text-[#1C2434] dark:text-white">{researchSummary.total_discovered}</span>
            {(researchSummary.split_added > 0 || researchSummary.fetch_failed > 0) && (
              <span className="block text-[10px] text-[#64748B] dark:text-[#8D9CB8] mt-0.5 font-mono">
                {researchSummary.split_added > 0 ? `+${researchSummary.split_added} split` : ''}
                {researchSummary.split_added > 0 && researchSummary.fetch_failed > 0 ? ' • ' : ''}
                {researchSummary.fetch_failed > 0 ? `${researchSummary.fetch_failed} fetch drop` : ''}
              </span>
            )}
          </div>

          <div className="p-3 rounded-xl bg-emerald-50/60 dark:bg-emerald-950/20 border border-emerald-200 dark:border-emerald-800/60">
            <span className="text-[11px] text-emerald-700 dark:text-emerald-300 block font-semibold">Verified</span>
            <span className="text-lg font-bold text-emerald-600 dark:text-emerald-400">{researchSummary.verified_count}</span>
          </div>

          <div className="p-3 rounded-xl bg-amber-50/60 dark:bg-amber-950/20 border border-amber-200 dark:border-amber-800/60">
            <span className="text-[11px] text-amber-800 dark:text-amber-300 block font-semibold">Uncertain Review</span>
            <span className="text-lg font-bold text-amber-600 dark:text-amber-400">{researchSummary.uncertain_count}</span>
          </div>

          <div className="p-3 rounded-xl bg-rose-50/60 dark:bg-rose-950/20 border border-rose-200 dark:border-rose-800/60">
            <span className="text-[11px] text-rose-700 dark:text-rose-300 block font-semibold">Rejected</span>
            <span className="text-lg font-bold text-rose-600 dark:text-rose-400">{researchSummary.rejected_count}</span>
          </div>

          <div className="p-3 rounded-xl bg-[#F8FAFC] dark:bg-[#0F1832] border border-[#E2E8F0] dark:border-[#1E2C52]">
            <span className="text-[11px] text-[#64748B] dark:text-[#8D9CB8] block">Duplicates Removed</span>
            <span className="text-lg font-bold text-slate-600 dark:text-slate-300">{researchSummary.duplicates_removed}</span>
          </div>

          <div className="p-3 rounded-xl bg-brand-50/60 dark:bg-brand-500/15 border border-brand-200 dark:border-brand-500/30">
            <span className="text-[11px] text-brand-700 dark:text-brand-300 block font-semibold">Selected Reference</span>
            <span className="text-lg font-bold text-brand-600 dark:text-brand-400">{researchSummary.selected_reference}</span>
          </div>
        </div>
      </div>

      {/* 1B. Degraded Validation Status Banner (Always explicit when VLM is unavailable) */}
      {isDegradedValidation && (
        <div
          data-testid="degraded-validation-banner"
          className="tailadmin-card p-4 bg-amber-50/80 dark:bg-amber-950/30 border border-amber-300 dark:border-amber-700/70 flex flex-col sm:flex-row sm:items-center justify-between gap-3"
        >
          <div className="flex items-start gap-3">
            <div className="w-9 h-9 rounded-xl bg-amber-500/20 text-amber-700 dark:text-amber-300 flex items-center justify-center flex-shrink-0">
              <ShieldAlert className="w-5 h-5" />
            </div>
            <div className="text-xs space-y-0.5">
              <div className="flex flex-wrap items-center gap-2">
                <span className="font-bold text-amber-900 dark:text-amber-200">
                  Degraded Validation Mode Active
                </span>
                <span className="px-2 py-0.5 rounded-full text-[10px] font-mono font-bold bg-amber-200/70 dark:bg-amber-900/60 text-amber-900 dark:text-amber-200">
                  Provider: {validationInfo?.vlm_provider || 'heuristic_offline'}
                </span>
              </div>
              <p className="text-amber-800 dark:text-amber-300 leading-relaxed">
                {degradedReason}
              </p>
            </div>
          </div>
        </div>
      )}

      {/* 1C. Fallback Recovery Explanation Notice */}
      {activeProduct?.fallbackAttempted && !isRunning && (
        <div className="tailadmin-card p-4 bg-sky-50/70 dark:bg-sky-950/30 border border-sky-200 dark:border-sky-800 text-xs flex items-start gap-3">
          <AlertTriangle className="w-4 h-4 text-sky-600 dark:text-sky-400 mt-0.5 flex-shrink-0" />
          <div>
            <span className="font-bold text-sky-900 dark:text-sky-200 block">
              Controlled Fallback Executed ({activeProduct.failureMode || 'PRIMARY_EMPTY'})
            </span>
            <p className="text-sky-800 dark:text-sky-300 mt-0.5">
              {activeProduct.failureExplanation || 'Primary queries yielded zero verified references. Unverified fallback discoveries are held in Uncertain Review and never auto-verified.'}
            </p>
          </div>
        </div>
      )}

      {/* 1D. AI Recommendation Summary, Workflow Target Switch & Custom Upload */}
      {!isRunning && (
        <div
          data-testid="ai-recommendation-panel"
          className="tailadmin-card p-5 bg-white dark:bg-[#131E3D] border border-indigo-200 dark:border-indigo-900/60 space-y-3"
        >
          <div className="flex flex-col lg:flex-row lg:items-center justify-between gap-3">
            <div className="flex items-start gap-3">
              <div className="w-9 h-9 rounded-xl bg-indigo-600 text-white flex items-center justify-center flex-shrink-0 shadow-xs">
                <Sparkles className="w-4 h-4" />
              </div>
              <div className="text-xs space-y-1">
                <div className="flex flex-wrap items-center gap-2">
                  <span className="font-bold text-[#1C2434] dark:text-white text-sm">
                    AI Reference Recommendation &amp; Override Control
                  </span>
                  <span
                    data-testid="selection-source-badge"
                    className={`px-2 py-0.5 rounded-full text-[10px] font-bold border ${
                      resolvedSelection.isManualOverride
                        ? 'bg-purple-100 dark:bg-purple-950/60 text-purple-800 dark:text-purple-200 border-purple-300 dark:border-purple-700'
                        : 'bg-indigo-100 dark:bg-indigo-950/60 text-indigo-800 dark:text-indigo-200 border-indigo-300 dark:border-indigo-700'
                    }`}
                  >
                    {resolvedSelection.selectionSourceLabel}
                  </span>
                </div>
                <p className="text-[#475569] dark:text-[#94A3B8] leading-relaxed">
                  {aiRecommendation.summary_reason}
                </p>
              </div>
            </div>

            {/* Workflow Selection Mode Switch + Actions */}
            <div className="flex flex-wrap items-center gap-2 flex-shrink-0">
              <div className="inline-flex items-center p-0.5 rounded-xl bg-[#F1F5F9] dark:bg-[#0F1832] border border-[#E2E8F0] dark:border-[#1E2C52] text-[11px]">
                <button
                  type="button"
                  data-testid="mode-single-btn"
                  onClick={() => switchResearchWorkflowMode(activeProduct?.id, 'img23d_scraped')}
                  className={`px-2.5 py-1 rounded-lg font-semibold transition-colors cursor-pointer ${
                    !wfSpec.multiSelect
                      ? 'bg-white dark:bg-[#131E3D] text-[#1C2434] dark:text-white shadow-xs'
                      : 'text-[#64748B] dark:text-[#8D9CB8]'
                  }`}
                >
                  Single-View (1)
                </button>
                <button
                  type="button"
                  data-testid="mode-multiview-btn"
                  onClick={() => switchResearchWorkflowMode(activeProduct?.id, 'multiview_explicit')}
                  className={`px-2.5 py-1 rounded-lg font-semibold transition-colors cursor-pointer ${
                    wfSpec.multiSelect
                      ? 'bg-white dark:bg-[#131E3D] text-indigo-600 dark:text-indigo-400 shadow-xs'
                      : 'text-[#64748B] dark:text-[#8D9CB8]'
                  }`}
                >
                  Multi-View Set (≤6)
                </button>
              </div>

              {aiRecommendation.recommended_ids.length > 0 && (
                <button
                  type="button"
                  data-testid="accept-ai-btn"
                  onClick={handleAcceptAiRecommendation}
                  className="px-3 py-1.5 rounded-xl text-xs font-semibold bg-indigo-600 hover:bg-indigo-700 text-white transition-colors cursor-pointer flex items-center gap-1"
                >
                  <CheckCircle2 className="w-3.5 h-3.5" />
                  <span>Accept AI Recommendation</span>
                </button>
              )}

              {(resolvedSelection.isManualOverride || JSON.stringify(selectedIds) !== JSON.stringify(aiRecommendation.recommended_ids)) && aiRecommendation.recommended_ids.length > 0 && (
                <button
                  type="button"
                  data-testid="reset-to-ai-btn"
                  onClick={handleResetToAiClick}
                  className="px-3 py-1.5 rounded-xl text-xs font-semibold bg-amber-50 dark:bg-amber-950/40 text-amber-800 dark:text-amber-300 border border-amber-300 dark:border-amber-700 hover:bg-amber-100 transition-colors cursor-pointer flex items-center gap-1"
                >
                  <RotateCcw className="w-3.5 h-3.5" />
                  <span>Reset to AI Recommendation</span>
                </button>
              )}
            </div>
          </div>

          {/* Evidence Criteria + Custom Upload Row */}
          <div className="pt-3 border-t border-[#E2E8F0] dark:border-[#1E2C52] flex flex-col md:flex-row md:items-center justify-between gap-3 text-[11px]">
            <div className="flex flex-wrap items-center gap-1.5 text-[#64748B] dark:text-[#8D9CB8]">
              <SlidersHorizontal className="w-3.5 h-3.5 text-indigo-500 flex-shrink-0" />
              <span className="font-semibold text-[#1C2434] dark:text-white">{wfSpec.shortLabel}:</span>
              <span>{wfSpec.engineNote}</span>
            </div>

            <div className="flex flex-wrap items-center gap-2">
              <select
                value={uploadViewpoint}
                onChange={(e) => setUploadViewpoint(e.target.value)}
                aria-label="Custom upload viewpoint"
                className="px-2 py-1 rounded-lg text-[11px] bg-[#F8FAFC] dark:bg-[#0F1832] border border-[#CBD5E1] dark:border-[#1E2C52] text-[#1C2434] dark:text-white"
              >
                {VIEWPOINT_OPTIONS.map((vp) => (
                  <option key={vp} value={vp}>
                    View: {vp}
                  </option>
                ))}
              </select>
              <input
                ref={uploadInputRef}
                type="file"
                accept="image/*"
                data-testid="upload-reference-input"
                onChange={handleUploadFileChange}
                className="hidden"
              />
              <button
                type="button"
                data-testid="upload-reference-btn"
                disabled={isUploadingRef}
                onClick={() => uploadInputRef.current?.click()}
                className="px-3 py-1.5 rounded-xl text-xs font-semibold bg-sky-50 dark:bg-sky-950/40 text-sky-700 dark:text-sky-300 border border-sky-200 dark:border-sky-800 hover:bg-sky-100 transition-colors cursor-pointer flex items-center gap-1.5"
              >
                {isUploadingRef ? <Loader2 className="w-3.5 h-3.5 animate-spin" /> : <UploadCloud className="w-3.5 h-3.5" />}
                <span>Upload Additional Reference</span>
              </button>
            </div>
          </div>

          {uploadError && (
            <div
              data-testid="upload-error-banner"
              className="p-2.5 rounded-xl bg-rose-50 dark:bg-rose-950/40 border border-rose-300 dark:border-rose-800 text-rose-700 dark:text-rose-300 text-xs flex items-center justify-between gap-2"
            >
              <span><strong>Upload Rejected:</strong> {uploadError}</span>
              <button type="button" onClick={() => setUploadError(null)} className="p-0.5 cursor-pointer">
                <X className="w-3.5 h-3.5" />
              </button>
            </div>
          )}
        </div>
      )}

      {/* 2. Live Active Job / Running Banner */}
      {isRunning && (
        <div className="tailadmin-card p-6 bg-brand-50/40 dark:bg-brand-950/20 border-2 border-brand-500/30 shadow-sm space-y-4">
          <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-3">
            <div className="flex items-center gap-3">
              <div className="w-10 h-10 rounded-xl bg-brand-500 text-white flex items-center justify-center shadow-md shadow-brand-500/20">
                <Loader2 className="w-5 h-5 animate-spin" />
              </div>
              <div>
                <h2 className="text-sm font-bold text-[#1C2434] dark:text-white">
                  Research Pipeline Executing
                </h2>
                <p className="text-xs text-[#64748B] dark:text-[#8D9CB8]">
                  Current Phase: <strong className="text-brand-600 dark:text-brand-400">{activeResearchJob?.current_phase || 'Initializing...'}</strong>
                  {queryLog.length > 0 ? ` • Executed queries: ${queryLog.length}` : ''}
                </p>
              </div>
            </div>

            <div className="flex items-center gap-3">
              <span className="font-mono text-xs font-semibold text-[#1C2434] dark:text-white">
                Elapsed: {activeResearchJob?.executionTime || '0s'}
              </span>
              <button
                type="button"
                disabled={isCancelling}
                onClick={() => cancelResearch(activeProduct?.id)}
                className="flex items-center gap-1.5 px-3 py-1.5 text-xs font-semibold text-rose-600 bg-rose-50 dark:bg-rose-950/40 hover:bg-rose-100 disabled:opacity-60 rounded-xl border border-rose-200 dark:border-rose-800 transition-colors cursor-pointer"
              >
                <Ban className="w-3.5 h-3.5" />
                <span>{isCancelling ? 'Cancelling Worker...' : 'Cancel Job'}</span>
              </button>
            </div>
          </div>

          <div className="w-full bg-[#E2E8F0] dark:bg-[#1E2C52] h-2 rounded-full overflow-hidden">
            <div
              className="bg-brand-500 h-full rounded-full transition-all duration-300"
              style={{ width: `${Math.round((activeResearchJob?.progress || 0.1) * 100)}%` }}
            ></div>
          </div>
        </div>
      )}

      {/* 2B. Failed or Cancelled State Card */}
      {(isFailed || isCancelled) && (
        <div className={`tailadmin-card p-6 border ${isFailed ? 'bg-rose-50/20 border-rose-200 dark:border-rose-900/50' : 'bg-slate-50 dark:bg-slate-900/40 border-slate-200 dark:border-slate-800'} shadow-sm`}>
          <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-4">
            <div className="flex items-center gap-3">
              <div className={`w-10 h-10 rounded-xl flex items-center justify-center ${isFailed ? 'bg-rose-100 text-rose-600' : 'bg-slate-200 text-slate-600'}`}>
                {isFailed ? <AlertTriangle className="w-5 h-5" /> : <Ban className="w-5 h-5" />}
              </div>
              <div>
                <h2 className="text-sm font-bold text-[#1C2434] dark:text-white">
                  {isFailed ? 'Research Job Failed' : 'Research Job Cancelled'}
                </h2>
                <p className="text-xs text-[#64748B] dark:text-[#8D9CB8]">
                  {activeResearchJob?.error || activeResearchJob?.cancel_reason || 'Job ended before completion.'}
                </p>
              </div>
            </div>

            <button
              type="button"
              onClick={() => retryResearch(activeProduct?.id)}
              className="flex items-center gap-2 px-5 py-2 text-xs font-semibold text-white bg-brand-500 hover:bg-brand-600 rounded-xl shadow-md shadow-brand-500/25 transition-all cursor-pointer"
            >
              <RotateCcw className="w-3.5 h-3.5" />
              <span>Retry Research</span>
            </button>
          </div>
        </div>
      )}

      {/* 3. Default Primary Gallery: VERIFIED CANDIDATES ONLY */}
      <div className="tailadmin-card p-6 bg-white dark:bg-[#131E3D]">
        <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-3 pb-4 mb-4 border-b border-[#E2E8F0] dark:border-[#1E2C52]">
          <div className="flex items-center gap-2">
            <span className="flex items-center gap-1.5 px-3 py-1.5 rounded-xl text-xs font-semibold bg-emerald-600 text-white shadow-xs">
              <ShieldCheck className="w-3.5 h-3.5" />
              <span>Verified Candidates ({verifiedImages.length})</span>
            </span>
            <span className="text-[11px] text-[#64748B] dark:text-[#8D9CB8]">
              Default gallery • Rejected &amp; uncertain items excluded
            </span>
          </div>

          {activeProduct?.selected_reference && displayedVerified.length > 0 && (
            <div className="flex items-center gap-1.5 px-3 py-1 rounded-xl bg-emerald-50 dark:bg-emerald-950/40 border border-emerald-200 dark:border-emerald-800 text-emerald-800 dark:text-emerald-200 text-xs font-semibold max-w-xs truncate">
              <CheckCircle2 className="w-3.5 h-3.5 text-emerald-600 dark:text-emerald-400 flex-shrink-0" />
              <span className="truncate">Selected: {activeProduct.selected_reference.title || activeProduct.selected_reference.angle || 'Active Pick'}</span>
            </div>
          )}
        </div>

        {/* Empty / Recovery or Active Grid */}
        {displayedVerified.length === 0 ? (
          <div className="p-8 text-center border-2 border-dashed border-[#CBD5E1] dark:border-[#1E2C52] rounded-2xl mb-6 bg-[#F8FAFC]/50 dark:bg-[#0F1832]/40">
            {isRunning ? (
              <div className="flex flex-col items-center justify-center space-y-2">
                <Loader2 className="w-8 h-8 text-brand-500 animate-spin" />
                <p className="text-xs font-semibold text-[#1C2434] dark:text-white">
                  Executing search queries and verifying candidates in background...
                </p>
                <p className="text-[11px] text-[#64748B] dark:text-[#8D9CB8]">
                  Only identity-verified product photographs will appear in this gallery.
                </p>
              </div>
            ) : (
              <div className="flex flex-col items-center justify-center space-y-3 max-w-lg mx-auto">
                <ImageIcon className="w-8 h-8 text-[#94A3B8]" />
                <div>
                  <p className="text-sm font-semibold text-[#1C2434] dark:text-white">
                    No Verified Candidates Found
                  </p>
                  <p className="text-xs text-[#64748B] dark:text-[#8D9CB8] mt-1">
                    {activeProduct?.failureExplanation ||
                      'Zero discovered candidates satisfied strict product identity and photo validation. Unconfirmed candidates remain separated below for inspection.'}
                  </p>
                </div>
                <div className="flex flex-wrap items-center justify-center gap-2 pt-1">
                  <button
                    type="button"
                    onClick={() => retryResearch(activeProduct?.id)}
                    className="px-4 py-2 text-xs font-semibold text-white bg-brand-500 hover:bg-brand-600 rounded-xl cursor-pointer flex items-center gap-1.5"
                  >
                    <RotateCcw className="w-3.5 h-3.5" />
                    <span>Retry Search</span>
                  </button>
                  <button
                    type="button"
                    onClick={() => setCurrentStage(0)}
                    className="px-4 py-2 text-xs font-semibold text-[#334155] dark:text-[#CBD5E1] bg-white dark:bg-[#0F1832] border border-[#CBD5E1] dark:border-[#1E2C52] rounded-xl cursor-pointer"
                  >
                    Refine Product Inputs / Upload Image
                  </button>
                </div>
              </div>
            )}
          </div>
        ) : (
          <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-3 gap-4 mb-5" data-testid="verified-gallery">
            {displayedVerified.map((img, idx) => {
              const selOrderIdx = selectedIds.indexOf(img.id);
              const isSelectedRef = selOrderIdx !== -1;
              const isPrimAi = aiRecommendation.primary_id === img.id;
              const isAnyAi = aiRecommendation.recommended_ids.includes(img.id);

              return (
                <CandidateCard
                  key={img.id || idx}
                  candidate={img}
                  index={idx}
                  mode="VERIFIED"
                  isSelected={isSelectedRef}
                  selectionOrderIndex={selOrderIdx}
                  isMultiSelectMode={wfSpec.multiSelect}
                  isPrimaryAiRec={isPrimAi}
                  isAiRecommended={isAnyAi}
                  effectiveViewpoint={viewpointOverrides[img.id]}
                  onSelect={handleToggleSelectCandidate}
                  onInspect={(cand, m) => setInspectedItem({ candidate: cand, mode: m })}
                />
              );
            })}
          </div>
        )}

        {/* Quick Reference Pick Summary Pill Bar */}
        {selectedList.length > 0 && (
          <div className="p-3 mb-5 rounded-xl bg-slate-50 dark:bg-slate-900/80 border border-slate-200 dark:border-white/10 flex flex-col sm:flex-row sm:items-center justify-between gap-3 text-xs">
            <div className="flex items-center gap-3 min-w-0">
              <div className="w-10 h-10 rounded-lg overflow-hidden bg-slate-900 flex-shrink-0 border border-slate-300 dark:border-slate-700">
                <img
                  src={selectedList[0]?.url}
                  alt="Active pick"
                  className="w-full h-full object-cover"
                />
              </div>
              <div className="min-w-0">
                <span className="text-[10px] uppercase font-bold text-slate-500 block">
                  {wfSpec.multiSelect
                    ? `Selected Ordered Set (${selectedList.length} views) • #1 Anchor:`
                    : `Primary Selected Reference (${resolvedSelection.selectionSourceLabel}):`}
                </span>
                <span className="font-bold text-[#1C2434] dark:text-white truncate block max-w-md">
                  {selectedList[0]?.title || 'Selected Reference'}
                </span>
              </div>
            </div>

            <button
              type="button"
              onClick={handleProceedToApproval}
              className="px-4 py-2 text-xs font-bold text-white bg-emerald-600 hover:bg-emerald-500 rounded-xl shadow-md transition-all flex items-center gap-1.5 self-end sm:self-auto cursor-pointer flex-shrink-0"
            >
              <span>Confirm &amp; Proceed to Image Approval →</span>
            </button>
          </div>
        )}

        {/* 4. Separate Uncertain Candidate Manual Review Section */}
        {!isRunning && uncertainImages.length > 0 && (
          <div className="mt-6 pt-5 border-t border-[#E2E8F0] dark:border-[#1E2C52]" data-testid="uncertain-section">
            <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-2 mb-3">
              <div className="flex items-center gap-2">
                <span className="flex items-center gap-1.5 px-3 py-1 rounded-xl text-xs font-semibold bg-amber-100 dark:bg-amber-950/60 text-amber-800 dark:text-amber-300 border border-amber-300 dark:border-amber-700">
                  <HelpCircle className="w-3.5 h-3.5" />
                  <span>Uncertain Candidates — Manual Inspection ({uncertainImages.length})</span>
                </span>
              </div>
              <span className="text-[11px] text-[#64748B] dark:text-[#8D9CB8]">
                Held out from automatic selection due to unconfirmed identity or conflicting page metadata
              </span>
            </div>

            <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-3 gap-4">
              {uncertainImages.map((img, idx) => {
                const orderIdx = selectedIds.indexOf(img.id);
                return (
                  <CandidateCard
                    key={img.id || `unc-${idx}`}
                    candidate={img}
                    index={idx}
                    mode="UNCERTAIN"
                    isSelected={orderIdx !== -1}
                    selectionOrderIndex={orderIdx}
                    isMultiSelectMode={wfSpec.multiSelect}
                    effectiveViewpoint={viewpointOverrides[img.id]}
                    isManualOverrideEntry={Boolean(overridesById[img.id]?.warning_acknowledged)}
                    onInspect={(cand, m) => setInspectedItem({ candidate: cand, mode: m })}
                    onRequestOverride={handleRequestOverride}
                  />
                );
              })}
            </div>
          </div>
        )}

        {/* 5. Collapsible "View Rejected Images (N)" Button & Hidden-by-Default Gallery */}
        {!isRunning && (
          <div className="mt-6 pt-5 border-t border-[#E2E8F0] dark:border-[#1E2C52]">
            <div className="flex flex-wrap items-center gap-3">
              <button
                type="button"
                data-testid="toggle-rejected-btn"
                onClick={() => setIsRejectedExpanded((prev) => !prev)}
                className="flex items-center gap-2 px-4 py-2 text-xs font-semibold rounded-xl border border-rose-300 dark:border-rose-800 bg-rose-50/70 dark:bg-rose-950/30 text-rose-800 dark:text-rose-300 hover:bg-rose-100 dark:hover:bg-rose-900/40 transition-colors cursor-pointer"
              >
                <XCircle className="w-4 h-4 text-rose-600 dark:text-rose-400" />
                <span>View Rejected Images ({rejectedImages.length})</span>
                {isRejectedExpanded ? <ChevronUp className="w-4 h-4" /> : <ChevronDown className="w-4 h-4" />}
              </button>

              <button
                type="button"
                data-testid="toggle-duplicates-btn"
                onClick={() => setIsDuplicatesExpanded((prev) => !prev)}
                className="flex items-center gap-2 px-4 py-2 text-xs font-semibold rounded-xl border border-slate-300 dark:border-slate-700 bg-slate-50 dark:bg-slate-800/60 text-slate-700 dark:text-slate-300 hover:bg-slate-100 dark:hover:bg-slate-800 transition-colors cursor-pointer"
              >
                <Copy className="w-4 h-4 text-slate-500" />
                <span>View Duplicates &amp; Discovery Drops ({duplicateImages.length + nonDownloadableDiscoveries.length})</span>
                {isDuplicatesExpanded ? <ChevronUp className="w-4 h-4" /> : <ChevronDown className="w-4 h-4" />}
              </button>

              <button
                type="button"
                data-testid="toggle-audit-btn"
                onClick={() => setIsAuditExpanded((prev) => !prev)}
                className="flex items-center gap-2 px-4 py-2 text-xs font-semibold rounded-xl border border-brand-200 dark:border-brand-800 bg-brand-50/60 dark:bg-brand-950/30 text-brand-700 dark:text-brand-300 hover:bg-brand-100/70 transition-colors cursor-pointer"
              >
                <Activity className="w-4 h-4" />
                <span>Research Audit &amp; Queries ({queryLog.length || plannedQueries.length})</span>
                {isAuditExpanded ? <ChevronUp className="w-4 h-4" /> : <ChevronDown className="w-4 h-4" />}
              </button>
            </div>

            {/* Expanded Rejected Gallery */}
            {isRejectedExpanded && (
              <div className="mt-4 p-4 rounded-2xl bg-rose-50/30 dark:bg-rose-950/15 border border-rose-200 dark:border-rose-900/50 space-y-3" data-testid="rejected-gallery">
                <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-2">
                  <span className="text-xs font-bold text-rose-900 dark:text-rose-200">
                    Rejected Candidates Archive ({rejectedImages.length})
                  </span>
                  <span className="text-[11px] text-rose-700 dark:text-rose-300">
                    Automatically excluded from 3D reconstruction (tutorials, screenshots, infographics, logos, wrong models, manuals)
                  </span>
                </div>

                {rejectedImages.length === 0 ? (
                  <p className="text-xs text-[#64748B] dark:text-[#8D9CB8] py-2">
                    No candidates were rejected in this run.
                  </p>
                ) : (
                  <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-3 gap-4">
                    {rejectedImages.map((img, idx) => {
                      const orderIdx = selectedIds.indexOf(img.id);
                      return (
                        <CandidateCard
                          key={img.id || `rej-${idx}`}
                          candidate={img}
                          index={idx}
                          mode="REJECTED"
                          isSelected={orderIdx !== -1}
                          selectionOrderIndex={orderIdx}
                          isMultiSelectMode={wfSpec.multiSelect}
                          effectiveViewpoint={viewpointOverrides[img.id]}
                          isManualOverrideEntry={Boolean(overridesById[img.id]?.warning_acknowledged)}
                          onInspect={(cand, m) => setInspectedItem({ candidate: cand, mode: m })}
                          onRequestOverride={handleRequestOverride}
                        />
                      );
                    })}
                  </div>
                )}
              </div>
            )}

            {/* Expanded Duplicates & Failed/Skipped Discoveries */}
            {isDuplicatesExpanded && (
              <div className="mt-4 p-4 rounded-2xl bg-slate-50 dark:bg-slate-900/50 border border-slate-200 dark:border-slate-800 space-y-4" data-testid="duplicates-panel">
                <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-2">
                  <span className="text-xs font-bold text-[#1C2434] dark:text-white flex items-center gap-1.5">
                    <Database className="w-3.5 h-3.5 text-slate-500" />
                    <span>Duplicate Relationships ({duplicateImages.length}) &amp; Non-Downloaded Records ({nonDownloadableDiscoveries.length})</span>
                  </span>
                  {counts.total_discovered !== undefined && (
                    <span className="text-[11px] font-mono text-slate-600 dark:text-slate-300">
                      Reconciliation: discovered({counts.total_discovered}) + splits({counts.composite_children_added || 0}) = {counts.accounted_total} (delta={counts.reconciliation_delta})
                    </span>
                  )}
                </div>

                {duplicateImages.length > 0 && (
                  <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-3 gap-4">
                    {duplicateImages.map((img, idx) => (
                      <CandidateCard
                        key={img.id || `dup-${idx}`}
                        candidate={img}
                        index={idx}
                        mode="DUPLICATE"
                        isSelected={false}
                        onInspect={(cand, m) => setInspectedItem({ candidate: cand, mode: m })}
                      />
                    ))}
                  </div>
                )}

                {nonDownloadableDiscoveries.length > 0 && (
                  <div className="space-y-1.5">
                    <span className="text-[11px] font-bold uppercase tracking-wider text-slate-500 block">
                      Failed / Budget-Skipped Image Fetches ({nonDownloadableDiscoveries.length})
                    </span>
                    <div className="max-h-56 overflow-y-auto divide-y divide-slate-200 dark:divide-slate-800 border border-slate-200 dark:border-slate-800 rounded-xl bg-white dark:bg-[#0F1832]">
                      {nonDownloadableDiscoveries.map((item, idx) => (
                        <div key={item.id || idx} className="p-2.5 flex items-center justify-between gap-3 text-[11px]">
                          <div className="min-w-0">
                            <span className="font-semibold text-[#1C2434] dark:text-white truncate block">{item.title || item.url}</span>
                            <span className="text-[#64748B] dark:text-[#8D9CB8] truncate block">
                              {item.source_domain} • {item.original_image_url || item.url}
                            </span>
                          </div>
                          <span className="px-2 py-0.5 rounded-md font-mono text-[10px] bg-slate-100 dark:bg-slate-800 text-slate-700 dark:text-slate-300 flex-shrink-0">
                            {item.discovery_status}
                          </span>
                        </div>
                      ))}
                    </div>
                  </div>
                )}

                {duplicateImages.length === 0 && nonDownloadableDiscoveries.length === 0 && (
                  <p className="text-xs text-[#64748B] dark:text-[#8D9CB8]">
                    No suppressed duplicates or failed discovery records recorded.
                  </p>
                )}
              </div>
            )}

            {/* Expanded Research Audit Panel */}
            {isAuditExpanded && (
              <div className="mt-4 p-4 rounded-2xl bg-[#F8FAFC] dark:bg-[#0F1832] border border-[#E2E8F0] dark:border-[#1E2C52] space-y-4 text-xs" data-testid="research-audit-panel">
                <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-2 pb-2 border-b border-[#E2E8F0] dark:border-[#1E2C52]">
                  <span className="font-bold text-[#1C2434] dark:text-white">
                    Research Audit Trail, Search Queries &amp; Validation Services
                  </span>
                  <span className="text-[11px] font-mono text-[#64748B] dark:text-[#8D9CB8]">
                    Duration: {activeProduct?.executionTime || `${activeProduct?.research_duration_sec || 0}s`}
                  </span>
                </div>

                {/* Validation Services State */}
                <div className="grid grid-cols-1 sm:grid-cols-3 gap-2.5">
                  <div className="p-2.5 rounded-xl bg-white dark:bg-[#131E3D] border border-[#E2E8F0] dark:border-[#1E2C52]">
                    <span className="text-[10px] text-[#64748B] dark:text-[#8D9CB8] block">VLM Visual Verification</span>
                    <span className={`font-bold ${validationInfo?.vlm_available ? 'text-emerald-600' : 'text-amber-600 dark:text-amber-400'}`}>
                      {validationInfo?.vlm_available ? `Active (${validationInfo.vlm_provider})` : `Degraded (${validationInfo?.vlm_provider || 'heuristic_offline'})`}
                    </span>
                  </div>
                  <div className="p-2.5 rounded-xl bg-white dark:bg-[#131E3D] border border-[#E2E8F0] dark:border-[#1E2C52]">
                    <span className="text-[10px] text-[#64748B] dark:text-[#8D9CB8] block">DINOv2 Deduplication</span>
                    <span className="font-bold text-[#1C2434] dark:text-white">
                      {validationInfo?.dino_available === false ? 'Unavailable' : 'Active (dinov2_vits14)'}
                    </span>
                  </div>
                  <div className="p-2.5 rounded-xl bg-white dark:bg-[#131E3D] border border-[#E2E8F0] dark:border-[#1E2C52]">
                    <span className="text-[10px] text-[#64748B] dark:text-[#8D9CB8] block">Web Search Engine</span>
                    <span className="font-bold text-[#1C2434] dark:text-white">
                      {validationInfo?.search_available === false ? 'Error / Unavailable' : 'Bing Playwright Harvester'}
                    </span>
                  </div>
                </div>

                {/* Source Portals */}
                {(sources.length > 0 || urls.length > 0) && (
                  <div>
                    <span className="text-[11px] font-bold uppercase tracking-wider text-[#64748B] dark:text-[#8D9CB8] block mb-1.5">
                      Discovered Sources ({sources.length + urls.length})
                    </span>
                    <div className="space-y-1">
                      {sources.map((src, idx) => (
                        <div key={`src-${idx}`} className="flex items-center justify-between p-2 rounded-lg bg-white dark:bg-[#131E3D] border border-[#E2E8F0] dark:border-[#1E2C52] text-[11px]">
                          <span className="font-mono truncate mr-2 text-[#1C2434] dark:text-white">{src.url}</span>
                          <span className="text-[#64748B] dark:text-[#8D9CB8] flex-shrink-0">
                            {src.source_type} • {src.media_count} raw hits
                          </span>
                        </div>
                      ))}
                      {urls.map((u, idx) => (
                        <div key={`rel-${idx}`} className="flex items-center justify-between p-2 rounded-lg bg-white dark:bg-[#131E3D] border border-[#E2E8F0] dark:border-[#1E2C52] text-[11px]">
                          <span className="truncate mr-2 text-[#1C2434] dark:text-white">{u.title || u.url}</span>
                          <a href={u.url} target="_blank" rel="noreferrer" className="text-brand-600 dark:text-brand-400 hover:underline flex items-center gap-1 flex-shrink-0">
                            <span>Open</span>
                            <ExternalLink className="w-3 h-3" />
                          </a>
                        </div>
                      ))}
                    </div>
                  </div>
                )}

                {/* Executed Queries Table */}
                <div>
                  <span className="text-[11px] font-bold uppercase tracking-wider text-[#64748B] dark:text-[#8D9CB8] block mb-1.5">
                    {queryLog.length > 0 ? `Executed Search Queries (${queryLog.length})` : `Planned Search Queries (${plannedQueries.length})`}
                  </span>
                  <div className="max-h-64 overflow-y-auto rounded-xl border border-[#E2E8F0] dark:border-[#1E2C52] bg-white dark:bg-[#131E3D] divide-y divide-[#E2E8F0] dark:divide-[#1E2C52]">
                    {(queryLog.length > 0 ? queryLog : plannedQueries).map((q, idx) => (
                      <div key={idx} className="p-2.5 flex flex-col sm:flex-row sm:items-center justify-between gap-2 text-[11px]">
                        <div className="min-w-0">
                          <span className="font-mono text-[#1C2434] dark:text-white break-all">{q.query}</span>
                          <span className="text-[10px] text-[#64748B] dark:text-[#8D9CB8] block">
                            Pass {q.pass_stage} • {q.query_family}{q.is_unquoted_retry ? ` • Unquoted retry from ${q.original_query}` : ''}
                          </span>
                        </div>
                        <div className="flex items-center gap-2 font-mono text-[10px] flex-shrink-0">
                          {q.raw_results_found !== undefined && (
                            <span className="px-2 py-0.5 rounded bg-slate-100 dark:bg-slate-800 text-slate-700 dark:text-slate-300">
                              hits: {q.raw_results_found} (uniq: {q.unique_added ?? q.raw_results_found})
                            </span>
                          )}
                          {q.duration_ms !== undefined && (
                            <span className="text-[#64748B] dark:text-[#8D9CB8]">{q.duration_ms}ms</span>
                          )}
                          {q.status && (
                            <span className={`px-1.5 py-0.5 rounded font-bold ${q.status === 'error' ? 'bg-rose-100 text-rose-700' : q.status === 'ok' ? 'bg-emerald-100 text-emerald-700' : 'bg-slate-100 text-slate-600'}`}>
                              {q.status}
                            </span>
                          )}
                        </div>
                      </div>
                    ))}
                  </div>
                </div>
              </div>
            )}
          </div>
        )}

        {/* 6. Final Input Confirmation Summary (Exact Downstream Payload Preview & Reorder/Viewpoint Controls) */}
        {!isRunning && (
          <div
            data-testid="final-input-summary"
            className="mt-6 p-5 rounded-2xl bg-[#F8FAFC] dark:bg-[#0F1832] border-2 border-[#CBD5E1] dark:border-[#1E2C52] space-y-4"
          >
            <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-2 pb-3 border-b border-[#E2E8F0] dark:border-[#1E2C52]">
              <div>
                <h2 className="text-sm font-bold text-[#1C2434] dark:text-white flex items-center gap-2">
                  <ShieldCheck className="w-4 h-4 text-emerald-600" />
                  <span>Final Input Confirmation Summary</span>
                </h2>
                <p className="text-[11px] text-[#64748B] dark:text-[#8D9CB8]">
                  Intended Workflow: <strong className="text-[#1C2434] dark:text-white">{wfSpec.label}</strong> • Source:{' '}
                  <strong className="text-indigo-600 dark:text-indigo-400">{resolvedSelection.selectionSourceLabel}</strong>
                </p>
              </div>
              <span className="px-2.5 py-1 rounded-lg bg-white dark:bg-[#131E3D] border border-[#E2E8F0] dark:border-[#1E2C52] font-mono text-[11px] font-semibold text-[#1C2434] dark:text-white">
                {selectedList.length} / {wfSpec.maxSelect} Selected Reference{wfSpec.maxSelect > 1 ? 's' : ''}
              </span>
            </div>

            {mvReadiness && (
              <div
                data-testid="multiview-readiness-banner"
                className={`p-3 rounded-xl border text-xs space-y-1 ${
                  mvReadiness.readiness_status === 'READY'
                    ? 'bg-emerald-50/70 dark:bg-emerald-950/30 border-emerald-300 dark:border-emerald-800 text-emerald-900 dark:text-emerald-200'
                    : mvReadiness.readiness_status === 'READY_WITH_WARNING'
                    ? 'bg-amber-50/70 dark:bg-amber-950/30 border-amber-300 dark:border-amber-800 text-amber-900 dark:text-amber-200'
                    : 'bg-rose-50/70 dark:bg-rose-950/30 border-rose-300 dark:border-rose-800 text-rose-900 dark:text-rose-200'
                }`}
              >
                <div className="flex items-center justify-between gap-2 font-bold">
                  <span>Multi-View Set Readiness: {mvReadiness.readiness_status}</span>
                  {mvReadiness.current_viewpoints?.length > 0 && (
                    <span className="font-mono text-[10px]">
                      Slots: {mvReadiness.current_viewpoints.map((v) => v.canonical_slot || 'UNKNOWN').join(' + ')}
                    </span>
                  )}
                </div>
                <p className="text-[11px]">{mvReadiness.summary_message}</p>
                {mvReadiness.missing_slots?.length > 0 && (
                  <p className="text-[11px] font-semibold">
                    Missing required viewpoints: {mvReadiness.missing_slots.join(', ')}
                  </p>
                )}
              </div>
            )}

            {selectedList.length === 0 ? (
              <div className="p-4 rounded-xl bg-amber-50/70 dark:bg-amber-950/30 border border-amber-300 dark:border-amber-800 text-xs text-amber-900 dark:text-amber-200 flex flex-wrap items-center justify-between gap-2">
                <span>No reference image is currently selected. Select a candidate above, upload an image, or reset to the AI recommendation.</span>
                {aiRecommendation.recommended_ids.length > 0 && (
                  <button
                    type="button"
                    onClick={handleResetToAiClick}
                    className="px-3 py-1.5 rounded-lg bg-amber-600 text-white font-semibold text-[11px] cursor-pointer"
                  >
                    Reset to AI Recommendation
                  </button>
                )}
              </div>
            ) : (
              <div className="space-y-2">
                {selectedList.map((sel, idx) => (
                  <div
                    key={sel.id || idx}
                    data-testid={`selected-summary-row-${idx}`}
                    className="p-3 rounded-xl bg-white dark:bg-[#131E3D] border border-[#E2E8F0] dark:border-[#1E2C52] flex flex-col md:flex-row md:items-center justify-between gap-3 text-xs"
                  >
                    <div className="flex items-center gap-3 min-w-0">
                      <span className="px-2 py-1 rounded-lg font-mono text-[11px] font-bold bg-emerald-100 dark:bg-emerald-950/60 text-emerald-800 dark:text-emerald-300 flex-shrink-0">
                        #{idx + 1}{idx === 0 ? ' Primary' : ''}
                      </span>
                      <img
                        src={sel.url}
                        alt={sel.title}
                        className="w-12 h-12 rounded-lg object-contain bg-[#F8FAFC] dark:bg-[#0B1120] border border-[#E2E8F0] dark:border-[#1E2C52] flex-shrink-0"
                      />
                      <div className="min-w-0 space-y-0.5">
                        <p className="font-bold text-[#1C2434] dark:text-white truncate max-w-md">{sel.title}</p>
                        <div className="flex flex-wrap items-center gap-1.5 text-[10px]">
                          <span className="font-mono text-[#64748B] dark:text-[#8D9CB8]">ID: {sel.id}</span>
                          <span className="px-1.5 py-0.5 rounded bg-slate-100 dark:bg-slate-800 text-slate-700 dark:text-slate-300 font-semibold">
                            Orig Status: {sel.original_validation_status || sel.validation_status}
                          </span>
                          {sel.manual_override_confirmed && (
                            <span className="px-1.5 py-0.5 rounded bg-purple-100 dark:bg-purple-950/60 text-purple-800 dark:text-purple-200 font-bold">
                              Manual Override ({sel.override_reason})
                            </span>
                          )}
                          {sel.manual_viewpoint_corrected && (
                            <span className="px-1.5 py-0.5 rounded bg-sky-100 dark:bg-sky-950/60 text-sky-800 dark:text-sky-200 font-semibold">
                              Viewpoint Edited (was {sel.original_viewpoint})
                            </span>
                          )}
                        </div>
                      </div>
                    </div>

                    <div className="flex flex-wrap items-center gap-2 flex-shrink-0">
                      <label className="flex items-center gap-1.5 text-[11px] text-[#64748B] dark:text-[#8D9CB8]">
                        <span>Viewpoint:</span>
                        <select
                          data-testid="summary-viewpoint-select"
                          value={VIEWPOINT_OPTIONS.includes(sel.verified_viewpoint) ? sel.verified_viewpoint : 'UNKNOWN'}
                          onChange={(e) => handleViewpointChange(sel.id, e.target.value)}
                          className="px-2 py-1 rounded-lg text-[11px] font-semibold bg-[#F8FAFC] dark:bg-[#0F1832] border border-[#CBD5E1] dark:border-[#1E2C52] text-[#1C2434] dark:text-white"
                        >
                          {VIEWPOINT_OPTIONS.map((vp) => (
                            <option key={vp} value={vp}>
                              {vp}
                            </option>
                          ))}
                        </select>
                      </label>

                      {selectedList.length > 1 && (
                        <div className="inline-flex items-center gap-1">
                          <button
                            type="button"
                            data-testid={`move-up-btn-${idx}`}
                            disabled={idx === 0}
                            onClick={() => handleMoveSelection(sel.id, 'up')}
                            className="p-1.5 rounded-lg border border-[#CBD5E1] dark:border-[#1E2C52] disabled:opacity-40 cursor-pointer hover:bg-slate-100 dark:hover:bg-slate-800"
                            title="Move earlier in order"
                          >
                            <ArrowUp className="w-3.5 h-3.5" />
                          </button>
                          <button
                            type="button"
                            data-testid={`move-down-btn-${idx}`}
                            disabled={idx === selectedList.length - 1}
                            onClick={() => handleMoveSelection(sel.id, 'down')}
                            className="p-1.5 rounded-lg border border-[#CBD5E1] dark:border-[#1E2C52] disabled:opacity-40 cursor-pointer hover:bg-slate-100 dark:hover:bg-slate-800"
                            title="Move later in order"
                          >
                            <ArrowDown className="w-3.5 h-3.5" />
                          </button>
                        </div>
                      )}

                      <button
                        type="button"
                        data-testid={`deselect-summary-btn-${idx}`}
                        onClick={() => {
                          const removingPrimary = idx === 0;
                          const execRemove = () => {
                            applyUserSelectionUpdate(activeProduct?.id, (prevSel) => ({
                              ...prevSel,
                              is_manual_override: true,
                              accepted_ai_recommendation: false,
                              selected_ids: selectedIds.filter((x) => x !== sel.id),
                              selection_source: 'manual_selection'
                            }), { clearDownstream: removingPrimary });
                          };
                          if (removingPrimary && downstreamExists) {
                            runWithDownstreamWarning(
                              'Deselecting the primary reference clears downstream prepared/3D outputs.',
                              execRemove
                            );
                          } else {
                            execRemove();
                          }
                        }}
                        className="px-2 py-1 rounded-lg text-[11px] font-semibold text-rose-600 bg-rose-50 dark:bg-rose-950/40 border border-rose-200 dark:border-rose-800 hover:bg-rose-100 cursor-pointer"
                        title="Remove from selection"
                      >
                        Deselect
                      </button>
                    </div>
                  </div>
                ))}
              </div>
            )}
          </div>
        )}

        {/* Footer Navigation */}
        <div className="flex items-center justify-between pt-5 mt-5 border-t border-[#E2E8F0] dark:border-[#1E2C52]">
          <button
            type="button"
            onClick={() => setCurrentStage(0)}
            className="flex items-center gap-2 px-4 py-2 text-xs font-semibold text-[#64748B] dark:text-[#8D9CB8] bg-white dark:bg-[#131E3D] hover:bg-[#F1F5F9] dark:hover:bg-[#172449] border border-[#CBD5E1] dark:border-[#1E2C52] rounded-xl transition-colors cursor-pointer"
          >
            <ArrowLeft className="w-3.5 h-3.5" />
            <span>Back to Input</span>
          </button>

          <button
            type="button"
            data-testid="proceed-stage2-btn"
            onClick={handleProceedToApproval}
            disabled={selectedList.length === 0 || isRunning}
            className="flex items-center gap-2 px-6 py-2.5 text-xs font-semibold text-white bg-brand-500 hover:bg-brand-600 disabled:bg-slate-400 dark:disabled:bg-slate-700 disabled:cursor-not-allowed rounded-xl shadow-md shadow-brand-500/25 transition-all cursor-pointer"
          >
            <span>
              {wfSpec.multiSelect
                ? `Confirm ${selectedList.length} Views & Proceed to Image Approval (Stage 2)`
                : 'Confirm Selection & Proceed to Image Approval (Stage 2)'}
            </span>
            <ArrowRight className="w-3.5 h-3.5" />
          </button>
        </div>
      </div>

      {/* Full-Size Inspection Lightbox */}
      <ImageInspectModal
        inspection={inspectedItem}
        effectiveViewpoint={inspectedItem ? viewpointOverrides[inspectedItem.candidate?.id] : null}
        onChangeViewpoint={handleViewpointChange}
        onRequestOverride={handleRequestOverride}
        onClose={() => setInspectedItem(null)}
      />

      {/* Explicit Validation Warning Modal for Rejected / Uncertain Override */}
      <OverrideWarningModal
        pendingOverride={pendingOverride}
        onConfirm={handleConfirmOverride}
        onCancel={() => setPendingOverride(null)}
      />

      {/* Downstream Invalidation Warning Modal */}
      <DownstreamInvalidationModal
        pendingAction={pendingInvalidation}
        onConfirm={() => {
          const fn = pendingInvalidation?.execute;
          setPendingInvalidation(null);
          if (fn) fn();
        }}
        onCancel={() => setPendingInvalidation(null)}
      />

      {/* Sticky Quick Continue Button */}
      {selectedList.length > 0 && !isRunning && (
        <div className="fixed bottom-6 right-6 z-40">
          <button
            type="button"
            onClick={handleProceedToApproval}
            className="group relative flex items-center h-12 rounded-full bg-brand-500 hover:bg-brand-600 text-white shadow-xl shadow-brand-500/30 border border-white/20 backdrop-blur-md transition-all duration-300 ease-out hover:shadow-2xl hover:scale-105 active:scale-95 cursor-pointer ring-2 ring-brand-500/20"
            title="Confirm selection and proceed to Image Approval (Stage 2)"
          >
            <div className="flex items-center justify-center w-12 h-12 flex-shrink-0 relative">
              <ArrowRight className="w-5 h-5 transition-transform duration-300 group-hover:translate-x-0.5" />
              <span className="absolute top-2.5 right-2.5 w-2 h-2 rounded-full bg-emerald-400 ring-2 ring-brand-500 animate-pulse"></span>
            </div>
            <div className="max-w-0 overflow-hidden whitespace-nowrap opacity-0 group-hover:max-w-xs group-hover:opacity-100 group-hover:pr-5 transition-all duration-300 ease-out">
              <span className="text-xs font-bold tracking-wide">
                Proceed to Image Approval (Stage 2) →
              </span>
            </div>
          </button>
        </div>
      )}
    </div>
  );
}
