# Yatzar Manage AI — Product Asset Factory (2D-to-3D Pipeline)

Yatzar is a local-first 2D-to-3D product reconstruction system built with **React 19 + Vite + Three.js** on the frontend and **Flask + SQLite + PyTorch CUDA** on the backend. It discovers, validates, prepares, synthesizes, and reconstructs product photography into textured PBR `.glb` assets across four workflows.

---

## Core Workflows

| Workflow | Mode | Description |
|---|---|---|
| **WF1: Image → Image (Direct)** | `img2img_direct` | Generates 6 orbital viewpoints (`30°–330°`) from a single uploaded image using `sudo-ai/zero123plus-v1.1` (`seed=42`, `balanced_baseline_v1`). |
| **WF2: Image → Image (Researched)** | `img2img_scraped` | Runs Playwright web research, Q1 eligibility checks, and DINOv2 curation, selects an eligible anchor, and synthesizes 6 Zero123++ novel views. |
| **WF3: Image → 3D (Direct)** | `img23d_direct` | Runs `TencentARC/Pixal3D` single-view 3D reconstruction (`baseline_1536`) directly from a prepared RGBA reference into a PBR `.glb` mesh. |
| **WF4: Image → 3D (Multi-View)** | `img23d_scraped` | Validates at least 2 distinct compatible real viewpoints (`validate_multiview_set` + canonical slot assignment) and executes `Pixal3DMVSequentialWorker` across 4 decoupled stages. |

---

## Repository Structure

```text
Yatzar-Manage-AI/
├── backend/
│   ├── app.py                   # Flask REST API, static asset serving, CORS & Pydantic schema validation
│   ├── requirements.txt         # Pinned Python runtime dependencies
│   ├── requirements-lock.txt    # Exact frozen environment lockfile
│   ├── services/                # Modular pipeline, job queue, GPU locking, Q1/Q2 gates, Pixal3D/Zero123++
│   └── tests/                   # Backend lifecycle, research correctness & baseline tests
├── frontend/
│   ├── src/
│   │   ├── App.jsx              # 7-stage pipeline router
│   │   ├── context/             # ProductContext.jsx & productContextCore.js (epoch-isolated state)
│   │   ├── services/            # api.js, multiViewRenderer.js, reportGenerator.js
│   │   ├── utils/               # urlUtils.js, productState.js, automatedRunner.js, workflowPayloads.js, selectionState.js, threeDispose.js
│   │   └── components/          # Layout, Stage 0–6 views, and ThreeCADViewer.jsx
│   └── tests/                   # Node native integration tests (cr3_integration.test.mjs)
├── standalone_pixal3d/          # Vendored TencentARC Pixal3D + Windows CUDA wheels
├── scripts/                     # CR2 benchmark contract & MV weight download utilities
├── docs/                        # ENVIRONMENT_SETUP.md & ARCHITECTURE.md
└── tests/                       # Active CR1–CR3, Q1/Q2, Phase 1/2 & unit test suites
```

---

## Quick Start (Windows 11 / RTX 4060 Laptop GPU)

For full environment installation (Python 3.13, PyTorch `2.10.0+cu126`, local CUDA wheels, Playwright Chromium, and pinned HuggingFace model revisions), see [docs/ENVIRONMENT_SETUP.md](docs/ENVIRONMENT_SETUP.md). For full pipeline architecture details, see [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md).

### Start Servers

```powershell
# 1. Start Flask Backend (http://127.0.0.1:5000, Debug mode off)
$env:PYTHONPATH='.;./backend'; .\backend\venv\Scripts\python.exe backend\app.py

# 2. Start Vite Frontend (http://127.0.0.1:3000/)
npm --prefix frontend run dev
```

### Verification Commands

```powershell
# Frontend tests, lint & production build
npm --prefix frontend test
npm --prefix frontend run lint
npm --prefix frontend run build

# Backend CR2 contract verification
$env:PYTHONPATH='.;./backend'; .\backend\venv\Scripts\python.exe scripts\benchmark_cr2_framework.py
```
