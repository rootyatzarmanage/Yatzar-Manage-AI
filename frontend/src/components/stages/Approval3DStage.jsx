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
    <div className="max-w-6xl mx-auto p-4 md:p-6 space-y-5">
      {/* 1. Header Banner */}
      <div className={`tailadmin-card p-5 border shadow-xs flex flex-wrap items-center justify-between gap-4 ${
        isValid 
          ? 'bg-gradient-to-r from-emerald-50 via-white to-brand-50/40 dark:from-[#131E3D] dark:via-[#0F1A34] dark:to-emerald-950/20 border-emerald-200 dark:border-[#1E2C52]' 
          : 'bg-rose-50 dark:bg-rose-950/30 border-rose-200 dark:border-rose-900/60'
      }`}>
        <div className="flex items-center gap-3">
          <div className={`w-10 h-10 rounded-xl flex items-center justify-center shadow-md ${
            isValid ? 'bg-emerald-500 text-white shadow-emerald-500/30' : 'bg-rose-500 text-white shadow-rose-500/30'
          }`}>
            {isValid ? <ShieldCheck className="w-6 h-6" /> : <AlertCircle className="w-6 h-6" />}
          </div>
          <div>
            <div className="flex items-center gap-2">
              <h2 className="text-sm font-bold text-[#1C2434] dark:text-white">
                {validating ? 'Validating 3D Mesh Asset...' : isValid ? '3D Approval: PASSED' : '3D Approval: FAILED'}
              </h2>
              {isValid && (
                <span className="px-2.5 py-0.5 rounded-full text-[10px] font-bold bg-emerald-100 dark:bg-emerald-950/60 text-emerald-700 dark:text-emerald-400 border border-emerald-200 dark:border-emerald-800">
                  MODEL READY
                </span>
              )}
            </div>
            <p className="text-xs text-[#64748B] dark:text-[#8D9CB8]">
              {isValid 
                ? 'Automated sanity checks confirmed: GLB file exists on disk and passed structural mesh validation.'
                : validationResult?.error || 'Generated asset failed validation sanity checks.'}
            </p>
            {qaWarnings.length > 0 && (
              <p className="text-[11px] text-amber-700 dark:text-amber-300 mt-1">
                QA Notice: {qaWarnings[0]}
              </p>
            )}
          </div>
        </div>

        {isValid && (
          <div className="flex items-center gap-2">
            <button
              onClick={handleDownloadReport}
              className="flex items-center gap-1.5 px-4 py-2 text-xs font-semibold text-brand-600 dark:text-brand-300 bg-brand-50 dark:bg-brand-950/50 hover:bg-brand-100 dark:hover:bg-brand-900/60 border border-brand-200 dark:border-brand-800 rounded-xl shadow-xs transition-all hover:scale-[1.02] active:scale-[0.98] cursor-pointer"
              title="Download comprehensive pipeline audit report with all details, metrics, and output pictures"
            >
              <FileText className="w-3.5 h-3.5" />
              <span>Download Pipeline Report</span>
            </button>

            <button
              onClick={() => handleDownloadGLB(false)}
              className="flex items-center gap-1.5 px-5 py-2 text-xs font-semibold text-white bg-brand-500 hover:bg-brand-600 rounded-xl shadow-sm transition-all hover:scale-[1.02] active:scale-[0.98] cursor-pointer"
            >
              <Download className="w-3.5 h-3.5" />
              <span>Download Final .GLB</span>
            </button>
            {rawUrl && (
              <button
                onClick={() => handleDownloadGLB(true)}
                className="flex items-center gap-1.5 px-3.5 py-2 text-xs font-semibold text-amber-800 dark:text-amber-300 bg-amber-50 dark:bg-amber-950/50 hover:bg-amber-100 border border-amber-200 dark:border-amber-800 rounded-xl cursor-pointer"
                title="Download pre-cleanup raw GLB output"
              >
                <Download className="w-3.5 h-3.5" />
                <span>Raw .GLB</span>
              </button>
            )}
          </div>
        )}

        {/* Predecessor Output Consumption Badge */}
        <div className="w-full mt-3 pt-3 border-t border-[#E2E8F0] dark:border-[#1E2C52] flex items-center gap-2 text-xs text-brand-600 dark:text-brand-400">
          <span className="font-semibold text-[#1C2434] dark:text-white">Consuming Predecessor Output:</span>
          <span className="px-2 py-0.5 rounded bg-brand-50 dark:bg-brand-950/40 border border-brand-200 dark:border-brand-800 font-mono text-[11px]">
            Stage 3 3D Model: {activeProduct.modelUrl.split('/').pop()}
          </span>
        </div>
      </div>

      {/* 2. Validation Checklist Scorecard */}
      <div className="tailadmin-card p-6 bg-white dark:bg-[#131E3D]">
        <h2 className="text-xs font-bold uppercase tracking-wider text-[#1C2434] dark:text-white mb-4">
          Automated 3D Asset Validation Checklist
        </h2>

        <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-4 gap-4 text-xs">
          <div className="p-3.5 rounded-2xl bg-[#F8FAFC] dark:bg-[#0F1832] border border-[#E2E8F0] dark:border-[#1E2C52]">
            <div className="flex items-center justify-between mb-1">
              <span className="text-[#64748B] dark:text-[#8D9CB8] font-medium text-[11px]">Generation Check</span>
              {checks.generation_completed ? (
                <CheckCircle2 className="w-4 h-4 text-emerald-500" />
              ) : (
                <XCircle className="w-4 h-4 text-rose-500" />
              )}
            </div>
            <span className="font-bold text-[#1C2434] dark:text-white">
              {checks.generation_completed ? 'Model Generated' : 'Not Generated'}
            </span>
          </div>

          <div className="p-3.5 rounded-2xl bg-[#F8FAFC] dark:bg-[#0F1832] border border-[#E2E8F0] dark:border-[#1E2C52]">
            <div className="flex items-center justify-between mb-1">
              <span className="text-[#64748B] dark:text-[#8D9CB8] font-medium text-[11px]">Asset Availability</span>
              {checks.asset_exists ? (
                <CheckCircle2 className="w-4 h-4 text-emerald-500" />
              ) : (
                <XCircle className="w-4 h-4 text-rose-500" />
              )}
            </div>
            <span className="font-bold text-[#1C2434] dark:text-white">
              {checks.asset_exists ? 'Asset Available' : 'Missing Asset'}
            </span>
          </div>

          <div className="p-3.5 rounded-2xl bg-[#F8FAFC] dark:bg-[#0F1832] border border-[#E2E8F0] dark:border-[#1E2C52]">
            <div className="flex items-center justify-between mb-1">
              <span className="text-[#64748B] dark:text-[#8D9CB8] font-medium text-[11px]">Viewer Readability</span>
              {checks.asset_readable ? (
                <CheckCircle2 className="w-4 h-4 text-emerald-500" />
              ) : (
                <XCircle className="w-4 h-4 text-rose-500" />
              )}
            </div>
            <span className="font-bold text-[#1C2434] dark:text-white">
              {checks.asset_readable ? 'Asset Loadable' : 'Unreadable'}
            </span>
          </div>

          <div className="p-3.5 rounded-2xl bg-[#F8FAFC] dark:bg-[#0F1832] border border-[#E2E8F0] dark:border-[#1E2C52]">
            <div className="flex items-center justify-between mb-1">
              <span className="text-[#64748B] dark:text-[#8D9CB8] font-medium text-[11px]">Mesh Geometry</span>
              {checks.watertight ? (
                <CheckCircle2 className="w-4 h-4 text-emerald-500" />
              ) : (
                <XCircle className="w-4 h-4 text-amber-500" />
              )}
            </div>
            <span className="font-bold text-[#1C2434] dark:text-white">
              {checks.watertight === true ? 'Watertight Manifold' : checks.watertight === false ? 'Non-watertight' : 'Unverified'}
            </span>
            <span className="text-[10px] text-[#64748B] dark:text-[#8D9CB8] block mt-0.5">
              Euler χ = {checks.euler_characteristic ?? 'N/A'}
            </span>
          </div>
        </div>

        {/* CR2 6-Axis Quality & Lineage Telemetry (No Fabricated Percentages) */}
        {(() => {
          const qaAxes = normalizedValidation?.quality_axes || null;
          const topo = qaAxes?.topological_quality || {};
          const tex = qaAxes?.texture_completeness || {};
          const geom = qaAxes?.geometric_validity || {};
          const rawComps = topo.raw_indexed_components ?? normalizedValidation?.raw_indexed_components ?? activeProduct?.meshStats?.raw_indexed_components;
          const geomComps = topo.geometric_components ?? normalizedValidation?.geometric_components ?? activeProduct?.meshStats?.geometric_components ?? activeProduct?.meshStats?.components;
          const faceRatio = topo.largest_component_face_ratio ?? normalizedValidation?.largest_component_face_ratio;
          const areaRatio = topo.largest_component_area_ratio ?? normalizedValidation?.largest_component_area_ratio;

          return (
            <div className="mt-4 pt-4 border-t border-[#E2E8F0] dark:border-[#1E2C52] space-y-3">
              <div className="grid grid-cols-1 md:grid-cols-3 gap-3 text-[11px]">
                <div className="p-3 rounded-xl bg-[#F8FAFC] dark:bg-[#0F1832] border border-[#E2E8F0] dark:border-[#1E2C52]">
                  <span className="text-[#64748B] dark:text-[#8D9CB8] font-semibold block">Topology &amp; UV Splits (CR2)</span>
                  <span className="font-mono font-bold text-[#1C2434] dark:text-white block mt-0.5">
                    {geomComps != null ? `${geomComps} geom shell(s)` : 'Unmeasured'}
                    {rawComps != null && rawComps !== geomComps ? ` • ${rawComps} raw indexed` : ''}
                  </span>
                  {faceRatio != null && (
                    <span className="text-[10px] text-[#64748B] dark:text-[#8D9CB8] block mt-0.5">
                      Largest shell: {Math.round(Number(faceRatio) * 100)}% faces
                      {areaRatio != null ? ` / ${Math.round(Number(areaRatio) * 100)}% area` : ''}
                    </span>
                  )}
                </div>

                <div className="p-3 rounded-xl bg-[#F8FAFC] dark:bg-[#0F1832] border border-[#E2E8F0] dark:border-[#1E2C52]">
                  <span className="text-[#64748B] dark:text-[#8D9CB8] font-semibold block">Texture &amp; Winding Gate</span>
                  <span className="font-bold text-[#1C2434] dark:text-white block mt-0.5">
                    {tex.has_uvs === false ? 'Missing UVs' : `${tex.texture_count ?? 0} Texture(s)`} •{' '}
                    {geom.is_winding_consistent === false ? 'Inconsistent Winding' : 'Winding OK'}
                  </span>
                  <span className="text-[10px] text-[#64748B] dark:text-[#8D9CB8] block mt-0.5">
                    Visual Fidelity: {qaAxes?.visual_fidelity?.evaluated ? 'Evaluated' : 'Not auto-evaluated'}
                  </span>
                </div>

                <div className="p-3 rounded-xl bg-[#F8FAFC] dark:bg-[#0F1832] border border-[#E2E8F0] dark:border-[#1E2C52]">
                  <span className="text-[#64748B] dark:text-[#8D9CB8] font-semibold block">Production Suitability &amp; Lineage</span>
                  <span className="font-mono font-bold text-[#1C2434] dark:text-white block mt-0.5">
                    {qaAxes?.production_suitability || 'pending_review'}
                  </span>
                  {artifactLineage.cleanedSha256 && (
                    <span className="text-[10px] font-mono text-[#64748B] dark:text-[#8D9CB8] block mt-0.5 truncate" title={artifactLineage.cleanedSha256}>
                      SHA-256: {artifactLineage.cleanedSha256.slice(0, 16)}…
                    </span>
                  )}
                </div>
              </div>
            </div>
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
