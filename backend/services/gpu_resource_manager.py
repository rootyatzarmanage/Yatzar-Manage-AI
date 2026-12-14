"""
Yatzar Authoritative Shared GPU Resource Ownership (CR1-015, Phase 4C, CR1-049)
===============================================================================
Single authoritative coordinator governing exclusive GPU/CUDA leases across:
  - In-process callers & threads (via `_CORE_GPU_MUTEX`)
  - Cross-process callers / separate Flask instances / external scripts (via OS
    file lock `backend/cache/gpu_ownership.lock` + atomic owner JSON)
  - Authorized child workers spawned by the active lease holder (via delegation
    token `YATZAR_GPU_LEASE_TOKEN`)

Exposes `GLOBAL_GPU_LOCK` backed by the exact same underlying mutual-exclusion lock
so legacy callers importing `GLOBAL_GPU_LOCK` stay synchronized without nested deadlocks.
"""

from __future__ import annotations

import json
import logging
import math
import os
import threading
import time
import uuid
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Dict, List, Optional

import psutil

logger = logging.getLogger(__name__)

BACKEND_DIR = Path(__file__).resolve().parent.parent
CACHE_DIR = BACKEND_DIR / "cache"
CACHE_DIR.mkdir(parents=True, exist_ok=True)
GPU_LOCK_FILE = Path(os.environ.get("YATZAR_GPU_LOCK_FILE") or (CACHE_DIR / "gpu_ownership.lock"))
GPU_OWNER_META_FILE = Path(os.environ.get("YATZAR_GPU_OWNER_FILE") or (CACHE_DIR / "gpu_ownership.json"))
GPU_QUARANTINE_FILE = Path(os.environ.get("YATZAR_GPU_QUARANTINE_FILE") or (CACHE_DIR / "gpu_quarantine.json"))
MIN_LEASE_TTL_SEC = 1.0
MAX_LEASE_TTL_SEC = 86400.0
DEFAULT_LEASE_TTL_SEC = 5400.0

# Single process-wide non-reentrant lock gating exclusive CUDA allocations/executions.
_CORE_GPU_MUTEX = threading.Lock()


class GPUResourceConfigError(ValueError):
    error_code = "INVALID_GPU_LEASE_CONFIG"


class GPUQuarantinedError(RuntimeError):
    error_code = "GPU_RESOURCE_QUARANTINED"


def _parse_lease_ttl_sec() -> float:
    """
    CR1-V008: Validates YATZAR_GPU_LEASE_TTL_SEC strictly BEFORE acquiring locks.
    Rejects malformed strings, <= 0, NaN, Inf, or unreasonable (> 24h) values.
    """
    raw = os.environ.get("YATZAR_GPU_LEASE_TTL_SEC")
    if raw is None or not str(raw).strip():
        return DEFAULT_LEASE_TTL_SEC
    try:
        val = float(str(raw).strip())
    except (TypeError, ValueError) as exc:
        raise GPUResourceConfigError(f"Malformed YATZAR_GPU_LEASE_TTL_SEC={raw!r}") from exc
    if not math.isfinite(val) or val < MIN_LEASE_TTL_SEC or val > MAX_LEASE_TTL_SEC:
        raise GPUResourceConfigError(
            f"YATZAR_GPU_LEASE_TTL_SEC={val} out of allowed finite range [{MIN_LEASE_TTL_SEC}, {MAX_LEASE_TTL_SEC}]"
        )
    return val


def _try_acquire_os_file_lock(lock_path: Path) -> Any:
    """Acquires an OS-level non-blocking exclusive lock on `lock_path` or returns None if busy."""
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    fh = open(lock_path, "a+", encoding="utf-8")
    try:
        if os.name == "nt":
            import msvcrt

            fh.seek(0)
            msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl

            fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        return fh
    except OSError:
        try:
            fh.close()
        except Exception:
            pass
        return None


def _release_os_file_lock(fh: Any) -> None:
    if fh is None:
        return
    try:
        if os.name == "nt":
            import msvcrt

            fh.seek(0)
            try:
                msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
            except OSError:
                pass
        else:
            import fcntl

            try:
                fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
            except OSError:
                pass
    finally:
        try:
            fh.close()
        except Exception:
            pass


def _write_owner_meta(path: Path, data: Optional[Dict[str, Any]]) -> None:
    try:
        if data is None:
            path.unlink(missing_ok=True)
            return
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(f"{path.name}.{uuid.uuid4().hex[:6]}.tmp")
        tmp.write_text(json.dumps(data), encoding="utf-8")
        os.replace(tmp, path)
    except Exception:
        pass


def _read_owner_meta(path: Path) -> Optional[Dict[str, Any]]:
    try:
        if path.exists():
            return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        pass
    return None


class GPUResourceManager:
    _instance: Optional["GPUResourceManager"] = None
    _singleton_lock = threading.Lock()

    def __init__(
        self,
        lock_file: Optional[Path] = None,
        meta_file: Optional[Path] = None,
        quarantine_file: Optional[Path] = None,
    ):
        self._mutex = _CORE_GPU_MUTEX
        self._meta_lock = threading.Lock()
        self._owner: Optional[Dict[str, Any]] = None
        self._active_lease: Optional[Dict[str, Any]] = None
        self._lease_counter = 0
        self._lock_file = Path(lock_file or GPU_LOCK_FILE)
        self._meta_file = Path(meta_file or GPU_OWNER_META_FILE)
        self._quarantine_file = Path(quarantine_file or GPU_QUARANTINE_FILE)
        self._os_lock_handle: Any = None
        self._lease_token: Optional[str] = None
        self._quarantine: Optional[Dict[str, Any]] = None
        self._load_persisted_quarantine()

    def _persist_quarantine_record(self, rec: Optional[Dict[str, Any]]) -> None:
        _write_owner_meta(self._quarantine_file, rec)
        try:
            try:
                from services.database import YatzarDatabase
            except ImportError:
                from backend.services.database import YatzarDatabase
            db = YatzarDatabase.get_instance()
            if rec is None:
                db.delete_runtime_state("gpu_quarantine")
            else:
                db.set_runtime_state("gpu_quarantine", rec)
        except Exception:
            pass

    def _load_persisted_quarantine(self) -> None:
        rec = _read_owner_meta(self._quarantine_file)
        if rec is None:
            try:
                try:
                    from services.database import YatzarDatabase
                except ImportError:
                    from backend.services.database import YatzarDatabase
                rec = YatzarDatabase.get_instance().get_runtime_state("gpu_quarantine")
            except Exception:
                rec = None
        if rec:
            with self._meta_lock:
                self._quarantine = rec
            self.reconcile_quarantine()

    @staticmethod
    def _is_tracked_pid_alive(pid: Optional[int], expected_create_time: Optional[float] = None) -> bool:
        if not pid or int(pid) <= 0:
            return False
        try:
            proc = psutil.Process(int(pid))
            if not proc.is_running() or proc.status() == psutil.STATUS_ZOMBIE:
                return False
            if expected_create_time is not None:
                if abs(float(proc.create_time()) - float(expected_create_time)) > 1.5:
                    return False  # PID was recycled by an unrelated process
            return True
        except Exception:
            return False

    def reconcile_quarantine(self) -> Dict[str, Any]:
        """
        CR1-V004: Safely inspects persisted unresolved worker PIDs (checking create_time to
        avoid PID-reuse errors). Clears quarantine ONLY if every tracked PID is confirmed dead
        AND no cross-process OS lock remains held.
        """
        with self._meta_lock:
            q = dict(self._quarantine) if self._quarantine else None
        if not q:
            return {"quarantined": False, "alive_pids": []}

        still_alive: List[Dict[str, Any]] = []
        for entry in q.get("unresolved_processes") or []:
            pid = entry.get("pid") if isinstance(entry, dict) else entry
            ctime = entry.get("create_time") if isinstance(entry, dict) else None
            if self._is_tracked_pid_alive(pid, expected_create_time=ctime):
                still_alive.append({"pid": pid, "create_time": ctime})

        if not still_alive and not self._is_os_lock_currently_held():
            q_job = q.get("job_id")
            with self._meta_lock:
                self._quarantine = None
                if q_job and self._owner and self._owner.get("owner_id") == q_job:
                    self._owner = None
                    self._active_lease = None
                    self._lease_token = None
            _write_owner_meta(self._meta_file, None)
            self._persist_quarantine_record(None)
            logger.info("[GPU QUARANTINE] Auto-reconciled GPU quarantine: all tracked unresolved processes verified dead.")
            return {"quarantined": False, "reconciled": True, "alive_pids": []}

        return {"quarantined": True, "reconciled": False, "alive_pids": still_alive, "quarantine": q}

    def quarantine_gpu(
        self,
        reason: str,
        *,
        job_id: Optional[str] = None,
        unresolved_processes: Optional[List[Dict[str, Any]]] = None,
    ) -> Dict[str, Any]:
        """CR1-V004: Marks GPU quarantined due to unconfirmed worker termination."""
        rec = {
            "quarantined": True,
            "reason": str(reason or "Unconfirmed GPU worker termination"),
            "job_id": job_id,
            "unresolved_processes": list(unresolved_processes or []),
            "quarantined_at": time.time(),
            "host_pid": os.getpid(),
        }
        owner_snapshot: Optional[Dict[str, Any]] = None
        with self._meta_lock:
            self._quarantine = rec
            if self._owner:
                self._owner["quarantined"] = True
                owner_snapshot = dict(self._owner)
        if owner_snapshot:
            _write_owner_meta(self._meta_file, owner_snapshot)
        self._persist_quarantine_record(rec)
        logger.error(f"[GPU QUARANTINE ACTIVATED] {rec['reason']} (job={job_id}, unresolved={rec['unresolved_processes']})")
        return rec

    def clear_quarantine(self, *, force: bool = False) -> bool:
        """Clears GPU quarantine if processes are dead (or explicitly forced by operator)."""
        if not force:
            status = self.reconcile_quarantine()
            return not bool(status.get("quarantined"))
        with self._meta_lock:
            q_job = (self._quarantine or {}).get("job_id")
            self._quarantine = None
            if self._owner and (not q_job or self._owner.get("owner_id") == q_job):
                self._owner = None
                self._active_lease = None
                self._lease_token = None
        _write_owner_meta(self._meta_file, None)
        self._persist_quarantine_record(None)
        logger.warning("[GPU QUARANTINE] Manually cleared via force=True.")
        return True

    def is_quarantined(self) -> Optional[Dict[str, Any]]:
        with self._meta_lock:
            if self._quarantine is None:
                return None
        res = self.reconcile_quarantine()
        return res.get("quarantine") if res.get("quarantined") else None

    def _assert_not_quarantined(self) -> None:
        q = self.is_quarantined()
        if q:
            raise GPUQuarantinedError(
                f"GPU execution blocked by active resource quarantine: {q.get('reason')} "
                f"(alive unresolved PIDs: {q.get('unresolved_processes')})"
            )

    @classmethod
    def get_instance(cls) -> "GPUResourceManager":
        with cls._singleton_lock:
            if cls._instance is None:
                cls._instance = cls()
            return cls._instance

    @property
    def mutex(self) -> threading.Lock:
        return self._mutex

    def current_lease_token(self) -> Optional[str]:
        with self._meta_lock:
            return self._lease_token

    def _is_os_lock_currently_held(self) -> bool:
        fh = _try_acquire_os_file_lock(self._lock_file)
        if fh is None:
            return True
        _release_os_file_lock(fh)
        return False

    def _is_delegated_child_for_current_lock(self) -> bool:
        """
        CR1-089: Delegation tokens are ONLY valid when ALL hold:
          1. Matching lease_token in owner metadata file
          2. Token has not expired (expires_at > now)
          3. Owner host_pid still exists and is alive
          4. Active OS file lock is genuinely held (no stale owner metadata after crash/release)
        """
        env_tok = os.environ.get("YATZAR_GPU_LEASE_TOKEN")
        if not env_tok:
            return False
        ext = _read_owner_meta(self._meta_file)
        if not ext or ext.get("lease_token") != env_tok:
            return False
        exp = ext.get("expires_at")
        if exp is None or time.time() > float(exp):
            return False
        host_pid = ext.get("host_pid")
        if not host_pid or not psutil.pid_exists(int(host_pid)):
            return False
        if not self._is_os_lock_currently_held():
            # Stale metadata left behind when lock was released/crashed -> clean up & deny token
            _write_owner_meta(self._meta_file, None)
            return False
        return True

    def is_gpu_busy(self) -> bool:
        if self._mutex.locked():
            return True
        if self._is_delegated_child_for_current_lock():
            return False
        if self._is_os_lock_currently_held():
            return True
        # Lock is genuinely free; clean any leftover stale metadata
        if self._meta_file.exists():
            _write_owner_meta(self._meta_file, None)
        return False

    def get_status(self) -> Dict[str, Any]:
        with self._meta_lock:
            owner = dict(self._owner) if self._owner else None
            busy = bool(self._mutex.locked())
        if not busy:
            ext = _read_owner_meta(self._meta_file)
            if ext and self.is_gpu_busy():
                busy = True
                owner = ext
        q_info = self.is_quarantined()
        return {
            "busy": busy,
            "owner": owner,
            "lease_count": self._lease_counter,
            "quarantined": bool(q_info),
            "quarantine": q_info,
        }

    def _record_acquired_state(
        self,
        *,
        owner_id: str,
        workload: str,
        worker_pid: Optional[int],
        delegated: bool,
        os_fh: Any,
        ttl_sec: float,
    ) -> None:
        token = os.environ.get("YATZAR_GPU_LEASE_TOKEN") if delegated else uuid.uuid4().hex
        now_ts = time.time()
        lease_id = uuid.uuid4().hex
        owner_doc = {
            "lease_id": lease_id,
            "owner_id": owner_id,
            "workload": workload,
            "worker_pid": worker_pid or os.getpid(),
            "host_pid": os.getpid(),
            "lease_token": token,
            "delegated": bool(delegated),
            "acquired_at": now_ts,
            "expires_at": now_ts + ttl_sec,
        }
        with self._meta_lock:
            self._lease_counter += 1
            self._owner = owner_doc
            self._active_lease = dict(owner_doc)
            self._os_lock_handle = os_fh
            self._lease_token = token
        if not delegated:
            _write_owner_meta(self._meta_file, owner_doc)

    def try_acquire(
        self,
        owner_id: str,
        workload: str,
        worker_pid: Optional[int] = None,
    ) -> bool:
        # CR1-V004 & CR1-V008: Validate quarantine and config BEFORE acquiring ANY resource
        self._assert_not_quarantined()
        ttl_sec = _parse_lease_ttl_sec()

        if not self._mutex.acquire(blocking=False):
            return False

        os_fh = None
        try:
            delegated = self._is_delegated_child_for_current_lock()
            if not delegated:
                os_fh = _try_acquire_os_file_lock(self._lock_file)
                if os_fh is None:
                    self._mutex.release()
                    return False

            self._record_acquired_state(
                owner_id=owner_id,
                workload=workload,
                worker_pid=worker_pid,
                delegated=delegated,
                os_fh=os_fh,
                ttl_sec=ttl_sec,
            )
            return True
        except Exception:
            if os_fh is not None:
                _release_os_file_lock(os_fh)
            if self._mutex.locked():
                try:
                    self._mutex.release()
                except RuntimeError:
                    pass
            raise

    def acquire_blocking(
        self,
        owner_id: str,
        workload: str,
        worker_pid: Optional[int] = None,
        timeout: Optional[float] = None,
    ) -> bool:
        # CR1-V004 & CR1-V008: Validate quarantine and config BEFORE acquiring ANY resource
        self._assert_not_quarantined()
        ttl_sec = _parse_lease_ttl_sec()

        deadline = (time.monotonic() + float(timeout)) if timeout is not None else None
        remaining = timeout
        if not (
            self._mutex.acquire(blocking=True, timeout=remaining)
            if remaining is not None
            else self._mutex.acquire(blocking=True)
        ):
            return False

        os_fh = None
        try:
            delegated = self._is_delegated_child_for_current_lock()
            if not delegated:
                while True:
                    os_fh = _try_acquire_os_file_lock(self._lock_file)
                    if os_fh is not None:
                        break
                    if deadline is not None and time.monotonic() >= deadline:
                        self._mutex.release()
                        return False
                    time.sleep(0.1)

            self._record_acquired_state(
                owner_id=owner_id,
                workload=workload,
                worker_pid=worker_pid,
                delegated=delegated,
                os_fh=os_fh,
                ttl_sec=ttl_sec,
            )
            return True
        except Exception:
            if os_fh is not None:
                _release_os_file_lock(os_fh)
            if self._mutex.locked():
                try:
                    self._mutex.release()
                except RuntimeError:
                    pass
            raise

    def update_worker_pid(self, owner_id: str, worker_pid: Optional[int]) -> None:
        with self._meta_lock:
            if self._owner and self._owner.get("owner_id") == owner_id:
                self._owner["worker_pid"] = worker_pid
                is_delegated = bool((self._active_lease or {}).get("delegated", False))
                owner_snapshot = dict(self._owner)
            else:
                return
        if not is_delegated:
            _write_owner_meta(self._meta_file, owner_snapshot)

    def release(self, expected_owner_id: Optional[str] = None) -> bool:
        """
        CR1-V004 / CR1-V009:
          - If quarantine is active for this owner, refuse to release logical ownership metadata
            (so GPU remains quarantined/owned until worker death is confirmed or forced clear),
            while unlocking the in-process thread waiter cleanly so callers hit GPUQuarantinedError.
          - Uses acquisition-time `delegated` & `lease_token` recorded inside `_active_lease`
            rather than recomputing delegation validity at release time.
        """
        with self._meta_lock:
            lease_rec = self._active_lease
            if expected_owner_id and self._owner and self._owner.get("owner_id") != expected_owner_id:
                logger.warning(
                    f"[GPU RESOURCE] Release ignored for '{expected_owner_id}'; active owner is '{self._owner.get('owner_id')}'."
                )
                return False
            if self._quarantine is not None:
                os_fh_q = self._os_lock_handle
                self._os_lock_handle = None
                if os_fh_q is not None:
                    _release_os_file_lock(os_fh_q)
                if self._mutex.locked():
                    try:
                        self._mutex.release()
                    except RuntimeError:
                        pass
                logger.warning(
                    f"[GPU RESOURCE] Logical GPU ownership preserved during active quarantine "
                    f"(owner={expected_owner_id or (self._owner or {}).get('owner_id')})."
                )
                return False
            if lease_rec is None and not self._mutex.locked():
                return False

            delegated = bool((lease_rec or {}).get("delegated", False))
            acquired_token = (lease_rec or {}).get("lease_token")
            os_fh = self._os_lock_handle
            self._owner = None
            self._active_lease = None
            self._lease_token = None
            self._os_lock_handle = None

        if not delegated:
            # Remove owner metadata ONLY if it still matches this acquisition's exact lease token
            cur_ext = _read_owner_meta(self._meta_file)
            if cur_ext and (acquired_token is None or cur_ext.get("lease_token") == acquired_token):
                _write_owner_meta(self._meta_file, None)
            if os_fh is not None:
                _release_os_file_lock(os_fh)

        if self._mutex.locked():
            try:
                self._mutex.release()
                return True
            except RuntimeError:
                return False
        return False

    @contextmanager
    def lease(
        self,
        owner_id: str,
        workload: str,
        blocking: bool = True,
        timeout: Optional[float] = None,
        worker_pid: Optional[int] = None,
    ):
        ok = (
            self.acquire_blocking(owner_id, workload, worker_pid=worker_pid, timeout=timeout)
            if blocking
            else self.try_acquire(owner_id, workload, worker_pid=worker_pid)
        )
        if not ok:
            raise TimeoutError(f"Timed out or busy waiting for exclusive GPU resource ({workload})")
        try:
            yield self
        finally:
            self.release(expected_owner_id=owner_id)


def get_gpu_resource_manager() -> GPUResourceManager:
    return GPUResourceManager.get_instance()
