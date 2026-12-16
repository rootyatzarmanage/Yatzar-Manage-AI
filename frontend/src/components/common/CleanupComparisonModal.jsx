import React from 'react';
import { X, Sparkles, Scissors, Image as ImageIcon, CheckCircle2, Info, ArrowRight } from 'lucide-react';
import { resolveAssetUrl as resolveImageUrl } from '../../utils/urlUtils';

function formatDims(sizeArr) {
  if (!Array.isArray(sizeArr) || sizeArr.length !== 2) return null;
  return `${sizeArr[0]}×${sizeArr[1]}`;
}

export default function CleanupComparisonModal({
  isOpen,
  onClose,
  title = 'Finalized Input & Image Cleanup Inspection',
  workflowLabel = '',
  productName = '',
  finalizedReferences = [],
  cleanupComparisons = [],
}) {
  if (!isOpen) return null;

  const items = Array.isArray(cleanupComparisons) ? cleanupComparisons.filter(Boolean) : [];
  const refs = Array.isArray(finalizedReferences) ? finalizedReferences.filter(Boolean) : [];

  return (
    <div
      className="fixed inset-0 z-50 bg-black/65 backdrop-blur-xs flex items-center justify-center p-4"
      onClick={onClose}
    >
      <div
        className="bg-white dark:bg-[#131E3D] border border-[#E2E8F0] dark:border-[#1E2C52] rounded-2xl max-w-5xl w-full max-h-[88vh] flex flex-col shadow-2xl"
        onClick={(e) => e.stopPropagation()}
      >
        {/* Header */}
        <div className="px-6 py-4 border-b border-[#E2E8F0] dark:border-[#1E2C52] flex items-center justify-between gap-3">
          <div className="flex items-center gap-3 min-w-0">
            <div className="w-9 h-9 rounded-xl bg-indigo-500/10 text-indigo-600 dark:text-indigo-400 flex items-center justify-center flex-shrink-0">
              <Scissors className="w-4 h-4" />
            </div>
            <div className="min-w-0">
              <div className="flex items-center gap-2 flex-wrap">
                <h3 className="text-base font-bold text-[#1C2434] dark:text-white truncate">{title}</h3>
                {workflowLabel && (
                  <span className="px-2 py-0.5 rounded-md bg-indigo-500/10 text-indigo-600 dark:text-indigo-400 text-[10px] font-bold">
                    {workflowLabel}
                  </span>
                )}
              </div>
              <p className="text-xs text-[#64748B] dark:text-[#94A3B8] truncate">
                {productName || 'Product Asset'} • Finalized reference, text/fragment removal &amp; fine crop verification
              </p>
            </div>
          </div>
          <button
            type="button"
            onClick={onClose}
            className="p-2 rounded-xl bg-[#F1F5F9] dark:bg-[#172449] text-[#475569] dark:text-[#CBD5E1] hover:bg-rose-500 hover:text-white transition-colors cursor-pointer"
          >
            <X className="w-4 h-4" />
          </button>
        </div>

        {/* Body */}
        <div className="p-6 overflow-y-auto flex-1 space-y-5">
          {/* Finalized Reference Banner */}
          {refs.length > 0 && (
            <div className="rounded-2xl border border-indigo-200 dark:border-indigo-900/60 bg-indigo-50/50 dark:bg-indigo-950/20 p-3.5 space-y-2.5">
              <div className="flex items-center gap-2">
                <CheckCircle2 className="w-4 h-4 text-indigo-600 dark:text-indigo-400" />
                <span className="text-xs font-bold text-[#1C2434] dark:text-white">
                  Finalized Reference Image(s) Selected for This Stage ({refs.length})
                </span>
              </div>
              <div className="grid grid-cols-1 sm:grid-cols-2 md:grid-cols-4 gap-2.5">
                {refs.map((ref, idx) => (
                  <div
                    key={ref.id || ref.url || idx}
                    className="flex items-center gap-2.5 rounded-xl border border-indigo-200 dark:border-indigo-800/60 bg-white dark:bg-[#131E3D] p-2"
                  >
                    <div className="w-12 h-12 rounded-lg bg-[#F8FAFC] dark:bg-[#0B1120] border border-[#E2E8F0] dark:border-[#1E2C52] flex items-center justify-center overflow-hidden flex-shrink-0">
                      {ref.url ? (
                        <img
                          src={resolveImageUrl(ref.url)}
                          alt={ref.title || `Ref ${idx + 1}`}
                          className="w-full h-full object-contain"
                        />
                      ) : (
                        <ImageIcon className="w-4 h-4 text-[#94A3B8]" />
                      )}
                    </div>
                    <div className="min-w-0 flex-1">
                      <p className="text-[11px] font-bold text-[#1C2434] dark:text-white truncate">
                        #{idx + 1} • {ref.verified_viewpoint || ref.viewpoint || ref.view || ref.angle || 'Reference'}
                      </p>
                      <p className="text-[10px] text-[#64748B] dark:text-[#94A3B8] truncate">
                        {ref.title || ref.source || ref.id || 'Selected Reference'}
                      </p>
                    </div>
                  </div>
                ))}
              </div>
            </div>
          )}

          {/* Before / After Cleanup Comparisons */}
          {items.length === 0 ? (
            <div className="rounded-2xl border border-dashed border-[#CBD5E1] dark:border-[#1E2C52] bg-[#F8FAFC] dark:bg-[#0B1120] p-8 text-center space-y-2">
              <Info className="w-6 h-6 text-slate-400 mx-auto" />
              <p className="text-xs font-semibold text-[#1C2434] dark:text-white">
                Before / After cleanup snapshots were not captured for this earlier run.
              </p>
              <p className="text-[11px] text-[#64748B] dark:text-[#94A3B8] max-w-md mx-auto">
                Re-run this workflow stage to capture side-by-side raw input vs. background-removed, overlay-text-stripped, tightly cropped comparison frames.
              </p>
            </div>
          ) : (
            <div className="space-y-4">
              {items.map((item, idx) => {
                const san = item.sanitization || {};
                const origDims = formatDims(item.original_size);
                const cleanDims = formatDims(item.cleaned_size);
                const bbox = Array.isArray(item.crop_bbox) && item.crop_bbox.length === 4 ? item.crop_bbox : null;
                const removedCount = Number(san.removed_count || 0);
                const removedWords = Number(san.removed_word_components || 0);
                const removedFrags = Number(san.removed_fragments || 0);
                const beforeSrc = resolveImageUrl(item.before_url || item.before_canonical_url || '');
                const afterSrc = resolveImageUrl(item.after_url || item.after_canonical_url || '');

                return (
                  <div
                    key={item.before_canonical_url || item.after_canonical_url || idx}
                    className="rounded-2xl border border-[#E2E8F0] dark:border-[#1E2C52] bg-[#F8FAFC] dark:bg-[#0B1120] p-4 space-y-3"
                  >
                    <div className="flex flex-wrap items-center justify-between gap-2">
                      <div className="flex items-center gap-2">
                        <span className="px-2 py-0.5 rounded-md text-[10px] font-mono font-bold bg-indigo-500/10 text-indigo-600 dark:text-indigo-400">
                          {item.label || item.stage || `Cleanup Frame #${idx + 1}`}
                        </span>
                        {item.segmented_by_rembg && (
                          <span className="px-2 py-0.5 rounded-md text-[10px] font-semibold bg-emerald-50 dark:bg-emerald-950/40 text-emerald-700 dark:text-emerald-300 border border-emerald-200 dark:border-emerald-800/60">
                            Background Isolated (rembg)
                          </span>
                        )}
                        {removedCount > 0 ? (
                          <span className="px-2 py-0.5 rounded-md text-[10px] font-semibold bg-amber-50 dark:bg-amber-950/40 text-amber-700 dark:text-amber-300 border border-amber-200 dark:border-amber-800/60">
                            Stripped {removedWords} word/line + {removedFrags} fragment(s)
                          </span>
                        ) : (
                          <span className="px-2 py-0.5 rounded-md text-[10px] font-semibold bg-slate-100 dark:bg-slate-800 text-slate-600 dark:text-slate-300">
                            Foreground Clean
                          </span>
                        )}
                      </div>
                      {bbox && (
                        <span className="text-[10px] font-mono text-[#64748B] dark:text-[#94A3B8]">
                          Fine Crop BBox: [{bbox.join(', ')}]
                        </span>
                      )}
                    </div>

                    <div className="grid grid-cols-1 md:grid-cols-2 gap-4 items-stretch">
                      {/* Before Cleanup */}
                      <div className="rounded-xl border border-[#E2E8F0] dark:border-[#1E2C52] bg-white dark:bg-[#131E3D] p-3 flex flex-col">
                        <div className="flex items-center justify-between mb-2">
                          <span className="text-[11px] font-bold text-[#1C2434] dark:text-white">
                            Before Cleanup (Raw Stage Input)
                          </span>
                          {origDims && (
                            <span className="text-[10px] font-mono text-[#64748B] dark:text-[#94A3B8]">
                              {origDims} px
                            </span>
                          )}
                        </div>
                        <div className="flex-1 min-h-[220px] max-h-[280px] rounded-lg bg-[#F1F5F9] dark:bg-[#0B1120] border border-[#E2E8F0]/70 dark:border-[#1E2C52] flex items-center justify-center overflow-hidden p-2">
                          {beforeSrc ? (
                            <img src={beforeSrc} alt="Before cleanup" className="max-w-full max-h-[260px] object-contain" />
                          ) : (
                            <span className="text-xs text-slate-400">Raw image unavailable</span>
                          )}
                        </div>
                      </div>

                      {/* After Cleanup */}
                      <div className="rounded-xl border border-emerald-200 dark:border-emerald-900/60 bg-white dark:bg-[#131E3D] p-3 flex flex-col">
                        <div className="flex items-center justify-between mb-2">
                          <span className="text-[11px] font-bold text-emerald-700 dark:text-emerald-300 flex items-center gap-1">
                            <Sparkles className="w-3.5 h-3.5" />
                            <span>After Cleanup (Text/Fragments Stripped &amp; Fine-Cropped)</span>
                          </span>
                          {cleanDims && (
                            <span className="text-[10px] font-mono text-emerald-700 dark:text-emerald-300">
                              {cleanDims} px
                            </span>
                          )}
                        </div>
                        <div
                          className="flex-1 min-h-[220px] max-h-[280px] rounded-lg border border-emerald-200/70 dark:border-emerald-800/50 flex items-center justify-center overflow-hidden p-2"
                          style={{
                            backgroundImage:
                              'linear-gradient(45deg, rgba(148,163,184,0.14) 25%, transparent 25%), linear-gradient(-45deg, rgba(148,163,184,0.14) 25%, transparent 25%), linear-gradient(45deg, transparent 75%, rgba(148,163,184,0.14) 75%), linear-gradient(-45deg, transparent 75%, rgba(148,163,184,0.14) 75%)',
                            backgroundSize: '16px 16px',
                            backgroundPosition: '0 0, 0 8px, 8px -8px, -8px 0px',
                          }}
                        >
                          {afterSrc ? (
                            <img src={afterSrc} alt="After cleanup" className="max-w-full max-h-[260px] object-contain" />
                          ) : (
                            <span className="text-xs text-slate-400">Cleaned image unavailable</span>
                          )}
                        </div>
                      </div>
                    </div>

                    {san.notes && (
                      <div className="flex items-center gap-2 text-[11px] text-[#475569] dark:text-[#94A3B8] pt-1">
                        <ArrowRight className="w-3.5 h-3.5 text-brand-500 flex-shrink-0" />
                        <span>{san.notes}</span>
                      </div>
                    )}
                  </div>
                );
              })}
            </div>
          )}
        </div>
      </div>
    </div>
  );
}
