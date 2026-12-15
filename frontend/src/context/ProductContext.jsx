import React, { useState, useEffect, useMemo, useCallback, useRef } from 'react';
import {
  startResearchJob,
  getResearchStatus,
  getResearchResults,
  cancelResearchJob,
  retryResearchJob,
  queueReconstruction,
  getReconstructionStatus,
  cancelReconstruction,
  getJobArtifacts,
  deleteProduct as deleteProductApi,
  getProducts,
  createProductApi,
  getImageGenerationStatus,
  synthesizeNovelViews,
  uploadCustomReferenceImage,
  checkBackendHealth,
} from '../services/api';
import {
  POLLING_ACTIVE_STATUSES,
  pollAuthoritativeJobUntilTerminal,
  isConnectivityFailure,
  selectEligibleWf2Anchor,
  buildIdleAutomatedWorkflowsForProduct,
  summarizeAutomatedRunOutcomes,
  formatAutomatedRunNotification,
  reconcileProductsWithBackend,
} from '../utils/automatedRunner';
import {
  PRODUCT_STORAGE_KEYS,
  createCleanProduct,
  createIsolatedTestProduct,
  computeStageStates,
  defaultAutomatedRunState,
} from '../utils/productState';
import {
  createEmptyUserSelection,
  deriveAiRecommendation,
  reconcileSelectionOnResearchUpdate,
  resolveSelectedReferences,
  isCandidateTechnicallyUsable,
} from '../utils/selectionState';
import {
  buildWorkflow4QueuePayload,
  extractReferenceUrl,
  getEligibleMultiViewInputs,
  validateMultiViewSet,
  validateWorkflowSubmissionPayload,
  ZERO123_DEFAULT_PROFILE,
  ZERO123_DEFAULT_SEED,
  PIXAL3D_SV_DEFAULT_PROFILE,
} from '../utils/workflowPayloads';
import { extractArtifactLineageUrls } from '../utils/urlUtils';
import { ProductContext } from './productContextCore';

function readDeletedTombstones() {
  try {
    const raw = localStorage.getItem(PRODUCT_STORAGE_KEYS.DELETED_IDS);
    const arr = raw ? JSON.parse(raw) : [];
    return Array.isArray(arr) ? arr : [];
  } catch {
    return [];
  }
}

function addDeletedTombstone(productId) {
  if (!productId) return;
  try {
    const prev = readDeletedTombstones();
    if (!prev.includes(productId)) {
      localStorage.setItem(PRODUCT_STORAGE_KEYS.DELETED_IDS, JSON.stringify([productId, ...prev].slice(0, 200)));
    }
  } catch {
    // Non-fatal storage limit
  }
}

function loadInitialState() {
  try {
    const savedProducts = localStorage.getItem(PRODUCT_STORAGE_KEYS.PRODUCTS);
    const savedActiveId = localStorage.getItem(PRODUCT_STORAGE_KEYS.ACTIVE_ID);
    const savedStage = localStorage.getItem(PRODUCT_STORAGE_KEYS.STAGE);

    let parsedProducts = savedProducts ? JSON.parse(savedProducts) : null;
    if (!Array.isArray(parsedProducts) || parsedProducts.length === 0) {
      parsedProducts = [createCleanProduct('PROD-INIT-01')];
    } else {
      const tombstones = new Set(readDeletedTombstones());
      const seenIds = new Set();
      const seenNames = new Set();
      const deduped = [];
      let isolatedTestKept = false;

      for (const p of parsedProducts) {
        if (!p || !p.id || tombstones.has(p.id)) continue;
        if (seenIds.has(p.id)) continue;

        if (p.is_isolated_test || p.id.startsWith('TEST-ISOLATED')) {
          if (isolatedTestKept) continue;
          isolatedTestKept = true;
        }

        const normKey = (p.name || '').trim().toLowerCase();
        if (normKey && normKey !== 'untitled product' && !p.is_isolated_test) {
          if (seenNames.has(normKey)) continue;
          seenNames.add(normKey);
        }

        seenIds.add(p.id);
        deduped.push({
          ...p,
          status: p.modelUrl ? p.status : (p.status === '3D READY' ? 'IN_PROGRESS' : p.status),
        });
      }

      parsedProducts = deduped.length > 0 ? deduped : [createCleanProduct('PROD-INIT-01')];
    }

    const activeId = (savedActiveId && parsedProducts.some((p) => p.id === savedActiveId))
      ? savedActiveId
      : parsedProducts[0].id;

    const currentStage = savedStage !== null ? Math.max(0, parseInt(savedStage, 10) || 0) : 0;

    return {
      products: parsedProducts,
      activeProductId: activeId,
      currentStage,
    };
  } catch (e) {
    console.warn('Failed to load workflow state from localStorage:', e);
    const initialProd = createCleanProduct('PROD-INIT-01');
    return {
      products: [initialProd],
      activeProductId: initialProd.id,
      currentStage: 0,
    };
  }
}

export const ProductProvider = ({ children }) => {
  const initialState = useMemo(() => loadInitialState(), []);
  const [products, setProducts] = useState(initialState.products);
  const [activeProductId, setActiveProductId] = useState(initialState.activeProductId);
  const [currentStage, setCurrentStage] = useState(initialState.currentStage);
  const [darkMode, setDarkMode] = useState(() => {
    try {
      const saved = localStorage.getItem('yatzar_dark_mode');
      if (saved !== null) return saved === 'true';
      return typeof window !== 'undefined' && window.matchMedia && window.matchMedia('(prefers-color-scheme: dark)').matches;
    } catch {
      return false;
    }
  });
  const [searchQuery, setSearchQuery] = useState('');
  const [automatedRunState, setAutomatedRunState] = useState(() => ({
    ...defaultAutomatedRunState,
    activeProductId: initialState.activeProductId,
    workflows: buildIdleAutomatedWorkflowsForProduct(
      initialState.products.find((p) => p.id === initialState.activeProductId) || initialState.products[0]
    ),
  }));
  const [researchJobs, setResearchJobs] = useState({});
  const [reconstructionJobs, setReconstructionJobs] = useState({});
  const [notifications, setNotifications] = useState([]);
  const [workflowMode, setWorkflowMode] = useState(() => {
    const ap = initialState.products.find((p) => p.id === initialState.activeProductId) || initialState.products[0];
    return ap?.workflowMode || 'img23d_scraped';
  });
  const [isGeneratingViews, setIsGeneratingViews] = useState(false);
  const [viewGenStatus, setViewGenStatus] = useState(null);

  const activeProduct = useMemo(() => {
    return products.find((p) => p.id === activeProductId) || products[0] || createCleanProduct('PROD-FALLBACK');
  }, [products, activeProductId]);

  const activeProductRef = useRef(activeProduct);
  const activeIdRef = useRef(activeProductId);
  const productsRef = useRef(products);
  const researchJobsRef = useRef(researchJobs);
  const reconstructionJobsRef = useRef(reconstructionJobs);
  const deletedProductIdsRef = useRef(new Set(readDeletedTombstones()));
  const productEpochRef = useRef(new Map());
  const mountedAbortRef = useRef(typeof AbortController !== 'undefined' ? new AbortController() : null);

  useEffect(() => {
    activeProductRef.current = activeProduct;
    activeIdRef.current = activeProductId;
    productsRef.current = products;
    researchJobsRef.current = researchJobs;
    reconstructionJobsRef.current = reconstructionJobs;
  }, [activeProduct, activeProductId, products, researchJobs, reconstructionJobs]);

  useEffect(() => {
    if (typeof AbortController !== 'undefined') {
      mountedAbortRef.current = new AbortController();
    }
    return () => {
      try {
        mountedAbortRef.current?.abort();
      } catch {
        // Ignore
      }
    };
  }, []);

  const bumpProductEpoch = useCallback((pid) => {
    if (!pid) return 0;
    const next = (productEpochRef.current.get(pid) || 0) + 1;
    productEpochRef.current.set(pid, next);
    return next;
  }, []);

  const isStaleProductOperation = useCallback((pid, expectedEpoch) => {
    if (!pid) return true;
    if (deletedProductIdsRef.current.has(pid)) return true;
    if (expectedEpoch !== undefined && expectedEpoch !== null) {
      return (productEpochRef.current.get(pid) || 0) !== expectedEpoch;
    }
    return false;
  }, []);

  const checkGenerationStatus = useCallback(async () => {
    try {
      const res = await getImageGenerationStatus();
      if (res && res.success) {
        setViewGenStatus(res);
      }
      return res;
    } catch (e) {
      console.warn('Failed to check image generation status:', e);
      return null;
    }
  }, []);

  useEffect(() => {
    checkGenerationStatus();
  }, [checkGenerationStatus]);

  const toggleDarkMode = useCallback(() => {
    const isCurrentlyDark = document.documentElement.classList.contains('dark');
    const willBeDark = !isCurrentlyDark;
    if (willBeDark) {
      document.documentElement.classList.add('dark');
      try { localStorage.setItem('yatzar_dark_mode', 'true'); } catch { /* noop */ }
    } else {
      document.documentElement.classList.remove('dark');
      try { localStorage.setItem('yatzar_dark_mode', 'false'); } catch { /* noop */ }
    }
    setDarkMode(willBeDark);
  }, []);

  useEffect(() => {
    if (darkMode) {
      document.documentElement.classList.add('dark');
      try { localStorage.setItem('yatzar_dark_mode', 'true'); } catch { /* noop */ }
    } else {
      document.documentElement.classList.remove('dark');
      try { localStorage.setItem('yatzar_dark_mode', 'false'); } catch { /* noop */ }
    }
  }, [darkMode]);

  useEffect(() => {
    const timer = setTimeout(() => {
      try {
        const sanitized = products.map((p) => {
          const { imageFile: _unusedFile, ...rest } = p;
          let thumb = rest.thumbnail || '';
          if (thumb.startsWith('data:image') && thumb.length > 50000) {
            thumb = '';
          }
          const stripLarge = (list) => (Array.isArray(list) ? list : []).map((img) => {
            if (img?.url && img.url.startsWith('data:image') && img.url.length > 50000) {
              return { ...img, url: '' };
            }
            return img;
          });
          return {
            ...rest,
            thumbnail: thumb,
            scrapedImages: stripLarge(rest.scrapedImages),
            verifiedImages: stripLarge(rest.verifiedImages),
            rejectedImages: stripLarge(rest.rejectedImages),
            uncertainImages: stripLarge(rest.uncertainImages),
            duplicateImages: stripLarge(rest.duplicateImages),
            rawDiscoveries: Array.isArray(rest.rawDiscoveries) ? rest.rawDiscoveries.slice(0, 60) : [],
            imageFile: null,
          };
        });

        localStorage.setItem(PRODUCT_STORAGE_KEYS.PRODUCTS, JSON.stringify(sanitized));
        localStorage.setItem(PRODUCT_STORAGE_KEYS.ACTIVE_ID, activeProductId);
        localStorage.setItem(PRODUCT_STORAGE_KEYS.STAGE, currentStage.toString());
      } catch {
        try {
          const lean = products.map((p) => ({
            id: p.id,
            name: p.name,
            currentStage: p.currentStage,
            modelUrl: p.modelUrl,
            status: p.status,
            reconstructionDuration: p.reconstructionDuration,
            meshStats: p.meshStats,
          }));
          localStorage.setItem(PRODUCT_STORAGE_KEYS.PRODUCTS, JSON.stringify(lean));
        } catch {
          // Non-fatal
        }
      }
    }, 400);

    return () => clearTimeout(timer);
  }, [products, activeProductId, currentStage]);

  const addNotification = useCallback((message, type = 'info') => {
    const id = `toast-${Date.now()}-${Math.random().toString(36).slice(2, 6)}`;
    setNotifications((prev) => [...prev, { id, message, type, timestamp: Date.now() }]);
    setTimeout(() => {
      setNotifications((prev) => prev.filter((n) => n.id !== id));
    }, 5000);
  }, []);

  const dismissNotification = useCallback((id) => {
    setNotifications((prev) => prev.filter((n) => n.id !== id));
  }, []);

  /**
   * CR3-001: Strict product-ID isolation!
   * Updates ONLY the exact `targetId` (never mutates active product as a side effect).
   */
  const updateProductById = useCallback((id, fields) => {
    const targetId = id || activeIdRef.current;
    if (!targetId || deletedProductIdsRef.current.has(targetId)) return;

    setProducts((prev) => prev.map((p) => (p.id === targetId ? { ...p, ...fields } : p)));

    if (fields?.id && fields.id !== targetId && targetId === activeIdRef.current) {
      setActiveProductId(fields.id);
    }
    if (fields?.modelUrl === null) {
      setReconstructionJobs((prev) => {
        const next = { ...prev };
        delete next[targetId];
        if (fields.id) delete next[fields.id];
        return next;
      });
    }
  }, []);

  const updateActiveProduct = useCallback((fields) => {
    const currentId = activeProductRef.current?.id || activeIdRef.current;
    if (fields?.id && fields.id !== currentId) {
      setActiveProductId(fields.id);
    }
    updateProductById(currentId, fields);
  }, [updateProductById]);

  const buildResearchUpdateFields = useCallback((results, existingProd) => {
    if (!results) return {};
    const verifiedSource = Array.isArray(results.verified_candidates)
      ? results.verified_candidates
      : (results.images || []).filter((i) => (i.validation_status || i.status) === 'VERIFIED' || !i.validation_status);

    const liveImages = verifiedSource.map((img, idx) => ({
      ...img,
      tag: img.angle || `View ${idx + 1}`,
      status: img.status || img.validation_status || 'VERIFIED',
      validation_status: img.validation_status || img.status || 'VERIFIED',
    }));

    const photoCandidates = liveImages.filter((i) =>
      (i.validation_status === 'VERIFIED' || i.status === 'VERIFIED') &&
      i.target_evidence !== 'TECHNICAL_DRAWING' &&
      i.verified_viewpoint !== 'TECHNICAL' &&
      i.angle !== 'Technical View' &&
      i.reconstruction_eligible !== false
    );

    const rawBest = results.best_reference;
    const isRawBlocked = rawBest && (
      rawBest.target_evidence === 'TECHNICAL_DRAWING' ||
      rawBest.verified_viewpoint === 'TECHNICAL' ||
      rawBest.angle === 'Technical View' ||
      rawBest.reconstruction_eligible === false
    );
    const bestRef = (!isRawBlocked && rawBest)
      ? rawBest
      : (photoCandidates[0] || liveImages.find((i) => i.is_selected_reference && i.reconstruction_eligible !== false) || null);

    const nextVerified = liveImages;
    const nextUncertain = results.uncertain_candidates || results.uncertain_images || [];
    const nextRejected = results.rejected_candidates || results.rejected_images || [];

    const existingCustom = existingProd?.customUploads || existingProd?.userSelection?.custom_uploads || [];
    const combinedVerified = existingCustom.length > 0
      ? [...nextVerified, ...existingCustom.filter((u) => !nextVerified.some((v) => v.id === u.id))]
      : nextVerified;

    const coreFields = {
      scrapedImages: combinedVerified,
      verifiedImages: combinedVerified,
      rejectedImages: nextRejected,
      uncertainImages: nextUncertain,
      duplicateImages: results.duplicate_candidates || [],
      rawDiscoveries: results.raw_discoveries || [],
      candidateCounts: results.candidate_counts || null,
      queryLog: results.query_log || [],
      plannedQueries: results.plannedQueries || results.planned_queries || [],
      sources: results.sources || [],
      recommendations: results.recommendations || [],
      ai_recommendation_summary: results.ai_recommendation_summary || null,
      validationStatusInfo: results.validation_status_info || null,
      fallbackAttempted: Boolean(results.fallback_attempted),
      failureMode: results.failure_mode || null,
      failureExplanation: results.failure_explanation || null,
      evidenceMatrix: results.evidence_matrix || null,
      curationTelemetry: results.curation_telemetry || null,
      imagesCount: combinedVerified.length,
      best_reference: bestRef,
      research_duration_sec: results.research_duration_sec,
      executionTime: results.executionTime || (results.research_duration_sec != null ? `${results.research_duration_sec}s` : ''),
      researchSummary: results.research_summary || results.summary || null,
      relatedUrls: results.relatedUrls || [],
    };

    const reconciled = reconcileSelectionOnResearchUpdate(existingProd || {}, coreFields);
    return {
      ...coreFields,
      ...reconciled,
    };
  }, []);

  const applyReconstructionCompletion = useCallback(async (productId, res, fallbackRefImage = '', expectedEpoch = null) => {
    if (isStaleProductOperation(productId, expectedEpoch)) return;
    const modelUrl = res?.model_url || res?.result?.model_url || res?.job?.result?.model_url || res?.job?.model_url;
    if (!modelUrl) return;

    const jobId = res?.job_id || res?.job?.job_id || res?.result?.job_id || productId;
    let artifactsList = res?.artifacts || res?.result?.artifacts || [];
    if ((!artifactsList || artifactsList.length === 0) && jobId) {
      const artResp = await getJobArtifacts(jobId);
      if (artResp?.success && Array.isArray(artResp.artifacts)) {
        artifactsList = artResp.artifacts;
      }
    }
    if (isStaleProductOperation(productId, expectedEpoch)) return;

    const lineageUrls = extractArtifactLineageUrls(
      { modelUrl, reconstructionTelemetry: res?.telemetry || res?.result?.telemetry },
      artifactsList
    );

    const modelPath = res.model_path || res.result?.model_path || res.job?.result?.model_path || null;
    const genSec = res.generation_time_sec ??
      (res.generation_time_ms ? Number((res.generation_time_ms / 1000).toFixed(2)) : null) ??
      res.result?.generation_time_sec ??
      res.job?.result?.generation_time_sec ??
      null;
    const formattedDuration = genSec != null ? `${genSec}s` : null;

    updateProductById(productId, {
      modelUrl: lineageUrls.cleanedUrl || modelUrl,
      model_3d: lineageUrls.cleanedUrl || modelUrl,
      modelPath,
      rawModelUrl: lineageUrls.rawUrl || null,
      reconstructionArtifacts: artifactsList,
      reconstructionJobId: jobId,
      model_reference_url: res.input_image || res.reference_image || res.job?.reference_image || fallbackRefImage || '',
      reconstruction_duration_sec: genSec != null ? parseFloat(genSec) : null,
      reconstructionDuration: formattedDuration,
      meshStats: res.mesh_stats || res.result?.mesh_stats || res.mesh_telemetry || res.result?.mesh_telemetry || res.job?.result?.mesh_stats || null,
      reconstructionEngine: res.reconstruction_engine || res.result?.reconstruction_engine || res.job?.engine || 'Pixal3D',
      reconstructionTelemetry: res.telemetry || res.result?.telemetry || res.job?.result?.telemetry || {},
      reconstructionInputLineage: res.input_lineage || res.result?.input_lineage || null,
      qaWarnings: res.qa_warnings || res.result?.qa_warnings || res.job?.result?.qa_warnings || [],
      validationResult: res.validation || res.result?.validation || res.job?.result?.validation || null,
      isMultiviewResult: Boolean(res.is_multiview || res.result?.is_multiview),
      meshStatus: res.result?.status || res.mesh_status || 'MODEL_READY',
      status: '3D READY',
    });
  }, [isStaleProductOperation, updateProductById]);

  // CR3-001: Reattach safely to backend research & reconstruction status on activeProductId change
  // Ignores late responses if user switches product or deletes product mid-flight.
  useEffect(() => {
    if (!activeProductId || deletedProductIdsRef.current.has(activeProductId)) return;
    let cancelled = false;
    const targetPid = activeProductId;
    const epochAtStart = productEpochRef.current.get(targetPid) || 0;

    getResearchStatus(targetPid).then((res) => {
      if (cancelled || isStaleProductOperation(targetPid, epochAtStart)) return;
      if (res && res.success && res.job) {
        setResearchJobs((prev) => ({
          ...prev,
          [targetPid]: {
            ...res.job,
            stage_telemetry: res.stage_telemetry || res.job.stage_telemetry,
            validation_status_info: res.validation_status_info || res.job.stage_telemetry?.validation_status,
          },
        }));
        if (res.job.status === 'COMPLETED' && res.results) {
          const existingProd = productsRef.current.find((p) => p.id === targetPid);
          if (existingProd) {
            updateProductById(targetPid, buildResearchUpdateFields(res.results, existingProd));
          }
        }
      }
    }).catch(() => {});

    getReconstructionStatus(targetPid).then((res) => {
      if (cancelled || isStaleProductOperation(targetPid, epochAtStart)) return;
      if (res && res.success && res.job) {
        setReconstructionJobs((prev) => ({
          ...prev,
          [targetPid]: res.job,
        }));
        if (res.status === 'COMPLETED') {
          applyReconstructionCompletion(targetPid, res, '', epochAtStart);
        }
      }
    }).catch(() => {});

    return () => {
      cancelled = true;
    };
  }, [activeProductId, updateProductById, buildResearchUpdateFields, applyReconstructionCompletion, isStaleProductOperation]);

  // Hydrate persistent SQLite products authoritatively without resurrecting deleted products
  useEffect(() => {
    let cancelled = false;
    getProducts().then((res) => {
      if (cancelled) return;
      if (res?.success && Array.isArray(res.products)) {
        const srvDeleted = Array.isArray(res.deleted_product_ids) ? res.deleted_product_ids : [];
        srvDeleted.forEach((did) => {
          deletedProductIdsRef.current.add(did);
          addDeletedTombstone(did);
        });
        const localTombstones = readDeletedTombstones();
        if (res.products.length > 0 || srvDeleted.length > 0) {
          setProducts((prev) => {
            const reconciled = reconcileProductsWithBackend({
              localProducts: prev,
              serverProducts: res.products,
              deletedProductIds: srvDeleted,
              localTombstones,
            });
            return reconciled.length > 0 ? reconciled : [createCleanProduct()];
          });
        }
      }
    }).catch(() => {});
    return () => {
      cancelled = true;
    };
  }, []);

  const initIsolatedTestProduct = useCallback(() => {
    const existing = productsRef.current.find((p) => p.is_isolated_test || p.id.startsWith('TEST-ISOLATED'));
    if (existing) {
      setActiveProductId(existing.id);
      setCurrentStage(0);
      addNotification('Activated existing isolated pipeline test product.', 'info');
      return existing;
    }
    const testProd = createIsolatedTestProduct();
    setProducts((prev) => [testProd, ...prev.filter((p) => !p.is_isolated_test && !p.id.startsWith('TEST-ISOLATED'))]);
    setActiveProductId(testProd.id);
    setCurrentStage(0);
    addNotification('Created isolated pipeline test product. Runs start strictly from initial input.', 'info');
    return testProd;
  }, [addNotification]);

  const purgeIsolatedTestProduct = useCallback(async (targetId = null) => {
    const idToPurge = targetId || activeProductRef.current?.id;
    if (!idToPurge) return;
    deletedProductIdsRef.current.add(idToPurge);
    bumpProductEpoch(idToPurge);
    try {
      await deleteProductApi(idToPurge);
      addDeletedTombstone(idToPurge);
    } catch (e) {
      console.warn('Backend purge error:', e);
    }
    setProducts((prev) => {
      const remaining = prev.filter((p) => p.id !== idToPurge);
      if (remaining.length === 0) {
        const fresh = createCleanProduct('PROD-INIT-01');
        setActiveProductId(fresh.id);
        setCurrentStage(0);
        return [fresh];
      }
      if (activeIdRef.current === idToPurge) {
        setActiveProductId(remaining[0].id);
        setCurrentStage(0);
      }
      return remaining;
    });
    addNotification('Isolated test product and all temporary run artifacts purged.', 'info');
  }, [addNotification, bumpProductEpoch]);

  /**
   * Safe product switching: decoupled from backend worker lifecycle.
   * Restores per-product comparison/workflow view state cleanly without cross-product contamination.
   */
  const selectProduct = useCallback((id) => {
    if (!id || deletedProductIdsRef.current.has(id)) return;
    setActiveProductId(id);
    const prod = productsRef.current.find((p) => p.id === id);
    if (prod?.workflowMode) {
      setWorkflowMode(prod.workflowMode);
    }
    if (prod && prod.currentStage !== undefined) {
      setCurrentStage(prod.currentStage);
    } else {
      setCurrentStage(0);
    }
  }, []);

  const createNewProduct = useCallback(() => {
    const uid = (typeof crypto !== 'undefined' && crypto.randomUUID)
      ? `PROD-${crypto.randomUUID().replace(/-/g, '').slice(0, 12).toUpperCase()}`
      : `PROD-${Date.now()}-${Math.random().toString(36).slice(2, 8).toUpperCase()}`;
    const newProduct = createCleanProduct(uid);
    setProducts((prev) => [newProduct, ...prev]);
    setActiveProductId(newProduct.id);
    setWorkflowMode(newProduct.workflowMode);
    setCurrentStage(0);
    createProductApi(newProduct).catch(() => {});
  }, []);

  const applyUserSelectionUpdate = useCallback((targetId, updaterOrNextSel, options = {}) => {
    const pId = targetId || activeIdRef.current;
    const prod = productsRef.current.find((p) => p.id === pId) || activeProductRef.current;
    if (!prod) return null;

    const currentUserSel = prod.userSelection || createEmptyUserSelection(prod.aiRecommendation?.recommended_ids || []);
    const nextUserSel = typeof updaterOrNextSel === 'function'
      ? updaterOrNextSel(currentUserSel, prod)
      : updaterOrNextSel;

    const aiRec = prod.aiRecommendation || deriveAiRecommendation(prod, options.workflowMode || prod.workflowMode);
    const simulatedProd = {
      ...prod,
      ...(options.workflowMode ? { workflowMode: options.workflowMode } : {}),
      ...(options.extraProductFields || {}),
      aiRecommendation: aiRec,
      userSelection: nextUserSel,
    };
    const resolved = resolveSelectedReferences(simulatedProd);

    const prevPrimaryUrl = prod.model_reference_url || prod.selected_reference?.url || '';
    const nextPrimaryUrl = resolved.primaryReference?.url || '';
    const primaryChanged = Boolean(prevPrimaryUrl && prevPrimaryUrl !== nextPrimaryUrl);

    const fields = {
      ...(options.workflowMode ? { workflowMode: options.workflowMode } : {}),
      ...(options.extraProductFields || {}),
      aiRecommendation: aiRec,
      userSelection: nextUserSel,
      selected_reference: resolved.primaryReference,
      selected_references: resolved.selectedList,
      approved_views: resolved.selectedList,
      selection_source: resolved.selectionSource,
      is_manual_selection: nextUserSel.is_manual_override,
      ...(primaryChanged || options.clearDownstream
        ? {
            modelUrl: null,
            model_3d: null,
            modelPath: null,
            rawModelUrl: null,
            reconstructionArtifacts: [],
            model_reference_url: null,
            meshStats: null,
            reconstructionDuration: null,
            reconstruction_duration_sec: null,
            validationResult: null,
            renderedViews: null,
            renderedDimensions: null,
            referenceSheetGeneratedAt: null,
          }
        : {}),
    };

    updateProductById(pId, fields);
    return resolved;
  }, [updateProductById]);

  const resetSelectionToAi = useCallback((targetId) => {
    const pId = targetId || activeIdRef.current;
    const prod = productsRef.current.find((p) => p.id === pId) || activeProductRef.current;
    if (!prod) return null;
    const aiRec = deriveAiRecommendation(prod, prod.workflowMode);
    const resetSel = {
      ...createEmptyUserSelection(aiRec.recommended_ids),
      custom_uploads: prod.customUploads || prod.userSelection?.custom_uploads || [],
    };
    const shouldClear = Boolean(prod.modelUrl && prod.selected_reference?.id !== aiRec.primary_id);
    const res = applyUserSelectionUpdate(pId, resetSel, { clearDownstream: shouldClear });
    addNotification('Selection reset to AI Recommendation.', 'info');
    return res;
  }, [applyUserSelectionUpdate, addNotification]);

  const switchResearchWorkflowMode = useCallback((targetId, nextMode) => {
    const pId = targetId || activeIdRef.current;
    const prod = productsRef.current.find((p) => p.id === pId) || activeProductRef.current;
    if (!prod || !nextMode) return;

    setWorkflowMode(nextMode);
    const nextAiRec = deriveAiRecommendation(prod, nextMode);
    const currentSel = prod.userSelection || createEmptyUserSelection(nextAiRec.recommended_ids);

    let nextUserSel;
    if (currentSel.is_manual_override) {
      const nextIds = nextMode === 'multiview_explicit'
        ? (currentSel.selected_ids.length > 0 ? currentSel.selected_ids.slice(0, 6) : nextAiRec.recommended_ids)
        : (currentSel.selected_ids[0] ? [currentSel.selected_ids[0]] : nextAiRec.recommended_ids.slice(0, 1));
      nextUserSel = { ...currentSel, selected_ids: nextIds };
    } else {
      nextUserSel = {
        ...createEmptyUserSelection(nextAiRec.recommended_ids),
        custom_uploads: currentSel.custom_uploads || prod.customUploads || [],
      };
    }

    const simulatedProd = {
      ...prod,
      workflowMode: nextMode,
      aiRecommendation: nextAiRec,
      userSelection: nextUserSel,
    };
    const resolved = resolveSelectedReferences(simulatedProd);

    updateProductById(pId, {
      workflowMode: nextMode,
      aiRecommendation: nextAiRec,
      userSelection: nextUserSel,
      selected_reference: resolved.primaryReference,
      selected_references: resolved.selectedList,
      approved_views: resolved.selectedList,
      selection_source: resolved.selectionSource,
      is_manual_selection: nextUserSel.is_manual_override,
    });
  }, [updateProductById]);

  const uploadReferenceForProduct = useCallback(async (targetId, fileOrData, view = 'UNKNOWN', replacePrimary = false) => {
    const pId = targetId || activeIdRef.current;
    const prod = productsRef.current.find((p) => p.id === pId) || activeProductRef.current;
    if (!prod) throw new Error('No active product.');

    const res = await uploadCustomReferenceImage(pId, fileOrData, view);
    const candidate = res.candidate;

    const existingCustom = prod.customUploads || [];
    const nextCustom = [
      candidate,
      ...existingCustom.filter((c) => c.id !== candidate.id),
    ];
    const existingVerified = prod.verifiedImages || prod.scrapedImages || [];
    const nextVerified = [
      ...existingVerified.filter((c) => c.id !== candidate.id),
      candidate,
    ];

    const prevSel = prod.userSelection || createEmptyUserSelection([]);
    const isMulti = (prod.workflowMode || workflowMode) === 'multiview_explicit';
    const nextIds = (isMulti && !replacePrimary)
      ? [candidate.id, ...(prevSel.selected_ids || []).filter((id) => id !== candidate.id)].slice(0, 6)
      : [candidate.id];

    const nextUserSel = {
      ...prevSel,
      is_manual_override: true,
      accepted_ai_recommendation: false,
      selected_ids: nextIds,
      selection_source: 'custom_upload',
      custom_uploads: nextCustom,
      overrides_by_id: {
        ...(prevSel.overrides_by_id || {}),
        [candidate.id]: {
          original_validation_status: 'USER_UPLOAD',
          selection_source: 'custom_upload',
          override_reason: 'User uploaded custom reference',
          warning_acknowledged: true,
          acknowledged_at: new Date().toISOString(),
          is_custom_upload: true,
        },
      },
      viewpoint_overrides: {
        ...(prevSel.viewpoint_overrides || {}),
        ...(view && view !== 'UNKNOWN' ? { [candidate.id]: view } : {}),
      },
    };

    applyUserSelectionUpdate(pId, nextUserSel, {
      extraProductFields: {
        customUploads: nextCustom,
        verifiedImages: nextVerified,
        scrapedImages: nextVerified,
        imagesCount: nextVerified.length,
      },
    });

    addNotification(`Uploaded and validated custom reference "${candidate.title}".`, 'success');
    return candidate;
  }, [applyUserSelectionUpdate, addNotification, workflowMode]);

  const deleteProductById = useCallback(async (targetId) => {
    const idToDelete = targetId || activeIdRef.current;
    if (!idToDelete) return { success: false, error: 'No product ID provided' };

    const prodToDelete = productsRef.current.find((p) => p.id === idToDelete);
    deletedProductIdsRef.current.add(idToDelete);
    bumpProductEpoch(idToDelete);

    const remainingProducts = productsRef.current.filter((p) => p.id !== idToDelete);

    if (activeIdRef.current === idToDelete) {
      if (remainingProducts.length > 0) {
        setActiveProductId(remainingProducts[0].id);
        setWorkflowMode(remainingProducts[0].workflowMode || 'img23d_scraped');
        setCurrentStage(remainingProducts[0].currentStage || 0);
      } else {
        const fresh = createCleanProduct();
        remainingProducts.push(fresh);
        setActiveProductId(fresh.id);
        setWorkflowMode(fresh.workflowMode);
        setCurrentStage(0);
      }
    }

    setProducts(remainingProducts);
    setResearchJobs((prev) => {
      const next = { ...prev };
      delete next[idToDelete];
      return next;
    });
    setReconstructionJobs((prev) => {
      const next = { ...prev };
      delete next[idToDelete];
      return next;
    });

    try {
      const res = await deleteProductApi(idToDelete);
      addDeletedTombstone(idToDelete);
      addNotification(`Product "${prodToDelete?.name || idToDelete}" and all owned assets were deleted.`, 'info');
      return res || { success: true };
    } catch (err) {
      if (err?.status === 404 || err?.error_code === 'PRODUCT_NOT_FOUND') {
        addDeletedTombstone(idToDelete);
        addNotification(`Product "${prodToDelete?.name || idToDelete}" removed.`, 'info');
        return { success: true, notOnServer: true };
      }
      if (err?.partial_failure) {
        deletedProductIdsRef.current.delete(idToDelete);
        addNotification(
          `Partial deletion failure for "${prodToDelete?.name || idToDelete}": ${err.message}. Retry deletion to complete cleanup.`,
          'error'
        );
        return { success: false, partial_failure: true, retryable: true, error: err.message };
      }
      addNotification(
        `Could not confirm backend deletion for "${prodToDelete?.name || idToDelete}": ${err?.message || 'Backend unreachable'}.`,
        'warning'
      );
      return { success: false, retryable: true, error: err?.message };
    }
  }, [addNotification, bumpProductEpoch]);

  const startResearch = useCallback(async (customPayload) => {
    const payload = customPayload || activeProductRef.current;
    const targetId = payload.id || activeIdRef.current;
    const check = validateWorkflowSubmissionPayload(payload, 'research');
    if (!check.ok) {
      addNotification(check.error, 'error');
      return null;
    }

    const opEpoch = bumpProductEpoch(targetId);
    if (payload?.id && payload.id !== activeIdRef.current) {
      setActiveProductId(payload.id);
    }

    setResearchJobs((prev) => ({
      ...prev,
      [targetId]: {
        job_id: 'pending',
        product_id: targetId,
        status: 'QUEUED',
        progress: 0.05,
        current_phase: 'Queuing Research Job...',
        executionTime: '0s',
        elapsed_time_sec: 0,
      },
    }));

    updateProductById(targetId, {
      ...payload,
      scrapedImages: [],
      verifiedImages: [],
      rejectedImages: [],
      uncertainImages: [],
      duplicateImages: [],
      rawDiscoveries: [],
      candidateCounts: null,
      queryLog: [],
      plannedQueries: [],
      sources: [],
      recommendations: [],
      aiRecommendation: null,
      userSelection: createEmptyUserSelection([]),
      customUploads: [],
      selected_references: [],
      approved_views: [],
      selection_source: 'none',
      is_manual_selection: false,
      validationStatusInfo: null,
      fallbackAttempted: false,
      failureMode: null,
      failureExplanation: null,
      imagesCount: 0,
      best_reference: null,
      selected_reference: null,
      wf2GeneratedViews: [],
      wf2Completed: false,
      modelUrl: null,
      model_3d: null,
      modelPath: null,
      rawModelUrl: null,
      reconstructionArtifacts: [],
      model_reference_url: null,
      meshStats: null,
      validationResult: null,
      renderedViews: null,
      currentStage: 1,
    });

    if (activeIdRef.current === targetId) {
      setCurrentStage(1);
    }

    try {
      const res = await startResearchJob({ ...payload, force_restart: true });
      if (isStaleProductOperation(targetId, opEpoch)) return null;
      if (res.success && res.job) {
        setResearchJobs((prev) => ({
          ...prev,
          [targetId]: res.job,
        }));
        return res.job;
      }
      return null;
    } catch (err) {
      if (isStaleProductOperation(targetId, opEpoch)) return null;
      console.error('Failed to start research job:', err);
      setResearchJobs((prev) => ({
        ...prev,
        [targetId]: {
          product_id: targetId,
          status: 'FAILED',
          error_code: err.error_code || 'RESEARCH_START_FAILED',
          recoverable: Boolean(err.recoverable),
          error: err.message || 'Could not start research job',
          current_phase: 'Failed',
        },
      }));
      addNotification(`Research start failed: ${err.message}`, 'error');
      return null;
    }
  }, [addNotification, bumpProductEpoch, isStaleProductOperation, updateProductById]);

  const cancelResearch = useCallback(async (targetId) => {
    const pId = targetId || activeIdRef.current;
    const job = researchJobsRef.current[pId];
    const targetJobOrProdId = job?.job_id && job.job_id !== 'pending' ? job.job_id : pId;
    setResearchJobs((prev) => ({
      ...prev,
      [pId]: {
        ...(prev[pId] || {}),
        status: 'CANCELLING',
        current_phase: 'Cancelling research job...',
        cancellation_requested: true,
      },
    }));
    try {
      const resp = await cancelResearchJob(targetJobOrProdId);
      const nextStatus = resp?.job?.status || resp?.status || 'CANCELLED';
      setResearchJobs((prev) => ({
        ...prev,
        [pId]: {
          ...(prev[pId] || {}),
          ...(resp?.job || {}),
          status: nextStatus,
          cancellation_requested: true,
        },
      }));
      addNotification(
        nextStatus === 'CANCELLING'
          ? 'Cancellation requested; waiting for worker confirmation.'
          : 'Research job cancelled.',
        'info'
      );
    } catch (err) {
      console.error('Cancel research error:', err);
      addNotification(`Could not confirm research cancellation: ${err.message}`, 'error');
    }
  }, [addNotification]);

  const retryResearch = useCallback(async (targetId) => {
    const pId = targetId || activeIdRef.current;
    const prod = productsRef.current.find((p) => p.id === pId) || activeProductRef.current;
    const opEpoch = bumpProductEpoch(pId);
    const prevJob = researchJobsRef.current[pId];
    const lookupId = prevJob?.job_id && prevJob.job_id !== 'pending' ? prevJob.job_id : pId;

    setResearchJobs((prev) => ({
      ...prev,
      [pId]: {
        job_id: 'pending',
        product_id: pId,
        status: 'QUEUED',
        progress: 0.05,
        current_phase: 'Retrying Research Job...',
        executionTime: '0s',
      },
    }));
    try {
      const res = await retryResearchJob(lookupId);
      if (isStaleProductOperation(pId, opEpoch)) return;
      if (res && res.success && res.job) {
        setResearchJobs((prev) => ({
          ...prev,
          [pId]: res.job,
        }));
      } else if (prod) {
        await startResearch(prod);
      } else {
        throw new Error(res?.error || 'Retry failed');
      }
    } catch (err) {
      if (isStaleProductOperation(pId, opEpoch)) return;
      if (prod && err?.error_code === 'JOB_NOT_FOUND') {
        await startResearch(prod);
        return;
      }
      setResearchJobs((prev) => ({
        ...prev,
        [pId]: {
          product_id: pId,
          status: 'FAILED',
          error_code: err.error_code || 'RETRY_FAILED',
          recoverable: Boolean(err.recoverable),
          error: err.message || 'Retry failed',
          current_phase: 'Failed',
        },
      }));
      addNotification(`Research retry failed: ${err.message}`, 'error');
    }
  }, [addNotification, bumpProductEpoch, isStaleProductOperation, startResearch]);

  const startReconstruction = useCallback(async (productPayload) => {
    const payload = productPayload || activeProductRef.current;
    const targetId = payload.id || activeIdRef.current;
    const opEpoch = bumpProductEpoch(targetId);

    const resolvedSel = resolveSelectedReferences(payload);
    const currentWfMode = payload.workflowMode || payload.workflow_mode || workflowMode;
    const isExplicitMVMode = currentWfMode === 'multiview_explicit' || Boolean(payload.force_multiview);
    const allowGen = Boolean(payload.allow_generated_views);

    const refImage = extractReferenceUrl(payload.reference_image)
      || extractReferenceUrl(payload.selected_reference)
      || extractReferenceUrl(payload.best_reference)
      || extractReferenceUrl(resolvedSel.primaryReference)
      || (currentWfMode === 'img23d_direct' ? extractReferenceUrl(payload.thumbnail || payload.seed_image) : '')
      || '';

    const mvEligible = isExplicitMVMode
      ? getEligibleMultiViewInputs(payload, null, { allowGeneratedViews: allowGen })
      : [];
    const mvReadiness = isExplicitMVMode
      ? validateMultiViewSet(mvEligible, { allowGeneratedViews: allowGen })
      : null;

    const chosenList = isExplicitMVMode
      ? (mvReadiness?.ordered_views?.length ? mvReadiness.ordered_views : mvEligible)
      : (Array.isArray(payload.approved_views) && payload.approved_views.length > 0
          ? payload.approved_views
          : (resolvedSel.selectedList.length > 0 ? resolvedSel.selectedList : []));

    if (isExplicitMVMode && (!mvReadiness?.ready || chosenList.length < 2)) {
      const insuffMsg = mvReadiness?.summary_message || `Multi-View Pixal3D requires at least 2 distinct compatible real views (currently ${chosenList.length}). Multi-View Pixal3D will not silently downgrade.`;
      const errCode = chosenList.length < 2
        ? 'INSUFFICIENT_MULTIVIEW_VIEWS'
        : (mvReadiness?.reasons?.[0]?.code || 'MULTIVIEW_NOT_READY');
      setReconstructionJobs((prev) => ({
        ...prev,
        [targetId]: {
          product_id: targetId,
          status: 'FAILED',
          error_code: errCode,
          readiness: mvReadiness,
          view_count: chosenList.length,
          engine: 'Multi-View Pixal3D',
          is_multiview: true,
          error: insuffMsg,
        },
      }));
      addNotification(insuffMsg, 'error');
      return;
    }

    if (!isExplicitMVMode && !refImage) {
      const msg = 'No eligible reference image selected for 3D reconstruction.';
      setReconstructionJobs((prev) => ({
        ...prev,
        [targetId]: {
          product_id: targetId,
          status: 'FAILED',
          error_code: 'MISSING_REFERENCE_IMAGE',
          engine: 'Pixal3D',
          error: msg,
        },
      }));
      addNotification(msg, 'error');
      return;
    }

    const isExplicitMV = isExplicitMVMode && chosenList.length >= 2;
    const engineTarget = isExplicitMV ? 'pixal3d-mv' : 'Pixal3D';
    const engineDisplay = isExplicitMV ? 'Multi-View Pixal3D' : 'Pixal3D (Single-View)';

    const primaryRefObj = (typeof payload.selected_reference === 'object' && payload.selected_reference)
      ? payload.selected_reference
      : (resolvedSel.primaryReference || chosenList[0] || null);

    setReconstructionJobs((prev) => ({
      ...prev,
      [targetId]: {
        job_id: 'pending',
        product_id: targetId,
        status: 'QUEUED',
        queue_position: 1,
        engine: engineDisplay,
        workflow_mode: currentWfMode,
        is_multiview: isExplicitMV,
        view_count: isExplicitMV ? chosenList.length : 1,
        selected_image_id: primaryRefObj?.id || null,
        selected_image_ids: chosenList.map((i) => i?.id).filter(Boolean),
        selection_source: payload.selection_source || resolvedSel.selectionSource,
        manual_overrides: payload.manual_overrides || [],
      },
    }));

    try {
      const res = await queueReconstruction({
        product_id: targetId,
        product_title: payload.name || 'Product Asset',
        product_sku: payload.modelNumber || payload.id || 'PROD-01',
        reference_image: refImage,
        prepared_path: primaryRefObj?.prepared_path || payload.prepared_path || '',
        selected_reference: primaryRefObj || refImage,
        selected_image_id: payload.selected_image_id || primaryRefObj?.id || '',
        selected_image_ids: isExplicitMV
          ? chosenList.map((i) => i?.id).filter(Boolean)
          : ([payload.selected_image_id || primaryRefObj?.id].filter(Boolean)),
        reference_viewpoint: primaryRefObj?.verified_viewpoint || primaryRefObj?.view || 'UNKNOWN',
        selection_source: payload.selection_source || resolvedSel.selectionSource || 'ai_recommended',
        manual_overrides: payload.manual_overrides || [],
        is_generated: Boolean(primaryRefObj?.is_generated),
        allow_generated_views: allowGen || Boolean(primaryRefObj?.synthetic_opt_in_confirmed),
        profile_id: payload.profile_id || payload.pixal3d_profile_id || PIXAL3D_SV_DEFAULT_PROFILE,
        seed: payload.seed ?? ZERO123_DEFAULT_SEED,
        workflow_mode: currentWfMode,
        force_multiview: isExplicitMV,
        engine: engineTarget,
        single_view_only: !isExplicitMV,
        approved_views: isExplicitMV ? chosenList : (primaryRefObj ? [primaryRefObj] : undefined),
      });

      if (isStaleProductOperation(targetId, opEpoch)) return;

      if (res.success && res.job) {
        setReconstructionJobs((prev) => ({
          ...prev,
          [targetId]: res.job,
        }));

        if (res.job.status === 'COMPLETED') {
          await applyReconstructionCompletion(targetId, res, refImage, opEpoch);
          addNotification(`${payload.name || targetId} 3D reconstruction complete!`, 'success');
        }
      }
    } catch (err) {
      if (isStaleProductOperation(targetId, opEpoch)) return;
      console.error('Queue reconstruction error:', err);
      setReconstructionJobs((prev) => ({
        ...prev,
        [targetId]: {
          product_id: targetId,
          status: 'FAILED',
          error_code: err.error_code || 'RECONSTRUCTION_QUEUE_FAILED',
          recoverable: Boolean(err.recoverable),
          readiness: err.readiness || null,
          error: err.message || 'Failed to queue reconstruction',
        },
      }));
      addNotification(`Reconstruction error: ${err.message}`, 'error');
    }
  }, [addNotification, applyReconstructionCompletion, bumpProductEpoch, isStaleProductOperation, workflowMode]);

  const cancelReconstructionAction = useCallback(async (targetId) => {
    const pId = targetId || activeIdRef.current;
    const prevJob = reconstructionJobsRef.current[pId];
    const jobOrProdId = prevJob?.job_id && prevJob.job_id !== 'pending' ? prevJob.job_id : pId;
    setReconstructionJobs((prev) => ({
      ...prev,
      [pId]: {
        ...(prev[pId] || {}),
        status: 'CANCELLING',
        current_phase: 'Cancelling GPU reconstruction...',
        cancellation_requested: true,
      },
    }));
    try {
      const resp = await cancelReconstruction(jobOrProdId);
      const nextStatus = resp?.job?.status || resp?.status || 'CANCELLED';
      setReconstructionJobs((prev) => ({
        ...prev,
        [pId]: {
          ...(prev[pId] || {}),
          ...(resp?.job || {}),
          status: nextStatus,
        },
      }));
      addNotification(
        nextStatus === 'CANCELLING'
          ? 'Reconstruction cancellation requested; waiting for worker termination.'
          : 'Reconstruction job cancelled.',
        'info'
      );
    } catch (err) {
      console.error('Cancel reconstruction error:', err);
      addNotification(`Cancellation request failed: ${err.message}`, 'error');
    }
  }, [addNotification]);

  const synthesizeProductViews = useCallback(async (targetId, imageUrl = null, prompt = '', options = {}) => {
    const pId = targetId || activeIdRef.current;
    const opEpoch = productEpochRef.current.get(pId) || 0;
    const prod = productsRef.current.find((p) => p.id === pId) || activeProductRef.current;
    const refObj = options.selected_reference || prod?.selected_reference || prod?.best_reference || null;
    const refImg = imageUrl || extractReferenceUrl(refObj) || prod?.thumbnail;

    if (!refImg) {
      addNotification('Please provide a reference image first.', 'error');
      return null;
    }

    const seed = options.seed ?? prod?.seed ?? ZERO123_DEFAULT_SEED;
    const profileId = options.profile_id || prod?.zero123_profile_id || ZERO123_DEFAULT_PROFILE;

    setIsGeneratingViews(true);
    addNotification(`Synthesizing 6 canonical viewpoints via Zero123++ (seed=${seed}, profile=${profileId})...`, 'info');

    try {
      const res = await synthesizeNovelViews({
        product_id: pId,
        image_url: refImg,
        selected_reference: refObj,
        seed,
        profile_id: profileId,
        prompt: prompt || prod?.prompt || prod?.name || '',
      }, {
        signal: mountedAbortRef.current?.signal,
        onProgress: options.onProgress,
        onJobSubmitted: options.onJobSubmitted,
      });

      if (isStaleProductOperation(pId, opEpoch)) return null;

      if (res && res.success && Array.isArray(res.views) && res.views.length > 0) {
        const currentProd = productsRef.current.find((p) => p.id === pId) || prod;
        const genViews = res.views.map((v, i) => ({
          id: v.id || `gen-view-${Date.now()}-${i}`,
          url: v.url,
          local_path: v.local_path,
          angle: v.angle || `Angle ${v.azimuth}°`,
          elevation: v.elevation,
          azimuth: v.azimuth,
          intended_viewpoint: v.intended_viewpoint || v.angle,
          generated_viewpoint: v.generated_viewpoint || v.angle,
          verified_viewpoint: v.verified_viewpoint ?? null,
          viewpoint_verified: Boolean(v.viewpoint_verified),
          viewpoint_source: v.viewpoint_source || 'zero123plus_synthetic_schedule',
          is_generated: true,
          requires_synthetic_opt_in: v.requires_synthetic_opt_in ?? true,
          reconstruction_eligible: false,
          quality_gate_status: v.quality_gate_status || 'UNCERTAIN',
          quality_gate_reason: v.quality_gate_reason || null,
          quality_metrics: v.quality_metrics || null,
          seed: res.seed ?? seed,
          profile_id: res.profile_id || profileId,
          source: 'AI Novel View Synthesis (Zero123++)',
          status: 'GENERATED_NOVEL_VIEW',
          title: `${currentProd?.name || 'Product'} (${v.angle || `View ${i + 1}`})`,
        }));

        const existingScraped = (currentProd?.scrapedImages || []).filter((img) => !img.is_generated);
        updateProductById(pId, {
          generatedViews: genViews,
          scrapedImages: [...existingScraped, ...genViews],
          imagesCount: existingScraped.length + genViews.length,
          seed,
          zero123_profile_id: profileId,
        });

        const acceptedCount = genViews.filter((v) => v.quality_gate_status === 'ACCEPTED').length;
        addNotification(
          `Generated ${genViews.length} novel viewpoints (${acceptedCount} passed quality gate). Review before 3D use.`,
          'success'
        );
        return { views: genViews, rawResponse: res };
      }

      const errMsg = res?.error || 'Failed to synthesize novel viewpoints';
      addNotification(`Generation failed: ${errMsg}`, 'error');
      return null;
    } catch (err) {
      if (isStaleProductOperation(pId, opEpoch)) return null;
      if (err?.jobState === 'CLIENT_ABORTED') return null;
      console.error('Synthesize views error:', err);
      addNotification(`Generation error: ${err.message}`, 'error');
      return null;
    } finally {
      setIsGeneratingViews(false);
    }
  }, [updateProductById, addNotification, isStaleProductOperation]);

  const directReconstructWithoutScraping = useCallback(async (productPayload) => {
    const payload = productPayload || activeProductRef.current;
    const targetId = payload.id || activeIdRef.current;
    const refImage = extractReferenceUrl(payload.selected_reference)
      || extractReferenceUrl(payload.best_reference)
      || extractReferenceUrl(payload.thumbnail || payload.seed_image);

    if (!refImage) {
      addNotification('Please upload an image before direct 3D generation.', 'error');
      return;
    }

    const cleanCandidate = {
      id: `direct-seed-${Date.now()}`,
      url: refImage,
      title: payload.name ? `${payload.name} (Direct Reference)` : 'Direct Reference Image',
      source: 'Direct Upload (Without Scraping)',
      angle: 'Front / Canonical',
      verified_viewpoint: 'FRONT',
      status: 'VERIFIED',
      validation_status: 'VERIFIED',
      technical_usable: true,
      reconstruction_eligible: true,
      is_seed: true,
    };

    updateProductById(targetId, {
      ...payload,
      selected_reference: cleanCandidate,
      best_reference: cleanCandidate,
      scrapedImages: [cleanCandidate],
      imagesCount: 1,
      currentStage: 3,
    });

    if (activeIdRef.current === targetId) {
      setCurrentStage(3);
    }

    addNotification('Dispatched directly to Pixal3D without scraping!', 'info');

    await startReconstruction({
      ...payload,
      workflowMode: 'img23d_direct',
      selected_reference: cleanCandidate,
      best_reference: cleanCandidate,
      approved_views: [cleanCandidate],
      scrapedImages: [cleanCandidate],
    });
  }, [updateProductById, startReconstruction, addNotification]);

  // CR3-001 & CR3-002: Sync per-product automated dashboard display strictly when idle.
  // Rebuilds clean workflows per active product so switching products never retains previous product's WF outputs.
  const idleDashboardWorkflows = useMemo(() => {
    return buildIdleAutomatedWorkflowsForProduct(activeProduct);
  }, [activeProduct]);

  useEffect(() => {
    if (!activeProduct || automatedRunState.isRunning) return;
    if (automatedRunState.activeProductId && automatedRunState.activeProductId !== activeProduct.id) {
      setAutomatedRunState({
        ...defaultAutomatedRunState,
        activeProductId: activeProduct.id,
        workflows: idleDashboardWorkflows,
      });
      return;
    }

    setAutomatedRunState((prev) => {
      const nextWf = { ...prev.workflows };
      for (const k of ['wf1', 'wf2', 'wf3', 'wf4']) {
        const derived = idleDashboardWorkflows[k];
        if (derived.status === 'COMPLETED' && prev.workflows[k]?.status !== 'COMPLETED') {
          nextWf[k] = derived;
        }
      }
      return {
        ...prev,
        activeProductId: activeProduct.id,
        workflows: nextWf,
      };
    });
  }, [activeProduct, automatedRunState.isRunning, automatedRunState.activeProductId, idleDashboardWorkflows]);

  const extractProductSeedImage = useCallback((prod) => {
    if (!prod) return '';
    return prod.selected_reference?.url
      || prod.best_reference?.url
      || (prod.scrapedImages && prod.scrapedImages.find((i) => i.is_selected_reference)?.url)
      || (prod.scrapedImages && prod.scrapedImages.find((i) => i.status === 'VERIFIED' && i.reconstruction_eligible !== false)?.url)
      || prod.thumbnail
      || prod.seed_image
      || '';
  }, []);

  /**
   * Executes complete Automated WF2 sequence (CR3-003 / CR3-004):
   * 1. Start research & poll exact research job_id
   * 2. Retrieve results & update product research state
   * 3. Select eligible verified photographic anchor via Q1 check
   * 4. If no eligible anchor exists -> pause cleanly (never auto-select uncertain/rejected/ineligible)
   * 5. Submit Zero123++ view synthesis on anchor, poll exact generation job_id
   * 6. Validate generated views & mark COMPLETED only when views exist
   */
  const executeAutomatedWf2Step = useCallback(async ({
    payload,
    targetId,
    opEpoch,
    signal,
    onPatchWf2,
  }) => {
    const t0 = Date.now();
    const startRes = await startResearchJob({
      ...payload,
      id: targetId,
      product_id: targetId,
      force_restart: true,
    }, { signal });
    const researchJobId = startRes?.job?.job_id || targetId;

    onPatchWf2({
      researchJobId,
      current_phase: 'Searching authentic product photos...',
    });

    const researchOutcome = await pollAuthoritativeJobUntilTerminal({
      fetchStatus: () => getResearchStatus(researchJobId, { signal }),
      intervalMs: 2000,
      signal,
      onProgress: (job) => {
        const pct = Math.round((job.progress || 0.1) * 50);
        onPatchWf2({
          progress: Math.max(pct, 10),
          current_phase: job.current_phase || 'Researching web candidates...',
        });
      },
    });

    if (researchOutcome.state === 'DISCONNECTED') {
      const err = new Error(researchOutcome.error || 'Backend disconnected during WF2 research');
      err.is_connectivity_error = true;
      throw err;
    }
    if (researchOutcome.state === 'CANCELLED' || researchOutcome.state === 'INTERRUPTED' || researchOutcome.state === 'CLIENT_ABORTED') {
      return {
        outcomeState: researchOutcome.state,
        error: researchOutcome.error,
      };
    }
    if (researchOutcome.state !== 'COMPLETED') {
      throw new Error(researchOutcome.error || 'Research step failed');
    }

    let results = researchOutcome.statusResponse?.results;
    if (!results) {
      results = await getResearchResults(researchJobId);
    }

    const researchElapsed = parseFloat(((Date.now() - t0) / 1000).toFixed(1));
    const latestProd = productsRef.current.find((p) => p.id === targetId) || payload;
    const researchFields = buildResearchUpdateFields(results, latestProd);
    if (!isStaleProductOperation(targetId, opEpoch)) {
      updateProductById(targetId, researchFields);
    }

    const imgs = researchFields.scrapedImages || [];
    const authImgs = imgs.filter((i) => (i.validation_status || i.status) === 'VERIFIED');
    const anchorPick = selectEligibleWf2Anchor(results);

    if (!anchorPick.anchor) {
      return {
        outcomeState: 'PAUSED',
        researchElapsed,
        scrapedImages: imgs,
        authenticCount: authImgs.length,
        candidateCount: imgs.length,
        pauseReason: anchorPick.reason,
        verifiedPool: authImgs,
      };
    }

    const anchorUrl = extractReferenceUrl(anchorPick.anchor);
    const seed = payload.seed ?? ZERO123_DEFAULT_SEED;
    const profileId = payload.zero123_profile_id || ZERO123_DEFAULT_PROFILE;

    onPatchWf2({
      progress: 55,
      researchDurationSec: researchElapsed,
      scrapedImages: imgs,
      authenticCount: authImgs.length,
      candidateCount: imgs.length,
      anchorCandidate: anchorPick.anchor,
      current_phase: 'Synthesizing 6 views from verified anchor (Zero123++)...',
    });

    const tSynth = Date.now();
    let genJobId = null;
    const synthResult = await synthesizeNovelViews({
      product_id: targetId,
      selected_reference: anchorPick.anchor,
      image_url: anchorUrl,
      seed,
      profile_id: profileId,
      prompt: payload.prompt || payload.name || '',
    }, {
      signal,
      onJobSubmitted: (jobObj) => {
        genJobId = jobObj?.job_id || null;
        onPatchWf2({ generationJobId: genJobId, progress: 65 });
      },
      onProgress: (jobObj) => {
        const pct = 60 + Math.round((jobObj?.progress || 0.2) * 35);
        onPatchWf2({ progress: Math.min(95, pct) });
      },
    });

    const synthElapsed = parseFloat(((Date.now() - tSynth) / 1000).toFixed(1));
    const rawViews = Array.isArray(synthResult?.views) ? synthResult.views : [];
    if (!synthResult?.success || rawViews.length === 0) {
      throw new Error(synthResult?.error || 'Zero123++ returned zero synthesized viewpoints for verified anchor.');
    }

    const wf2Views = rawViews.map((v, i) => ({
      ...v,
      id: v.id || `wf2-view-${Date.now()}-${i}`,
      is_generated: true,
      requires_synthetic_opt_in: v.requires_synthetic_opt_in ?? true,
      reconstruction_eligible: false,
      seed: synthResult.seed ?? seed,
      profile_id: synthResult.profile_id || profileId,
    }));

    const acceptedCount = wf2Views.filter((v) => v.quality_gate_status === 'ACCEPTED').length;
    const totalElapsed = parseFloat(((Date.now() - t0) / 1000).toFixed(1));

    if (!isStaleProductOperation(targetId, opEpoch)) {
      updateProductById(targetId, {
        wf2GeneratedViews: wf2Views,
        wf2Completed: true,
        best_reference: anchorPick.anchor,
        selected_reference: anchorPick.anchor,
      });
    }

    return {
      outcomeState: 'COMPLETED',
      totalElapsed,
      researchElapsed,
      synthElapsed,
      scrapedImages: imgs,
      authenticCount: authImgs.length,
      candidateCount: imgs.length,
      anchorCandidate: anchorPick.anchor,
      views: wf2Views,
      generationJobId: genJobId || synthResult.job_id || null,
      qualitySummary: {
        totalViews: wf2Views.length,
        acceptedCount,
        seed: synthResult.seed ?? seed,
        profile_id: synthResult.profile_id || profileId,
      },
      verifiedPool: authImgs,
    };
  }, [buildResearchUpdateFields, isStaleProductOperation, updateProductById]);

  const runAutomatedFourWorkflows = useCallback(async (productPayload) => {
    const payload = productPayload || activeProductRef.current;
    const targetId = payload.id || activeIdRef.current;
    const seedImage = extractProductSeedImage(payload);
    const valCheck = validateWorkflowSubmissionPayload({ ...payload, seed_image: seedImage }, 'img23d_direct');

    if (!seedImage || !valCheck.ok) {
      addNotification(valCheck.error || 'Please provide a reference image first.', 'error');
      return;
    }

    const preHealth = await checkBackendHealth(5000);
    if (!preHealth.reachable) {
      const msg = preHealth.error || 'Backend unreachable';
      setAutomatedRunState((prev) => ({
        ...prev,
        isRunning: false,
        currentStep: 0,
        activeProductId: targetId,
        backendUnreachable: true,
        backendError: msg,
      }));
      addNotification(`Cannot start 4-Workflow run — backend unreachable (${msg}).`, 'error');
      return;
    }

    const opEpoch = productEpochRef.current.get(targetId) || 0;
    const signal = mountedAbortRef.current?.signal || null;
    updateProductById(targetId, payload);
    setCurrentStage(6);

    const startTime = Date.now();
    let localWorkflows = JSON.parse(JSON.stringify(defaultAutomatedRunState.workflows));
    let connectivityLost = false;
    let connectivityErrMsg = null;

    const recordStepStatus = (wfKey, patch) => {
      if (isStaleProductOperation(targetId, opEpoch)) return;
      localWorkflows = {
        ...localWorkflows,
        [wfKey]: { ...localWorkflows[wfKey], ...patch },
      };
      setAutomatedRunState((prev) => ({
        ...prev,
        workflows: {
          ...prev.workflows,
          [wfKey]: { ...prev.workflows[wfKey], ...patch },
        },
      }));
    };

    const verifyConnectivityOnError = async (err) => {
      if (isConnectivityFailure(err)) {
        return { lost: true, msg: err?.message || 'Backend connection refused' };
      }
      const probe = await checkBackendHealth(3000);
      if (!probe.reachable) {
        return { lost: true, msg: probe.error || 'Backend connection lost during execution' };
      }
      return { lost: false, msg: null };
    };

    const abortRemainingNotStarted = (reasonText) => {
      for (const rk of ['wf1', 'wf2', 'wf3', 'wf4']) {
        if (localWorkflows[rk]?.status === 'IDLE') {
          recordStepStatus(rk, { status: 'NOT_STARTED', progress: 0, error: reasonText });
        }
      }
    };

    setAutomatedRunState({
      ...defaultAutomatedRunState,
      isRunning: true,
      currentStep: 1,
      startedAt: startTime,
      activeProductId: targetId,
      backendUnreachable: false,
      backendError: null,
      workflows: {
        ...defaultAutomatedRunState.workflows,
        wf1: { ...defaultAutomatedRunState.workflows.wf1, status: 'RUNNING', progress: 15 },
      },
    });
    localWorkflows.wf1 = { ...localWorkflows.wf1, status: 'RUNNING', progress: 15 };

    addNotification('Starting Automated 4-Workflow Run (Sequential Safe Queue)...', 'info');

    let wf2VerifiedPool = null;

    // WORKFLOW 1: Direct Image -> Zero123++ (No Scraping)
    try {
      const t0 = Date.now();
      const res = await synthesizeNovelViews({
        product_id: targetId,
        image_url: seedImage,
        seed: payload.seed ?? ZERO123_DEFAULT_SEED,
        profile_id: payload.zero123_profile_id || ZERO123_DEFAULT_PROFILE,
        prompt: payload.prompt || payload.name || '',
      }, { signal });

      const elapsed = parseFloat(((Date.now() - t0) / 1000).toFixed(1));
      if (res && res.success && Array.isArray(res.views) && res.views.length > 0) {
        recordStepStatus('wf1', {
          status: 'COMPLETED',
          progress: 100,
          durationSec: elapsed,
          views: res.views,
          seed: res.seed,
          profile_id: res.profile_id,
          error: null,
        });
        updateProductById(targetId, { generatedViews: res.views });
        addNotification(`Workflow 1 (Zero123++ 6-Views) completed in ${elapsed}s!`, 'success');
      } else {
        throw new Error(res?.error || 'View synthesis failed');
      }
    } catch (err) {
      const conn = await verifyConnectivityOnError(err);
      const errMsg = conn.lost ? `Backend unreachable: ${conn.msg}` : err.message;
      recordStepStatus('wf1', { status: 'FAILED', progress: 0, error_code: err.error_code || null, error: errMsg });
      addNotification(`Workflow 1: ${errMsg}`, 'error');
      if (conn.lost) {
        connectivityLost = true;
        connectivityErrMsg = conn.msg;
      }
    }

    // WORKFLOW 2: Image -> Image With Scraping (Research -> Eligible Anchor -> Zero123++)
    if (!connectivityLost && !signal?.aborted) {
      setAutomatedRunState((prev) => ({ ...prev, currentStep: 2 }));
      recordStepStatus('wf2', { status: 'RUNNING', progress: 10, error: null, pauseReason: null });

      try {
        const wf2Out = await executeAutomatedWf2Step({
          payload,
          targetId,
          opEpoch,
          signal,
          onPatchWf2: (patch) => recordStepStatus('wf2', patch),
        });

        wf2VerifiedPool = wf2Out.verifiedPool || null;

        if (wf2Out.outcomeState === 'COMPLETED') {
          recordStepStatus('wf2', {
            status: 'COMPLETED',
            progress: 100,
            durationSec: wf2Out.totalElapsed,
            researchDurationSec: wf2Out.researchElapsed,
            synthesisDurationSec: wf2Out.synthElapsed,
            scrapedImages: wf2Out.scrapedImages,
            authenticCount: wf2Out.authenticCount,
            candidateCount: wf2Out.candidateCount,
            anchorCandidate: wf2Out.anchorCandidate,
            views: wf2Out.views,
            generationJobId: wf2Out.generationJobId,
            qualitySummary: wf2Out.qualitySummary,
            error: null,
          });
          addNotification(`Workflow 2 (Research + Zero123++) completed in ${wf2Out.totalElapsed}s!`, 'success');
        } else if (wf2Out.outcomeState === 'PAUSED') {
          recordStepStatus('wf2', {
            status: 'PAUSED',
            progress: 50,
            researchDurationSec: wf2Out.researchElapsed,
            scrapedImages: wf2Out.scrapedImages,
            authenticCount: wf2Out.authenticCount,
            candidateCount: wf2Out.candidateCount,
            pauseReason: wf2Out.pauseReason,
            error_code: 'NO_ELIGIBLE_ANCHOR',
            error: wf2Out.pauseReason,
          });
          addNotification(`Workflow 2 paused: ${wf2Out.pauseReason}`, 'warning');
        } else {
          recordStepStatus('wf2', {
            status: wf2Out.outcomeState === 'CLIENT_ABORTED' ? 'CANCELLED' : wf2Out.outcomeState,
            progress: 0,
            error: wf2Out.error,
          });
          addNotification(`Workflow 2 ${wf2Out.outcomeState}: ${wf2Out.error}`, 'warning');
        }
      } catch (err) {
        const conn = await verifyConnectivityOnError(err);
        const errMsg = conn.lost ? `Backend unreachable: ${conn.msg}` : err.message;
        recordStepStatus('wf2', { status: 'FAILED', progress: 0, error_code: err.error_code || null, error: errMsg });
        addNotification(`Workflow 2: ${errMsg}`, 'error');
        if (conn.lost) {
          connectivityLost = true;
          connectivityErrMsg = conn.msg;
        }
      }
    }

    // WORKFLOW 3: Direct Single-View Pixal3D (No Scraping)
    if (!connectivityLost && !signal?.aborted) {
      setAutomatedRunState((prev) => ({ ...prev, currentStep: 3 }));
      recordStepStatus('wf3', { status: 'RUNNING', progress: 15, error: null });

      try {
        const t0 = Date.now();
        const wf3TargetId = `${targetId}_direct3d`;
        const queueRes = await queueReconstruction({
          product_id: wf3TargetId,
          product_title: `${payload.name || 'Product'} (Direct 3D)`,
          product_sku: `${payload.modelNumber || payload.id}-DIRECT`,
          reference_image: seedImage,
          profile_id: payload.pixal3d_profile_id || PIXAL3D_SV_DEFAULT_PROFILE,
          engine: 'Pixal3D',
          single_view_only: true,
          approved_views: [],
        });

        const wf3JobId = queueRes?.job_id || wf3TargetId;
        const wf3Outcome = await pollAuthoritativeJobUntilTerminal({
          fetchStatus: () => getReconstructionStatus(wf3JobId, { signal }),
          intervalMs: 2000,
          signal,
          onProgress: (job) => {
            const pct = Math.round((job.progress || 0.2) * 100);
            recordStepStatus('wf3', { progress: Math.max(pct, 20), current_phase: job.current_phase });
          },
        });

        if (wf3Outcome.state === 'COMPLETED') {
          const st = wf3Outcome.statusResponse;
          const elapsed = st.generation_time_sec || parseFloat(((Date.now() - t0) / 1000).toFixed(1));
          const modelUrl = st.model_url || st.job?.result?.model_url || st.job?.model_url;
          const meshStats = st.mesh_stats || st.job?.result?.mesh_stats || st.job?.result?.mesh_telemetry;
          recordStepStatus('wf3', {
            status: 'COMPLETED',
            progress: 100,
            durationSec: elapsed,
            modelUrl,
            meshStats,
            error: null,
          });
          updateProductById(targetId, { directModelUrl: modelUrl, directMeshStats: meshStats });
          addNotification(`Workflow 3 (Single-View Pixal3D) completed in ${elapsed}s!`, 'success');
        } else if (wf3Outcome.state === 'DISCONNECTED') {
          const disconnErr = new Error(wf3Outcome.error || 'Backend disconnected during WF3 reconstruction');
          disconnErr.is_connectivity_error = true;
          throw disconnErr;
        } else if (wf3Outcome.state === 'CANCELLED' || wf3Outcome.state === 'INTERRUPTED') {
          recordStepStatus('wf3', { status: wf3Outcome.state, progress: 0, error: wf3Outcome.error });
          addNotification(`Workflow 3 ${wf3Outcome.state}: ${wf3Outcome.error}`, 'warning');
        } else {
          throw new Error(wf3Outcome.error || 'Direct 3D reconstruction failed');
        }
      } catch (err) {
        const conn = await verifyConnectivityOnError(err);
        const errMsg = conn.lost ? `Backend unreachable: ${conn.msg}` : err.message;
        recordStepStatus('wf3', { status: 'FAILED', progress: 0, error_code: err.error_code || null, error: errMsg });
        addNotification(`Workflow 3: ${errMsg}`, 'error');
        if (conn.lost) {
          connectivityLost = true;
          connectivityErrMsg = conn.msg;
        }
      }
    }

    // WORKFLOW 4: Multi-View Pixal3D (Never silently downgrades)
    if (!connectivityLost && !signal?.aborted) {
      setAutomatedRunState((prev) => ({ ...prev, currentStep: 4 }));
      recordStepStatus('wf4', { status: 'RUNNING', progress: 15, error_code: null, error: null });

      try {
        const t0 = Date.now();
        const wf4TargetId = targetId;
        const latestProd = productsRef.current.find((p) => p.id === targetId) || payload;
        const mvPlan = buildWorkflow4QueuePayload({
          payload: latestProd,
          targetId: wf4TargetId,
          wf2Verified: wf2VerifiedPool,
          seedImage,
          allowSingleViewFallback: Boolean(payload.allow_single_view_fallback),
          allowGeneratedViews: Boolean(payload.allow_generated_views),
        });

        if (!mvPlan.ok) {
          recordStepStatus('wf4', {
            status: 'INSUFFICIENT_VIEWS',
            progress: 0,
            error_code: mvPlan.error_code,
            viewCount: mvPlan.view_count,
            error: mvPlan.error,
          });
          addNotification(`Workflow 4 paused: ${mvPlan.error}`, 'warning');
        } else {
          const queueRes = await queueReconstruction(mvPlan.payload);
          const wf4JobId = queueRes?.job_id || wf4TargetId;

          const wf4Outcome = await pollAuthoritativeJobUntilTerminal({
            fetchStatus: () => getReconstructionStatus(wf4JobId, { signal }),
            intervalMs: 2000,
            signal,
            onProgress: (job) => {
              const pct = Math.round((job.progress || 0.2) * 100);
              recordStepStatus('wf4', { progress: Math.max(pct, 10), current_phase: job.current_phase });
            },
          });

          if (wf4Outcome.state === 'COMPLETED') {
            const st = wf4Outcome.statusResponse;
            const elapsed = st.generation_time_sec || parseFloat(((Date.now() - t0) / 1000).toFixed(1));
            const modelUrl = st.model_url || st.job?.result?.model_url || st.job?.model_url;
            const meshStats = st.mesh_stats || st.job?.result?.mesh_stats || st.job?.result?.mesh_telemetry;
            const telemetry = st.telemetry || st.job?.result?.telemetry || null;
            const qaWarnings = st.qa_warnings || st.result?.qa_warnings || st.job?.result?.qa_warnings || [];
            recordStepStatus('wf4', {
              status: 'COMPLETED',
              progress: 100,
              durationSec: elapsed,
              modelUrl,
              meshStats,
              telemetry,
              qaWarnings,
              engineUsed: st.reconstruction_engine || st.job?.result?.reconstruction_engine || (mvPlan.is_multiview ? 'Multi-View Pixal3D' : 'Pixal3D'),
              error: null,
            });
            await applyReconstructionCompletion(targetId, st, seedImage, opEpoch);
            addNotification(`Workflow 4 (${mvPlan.is_multiview ? 'Pixal3D-MV' : 'Single-View Fallback'}) finished in ${elapsed}s!`, 'success');
          } else if (wf4Outcome.state === 'DISCONNECTED') {
            const disconnErr = new Error(wf4Outcome.error || 'Backend disconnected during WF4 reconstruction');
            disconnErr.is_connectivity_error = true;
            throw disconnErr;
          } else if (wf4Outcome.state === 'CANCELLED' || wf4Outcome.state === 'INTERRUPTED') {
            recordStepStatus('wf4', { status: wf4Outcome.state, progress: 0, error: wf4Outcome.error });
            addNotification(`Workflow 4 ${wf4Outcome.state}: ${wf4Outcome.error}`, 'warning');
          } else {
            throw new Error(wf4Outcome.error || 'Multi-view 3D reconstruction failed');
          }
        }
      } catch (err) {
        const conn = await verifyConnectivityOnError(err);
        const errMsg = conn.lost ? `Backend unreachable: ${conn.msg}` : err.message;
        recordStepStatus('wf4', { status: 'FAILED', progress: 0, error_code: err.error_code || null, error: errMsg });
        addNotification(`Workflow 4: ${errMsg}`, 'error');
        if (conn.lost) {
          connectivityLost = true;
          connectivityErrMsg = conn.msg;
        }
      }
    }

    if (connectivityLost) {
      abortRemainingNotStarted(`Not started: backend unreachable (${connectivityErrMsg || 'connection lost'})`);
    }

    const totalElapsed = parseFloat(((Date.now() - startTime) / 1000).toFixed(1));
    if (!isStaleProductOperation(targetId, opEpoch)) {
      setAutomatedRunState((prev) => ({
        ...prev,
        isRunning: false,
        currentStep: 0,
        totalDurationSec: totalElapsed,
        backendUnreachable: connectivityLost,
        backendError: connectivityErrMsg,
      }));

      const outcomeSummary = summarizeAutomatedRunOutcomes(localWorkflows, totalElapsed, {
        backendUnreachable: connectivityLost,
        backendError: connectivityErrMsg,
      });
      const finalNote = formatAutomatedRunNotification(outcomeSummary);
      addNotification(finalNote.message, finalNote.level);
    }
  }, [
    addNotification,
    applyReconstructionCompletion,
    executeAutomatedWf2Step,
    extractProductSeedImage,
    isStaleProductOperation,
    updateProductById,
  ]);

  const runSingleAutomatedWorkflow = useCallback(async (wfKey, productPayload) => {
    const payload = productPayload || activeProductRef.current;
    const targetId = payload.id || activeIdRef.current;
    const seedImage = extractProductSeedImage(payload);
    const valCheck = validateWorkflowSubmissionPayload(
      { ...payload, seed_image: seedImage },
      wfKey === 'wf2' ? 'img2img_scraped' : 'img23d_direct'
    );

    if ((wfKey === 'wf1' || wfKey === 'wf3' || (!seedImage && wfKey === 'wf4')) && !seedImage) {
      addNotification(valCheck.error || 'Please provide a reference image first.', 'error');
      return;
    }

    const preHealth = await checkBackendHealth(5000);
    if (!preHealth.reachable) {
      const msg = preHealth.error || 'Backend unreachable';
      setAutomatedRunState((prev) => ({
        ...prev,
        activeProductId: targetId,
        backendUnreachable: true,
        backendError: msg,
        workflows: {
          ...prev.workflows,
          [wfKey]: { ...prev.workflows[wfKey], status: 'FAILED', progress: 0, error: `Backend unreachable: ${msg}` },
        },
      }));
      addNotification(`Cannot run ${wfKey.toUpperCase()} — backend unreachable (${msg}).`, 'error');
      return;
    }

    const opEpoch = productEpochRef.current.get(targetId) || 0;
    const signal = mountedAbortRef.current?.signal || null;
    updateProductById(targetId, payload);
    setCurrentStage(6);

    const patchWf = (patch) => {
      if (isStaleProductOperation(targetId, opEpoch)) return;
      setAutomatedRunState((prev) => ({
        ...prev,
        workflows: {
          ...prev.workflows,
          [wfKey]: { ...prev.workflows[wfKey], ...patch },
        },
      }));
    };

    setAutomatedRunState((prev) => ({
      ...prev,
      activeProductId: targetId,
      backendUnreachable: false,
      backendError: null,
      workflows: {
        ...prev.workflows,
        [wfKey]: { ...prev.workflows[wfKey], status: 'RUNNING', progress: 15, error: null, error_code: null },
      },
    }));

    const t0 = Date.now();
    if (wfKey === 'wf1') {
      try {
        addNotification('Synthesizing 6 canonical viewpoints via Zero123++...', 'info');
        const res = await synthesizeNovelViews({
          product_id: targetId,
          image_url: seedImage,
          seed: payload.seed ?? ZERO123_DEFAULT_SEED,
          profile_id: payload.zero123_profile_id || ZERO123_DEFAULT_PROFILE,
          prompt: payload.prompt || payload.name || '',
        }, { signal });
        const elapsed = parseFloat(((Date.now() - t0) / 1000).toFixed(1));
        if (res && res.success && Array.isArray(res.views) && res.views.length > 0) {
          patchWf({ status: 'COMPLETED', progress: 100, durationSec: elapsed, views: res.views, seed: res.seed, profile_id: res.profile_id });
          updateProductById(targetId, { generatedViews: res.views });
          addNotification(`Workflow 1 finished in ${elapsed}s!`, 'success');
        } else {
          throw new Error(res?.error || 'Zero123++ view synthesis failed');
        }
      } catch (err) {
        patchWf({ status: 'FAILED', progress: 0, error_code: err.error_code || null, error: err.message });
        addNotification(`Workflow 1 failed: ${err.message}`, 'error');
      }
    } else if (wfKey === 'wf2') {
      try {
        addNotification('Running Workflow 2: Research -> Verified Anchor -> Zero123++ View Synthesis...', 'info');
        const wf2Out = await executeAutomatedWf2Step({
          payload,
          targetId,
          opEpoch,
          signal,
          onPatchWf2: patchWf,
        });

        if (wf2Out.outcomeState === 'COMPLETED') {
          patchWf({
            status: 'COMPLETED',
            progress: 100,
            durationSec: wf2Out.totalElapsed,
            researchDurationSec: wf2Out.researchElapsed,
            synthesisDurationSec: wf2Out.synthElapsed,
            scrapedImages: wf2Out.scrapedImages,
            authenticCount: wf2Out.authenticCount,
            candidateCount: wf2Out.candidateCount,
            anchorCandidate: wf2Out.anchorCandidate,
            views: wf2Out.views,
            generationJobId: wf2Out.generationJobId,
            qualitySummary: wf2Out.qualitySummary,
            error: null,
          });
          addNotification(`Workflow 2 finished in ${wf2Out.totalElapsed}s!`, 'success');
        } else if (wf2Out.outcomeState === 'PAUSED') {
          patchWf({
            status: 'PAUSED',
            progress: 50,
            researchDurationSec: wf2Out.researchElapsed,
            scrapedImages: wf2Out.scrapedImages,
            authenticCount: wf2Out.authenticCount,
            candidateCount: wf2Out.candidateCount,
            pauseReason: wf2Out.pauseReason,
            error_code: 'NO_ELIGIBLE_ANCHOR',
            error: wf2Out.pauseReason,
          });
          addNotification(`Workflow 2 paused: ${wf2Out.pauseReason}`, 'warning');
        } else {
          patchWf({
            status: wf2Out.outcomeState === 'CLIENT_ABORTED' ? 'CANCELLED' : wf2Out.outcomeState,
            progress: 0,
            error: wf2Out.error,
          });
          addNotification(`Workflow 2 ${wf2Out.outcomeState}: ${wf2Out.error}`, 'warning');
        }
      } catch (err) {
        patchWf({ status: 'FAILED', progress: 0, error_code: err.error_code || null, error: err.message });
        addNotification(`Workflow 2 failed: ${err.message}`, 'error');
      }
    } else if (wfKey === 'wf3') {
      try {
        addNotification('Running direct single-view Pixal3D reconstruction...', 'info');
        const wf3TargetId = `${targetId}_direct3d`;
        const queueRes = await queueReconstruction({
          product_id: wf3TargetId,
          product_title: `${payload.name || 'Product'} (Direct 3D)`,
          product_sku: `${payload.modelNumber || payload.id}-DIRECT`,
          reference_image: seedImage,
          profile_id: payload.pixal3d_profile_id || PIXAL3D_SV_DEFAULT_PROFILE,
          engine: 'Pixal3D',
          single_view_only: true,
          approved_views: [],
        });
        const wf3JobId = queueRes?.job_id || wf3TargetId;
        const wf3SingleOutcome = await pollAuthoritativeJobUntilTerminal({
          fetchStatus: () => getReconstructionStatus(wf3JobId, { signal }),
          intervalMs: 2000,
          signal,
          onProgress: (job) => {
            const pct = Math.round((job.progress || 0.2) * 100);
            patchWf({ progress: Math.max(pct, 20), current_phase: job.current_phase });
          },
        });
        if (wf3SingleOutcome.state === 'COMPLETED') {
          const st = wf3SingleOutcome.statusResponse;
          const elapsed = st.generation_time_sec || parseFloat(((Date.now() - t0) / 1000).toFixed(1));
          const modelUrl = st.model_url || st.job?.result?.model_url || st.job?.model_url;
          const meshStats = st.mesh_stats || st.job?.result?.mesh_stats || st.job?.result?.mesh_telemetry;
          patchWf({ status: 'COMPLETED', progress: 100, durationSec: elapsed, modelUrl, meshStats });
          updateProductById(targetId, { directModelUrl: modelUrl, directMeshStats: meshStats });
          addNotification(`Workflow 3 finished in ${elapsed}s!`, 'success');
        } else if (wf3SingleOutcome.state === 'CANCELLED' || wf3SingleOutcome.state === 'INTERRUPTED' || wf3SingleOutcome.state === 'DISCONNECTED') {
          patchWf({ status: wf3SingleOutcome.state, progress: 0, error: wf3SingleOutcome.error });
          addNotification(`Workflow 3 ${wf3SingleOutcome.state}: ${wf3SingleOutcome.error}`, 'warning');
        } else {
          throw new Error(wf3SingleOutcome.error || 'Reconstruction failed');
        }
      } catch (err) {
        patchWf({ status: 'FAILED', progress: 0, error_code: err.error_code || null, error: err.message });
        addNotification(`Workflow 3 failed: ${err.message}`, 'error');
      }
    } else if (wfKey === 'wf4') {
      try {
        const latestProd = productsRef.current.find((p) => p.id === targetId) || payload;
        const mvPlan = buildWorkflow4QueuePayload({
          payload: latestProd,
          targetId,
          wf2Verified: null,
          seedImage,
          allowSingleViewFallback: Boolean(payload.allow_single_view_fallback),
          allowGeneratedViews: Boolean(payload.allow_generated_views),
        });

        if (!mvPlan.ok) {
          patchWf({
            status: 'INSUFFICIENT_VIEWS',
            progress: 0,
            error_code: mvPlan.error_code,
            viewCount: mvPlan.view_count,
            error: mvPlan.error,
          });
          addNotification(`Workflow 4 paused: ${mvPlan.error}`, 'warning');
          return;
        }

        addNotification(
          mvPlan.is_multiview
            ? `Reconstructing multi-view 3D model with Pixal3D-MV (${mvPlan.view_count} real views)...`
            : 'Reconstructing 3D model via explicit Single-View fallback...',
          'info'
        );

        const queueRes = await queueReconstruction(mvPlan.payload);
        const wf4JobId = queueRes?.job_id || targetId;
        const wf4SingleOutcome = await pollAuthoritativeJobUntilTerminal({
          fetchStatus: () => getReconstructionStatus(wf4JobId, { signal }),
          intervalMs: 2000,
          signal,
          onProgress: (job) => {
            const pct = Math.round((job.progress || 0.2) * 100);
            patchWf({ progress: Math.max(pct, 10), current_phase: job.current_phase });
          },
        });
        if (wf4SingleOutcome.state === 'COMPLETED') {
          const st = wf4SingleOutcome.statusResponse;
          const elapsed = st.generation_time_sec || parseFloat(((Date.now() - t0) / 1000).toFixed(1));
          const modelUrl = st.model_url || st.job?.result?.model_url || st.job?.model_url;
          const meshStats = st.mesh_stats || st.job?.result?.mesh_stats || st.job?.result?.mesh_telemetry;
          const telemetry = st.telemetry || st.job?.result?.telemetry || null;
          const qaWarnings = st.qa_warnings || st.result?.qa_warnings || st.job?.result?.qa_warnings || [];
          patchWf({
            status: 'COMPLETED',
            progress: 100,
            durationSec: elapsed,
            modelUrl,
            meshStats,
            telemetry,
            qaWarnings,
            engineUsed: st.reconstruction_engine || st.job?.result?.reconstruction_engine || (mvPlan.is_multiview ? 'Multi-View Pixal3D' : 'Pixal3D'),
          });
          await applyReconstructionCompletion(targetId, st, seedImage, opEpoch);
          addNotification(`Workflow 4 finished in ${elapsed}s!`, 'success');
        } else if (wf4SingleOutcome.state === 'CANCELLED' || wf4SingleOutcome.state === 'INTERRUPTED' || wf4SingleOutcome.state === 'DISCONNECTED') {
          patchWf({ status: wf4SingleOutcome.state, progress: 0, error: wf4SingleOutcome.error });
          addNotification(`Workflow 4 ${wf4SingleOutcome.state}: ${wf4SingleOutcome.error}`, 'warning');
        } else {
          throw new Error(wf4SingleOutcome.error || 'Reconstruction failed');
        }
      } catch (err) {
        patchWf({ status: 'FAILED', progress: 0, error_code: err.error_code || null, error: err.message });
        addNotification(`Workflow 4 failed: ${err.message}`, 'error');
      }
    }
  }, [
    addNotification,
    applyReconstructionCompletion,
    executeAutomatedWf2Step,
    extractProductSeedImage,
    isStaleProductOperation,
    updateProductById,
  ]);

  const hasActiveJobs = useMemo(() => {
    const rActive = Object.values(researchJobs).some(
      (j) => j && j.job_id && j.job_id !== 'pending' && POLLING_ACTIVE_STATUSES.has(String(j.status || '').toUpperCase())
    );
    const cActive = Object.values(reconstructionJobs).some(
      (j) => j && j.job_id !== 'pending' && POLLING_ACTIVE_STATUSES.has(String(j.status || '').toUpperCase())
    );
    return rActive || cActive;
  }, [researchJobs, reconstructionJobs]);

  // CR3-009: Sequential non-overlapping background poller (replaces overlapping setInterval)
  useEffect(() => {
    if (!hasActiveJobs) return undefined;
    let cancelled = false;
    let timerId = null;

    const runPollCycle = async () => {
      if (cancelled) return;

      // 1. Poll active research jobs sequentially
      const activeResearchEntries = Object.entries(researchJobsRef.current).filter(
        ([pid, job]) =>
          !deletedProductIdsRef.current.has(pid) &&
          job &&
          job.job_id &&
          job.job_id !== 'pending' &&
          POLLING_ACTIVE_STATUSES.has(String(job.status || '').toUpperCase())
      );

      for (const [productId, prevJob] of activeResearchEntries) {
        if (cancelled) return;
        const opEpoch = productEpochRef.current.get(productId) || 0;
        try {
          const res = await getResearchStatus(prevJob.job_id);
          if (cancelled || isStaleProductOperation(productId, opEpoch)) continue;

          if (res.success && res.job) {
            setResearchJobs((prev) => ({
              ...prev,
              [productId]: {
                ...res.job,
                stage_telemetry: res.stage_telemetry || res.job.stage_telemetry,
                validation_status_info: res.validation_status_info || res.job.stage_telemetry?.validation_status,
              },
            }));

            if (res.job.status === 'COMPLETED' && res.results) {
              const existingProd = productsRef.current.find((p) => p.id === productId);
              if (existingProd) {
                updateProductById(productId, buildResearchUpdateFields(res.results, existingProd));
              }
              if (activeIdRef.current !== productId) {
                const pName = existingProd?.name || productId;
                addNotification(`${pName} research completed.`, 'success');
              }
            } else if (res.job.status === 'FAILED' || res.job.status === 'INTERRUPTED') {
              if (activeIdRef.current !== productId) {
                const pName = productsRef.current.find((p) => p.id === productId)?.name || productId;
                addNotification(`${pName} research ${res.job.status.toLowerCase()}.`, 'error');
              }
            }
          } else if (res?.status === 'TRANSIENT_ERROR') {
            const transientCount = (prevJob._transientCount || 0) + 1;
            setResearchJobs((prev) => ({
              ...prev,
              [productId]: transientCount >= 12
                ? { ...prevJob, status: 'DISCONNECTED', error: res.error || 'Lost connectivity polling research job.' }
                : { ...prevJob, _transientCount: transientCount },
            }));
          } else if (res?.status === 'NOT_FOUND') {
            setResearchJobs((prev) => ({
              ...prev,
              [productId]: { ...prevJob, status: 'FAILED', error_code: 'JOB_NOT_FOUND', error: 'Research job missing on backend.' },
            }));
          }
        } catch (err) {
          console.debug('Polling error for research job:', productId, err);
        }
      }

      // 2. Poll active reconstruction jobs strictly by exact submitted job_id (or productId when job_id missing)
      const activeReconstructEntries = Object.entries(reconstructionJobsRef.current).filter(
        ([pid, job]) =>
          !deletedProductIdsRef.current.has(pid) &&
          job &&
          job.job_id !== 'pending' &&
          POLLING_ACTIVE_STATUSES.has(String(job.status || '').toUpperCase())
      );

      for (const [productId, prevJob] of activeReconstructEntries) {
        if (cancelled) return;
        const opEpoch = productEpochRef.current.get(productId) || 0;
        const lookupKey = prevJob.job_id || productId;
        try {
          const res = await getReconstructionStatus(lookupKey);
          if (cancelled || isStaleProductOperation(productId, opEpoch)) continue;

          if (res && res.success && (res.job || res.status === 'COMPLETED')) {
            const jobData = res.job || {
              job_id: prevJob.job_id,
              status: res.status,
              progress: 1.0,
              current_phase: 'Complete',
              result: res.result || res,
            };
            setReconstructionJobs((prev) => ({ ...prev, [productId]: jobData }));

            if (res.status === 'COMPLETED') {
              await applyReconstructionCompletion(
                productId,
                res,
                prevJob?.reference_image || productsRef.current.find((p) => p.id === productId)?.selected_reference?.url || '',
                opEpoch
              );
              const pName = productsRef.current.find((p) => p.id === productId)?.name || productId;
              addNotification(`${pName} 3D reconstruction complete! Pixal3D model is ready.`, 'success');
            } else if (res.status === 'FAILED' || res.status === 'INTERRUPTED') {
              const pName = productsRef.current.find((p) => p.id === productId)?.name || productId;
              addNotification(`${pName} 3D generation ${res.status.toLowerCase()}.`, 'error');
            }
          } else if (res && res.status === 'TRANSIENT_ERROR') {
            const transientCount = (prevJob._transientCount || 0) + 1;
            if (transientCount >= 16) {
              setReconstructionJobs((prev) => ({
                ...prev,
                [productId]: {
                  ...prevJob,
                  status: 'DISCONNECTED',
                  error: res.error || 'Lost connectivity while polling backend. Check backend health to reconnect.',
                },
              }));
            } else {
              const basePhase = String(prevJob.current_phase || 'Executing on GPU').replace(/ \(backend busy.*\)$/, '');
              setReconstructionJobs((prev) => ({
                ...prev,
                [productId]: {
                  ...prevJob,
                  current_phase: `${basePhase} (backend busy, retry ${transientCount})`,
                  _transientCount: transientCount,
                },
              }));
            }
          } else if (!res || res.status === 'NOT_FOUND' || res.status === 'ERROR') {
            const failCount = (prevJob._failCount || 0) + 1;
            if (failCount >= 5) {
              setReconstructionJobs((prev) => ({
                ...prev,
                [productId]: {
                  ...prevJob,
                  status: 'FAILED',
                  error_code: res?.error_code || 'JOB_NOT_FOUND',
                  error: res?.error || 'Reconstruction session ended or job missing on backend.',
                },
              }));
            } else {
              setReconstructionJobs((prev) => ({
                ...prev,
                [productId]: { ...prevJob, _failCount: failCount },
              }));
            }
          }
        } catch (err) {
          console.debug('Polling error for reconstruction job:', productId, err);
        }
      }

      if (!cancelled) {
        timerId = setTimeout(runPollCycle, 1500);
      }
    };

    timerId = setTimeout(runPollCycle, 1500);
    return () => {
      cancelled = true;
      if (timerId) clearTimeout(timerId);
    };
  }, [hasActiveJobs, addNotification, applyReconstructionCompletion, buildResearchUpdateFields, isStaleProductOperation, updateProductById]);

  const activeResearchJob = researchJobs[activeProductId] || null;
  const activeReconstructionJob = reconstructionJobs[activeProductId] || null;
  const isProcessing = POLLING_ACTIVE_STATUSES.has(String(activeResearchJob?.status || '').toUpperCase());

  const stageStates = useMemo(() => {
    return computeStageStates(activeProduct, activeResearchJob, activeReconstructionJob, isGeneratingViews);
  }, [activeProduct, activeResearchJob, activeReconstructionJob, isGeneratingViews]);

  const value = useMemo(() => ({
    products,
    activeProduct,
    activeProductId,
    currentStage,
    setCurrentStage,
    darkMode,
    setDarkMode,
    toggleDarkMode,
    isProcessing,
    searchQuery,
    setSearchQuery,
    selectProduct,
    createNewProduct,
    deleteProduct: deleteProductById,
    deleteProductById,
    updateActiveProduct,
    updateProductById,
    researchJobs,
    activeResearchJob,
    startResearch,
    cancelResearch,
    retryResearch,
    startScrapePipeline: startResearch,
    reconstructionJobs,
    activeReconstructionJob,
    startReconstruction,
    cancelReconstruction: cancelReconstructionAction,
    directReconstructWithoutScraping,
    workflowMode,
    setWorkflowMode,
    switchResearchWorkflowMode,
    applyUserSelectionUpdate,
    resetSelectionToAi,
    uploadReferenceForProduct,
    isCandidateTechnicallyUsable,
    isGeneratingViews,
    viewGenStatus,
    checkGenerationStatus,
    synthesizeProductViews,
    notifications,
    addNotification,
    dismissNotification,
    automatedRunState,
    runAutomatedFourWorkflows,
    runSingleAutomatedWorkflow,
    stageStates,
    initIsolatedTestProduct,
    purgeIsolatedTestProduct,
  }), [
    products,
    activeProduct,
    activeProductId,
    currentStage,
    darkMode,
    toggleDarkMode,
    isProcessing,
    searchQuery,
    selectProduct,
    createNewProduct,
    deleteProductById,
    updateActiveProduct,
    updateProductById,
    researchJobs,
    activeResearchJob,
    startResearch,
    cancelResearch,
    retryResearch,
    reconstructionJobs,
    activeReconstructionJob,
    startReconstruction,
    cancelReconstructionAction,
    directReconstructWithoutScraping,
    workflowMode,
    switchResearchWorkflowMode,
    applyUserSelectionUpdate,
    resetSelectionToAi,
    uploadReferenceForProduct,
    isGeneratingViews,
    viewGenStatus,
    checkGenerationStatus,
    synthesizeProductViews,
    notifications,
    addNotification,
    dismissNotification,
    automatedRunState,
    runAutomatedFourWorkflows,
    runSingleAutomatedWorkflow,
    stageStates,
    initIsolatedTestProduct,
    purgeIsolatedTestProduct,
  ]);

  return (
    <ProductContext.Provider value={value}>
      {children}
    </ProductContext.Provider>
  );
};
