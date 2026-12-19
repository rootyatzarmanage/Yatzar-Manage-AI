import React, { useState } from 'react';
import { useProducts } from '../../context/productContextCore';
import { Plus, Box, Trash2 } from 'lucide-react';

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
    <aside className="w-64 lg:w-72 flex-shrink-0 bg-white border-r border-[#E4E4E7] dark:bg-[#0E1016] dark:border-white/[0.08] flex flex-col h-screen transition-colors">
      {/* Top Action Bar */}
      <div className="h-14 px-4 border-b border-[#E4E4E7] dark:border-white/[0.08] flex items-center justify-between">
        <div className="flex items-center gap-2">
          <span className="text-xs font-semibold text-[#52525B] dark:text-[#D4D4D8]">
            Products
          </span>
          <span className="px-1.5 py-0.5 text-[11px] font-medium rounded-md bg-[#F4F4F5] dark:bg-white/[0.06] text-[#71717A] dark:text-[#9CA3AF]">
            {uniqueProducts.length}
          </span>
        </div>

        <button
          onClick={createNewProduct}
          className="flex items-center gap-1 px-2.5 py-1 text-xs font-medium text-white dark:text-[#09090B] bg-[#09090B] hover:bg-[#27272A] dark:bg-white dark:hover:bg-[#E4E4E7] rounded-lg transition-colors cursor-pointer"
        >
          <Plus className="w-3.5 h-3.5 stroke-[2.2]" />
          <span>New</span>
        </button>
      </div>

      {/* Product Queue List */}
      <div className="flex-1 overflow-y-auto p-2.5 space-y-1">
        {filteredProducts.map((product) => {
          const isActive = product.id === activeProductId;
          const displayImg = getDisplayImage(product);
          const timing = getFinalTiming(product);
          const isResActive = researchJobs[product.id] && POLLING_ACTIVE_STATUSES.has(String(researchJobs[product.id].status || '').toUpperCase());
          const isRecActive = reconstructionJobs[product.id] && POLLING_ACTIVE_STATUSES.has(String(reconstructionJobs[product.id].status || '').toUpperCase());

          return (
            <div
              key={product.id}
              onClick={() => selectProduct(product.id)}
              className={`group relative px-2.5 py-2.5 rounded-lg cursor-pointer transition-colors ${
                isActive
                  ? 'bg-[#F4F4F5] dark:bg-white/[0.08]'
                  : 'hover:bg-[#F8F9FB] dark:hover:bg-white/[0.04]'
              }`}
            >
              <div className="flex items-center gap-2.5">
                {/* Product Thumbnail */}
                <div className="w-9 h-9 rounded-lg bg-[#F4F4F5] dark:bg-[#161922] overflow-hidden flex-shrink-0 border border-[#E4E4E7] dark:border-white/[0.08] flex items-center justify-center relative">
                  {displayImg ? (
                    <img
                      src={displayImg}
                      alt={product.name}
                      className="w-full h-full object-cover"
                      onError={(e) => {
                        e.currentTarget.style.display = 'none';
                        const fallback = e.currentTarget.parentElement?.querySelector('.fallback-box-icon');
                        if (fallback) fallback.classList.remove('hidden');
                      }}
                    />
                  ) : null}
                  <Box className={`w-4 h-4 text-[#9CA3AF] fallback-box-icon ${displayImg ? 'hidden' : 'block'}`} />
                </div>

                {/* Info */}
                <div className="flex-1 min-w-0">
                  <div className="flex items-center justify-between gap-1">
                    <h2 className="text-xs font-medium text-[#09090B] dark:text-[#FAFAFA] truncate" title={product.name || 'Untitled Product'}>
                      {product.name || 'Untitled Product'}
                    </h2>
                    <button
                      type="button"
                      title="Delete product"
                      onClick={(e) => {
                        e.stopPropagation();
                        setProductToDelete(product);
                      }}
                      className="flex-shrink-0 p-1 rounded opacity-0 group-hover:opacity-100 text-[#9CA3AF] hover:text-rose-500 transition-opacity cursor-pointer"
                    >
                      <Trash2 className="w-3 h-3" />
                    </button>
                  </div>

                  <div className="flex items-center gap-2 mt-0.5 text-[11px] text-[#71717A] dark:text-[#9CA3AF]">
                    <span className="inline-flex items-center gap-1.5">
                      <span
                        className={`w-1.5 h-1.5 rounded-full ${
                          isResActive || isRecActive
                            ? 'bg-amber-500 animate-pulse'
                            : product.modelUrl
                            ? 'bg-emerald-500'
                            : product.status === 'DROPPED'
                            ? 'bg-rose-500'
                            : 'bg-[#A1A1AA]'
                        }`}
                      />
                      <span>
                        {isResActive
                          ? `Searching ${Math.round((researchJobs[product.id].progress || 0) * 100)}%`
                          : isRecActive
                          ? 'Building 3D'
                          : product.modelUrl
                          ? '3D Ready'
                          : product.status === 'APPROVED'
                          ? 'Approved'
                          : product.status === 'DROPPED'
                          ? 'Dropped'
                          : 'Draft'}
                      </span>
                    </span>
                    {parseFloat(timing.display) > 0 && (
                      <span className="font-mono text-[10px] opacity-75" title={timing.tooltip}>
                        · {timing.display}
                      </span>
                    )}
                  </div>
                </div>
              </div>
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
