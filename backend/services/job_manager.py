"""
Unified Persistent Background Job & Supervised GPU Execution Manager
====================================================================
(CR1-003, CR1-004, CR1-011..019, Phase 4B, Phase 4F)

Architecture:
1. Unified Job Lifecycle (SUBMITTED -> VALIDATING -> QUEUED -> RUNNING -> terminal):
   - Canonical terminal states: COMPLETED, FAILED, CANCELLED, INTERRUPTED.
   - Explicit LEGAL_TRANSITIONS state machine synchronized via per-manager RLocks
     and persisted atomically to SQLite (YatzarDatabase).
   - Startup recovery transitions any persisted non-terminal job whose worker PID
     does not survive process restart directly to INTERRUPTED.

2. Managers sharing Authoritative GPUResourceManager & Subprocess Supervision:
   - ResearchJobManager: multi-worker ThreadPoolExecutor (max_workers=4)
   - GenerationJobManager: async Zero123++ novel view synthesis queue (GPU-leased child process)
   - ReconstructionQueueManager: serialized Pixal3D SV & MV queue (GPU-leased child process)
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import threading
import time
import uuid
from concurrent.futures import Future, ThreadPoolExecutor, wait as futures_wait
from enum import Enum
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Set
from unittest.mock import NonCallableMock

logger = logging.getLogger(__name__)

MAX_IN_MEMORY_JOBS = max(20, int(os.environ.get("YATZAR_MAX_IN_MEMORY_JOBS", "200")))

try:
    from services.database import ArtifactValidationError, PersistenceError, YatzarDatabase
    from services.gpu_resource_manager import GPUQuarantinedError, get_gpu_resource_manager
    from services.memory_diagnostics import (
        InsufficientMemoryError,
        assert_memory_preflight,
        classify_error,
        collect_emergency_memory_snapshot,
        get_device_telemetry,
        log_memory_snapshot,
    )
    from services.reconstruction_service import MODELS_OUTPUT_DIR, ReconstructionService
    from services.scraper_service import ScrapingPipelineManager
    from services.url_utils import JOBS_CACHE_DIR, build_asset_url, sanitize_product_id
    from services.vlm_viewpoint_service import VLMViewpointClassifier
    from services.worker_runner import (
        WORKER_RUNTIME_DIR,
        _atomic_write_json,
        get_python_executable,
        run_supervised_subprocess,
        terminate_process_tree,
    )
except ImportError:
    from backend.services.database import ArtifactValidationError, PersistenceError, YatzarDatabase
    from backend.services.gpu_resource_manager import GPUQuarantinedError, get_gpu_resource_manager
    from backend.services.memory_diagnostics import (
        InsufficientMemoryError,
        assert_memory_preflight,
        classify_error,
        collect_emergency_memory_snapshot,
        get_device_telemetry,
        log_memory_snapshot,
    )
    from backend.services.reconstruction_service import MODELS_OUTPUT_DIR, ReconstructionService
    from backend.services.scraper_service import ScrapingPipelineManager
    from backend.services.url_utils import JOBS_CACHE_DIR, build_asset_url, sanitize_product_id
    from backend.services.vlm_viewpoint_service import VLMViewpointClassifier
    from backend.services.worker_runner import (
        WORKER_RUNTIME_DIR,
        _atomic_write_json,
        get_python_executable,
        run_supervised_subprocess,
        terminate_process_tree,
    )


class ResearchWorkerBusyError(RuntimeError):
    """CR1-V001: Raised when a superseded research worker has not yet terminated cleanly."""

    error_code = "SUPERSEDED_WORKER_STILL_ACTIVE"
    recoverable = True


class InvalidStateTransitionError(ValueError):
    """Raised when code attempts an illegal job lifecycle transition."""

    def __init__(self, current_state: str, target_state: str, job_id: str = ""):
        self.error_code = "INVALID_STATE_TRANSITION"
        super().__init__(
            f"Illegal job state transition '{current_state}' -> '{target_state}' for job '{job_id}'"
        )


class UnifiedJobStatus(str, Enum):
    SUBMITTED = "SUBMITTED"
    VALIDATING = "VALIDATING"
    QUEUED = "QUEUED"
    RUNNING = "RUNNING"
    COMPLETED = "COMPLETED"
    FAILED = "FAILED"
    CANCELLED = "CANCELLED"
    INTERRUPTED = "INTERRUPTED"


# Explicit state machine contract
LEGAL_TRANSITIONS: Dict[str, Set[str]] = {
    UnifiedJobStatus.SUBMITTED.value: {
        UnifiedJobStatus.VALIDATING.value,
        UnifiedJobStatus.QUEUED.value,
        UnifiedJobStatus.FAILED.value,
        UnifiedJobStatus.CANCELLED.value,
        UnifiedJobStatus.INTERRUPTED.value,
    },
    UnifiedJobStatus.VALIDATING.value: {
        UnifiedJobStatus.QUEUED.value,
        UnifiedJobStatus.RUNNING.value,
        UnifiedJobStatus.FAILED.value,
        UnifiedJobStatus.CANCELLED.value,
        UnifiedJobStatus.INTERRUPTED.value,
    },
    UnifiedJobStatus.QUEUED.value: {
        UnifiedJobStatus.RUNNING.value,
        UnifiedJobStatus.FAILED.value,
        UnifiedJobStatus.CANCELLED.value,
        UnifiedJobStatus.INTERRUPTED.value,
    },
    UnifiedJobStatus.RUNNING.value: {
        UnifiedJobStatus.COMPLETED.value,
        UnifiedJobStatus.FAILED.value,
        UnifiedJobStatus.CANCELLED.value,
        UnifiedJobStatus.INTERRUPTED.value,
    },
    UnifiedJobStatus.COMPLETED.value: set(),
    UnifiedJobStatus.FAILED.value: set(),
    UnifiedJobStatus.CANCELLED.value: set(),
    UnifiedJobStatus.INTERRUPTED.value: set(),
}

ACTIVE_JOB_STATES: Set[str] = {
    UnifiedJobStatus.SUBMITTED.value,
    UnifiedJobStatus.VALIDATING.value,
    UnifiedJobStatus.QUEUED.value,
    UnifiedJobStatus.RUNNING.value,
}

TERMINAL_JOB_STATES: Set[str] = {
    UnifiedJobStatus.COMPLETED.value,
    UnifiedJobStatus.FAILED.value,
    UnifiedJobStatus.CANCELLED.value,
    UnifiedJobStatus.INTERRUPTED.value,
}

# Backward-compatible enum aliases
JobStatus = UnifiedJobStatus
ReconstructionStatus = UnifiedJobStatus


def _normalize_loaded_status(raw_status: Optional[str]) -> str:
    st = str(raw_status or UnifiedJobStatus.FAILED.value).strip().upper()
    if st == "RECONSTRUCTING":
        return UnifiedJobStatus.RUNNING.value
    if st in LEGAL_TRANSITIONS:
        return st
    return UnifiedJobStatus.FAILED.value


def validate_state_transition(current_status: str, next_status: str, job_id: str = "") -> str:
    cur = _normalize_loaded_status(current_status)
    nxt = _normalize_loaded_status(next_status)
    if cur == nxt:
        return nxt
    allowed = LEGAL_TRANSITIONS.get(cur, set())
    if nxt not in allowed:
        raise InvalidStateTransitionError(cur, nxt, job_id=job_id)
    return nxt


def _is_mocked_object(obj: Any) -> bool:
    return isinstance(obj, NonCallableMock) or type(obj).__name__ in ("MagicMock", "Mock", "AsyncMock")


def _should_use_subprocess_worker(
    service_cls: Any = None,
    method_name: Optional[str] = None,
    service_instance: Any = None,
) -> bool:
    if str(os.environ.get("YATZAR_USE_SUBPROCESS_WORKERS", "true") or "true").strip().lower() not in (
        "1",
        "true",
        "yes",
    ):
        return False
    if service_cls is not None:
        if _is_mocked_object(service_cls) or _is_mocked_object(getattr(service_cls, "get_instance", None)):
            return False
        inst = getattr(service_cls, "_instance", None)
        if _is_mocked_object(inst):
            return False
        if method_name and _is_mocked_object(getattr(service_cls, method_name, None)):
            return False
        if inst is not None and method_name and _is_mocked_object(getattr(inst, method_name, None)):
            return False
    if service_instance is not None:
        if _is_mocked_object(service_instance):
            return False
        if method_name and _is_mocked_object(getattr(service_instance, method_name, None)):
            return False
    return True


def compute_request_fingerprint(
    *,
    job_kind: str,
    product_id: str,
    reference_image: str = "",
    engine: str = "",
    product_metadata: Optional[Dict[str, Any]] = None,
) -> str:
    """
    CR1-012 / CR1-041: Computes a deterministic SHA-256 fingerprint across all
    execution-relevant inputs (distinct canonical shapes for research vs generation/reconstruction).
    """
    meta = product_metadata or {}
    if job_kind == "research":
        seed_ref = str(
            reference_image
            or meta.get("seed_image")
            or meta.get("thumbnail")
            or meta.get("image")
            or ""
        )
        seed_sig = seed_ref
        if seed_ref and os.path.exists(seed_ref) and os.path.isfile(seed_ref):
            try:
                with open(seed_ref, "rb") as sf:
                    seed_sig = f"sha256:{hashlib.sha256(sf.read()).hexdigest()[:16]}"
            except Exception:
                seed_sig = seed_ref
        canonical = {
            "job_kind": "research",
            "product_id": str(product_id),
            "name": str(meta.get("name") or meta.get("product_title") or ""),
            "brand": str(meta.get("brand") or meta.get("manufacturer") or ""),
            "model_number": str(meta.get("modelNumber") or meta.get("model_number") or ""),
            "article_number": str(meta.get("articleNumber") or meta.get("article_number") or ""),
            "part_number": str(meta.get("partNumber") or meta.get("part_number") or ""),
            "sku": str(meta.get("product_sku") or meta.get("sku") or ""),
            "category": str(meta.get("category") or ""),
            "prompt": str(meta.get("prompt") or meta.get("user_prompt") or meta.get("description") or ""),
            "target_queries": [str(q).strip() for q in (meta.get("target_queries") or []) if str(q).strip()],
            "dynamic_urls": sorted(
                [str(u).strip() for u in (meta.get("dynamic_urls") or meta.get("sourceUrls") or []) if str(u).strip()]
            ),
            "seed_sig": seed_sig,
            "max_candidates": int(meta.get("max_candidates", 15) or 15),
            "similarity_threshold": float(meta.get("similarity_threshold", 0.60) or 0.60),
            "overrides": meta.get("overrides") or meta.get("manual_overrides") or [],
        }
        blob = json.dumps(canonical, sort_keys=True, separators=(",", ":"), default=str)
        return hashlib.sha256(blob.encode("utf-8")).hexdigest()[:24]

    approved = meta.get("approved_views") or meta.get("multi_view_images") or []
    view_sigs = []
    for v in approved:
        if isinstance(v, dict):
            view_sigs.append(
                {
                    "id": v.get("id"),
                    "ref": v.get("prepared_path") or v.get("local_path") or v.get("url") or v.get("path"),
                    "vp": v.get("verified_viewpoint") or v.get("view") or v.get("canonical_slot"),
                    "azim": v.get("azimuth_deg"),
                }
            )
        else:
            view_sigs.append(str(v))

    canonical = {
        "job_kind": job_kind,
        "product_id": str(product_id),
        "reference_image": str(reference_image or ""),
        "prepared_path": str(meta.get("prepared_path") or ""),
        "engine": str(engine or "").strip().lower(),
        "workflow_mode": str(meta.get("workflow_mode") or ""),
        "single_view_only": bool(meta.get("single_view_only", False)),
        "force_multiview": bool(meta.get("force_multiview", False)),
        "selected_image_id": meta.get("selected_image_id"),
        "selected_image_ids": meta.get("selected_image_ids") or [],
        "approved_views": view_sigs,
        "num_inference_steps": meta.get("num_inference_steps"),
        "guidance_scale": meta.get("guidance_scale"),
        "seed": meta.get("seed"),
        "profile_id": meta.get("profile_id"),
        "manual_overrides": meta.get("manual_overrides") or [],
    }
    blob = json.dumps(canonical, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()[:24]


_TIMING_BASELINE_CACHE: Dict[str, Any] = {"ts": 0.0, "data": {}}


def _get_cached_timing_baselines(db: Optional[YatzarDatabase] = None) -> Dict[str, Dict[str, Any]]:
    now = time.monotonic()
    if (now - float(_TIMING_BASELINE_CACHE["ts"])) < 3.0 and _TIMING_BASELINE_CACHE["data"]:
        return _TIMING_BASELINE_CACHE["data"]
    database = db or YatzarDatabase.get_instance()
    try:
        baselines = database.get_execution_timing_baselines()
    except Exception:
        baselines = {}
    _TIMING_BASELINE_CACHE["ts"] = now
    _TIMING_BASELINE_CACHE["data"] = baselines
    return baselines


def _invalidate_timing_baseline_cache() -> None:
    _TIMING_BASELINE_CACHE["ts"] = 0.0


def _is_inference_phase_started(job_kind: str, phase: str, pct: float) -> bool:
    pl = str(phase or "").lower()
    if job_kind == "zero123plus":
        return ("running zero123" in pl) or ("diffusion" in pl) or float(pct or 0.0) >= 0.40
    if "executing sparse structure" in pl or "dit" in pl or "stage 1" in pl or "sampling" in pl or "inference" in pl:
        return True
    return float(pct or 0.0) >= 0.30


def compute_job_timing_and_eta(
    *,
    job_kind: str,
    engine: str,
    status: str,
    created_at: float,
    started_at: Optional[float],
    completed_at: Optional[float],
    progress: float,
    model_loaded_at: Optional[float] = None,
    cold_warm_mode: Optional[str] = None,
    profile_id: Optional[str] = None,
    queue_position: int = 0,
    active_job_remaining_sec: Optional[float] = None,
    db: Optional[YatzarDatabase] = None,
) -> Dict[str, Any]:
    """
    Computes authoritative queue-wait duration, execution elapsed duration,
    total duration, cold/warm loading info, and adaptive ETA without ever
    fabricating confidence or hitting 100% prior to terminal COMPLETED.
    """
    now = time.time()
    c_at = float(created_at or now)
    s_at = float(started_at) if started_at else None
    e_at = float(completed_at) if completed_at else None

    if s_at is not None:
        queue_wait_sec = max(0.0, s_at - c_at)
        exec_end = e_at if e_at is not None else now
        execution_elapsed_sec = max(0.0, exec_end - s_at)
    else:
        if status == UnifiedJobStatus.QUEUED.value:
            queue_wait_sec = max(0.0, now - c_at)
        elif e_at is not None:
            queue_wait_sec = max(0.0, e_at - c_at)
        else:
            queue_wait_sec = 0.0
        execution_elapsed_sec = 0.0

    total_end = e_at if e_at is not None else now
    total_elapsed_sec = max(0.0, total_end - c_at)

    ml_sec: Optional[float] = None
    if model_loaded_at is not None and s_at is not None and float(model_loaded_at) >= s_at:
        ml_sec = round(float(model_loaded_at) - s_at, 2)

    eng_l = str(engine or "").lower()
    if job_kind == "research":
        bucket = "research"
    elif job_kind == "zero123plus":
        bucket = "zero123plus"
    elif ("mv" in eng_l) or ("multi" in eng_l):
        bucket = "pixal3d-mv"
    else:
        bucket = "pixal3d"

    baselines = _get_cached_timing_baselines(db)
    base = baselines.get(bucket) or {}
    sample_count = int(base.get("sample_count") or 0)
    hist_med = float(base["median_exec_sec"]) if base.get("median_exec_sec") else None

    pct = max(0.0, min(1.0, float(progress or 0.0)))
    eta: Dict[str, Any] = {
        "estimated_remaining_sec": None,
        "estimated_total_sec": None,
        "reliable": False,
        "basis": "estimating",
        "sample_count": sample_count,
        "historical_median_sec": hist_med,
        "cold_warm_mode": cold_warm_mode or ("in_process" if job_kind == "research" else "cold_subprocess"),
        "profile_id": profile_id,
    }

    if status == UnifiedJobStatus.COMPLETED.value:
        eta.update({
            "estimated_remaining_sec": 0.0,
            "estimated_total_sec": round(execution_elapsed_sec, 2),
            "reliable": True,
            "basis": "completed",
        })
    elif status in (
        UnifiedJobStatus.FAILED.value,
        UnifiedJobStatus.CANCELLED.value,
        UnifiedJobStatus.INTERRUPTED.value,
    ):
        eta.update({
            "estimated_remaining_sec": None,
            "estimated_total_sec": None,
            "reliable": False,
            "basis": "terminal_stopped",
        })
    elif status == UnifiedJobStatus.QUEUED.value:
        if hist_med is not None and sample_count >= 1:
            if queue_position > 0 and active_job_remaining_sec is not None:
                rem = round(hist_med + max(0.0, float(active_job_remaining_sec)), 1)
                eta.update({
                    "estimated_remaining_sec": rem,
                    "estimated_total_sec": round(hist_med, 1),
                    "reliable": True,
                    "basis": "historical_plus_queue",
                })
            elif queue_position <= 1 and active_job_remaining_sec is None:
                eta.update({
                    "estimated_remaining_sec": round(hist_med, 1),
                    "estimated_total_sec": round(hist_med, 1),
                    "reliable": True,
                    "basis": "historical_median",
                })
            else:
                eta["basis"] = "estimating_queue_ahead"
        else:
            eta["basis"] = "estimating_no_baseline"
    elif status == UnifiedJobStatus.RUNNING.value:
        if hist_med is not None and sample_count >= 1:
            if pct >= 0.20 and execution_elapsed_sec >= 4.0:
                implied_total = execution_elapsed_sec / min(0.98, pct)
                blended_total = max(execution_elapsed_sec + 1.0, 0.45 * hist_med + 0.55 * implied_total)
                rem = max(1.0, blended_total - execution_elapsed_sec)
                eta.update({
                    "estimated_remaining_sec": round(rem, 1),
                    "estimated_total_sec": round(blended_total, 1),
                    "reliable": True,
                    "basis": "blended_historical_and_progress",
                })
            else:
                est_total = max(execution_elapsed_sec + 2.0, hist_med)
                rem = max(1.0, est_total - execution_elapsed_sec)
                eta.update({
                    "estimated_remaining_sec": round(rem, 1),
                    "estimated_total_sec": round(est_total, 1),
                    "reliable": True,
                    "basis": "historical_median",
                })
        else:
            # First run for this model/mode: show Estimating... until meaningful inference progress arrives
            if pct >= 0.30 and execution_elapsed_sec >= 8.0:
                implied_total = execution_elapsed_sec / min(0.98, pct)
                rem = max(1.0, implied_total - execution_elapsed_sec)
                eta.update({
                    "estimated_remaining_sec": round(rem, 1),
                    "estimated_total_sec": round(implied_total, 1),
                    "reliable": True,
                    "basis": "live_progress_rate",
                })
            else:
                eta["basis"] = "estimating_warming_up"

    display_progress = 1.0 if status == UnifiedJobStatus.COMPLETED.value else min(0.99, pct)
    return {
        "server_now": round(now, 3),
        "queue_wait_sec": round(queue_wait_sec, 2),
        "execution_elapsed_sec": round(execution_elapsed_sec, 2),
        "total_elapsed_sec": round(total_elapsed_sec, 2),
        "model_loaded_at": model_loaded_at,
        "model_load_sec": ml_sec,
        "cold_warm_mode": cold_warm_mode or ("in_process" if job_kind == "research" else "cold_subprocess"),
        "profile_id": profile_id,
        "progress_clamped": round(display_progress, 3),
        "eta": eta,
    }


# ============================================================================
# JOB MODELS
# ============================================================================
class ResearchJob:
    def __init__(
        self,
        job_id: str,
        product_id: str,
        product_payload: Dict[str, Any],
        *,
        root_job_id: Optional[str] = None,
        parent_job_id: Optional[str] = None,
        attempt_number: int = 1,
        request_fingerprint: Optional[str] = None,
        retry_reason: Optional[str] = None,
    ):
        self.job_id = job_id
        self.product_id = product_id
        self.product_payload = product_payload
        self.status = UnifiedJobStatus.QUEUED.value
        self.created_at = time.time()
        self.started_at: Optional[float] = None
        self.completed_at: Optional[float] = None
        self.progress = 0.0
        self.current_phase = "Queued"
        self.elapsed_time_sec = 0.0
        self.candidate_count = 0
        self.results: Optional[Dict[str, Any]] = None
        self.error: Optional[str] = None
        self.error_code: Optional[str] = None
        self.recoverable: Optional[bool] = None
        self.retry_count = max(0, int(attempt_number) - 1)
        self.root_job_id = root_job_id or job_id
        self.parent_job_id = parent_job_id
        self.attempt_number = max(1, int(attempt_number))
        self.request_fingerprint = request_fingerprint
        self.retry_reason = retry_reason
        self.cancellation_requested = False
        self.cancel_reason: Optional[str] = None
        self.stage_telemetry: Dict[str, Any] = {}
        self.partial_results: Optional[Dict[str, Any]] = None
        self.worker_pid: Optional[int] = None

    def to_dict(self, db: Optional[YatzarDatabase] = None) -> Dict[str, Any]:
        timing = compute_job_timing_and_eta(
            job_kind="research",
            engine="research",
            status=self.status,
            created_at=self.created_at,
            started_at=self.started_at,
            completed_at=self.completed_at,
            progress=self.progress,
            cold_warm_mode="in_process",
            db=db,
        )
        elapsed = timing["execution_elapsed_sec"] if self.started_at else self.elapsed_time_sec

        return {
            "job_id": self.job_id,
            "job_kind": "research",
            "product_id": self.product_id,
            "product_name": self.product_payload.get("name") or self.product_payload.get("product_title") or "",
            "product_sku": self.product_payload.get("modelNumber") or self.product_payload.get("product_sku") or "",
            "status": self.status,
            "created_at": self.created_at,
            "started_at": self.started_at,
            "completed_at": self.completed_at,
            "server_now": timing["server_now"],
            "queue_wait_sec": timing["queue_wait_sec"],
            "execution_elapsed_sec": elapsed,
            "total_elapsed_sec": timing["total_elapsed_sec"],
            "cold_warm_mode": timing["cold_warm_mode"],
            "progress": timing["progress_clamped"],
            "current_phase": self.current_phase,
            "elapsed_time_sec": elapsed,
            "executionTime": f"{elapsed}s",
            "candidate_count": self.candidate_count,
            "error": self.error,
            "error_code": self.error_code,
            "recoverable": self.recoverable,
            "retry_count": self.retry_count,
            "root_job_id": self.root_job_id,
            "parent_job_id": self.parent_job_id,
            "attempt_number": self.attempt_number,
            "request_fingerprint": self.request_fingerprint,
            "retry_reason": self.retry_reason,
            "cancellation_requested": self.cancellation_requested,
            "cancel_reason": self.cancel_reason,
            "stage_telemetry": self.stage_telemetry,
            "eta": timing["eta"],
            "has_results": bool(self.results),
            "has_partial_results": bool(self.partial_results),
        }


class GenerationJob:
    """Async Zero123++ novel view synthesis job model (CR1-004)."""

    def __init__(
        self,
        job_id: str,
        product_id: str,
        reference_image: str,
        *,
        num_inference_steps: int = 30,
        guidance_scale: float = 4.0,
        seed: int = 42,
        profile_id: Optional[str] = None,
        request_fingerprint: Optional[str] = None,
        root_job_id: Optional[str] = None,
        parent_job_id: Optional[str] = None,
        attempt_number: int = 1,
    ):
        self.job_id = job_id
        self.product_id = product_id
        self.reference_image = reference_image
        self.num_inference_steps = int(num_inference_steps)
        self.guidance_scale = float(guidance_scale)
        self.seed = int(seed)
        self.profile_id = profile_id
        self.status = UnifiedJobStatus.QUEUED.value
        self.current_phase = "Queued"
        self.progress = 0.0
        self.created_at = time.time()
        self.started_at: Optional[float] = None
        self.completed_at: Optional[float] = None
        self.generation_time_sec: Optional[float] = None
        self.result: Optional[Dict[str, Any]] = None
        self.error: Optional[str] = None
        self.error_code: Optional[str] = None
        self.recoverable: Optional[bool] = None
        self.request_fingerprint = request_fingerprint
        self.root_job_id = root_job_id or job_id
        self.parent_job_id = parent_job_id
        self.attempt_number = attempt_number
        self.cancellation_requested = False
        self.worker_pid: Optional[int] = None
        self.model_loaded_at: Optional[float] = None
        self.cold_warm_mode: str = "cold_subprocess"

    def to_dict(
        self,
        queue_position: int = 0,
        *,
        db: Optional[YatzarDatabase] = None,
        active_job_remaining_sec: Optional[float] = None,
    ) -> Dict[str, Any]:
        timing = compute_job_timing_and_eta(
            job_kind="zero123plus",
            engine="sudo-ai/zero123plus-v1.1",
            status=self.status,
            created_at=self.created_at,
            started_at=self.started_at,
            completed_at=self.completed_at,
            progress=self.progress,
            model_loaded_at=self.model_loaded_at,
            cold_warm_mode=self.cold_warm_mode,
            profile_id=self.profile_id,
            queue_position=queue_position,
            active_job_remaining_sec=active_job_remaining_sec,
            db=db,
        )
        elapsed = timing["execution_elapsed_sec"]

        return {
            "job_id": self.job_id,
            "job_kind": "zero123plus",
            "product_id": self.product_id,
            "reference_image": self.reference_image,
            "engine": "sudo-ai/zero123plus-v1.1",
            "profile_id": self.profile_id,
            "status": self.status,
            "current_phase": self.current_phase,
            "progress": timing["progress_clamped"],
            "queue_position": queue_position,
            "created_at": self.created_at,
            "started_at": self.started_at,
            "completed_at": self.completed_at,
            "server_now": timing["server_now"],
            "queue_wait_sec": timing["queue_wait_sec"],
            "execution_elapsed_sec": elapsed,
            "total_elapsed_sec": timing["total_elapsed_sec"],
            "model_loaded_at": timing["model_loaded_at"],
            "model_load_sec": timing["model_load_sec"],
            "cold_warm_mode": timing["cold_warm_mode"],
            "elapsed_time_sec": elapsed,
            "generation_time_sec": self.generation_time_sec or elapsed,
            "eta": timing["eta"],
            "request_fingerprint": self.request_fingerprint,
            "root_job_id": self.root_job_id,
            "parent_job_id": self.parent_job_id,
            "attempt_number": self.attempt_number,
            "worker_pid": self.worker_pid,
            "error": self.error,
            "error_code": self.error_code,
            "recoverable": self.recoverable,
            "cancellation_requested": self.cancellation_requested,
            "has_result": bool(self.result),
            "result": self.result if self.status == UnifiedJobStatus.COMPLETED.value else None,
        }


class ReconstructionJob:
    def __init__(
        self,
        job_id: str,
        product_id: str,
        product_name: str,
        reference_image: str,
        engine: str = "Pixal3D",
        product_metadata: Optional[Dict[str, Any]] = None,
        *,
        request_fingerprint: Optional[str] = None,
        root_job_id: Optional[str] = None,
        parent_job_id: Optional[str] = None,
        attempt_number: int = 1,
        retry_reason: Optional[str] = None,
        initial_status: str = UnifiedJobStatus.QUEUED.value,
    ):
        self.job_id = job_id
        self.product_id = product_id
        self.product_name = product_name
        self.reference_image = reference_image
        self.engine = (engine or "Pixal3D").strip()
        self.product_metadata = dict(product_metadata or {})
        self.status = _normalize_loaded_status(initial_status)
        self.current_phase = "Queued" if self.status == UnifiedJobStatus.QUEUED.value else self.status.title()
        self.progress = 0.0
        self.created_at = time.time()
        self.started_at: Optional[float] = None
        self.completed_at: Optional[float] = None
        self.generation_time_sec: Optional[float] = None
        self.result: Optional[Dict[str, Any]] = None
        self.error: Optional[str] = None
        self.error_code: Optional[str] = None
        self.recoverable: Optional[bool] = None
        self.request_fingerprint = request_fingerprint
        self.root_job_id = root_job_id or job_id
        self.parent_job_id = parent_job_id
        self.attempt_number = max(1, int(attempt_number))
        self.retry_reason = retry_reason
        self.cancellation_requested = False
        self.worker_pid: Optional[int] = None
        self.model_loaded_at: Optional[float] = None
        self.cold_warm_mode: str = "cold_subprocess"

    def to_dict(
        self,
        queue_position: int = 0,
        *,
        db: Optional[YatzarDatabase] = None,
        active_job_remaining_sec: Optional[float] = None,
    ) -> Dict[str, Any]:
        is_mv = bool(self.result.get("is_multiview", False)) if self.result else (
            self.engine.lower() in ("pixal3d-mv", "pixal3d_mv", "multiview", "multi-view")
            or self.product_metadata.get("workflow_mode") == "multiview_explicit"
        )
        profile_id = self.product_metadata.get("profile_id")
        timing = compute_job_timing_and_eta(
            job_kind="reconstruction",
            engine=self.engine,
            status=self.status,
            created_at=self.created_at,
            started_at=self.started_at,
            completed_at=self.completed_at,
            progress=self.progress,
            model_loaded_at=self.model_loaded_at,
            cold_warm_mode=self.cold_warm_mode,
            profile_id=profile_id,
            queue_position=queue_position,
            active_job_remaining_sec=active_job_remaining_sec,
            db=db,
        )
        elapsed = timing["execution_elapsed_sec"]

        return {
            "job_id": self.job_id,
            "job_kind": "reconstruction",
            "product_id": self.product_id,
            "product_name": self.product_name,
            "reference_image": self.reference_image,
            "engine": self.engine,
            "profile_id": profile_id,
            "status": self.status,
            "current_phase": self.current_phase,
            "progress": timing["progress_clamped"],
            "created_at": self.created_at,
            "started_at": self.started_at,
            "completed_at": self.completed_at,
            "server_now": timing["server_now"],
            "queue_wait_sec": timing["queue_wait_sec"],
            "execution_elapsed_sec": elapsed,
            "total_elapsed_sec": timing["total_elapsed_sec"],
            "model_loaded_at": timing["model_loaded_at"],
            "model_load_sec": timing["model_load_sec"],
            "cold_warm_mode": timing["cold_warm_mode"],
            "elapsed_time_sec": elapsed,
            "generation_time_sec": self.generation_time_sec or elapsed,
            "queue_position": queue_position,
            "eta": timing["eta"],
            "selected_image_id": self.product_metadata.get("selected_image_id"),
            "selected_image_ids": self.product_metadata.get("selected_image_ids"),
            "selection_source": self.product_metadata.get("selection_source"),
            "reference_viewpoint": self.product_metadata.get("reference_viewpoint"),
            "manual_overrides": self.product_metadata.get("manual_overrides"),
            "workflow_mode": self.product_metadata.get("workflow_mode"),
            "request_fingerprint": self.request_fingerprint,
            "root_job_id": self.root_job_id,
            "parent_job_id": self.parent_job_id,
            "attempt_number": self.attempt_number,
            "retry_reason": self.retry_reason,
            "worker_pid": self.worker_pid,
            "is_multiview": is_mv,
            "error": self.error,
            "error_code": self.error_code,
            "recoverable": self.recoverable,
            "cancellation_requested": self.cancellation_requested,
            "has_result": bool(self.result),
            "result": self.result if self.status == UnifiedJobStatus.COMPLETED.value else None,
        }


# ============================================================================
# RESEARCH JOB MANAGER (CONCURRENT / SQLITE-PERSISTED)
# ============================================================================
class _ManagerBaseMixin:
    """Shared bounded retention and coordinated shutdown helpers for background job managers."""

    @staticmethod
    def _prune_terminal_jobs(
        jobs_map: Dict[str, Any],
        futures_map: Dict[str, Future],
        protected_job_ids: Optional[Set[str]] = None,
        max_jobs: int = MAX_IN_MEMORY_JOBS,
    ) -> int:
        """
        CR1-080: Evicts oldest terminal jobs from RAM once in-memory count exceeds `max_jobs`.
        Full history remains durably queryable from SQLite via `limit`/`offset`.
        """
        if len(jobs_map) <= max_jobs:
            return 0
        protected = set(protected_job_ids or set())
        removable = [
            j for j in jobs_map.values()
            if j.status in TERMINAL_JOB_STATES and j.job_id not in protected
        ]
        removable.sort(key=lambda j: (getattr(j, "completed_at", None) or getattr(j, "created_at", 0.0)))
        to_remove = max(0, len(jobs_map) - max_jobs)
        evicted = 0
        for j in removable[:to_remove]:
            jobs_map.pop(j.job_id, None)
            futures_map.pop(j.job_id, None)
            evicted += 1
        return evicted


class ResearchJobManager(_ManagerBaseMixin):
    _instance: Optional["ResearchJobManager"] = None
    _lock = threading.Lock()

    def __init__(self, max_workers: int = 4, db: Optional[YatzarDatabase] = None):
        self._max_workers = max_workers
        self._executor = ThreadPoolExecutor(max_workers=max_workers, thread_name_prefix="research_worker")
        self._jobs: Dict[str, ResearchJob] = {}
        self._product_to_latest_job: Dict[str, str] = {}
        self._futures: Dict[str, Future] = {}
        self._jobs_lock = threading.RLock()
        self._admission_map_lock = threading.Lock()
        self._product_admission_locks: Dict[str, threading.RLock] = {}
        self._db = db or YatzarDatabase.get_instance()
        self._load_persisted_jobs()

    def _get_product_admission_lock(self, product_id: str) -> threading.RLock:
        with self._admission_map_lock:
            lock = self._product_admission_locks.get(product_id)
            if lock is None:
                lock = threading.RLock()
                self._product_admission_locks[product_id] = lock
            return lock

    @classmethod
    def get_instance(cls) -> "ResearchJobManager":
        with cls._lock:
            if cls._instance is None:
                cls._instance = ResearchJobManager()
            return cls._instance

    def _get_cache_path(self, product_id: str) -> Path:
        safe_id = sanitize_product_id(product_id, fallback_prefix="PROD")
        return JOBS_CACHE_DIR / f"research_{safe_id}.json"

    def _transition_job(self, job: ResearchJob, next_status: str) -> None:
        validated = validate_state_transition(job.status, next_status, job_id=job.job_id)
        job.status = validated

    def _persist_job(
        self,
        job: ResearchJob,
        *,
        raise_on_error: bool = False,
        status_override: Optional[str] = None,
    ) -> None:
        effective_status = status_override or job.status
        with self._jobs_lock:
            is_latest = self._product_to_latest_job.get(job.product_id) == job.job_id
            if self._db.is_product_deleting(job.product_id) and effective_status != UnifiedJobStatus.CANCELLED.value:
                logger.info(f"[JOB MANAGER] Skipping result persistence for deleting product {job.product_id} (job={job.job_id})")
                return
            try:
                self._db.save_job(
                    {
                        "job_id": job.job_id,
                        "job_kind": "research",
                        "product_id": job.product_id,
                        "product_name": job.product_payload.get("name") or job.product_payload.get("product_title") or "",
                        "engine": "research",
                        "workflow_mode": job.product_payload.get("workflow_mode", ""),
                        "status": effective_status,
                        "current_phase": job.current_phase,
                        "progress": job.progress,
                        "request_fingerprint": job.request_fingerprint,
                        "root_job_id": job.root_job_id,
                        "parent_job_id": job.parent_job_id,
                        "attempt_number": job.attempt_number,
                        "retry_reason": job.retry_reason,
                        "error": job.error,
                        "error_code": job.error_code,
                        "recoverable": job.recoverable,
                        "payload": job.product_payload,
                        "result": job.results,
                        "telemetry": {"candidate_count": job.candidate_count, **job.stage_telemetry},
                        "created_at": job.created_at,
                        "started_at": job.started_at,
                        "completed_at": job.completed_at,
                        "cancellation_requested": job.cancellation_requested,
                    }
                )
                self._db.update_latest_attempt(job.job_id, effective_status, error_code=job.error_code, error=job.error)
            except Exception as e:
                logger.warning(f"[JOB MANAGER] Could not persist research job {job.job_id} to DB: {e}")
                if raise_on_error:
                    if isinstance(e, PersistenceError):
                        raise
                    raise PersistenceError(f"Failed to persist research job {job.job_id}: {e}") from e

            # CR1-039: Legacy shared pointer file only updated by the authoritative latest job
            if is_latest:
                try:
                    cache_file = self._get_cache_path(job.product_id)
                    _atomic_write_json(
                        cache_file,
                        {
                            "job_id": job.job_id,
                            "product_id": job.product_id,
                            "status": effective_status,
                            "current_phase": job.current_phase,
                            "created_at": job.created_at,
                            "started_at": job.started_at,
                            "completed_at": job.completed_at,
                            "elapsed_time_sec": job.elapsed_time_sec,
                            "candidate_count": job.candidate_count,
                            "results": job.results,
                            "error": job.error,
                            "cancellation_requested": job.cancellation_requested,
                            "cancel_reason": job.cancel_reason,
                            "retry_count": job.retry_count,
                            "root_job_id": job.root_job_id,
                            "parent_job_id": job.parent_job_id,
                            "attempt_number": job.attempt_number,
                            "product_payload": job.product_payload,
                        },
                    )
                except Exception as e:
                    logger.debug(f"[JOB MANAGER] Legacy research JSON write note: {e}")

    def _recover_job_record(self, data: Dict[str, Any]) -> ResearchJob:
        raw_status = _normalize_loaded_status(data.get("status"))
        job_id = data.get("job_id") or f"res-job-{uuid.uuid4().hex[:8]}"
        job = ResearchJob(
            job_id=job_id,
            product_id=data.get("product_id", "PROD-UNKNOWN"),
            product_payload=data.get("payload") or data.get("product_payload") or {},
            root_job_id=data.get("root_job_id") or job_id,
            parent_job_id=data.get("parent_job_id"),
            attempt_number=int(data.get("attempt_number") or (int(data.get("retry_count", 0) or 0) + 1)),
            request_fingerprint=data.get("request_fingerprint"),
            retry_reason=data.get("retry_reason"),
        )
        job.created_at = data.get("created_at") or time.time()
        job.started_at = data.get("started_at")
        job.completed_at = data.get("completed_at")
        job.elapsed_time_sec = float(data.get("elapsed_time_sec", 0.0) or 0.0)
        telem = data.get("telemetry") or {}
        job.candidate_count = int(data.get("candidate_count") or telem.get("candidate_count") or 0)
        job.results = data.get("results") or data.get("result")
        job.error = data.get("error")
        job.error_code = data.get("error_code")
        job.recoverable = data.get("recoverable")
        job.cancellation_requested = bool(data.get("cancellation_requested", False))
        job.cancel_reason = data.get("cancel_reason")

        if raw_status in ACTIVE_JOB_STATES:
            job.status = UnifiedJobStatus.INTERRUPTED.value
            job.completed_at = job.completed_at or time.time()
            if job.started_at and not job.elapsed_time_sec:
                job.elapsed_time_sec = round(job.completed_at - job.started_at, 2)
            job.progress = 0.0
            job.current_phase = "Interrupted (Server Restart)"
            job.error_code = "INTERRUPTED_BY_RESTART"
            job.recoverable = True
            job.error = job.error or "Research job interrupted by backend restart. Click Retry to run again."
            self._persist_job(job)
        elif raw_status == UnifiedJobStatus.CANCELLED.value:
            job.status = UnifiedJobStatus.CANCELLED.value
            job.progress = 0.0
            job.current_phase = data.get("current_phase") or "Cancelled"
            job.cancellation_requested = True
        elif raw_status == UnifiedJobStatus.COMPLETED.value:
            job.status = UnifiedJobStatus.COMPLETED.value
            job.progress = 1.0
            job.current_phase = "Complete"
        elif raw_status == UnifiedJobStatus.INTERRUPTED.value:
            job.status = UnifiedJobStatus.INTERRUPTED.value
            job.progress = 0.0
            job.current_phase = data.get("current_phase") or "Interrupted (Server Restart)"
        else:
            job.status = UnifiedJobStatus.FAILED.value
            job.progress = 0.0
            job.current_phase = data.get("current_phase") or "Failed"

        return job

    def _load_persisted_jobs(self) -> None:
        seen_ids: Set[str] = set()
        for row in self._db.load_jobs(job_kind="research"):
            try:
                job = self._recover_job_record(row)
                self._jobs[job.job_id] = job
                self._product_to_latest_job[job.product_id] = job.job_id
                seen_ids.add(job.job_id)
            except Exception as e:
                logger.warning(f"[JOB MANAGER] DB research load warning: {e}")

        for cache_file in JOBS_CACHE_DIR.glob("research_*.json"):
            try:
                data = json.loads(cache_file.read_text(encoding="utf-8"))
                jid = data.get("job_id")
                if jid and jid in seen_ids:
                    continue
                job = self._recover_job_record(data)
                self._jobs[job.job_id] = job
                self._product_to_latest_job[job.product_id] = job.job_id
            except Exception as e:
                logger.warning(f"[JOB MANAGER] Legacy cache load warning '{cache_file.name}': {e}")

    def start_research_job(
        self,
        product_payload: Dict[str, Any],
        force_restart: bool = False,
        *,
        parent_job_id: Optional[str] = None,
        root_job_id: Optional[str] = None,
        attempt_number: int = 1,
        retry_reason: Optional[str] = None,
    ) -> ResearchJob:
        from services.database import generate_unique_product_id
        product_id = str(product_payload.get("id") or product_payload.get("product_id") or "").strip()
        if not product_id:
            product_id = generate_unique_product_id()
        fp = compute_request_fingerprint(
            job_kind="research",
            product_id=product_id,
            reference_image=str(product_payload.get("seed_image") or product_payload.get("thumbnail") or ""),
            engine="research",
            product_metadata=product_payload,
        )

        admission_lock = self._get_product_admission_lock(product_id)
        with admission_lock:
            superseded_future: Optional[Future] = None
            superseded_job_id: Optional[str] = None
            with self._jobs_lock:
                if self._db.is_product_deleting(product_id):
                    err = ValueError(f"Product '{product_id}' is being deleted; new research submissions are blocked.")
                    setattr(err, "error_code", "PRODUCT_DELETING")
                    raise err

                existing_job_id = self._product_to_latest_job.get(product_id)
                if existing_job_id and existing_job_id in self._jobs:
                    existing_job = self._jobs[existing_job_id]
                    if existing_job.status in ACTIVE_JOB_STATES:
                        if not force_restart and existing_job.request_fingerprint in (None, fp):
                            logger.info(f"[JOB MANAGER] Reattaching to active {existing_job.status} research job {existing_job.job_id}")
                            return existing_job
                        if force_restart:
                            # CR1-038 / CR1-039 / CR1-086 / CR1-V001: Cancel prior active job and await confirmed worker stop
                            existing_job.cancellation_requested = True
                            existing_job.cancel_reason = "Superseded by newer research request"
                            if existing_job.status in (UnifiedJobStatus.SUBMITTED.value, UnifiedJobStatus.VALIDATING.value, UnifiedJobStatus.QUEUED.value):
                                self._transition_job(existing_job, UnifiedJobStatus.CANCELLED.value)
                                existing_job.completed_at = time.time()
                                existing_job.current_phase = "Superseded"
                            self._persist_job(existing_job)
                            superseded_future = self._futures.get(existing_job.job_id)
                            superseded_job_id = existing_job.job_id

            if superseded_future is not None and not superseded_future.done():
                wait_sec = max(0.0, float(os.environ.get("YATZAR_FORCE_RESTART_WAIT_SEC", "2.0") or "2.0"))
                if wait_sec > 0.0:
                    futures_wait([superseded_future], timeout=wait_sec)

            with self._jobs_lock:
                if self._db.is_product_deleting(product_id):
                    err = ValueError(f"Product '{product_id}' is being deleted; new research submissions are blocked.")
                    setattr(err, "error_code", "PRODUCT_DELETING")
                    raise err

                # CR1-V001 / CR1-V002: Confirm superseded worker terminated & revalidate ownership before starting replacement
                if superseded_job_id and superseded_job_id in self._jobs:
                    sup_job = self._jobs[superseded_job_id]
                    if (superseded_future is not None and not superseded_future.done()) or (sup_job.status in ACTIVE_JOB_STATES):
                        raise ResearchWorkerBusyError(
                            f"Previous research worker '{superseded_job_id}' is still exiting; retry once termination completes."
                        )

                latest_after = self._product_to_latest_job.get(product_id)
                if latest_after and latest_after in self._jobs:
                    cur_job = self._jobs[latest_after]
                    if cur_job.status in ACTIVE_JOB_STATES:
                        if not force_restart and cur_job.request_fingerprint in (None, fp):
                            return cur_job
                        if force_restart:
                            raise ResearchWorkerBusyError(
                                f"Active research worker '{cur_job.job_id}' is still running; retry once termination completes."
                            )

                job_id = f"res-job-{uuid.uuid4().hex[:8]}"
                job = ResearchJob(
                    job_id=job_id,
                    product_id=product_id,
                    product_payload=product_payload,
                    root_job_id=root_job_id or job_id,
                    parent_job_id=parent_job_id,
                    attempt_number=attempt_number,
                    request_fingerprint=fp,
                    retry_reason=retry_reason,
                )
                self._jobs[job_id] = job
                self._product_to_latest_job[product_id] = job_id
                self._prune_terminal_jobs(
                    self._jobs,
                    self._futures,
                    protected_job_ids=set(self._product_to_latest_job.values()),
                )

                self._db.record_attempt(
                    {
                        "job_id": job.job_id,
                        "root_job_id": job.root_job_id,
                        "parent_job_id": job.parent_job_id,
                        "attempt_number": job.attempt_number,
                        "request_fingerprint": job.request_fingerprint,
                        "status": job.status,
                        "created_at": job.created_at,
                    }
                )
                self._persist_job(job, raise_on_error=True)

                future = self._executor.submit(self._run_research_worker, job)
                self._futures[job_id] = future
                return job

    def retry_research_job(self, product_id_or_job_id: str, reason: str = "User requested retry") -> ResearchJob:
        initial_job = self.get_job_by_id_or_product(product_id_or_job_id)
        if not initial_job:
            raise ValueError(f"No research job found for {product_id_or_job_id}")
        with self._get_product_admission_lock(initial_job.product_id):
            with self._jobs_lock:
                old_job = self.get_job_by_id_or_product(product_id_or_job_id)
                if not old_job:
                    raise ValueError(f"No research job found for {product_id_or_job_id}")
                if old_job.status in ACTIVE_JOB_STATES:
                    err = ValueError(f"Research job '{old_job.job_id}' is currently {old_job.status}; cannot create overlapping retry.")
                    setattr(err, "error_code", "JOB_ALREADY_ACTIVE")
                    raise err
                payload = dict(old_job.product_payload)
                root_id = old_job.root_job_id or old_job.job_id
                next_attempt = old_job.attempt_number + 1
                parent_id = old_job.job_id

                # CR1-040: Initialize & schedule retry atomically while holding admission_lock + _jobs_lock
                return self.start_research_job(
                    payload,
                    force_restart=True,
                    parent_job_id=parent_id,
                    root_job_id=root_id,
                    attempt_number=next_attempt,
                    retry_reason=reason,
                )

    def purge_product_jobs(self, product_id: str, wait_timeout_sec: float = 5.0) -> Dict[str, Any]:
        """CR1-026 / CR1-029 / CR1-V003: Cancels active research jobs; preserves DB/cache records unless workers confirm stopped."""
        futures_to_wait: List[Future] = []
        cancelled_ids: List[str] = []
        failed_files: List[str] = []
        deleted_caches: List[str] = []

        with self._jobs_lock:
            matching = [j for j in self._jobs.values() if j.product_id == product_id]
            for j in matching:
                if j.status in ACTIVE_JOB_STATES:
                    j.cancellation_requested = True
                    j.cancel_reason = "Product deleted by user"
                    if j.status in (UnifiedJobStatus.SUBMITTED.value, UnifiedJobStatus.VALIDATING.value, UnifiedJobStatus.QUEUED.value):
                        self._transition_job(j, UnifiedJobStatus.CANCELLED.value)
                        j.completed_at = time.time()
                        j.current_phase = "Cancelled"
                    self._persist_job(j)
                    cancelled_ids.append(j.job_id)
                f = self._futures.get(j.job_id)
                if f is not None:
                    futures_to_wait.append(f)

        deadline = time.monotonic() + float(wait_timeout_sec)
        workers_stopped = True
        for fut in futures_to_wait:
            rem = max(0.05, deadline - time.monotonic())
            try:
                fut.result(timeout=rem)
            except Exception:
                pass
            if not fut.done():
                workers_stopped = False

        if not workers_stopped:
            return {
                "cancelled_jobs": cancelled_ids,
                "workers_stopped": False,
                "deleted_caches": [],
                "failed_items": [f"active_research_worker:{product_id}"],
            }

        with self._jobs_lock:
            self._product_to_latest_job.pop(product_id, None)
            for j in list(self._jobs.values()):
                if j.product_id == product_id:
                    self._jobs.pop(j.job_id, None)
                    self._futures.pop(j.job_id, None)

        try:
            self._db.delete_jobs_for_product(product_id, job_kind="research")
        except Exception:
            failed_files.append(f"db_jobs:research:{product_id}")

        cache_file = self._get_cache_path(product_id)
        if cache_file.exists():
            try:
                cache_file.unlink()
                deleted_caches.append(cache_file.name)
            except Exception:
                failed_files.append(cache_file.name)

        return {
            "cancelled_jobs": cancelled_ids,
            "workers_stopped": True,
            "deleted_caches": deleted_caches,
            "failed_items": failed_files,
        }

    def cancel_research_job(self, product_id_or_job_id: str, reason: str = "User cancelled") -> bool:
        with self._jobs_lock:
            job = self.get_job_by_id_or_product(product_id_or_job_id)
            if not job:
                return False
            if job.status in TERMINAL_JOB_STATES:
                return True

            job.cancellation_requested = True
            job.cancel_reason = reason
            if job.status in (UnifiedJobStatus.SUBMITTED.value, UnifiedJobStatus.VALIDATING.value, UnifiedJobStatus.QUEUED.value):
                self._transition_job(job, UnifiedJobStatus.CANCELLED.value)
                job.completed_at = time.time()
                job.current_phase = "Cancelled"
                self._persist_job(job)
                return True

            self._persist_job(job)
            return True

    def get_job_by_id_or_product(self, identifier: str) -> Optional[ResearchJob]:
        with self._jobs_lock:
            if identifier in self._jobs:
                return self._jobs[identifier]
            job_id = self._product_to_latest_job.get(identifier)
            if job_id and job_id in self._jobs:
                return self._jobs[job_id]
            return None

    def get_job_status(self, identifier: str) -> Optional[Dict[str, Any]]:
        job = self.get_job_by_id_or_product(identifier)
        return job.to_dict(db=self._db) if job else None

    def get_job_results(self, identifier: str, include_partial: bool = False) -> Optional[Dict[str, Any]]:
        job = self.get_job_by_id_or_product(identifier)
        if not job:
            return None
        if job.status == UnifiedJobStatus.COMPLETED.value and job.results:
            return job.results
        if include_partial:
            timing = job.to_dict(db=self._db)
            if job.partial_results:
                return {
                    **job.partial_results,
                    "job_id": job.job_id,
                    "product_id": job.product_id,
                    "status": job.status,
                    "current_phase": job.current_phase,
                    "progress": timing.get("progress", 0.0),
                    "elapsed_time_sec": timing.get("execution_elapsed_sec", 0.0),
                    "queue_wait_sec": timing.get("queue_wait_sec", 0.0),
                    "eta": timing.get("eta"),
                    "partial": True,
                }
            return {
                "success": True,
                "partial": True,
                "job_id": job.job_id,
                "product_id": job.product_id,
                "status": job.status,
                "current_phase": job.current_phase,
                "progress": timing.get("progress", 0.0),
                "elapsed_time_sec": timing.get("execution_elapsed_sec", 0.0),
                "queue_wait_sec": timing.get("queue_wait_sec", 0.0),
                "eta": timing.get("eta"),
                "verified_candidates": [],
                "candidates": [],
                "uncertain_candidates": [],
                "rejected_candidates": [],
                "duplicate_candidates": [],
                "raw_discoveries": [],
                "query_log": (job.stage_telemetry or {}).get("query_log", []),
                "sources": [],
                "validation_status_info": (job.stage_telemetry or {}).get("validation_status"),
                "research_summary": {
                    "partial": True,
                    "raw_discovered": 0,
                    "verified": 0,
                    "uncertain": 0,
                    "rejected": 0,
                    "duplicates": 0,
                },
            }
        return None

    def list_active_jobs(self) -> List[Dict[str, Any]]:
        with self._jobs_lock:
            active = [j.to_dict() for j in self._jobs.values() if j.status in ACTIVE_JOB_STATES]
            return sorted(active, key=lambda x: x["created_at"], reverse=True)

    def list_all_jobs(self, limit: Optional[int] = None, offset: int = 0) -> List[Dict[str, Any]]:
        if limit is not None:
            rows = self._db.load_jobs(job_kind="research", limit=limit, offset=offset)
            out: List[Dict[str, Any]] = []
            for r in rows:
                jid = r.get("job_id")
                with self._jobs_lock:
                    mem = self._jobs.get(jid) if jid else None
                if mem is not None:
                    out.append(mem.to_dict())
                else:
                    res = r.get("result") or {}
                    out.append({
                        "job_id": jid,
                        "product_id": r.get("product_id"),
                        "status": r.get("status"),
                        "current_phase": r.get("current_phase"),
                        "progress": r.get("progress", 0.0),
                        "request_fingerprint": r.get("request_fingerprint"),
                        "root_job_id": r.get("root_job_id"),
                        "parent_job_id": r.get("parent_job_id"),
                        "attempt_number": r.get("attempt_number", 1),
                        "error": r.get("error"),
                        "error_code": r.get("error_code"),
                        "recoverable": r.get("recoverable"),
                        "created_at": r.get("created_at"),
                        "started_at": r.get("started_at"),
                        "completed_at": r.get("completed_at"),
                        "research_outcome": res.get("research_outcome"),
                    })
            return out
        with self._jobs_lock:
            return [j.to_dict() for j in self._jobs.values()]

    def shutdown(self, wait_timeout_sec: float = 5.0) -> Dict[str, Any]:
        """CR1-081: Cancels active research workers and shuts down the executor cleanly."""
        futs: List[Future] = []
        cancelled: List[str] = []
        with self._jobs_lock:
            for j in self._jobs.values():
                if j.status in ACTIVE_JOB_STATES:
                    j.cancellation_requested = True
                    j.cancel_reason = "Backend shutting down"
                    if j.status in (UnifiedJobStatus.SUBMITTED.value, UnifiedJobStatus.VALIDATING.value, UnifiedJobStatus.QUEUED.value):
                        self._transition_job(j, UnifiedJobStatus.CANCELLED.value)
                        j.completed_at = time.time()
                        j.current_phase = "Cancelled (Shutdown)"
                        self._persist_job(j)
                    cancelled.append(j.job_id)
                f = self._futures.get(j.job_id)
                if f is not None and not f.done():
                    futs.append(f)
        if futs:
            futures_wait(futs, timeout=max(0.1, float(wait_timeout_sec)))
        try:
            self._executor.shutdown(wait=False, cancel_futures=True)
        except Exception:
            pass
        return {"manager": "research", "cancelled_jobs": cancelled, "pending_futures": sum(1 for f in futs if not f.done())}

    def _run_research_worker(self, job: ResearchJob) -> None:
        with self._jobs_lock:
            if job.cancellation_requested or job.status == UnifiedJobStatus.CANCELLED.value:
                if job.status != UnifiedJobStatus.CANCELLED.value:
                    self._transition_job(job, UnifiedJobStatus.CANCELLED.value)
                    job.completed_at = time.time()
                    job.current_phase = "Cancelled"
                    self._persist_job(job)
                return
            job.started_at = time.time()
            self._transition_job(job, UnifiedJobStatus.RUNNING.value)
            job.progress = 0.10
            job.current_phase = "Identity Normalization & Query Planning"
            self._persist_job(job)

        try:
            payload = job.product_payload
            seed_image = payload.get("seed_image") or payload.get("thumbnail") or payload.get("image")
            product_title = payload.get("name") or payload.get("product_title") or ""
            model_number = payload.get("modelNumber") or payload.get("model_number") or ""
            article_number = payload.get("articleNumber") or payload.get("article_number") or ""
            part_number = payload.get("partNumber") or payload.get("part_number") or ""
            product_sku = payload.get("product_sku") or payload.get("sku") or model_number or article_number or part_number
            brand = payload.get("brand") or payload.get("manufacturer") or ""
            category = payload.get("category") or ""
            user_prompt = payload.get("prompt") or payload.get("user_prompt") or payload.get("description") or ""
            dynamic_urls = payload.get("sourceUrls") or payload.get("dynamic_urls") or []
            target_queries = payload.get("target_queries") or []
            max_candidates = int(payload.get("max_candidates", 15) or 15)
            similarity_threshold = float(payload.get("similarity_threshold", 0.60) or 0.60)

            def cancellation_check():
                return job.cancellation_requested

            def progress_callback(phase: str, pct: float, meta: Optional[Dict[str, Any]] = None):
                with self._jobs_lock:
                    if job.status in TERMINAL_JOB_STATES:
                        return
                    job.current_phase = phase
                    job.progress = min(0.95, max(0.10, pct))
                    job.elapsed_time_sec = round(time.time() - (job.started_at or job.created_at), 2)
                    if meta and isinstance(meta, dict):
                        meta_copy = dict(meta)
                        partial_snap = meta_copy.pop("partial_results", None)
                        if isinstance(partial_snap, dict):
                            job.partial_results = partial_snap
                        if meta_copy:
                            job.stage_telemetry.update(meta_copy)
                    job.stage_telemetry["validation_status"] = VLMViewpointClassifier.get_service_status()

            pipeline_manager = ScrapingPipelineManager()
            pipeline_result = pipeline_manager.execute_pipeline(
                seed_image=seed_image,
                target_queries=target_queries,
                max_candidates=max_candidates,
                similarity_threshold=similarity_threshold,
                dynamic_urls=dynamic_urls,
                product_title=product_title,
                product_sku=product_sku,
                product_id=job.product_id,
                model_number=model_number,
                article_number=article_number,
                part_number=part_number,
                brand=brand,
                category=category,
                user_prompt=user_prompt,
                cancellation_check=cancellation_check,
                progress_callback=progress_callback,
            )

            with self._jobs_lock:
                # CR1-042: Atomic terminal check — cancelled jobs MUST NEVER flip to COMPLETED
                if job.cancellation_requested or job.status == UnifiedJobStatus.CANCELLED.value or pipeline_result.get("cancelled"):
                    if job.status != UnifiedJobStatus.CANCELLED.value:
                        self._transition_job(job, UnifiedJobStatus.CANCELLED.value)
                    job.completed_at = job.completed_at or time.time()
                    job.current_phase = "Cancelled"
                    job.elapsed_time_sec = round(job.completed_at - (job.started_at or job.created_at), 2)
                    self._persist_job(job)
                    return

                # CR1-039: Check if a newer job superseded this product or product is being deleted
                is_superseded = self._product_to_latest_job.get(job.product_id) not in (None, job.job_id)
                if self._db.is_product_deleting(job.product_id):
                    self._transition_job(job, UnifiedJobStatus.CANCELLED.value)
                    job.completed_at = time.time()
                    job.current_phase = "Cancelled (Product Deleted)"
                    return

                research_outcome = str(pipeline_result.get("research_outcome") or "SUCCESS").upper()
                verified_candidates = pipeline_result.get("verified_candidates")
                if verified_candidates is None:
                    verified_candidates = [
                        c for c in pipeline_result.get("candidates", [])
                        if c.get("validation_status", c.get("status", "VERIFIED")) == "VERIFIED"
                    ]
                rejected_candidates = pipeline_result.get("rejected_candidates", [])
                uncertain_candidates = pipeline_result.get("uncertain_candidates", [])
                duplicate_candidates = pipeline_result.get("duplicate_candidates", [])
                raw_discoveries = pipeline_result.get("raw_discoveries", [])
                all_candidates = pipeline_result.get("all_candidates", pipeline_result.get("candidates", verified_candidates))
                candidate_counts = pipeline_result.get("candidate_counts", {})
                query_log = pipeline_result.get("query_log", [])
                validation_status_info = pipeline_result.get("validation_status_info") or VLMViewpointClassifier.get_service_status()
                elapsed_sec = round(time.time() - (job.started_at or job.created_at), 2)

                job.stage_telemetry.update({
                    "candidate_counts": candidate_counts,
                    "query_log": query_log,
                    "validation_status": validation_status_info,
                    "fallback_attempted": pipeline_result.get("fallback_attempted", False),
                    "failure_mode": pipeline_result.get("failure_mode"),
                    "research_outcome": research_outcome,
                })

                # CR1-045: Do NOT mark total operational infrastructure failure as COMPLETED + success=True
                if research_outcome == "OPERATIONAL_FAILURE":
                    self._transition_job(job, UnifiedJobStatus.FAILED.value)
                    job.completed_at = time.time()
                    job.elapsed_time_sec = elapsed_sec
                    job.error = pipeline_result.get("failure_explanation") or pipeline_result.get("search_error") or "Research search infrastructure unavailable"
                    job.error_code = "RESEARCH_INFRASTRUCTURE_FAILURE"
                    job.recoverable = True
                    job.current_phase = "Failed (Search Infrastructure)"
                    job.results = {
                        "success": False,
                        "research_outcome": "OPERATIONAL_FAILURE",
                        "job_id": job.job_id,
                        "product_id": job.product_id,
                        "verified_candidates": verified_candidates,
                        "rejected_candidates": rejected_candidates,
                        "uncertain_candidates": uncertain_candidates,
                        "duplicate_candidates": duplicate_candidates,
                        "raw_discoveries": raw_discoveries,
                        "candidate_counts": candidate_counts,
                        "query_log": query_log,
                        "validation_status_info": validation_status_info,
                        "failure_mode": pipeline_result.get("failure_mode"),
                        "failure_explanation": pipeline_result.get("failure_explanation"),
                    }
                    self._persist_job(job)
                    return

                job.results = {
                    "success": True,
                    "research_outcome": research_outcome,
                    "job_id": job.job_id,
                    "product_id": job.product_id,
                    "totalImagesFound": pipeline_result.get("total_harvested", len(all_candidates)),
                    "totalDiscovered": pipeline_result.get("total_discovered", len(raw_discoveries)),
                    "totalAccepted": pipeline_result.get("total_accepted", len(verified_candidates)),
                    "images": verified_candidates,
                    "curated_images": verified_candidates,
                    "verified_candidates": verified_candidates,
                    "curated_candidates": pipeline_result.get("curated_candidates", verified_candidates),
                    "rejected_images": rejected_candidates,
                    "rejected_candidates": rejected_candidates,
                    "uncertain_images": uncertain_candidates,
                    "uncertain_candidates": uncertain_candidates,
                    "duplicate_candidates": duplicate_candidates,
                    "raw_discoveries": raw_discoveries,
                    "all_candidates": all_candidates,
                    "candidate_counts": candidate_counts,
                    "sources": pipeline_result.get("sources", []),
                    "recommendations": pipeline_result.get("recommendations", []),
                    "ai_recommendation_summary": pipeline_result.get("ai_recommendation_summary"),
                    "seed_coordinates": pipeline_result.get("seed_coordinates", {"x": 0.0, "y": 0.0}),
                    "relatedUrls": [{"title": f"Source: {u}", "url": u} for u in dynamic_urls],
                    "research_duration_sec": elapsed_sec,
                    "executionTime": f"{elapsed_sec}s",
                    "telemetry": pipeline_result.get("telemetry_timing", {}),
                    "plannedQueries": pipeline_result.get("planned_queries", []),
                    "query_log": query_log,
                    "summary": pipeline_result.get("research_summary", {}),
                    "research_summary": pipeline_result.get("research_summary", {}),
                    "validation_status_info": validation_status_info,
                    "fallback_attempted": pipeline_result.get("fallback_attempted", False),
                    "failure_mode": pipeline_result.get("failure_mode"),
                    "failure_explanation": pipeline_result.get("failure_explanation"),
                    "evidence_matrix": pipeline_result.get("evidence_matrix"),
                    "curation_telemetry": pipeline_result.get("curation_telemetry"),
                    "best_reference": pipeline_result.get("best_reference"),
                }

                job.candidate_count = len(verified_candidates)
                next_status = validate_state_transition(job.status, UnifiedJobStatus.COMPLETED.value, job_id=job.job_id)
                job.completed_at = time.time()
                job.progress = 1.0
                job.current_phase = "Complete" if research_outcome != "SUCCESS_NO_MATCHES" else "Complete (No Verified Matches)"
                job.elapsed_time_sec = elapsed_sec
                if is_superseded:
                    logger.info(f"[JOB MANAGER] Stale worker {job.job_id} completed for superseded {job.product_id}; saving only to job record")
                # CR1-078: Persist durably BEFORE flipping in-memory state to COMPLETED
                self._persist_job(job, raise_on_error=True, status_override=next_status)
                job.status = next_status
                _invalidate_timing_baseline_cache()

        except Exception as e:
            cls_info = classify_error(e)
            logger.error(f"[JOB WORKER {job.job_id}] Research FAILED: {e}", exc_info=True)
            with self._jobs_lock:
                if job.cancellation_requested or job.status == UnifiedJobStatus.CANCELLED.value:
                    if job.status != UnifiedJobStatus.CANCELLED.value:
                        self._transition_job(job, UnifiedJobStatus.CANCELLED.value)
                    job.current_phase = "Cancelled"
                    job.error_code = "CANCELLED"
                    job.recoverable = False
                else:
                    if job.status not in TERMINAL_JOB_STATES:
                        self._transition_job(job, UnifiedJobStatus.FAILED.value)
                    job.current_phase = "Failed"
                    job.error_code = cls_info["error_code"]
                    job.recoverable = cls_info["recoverable"]
                job.completed_at = time.time()
                job.elapsed_time_sec = round(job.completed_at - (job.started_at or job.created_at), 2)
                job.error = str(e)
                self._persist_job(job)


# ============================================================================
# ZERO123++ ASYNC GENERATION JOB MANAGER (CR1-004, CR1-015, CR1-016)
# ============================================================================
class GenerationJobManager(_ManagerBaseMixin):
    _instance: Optional["GenerationJobManager"] = None
    _lock = threading.Lock()

    def __init__(self, db: Optional[YatzarDatabase] = None):
        self._executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="zero123_gpu_worker")
        self._jobs: Dict[str, GenerationJob] = {}
        self._product_to_job: Dict[str, str] = {}
        self._futures: Dict[str, Future] = {}
        self._queue: List[GenerationJob] = []
        self._jobs_lock = threading.RLock()
        self._active_job: Optional[GenerationJob] = None
        self._db = db or YatzarDatabase.get_instance()
        self._load_persisted_jobs()

    @classmethod
    def get_instance(cls) -> "GenerationJobManager":
        with cls._lock:
            if cls._instance is None:
                cls._instance = cls()
            return cls._instance

    def _transition_job(self, job: GenerationJob, next_status: str) -> None:
        job.status = validate_state_transition(job.status, next_status, job_id=job.job_id)

    def _persist_job(
        self,
        job: GenerationJob,
        *,
        raise_on_error: bool = False,
        status_override: Optional[str] = None,
    ) -> None:
        effective_status = status_override or job.status
        try:
            self._db.save_job(
                {
                    "job_id": job.job_id,
                    "job_kind": "zero123plus",
                    "product_id": job.product_id,
                    "product_name": job.product_id,
                    "engine": "sudo-ai/zero123plus-v1.1",
                    "workflow_mode": "img2img_direct",
                    "status": effective_status,
                    "current_phase": job.current_phase,
                    "progress": job.progress,
                    "request_fingerprint": job.request_fingerprint,
                    "root_job_id": job.root_job_id,
                    "parent_job_id": job.parent_job_id,
                    "attempt_number": job.attempt_number,
                    "worker_pid": job.worker_pid,
                    "error": job.error,
                    "error_code": job.error_code,
                    "recoverable": job.recoverable,
                    "payload": {
                        "reference_image": job.reference_image,
                        "num_inference_steps": job.num_inference_steps,
                        "guidance_scale": job.guidance_scale,
                    },
                    "telemetry": {
                        "cold_warm_mode": job.cold_warm_mode,
                        "profile_id": job.profile_id,
                        "model_loaded_at": job.model_loaded_at,
                        "model_load_sec": (
                            round(job.model_loaded_at - job.started_at, 2)
                            if (job.model_loaded_at and job.started_at and job.model_loaded_at >= job.started_at)
                            else None
                        ),
                    },
                    "result": job.result,
                    "created_at": job.created_at,
                    "started_at": job.started_at,
                    "completed_at": job.completed_at,
                    "cancellation_requested": job.cancellation_requested,
                }
            )
            self._db.update_latest_attempt(job.job_id, effective_status, error_code=job.error_code, error=job.error)
        except Exception as e:
            logger.warning(f"[GEN QUEUE] DB persist error for {job.job_id}: {e}")
            if raise_on_error:
                if isinstance(e, PersistenceError):
                    raise
                raise PersistenceError(f"Failed to persist generation job {job.job_id}: {e}") from e

    def _load_persisted_jobs(self) -> None:
        for row in self._db.load_jobs(job_kind="zero123plus"):
            try:
                raw_status = _normalize_loaded_status(row.get("status"))
                p = row.get("payload") or {}
                job = GenerationJob(
                    job_id=row["job_id"],
                    product_id=row["product_id"],
                    reference_image=p.get("reference_image", ""),
                    num_inference_steps=int(p.get("num_inference_steps", 30)),
                    guidance_scale=float(p.get("guidance_scale", 4.0)),
                    request_fingerprint=row.get("request_fingerprint"),
                    root_job_id=row.get("root_job_id") or row["job_id"],
                    parent_job_id=row.get("parent_job_id"),
                    attempt_number=int(row.get("attempt_number", 1)),
                )
                job.created_at = row.get("created_at") or time.time()
                job.started_at = row.get("started_at")
                job.completed_at = row.get("completed_at")
                job.result = row.get("result")
                job.error = row.get("error")
                job.error_code = row.get("error_code")
                job.recoverable = row.get("recoverable")
                job.cancellation_requested = bool(row.get("cancellation_requested", False))

                if raw_status in ACTIVE_JOB_STATES:
                    job.status = UnifiedJobStatus.INTERRUPTED.value
                    job.completed_at = job.completed_at or time.time()
                    job.current_phase = "Interrupted (Server Restart)"
                    job.error_code = "INTERRUPTED_BY_RESTART"
                    job.recoverable = True
                    job.error = job.error or "View synthesis job interrupted by server restart."
                    self._persist_job(job)
                else:
                    job.status = raw_status
                    job.progress = float(row.get("progress") or (1.0 if raw_status == "COMPLETED" else 0.0))
                    job.current_phase = row.get("current_phase") or raw_status.title()

                self._jobs[job.job_id] = job
                self._product_to_job[job.product_id] = job.job_id
            except Exception as e:
                logger.warning(f"[GEN QUEUE] Could not restore job row: {e}")

    def enqueue_synthesis(
        self,
        *,
        product_id: str,
        reference_image: str,
        num_inference_steps: Optional[int] = None,
        guidance_scale: Optional[float] = None,
        seed: Optional[int] = 42,
        profile_id: Optional[str] = None,
        parent_job_id: Optional[str] = None,
        root_job_id: Optional[str] = None,
        attempt_number: int = 1,
    ) -> GenerationJob:
        from services.image_generation_service import resolve_zero123_profile, validate_zero123_seed

        eff_seed = validate_zero123_seed(seed)
        prof = resolve_zero123_profile(
            profile_id=profile_id,
            num_inference_steps=num_inference_steps,
            guidance_scale=guidance_scale,
        )
        eff_steps = int(prof["effective_num_inference_steps"])
        eff_cfg = float(prof["effective_guidance_scale"])
        eff_profile_id = prof["profile_id"]

        fp = compute_request_fingerprint(
            job_kind="zero123plus",
            product_id=product_id,
            reference_image=reference_image,
            engine="zero123plus",
            product_metadata={
                "num_inference_steps": eff_steps,
                "guidance_scale": eff_cfg,
                "seed": eff_seed,
                "profile_id": eff_profile_id,
            },
        )
        with self._jobs_lock:
            if self._db.is_product_deleting(product_id):
                err = ValueError(f"Product '{product_id}' is being deleted; view synthesis submission blocked.")
                setattr(err, "error_code", "PRODUCT_DELETING")
                raise err

            existing_id = self._product_to_job.get(product_id)
            if existing_id and existing_id in self._jobs:
                existing = self._jobs[existing_id]
                if existing.status in ACTIVE_JOB_STATES and existing.request_fingerprint == fp:
                    return existing

            job_id = f"gen-job-{uuid.uuid4().hex[:8]}"
            job = GenerationJob(
                job_id=job_id,
                product_id=product_id,
                reference_image=reference_image,
                num_inference_steps=eff_steps,
                guidance_scale=eff_cfg,
                seed=eff_seed,
                profile_id=eff_profile_id,
                request_fingerprint=fp,
                root_job_id=root_job_id or job_id,
                parent_job_id=parent_job_id,
                attempt_number=attempt_number,
            )
            self._jobs[job_id] = job
            self._product_to_job[product_id] = job_id
            self._queue.append(job)
            self._prune_terminal_jobs(
                self._jobs,
                self._futures,
                protected_job_ids=set(self._product_to_job.values()),
            )
            self._db.record_attempt(
                {
                    "job_id": job.job_id,
                    "root_job_id": job.root_job_id,
                    "parent_job_id": job.parent_job_id,
                    "attempt_number": job.attempt_number,
                    "request_fingerprint": job.request_fingerprint,
                    "status": job.status,
                    "created_at": job.created_at,
                }
            )
            self._persist_job(job, raise_on_error=True)
            fut = self._executor.submit(self._process_generation_job, job)
            self._futures[job_id] = fut
            return job

    def shutdown(self, wait_timeout_sec: float = 5.0) -> Dict[str, Any]:
        """CR1-081: Terminates active Zero123++ workers cleanly on backend shutdown."""
        futs: List[Future] = []
        cancelled: List[str] = []
        with self._jobs_lock:
            for j in self._jobs.values():
                if j.status in ACTIVE_JOB_STATES:
                    j.cancellation_requested = True
                    if j.status in (UnifiedJobStatus.SUBMITTED.value, UnifiedJobStatus.VALIDATING.value, UnifiedJobStatus.QUEUED.value):
                        self._transition_job(j, UnifiedJobStatus.CANCELLED.value)
                        j.completed_at = time.time()
                        j.current_phase = "Cancelled (Shutdown)"
                        if j in self._queue:
                            self._queue.remove(j)
                        self._persist_job(j)
                    if j.worker_pid:
                        terminate_process_tree(j.worker_pid)
                        j.worker_pid = None
                    cancelled.append(j.job_id)
                f = self._futures.get(j.job_id)
                if f is not None and not f.done():
                    futs.append(f)
        if futs:
            futures_wait(futs, timeout=max(0.1, float(wait_timeout_sec)))
        try:
            self._executor.shutdown(wait=False, cancel_futures=True)
        except Exception:
            pass
        return {"manager": "generation", "cancelled_jobs": cancelled, "pending_futures": sum(1 for f in futs if not f.done())}

    def purge_product_jobs(self, product_id: str, wait_timeout_sec: float = 5.0) -> Dict[str, Any]:
        """CR1-026 / CR1-029: Public cancellation + worker termination wait + cleanup."""
        futs: List[Future] = []
        cancelled: List[str] = []
        with self._jobs_lock:
            matching = [j for j in self._jobs.values() if j.product_id == product_id]
            for j in matching:
                if j.status in ACTIVE_JOB_STATES:
                    j.cancellation_requested = True
                    if j.status in (UnifiedJobStatus.SUBMITTED.value, UnifiedJobStatus.VALIDATING.value, UnifiedJobStatus.QUEUED.value):
                        self._transition_job(j, UnifiedJobStatus.CANCELLED.value)
                        j.completed_at = time.time()
                        j.current_phase = "Cancelled"
                        if j in self._queue:
                            self._queue.remove(j)
                    if j.worker_pid:
                        if terminate_process_tree(j.worker_pid):
                            j.worker_pid = None
                    cancelled.append(j.job_id)
                f = self._futures.get(j.job_id)
                if f is not None:
                    futs.append(f)

        deadline = time.monotonic() + float(wait_timeout_sec)
        workers_stopped = True
        for f in futs:
            rem = max(0.05, deadline - time.monotonic())
            try:
                f.result(timeout=rem)
            except Exception:
                pass
            if not f.done():
                workers_stopped = False

        with self._jobs_lock:
            for j in list(self._jobs.values()):
                if j.product_id == product_id and j.worker_pid:
                    if terminate_process_tree(j.worker_pid):
                        j.worker_pid = None
                    else:
                        workers_stopped = False

        if not workers_stopped:
            return {"cancelled_jobs": cancelled, "workers_stopped": False}

        with self._jobs_lock:
            self._product_to_job.pop(product_id, None)
            for j in list(self._jobs.values()):
                if j.product_id == product_id:
                    self._jobs.pop(j.job_id, None)
                    self._futures.pop(j.job_id, None)
                    if j in self._queue:
                        self._queue.remove(j)
        self._db.delete_jobs_for_product(product_id, job_kind="zero123plus")
        return {"cancelled_jobs": cancelled, "workers_stopped": True}

    def get_job(self, identifier: str) -> Optional[GenerationJob]:
        with self._jobs_lock:
            if identifier in self._jobs:
                return self._jobs[identifier]
            jid = self._product_to_job.get(identifier)
            if jid and jid in self._jobs:
                return self._jobs[jid]
            return None

    def _active_remaining_sec(self) -> Optional[float]:
        active = self._active_job
        if not active or active.status != UnifiedJobStatus.RUNNING.value:
            return None
        eta_info = active.to_dict(queue_position=0, db=self._db).get("eta") or {}
        if eta_info.get("reliable") and eta_info.get("estimated_remaining_sec") is not None:
            return float(eta_info["estimated_remaining_sec"])
        return None

    def get_job_status(self, identifier: str) -> Optional[Dict[str, Any]]:
        with self._jobs_lock:
            job = self.get_job(identifier)
            if not job:
                return None
            pos = (self._queue.index(job) + 1) if (job.status == UnifiedJobStatus.QUEUED.value and job in self._queue) else 0
            act_rem = self._active_remaining_sec() if pos > 0 else None
            return job.to_dict(queue_position=pos, db=self._db, active_job_remaining_sec=act_rem)

    def cancel_job(self, identifier: str) -> bool:
        with self._jobs_lock:
            job = self.get_job(identifier)
            if not job or job.status in TERMINAL_JOB_STATES:
                return False
            job.cancellation_requested = True
            if job.status == UnifiedJobStatus.QUEUED.value:
                self._transition_job(job, UnifiedJobStatus.CANCELLED.value)
                job.completed_at = time.time()
                job.current_phase = "Cancelled"
                if job in self._queue:
                    self._queue.remove(job)
                self._persist_job(job)
                return True
            if job.worker_pid:
                terminate_process_tree(job.worker_pid)
            self._persist_job(job)
            return True

    def _process_generation_job(self, job: GenerationJob) -> None:
        gpu_mgr = get_gpu_resource_manager()
        try:
            from services.image_generation_service import ImageGenerationService
        except ImportError:
            from backend.services.image_generation_service import ImageGenerationService

        use_subproc = _should_use_subprocess_worker(ImageGenerationService, "synthesize_views")

        with self._jobs_lock:
            if job.cancellation_requested or job.status == UnifiedJobStatus.CANCELLED.value:
                if job.status != UnifiedJobStatus.CANCELLED.value:
                    self._transition_job(job, UnifiedJobStatus.CANCELLED.value)
                    job.completed_at = time.time()
                    self._persist_job(job)
                if job in self._queue:
                    self._queue.remove(job)
                return
            self._active_job = job
            self._transition_job(job, UnifiedJobStatus.RUNNING.value)
            job.started_at = time.time()
            job.current_phase = "Acquiring GPU Resource & Preflight"
            job.progress = 0.08
            if job in self._queue:
                self._queue.remove(job)
            self._persist_job(job)

        gpu_quarantined = False
        try:
            with gpu_mgr.lease(owner_id=job.job_id, workload="zero123plus"):
                if use_subproc:
                    from services.pixal3d_adapter import unload_pixal3d_pipeline
                    from services.dinov2_service import offload_dinov2_to_cpu

                    unload_pixal3d_pipeline()
                    offload_dinov2_to_cpu()

                    pre_snap = log_memory_snapshot(f"zero123plus.parent_preflight.{job.job_id}", logger)
                    assert_memory_preflight(
                        "zero123plus",
                        snapshot=pre_snap,
                        require_gpu=bool(pre_snap.get("cuda_available")),
                    )

                    rt_dir = WORKER_RUNTIME_DIR / job.job_id
                    rt_dir.mkdir(parents=True, exist_ok=True)
                    spec_file = rt_dir / "spec.json"
                    result_file = rt_dir / "result.json"
                    progress_file = rt_dir / "progress.json"
                    _atomic_write_json(
                        spec_file,
                        {
                            "job_id": job.job_id,
                            "product_id": job.product_id,
                            "reference_image": job.reference_image,
                            "num_inference_steps": job.num_inference_steps,
                            "guidance_scale": job.guidance_scale,
                            "seed": job.seed,
                            "profile_id": job.profile_id,
                        },
                    )

                    cmd = [
                        str(get_python_executable()),
                        "-m",
                        "services.worker_runner",
                        "--worker",
                        "zero123plus",
                        "--spec-file",
                        str(spec_file),
                        "--result-file",
                        str(result_file),
                        "--progress-file",
                        str(progress_file),
                    ]
                    env = os.environ.copy()
                    backend_dir = Path(__file__).resolve().parent.parent
                    env["PYTHONPATH"] = f"{backend_dir};{backend_dir.parent}"

                    def _on_pid(pid: int):
                        job.worker_pid = pid
                        gpu_mgr.update_worker_pid(job.job_id, pid)
                        self._persist_job(job)

                    def _on_prog(phase: str, pct: float):
                        job.current_phase = phase
                        job.progress = min(0.99, float(pct or 0.0))
                        if job.model_loaded_at is None and _is_inference_phase_started("zero123plus", phase, pct):
                            job.model_loaded_at = time.time()

                    sub = run_supervised_subprocess(
                        cmd,
                        env=env,
                        progress_file=progress_file,
                        result_file=result_file,
                        cancellation_check=lambda: job.cancellation_requested,
                        on_pid=_on_pid,
                        on_progress=_on_prog,
                        on_gpu_released=lambda: None,
                        stall_timeout_sec=float(os.environ.get("YATZAR_ZERO123_STALL_TIMEOUT_SEC", "600") or "600"),
                        gpu_job_id=job.job_id,
                    )
                    if sub.get("gpu_quarantined") or not sub.get("termination_confirmed", True):
                        gpu_quarantined = True
                    if sub.get("cancelled"):
                        raise _WorkerCancelledError("View synthesis cancelled and worker process tree terminated.")
                    res = sub.get("result")
                    if not res:
                        err = RuntimeError(
                            sub.get("timed_out_reason")
                            or sub.get("error")
                            or f"Zero123++ worker crashed (exit code {sub['returncode']}): {(sub['stderr'] or sub['stdout'])[:400]}"
                        )
                        setattr(err, "error_code", sub.get("error_code") or ("WORKER_TIMEOUT" if sub.get("timed_out_reason") else "WORKER_CRASHED"))
                        raise err
                    if not res.get("success"):
                        err = RuntimeError(res.get("error") or "Zero123++ generation failed")
                        setattr(err, "error_code", res.get("error_code") or "INTERNAL_EXECUTION_ERROR")
                        setattr(err, "memory_telemetry", res.get("memory_snapshot"))
                        raise err
                else:
                    svc = ImageGenerationService.get_instance()
                    res = svc.synthesize_views(
                        image_input=job.reference_image,
                        product_id=job.product_id,
                        num_inference_steps=job.num_inference_steps,
                        guidance_scale=job.guidance_scale,
                        seed=job.seed,
                        profile_id=job.profile_id,
                    )

            with self._jobs_lock:
                if job.cancellation_requested:
                    self._transition_job(job, UnifiedJobStatus.CANCELLED.value)
                    job.completed_at = time.time()
                    job.current_phase = "Cancelled"
                    self._persist_job(job)
                else:
                    next_status = validate_state_transition(job.status, UnifiedJobStatus.COMPLETED.value, job_id=job.job_id)
                    job.completed_at = time.time()
                    job.progress = 1.0
                    job.current_phase = "Complete"
                    job.generation_time_sec = res.get("generation_time_sec") or round(job.completed_at - (job.started_at or job.created_at), 2)
                    job.result = res
                    # CR1-078: Durable DB write before flipping state to COMPLETED
                    self._persist_job(job, raise_on_error=True, status_override=next_status)
                    job.status = next_status
                    _invalidate_timing_baseline_cache()

        except _WorkerCancelledError as cancel_exc:
            with self._jobs_lock:
                self._transition_job(job, UnifiedJobStatus.CANCELLED.value)
                job.completed_at = time.time()
                job.current_phase = "Cancelled"
                job.error = str(cancel_exc)
                job.error_code = "CANCELLED"
                job.recoverable = False
                self._persist_job(job)
        except Exception as exc:
            cls_info = classify_error(exc)
            explicit_err_code = getattr(exc, "error_code", None)
            with self._jobs_lock:
                if job.cancellation_requested:
                    self._transition_job(job, UnifiedJobStatus.CANCELLED.value)
                    job.current_phase = "Cancelled"
                else:
                    self._transition_job(job, UnifiedJobStatus.FAILED.value)
                    job.current_phase = "Failed"
                job.completed_at = time.time()
                job.error = str(exc)
                job.error_code = explicit_err_code or cls_info["error_code"]
                job.recoverable = getattr(exc, "recoverable", cls_info["recoverable"])
                self._persist_job(job)
        finally:
            if not gpu_quarantined:
                job.worker_pid = None
            with self._jobs_lock:
                self._active_job = None


class _WorkerCancelledError(RuntimeError):
    error_code = "CANCELLED"


# ============================================================================
# RECONSTRUCTION QUEUE MANAGER (SERIALIZED, PERSISTENT, SUPERVISED)
# ============================================================================
class ReconstructionQueueManager(_ManagerBaseMixin):
    _instance: Optional["ReconstructionQueueManager"] = None
    _lock = threading.Lock()

    def __init__(self, db: Optional[YatzarDatabase] = None):
        self._executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="reconstruct_gpu_worker")
        self._queue: List[ReconstructionJob] = []
        self._jobs: Dict[str, ReconstructionJob] = {}
        self._product_to_job: Dict[str, str] = {}
        self._futures: Dict[str, Future] = {}
        self._queue_lock = threading.RLock()
        self._gpu_inference_lock = get_gpu_resource_manager().mutex
        self._active_job: Optional[ReconstructionJob] = None
        self._db = db or YatzarDatabase.get_instance()
        self._load_persisted_jobs()

    @classmethod
    def get_instance(cls) -> "ReconstructionQueueManager":
        with cls._lock:
            if cls._instance is None:
                cls._instance = ReconstructionQueueManager()
            return cls._instance

    def _transition_job(self, job: ReconstructionJob, next_status: str) -> None:
        job.status = validate_state_transition(job.status, next_status, job_id=job.job_id)

    def _persist_job(
        self,
        job: ReconstructionJob,
        *,
        raise_on_error: bool = False,
        status_override: Optional[str] = None,
    ) -> None:
        effective_status = status_override or job.status
        try:
            self._db.save_job(
                {
                    "job_id": job.job_id,
                    "job_kind": "reconstruction",
                    "product_id": job.product_id,
                    "product_name": job.product_name,
                    "engine": job.engine,
                    "workflow_mode": (job.product_metadata or {}).get("workflow_mode", ""),
                    "status": effective_status,
                    "current_phase": job.current_phase,
                    "progress": job.progress,
                    "request_fingerprint": job.request_fingerprint,
                    "root_job_id": job.root_job_id,
                    "parent_job_id": job.parent_job_id,
                    "attempt_number": job.attempt_number,
                    "worker_pid": job.worker_pid,
                    "retry_reason": job.retry_reason,
                    "error": job.error,
                    "error_code": job.error_code,
                    "recoverable": job.recoverable,
                    "payload": {"reference_image": job.reference_image},
                    "metadata": job.product_metadata,
                    "telemetry": {
                        "cold_warm_mode": job.cold_warm_mode,
                        "profile_id": (job.product_metadata or {}).get("profile_id"),
                        "model_loaded_at": job.model_loaded_at,
                        "model_load_sec": (
                            round(job.model_loaded_at - job.started_at, 2)
                            if (job.model_loaded_at and job.started_at and job.model_loaded_at >= job.started_at)
                            else None
                        ),
                    },
                    "result": job.result,
                    "created_at": job.created_at,
                    "started_at": job.started_at,
                    "completed_at": job.completed_at,
                    "cancellation_requested": job.cancellation_requested,
                }
            )
            self._db.update_latest_attempt(job.job_id, effective_status, error_code=job.error_code, error=job.error)
        except Exception as e:
            logger.warning(f"[RECONSTRUCT QUEUE] Could not persist job {job.job_id}: {e}")
            if raise_on_error:
                if isinstance(e, PersistenceError):
                    raise
                raise PersistenceError(f"Failed to persist reconstruction job {job.job_id}: {e}") from e

    def _load_persisted_jobs(self) -> None:
        for row in self._db.load_jobs(job_kind="reconstruction"):
            try:
                raw_status = _normalize_loaded_status(row.get("status"))
                payload = row.get("payload") or {}
                job = ReconstructionJob(
                    job_id=row["job_id"],
                    product_id=row["product_id"],
                    product_name=row.get("product_name", "Asset"),
                    reference_image=payload.get("reference_image", ""),
                    engine=row.get("engine", "Pixal3D"),
                    product_metadata=row.get("metadata") or {},
                    request_fingerprint=row.get("request_fingerprint"),
                    root_job_id=row.get("root_job_id") or row["job_id"],
                    parent_job_id=row.get("parent_job_id"),
                    attempt_number=int(row.get("attempt_number", 1) or 1),
                    retry_reason=row.get("retry_reason"),
                    initial_status=raw_status,
                )
                job.created_at = row.get("created_at") or time.time()
                job.started_at = row.get("started_at")
                job.completed_at = row.get("completed_at")
                job.result = row.get("result")
                job.error = row.get("error")
                job.error_code = row.get("error_code")
                job.recoverable = row.get("recoverable")
                job.cancellation_requested = bool(row.get("cancellation_requested", False))

                if raw_status in ACTIVE_JOB_STATES:
                    job.status = UnifiedJobStatus.INTERRUPTED.value
                    job.completed_at = job.completed_at or time.time()
                    job.progress = 0.0
                    job.current_phase = "Interrupted (Server Restart)"
                    job.error_code = "INTERRUPTED_BY_RESTART"
                    job.recoverable = True
                    job.error = job.error or "Reconstruction job interrupted by backend restart."
                    job.worker_pid = None
                    self._persist_job(job)
                elif raw_status == UnifiedJobStatus.COMPLETED.value:
                    job.progress = 1.0
                    job.current_phase = "Complete"
                else:
                    job.current_phase = row.get("current_phase") or raw_status.title()

                self._jobs[job.job_id] = job
                self._product_to_job[job.product_id] = job.job_id
            except Exception as e:
                logger.warning(f"[RECONSTRUCT QUEUE] Error restoring persisted job: {e}")

    def enqueue_reconstruction(
        self,
        product_id: str,
        reference_image: str,
        product_name: str,
        engine: str = "Pixal3D",
        product_metadata: Optional[Dict[str, Any]] = None,
        *,
        parent_job_id: Optional[str] = None,
        root_job_id: Optional[str] = None,
        attempt_number: int = 1,
        retry_reason: Optional[str] = None,
        allow_duplicate: bool = False,
    ) -> ReconstructionJob:
        if not reference_image or not str(reference_image).strip():
            logger.error(f"[RECONSTRUCT QUEUE] Rejected: Missing approved reference image for '{product_name}' ({product_id})")
            raise ValueError("Missing approved reference image for 3D reconstruction")

        valid_engines = ("pixal3d", "tencentarc/pixal3d", "pixal3d-mv", "pixal3d_mv", "multiview", "multi-view")
        if engine.strip().lower() not in valid_engines:
            logger.error(f"[RECONSTRUCT QUEUE] Rejected: Unsupported reconstruction engine '{engine}'")
            err = ValueError(f"Unsupported reconstruction engine: '{engine}'. Sole production engine is TencentARC/Pixal3D.")
            setattr(err, "error_code", "UNSUPPORTED_ENGINE")
            raise err

        clean_meta = dict(product_metadata or {})
        fp = compute_request_fingerprint(
            job_kind="reconstruction",
            product_id=product_id,
            reference_image=reference_image,
            engine=engine,
            product_metadata=clean_meta,
        )

        with self._queue_lock:
            if self._db.is_product_deleting(product_id):
                err = ValueError(f"Product '{product_id}' is being deleted; reconstruction job rejected.")
                setattr(err, "error_code", "PRODUCT_DELETING")
                raise err

            # CR1-012: Deduplicate / reattach ONLY when product_id AND request_fingerprint match an active job
            if not allow_duplicate:
                for active_candidate in list(self._jobs.values()):
                    if (
                        active_candidate.product_id == product_id
                        and active_candidate.status in ACTIVE_JOB_STATES
                        and active_candidate.request_fingerprint == fp
                    ):
                        logger.info(
                            f"[RECONSTRUCT QUEUE] Reattaching to matching active job {active_candidate.job_id} "
                            f"(product={product_id}, fingerprint={fp[:10]})"
                        )
                        return active_candidate

            job_id = f"rec-job-{uuid.uuid4().hex[:8]}"
            job = ReconstructionJob(
                job_id=job_id,
                product_id=product_id,
                product_name=product_name,
                reference_image=reference_image,
                engine=engine,
                product_metadata=clean_meta,
                request_fingerprint=fp,
                root_job_id=root_job_id or job_id,
                parent_job_id=parent_job_id,
                attempt_number=attempt_number,
                retry_reason=retry_reason,
                initial_status=UnifiedJobStatus.QUEUED.value,
            )
            self._jobs[job_id] = job
            self._product_to_job[product_id] = job_id
            self._queue.append(job)
            self._prune_terminal_jobs(
                self._jobs,
                self._futures,
                protected_job_ids=set(self._product_to_job.values()),
            )

            self._db.record_attempt(
                {
                    "job_id": job.job_id,
                    "root_job_id": job.root_job_id,
                    "parent_job_id": job.parent_job_id,
                    "attempt_number": job.attempt_number,
                    "request_fingerprint": job.request_fingerprint,
                    "status": job.status,
                    "created_at": job.created_at,
                }
            )
            self._persist_job(job, raise_on_error=True)

            logger.info(f"[RECONSTRUCT QUEUE] Enqueued {job_id} (attempt #{attempt_number}, fp={fp[:10]}) for '{product_name}'")
            fut = self._executor.submit(self._process_queue_item, job)
            self._futures[job_id] = fut
            return job

    def shutdown(self, wait_timeout_sec: float = 5.0) -> Dict[str, Any]:
        """CR1-081: Terminates active reconstruction workers cleanly on backend shutdown."""
        futs: List[Future] = []
        cancelled: List[str] = []
        with self._queue_lock:
            for j in self._jobs.values():
                if j.status in ACTIVE_JOB_STATES:
                    j.cancellation_requested = True
                    if j.status in (UnifiedJobStatus.SUBMITTED.value, UnifiedJobStatus.VALIDATING.value, UnifiedJobStatus.QUEUED.value):
                        self._transition_job(j, UnifiedJobStatus.CANCELLED.value)
                        j.completed_at = time.time()
                        j.current_phase = "Cancelled (Shutdown)"
                        if j in self._queue:
                            self._queue.remove(j)
                        self._persist_job(j)
                    if j.worker_pid:
                        terminate_process_tree(j.worker_pid)
                        j.worker_pid = None
                    cancelled.append(j.job_id)
                f = self._futures.get(j.job_id)
                if f is not None and not f.done():
                    futs.append(f)
        if futs:
            futures_wait(futs, timeout=max(0.1, float(wait_timeout_sec)))
        try:
            self._executor.shutdown(wait=False, cancel_futures=True)
        except Exception:
            pass
        return {"manager": "reconstruction", "cancelled_jobs": cancelled, "pending_futures": sum(1 for f in futs if not f.done())}

    def purge_product_jobs(self, product_id: str, wait_timeout_sec: float = 5.0) -> Dict[str, Any]:
        """
        CR1-026 / CR1-029: Public cancellation + active worker termination wait + cleanup
        replacing direct API manipulation of private queue dictionaries & locks.
        """
        futs: List[Future] = []
        cancelled: List[str] = []
        with self._queue_lock:
            for j in list(self._jobs.values()):
                if j.product_id == product_id:
                    if j.status in ACTIVE_JOB_STATES:
                        j.cancellation_requested = True
                        if j.status in (UnifiedJobStatus.SUBMITTED.value, UnifiedJobStatus.VALIDATING.value, UnifiedJobStatus.QUEUED.value):
                            self._transition_job(j, UnifiedJobStatus.CANCELLED.value)
                            j.completed_at = time.time()
                            j.current_phase = "Cancelled"
                            if j in self._queue:
                                self._queue.remove(j)
                        if j.worker_pid:
                            if terminate_process_tree(j.worker_pid):
                                j.worker_pid = None
                        cancelled.append(j.job_id)
                    f = self._futures.get(j.job_id)
                    if f is not None:
                        futs.append(f)

        deadline = time.monotonic() + float(wait_timeout_sec)
        workers_stopped = True
        for f in futs:
            rem = max(0.05, deadline - time.monotonic())
            try:
                f.result(timeout=rem)
            except Exception:
                pass
            if not f.done():
                workers_stopped = False

        with self._queue_lock:
            for j in list(self._jobs.values()):
                if j.product_id == product_id and j.worker_pid:
                    if terminate_process_tree(j.worker_pid):
                        j.worker_pid = None
                    else:
                        workers_stopped = False

        if not workers_stopped:
            return {"cancelled_jobs": cancelled, "workers_stopped": False}

        with self._queue_lock:
            self._product_to_job.pop(product_id, None)
            for j in list(self._jobs.values()):
                if j.product_id == product_id:
                    self._jobs.pop(j.job_id, None)
                    self._futures.pop(j.job_id, None)
                    if j in self._queue:
                        self._queue.remove(j)
        self._db.delete_jobs_for_product(product_id, job_kind="reconstruction")
        return {"cancelled_jobs": cancelled, "workers_stopped": True}

    def cancel_reconstruction(self, product_id_or_job_id: str) -> bool:
        """
        CR1-013: Genuine cancellation:
          - QUEUED jobs transition to CANCELLED immediately.
          - RUNNING jobs terminate their supervised worker process tree and only report
            CANCELLED once worker termination completes (or queue worker handles cleanup).
        """
        with self._queue_lock:
            job = self.get_job_by_id_or_product(product_id_or_job_id)
            if not job:
                return False

            if job.status in TERMINAL_JOB_STATES:
                return job.status == UnifiedJobStatus.CANCELLED.value

            job.cancellation_requested = True

            if job.status in (UnifiedJobStatus.SUBMITTED.value, UnifiedJobStatus.VALIDATING.value, UnifiedJobStatus.QUEUED.value):
                self._transition_job(job, UnifiedJobStatus.CANCELLED.value)
                job.completed_at = time.time()
                job.current_phase = "Cancelled"
                if job in self._queue:
                    self._queue.remove(job)
                self._persist_job(job)
                logger.info(f"[RECONSTRUCT QUEUE] Cancelled queued job {job.job_id}")
                return True

            if job.status == UnifiedJobStatus.RUNNING.value:
                pid = job.worker_pid
                terminated_ok = True
                if pid:
                    terminated_ok = terminate_process_tree(pid)
                    if terminated_ok:
                        job.worker_pid = None
                if terminated_ok:
                    self._transition_job(job, UnifiedJobStatus.CANCELLED.value)
                    job.completed_at = time.time()
                    job.current_phase = "Cancelled"
                    job.error_code = "CANCELLED"
                    job.recoverable = False
                    self._persist_job(job)
                    logger.info(f"[RECONSTRUCT QUEUE] Terminated active inference job {job.job_id} (pid={pid})")
                else:
                    try:
                        get_gpu_resource_manager().quarantine_gpu(
                            f"Reconstruction worker PID {pid} termination unconfirmed during cancellation",
                            job_id=job.job_id,
                            unresolved_processes=[{"pid": pid, "create_time": None}],
                        )
                    except Exception:
                        pass
                    job.current_phase = "Cancelling (Worker Termination Unconfirmed)"
                    self._persist_job(job)
                return True

            return False

    def retry_reconstruction(self, product_id_or_job_id: str, reason: str = "User requested retry") -> ReconstructionJob:
        """
        CR1-014: Retries an existing job while preserving root_job_id, parent_job_id,
        and incrementing attempt_number. Fails if attempting to retry an active RUNNING job.
        """
        with self._queue_lock:
            old_job = self.get_job_by_id_or_product(product_id_or_job_id)
            if not old_job:
                raise ValueError(f"No existing reconstruction job found for '{product_id_or_job_id}'")

            if old_job.status == UnifiedJobStatus.QUEUED.value:
                self._transition_job(old_job, UnifiedJobStatus.CANCELLED.value)
                old_job.cancellation_requested = True
                old_job.completed_at = time.time()
                if old_job in self._queue:
                    self._queue.remove(old_job)
                self._persist_job(old_job)
            elif old_job.status == UnifiedJobStatus.RUNNING.value:
                raise ValueError(f"Cannot retry job '{old_job.job_id}' while still RUNNING; cancel it first.")

            return self.enqueue_reconstruction(
                product_id=old_job.product_id,
                reference_image=old_job.reference_image,
                product_name=old_job.product_name,
                engine=old_job.engine,
                product_metadata=old_job.product_metadata,
                parent_job_id=old_job.job_id,
                root_job_id=old_job.root_job_id or old_job.job_id,
                attempt_number=old_job.attempt_number + 1,
                retry_reason=reason,
                allow_duplicate=True,
            )

    def get_job_by_id_or_product(self, identifier: str) -> Optional[ReconstructionJob]:
        with self._queue_lock:
            if identifier in self._jobs:
                return self._jobs[identifier]
            job_id = self._product_to_job.get(identifier)
            if job_id and job_id in self._jobs:
                return self._jobs[job_id]
            return None

    def _active_remaining_sec(self) -> Optional[float]:
        active = self._active_job
        if not active or active.status != UnifiedJobStatus.RUNNING.value:
            return None
        eta_info = active.to_dict(queue_position=0, db=self._db).get("eta") or {}
        if eta_info.get("reliable") and eta_info.get("estimated_remaining_sec") is not None:
            return float(eta_info["estimated_remaining_sec"])
        return None

    def get_queue_status(self) -> Dict[str, Any]:
        with self._queue_lock:
            act_rem = self._active_remaining_sec()
            queued_jobs = [
                j.to_dict(queue_position=idx + 1, db=self._db, active_job_remaining_sec=act_rem)
                for idx, j in enumerate(self._queue)
                if j.status == UnifiedJobStatus.QUEUED.value
            ]
            active_job_dict = self._active_job.to_dict(queue_position=0, db=self._db) if self._active_job else None
            gpu_status = get_gpu_resource_manager().get_status()
            return {
                "active_job": active_job_dict,
                "is_gpu_busy": bool(self._active_job) or bool(gpu_status.get("busy")),
                "gpu_owner": gpu_status.get("owner"),
                "queued_count": len(queued_jobs),
                "queue": queued_jobs,
                "max_concurrency": 1,
            }

    def get_job_status(self, identifier: str) -> Optional[Dict[str, Any]]:
        with self._queue_lock:
            job = self.get_job_by_id_or_product(identifier)
            if not job:
                return None
            pos = 0
            if job.status == UnifiedJobStatus.QUEUED.value and job in self._queue:
                pos = self._queue.index(job) + 1
            act_rem = self._active_remaining_sec() if pos > 0 else None
            out = job.to_dict(queue_position=pos, db=self._db, active_job_remaining_sec=act_rem)
            out["attempts"] = self._db.get_attempt_history(job.root_job_id)
            return out

    def _run_subprocess_reconstruction(
        self,
        *,
        job: ReconstructionJob,
        is_mv: bool,
        effective_ref: str,
        meta: Dict[str, Any],
        output_glb_path: Path,
        gpu_mgr: Any,
        on_gpu_released: Callable[[], None],
    ) -> Dict[str, Any]:
        worker_type = "pixal3d_mv" if is_mv else "pixal3d"
        rt_dir = WORKER_RUNTIME_DIR / job.job_id
        rt_dir.mkdir(parents=True, exist_ok=True)
        spec_file = rt_dir / "spec.json"
        result_file = rt_dir / "result.json"
        progress_file = rt_dir / "progress.json"

        _atomic_write_json(
            spec_file,
            {
                "job_id": job.job_id,
                "product_id": job.product_id,
                "product_name": job.product_name,
                "reference_image": effective_ref,
                "approved_views": meta.get("approved_views") or meta.get("multi_view_images") or [],
                "allow_generated_views": bool(meta.get("allow_generated_views", False)),
                "output_glb_path": str(output_glb_path),
                "engine": job.engine,
            },
        )
        cmd = [
            str(get_python_executable()),
            "-m",
            "services.worker_runner",
            "--worker",
            worker_type,
            "--spec-file",
            str(spec_file),
            "--result-file",
            str(result_file),
            "--progress-file",
            str(progress_file),
        ]
        env = os.environ.copy()
        backend_dir = Path(__file__).resolve().parent.parent
        env["PYTHONPATH"] = f"{backend_dir};{backend_dir.parent}"

        def _on_pid(pid: int):
            job.worker_pid = pid
            gpu_mgr.update_worker_pid(job.job_id, pid)
            self._persist_job(job)

        def _on_prog(phase: str, pct: float):
            job.current_phase = phase
            job.progress = min(0.99, float(pct or 0.0))
            if job.model_loaded_at is None and _is_inference_phase_started("reconstruction", phase, pct):
                job.model_loaded_at = time.time()
            self._persist_job(job)

        stall_limit = float(os.environ.get("YATZAR_RECONSTRUCT_STALL_TIMEOUT_SEC", "1800") or "1800")
        sub = run_supervised_subprocess(
            cmd,
            env=env,
            progress_file=progress_file,
            result_file=result_file,
            cancellation_check=lambda: job.cancellation_requested,
            on_pid=_on_pid,
            on_progress=_on_prog,
            on_gpu_released=on_gpu_released,
            stall_timeout_sec=stall_limit,
            gpu_job_id=job.job_id,
        )
        res = sub.get("result")
        if sub.get("job_object_failed"):
            err = RuntimeError(sub.get("error") or "Windows Job Object assignment failed during worker startup")
            setattr(err, "error_code", "JOB_OBJECT_ASSIGNMENT_FAILED")
            setattr(err, "recoverable", False)
            raise err
        if sub.get("cancelled"):
            if not sub.get("termination_confirmed", True):
                err = RuntimeError(
                    f"Cancellation requested for {job.job_id}, but worker PID {sub.get('pid')} termination could not be confirmed; GPU resource quarantined."
                )
                setattr(err, "error_code", "GPU_RESOURCE_QUARANTINED")
                setattr(err, "recoverable", False)
                raise err
            raise _WorkerCancelledError(f"Reconstruction {job.job_id} cancelled cleanly.")
        if not res:
            err = RuntimeError(
                sub.get("timed_out_reason")
                or f"Worker {worker_type} exited unexpectedly (code {sub['returncode']}): {(sub['stderr'] or sub['stdout'])[:500]}"
            )
            setattr(err, "error_code", "WORKER_TIMEOUT" if sub.get("timed_out_reason") else "WORKER_CRASHED")
            raise err
        if not res.get("success"):
            err = RuntimeError(res.get("error") or f"{worker_type} worker failed")
            setattr(err, "error_code", res.get("error_code") or "INTERNAL_EXECUTION_ERROR")
            raise err

        input_lineage = {
            "workflow_mode": meta.get("workflow_mode") or ("multiview_explicit" if is_mv else "single_view"),
            "engine_requested": job.engine,
            "primary_reference": effective_ref,
            "original_reference": job.reference_image,
            "prepared_reference": meta.get("prepared_path"),
            "selected_image_id": meta.get("selected_image_id"),
            "selected_image_ids": meta.get("selected_image_ids") or [],
            "selection_source": meta.get("selection_source"),
            "reference_viewpoint": meta.get("reference_viewpoint"),
            "manual_overrides": meta.get("manual_overrides") or [],
            "is_generated": bool(meta.get("is_generated", False)),
            **({"view_lineage": res.get("view_lineage", []), "num_views": res.get("num_views")} if is_mv else {}),
        }

        canonical_url = f"/cache/models/{output_glb_path.name}"
        return {
            **res,
            "success": True,
            "asset_id": job.product_id,
            "model_filename": output_glb_path.name,
            "canonical_url": canonical_url,
            "model_url": build_asset_url(canonical_url),
            "local_path": str(output_glb_path),
            "format": "GLB",
            "request_token": job.job_id,
            "reconstruction_engine": "Multi-View Pixal3D" if is_mv else "Pixal3D",
            "is_multiview": bool(is_mv),
            "selected_image_id": meta.get("selected_image_id"),
            "selected_image_ids": meta.get("selected_image_ids") or [],
            "selection_source": meta.get("selection_source"),
            "reference_viewpoint": meta.get("reference_viewpoint"),
            "manual_overrides": meta.get("manual_overrides") or [],
            "input_lineage": input_lineage,
            "generation_time_sec": res.get("generation_time_sec") or res.get("wall_clock_sec"),
        }

    def _process_queue_item(self, job: ReconstructionJob) -> None:
        """Single-threaded serialized GPU queue processor with CPU postprocessing outside GPU lease."""
        gpu_mgr = get_gpu_resource_manager()
        lease_released = False

        def _release_lease_once():
            nonlocal lease_released
            if not lease_released:
                lease_released = True
                gpu_mgr.release(expected_owner_id=job.job_id)

        with self._queue_lock:
            if job.cancellation_requested or job.status == UnifiedJobStatus.CANCELLED.value:
                if job.status != UnifiedJobStatus.CANCELLED.value:
                    self._transition_job(job, UnifiedJobStatus.CANCELLED.value)
                    job.completed_at = time.time()
                    job.current_phase = "Cancelled"
                    self._persist_job(job)
                if job in self._queue:
                    self._queue.remove(job)
                return

            self._active_job = job
            self._transition_job(job, UnifiedJobStatus.RUNNING.value)
            job.started_at = time.time()
            job.current_phase = "Acquiring GPU Resource & Preflight"
            if job in self._queue:
                self._queue.remove(job)
            self._persist_job(job)

        try:
            from services.dinov2_service import offload_dinov2_to_cpu
        except ImportError:
            from backend.services.dinov2_service import offload_dinov2_to_cpu

        service = ReconstructionService.get_instance()
        # CR1-018: Authoritative job & product identity CANNOT be overridden by caller metadata
        caller_meta = dict(job.product_metadata or {})
        caller_meta.pop("job_id", None)
        caller_meta.pop("request_fingerprint", None)
        meta = {
            **caller_meta,
            "name": job.product_name,
            "id": job.product_id,
            "product_id": job.product_id,
            "job_id": job.job_id,
        }

        is_single_forced = bool(meta.get("single_view_only", False))
        is_mv = (
            job.engine.lower() in ("pixal3d-mv", "pixal3d_mv", "multiview", "multi-view")
            or meta.get("workflow_mode") == "multiview_explicit"
            or bool(meta.get("force_multiview", False))
        ) and not is_single_forced
        workload_key = "pixal3d_mv" if is_mv else "pixal3d"

        use_subproc = _should_use_subprocess_worker(
            ReconstructionService,
            "generate_3d_asset",
            service_instance=service,
        )
        result: Dict[str, Any] = {}

        try:
            gpu_mgr.acquire_blocking(owner_id=job.job_id, workload=workload_key)
            try:
                if job.cancellation_requested:
                    raise _WorkerCancelledError(f"Job {job.job_id} cancelled before execution.")

                offload_dinov2_to_cpu()
                try:
                    import gc
                    import torch
                    gc.collect()
                    if torch.cuda.is_available():
                        torch.cuda.empty_cache()
                except Exception:
                    pass

                before_snap = log_memory_snapshot(f"{workload_key}.before_inference.{job.job_id}", logger)
                assert_memory_preflight(
                    workload_key,
                    snapshot=before_snap,
                    require_gpu=bool(before_snap.get("cuda_available")),
                )

                if use_subproc:
                    safe_id = sanitize_product_id(job.product_id, fallback_prefix="prod")
                    engine_tag = "pixal3d_mv" if is_mv else "pixal3d"
                    output_glb_filename = f"{safe_id}_{engine_tag}_{job.job_id}_{int(time.time() * 1000)}.glb"
                    output_glb_path = MODELS_OUTPUT_DIR / output_glb_filename
                    effective_ref = str(meta.get("prepared_path") or job.reference_image)

                    result = self._run_subprocess_reconstruction(
                        job=job,
                        is_mv=is_mv,
                        effective_ref=effective_ref,
                        meta=meta,
                        output_glb_path=output_glb_path,
                        gpu_mgr=gpu_mgr,
                        on_gpu_released=_release_lease_once,
                    )
                else:
                    def progress_callback(phase: str, pct: float):
                        job.current_phase = phase
                        job.progress = min(0.99, float(pct or 0.0))
                        job.cold_warm_mode = "warm_in_process"
                        if job.model_loaded_at is None and _is_inference_phase_started("reconstruction", phase, pct):
                            job.model_loaded_at = time.time()
                        logger.info(f"[PIXAL3D PROGRESS {job.job_id}] {phase} ({int(pct*100)}%)")

                    result = service.generate_3d_asset(
                        reference_image=job.reference_image,
                        product_metadata=meta,
                        engine=job.engine,
                        progress_callback=progress_callback,
                    )
            finally:
                # CR1-019: Release exclusive GPU ownership BEFORE CPU-only trimesh validation
                _release_lease_once()

            if job.cancellation_requested or job.status == UnifiedJobStatus.CANCELLED.value or self._db.is_product_deleting(job.product_id):
                # Remove newly generated file if product deletion happened mid-flight so no orphan remains
                local_tmp = str(result.get("local_path") or result.get("output_path") or "")
                if local_tmp and os.path.exists(local_tmp) and self._db.is_product_deleting(job.product_id):
                    try:
                        os.unlink(local_tmp)
                    except Exception:
                        pass
                raise _WorkerCancelledError(f"Job {job.job_id} cancelled or product deleted during reconstruction.")

            if result.get("success"):
                with self._queue_lock:
                    job.current_phase = "Validating 3D Mesh Topology (CPU)"
                    job.progress = 0.99

                local_path_str = str(result.get("local_path") or result.get("output_path") or "").strip()
                if not local_path_str or not os.path.isfile(local_path_str):
                    raise ArtifactValidationError(
                        f"Reconstruction completed without an existing output GLB file: '{local_path_str or '<missing>'}'",
                        error_code="ARTIFACT_MISSING",
                    )

                val_result = dict(
                    result.get("validation")
                    or service.validate_mesh_asset(local_path_str)
                    or {}
                )
                if val_result.get("error"):
                    raise ArtifactValidationError(
                        f"Mesh asset validation failed for '{local_path_str}': {val_result.get('error')}",
                        error_code="INVALID_GLB_STRUCTURE",
                    )

                actual_gen_sec = result.get("generation_time_sec")
                if actual_gen_sec is None and job.started_at:
                    actual_gen_sec = round(time.time() - job.started_at, 2)
                actual_gen_ms = result.get("generation_time_ms")
                if actual_gen_ms is None and actual_gen_sec is not None:
                    actual_gen_ms = int(actual_gen_sec * 1000)

                raw_mesh = dict(result.get("mesh_telemetry") or result.get("mesh_stats") or {})
                vertex_count = val_result.get("vertices") if val_result.get("vertices") is not None else raw_mesh.get("vertices", raw_mesh.get("vertex_count", 0))
                face_count = val_result.get("triangles") if val_result.get("triangles") is not None else raw_mesh.get("triangles", raw_mesh.get("faces", raw_mesh.get("face_count", 0)))
                watertight_val = val_result.get("is_watertight")
                if watertight_val is None:
                    watertight_val = raw_mesh.get("is_watertight", raw_mesh.get("watertight"))
                euler_val = val_result.get("euler_characteristic")
                if euler_val is None:
                    euler_val = raw_mesh.get("euler_characteristic")
                components_val = val_result.get("components")
                if components_val is None:
                    components_val = raw_mesh.get("components")
                val_result["components"] = components_val
                if "mesh_stats" in val_result and isinstance(val_result["mesh_stats"], dict):
                    val_result["mesh_stats"]["components"] = components_val
                raw_mesh["components"] = components_val

                merged_warnings = list(val_result.get("qa_warnings") or result.get("qa_warnings") or [])
                if components_val is not None and components_val > 5 and not any("disconnected shell components" in w for w in merged_warnings):
                    merged_warnings.append(
                        f"Mesh contains {components_val} disconnected shell components; small floating fragments may require cleanup."
                    )
                val_result["qa_warnings"] = merged_warnings

                canonical_model_url = f"/cache/models/{os.path.basename(local_path_str)}"
                resolved_model_url = result.get("model_url") or build_asset_url(canonical_model_url)
                completed_ts = time.time()

                pending_result = {
                    "success": True,
                    "job_id": job.job_id,
                    "asset_id": job.product_id,
                    "input_image": getattr(job, "reference_image", ""),
                    "model_url": resolved_model_url,
                    "canonical_url": result.get("canonical_url") or canonical_model_url,
                    "model_path": local_path_str,
                    "local_path": local_path_str,
                    "model_filename": result.get("model_filename") or os.path.basename(local_path_str),
                    "format": result.get("format", "GLB"),
                    "reconstruction_engine": result.get("reconstruction_engine", job.engine),
                    "is_multiview": bool(result.get("is_multiview", is_mv)),
                    "generation_time_sec": actual_gen_sec,
                    "generation_time_ms": actual_gen_ms,
                    "call_count": result.get("call_count", 1),
                    "request_token": result.get("request_token", job.job_id),
                    "selected_image_id": result.get("selected_image_id") or meta.get("selected_image_id"),
                    "selected_image_ids": result.get("selected_image_ids") or meta.get("selected_image_ids") or [],
                    "selection_source": result.get("selection_source") or meta.get("selection_source"),
                    "reference_viewpoint": result.get("reference_viewpoint") or meta.get("reference_viewpoint"),
                    "manual_overrides": result.get("manual_overrides") or meta.get("manual_overrides") or [],
                    "input_lineage": result.get("input_lineage") or {},
                    "cleanup_preview": result.get("cleanup_preview"),
                    "cleanup_comparisons": result.get("cleanup_comparisons") or (
                        [result["cleanup_preview"]] if result.get("cleanup_preview") else []
                    ),
                    "telemetry": {
                        **(result.get("telemetry") or {}),
                        "device_telemetry": get_device_telemetry(),
                    },
                    "mesh_telemetry": raw_mesh,
                    "mesh_stats": {
                        "vertex_count": vertex_count,
                        "face_count": face_count,
                        "watertight": watertight_val,
                        "euler_characteristic": euler_val,
                        "components": components_val,
                    },
                    "validation": val_result,
                    "qa_warnings": merged_warnings,
                    "status": "MODEL_READY" if val_result.get("valid", True) else "VALIDATION_WARNING",
                }

                # CR1-V010 / CR1-V011 / CR1-V012: Single atomic SQLite transaction validates & registers
                # the artifact AND persists COMPLETED job/attempt state BEFORE flipping in-memory status.
                next_status = validate_state_transition(job.status, UnifiedJobStatus.COMPLETED.value, job_id=job.job_id)
                raw_art_lin = (pending_result.get("input_lineage") or {}).get("raw_artifact") or (
                    (result.get("telemetry") or {}).get("cleanup_stats") or {}
                ).get("raw_lineage")
                raw_artifact_spec = None
                if isinstance(raw_art_lin, dict) and raw_art_lin.get("raw_glb_path"):
                    raw_fn = os.path.basename(str(raw_art_lin["raw_glb_path"]))
                    raw_artifact_spec = {
                        "artifact_type": "glb_model_raw",
                        "filepath": str(raw_art_lin["raw_glb_path"]),
                        "canonical_url": f"/cache/models/{raw_fn}",
                        "engine": pending_result["reconstruction_engine"],
                        "config": {
                            "workflow_mode": meta.get("workflow_mode"),
                            "is_multiview": pending_result["is_multiview"],
                            "stage": "raw_pre_cleanup",
                            "request_fingerprint": job.request_fingerprint,
                        },
                        "input_lineage": pending_result["input_lineage"],
                    }

                art = self._db.complete_reconstruction_job_atomic(
                    job_row={
                        "job_id": job.job_id,
                        "job_kind": "reconstruction",
                        "product_id": job.product_id,
                        "product_name": job.product_name,
                        "engine": job.engine,
                        "workflow_mode": (job.product_metadata or {}).get("workflow_mode", ""),
                        "status": next_status,
                        "current_phase": "Complete",
                        "progress": 1.0,
                        "request_fingerprint": job.request_fingerprint,
                        "root_job_id": job.root_job_id,
                        "parent_job_id": job.parent_job_id,
                        "attempt_number": job.attempt_number,
                        "worker_pid": job.worker_pid,
                        "retry_reason": job.retry_reason,
                        "error": None,
                        "error_code": None,
                        "recoverable": False,
                        "payload": {"reference_image": job.reference_image},
                        "metadata": job.product_metadata,
                        "telemetry": {
                            "cold_warm_mode": job.cold_warm_mode,
                            "profile_id": (job.product_metadata or {}).get("profile_id"),
                            "model_loaded_at": job.model_loaded_at,
                            "model_load_sec": (
                                round(job.model_loaded_at - job.started_at, 2)
                                if (job.model_loaded_at and job.started_at and job.model_loaded_at >= job.started_at)
                                else None
                            ),
                        },
                        "result": pending_result,
                        "created_at": job.created_at,
                        "started_at": job.started_at,
                        "completed_at": completed_ts,
                        "cancellation_requested": job.cancellation_requested,
                    },
                    artifact_spec={
                        "artifact_type": "glb_model",
                        "filepath": local_path_str,
                        "canonical_url": pending_result["canonical_url"] or canonical_model_url,
                        "engine": pending_result["reconstruction_engine"],
                        "config": {
                            "workflow_mode": meta.get("workflow_mode"),
                            "is_multiview": pending_result["is_multiview"],
                            "request_fingerprint": job.request_fingerprint,
                        },
                        "input_lineage": pending_result["input_lineage"],
                    },
                    raw_artifact_spec=raw_artifact_spec,
                )
                pending_result["artifact_id"] = art["artifact_id"]
                pending_result["artifact_sha256"] = art["sha256"]
                if raw_artifact_spec is not None and raw_art_lin:
                    pending_result["raw_artifact_sha256"] = raw_art_lin.get("raw_sha256")
                    pending_result["raw_artifact_path"] = raw_art_lin.get("raw_glb_path")

                with self._queue_lock:
                    job.result = pending_result
                    job.completed_at = completed_ts
                    job.current_phase = "Complete"
                    job.progress = 1.0
                    job.generation_time_sec = actual_gen_sec
                    job.status = next_status
                _invalidate_timing_baseline_cache()
                logger.info(f"[GPU RECONSTRUCTION COMPLETE] Job {job.job_id} generated in {job.generation_time_sec}s")
            else:
                with self._queue_lock:
                    if job.status not in TERMINAL_JOB_STATES:
                        self._transition_job(job, UnifiedJobStatus.FAILED.value)
                    job.completed_at = time.time()
                    job.current_phase = "Failed"
                    job.error = result.get("error", "Reconstruction failed")
                    job.error_code = result.get("error_code") or "INTERNAL_EXECUTION_ERROR"
                    job.recoverable = False
                    self._persist_job(job)
                logger.error(f"[GPU RECONSTRUCTION FAILED] Job {job.job_id}: {job.error}")

        except _WorkerCancelledError as cancel_err:
            with self._queue_lock:
                if job.status != UnifiedJobStatus.CANCELLED.value:
                    self._transition_job(job, UnifiedJobStatus.CANCELLED.value)
                job.completed_at = time.time()
                job.current_phase = "Cancelled"
                job.error = str(cancel_err)
                job.error_code = "CANCELLED"
                job.recoverable = False
                self._persist_job(job)
        except Exception as e:
            cls_info = classify_error(e)
            explicit_err_code = getattr(e, "error_code", None)
            logger.error(f"[GPU RECONSTRUCTION EXCEPTION] Job {job.job_id} ({explicit_err_code or cls_info['error_code']}): {e}", exc_info=True)
            with self._queue_lock:
                if job.cancellation_requested:
                    if job.status != UnifiedJobStatus.CANCELLED.value:
                        self._transition_job(job, UnifiedJobStatus.CANCELLED.value)
                    job.current_phase = "Cancelled"
                else:
                    if job.status not in TERMINAL_JOB_STATES:
                        self._transition_job(job, UnifiedJobStatus.FAILED.value)
                    job.current_phase = "Failed"
                job.completed_at = time.time()
                job.error = str(e)
                job.error_code = explicit_err_code or cls_info["error_code"]
                job.recoverable = getattr(e, "recoverable", cls_info["recoverable"])
                self._persist_job(job)
        finally:
            _release_lease_once()
            if not gpu_mgr.is_quarantined():
                job.worker_pid = None
            with self._queue_lock:
                self._active_job = None
            try:
                import gc
                import torch
                gc.collect()
                if torch.cuda.is_available():
                    torch.cuda.empty_cache()
                    if hasattr(torch.cuda, "ipc_collect"):
                        torch.cuda.ipc_collect()
            except Exception:
                pass
            try:
                if collect_emergency_memory_snapshot:
                    snap = collect_emergency_memory_snapshot(f"{workload_key}.after_cleanup.{job.job_id}")
                    logger.debug(f"[MEMORY AFTER CLEANUP] {snap}")
            except Exception:
                pass
