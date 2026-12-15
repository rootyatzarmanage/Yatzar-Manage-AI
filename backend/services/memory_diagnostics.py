"""
Yatzar Memory & GPU Resource Diagnostics + Workload Admission + Error Classification
==================================================================================
(R1 + CR1-007 + CR1-008 + Phase 4B)
- Collects host physical RAM, Windows virtual commit headroom, CUDA device memory,
  PyTorch allocator telemetry, and authoritative GPU lease status.
- Enforces workload-specific admission policies BEFORE expensive preprocessing
  or model loading, using measured local RTX 4060 / 15.29 GB RAM baselines.
- Treats missing critical memory telemetry conservatively (rejects GPU admission
  unless overridden) instead of silently passing.
- Provides a minimal-allocation emergency snapshot helper for OOM handlers (CR1-007)
  and explicit error recoverability classification (CR1-008).
"""

from __future__ import annotations

import ctypes
import logging
import math
import os
import subprocess
import sys
from typing import Any, Dict, List, Optional

import psutil
import torch

try:
    from services.logging_config import redact_secrets
except ImportError:
    from backend.services.logging_config import redact_secrets

logger = logging.getLogger(__name__)


class InsufficientMemoryError(RuntimeError):
    """Raised before heavy allocation when RAM, commit, or GPU VRAM fails admission policy."""

    def __init__(
        self,
        message: str,
        workload: str,
        error_code: str = "INSUFFICIENT_MEMORY_PREFLIGHT",
        diagnostics: Optional[Dict[str, Any]] = None,
    ):
        super().__init__(message)
        self.message = message
        self.workload = workload
        self.error_code = error_code
        self.diagnostics = diagnostics or {}
        self.recoverable = True

    def to_dict(self) -> Dict[str, Any]:
        return {
            "error_code": self.error_code,
            "workload": self.workload,
            "error": self.message,
            "recoverable": True,
            **self.diagnostics,
        }


def classify_error(exc: Exception) -> Dict[str, Any]:
    """
    CR1-008: Accurately classifies backend/inference exceptions instead of marking
    every failure `recoverable: True`.

    Recoverable (True):
      - CUDA OOM, MemoryError, preflight insufficient memory
      - Subprocess worker crash or transient stall
      - Transient upstream HTTP/network timeouts

    Non-recoverable (False):
      - Input/schema validation errors, missing/corrupt input files
      - Eligibility / multi-view readiness / SSRF / path containment violations
      - Unsupported engines, missing local checkpoints, code/type bugs
    """
    explicit_code = getattr(exc, "error_code", None)
    msg = str(exc)
    low = msg.lower()

    if isinstance(exc, InsufficientMemoryError):
        return {"error_code": exc.error_code, "recoverable": True, "http_status": 503}

    if isinstance(exc, torch.OutOfMemoryError) or "cuda out of memory" in low:
        return {"error_code": "CUDA_OUT_OF_MEMORY", "recoverable": True, "http_status": 503}

    if isinstance(exc, MemoryError) or "out of memory" in low or "memoryerror" in low:
        return {"error_code": "HOST_MEMORY_ERROR", "recoverable": True, "http_status": 503}

    if explicit_code in ("WORKER_CRASHED", "WORKER_TIMEOUT", "TRANSIENT_UPSTREAM_ERROR", "CUDA_OUT_OF_MEMORY", "INSUFFICIENT_MEMORY_PREFLIGHT"):
        return {"error_code": str(explicit_code), "recoverable": True, "http_status": 503}

    if explicit_code in (
        "VALIDATION_ERROR",
        "INELIGIBLE_RECONSTRUCTION_INPUT",
        "INSUFFICIENT_MULTIVIEW_VIEWS",
        "COMPOSITE_REQUIRES_SPLIT",
        "UNSUPPORTED_ENGINE",
        "PATH_CONTAINMENT_VIOLATION",
        "UNSAFE_REMOTE_URL",
        "JOB_NOT_FOUND",
        "INVALID_STATE_TRANSITION",
    ):
        return {"error_code": str(explicit_code), "recoverable": False, "http_status": 400}

    if isinstance(exc, (FileNotFoundError, ValueError, KeyError, TypeError)):
        return {"error_code": explicit_code or "INVALID_REQUEST_OR_INPUT", "recoverable": False, "http_status": 400}

    return {"error_code": explicit_code or "INTERNAL_EXECUTION_ERROR", "recoverable": False, "http_status": 500}


def _env_float(name: str, default: float, *, min_val: float = 0.0, max_val: float = 131072.0) -> float:
    """
    CR1-055: Validates numeric environment overrides safely, rejecting NaN, Inf,
    negative, non-numeric, or impossible bounds instead of trusting corrupt configs.
    """
    raw = os.environ.get(name)
    if raw is None or not str(raw).strip():
        return default
    try:
        val = float(raw)
    except (TypeError, ValueError) as exc:
        err = ValueError(f"Invalid memory config '{name}={raw!r}': must be a finite number.")
        setattr(err, "error_code", "INVALID_MEMORY_CONFIG")
        raise err from exc
    if not math.isfinite(val) or val < min_val or val > max_val:
        err = ValueError(
            f"Invalid memory config '{name}={val}': must be finite and within [{min_val}, {max_val}]."
        )
        setattr(err, "error_code", "INVALID_MEMORY_CONFIG")
        raise err
    return val


def query_system_gpu_telemetry_no_cuda_ctx() -> Dict[str, Any]:
    """
    CR1-058 & CR1-059: Queries system-wide GPU availability, device name, and VRAM
    via NVML / `nvidia-smi` WITHOUT initializing a PyTorch CUDA context inside the
    Flask parent API process. Never creates CUDA allocations in monitoring routes.
    """
    # 1. Try pynvml / nvidia_smi Python bindings if installed (zero CUDA context)
    try:
        import pynvml  # type: ignore

        pynvml.nvmlInit()
        try:
            count = int(pynvml.nvmlDeviceGetCount())
            if count > 0:
                h = pynvml.nvmlDeviceGetHandleByIndex(0)
                name_raw = pynvml.nvmlDeviceGetName(h)
                name = name_raw.decode("utf-8", errors="replace") if isinstance(name_raw, bytes) else str(name_raw)
                mem = pynvml.nvmlDeviceGetMemoryInfo(h)
                return {
                    "gpu_available": True,
                    "device_count": count,
                    "gpu_device": name,
                    "gpu_total_mb": round(mem.total / (1024**2), 1),
                    "gpu_free_mb": round(mem.free / (1024**2), 1),
                    "gpu_used_mb": round(mem.used / (1024**2), 1),
                    "telemetry_source": "nvml",
                    "cuda_context_initialized_in_process": False,
                }
        finally:
            try:
                pynvml.nvmlShutdown()
            except Exception:
                pass
    except Exception:
        pass

    # 2. Try lightweight `nvidia-smi` CSV query (zero CUDA context in parent Flask!)
    try:
        proc = subprocess.run(
            [
                "nvidia-smi",
                "--query-gpu=name,memory.total,memory.free,memory.used",
                "--format=csv,noheader,nounits",
            ],
            capture_output=True,
            text=True,
            timeout=2.5,
        )
        if proc.returncode == 0 and proc.stdout.strip():
            lines = [ln.strip() for ln in proc.stdout.strip().splitlines() if ln.strip()]
            parts = [p.strip() for p in lines[0].split(",")]
            if len(parts) >= 4:
                return {
                    "gpu_available": True,
                    "device_count": len(lines),
                    "gpu_device": parts[0],
                    "gpu_total_mb": round(float(parts[1]), 1),
                    "gpu_free_mb": round(float(parts[2]), 1),
                    "gpu_used_mb": round(float(parts[3]), 1),
                    "telemetry_source": "nvidia_smi",
                    "cuda_context_initialized_in_process": False,
                }
    except Exception:
        pass

    # 3. Last-resort PyTorch availability query ONLY if already initialized or unavoidable
    cuda_already_init = bool(torch.cuda.is_available() and getattr(torch.cuda, "is_initialized", lambda: False)())
    if cuda_already_init:
        try:
            free_b, total_b = torch.cuda.mem_get_info(0)
            return {
                "gpu_available": True,
                "device_count": torch.cuda.device_count(),
                "gpu_device": torch.cuda.get_device_name(0),
                "gpu_total_mb": round(total_b / (1024**2), 1),
                "gpu_free_mb": round(free_b / (1024**2), 1),
                "gpu_used_mb": round((total_b - free_b) / (1024**2), 1),
                "telemetry_source": "torch_cuda_active_context",
                "cuda_context_initialized_in_process": True,
            }
        except Exception:
            pass

    return {
        "gpu_available": False,
        "device_count": 0,
        "gpu_device": "CPU",
        "gpu_total_mb": None,
        "gpu_free_mb": None,
        "gpu_used_mb": None,
        "telemetry_source": "unavailable",
        "cuda_context_initialized_in_process": False,
    }


def get_device_telemetry(*, avoid_cuda_init: bool = True) -> Dict[str, Any]:
    """
    CR1-043 / CR1-058: Reports live execution device, GPU availability, and CPU fallback
    status without hardcoding GPU names or forcing parent-process CUDA init.
    """
    if avoid_cuda_init:
        sys_gpu = query_system_gpu_telemetry_no_cuda_ctx()
        gpu_available = bool(sys_gpu.get("gpu_available"))
        gpu_name = sys_gpu.get("gpu_device")
        return {
            "execution_device": "cuda:0" if gpu_available else "cpu",
            "cpu_fallback": not gpu_available,
            "gpu_available": gpu_available,
            "gpu_device": gpu_name if gpu_available else "CPU",
            "telemetry_source": sys_gpu.get("telemetry_source"),
        }

    gpu_available = bool(torch.cuda.is_available())
    gpu_name: Optional[str] = None
    if gpu_available:
        try:
            gpu_name = torch.cuda.get_device_name(0)
        except Exception:
            gpu_name = "CUDA Device"
    return {
        "execution_device": "cuda:0" if gpu_available else "cpu",
        "cpu_fallback": not gpu_available,
        "gpu_available": gpu_available,
        "gpu_device": gpu_name if gpu_available else "CPU",
        "telemetry_source": "torch_cuda",
    }


def _get_windows_commit_stats() -> Dict[str, Any]:
    """
    CR1-056: Strictly distinguishes authoritative Windows commit telemetry
    (GlobalMemoryStatusEx) from non-authoritative estimates. When GlobalMemoryStatusEx
    fails on Windows, returns commit_avail_gb=None (commit_authoritative=False) instead
    of masquerading RAM + swap free as Windows virtual commit.
    """
    if os.name == "nt":
        try:
            class _MEMORYSTATUSEX(ctypes.Structure):
                _fields_ = [
                    ("dwLength", ctypes.c_ulong),
                    ("dwMemoryLoad", ctypes.c_ulong),
                    ("ullTotalPhys", ctypes.c_ulonglong),
                    ("ullAvailPhys", ctypes.c_ulonglong),
                    ("ullTotalPageFile", ctypes.c_ulonglong),
                    ("ullAvailPageFile", ctypes.c_ulonglong),
                    ("ullTotalVirtual", ctypes.c_ulonglong),
                    ("ullAvailVirtual", ctypes.c_ulonglong),
                    ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
                ]

            stat = _MEMORYSTATUSEX()
            stat.dwLength = ctypes.sizeof(_MEMORYSTATUSEX)
            if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(stat)):
                limit_gb = round(stat.ullTotalPageFile / (1024**3), 2)
                avail_gb = round(stat.ullAvailPageFile / (1024**3), 2)
                used_pct = round((1.0 - (stat.ullAvailPageFile / max(stat.ullTotalPageFile, 1))) * 100.0, 1)
                return {
                    "commit_limit_gb": limit_gb,
                    "commit_avail_gb": avail_gb,
                    "commit_used_pct": used_pct,
                    "commit_authoritative": True,
                    "commit_source": "GlobalMemoryStatusEx",
                }
        except Exception:
            pass
        # CR1-056: On Windows, do NOT substitute RAM + swap free when GlobalMemoryStatusEx failed
        return {
            "commit_limit_gb": None,
            "commit_avail_gb": None,
            "commit_used_pct": None,
            "commit_authoritative": False,
            "commit_source": "unavailable",
        }
    try:
        vm = psutil.virtual_memory()
        sm = psutil.swap_memory()
        limit = vm.total + sm.total
        avail = vm.available + sm.free
        return {
            "commit_limit_gb": round(limit / (1024**3), 2),
            "commit_avail_gb": round(avail / (1024**3), 2),
            "commit_used_pct": round((1.0 - (avail / max(limit, 1))) * 100.0, 1),
            "commit_authoritative": False,
            "commit_source": "estimate_ram_plus_swap",
        }
    except Exception:
        return {
            "commit_limit_gb": None,
            "commit_avail_gb": None,
            "commit_used_pct": None,
            "commit_authoritative": False,
            "commit_source": "unavailable",
        }


def get_observable_resident_models() -> Dict[str, Any]:
    """
    Inspects resident model singletons already imported in sys.modules cleanly
    (never forces importing heavy modules or acquiring locks).
    """
    state: Dict[str, Any] = {
        "pixal3d_pipeline_resident": False,
        "pixal3d_moge_resident": False,
        "dinov2_loaded": False,
        "dinov2_device": None,
        "zero123_rembg_loaded": False,
        "gpu_lease_busy": False,
        "gpu_lease_owner": None,
    }

    for mod_name in ("services.pixal3d_adapter", "backend.services.pixal3d_adapter"):
        mod = sys.modules.get(mod_name)
        if mod is not None:
            if getattr(mod, "_pipeline_instance", None) is not None:
                state["pixal3d_pipeline_resident"] = True
            if getattr(mod, "_moge_model_instance", None) is not None:
                state["pixal3d_moge_resident"] = True

    for mod_name in ("services.dinov2_service", "backend.services.dinov2_service"):
        mod = sys.modules.get(mod_name)
        if mod is not None:
            eng = getattr(mod, "_GLOBAL_ENGINE", None)
            if eng is not None:
                state["dinov2_loaded"] = True
                dev = getattr(eng, "device", None)
                state["dinov2_device"] = str(dev) if dev is not None else None

    for mod_name in ("services.image_generation_service", "backend.services.image_generation_service"):
        mod = sys.modules.get(mod_name)
        if mod is not None:
            cls = getattr(mod, "ImageGenerationService", None)
            inst = getattr(cls, "_instance", None) if cls is not None else None
            if inst is not None and getattr(inst, "_rembg_session", None) is not None:
                state["zero123_rembg_loaded"] = True

    for mod_name in ("services.gpu_resource_manager", "backend.services.gpu_resource_manager"):
        mod = sys.modules.get(mod_name)
        if mod is not None:
            mgr_cls = getattr(mod, "GPUResourceManager", None)
            mgr = getattr(mgr_cls, "_instance", None) if mgr_cls is not None else None
            if mgr is not None:
                st = mgr.get_status()
                state["gpu_lease_busy"] = bool(st.get("busy"))
                state["gpu_lease_owner"] = st.get("owner")
                break

    return state


def collect_emergency_memory_snapshot(stage: str = "emergency.oom") -> Dict[str, Any]:
    """
    CR1-007: Best-effort minimal-allocation scalar memory check during MemoryError/OOM.
    Avoids inspecting complex singletons or building heavy nested dicts when commit/RAM
    is critically exhausted.
    """
    out: Dict[str, Any] = {"stage": stage, "lightweight": True}
    try:
        commit = _get_windows_commit_stats()
        out["commit_avail_gb"] = commit.get("commit_avail_gb")
    except Exception:
        out["commit_avail_gb"] = None
    try:
        out["ram_avail_gb"] = round(psutil.virtual_memory().available / (1024**3), 2)
    except Exception:
        out["ram_avail_gb"] = None
    try:
        if torch.cuda.is_available():
            free_b, _ = torch.cuda.mem_get_info(0)
            out["gpu_free_mb"] = round(free_b / (1024**2), 1)
    except Exception:
        out["gpu_free_mb"] = None
    return out


def collect_memory_snapshot(
    stage: str = "",
    include_models: bool = True,
    *,
    allow_cuda_context_init: bool = False,
) -> Dict[str, Any]:
    """
    CR1-058 & CR1-059: Captures cleanly scoped memory telemetry distinguishing:
      - system_gpu_memory (via NVML / nvidia-smi without initializing CUDA in Flask)
      - process_memory (current OS PID RSS / VMS, plus worker PID if leased)
      - in-process resident model state (vs subprocess worker residency)
    """
    vm = psutil.virtual_memory()
    commit = _get_windows_commit_stats()
    cur_proc = psutil.Process(os.getpid())
    cur_mem = cur_proc.memory_info()

    if allow_cuda_context_init and torch.cuda.is_available():
        try:
            free_b, total_b = torch.cuda.mem_get_info(0)
            sys_gpu = {
                "gpu_available": True,
                "gpu_device": torch.cuda.get_device_name(0),
                "gpu_total_mb": round(total_b / (1024**2), 1),
                "gpu_free_mb": round(free_b / (1024**2), 1),
                "gpu_used_mb": round((total_b - free_b) / (1024**2), 1),
                "telemetry_source": "torch_cuda",
                "cuda_context_initialized_in_process": True,
            }
        except Exception:
            sys_gpu = query_system_gpu_telemetry_no_cuda_ctx()
    else:
        sys_gpu = query_system_gpu_telemetry_no_cuda_ctx()

    torch_allocated_mb = None
    torch_reserved_mb = None
    torch_max_allocated_mb = None
    cuda_init_here = bool(getattr(torch.cuda, "is_initialized", lambda: False)())
    if cuda_init_here:
        try:
            torch_allocated_mb = round(torch.cuda.memory_allocated(0) / (1024**2), 1)
            torch_reserved_mb = round(torch.cuda.memory_reserved(0) / (1024**2), 1)
            torch_max_allocated_mb = round(torch.cuda.max_memory_allocated(0) / (1024**2), 1)
        except Exception:
            pass

    res_models = get_observable_resident_models() if include_models else {}
    lease_owner = res_models.get("gpu_lease_owner") or {}
    worker_pid = lease_owner.get("worker_pid")
    worker_proc_mem = None
    if worker_pid and int(worker_pid) != os.getpid():
        try:
            wp = psutil.Process(int(worker_pid))
            wmi = wp.memory_info()
            worker_proc_mem = {
                "pid": int(worker_pid),
                "rss_mb": round(wmi.rss / (1024**2), 1),
                "vms_mb": round(wmi.vms / (1024**2), 1),
                "residency_scope": "isolated_subprocess",
            }
        except Exception:
            worker_proc_mem = {"pid": int(worker_pid), "residency_scope": "isolated_subprocess_exited"}

    snap: Dict[str, Any] = {
        "stage": stage,
        "process_pid": os.getpid(),
        "ram_total_gb": round(vm.total / (1024**3), 2),
        "ram_avail_gb": round(vm.available / (1024**3), 2),
        "ram_used_pct": round(float(vm.percent), 1),
        **commit,
        "cuda_available": bool(sys_gpu.get("gpu_available")),
        "gpu_total_mb": sys_gpu.get("gpu_total_mb"),
        "gpu_free_mb": sys_gpu.get("gpu_free_mb"),
        "gpu_used_mb": sys_gpu.get("gpu_used_mb"),
        "system_gpu_memory": sys_gpu,
        "process_memory": {
            "pid": os.getpid(),
            "rss_mb": round(cur_mem.rss / (1024**2), 1),
            "vms_mb": round(cur_mem.vms / (1024**2), 1),
        },
        "worker_process_memory": worker_proc_mem,
        "torch_allocated_mb": torch_allocated_mb,
        "torch_reserved_mb": torch_reserved_mb,
        "torch_max_allocated_mb": torch_max_allocated_mb,
        "peak_attribution_scope": "process_job_window" if cuda_init_here else "none_cuda_uninitialized",
    }
    if include_models:
        snap["resident_models"] = res_models
    return snap


def log_memory_snapshot(stage: str, logger_obj: Optional[logging.Logger] = None) -> Dict[str, Any]:
    snap = collect_memory_snapshot(stage=stage, include_models=True)
    log = logger_obj or logger
    res = snap.get("resident_models") or {}
    log.info(
        f"[MEMORY TELEMETRY][{stage}] "
        f"RAM avail={snap.get('ram_avail_gb')}/{snap.get('ram_total_gb')} GB | "
        f"Commit avail={snap.get('commit_avail_gb')}/{snap.get('commit_limit_gb')} GB ({snap.get('commit_used_pct')}% used) | "
        f"GPU free={snap.get('gpu_free_mb')}/{snap.get('gpu_total_mb')} MB | "
        f"PyTorch alloc={snap.get('torch_allocated_mb')} MB reserved={snap.get('torch_reserved_mb')} MB | "
        f"resident={res}"
    )
    return snap


VALID_WORKLOAD_ALIASES: Dict[str, str] = {
    "preprocessing": "preprocessing",
    "zero123plus": "zero123plus",
    "pixal3d": "pixal3d",
    "tencentarc/pixal3d": "pixal3d",
    "pixal3d_mv": "pixal3d_mv",
    "pixal3d-mv": "pixal3d_mv",
    "multiview": "pixal3d_mv",
    "multi-view": "pixal3d_mv",
}


def normalize_memory_workload(workload: str) -> str:
    wk = str(workload or "").strip().lower()
    if wk not in VALID_WORKLOAD_ALIASES:
        err = ValueError(
            f"Unsupported memory workload '{workload}'. Allowed: preprocessing, zero123plus, pixal3d, pixal3d_mv."
        )
        setattr(err, "error_code", "INVALID_MEMORY_WORKLOAD")
        raise err
    return VALID_WORKLOAD_ALIASES[wk]


def get_memory_thresholds(workload: str = "zero123plus", snapshot: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """
    Evidence-based admission policies derived from measured local 8 GB GPU + Windows 11 host
    workloads + 15-20% safety margin. Strictly rejects unsupported workload names and invalid
    negative/NaN/Inf configuration overrides (CR1-055).
    """
    wk = normalize_memory_workload(workload)
    res_models = (snapshot or {}).get("resident_models") or {}

    if wk == "preprocessing":
        return {
            "workload": "preprocessing",
            "min_ram_avail_gb": _env_float("YATZAR_MIN_PREPROCESS_RAM_AVAIL_GB", 0.40, min_val=0.05, max_val=128.0),
            "min_commit_avail_gb": _env_float("YATZAR_MIN_PREPROCESS_COMMIT_AVAIL_GB", 1.25, min_val=0.10, max_val=256.0),
            "min_free_vram_mb": 0.0,
            "evidence_note": "rembg u2net CPU session + image decode buffer (~1.25 GB commit floor).",
        }

    if wk == "pixal3d_mv":
        return {
            "workload": "pixal3d_mv",
            "min_ram_avail_gb": _env_float("YATZAR_MIN_PIXAL3D_MV_RAM_AVAIL_GB", 0.60, min_val=0.05, max_val=128.0),
            "min_commit_avail_gb": _env_float("YATZAR_MIN_PIXAL3D_MV_COMMIT_AVAIL_GB", 8.00, min_val=0.50, max_val=256.0),
            "min_free_vram_mb": _env_float("YATZAR_MIN_PIXAL3D_MV_FREE_VRAM_MB", 5500.0, min_val=0.0, max_val=131072.0),
            "evidence_note": "Decoupled MV step-runner peak ~6,225 MB VRAM; step-level host commit.",
        }

    if wk == "pixal3d":
        pixal3d_resident = bool(res_models.get("pixal3d_pipeline_resident"))
        default_commit_gb = 4.0 if pixal3d_resident else 14.0
        return {
            "workload": "pixal3d",
            "min_ram_avail_gb": _env_float("YATZAR_MIN_PIXAL3D_RAM_AVAIL_GB", 0.60, min_val=0.05, max_val=128.0),
            "min_commit_avail_gb": _env_float("YATZAR_MIN_PIXAL3D_COMMIT_AVAIL_GB", default_commit_gb, min_val=0.50, max_val=256.0),
            "min_free_vram_mb": _env_float("YATZAR_MIN_PIXAL3D_FREE_VRAM_MB", 5800.0, min_val=0.0, max_val=131072.0),
            "evidence_note": "Measured Clean WF3 peak ~7,683 MiB VRAM & ~29.6 GB cold commit window.",
        }

    return {
        "workload": "zero123plus",
        "min_ram_avail_gb": _env_float("YATZAR_MIN_ZERO123_RAM_AVAIL_GB", 0.75, min_val=0.05, max_val=128.0),
        "min_commit_avail_gb": _env_float("YATZAR_MIN_ZERO123_COMMIT_AVAIL_GB", 5.50, min_val=0.50, max_val=256.0),
        "min_free_vram_mb": _env_float("YATZAR_MIN_ZERO123_FREE_VRAM_MB", 5400.0, min_val=0.0, max_val=131072.0),
        "evidence_note": "Measured Zero123++ FP16 post-load 3,684.2 MB & peak 5,123.2 MB (6,582 MB reserved).",
    }


def _validate_finite_nonneg(value: Any, field_name: str) -> Optional[float]:
    if value is None:
        return None
    try:
        v = float(value)
    except (TypeError, ValueError) as exc:
        err = ValueError(f"Invalid non-numeric telemetry value for '{field_name}': {value!r}")
        setattr(err, "error_code", "INVALID_MEMORY_CONFIG")
        raise err from exc
    if not math.isfinite(v) or v < 0.0:
        err = ValueError(f"Invalid telemetry value for '{field_name}': {v} (must be finite and >= 0)")
        setattr(err, "error_code", "INVALID_MEMORY_CONFIG")
        raise err
    return v


def check_memory_preflight(
    workload: str = "zero123plus",
    snapshot: Optional[Dict[str, Any]] = None,
    require_gpu: bool = True,
    fail_on_missing_telemetry: bool = True,
) -> Dict[str, Any]:
    snap = snapshot or collect_memory_snapshot(stage=f"{workload}.preflight", include_models=True)
    thresholds = get_memory_thresholds(workload, snapshot=snap)
    errors: List[str] = []
    warnings: List[str] = []
    reason_codes: List[str] = []

    commit_avail = _validate_finite_nonneg(snap.get("commit_avail_gb"), "commit_avail_gb")
    has_auth_key = "commit_authoritative" in snap
    commit_auth = snap.get("commit_authoritative")
    # CR1-V019: Authoritative commit indicator MUST explicitly be boolean True on Windows heavy workloads.
    commit_auth_valid_bool = type(commit_auth) is bool
    heavy_gpu_workload = thresholds["workload"] in ("zero123plus", "pixal3d", "pixal3d_mv")
    if commit_avail is None:
        if fail_on_missing_telemetry:
            errors.append("Critical host Windows commit memory telemetry is unavailable; admission denied conservatively.")
            reason_codes.append("COMMIT_TELEMETRY_UNAVAILABLE")
        else:
            warnings.append("Commit memory telemetry unavailable.")
    elif heavy_gpu_workload and os.name == "nt" and fail_on_missing_telemetry and (not has_auth_key or not commit_auth_valid_bool or commit_auth is not True):
        if not has_auth_key or commit_auth is None or not commit_auth_valid_bool:
            errors.append(
                f"Host commit memory authority indicator is missing or malformed ({commit_auth!r}); heavy GPU admission denied."
            )
            reason_codes.append("INVALID_TELEMETRY_AUTHORITY")
        else:
            errors.append("Host commit memory telemetry is non-authoritative on Windows; heavy GPU admission denied.")
            reason_codes.append("COMMIT_TELEMETRY_NOT_AUTHORITATIVE")
    elif commit_avail < thresholds["min_commit_avail_gb"]:
        errors.append(
            f"Available Windows commit memory is {commit_avail:.2f} GB "
            f"(minimum required for {thresholds['workload']}: {thresholds['min_commit_avail_gb']:.2f} GB)."
        )
        reason_codes.append("INSUFFICIENT_COMMIT_MEMORY")

    ram_avail = _validate_finite_nonneg(snap.get("ram_avail_gb"), "ram_avail_gb")
    if ram_avail is None:
        if fail_on_missing_telemetry:
            errors.append("Critical physical RAM telemetry is unavailable; admission denied conservatively.")
            reason_codes.append("RAM_TELEMETRY_UNAVAILABLE")
        else:
            warnings.append("Physical RAM telemetry unavailable.")
    elif ram_avail < thresholds["min_ram_avail_gb"]:
        if ram_avail < max(0.20, thresholds["min_ram_avail_gb"] * 0.5):
            errors.append(
                f"Critically low free physical RAM ({ram_avail:.2f} GB < {thresholds['min_ram_avail_gb']:.2f} GB); "
                f"system exhaustion risk."
            )
            reason_codes.append("INSUFFICIENT_PHYSICAL_RAM")
        else:
            warnings.append(
                f"Available physical RAM is low ({ram_avail:.2f} GB < {thresholds['min_ram_avail_gb']:.2f} GB); heavy paging likely."
            )

    if require_gpu:
        cuda_ok = bool(snap.get("cuda_available"))
        if not cuda_ok:
            # CR1-057: GPU-required workloads must explicitly fail admission when CUDA is absent
            errors.append(
                f"CUDA GPU is unavailable for GPU-required workload '{thresholds['workload']}'; CPU fallback is not supported for this stage."
            )
            reason_codes.append("CUDA_UNAVAILABLE")
        else:
            gpu_free = _validate_finite_nonneg(snap.get("gpu_free_mb"), "gpu_free_mb")
            if gpu_free is None:
                if fail_on_missing_telemetry:
                    errors.append("CUDA free VRAM telemetry is unavailable; GPU admission denied conservatively.")
                    reason_codes.append("VRAM_TELEMETRY_UNAVAILABLE")
            elif gpu_free < thresholds["min_free_vram_mb"]:
                errors.append(
                    f"Free CUDA VRAM is {gpu_free:.1f} MB "
                    f"(minimum required before loading {thresholds['workload']}: {thresholds['min_free_vram_mb']:.1f} MB)."
                )
                reason_codes.append("INSUFFICIENT_VRAM")

    return {
        "ok": len(errors) == 0,
        "workload": thresholds["workload"],
        "errors": errors,
        "warnings": warnings,
        "reason_codes": reason_codes,
        "primary_error_code": (
            reason_codes[0] if reason_codes and reason_codes[0] in ("COMMIT_TELEMETRY_NOT_AUTHORITATIVE", "INVALID_TELEMETRY_AUTHORITY")
            else ("INSUFFICIENT_MEMORY_PREFLIGHT" if errors else None)
        ),
        "snapshot": snap,
        "thresholds": thresholds,
    }


def assert_memory_preflight(
    workload: str = "zero123plus",
    snapshot: Optional[Dict[str, Any]] = None,
    require_gpu: bool = True,
    fail_on_missing_telemetry: bool = True,
) -> Dict[str, Any]:
    res = check_memory_preflight(
        workload=workload,
        snapshot=snapshot,
        require_gpu=require_gpu,
        fail_on_missing_telemetry=fail_on_missing_telemetry,
    )
    if not res["ok"]:
        raise InsufficientMemoryError(
            message=(
                f"Preflight blocked {res['workload']} to prevent host/GPU OOM: "
                + " ".join(res["errors"])
            ),
            workload=res["workload"],
            error_code="INSUFFICIENT_MEMORY_PREFLIGHT",
            diagnostics=res,
        )
    return res
