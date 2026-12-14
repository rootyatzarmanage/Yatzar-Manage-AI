"""
Yatzar Bounded Image Ingestion, Base64 Validation & Decompression Guards
=========================================================================
(CR1-030, CR1-031, CR1-032, CR1-033, CR1-034, CR1-037)
- Replaces second-resolution timestamps with collision-free UUID/content-addressed filenames.
- Validates strict base64 / data URL MIME and byte size BEFORE full decode.
- Enforces PIL decompression-bomb pixel ceiling & allowed raster formats BEFORE `.load()`.
- Writes atomically via staged `.tmp` files and cleans up orphans on failure.
"""

from __future__ import annotations

import base64
import binascii
from contextlib import contextmanager
import hashlib
import io
import os
import re
import threading
import time
import uuid
import weakref
from pathlib import Path
from typing import Any, Dict, Iterable, Iterator, Optional, Tuple

from PIL import Image

MAX_UPLOAD_IMAGE_BYTES = int(os.environ.get("YATZAR_MAX_UPLOAD_BYTES", str(25 * 1024 * 1024)))  # 25 MB
MAX_B64_IMAGE_BYTES = int(os.environ.get("YATZAR_MAX_B64_BYTES", str(25 * 1024 * 1024)))
MAX_IMAGE_PIXELS = int(os.environ.get("YATZAR_MAX_IMAGE_PIXELS", "40000000"))  # 40 MP
MAX_IMAGE_DIMENSION_PX = int(os.environ.get("YATZAR_MAX_IMAGE_DIM", "12000"))
MIN_IMAGE_DIMENSION_PX = 80
MAX_CONCURRENT_INGESTS = max(1, int(os.environ.get("YATZAR_MAX_CONCURRENT_INGESTS", "4")))
MAX_INFLIGHT_INGEST_BYTES = max(
    MAX_UPLOAD_IMAGE_BYTES * 2,
    int(os.environ.get("YATZAR_MAX_INFLIGHT_INGEST_BYTES", str(512 * 1024 * 1024))),
)  # 512 MB aggregate compressed+decoded+encode budget across concurrent ingestions
ALLOWED_IMAGE_FORMATS = {"PNG", "JPEG", "WEBP", "BMP", "TIFF", "GIF"}
ALLOWED_DATA_URL_MIMES = {
    "image/png",
    "image/jpeg",
    "image/jpg",
    "image/webp",
    "image/bmp",
    "image/tiff",
    "image/gif",
}

# CR1-V017: Configure Pillow global pixel limit once at module initialization; NEVER mutate per request.
if Image.MAX_IMAGE_PIXELS is None or int(Image.MAX_IMAGE_PIXELS) > MAX_IMAGE_PIXELS:
    Image.MAX_IMAGE_PIXELS = MAX_IMAGE_PIXELS

_DATA_URL_HEADER_RE = re.compile(r"^data:([A-Za-z0-9.+-]+/[A-Za-z0-9.+-]+);base64$", re.IGNORECASE)
_ingest_budget_lock = threading.Lock()
_ingest_budget_cond = threading.Condition(_ingest_budget_lock)
_ingest_inflight_count = 0
_ingest_inflight_bytes = 0
_path_locks_guard = threading.Lock()
_path_locks: Dict[str, threading.Lock] = {}


def _get_dest_path_lock(dest_path: Path) -> threading.Lock:
    key = str(dest_path.resolve())
    with _path_locks_guard:
        lk = _path_locks.get(key)
        if lk is None:
            lk = threading.Lock()
            _path_locks[key] = lk
        return lk


def estimate_ingestion_memory_bytes(
    raw_bytes_len: int,
    width: int,
    height: int,
    *,
    include_encode_buffer: bool = False,
) -> int:
    """
    CR1-V015: Estimates total simultaneous host buffer footprint:
      compressed bytes + raw decoded image + converted RGB/RGBA image (+ optional PNG encode buffer).
    """
    px_buf = max(0, int(width)) * max(0, int(height)) * 4
    simultaneous = int(raw_bytes_len) + (2 * px_buf) + (px_buf if include_encode_buffer else 0)
    return max(int(raw_bytes_len), simultaneous)


class IngestMemoryReservation:
    """
    CR1-V015: Explicit lifetime-bound memory reservation handle for concurrent image ingestion.
    Held across decode, conversion, encoding, and persistence; deterministically idempotent on release.
    """

    def __init__(self, estimated_bytes: int):
        self.estimated_bytes = max(0, int(estimated_bytes))
        self._released = False
        self._acquired = False
        self._lock = threading.Lock()

    def acquire(self, *, wait_timeout_sec: float = 0.0) -> "IngestMemoryReservation":
        global _ingest_inflight_count, _ingest_inflight_bytes
        deadline = time.monotonic() + max(0.0, float(wait_timeout_sec))
        with _ingest_budget_cond:
            while True:
                count_full = _ingest_inflight_count >= MAX_CONCURRENT_INGESTS
                bytes_full = (_ingest_inflight_bytes + self.estimated_bytes) > MAX_INFLIGHT_INGEST_BYTES
                if not count_full and not bytes_full:
                    _ingest_inflight_count += 1
                    _ingest_inflight_bytes += self.estimated_bytes
                    self._acquired = True
                    self._released = False
                    return self
                remaining = deadline - time.monotonic()
                if remaining <= 0.0:
                    if count_full:
                        raise ImageIngestionError(
                            f"Concurrent image ingestion limit reached ({MAX_CONCURRENT_INGESTS} active); retry shortly.",
                            error_code="INGESTION_CAPACITY_BUSY",
                            http_status=503,
                        )
                    raise ImageIngestionError(
                        "Aggregate in-flight image decode memory budget exceeded; retry shortly.",
                        error_code="INGESTION_CAPACITY_BUSY",
                        http_status=503,
                    )
                _ingest_budget_cond.wait(timeout=min(remaining, 0.05))

    def release(self) -> None:
        global _ingest_inflight_count, _ingest_inflight_bytes
        with self._lock:
            if not self._acquired or self._released:
                return
            self._released = True
        with _ingest_budget_cond:
            _ingest_inflight_count = max(0, _ingest_inflight_count - 1)
            _ingest_inflight_bytes = max(0, _ingest_inflight_bytes - self.estimated_bytes)
            _ingest_budget_cond.notify_all()

    def __enter__(self) -> "IngestMemoryReservation":
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.release()


@contextmanager
def acquire_ingest_budget(estimated_bytes: int, *, wait_timeout_sec: float = 0.0) -> Iterator[IngestMemoryReservation]:
    """
    CR1-090 / CR1-V015: Enforce bounded concurrent image ingestion & aggregate in-flight buffer budget
    without downgrading individual valid image quality.
    """
    resv = IngestMemoryReservation(estimated_bytes).acquire(wait_timeout_sec=wait_timeout_sec)
    try:
        yield resv
    finally:
        resv.release()


def reconcile_abandoned_staging_files(
    root_dir: Path,
    *,
    max_age_sec: float = 3600.0,
) -> Dict[str, Any]:
    """
    CR1-079: Safely remove orphaned temporary staging files created by interrupted
    uploads/downloads (`.staging_*.tmp` or `*.tmp` inside cache subdirs), never touching DBs or final assets.
    """
    removed: list[str] = []
    errors: list[str] = []
    if not root_dir or not root_dir.exists():
        return {"removed": removed, "errors": errors}
    now = time.time()
    for p in root_dir.rglob("*"):
        try:
            if not p.is_file():
                continue
            name = p.name
            if not ((name.startswith(".staging_") and name.endswith(".tmp")) or name.endswith(".tmp")):
                continue
            # Never touch sqlite journal/wal/shm files or non-cache data
            if name.endswith(".db") or ".db-" in name:
                continue
            age = now - p.stat().st_mtime
            if age >= max(0.0, float(max_age_sec)):
                p.unlink(missing_ok=True)
                removed.append(str(p))
        except Exception as exc:
            errors.append(f"{p}: {exc}")
    return {"removed": removed, "errors": errors}


class ImageIngestionError(ValueError):
    """Structured client/ingestion validation error preserving exact error code & HTTP status."""

    def __init__(self, message: str, error_code: str = "INVALID_IMAGE_INPUT", http_status: int = 400):
        super().__init__(message)
        self.message = message
        self.error_code = error_code
        self.http_status = http_status
        self.recoverable = False


def decode_base64_image_data_url(
    data_url: str,
    *,
    max_bytes: int = MAX_B64_IMAGE_BYTES,
) -> Tuple[bytes, str]:
    """
    CR1-032 / CR1-034: Strict data-URL + base64 validation prior to image decode.
    Rejects malformed headers, unsupported MIMEs, oversized strings, and corrupt base64.
    """
    raw = str(data_url or "").strip()
    if not raw.startswith("data:") or "," not in raw:
        raise ImageIngestionError("Malformed data URL image payload.", error_code="INVALID_DATA_URL", http_status=400)

    header, b64_part = raw.split(",", 1)
    m = _DATA_URL_HEADER_RE.match(header.strip())
    if not m:
        raise ImageIngestionError(
            "Malformed or non-base64 data URL header (expected 'data:image/<type>;base64,...').",
            error_code="INVALID_DATA_URL",
            http_status=400,
        )

    mime = m.group(1).lower()
    if mime not in ALLOWED_DATA_URL_MIMES:
        raise ImageIngestionError(
            f"Unsupported image MIME type '{mime}'. Allowed: PNG, JPEG, WEBP, BMP, TIFF, GIF.",
            error_code="UNSUPPORTED_MIME",
            http_status=400,
        )

    compact_b64 = re.sub(r"\s+", "", b64_part)
    if not compact_b64:
        raise ImageIngestionError("Empty base64 image payload.", error_code="EMPTY_OR_TRUNCATED_FILE", http_status=400)

    # Check encoded length ceiling BEFORE allocating decoded byte buffer
    max_b64_chars = ((max_bytes + 2) // 3) * 4 + 16
    if len(compact_b64) > max_b64_chars:
        raise ImageIngestionError(
            f"Base64 image exceeds maximum allowed size ({max_bytes // (1024 * 1024)} MB).",
            error_code="PAYLOAD_TOO_LARGE",
            http_status=413,
        )

    try:
        raw_bytes = base64.b64decode(compact_b64, validate=True)
    except (binascii.Error, ValueError) as b64_err:
        raise ImageIngestionError(
            f"Invalid base64 image encoding: {b64_err}",
            error_code="INVALID_BASE64_IMAGE",
            http_status=400,
        ) from b64_err

    if len(raw_bytes) > max_bytes:
        raise ImageIngestionError(
            f"Decoded image exceeds maximum allowed size ({max_bytes // (1024 * 1024)} MB).",
            error_code="PAYLOAD_TOO_LARGE",
            http_status=413,
        )
    if len(raw_bytes) < 64:
        raise ImageIngestionError(
            "Image payload is empty or too small to be a valid reference.",
            error_code="EMPTY_OR_TRUNCATED_FILE",
            http_status=400,
        )
    return raw_bytes, mime


class UploadPersistenceError(ImageIngestionError):
    """CR1-V016: Raised when mandatory upload database registration fails after staging."""

    def __init__(self, message: str, error_code: str = "UPLOAD_PERSISTENCE_FAILED", http_status: int = 500):
        super().__init__(message, error_code=error_code, http_status=http_status)
        self.recoverable = True


def _inspect_image_header(
    raw_bytes: bytes,
    *,
    min_dim: int = MIN_IMAGE_DIMENSION_PX,
    max_pixels: int = MAX_IMAGE_PIXELS,
    max_dim: int = MAX_IMAGE_DIMENSION_PX,
    allowed_formats: Iterable[str] = ALLOWED_IMAGE_FORMATS,
) -> Tuple[str, int, int]:
    """
    CR1-033 / CR1-V017: Validates encoded byte bounds, image header format, dimensions, and
    pixel ceiling BEFORE full pixel decompression without mutating global Pillow configuration.
    """
    if not raw_bytes or len(raw_bytes) < 64:
        raise ImageIngestionError(
            "Image file is empty or too small to be a valid reference.",
            error_code="EMPTY_OR_TRUNCATED_FILE",
            http_status=400,
        )
    if len(raw_bytes) > MAX_UPLOAD_IMAGE_BYTES:
        raise ImageIngestionError(
            f"Image file exceeds {MAX_UPLOAD_IMAGE_BYTES // (1024 * 1024)} MB byte limit.",
            error_code="PAYLOAD_TOO_LARGE",
            http_status=413,
        )

    effective_max_pixels = min(int(max_pixels), MAX_IMAGE_PIXELS) if max_pixels else MAX_IMAGE_PIXELS
    allowed_set = {str(fmt).upper() for fmt in allowed_formats}
    try:
        with Image.open(io.BytesIO(raw_bytes)) as hdr_img:
            fmt = str(hdr_img.format or "").upper()
            w, h = hdr_img.size
            if fmt not in allowed_set:
                raise ImageIngestionError(
                    f"Unsupported image format '{fmt or 'UNKNOWN'}'.",
                    error_code="UNSUPPORTED_IMAGE_FORMAT",
                    http_status=400,
                )
            if w <= 0 or h <= 0 or (w * h) > effective_max_pixels or max(w, h) > max_dim:
                raise ImageIngestionError(
                    f"Image dimensions ({w}x{h}, {w * h} px) exceed safe decoding limits ({effective_max_pixels} px max).",
                    error_code="IMAGE_DECOMPRESSION_BOMB",
                    http_status=400,
                )
            if min_dim and (w < min_dim or h < min_dim):
                raise ImageIngestionError(
                    f"Image resolution {w}x{h} px is below minimum {min_dim}x{min_dim} px requirement.",
                    error_code="DIMENSIONS_BELOW_MINIMUM",
                    http_status=400,
                )
            hdr_img.verify()
        return fmt, int(w), int(h)
    except ImageIngestionError:
        raise
    except Image.DecompressionBombError as bomb_err:
        raise ImageIngestionError(
            f"Image exceeds safe pixel decompression limits: {bomb_err}",
            error_code="IMAGE_DECOMPRESSION_BOMB",
            http_status=400,
        ) from bomb_err
    except Exception as img_err:
        raise ImageIngestionError(
            f"Invalid, corrupt, or unreadable image payload: {img_err}",
            error_code="CORRUPT_OR_NON_IMAGE",
            http_status=400,
        ) from img_err


def _decode_with_active_reservation(
    raw_bytes: bytes,
    *,
    fmt: str,
    preserve_alpha: bool = True,
) -> Tuple[Image.Image, Dict[str, Any]]:
    try:
        with Image.open(io.BytesIO(raw_bytes)) as dec_img:
            dec_img.load()
            if preserve_alpha and ("A" in dec_img.getbands() or dec_img.mode == "P"):
                out_img = dec_img.convert("RGBA")
            else:
                out_img = dec_img.convert("RGB")
    except Image.DecompressionBombError as bomb_err:
        raise ImageIngestionError(
            f"Image exceeds safe pixel decompression limits: {bomb_err}",
            error_code="IMAGE_DECOMPRESSION_BOMB",
            http_status=400,
        ) from bomb_err
    except Exception as img_err:
        raise ImageIngestionError(
            f"Invalid, corrupt, or unreadable image payload: {img_err}",
            error_code="CORRUPT_OR_NON_IMAGE",
            http_status=400,
        ) from img_err

    sha256_hex = hashlib.sha256(raw_bytes).hexdigest()
    return out_img, {
        "width": out_img.size[0],
        "height": out_img.size[1],
        "format": fmt,
        "sha256": sha256_hex,
        "bytes": len(raw_bytes),
    }


def _attach_reservation_to_image(pil_img: Image.Image, reservation: IngestMemoryReservation) -> Image.Image:
    """
    CR1-V015: Ties the memory reservation lifetime to the returned PIL Image so the
    reservation remains active until `.close()` or object finalization.
    """
    orig_close = pil_img.close

    def _closing_wrapper() -> None:
        try:
            orig_close()
        finally:
            reservation.release()

    pil_img.close = _closing_wrapper  # type: ignore[method-assign]
    setattr(pil_img, "_yatzar_ingest_reservation", reservation)
    weakref.finalize(pil_img, reservation.release)
    return pil_img


@contextmanager
def bounded_decoded_image(
    raw_bytes: bytes,
    *,
    min_dim: int = MIN_IMAGE_DIMENSION_PX,
    max_pixels: int = MAX_IMAGE_PIXELS,
    max_dim: int = MAX_IMAGE_DIMENSION_PX,
    allowed_formats: Iterable[str] = ALLOWED_IMAGE_FORMATS,
    preserve_alpha: bool = True,
    include_encode_buffer: bool = False,
    wait_timeout_sec: float = 0.0,
) -> Iterator[Tuple[Image.Image, Dict[str, Any]]]:
    """
    CR1-V015: Context manager holding the ingestion memory reservation across the FULL
    lifetime of the decoded/converted image buffers, auto-closing and releasing on exit.
    """
    fmt, w, h = _inspect_image_header(
        raw_bytes,
        min_dim=min_dim,
        max_pixels=max_pixels,
        max_dim=max_dim,
        allowed_formats=allowed_formats,
    )
    est = estimate_ingestion_memory_bytes(
        len(raw_bytes),
        w,
        h,
        include_encode_buffer=include_encode_buffer,
    )
    resv = IngestMemoryReservation(est).acquire(wait_timeout_sec=wait_timeout_sec)
    out_img: Optional[Image.Image] = None
    try:
        out_img, meta = _decode_with_active_reservation(
            raw_bytes,
            fmt=fmt,
            preserve_alpha=preserve_alpha,
        )
        yield out_img, meta
    finally:
        if out_img is not None:
            try:
                out_img.close()
            except Exception:
                pass
        resv.release()


def validate_image_bytes_bounded(
    raw_bytes: bytes,
    *,
    min_dim: int = MIN_IMAGE_DIMENSION_PX,
    max_pixels: int = MAX_IMAGE_PIXELS,
    max_dim: int = MAX_IMAGE_DIMENSION_PX,
    allowed_formats: Iterable[str] = ALLOWED_IMAGE_FORMATS,
    preserve_alpha: bool = True,
    wait_timeout_sec: float = 0.0,
) -> Tuple[Image.Image, Dict[str, Any]]:
    """
    CR1-033 / CR1-V015 / CR1-V017: Validates image header dimensions, format, and pixel count
    BEFORE full decompression and keeps an `IngestMemoryReservation` bound to the returned Image
    for its entire lifetime without mutating `Image.MAX_IMAGE_PIXELS`.
    """
    fmt, w, h = _inspect_image_header(
        raw_bytes,
        min_dim=min_dim,
        max_pixels=max_pixels,
        max_dim=max_dim,
        allowed_formats=allowed_formats,
    )
    est = estimate_ingestion_memory_bytes(len(raw_bytes), w, h, include_encode_buffer=False)
    resv = IngestMemoryReservation(est).acquire(wait_timeout_sec=wait_timeout_sec)
    try:
        out_img, meta = _decode_with_active_reservation(
            raw_bytes,
            fmt=fmt,
            preserve_alpha=preserve_alpha,
        )
        _attach_reservation_to_image(out_img, resv)
        return out_img, meta
    except Exception:
        resv.release()
        raise


def read_filestorage_bounded(file_storage: Any, *, max_bytes: int = MAX_UPLOAD_IMAGE_BYTES) -> bytes:
    """
    CR1-032: Reads a Werkzeug FileStorage stream incrementally up to `max_bytes + 1`
    instead of calling unbounded `.read()` or `.save()`.
    """
    stream = getattr(file_storage, "stream", None) or file_storage
    chunks = []
    total = 0
    while True:
        chunk = stream.read(65536)
        if not chunk:
            break
        total += len(chunk)
        if total > max_bytes:
            raise ImageIngestionError(
                f"Uploaded file exceeds maximum allowed size ({max_bytes // (1024 * 1024)} MB).",
                error_code="PAYLOAD_TOO_LARGE",
                http_status=413,
            )
        chunks.append(chunk)
    return b"".join(chunks)


def _upload_file_referenced_in_db(db: Any, filepath: Path) -> bool:
    """Best-effort check whether any active/retained DB upload row still owns `filepath`."""
    try:
        if hasattr(db, "is_upload_shared_with_other_product") and db.is_upload_shared_with_other_product(
            str(filepath), exclude_product_id="__nonexistent_owner__"
        ):
            return True
    except Exception:
        return True  # Fail safe: preserve shared asset if ownership check itself fails
    return False


def ingest_image_bytes_atomic(
    raw_bytes: bytes,
    *,
    dest_dir: Path,
    prefix: str = "upload",
    product_id: Optional[str] = None,
    min_dim: int = MIN_IMAGE_DIMENSION_PX,
    preserve_alpha: bool = True,
    content_addressed: bool = False,
    db: Any = None,
    source_kind: str = "upload",
    retention_status: str = "ACTIVE",
    retention_reason: Optional[str] = None,
    return_pil: bool = False,
    wait_timeout_sec: float = 0.5,
) -> Dict[str, Any]:
    """
    CR1-030 / CR1-031 / CR1-033 / CR1-037 / CR1-V015 / CR1-V016:
    Holds memory reservation across header check, decode, conversion, PNG encoding, atomic promotion,
    and mandatory DB registration. Fails explicitly & reconciles newly created orphan files if DB
    registration fails (preserving shared/deduplicated files belonging to other requests/products).
    """
    dest_dir.mkdir(parents=True, exist_ok=True)
    fmt, w, h = _inspect_image_header(raw_bytes, min_dim=min_dim)
    reserve_bytes = estimate_ingestion_memory_bytes(
        len(raw_bytes),
        w,
        h,
        include_encode_buffer=True,
    )
    resv = IngestMemoryReservation(reserve_bytes).acquire(wait_timeout_sec=wait_timeout_sec)

    pil_img: Optional[Image.Image] = None
    tmp_path: Optional[Path] = None
    transfer_resv_to_caller = False

    try:
        pil_img, meta = _decode_with_active_reservation(
            raw_bytes,
            fmt=fmt,
            preserve_alpha=preserve_alpha,
        )
        digest16 = meta["sha256"][:16]
        if content_addressed:
            filename = f"{prefix}_{digest16}.png"
        else:
            filename = f"{prefix}_{digest16}_{uuid.uuid4().hex[:8]}.png"

        final_path = dest_dir / filename
        tmp_path = dest_dir / f".staging_{filename}.{uuid.uuid4().hex[:8]}.tmp"

        # Encode while holding reservation; serialize destination promotion + DB write per final_path
        pil_img.save(tmp_path, format="PNG")
        path_lock = _get_dest_path_lock(final_path)
        with path_lock:
            existed_before = final_path.exists()
            os.replace(tmp_path, final_path)
            tmp_path = None
            file_bytes = int(final_path.stat().st_size)

            if db is not None and hasattr(db, "record_upload"):
                try:
                    db.record_upload(
                        upload_id=f"upl-{uuid.uuid4().hex[:12]}",
                        product_id=product_id or "",
                        filename=filename,
                        filepath=str(final_path),
                        sha256=meta["sha256"],
                        file_size_bytes=file_bytes,
                        status=retention_status,
                        reason=retention_reason or f"ingested:{source_kind}",
                    )
                except Exception as db_exc:
                    if not existed_before and not _upload_file_referenced_in_db(db, final_path):
                        try:
                            final_path.unlink(missing_ok=True)
                        except Exception:
                            pass
                    raise UploadPersistenceError(
                        f"Upload database registration failed for '{filename}': {db_exc}",
                        error_code="PERSISTENCE_FAILURE",
                        http_status=500,
                    ) from db_exc

        out: Dict[str, Any] = {
            "path": str(final_path),
            "filename": filename,
            "file_size_bytes": file_bytes,
            **meta,
        }
        if return_pil and pil_img is not None:
            _attach_reservation_to_image(pil_img, resv)
            out["pil_image"] = pil_img
            transfer_resv_to_caller = True
        return out
    finally:
        if tmp_path is not None:
            try:
                tmp_path.unlink(missing_ok=True)
            except Exception:
                pass
        if not transfer_resv_to_caller:
            if pil_img is not None:
                try:
                    pil_img.close()
                except Exception:
                    pass
            resv.release()


def ingest_filestorage_atomic(
    file_storage: Any,
    *,
    dest_dir: Path,
    prefix: str = "upload",
    product_id: Optional[str] = None,
    min_dim: int = MIN_IMAGE_DIMENSION_PX,
    preserve_alpha: bool = True,
    content_addressed: bool = False,
    db: Any = None,
    source_kind: str = "multipart_upload",
    return_pil: bool = False,
) -> Dict[str, Any]:
    raw_bytes = read_filestorage_bounded(file_storage)
    return ingest_image_bytes_atomic(
        raw_bytes,
        dest_dir=dest_dir,
        prefix=prefix,
        product_id=product_id,
        min_dim=min_dim,
        preserve_alpha=preserve_alpha,
        content_addressed=content_addressed,
        db=db,
        source_kind=source_kind,
        return_pil=return_pil,
    )
