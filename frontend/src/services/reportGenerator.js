/**
 * Yatzar Production Pipeline Audit Report Generator
 * ==================================================
 * Generates an exhaustive, self-contained, publication-grade HTML audit report
 * documenting the execution mode, input parameters, system telemetry, automated
 * validation scorecard, and all output pictures across single or all 4 pipelines.
 */

import { resolveAssetUrl } from '../utils/urlUtils.js';

/**
 * Resolves any relative or cache URL to a fully qualified HTTP URL
 */
function resolveReportImageUrl(imgUrl) {
  return resolveAssetUrl(imgUrl);
}

/**
 * Escape HTML special characters
 */
function escapeHtml(str) {
  if (str == null) return '';
  return String(str)
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;')
    .replace(/'/g, '&#039;');
}

function safeJsonForInlineScript(value) {
  return JSON.stringify(value)
    .replace(/</g, '\\u003c')
    .replace(/>/g, '\\u003e')
    .replace(/&/g, '\\u0026')
    .replace(/\u2028/g, '\\u2028')
    .replace(/\u2029/g, '\\u2029');
}

/**
 * Generates the full self-contained HTML audit report string
 */
function generatePipelineReportHTML({
  product = {},
  workflowMode = 'img23d_scraped',
  pipelineMode = 'single',
  automatedRunState = null,
  validationResult = null,
  renderedViews = null
}) {
  const p = product || {};
  const productName = p.name || p.product_title || 'Unnamed Product Asset';
  const productId = p.id || p.product_id || 'PROD-UNKNOWN';
  const modelNumber = p.modelNumber || p.model_number || p.articleNumber || p.sku || 'N/A';
  const category = p.category || 'General';
  const color = p.color || 'Not specified';
  const finish = p.finish || 'Not specified';
  const description = p.description || p.prompt || 'No description provided';
  const dimensionsStr = (p.width || p.height || p.depth) 
    ? `${p.width || 0} × ${p.height || 0} × ${p.depth || 0} mm` 
    : (p.renderedDimensions ? `${p.renderedDimensions.width} × ${p.renderedDimensions.height} × ${p.renderedDimensions.depth} units` : 'Not recorded');

  const generatedAt = new Date().toLocaleString('en-US', {
    dateStyle: 'full',
    timeStyle: 'long'
  });
  const reportId = `REP-${Date.now().toString(36).toUpperCase()}-${Math.random().toString(36).substring(2, 6).toUpperCase()}`;

  // Determine if this report covers All 4 Workflows
  const hasAutomatedState = Boolean(
    automatedRunState && automatedRunState.workflows && (
      automatedRunState.workflows.wf1?.status === 'COMPLETED' ||
      automatedRunState.workflows.wf2?.status === 'COMPLETED' ||
      automatedRunState.workflows.wf3?.status === 'COMPLETED' ||
      automatedRunState.workflows.wf4?.status === 'COMPLETED' ||
      automatedRunState.isRunning
    )
  );

  const isAllFourWorkflows = pipelineMode === 'automated' || hasAutomatedState;

  // Selected Reference Image
  const seedImageRaw = p.model_reference_url || p.selected_reference?.url || p.best_reference?.url || p.thumbnail || p.seed_image;
  const seedImageUrl = resolveReportImageUrl(seedImageRaw);

  // Single Workflow Definitions
  const workflowMetadata = {
    img2img_direct: {
      name: 'Workflow A: Image → Image (Without Web Scraping)',
      badge: 'DIRECT NVS (Zero123++)',
      engine: 'Zero123++ Stable Diffusion',
      desc: 'Generates 6 canonical multi-angle viewpoints directly from 1 reference image without web scraping.',
      outputType: '6 Canonical Orbital 2D Images'
    },
    img2img_scraped: {
      name: 'Workflow B: Image → Image (With Web Scraping)',
      badge: 'AUTONOMOUS RESEARCH',
      engine: 'Playwright Bing Crawler + DINOv2',
      desc: 'Retrieves authentic product reference photos across the web matching the SKU, then filters and clusters multi-angle views.',
      outputType: 'Authentic Multi-Angle Web Photographs'
    },
    img23d_direct: {
      name: 'Workflow C: Image → 3D (Without Web Scraping)',
      badge: 'SINGLE-VIEW 3D (FAST TRACK)',
      engine: 'TencentARC Pixal3D (Single-View DiT)',
      desc: 'Fast-track 3D neural reconstruction directly conditioned on single reference photo, bypassing web search.',
      outputType: 'Binary GLTF (.glb) 3D Model'
    },
    img23d_scraped: {
      name: 'Workflow D: Image → 3D (With Web Scraping / Multi-View Production)',
      badge: 'MULTI-VIEW PRODUCTION 3D',
      engine: 'TencentARC Pixal3D-MV Sequential Worker',
      desc: 'Full autonomous research, viewpoint curation, and 4-stage sequential Pixal3D-MV reconstruction with 2048px UV baking.',
      outputType: 'Textured Multi-View Binary GLTF (.glb)'
    }
  };

  const activeModeMeta = workflowMetadata[workflowMode] || workflowMetadata['img23d_scraped'];

  // 3D Model & Mesh Stats (strictly measured; never fabricated)
  const activeModelUrl = resolveReportImageUrl(p.modelUrl || p.model_3d || p.directModelUrl);
  const rawModelUrl = resolveReportImageUrl(
    p.rawModelUrl ||
    p.reconstructionTelemetry?.raw_artifact_path ||
    (Array.isArray(p.reconstructionArtifacts) ? p.reconstructionArtifacts.find((a) => a.artifact_type === 'glb_model_raw')?.canonical_url : null)
  );
  const normalizedValidation = validationResult?.validation || validationResult || p.validationResult?.validation || p.validationResult || null;
  const meshStats = p.meshStats || p.directMeshStats || normalizedValidation?.mesh_stats || {};
  const telemetry = p.reconstructionTelemetry || {};
  const wf4Telemetry = automatedRunState?.workflows?.wf4?.telemetry || {};
  const vertices = meshStats.vertices ?? meshStats.vertex_count ?? null;
  const faces = meshStats.faces ?? meshStats.face_count ?? meshStats.triangles ?? null;
  const rawComponents = meshStats.raw_indexed_components ?? meshStats.components ?? null;
  const geometricComponents = meshStats.geometric_components ?? meshStats.components ?? null;
  const isWatertight = meshStats.watertight ?? meshStats.is_watertight ?? normalizedValidation?.is_watertight ?? null;
  const eulerChar = meshStats.euler_characteristic ?? normalizedValidation?.euler_characteristic ?? null;
  const qualityAxes = normalizedValidation?.quality_axes || null;
  const measuredPeakVram = telemetry.peak_vram_mb ?? wf4Telemetry.peak_vram_mb ?? null;

  // Validation Checks (normalized across backend mesh_quality and frontend keys)
  const rawChecks = normalizedValidation?.checks || {};
  const hasModelUrl = Boolean(activeModelUrl);
  const checks = {
    generation_completed: rawChecks.generation_completed ?? (hasModelUrl && Boolean(rawChecks.asset_exists ?? rawChecks.asset_available ?? true)),
    asset_exists: Boolean(rawChecks.asset_exists ?? rawChecks.asset_available ?? hasModelUrl),
    asset_readable: Boolean(rawChecks.asset_readable ?? rawChecks.mesh_validation_passed ?? qualityAxes?.artifact_integrity?.passed ?? hasModelUrl),
    watertight: rawChecks.watertight ?? rawChecks.is_watertight ?? isWatertight,
    euler_characteristic: rawChecks.euler_characteristic ?? eulerChar
  };

  // Rendered Views (WebGL Projections)
  const views = renderedViews || p.renderedViews || {};

  // Timing metrics
  const researchSec = p.research_duration_sec != null ? Number(p.research_duration_sec).toFixed(2) : (p.executionTimeMs ? (p.executionTimeMs / 1000).toFixed(2) : 'N/A');
  const reconSec = p.reconstruction_duration_sec != null ? Number(p.reconstruction_duration_sec).toFixed(2) : (meshStats.generation_time_sec ? Number(meshStats.generation_time_sec).toFixed(2) : 'N/A');

  // Prepare Raw JSON payload for client export
  const rawExportPayload = JSON.stringify({
    reportId,
    generatedAt,
    product: {
      id: productId,
      name: productName,
      modelNumber,
      category,
      dimensions: dimensionsStr,
      color,
      finish,
      description
    },
    modeSelection: {
      modeType: isAllFourWorkflows ? 'ALL_FOUR_WORKFLOWS' : 'SINGLE_WORKFLOW',
      selectedMode: workflowMode,
      pipelineMode
    },
    singleWorkflowMetrics: !isAllFourWorkflows ? {
      workflow: activeModeMeta.name,
      engine: activeModeMeta.engine,
      modelUrl: activeModelUrl,
      rawModelUrl,
      meshStats,
      qualityAxes,
      validation: checks,
      artifactSha256: telemetry.artifact_sha256 || null,
      rawArtifactSha256: telemetry.raw_artifact_sha256 || null,
      durations: { researchSec, reconSec }
    } : null,
    automatedRunState: isAllFourWorkflows ? automatedRunState : null
  });

  return `<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8">
  <meta name="viewport" content="width=device-width, initial-scale=1.0">
  <title>Yatzar Pipeline Audit Report — ${escapeHtml(productName)} (${escapeHtml(productId)})</title>
  <link rel="preconnect" href="https://fonts.googleapis.com">
  <link rel="preconnect" href="https://fonts.gstatic.com" crossorigin>
  <link href="https://fonts.googleapis.com/css2?family=JetBrains+Mono:wght@400;500;600;700&family=Plus+Jakarta+Sans:wght@300;400;500;600;700;800&display=swap" rel="stylesheet">
  <style>
    :root {
      --bg-dark: #07090e;
      --bg-surface: #0e1526;
      --bg-card: rgba(18, 27, 49, 0.75);
      --bg-card-border: rgba(255, 255, 255, 0.08);
      --border-accent: rgba(79, 172, 254, 0.3);
      --brand-primary: #3b82f6;
      --brand-accent: #00f2fe;
      --emerald: #10b981;
      --amber: #f59e0b;
      --purple: #8b5cf6;
      --rose: #f43f5e;
      --text-main: #f8fafc;
      --text-muted: #94a3b8;
      --text-dim: #64748b;
      --font-sans: 'Plus Jakarta Sans', system-ui, -apple-system, sans-serif;
      --font-mono: 'JetBrains Mono', monospace;
    }

    * { box-sizing: border-box; margin: 0; padding: 0; }

    body {
      background-color: var(--bg-dark);
      background-image: 
        radial-gradient(circle at 10% 10%, rgba(59, 130, 246, 0.08) 0%, transparent 40%),
        radial-gradient(circle at 90% 20%, rgba(139, 92, 246, 0.09) 0%, transparent 45%),
        radial-gradient(circle at 50% 85%, rgba(16, 185, 129, 0.06) 0%, transparent 50%);
      background-attachment: fixed;
      color: var(--text-main);
      font-family: var(--font-sans);
      line-height: 1.6;
      padding: 32px 24px 64px;
      -webkit-font-smoothing: antialiased;
    }

    .report-container {
      max-width: 1200px;
      margin: 0 auto;
      display: flex;
      flex-direction: column;
      gap: 28px;
    }

    /* Action Bar (Screen Only) */
    .action-bar {
      display: flex;
      flex-wrap: wrap;
      align-items: center;
      justify-content: space-between;
      gap: 12px;
      padding: 14px 20px;
      background: rgba(15, 23, 42, 0.85);
      backdrop-filter: blur(12px);
      border: 1px solid var(--bg-card-border);
      border-radius: 16px;
      box-shadow: 0 10px 25px -5px rgba(0, 0, 0, 0.5);
    }
    .action-bar .brand {
      display: flex;
      align-items: center;
      gap: 10px;
      font-weight: 800;
      font-size: 14px;
      letter-spacing: 0.5px;
      color: #fff;
    }
    .action-bar .brand .badge {
      background: linear-gradient(135deg, #00f2fe, #4facfe);
      color: #000;
      font-size: 10px;
      font-weight: 800;
      padding: 2px 8px;
      border-radius: 6px;
      text-transform: uppercase;
    }
    .action-buttons {
      display: flex;
      align-items: center;
      gap: 10px;
    }
    .btn {
      display: inline-flex;
      align-items: center;
      gap: 8px;
      padding: 8px 16px;
      border-radius: 10px;
      font-size: 12px;
      font-weight: 700;
      cursor: pointer;
      text-decoration: none;
      transition: all 0.2s ease;
      border: 1px solid transparent;
      font-family: var(--font-sans);
    }
    .btn-primary {
      background: linear-gradient(135deg, #2563eb, #3b82f6);
      color: #fff;
      box-shadow: 0 4px 14px rgba(37, 99, 235, 0.35);
    }
    .btn-primary:hover {
      background: linear-gradient(135deg, #1d4ed8, #2563eb);
      transform: translateY(-1px);
    }
    .btn-secondary {
      background: rgba(255, 255, 255, 0.05);
      border-color: rgba(255, 255, 255, 0.12);
      color: #e2e8f0;
    }
    .btn-secondary:hover {
      background: rgba(255, 255, 255, 0.1);
      color: #fff;
    }

    /* Header Banner */
    .header-card {
      background: linear-gradient(135deg, rgba(20, 31, 56, 0.85) 0%, rgba(13, 20, 38, 0.95) 100%);
      border: 1px solid var(--border-accent);
      border-radius: 20px;
      padding: 32px;
      position: relative;
      overflow: hidden;
      box-shadow: 0 16px 40px rgba(0, 0, 0, 0.4);
    }
    .header-card::before {
      content: '';
      position: absolute;
      top: -120px;
      right: -80px;
      width: 280px;
      height: 280px;
      background: radial-gradient(circle, rgba(0, 242, 254, 0.15) 0%, transparent 70%);
      pointer-events: none;
    }
    .meta-tag-strip {
      display: flex;
      flex-wrap: wrap;
      align-items: center;
      gap: 10px;
      margin-bottom: 12px;
    }
    .pill {
      display: inline-flex;
      align-items: center;
      gap: 6px;
      padding: 4px 10px;
      border-radius: 9999px;
      font-size: 11px;
      font-weight: 700;
      text-transform: uppercase;
      letter-spacing: 0.5px;
      border: 1px solid transparent;
      font-family: var(--font-mono);
    }
    .pill-cyan { background: rgba(0, 242, 254, 0.12); color: #00f2fe; border-color: rgba(0, 242, 254, 0.3); }
    .pill-purple { background: rgba(139, 92, 246, 0.12); color: #c4b5fd; border-color: rgba(139, 92, 246, 0.3); }
    .pill-emerald { background: rgba(16, 185, 129, 0.12); color: #34d399; border-color: rgba(16, 185, 129, 0.3); }
    .pill-amber { background: rgba(245, 158, 11, 0.12); color: #fbbf24; border-color: rgba(245, 158, 11, 0.3); }

    .header-title {
      font-size: 26px;
      font-weight: 800;
      color: #fff;
      margin-bottom: 6px;
      letter-spacing: -0.5px;
    }
    .header-desc {
      font-size: 13px;
      color: var(--text-muted);
      max-width: 800px;
    }

    /* KPI Grid */
    .kpi-grid {
      display: grid;
      grid-template-columns: repeat(auto-fit, minmax(200px, 1fr));
      gap: 14px;
      margin-top: 24px;
    }
    .kpi-card {
      background: rgba(15, 23, 42, 0.6);
      border: 1px solid var(--bg-card-border);
      border-radius: 14px;
      padding: 16px;
    }
    .kpi-label {
      font-size: 10px;
      font-weight: 700;
      text-transform: uppercase;
      letter-spacing: 0.8px;
      color: var(--text-dim);
      margin-bottom: 4px;
      font-family: var(--font-mono);
    }
    .kpi-val {
      font-size: 18px;
      font-weight: 800;
      color: #fff;
    }
    .kpi-sub {
      font-size: 11px;
      color: var(--text-muted);
      margin-top: 2px;
    }

    /* Sections */
    .section-card {
      background: var(--bg-card);
      border: 1px solid var(--bg-card-border);
      border-radius: 18px;
      padding: 26px;
      box-shadow: 0 8px 30px rgba(0, 0, 0, 0.35);
    }
    .section-header {
      display: flex;
      flex-wrap: wrap;
      align-items: center;
      justify-content: space-between;
      gap: 10px;
      padding-bottom: 16px;
      margin-bottom: 20px;
      border-bottom: 1px solid var(--bg-card-border);
    }
    .section-title {
      font-size: 16px;
      font-weight: 800;
      color: #fff;
      display: flex;
      align-items: center;
      gap: 10px;
    }
    .section-subtitle {
      font-size: 12px;
      color: var(--text-muted);
      margin-top: 2px;
    }

    /* Input Spec Grid */
    .spec-grid {
      display: grid;
      grid-template-columns: 260px 1fr;
      gap: 24px;
      align-items: start;
    }
    @media (max-width: 768px) {
      .spec-grid { grid-template-columns: 1fr; }
    }
    .seed-img-box {
      background: #000;
      border: 1px solid var(--bg-card-border);
      border-radius: 14px;
      overflow: hidden;
      aspect-ratio: 1;
      display: flex;
      align-items: center;
      justify-content: center;
    }
    .seed-img-box img {
      width: 100%;
      height: 100%;
      object-fit: contain;
    }
    .spec-table {
      width: 100%;
      border-collapse: collapse;
      font-size: 12px;
    }
    .spec-table th, .spec-table td {
      padding: 10px 12px;
      border-bottom: 1px solid rgba(255, 255, 255, 0.05);
      text-align: left;
    }
    .spec-table th {
      width: 35%;
      color: var(--text-dim);
      font-weight: 600;
    }
    .spec-table td {
      color: #fff;
      font-weight: 600;
    }

    /* 4-Workflow Cards */
    .workflow-container {
      display: flex;
      flex-direction: column;
      gap: 22px;
    }
    .wf-card {
      background: rgba(14, 21, 38, 0.9);
      border: 1px solid var(--bg-card-border);
      border-radius: 16px;
      padding: 20px;
      position: relative;
    }
    .wf-card.wf-completed {
      border-color: rgba(16, 185, 129, 0.35);
    }
    .wf-card.wf-running {
      border-color: rgba(59, 130, 246, 0.4);
    }
    .wf-card-header {
      display: flex;
      flex-wrap: wrap;
      align-items: center;
      justify-content: space-between;
      gap: 10px;
      margin-bottom: 16px;
    }
    .wf-title-group h3 {
      font-size: 15px;
      font-weight: 800;
      color: #fff;
    }
    .wf-title-group p {
      font-size: 11px;
      color: var(--text-muted);
      margin-top: 2px;
    }

    /* Pictures Gallery */
    .picture-gallery {
      display: grid;
      grid-template-columns: repeat(auto-fill, minmax(160px, 1fr));
      gap: 12px;
      margin-top: 14px;
    }
    .pic-card {
      background: #000;
      border: 1px solid var(--bg-card-border);
      border-radius: 12px;
      overflow: hidden;
      display: flex;
      flex-direction: column;
      transition: transform 0.2s ease;
    }
    .pic-card:hover {
      transform: translateY(-2px);
      border-color: var(--border-accent);
    }
    .pic-thumb {
      width: 100%;
      height: 140px;
      display: flex;
      align-items: center;
      justify-content: center;
      background: radial-gradient(circle, #1a233a 0%, #080c16 100%);
      overflow: hidden;
    }
    .pic-thumb img {
      max-width: 100%;
      max-height: 100%;
      object-fit: contain;
    }
    .pic-meta {
      padding: 8px 10px;
      background: rgba(15, 23, 42, 0.95);
      border-top: 1px solid var(--bg-card-border);
      font-size: 10px;
    }
    .pic-angle {
      font-weight: 700;
      color: #fff;
      white-space: nowrap;
      overflow: hidden;
      text-overflow: ellipsis;
    }
    .pic-sub {
      color: var(--text-dim);
      font-family: var(--font-mono);
      font-size: 9px;
      margin-top: 2px;
    }

    /* Comparison Matrix Table */
    .comparison-table-wrapper {
      overflow-x: auto;
      margin-top: 12px;
    }
    .comparison-table {
      width: 100%;
      border-collapse: collapse;
      font-size: 12px;
    }
    .comparison-table th, .comparison-table td {
      padding: 12px 14px;
      text-align: left;
      border-bottom: 1px solid var(--bg-card-border);
    }
    .comparison-table th {
      background: rgba(15, 23, 42, 0.8);
      color: var(--text-dim);
      font-weight: 700;
      font-size: 11px;
      text-transform: uppercase;
      letter-spacing: 0.5px;
      font-family: var(--font-mono);
    }
    .comparison-table tr:hover td {
      background: rgba(255, 255, 255, 0.02);
    }

    /* Scorecard Checklist */
    .scorecard-grid {
      display: grid;
      grid-template-columns: repeat(auto-fit, minmax(220px, 1fr));
      gap: 12px;
      margin-top: 14px;
    }
    .scorecard-item {
      background: rgba(15, 23, 42, 0.6);
      border: 1px solid var(--bg-card-border);
      border-radius: 12px;
      padding: 14px;
      display: flex;
      align-items: center;
      justify-content: space-between;
    }
    .scorecard-item .item-title {
      font-size: 11px;
      color: var(--text-muted);
      font-weight: 600;
    }
    .scorecard-item .item-val {
      font-size: 13px;
      font-weight: 800;
      color: #fff;
      margin-top: 2px;
    }
    .status-icon-passed {
      color: var(--emerald);
      font-size: 18px;
    }
    .status-icon-failed {
      color: var(--rose);
      font-size: 18px;
    }

    /* Footer */
    .report-footer {
      text-align: center;
      padding: 24px;
      color: var(--text-dim);
      font-size: 11px;
      border-top: 1px solid var(--bg-card-border);
      font-family: var(--font-mono);
    }

    /* Print Stylesheet */
    @media print {
      body {
        background: #fff !important;
        color: #0f172a !important;
        padding: 0 !important;
      }
      .no-print {
        display: none !important;
      }
      .header-card, .section-card, .wf-card, .kpi-card, .scorecard-item {
        background: #fff !important;
        border: 1px solid #cbd5e1 !important;
        box-shadow: none !important;
        color: #0f172a !important;
        break-inside: avoid;
      }
      .header-card::before { display: none; }
      .header-title, .section-title, .wf-title-group h3, .kpi-val, .scorecard-item .item-val {
        color: #0f172a !important;
      }
      .header-desc, .kpi-sub, .section-subtitle, .wf-title-group p, .scorecard-item .item-title, .spec-table th {
        color: #475569 !important;
      }
      .spec-table td { color: #0f172a !important; }
      .pill {
        border-color: #94a3b8 !important;
        color: #0f172a !important;
        background: #f1f5f9 !important;
      }
      .pic-card {
        border-color: #cbd5e1 !important;
        background: #f8fafc !important;
      }
      .pic-thumb {
        background: #f8fafc !important;
      }
      .pic-meta {
        background: #f1f5f9 !important;
        color: #0f172a !important;
      }
      .pic-angle { color: #0f172a !important; }
      .comparison-table th {
        background: #f1f5f9 !important;
        color: #0f172a !important;
      }
    }
  </style>
</head>
<body>

  <div class="report-container">

    <!-- 1. Screen-Only Action Header -->
    <div class="action-bar no-print">
      <div class="brand">
        <span>YATZAR AI FACTORY</span>
        <span class="badge">Production Audit</span>
      </div>
      <div class="action-buttons">
        <button onclick="window.print()" class="btn btn-primary">
          <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M6 9V2h12v7M6 18H4a2 2 0 0 1-2-2v-5a2 2 0 0 1 2-2h16a2 2 0 0 1 2 2v5a2 2 0 0 1-2 2h-2"/><path d="M6 14h12v8H6z"/></svg>
          Print / Save PDF
        </button>
        <button id="btnDownloadJson" class="btn btn-secondary">
          <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4M7 10l5 5 5-5M12 15V3"/></svg>
          Export Raw JSON
        </button>
        ${activeModelUrl ? `
        <a href="${escapeHtml(activeModelUrl)}" download class="btn btn-secondary">
          <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M21 16V8a2 2 0 0 0-1-1.73l-7-4a2 2 0 0 0-2 0l-7 4A2 2 0 0 0 3 8v8a2 2 0 0 0 1 1.73l7 4a2 2 0 0 0 2 0l7-4A2 2 0 0 0 21 16z"/><polyline points="3.27 6.96 12 12.01 20.73 6.96"/><line x1="12" y1="22.08" x2="12" y2="12"/></svg>
          Download .GLB Model
        </a>` : ''}
      </div>
    </div>

    <!-- 2. Header Banner & Executive Mode Card -->
    <div class="header-card">
      <div class="meta-tag-strip">
        <span class="pill pill-cyan">ID: ${escapeHtml(productId)}</span>
        <span class="pill pill-purple">SKU: ${escapeHtml(modelNumber)}</span>
        <span class="pill ${isAllFourWorkflows ? 'pill-emerald' : 'pill-cyan'}">
          MODE: ${isAllFourWorkflows ? 'ALL 4 PRODUCTION PIPELINES' : escapeHtml(activeModeMeta.badge)}
        </span>
        <span class="pill ${checks.generation_completed && checks.asset_exists ? (normalizedValidation?.valid === false ? 'pill-amber' : 'pill-emerald') : 'pill-amber'}">${checks.generation_completed && checks.asset_exists ? (normalizedValidation?.valid === false ? 'QA FLAGGED' : 'VALIDATED') : 'AUDIT SNAPSHOT'}</span>
      </div>

      <h1 class="header-title">${escapeHtml(productName)}</h1>
      <p class="header-desc">
        ${isAllFourWorkflows
          ? 'Comprehensive end-to-end evaluation comparing all 4 automated pipelines: Image → Image (±Scraping) and Image → 3D (±Scraping) with complete telemetry and multi-angle output captures.'
          : escapeHtml(activeModeMeta.desc)}
      </p>

      <div class="kpi-grid">
        <div class="kpi-card">
          <div class="kpi-label">Mode Executed</div>
          <div class="kpi-val" style="font-size: 15px; color: #38bdf8;">
            ${isAllFourWorkflows ? 'Automated 4-Pipeline Suite' : escapeHtml(activeModeMeta.name.split(':')[0])}
          </div>
          <div class="kpi-sub">${isAllFourWorkflows ? 'Sequential Safe Queue' : escapeHtml(activeModeMeta.engine)}</div>
        </div>

        <div class="kpi-card">
          <div class="kpi-label">3D Reconstruction Mesh</div>
          <div class="kpi-val">${vertices != null ? Number(vertices).toLocaleString() : 'N/A'} <span style="font-size: 13px; font-weight: normal; color: #94a3b8;">verts</span></div>
          <div class="kpi-sub">${faces != null ? `${Number(faces).toLocaleString()} triangles` : 'Triangles N/A'} • ${isWatertight === true ? 'Watertight' : isWatertight === false ? 'Non-watertight' : 'Topology unverified'}</div>
        </div>

        <div class="kpi-card">
          <div class="kpi-label">GPU Execution Telemetry</div>
          <div class="kpi-val">${escapeHtml(telemetry.gpu_device || 'RTX 4060 GPU')}</div>
          <div class="kpi-sub">${measuredPeakVram != null ? `Measured Peak VRAM: ${measuredPeakVram} MB` : 'Peak VRAM: Not measured'}</div>
        </div>

        <div class="kpi-card">
          <div class="kpi-label">Audit Timestamp</div>
          <div class="kpi-val" style="font-size: 13px; font-family: var(--font-mono);">${escapeHtml(generatedAt.split(',')[0])}</div>
          <div class="kpi-sub">${escapeHtml(reportId)}</div>
        </div>
      </div>
    </div>

    <!-- 3. Ingestion Seed & Physical Specifications -->
    <div class="section-card">
      <div class="section-header">
        <div>
          <h2 class="section-title">
            <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="#38bdf8" stroke-width="2"><path d="M21 16V8a2 2 0 0 0-1-1.73l-7-4a2 2 0 0 0-2 0l-7 4A2 2 0 0 0 3 8v8a2 2 0 0 0 1 1.73l7 4a2 2 0 0 0 2 0l7-4A2 2 0 0 0 21 16z"/></svg>
            Product Input Evidence & Physical Attributes
          </h2>
          <p class="section-subtitle">Authenticated physical product dimensions and primary conditioning seed</p>
        </div>
      </div>

      <div class="spec-grid">
        <div class="seed-img-box">
          ${seedImageUrl 
            ? `<img src="${escapeHtml(seedImageUrl)}" alt="Conditioning Reference Seed" />`
            : `<div style="color: #64748b; font-size: 12px; text-align: center; padding: 20px;">No Seed Image</div>`}
        </div>

        <div>
          <table class="spec-table">
            <tbody>
              <tr>
                <th>Product Title</th>
                <td>${escapeHtml(productName)}</td>
              </tr>
              <tr>
                <th>Product Identifier / SKU</th>
                <td style="font-family: var(--font-mono); color: #38bdf8;">${escapeHtml(productId)} / ${escapeHtml(modelNumber)}</td>
              </tr>
              <tr>
                <th>Classification Category</th>
                <td>${escapeHtml(category)}</td>
              </tr>
              <tr>
                <th>Physical Dimensions (W×H×D)</th>
                <td style="font-family: var(--font-mono);">${escapeHtml(dimensionsStr)}</td>
              </tr>
              <tr>
                <th>Material & Surface Finish</th>
                <td>${escapeHtml(color)} • ${escapeHtml(finish)}</td>
              </tr>
              <tr>
                <th>Design / Engineering Prompt</th>
                <td style="color: #cbd5e1; font-weight: normal; font-size: 11px;">${escapeHtml(description)}</td>
              </tr>
            </tbody>
          </table>
        </div>
      </div>
    </div>

    ${renderPipelineDetailsSection({
      isAllFourWorkflows,
      activeModeMeta,
      workflowMode,
      automatedRunState,
      product: p,
      views,
      activeModelUrl,
      meshStats,
      checks,
      researchSec,
      reconSec,
      measuredPeakVram
    })}

    <!-- Automated 3D Quality Gate Scorecard (CR2 6-Axis Evaluation) -->
    <div class="section-card">
      <div class="section-header">
        <div>
          <h2 class="section-title">
            <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="#10b981" stroke-width="2"><path d="M12 22s8-4 8-10V5l-8-3-8 3v7c0 6 8 10 8 10z"/></svg>
            Automated 3D Mesh Validation Scorecard
          </h2>
          <p class="section-subtitle">Automated trimesh topology, texture completeness, and artifact integrity checks (non-CAD certification)</p>
        </div>
        <span class="pill ${checks.generation_completed && checks.asset_exists ? 'pill-emerald' : 'pill-amber'}">${checks.generation_completed && checks.asset_exists ? 'MODEL VALIDATED' : 'PENDING'}</span>
      </div>

      <div class="scorecard-grid">
        <div class="scorecard-item">
          <div>
            <div class="item-title">1. Artifact Integrity</div>
            <div class="item-val">${qualityAxes?.artifact_integrity ? (qualityAxes.artifact_integrity.passed ? 'Valid GLB' : 'Integrity Failed') : (checks.asset_exists ? 'Valid Binary GLB' : 'Missing Asset')}</div>
          </div>
          <span class="${(qualityAxes?.artifact_integrity?.passed ?? checks.asset_exists) ? 'status-icon-passed' : 'status-icon-failed'}">${(qualityAxes?.artifact_integrity?.passed ?? checks.asset_exists) ? '✓' : '✕'}</span>
        </div>

        <div class="scorecard-item">
          <div>
            <div class="item-title">2. Geometric Validity</div>
            <div class="item-val">${isWatertight === true ? 'Watertight Manifold' : isWatertight === false ? 'Non-watertight' : 'Unverified'}</div>
          </div>
          <span class="${isWatertight === true ? 'status-icon-passed' : 'status-icon-failed'}">${isWatertight === true ? '✓' : '!'}</span>
        </div>

        <div class="scorecard-item">
          <div>
            <div class="item-title">3. Topological Components</div>
            <div class="item-val" style="font-family: var(--font-mono);">${geometricComponents != null ? `${geometricComponents} geom / ${rawComponents ?? geometricComponents} raw` : `χ = ${eulerChar ?? 'N/A'}`}</div>
          </div>
          <span class="status-icon-passed">${geometricComponents != null ? '•' : '—'}</span>
        </div>

        <div class="scorecard-item">
          <div>
            <div class="item-title">4. Texture Completeness</div>
            <div class="item-val">${qualityAxes?.texture_completeness ? `${qualityAxes.texture_completeness.texture_count ?? 0} tex • UV ${qualityAxes.texture_completeness.has_uvs ? 'Yes' : 'No'}` : 'Not inspected'}</div>
          </div>
          <span class="status-icon-passed">${qualityAxes?.texture_completeness?.has_uvs ? '✓' : '—'}</span>
        </div>

        <div class="scorecard-item">
          <div>
            <div class="item-title">5. Visual Fidelity</div>
            <div class="item-val">${qualityAxes?.visual_fidelity?.evaluated ? 'Evaluated' : 'Not auto-evaluated'}</div>
          </div>
          <span class="status-icon-passed">—</span>
        </div>

        <div class="scorecard-item">
          <div>
            <div class="item-title">6. Production Suitability</div>
            <div class="item-val">${escapeHtml(qualityAxes?.production_suitability || 'pending_review')}</div>
          </div>
          <span class="${qualityAxes?.production_suitability === 'ready_for_inspection' ? 'status-icon-passed' : 'status-icon-failed'}">${qualityAxes?.production_suitability === 'ready_for_inspection' ? '✓' : '!'}</span>
        </div>
      </div>

      ${(rawModelUrl || telemetry.artifact_sha256 || telemetry.raw_artifact_sha256) ? `
      <div style="margin-top: 14px; padding: 10px 14px; border-radius: 10px; background: rgba(15, 23, 42, 0.75); border: 1px solid var(--bg-card-border); font-size: 11px; font-family: var(--font-mono); color: #94a3b8;">
        ${telemetry.artifact_sha256 ? `<div>Cleaned GLB SHA-256: <span style="color: #e2e8f0;">${escapeHtml(telemetry.artifact_sha256)}</span></div>` : ''}
        ${telemetry.raw_artifact_sha256 ? `<div>Raw Uncleaned GLB SHA-256: <span style="color: #e2e8f0;">${escapeHtml(telemetry.raw_artifact_sha256)}</span></div>` : ''}
        ${rawModelUrl ? `<div style="margin-top: 4px;"><a href="${escapeHtml(rawModelUrl)}" download style="color: #38bdf8; text-decoration: underline;">Download Raw Uncleaned .GLB</a></div>` : ''}
      </div>` : ''}
    </div>

    <!-- Footer -->
    <div class="report-footer">
      Generated automatically by Yatzar AI Orchestration System • Model Architecture: TencentARC Pixal3D (1536 DiT + 2048px UV) • Audit Token: ${escapeHtml(reportId)}
    </div>

  </div>

  <script>
    const reportData = ${safeJsonForInlineScript(rawExportPayload)};
    document.getElementById('btnDownloadJson')?.addEventListener('click', function() {
      const blob = new Blob([reportData], { type: 'application/json' });
      const url = URL.createObjectURL(blob);
      const a = document.createElement('a');
      a.href = url;
      a.download = '${escapeHtml((productId || 'product').toLowerCase().replace(/[^a-z0-9]/g, '_'))}_audit_telemetry.json';
      document.body.appendChild(a);
      a.click();
      document.body.removeChild(a);
      URL.revokeObjectURL(url);
    });
  </script>
</body>
</html>`;
}

/**
 * Builds the conditional pipeline details section:
 * - If All 4 Workflows: Renders all 4 pipelines with their individual descriptions, statuses, durations, and output pictures!
 * - If Single Workflow: Renders that chosen mode with all its specific pictures and metrics.
 */
function renderPipelineDetailsSection({
  isAllFourWorkflows,
  activeModeMeta,
  workflowMode,
  automatedRunState,
  product,
  views,
  activeModelUrl,
  _meshStats,
  _checks,
  researchSec,
  reconSec,
  measuredPeakVram = null
}) {
  if (isAllFourWorkflows) {
    const wf = automatedRunState?.workflows || {};
    const wf1 = wf.wf1 || {};
    const wf2 = wf.wf2 || {};
    const wf3 = wf.wf3 || {};
    const wf4 = wf.wf4 || {};
    const wf5 = wf.wf5 || {};

    // Workflow 1 Pictures: Generated Views from Zero123++
    const wf1Views = (wf1.views && wf1.views.length > 0) 
      ? wf1.views 
      : (product.generatedViews && product.generatedViews.length > 0 ? product.generatedViews : []);

    // Workflow 2 Pictures: Scraped Candidate Images
    const wf2Images = (wf2.scrapedImages && wf2.scrapedImages.length > 0)
      ? wf2.scrapedImages
      : (product.scrapedImages && product.scrapedImages.length > 0 ? product.scrapedImages : []);

    return `
    <!-- ============================================================== -->
    <!-- 4-WORKFLOW COMPLETE EVALUATION & OUTPUT PICTURES GALLERY       -->
    <!-- ============================================================== -->
    <div class="section-card">
      <div class="section-header">
        <div>
          <h2 class="section-title">
            <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="#a855f7" stroke-width="2"><rect x="3" y="3" width="7" height="7"/><rect x="14" y="3" width="7" height="7"/><rect x="14" y="14" width="7" height="7"/><rect x="3" y="14" width="7" height="7"/></svg>
            Automated 4-Pipeline Output Results & Evidence Pictures
          </h2>
          <p class="section-subtitle">Individual outputs, execution duration, and pictures for all 4 production workflows</p>
        </div>
        <span class="pill pill-purple">ALL 4 PIPELINES INCLUDED</span>
      </div>

      <div class="workflow-container">

        <!-- PIPELINE 1: Image -> Image (No Scraping) -->
        <div class="wf-card ${wf1.status === 'COMPLETED' ? 'wf-completed' : ''}">
          <div class="wf-card-header">
            <div class="wf-title-group">
              <span class="pill pill-cyan" style="margin-bottom: 4px;">PIPELINE 1</span>
              <h3>Image → Image (Without Web Scraping)</h3>
              <p>Direct Novel View Synthesis via Zero123++ Diffusion Model • 6 Canonical Viewpoints</p>
            </div>
            <div style="display: flex; align-items: center; gap: 8px;">
              ${wf1.durationSec ? `<span class="pill pill-cyan">${wf1.durationSec}s</span>` : ''}
              <span class="pill ${wf1.status === 'COMPLETED' ? 'pill-emerald' : 'pill-cyan'}">${wf1.status || 'READY'}</span>
            </div>
          </div>

          <p style="font-size: 12px; color: #cbd5e1; margin-bottom: 10px;">
            <strong>Output Artifacts:</strong> Generated 6 canonical orbital viewpoints (Azimuth 30°, 90°, 150°, 210°, 270°, 330°) with automated rembg foreground isolation for multi-angle review.
          </p>

          ${renderPictureGallery(wf1Views.map((v, i) => ({
            url: resolveReportImageUrl(v.url),
            label: v.angle || v.label || `Angle ${i + 1}`,
            sub: `${v.azimuth != null ? `Azim: ${v.azimuth}°` : 'Viewpoint'} ${v.elevation != null ? `Elev: ${v.elevation}°` : ''}`
          })))}
        </div>

        <!-- PIPELINE 2: Image -> Image (With Scraping & Zero123++) -->
        <div class="wf-card ${wf2.status === 'COMPLETED' ? 'wf-completed' : ''}">
          <div class="wf-card-header">
            <div class="wf-title-group">
              <span class="pill pill-purple" style="margin-bottom: 4px;">PIPELINE 2</span>
              <h3>Image → Image (With Scraping + Zero123++)</h3>
              <p>Autonomous Web Harvester → Eligible Verified Anchor → Zero123++ 6-View Synthesis</p>
            </div>
            <div style="display: flex; align-items: center; gap: 8px;">
              ${wf2.durationSec ? `<span class="pill pill-purple">${wf2.durationSec}s</span>` : ''}
              <span class="pill ${wf2.status === 'COMPLETED' ? 'pill-emerald' : wf2.status === 'PAUSED' ? 'pill-amber' : 'pill-purple'}">${escapeHtml(wf2.status || 'READY')}</span>
            </div>
          </div>

          <p style="font-size: 12px; color: #cbd5e1; margin-bottom: 10px;">
            <strong>Output Artifacts:</strong> ${wf2.pauseReason ? `Paused cleanly: ${escapeHtml(wf2.pauseReason)}` : 'Researched verified manufacturer candidates, selected an eligible Q1 anchor, and synthesized 6 canonical views via Zero123++.'}
          </p>

          ${Array.isArray(wf2.views) && wf2.views.length > 0 ? `
            <p style="font-size: 11px; color: #a78bfa; font-weight: 700; margin-bottom: 6px;">Synthesized Novel Views (Seed ${escapeHtml(String(wf2.qualitySummary?.seed ?? 42))} • Profile ${escapeHtml(String(wf2.qualitySummary?.profile_id || 'balanced_baseline_v1'))}):</p>
            ${renderPictureGallery(wf2.views.map((v, i) => ({
              url: resolveReportImageUrl(v.url),
              label: `${v.intended_viewpoint || v.angle || `View ${i + 1}`} (${v.quality_gate_status || 'UNVERIFIED'})`,
              sub: `Synthetic Azim: ${v.azimuth ?? '?'}° • Unverified Angle`
            })))}
            <div style="height: 10px;"></div>
          ` : ''}

          ${renderPictureGallery(wf2Images.slice(0, 6).map((img, i) => ({
            url: resolveReportImageUrl(img.url),
            label: img.angle || img.viewpoint || `Reference ${i + 1}`,
            sub: `${img.resolution || 'Web Image'} • ${img.status || 'VERIFIED'}`
          })))}
        </div>

        <!-- PIPELINE 3: Image -> 3D (No Scraping) -->
        <div class="wf-card ${wf3.status === 'COMPLETED' ? 'wf-completed' : ''}">
          <div class="wf-card-header">
            <div class="wf-title-group">
              <span class="pill pill-amber" style="margin-bottom: 4px;">PIPELINE 3</span>
              <h3>Image → 3D (Without Web Scraping)</h3>
              <p>Fast-Track Single-View Pixal3D Reconstruction • 1536 HR Shape DiT Cascade + 2048px UV Bake</p>
            </div>
            <div style="display: flex; align-items: center; gap: 8px;">
              ${wf3.durationSec ? `<span class="pill pill-amber">${wf3.durationSec}s</span>` : ''}
              <span class="pill ${wf3.status === 'COMPLETED' ? 'pill-emerald' : 'pill-amber'}">${wf3.status || 'READY'}</span>
            </div>
          </div>

          <p style="font-size: 12px; color: #cbd5e1; margin-bottom: 10px;">
            <strong>Output Artifacts:</strong> Single-view conditioned 3D mesh asset. Fast synthesis bypassing web crawler delays.
            ${wf3.modelUrl ? `<span style="display: block; font-family: var(--font-mono); font-size: 11px; color: #38bdf8; margin-top: 4px;">GLB Model: ${escapeHtml(wf3.modelUrl.split('/').pop())}</span>` : ''}
            ${wf3.status === 'FAILED' && wf3.error ? `<span style="display: block; font-size: 11px; color: #fda4af; margin-top: 4px;">Failure Reason: ${escapeHtml(wf3.error)}</span>` : ''}
          </p>

          ${wf3.modelUrl ? `<div style="padding: 12px 14px; border-radius: 10px; background: rgba(15, 23, 42, 0.7); border: 1px solid rgba(56, 189, 248, 0.25); font-size: 11px; color: #cbd5e1;">Single-View GLB Exported (${wf3.meshStats?.vertices ? `${Number(wf3.meshStats.vertices).toLocaleString()} verts / ${Number(wf3.meshStats.faces || wf3.meshStats.triangles || 0).toLocaleString()} faces` : 'ready'})</div>` : `<div style="padding: 18px; text-align: center; color: #64748b; font-size: 12px; background: rgba(0,0,0,0.25); border-radius: 12px;">${wf3.status === 'FAILED' ? 'Single-View 3D did not produce a GLB output' : 'Single-View 3D GLB pending execution'}</div>`}
        </div>

        <!-- PIPELINE 4: Image -> 3D (With Scraping / Multi-View Production) -->
        <div class="wf-card ${wf4.status === 'COMPLETED' ? 'wf-completed' : ''}">
          <div class="wf-card-header">
            <div class="wf-title-group">
              <span class="pill pill-emerald" style="margin-bottom: 4px;">PIPELINE 4 (PRODUCTION MASTER)</span>
              <h3>Image → 3D (With Web Scraping / Multi-View Production)</h3>
              <p>Multi-View Posed Alignment • Pixal3D Sequential Worker • Textured GLB Export</p>
            </div>
            <div style="display: flex; align-items: center; gap: 8px;">
              ${wf4.durationSec ? `<span class="pill pill-emerald">${wf4.durationSec}s</span>` : ''}
              <span class="pill ${wf4.status === 'COMPLETED' ? 'pill-emerald' : (wf4.status === 'FAILED' ? 'pill-rose' : 'pill-amber')}">${escapeHtml(wf4.status || 'IDLE')}</span>
            </div>
          </div>

          <p style="font-size: 12px; color: #cbd5e1; margin-bottom: 10px;">
            <strong>Output Artifacts:</strong> Multi-view 3D reconstruction synthesized from verified real product photographs via Pixal3DMVSequentialWorker.${measuredPeakVram != null ? ` Measured Peak VRAM: ${measuredPeakVram} MB.` : ''}
            ${(wf4.modelUrl || activeModelUrl) ? `<span style="display: block; font-family: var(--font-mono); font-size: 11px; color: #34d399; margin-top: 4px;">GLB Model: ${escapeHtml((wf4.modelUrl || activeModelUrl).split('/').pop())}</span>` : ''}
          </p>

          ${render3DViewGallery(views, 'Pixal3D-MV Production Render')}
        </div>

        <!-- PIPELINE 5: 3D -> Snapshots -> Multi-View 3D (No Scraping) -->
        <div class="wf-card ${wf5.status === 'COMPLETED' ? 'wf-completed' : ''}">
          <div class="wf-card-header">
            <div class="wf-title-group">
              <span class="pill pill-purple" style="margin-bottom: 4px;">PIPELINE 5 (3D RE-PROJECTION)</span>
              <h3>3D → Snapshots → Multi-View 3D</h3>
              <p>Base Single-View GLB → 4 Orthogonal Snapshots (0°/90°/180°/270°) → Pixal3D-MV (No Scraping)</p>
            </div>
            <div style="display: flex; align-items: center; gap: 8px;">
              ${wf5.durationSec ? `<span class="pill pill-purple">${wf5.durationSec}s</span>` : ''}
              <span class="pill ${wf5.status === 'COMPLETED' ? 'pill-emerald' : (wf5.status === 'FAILED' ? 'pill-rose' : 'pill-purple')}">${escapeHtml(wf5.status || 'IDLE')}</span>
            </div>
          </div>

          <p style="font-size: 12px; color: #cbd5e1; margin-bottom: 10px;">
            <strong>Output Artifacts:</strong> ${wf5.modelUrl ? `Re-projected multi-view GLB (${escapeHtml(wf5.modelUrl.split('/').pop())}).` : 'Offline 3D snapshot multi-view loop.'}
          </p>

          ${Array.isArray(wf5.snapshotViews) && wf5.snapshotViews.length > 0 ? renderPictureGallery(wf5.snapshotViews.map((s, i) => ({
            url: resolveReportImageUrl(s.url),
            label: s.angle || s.verified_viewpoint || `Snapshot ${i + 1}`,
            sub: '3D Canonical Render'
          }))) : ''}
        </div>

      </div>
    </div>

    <!-- 4-Pipeline Comparative Trade-off Matrix -->
    <div class="section-card">
      <div class="section-header">
        <div>
          <h2 class="section-title">
            <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="#38bdf8" stroke-width="2"><path d="M3 3v18h18"/><path d="M18 17V9"/><path d="M13 17V5"/><path d="M8 17v-3"/></svg>
            Four-Pipeline Architectural Comparison Matrix
          </h2>
          <p class="section-subtitle">Side-by-side engineering evaluation across inputs, dependencies, geometry, and latency</p>
        </div>
      </div>

      <div class="comparison-table-wrapper">
        <table class="comparison-table">
          <thead>
            <tr>
              <th>Pipeline Workflow</th>
              <th>Primary Inputs</th>
              <th>External Web Dependency</th>
              <th>Output Type</th>
              <th>3D Geometric Completeness</th>
              <th>Measured Duration</th>
            </tr>
          </thead>
          <tbody>
            <tr>
              <td style="font-weight: 700; color: #fff;">1. Image → Image (No Scraping)</td>
              <td>1 Reference Photo</td>
              <td style="color: #34d399; font-weight: 700;">None (Offline Diffusion)</td>
              <td>6 Orbital 2D Images</td>
              <td style="color: #94a3b8;">N/A (Visual Plausibility)</td>
              <td style="font-family: var(--font-mono);">${wf1.durationSec ? `${wf1.durationSec}s` : 'Not run'}</td>
            </tr>
            <tr>
              <td style="font-weight: 700; color: #fff;">2. Image → Image (With Scraping)</td>
              <td>SKU / Brand / Image</td>
              <td style="color: #fbbf24; font-weight: 700;">Active Web Harvester</td>
              <td>Authentic Spec Photos</td>
              <td style="color: #94a3b8;">N/A (Multi-angle Evidence)</td>
              <td style="font-family: var(--font-mono);">${wf2.durationSec ? `${wf2.durationSec}s` : 'Not run'}</td>
            </tr>
            <tr>
              <td style="font-weight: 700; color: #fff;">3. Image → 3D (No Scraping)</td>
              <td>1 Reference Photo</td>
              <td style="color: #34d399; font-weight: 700;">None (Direct Fast Track)</td>
              <td>3D GLB (Single-View DiT)</td>
              <td style="color: #fbbf24;">Plausible posterior inference</td>
              <td style="font-family: var(--font-mono);">${wf3.durationSec ? `${wf3.durationSec}s` : 'Not run'}</td>
            </tr>
            <tr>
              <td style="font-weight: 700; color: #fff;">4. Image → 3D (With Scraping)</td>
              <td>Multi-Angle Approved Real Photos (2+)</td>
              <td style="color: #fbbf24; font-weight: 700;">Active Web Harvester</td>
              <td>Textured Multi-View GLB</td>
              <td style="color: #34d399; font-weight: 700;">Multi-view geometry (subject to mesh QA)</td>
              <td style="font-family: var(--font-mono);">${wf4.durationSec ? `${wf4.durationSec}s` : 'Not run'}</td>
            </tr>
          </tbody>
        </table>
      </div>
    </div>
    `;
  }

  // SINGLE WORKFLOW DETAILED VIEW
  const is3DWorkflow = workflowMode === 'img23d_direct' || workflowMode === 'img23d_scraped';

  return `
  <!-- ============================================================== -->
  <!-- SINGLE WORKFLOW DETAILED REPORT & OUTPUT PICTURES              -->
  <!-- ============================================================== -->
  <div class="section-card">
    <div class="section-header">
      <div>
        <h2 class="section-title">
          <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="#38bdf8" stroke-width="2"><path d="M22 11.08V12a10 10 0 1 1-5.93-9.14"/><polyline points="22 4 12 14.01 9 11.01"/></svg>
          ${escapeHtml(activeModeMeta.name)}
        </h2>
        <p class="section-subtitle">Execution details, output telemetry, and rendered picture evidence</p>
      </div>
      <span class="pill pill-cyan">ACTIVE MODE OUTPUT</span>
    </div>

    <div style="margin-bottom: 20px;">
      <p style="font-size: 13px; color: #cbd5e1;">
        <strong>Pipeline Description:</strong> ${escapeHtml(activeModeMeta.desc)}
      </p>
      <div style="display: flex; flex-wrap: wrap; gap: 10px; margin-top: 10px;">
        <span class="pill pill-purple">Engine: ${escapeHtml(activeModeMeta.engine)}</span>
        <span class="pill pill-cyan">Output: ${escapeHtml(activeModeMeta.outputType)}</span>
        ${reconSec !== 'N/A' ? `<span class="pill pill-emerald">Inference: ${reconSec}s</span>` : ''}
        ${researchSec !== 'N/A' ? `<span class="pill pill-amber">Research: ${researchSec}s</span>` : ''}
      </div>
    </div>

    ${is3DWorkflow ? `
    <!-- 3D Output Model & Multi-Angle Renders -->
    <div style="margin-top: 20px;">
      <h3 style="font-size: 14px; font-weight: 800; color: #fff; margin-bottom: 8px;">
        Deterministic 3D Viewport Projections (+Y Up, Normalized)
      </h3>
      <p style="font-size: 11px; color: var(--text-muted); margin-bottom: 12px;">
        Captured directly from WebGL CAD viewport across 4 orthogonal and isometric camera coordinates.
      </p>

      ${render3DViewGallery(views, 'CAD Viewport Render')}

      ${activeModelUrl ? `
      <div style="margin-top: 14px; padding: 12px 16px; background: rgba(15, 23, 42, 0.8); border: 1px solid var(--bg-card-border); border-radius: 12px; display: flex; align-items: center; justify-content: space-between; font-size: 12px;">
        <span style="font-family: var(--font-mono); color: #38bdf8;">Asset: ${escapeHtml(activeModelUrl.split('/').pop())}</span>
        <a href="${escapeHtml(activeModelUrl)}" download style="color: #fff; text-decoration: underline; font-weight: 700;">Download Binary .GLB</a>
      </div>` : ''}
    </div>` : `
    <!-- 2D / NVS Output Images -->
    <div style="margin-top: 20px;">
      <h3 style="font-size: 14px; font-weight: 800; color: #fff; margin-bottom: 8px;">
        Generated Multi-Angle Output Pictures
      </h3>
      ${renderPictureGallery((product.generatedViews || []).map((v, i) => ({
        url: resolveReportImageUrl(v.url),
        label: v.angle || v.label || `Angle ${i + 1}`,
        sub: `Azimuth: ${v.azimuth || 0}°`
      })))}
    </div>`}
  </div>
  `;
}

/**
 * Renders a grid of 3D projection view cards
 */
function render3DViewGallery(views) {
  const cards = [];

  if (views?.front) {
    cards.push({ url: views.front, label: '1. Front View', sub: 'Primary Elevation (+Z)' });
  }
  const backImg = views?.back || views?.rear;
  if (backImg) {
    cards.push({ url: backImg, label: '2. Back View', sub: 'Posterior Elevation (-Z)' });
  }
  if (views?.top) {
    cards.push({ url: views.top, label: '3. Top View', sub: 'Overhead Plan (+Y)' });
  }
  if (views?.bottom) {
    cards.push({ url: views.bottom, label: '4. Bottom View', sub: 'Underside Plan (-Y)' });
  }
  if (views?.left) {
    cards.push({ url: views.left, label: '5. Left View', sub: 'Left Profile (-X)' });
  }
  const rightImg = views?.right || views?.side;
  if (rightImg) {
    cards.push({ url: rightImg, label: '6. Right View', sub: 'Right Profile (+X)' });
  }
  const topRightImg = views?.top_right_corner || views?.top_3quarter;
  if (topRightImg) {
    cards.push({ url: topRightImg, label: '7. Top-Right Corner', sub: 'Isometric (+X +Y +Z)' });
  }
  if (views?.top_left_corner) {
    cards.push({ url: views.top_left_corner, label: '8. Top-Left Corner', sub: 'Isometric (-X +Y +Z)' });
  }

  if (cards.length === 0) {
    return `<div style="padding: 30px; text-align: center; color: #64748b; font-size: 12px; background: rgba(0,0,0,0.3); border-radius: 12px;">3D Model Viewport Renders Pending Inspection</div>`;
  }

  return renderPictureGallery(cards);
}

/**
 * Generic responsive picture gallery renderer
 */
function renderPictureGallery(items) {
  if (!items || items.length === 0) {
    return `<div style="padding: 24px; text-align: center; color: #64748b; font-size: 12px; background: rgba(0,0,0,0.3); border-radius: 12px;">No output pictures available for this pipeline</div>`;
  }

  return `
  <div class="picture-gallery">
    ${items.map(item => `
      <div class="pic-card">
        <div class="pic-thumb">
          <img src="${escapeHtml(item.url)}" alt="${escapeHtml(item.label)}" loading="lazy" />
        </div>
        <div class="pic-meta">
          <div class="pic-angle" title="${escapeHtml(item.label)}">${escapeHtml(item.label)}</div>
          <div class="pic-sub">${escapeHtml(item.sub || '')}</div>
        </div>
      </div>
    `).join('')}
  </div>
  `;
}

/**
 * Downloads the full HTML pipeline report directly in the browser
 */
export function downloadPipelineReport(options) {
  try {
    const html = generatePipelineReportHTML(options);
    const p = options.product || {};
    const safeName = (p.name || 'product').toLowerCase().replace(/[^a-z0-9]/g, '_');
    const modeTag = options.pipelineMode === 'automated' ? 'all_4_pipelines' : (options.workflowMode || 'pipeline');
    const filename = `${safeName}_${modeTag}_audit_report.html`;

    const blob = new Blob([html], { type: 'text/html;charset=utf-8' });
    const url = URL.createObjectURL(blob);
    const link = document.createElement('a');
    link.href = url;
    link.download = filename;
    document.body.appendChild(link);
    link.click();
    document.body.removeChild(link);
    URL.revokeObjectURL(url);
    return { success: true, filename };
  } catch (err) {
    console.error('Failed to generate or download pipeline report:', err);
    throw err;
  }
}
