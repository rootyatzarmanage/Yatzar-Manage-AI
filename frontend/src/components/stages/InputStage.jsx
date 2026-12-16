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
  Sparkles,
  Layers,
  Box,
  Zap,
  Wand2,
  ArrowRight,
  AlertCircle,
  Info,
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
    <div className="max-w-5xl mx-auto p-4 md:p-6 space-y-6">
      
      {/* 1. Workflow Selector Strip (4 Core Workflows) */}
      <div className="tailadmin-card p-5 bg-white dark:bg-[#131E3D] border border-[#E2E8F0] dark:border-[#1E2C52] rounded-2xl shadow-xs">
        <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-2 mb-4">
          <div>
            <div className="flex items-center gap-2">
              <span className="px-2.5 py-0.5 rounded-full text-[11px] font-bold bg-brand-500/10 text-brand-600 dark:text-brand-400 border border-brand-500/20">
                Phase 1: Workflow Selection
              </span>
              <h2 className="text-base font-bold text-[#1C2434] dark:text-white">
                Select Production Pipeline
              </h2>
            </div>
            <p className="text-xs text-[#64748B] dark:text-[#8D9CB8] mt-1">
              Choose between fast-track direct synthesis and autonomous web-researched pipelines.
            </p>
          </div>

          {/* Engine Status Tag */}
          <div className="flex items-center gap-2 text-[11px]">
            <span className="inline-flex items-center gap-1.5 px-2.5 py-1 rounded-lg bg-emerald-50 dark:bg-emerald-950/40 text-emerald-700 dark:text-emerald-300 border border-emerald-200 dark:border-emerald-800">
              <span className="w-1.5 h-1.5 rounded-full bg-emerald-500 animate-pulse"></span>
              Zero123++: Ready (CUDA)
            </span>
            <span className="inline-flex items-center gap-1.5 px-2.5 py-1 rounded-lg bg-purple-50 dark:bg-purple-950/40 text-purple-700 dark:text-purple-300 border border-purple-200 dark:border-purple-800">
              <span className="w-1.5 h-1.5 rounded-full bg-purple-500 animate-pulse"></span>
              Pixal3D: Ready (CUDA)
            </span>
          </div>
        </div>

        {/* Execution Mode Selector: Automated 4-Workflow Demo (Default) vs Single Workflow */}
        <div className="flex flex-col sm:flex-row sm:items-center justify-between p-3.5 mb-4 rounded-xl bg-slate-50 dark:bg-slate-900/60 border border-slate-200 dark:border-slate-800 gap-3">
          <div>
            <div className="flex items-center gap-2">
              <span className="px-2 py-0.5 rounded text-[10px] font-bold bg-brand-500 text-white">
                DEFAULT DEMO
              </span>
              <span className="text-xs font-bold text-slate-800 dark:text-slate-200">
                Automated 4-Workflow Sequence
              </span>
            </div>
            <p className="text-[11px] text-slate-500 mt-0.5">
              Runs Workflow 1 → 2 → 3 → 4 sequentially and renders side-by-side comparison dashboard.
            </p>
          </div>
          <div className="flex items-center gap-1.5 bg-white dark:bg-[#131E3D] p-1 rounded-xl border border-slate-200 dark:border-slate-800 flex-shrink-0">
            <button
              type="button"
              onClick={() => setPipelineMode('automated')}
              className={`px-3 py-1.5 rounded-lg text-xs font-bold transition-all flex items-center gap-1.5 cursor-pointer ${
                pipelineMode === 'automated'
                  ? 'bg-brand-500 text-white shadow-xs'
                  : 'text-slate-600 dark:text-slate-400 hover:text-slate-900 dark:hover:text-white'
              }`}
            >
              <RotateCw className="w-3.5 h-3.5" />
              <span>4-Workflow Demo (Default)</span>
            </button>
            <button
              type="button"
              onClick={() => setPipelineMode('single')}
              className={`px-3 py-1.5 rounded-lg text-xs font-bold transition-all flex items-center gap-1.5 cursor-pointer ${
                pipelineMode === 'single'
                  ? 'bg-brand-500 text-white shadow-xs'
                  : 'text-slate-600 dark:text-slate-400 hover:text-slate-900 dark:hover:text-white'
              }`}
            >
              <Layers className="w-3.5 h-3.5" />
              <span>Single Workflow</span>
            </button>
          </div>
        </div>

        {/* Conditional Content: Clean 4-Workflow Suite Overview vs Single Workflow Cards */}
        {pipelineMode === 'automated' ? (
          <div className="rounded-xl border border-brand-200 dark:border-brand-800/60 bg-brand-50/40 dark:bg-brand-950/20 p-4 space-y-2.5">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <span className="text-xs font-bold text-[#1C2434] dark:text-white flex items-center gap-1.5">
                <Sparkles className="w-4 h-4 text-brand-500" />
                <span>Automated 4-Workflow Suite Active — Sequential Execution &amp; Side-by-Side Comparison</span>
              </span>
              <span className="text-[11px] font-mono font-semibold px-2 py-0.5 rounded bg-brand-500/15 text-brand-600 dark:text-brand-400">
                WF1 → WF2 → WF3 → WF4
              </span>
            </div>
            <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-4 gap-2 text-[11px]">
              <div className="rounded-lg bg-white dark:bg-[#0F1832] border border-[#E2E8F0] dark:border-[#1E2C52] px-3 py-2">
                <span className="font-bold text-indigo-600 dark:text-indigo-400">WF1 • Direct NVS</span>
                <p className="text-[#64748B] dark:text-[#8D9CB8] mt-0.5">Uploaded photo → Zero123++ (6 angles)</p>
              </div>
              <div className="rounded-lg bg-white dark:bg-[#0F1832] border border-[#E2E8F0] dark:border-[#1E2C52] px-3 py-2">
                <span className="font-bold text-amber-600 dark:text-amber-400">WF2 • Researched NVS</span>
                <p className="text-[#64748B] dark:text-[#8D9CB8] mt-0.5">Web research → Eligible anchor → Zero123++</p>
              </div>
              <div className="rounded-lg bg-white dark:bg-[#0F1832] border border-[#E2E8F0] dark:border-[#1E2C52] px-3 py-2">
                <span className="font-bold text-blue-600 dark:text-blue-400">WF3 • Direct 3D</span>
                <p className="text-[#64748B] dark:text-[#8D9CB8] mt-0.5">Uploaded photo → Pixal3D GLB</p>
              </div>
              <div className="rounded-lg bg-white dark:bg-[#0F1832] border border-[#E2E8F0] dark:border-[#1E2C52] px-3 py-2">
                <span className="font-bold text-emerald-600 dark:text-emerald-400">WF4 • Multi-View 3D</span>
                <p className="text-[#64748B] dark:text-[#8D9CB8] mt-0.5">Researched real views → Pixal3D-MV GLB</p>
              </div>
            </div>
          </div>
        ) : (
          <>
            {/* The 4 Single-Workflow Selection Cards */}
            <div className="grid grid-cols-1 md:grid-cols-2 lg:grid-cols-4 gap-3.5">
              {/* Card A: Image -> Image (Without Scraping) */}
              <button
                type="button"
                onClick={() => {
                  setWorkflowMode('img2img_direct');
                  setPipelineMode('single');
                  updateActiveProduct({ workflowMode: 'img2img_direct', pipelineMode: 'single' });
                }}
                className={`text-left p-4 rounded-xl border-2 transition-all flex flex-col justify-between cursor-pointer ${
                  workflowMode === 'img2img_direct'
                    ? 'border-teal-500 bg-teal-50/50 dark:bg-teal-950/20 shadow-md ring-2 ring-teal-500/20'
                    : 'border-[#E2E8F0] dark:border-[#1E2C52] bg-[#F8FAFC] dark:bg-[#0F1832] hover:border-teal-400/50'
                }`}
              >
                <div>
                  <div className="flex items-center justify-between mb-2">
                    <span className="px-2 py-0.5 rounded text-[10px] font-bold uppercase tracking-wider bg-teal-100 dark:bg-teal-900/50 text-teal-700 dark:text-teal-300">
                      Workflow A
                    </span>
                    {workflowMode === 'img2img_direct' && (
                      <Check className="w-4 h-4 text-teal-600 dark:text-teal-400" />
                    )}
                  </div>
                  <div className="flex items-center gap-2 mb-1.5">
                    <div className="p-1.5 rounded-lg bg-teal-100 dark:bg-teal-900/40 text-teal-600 dark:text-teal-300">
                      <Wand2 className="w-4 h-4" />
                    </div>
                    <h3 className="text-xs font-bold text-[#1C2434] dark:text-white">
                      Image → Image
                    </h3>
                  </div>
                  <span className="inline-block text-[11px] font-semibold text-teal-700 dark:text-teal-300 mb-1.5">
                    ⚡ Without Scraping
                  </span>
                  <p className="text-[11px] text-[#64748B] dark:text-[#8D9CB8] leading-relaxed">
                    Upload 1 photo. Generate 6 canonical viewpoints (30°, 90°, 150°, 210°, 270°, 330°) directly via Zero123++.
                  </p>
                </div>
                <div className="mt-3 pt-2 border-t border-teal-200/50 dark:border-teal-900/40 text-[10px] text-teal-600 dark:text-teal-400 font-semibold flex items-center justify-between">
                  <span>Direct NVS</span>
                  <span>Fast Track →</span>
                </div>
              </button>

              {/* Card B: Image -> Image (With Scraping) */}
              <button
                type="button"
                onClick={() => {
                  setWorkflowMode('img2img_scraped');
                  setPipelineMode('single');
                  updateActiveProduct({ workflowMode: 'img2img_scraped', pipelineMode: 'single' });
                }}
                className={`text-left p-4 rounded-xl border-2 transition-all flex flex-col justify-between cursor-pointer ${
                  workflowMode === 'img2img_scraped'
                    ? 'border-sky-500 bg-sky-50/50 dark:bg-sky-950/20 shadow-md ring-2 ring-sky-500/20'
                    : 'border-[#E2E8F0] dark:border-[#1E2C52] bg-[#F8FAFC] dark:bg-[#0F1832] hover:border-sky-400/50'
                }`}
              >
                <div>
                  <div className="flex items-center justify-between mb-2">
                    <span className="px-2 py-0.5 rounded text-[10px] font-bold uppercase tracking-wider bg-sky-100 dark:bg-sky-900/50 text-sky-700 dark:text-sky-300">
                      Workflow B
                    </span>
                    {workflowMode === 'img2img_scraped' && (
                      <Check className="w-4 h-4 text-sky-600 dark:text-sky-400" />
                    )}
                  </div>
                  <div className="flex items-center gap-2 mb-1.5">
                    <div className="p-1.5 rounded-lg bg-sky-100 dark:bg-sky-900/40 text-sky-600 dark:text-sky-300">
                      <Search className="w-4 h-4" />
                    </div>
                    <h3 className="text-xs font-bold text-[#1C2434] dark:text-white">
                      Image → Image
                    </h3>
                  </div>
                  <span className="inline-block text-[11px] font-semibold text-sky-700 dark:text-sky-300 mb-1.5">
                    🔍 With Web Scraping
                  </span>
                  <p className="text-[11px] text-[#64748B] dark:text-[#8D9CB8] leading-relaxed">
                    Discover authentic product photos from web search, then pick scraped images and synthesize viewpoints for multi-angle review.
                  </p>
                </div>
                <div className="mt-3 pt-2 border-t border-sky-200/50 dark:border-sky-900/40 text-[10px] text-sky-600 dark:text-sky-400 font-semibold flex items-center justify-between">
                  <span>Researched NVS</span>
                  <span>Autonomous →</span>
                </div>
              </button>

              {/* Card C: Image -> 3D (Without Scraping) */}
              <button
                type="button"
                onClick={() => {
                  setWorkflowMode('img23d_direct');
                  setPipelineMode('single');
                  updateActiveProduct({ workflowMode: 'img23d_direct', pipelineMode: 'single' });
                }}
                className={`text-left p-4 rounded-xl border-2 transition-all flex flex-col justify-between cursor-pointer ${
                  workflowMode === 'img23d_direct'
                    ? 'border-amber-500 bg-amber-50/50 dark:bg-amber-950/20 shadow-md ring-2 ring-amber-500/20'
                    : 'border-[#E2E8F0] dark:border-[#1E2C52] bg-[#F8FAFC] dark:bg-[#0F1832] hover:border-amber-400/50'
                }`}
              >
                <div>
                  <div className="flex items-center justify-between mb-2">
                    <span className="px-2 py-0.5 rounded text-[10px] font-bold uppercase tracking-wider bg-amber-100 dark:bg-amber-900/50 text-amber-700 dark:text-amber-300">
                      Workflow C
                    </span>
                    {workflowMode === 'img23d_direct' && (
                      <Check className="w-4 h-4 text-amber-600 dark:text-amber-400" />
                    )}
                  </div>
                  <div className="flex items-center gap-2 mb-1.5">
                    <div className="p-1.5 rounded-lg bg-amber-100 dark:bg-amber-900/40 text-amber-600 dark:text-amber-300">
                      <Zap className="w-4 h-4" />
                    </div>
                    <h3 className="text-xs font-bold text-[#1C2434] dark:text-white">
                      Image → 3D
                    </h3>
                  </div>
                  <span className="inline-block text-[11px] font-semibold text-amber-700 dark:text-amber-300 mb-1.5">
                    ⚡ Without Scraping
                  </span>
                  <p className="text-[11px] text-[#64748B] dark:text-[#8D9CB8] leading-relaxed">
                    Accept 1 reference photo and generate GLB directly with Pixal3D. No web scraping delay.
                  </p>
                </div>
                <div className="mt-3 pt-2 border-t border-amber-200/50 dark:border-amber-900/40 text-[10px] text-amber-600 dark:text-amber-400 font-semibold flex items-center justify-between">
                  <span>Single-View Pixal3D Mesh</span>
                  <span>Fast Track →</span>
                </div>
              </button>

              {/* Card D: Image -> 3D (With Scraping) */}
              <button
                type="button"
                onClick={() => {
                  setWorkflowMode('img23d_scraped');
                  setPipelineMode('single');
                  updateActiveProduct({ workflowMode: 'img23d_scraped', pipelineMode: 'single' });
                }}
                className={`text-left p-4 rounded-xl border-2 transition-all flex flex-col justify-between cursor-pointer ${
                  workflowMode === 'img23d_scraped'
                    ? 'border-brand-500 bg-brand-50/50 dark:bg-brand-950/20 shadow-md ring-2 ring-brand-500/20'
                    : 'border-[#E2E8F0] dark:border-[#1E2C52] bg-[#F8FAFC] dark:bg-[#0F1832] hover:border-brand-400/50'
                }`}
              >
                <div>
                  <div className="flex items-center justify-between mb-2">
                    <span className="px-2 py-0.5 rounded text-[10px] font-bold uppercase tracking-wider bg-brand-100 dark:bg-brand-900/50 text-brand-700 dark:text-brand-300">
                      Workflow D
                    </span>
                    {workflowMode === 'img23d_scraped' && (
                      <Check className="w-4 h-4 text-brand-600 dark:text-brand-400" />
                    )}
                  </div>
                  <div className="flex items-center gap-2 mb-1.5">
                    <div className="p-1.5 rounded-lg bg-brand-100 dark:bg-brand-900/40 text-brand-600 dark:text-brand-300">
                      <Box className="w-4 h-4" />
                    </div>
                    <h3 className="text-xs font-bold text-[#1C2434] dark:text-white">
                      Image → 3D
                    </h3>
                  </div>
                  <span className="inline-block text-[11px] font-semibold text-brand-700 dark:text-brand-300 mb-1.5">
                    🎯 With Web Scraping
                  </span>
                  <p className="text-[11px] text-[#64748B] dark:text-[#8D9CB8] leading-relaxed">
                    Discover authentic product photos from web search, curate approved views, and reconstruct a 3D GLB mesh via Pixal3D.
                  </p>
                </div>
                <div className="mt-3 pt-2 border-t border-brand-200/50 dark:border-brand-900/40 text-[10px] text-brand-600 dark:text-brand-400 font-semibold flex items-center justify-between">
                  <span>Curated Single or Multi-View</span>
                  <span>Full Pipeline →</span>
                </div>
              </button>
            </div>

            {/* Selected Workflow Guidance Banner */}
            <div className="mt-4 p-3 rounded-xl bg-[#F8FAFC] dark:bg-[#0F1832] border border-[#E2E8F0] dark:border-[#1E2C52] flex items-center justify-between text-xs">
              <div className="flex items-center gap-2 text-[#1C2434] dark:text-white font-medium">
                <Info className="w-4 h-4 text-brand-500" />
                <span>
                  {workflowMode === 'img2img_direct' && "Mode: Upload 1 product reference image below, then click 'Synthesize Novel Views'. Zero123++ will generate 6 canonical angles directly."}
                  {workflowMode === 'img2img_scraped' && "Mode: Enter product query below, click 'Start Research'. Pipeline will scrape authentic web references and offer view synthesis in Stage 2."}
                  {workflowMode === 'img23d_direct' && "Mode: Fast-track 3D! Upload 1 product reference image below and click 'Generate 3D Directly'. Skips web research and reconstructs GLB via Pixal3D."}
                  {workflowMode === 'img23d_scraped' && "Mode: Full Research-to-3D! Enter product details, research references from web, curate single or multi-view photos, and reconstruct a GLB mesh."}
                </span>
              </div>
              <span className="text-[11px] font-mono font-semibold px-2 py-0.5 rounded bg-slate-200 dark:bg-slate-800 text-slate-700 dark:text-slate-300 whitespace-nowrap ml-3">
                {isScrapingWorkflow ? 'Requires Web Research' : 'Direct Execution'}
              </span>
            </div>
          </>
        )}

        {/* Quick Sample Presets & Isolated Pipeline Test Bar */}
        <div className="mt-3 pt-3 border-t border-[#E2E8F0] dark:border-[#1E2C52] flex flex-wrap items-center justify-between gap-2 text-xs">
          <div className="flex flex-wrap items-center gap-2">
            <span className="text-[11px] font-bold text-[#64748B] dark:text-[#8D9CB8] uppercase tracking-wider mr-1">
              ⚡ Test Presets:
            </span>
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
              className="px-2.5 py-1 rounded-lg text-xs font-semibold bg-emerald-50 dark:bg-emerald-950/40 text-emerald-700 dark:text-emerald-300 border border-emerald-200 dark:border-emerald-800 hover:bg-emerald-100 transition-colors cursor-pointer"
            >
              🔬 Remi Centrifuge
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
              className="px-2.5 py-1 rounded-lg text-xs font-semibold bg-rose-50 dark:bg-rose-950/40 text-rose-700 dark:text-rose-300 border border-rose-200 dark:border-rose-800 hover:bg-rose-100 transition-colors cursor-pointer"
            >
              🧯 Fire Extinguisher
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
              className="px-2.5 py-1 rounded-lg text-xs font-semibold bg-sky-50 dark:bg-sky-950/40 text-sky-700 dark:text-sky-300 border border-sky-200 dark:border-sky-800 hover:bg-sky-100 transition-colors cursor-pointer"
            >
              📽️ Laser Projector
            </button>
          </div>

          {copyFromOptions.length > 0 && (
            <div className="flex items-center gap-2">
              <label className="text-[11px] font-bold text-[#64748B] dark:text-[#8D9CB8] whitespace-nowrap">
                Copy Inputs From:
              </label>
              <select
                value=""
                data-testid="copy-inputs-select"
                onChange={(e) => {
                  const chosen = copyFromOptions.find((p) => p.id === e.target.value);
                  if (chosen) {
                    applyCleanInputCopy(chosen);
                    if (addNotification) {
                      addNotification(`Copied inputs from "${chosen.name || chosen.id}" safely without altering the original product.`, 'success');
                    }
                  }
                }}
                className="px-2.5 py-1.5 rounded-lg text-xs bg-[#F8FAFC] dark:bg-[#0F1832] border border-[#E2E8F0] dark:border-[#1E2C52] text-[#1C2434] dark:text-white max-w-[220px]"
              >
                <option value="">Select existing product...</option>
                {copyFromOptions.map((p) => (
                  <option key={p.id} value={p.id}>
                    {p.name || p.id} ({p.modelNumber || p.id})
                  </option>
                ))}
              </select>
            </div>
          )}

          <button
            type="button"
            onClick={initIsolatedTestProduct}
            className="flex items-center gap-1.5 px-3.5 py-1.5 rounded-xl text-xs font-bold bg-amber-500 hover:bg-amber-600 text-white shadow-sm transition-all hover:scale-[1.02] cursor-pointer"
          >
            <span>🧪 Initialize Isolated Test Product</span>
          </button>
        </div>
      </div>

      {/* Isolated Test Sandbox Banner */}
      {activeProduct?.is_isolated_test && (
        <div className="tailadmin-card p-4 bg-gradient-to-r from-amber-50 via-white to-orange-50/50 dark:from-amber-950/30 dark:via-[#131E3D] dark:to-orange-950/20 border-2 border-amber-300 dark:border-amber-700/60 rounded-2xl flex flex-wrap items-center justify-between gap-4">
          <div className="flex items-center gap-3">
            <div className="w-10 h-10 rounded-xl bg-amber-500 text-white flex items-center justify-center font-bold text-lg shadow-sm">
              🧪
            </div>
            <div>
              <div className="flex items-center gap-2">
                <h3 className="text-sm font-bold text-amber-950 dark:text-amber-200">
                  Isolated Pipeline Test Product Active
                </h3>
                <span className="text-[10px] font-bold px-2 py-0.5 rounded-full bg-amber-200 dark:bg-amber-900/60 text-amber-800 dark:text-amber-200 border border-amber-300 dark:border-amber-700">
                  SANDBOX RUN
                </span>
              </div>
              <p className="text-xs text-amber-800/80 dark:text-amber-300/80 mt-0.5">
                Outputs are temporary and isolated from production defaults. Runs execute live from initial input with genuine stage dependencies.
              </p>
            </div>
          </div>
          <button
            type="button"
            onClick={() => purgeIsolatedTestProduct()}
            className="px-3.5 py-1.5 text-xs font-semibold text-rose-700 dark:text-rose-300 bg-rose-50 dark:bg-rose-950/60 border border-rose-300 dark:border-rose-800 rounded-xl hover:bg-rose-100 transition-colors cursor-pointer"
          >
            Purge Test Artifacts
          </button>
        </div>
      )}

      {/* 2. Main Product Input Form */}
      <div className="tailadmin-card p-6 md:p-8 bg-white dark:bg-[#131E3D] border border-[#E2E8F0] dark:border-[#1E2C52] rounded-2xl shadow-xs">
        <div className="mb-6 flex items-center justify-between">
          <div>
            <h2 className="text-base font-bold text-[#1C2434] dark:text-white">
              {pipelineMode === 'automated'
                ? '4-Workflow Demo Product Input & Reference'
                : isScrapingWorkflow
                ? 'Product Research Specification'
                : 'Direct Reference Image & Metadata'}
            </h2>
            <p className="text-xs text-[#64748B] dark:text-[#8D9CB8] mt-0.5">
              {pipelineMode === 'automated'
                ? 'Provide your reference photo (for WF1 & WF3) and product details/SKU (for WF2 & WF4 web discovery).'
                : isScrapingWorkflow
                ? 'Provide search prompt or SKU so the autonomous agent can retrieve genuine product references.'
                : 'Upload your reference image. Metadata fields below are optional for direct execution.'}
            </p>
          </div>

          {pipelineMode !== 'automated' && !isScrapingWorkflow && (
            <span className="px-2.5 py-1 rounded-lg text-xs font-bold bg-amber-50 dark:bg-amber-950/40 text-amber-700 dark:text-amber-300 border border-amber-200 dark:border-amber-800">
              ⚡ Web Scraping Bypassed
            </span>
          )}
        </div>

        <div className="space-y-5">
          {/* Direct Mode: Primary Upload Card at Top */}
          <div>
            <div className="flex items-center justify-between mb-1.5">
              <label className="block text-xs font-bold text-[#1C2434] dark:text-white flex items-center gap-1.5">
                <Sparkles className="w-3.5 h-3.5 text-brand-500" />
                <span>Pick Reference Image to Perform Scraping &amp; 3D Reconstruction</span>
              </label>
              <span className="text-[10px] font-bold text-brand-600 dark:text-brand-400 bg-brand-50 dark:bg-brand-950/50 px-2 py-0.5 rounded border border-brand-200 dark:border-brand-800 uppercase">
                Required Reference
              </span>
            </div>

            <div className="p-3 mb-2.5 rounded-xl bg-brand-50/70 dark:bg-brand-950/30 border border-brand-200/60 dark:border-brand-800/40 text-xs text-brand-900 dark:text-brand-200 flex items-start gap-2.5">
              <Info className="w-4 h-4 text-brand-500 flex-shrink-0 mt-0.5" />
              <div>
                <p className="font-semibold text-xs text-brand-800 dark:text-brand-300">
                  Pick the reference image you need to perform scraping and 3D modeling
                </p>
                <p className="text-[11px] text-[#64748B] dark:text-[#8D9CB8] mt-0.5">
                  Upload your photo or click a Quick Test Preset below. Web scraping will search for authentic manufacturer photos, and prompt you to pick your approved reference for 3D generation.
                </p>
              </div>
            </div>

            <div className={`relative border-2 border-dashed rounded-2xl p-6 text-center transition-colors bg-[#F8FAFC]/50 dark:bg-[#0F1832]/60 group ${
              !isScrapingWorkflow && !draft.thumbnail
                ? 'border-brand-400 dark:border-brand-600 bg-brand-50/10'
                : 'border-[#CBD5E1] dark:border-[#1E2C52] hover:border-brand-500'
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
                      className="w-20 h-20 rounded-xl object-cover border border-[#E2E8F0] dark:border-[#1E2C52] shadow-sm"
                    />
                    <div className="text-left">
                      <p className="text-xs font-semibold text-emerald-600 dark:text-emerald-400 flex items-center gap-1.5">
                        <Check className="w-4 h-4" /> Reference Image Loaded
                      </p>
                      <p className="text-[11px] text-[#64748B] dark:text-[#8D9CB8] mt-0.5">
                        Ready for {workflowMode === 'img2img_direct' ? 'view synthesis' : workflowMode === 'img23d_direct' ? 'direct 3D reconstruction' : 'autonomous research'}
                      </p>
                      <span className="inline-block mt-1 text-[10px] font-medium text-brand-600 dark:text-brand-400 underline">
                        Click or drag new image to replace
                      </span>
                    </div>
                  </div>
                ) : (
                  <>
                    <UploadCloud className="w-9 h-9 text-[#94A3B8] dark:text-[#62718E] group-hover:text-brand-500 group-hover:scale-110 transition-all duration-200 mb-2" />
                    <span className="text-xs font-semibold text-[#1C2434] dark:text-white">
                      Click to upload primary reference image
                    </span>
                    <span className="text-[11px] text-[#64748B] dark:text-[#8D9CB8] mt-0.5">
                      PNG, JPG, WEBP (product on neutral or clear background recommended)
                    </span>
                  </>
                )}
              </div>
            </div>
          </div>

          {/* Product Prompt / Description */}
          <div>
            <div className="flex items-center justify-between mb-1.5">
              <label className="block text-xs font-semibold text-[#1C2434] dark:text-white">
                Product Name / Query Description {isScrapingWorkflow ? '(Required for Search)' : '(Optional Metadata)'}
              </label>
              {isScrapingWorkflow && (
                <span className="text-[10px] font-bold text-sky-600 uppercase">
                  Required for web discovery
                </span>
              )}
            </div>
            <textarea
              rows={2}
              value={draft.prompt}
              onChange={(e) => handleChange('prompt', e.target.value)}
              onBlur={() => handleBlur('prompt')}
              placeholder={isScrapingWorkflow 
                ? "e.g. Centrifuge 5424 R refrigerated microcentrifuge, rotary knobs, Eppendorf" 
                : "e.g. Laboratory Benchtop Centrifuge"}
              className="w-full px-4 py-2.5 text-xs bg-[#F8FAFC] dark:bg-[#0F1832] border border-[#E2E8F0] dark:border-[#1E2C52] rounded-xl text-[#1C2434] dark:text-white placeholder-[#94A3B8] dark:placeholder-[#62718E] focus:outline-none focus:ring-2 focus:ring-brand-500/20 focus:border-brand-500 transition-all"
            />
          </div>

          {/* Product SKU / Record ID & Display Title */}
          <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
            <div>
              <div className="flex items-center justify-between mb-1.5">
                <label className="block text-xs font-semibold text-[#1C2434] dark:text-white">
                  Product SKU / Code
                </label>
                <span className="text-[10px] font-mono text-[#64748B] dark:text-[#8D9CB8]" title="Immutable internal database record ID">
                  ID: {activeProduct?.id || draft.id}
                </span>
              </div>
              <input
                type="text"
                value={draft.sku}
                onChange={(e) => handleChange('sku', e.target.value)}
                onBlur={() => handleBlur('sku')}
                placeholder="e.g. REM-CEN-C-852"
                className="w-full px-4 py-2.5 text-xs bg-[#F8FAFC] dark:bg-[#0F1832] border border-[#E2E8F0] dark:border-[#1E2C52] rounded-xl text-[#1C2434] dark:text-white placeholder-[#94A3B8] dark:placeholder-[#62718E] focus:outline-none focus:ring-2 focus:ring-brand-500/20 focus:border-brand-500 transition-all"
              />
            </div>
            <div>
              <label className="block text-xs font-semibold text-[#1C2434] dark:text-white mb-1.5">
                Display Title
              </label>
              <input
                type="text"
                value={draft.name}
                onChange={(e) => handleChange('name', e.target.value)}
                onBlur={() => handleBlur('name')}
                placeholder="e.g. Refrigerated Centrifuge 5424 R"
                className="w-full px-4 py-2.5 text-xs bg-[#F8FAFC] dark:bg-[#0F1832] border border-[#E2E8F0] dark:border-[#1E2C52] rounded-xl text-[#1C2434] dark:text-white placeholder-[#94A3B8] dark:placeholder-[#62718E] focus:outline-none focus:ring-2 focus:ring-brand-500/20 focus:border-brand-500 transition-all"
              />
            </div>
          </div>

          {/* Model Number & Category */}
          <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
            <div>
              <label className="block text-xs font-semibold text-[#1C2434] dark:text-white mb-1.5">
                Model Number / Article Number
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

          {/* Action Footer with Job Awareness and Dynamic Workflow Launch */}
          <div className="pt-4 border-t border-[#E2E8F0] dark:border-[#1E2C52] flex flex-col sm:flex-row sm:items-center justify-between gap-3">
            {isProcessing || isGeneratingViews ? (
              <div className="flex items-center gap-2 text-xs text-brand-600 dark:text-brand-400">
                <Loader2 className="w-4 h-4 animate-spin text-brand-500" />
                <span className="font-semibold">
                  {isGeneratingViews ? 'Synthesizing 6 viewpoints via Zero123++...' : activeResearchJob?.current_phase || 'Researching in background'}
                </span>
                {activeResearchJob?.executionTime && (
                  <span className="font-mono text-[11px] text-[#64748B] dark:text-[#8D9CB8]">({activeResearchJob.executionTime})</span>
                )}
              </div>
            ) : pipelineMode === 'automated' ? (
              <div className="text-xs text-[#64748B] dark:text-[#8D9CB8]">
                ✨ <strong className="text-slate-800 dark:text-slate-200">Default Mode:</strong> Automated 4-Workflow Demo runs 1→2→3→4 sequentially with comparison dashboard.
              </div>
            ) : (
              <div className="text-xs text-[#64748B] dark:text-[#8D9CB8]">
                {workflowMode === 'img2img_direct' && "⚡ Ready to generate 6 viewpoints without web scraping."}
                {workflowMode === 'img2img_scraped' && "🔍 Ready to start autonomous research & scraping."}
                {workflowMode === 'img23d_direct' && "⚡ Ready for instant single-view Pixal3D reconstruction."}
                {workflowMode === 'img23d_scraped' && "🎯 Ready for complete multi-view Pixal3D pipeline."}
              </div>
            )}

            <div className="flex items-center gap-2">
              <button
                type="button"
                onClick={() => setCurrentStage(6)}
                className="px-3.5 py-2.5 text-xs font-semibold rounded-xl border border-slate-300 dark:border-slate-700 text-slate-700 dark:text-slate-300 hover:bg-slate-100 dark:hover:bg-slate-800 transition-colors cursor-pointer"
              >
                Comparison Dashboard →
              </button>

              {pipelineMode === 'automated' ? (
                <button
                  type="button"
                  onClick={handleAutomatedExecution}
                  disabled={isProcessing || isGeneratingViews || automatedRunState?.isRunning}
                  className="flex items-center gap-2 px-6 py-2.5 text-xs font-bold text-white rounded-xl shadow-md bg-brand-500 hover:bg-brand-600 hover:scale-[1.01] active:scale-[0.99] transition-all shadow-brand-500/25 cursor-pointer disabled:bg-slate-400 dark:disabled:bg-slate-700"
                >
                  {automatedRunState?.isRunning ? (
                    <>
                      <Loader2 className="w-3.5 h-3.5 animate-spin" />
                      <span>Running Demo (Step {automatedRunState.currentStep} of 4)...</span>
                    </>
                  ) : (
                    <>
                      <Sparkles className="w-4 h-4" />
                      <span>Run All 4 Workflows (Automated Demo)</span>
                      <ArrowRight className="w-3.5 h-3.5 ml-1" />
                    </>
                  )}
                </button>
              ) : (
                <button
                  type="button"
                  onClick={handleWorkflowExecution}
                  disabled={isProcessing || isGeneratingViews}
                  className={`flex items-center gap-2 px-6 py-2.5 text-xs font-semibold text-white rounded-xl shadow-md transition-all hover:scale-[1.01] active:scale-[0.99] disabled:bg-slate-400 dark:disabled:bg-slate-700 cursor-pointer ${
                    workflowMode === 'img2img_direct' 
                      ? 'bg-teal-600 hover:bg-teal-700 shadow-teal-500/25'
                      : workflowMode === 'img2img_scraped'
                      ? 'bg-sky-600 hover:bg-sky-700 shadow-sky-500/25'
                      : workflowMode === 'img23d_direct'
                      ? 'bg-amber-600 hover:bg-amber-700 shadow-amber-500/25'
                      : 'bg-brand-500 hover:bg-brand-600 shadow-brand-500/25'
                  }`}
                >
                  {isProcessing || isGeneratingViews ? (
                    <>
                      <Loader2 className="w-3.5 h-3.5 animate-spin" />
                      <span>Processing Pipeline...</span>
                    </>
                  ) : (
                    <>
                      {workflowMode === 'img2img_direct' && (
                        <>
                          <Wand2 className="w-3.5 h-3.5" />
                          <span>Synthesize Novel Views (Without Scraping)</span>
                        </>
                      )}
                      {workflowMode === 'img2img_scraped' && (
                        <>
                          <Search className="w-3.5 h-3.5" />
                          <span>Start Research &amp; Synthesis Pipeline</span>
                        </>
                      )}
                      {workflowMode === 'img23d_direct' && (
                        <>
                          <Zap className="w-3.5 h-3.5" />
                          <span>Generate 3D Directly (Without Scraping)</span>
                        </>
                      )}
                      {workflowMode === 'img23d_scraped' && (
                        <>
                          <Box className="w-3.5 h-3.5" />
                          <span>Start Autonomous 3D Pipeline</span>
                        </>
                      )}
                      <ArrowRight className="w-3.5 h-3.5 ml-1" />
                    </>
                  )}
                </button>
              )}

              {pipelineMode === 'single' && (
                <button
                  type="button"
                  onClick={handleAutomatedExecution}
                  disabled={isProcessing || isGeneratingViews || automatedRunState?.isRunning}
                  className="hidden sm:flex items-center gap-1.5 px-3.5 py-2.5 text-xs font-semibold text-slate-700 dark:text-slate-300 border border-slate-300 dark:border-slate-700 hover:bg-slate-100 dark:hover:bg-slate-800 rounded-xl transition-all cursor-pointer"
                  title="Run all 4 workflows sequentially in automated comparison mode"
                >
                  <Sparkles className="w-3.5 h-3.5 text-brand-500" />
                  <span>4-Workflow Demo</span>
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
