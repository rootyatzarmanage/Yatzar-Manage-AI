import React, { useState, useEffect, useRef, useCallback } from 'react';
import { useProducts } from '../../context/productContextCore';
import { validate3D, getJobArtifacts } from '../../services/api';
import { downloadPipelineReport } from '../../services/reportGenerator';
import { extractArtifactLineageUrls, resolveAssetUrl, sanitizeDownloadFilename } from '../../utils/urlUtils';
import ThreeCADViewer from '../viewport/ThreeCADViewer';
import {
  CheckCircle2,
  XCircle,
  Download,
  ArrowLeft,
  ShieldCheck,
  AlertCircle,
  Loader2,
  Trash2,
  Lock,
  FileText,
} from 'lucide-react';

export default function Approval3DStage() {
  const {
    activeProduct,
    updateActiveProduct,
    setCurrentStage,
    deleteProduct,
    workflowMode,
    automatedRunState,
  } = useProducts();

  const [validating, setValidating] = useState(false);
  const [validationResult, setValidationResult] = useState(activeProduct?.validationResult || null);
  const [artifactsList, setArtifactsList] = useState(activeProduct?.reconstructionArtifacts || []);
  const [inspectRawGlb, setInspectRawGlb] = useState(false);
  const [confirmDelete, setConfirmDelete] = useState(false);
  const [deleting, setDeleting] = useState(false);

  const activeIdRef = useRef(activeProduct?.id);
  const activeModelUrlRef = useRef(activeProduct?.modelUrl);

  const runValidation = useCallback(async () => {
    const currentId = activeProduct?.id;
    const currentModelUrl = activeProduct?.modelUrl;
    const currentModelPath = activeProduct?.modelPath;
    const currentJobId = activeProduct?.reconstructionJobId;
    if (!currentModelUrl) return;

    setValidating(true);
    try {
      const res = await validate3D({
        model_url: currentModelUrl,
        model_path: currentModelPath,
        job_id: currentJobId,
        product_id: currentId,
      });
      const normalizedVal = res?.validation ? { ...res.validation, status: res.status } : res;
      if (activeIdRef.current === currentId) {
        setValidationResult(normalizedVal);
      }
      updateActiveProduct({
        validationResult: normalizedVal,
        status: normalizedVal?.valid !== false ? 'APPROVED' : 'FAILED',
      });
    } catch (err) {
      console.error('Validation error:', err);
      const fallbackFail = {
        valid: false,
        error_code: err.error_code || 'VALIDATION_ERROR',
        error: err.message || 'Mesh asset validation failed.',
      };
      if (activeIdRef.current === currentId) {
        setValidationResult(fallbackFail);
      }
      updateActiveProduct({ validationResult: fallbackFail, status: 'FAILED' });
    } finally {
      if (activeIdRef.current === currentId) {
        setValidating(false);
      }
    }
  }, [activeProduct, updateActiveProduct]);

  useEffect(() => {
    activeIdRef.current = activeProduct?.id;
    activeModelUrlRef.current = activeProduct?.modelUrl;
    setValidationResult(activeProduct?.validationResult || null);
    setArtifactsList(activeProduct?.reconstructionArtifacts || []);
    setInspectRawGlb(false);
  }, [activeProduct?.id, activeProduct?.modelUrl, activeProduct?.validationResult, activeProduct?.reconstructionArtifacts]);

  useEffect(() => {
    if (activeProduct?.modelUrl && !activeProduct?.validationResult && !validating) {
      runValidation();
    }
  }, [activeProduct?.id, activeProduct?.modelUrl, activeProduct?.validationResult, validating, runValidation]);

  useEffect(() => {
    const lookupKey = activeProduct?.reconstructionJobId || activeProduct?.id;
    if (!lookupKey || !activeProduct?.modelUrl || (activeProduct?.reconstructionArtifacts?.length > 0)) {
      return;
    }
    let cancelled = false;
    getJobArtifacts(lookupKey).then((res) => {
      if (!cancelled && res?.success && Array.isArray(res.artifacts)) {
        setArtifactsList(res.artifacts);
      }
    });
    return () => { cancelled = true; };
  }, [activeProduct?.id, activeProduct?.reconstructionJobId, activeProduct?.modelUrl, activeProduct?.reconstructionArtifacts?.length]);

  const handleDeleteProduct = async () => {
    if (!confirmDelete) {
      setConfirmDelete(true);
      setTimeout(() => setConfirmDelete(false), 5000);
      return;
    }
    setDeleting(true);
    try {
      await deleteProduct(activeProduct?.id);
    } catch (err) {
      console.error('Delete product error:', err);
    } finally {
      setDeleting(false);
    }
  };

  const artifactLineage = extractArtifactLineageUrls(activeProduct, artifactsList);
  const cleanedUrl = artifactLineage.cleanedUrl || resolveAssetUrl(activeProduct?.modelUrl);
  const rawUrl = artifactLineage.rawUrl;
  const activeInspectUrl = (inspectRawGlb && rawUrl) ? rawUrl : cleanedUrl;

  const handleDownloadGLB = (rawVersion = false) => {
    const targetUrl = rawVersion ? rawUrl : cleanedUrl;
    if (!targetUrl) return;
    const link = document.createElement('a');
    link.href = targetUrl;
    link.download = sanitizeDownloadFilename(
      `${activeProduct?.name || 'model'}${rawVersion ? '_raw_uncleaned' : ''}`,
      'glb'
    );
    document.body.appendChild(link);
    link.click();
    document.body.removeChild(link);
  };

  const handleDownloadReport = () => {
    downloadPipelineReport({
      product: activeProduct,
      workflowMode: activeProduct?.workflowMode || workflowMode || 'img23d_scraped',
      pipelineMode: activeProduct?.workflowMode === 'all_4' ? 'automated' : 'single',
      automatedRunState,
      validationResult,
      renderedViews: activeProduct?.renderedViews
    });
  };

  const normalizedValidation = validationResult?.validation || validationResult || null;
  const rawChecks = normalizedValidation?.checks || {};
  const hasModelUrl = Boolean(activeProduct?.modelUrl);
  const assetAvailable = rawChecks.asset_exists ?? rawChecks.asset_available ?? hasModelUrl;
  const meshPassed = rawChecks.asset_readable ?? rawChecks.mesh_validation_passed ?? Boolean(
    normalizedValidation?.quality_axes?.artifact_integrity?.passed ?? (normalizedValidation?.valid !== false && hasModelUrl)
  );
  const checks = {
    generation_completed: rawChecks.generation_completed ?? (hasModelUrl && Boolean(assetAvailable)),
    asset_exists: Boolean(assetAvailable),
    asset_readable: Boolean(meshPassed),
    watertight:
      rawChecks.watertight ??
      rawChecks.is_watertight ??
      normalizedValidation?.is_watertight ??
      activeProduct?.meshStats?.watertight ??
      null,
    euler_characteristic:
      rawChecks.euler_characteristic ??
      normalizedValidation?.euler_characteristic ??
      normalizedValidation?.mesh_stats?.euler_characteristic ??
      activeProduct?.meshStats?.euler_characteristic ??
      null,
  };
  const qaWarnings = normalizedValidation?.qa_warnings || activeProduct?.qaWarnings || [];

  const isValid = normalizedValidation?.valid !== false && hasModelUrl;

  if (!activeProduct?.modelUrl) {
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
              Generated 3D Model Asset Required
            </h2>
            <p className="text-xs text-[#64748B] dark:text-[#8D9CB8] max-w-md mx-auto mt-1">
              3D Approval and mesh validation require a completed 3D reconstruction model. Please execute 3D Reconstruction in Stage 3 first.
            </p>
          </div>
          <button
            type="button"
            onClick={() => setCurrentStage(3)}
            className="px-5 py-2.5 text-xs font-bold text-white bg-brand-500 hover:bg-brand-600 rounded-xl shadow-sm transition-all hover:scale-[1.02] cursor-pointer"
          >
            ← Return to Stage 3: 3D Generate
          </button>
        </div>
      </div>
    );
  }

  return (
    <div className="max-w-6xl mx-auto p-4 md:p-6 space-y-4">
      {/* 1. Minimalist Validation Header */}
      <div className="tailadmin-card px-5 py-4 bg-white dark:bg-[#12151D] flex flex-wrap items-center justify-between gap-4">
        <div className="flex items-center gap-3">
          <div className={`w-9 h-9 rounded-lg flex items-center justify-center ${
            isValid ? 'bg-emerald-500/15 text-emerald-600 dark:text-emerald-400' : 'bg-rose-500/15 text-rose-600 dark:text-rose-400'
          }`}>
            {isValid ? <ShieldCheck className="w-5 h-5" /> : <AlertCircle className="w-5 h-5" />}
          </div>
          <div>
            <div className="flex items-center gap-2">
              <h2 className="text-sm font-semibold text-[#09090B] dark:text-white">
                {validating ? 'Validating 3D Mesh...' : isValid ? '3D Approval Passed' : '3D Approval Failed'}
              </h2>
              <span className="text-[11px] font-mono text-[#71717A]">{activeProduct.modelUrl.split('/').pop()}</span>
            </div>
            {qaWarnings.length > 0 && (
              <p className="text-[11px] text-amber-600 dark:text-amber-400 mt-0.5">
                {qaWarnings[0]}
              </p>
            )}
          </div>
        </div>

        {isValid && (
          <div className="flex items-center gap-2">
            <button
              onClick={handleDownloadReport}
              className="flex items-center gap-1.5 px-3 py-1.5 text-xs font-medium text-[#09090B] dark:text-zinc-200 bg-white dark:bg-[#161922] hover:bg-[#F4F4F5] dark:hover:bg-white/[0.06] border border-[#E4E4E7] dark:border-white/[0.1] rounded-lg transition-colors cursor-pointer"
            >
              <FileText className="w-3.5 h-3.5 text-[#71717A]" />
              <span>Report</span>
            </button>

            <button
              onClick={() => handleDownloadGLB(false)}
              className="flex items-center gap-1.5 px-3.5 py-1.5 text-xs font-medium text-white dark:text-[#09090B] bg-[#09090B] hover:bg-[#27272A] dark:bg-white dark:hover:bg-[#E4E4E7] rounded-lg transition-colors cursor-pointer"
            >
              <Download className="w-3.5 h-3.5" />
              <span>Download .GLB</span>
            </button>
            {rawUrl && (
              <button
                onClick={() => handleDownloadGLB(true)}
                className="flex items-center gap-1.5 px-3 py-1.5 text-xs font-medium text-[#71717A] hover:text-[#09090B] dark:hover:text-white border border-[#E4E4E7] dark:border-white/[0.1] rounded-lg cursor-pointer"
              >
                <span>Raw .GLB</span>
              </button>
            )}
          </div>
        )}
      </div>

      {/* 2. Essential Validation Metrics */}
      <div className="tailadmin-card p-4 bg-white dark:bg-[#12151D] space-y-3">
        <div className="grid grid-cols-2 lg:grid-cols-4 gap-3 text-xs">
          <div className="p-3 rounded-lg bg-[#F8F9FB] dark:bg-[#161922] border border-[#E4E4E7] dark:border-white/[0.06]">
            <div className="flex items-center justify-between mb-1">
              <span className="text-[#71717A] text-[11px]">Generation</span>
              {checks.generation_completed ? <CheckCircle2 className="w-3.5 h-3.5 text-emerald-500" /> : <XCircle className="w-3.5 h-3.5 text-rose-500" />}
            </div>
            <span className="font-semibold text-[#09090B] dark:text-white">{checks.generation_completed ? 'Generated' : 'Missing'}</span>
          </div>

          <div className="p-3 rounded-lg bg-[#F8F9FB] dark:bg-[#161922] border border-[#E4E4E7] dark:border-white/[0.06]">
            <div className="flex items-center justify-between mb-1">
              <span className="text-[#71717A] text-[11px]">Asset File</span>
              {checks.asset_exists ? <CheckCircle2 className="w-3.5 h-3.5 text-emerald-500" /> : <XCircle className="w-3.5 h-3.5 text-rose-500" />}
            </div>
            <span className="font-semibold text-[#09090B] dark:text-white">{checks.asset_exists ? 'Available' : 'Missing'}</span>
          </div>

          <div className="p-3 rounded-lg bg-[#F8F9FB] dark:bg-[#161922] border border-[#E4E4E7] dark:border-white/[0.06]">
            <div className="flex items-center justify-between mb-1">
              <span className="text-[#71717A] text-[11px]">Viewer Load</span>
              {checks.asset_readable ? <CheckCircle2 className="w-3.5 h-3.5 text-emerald-500" /> : <XCircle className="w-3.5 h-3.5 text-rose-500" />}
            </div>
            <span className="font-semibold text-[#09090B] dark:text-white">{checks.asset_readable ? 'Loadable' : 'Unreadable'}</span>
          </div>

          <div className="p-3 rounded-lg bg-[#F8F9FB] dark:bg-[#161922] border border-[#E4E4E7] dark:border-white/[0.06]">
            <div className="flex items-center justify-between mb-1">
              <span className="text-[#71717A] text-[11px]">Manifold</span>
              {checks.watertight ? <CheckCircle2 className="w-3.5 h-3.5 text-emerald-500" /> : <XCircle className="w-3.5 h-3.5 text-amber-500" />}
            </div>
            <span className="font-semibold text-[#09090B] dark:text-white">
              {checks.watertight === true ? 'Watertight' : checks.watertight === false ? 'Open Boundaries' : 'Unverified'}
            </span>
          </div>
        </div>

        {/* Collapsible Technical Lineage Details */}
        {(() => {
          const qaAxes = normalizedValidation?.quality_axes || null;
          const topo = qaAxes?.topological_quality || {};
          const tex = qaAxes?.texture_completeness || {};
          const geom = qaAxes?.geometric_validity || {};
          const rawComps = topo.raw_indexed_components ?? normalizedValidation?.raw_indexed_components ?? activeProduct?.meshStats?.raw_indexed_components;
          const geomComps = topo.geometric_components ?? normalizedValidation?.geometric_components ?? activeProduct?.meshStats?.geometric_components ?? activeProduct?.meshStats?.components;

          return (
            <details className="text-xs">
              <summary className="cursor-pointer text-[11px] font-medium text-[#71717A] hover:text-[#09090B] dark:hover:text-white">
                Technical Mesh Details (Euler χ = {checks.euler_characteristic ?? 'N/A'})
              </summary>
              <div className="mt-2.5 grid grid-cols-1 md:grid-cols-3 gap-2.5 text-[11px]">
                <div className="p-2.5 rounded-lg bg-[#F8F9FB] dark:bg-[#161922] border border-[#E4E4E7] dark:border-white/[0.06]">
                  <span className="text-[#71717A] block">Topology</span>
                  <span className="font-mono font-medium text-[#09090B] dark:text-white">
                    {geomComps != null ? `${geomComps} shells` : 'Unmeasured'}
                    {rawComps != null && rawComps !== geomComps ? ` · ${rawComps} raw` : ''}
                  </span>
                </div>
                <div className="p-2.5 rounded-lg bg-[#F8F9FB] dark:bg-[#161922] border border-[#E4E4E7] dark:border-white/[0.06]">
                  <span className="text-[#71717A] block">Textures &amp; Winding</span>
                  <span className="font-medium text-[#09090B] dark:text-white">
                    {tex.has_uvs === false ? 'Missing UVs' : `${tex.texture_count ?? 0} tex`} · {geom.is_winding_consistent === false ? 'Inconsistent' : 'OK'}
                  </span>
                </div>
                <div className="p-2.5 rounded-lg bg-[#F8F9FB] dark:bg-[#161922] border border-[#E4E4E7] dark:border-white/[0.06]">
                  <span className="text-[#71717A] block">Artifact Hash</span>
                  <span className="font-mono text-[#09090B] dark:text-white truncate block">
                    {artifactLineage.cleanedSha256 ? artifactLineage.cleanedSha256.slice(0, 16) : qaAxes?.production_suitability || 'pending'}
                  </span>
                </div>
              </div>
            </details>
          );
        })()}
      </div>

      {/* 3. 3D Model Viewport */}
      <div className="tailadmin-card p-6 bg-white dark:bg-[#131E3D]">
        <div className="flex flex-wrap items-center justify-between gap-2 mb-3">
          <h2 className="text-xs font-bold uppercase tracking-wider text-[#1C2434] dark:text-white">
            Final 3D Asset Inspection
          </h2>
          {rawUrl && (
            <div className="flex items-center gap-1.5 text-[11px]">
              <button
                type="button"
                onClick={() => setInspectRawGlb(false)}
                className={`px-2.5 py-1 rounded-lg font-semibold cursor-pointer ${!inspectRawGlb ? 'bg-brand-600 text-white' : 'bg-slate-100 dark:bg-slate-800 text-slate-600 dark:text-slate-300'}`}
              >
                Cleaned Final GLB
              </button>
              <button
                type="button"
                onClick={() => setInspectRawGlb(true)}
                className={`px-2.5 py-1 rounded-lg font-semibold cursor-pointer ${inspectRawGlb ? 'bg-amber-600 text-white' : 'bg-slate-100 dark:bg-slate-800 text-slate-600 dark:text-slate-300'}`}
              >
                Raw Uncleaned GLB
              </button>
            </div>
          )}
        </div>
        <ThreeCADViewer
          modelUrl={activeInspectUrl}
          productName={`${activeProduct?.name || '3D Product Model'}${inspectRawGlb && rawUrl ? ' (Raw Uncleaned)' : ''}`}
          meshStats={activeProduct?.meshStats}
        />

        {/* Footer Navigation */}
        <div className="flex items-center justify-between pt-4 mt-4 border-t border-[#E2E8F0] dark:border-[#1E2C52]">
          <div className="flex items-center gap-3">
            <button
              onClick={() => setCurrentStage(3)}
              className="flex items-center gap-2 px-4 py-2 text-xs font-semibold text-[#64748B] dark:text-[#8D9CB8] bg-white dark:bg-[#131E3D] hover:bg-[#F1F5F9] dark:hover:bg-[#172449] border border-[#CBD5E1] dark:border-[#1E2C52] rounded-xl transition-colors"
            >
              <ArrowLeft className="w-3.5 h-3.5" />
              <span>Back to 3D Generation</span>
            </button>

            <button
              onClick={handleDeleteProduct}
              disabled={deleting}
              className={`flex items-center gap-1.5 px-3.5 py-2 text-xs font-semibold rounded-xl transition-all border ${
                confirmDelete
                  ? 'bg-rose-600 text-white border-rose-600 shadow-sm animate-pulse'
                  : 'text-rose-600 dark:text-rose-400 bg-rose-50 dark:bg-rose-950/30 hover:bg-rose-100 dark:hover:bg-rose-900/40 border-rose-200 dark:border-rose-900/50'
              }`}
              title="Completely delete this product and all stored assets"
            >
              {deleting ? <Loader2 className="w-3.5 h-3.5 animate-spin" /> : <Trash2 className="w-3.5 h-3.5" />}
              <span>{confirmDelete ? "Click to Confirm Permanent Deletion" : "Delete Product & Assets"}</span>
            </button>
          </div>

          <div className="flex items-center gap-3">
            <button
              onClick={handleDownloadReport}
              className="flex items-center gap-1.5 px-4 py-2 text-xs font-semibold text-brand-600 dark:text-brand-400 bg-brand-50 dark:bg-brand-950/30 hover:bg-brand-100 dark:hover:bg-brand-900/40 border border-brand-200 dark:border-brand-800 rounded-xl transition-all cursor-pointer"
              title="Download full pipeline audit report"
            >
              <FileText className="w-3.5 h-3.5" />
              <span>Download Report</span>
            </button>

            <button
              onClick={() => handleDownloadGLB(false)}
              disabled={!isValid}
              className="flex items-center gap-1.5 px-4 py-2 text-xs font-semibold text-[#1C2434] dark:text-white bg-slate-100 dark:bg-slate-800 hover:bg-slate-200 dark:hover:bg-slate-700 disabled:opacity-50 rounded-xl transition-all cursor-pointer"
            >
              <Download className="w-3.5 h-3.5" />
              <span>Download .GLB</span>
            </button>

            <button
              onClick={() => {
                updateActiveProduct({ currentStage: 5 });
                setCurrentStage(5);
              }}
              disabled={!isValid}
              className="flex items-center gap-2 px-6 py-2.5 text-xs font-semibold text-white bg-brand-500 hover:bg-brand-600 disabled:bg-slate-400 rounded-xl shadow-md shadow-brand-500/25 transition-all hover:scale-[1.01] active:scale-[0.99]"
            >
              <FileText className="w-3.5 h-3.5" />
              <span>Generate Product Reference Sheet</span>
            </button>
          </div>
        </div>

      </div>
    </div>
  );
}
