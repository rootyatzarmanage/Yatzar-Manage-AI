"""
Yatzar Persistent SQLite Storage Layer (CR1-001, CR1-002, CR1-003, CR1-011, CR1-014)
======================================================================================
Local-first persistent storage replacing volatile in-memory PRODUCTS_DB and
non-persistent ReconstructionQueueManager state.

Tables:
  - products: Persistent user product records with collision-resistant IDs (PROD-<hex12>).
  - jobs: Unified persistent job records across research, view synthesis, and 3D reconstruction.
  - job_attempts: Attempt & retry lineage preserving root_job_id, parent_job_id, attempt_number.
  - artifacts: Authoritative artifact index binding exact GLB/image outputs to job_id, engine, config, and SHA-256.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import sqlite3
import struct
import threading
import time
import uuid
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Callable, Dict, Iterator, List, Optional, TypeVar

logger = logging.getLogger(__name__)

_T = TypeVar("_T")

BACKEND_DIR = Path(__file__).resolve().parent.parent
DEFAULT_DB_PATH = BACKEND_DIR / "cache" / "yatzar.db"
VALID_DB_SYNCHRONOUS_MODES = {"NORMAL", "FULL"}
DEFAULT_DB_SYNCHRONOUS_MODE = "FULL"
GLB_MAGIC = b"glTF"
GLB_JSON_CHUNK_TYPE = 0x4E4F534A  # 'JSON' little-endian


def resolve_db_synchronous_mode(explicit_mode: Optional[str] = None) -> str:
    """
    CR1-V014: Validates the explicit SQLite WAL durability policy.
      - FULL (default): WAL + synchronous=FULL guarantees committed transactions survive
        both process crashes AND OS/power loss without silent WAL tail loss, with minimal
        overhead given low-frequency job/product metadata writes.
      - NORMAL: WAL + synchronous=NORMAL guarantees process-crash durability only and trades
        power-loss durability of recent uncheckpointed WAL frames for fewer fsyncs.
    """
    raw = explicit_mode if explicit_mode is not None else os.environ.get("YATZAR_DB_SYNCHRONOUS_MODE", DEFAULT_DB_SYNCHRONOUS_MODE)
    mode = str(raw or "").strip().upper()
    if mode not in VALID_DB_SYNCHRONOUS_MODES:
        raise ValueError(
            f"Unsupported SQLite synchronous policy '{mode}'. Must be one of {sorted(VALID_DB_SYNCHRONOUS_MODES)}."
        )
    return mode


def get_db_path() -> Path:
    override = str(os.environ.get("YATZAR_DB_PATH", "") or "").strip()
    if override:
        p = Path(override)
        p.parent.mkdir(parents=True, exist_ok=True)
        return p
    DEFAULT_DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    return DEFAULT_DB_PATH


def generate_unique_product_id(prefix: str = "PROD") -> str:
    """Collision-resistant UUID-backed product identifier replacing length-based counters."""
    return f"{prefix}-{uuid.uuid4().hex[:12].upper()}"


class PersistenceError(RuntimeError):
    """Raised when persistent database or artifact index state cannot be durably written (CR1-078)."""

    def __init__(self, message: str, error_code: str = "PERSISTENCE_FAILURE"):
        super().__init__(message)
        self.error_code = error_code


class ArtifactValidationError(PersistenceError):
    """Raised when a candidate artifact fails existence, containment, ownership, checksum, or GLB validation (CR1-V011)."""

    def __init__(self, message: str, error_code: str = "INVALID_ARTIFACT_FILE"):
        super().__init__(message, error_code=error_code)


def _is_transient_sqlite_lock_error(exc: BaseException) -> bool:
    cur: Optional[BaseException] = exc
    while cur is not None:
        if isinstance(cur, sqlite3.OperationalError):
            msg = str(cur).lower()
            if "locked" in msg or "busy" in msg:
                return True
        cur = cur.__cause__ or cur.__context__
    return False


def _authorized_artifact_roots() -> List[Path]:
    try:
        from services.url_utils import GENERATED_VIEWS_DIR, MODELS_OUTPUT_DIR
    except ImportError:
        from backend.services.url_utils import GENERATED_VIEWS_DIR, MODELS_OUTPUT_DIR
    return [MODELS_OUTPUT_DIR.resolve(), GENERATED_VIEWS_DIR.resolve()]


def _validate_glb_file_structure(path: Path) -> None:
    """
    CR1-V011: Validates GLB v2 binary container structure without GPU initialization:
      - >= 20 bytes total
      - magic == b'glTF', version == 2, total declared length == file size
      - First chunk type == JSON (0x4E4F534A) with valid JSON object payload
    """
    fsize = path.stat().st_size
    if fsize < 20:
        raise ArtifactValidationError(
            f"GLB file '{path.name}' is too small ({fsize} bytes < 20 bytes minimum binary glTF header).",
            error_code="INVALID_GLB_STRUCTURE",
        )
    with open(path, "rb") as rf:
        hdr = rf.read(20)
        magic, version, total_len, chunk_len, chunk_type = struct.unpack("<4sIIII", hdr)
        if magic != GLB_MAGIC or version != 2:
            raise ArtifactValidationError(
                f"GLB file '{path.name}' has invalid header magic/version (expected glTF v2).",
                error_code="INVALID_GLB_STRUCTURE",
            )
        if total_len != fsize or total_len < 20 + chunk_len:
            raise ArtifactValidationError(
                f"GLB file '{path.name}' declared length ({total_len}) mismatches actual size ({fsize}).",
                error_code="INVALID_GLB_STRUCTURE",
            )
        if chunk_type != GLB_JSON_CHUNK_TYPE or chunk_len <= 0 or chunk_len > min(fsize - 20, 16 * 1024 * 1024):
            raise ArtifactValidationError(
                f"GLB file '{path.name}' missing valid leading JSON chunk.",
                error_code="INVALID_GLB_STRUCTURE",
            )
        json_bytes = rf.read(chunk_len)
        try:
            parsed_json = json.loads(json_bytes.decode("utf-8").rstrip("\x00 "))
            if not isinstance(parsed_json, dict):
                raise ValueError("Root glTF JSON must be an object")
        except Exception as exc:
            raise ArtifactValidationError(
                f"GLB file '{path.name}' contains corrupt glTF JSON header: {exc}",
                error_code="INVALID_GLB_STRUCTURE",
            ) from exc


class YatzarDatabase:
    _instance: Optional["YatzarDatabase"] = None
    _singleton_lock = threading.Lock()

    def __init__(self, db_path: Optional[Path] = None, synchronous_mode: Optional[str] = None):
        self.db_path = Path(db_path) if db_path else get_db_path()
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.synchronous_mode = resolve_db_synchronous_mode(synchronous_mode)
        self._io_lock = threading.RLock()
        self._init_schema()

    def get_durability_policy(self) -> Dict[str, Any]:
        """CR1-V014: Explicit durability policy telemetry."""
        return {
            "journal_mode": "WAL",
            "synchronous": self.synchronous_mode,
            "process_crash_durable": True,
            "os_power_loss_durable": self.synchronous_mode == "FULL",
        }

    @classmethod
    def get_instance(cls, db_path: Optional[Path] = None) -> "YatzarDatabase":
        with cls._singleton_lock:
            target = Path(db_path) if db_path else get_db_path()
            if cls._instance is None or cls._instance.db_path != target:
                cls._instance = cls(db_path=target)
            return cls._instance

    @classmethod
    def reset_instance_for_tests(cls, db_path: Optional[Path] = None) -> "YatzarDatabase":
        with cls._singleton_lock:
            cls._instance = cls(db_path=db_path or get_db_path())
            return cls._instance

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        last_err: Optional[Exception] = None
        conn: Optional[sqlite3.Connection] = None
        for attempt in range(3):
            try:
                conn = sqlite3.connect(str(self.db_path), timeout=15.0, check_same_thread=False)
                conn.row_factory = sqlite3.Row
                conn.execute("PRAGMA busy_timeout=5000;")
                conn.execute("PRAGMA journal_mode=WAL;")
                conn.execute("PRAGMA foreign_keys=ON;")
                conn.execute(f"PRAGMA synchronous={self.synchronous_mode};")
                break
            except sqlite3.OperationalError as exc:
                last_err = exc
                if conn is not None:
                    try:
                        conn.close()
                    except Exception:
                        pass
                    conn = None
                if "locked" in str(exc).lower() and attempt < 2:
                    time.sleep(0.05 * (attempt + 1))
                    continue
                raise PersistenceError(f"SQLite connection failed: {exc}") from exc
            except sqlite3.Error as exc:
                if conn is not None:
                    try:
                        conn.close()
                    except Exception:
                        pass
                raise PersistenceError(f"SQLite error: {exc}") from exc

        if conn is None:
            raise PersistenceError(f"SQLite connection unavailable: {last_err}")

        try:
            with conn:
                yield conn
        except sqlite3.Error as exc:
            raise PersistenceError(f"SQLite transaction failed: {exc}") from exc
        finally:
            conn.close()

    def _run_write_tx(
        self,
        op_name: str,
        fn: Callable[[sqlite3.Connection], _T],
        *,
        idempotent: bool = True,
        max_retries: int = 3,
    ) -> _T:
        """
        CR1-V013: Executes a SQLite write transaction under `_io_lock` with bounded
        retry ONLY on transient SQLite lock/busy contention for idempotent operations.
        Permanent errors (constraint violations, ArtifactValidationError, corrupt DB) fail fast
        and preserve full rollback semantics.
        """
        attempts = (max_retries + 1) if idempotent else 1
        with self._io_lock:
            for attempt in range(attempts):
                try:
                    with self._connect() as conn:
                        return fn(conn)
                except ArtifactValidationError:
                    raise
                except ValueError:
                    raise
                except Exception as exc:
                    if idempotent and _is_transient_sqlite_lock_error(exc) and attempt < (attempts - 1):
                        time.sleep(0.04 * (attempt + 1))
                        continue
                    if isinstance(exc, PersistenceError):
                        raise
                    raise PersistenceError(f"SQLite write transaction '{op_name}' failed: {exc}") from exc

    def _init_schema(self) -> None:
        with self._io_lock:
            with self._connect() as conn:
                conn.executescript(
                    """
                    CREATE TABLE IF NOT EXISTS products (
                        id TEXT PRIMARY KEY,
                        slug TEXT UNIQUE,
                        name TEXT NOT NULL DEFAULT '',
                        status TEXT NOT NULL DEFAULT 'IN_PROGRESS',
                        category TEXT NOT NULL DEFAULT 'General',
                        model_number TEXT NOT NULL DEFAULT '',
                        article_number TEXT NOT NULL DEFAULT '',
                        brand TEXT NOT NULL DEFAULT '',
                        prompt TEXT NOT NULL DEFAULT '',
                        data_json TEXT NOT NULL,
                        deleting INTEGER NOT NULL DEFAULT 0,
                        delete_state TEXT NOT NULL DEFAULT '',
                        created_at REAL NOT NULL,
                        updated_at REAL NOT NULL
                    );

                    CREATE TABLE IF NOT EXISTS deleted_products (
                        product_id TEXT PRIMARY KEY,
                        deleted_at REAL NOT NULL,
                        reason TEXT
                    );

                    CREATE TABLE IF NOT EXISTS uploads (
                        upload_id TEXT PRIMARY KEY,
                        product_id TEXT NOT NULL DEFAULT '',
                        filename TEXT NOT NULL,
                        filepath TEXT NOT NULL,
                        sha256 TEXT,
                        file_size_bytes INTEGER NOT NULL DEFAULT 0,
                        status TEXT NOT NULL DEFAULT 'ACTIVE',
                        reason TEXT,
                        created_at REAL NOT NULL
                    );

                    CREATE INDEX IF NOT EXISTS idx_uploads_product
                        ON uploads(product_id, created_at DESC);

                    CREATE TABLE IF NOT EXISTS jobs (
                        job_id TEXT PRIMARY KEY,
                        job_kind TEXT NOT NULL,
                        product_id TEXT NOT NULL,
                        product_name TEXT NOT NULL DEFAULT '',
                        engine TEXT NOT NULL DEFAULT '',
                        workflow_mode TEXT NOT NULL DEFAULT '',
                        status TEXT NOT NULL,
                        current_phase TEXT NOT NULL DEFAULT 'Submitted',
                        progress REAL NOT NULL DEFAULT 0.0,
                        request_fingerprint TEXT,
                        root_job_id TEXT,
                        parent_job_id TEXT,
                        attempt_number INTEGER NOT NULL DEFAULT 1,
                        worker_pid INTEGER,
                        retry_reason TEXT,
                        error TEXT,
                        error_code TEXT,
                        recoverable INTEGER,
                        payload_json TEXT,
                        metadata_json TEXT,
                        result_json TEXT,
                        telemetry_json TEXT,
                        created_at REAL NOT NULL,
                        started_at REAL,
                        completed_at REAL,
                        updated_at REAL NOT NULL,
                        cancellation_requested INTEGER NOT NULL DEFAULT 0
                    );

                    CREATE INDEX IF NOT EXISTS idx_jobs_product_kind
                        ON jobs(product_id, job_kind, created_at DESC);
                    CREATE INDEX IF NOT EXISTS idx_jobs_fingerprint
                        ON jobs(product_id, job_kind, request_fingerprint, status);
                    CREATE INDEX IF NOT EXISTS idx_jobs_status
                        ON jobs(status);

                    CREATE TABLE IF NOT EXISTS job_attempts (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        job_id TEXT NOT NULL,
                        root_job_id TEXT NOT NULL,
                        parent_job_id TEXT,
                        attempt_number INTEGER NOT NULL,
                        request_fingerprint TEXT,
                        status TEXT NOT NULL,
                        error_code TEXT,
                        error TEXT,
                        created_at REAL NOT NULL,
                        completed_at REAL
                    );

                    CREATE TABLE IF NOT EXISTS artifacts (
                        artifact_id TEXT PRIMARY KEY,
                        job_id TEXT NOT NULL,
                        product_id TEXT NOT NULL,
                        artifact_type TEXT NOT NULL,
                        engine TEXT NOT NULL DEFAULT '',
                        config_json TEXT,
                        input_lineage_json TEXT,
                        filepath TEXT NOT NULL,
                        filename TEXT NOT NULL,
                        canonical_url TEXT NOT NULL,
                        sha256 TEXT,
                        file_size_bytes INTEGER NOT NULL DEFAULT 0,
                        created_at REAL NOT NULL
                    );

                    CREATE INDEX IF NOT EXISTS idx_artifacts_job
                        ON artifacts(job_id);
                    CREATE INDEX IF NOT EXISTS idx_artifacts_product
                        ON artifacts(product_id, created_at DESC);
                    CREATE INDEX IF NOT EXISTS idx_artifacts_filename
                        ON artifacts(filename);
                    CREATE TABLE IF NOT EXISTS runtime_state (
                        key TEXT PRIMARY KEY,
                        value_json TEXT NOT NULL,
                        updated_at REAL NOT NULL
                    );
                    """
                )
                # Safe additive schema migration for pre-CR1 Batch 2 DBs
                existing_cols = {
                    row["name"]
                    for row in conn.execute("PRAGMA table_info(products)").fetchall()
                }
                if "deleting" not in existing_cols:
                    conn.execute("ALTER TABLE products ADD COLUMN deleting INTEGER NOT NULL DEFAULT 0")
                if "delete_state" not in existing_cols:
                    conn.execute("ALTER TABLE products ADD COLUMN delete_state TEXT NOT NULL DEFAULT ''")

    def ping(self) -> bool:
        with self._io_lock:
            with self._connect() as conn:
                conn.execute("SELECT 1").fetchone()
        return True

    # ------------------------------------------------------------------
    # PRODUCTS CRUD (CR1-001, CR1-002)
    # ------------------------------------------------------------------
    def list_products(
        self,
        include_deleting: bool = False,
        limit: Optional[int] = None,
        offset: int = 0,
    ) -> List[Dict[str, Any]]:
        with self._io_lock:
            with self._connect() as conn:
                where = "" if include_deleting else "WHERE deleting = 0 "
                if limit is not None:
                    safe_limit = max(1, min(int(limit), 500))
                    safe_offset = max(0, int(offset))
                    rows = conn.execute(
                        f"SELECT data_json FROM products {where}ORDER BY created_at DESC, rowid DESC LIMIT ? OFFSET ?",
                        (safe_limit, safe_offset),
                    ).fetchall()
                else:
                    rows = conn.execute(
                        f"SELECT data_json FROM products {where}ORDER BY created_at DESC, rowid DESC"
                    ).fetchall()
                return [json.loads(r["data_json"]) for r in rows]

    def list_deleted_product_ids(self) -> List[str]:
        with self._io_lock:
            with self._connect() as conn:
                rows = conn.execute("SELECT product_id FROM deleted_products ORDER BY deleted_at DESC").fetchall()
                return [str(r["product_id"]) for r in rows if r["product_id"]]

    def is_product_deleted(self, product_id: str) -> bool:
        key = str(product_id or "").strip()
        if not key:
            return False
        with self._io_lock:
            with self._connect() as conn:
                row = conn.execute("SELECT 1 FROM deleted_products WHERE product_id = ? LIMIT 1", (key,)).fetchone()
                return row is not None

    def is_product_deleting(self, product_id: str) -> bool:
        key = str(product_id or "").strip()
        if not key:
            return False
        with self._io_lock:
            with self._connect() as conn:
                row = conn.execute(
                    "SELECT deleting FROM products WHERE id = ? OR (slug IS NOT NULL AND slug != '' AND slug = ?) LIMIT 1",
                    (key, key),
                ).fetchone()
                return bool(row and int(row["deleting"] or 0) == 1)

    def get_product_row(self, product_id_or_slug: str) -> Optional[Dict[str, Any]]:
        key = str(product_id_or_slug or "").strip()
        if not key:
            return None
        with self._io_lock:
            with self._connect() as conn:
                row = conn.execute(
                    "SELECT * FROM products WHERE id = ? OR (slug IS NOT NULL AND slug != '' AND slug = ?) LIMIT 1",
                    (key, key),
                ).fetchone()
                if not row:
                    return None
                d = dict(row)
                d["data"] = json.loads(d.pop("data_json")) if d.get("data_json") else {}
                d["deleting"] = bool(d.get("deleting"))
                return d

    def get_product(self, product_id_or_slug: str, include_deleting: bool = False) -> Optional[Dict[str, Any]]:
        key = str(product_id_or_slug or "").strip()
        if not key:
            return None
        with self._io_lock:
            with self._connect() as conn:
                deleting_clause = "" if include_deleting else " AND deleting = 0"
                row = conn.execute(
                    f"SELECT data_json FROM products WHERE (id = ? OR (slug IS NOT NULL AND slug != '' AND slug = ?)){deleting_clause} LIMIT 1",
                    (key, key),
                ).fetchone()
                return json.loads(row["data_json"]) if row else None

    def create_product(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        now = time.time()
        with self._io_lock:
            requested_id = str(payload.get("id") or "").strip()
            if requested_id and self.is_product_deleted(requested_id):
                err = ValueError(f"Product ID '{requested_id}' was previously deleted and cannot be resurrected.")
                setattr(err, "error_code", "PRODUCT_DELETED")
                raise err
            pid = requested_id if requested_id else generate_unique_product_id()
            # Guard against accidental collision
            if self.get_product(pid) is not None:
                if requested_id:
                    raise ValueError(f"Product ID '{requested_id}' already exists.")
                while self.get_product(pid) is not None or self.is_product_deleted(pid):
                    pid = generate_unique_product_id()

            raw_slug = str(payload.get("slug") or "").strip()
            slug_db = raw_slug or None

            record = {
                "id": pid,
                "name": payload.get("name", ""),
                "slug": raw_slug,
                "status": payload.get("status", "IN_PROGRESS"),
                "category": payload.get("category", "General"),
                "modelNumber": payload.get("modelNumber", ""),
                "articleNumber": payload.get("articleNumber", ""),
                "brand": payload.get("brand", ""),
                "prompt": payload.get("prompt", ""),
                "width": payload.get("width", ""),
                "height": payload.get("height", ""),
                "depth": payload.get("depth", ""),
                "currentStage": payload.get("currentStage", "Input"),
                "executionTime": payload.get("executionTime", "0s"),
                "imagesCount": int(payload.get("imagesCount", 0) or 0),
                "confidenceScore": float(payload.get("confidenceScore", 0.0) or 0.0),
                "scrapedImages": list(payload.get("scrapedImages") or []),
                "relatedUrls": list(payload.get("relatedUrls") or []),
                "created_at": now,
                "updated_at": now,
            }

            with self._connect() as conn:
                conn.execute(
                    """
                    INSERT INTO products (
                        id, slug, name, status, category, model_number, article_number,
                        brand, prompt, data_json, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        pid,
                        slug_db,
                        record["name"],
                        record["status"],
                        record["category"],
                        record["modelNumber"],
                        record["articleNumber"],
                        record["brand"],
                        record["prompt"],
                        json.dumps(record),
                        now,
                        now,
                    ),
                )
            return record

    @staticmethod
    def _sanitize_product_payload(value: Any, _depth: int = 0) -> Any:
        if _depth > 8:
            return value
        if isinstance(value, str):
            # Avoid storing giant inline base64 data-URLs (>384 KB) inside SQLite data_json
            if len(value) > 393216 and value.startswith("data:image/"):
                return None
            return value
        if isinstance(value, list):
            return [YatzarDatabase._sanitize_product_payload(item, _depth + 1) for item in value]
        if isinstance(value, dict):
            cleaned: Dict[str, Any] = {}
            for k, v in value.items():
                if k == "_allow_tombstone_override":
                    continue
                cleaned[k] = YatzarDatabase._sanitize_product_payload(v, _depth + 1)
            return cleaned
        return value

    def upsert_product(self, record: Dict[str, Any]) -> Dict[str, Any]:
        now = time.time()
        pid = str(record.get("id") or "").strip() or generate_unique_product_id()
        with self._io_lock:
            if self.is_product_deleted(pid) and not record.get("_allow_tombstone_override"):
                err = ValueError(f"Product ID '{pid}' was deleted and cannot be overwritten by stale state.")
                setattr(err, "error_code", "PRODUCT_DELETED")
                raise err
            with self._connect() as conn:
                row = conn.execute(
                    "SELECT id, slug, data_json, deleting FROM products WHERE id = ? LIMIT 1",
                    (pid,),
                ).fetchone()
                if row and bool(row["deleting"]):
                    err = ValueError(f"Product ID '{pid}' is currently being deleted.")
                    setattr(err, "error_code", "PRODUCT_DELETING")
                    raise err
                existing = json.loads(row["data_json"]) if (row and row["data_json"]) else None
                created_at = (existing or {}).get("created_at", record.get("created_at", now))
                sanitized_in = self._sanitize_product_payload(record)
                merged = {**(existing or {}), **sanitized_in, "id": pid, "created_at": created_at, "updated_at": now}
                merged.setdefault("status", "IN_PROGRESS")
                raw_slug = str(merged.get("slug") or "").strip()
                slug_db: Optional[str] = raw_slug or None
                if slug_db:
                    conflict = conn.execute(
                        "SELECT id FROM products WHERE slug = ? AND id != ? LIMIT 1",
                        (slug_db, pid),
                    ).fetchone()
                    if conflict:
                        slug_db = None
                conn.execute(
                    """
                    INSERT INTO products (
                        id, slug, name, status, category, model_number, article_number,
                        brand, prompt, data_json, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(id) DO UPDATE SET
                        slug=excluded.slug,
                        name=excluded.name,
                        status=excluded.status,
                        category=excluded.category,
                        model_number=excluded.model_number,
                        article_number=excluded.article_number,
                        brand=excluded.brand,
                        prompt=excluded.prompt,
                        data_json=excluded.data_json,
                        updated_at=excluded.updated_at
                    """,
                    (
                        pid,
                        slug_db,
                        str(merged.get("name") or ""),
                        str(merged.get("status") or "IN_PROGRESS"),
                        str(merged.get("category") or "General"),
                        str(merged.get("modelNumber") or ""),
                        str(merged.get("articleNumber") or ""),
                        str(merged.get("brand") or ""),
                        str(merged.get("prompt") or ""),
                        json.dumps(merged),
                        created_at,
                        now,
                    ),
                )
            return merged

    def mark_product_deleting(self, product_id_or_slug: str) -> Optional[Dict[str, Any]]:
        key = str(product_id_or_slug or "").strip()
        if not key:
            return None
        with self._io_lock:
            row = self.get_product_row(key)
            if not row:
                return None
            pid = row["id"]
            with self._connect() as conn:
                conn.execute(
                    "UPDATE products SET deleting = 1, delete_state = 'DELETING', updated_at = ? WHERE id = ?",
                    (time.time(), pid),
                )
            return row["data"]

    def mark_product_delete_failed(self, product_id: str, failed_items: List[str]) -> None:
        with self._io_lock:
            with self._connect() as conn:
                conn.execute(
                    "UPDATE products SET deleting = 1, delete_state = ?, updated_at = ? WHERE id = ?",
                    (f"DELETE_FAILED:{','.join(failed_items[:5])}", time.time(), product_id),
                )

    def finalize_product_deletion(self, product_id: str, reason: str = "Deleted via API") -> None:
        now = time.time()
        with self._io_lock:
            with self._connect() as conn:
                conn.execute("DELETE FROM products WHERE id = ? OR (slug IS NOT NULL AND slug = ?)", (product_id, product_id))
                conn.execute("DELETE FROM artifacts WHERE product_id = ?", (product_id,))
                conn.execute("DELETE FROM uploads WHERE product_id = ?", (product_id,))
                conn.execute(
                    """
                    INSERT INTO deleted_products (product_id, deleted_at, reason)
                    VALUES (?, ?, ?)
                    ON CONFLICT(product_id) DO UPDATE SET deleted_at=excluded.deleted_at, reason=excluded.reason
                    """,
                    (product_id, now, reason),
                )

    def delete_product(self, product_id_or_slug: str) -> Optional[Dict[str, Any]]:
        key = str(product_id_or_slug or "").strip()
        if not key:
            return None
        with self._io_lock:
            prod = self.get_product(key)
            pid = prod["id"] if prod else key
            if prod:
                self.finalize_product_deletion(pid, reason="Deleted via database.delete_product")
            return prod

    def record_upload(
        self,
        *,
        upload_id: str,
        product_id: str,
        filename: str,
        filepath: str,
        sha256: Optional[str] = None,
        file_size_bytes: int = 0,
        status: str = "ACTIVE",
        reason: Optional[str] = None,
    ) -> None:
        with self._io_lock:
            with self._connect() as conn:
                conn.execute(
                    """
                    INSERT INTO uploads (
                        upload_id, product_id, filename, filepath, sha256,
                        file_size_bytes, status, reason, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(upload_id) DO UPDATE SET
                        status=excluded.status,
                        reason=excluded.reason
                    """,
                    (
                        upload_id,
                        product_id or "",
                        filename,
                        filepath,
                        sha256,
                        int(file_size_bytes or 0),
                        status,
                        reason,
                        time.time(),
                    ),
                )

    def list_uploads_for_product(self, product_id: str) -> List[Dict[str, Any]]:
        with self._io_lock:
            with self._connect() as conn:
                rows = conn.execute(
                    "SELECT * FROM uploads WHERE product_id = ? ORDER BY created_at DESC",
                    (product_id,),
                ).fetchall()
                return [dict(r) for r in rows]

    def is_upload_shared_with_other_product(
        self,
        filepath_or_filename: str,
        exclude_product_id: str,
    ) -> bool:
        """CR1-084: Verify whether an upload file is also referenced by another product."""
        raw_val = str(filepath_or_filename or "").strip()
        if not raw_val:
            return False
        target_name = Path(raw_val).name
        resolved = str(Path(raw_val))
        with self._io_lock:
            with self._connect() as conn:
                row = conn.execute(
                    """
                    SELECT 1 FROM uploads
                    WHERE (filename = ? OR filepath = ?)
                      AND product_id != ?
                      AND product_id != ''
                      AND status NOT IN ('DELETED', 'ORPHANED')
                    LIMIT 1
                    """,
                    (target_name, resolved, exclude_product_id),
                ).fetchone()
                if row is not None:
                    return True
                # Fallback check against active non-deleting product records storing image URLs
                rows = conn.execute(
                    "SELECT id, data_json FROM products WHERE id != ? AND deleting = 0",
                    (exclude_product_id,),
                ).fetchall()
                for pr in rows:
                    if target_name and target_name in str(pr["data_json"] or ""):
                        return True
                return False

    def is_artifact_shared_with_other_product(
        self,
        filepath_or_filename: str,
        exclude_product_id: str,
    ) -> bool:
        target_name = Path(str(filepath_or_filename)).name
        resolved = str(Path(str(filepath_or_filename)))
        with self._io_lock:
            with self._connect() as conn:
                row = conn.execute(
                    """
                    SELECT 1 FROM artifacts
                    WHERE (filename = ? OR filepath = ?) AND product_id != ?
                    LIMIT 1
                    """,
                    (target_name, resolved, exclude_product_id),
                ).fetchone()
                return row is not None

    def set_runtime_state(self, key: str, data: Dict[str, Any]) -> None:
        now = time.time()
        payload = json.dumps(data)

        def _tx(conn: sqlite3.Connection) -> None:
            conn.execute(
                """
                INSERT INTO runtime_state (key, value_json, updated_at)
                VALUES (?, ?, ?)
                ON CONFLICT(key) DO UPDATE SET value_json=excluded.value_json, updated_at=excluded.updated_at
                """,
                (str(key), payload, now),
            )

        self._run_write_tx("set_runtime_state", _tx, idempotent=True)

    def get_runtime_state(self, key: str) -> Optional[Dict[str, Any]]:
        with self._io_lock:
            with self._connect() as conn:
                row = conn.execute("SELECT value_json FROM runtime_state WHERE key = ? LIMIT 1", (str(key),)).fetchone()
                return json.loads(row["value_json"]) if row else None

    def delete_runtime_state(self, key: str) -> None:
        def _tx(conn: sqlite3.Connection) -> None:
            conn.execute("DELETE FROM runtime_state WHERE key = ?", (str(key),))

        self._run_write_tx("delete_runtime_state", _tx, idempotent=True)

    # ------------------------------------------------------------------
    # UNIFIED JOBS & RETRY LINEAGE (CR1-011, CR1-014, CR1-017, CR1-V013)
    # ------------------------------------------------------------------
    @staticmethod
    def _save_job_in_tx(conn: sqlite3.Connection, job_row: Dict[str, Any], now: float) -> None:
        conn.execute(
            """
            INSERT INTO jobs (
                job_id, job_kind, product_id, product_name, engine, workflow_mode,
                status, current_phase, progress, request_fingerprint, root_job_id,
                parent_job_id, attempt_number, worker_pid, retry_reason, error,
                error_code, recoverable, payload_json, metadata_json, result_json,
                telemetry_json, created_at, started_at, completed_at, updated_at,
                cancellation_requested
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(job_id) DO UPDATE SET
                status=excluded.status,
                current_phase=excluded.current_phase,
                progress=excluded.progress,
                worker_pid=excluded.worker_pid,
                error=excluded.error,
                error_code=excluded.error_code,
                recoverable=excluded.recoverable,
                metadata_json=excluded.metadata_json,
                result_json=excluded.result_json,
                telemetry_json=excluded.telemetry_json,
                started_at=excluded.started_at,
                completed_at=excluded.completed_at,
                updated_at=excluded.updated_at,
                cancellation_requested=excluded.cancellation_requested
            """,
            (
                job_row["job_id"],
                job_row["job_kind"],
                job_row["product_id"],
                job_row.get("product_name", ""),
                job_row.get("engine", ""),
                job_row.get("workflow_mode", ""),
                job_row["status"],
                job_row.get("current_phase", "Submitted"),
                float(job_row.get("progress", 0.0) or 0.0),
                job_row.get("request_fingerprint"),
                job_row.get("root_job_id") or job_row["job_id"],
                job_row.get("parent_job_id"),
                int(job_row.get("attempt_number", 1) or 1),
                job_row.get("worker_pid"),
                job_row.get("retry_reason"),
                job_row.get("error"),
                job_row.get("error_code"),
                None if job_row.get("recoverable") is None else (1 if job_row["recoverable"] else 0),
                json.dumps(job_row.get("payload")) if job_row.get("payload") is not None else None,
                json.dumps(job_row.get("metadata")) if job_row.get("metadata") is not None else None,
                json.dumps(job_row.get("result")) if job_row.get("result") is not None else None,
                json.dumps(job_row.get("telemetry")) if job_row.get("telemetry") is not None else None,
                float(job_row.get("created_at") or now),
                job_row.get("started_at"),
                job_row.get("completed_at"),
                now,
                1 if job_row.get("cancellation_requested") else 0,
            ),
        )

    def save_job(self, job_row: Dict[str, Any]) -> None:
        now = time.time()
        self._run_write_tx("save_job", lambda conn: self._save_job_in_tx(conn, job_row, now), idempotent=True)

    def record_attempt(self, attempt_row: Dict[str, Any]) -> None:
        now = time.time()

        def _tx(conn: sqlite3.Connection) -> None:
            existing = conn.execute(
                "SELECT id FROM job_attempts WHERE job_id = ? LIMIT 1",
                (attempt_row["job_id"],),
            ).fetchone()
            if existing:
                return
            conn.execute(
                """
                INSERT INTO job_attempts (
                    job_id, root_job_id, parent_job_id, attempt_number,
                    request_fingerprint, status, error_code, error, created_at, completed_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    attempt_row["job_id"],
                    attempt_row["root_job_id"],
                    attempt_row.get("parent_job_id"),
                    int(attempt_row.get("attempt_number", 1) or 1),
                    attempt_row.get("request_fingerprint"),
                    attempt_row["status"],
                    attempt_row.get("error_code"),
                    attempt_row.get("error"),
                    float(attempt_row.get("created_at") or now),
                    attempt_row.get("completed_at"),
                ),
            )

        self._run_write_tx("record_attempt", _tx, idempotent=True)

    def update_latest_attempt(self, job_id: str, status: str, error_code: Optional[str] = None, error: Optional[str] = None) -> None:
        now = time.time()
        terminal = status in ("COMPLETED", "FAILED", "CANCELLED", "INTERRUPTED")

        def _tx(conn: sqlite3.Connection) -> None:
            conn.execute(
                """
                UPDATE job_attempts
                SET status = ?, error_code = ?, error = ?, completed_at = COALESCE(?, completed_at)
                WHERE job_id = ?
                """,
                (status, error_code, error, now if terminal else None, job_id),
            )

        self._run_write_tx("update_latest_attempt", _tx, idempotent=True)

    def get_attempt_history(self, root_job_id: str) -> List[Dict[str, Any]]:
        with self._io_lock:
            with self._connect() as conn:
                rows = conn.execute(
                    """
                    SELECT job_id, root_job_id, parent_job_id, attempt_number,
                           request_fingerprint, status, error_code, error, created_at, completed_at
                    FROM job_attempts
                    WHERE root_job_id = ?
                    ORDER BY attempt_number ASC, id ASC
                    """,
                    (root_job_id,),
                ).fetchall()
                return [dict(r) for r in rows]

    def load_jobs(
        self,
        job_kind: Optional[str] = None,
        limit: Optional[int] = None,
        offset: int = 0,
    ) -> List[Dict[str, Any]]:
        with self._io_lock:
            with self._connect() as conn:
                params: List[Any] = []
                where = ""
                if job_kind:
                    where = "WHERE job_kind = ? "
                    params.append(job_kind)
                if limit is not None:
                    safe_limit = max(1, min(int(limit), 500))
                    safe_offset = max(0, int(offset))
                    sql = f"SELECT * FROM jobs {where}ORDER BY created_at DESC, rowid DESC LIMIT ? OFFSET ?"
                    params.extend([safe_limit, safe_offset])
                    rows = conn.execute(sql, tuple(params)).fetchall()
                    rows = list(reversed(rows))
                else:
                    sql = f"SELECT * FROM jobs {where}ORDER BY created_at ASC, rowid ASC"
                    rows = conn.execute(sql, tuple(params)).fetchall()
                out = []
                for r in rows:
                    d = dict(r)
                    d["payload"] = json.loads(d.pop("payload_json")) if d.get("payload_json") else None
                    d["metadata"] = json.loads(d.pop("metadata_json")) if d.get("metadata_json") else None
                    d["result"] = json.loads(d.pop("result_json")) if d.get("result_json") else None
                    d["telemetry"] = json.loads(d.pop("telemetry_json")) if d.get("telemetry_json") else None
                    d["cancellation_requested"] = bool(d.get("cancellation_requested"))
                    if d.get("recoverable") is not None:
                        d["recoverable"] = bool(d["recoverable"])
                    out.append(d)
                return out

    def delete_jobs_for_product(self, product_id: str, job_kind: Optional[str] = None) -> None:
        with self._io_lock:
            with self._connect() as conn:
                if job_kind:
                    conn.execute("DELETE FROM jobs WHERE product_id = ? AND job_kind = ?", (product_id, job_kind))
                else:
                    conn.execute("DELETE FROM jobs WHERE product_id = ?", (product_id,))

    # ------------------------------------------------------------------
    # ARTIFACT VALIDATION, LINEAGE & ATOMIC COMPLETION (CR1-003, V010, V011)
    # ------------------------------------------------------------------
    def _validate_and_hash_artifact(
        self,
        *,
        job_id: str,
        product_id: str,
        artifact_type: str,
        filepath: str,
        validate_glb: bool = True,
    ) -> Tuple[Path, str, int]:
        if not str(job_id or "").strip() or not str(product_id or "").strip():
            raise ArtifactValidationError("Artifact registration requires non-empty job_id and product_id.", error_code="INVALID_ARTIFACT_OWNERSHIP")
        if not str(filepath or "").strip():
            raise ArtifactValidationError("Artifact filepath is missing.", error_code="ARTIFACT_MISSING")

        p = Path(filepath)
        try:
            resolved = p.resolve()
        except Exception as exc:
            raise ArtifactValidationError(f"Unresolvable artifact path '{filepath}': {exc}", error_code="INVALID_ARTIFACT_PATH") from exc

        roots = _authorized_artifact_roots()
        if not any(resolved.is_relative_to(r) for r in roots):
            raise ArtifactValidationError(
                f"Artifact path '{resolved}' resides outside authorized output directories.",
                error_code="INVALID_ARTIFACT_PATH",
            )

        if not resolved.exists() or not resolved.is_file():
            raise ArtifactValidationError(f"Artifact file does not exist: {resolved}", error_code="ARTIFACT_MISSING")

        fsize = resolved.stat().st_size
        if fsize <= 0:
            raise ArtifactValidationError(f"Artifact file is empty (0 bytes): {resolved.name}", error_code="ARTIFACT_EMPTY")

        if artifact_type == "glb_model" and validate_glb:
            _validate_glb_file_structure(resolved)

        h = hashlib.sha256()
        with open(resolved, "rb") as rf:
            for chunk in iter(lambda: rf.read(65536), b""):
                h.update(chunk)
        sha256_hex = h.hexdigest()
        if len(sha256_hex) != 64:
            raise ArtifactValidationError("Failed to compute valid SHA-256 artifact digest.", error_code="ARTIFACT_CHECKSUM_ERROR")
        return resolved, sha256_hex, fsize

    def _insert_artifact_in_tx(
        self,
        conn: sqlite3.Connection,
        *,
        job_id: str,
        product_id: str,
        artifact_type: str,
        resolved_path: Path,
        canonical_url: str,
        sha256_hex: str,
        fsize: int,
        engine: str,
        config: Dict[str, Any],
        input_lineage: Dict[str, Any],
        now: float,
        exclusive_ownership: bool = False,
    ) -> Dict[str, Any]:
        # Guard against registering an artifact belonging to another product/job when exclusive, and keep retries idempotent
        existing_for_job = conn.execute(
            "SELECT * FROM artifacts WHERE job_id = ? AND artifact_type = ? LIMIT 1",
            (job_id, artifact_type),
        ).fetchone()
        if existing_for_job is not None:
            if existing_for_job["product_id"] != product_id or (
                existing_for_job["filepath"] not in (str(resolved_path), str(resolved_path.name))
                and Path(existing_for_job["filepath"]).resolve() != resolved_path
            ):
                raise ArtifactValidationError(
                    f"Job '{job_id}' already registered a different artifact or product owner.",
                    error_code="ARTIFACT_OWNERSHIP_CONFLICT",
                )
            return self._hydrate_artifact(existing_for_job)  # Idempotent retry return

        if exclusive_ownership:
            other_owner = conn.execute(
                "SELECT job_id, product_id FROM artifacts WHERE (filepath = ? OR filename = ?) AND (job_id != ? OR product_id != ?) LIMIT 1",
                (str(resolved_path), resolved_path.name, job_id, product_id),
            ).fetchone()
            if other_owner is not None:
                raise ArtifactValidationError(
                    f"Artifact '{resolved_path.name}' is already owned by job '{other_owner['job_id']}' / product '{other_owner['product_id']}'.",
                    error_code="ARTIFACT_OWNERSHIP_CONFLICT",
                )

        art_id = f"art-{uuid.uuid4().hex[:12]}"
        rec = {
            "artifact_id": art_id,
            "job_id": job_id,
            "product_id": product_id,
            "artifact_type": artifact_type,
            "engine": engine,
            "config": config,
            "input_lineage": input_lineage,
            "filepath": str(resolved_path),
            "filename": resolved_path.name,
            "canonical_url": canonical_url,
            "sha256": sha256_hex,
            "file_size_bytes": fsize,
            "created_at": now,
        }
        conn.execute(
            """
            INSERT INTO artifacts (
                artifact_id, job_id, product_id, artifact_type, engine,
                config_json, input_lineage_json, filepath, filename,
                canonical_url, sha256, file_size_bytes, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                art_id,
                job_id,
                product_id,
                artifact_type,
                engine,
                json.dumps(config),
                json.dumps(input_lineage),
                rec["filepath"],
                rec["filename"],
                canonical_url,
                sha256_hex,
                fsize,
                now,
            ),
        )
        return rec

    def register_artifact(
        self,
        *,
        job_id: str,
        product_id: str,
        artifact_type: str,
        filepath: str,
        canonical_url: str,
        engine: str = "",
        config: Optional[Dict[str, Any]] = None,
        input_lineage: Optional[Dict[str, Any]] = None,
        validate_glb: bool = True,
        exclusive_ownership: bool = False,
    ) -> Dict[str, Any]:
        resolved_path, sha256_hex, fsize = self._validate_and_hash_artifact(
            job_id=job_id,
            product_id=product_id,
            artifact_type=artifact_type,
            filepath=filepath,
            validate_glb=validate_glb,
        )
        now = time.time()

        def _tx(conn: sqlite3.Connection) -> Dict[str, Any]:
            return self._insert_artifact_in_tx(
                conn,
                job_id=job_id,
                product_id=product_id,
                artifact_type=artifact_type,
                resolved_path=resolved_path,
                canonical_url=canonical_url,
                sha256_hex=sha256_hex,
                fsize=fsize,
                engine=engine,
                config=config or {},
                input_lineage=input_lineage or {},
                now=now,
                exclusive_ownership=exclusive_ownership,
            )

        return self._run_write_tx("register_artifact", _tx, idempotent=True)

    def complete_reconstruction_job_atomic(
        self,
        *,
        job_row: Dict[str, Any],
        artifact_spec: Dict[str, Any],
        raw_artifact_spec: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        """
        CR1-V010 / CR1-V011 / CR1-V012 & CR2-021:
        Atomically validates the generated artifact (and optional pre-cleanup raw GLB backup),
        registers ownership rows in `artifacts`, persists the `COMPLETED` job record in `jobs`,
        and updates `job_attempts` in a SINGLE SQLite transaction so partial failure leaves zero
        orphan artifact rows or false completions.
        """
        resolved_path, sha256_hex, fsize = self._validate_and_hash_artifact(
            job_id=str(job_row["job_id"]),
            product_id=str(job_row["product_id"]),
            artifact_type=str(artifact_spec.get("artifact_type") or "glb_model"),
            filepath=str(artifact_spec.get("filepath") or ""),
            validate_glb=True,
        )
        raw_validated = None
        if raw_artifact_spec and raw_artifact_spec.get("filepath"):
            raw_fp = str(raw_artifact_spec["filepath"])
            if os.path.abspath(raw_fp) != os.path.abspath(resolved_path) and os.path.exists(raw_fp):
                raw_validated = self._validate_and_hash_artifact(
                    job_id=str(job_row["job_id"]),
                    product_id=str(job_row["product_id"]),
                    artifact_type=str(raw_artifact_spec.get("artifact_type") or "glb_model_raw"),
                    filepath=raw_fp,
                    validate_glb=True,
                )
        now = time.time()

        def _tx(conn: sqlite3.Connection) -> Dict[str, Any]:
            # Abort atomically if product became deleting before completion commit
            del_row = conn.execute(
                "SELECT deleting FROM products WHERE id = ? LIMIT 1",
                (job_row["product_id"],),
            ).fetchone()
            if del_row and int(del_row["deleting"] or 0) == 1:
                raise PersistenceError(
                    f"Product '{job_row['product_id']}' is deleting; completion rolled back.",
                    error_code="PRODUCT_DELETING",
                )

            raw_rec = None
            if raw_validated is not None and raw_artifact_spec is not None:
                raw_rpath, raw_sha, raw_fsize = raw_validated
                raw_rec = self._insert_artifact_in_tx(
                    conn,
                    job_id=str(job_row["job_id"]),
                    product_id=str(job_row["product_id"]),
                    artifact_type=str(raw_artifact_spec.get("artifact_type") or "glb_model_raw"),
                    resolved_path=raw_rpath,
                    canonical_url=str(raw_artifact_spec.get("canonical_url") or ""),
                    sha256_hex=raw_sha,
                    fsize=raw_fsize,
                    engine=str(raw_artifact_spec.get("engine") or artifact_spec.get("engine") or ""),
                    config=dict(raw_artifact_spec.get("config") or {}),
                    input_lineage=dict(raw_artifact_spec.get("input_lineage") or {}),
                    now=now - 0.001,
                    exclusive_ownership=True,
                )

            art_rec = self._insert_artifact_in_tx(
                conn,
                job_id=str(job_row["job_id"]),
                product_id=str(job_row["product_id"]),
                artifact_type=str(artifact_spec.get("artifact_type") or "glb_model"),
                resolved_path=resolved_path,
                canonical_url=str(artifact_spec.get("canonical_url") or ""),
                sha256_hex=sha256_hex,
                fsize=fsize,
                engine=str(artifact_spec.get("engine") or ""),
                config=dict(artifact_spec.get("config") or {}),
                input_lineage=dict(artifact_spec.get("input_lineage") or {}),
                now=now,
                exclusive_ownership=True,
            )

            job_copy = dict(job_row)
            res_copy = dict(job_copy.get("result") or {})
            res_copy["artifact_id"] = art_rec["artifact_id"]
            res_copy["artifact_sha256"] = art_rec["sha256"]
            if raw_rec is not None:
                res_copy["raw_artifact_id"] = raw_rec["artifact_id"]
                res_copy["raw_artifact_sha256"] = raw_rec["sha256"]
                res_copy["raw_artifact_path"] = raw_rec["filepath"]
            job_copy["result"] = res_copy
            job_copy["status"] = "COMPLETED"

            self._save_job_in_tx(conn, job_copy, now)
            conn.execute(
                """
                UPDATE job_attempts
                SET status = ?, error_code = NULL, error = NULL, completed_at = COALESCE(?, completed_at)
                WHERE job_id = ?
                """,
                ("COMPLETED", now, job_row["job_id"]),
            )
            return art_rec

        return self._run_write_tx("complete_reconstruction_job_atomic", _tx, idempotent=True)

    def get_artifact_by_filename(self, filename: str) -> Optional[Dict[str, Any]]:
        with self._io_lock:
            with self._connect() as conn:
                row = conn.execute(
                    "SELECT * FROM artifacts WHERE filename = ? ORDER BY created_at DESC LIMIT 1",
                    (filename,),
                ).fetchone()
                return self._hydrate_artifact(row)

    def get_artifact_for_job(self, job_id: str) -> Optional[Dict[str, Any]]:
        with self._io_lock:
            with self._connect() as conn:
                row = conn.execute(
                    "SELECT * FROM artifacts WHERE job_id = ? ORDER BY created_at DESC LIMIT 1",
                    (job_id,),
                ).fetchone()
                return self._hydrate_artifact(row)

    def list_artifacts_for_product(self, product_id: str) -> List[Dict[str, Any]]:
        with self._io_lock:
            with self._connect() as conn:
                rows = conn.execute(
                    "SELECT * FROM artifacts WHERE product_id = ? ORDER BY created_at DESC",
                    (product_id,),
                ).fetchall()
                return [self._hydrate_artifact(r) for r in rows if r]

    def _hydrate_artifact(self, row: Optional[sqlite3.Row]) -> Optional[Dict[str, Any]]:
        if not row:
            return None
        d = dict(row)
        d["config"] = json.loads(d.pop("config_json") or "{}")
        d["input_lineage"] = json.loads(d.pop("input_lineage_json") or "{}")
        return d

    def get_execution_timing_baselines(self) -> Dict[str, Dict[str, Any]]:
        """
        Aggregates measured durations from real COMPLETED historical jobs in SQLite,
        excluding TEST-% rows and sub-threshold mock durations so adaptive ETA never
        gets polluted by fast unit tests.
        """
        min_thresholds = {
            "research": 1.5,
            "zero123plus": 8.0,
            "reconstruction": 15.0,
        }
        buckets: Dict[str, Dict[str, List[float]]] = {}
        with self._io_lock:
            with self._connect() as conn:
                rows = conn.execute(
                    """
                    SELECT job_kind, engine, workflow_mode, product_id, started_at, completed_at, telemetry_json
                    FROM jobs
                    WHERE status = 'COMPLETED'
                      AND started_at IS NOT NULL
                      AND completed_at IS NOT NULL
                      AND completed_at > started_at
                      AND COALESCE(product_id, '') NOT LIKE 'TEST-%'
                    ORDER BY completed_at DESC
                    LIMIT 250
                    """
                ).fetchall()

        for r in rows:
            kind = str(r["job_kind"] or "").strip().lower()
            engine = str(r["engine"] or "").strip()
            wf_mode = str(r["workflow_mode"] or "").strip().lower()
            dur = float(r["completed_at"]) - float(r["started_at"])
            min_req = min_thresholds.get(kind, 1.0)
            if dur < min_req:
                continue

            if kind == "research":
                key = "research"
            elif kind == "zero123plus":
                key = "zero123plus"
            elif kind == "reconstruction":
                eng_l = engine.lower()
                is_mv = ("mv" in eng_l) or ("multi" in eng_l) or (wf_mode == "multiview_explicit")
                key = "pixal3d-mv" if is_mv else "pixal3d"
            else:
                key = kind or "unknown"

            entry = buckets.setdefault(key, {"durations": [], "load_secs": []})
            entry["durations"].append(dur)

            telem_raw = r["telemetry_json"]
            if telem_raw:
                try:
                    telem = json.loads(telem_raw)
                    if isinstance(telem, dict) and telem.get("model_load_sec") is not None:
                        lsec = float(telem["model_load_sec"])
                        if lsec > 0.0:
                            entry["load_secs"].append(lsec)
                except Exception:
                    pass

        summary: Dict[str, Dict[str, Any]] = {}
        for key, data in buckets.items():
            durs = sorted(data["durations"])
            n = len(durs)
            if n == 0:
                continue
            mid = n // 2
            median_sec = durs[mid] if (n % 2 == 1) else (durs[mid - 1] + durs[mid]) / 2.0
            loads = sorted(data["load_secs"])
            median_load = None
            if loads:
                lmid = len(loads) // 2
                median_load = round(
                    loads[lmid] if (len(loads) % 2 == 1) else (loads[lmid - 1] + loads[lmid]) / 2.0,
                    2,
                )
            summary[key] = {
                "sample_count": n,
                "median_exec_sec": round(median_sec, 2),
                "min_exec_sec": round(durs[0], 2),
                "max_exec_sec": round(durs[-1], 2),
                "median_model_load_sec": median_load,
                "reliable": n >= 1,
            }
        return summary
