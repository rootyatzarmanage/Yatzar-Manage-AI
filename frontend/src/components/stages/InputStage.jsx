import React, { useState } from 'react';
import { useProducts } from '../../context/productContextCore';
import { hasDownstreamOutputs } from '../../utils/selectionState';
import { resolveAssetUrl } from '../../utils/urlUtils';
import { validateWorkflowSubmissionPayload } from '../../utils/workflowPayloads';
import { uploadCustomReferenceImage } from '../../services/api';
import {
  UploadCloud,
  Search,
  Check,
  Loader2,
  Layers,
  Box,
  Zap,
  Wand2,
  ArrowRight,
  AlertCircle,
  RotateCw,
} from 'lucide-react';

export default function InputStage() {
  const { 
    products = [],
    activeProduct, 
    updateActiveProduct,
    updateProductById,
    startResearch, 
    activeResearchJob, 
    isProcessing,
    setCurrentStage,
    workflowMode,
    setWorkflowMode,
    pipelineMode,
    setPipelineMode,
    isGeneratingViews,
    viewGenStatus: _viewGenStatus,
    synthesizeProductViews,
    automatedRunState,
    runAutomatedFourWorkflows,
    runSingleAutomatedWorkflow: _runSingleAutomatedWorkflow,
    initIsolatedTestProduct,
    purgeIsolatedTestProduct,
    directReconstructWithoutScraping,
    addNotification,
  } = useProducts();

  const [pendingStage0Invalidation, setPendingStage0Invalidation] = useState(null);
  const [inputValidationError, setInputValidationError] = useState(null);

  const buildDraftFromProduct = (prod) => ({
    id: prod?.id || '',
    sku: prod?.sku ?? prod?.product_sku ?? prod?.id ?? '',
    name: prod?.name || '',
    brand: prod?.brand || prod?.manufacturer || '',
    prompt: prod?.prompt || prod?.description || '',
    modelNumber: prod?.modelNumber || prod?.articleNumber || '',
    category: prod?.category || 'General',
    color: prod?.color || '',
    finish: prod?.finish || '',
    width: prod?.width ?? '',
    height: prod?.height ?? '',
    depth: prod?.depth ?? '',
    thumbnail: prod?.thumbnail || '',
    imageFile: prod?.imageFile || null,
  });

  // Track switched product ID in state to resync draft safely without effect cascading
  const [trackedProductId, setTrackedProductId] = useState(activeProduct?.id || '');
  const [draft, setDraft] = useState(() => buildDraftFromProduct(activeProduct));

  if ((activeProduct?.id || '') !== trackedProductId) {
    setTrackedProductId(activeProduct?.id || '');
    setDraft(buildDraftFromProduct(activeProduct));
    setInputValidationError(null);
  }

  // Local input change handler
  const handleChange = (field, value) => {
    setDraft(prev => ({ ...prev, [field]: value }));
  };

  // Commit field strictly to the tracked product ID (never mutates primary key `id` or leaks across switch)
  const handleBlur = (field) => {
    const targetId = trackedProductId || activeProduct?.id;
    if (!targetId) return;
    const value = draft[field];
    const updateObj = { [field]: value };
    if (field === 'sku') {
      updateObj.product_sku = value;
    }
    if (field === 'prompt') {
      updateObj.description = value;
    }
    if (field === 'modelNumber') {
      updateObj.articleNumber = value;
      updateObj.model_number = value;
      updateObj.article_number = value;
    }
    if (field === 'brand') {
      updateObj.manufacturer = value;
    }
    if (field === 'name') {
      const prevName = String(activeProduct?.name || '').trim().toLowerCase();
      const nextName = String(value || '').trim().toLowerCase();
      if (prevName && nextName && prevName !== nextName) {
        updateObj.brand = '';
        updateObj.manufacturer = '';
        updateObj.selected_reference = null;
        updateObj.best_reference = null;
        updateObj.selected_references = [];
        updateObj.approved_views = [];
        updateObj.allow_single_view_fallback = false;
      }
    }
    updateProductById(targetId, updateObj);
  };

  const handleImageUpload = (e) => {
    const file = e.target.files[0];
    if (file) {
      const targetProdId = activeProduct?.id || trackedProductId || 'PROD-UPLOAD';
      const reader = new FileReader();
      reader.onload = (event) => {
        const base64Url = event.target.result;
        if ((activeProduct?.id || trackedProductId) === targetProdId) {
          setDraft(prev => ({
            ...prev,
            thumbnail: base64Url,
            imageFile: file
          }));
        }
        updateProductById(targetProdId, {
          thumbnail: base64Url,
          seed_image: base64Url,
          imageFile: file,
          selected_reference: null,
          best_reference: null,
          selected_references: [],
          approved_views: [],
          model_reference_url: null,
          allow_generated_views: false,
          allow_single_view_fallback: false,
        });
      };
      reader.readAsDataURL(file);

      // Persist durable /cache/uploads/... asset URL on backend pinned strictly to targetProdId
      uploadCustomReferenceImage(targetProdId, file, 'UNKNOWN')
        .then((res) => {
          const uploadedUrl = res?.candidate?.url || res?.url;
          if (res?.success && uploadedUrl) {
            if ((activeProduct?.id || trackedProductId) === targetProdId) {
              setDraft((prev) => ({
                ...prev,
                thumbnail: uploadedUrl,
              }));
            }
            updateProductById(targetProdId, {
              thumbnail: uploadedUrl,
              seed_image: uploadedUrl,
              selected_reference: null,
              best_reference: null,
              selected_references: [],
              approved_views: [],
              model_reference_url: null,
              allow_generated_views: false,
              allow_single_view_fallback: false,
            });
          }
        })
        .catch(() => {});
    }
  };

  // Build clean payload from draft keeping immutable activeProduct.id
  const getPayload = () => {
    const safeRecordId = activeProduct?.id || draft.id || `PROD-${Date.now().toString().slice(-4)}`;
    return {
      ...activeProduct,
      ...draft,
      id: safeRecordId,
      sku: draft.sku || draft.modelNumber || safeRecordId,
      product_sku: draft.sku || draft.modelNumber || safeRecordId,
      prompt: draft.prompt || '',
      description: draft.prompt || '',
      name: draft.name || 'Custom Product',
      brand: draft.brand || '',
      manufacturer: draft.brand || '',
      modelNumber: draft.modelNumber || '',
      articleNumber: draft.modelNumber || '',
      category: draft.category || 'General',
      color: draft.color || '',
      finish: draft.finish || '',
      width: draft.width !== '' && draft.width !== undefined ? Number(draft.width) : '',
      height: draft.height !== '' && draft.height !== undefined ? Number(draft.height) : '',
      depth: draft.depth !== '' && draft.depth !== undefined ? Number(draft.depth) : '',
      thumbnail: draft.thumbnail || '',
      seed_image: draft.thumbnail || activeProduct?.seed_image || '',
      imageFile: draft.imageFile || null,
      workflowMode: workflowMode,
    };
  };

  const applyCleanInputCopy = (source, { labelSuffix = '' } = {}) => {
    if (!source) return;
    const safeRecordId = activeProduct?.id || draft.id;
    const cleanThumb = source.thumbnail
      ? (source.thumbnail.startsWith('data:') ? source.thumbnail : resolveAssetUrl(source.thumbnail))
      : '';
    const updated = {
      id: safeRecordId,
      sku: source.sku || source.modelNumber || source.id || '',
      product_sku: source.sku || source.modelNumber || source.id || '',
      name: source.name ? `${source.name}${labelSuffix}` : '',
      brand: source.brand || source.manufacturer || '',
      manufacturer: source.brand || source.manufacturer || '',
      prompt: source.prompt || source.description || '',
      description: source.prompt || source.description || '',
      modelNumber: source.modelNumber || source.articleNumber || '',
      articleNumber: source.modelNumber || source.articleNumber || '',
      category: source.category || 'General',
      color: source.color || '',
      finish: source.finish || '',
      width: source.width ?? '',
      height: source.height ?? '',
      depth: source.depth ?? '',
      thumbnail: cleanThumb,
      seed_image: cleanThumb,
      imageFile: null,
      selected_reference: null,
      best_reference: null,
      selected_references: [],
      approved_views: [],
      allow_single_view_fallback: false,
      allow_generated_views: false,
    };
    setDraft((prev) => ({ ...prev, ...updated }));
    updateProductById(safeRecordId, updated);
  };

  const loadPreset = (preset) => {
    applyCleanInputCopy(preset);
  };

  const copyFromOptions = products.filter(
    (p) => p && p.id !== activeProduct?.id && (String(p.name || '').trim() || p.thumbnail)
  );

  // Action dispatcher handling all 4 workflows
  const executeSelectedWorkflowNow = async (payload) => {
    setInputValidationError(null);
    const val = validateWorkflowSubmissionPayload(payload, workflowMode);
    if (!val.ok) {
      setInputValidationError(val.error);
      if (addNotification) addNotification(val.error, 'error');
      return;
    }

    updateActiveProduct(payload);

    if (workflowMode === 'img2img_direct') {
      if (!payload.thumbnail && !payload.imageFile) {
        const msg = 'Please upload a product reference image first.';
        setInputValidationError(msg);
        return;
      }
      setCurrentStage(2);
      await synthesizeProductViews(payload.id, payload.thumbnail, payload.prompt);
    } else if (workflowMode === 'img2img_scraped') {
      startResearch(payload);
      setCurrentStage(1);
    } else if (workflowMode === 'img23d_direct') {
      if (!payload.thumbnail && !payload.imageFile) {
        const msg = 'Please upload a product reference image first.';
        setInputValidationError(msg);
        return;
      }
      await directReconstructWithoutScraping(payload);
    } else {
      startResearch(payload);
      setCurrentStage(1);
    }
  };

  const handleWorkflowExecution = async () => {
    const payload = getPayload();
    const val = validateWorkflowSubmissionPayload(payload, workflowMode);
    if (!val.ok) {
      setInputValidationError(val.error);
      if (addNotification) addNotification(val.error, 'error');
      return;
    }
    const hasExistingDownstream =
      hasDownstreamOutputs(activeProduct) ||
      (Array.isArray(activeProduct?.verifiedImages) && activeProduct.verifiedImages.length > 0 && (workflowMode === 'img2img_scraped' || workflowMode === 'img23d_scraped'));
    if (hasExistingDownstream) {
      setPendingStage0Invalidation({
        payload,
        message: 'Re-running the pipeline from Stage 0 will clear existing research selections, prepared images, and 3D model outputs for this product.'
      });
      return;
    }
    await executeSelectedWorkflowNow(payload);
  };

  // Default automated 4-workflow executor
  const handleAutomatedExecution = async () => {
    setInputValidationError(null);
    const basePayload = getPayload();
    if (!basePayload.thumbnail && !basePayload.seed_image) {
      const msg = 'Please upload or select a reference image first (or pick one of the Quick Test Presets).';
      setInputValidationError(msg);
      if (addNotification) addNotification(msg, 'error');
      return;
    }
    const cleanPayload = {
      ...basePayload,
      selected_reference: null,
      best_reference: null,
      selected_references: [],
      approved_views: [],
      allow_single_view_fallback: false,
      allow_generated_views: false,
    };
    updateActiveProduct(cleanPayload);
    await runAutomatedFourWorkflows(cleanPayload);
  };

  const isScrapingWorkflow = workflowMode === 'img2img_scraped' || workflowMode === 'img23d_scraped';

  return (
    <div className="max-w-4xl mx-auto p-4 md:p-6 space-y-5">
      {/* 1. Streamlined Mode & Workflow Bar */}
      <div className="tailadmin-card p-4 bg-white dark:bg-[#12151D] space-y-3">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div>
            <h2 className="text-sm font-semibold text-[#09090B] dark:text-white">
              Pipeline Mode
            </h2>
            <p className="text-xs text-[#71717A] dark:text-[#9CA3AF]">
              Run all workflows side-by-side or execute a single pipeline step-by-step.
            </p>
          </div>

          <div className="inline-flex items-center p-0.5 rounded-lg bg-[#F4F4F5] dark:bg-white/[0.06] border border-[#E4E4E7] dark:border-white/[0.08]">
            <button
              type="button"
              onClick={() => setPipelineMode('automated')}
              className={`px-3 py-1.5 rounded-md text-xs font-medium transition-colors flex items-center gap-1.5 cursor-pointer ${
                pipelineMode === 'automated'
                  ? 'bg-white dark:bg-[#1C1F2A] text-[#09090B] dark:text-white shadow-xs'
                  : 'text-[#71717A] dark:text-[#9CA3AF] hover:text-[#09090B] dark:hover:text-white'
              }`}
            >
              <RotateCw className="w-3.5 h-3.5" />
              <span>All Workflows</span>
            </button>
            <button
              type="button"
              onClick={() => setPipelineMode('single')}
              className={`px-3 py-1.5 rounded-md text-xs font-medium transition-colors flex items-center gap-1.5 cursor-pointer ${
                pipelineMode === 'single'
                  ? 'bg-white dark:bg-[#1C1F2A] text-[#09090B] dark:text-white shadow-xs'
                  : 'text-[#71717A] dark:text-[#9CA3AF] hover:text-[#09090B] dark:hover:text-white'
              }`}
            >
              <Layers className="w-3.5 h-3.5" />
              <span>Single Workflow</span>
            </button>
          </div>
        </div>

        {pipelineMode === 'single' && (
          <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-4 gap-2 pt-2 border-t border-[#E4E4E7] dark:border-white/[0.08]">
            {[
              { mode: 'img2img_direct', icon: Wand2, title: 'Image → Image', sub: 'Direct 6-view synthesis' },
              { mode: 'img2img_scraped', icon: Search, title: 'Research → Image', sub: 'Web search + synthesis' },
              { mode: 'img23d_direct', icon: Zap, title: 'Image → 3D', sub: 'Direct single-view GLB' },
              { mode: 'img23d_scraped', icon: Box, title: 'Research → 3D', sub: 'Multi-angle curated GLB' },
            ].map((item) => {
              const IconComp = item.icon;
              const active = workflowMode === item.mode;
              return (
                <button
                  key={item.mode}
                  type="button"
                  onClick={() => {
                    setWorkflowMode(item.mode);
                    setPipelineMode('single');
                    updateActiveProduct({ workflowMode: item.mode, pipelineMode: 'single' });
                  }}
                  className={`text-left p-3 rounded-lg border transition-all cursor-pointer ${
                    active
                      ? 'border-brand-500 bg-brand-50/50 dark:bg-brand-500/10'
                      : 'border-[#E4E4E7] dark:border-white/[0.08] bg-[#F8F9FB] dark:bg-[#161922] hover:border-[#D4D4D8] dark:hover:border-white/20'
                  }`}
                >
                  <div className="flex items-center justify-between mb-1">
                    <div className="flex items-center gap-1.5">
                      <IconComp className={`w-3.5 h-3.5 ${active ? 'text-brand-500' : 'text-[#71717A]'}`} />
                      <span className="text-xs font-semibold text-[#09090B] dark:text-white">{item.title}</span>
                    </div>
                    {active && <Check className="w-3.5 h-3.5 text-brand-500" />}
                  </div>
                  <p className="text-[11px] text-[#71717A] dark:text-[#9CA3AF]">{item.sub}</p>
                </button>
              );
            })}
          </div>
        )}

        {/* Compact Presets & Copy Bar */}
        <div className="pt-2.5 border-t border-[#E4E4E7] dark:border-white/[0.08] flex flex-wrap items-center justify-between gap-2 text-xs">
          <div className="flex flex-wrap items-center gap-1.5">
            <span className="text-[11px] font-medium text-[#71717A] mr-1">Presets:</span>
            <button
              type="button"
              onClick={() => loadPreset({
                id: 'REM-CEN-C-852',
                name: 'Remi Medico Centrifuge Machine',
                brand: 'Remi',
                prompt: 'Remi Medico Centrifuge Machine C-852 laboratory',
                modelNumber: 'C-852',
                category: 'Laboratory Equipment',
                width: 310, height: 290, depth: 310,
                thumbnail: '/cache/test_assets/c852_front_ref.jpg'
              })}
              className="px-2.5 py-1 rounded-md text-[11px] font-medium bg-[#F4F4F5] dark:bg-white/[0.06] text-[#09090B] dark:text-zinc-200 hover:bg-[#E4E4E7] dark:hover:bg-white/10 transition-colors cursor-pointer"
            >
              Remi Centrifuge
            </button>
            <button
              type="button"
              onClick={() => loadPreset({
                id: 'PBI12MQ',
                name: 'Ceasefire ABC Stored Pressure Fire Extinguisher',
                brand: 'Ceasefire',
                prompt: 'Ceasefire ABC powder fire extinguisher red cylinder',
                modelNumber: 'PBI12MQ',
                category: 'Industrial Equipment',
                width: 180, height: 550, depth: 180,
                thumbnail: ''
              })}
              className="px-2.5 py-1 rounded-md text-[11px] font-medium bg-[#F4F4F5] dark:bg-white/[0.06] text-[#09090B] dark:text-zinc-200 hover:bg-[#E4E4E7] dark:hover:bg-white/10 transition-colors cursor-pointer"
            >
              Fire Extinguisher
            </button>
            <button
              type="button"
              onClick={() => loadPreset({
                id: 'LS800HD',
                name: 'ViewSonic LS800HD Laser Projector',
                brand: 'ViewSonic',
                prompt: 'ViewSonic LS800HD Laser Projector white chassis',
                modelNumber: 'LS800HD',
                category: 'Consumer Electronics',
                width: 360, height: 160, depth: 440,
                thumbnail: ''
              })}
              className="px-2.5 py-1 rounded-md text-[11px] font-medium bg-[#F4F4F5] dark:bg-white/[0.06] text-[#09090B] dark:text-zinc-200 hover:bg-[#E4E4E7] dark:hover:bg-white/10 transition-colors cursor-pointer"
            >
              Laser Projector
            </button>
          </div>

          <div className="flex items-center gap-2">
            {copyFromOptions.length > 0 && (
              <select
                value=""
                data-testid="copy-inputs-select"
                onChange={(e) => {
                  const chosen = copyFromOptions.find((p) => p.id === e.target.value);
                  if (chosen) {
                    applyCleanInputCopy(chosen);
                    if (addNotification) {
                      addNotification(`Copied inputs from "${chosen.name || chosen.id}".`, 'success');
                    }
                  }
                }}
                className="px-2.5 py-1 rounded-md text-[11px] bg-[#F4F4F5] dark:bg-[#161922] border border-[#E4E4E7] dark:border-white/[0.08] text-[#09090B] dark:text-white max-w-[180px]"
              >
                <option value="">Copy inputs from...</option>
                {copyFromOptions.map((p) => (
                  <option key={p.id} value={p.id}>
                    {p.name || p.id}
                  </option>
                ))}
              </select>
            )}

            <button
              type="button"
              onClick={initIsolatedTestProduct}
              className="px-2.5 py-1 rounded-md text-[11px] font-medium border border-[#E4E4E7] dark:border-white/[0.08] text-[#71717A] dark:text-[#9CA3AF] hover:text-[#09090B] dark:hover:text-white hover:bg-[#F4F4F5] dark:hover:bg-white/[0.06] transition-colors cursor-pointer"
            >
              Test Sandbox
            </button>
          </div>
        </div>
      </div>

      {/* Isolated Test Sandbox Notice */}
      {activeProduct?.is_isolated_test && (
        <div className="px-4 py-2.5 rounded-xl bg-amber-500/10 border border-amber-500/25 flex flex-wrap items-center justify-between gap-3 text-xs">
          <span className="font-medium text-amber-800 dark:text-amber-300">
            Sandbox mode active — temporary outputs isolated from saved products.
          </span>
          <button
            type="button"
            onClick={() => purgeIsolatedTestProduct()}
            className="text-xs font-medium text-rose-600 dark:text-rose-400 hover:underline cursor-pointer"
          >
            Purge Sandbox
          </button>
        </div>
      )}

      {/* 2. Essential Product Input Form */}
      <div className="tailadmin-card p-5 md:p-6 bg-white dark:bg-[#12151D] space-y-5">
        <div className="flex items-center justify-between">
          <h2 className="text-sm font-semibold text-[#09090B] dark:text-white">
            Product Details &amp; Reference
          </h2>
          <span className="text-[11px] font-mono text-[#71717A]">
            {activeProduct?.id || draft.id}
          </span>
        </div>

        <div className="space-y-4">
          {/* Reference Upload */}
          <div>
            <label className="block text-xs font-medium text-[#09090B] dark:text-zinc-200 mb-1.5">
              Reference Image
            </label>

            <div className={`relative border border-dashed rounded-xl p-5 text-center transition-colors bg-[#F8F9FB] dark:bg-[#161922] group ${
              !isScrapingWorkflow && !draft.thumbnail
                ? 'border-brand-500/60'
                : 'border-[#D4D4D8] dark:border-white/[0.12] hover:border-brand-500'
            }`}>
              <input
                type="file"
                accept="image/*"
                onChange={handleImageUpload}
                className="absolute inset-0 w-full h-full opacity-0 cursor-pointer"
              />
              <div className="flex flex-col items-center justify-center pointer-events-none">
                {draft.thumbnail ? (
                  <div className="flex items-center gap-4">
                    <img
                      src={draft.thumbnail}
                      alt="Uploaded preview"
                      className="w-16 h-16 rounded-lg object-cover border border-[#E4E4E7] dark:border-white/10"
                    />
                    <div className="text-left">
                      <p className="text-xs font-medium text-[#09090B] dark:text-white flex items-center gap-1.5">
                        <Check className="w-3.5 h-3.5 text-emerald-500" /> Reference loaded
                      </p>
                      <span className="inline-block mt-0.5 text-[11px] text-[#71717A] dark:text-[#9CA3AF]">
                        Click or drop another image to replace
                      </span>
                    </div>
                  </div>
                ) : (
                  <div className="flex items-center gap-3 py-1">
                    <UploadCloud className="w-6 h-6 text-[#9CA3AF] group-hover:text-brand-500 transition-colors" />
                    <div className="text-left">
                      <span className="block text-xs font-medium text-[#09090B] dark:text-white">
                        Upload product photo
                      </span>
                      <span className="block text-[11px] text-[#71717A]">
                        PNG, JPG, or WEBP on a clean background
                      </span>
                    </div>
                  </div>
                )}
              </div>
            </div>
          </div>

          {/* Search Prompt / Product Description */}
          <div>
            <label className="block text-xs font-medium text-[#09090B] dark:text-zinc-200 mb-1.5">
              Product Name / Search Query
            </label>
            <input
              type="text"
              value={draft.prompt}
              onChange={(e) => handleChange('prompt', e.target.value)}
              onBlur={() => handleBlur('prompt')}
              placeholder="e.g. ViewSonic LS800HD laser projector white chassis"
              className="w-full px-3.5 py-2 text-xs bg-[#F8F9FB] dark:bg-[#161922] border border-[#E4E4E7] dark:border-white/[0.08] rounded-lg text-[#09090B] dark:text-white placeholder-[#9CA3AF] focus:outline-none focus:ring-2 focus:ring-brand-500/20 focus:border-brand-500 transition-all"
            />
          </div>

          {/* Display Title & Model Number */}
          <div className="grid grid-cols-1 md:grid-cols-2 gap-3.5">
            <div>
              <label className="block text-xs font-medium text-[#09090B] dark:text-zinc-200 mb-1.5">
                Display Title
              </label>
              <input
                type="text"
                value={draft.name}
                onChange={(e) => handleChange('name', e.target.value)}
                onBlur={() => handleBlur('name')}
                placeholder="e.g. ViewSonic LS800HD"
                className="w-full px-3.5 py-2 text-xs bg-[#F8F9FB] dark:bg-[#161922] border border-[#E4E4E7] dark:border-white/[0.08] rounded-lg text-[#09090B] dark:text-white placeholder-[#9CA3AF] focus:outline-none focus:ring-2 focus:ring-brand-500/20 focus:border-brand-500 transition-all"
              />
            </div>
            <div>
              <label className="block text-xs font-medium text-[#09090B] dark:text-zinc-200 mb-1.5">
                Model / Article Number
              </label>
              <input
                type="text"
                value={draft.modelNumber}
                onChange={(e) => handleChange('modelNumber', e.target.value)}
                onBlur={() => handleBlur('modelNumber')}
                placeholder="e.g. 5404000010"
                className="w-full px-4 py-2.5 text-xs bg-[#F8FAFC] dark:bg-[#0F1832] border border-[#E2E8F0] dark:border-[#1E2C52] rounded-xl text-[#1C2434] dark:text-white placeholder-[#94A3B8] dark:placeholder-[#62718E] focus:outline-none focus:ring-2 focus:ring-brand-500/20 focus:border-brand-500 transition-all"
              />
            </div>
            <div>
              <label className="block text-xs font-semibold text-[#1C2434] dark:text-white mb-1.5">
                Product Category
              </label>
              <select
                value={draft.category}
                onChange={(e) => {
                  handleChange('category', e.target.value);
                  updateActiveProduct({ category: e.target.value });
                }}
                className="w-full px-4 py-2.5 text-xs bg-[#F8FAFC] dark:bg-[#0F1832] border border-[#E2E8F0] dark:border-[#1E2C52] rounded-xl text-[#1C2434] dark:text-white focus:outline-none focus:ring-2 focus:ring-brand-500/20 focus:border-brand-500 transition-all"
              >
                <option value="General">General Product</option>
                <option value="Office Electronics / Printers & Scanners">Office Electronics / Printers &amp; Scanners</option>
                <option value="Laboratory Equipment">Laboratory Equipment</option>
                <option value="Industrial Equipment">Industrial Equipment</option>
                <option value="Sanitary Ware">Sanitary Ware</option>
                <option value="Consumer Electronics">Consumer Electronics</option>
                <option value="Home Appliances">Home Appliances</option>
                <option value="Furniture & Interior">Furniture & Interior</option>
              </select>
            </div>
          </div>

          {/* Dimensions (mm) */}
          <div className="grid grid-cols-3 gap-3">
            <div>
              <label className="block text-[11px] font-semibold text-[#64748B] dark:text-[#8D9CB8] mb-1">
                Width (mm)
              </label>
              <input
                type="number"
                value={draft.width}
                onChange={(e) => handleChange('width', e.target.value)}
                onBlur={() => handleBlur('width')}
                placeholder="e.g. 290"
                className="w-full px-3 py-2 text-xs bg-[#F8FAFC] dark:bg-[#0F1832] border border-[#E2E8F0] dark:border-[#1E2C52] rounded-xl text-[#1C2434] dark:text-white focus:outline-none focus:ring-2 focus:ring-brand-500/20 focus:border-brand-500 transition-all"
              />
            </div>
            <div>
              <label className="block text-[11px] font-semibold text-[#64748B] dark:text-[#8D9CB8] mb-1">
                Height (mm)
              </label>
              <input
                type="number"
                value={draft.height}
                onChange={(e) => handleChange('height', e.target.value)}
                onBlur={() => handleBlur('height')}
                placeholder="e.g. 260"
                className="w-full px-3 py-2 text-xs bg-[#F8FAFC] dark:bg-[#0F1832] border border-[#E2E8F0] dark:border-[#1E2C52] rounded-xl text-[#1C2434] dark:text-white focus:outline-none focus:ring-2 focus:ring-brand-500/20 focus:border-brand-500 transition-all"
              />
            </div>
            <div>
              <label className="block text-[11px] font-semibold text-[#64748B] dark:text-[#8D9CB8] mb-1">
                Depth (mm)
              </label>
              <input
                type="number"
                value={draft.depth}
                onChange={(e) => handleChange('depth', e.target.value)}
                onBlur={() => handleBlur('depth')}
                placeholder="e.g. 480"
                className="w-full px-3 py-2 text-xs bg-[#F8FAFC] dark:bg-[#0F1832] border border-[#E2E8F0] dark:border-[#1E2C52] rounded-xl text-[#1C2434] dark:text-white focus:outline-none focus:ring-2 focus:ring-brand-500/20 focus:border-brand-500 transition-all"
              />
            </div>
          </div>

          {/* Validation Error Banner (Replaces blocking window.alert) */}
          {inputValidationError && (
            <div
              role="alert"
              data-testid="input-validation-error"
              className="p-3 rounded-xl bg-rose-50 dark:bg-rose-950/40 border border-rose-300 dark:border-rose-800 text-xs text-rose-700 dark:text-rose-300 flex items-center justify-between gap-2"
            >
              <div className="flex items-center gap-2">
                <AlertCircle className="w-4 h-4 flex-shrink-0" />
                <span>{inputValidationError}</span>
              </div>
              <button
                type="button"
                onClick={() => setInputValidationError(null)}
                className="text-xs font-bold px-1.5 py-0.5 cursor-pointer"
                aria-label="Dismiss validation error"
              >
                ✕
              </button>
            </div>
          )}

          {/* Action Footer */}
          <div className="pt-4 border-t border-[#E4E4E7] dark:border-white/[0.08] flex flex-wrap items-center justify-between gap-3">
            <div className="text-xs text-[#71717A] dark:text-[#9CA3AF]">
              {(isProcessing || isGeneratingViews) ? (
                <span className="inline-flex items-center gap-2 text-brand-500 font-medium">
                  <Loader2 className="w-3.5 h-3.5 animate-spin" />
                  {isGeneratingViews ? 'Synthesizing views...' : activeResearchJob?.current_phase || 'Searching...'}
                </span>
              ) : (
                <span>
                  {pipelineMode === 'automated'
                    ? 'Runs WF1–WF5 sequentially'
                    : workflowMode === 'img2img_direct'
                    ? 'Zero123++ novel view generation'
                    : workflowMode === 'img2img_scraped'
                    ? 'Web research + view synthesis'
                    : workflowMode === 'img23d_direct'
                    ? 'Direct single-view Pixal3D'
                    : 'Research + multi-view Pixal3D'}
                </span>
              )}
            </div>

            <div className="flex items-center gap-2">
              <button
                type="button"
                onClick={() => setCurrentStage(6)}
                className="px-3.5 py-2 text-xs font-medium rounded-lg border border-[#E4E4E7] dark:border-white/[0.1] text-[#09090B] dark:text-zinc-200 hover:bg-[#F4F4F5] dark:hover:bg-white/[0.06] transition-colors cursor-pointer"
              >
                Dashboard
              </button>

              {pipelineMode === 'automated' ? (
                <button
                  type="button"
                  onClick={handleAutomatedExecution}
                  disabled={isProcessing || isGeneratingViews || automatedRunState?.isRunning}
                  className="flex items-center gap-1.5 px-5 py-2 text-xs font-medium text-white dark:text-[#09090B] rounded-lg bg-[#09090B] hover:bg-[#27272A] dark:bg-white dark:hover:bg-[#E4E4E7] transition-colors cursor-pointer disabled:opacity-50"
                >
                  {automatedRunState?.isRunning ? (
                    <>
                      <Loader2 className="w-3.5 h-3.5 animate-spin" />
                      <span>Running ({automatedRunState.currentStep}/5)...</span>
                    </>
                  ) : (
                    <>
                      <span>Run All Workflows</span>
                      <ArrowRight className="w-3.5 h-3.5" />
                    </>
                  )}
                </button>
              ) : (
                <button
                  type="button"
                  onClick={handleWorkflowExecution}
                  disabled={isProcessing || isGeneratingViews}
                  className="flex items-center gap-1.5 px-5 py-2 text-xs font-medium text-white rounded-lg bg-brand-500 hover:bg-brand-600 transition-colors cursor-pointer disabled:opacity-50"
                >
                  {isProcessing || isGeneratingViews ? (
                    <>
                      <Loader2 className="w-3.5 h-3.5 animate-spin" />
                      <span>Running...</span>
                    </>
                  ) : (
                    <>
                      <span>Start Pipeline</span>
                      <ArrowRight className="w-3.5 h-3.5" />
                    </>
                  )}
                </button>
              )}
            </div>
          </div>
        </div>
      </div>

      {/* Stage 0 Downstream Invalidation Confirmation Modal */}
      {pendingStage0Invalidation && (
        <div
          className="fixed inset-0 z-50 flex items-center justify-center bg-black/75 backdrop-blur-xs p-4"
          data-testid="input-invalidation-modal"
          onClick={() => setPendingStage0Invalidation(null)}
        >
          <div
            className="bg-white dark:bg-[#131E3D] border-2 border-amber-400 dark:border-amber-600 rounded-2xl max-w-md w-full p-5 shadow-2xl space-y-4 text-xs"
            onClick={(e) => e.stopPropagation()}
          >
            <div className="flex items-start gap-3">
              <AlertCircle className="w-5 h-5 text-amber-500 flex-shrink-0 mt-0.5" />
              <div>
                <h3 className="text-sm font-bold text-[#1C2434] dark:text-white">
                  Confirm Pipeline Reset
                </h3>
                <p className="text-[11px] text-[#64748B] dark:text-[#8D9CB8] mt-1 leading-relaxed">
                  {pendingStage0Invalidation.message}
                </p>
              </div>
            </div>
            <div className="flex items-center justify-end gap-2 pt-2 border-t border-[#E2E8F0] dark:border-[#1E2C52]">
              <button
                type="button"
                onClick={() => setPendingStage0Invalidation(null)}
                className="px-4 py-2 rounded-xl text-xs font-semibold border border-[#CBD5E1] dark:border-[#1E2C52] cursor-pointer"
              >
                Cancel
              </button>
              <button
                type="button"
                data-testid="confirm-stage0-invalidation-btn"
                onClick={async () => {
                  const p = pendingStage0Invalidation.payload;
                  setPendingStage0Invalidation(null);
                  await executeSelectedWorkflowNow(p);
                }}
                className="px-4 py-2 rounded-xl text-xs font-bold bg-amber-600 hover:bg-amber-700 text-white cursor-pointer"
              >
                Clear &amp; Re-run Pipeline
              </button>
            </div>
          </div>
        </div>
      )}

      {/* Floating Sticky Quick Action for Input Stage (Compact arrow button that expands on hover) */}
      <div className="fixed bottom-6 right-6 z-40 animate-fade-in">
        {pipelineMode === 'automated' ? (
          <button
            type="button"
            onClick={handleAutomatedExecution}
            disabled={isProcessing || isGeneratingViews || automatedRunState?.isRunning}
            className="group relative flex items-center h-12 rounded-full bg-brand-500 hover:bg-brand-600 disabled:opacity-50 text-white shadow-xl shadow-brand-500/30 border border-white/20 backdrop-blur-md transition-all duration-300 ease-out hover:shadow-2xl hover:scale-105 active:scale-95 cursor-pointer ring-2 ring-brand-500/20"
            title="Run 4-Workflow Demo"
          >
            <div className="flex items-center justify-center w-12 h-12 flex-shrink-0 relative">
              {isProcessing || isGeneratingViews || automatedRunState?.isRunning ? (
                <Loader2 className="w-5 h-5 animate-spin" />
              ) : (
                <ArrowRight className="w-5 h-5 transition-transform duration-300 group-hover:translate-x-0.5" />
              )}
              <span className="absolute top-2.5 right-2.5 w-2 h-2 rounded-full bg-emerald-400 ring-2 ring-brand-500 animate-pulse"></span>
            </div>
            <div className="max-w-0 overflow-hidden whitespace-nowrap opacity-0 group-hover:max-w-xs group-hover:opacity-100 group-hover:pr-5 transition-all duration-300 ease-out">
              <span className="text-xs font-bold tracking-wide">
                Run 4-Workflow Demo →
              </span>
            </div>
          </button>
        ) : (
          <button
            type="button"
            onClick={handleWorkflowExecution}
            disabled={isProcessing || isGeneratingViews}
            className={`group relative flex items-center h-12 rounded-full text-white shadow-xl border border-white/20 backdrop-blur-md transition-all duration-300 ease-out hover:shadow-2xl hover:scale-105 active:scale-95 cursor-pointer disabled:opacity-50 ${
              workflowMode === 'img2img_direct' 
                ? 'bg-teal-600 hover:bg-teal-700 shadow-teal-500/30 ring-2 ring-teal-500/20'
                : workflowMode === 'img2img_scraped'
                ? 'bg-sky-600 hover:bg-sky-700 shadow-sky-500/30 ring-2 ring-sky-500/20'
                : workflowMode === 'img23d_direct'
                ? 'bg-amber-600 hover:bg-amber-700 shadow-amber-500/30 ring-2 ring-amber-500/20'
                : 'bg-brand-500 hover:bg-brand-600 shadow-brand-500/30 ring-2 ring-brand-500/20'
            }`}
            title={`Execute ${workflowMode === 'img2img_direct' ? 'Workflow A' : workflowMode === 'img2img_scraped' ? 'Workflow B' : workflowMode === 'img23d_direct' ? 'Workflow C' : 'Workflow D'}`}
          >
            <div className="flex items-center justify-center w-12 h-12 flex-shrink-0 relative">
              {isProcessing || isGeneratingViews ? (
                <Loader2 className="w-5 h-5 animate-spin" />
              ) : (
                <ArrowRight className="w-5 h-5 transition-transform duration-300 group-hover:translate-x-0.5" />
              )}
              <span className="absolute top-2.5 right-2.5 w-2 h-2 rounded-full bg-emerald-400 ring-2 ring-brand-500 animate-pulse"></span>
            </div>
            <div className="max-w-0 overflow-hidden whitespace-nowrap opacity-0 group-hover:max-w-xs group-hover:opacity-100 group-hover:pr-5 transition-all duration-300 ease-out">
              <span className="text-xs font-bold tracking-wide">
                Execute {workflowMode === 'img2img_direct' ? 'Workflow A' : workflowMode === 'img2img_scraped' ? 'Workflow B' : workflowMode === 'img23d_direct' ? 'Workflow C' : 'Workflow D'} →
              </span>
            </div>
          </button>
        )}
      </div>
    </div>
  );
}
