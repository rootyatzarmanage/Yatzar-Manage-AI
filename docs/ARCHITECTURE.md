# Yatzar Pipeline Architecture

This document summarizes the current **CR1–CR3** production architecture of Yatzar's 2D-to-3D reconstruction pipeline.

---

## 1. End-to-End Pipeline Stages

1. **Input & Triage (`InputStage.jsx`, `triage_service.py`, `identifier_policy.py`):**
   - Captures product name, manufacturer model/article IDs, dimensions, prompt, and uploaded seed photo.
   - Separates internal database IDs (`PROD-*`) from verified manufacturer identifiers and estimates geometric coverage uncertainty to plan scrape depth.
2. **Reference Discovery (`ScrapeStage.jsx`, `scraper_service.py`, `query_planner.py`, `dinov2_service.py`, `composite_view_service.py`, `candidate_analyzer_service.py`, `reference_pool_service.py`):**
   - Plans 4-pass Bing/official-page queries via Playwright Chromium with SSRF/DNS protections (`network_security.py`).
   - Filters candidates deterministically (`candidate_prefilter.py`), splits multi-panel collages (`composite_view_service.py`), deduplicates with Meta DINOv2 (`dinov2_vits14`), classifies viewpoints (`vlm_viewpoint_service.py` with conservative heuristic fallback when offline), and scores identity/Q1 eligibility (`reconstruction_eligibility.py`).
3. **Image Approval & Preparation (`ImageApprovalStage.jsx`, `image_preparation_service.py`, `image_generation_service.py`):**
   - Displays Verified candidates alongside separate Uncertain and Rejected archives, AI recommendations, and manual override/crop (`ManualCropModal.jsx`).
   - Strips backgrounds with `rembg` (`u2net`) and performs mask-quality validation; optionally runs **Zero123++** (`sudo-ai/zero123plus-v1.1`, `seed=42`, `balanced_baseline_v1`) in an isolated subprocess with per-cell quality gating (`ACCEPTED` / `UNCERTAIN` / `REJECTED`).
4. **3D Reconstruction (`Generate3DStage.jsx`, `reconstruction_service.py`, `pixal3d_adapter.py`, `pixal3d_mv_worker.py`, `pixal3d_mv_step_runner.py`):**
   - **Single-View (`WF3`):** Executes `TencentARC/Pixal3D` (`baseline_1536`, optional `cascade_1024` / `detail_mesh_400k`) using MoGe-2 camera estimation, Shape DiT, SLat refinement, and 2048px PBR texture baking via `o_voxel` / `cumesh`.
   - **Multi-View (`WF4`):** Validates >= 2 compatible real canonical views via `validate_multiview_set` (no silent single-view downgrade) and runs 4 decoupled sequential CUDA stages (`DINOv3` conditioning -> SS -> LR Shape -> HR Shape -> PBR Texturing) in ~6.2 GB peak VRAM.
5. **3D Quality Inspection & Reference Sheet (`Approval3DStage.jsx`, `ThreeCADViewer.jsx`, `mesh_quality.py`, `ReferenceSheetStage.jsx`):**
   - Audits generated meshes on CPU (connected components, `raw_indexed_components` vs `geometric_components`, Euler characteristic, watertightness, and 6-axis `quality_axes` scorecard), preserves immutable `glb_model_raw` alongside conservative cleaned `glb_model` (`SHA-256` tracked in SQLite), and renders interactive WebGL previews with demand-driven RAF suspension.
6. **4-Workflow Comparison & Audit Reports (`ComparisonDashboardStage.jsx`, `reportGenerator.js`):**
   - Orchestrates WF1–WF4 sequentially under GPU exclusion (`gpu_resource_manager.py`, `GLOBAL_GPU_LOCK`), tracks per-product job lineage in SQLite (`database.py`), and exports self-contained HTML reports.

---

## 2. Reliability & Safety Controls (CR1–CR3)

- **Supervised Subprocess Isolation (`worker_runner.py`):** Zero123++, Pixal3D SV, and Pixal3D MV step execution run in supervised subprocesses bound to Windows Job Objects with lease quarantine protection.
- **Authoritative Memory Preflight (`memory_diagnostics.py`):** Checks physical RAM, Windows `GlobalMemoryStatusEx` virtual commit headroom, and NVML GPU VRAM before launching heavy AI allocations.
- **State Isolation & Job Lifecycle (`job_manager.py`, `ProductContext.jsx`, `automatedRunner.js`):** Request-fingerprinted deduplication, unified job states (`SUBMITTED`, `VALIDATING`, `QUEUED`, `RUNNING`, `CANCELLING`, `COMPLETED`, `FAILED`, `CANCELLED`, `INTERRUPTED`), and per-product async epoch guards prevent cross-product state leakage.

---

## 3. Superseded / Revoked Approaches

- **TripoSR:** Replaced early in development because vertex-colored output lacked UV-mapped PBR materials and geometric fidelity for industrial assets.
- **Gradient/Sobel Synthetic Depth Engine:** Replaced by neural TencentARC Pixal3D 3D diffusion + FlexiDualGrid PBR export.
- **Scrapy Spider / DuckDuckGo CLI Fetching:** Replaced by container-targeted Playwright Chromium with `network_security.py` SSRF/DNS validation.
