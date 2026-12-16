"""
Yatzar Supervised Worker Isolation & Process-Tree Supervision (CR1-013, CR1-016, Phase 4F)
=========================================================================================
Isolates heavy AI workloads (Zero123++, Pixal3D Single-View, Pixal3D Multi-View) into
separate child OS processes so that:
  1. Model weights (~4-30 GB commit / 4-8 GB VRAM) never reside inside the Flask API process.
  2. Child crashes / segfaults / CUDA OOMs cannot kill Flask and are cleanly captured as job failures.
  3. Process exit deterministically releases 100% of worker host RAM, commit memory, and VRAM.
  4. Cancellation terminates the entire worker process tree (taskkill /F /T on Windows).
  5. Hung/stalled workers are bounded by configurable stall timeouts without cutting short
     legitimate slow 1200s+ inferences that report progress.
"""

from __future__ import annotations

from collections import deque
import argparse
import atexit
import ctypes
import json
import logging
import os
import signal
import subprocess
import sys
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Callable, Deque, Dict, List, Optional, Set, Tuple

try:
    import psutil  # type: ignore
except ImportError:  # pragma: no cover
    psutil = None  # type: ignore

try:
    from services.logging_config import redact_secrets
except ImportError:
    from backend.services.logging_config import redact_secrets

logger = logging.getLogger("yatzar.worker_runner")

SERVICES_DIR = Path(__file__).resolve().parent
BACKEND_DIR = SERVICES_DIR.parent
REPO_ROOT = BACKEND_DIR.parent
WORKER_RUNTIME_DIR = BACKEND_DIR / "cache" / "worker_runtime"
WORKER_RUNTIME_DIR.mkdir(parents=True, exist_ok=True)


_ACTIVE_CHILD_PIDS_LOCK = threading.Lock()
_ACTIVE_CHILD_PIDS: Set[int] = set()
_ACTIVE_CHILD_RECORDS: Dict[int, Dict[str, Any]] = {}
_UNRESOLVED_CHILD_RECORDS: Dict[int, Dict[str, Any]] = {}
_WINDOWS_JOB_HANDLE: Any = None
_DEFAULT_PIPE_MAX_BYTES = 256 * 1024
_DEFAULT_PIPE_MAX_LINES = 1500


def _get_or_create_windows_kill_on_close_job() -> Any:
    """
    CR1-046: Creates a single Windows Job Object configured with
    JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE so that if Flask crashes or is terminated
    abruptly, the OS kernel immediately cleans up ONLY assigned child workers
    without touching unrelated Python processes.
    """
    global _WINDOWS_JOB_HANDLE
    if os.name != "nt":
        return None
    if _WINDOWS_JOB_HANDLE is not None:
        return _WINDOWS_JOB_HANDLE
    try:
        kernel32 = ctypes.windll.kernel32
        kernel32.CreateJobObjectW.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p]
        kernel32.CreateJobObjectW.restype = ctypes.c_void_p
        kernel32.SetInformationJobObject.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_void_p, ctypes.c_uint32]
        kernel32.SetInformationJobObject.restype = ctypes.c_int
        kernel32.AssignProcessToJobObject.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
        kernel32.AssignProcessToJobObject.restype = ctypes.c_int
        kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
        kernel32.CloseHandle.restype = ctypes.c_int

        job = kernel32.CreateJobObjectW(None, None)
        if not job:
            return None

        class _IO_COUNTERS(ctypes.Structure):
            _fields_ = [
                ("ReadOperationCount", ctypes.c_uint64),
                ("WriteOperationCount", ctypes.c_uint64),
                ("OtherOperationCount", ctypes.c_uint64),
                ("ReadTransferCount", ctypes.c_uint64),
                ("WriteTransferCount", ctypes.c_uint64),
                ("OtherTransferCount", ctypes.c_uint64),
            ]

        class _JOBOBJECT_BASIC_LIMIT_INFORMATION(ctypes.Structure):
            _fields_ = [
                ("PerProcessUserTimeLimit", ctypes.c_int64),
                ("PerJobUserTimeLimit", ctypes.c_int64),
                ("LimitFlags", ctypes.c_uint32),
                ("MinimumWorkingSetSize", ctypes.c_size_t),
                ("MaximumWorkingSetSize", ctypes.c_size_t),
                ("ActiveProcessLimit", ctypes.c_uint32),
                ("Affinity", ctypes.c_size_t),
                ("PriorityClass", ctypes.c_uint32),
                ("SchedulingClass", ctypes.c_uint32),
            ]

        class _JOBOBJECT_EXTENDED_LIMIT_INFORMATION(ctypes.Structure):
            _fields_ = [
                ("BasicLimitInformation", _JOBOBJECT_BASIC_LIMIT_INFORMATION),
                ("IoInfo", _IO_COUNTERS),
                ("ProcessMemoryLimit", ctypes.c_size_t),
                ("JobMemoryLimit", ctypes.c_size_t),
                ("PeakProcessMemoryUsed", ctypes.c_size_t),
                ("PeakJobMemoryUsed", ctypes.c_size_t),
            ]

        info = _JOBOBJECT_EXTENDED_LIMIT_INFORMATION()
        # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x2000; JobObjectExtendedLimitInformation = 9
        info.BasicLimitInformation.LimitFlags = 0x2000
        ok = kernel32.SetInformationJobObject(
            job,
            9,
            ctypes.byref(info),
            ctypes.sizeof(info),
        )
        if not ok:
            kernel32.CloseHandle(job)
            return None
        _WINDOWS_JOB_HANDLE = job
        return _WINDOWS_JOB_HANDLE
    except Exception as exc:
        logger.debug(f"[WORKER SUPERVISOR] Job Object init note: {exc}")
        return None


def _safe_process_create_time(pid: Optional[int]) -> Optional[float]:
    if not pid or pid <= 0 or psutil is None:
        return None
    try:
        return float(psutil.Process(int(pid)).create_time())
    except Exception:
        return None


def _is_same_process_alive(pid: Optional[int], expected_create_time: Optional[float]) -> bool:
    if not pid or pid <= 0:
        return False
    if psutil is not None:
        try:
            proc = psutil.Process(int(pid))
            if not proc.is_running() or proc.status() == psutil.STATUS_ZOMBIE:
                return False
            if expected_create_time is not None:
                return abs(float(proc.create_time()) - float(expected_create_time)) <= 2.0
            return True
        except Exception:
            return False
    try:
        os.kill(int(pid), 0)
        return True
    except OSError:
        return False


def _snapshot_process_tree(pid: int, expected_create_time: Optional[float] = None) -> List[Dict[str, Any]]:
    """
    Captures (pid, create_time) for the root process and every descendant before
    sending termination signals so PID reuse cannot cause misidentification later.
    """
    snapshot: List[Dict[str, Any]] = []
    if psutil is None:
        return [{"pid": int(pid), "create_time": expected_create_time, "is_root": True}]
    try:
        root = psutil.Process(int(pid))
        root_ct = float(root.create_time())
        if expected_create_time is not None and abs(root_ct - float(expected_create_time)) > 2.0:
            return []
        snapshot.append({"pid": int(pid), "create_time": root_ct, "is_root": True})
        try:
            for child in root.children(recursive=True):
                try:
                    snapshot.append({
                        "pid": int(child.pid),
                        "create_time": float(child.create_time()),
                        "is_root": False,
                    })
                except Exception:
                    continue
        except Exception:
            pass
    except Exception:
        if expected_create_time is None and _is_same_process_alive(pid, None):
            snapshot.append({"pid": int(pid), "create_time": None, "is_root": True})
    return snapshot


def _assign_process_to_parent_lifetime(proc: subprocess.Popen) -> Tuple[bool, Optional[str]]:
    ctime = _safe_process_create_time(proc.pid)
    with _ACTIVE_CHILD_PIDS_LOCK:
        _ACTIVE_CHILD_PIDS.add(proc.pid)
        _ACTIVE_CHILD_RECORDS[proc.pid] = {
            "pid": proc.pid,
            "create_time": ctime,
            "started_at": time.time(),
            "status": "starting",
        }
    if os.name == "nt":
        job = _get_or_create_windows_kill_on_close_job()
        handle = getattr(proc, "_handle", None)
        if not job or not handle:
            reason = f"Windows Job Object unavailable for child PID {proc.pid}"
            logger.warning(f"[WORKER SUPERVISOR] {reason}.")
            return False, reason
        try:
            ok = ctypes.windll.kernel32.AssignProcessToJobObject(job, int(handle))
            if not ok:
                err_code = ctypes.windll.kernel32.GetLastError()
                reason = f"AssignProcessToJobObject returned 0 (winerr={err_code}) for PID {proc.pid}"
                logger.warning(f"[WORKER SUPERVISOR] {reason}.")
                return False, reason
            return True, None
        except Exception as exc:
            reason = f"AssignProcessToJobObject failed for PID {proc.pid}: {exc}"
            logger.warning(f"[WORKER SUPERVISOR] {reason}")
            return False, reason
    return True, None


@atexit.register
def _cleanup_tracked_worker_trees() -> None:
    with _ACTIVE_CHILD_PIDS_LOCK:
        records = [
            (pid, dict(_ACTIVE_CHILD_RECORDS.get(pid) or {"pid": pid, "create_time": None}))
            for pid in list(_ACTIVE_CHILD_PIDS)
        ]
    for pid, rec in records:
        terminate_process_tree(pid, expected_create_time=rec.get("create_time"), timeout_sec=2.0)


def get_python_executable() -> Path:
    venv_py = BACKEND_DIR / "venv" / "Scripts" / "python.exe"
    if venv_py.exists():
        return venv_py
    venv_unix = BACKEND_DIR / "venv" / "bin" / "python"
    if venv_unix.exists():
        return venv_unix
    return Path(sys.executable)


def terminate_process_tree_detailed(
    pid: Optional[int],
    timeout_sec: float = 5.0,
    expected_create_time: Optional[float] = None,
) -> Dict[str, Any]:
    """
    CR1-V004 / CR1-V007: Safely terminates a worker process and all descendants,
    verifying actual process-tree death (matching `create_time` so reused PIDs are
    never targeted or misattributed).
    """
    if not pid or pid <= 0:
        return {"confirmed": True, "alive_processes": [], "attempted": False, "error": None}

    snapshot = _snapshot_process_tree(int(pid), expected_create_time=expected_create_time)
    if not snapshot:
        # Process (matching create_time) already exited cleanly
        return {"confirmed": True, "alive_processes": [], "attempted": False, "error": None}

    err_msg: Optional[str] = None
    try:
        if os.name == "nt":
            res = subprocess.run(
                ["taskkill", "/F", "/T", "/PID", str(int(pid))],
                capture_output=True,
                text=True,
                timeout=max(1.0, float(timeout_sec)),
            )
            if res.returncode != 0 and res.stderr:
                err_msg = res.stderr.strip()
        else:
            try:
                os.killpg(os.getpgid(int(pid)), signal.SIGKILL)
            except Exception:
                try:
                    os.kill(int(pid), signal.SIGKILL)
                except ProcessLookupError:
                    pass
    except Exception as exc:
        err_msg = str(exc)
        logger.warning(f"[WORKER SUPERVISOR] Could not terminate process tree PID {pid}: {exc}")

    # Kill any remaining snapshot members individually if their create_time still matches
    if psutil is not None:
        procs_to_wait = []
        for entry in snapshot:
            ep_pid = int(entry["pid"])
            ep_ct = entry.get("create_time")
            if not _is_same_process_alive(ep_pid, ep_ct):
                continue
            try:
                p = psutil.Process(ep_pid)
                if ep_ct is None or abs(float(p.create_time()) - float(ep_ct)) <= 2.0:
                    p.kill()
                    procs_to_wait.append((p, ep_ct))
            except Exception as exc:
                err_msg = err_msg or str(exc)
        if procs_to_wait:
            try:
                psutil.wait_procs([p for p, _ in procs_to_wait], timeout=min(1.5, max(0.2, float(timeout_sec) * 0.4)))
            except Exception:
                pass
    else:
        time.sleep(min(0.25, max(0.05, float(timeout_sec) * 0.1)))

    alive: List[Dict[str, Any]] = []
    for entry in snapshot:
        ep_pid = int(entry["pid"])
        ep_ct = entry.get("create_time")
        if _is_same_process_alive(ep_pid, ep_ct):
            alive.append(dict(entry))

    confirmed = len(alive) == 0
    return {
        "confirmed": confirmed,
        "alive_processes": alive,
        "attempted": True,
        "error": err_msg,
    }


def terminate_process_tree(
    pid: Optional[int],
    timeout_sec: float = 5.0,
    expected_create_time: Optional[float] = None,
) -> bool:
    """
    Safely terminates a worker process and all child processes (including nested
    step_runner subprocesses) across Windows and POSIX platforms.
    Returns True ONLY when termination of the tracked process tree is confirmed.
    """
    details = terminate_process_tree_detailed(
        pid,
        timeout_sec=timeout_sec,
        expected_create_time=expected_create_time,
    )
    return bool(details["confirmed"])


def get_unresolved_workers() -> List[Dict[str, Any]]:
    with _ACTIVE_CHILD_PIDS_LOCK:
        return [dict(v) for v in _UNRESOLVED_CHILD_RECORDS.values()]


def reconcile_unresolved_workers() -> Dict[str, Any]:
    """
    CR1-V007: Re-checks unresolved child trees (create_time-guarded) and clears
    records only after all tracked processes have exited.
    """
    still_alive: List[Dict[str, Any]] = []
    cleared_pids: List[int] = []
    with _ACTIVE_CHILD_PIDS_LOCK:
        items = list(_UNRESOLVED_CHILD_RECORDS.items())
    for pid, rec in items:
        tracked_list = rec.get("alive_processes") or [{"pid": pid, "create_time": rec.get("create_time"), "is_root": True}]
        alive_now = [
            dict(entry)
            for entry in tracked_list
            if _is_same_process_alive(entry.get("pid"), entry.get("create_time"))
        ]
        if alive_now:
            rec["alive_processes"] = alive_now
            still_alive.append(dict(rec))
        else:
            cleared_pids.append(pid)
            with _ACTIVE_CHILD_PIDS_LOCK:
                _UNRESOLVED_CHILD_RECORDS.pop(pid, None)
                _ACTIVE_CHILD_PIDS.discard(pid)
                _ACTIVE_CHILD_RECORDS.pop(pid, None)
    return {
        "unresolved_count": len(still_alive),
        "unresolved_workers": still_alive,
        "cleared_pids": cleared_pids,
    }


class _BoundedPipeCollector:
    """
    CR1-V006: Continuously drains a subprocess pipe in a daemon thread so OS pipe
    buffers never deadlock, applying credential redaction and strict byte/line caps.
    """

    def __init__(
        self,
        stream: Any,
        *,
        max_bytes: int = _DEFAULT_PIPE_MAX_BYTES,
        max_lines: int = _DEFAULT_PIPE_MAX_LINES,
        name: str = "pipe",
    ) -> None:
        self._stream = stream
        self._max_bytes = max(1024, int(max_bytes))
        self._max_lines = max(50, int(max_lines))
        self._lines: Deque[str] = deque()
        self._retained_bytes = 0
        self._total_bytes = 0
        self._truncated_bytes = 0
        self._lock = threading.Lock()
        self._thread: Optional[threading.Thread] = None
        if stream is not None:
            self._thread = threading.Thread(target=self._drain, name=f"worker-{name}-drain", daemon=True)
            self._thread.start()

    def _drain(self) -> None:
        try:
            for raw_line in iter(self._stream.readline, ""):
                if not raw_line:
                    break
                try:
                    safe_line = redact_secrets(raw_line)
                except Exception:
                    safe_line = raw_line
                b_len = len(safe_line.encode("utf-8", errors="replace"))
                with self._lock:
                    self._total_bytes += b_len
                    self._lines.append(safe_line)
                    self._retained_bytes += b_len
                    while (len(self._lines) > self._max_lines or self._retained_bytes > self._max_bytes) and len(self._lines) > 1:
                        dropped = self._lines.popleft()
                        d_len = len(dropped.encode("utf-8", errors="replace"))
                        self._retained_bytes = max(0, self._retained_bytes - d_len)
                        self._truncated_bytes += d_len
        except Exception:
            pass
        finally:
            try:
                self._stream.close()
            except Exception:
                pass

    def finish(self, timeout_sec: float = 1.5) -> Tuple[str, int, int]:
        if self._thread is not None and self._thread.is_alive():
            self._thread.join(timeout=max(0.05, float(timeout_sec)))
        with self._lock:
            text = "".join(self._lines)
            if self._truncated_bytes > 0:
                text = f"[... truncated {self._truncated_bytes} bytes of earlier output ...]\n" + text
            return text, self._total_bytes, self._truncated_bytes


def _atomic_write_json(path: Path, data: Dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.name}.{uuid.uuid4().hex[:8]}.tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2)
    os.replace(tmp, path)


def run_supervised_subprocess(
    cmd: List[str],
    *,
    env: Optional[Dict[str, str]] = None,
    cwd: Optional[Path] = None,
    progress_file: Optional[Path] = None,
    result_file: Optional[Path] = None,
    cancellation_check: Optional[Callable[[], bool]] = None,
    on_pid: Optional[Callable[[int], None]] = None,
    on_progress: Optional[Callable[[str, float], None]] = None,
    on_gpu_released: Optional[Callable[[], None]] = None,
    stall_timeout_sec: Optional[float] = None,
    max_runtime_sec: Optional[float] = None,
    poll_interval_sec: float = 0.25,
    require_job_object: bool = True,
    max_pipe_bytes: int = _DEFAULT_PIPE_MAX_BYTES,
    gpu_job_id: Optional[str] = None,
) -> Dict[str, Any]:
    """
    Executes a command under process-tree supervision with:
      - mandatory Windows Job Object assignment + startup handshake for `--worker` CLIs
      - continuous non-blocking redacted stdout/stderr pipe draining (no buffer deadlock)
      - real-time cancellation polling & verified tree termination
      - fail-closed GPU quarantine when process-tree termination cannot be confirmed
      - progress file polling -> callback forwarding
      - configurable stall & hard ceiling timeouts (without aborting healthy long runs)
    """
    spawn_env = (env or os.environ.copy()).copy()
    try:
        from services.gpu_resource_manager import get_gpu_resource_manager
    except ImportError:
        from backend.services.gpu_resource_manager import get_gpu_resource_manager
    gpu_mgr = get_gpu_resource_manager()
    active_tok = gpu_mgr.current_lease_token()
    if active_tok:
        spawn_env.setdefault("YATZAR_GPU_LEASE_TOKEN", active_tok)

    sync_file: Optional[Path] = None
    if "--worker" in cmd or spawn_env.get("YATZAR_REQUIRE_PARENT_JOB_SYNC") == "1":
        sync_file = WORKER_RUNTIME_DIR / f"job_sync_{uuid.uuid4().hex[:10]}.json"
        spawn_env["YATZAR_PARENT_JOB_SYNC_FILE"] = str(sync_file)

    kwargs: Dict[str, Any] = {
        "stdout": subprocess.PIPE,
        "stderr": subprocess.PIPE,
        "text": True,
        "encoding": "utf-8",
        "errors": "replace",
        "bufsize": 1,
        "env": spawn_env,
        "cwd": str(cwd or REPO_ROOT),
    }
    if os.name == "nt":
        kwargs["creationflags"] = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x00000200)
    else:
        kwargs["start_new_session"] = True

    proc = subprocess.Popen(cmd, **kwargs)
    proc_create_time = _safe_process_create_time(proc.pid)
    assigned_ok, assign_err = _assign_process_to_parent_lifetime(proc)

    if os.name == "nt" and require_job_object and not assigned_ok:
        if sync_file is not None:
            try:
                _atomic_write_json(sync_file, {"job_assigned": False, "error": assign_err or "Job object assignment failed"})
            except Exception:
                pass
        stdout_drain = _BoundedPipeCollector(proc.stdout, max_bytes=max_pipe_bytes, name=f"{proc.pid}-out")
        stderr_drain = _BoundedPipeCollector(proc.stderr, max_bytes=max_pipe_bytes, name=f"{proc.pid}-err")
        term_info = terminate_process_tree_detailed(proc.pid, timeout_sec=3.0, expected_create_time=proc_create_time)
        try:
            proc.wait(timeout=1.0)
        except Exception:
            pass
        stdout_text, _, _ = stdout_drain.finish(timeout_sec=1.0)
        stderr_text, _, _ = stderr_drain.finish(timeout_sec=1.0)
        if sync_file is not None and sync_file.exists():
            try:
                sync_file.unlink()
            except Exception:
                pass
        if term_info["confirmed"]:
            with _ACTIVE_CHILD_PIDS_LOCK:
                _ACTIVE_CHILD_PIDS.discard(proc.pid)
                _ACTIVE_CHILD_RECORDS.pop(proc.pid, None)
            if on_gpu_released:
                try:
                    on_gpu_released()
                except Exception:
                    pass
        else:
            with _ACTIVE_CHILD_PIDS_LOCK:
                _UNRESOLVED_CHILD_RECORDS[proc.pid] = {
                    "pid": proc.pid,
                    "create_time": proc_create_time,
                    "alive_processes": term_info["alive_processes"],
                    "reason": assign_err or "Job object assignment failure + unresolved kill",
                    "recorded_at": time.time(),
                }
            if on_gpu_released is not None:
                try:
                    gpu_mgr.quarantine_gpu(
                        f"Failed to terminate worker PID {proc.pid} after Windows Job Object assignment failure",
                        job_id=gpu_job_id,
                        unresolved_processes=term_info["alive_processes"],
                    )
                except Exception:
                    pass
        return {
            "pid": proc.pid,
            "returncode": proc.returncode if proc.returncode is not None else -1,
            "cancelled": False,
            "timed_out_reason": None,
            "job_object_failed": True,
            "error": assign_err or "Windows Job Object assignment failed",
            "error_code": "JOB_OBJECT_ASSIGNMENT_FAILED",
            "termination_confirmed": bool(term_info["confirmed"]),
            "unresolved_processes": term_info["alive_processes"],
            "gpu_quarantined": bool(not term_info["confirmed"] and on_gpu_released is not None),
            "stdout": stdout_text or "",
            "stderr": stderr_text or "",
            "result": {
                "success": False,
                "error": assign_err or "Windows Job Object assignment failed",
                "error_code": "JOB_OBJECT_ASSIGNMENT_FAILED",
                "recoverable": False,
            },
        }

    if sync_file is not None:
        try:
            _atomic_write_json(
                sync_file,
                {"job_assigned": True, "pid": proc.pid, "create_time": proc_create_time, "ts": time.time()},
            )
        except Exception as sync_exc:
            logger.warning(f"[WORKER SUPERVISOR] Failed writing startup sync file {sync_file}: {sync_exc}")

    with _ACTIVE_CHILD_PIDS_LOCK:
        if proc.pid in _ACTIVE_CHILD_RECORDS:
            _ACTIVE_CHILD_RECORDS[proc.pid]["status"] = "running"

    if on_pid:
        try:
            on_pid(proc.pid)
        except Exception:
            pass

    stdout_drain = _BoundedPipeCollector(proc.stdout, max_bytes=max_pipe_bytes, name=f"{proc.pid}-out")
    stderr_drain = _BoundedPipeCollector(proc.stderr, max_bytes=max_pipe_bytes, name=f"{proc.pid}-err")

    t_start = time.monotonic()
    last_activity = t_start
    last_progress_sig = None
    gpu_released_notified = False
    cancelled = False
    timed_out_reason: Optional[str] = None
    termination_details: Optional[Dict[str, Any]] = None

    while True:
        ret = proc.poll()

        # Poll progress side-channel if provided
        if progress_file and progress_file.exists():
            try:
                pdata = json.loads(progress_file.read_text(encoding="utf-8"))
                sig = (pdata.get("phase"), pdata.get("progress"), pdata.get("gpu_idle"))
                if sig != last_progress_sig:
                    last_progress_sig = sig
                    last_activity = time.monotonic()
                    if on_progress and pdata.get("phase") is not None:
                        on_progress(str(pdata["phase"]), float(pdata.get("progress") or 0.0))
            except Exception:
                pass

        if ret is not None:
            break

        if cancellation_check and cancellation_check():
            cancelled = True
            termination_details = terminate_process_tree_detailed(
                proc.pid,
                timeout_sec=5.0,
                expected_create_time=proc_create_time,
            )
            if termination_details["confirmed"]:
                try:
                    proc.wait(timeout=2.0)
                except Exception:
                    pass
            break

        now = time.monotonic()
        if max_runtime_sec and max_runtime_sec > 0 and (now - t_start) > max_runtime_sec:
            timed_out_reason = f"Worker exceeded maximum runtime limit ({max_runtime_sec:.0f}s)"
            termination_details = terminate_process_tree_detailed(
                proc.pid,
                timeout_sec=5.0,
                expected_create_time=proc_create_time,
            )
            break

        if stall_timeout_sec and stall_timeout_sec > 0 and (now - last_activity) > stall_timeout_sec:
            timed_out_reason = f"Worker stalled with no progress heartbeat for {stall_timeout_sec:.0f}s"
            termination_details = terminate_process_tree_detailed(
                proc.pid,
                timeout_sec=5.0,
                expected_create_time=proc_create_time,
            )
            break

        time.sleep(poll_interval_sec)

    # Ensure no lingering descendants remain even after root exits normally (CR1-V004)
    if termination_details is None:
        try:
            proc.wait(timeout=2.0)
        except Exception:
            pass
        snapshot_after = _snapshot_process_tree(proc.pid, expected_create_time=proc_create_time)
        alive_after = [
            dict(entry)
            for entry in snapshot_after
            if _is_same_process_alive(entry.get("pid"), entry.get("create_time"))
        ]
        if alive_after:
            termination_details = terminate_process_tree_detailed(
                proc.pid,
                timeout_sec=3.0,
                expected_create_time=proc_create_time,
            )
        else:
            termination_details = {"confirmed": True, "alive_processes": [], "attempted": False, "error": None}
    else:
        # Re-check once after brief drain in case child was finishing exit
        if termination_details["confirmed"]:
            still_alive = [
                dict(entry)
                for entry in _snapshot_process_tree(proc.pid, expected_create_time=proc_create_time)
                if _is_same_process_alive(entry.get("pid"), entry.get("create_time"))
            ]
            if still_alive:
                termination_details["confirmed"] = False
                termination_details["alive_processes"] = still_alive

    termination_confirmed = bool(termination_details["confirmed"])
    unresolved_procs = list(termination_details.get("alive_processes") or [])

    if sync_file is not None and sync_file.exists():
        try:
            sync_file.unlink()
        except Exception:
            pass

    stdout_text, stdout_total_bytes, stdout_truncated_bytes = stdout_drain.finish(timeout_sec=1.5)
    stderr_text, stderr_total_bytes, stderr_truncated_bytes = stderr_drain.finish(timeout_sec=1.5)

    # CR1-V007: Remove from active tracking ONLY if process-tree termination is confirmed
    if termination_confirmed:
        with _ACTIVE_CHILD_PIDS_LOCK:
            _ACTIVE_CHILD_PIDS.discard(proc.pid)
            _ACTIVE_CHILD_RECORDS.pop(proc.pid, None)
            _UNRESOLVED_CHILD_RECORDS.pop(proc.pid, None)
    else:
        with _ACTIVE_CHILD_PIDS_LOCK:
            _ACTIVE_CHILD_RECORDS[proc.pid] = {
                "pid": proc.pid,
                "create_time": proc_create_time,
                "started_at": _ACTIVE_CHILD_RECORDS.get(proc.pid, {}).get("started_at"),
                "status": "unresolved_termination",
                "alive_processes": unresolved_procs,
            }
            _UNRESOLVED_CHILD_RECORDS[proc.pid] = {
                "pid": proc.pid,
                "create_time": proc_create_time,
                "alive_processes": unresolved_procs,
                "reason": timed_out_reason or ("cancellation_unresolved" if cancelled else "descendant_unresolved"),
                "recorded_at": time.time(),
            }

    # CR1-V004: Release GPU ownership ONLY after confirmed worker process-tree termination.
    # Otherwise quarantine the GPU resource so no concurrent job collides with live descendants.
    gpu_quarantined = False
    if termination_confirmed:
        if on_gpu_released and not gpu_released_notified:
            try:
                on_gpu_released()
                gpu_released_notified = True
            except Exception:
                pass
    else:
        if on_gpu_released is not None:
            try:
                gpu_mgr.quarantine_gpu(
                    f"Worker PID {proc.pid} termination unconfirmed ({len(unresolved_procs)} live process(es))",
                    job_id=gpu_job_id,
                    unresolved_processes=unresolved_procs,
                )
                gpu_quarantined = True
            except Exception as q_exc:
                logger.error(f"[WORKER SUPERVISOR] Failed to record GPU quarantine for PID {proc.pid}: {q_exc}")

    parsed_result: Optional[Dict[str, Any]] = None
    if result_file and result_file.exists():
        try:
            parsed_result = json.loads(result_file.read_text(encoding="utf-8"))
        except Exception:
            parsed_result = None

    return {
        "pid": proc.pid,
        "returncode": proc.returncode,
        "cancelled": cancelled,
        "timed_out_reason": timed_out_reason,
        "termination_confirmed": termination_confirmed,
        "unresolved_processes": unresolved_procs,
        "gpu_quarantined": gpu_quarantined,
        "stdout": stdout_text or "",
        "stderr": stderr_text or "",
        "stdout_total_bytes": stdout_total_bytes,
        "stdout_truncated_bytes": stdout_truncated_bytes,
        "stderr_total_bytes": stderr_total_bytes,
        "stderr_truncated_bytes": stderr_truncated_bytes,
        "result": parsed_result,
    }


def _wait_for_parent_job_handshake(timeout_sec: float = 5.0) -> None:
    """CR1-V005: Blocks heavy worker initialization until parent confirms Job Object assignment."""
    sync_path_str = os.environ.get("YATZAR_PARENT_JOB_SYNC_FILE")
    if not sync_path_str:
        return
    sync_path = Path(sync_path_str)
    deadline = time.monotonic() + max(0.1, float(timeout_sec))
    while time.monotonic() < deadline:
        if sync_path.exists():
            try:
                payload = json.loads(sync_path.read_text(encoding="utf-8"))
                if payload.get("job_assigned") is True:
                    return
                if payload.get("job_assigned") is False:
                    raise RuntimeError(payload.get("error") or "Parent failed Windows Job Object assignment")
            except RuntimeError:
                raise
            except Exception:
                pass
        time.sleep(0.01)
    raise RuntimeError("Timed out waiting for parent Windows Job Object assignment handshake")


def _run_worker_cli(worker_type: str, spec_file: Path, result_file: Path, progress_file: Path) -> int:
    for p in (str(REPO_ROOT), str(BACKEND_DIR)):
        if p not in sys.path:
            sys.path.insert(0, p)

    logging.basicConfig(level=logging.INFO)
    _wait_for_parent_job_handshake(timeout_sec=5.0)
    spec = json.loads(spec_file.read_text(encoding="utf-8"))

    def emit_progress(phase: str, pct: float, gpu_idle: bool = False) -> None:
        _atomic_write_json(
            progress_file,
            {"phase": phase, "progress": float(pct), "gpu_idle": bool(gpu_idle), "pid": os.getpid(), "ts": time.time()},
        )

    try:
        if worker_type == "zero123plus":
            from services.image_generation_service import ImageGenerationService

            emit_progress("Preprocessing reference image", 0.15)
            svc = ImageGenerationService.get_instance()
            res = svc.synthesize_views(
                image_input=spec["reference_image"],
                product_id=spec.get("product_id", "PROD-GEN"),
                num_inference_steps=spec.get("num_inference_steps"),
                guidance_scale=spec.get("guidance_scale"),
                seed=spec.get("seed"),
                profile_id=spec.get("profile_id"),
                progress_callback=lambda phase, pct: emit_progress(phase, pct, gpu_idle=False),
            )
            emit_progress("Finalizing 6-View Grid Export", 0.96, gpu_idle=True)
            _atomic_write_json(result_file, res)
            return 0 if res.get("success") else 1

        elif worker_type == "pixal3d":
            from services.pixal3d_adapter import Pixal3DProductionAdapter, configure_pixal3d_runtime_env

            configure_pixal3d_runtime_env()
            adapter = Pixal3DProductionAdapter()
            res = adapter.reconstruct(
                image_input=spec["reference_image"],
                output_glb_path=spec["output_glb_path"],
                product_name=spec.get("product_name", "Asset"),
                progress_callback=lambda phase, pct: emit_progress(phase, pct, gpu_idle=False),
            )
            emit_progress("Finalizing Single-View GLB Export", 0.99, gpu_idle=False)
            _atomic_write_json(result_file, res)
            return 0 if res.get("success") else 1

        elif worker_type == "pixal3d_mv":
            from services.pixal3d_mv_worker import Pixal3DMVSequentialWorker

            worker = Pixal3DMVSequentialWorker()
            res = worker.execute_reconstruction(
                approved_images=spec.get("approved_views") or [],
                output_glb_path=spec["output_glb_path"],
                product_name=spec.get("product_name", "Asset"),
                primary_reference=spec.get("reference_image"),
                progress_callback=lambda phase, pct: emit_progress(phase, pct, gpu_idle=False),
                release_gpu_callback=lambda: emit_progress("Cleaning mesh topology (CPU)", 0.96, gpu_idle=False),
                allow_generated_views=bool(spec.get("allow_generated_views", False)),
            )
            emit_progress("Complete", 1.0, gpu_idle=False)
            _atomic_write_json(result_file, res)
            return 0 if res.get("success") else 1

        else:
            raise ValueError(f"Unsupported worker type: {worker_type}")

    except Exception as exc:
        from services.memory_diagnostics import classify_error, collect_emergency_memory_snapshot

        cls_info = classify_error(exc)
        err_payload = {
            "success": False,
            "error": str(exc),
            "error_code": cls_info["error_code"],
            "recoverable": cls_info["recoverable"],
            "memory_snapshot": collect_emergency_memory_snapshot(f"worker.{worker_type}.error"),
        }
        _atomic_write_json(result_file, err_payload)
        logger.error(f"[WORKER {worker_type}] Failed ({cls_info['error_code']}): {exc}", exc_info=True)
        return 1


def main() -> None:
    parser = argparse.ArgumentParser(description="Yatzar Isolated AI Worker Runner")
    parser.add_argument("--worker", required=True, choices=["zero123plus", "pixal3d", "pixal3d_mv"])
    parser.add_argument("--spec-file", required=True)
    parser.add_argument("--result-file", required=True)
    parser.add_argument("--progress-file", required=True)
    args = parser.parse_args()
    code = _run_worker_cli(
        worker_type=args.worker,
        spec_file=Path(args.spec_file),
        result_file=Path(args.result_file),
        progress_file=Path(args.progress_file),
    )
    sys.exit(code)


if __name__ == "__main__":
    main()
