import React, { useState, useEffect } from 'react';
import { Crop, X, Sliders, RotateCcw, Check, Info } from 'lucide-react';

export default function ManualCropModal({ isOpen, onClose, candidate, onApplyCrop, isApplying }) {
  // Percentage bounds (0 to 100)
  const [cropBounds, setCropBounds] = useState({
    left: 10,
    top: 10,
    right: 90,
    bottom: 90
  });

  const [naturalDimensions, setNaturalDimensions] = useState({ width: 800, height: 800 });
  const [trackedCandidateUrl, setTrackedCandidateUrl] = useState(isOpen ? (candidate?.url || '') : '');

  const activeKey = isOpen ? (candidate?.url || '') : '';
  if (activeKey && activeKey !== trackedCandidateUrl) {
    setTrackedCandidateUrl(activeKey);
    setCropBounds({ left: 10, top: 10, right: 90, bottom: 90 });
    setNaturalDimensions({ width: 800, height: 800 });
  }

  useEffect(() => {
    if (!isOpen) return undefined;
    const onKeyDown = (e) => {
      if (e.key === 'Escape' && !isApplying) onClose();
    };
    window.addEventListener('keydown', onKeyDown);
    return () => window.removeEventListener('keydown', onKeyDown);
  }, [isOpen, isApplying, onClose]);

  if (!isOpen || !candidate) return null;

  // Measure natural dimensions when image loads
  const handleImageLoad = (e) => {
    const { naturalWidth, naturalHeight } = e.target;
    if (naturalWidth && naturalHeight) {
      setNaturalDimensions({ width: naturalWidth, height: naturalHeight });
    }
  };

  // Convert percentages to exact pixel coordinates
  const pixelCrop = {
    x: Math.round((cropBounds.left / 100) * naturalDimensions.width),
    y: Math.round((cropBounds.top / 100) * naturalDimensions.height),
    width: Math.round(((cropBounds.right - cropBounds.left) / 100) * naturalDimensions.width),
    height: Math.round(((cropBounds.bottom - cropBounds.top) / 100) * naturalDimensions.height)
  };

  const handleApply = () => {
    onApplyCrop(pixelCrop);
  };

  const handlePreset = (preset) => {
    if (preset === 'tight') {
      setCropBounds({ left: 10, top: 10, right: 90, bottom: 90 });
    } else if (preset === 'square') {
      setCropBounds({ left: 15, top: 15, right: 85, bottom: 85 });
    } else if (preset === 'wide') {
      setCropBounds({ left: 5, top: 15, right: 95, bottom: 85 });
    } else if (preset === 'full') {
      setCropBounds({ left: 0, top: 0, right: 100, bottom: 100 });
    }
  };

  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center p-4 bg-black/80 backdrop-blur-sm animate-fade-in">
      <div className="tailadmin-card bg-white dark:bg-[#131E3D] max-w-4xl w-full max-h-[92vh] flex flex-col rounded-3xl shadow-2xl border border-[#E2E8F0] dark:border-[#1E2C52] overflow-hidden">
        {/* Modal Header */}
        <div className="p-5 border-b border-[#E2E8F0] dark:border-[#1E2C52] flex items-center justify-between bg-slate-50/50 dark:bg-[#0F1832]/50">
          <div className="flex items-center gap-3">
            <div className="w-9 h-9 rounded-xl bg-amber-500/10 dark:bg-amber-500/20 flex items-center justify-center text-amber-600 dark:text-amber-400">
              <Crop className="w-5 h-5" />
            </div>
            <div>
              <div className="flex items-center gap-2">
                <h2 className="text-sm font-bold text-[#1C2434] dark:text-white">
                  Manual Image Adjustment (Framing & Crop)
                </h2>
                <span className="px-2 py-0.5 rounded text-[10px] font-bold uppercase tracking-wider bg-amber-500/15 text-amber-700 dark:text-amber-400 border border-amber-500/30">
                  MANUAL • OPTIONAL
                </span>
              </div>
              <p className="text-xs text-[#64748B] dark:text-[#8D9CB8]">
                This adjustment requires human intervention and is not part of the fully automated pipeline. Original reference remains immutable.
              </p>
            </div>
          </div>
          <button
            onClick={onClose}
            disabled={isApplying}
            className="p-1.5 rounded-lg text-slate-400 hover:text-slate-600 dark:hover:text-slate-200 hover:bg-slate-100 dark:hover:bg-slate-800 transition-colors"
          >
            <X className="w-5 h-5" />
          </button>
        </div>

        {/* Modal Body */}
        <div className="p-6 overflow-y-auto space-y-6 flex-1">
          {/* Preset Buttons */}
          <div className="flex flex-wrap items-center justify-between gap-3 p-3 rounded-xl bg-[#F8FAFC] dark:bg-[#0F1832] border border-[#E2E8F0] dark:border-[#1E2C52]">
            <span className="text-xs font-semibold text-[#1C2434] dark:text-white flex items-center gap-1.5">
              <Sliders className="w-3.5 h-3.5 text-brand-500" /> Presets:
            </span>
            <div className="flex flex-wrap items-center gap-2">
              <button
                type="button"
                onClick={() => handlePreset('tight')}
                className="px-2.5 py-1 rounded-md text-xs font-medium bg-white dark:bg-[#1E2C52] text-slate-700 dark:text-slate-200 border border-slate-200 dark:border-slate-700 hover:border-brand-500 transition-colors"
              >
                Tight Product (80%)
              </button>
              <button
                type="button"
                onClick={() => handlePreset('square')}
                className="px-2.5 py-1 rounded-md text-xs font-medium bg-white dark:bg-[#1E2C52] text-slate-700 dark:text-slate-200 border border-slate-200 dark:border-slate-700 hover:border-brand-500 transition-colors"
              >
                Centered Square 1:1
              </button>
              <button
                type="button"
                onClick={() => handlePreset('wide')}
                className="px-2.5 py-1 rounded-md text-xs font-medium bg-white dark:bg-[#1E2C52] text-slate-700 dark:text-slate-200 border border-slate-200 dark:border-slate-700 hover:border-brand-500 transition-colors"
              >
                Wide (4:3)
              </button>
              <button
                type="button"
                onClick={() => handlePreset('full')}
                className="px-2.5 py-1 rounded-md text-xs font-medium bg-white dark:bg-[#1E2C52] text-slate-700 dark:text-slate-200 border border-slate-200 dark:border-slate-700 hover:border-brand-500 transition-colors flex items-center gap-1"
              >
                <RotateCcw className="w-3 h-3" /> Full Frame
              </button>
            </div>
          </div>

          {/* Interactive Crop Grid & Preview */}
          <div className="grid grid-cols-1 md:grid-cols-2 gap-6 items-center">
            {/* Left: Original with Interactive Visual Crop Overlay */}
            <div className="space-y-2">
              <div className="flex items-center justify-between text-xs font-semibold text-[#1C2434] dark:text-white">
                <span>Crop Framing Boundary</span>
                <span className="font-mono text-[11px] text-[#64748B] dark:text-[#8D9CB8]">
                  Source: {naturalDimensions.width} × {naturalDimensions.height} px
                </span>
              </div>
              <div className="relative aspect-4/3 rounded-2xl overflow-hidden bg-slate-950 border border-[#E2E8F0] dark:border-[#1E2C52] flex items-center justify-center p-2 select-none">
                <img
                  src={candidate.url}
                  alt="Crop Framing"
                  onLoad={handleImageLoad}
                  className="w-full h-full object-contain pointer-events-none"
                />

                {/* Simulated Crop Shroud Overlay */}
                <div
                  className="absolute border-2 border-dashed border-amber-400 bg-amber-500/15 pointer-events-none transition-all duration-150"
                  style={{
                    left: `${cropBounds.left}%`,
                    top: `${cropBounds.top}%`,
                    right: `${100 - cropBounds.right}%`,
                    bottom: `${100 - cropBounds.bottom}%`
                  }}
                >
                  <div className="absolute top-1 left-1.5 px-1.5 py-0.5 rounded text-[10px] font-mono font-bold bg-black/80 text-amber-300">
                    {pixelCrop.width} × {pixelCrop.height} px
                  </div>
                </div>
              </div>
            </div>

            {/* Right: Coordinate Sliders & Real-Time Parameter Feedback */}
            <div className="space-y-4 p-5 rounded-2xl bg-[#F8FAFC] dark:bg-[#0F1832] border border-[#E2E8F0] dark:border-[#1E2C52]">
              <h3 className="text-xs font-bold uppercase tracking-wider text-[#64748B] dark:text-[#8D9CB8]">
                Precision Boundary Sliders
              </h3>

              <div className="space-y-3 text-xs">
                <div>
                  <div className="flex justify-between font-medium text-slate-700 dark:text-slate-300 mb-1">
                    <span>Left Margin</span>
                    <span className="font-mono">{cropBounds.left}% ({pixelCrop.x} px)</span>
                  </div>
                  <input
                    type="range"
                    min="0"
                    max={cropBounds.right - 10}
                    value={cropBounds.left}
                    onChange={(e) => setCropBounds({ ...cropBounds, left: Number(e.target.value) })}
                    className="w-full accent-amber-500 cursor-pointer"
                  />
                </div>

                <div>
                  <div className="flex justify-between font-medium text-slate-700 dark:text-slate-300 mb-1">
                    <span>Right Margin</span>
                    <span className="font-mono">{cropBounds.right}% ({pixelCrop.x + pixelCrop.width} px)</span>
                  </div>
                  <input
                    type="range"
                    min={cropBounds.left + 10}
                    max="100"
                    value={cropBounds.right}
                    onChange={(e) => setCropBounds({ ...cropBounds, right: Number(e.target.value) })}
                    className="w-full accent-amber-500 cursor-pointer"
                  />
                </div>

                <div>
                  <div className="flex justify-between font-medium text-slate-700 dark:text-slate-300 mb-1">
                    <span>Top Margin</span>
                    <span className="font-mono">{cropBounds.top}% ({pixelCrop.y} px)</span>
                  </div>
                  <input
                    type="range"
                    min="0"
                    max={cropBounds.bottom - 10}
                    value={cropBounds.top}
                    onChange={(e) => setCropBounds({ ...cropBounds, top: Number(e.target.value) })}
                    className="w-full accent-amber-500 cursor-pointer"
                  />
                </div>

                <div>
                  <div className="flex justify-between font-medium text-slate-700 dark:text-slate-300 mb-1">
                    <span>Bottom Margin</span>
                    <span className="font-mono">{cropBounds.bottom}% ({pixelCrop.y + pixelCrop.height} px)</span>
                  </div>
                  <input
                    type="range"
                    min={cropBounds.top + 10}
                    max="100"
                    value={cropBounds.bottom}
                    onChange={(e) => setCropBounds({ ...cropBounds, bottom: Number(e.target.value) })}
                    className="w-full accent-amber-500 cursor-pointer"
                  />
                </div>
              </div>

              {/* Informational callout on immutability */}
              <div className="flex items-start gap-2 p-3 rounded-xl bg-amber-500/10 border border-amber-500/20 text-xs text-amber-800 dark:text-amber-300">
                <Info className="w-4 h-4 text-amber-500 flex-shrink-0 mt-0.5" />
                <span className="text-[11px] leading-relaxed">
                  <strong>Non-destructive Derived Asset:</strong> Applying this crop creates a derived reference image. The harvested original is permanently preserved and can be reverted at any time.
                </span>
              </div>
            </div>
          </div>
        </div>

        {/* Modal Footer */}
        <div className="p-5 border-t border-[#E2E8F0] dark:border-[#1E2C52] flex items-center justify-between bg-slate-50/50 dark:bg-[#0F1832]/50">
          <span className="text-xs text-[#64748B] dark:text-[#8D9CB8]">
            Derived Output: <strong className="text-[#1C2434] dark:text-white font-mono">{pixelCrop.width} × {pixelCrop.height} px</strong>
          </span>

          <div className="flex items-center gap-3">
            <button
              type="button"
              onClick={onClose}
              disabled={isApplying}
              className="px-4 py-2 rounded-xl text-xs font-semibold text-slate-600 dark:text-slate-300 hover:bg-slate-100 dark:hover:bg-slate-800 transition-colors cursor-pointer"
            >
              Cancel
            </button>
            <button
              type="button"
              onClick={handleApply}
              disabled={isApplying}
              className="px-5 py-2 rounded-xl text-xs font-semibold bg-amber-600 hover:bg-amber-700 text-white shadow-md flex items-center gap-2 transition-colors cursor-pointer disabled:opacity-50"
            >
              {isApplying ? (
                <>
                  <div className="w-3.5 h-3.5 border-2 border-white/30 border-t-white rounded-full animate-spin" />
                  <span>Applying Crop...</span>
                </>
              ) : (
                <>
                  <Check className="w-3.5 h-3.5" />
                  <span>Apply Crop</span>
                </>
              )}
            </button>
          </div>
        </div>
      </div>
    </div>
  );
}
