import React, { useState } from 'react';
import { useProducts } from '../../context/productContextCore';
import { Plus, CheckCircle, XCircle, Clock, Image as ImageIcon, Sparkles, Box, Trash2 } from 'lucide-react';

import { resolveAssetUrl } from '../../utils/urlUtils';
import { POLLING_ACTIVE_STATUSES } from '../../utils/automatedRunner';

const resolveImageUrl = (imgUrl) => resolveAssetUrl(imgUrl);

const getDisplayImage = (product) => {
  // 1. Direct thumbnail
  if (product.thumbnail && typeof product.thumbnail === 'string') {
    return resolveImageUrl(product.thumbnail);
  }
  // 2. Selected reference
  if (product.selected_reference?.url) {
    return resolveImageUrl(product.selected_reference.url);
  }
  // 3. Best reference
  if (product.best_reference?.url) {
    return resolveImageUrl(product.best_reference.url);
  }
  // 4. Model reference URL
  if (product.model_reference_url) {
    return resolveImageUrl(product.model_reference_url);
  }
  // 5. Scraped candidate pool
  if (Array.isArray(product.scrapedImages) && product.scrapedImages.length > 0) {
    const verified = product.scrapedImages.find(i => i?.status === 'VERIFIED' && i?.url) || product.scrapedImages[0];
    if (verified?.url) return resolveImageUrl(verified.url);
  }
  // 6. Seed image
  if (product.seed_image) {
    return resolveImageUrl(product.seed_image);
  }
  return null;
};

const getFinalTiming = (product) => {
  const resSec = parseFloat(product.research_duration_sec || String(product.executionTime || '').replace(/[^0-9.]/g, '') || 0);
  const reconSec = parseFloat(product.reconstruction_duration_sec || String(product.reconstructionDuration || '').replace(/[^0-9.]/g, '') || 0);
  const effectiveReconSec = reconSec;

  if (effectiveReconSec > 0 && resSec > 0) {
    const total = (resSec + effectiveReconSec).toFixed(1);
    return {
      display: `${total}s`,
      tooltip: `Total Pipeline: ${total}s (Research: ${resSec.toFixed(1)}s + 3D Reconstruction: ${effectiveReconSec.toFixed(1)}s)`,
      badge: 'TOTAL'
    };
  } else if (effectiveReconSec > 0) {
    return {
      display: `${effectiveReconSec.toFixed(1)}s`,
      tooltip: `3D Reconstruction Time: ${effectiveReconSec.toFixed(1)}s`,
      badge: '3D'
    };
  } else if (resSec > 0) {
    return {
      display: `${resSec.toFixed(1)}s`,
      tooltip: `Research Discovery Time: ${resSec.toFixed(1)}s`,
      badge: 'RESEARCH'
    };
  }
  return {
    display: product.executionTime || '0s',
    tooltip: 'Pipeline Duration',
    badge: null
  };
};

export default function Sidebar() {
  const { 
    products, 
    activeProductId, 
    selectProduct, 
    createNewProduct,
    deleteProduct,
    searchQuery,
    researchJobs = {},
    reconstructionJobs = {}
  } = useProducts();

  const [productToDelete, setProductToDelete] = useState(null);

  const uniqueProducts = React.useMemo(() => {
    const seenIds = new Set();
    const seenNames = new Set();
    const result = [];
    let isolatedTestFound = false;

    for (const p of products) {
      if (!p || !p.id) continue;
      if (seenIds.has(p.id)) continue;

      if (p.is_isolated_test || p.id.startsWith('TEST-ISOLATED')) {
        if (isolatedTestFound) continue;
        isolatedTestFound = true;
      }

      const nameKey = (p.name || '').trim().toLowerCase();
      if (nameKey && nameKey !== 'untitled product' && !p.is_isolated_test) {
        if (seenNames.has(nameKey)) continue;
        seenNames.add(nameKey);
      }

      seenIds.add(p.id);
      result.push(p);
    }
    return result;
  }, [products]);

  const filteredProducts = uniqueProducts.filter(p => {
    const q = searchQuery.toLowerCase();
    const nameMatch = (p.name || 'Untitled Product').toLowerCase().includes(q);
    const catMatch = (p.category || '').toLowerCase().includes(q);
    const modelMatch = (p.modelNumber || '').toLowerCase().includes(q);
    const brandMatch = (p.brand || '').toLowerCase().includes(q);
    return nameMatch || catMatch || modelMatch || brandMatch;
  });

  return (
    <aside className="w-80 flex-shrink-0 bg-white border-r border-[#E2E8F0] dark:bg-[#0E172E] dark:border-[#1E2C52] flex flex-col h-[calc(100vh-4rem)] transition-colors">
      {/* Top Action Bar */}
      <div className="p-4 border-b border-[#E2E8F0] dark:border-[#1E2C52] flex items-center justify-between">
        <div className="flex items-center gap-2">
          <span className="text-xs font-bold uppercase tracking-wider text-[#64748B] dark:text-[#8D9CB8]">
            PRODUCTS
          </span>
          <span className="px-2 py-0.5 text-xs font-bold rounded-full bg-[#F1F5F9] dark:bg-[#131E3D] text-[#1C2434] dark:text-white border border-[#E2E8F0] dark:border-[#1E2C52]">
            {uniqueProducts.length}
          </span>
        </div>

        <button
          onClick={createNewProduct}
          className="flex items-center gap-1.5 px-3 py-1.5 text-xs font-semibold text-white bg-brand-500 hover:bg-brand-600 rounded-xl shadow-sm shadow-brand-500/30 transition-all hover:scale-[1.02] active:scale-[0.98]"
        >
          <Plus className="w-3.5 h-3.5 stroke-[2.5]" />
          <span>New</span>
        </button>
      </div>

      {/* Product Queue List */}
      <div className="flex-1 overflow-y-auto p-3 space-y-2">
        {filteredProducts.map((product) => {
          const isActive = product.id === activeProductId;
          const displayImg = getDisplayImage(product);
          const timing = getFinalTiming(product);

          return (
            <div
              key={product.id}
              onClick={() => selectProduct(product.id)}
              className={`group relative p-3 rounded-2xl cursor-pointer transition-all border ${
                isActive
                  ? 'bg-brand-50/60 dark:bg-brand-500/15 border-brand-500/50 shadow-xs'
                  : 'bg-white dark:bg-[#131E3D]/60 hover:bg-[#F8FAFC] dark:hover:bg-[#131E3D] border-[#E2E8F0] dark:border-[#1E2C52]'
              }`}
            >
              <div className="flex items-start gap-3">
                {/* Product Thumbnail / Reference Display Image */}
                <div className="w-12 h-12 rounded-xl bg-[#F1F5F9] dark:bg-[#0F1832] overflow-hidden flex-shrink-0 border border-[#CBD5E1]/60 dark:border-[#1E2C52] flex items-center justify-center relative">
                  {displayImg ? (
                    <img
                      src={displayImg}
                      alt={product.name}
                      className="w-full h-full object-cover group-hover:scale-105 transition-transform duration-300"
                      onError={(e) => {
                        e.currentTarget.style.display = 'none';
                        const fallback = e.currentTarget.parentElement?.querySelector('.fallback-box-icon');
                        if (fallback) fallback.classList.remove('hidden');
                      }}
                    />
                  ) : null}
                  <Box className={`w-6 h-6 text-[#94A3B8] fallback-box-icon ${displayImg ? 'hidden' : 'block'}`} />
                </div>

                {/* Info & Metrics */}
                <div className="flex-1 min-w-0">
                  <div className="flex items-center justify-between gap-1 mb-1">
                    <h2 className="text-xs font-semibold text-[#1C2434] dark:text-white truncate" title={product.name || 'Untitled Product'}>
                      {product.name || 'Untitled Product'}
                    </h2>
                    <button
                      type="button"
                      title="Delete product and assets"
                      onClick={(e) => {
                        e.stopPropagation();
                        setProductToDelete(product);
                      }}
                      className="flex-shrink-0 p-1 rounded-lg transition-all opacity-0 group-hover:opacity-100 text-[#94A3B8] hover:text-rose-600 hover:bg-rose-50 dark:hover:bg-rose-950/40"
                    >
                      <Trash2 className="w-3.5 h-3.5" />
                    </button>
                  </div>

                  {/* Status Pill */}
                  <div className="flex items-center gap-2 mb-1.5 flex-wrap">
                    {/* Active Research Job Status */}
                    {researchJobs[product.id] && POLLING_ACTIVE_STATUSES.has(String(researchJobs[product.id].status || '').toUpperCase()) ? (
                      <span className="inline-flex items-center gap-1 px-2 py-0.5 rounded-full text-[10px] font-bold bg-brand-50 dark:bg-brand-950/50 text-brand-600 dark:text-brand-400 border border-brand-200 dark:border-brand-800">
                        <Clock className="w-2.5 h-2.5 animate-spin" />
                        {researchJobs[product.id].status === 'CANCELLING'
                          ? 'CANCELLING...'
                          : researchJobs[product.id].status === 'RUNNING'
                          ? `RESEARCH ${Math.round((researchJobs[product.id].progress || 0) * 100)}%`
                          : 'RESEARCH QUEUED'}
                      </span>
                    ) : reconstructionJobs[product.id] && POLLING_ACTIVE_STATUSES.has(String(reconstructionJobs[product.id].status || '').toUpperCase()) ? (
                      <span className="inline-flex items-center gap-1 px-2 py-0.5 rounded-full text-[10px] font-bold bg-amber-50 dark:bg-amber-950/50 text-amber-600 dark:text-amber-400 border border-amber-200 dark:border-amber-800">
                        <Sparkles className="w-2.5 h-2.5 animate-spin" />
                        {reconstructionJobs[product.id].status === 'CANCELLING'
                          ? '3D CANCELLING...'
                          : (reconstructionJobs[product.id].status === 'RECONSTRUCTING' || reconstructionJobs[product.id].status === 'RUNNING')
                          ? '3D RECONSTRUCTING'
                          : `3D QUEUED (#${reconstructionJobs[product.id].queue_position || 1})`}
                      </span>
                    ) : product.modelUrl ? (
                      <span className="inline-flex items-center gap-1 px-2 py-0.5 rounded-full text-[10px] font-bold bg-emerald-50 dark:bg-emerald-950/50 text-emerald-600 dark:text-emerald-400 border border-emerald-200 dark:border-emerald-800">
                        <CheckCircle className="w-2.5 h-2.5" />
                        3D READY
                      </span>
                    ) : product.status === 'APPROVED' ? (
                      <span className="inline-flex items-center gap-1 px-2 py-0.5 rounded-full text-[10px] font-bold bg-emerald-50 dark:bg-emerald-950/50 text-emerald-600 dark:text-emerald-400 border border-emerald-200 dark:border-emerald-800">
                        <CheckCircle className="w-2.5 h-2.5" />
                        APPROVED
                      </span>
                    ) : product.status === 'DROPPED' ? (
                      <span className="inline-flex items-center gap-1 px-2 py-0.5 rounded-full text-[10px] font-bold bg-rose-50 dark:bg-rose-950/50 text-rose-600 dark:text-rose-400 border border-rose-200 dark:border-rose-800">
                        <XCircle className="w-2.5 h-2.5" />
                        DROPPED
                      </span>
                    ) : (
                      <span className="inline-flex items-center gap-1 px-2 py-0.5 rounded-full text-[10px] font-bold bg-[#F1F5F9] dark:bg-[#131E3D] text-[#64748B] dark:text-[#8D9CB8] border border-[#CBD5E1] dark:border-[#1E2C52]">
                        <Clock className="w-2.5 h-2.5" />
                        {product.status || 'DRAFT'}
                      </span>
                    )}
                  </div>

                  {/* Telemetry row */}
                  <div className="flex items-center gap-3 text-[11px] text-[#64748B] dark:text-[#8D9CB8]">
                    <span className="flex items-center gap-1" title="Candidate Reference Count">
                      <ImageIcon className="w-3 h-3 text-[#94A3B8] dark:text-[#62718E]" />
                      @{product.imagesCount || 0}
                    </span>
                    <span 
                      className="flex items-center gap-1 font-medium cursor-help"
                      title={timing.tooltip}
                    >
                      <Clock className="w-3 h-3 text-[#94A3B8] dark:text-[#62718E]" />
                      <span>{timing.display}</span>
                      {timing.badge && (
                        <span className="text-[9px] px-1 py-0.2 rounded font-mono font-bold bg-slate-100 dark:bg-slate-800 text-slate-600 dark:text-slate-400 border border-slate-200 dark:border-slate-700">
                          {timing.badge}
                        </span>
                      )}
                    </span>
                    {product.confidenceScore > 0 && (
                      <span className="flex items-center gap-1 text-brand-600 dark:text-brand-400 font-semibold">
                        <Sparkles className="w-3 h-3" />
                        {Math.round(product.confidenceScore * 100)}%
                      </span>
                    )}
                  </div>
                </div>
              </div>

              {/* Active selection bar indicator */}
              {isActive && (
                <div className="absolute left-0 top-1/2 -translate-y-1/2 w-1 h-8 bg-brand-500 rounded-r-md"></div>
              )}
            </div>
          );
        })}
      </div>
      {/* Product Deletion Confirmation Modal */}
      {productToDelete && (
        <div 
          className="fixed inset-0 z-50 flex items-center justify-center p-4 bg-black/60 backdrop-blur-xs animate-in fade-in duration-150"
          onClick={() => setProductToDelete(null)}
        >
          <div 
            className="w-full max-w-sm rounded-2xl bg-white dark:bg-[#131E3D] border border-slate-200 dark:border-slate-800 shadow-2xl p-5 text-left transition-all"
            onClick={(e) => e.stopPropagation()}
          >
            <div className="flex items-center gap-3 mb-3">
              <div className="w-10 h-10 rounded-xl bg-rose-50 dark:bg-rose-950/50 border border-rose-200 dark:border-rose-900/50 flex items-center justify-center flex-shrink-0 text-rose-600 dark:text-rose-400">
                <Trash2 className="w-5 h-5" />
              </div>
              <div>
                <h3 className="text-sm font-bold text-slate-900 dark:text-white">Delete Product</h3>
                <p className="text-xs text-slate-500 dark:text-slate-400">This action cannot be undone</p>
              </div>
            </div>

            <p className="text-xs text-slate-600 dark:text-slate-300 mb-4 bg-slate-50 dark:bg-slate-900/60 p-3 rounded-xl border border-slate-200/60 dark:border-slate-800">
              Permanently remove <strong className="text-slate-900 dark:text-white">"{productToDelete.name || productToDelete.id}"</strong> and delete its reference images, research cache, and generated 3D models?
            </p>

            <div className="flex items-center justify-end gap-2">
              <button
                type="button"
                onClick={() => setProductToDelete(null)}
                className="px-3.5 py-2 text-xs font-semibold rounded-xl border border-slate-300 dark:border-slate-700 text-slate-700 dark:text-slate-300 hover:bg-slate-100 dark:hover:bg-slate-800 transition-colors cursor-pointer"
              >
                Cancel
              </button>
              <button
                type="button"
                onClick={async () => {
                  const id = productToDelete.id;
                  setProductToDelete(null);
                  await deleteProduct(id);
                }}
                className="px-3.5 py-2 text-xs font-semibold rounded-xl bg-rose-600 hover:bg-rose-700 text-white shadow-sm transition-colors flex items-center gap-1.5 cursor-pointer"
              >
                <Trash2 className="w-3.5 h-3.5" />
                <span>Delete Product</span>
              </button>
            </div>
          </div>
        </div>
      )}
    </aside>
  );
}
