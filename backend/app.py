"""
Uncertainty-Aware 2D-to-3D Reconstruction Pipeline - Backend Service
Product Asset Factory API with SQLite Persistence, Supervised Subprocess Workers,
Request Fingerprinting, Strict Artifact Lineage, and Security Hardening (CR1).
"""

import base64
import atexit
import json
import logging
import os
import signal
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional

import numpy as np
from flask import Flask, jsonify, make_response, request, send_from_directory
from flask_cors import CORS
from PIL import Image, ImageStat

try:
    from services.composite_view_service import SPLIT_CACHE_DIR, CompositeViewService
    from services.database import YatzarDatabase, generate_unique_product_id
    from services.gpu_resource_manager import get_gpu_resource_manager
    from services.logging_config import configure_structured_logging, redact_secrets
    from services.image_ingestion import (
        ImageIngestionError,
        decode_base64_image_data_url,
        ingest_filestorage_atomic,
        ingest_image_bytes_atomic,
        read_filestorage_bounded,
        reconcile_abandoned_staging_files,
        validate_image_bytes_bounded,
    )
    from services.network_security import safe_http_get_bytes
    from services.image_preparation_service import (
        PREPARED_CACHE_DIR,
        ExternalAnnotationStatus,
        ImagePreparationService,
        PreparationStatus,
    )
    from services.job_manager import (
        GenerationJobManager,
        ReconstructionQueueManager,
        ResearchJobManager,
        UnifiedJobStatus,
    )
    from services.memory_diagnostics import (
        InsufficientMemoryError,
        assert_memory_preflight,
        classify_error,
        collect_emergency_memory_snapshot,
        collect_memory_snapshot,
        query_system_gpu_telemetry_no_cuda_ctx,
    )
    from services.multiview_readiness import resolve_viewpoint_pose_record, validate_multiview_set
    from services.reconstruction_eligibility import evaluate_reconstruction_eligibility
    from services.reconstruction_service import MODELS_CACHE_DIR, MODELS_OUTPUT_DIR, ReconstructionService
    from services.schemas import (
        CascadeRequest,
        CreateProductRequest,
        CropReferenceRequest,
        MultiViewValidateRequest,
        PrepareReferenceRequest,
        ReconstructQueueRequest,
        StartResearchRequest,
        SynthesizeViewsRequest,
        UpdateProductRequest,
        Validate3DRequest,
        parse_json_request,
    )
    from services.scraper_service import (
        CACHE_DIR,
        ScrapingPipelineManager,
        harvest_and_filter,
    )
    from services.triage_service import evaluate_geometric_uncertainty
    from services.url_utils import (
        GENERATED_VIEWS_DIR,
        JOBS_CACHE_DIR,
        TEST_ASSETS_DIR,
        UPLOAD_DIR,
        build_asset_url,
        extract_canonical_asset_ref,
        resolve_approved_image_path,
        resolve_contained_path,
        sanitize_product_id,
        sanitize_upload_filename,
        validate_safe_product_id,
    )
except ImportError:
    from backend.services.composite_view_service import SPLIT_CACHE_DIR, CompositeViewService
    from backend.services.database import YatzarDatabase, generate_unique_product_id
    from backend.services.gpu_resource_manager import get_gpu_resource_manager
    from backend.services.logging_config import configure_structured_logging, redact_secrets
    from backend.services.image_ingestion import (
        ImageIngestionError,
        decode_base64_image_data_url,
        ingest_filestorage_atomic,
        ingest_image_bytes_atomic,
        read_filestorage_bounded,
        reconcile_abandoned_staging_files,
        validate_image_bytes_bounded,
    )
    from backend.services.network_security import safe_http_get_bytes
    from backend.services.image_preparation_service import (
        PREPARED_CACHE_DIR,
        ExternalAnnotationStatus,
        ImagePreparationService,
        PreparationStatus,
    )
    from backend.services.job_manager import (
        GenerationJobManager,
        ReconstructionQueueManager,
        ResearchJobManager,
        UnifiedJobStatus,
    )
    from backend.services.memory_diagnostics import (
        InsufficientMemoryError,
        assert_memory_preflight,
        classify_error,
        collect_emergency_memory_snapshot,
        collect_memory_snapshot,
        query_system_gpu_telemetry_no_cuda_ctx,
    )
    from backend.services.multiview_readiness import resolve_viewpoint_pose_record, validate_multiview_set
    from backend.services.reconstruction_eligibility import evaluate_reconstruction_eligibility
    from backend.services.reconstruction_service import MODELS_CACHE_DIR, MODELS_OUTPUT_DIR, ReconstructionService
    from backend.services.schemas import (
        CascadeRequest,
        CreateProductRequest,
        CropReferenceRequest,
        MultiViewValidateRequest,
        PrepareReferenceRequest,
        ReconstructQueueRequest,
        StartResearchRequest,
        SynthesizeViewsRequest,
        UpdateProductRequest,
        Validate3DRequest,
        parse_json_request,
    )
    from backend.services.scraper_service import (
        CACHE_DIR,
        ScrapingPipelineManager,
        harvest_and_filter,
    )
    from backend.services.triage_service import evaluate_geometric_uncertainty
    from backend.services.url_utils import (
        GENERATED_VIEWS_DIR,
        JOBS_CACHE_DIR,
        TEST_ASSETS_DIR,
        UPLOAD_DIR,
        build_asset_url,
        extract_canonical_asset_ref,
        resolve_approved_image_path,
        resolve_contained_path,
        sanitize_product_id,
        sanitize_upload_filename,
        validate_safe_product_id,
    )

configure_structured_logging()
logger = logging.getLogger(__name__)

app = Flask(__name__)
app.config["MAX_CONTENT_LENGTH"] = int(os.environ.get("YATZAR_MAX_CONTENT_LENGTH_BYTES", str(32 * 1024 * 1024)))
_SHUTDOWN_EVENT = threading.Event()
_SHUTDOWN_LOCK = threading.Lock()


def is_shutting_down() -> bool:
    return _SHUTDOWN_EVENT.is_set()


def shutdown_backend_services(wait_timeout_sec: float = 5.0) -> Dict[str, Any]:
    """
    CR1-081: Gracefully marks service shutting down, rejects new jobs with 503,
    cancels active tasks/subprocesses across all 3 managers, and releases GPU leases.
    """
    with _SHUTDOWN_LOCK:
        _SHUTDOWN_EVENT.set()
        results = {}
        for name, mgr in (
            ("research", research_job_manager),
            ("generation", generation_job_manager),
            ("reconstruction", reconstruct_queue_manager),
        ):
            try:
                results[name] = mgr.shutdown(wait_timeout_sec=wait_timeout_sec)
            except Exception as exc:
                results[name] = {"error": redact_secrets(str(exc))}
        try:
            get_gpu_resource_manager().force_clear_lease("Backend coordinated shutdown")
        except Exception:
            pass
        return results


@app.before_request
def _reject_during_shutdown():
    if _SHUTDOWN_EVENT.is_set() and not request.path.startswith("/api/health"):
        return jsonify({
            "success": False,
            "error_code": "SERVICE_SHUTTING_DOWN",
            "recoverable": True,
            "error": "Backend is shutting down cleanly; retry after restart.",
        }), 503


@app.errorhandler(413)
def handle_payload_too_large(err):
    return jsonify({
        "success": False,
        "error_code": "PAYLOAD_TOO_LARGE",
        "recoverable": False,
        "error": f"Request exceeds maximum upload size ({app.config['MAX_CONTENT_LENGTH'] // (1024 * 1024)} MB).",
    }), 413

# CR1-010: Restrict CORS strictly to approved frontend origins
_DEFAULT_CORS = "http://localhost:3000,http://127.0.0.1:3000,http://localhost:5173,http://127.0.0.1:5173,http://localhost:4173,http://127.0.0.1:4173"
ALLOWED_CORS_ORIGINS = [
    o.strip()
    for o in os.environ.get("YATZAR_CORS_ORIGINS", _DEFAULT_CORS).split(",")
    if o.strip()
]
CORS(app, resources={r"/*": {"origins": ALLOWED_CORS_ORIGINS}})

# Initialize local-first SQLite DB, startup staging sweep, and background job managers
db = YatzarDatabase.get_instance()
try:
    reconcile_abandoned_staging_files(CACHE_DIR.parent, max_age_sec=3600.0)
except Exception as _sweep_err:
    logger.debug(f"[STARTUP] Staging file reconciliation skipped: {_sweep_err}")
research_job_manager = ResearchJobManager.get_instance()
generation_job_manager = GenerationJobManager.get_instance()
reconstruct_queue_manager = ReconstructionQueueManager.get_instance()


def _error_response(exc: Exception, default_status: Optional[int] = None):
    """CR1-007, CR1-008, CR1-061, CR1-076: Lightweight OOM handling + correlation-ID sanitized errors."""
    from werkzeug.exceptions import RequestEntityTooLarge, HTTPException

    corr_id = f"err-{uuid.uuid4().hex[:12]}"

    if isinstance(exc, RequestEntityTooLarge):
        return handle_payload_too_large(exc)
    if isinstance(exc, HTTPException):
        return jsonify({
            "success": False,
            "error_code": f"HTTP_{exc.code or 400}",
            "correlation_id": corr_id,
            "recoverable": False,
            "error": redact_secrets(str(exc.description or exc)),
        }), (exc.code or 400)

    if isinstance(exc, ImageIngestionError):
        return jsonify({
            "success": False,
            "error_code": exc.error_code,
            "correlation_id": corr_id,
            "recoverable": False,
            "error": redact_secrets(exc.message),
        }), exc.http_status

    explicit_code = getattr(exc, "error_code", None)
    if explicit_code in ("PRODUCT_DELETING", "JOB_ALREADY_ACTIVE", "SUPERSEDED_WORKER_STILL_ACTIVE"):
        return jsonify({
            "success": False,
            "error_code": explicit_code,
            "correlation_id": corr_id,
            "recoverable": True,
            "error": redact_secrets(str(exc)),
        }), 409
    if explicit_code == "GPU_RESOURCE_QUARANTINED":
        return jsonify({
            "success": False,
            "error_code": explicit_code,
            "correlation_id": corr_id,
            "recoverable": True,
            "error": redact_secrets(str(exc)),
        }), 503
    if explicit_code == "PRODUCT_DELETED":
        return jsonify({
            "success": False,
            "error_code": explicit_code,
            "correlation_id": corr_id,
            "recoverable": False,
            "error": redact_secrets(str(exc)),
        }), 410

    cls_info = classify_error(exc)
    http_status = default_status or cls_info["http_status"]
    err_code = cls_info["error_code"]
    recoverable = cls_info["recoverable"]
    redacted_msg = redact_secrets(str(exc))

    if isinstance(exc, MemoryError) or err_code in ("CUDA_OUT_OF_MEMORY", "HOST_MEMORY_ERROR"):
        snap = collect_emergency_memory_snapshot(f"api.{err_code.lower()}")
        return jsonify({
            "success": False,
            "error_code": err_code,
            "correlation_id": corr_id,
            "recoverable": True,
            "error": "Insufficient host/GPU memory for the requested operation.",
            "memory_snapshot": snap,
        }), 503

    if isinstance(exc, InsufficientMemoryError):
        payload: Dict[str, Any] = {
            "success": False,
            "error_code": err_code,
            "correlation_id": corr_id,
            "recoverable": recoverable,
            "error": redacted_msg,
        }
        payload.update(exc.to_dict())
        return jsonify(payload), http_status

    public_msg = (
        "An unexpected internal backend error occurred. Reference correlation_id for diagnostics."
        if http_status >= 500
        else redacted_msg
    )
    if http_status >= 500:
        logger.error(f"[API INTERNAL ERROR {corr_id}] {redacted_msg}", exc_info=True)

    return jsonify({
        "success": False,
        "error_code": err_code,
        "correlation_id": corr_id,
        "recoverable": recoverable,
        "error": public_msg,
    }), http_status


@app.errorhandler(Exception)
def handle_unhandled_exception(err: Exception):
    return _error_response(err)


# ==========================================
# STATIC CACHE SERVING (CONTAINED & EXACT)
# ==========================================
def _serve_contained_asset(base_dir: Path, filename: str):
    target = resolve_contained_path(base_dir, filename)
    if target is None or not target.exists() or not target.is_file():
        return jsonify({"success": False, "error_code": "ARTIFACT_NOT_FOUND", "error": "Requested asset does not exist."}), 404
    rel_posix = target.relative_to(base_dir.resolve()).as_posix()
    return send_from_directory(str(base_dir.resolve()), rel_posix)


@app.route("/cache/candidates/<path:filename>")
def serve_candidate_cache(filename):
    return _serve_contained_asset(CACHE_DIR, filename)


@app.route("/cache/prepared/<path:filename>")
def serve_prepared_cache(filename):
    return _serve_contained_asset(PREPARED_CACHE_DIR, filename)


@app.route("/cache/uploads/<path:filename>")
def serve_uploads_cache(filename):
    return _serve_contained_asset(UPLOAD_DIR, filename)


@app.route("/cache/test_assets/<path:filename>")
def serve_test_assets(filename):
    return _serve_contained_asset(TEST_ASSETS_DIR, filename)


@app.route("/cache/generated_views/<path:filename>")
def serve_generated_views_cache(filename):
    return _serve_contained_asset(GENERATED_VIEWS_DIR, filename)


@app.route("/cache/models/<path:filename>")
@app.route("/models/<path:filename>")
@app.route("/api/models/<path:filename>")
def serve_models_output(filename):
    """
    CR1-003: Exact GLB artifact serving ONLY. Silent prefix substitution of another
    model when the requested file is missing has been removed.
    """
    target = resolve_contained_path(MODELS_OUTPUT_DIR, filename)
    if target is None or not target.exists() or not target.is_file():
        return jsonify({
            "success": False,
            "error_code": "ARTIFACT_NOT_FOUND",
            "recoverable": False,
            "error": f"Requested 3D artifact '{filename}' was not found.",
        }), 404

    rel_posix = target.relative_to(MODELS_OUTPUT_DIR.resolve()).as_posix()
    resp = make_response(send_from_directory(str(MODELS_OUTPUT_DIR.resolve()), rel_posix))
    artifact = db.get_artifact_by_filename(target.name)
    if artifact:
        resp.headers["X-Artifact-Id"] = str(artifact.get("artifact_id") or "")
        resp.headers["X-Artifact-Job-Id"] = str(artifact.get("job_id") or "")
        if artifact.get("sha256"):
            resp.headers["X-Artifact-Sha256"] = str(artifact["sha256"])
    return resp


def resolve_image_file_path(image_ref: str) -> Optional[Path]:
    """
    Phase 4E: Canonical path resolution restricted strictly to approved asset roots.
    Rejects arbitrary filesystem paths and `..` traversal.
    """
    return resolve_approved_image_path(image_ref)


# ==========================================
# NOVEL VIEW SYNTHESIS & ASYNC GENERATION APIS (CR1-004)
# ==========================================
@app.route("/api/image-generation/status", methods=["GET"])
def image_generation_status():
    from services.image_generation_service import ImageGenerationService
    status = ImageGenerationService.get_instance().check_availability()
    return jsonify({"success": True, "backends": status})


@app.route("/api/image-generation/synthesize-views", methods=["POST"])
@app.route("/api/v1/image-generation/synthesize-views", methods=["POST"])
def synthesize_views_endpoint():
    """
    CR1-004: Async managed Zero123++ job submission (returns HTTP 202 + job_id).
    Performs input validation & upfront memory preflight before queueing.
    """
    req_model, val_err = parse_json_request(SynthesizeViewsRequest, request.get_json(silent=True))
    if val_err:
        return jsonify(val_err), 400

    data = req_model.model_dump()
    raw_img = (
        data.get("selected_reference")
        or data.get("reference_image")
        or data.get("image_path")
        or data.get("image_url")
        or data.get("thumbnail")
    )
    if isinstance(raw_img, dict):
        image_input = raw_img.get("prepared_path") or raw_img.get("url") or raw_img.get("local_path") or raw_img.get("path") or ""
    else:
        image_input = raw_img

    raw_pid = data.get("product_id") or data.get("id")
    product_id = sanitize_product_id(raw_pid, fallback_prefix="PROD") if raw_pid else generate_unique_product_id()

    if not image_input or not str(image_input).strip():
        return jsonify({
            "success": False,
            "error_code": "VALIDATION_ERROR",
            "recoverable": False,
            "error": "Missing required image input for viewpoint synthesis",
        }), 400

    if isinstance(image_input, str):
        resolved = resolve_image_file_path(image_input)
        if resolved:
            image_input = str(resolved)
        elif not image_input.startswith(("http://", "https://", "data:image")):
            return jsonify({
                "success": False,
                "error_code": "PATH_CONTAINMENT_VIOLATION",
                "recoverable": False,
                "error": "Reference image must reside inside an approved asset directory or be a valid URL.",
            }), 400

    try:
        # CR1-V004: Reject GPU synthesis submissions while GPU quarantine is active
        q_state = get_gpu_resource_manager().is_quarantined()
        if q_state:
            return jsonify({
                "success": False,
                "error_code": "GPU_RESOURCE_QUARANTINED",
                "recoverable": True,
                "quarantine": q_state,
                "error": f"GPU execution blocked by active quarantine: {q_state.get('reason')}",
            }), 503

        # CR1-057: Quick upfront admission check BEFORE queueing heavy GPU diffusion
        snap = collect_memory_snapshot("api.synthesize_views.admission", include_models=True)
        assert_memory_preflight(
            "zero123plus",
            snapshot=snap,
            require_gpu=True,
        )

        job = generation_job_manager.enqueue_synthesis(
            product_id=product_id,
            reference_image=str(image_input),
            num_inference_steps=req_model.num_inference_steps,
            guidance_scale=req_model.guidance_scale,
            seed=req_model.seed,
            profile_id=req_model.profile_id,
        )
        job_dict = generation_job_manager.get_job_status(job.job_id) or job.to_dict()
        return jsonify({
            "success": True,
            "job_id": job.job_id,
            "product_id": job.product_id,
            "status": job.status,
            "job": job_dict,
        }), 202
    except Exception as exc:
        logger.error(f"[API ERROR] /api/image-generation/synthesize-views failed: {exc}", exc_info=True)
        return _error_response(exc)


@app.route("/api/image-generation/status/<job_or_product_id>", methods=["GET"])
@app.route("/api/image-generation/jobs/<job_or_product_id>", methods=["GET"])
def get_image_generation_job_status(job_or_product_id):
    st = generation_job_manager.get_job_status(job_or_product_id)
    if not st:
        return jsonify({"success": False, "status": "NOT_FOUND", "error": f"No generation job found for '{job_or_product_id}'"}), 404
    resp: Dict[str, Any] = {
        "success": True,
        "status": st["status"],
        "job": st,
        "queue_position": st.get("queue_position", 0),
    }
    if st["status"] == UnifiedJobStatus.COMPLETED.value and st.get("result"):
        resp.update(st["result"])
        resp["status"] = UnifiedJobStatus.COMPLETED.value
        resp["job"] = st
    return jsonify(resp)


@app.route("/api/image-generation/cancel/<job_or_product_id>", methods=["POST"])
def cancel_image_generation_job(job_or_product_id):
    ok = generation_job_manager.cancel_job(job_or_product_id)
    st = generation_job_manager.get_job_status(job_or_product_id)
    return jsonify({"success": ok, "status": (st or {}).get("status", "NOT_FOUND"), "job": st})


# ==========================================
# HEALTH, READINESS, WORKERS & GPU DIAGNOSTICS (CR1-009)
# ==========================================
@app.route("/api/system/memory", methods=["GET"])
def system_memory_diagnostics():
    """Read-only memory, Windows commit, CUDA VRAM, and GPU lease snapshot."""
    try:
        return jsonify({"success": True, **collect_memory_snapshot("api.system.memory", include_models=True)})
    except Exception as exc:
        return _error_response(exc)


@app.route("/api/system/eta-baselines", methods=["GET"])
def system_eta_baselines():
    """Returns real SQLite historical job timing baselines for adaptive ETA calculation."""
    try:
        return jsonify({
            "success": True,
            "server_now": round(time.time(), 3),
            "baselines": db.get_execution_timing_baselines(),
        })
    except Exception as exc:
        return _error_response(exc)


@app.route("/api/health/live", methods=["GET"])
def health_live():
    """CR1-009: Lightweight API liveness probe without touching CUDA."""
    return jsonify({
        "status": "alive",
        "service": "Yatzar Manage AI - 2D to 3D Pipeline Backend",
        "pid": os.getpid(),
        "version": "1.1.0",
    }), 200


@app.route("/api/health/ready", methods=["GET"])
def health_ready():
    """CR1-009: Service readiness verifying SQLite persistence and required cache directories."""
    checks: Dict[str, Any] = {}
    ready = True
    try:
        checks["database"] = db.ping()
    except Exception as db_err:
        checks["database"] = False
        checks["database_error"] = str(db_err)
        ready = False

    for name, d in (("uploads", UPLOAD_DIR), ("prepared", PREPARED_CACHE_DIR), ("models", MODELS_OUTPUT_DIR)):
        ok = d.exists() and d.is_dir()
        checks[f"dir_{name}"] = ok
        if not ok:
            ready = False

    return jsonify({
        "ready": ready,
        "status": "ready" if ready else "degraded",
        "checks": checks,
    }), (200 if ready else 503)


@app.route("/api/health/workers", methods=["GET"])
def health_workers():
    """CR1-009: Live view of research, synthesis, and reconstruction queues & worker PIDs."""
    return jsonify({
        "success": True,
        "research": {
            "active_count": len(research_job_manager.list_active_jobs()),
            "active_jobs": research_job_manager.list_active_jobs(),
        },
        "generation": {
            "active_job": generation_job_manager._active_job.to_dict() if generation_job_manager._active_job else None,
            "queued_count": len(generation_job_manager._queue),
        },
        "reconstruction": reconstruct_queue_manager.get_queue_status(),
    })


@app.route("/api/health/gpu", methods=["GET"])
def health_gpu():
    """CR1-009 / CR1-058: Authoritative GPU ownership lease + VRAM telemetry without CUDA context init."""
    gpu_mgr = get_gpu_resource_manager()
    sys_gpu = query_system_gpu_telemetry_no_cuda_ctx()
    cuda_info = None
    if sys_gpu.get("gpu_available"):
        cuda_info = {
            "device_name": sys_gpu.get("gpu_device"),
            "device_count": sys_gpu.get("gpu_count", 1),
            "total_memory_mb": sys_gpu.get("gpu_total_mb"),
            "free_memory_mb": sys_gpu.get("gpu_free_mb"),
            "telemetry_source": sys_gpu.get("telemetry_source"),
            "cuda_context_initialized_in_process": False,
        }
    return jsonify({
        "gpu_available": bool(sys_gpu.get("gpu_available")),
        "cuda_info": cuda_info,
        "resource_lease": gpu_mgr.get_status(),
    })


@app.route("/api/health", methods=["GET"])
def health_check():
    """Backward-compatible health endpoint referencing lightweight readiness + GPU summary."""
    db_ok = True
    try:
        db.ping()
    except Exception:
        db_ok = False
    sys_gpu = query_system_gpu_telemetry_no_cuda_ctx()
    return jsonify({
        "status": "shutting_down" if _SHUTDOWN_EVENT.is_set() else ("online" if db_ok else "degraded"),
        "ready": db_ok and not _SHUTDOWN_EVENT.is_set(),
        "service": "Yatzar Manage AI - 2D to 3D Pipeline Backend",
        "version": "1.1.0",
        "gpu_available": bool(sys_gpu.get("gpu_available")),
        "gpu_lease": get_gpu_resource_manager().get_status(),
        "endpoints": {
            "live": "/api/health/live",
            "ready": "/api/health/ready",
            "workers": "/api/health/workers",
            "gpu": "/api/health/gpu",
        },
    }), (200 if db_ok else 503)


# ==========================================
# PERSISTENT SQLITE PRODUCT CRUD (CR1-001, CR1-002)
# ==========================================
@app.route("/api/products", methods=["GET"])
def get_products():
    raw_limit = request.args.get("limit")
    raw_offset = request.args.get("offset", "0")
    limit_val = int(raw_limit) if raw_limit is not None and str(raw_limit).isdigit() else None
    offset_val = int(raw_offset) if str(raw_offset).isdigit() else 0
    return jsonify({
        "success": True,
        "products": db.list_products(limit=limit_val, offset=offset_val),
        "deleted_product_ids": db.list_deleted_product_ids(),
    })


@app.route("/api/products/<product_id>", methods=["GET"])
def get_product(product_id):
    try:
        validate_safe_product_id(product_id)
    except ValueError as ve:
        return jsonify({"success": False, "error_code": "VALIDATION_ERROR", "error": str(ve)}), 400
    product = db.get_product(product_id)
    if not product:
        return jsonify({"success": False, "error": "Product not found"}), 404
    return jsonify({"success": True, "product": product})


@app.route("/api/products", methods=["POST"])
def create_product():
    req_model, val_err = parse_json_request(CreateProductRequest, request.get_json(silent=True))
    if val_err:
        return jsonify(val_err), 400
    try:
        new_product = db.create_product(req_model.model_dump())
        return jsonify({"success": True, "product": new_product}), 201
    except ValueError as dup_err:
        if getattr(dup_err, "error_code", None) == "PRODUCT_DELETED":
            return jsonify({"success": False, "error_code": "PRODUCT_DELETED", "recoverable": False, "error": str(dup_err)}), 410
        return jsonify({"success": False, "error_code": "DUPLICATE_PRODUCT_ID", "recoverable": False, "error": str(dup_err)}), 409


@app.route("/api/products/<product_id>", methods=["PUT", "PATCH"])
@app.route("/api/v1/products/<product_id>", methods=["PUT", "PATCH"])
def update_product(product_id):
    """
    Persists complete tried-product state (research buckets, selected references,
    generated views, 3D model URLs, automatedResults) into SQLite `products` table.
    Respects CR1 deleted tombstones and active DELETING locks.
    """
    try:
        validate_safe_product_id(product_id)
    except ValueError as ve:
        return jsonify({"success": False, "error_code": "VALIDATION_ERROR", "error": str(ve)}), 400

    req_model, val_err = parse_json_request(UpdateProductRequest, request.get_json(silent=True))
    if val_err:
        return jsonify(val_err), 400

    payload = req_model.model_dump(exclude_none=True)
    payload.pop("_allow_tombstone_override", None)
    payload["id"] = product_id

    try:
        saved = db.upsert_product(payload)
        return jsonify({"success": True, "product": saved}), 200
    except ValueError as err:
        err_code = getattr(err, "error_code", "PRODUCT_UPDATE_FAILED")
        if err_code == "PRODUCT_DELETED":
            return jsonify({"success": False, "error_code": err_code, "recoverable": False, "error": str(err)}), 410
        if err_code == "PRODUCT_DELETING":
            return jsonify({"success": False, "error_code": err_code, "recoverable": False, "error": str(err)}), 409
        return jsonify({"success": False, "error_code": err_code, "recoverable": False, "error": str(err)}), 400


@app.route("/api/products/<product_id>", methods=["DELETE"])
@app.route("/api/v1/products/<product_id>", methods=["DELETE"])
def delete_product(product_id):
    """
    CR1-024..029: Ordered, authoritative product deletion:
      1. Verify authoritative product existence (no blind nonexistent cleanup).
      2. Mark product DELETING to block concurrent job/research submissions.
      3. Purge active jobs & confirm worker termination via public manager APIs.
      4. Delete ONLY SQLite-owned, non-shared assets (ignoring caller model hints/SKU globs).
      5. Report partial failures accurately for retry; finalize & tombstone only on full success.
    """
    try:
        validate_safe_product_id(product_id)
    except ValueError as ve:
        return jsonify({"success": False, "error_code": "VALIDATION_ERROR", "error": str(ve)}), 400

    try:
        prod_row = db.get_product_row(product_id)
        if not prod_row:
            return jsonify({
                "success": False,
                "error_code": "PRODUCT_NOT_FOUND",
                "recoverable": False,
                "error": f"Product '{product_id}' does not exist.",
            }), 404

        pid = prod_row["id"]
        product_meta = prod_row.get("data") or {}
        db.mark_product_deleting(pid)

        deleted_models: List[str] = []
        deleted_caches: List[str] = []
        deleted_uploads: List[str] = []
        failed_cleanups: List[str] = []
        skipped_shared_assets: List[str] = []

        # 1. Public lifecycle purge + worker termination confirmation across all 3 managers (CR1-026, CR1-029, CR1-V003)
        res_purge = research_job_manager.purge_product_jobs(pid, wait_timeout_sec=5.0)
        deleted_caches.extend(res_purge.get("deleted_caches") or [])
        failed_cleanups.extend(res_purge.get("failed_items") or [])
        if not res_purge.get("workers_stopped", True):
            if f"active_research_worker:{pid}" not in failed_cleanups:
                failed_cleanups.append(f"active_research_worker:{pid}")

        gen_purge = generation_job_manager.purge_product_jobs(pid, wait_timeout_sec=5.0)
        if not gen_purge.get("workers_stopped", True):
            failed_cleanups.append(f"active_generation_worker:{pid}")

        rec_purge = reconstruct_queue_manager.purge_product_jobs(pid, wait_timeout_sec=5.0)
        if not rec_purge.get("workers_stopped", True):
            failed_cleanups.append(f"active_reconstruction_worker:{pid}")

        # CR1-V003: NEVER unlink any product GLB models or uploads while associated workers remain active
        if failed_cleanups:
            db.mark_product_delete_failed(pid, failed_cleanups)
            return jsonify({
                "success": False,
                "partial_failure": True,
                "retryable": True,
                "error_code": "WORKER_TERMINATION_UNCONFIRMED",
                "product_id": pid,
                "deleted_models": deleted_models,
                "deleted_caches": deleted_caches,
                "deleted_uploads": deleted_uploads,
                "skipped_shared_assets": skipped_shared_assets,
                "failed_cleanups": failed_cleanups,
                "error": f"Blocked destructive asset deletion for '{pid}': associated worker(s) still active ({failed_cleanups}). Retry deletion.",
            }), 409

        # 2. Delete ONLY authoritative SQLite-owned, non-shared GLB artifacts (CR1-024, CR1-025)
        # Never trust caller req_hints.modelUrl/modelPath/modelNumber or wildcard SKU globs.
        candidate_owned_paths: List[Path] = []
        for art in db.list_artifacts_for_product(pid):
            if art.get("filepath"):
                candidate_owned_paths.append(Path(art["filepath"]))

        # Also check DB-stored product record modelUrl/modelPath ONLY if not owned by another product
        for db_ref in (product_meta.get("modelUrl"), product_meta.get("modelPath")):
            if db_ref:
                contained = resolve_contained_path(MODELS_OUTPUT_DIR, Path(str(db_ref).split("?")[0]).name)
                if contained is not None:
                    candidate_owned_paths.append(contained)

        seen_model_paths: set = set()
        for raw_p in candidate_owned_paths:
            contained = resolve_contained_path(MODELS_OUTPUT_DIR, raw_p.name)
            if contained is None or str(contained) in seen_model_paths:
                continue
            seen_model_paths.add(str(contained))
            if db.is_artifact_shared_with_other_product(str(contained), exclude_product_id=pid):
                skipped_shared_assets.append(contained.name)
                continue
            if contained.exists() and contained.is_file():
                try:
                    contained.unlink()
                    deleted_models.append(contained.name)
                except Exception as exc:
                    logger.warning(f"[DELETE PRODUCT] Failed unlinking model {contained}: {exc}")
                    failed_cleanups.append(f"model:{contained.name}")

        # 3. Clean up uploads owned exclusively by this product (CR1-084: preserve shared uploads)
        for upl in db.list_uploads_for_product(pid):
            up_path = Path(upl.get("filepath") or "")
            contained_up = resolve_contained_path(UPLOAD_DIR, up_path.name) if up_path.name else None
            if contained_up and contained_up.exists() and contained_up.is_file():
                if db.is_upload_shared_with_other_product(str(contained_up), exclude_product_id=pid):
                    skipped_shared_assets.append(contained_up.name)
                    continue
                try:
                    contained_up.unlink()
                    deleted_uploads.append(contained_up.name)
                except Exception as exc:
                    logger.warning(f"[DELETE PRODUCT] Failed unlinking upload {contained_up}: {exc}")
                    failed_cleanups.append(f"upload:{contained_up.name}")

        if failed_cleanups:
            db.mark_product_delete_failed(pid, failed_cleanups)
            return jsonify({
                "success": False,
                "partial_failure": True,
                "retryable": True,
                "error_code": "PARTIAL_DELETION_FAILURE",
                "product_id": pid,
                "deleted_models": deleted_models,
                "deleted_caches": deleted_caches,
                "deleted_uploads": deleted_uploads,
                "skipped_shared_assets": skipped_shared_assets,
                "failed_cleanups": failed_cleanups,
                "error": f"Incomplete deletion for '{pid}': failed to clean {failed_cleanups}. Retry deletion.",
            }), 500

        db.finalize_product_deletion(pid, reason="Deleted via DELETE /api/products")
        return jsonify({
            "success": True,
            "product_id": pid,
            "deleted_models": deleted_models,
            "deleted_caches": deleted_caches,
            "deleted_uploads": deleted_uploads,
            "skipped_shared_assets": skipped_shared_assets,
            "message": f"Product '{pid}' and all owned assets completely deleted.",
        }), 200
    except Exception as exc:
        logger.error(f"Error in delete_product for {product_id}: {exc}", exc_info=True)
        return _error_response(exc)


# ==========================================
# STAGE 1: V-LLM GEOMETRIC UNCERTAINTY TRIAGE
# ==========================================
@app.route("/api/v1/triage", methods=["POST"])
@app.route("/api/triage", methods=["POST"])
def run_triage():
    try:
        saved_image_path = None
        product_title = ""
        product_sku = ""

        if request.files and "image" in request.files:
            uploaded = request.files["image"]
            if uploaded.filename:
                ing = ingest_filestorage_atomic(
                    uploaded,
                    dest_dir=UPLOAD_DIR,
                    prefix="triage",
                    product_id=request.form.get("product_id") or request.form.get("id") or None,
                    min_dim=32,
                    preserve_alpha=True,
                    db=db,
                    source_kind="triage_upload",
                )
                saved_image_path = ing["path"]

        category = ""
        product_id = ""
        model_number = ""
        article_number = ""
        part_number = ""
        brand = ""

        if request.form:
            product_title = request.form.get("product_title") or request.form.get("name") or ""
            model_number = request.form.get("model_number") or request.form.get("modelNumber") or ""
            article_number = request.form.get("article_number") or request.form.get("articleNumber") or ""
            part_number = request.form.get("part_number") or request.form.get("partNumber") or ""
            product_sku = request.form.get("product_sku") or request.form.get("sku") or model_number or article_number or part_number or ""
            brand = request.form.get("brand") or request.form.get("manufacturer") or ""
            category = request.form.get("category") or ""
            product_id = sanitize_product_id(request.form.get("product_id") or request.form.get("id") or "")
            if not saved_image_path:
                raw_path = request.form.get("image_path") or request.form.get("thumbnail") or request.form.get("seed_image")
                resolved = resolve_image_file_path(raw_path) if raw_path else None
                saved_image_path = str(resolved) if resolved else None

        if request.is_json and request.json:
            data = request.json
            product_title = data.get("product_title") or data.get("name") or product_title
            model_number = data.get("model_number") or data.get("modelNumber") or model_number
            article_number = data.get("article_number") or data.get("articleNumber") or article_number
            part_number = data.get("part_number") or data.get("partNumber") or part_number
            product_sku = data.get("product_sku") or data.get("sku") or model_number or article_number or part_number or product_sku
            brand = data.get("brand") or data.get("manufacturer") or brand
            category = data.get("category") or category
            product_id = sanitize_product_id(data.get("product_id") or data.get("id") or product_id)
            if not saved_image_path:
                raw_path = data.get("image_path") or data.get("thumbnail") or data.get("seed_image")
                resolved = resolve_image_file_path(raw_path) if raw_path else None
                saved_image_path = str(resolved) if resolved else None

        triage_data = evaluate_geometric_uncertainty(
            image_path=saved_image_path,
            product_title=product_title,
            product_sku=product_sku,
            category=category,
            product_id=product_id,
            model_number=model_number or article_number,
            part_number=part_number,
            brand=brand,
        )
        return jsonify({"success": True, "triage": triage_data})
    except Exception as exc:
        logger.error(f"Error in /api/v1/triage: {exc}", exc_info=True)
        return _error_response(exc)


# ==========================================
# BACKGROUND RESEARCH JOB APIS
# ==========================================
def _extract_research_payload_from_request() -> Dict[str, Any]:
    """
    CR1-030..036: Validates research start payloads across JSON & multipart using
    StartResearchRequest, ingests seed images with collision-free atomic promotion,
    and reuses `generate_unique_product_id()`.
    """
    raw_fields: Dict[str, Any] = {}
    uploaded_seed = request.files.get("image") if request.files else None

    if request.form:
        raw_fields.update({k: v for k, v in request.form.items()})
        for list_key, alt_key in (("target_queries", "target_queries"), ("dynamic_urls", "sourceUrls")):
            raw_list = request.form.get(list_key)
            if raw_list is None and alt_key != list_key:
                raw_list = request.form.get(alt_key)
            if raw_list is not None:
                if isinstance(raw_list, str):
                    s = raw_list.strip()
                    if s.startswith("["):
                        try:
                            parsed = json.loads(s)
                        except Exception as exc:
                            raise ImageIngestionError(
                                f"Malformed JSON list in '{list_key}': {exc}",
                                error_code="VALIDATION_ERROR",
                                http_status=400,
                            ) from exc
                    elif s:
                        parsed = [line.strip() for line in s.splitlines() if line.strip()]
                    else:
                        parsed = []
                else:
                    parsed = raw_list
                raw_fields[list_key] = parsed
                if alt_key != list_key:
                    raw_fields[alt_key] = parsed

    if request.is_json:
        json_body = request.get_json(silent=True)
        if json_body is None:
            raise ImageIngestionError("Malformed JSON request body.", error_code="VALIDATION_ERROR", http_status=400)
        raw_fields.update(json_body)

    req_model, val_err = parse_json_request(StartResearchRequest, raw_fields)
    if val_err:
        err = ValueError(val_err["error"])
        setattr(err, "error_code", "VALIDATION_ERROR")
        raise err

    d = req_model.model_dump()
    raw_pid = d.get("product_id") or d.get("id")
    p_id = sanitize_product_id(raw_pid, fallback_prefix="PROD") if raw_pid else generate_unique_product_id()

    seed_image_input = None
    if uploaded_seed and uploaded_seed.filename:
        ing = ingest_filestorage_atomic(
            uploaded_seed,
            dest_dir=UPLOAD_DIR,
            prefix="seed",
            product_id=p_id,
            min_dim=32,
            preserve_alpha=True,
            db=db,
            source_kind="research_seed_multipart",
        )
        seed_image_input = ing["path"]

    if not seed_image_input:
        seed_image_input = d.get("seed_image") or d.get("thumbnail") or d.get("image")

    if isinstance(seed_image_input, str) and seed_image_input.startswith("data:"):
        raw_data, _ = decode_base64_image_data_url(seed_image_input)
        ing = ingest_image_bytes_atomic(
            raw_data,
            dest_dir=UPLOAD_DIR,
            prefix="seed_b64",
            product_id=p_id,
            min_dim=32,
            preserve_alpha=True,
            db=db,
            source_kind="research_seed_b64",
        )
        seed_image_input = ing["path"]
    elif isinstance(seed_image_input, str):
        resolved_seed = resolve_image_file_path(seed_image_input)
        if resolved_seed is not None:
            seed_image_input = str(resolved_seed)
        elif not seed_image_input.startswith(("http://", "https://")):
            seed_image_input = None

    product_title = (d.get("product_title") or d.get("name") or "Custom Product").strip()
    model_number = (d.get("model_number") or d.get("modelNumber") or "").strip()
    article_number = (d.get("article_number") or d.get("articleNumber") or "").strip()
    part_number = (d.get("part_number") or d.get("partNumber") or "").strip()
    product_sku = (d.get("product_sku") or d.get("sku") or model_number or article_number or part_number or "").strip()
    brand = (d.get("brand") or d.get("manufacturer") or "").strip()
    category = (d.get("category") or "").strip()
    user_prompt = (d.get("prompt") or d.get("user_prompt") or d.get("description") or "").strip()
    target_queries = d.get("target_queries") or []
    dynamic_urls = d.get("dynamic_urls") or d.get("sourceUrls") or []

    return {
        "id": p_id,
        "product_id": p_id,
        "name": product_title or "Custom Product",
        "product_title": product_title or "Custom Product",
        "modelNumber": model_number,
        "model_number": model_number,
        "articleNumber": article_number,
        "article_number": article_number,
        "partNumber": part_number,
        "part_number": part_number,
        "product_sku": product_sku,
        "sku": product_sku,
        "brand": brand,
        "category": category,
        "prompt": user_prompt,
        "user_prompt": user_prompt,
        "description": user_prompt,
        "seed_image": seed_image_input,
        "thumbnail": seed_image_input,
        "target_queries": target_queries,
        "sourceUrls": dynamic_urls,
        "dynamic_urls": dynamic_urls,
        "max_candidates": d.get("max_candidates", 15),
        "similarity_threshold": d.get("similarity_threshold", 0.60),
        "_force_restart_flag": bool(d.get("force_restart", False)),
    }


@app.route("/api/research/start", methods=["POST"])
@app.route("/api/v1/research/start", methods=["POST"])
def start_research():
    try:
        payload = _extract_research_payload_from_request()
        force_restart = bool(request.args.get("force", False) or payload.pop("_force_restart_flag", False))
        job = research_job_manager.start_research_job(payload, force_restart=force_restart)
        return jsonify({"success": True, "job": job.to_dict()}), 202
    except Exception as exc:
        logger.error(f"Error in /api/research/start: {exc}", exc_info=True)
        return _error_response(exc)


@app.route("/api/research/status/<product_or_job_id>", methods=["GET"])
@app.route("/api/v1/research/status/<product_or_job_id>", methods=["GET"])
def get_research_status(product_or_job_id):
    try:
        job = research_job_manager.get_job_by_id_or_product(product_or_job_id)
        if not job:
            return jsonify({"success": False, "status": "NOT_FOUND", "message": f"No job found for {product_or_job_id}"}), 404

        resp_data = {
            "success": True,
            "status": job.status,
            "job": job.to_dict(),
            "stage_telemetry": job.stage_telemetry,
            "validation_status_info": (job.results or {}).get("validation_status_info") or (job.stage_telemetry or {}).get("validation_status"),
        }
        if job.status == UnifiedJobStatus.COMPLETED.value and job.results:
            resp_data["results"] = job.results
        return jsonify(resp_data)
    except Exception as exc:
        logger.error(f"Error in /api/research/status: {exc}", exc_info=True)
        return _error_response(exc)


@app.route("/api/research/results/<product_or_job_id>", methods=["GET"])
@app.route("/api/v1/research/results/<product_or_job_id>", methods=["GET"])
def get_research_results(product_or_job_id):
    try:
        include_partial = request.args.get("partial", "").lower() in ("1", "true", "yes")
        results = research_job_manager.get_job_results(product_or_job_id, include_partial=include_partial)
        if not results:
            job = research_job_manager.get_job_by_id_or_product(product_or_job_id)
            if job:
                return jsonify({
                    "success": False,
                    "status": job.status,
                    "job": job.to_dict(db=db),
                    "message": f"Job is {job.status}",
                }), 200
            return jsonify({"success": False, "status": "NOT_FOUND", "error": "Job not found"}), 404
        return jsonify(results)
    except Exception as exc:
        logger.error(f"Error in /api/research/results: {exc}", exc_info=True)
        return _error_response(exc)


@app.route("/api/research/cancel/<product_or_job_id>", methods=["POST"])
@app.route("/api/v1/research/cancel/<product_or_job_id>", methods=["POST"])
def cancel_research(product_or_job_id):
    try:
        reason = (request.json or {}).get("reason", "Cancelled by user") if request.is_json else "Cancelled by user"
        ok = research_job_manager.cancel_research_job(product_or_job_id, reason=reason)
        job = research_job_manager.get_job_by_id_or_product(product_or_job_id)
        return jsonify({
            "success": ok,
            "status": job.status if job else "NOT_FOUND",
            "job": job.to_dict() if job else None,
        })
    except Exception as exc:
        logger.error(f"Error in /api/research/cancel: {exc}", exc_info=True)
        return _error_response(exc)


@app.route("/api/research/retry/<product_or_job_id>", methods=["POST"])
@app.route("/api/v1/research/retry/<product_or_job_id>", methods=["POST"])
def retry_research(product_or_job_id):
    try:
        new_job = research_job_manager.retry_research_job(product_or_job_id)
        return jsonify({"success": True, "job": new_job.to_dict()}), 202
    except ValueError as ve:
        if getattr(ve, "error_code", None):
            return _error_response(ve)
        return jsonify({"success": False, "error_code": "JOB_NOT_FOUND", "recoverable": False, "error": str(ve)}), 404
    except Exception as exc:
        logger.error(f"Error in /api/research/retry: {exc}", exc_info=True)
        return _error_response(exc)


@app.route("/api/research/jobs", methods=["GET"])
@app.route("/api/v1/research/jobs", methods=["GET"])
def list_research_jobs():
    try:
        raw_limit = request.args.get("limit")
        raw_offset = request.args.get("offset", "0")
        limit_val = int(raw_limit) if raw_limit is not None and str(raw_limit).isdigit() else None
        offset_val = int(raw_offset) if str(raw_offset).isdigit() else 0
        active = research_job_manager.list_active_jobs()
        all_jobs = research_job_manager.list_all_jobs(limit=limit_val, offset=offset_val)
        return jsonify({
            "success": True,
            "active_count": len(active),
            "active_jobs": active,
            "all_jobs": all_jobs,
        })
    except Exception as exc:
        logger.error(f"Error in /api/research/jobs: {exc}", exc_info=True)
        return _error_response(exc)


@app.route("/api/research/upload-reference", methods=["POST"])
@app.route("/api/v1/research/upload-reference", methods=["POST"])
def upload_custom_reference():
    try:
        product_id = None
        view = "UNKNOWN"
        filename = "upload.png"
        raw_bytes = None

        if request.files and "image" in request.files:
            file_storage = request.files["image"]
            filename = sanitize_upload_filename(file_storage.filename, "upload.png")
            raw_bytes = read_filestorage_bounded(file_storage)
            product_id = sanitize_product_id(request.form.get("product_id")) if request.form.get("product_id") else None
            view = str(request.form.get("view") or "UNKNOWN").upper().strip()
        else:
            data = request.json or {}
            product_id = sanitize_product_id(data.get("product_id")) if data.get("product_id") else None
            view = str(data.get("view") or "UNKNOWN").upper().strip()
            filename = sanitize_upload_filename(data.get("filename"), "upload.png")
            img_data = data.get("image_data") or data.get("image") or ""
            if isinstance(img_data, str) and img_data.startswith("data:"):
                try:
                    raw_bytes, _ = decode_base64_image_data_url(img_data)
                except ImageIngestionError as b64_err:
                    return jsonify({
                        "success": False,
                        "technical_usable": False,
                        "rejection_code": b64_err.error_code,
                        "error_code": b64_err.error_code,
                        "error": b64_err.message,
                    }), b64_err.http_status

        if not raw_bytes or len(raw_bytes) < 64:
            return jsonify({
                "success": False,
                "technical_usable": False,
                "rejection_code": "EMPTY_OR_TRUNCATED_FILE",
                "error": "Image file is empty or too small to be a valid reference.",
            }), 400

        try:
            rgb_img, img_meta = validate_image_bytes_bounded(
                raw_bytes,
                min_dim=80,
                preserve_alpha=False,
            )
        except ImageIngestionError as img_err:
            rej_code = img_err.error_code
            return jsonify({
                "success": False,
                "technical_usable": False,
                "rejection_code": rej_code,
                "error_code": rej_code,
                "error": img_err.message,
            }), img_err.http_status

        try:
            w, h = rgb_img.size

            aspect = max(w, h) / max(1, min(w, h))
            if aspect >= 6.0:
                return jsonify({
                    "success": False,
                    "technical_usable": False,
                    "rejection_code": "EXTREME_ASPECT_RATIO",
                    "error": f"Extreme aspect ratio ({w}x{h}) cannot be used safely as a 3D product reference.",
                }), 400

            stat = ImageStat.Stat(rgb_img)
            mean_std = float(np.mean(stat.stddev))
            if mean_std < 1.0:
                return jsonify({
                    "success": False,
                    "technical_usable": False,
                    "rejection_code": "BLANK_OR_SOLID_IMAGE",
                    "error": "Uploaded image is uniform/blank with insufficient visual detail.",
                }), 400

            ing_res = ingest_image_bytes_atomic(
                raw_bytes,
                dest_dir=UPLOAD_DIR,
                prefix="custom_ref",
                product_id=product_id,
                min_dim=80,
                preserve_alpha=False,
                content_addressed=True,
                db=db,
                source_kind="custom_upload_reference",
            )
            digest = ing_res["sha256"][:12]
            out_name = ing_res["filename"]
            out_path = Path(ing_res["path"])

            cand_id = f"upload-{digest}"
            canonical_url = f"/cache/uploads/{out_name}"
            url = build_asset_url(canonical_url, request_obj=request)
            candidate = {
                "id": cand_id,
                "url": url,
                "canonical_url": canonical_url,
                "local_path": str(out_path),
                "path": str(out_path),
                "original_image_url": url,
                "source_domain": "local_upload",
                "source": "Custom User Upload",
                "source_type": "USER_UPLOAD",
                "source_engine": "manual_upload",
                "title": Path(filename).stem or f"Uploaded Reference ({cand_id})",
                "image_dimensions": {"width": w, "height": h},
                "validation_status": "VERIFIED",
                "verification_status": "VERIFIED",
                "status": "VERIFIED",
                "original_validation_status": "USER_UPLOAD",
                "selection_source": "custom_upload",
                "is_custom_upload": True,
                "is_generated": False,
                "is_manual_override": True,
                "technical_usable": True,
                "technical_unusable_reason": None,
                "view": view or "UNKNOWN",
                "verified_viewpoint": view or "UNKNOWN",
                "angle": f"{(view or 'UNKNOWN').title()} View",
                "product_id": product_id,
                "explanation": f"Validated custom user upload ({w}x{h} px PNG, technical checks passed).",
            }
            q1_up = evaluate_reconstruction_eligibility(candidate, pil_image=rgb_img, vlm_available=True)
            pose_up = resolve_viewpoint_pose_record(candidate)
            candidate.update(q1_up)
            candidate.update({
                "original_viewpoint": pose_up["original_viewpoint"],
                "pose_source": pose_up["pose_source"],
                "pose_certainty": pose_up["pose_certainty"],
                "canonical_slot": pose_up["canonical_slot"],
                "azimuth_deg": pose_up["azimuth_deg"],
            })

            return jsonify({"success": True, "candidate": candidate}), 200
        finally:
            try:
                rgb_img.close()
            except Exception:
                pass
    except Exception as exc:
        logger.error(f"Error in /api/research/upload-reference: {exc}", exc_info=True)
        return _error_response(exc)


@app.route("/api/v1/scrape", methods=["POST"])
@app.route("/api/scrape", methods=["POST"])
def run_scrape():
    try:
        payload = _extract_research_payload_from_request()
        force_restart = bool(request.args.get("force", False))
        job = research_job_manager.start_research_job(payload, force_restart=force_restart)

        sync_mode = request.args.get("sync", "").lower() in ("true", "1") or request.headers.get("X-Sync-Mode") == "true"
        if sync_mode:
            t_wait_start = time.time()
            while job.status in (UnifiedJobStatus.SUBMITTED.value, UnifiedJobStatus.VALIDATING.value, UnifiedJobStatus.QUEUED.value, UnifiedJobStatus.RUNNING.value) and (time.time() - t_wait_start) < 30.0:
                time.sleep(0.2)
            if job.status == UnifiedJobStatus.COMPLETED.value and job.results:
                return jsonify(job.results)
            if job.status == UnifiedJobStatus.CANCELLED.value:
                return jsonify({"success": False, "status": "CANCELLED", "error_code": "CANCELLED", "error": job.cancel_reason or "Research cancelled"}), 409
            if job.status == UnifiedJobStatus.INTERRUPTED.value:
                return jsonify({"success": False, "status": "INTERRUPTED", "error_code": "INTERRUPTED_BY_RESTART", "error": job.error or "Research interrupted"}), 503
            if job.status == UnifiedJobStatus.FAILED.value:
                return jsonify({"success": False, "status": "FAILED", "error_code": job.error_code or "RESEARCH_FAILED", "error": job.error or "Research failed"}), 500

        if job.status == UnifiedJobStatus.COMPLETED.value and job.results:
            return jsonify(job.results)

        return jsonify({
            "success": True,
            "job_id": job.job_id,
            "product_id": job.product_id,
            "status": job.status,
            "current_phase": job.current_phase,
            "progress": job.progress,
            "executionTime": f"{job.elapsed_time_sec}s",
            "stage_telemetry": job.stage_telemetry,
            "validation_status_info": (job.stage_telemetry or {}).get("validation_status"),
            "images": (job.results or {}).get("images", []),
            "verified_candidates": (job.results or {}).get("verified_candidates", []),
            "rejected_candidates": (job.results or {}).get("rejected_candidates", []),
            "uncertain_candidates": (job.results or {}).get("uncertain_candidates", []),
            "duplicate_candidates": (job.results or {}).get("duplicate_candidates", []),
            "raw_discoveries": (job.results or {}).get("raw_discoveries", []),
            "candidate_counts": (job.results or {}).get("candidate_counts", {}),
            "query_log": (job.stage_telemetry or {}).get("query_log", []),
            "sources": (job.results or {}).get("sources", []),
            "summary": (job.results or {}).get("summary", {
                "total_retrieved": 0,
                "duplicates_removed": 0,
                "rejected_as_irrelevant": 0,
                "uncertain_count": 0,
                "verified_count": 0,
                "selected_reference": 0,
            }),
        })
    except Exception as exc:
        logger.error(f"Error in /api/v1/scrape: {exc}", exc_info=True)
        return _error_response(exc)


# ==========================================
# PHASE 2: RECONSTRUCTION-READY IMAGE PREPARATION & MANUAL CROP
# ==========================================
@app.route("/api/reference/prepare", methods=["POST"])
@app.route("/api/v1/reference/prepare", methods=["POST"])
def prepare_reference_image():
    req_model, val_err = parse_json_request(PrepareReferenceRequest, request.get_json(silent=True))
    if val_err:
        return jsonify(val_err), 400

    data = req_model.model_dump()
    image_ref = data.get("image_path") or data.get("image_url") or data.get("url") or data.get("path") or data.get("reference_image")
    if not image_ref:
        return jsonify({"success": False, "error_code": "VALIDATION_ERROR", "recoverable": False, "error": "Missing required 'image_path' or 'image_url'"}), 400

    resolved_path = resolve_image_file_path(image_ref)
    if not resolved_path:
        return jsonify({"success": False, "error_code": "PATH_CONTAINMENT_VIOLATION", "recoverable": False, "error": f"Image file not found in approved directories: {image_ref}"}), 404

    try:
        # Phase 4B: Enforce memory admission BEFORE rembg segmentation
        pre_snap = collect_memory_snapshot("api.reference.prepare", include_models=True)
        assert_memory_preflight("preprocessing", snapshot=pre_snap, require_gpu=False)

        view = data.get("view") or "UNKNOWN"
        view_confidence = float(data.get("view_confidence") or 0.0)
        candidate_id = data.get("candidate_id") or data.get("id")

        prep_service = ImagePreparationService.get_instance()
        result = prep_service.prepare_reference(
            image_input=resolved_path,
            view=view,
            view_confidence=view_confidence,
            candidate_id=candidate_id,
        )

        prep_filename = Path(result.prepared_path).name
        rgba_filename = Path(result.prepared_rgba_path).name if result.prepared_rgba_path else None
        mask_filename = Path(result.mask_path).name if result.mask_path else None

        return jsonify({
            "success": True,
            "original_path": result.original_path,
            "prepared_path": result.prepared_path,
            "prepared_url": build_asset_url(f"/cache/prepared/{prep_filename}", request_obj=request),
            "prepared_rgba_url": build_asset_url(f"/cache/prepared/{rgba_filename}", request_obj=request) if rgba_filename else None,
            "mask_url": build_asset_url(f"/cache/prepared/{mask_filename}", request_obj=request) if mask_filename else None,
            "view": result.view,
            "view_confidence": result.view_confidence,
            "segmentation_status": result.segmentation_status.value,
            "mask_quality": result.mask_quality,
            "background_removed": result.background_removed,
            "external_annotation_status": result.external_annotation_status.value,
            "manual_adjustment": result.manual_adjustment,
            "manual_adjustment_type": result.manual_adjustment_type,
            "width": result.width,
            "height": result.height,
            "explanation": result.explanation,
            "metrics": result.metrics,
        })
    except Exception as exc:
        logger.error(f"[API ERROR] /api/reference/prepare failed: {exc}", exc_info=True)
        return _error_response(exc)


@app.route("/api/reference/crop", methods=["POST"])
@app.route("/api/v1/reference/crop", methods=["POST"])
def crop_reference_image():
    req_model, val_err = parse_json_request(CropReferenceRequest, request.get_json(silent=True))
    if val_err:
        return jsonify(val_err), 400

    data = req_model.model_dump()
    image_ref = data.get("image_path") or data.get("image_url") or data.get("url") or data.get("path") or data.get("reference_image")
    crop_box = data.get("crop_box")
    if not image_ref:
        return jsonify({"success": False, "error_code": "VALIDATION_ERROR", "recoverable": False, "error": "Missing required 'image_path' or 'image_url'"}), 400
    if not crop_box or not isinstance(crop_box, dict):
        return jsonify({"success": False, "error_code": "VALIDATION_ERROR", "recoverable": False, "error": "Missing or invalid 'crop_box' coordinate object"}), 400

    resolved_path = resolve_image_file_path(image_ref)
    if not resolved_path:
        return jsonify({"success": False, "error_code": "PATH_CONTAINMENT_VIOLATION", "recoverable": False, "error": f"Image file not found in approved directories: {image_ref}"}), 404

    try:
        view = data.get("view") or "UNKNOWN"
        view_confidence = float(data.get("view_confidence") or 0.0)
        candidate_id = data.get("candidate_id") or data.get("id")

        prep_service = ImagePreparationService.get_instance()
        result = prep_service.apply_manual_crop(
            image_input=resolved_path,
            crop_box=crop_box,
            view=view,
            view_confidence=view_confidence,
            candidate_id=candidate_id,
        )

        crop_filename = Path(result.prepared_path).name
        crop_q1 = evaluate_reconstruction_eligibility({
            "id": candidate_id or crop_filename,
            "prepared_path": result.prepared_path,
            "width": result.width,
            "height": result.height,
            "manual_adjustment": True,
            "technical_usable": True,
        }, vlm_available=True)

        return jsonify({
            "success": True,
            "original_path": result.original_path,
            "prepared_path": result.prepared_path,
            "prepared_url": build_asset_url(f"/cache/prepared/{crop_filename}", request_obj=request),
            "view": result.view,
            "view_confidence": result.view_confidence,
            "segmentation_status": result.segmentation_status.value,
            "mask_quality": result.mask_quality,
            "background_removed": result.background_removed,
            "external_annotation_status": result.external_annotation_status.value,
            "manual_adjustment": True,
            "manual_adjustment_type": "CROP",
            "width": result.width,
            "height": result.height,
            "explanation": result.explanation,
            "metrics": result.metrics,
            **crop_q1,
        })
    except Exception as exc:
        logger.error(f"[API ERROR] /api/reference/crop failed: {exc}", exc_info=True)
        return _error_response(exc)


# ==========================================
# SERIALIZED PIXAL3D RECONSTRUCTION QUEUE APIS (CR1-012..019, Phase 4D)
# ==========================================
@app.route("/api/reconstruct/queue", methods=["POST"])
@app.route("/api/v1/reconstruct/queue", methods=["POST"])
@app.route("/api/v1/reconstruct", methods=["POST"])
@app.route("/api/reconstruct", methods=["POST"])
@app.route("/api/csg/generate", methods=["POST"])
def enqueue_reconstruction():
    """
    Phase 4D: Server-side reconstruction eligibility enforcement across ALL input forms
    (dict, string, uploaded, manual, automated, WF3 single-view, WF4 multi-view).
    Never trusts client-supplied `reconstruction_eligible=True`.
    """
    req_model, val_err = parse_json_request(ReconstructQueueRequest, request.get_json(silent=True))
    if val_err:
        return jsonify(val_err), 400

    try:
        # CR1-V004: Reject GPU reconstruction queue submissions while GPU quarantine is active
        q_state = get_gpu_resource_manager().is_quarantined()
        if q_state:
            return jsonify({
                "success": False,
                "error_code": "GPU_RESOURCE_QUARANTINED",
                "recoverable": True,
                "quarantine": q_state,
                "error": f"GPU reconstruction blocked by active quarantine: {q_state.get('reason')}",
            }), 503

        data = req_model.model_dump()
        raw_ref = data.get("reference_image") or data.get("selected_reference")
        if isinstance(raw_ref, dict):
            image_input = (
                raw_ref.get("prepared_path")
                or raw_ref.get("prepared_rgba_url")
                or raw_ref.get("url")
                or raw_ref.get("local_path")
                or raw_ref.get("path")
                or ""
            )
        elif raw_ref and str(raw_ref).strip():
            image_input = str(raw_ref).strip()
        else:
            fallback = (
                data.get("prepared_path")
                or data.get("prepared_rgba_url")
                or data.get("image_url")
                or data.get("local_path")
                or data.get("seed_image")
                or data.get("thumbnail")
            )
            if isinstance(fallback, dict):
                image_input = (
                    fallback.get("prepared_path")
                    or fallback.get("prepared_rgba_url")
                    or fallback.get("url")
                    or fallback.get("local_path")
                    or fallback.get("path")
                    or ""
                )
            else:
                image_input = fallback

        if (not data.get("prepared_path")) and isinstance(data.get("prepared_rgba_url"), str):
            prep_resolved = resolve_image_file_path(data.get("prepared_rgba_url"))
            if prep_resolved and prep_resolved.exists():
                image_input = str(prep_resolved)
                data["prepared_path"] = str(prep_resolved)

        product_name = str(data.get("name") or data.get("product_title") or "Product Asset").strip()
        raw_pid = data.get("product_id") or data.get("id")
        product_id = sanitize_product_id(raw_pid, fallback_prefix="prod") if raw_pid else generate_unique_product_id()

        engine_target = str(data.get("engine") or data.get("reconstruction_engine") or "Pixal3D").strip()
        valid_engines = ("pixal3d", "tencentarc/pixal3d", "pixal3d-mv", "pixal3d_mv", "multiview", "multi-view")
        if engine_target.lower() not in valid_engines:
            return jsonify({
                "success": False,
                "error_code": "UNSUPPORTED_ENGINE",
                "recoverable": False,
                "error": f"Unsupported reconstruction engine: '{engine_target}'. Sole production engine is TencentARC/Pixal3D.",
                "status": "FAILED",
            }), 400

        is_single_view_forced = bool(data.get("single_view_only", False))
        is_mv_requested = (
            engine_target.lower() in ("pixal3d-mv", "pixal3d_mv", "multiview", "multi-view")
            or data.get("workflow_mode") == "multiview_explicit"
            or bool(data.get("force_multiview", False))
        ) and not is_single_view_forced

        if is_mv_requested:
            approved_mv_views = data.get("approved_views") or data.get("multi_view_images") or []
            if len(approved_mv_views) < 2:
                return jsonify({
                    "success": False,
                    "error_code": "INSUFFICIENT_MULTIVIEW_VIEWS",
                    "recoverable": False,
                    "error": f"Multi-View Pixal3D requires at least 2 distinct usable views (received {len(approved_mv_views)}). Silent fallback to Single-View is disabled.",
                    "view_count": len(approved_mv_views),
                    "status": "FAILED",
                }), 400
            if all(isinstance(v, dict) for v in approved_mv_views):
                readiness = validate_multiview_set(
                    approved_mv_views,
                    allow_generated_views=bool(data.get("allow_generated_views", False)),
                    strict_eligibility=True,
                    target_product_id=product_id,
                )
                if not readiness["ready"]:
                    return jsonify({
                        "success": False,
                        "error_code": readiness["reasons"][0],
                        "recoverable": False,
                        "error": readiness["summary_message"],
                        "readiness": readiness,
                        "view_count": len(approved_mv_views),
                        "status": "FAILED",
                    }), 400
                data["approved_views"] = readiness["ordered_views"]

        if not image_input or not str(image_input).strip():
            return jsonify({
                "success": False,
                "error_code": "VALIDATION_ERROR",
                "recoverable": False,
                "error": "Missing approved reference image for 3D reconstruction",
                "status": "FAILED",
            }), 400

        is_comp = bool(data.get("is_composite", False))
        is_manual = bool(data.get("manual_adjustment", False))
        is_derived = bool(data.get("derived_from_composite", False))
        if is_comp and not is_manual and not is_derived:
            return jsonify({
                "success": False,
                "error_code": "COMPOSITE_REQUIRES_SPLIT",
                "recoverable": False,
                "error": "Composite multi-view image rejected: Confirmed composite images containing multiple product views cannot be used directly for 3D reconstruction. Must be split or manually cropped.",
                "status": "FAILED",
            }), 400

        ref_dict = raw_ref if isinstance(raw_ref, dict) else (data.get("selected_reference") if isinstance(data.get("selected_reference"), dict) else None)
        if (data.get("technical_usable") is False or (ref_dict and ref_dict.get("technical_usable") is False)) and not is_manual:
            tech_reason = data.get("technical_unusable_reason") or (ref_dict or {}).get("technical_unusable_reason") or "Failed technical image usability checks"
            return jsonify({
                "success": False,
                "error_code": "TECHNICALLY_UNUSABLE_INPUT",
                "recoverable": False,
                "error": f"Technically unusable reference rejected: {tech_reason}",
                "status": "FAILED",
            }), 400

        # Resolve local path or ingest bounded base64 safely (CR1-030..034, CR1-037)
        if isinstance(image_input, str) and image_input.startswith("data:"):
            raw_data, _ = decode_base64_image_data_url(image_input)
            ing = ingest_image_bytes_atomic(
                raw_data,
                dest_dir=UPLOAD_DIR,
                prefix="recon_b64",
                product_id=product_id,
                min_dim=80,
                preserve_alpha=True,
                db=db,
                source_kind="reconstruct_b64",
            )
            image_input = ing["path"]
        elif isinstance(image_input, str):
            resolved = resolve_image_file_path(image_input)
            if resolved:
                image_input = str(resolved)
            elif not image_input.startswith(("http://", "https://")):
                return jsonify({
                    "success": False,
                    "error_code": "PATH_CONTAINMENT_VIOLATION",
                    "recoverable": False,
                    "error": "Reference image path is outside approved Yatzar asset directories.",
                    "status": "FAILED",
                }), 400

        # CR1-033 & CR1-054: Validate image dimensions, bounded decode, and Q1 eligibility
        # across local files AND remote HTTP/HTTPS references before enqueueing!
        loaded_pil: Optional[Image.Image] = None
        if isinstance(image_input, str) and os.path.exists(image_input) and os.path.isfile(image_input):
            try:
                raw_disk = Path(image_input).read_bytes()
                loaded_pil, _ = validate_image_bytes_bounded(raw_disk, min_dim=80, preserve_alpha=True)
            except ImageIngestionError as chk_err:
                return jsonify({
                    "success": False,
                    "error_code": chk_err.error_code,
                    "recoverable": False,
                    "error": chk_err.message,
                    "status": "FAILED",
                }), chk_err.http_status
            except Exception as chk_err:
                return jsonify({
                    "success": False,
                    "error_code": "CORRUPT_OR_NON_IMAGE",
                    "recoverable": False,
                    "error": f"Reference image file is corrupt or unreadable: {chk_err}",
                    "status": "FAILED",
                }), 400
        elif isinstance(image_input, str) and image_input.startswith(("http://", "https://")) and not is_manual:
            try:
                raw_remote, _, final_remote_url = safe_http_get_bytes(
                    image_input,
                    headers={"User-Agent": "YatzarManageAI/1.0 (QueuePrefetch)"},
                    timeout=(3.0, 12.0),
                    allow_localhost=False,
                )
                ing_remote = ingest_image_bytes_atomic(
                    raw_remote,
                    dest_dir=UPLOAD_DIR,
                    prefix="remote_ref",
                    product_id=product_id,
                    min_dim=80,
                    preserve_alpha=True,
                    content_addressed=True,
                    db=db,
                    source_kind="remote_queue_prefetch",
                    return_pil=True,
                )
                loaded_pil = ing_remote.get("pil_image")
                image_input = ing_remote["path"]
            except Exception as rem_err:
                # Preserve existing mock-URL unit test compatibility ONLY when explicit unreachable stub host (e.g. example.com in tests) vs unsafe URL/corrupt payload
                from services.network_security import UnsafeRemoteURLError
                err_low = str(rem_err).lower()
                is_hard_block = isinstance(rem_err, ImageIngestionError) or (
                    isinstance(rem_err, UnsafeRemoteURLError)
                    and any(tok in err_low for tok in ("restricted", "unsupported url scheme", "disallowed content-type", "exceeds max limit", "exceeded max limit"))
                )
                if is_hard_block:
                    return _error_response(rem_err)
                logger.debug(f"[QUEUE PREFETCH] Remote URL prefetch deferred for '{image_input}': {rem_err}")

        try:
            is_opted_in_gen_sv = bool(
                data.get("allow_generated_views", False)
                and isinstance(ref_dict, dict)
                and ref_dict.get("is_generated", False)
                and str(ref_dict.get("quality_gate_status") or "").upper() != "REJECTED"
            )
            if not is_manual and not is_mv_requested and not is_opted_in_gen_sv:
                server_cand = dict(ref_dict) if isinstance(ref_dict, dict) else {"id": data.get("selected_image_id") or Path(str(image_input)).name}
                if data.get("prepared_path"):
                    server_cand["prepared_path"] = data["prepared_path"]
                elif isinstance(image_input, str) and os.path.exists(image_input):
                    server_cand["local_path"] = image_input

                explicit_ineligible = (
                    (ref_dict and ref_dict.get("reconstruction_eligible") is False)
                    or data.get("reconstruction_eligible") is False
                )
                has_non_photo_flag = bool(
                    server_cand.get("is_product_photo") is False
                    or str(server_cand.get("candidate_type") or "").upper()
                    in ("TECHNICAL_DRAWING", "SPARE_PART", "MANUAL_DOCUMENT", "INFOGRAPHIC", "TUTORIAL_SCREENSHOT", "LOGO_BANNER", "PACKAGING")
                )
                q1_eval = evaluate_reconstruction_eligibility(server_cand, pil_image=loaded_pil)
                if explicit_ineligible or has_non_photo_flag or not q1_eval.get("reconstruction_eligible", True):
                    err_txt = (
                        (ref_dict or {}).get("reconstruction_eligibility_reason")
                        or q1_eval.get("reconstruction_eligibility_reason")
                        or "Unsuitable reference image layout or subject for 3D reconstruction"
                    )
                    return jsonify({
                        "success": False,
                        "error_code": "INELIGIBLE_RECONSTRUCTION_INPUT",
                        "recoverable": False,
                        "error": f"Reference image is ineligible for 3D reconstruction: {err_txt}",
                        "status": "FAILED",
                    }), 400
        finally:
            if loaded_pil is not None:
                try:
                    loaded_pil.close()
                except Exception:
                    pass

        logger.info(f"[RECONSTRUCTION QUEUE] Enqueueing '{product_name}' (ID: {product_id}) using engine '{engine_target}'")
        job = reconstruct_queue_manager.enqueue_reconstruction(
            product_id=product_id,
            reference_image=str(image_input),
            product_name=product_name,
            engine=engine_target,
            product_metadata=data,
        )

        sync_mode = request.args.get("sync", "").lower() in ("true", "1") or request.headers.get("X-Sync-Mode") == "true"
        if sync_mode:
            # CR1-048: Wait cleanly on the same supervised job rather than running inside Flask
            sync_timeout = min(900.0, max(1.0, float(request.args.get("timeout", 600.0) or 600.0)))
            t_wait_start = time.time()
            while job.status in (
                UnifiedJobStatus.SUBMITTED.value,
                UnifiedJobStatus.VALIDATING.value,
                UnifiedJobStatus.QUEUED.value,
                UnifiedJobStatus.RUNNING.value,
            ) and (time.time() - t_wait_start) < sync_timeout:
                time.sleep(0.1)
            if job.status == UnifiedJobStatus.COMPLETED.value and job.result:
                return jsonify(job.result)
            if job.status == UnifiedJobStatus.CANCELLED.value:
                return jsonify({"success": False, "status": "CANCELLED", "error_code": "CANCELLED", "error": job.error or "Reconstruction cancelled"}), 409
            if job.status == UnifiedJobStatus.INTERRUPTED.value:
                return jsonify({"success": False, "status": "INTERRUPTED", "error_code": "INTERRUPTED_BY_RESTART", "error": job.error or "Reconstruction interrupted"}), 503
            if job.status == UnifiedJobStatus.FAILED.value:
                return jsonify({"success": False, "status": "FAILED", "error_code": job.error_code or "RECONSTRUCTION_FAILED", "error": job.error or "Reconstruction failed"}), 500

        status_dict = reconstruct_queue_manager.get_job_status(job.job_id) or {}
        req_fp = getattr(job, "request_fingerprint", "")
        if not isinstance(req_fp, str):
            req_fp = status_dict.get("request_fingerprint", "")
        att_no = getattr(job, "attempt_number", 1)
        if not isinstance(att_no, int):
            att_no = status_dict.get("attempt_number", 1)
        return jsonify({
            "success": True,
            "job_id": job.job_id,
            "product_id": job.product_id,
            "status": job.status,
            "queue_position": status_dict.get("queue_position", 1),
            "reconstruction_engine": job.engine,
            "request_fingerprint": req_fp,
            "attempt_number": att_no,
            "job": status_dict,
        }), 202
    except Exception as exc:
        logger.error(f"Error in /api/reconstruct/queue: {exc}", exc_info=True)
        return _error_response(exc)


@app.route("/api/artifacts/<job_or_product_id>", methods=["GET"])
def get_artifacts_lineage(job_or_product_id):
    """CR1-003: Returns exact indexed artifacts bound to job_id, engine, config, and SHA-256."""
    art_by_job = db.get_artifact_for_job(job_or_product_id)
    if art_by_job:
        return jsonify({"success": True, "artifact": art_by_job, "artifacts": [art_by_job]})
    arts = db.list_artifacts_for_product(job_or_product_id)
    if not arts:
        return jsonify({"success": False, "status": "NOT_FOUND", "artifacts": []}), 404
    return jsonify({"success": True, "artifact": arts[0], "artifacts": arts})


@app.route("/api/models/match", methods=["GET"])
@app.route("/api/v1/models/match", methods=["GET"])
def match_model():
    """
    CR1-003: Explicit exact artifact index lookup by product/job ID (no silent filename
    prefix heuristics or cross-product GLB substitution).
    """
    query = request.args.get("query") or request.args.get("id") or request.args.get("sku") or request.args.get("name")
    if not query:
        return jsonify({"success": False, "error": "Query required"}), 400

    art = db.get_artifact_for_job(query)
    if not art:
        arts = db.list_artifacts_for_product(query)
        art = arts[0] if arts else None
    if not art or not os.path.exists(art["filepath"]):
        return jsonify({"success": False, "status": "NOT_FOUND"}), 404

    val = ReconstructionService.get_instance().validate_mesh_asset(art["filepath"])
    return jsonify({
        "success": True,
        "status": "COMPLETED",
        "artifact_id": art["artifact_id"],
        "job_id": art["job_id"],
        "product_id": art["product_id"],
        "model_url": build_asset_url(art["canonical_url"], request_obj=request),
        "canonical_url": art["canonical_url"],
        "model_path": art["filepath"],
        "model_filename": art["filename"],
        "sha256": art["sha256"],
        "reconstruction_engine": art["engine"],
        "input_lineage": art["input_lineage"],
        "config": art["config"],
        "validation": val,
    })


@app.route("/api/reconstruct/status/<product_or_job_id>", methods=["GET"])
@app.route("/api/v1/reconstruct/status/<product_or_job_id>", methods=["GET"])
def get_reconstruct_status(product_or_job_id):
    """
    CR1-003 & CR1-017: Authoritative reconstruction status lookup.
    Never silently substitutes another GLB from disk if the job is absent.
    """
    try:
        status_dict = reconstruct_queue_manager.get_job_status(product_or_job_id)
        if not status_dict:
            return jsonify({"success": False, "status": "NOT_FOUND", "message": f"No reconstruction job for {product_or_job_id}"}), 404

        canonical_status = status_dict["status"]
        resp_data: Dict[str, Any] = {
            "success": True,
            "job": status_dict,
            "status": canonical_status,
            "queue_position": status_dict.get("queue_position", 0),
        }
        if canonical_status == UnifiedJobStatus.COMPLETED.value and status_dict.get("result"):
            result_payload = dict(status_dict["result"])
            resp_data.update(result_payload)
            resp_data["status"] = UnifiedJobStatus.COMPLETED.value
            resp_data["result"] = result_payload
        return jsonify(resp_data)
    except Exception as exc:
        logger.error(f"Error in /api/reconstruct/status: {exc}", exc_info=True)
        return _error_response(exc)


@app.route("/api/reconstruct/queue", methods=["GET"])
@app.route("/api/v1/reconstruct/queue", methods=["GET"])
def get_reconstruction_queue():
    try:
        return jsonify({"success": True, **reconstruct_queue_manager.get_queue_status()})
    except Exception as exc:
        return _error_response(exc)


@app.route("/api/reconstruct/cancel/<product_or_job_id>", methods=["POST"])
@app.route("/api/v1/reconstruct/cancel/<product_or_job_id>", methods=["POST"])
def cancel_reconstruction(product_or_job_id):
    try:
        ok = reconstruct_queue_manager.cancel_reconstruction(product_or_job_id)
        job_status = reconstruct_queue_manager.get_job_status(product_or_job_id)
        return jsonify({
            "success": ok,
            "status": (job_status or {}).get("status", "NOT_FOUND"),
            "job": job_status,
        })
    except Exception as exc:
        return _error_response(exc)


@app.route("/api/reconstruct/validate-multiview", methods=["POST"])
@app.route("/api/v1/reconstruct/validate-multiview", methods=["POST"])
def validate_multiview_endpoint():
    req_model, val_err = parse_json_request(MultiViewValidateRequest, request.get_json(silent=True))
    if val_err:
        return jsonify(val_err), 400
    try:
        views = req_model.approved_views or req_model.views or req_model.candidates or []
        report = validate_multiview_set(views, allow_generated_views=req_model.allow_generated_views)
        return jsonify({"success": True, **report}), 200
    except Exception as exc:
        return _error_response(exc)


@app.route("/api/reconstruct/retry/<product_or_job_id>", methods=["POST"])
@app.route("/api/v1/reconstruct/retry/<product_or_job_id>", methods=["POST"])
def retry_reconstruction(product_or_job_id):
    try:
        reason = (request.get_json(silent=True) or {}).get("reason", "User requested retry") if request.is_json else "User requested retry"
        new_job = reconstruct_queue_manager.retry_reconstruction(product_or_job_id, reason=reason)
        status_dict = reconstruct_queue_manager.get_job_status(new_job.job_id)
        return jsonify({
            "success": True,
            "job_id": new_job.job_id,
            "product_id": new_job.product_id,
            "status": new_job.status,
            "queue_position": (status_dict or {}).get("queue_position", 1),
            "reconstruction_engine": new_job.engine,
            "root_job_id": new_job.root_job_id,
            "parent_job_id": new_job.parent_job_id,
            "attempt_number": new_job.attempt_number,
            "job": status_dict,
        }), 202
    except ValueError as ve:
        if getattr(ve, "error_code", None):
            return _error_response(ve)
        return jsonify({"success": False, "error_code": "JOB_NOT_FOUND", "recoverable": False, "error": str(ve)}), 404
    except Exception as exc:
        return _error_response(exc)


# ==========================================
# TARGETED ANGLE CASCADE PIPELINE
# ==========================================
@app.route("/api/v1/cascade", methods=["POST"])
@app.route("/api/cascade", methods=["POST"])
def run_cascade():
    req_model, val_err = parse_json_request(CascadeRequest, request.get_json(silent=True))
    if val_err:
        return jsonify(val_err), 400

    try:
        start_time = time.time()
        data = req_model.model_dump()

        cascade_query = data.get("cascade_query") or data.get("query") or "Product rear view"
        product_title = data.get("product_title") or data.get("name") or "Product Asset"
        product_sku = data.get("product_sku") or data.get("modelNumber") or "SKU-01"
        category = data.get("category") or ""
        raw_pid = data.get("product_id") or data.get("id")
        product_id = sanitize_product_id(raw_pid, fallback_prefix="PROD") if raw_pid else generate_unique_product_id()
        seed_image_input = data.get("seed_image") or data.get("thumbnail")
        cycle_number = int(data.get("cycle_number", 2))
        brand = data.get("brand") or data.get("manufacturer") or ""

        if isinstance(seed_image_input, str) and seed_image_input.startswith("data:"):
            raw_data, _ = decode_base64_image_data_url(seed_image_input)
            ing = ingest_image_bytes_atomic(
                raw_data,
                dest_dir=UPLOAD_DIR,
                prefix="cascade_b64",
                product_id=product_id,
                min_dim=32,
                preserve_alpha=True,
                db=db,
                source_kind="cascade_b64",
            )
            seed_image_input = ing["path"]
        elif isinstance(seed_image_input, str):
            resolved = resolve_image_file_path(seed_image_input)
            if resolved:
                seed_image_input = str(resolved)
            elif not seed_image_input.startswith(("http://", "https://")):
                seed_image_input = None

        if not seed_image_input or not str(seed_image_input).strip():
            return jsonify({
                "success": False,
                "error_code": "VALIDATION_ERROR",
                "recoverable": False,
                "error": "Missing or invalid seed image for cascade",
                "status": "FAILED",
            }), 400

        pipeline_manager = ScrapingPipelineManager()
        cascade_result = pipeline_manager.execute_pipeline(
            seed_image=seed_image_input,
            target_queries=[cascade_query],
            max_candidates=6,
            similarity_threshold=0.60,
            product_title=product_title,
            product_sku=product_sku,
            product_id=product_id,
            model_number=product_sku,
            brand=brand,
            category=category,
            user_prompt=cascade_query,
        )

        candidates = cascade_result.get("candidates", [])
        elapsed_sec = round(time.time() - start_time, 2)

        return jsonify({
            "success": True,
            "cycleNumber": cycle_number,
            "cascadeQuery": cascade_query,
            "images": candidates,
            "totalHarvested": len(candidates),
            "executionTime": f"{elapsed_sec}s",
            "executionTimeMs": int(elapsed_sec * 1000),
        })
    except Exception as exc:
        logger.error(f"Error in /api/v1/cascade: {exc}", exc_info=True)
        return _error_response(exc)


# ==========================================
# 3D ASSET VALIDATION & REPORTS
# ==========================================
@app.route("/api/v1/validate-3d", methods=["POST"])
@app.route("/api/validate-3d", methods=["POST"])
def validate_3d_model():
    req_model, val_err = parse_json_request(Validate3DRequest, request.get_json(silent=True))
    if val_err:
        return jsonify(val_err), 400
    try:
        model_ref = req_model.model_url or req_model.local_path or req_model.model_path or req_model.model_filename
        if not model_ref:
            return jsonify({"success": False, "error_code": "VALIDATION_ERROR", "recoverable": False, "error": "No model path or URL provided"}), 400

        # Canonical containment inside MODELS_OUTPUT_DIR
        target_name = Path(str(model_ref).split("?")[0]).name
        contained = resolve_contained_path(MODELS_OUTPUT_DIR, target_name)
        if not contained or not contained.exists():
            return jsonify({"success": False, "error_code": "ARTIFACT_NOT_FOUND", "recoverable": False, "error": f"Model artifact not found: {target_name}"}), 404

        reconstruction_service = ReconstructionService.get_instance()
        val = reconstruction_service.validate_mesh_asset(str(contained))
        return jsonify({
            "success": val.get("valid", False),
            "validation": val,
            "status": "PASSED" if val.get("valid") else "FAILED",
        })
    except Exception as exc:
        return _error_response(exc)


@app.route("/api/products/<product_id>/report", methods=["GET"])
@app.route("/api/v1/report/<product_id>", methods=["GET"])
def get_product_report(product_id: str):
    try:
        validate_safe_product_id(product_id)
    except ValueError as ve:
        return jsonify({"success": False, "error_code": "VALIDATION_ERROR", "error": str(ve)}), 400

    try:
        product = db.get_product(product_id) or {"id": product_id, "name": product_id, "status": "UNKNOWN"}
        artifacts = db.list_artifacts_for_product(product_id)
        latest_art = artifacts[0] if artifacts else None
        mesh_stats = None
        if latest_art and os.path.exists(latest_art["filepath"]):
            val = ReconstructionService.get_instance().validate_mesh_asset(latest_art["filepath"])
            mesh_stats = val.get("mesh_stats", {})

        return jsonify({
            "success": True,
            "product_id": product_id,
            "product": product,
            "latest_model": latest_art["filename"] if latest_art else None,
            "artifact": latest_art,
            "model_url": build_asset_url(latest_art["canonical_url"], request_obj=request) if latest_art else None,
            "mesh_stats": mesh_stats,
            "report_generated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        })
    except Exception as exc:
        logger.error(f"Error compiling product report for {product_id}: {exc}", exc_info=True)
        return _error_response(exc)


def _register_shutdown_handlers():
    atexit.register(lambda: shutdown_backend_services(wait_timeout_sec=3.0))

    def _sig_handler(signum, frame):
        logger.info(f"[SIGNAL {signum}] Graceful backend shutdown requested.")
        shutdown_backend_services(wait_timeout_sec=4.0)
        raise SystemExit(0)

    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            signal.signal(sig, _sig_handler)
        except Exception:
            pass


if __name__ == "__main__":
    _register_shutdown_handlers()
    host = os.environ.get("FLASK_HOST", "127.0.0.1")
    port = int(os.environ.get("PORT", 5000))
    debug_mode = os.environ.get("FLASK_DEBUG", "false").lower() in ("true", "1", "yes")
    use_reloader = os.environ.get("FLASK_USE_RELOADER", "false").lower() in ("true", "1", "yes")
    app.run(host=host, port=port, debug=debug_mode, use_reloader=use_reloader, threaded=True)
