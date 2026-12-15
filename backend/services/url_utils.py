"""
Yatzar Security & Canonical URL / Filesystem Path Utilities (CR1-006, Phase 4E)
================================================================================
- Enforces strict product ID validation before constructing filesystem paths/globs.
- Restricts local file access to explicitly approved asset directories via canonical
  Path.resolve() containment checks (preventing path traversal and arbitrary read).
- Builds and resolves asset URLs without hardcoding http://127.0.0.1:5000.
"""

from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Iterable, Optional, Tuple
from urllib.parse import urlparse

from werkzeug.utils import secure_filename

BACKEND_DIR = Path(__file__).resolve().parent.parent
CACHE_ROOT = BACKEND_DIR / "cache"

CANDIDATE_CACHE_DIR = CACHE_ROOT / "candidates"
SPLIT_CACHE_DIR = CANDIDATE_CACHE_DIR / "split"
PREPARED_CACHE_DIR = CACHE_ROOT / "prepared"
UPLOAD_DIR = CACHE_ROOT / "uploads"
GENERATED_VIEWS_DIR = CACHE_ROOT / "generated_views"
TEST_ASSETS_DIR = CACHE_ROOT / "test_assets"
MODELS_OUTPUT_DIR = CACHE_ROOT / "models"
RECON_CACHE_DIR = CACHE_ROOT / "reconstruction"
JOBS_CACHE_DIR = CACHE_ROOT / "jobs"

for _d in (
    CANDIDATE_CACHE_DIR,
    SPLIT_CACHE_DIR,
    PREPARED_CACHE_DIR,
    UPLOAD_DIR,
    GENERATED_VIEWS_DIR,
    TEST_ASSETS_DIR,
    MODELS_OUTPUT_DIR,
    RECON_CACHE_DIR,
    JOBS_CACHE_DIR,
):
    _d.mkdir(parents=True, exist_ok=True)

# Canonical URL prefix -> approved filesystem root directory
APPROVED_URL_PREFIX_MAP: Tuple[Tuple[str, Path], ...] = (
    ("/cache/candidates/split/", SPLIT_CACHE_DIR),
    ("/cache/candidates/", CANDIDATE_CACHE_DIR),
    ("/cache/prepared/", PREPARED_CACHE_DIR),
    ("/cache/uploads/", UPLOAD_DIR),
    ("/cache/generated_views/", GENERATED_VIEWS_DIR),
    ("/cache/test_assets/", TEST_ASSETS_DIR),
    ("/cache/models/", MODELS_OUTPUT_DIR),
    ("/api/models/", MODELS_OUTPUT_DIR),
    ("/models/", MODELS_OUTPUT_DIR),
)

APPROVED_ASSET_ROOTS: Tuple[Path, ...] = (
    CANDIDATE_CACHE_DIR,
    SPLIT_CACHE_DIR,
    PREPARED_CACHE_DIR,
    UPLOAD_DIR,
    GENERATED_VIEWS_DIR,
    TEST_ASSETS_DIR,
    MODELS_OUTPUT_DIR,
    RECON_CACHE_DIR,
)

_SAFE_PRODUCT_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,79}$")


def sanitize_product_id(product_id: Optional[str], fallback_prefix: str = "PROD") -> str:
    """
    Validates and normalizes a caller-supplied product_id into a filesystem-safe identifier.
    Rejects path separators and traversal sequences before any disk path is built.
    """
    raw = str(product_id or "").strip()
    if not raw or ".." in raw or "/" in raw or "\\" in raw or ":" in raw:
        cleaned = re.sub(r"[^A-Za-z0-9_-]+", "_", raw).strip("._-")
        if not cleaned:
            return fallback_prefix
        return cleaned[:64]
    if _SAFE_PRODUCT_ID_RE.match(raw):
        return raw
    cleaned = re.sub(r"[^A-Za-z0-9_-]+", "_", raw).strip("._-")
    return cleaned[:64] if cleaned else fallback_prefix


def validate_safe_product_id(product_id: str) -> str:
    """Strictly validates a product ID without silent coercion for route parameter guards."""
    raw = str(product_id or "").strip()
    if not raw or ".." in raw or "/" in raw or "\\" in raw or "\x00" in raw or not _SAFE_PRODUCT_ID_RE.match(raw):
        raise ValueError(f"Invalid product identifier: '{raw[:40]}'")
    return raw


def sanitize_upload_filename(filename: Optional[str], default: str = "upload.png") -> str:
    cleaned = secure_filename(str(filename or "").strip())
    return cleaned or default


def resolve_contained_path(base_dir: Path, unsafe_rel_path: str) -> Optional[Path]:
    """
    Canonical Path.resolve() containment check ensuring `unsafe_rel_path` resolves
    strictly inside `base_dir` and cannot escape via `..` or symlinks.
    """
    if not unsafe_rel_path or "\x00" in str(unsafe_rel_path):
        return None
    rel_clean = str(unsafe_rel_path).replace("\\", "/").lstrip("/")
    if not rel_clean:
        return None
    try:
        base_resolved = base_dir.resolve()
        candidate = (base_resolved / rel_clean).resolve()
        if candidate == base_resolved:
            return None
        if not candidate.is_relative_to(base_resolved):
            return None
        return candidate
    except Exception:
        return None


def is_path_within_approved_roots(path_obj: Path, extra_roots: Optional[Iterable[Path]] = None) -> bool:
    """Returns True iff `path_obj` resolves strictly within approved Yatzar asset directories."""
    try:
        resolved = path_obj.resolve()
    except Exception:
        return False
    roots = list(APPROVED_ASSET_ROOTS) + list(extra_roots or [])
    for root in roots:
        try:
            r_resolved = Path(root).resolve()
            if resolved != r_resolved and resolved.is_relative_to(r_resolved):
                return True
        except Exception:
            continue
    return False


def get_public_base_url(request_obj: Any = None) -> str:
    """
    Resolves the configurable service base URL without hardcoding 127.0.0.1:5000.
    Priority: YATZAR_PUBLIC_BASE_URL -> active Flask request host_url -> YATZAR_HOST/PORT default.
    Returns '' if relative URLs are preferred via YATZAR_USE_RELATIVE_ASSET_URLS=true.
    """
    if str(os.environ.get("YATZAR_USE_RELATIVE_ASSET_URLS", "")).strip().lower() in ("1", "true", "yes"):
        return ""
    configured = str(os.environ.get("YATZAR_PUBLIC_BASE_URL", "") or "").strip().rstrip("/")
    if configured:
        return configured
    if request_obj is not None:
        try:
            host_url = str(getattr(request_obj, "host_url", "") or "").strip().rstrip("/")
            if host_url:
                return host_url
        except Exception:
            pass
    host = str(os.environ.get("YATZAR_PUBLIC_HOST", "127.0.0.1") or "127.0.0.1").strip()
    port = str(os.environ.get("PORT", "5000") or "5000").strip()
    scheme = str(os.environ.get("YATZAR_PUBLIC_SCHEME", "http") or "http").strip()
    return f"{scheme}://{host}:{port}"


def build_asset_url(cache_rel_path: str, request_obj: Any = None) -> str:
    """Builds a canonical asset URL (e.g. `<base>/cache/models/<name>`)."""
    rel = "/" + str(cache_rel_path or "").lstrip("/")
    base = get_public_base_url(request_obj=request_obj)
    return f"{base}{rel}" if base else rel


def extract_canonical_asset_ref(url_or_path: Optional[str]) -> Optional[str]:
    """
    Normalizes any URL (configurable host, old localhost/127.0.0.1, or relative `/cache/...`)
    into its canonical `/cache/...` path if it maps to a known cache mount.
    """
    if not url_or_path or not isinstance(url_or_path, str):
        return None
    s = url_or_path.strip()
    if s.startswith("http://") or s.startswith("https://"):
        parsed = urlparse(s)
        path_only = parsed.path or ""
    else:
        path_only = s.split("?")[0]
    for prefix, _ in APPROVED_URL_PREFIX_MAP:
        idx = path_only.find(prefix)
        if idx != -1:
            return path_only[idx:]
    return None


def resolve_approved_image_path(
    image_ref: Optional[str],
    extra_roots: Optional[Iterable[Path]] = None,
) -> Optional[Path]:
    """
    Safely resolves an image reference (canonical `/cache/...` path, service URL,
    or local path inside approved asset directories) with strict canonical containment checks.
    Arbitrary filesystem paths outside approved asset directories are rejected (returns None).
    """
    if not image_ref or not isinstance(image_ref, str):
        return None
    ref = image_ref.strip()
    if not ref or "\x00" in ref or ref.startswith("data:") or ref.lower().startswith("file://"):
        return None

    # 1. URL or canonical /cache/... path lookup (strictly contained in mapped dir)
    path_candidate = ref
    if ref.startswith("http://") or ref.startswith("https://"):
        parsed = urlparse(ref)
        path_candidate = parsed.path or ""
    else:
        path_candidate = ref.split("?")[0]

    for prefix, root_dir in APPROVED_URL_PREFIX_MAP:
        if prefix in path_candidate:
            tail = path_candidate.split(prefix, 1)[-1].split("?")[0]
            contained = resolve_contained_path(root_dir, tail)
            if contained is not None and contained.exists() and contained.is_file():
                return contained

    # If it was an external http/https URL that does NOT point to a known /cache mount, return None
    if ref.startswith("http://") or ref.startswith("https://"):
        return None

    # 2. Local absolute or repo-relative filesystem path: MUST reside inside APPROVED_ASSET_ROOTS (+ extra_roots)
    candidate_paths = [Path(ref), BACKEND_DIR / ref, BACKEND_DIR.parent / ref]
    for p in candidate_paths:
        try:
            rp = p.resolve()
            if rp.exists() and rp.is_file() and is_path_within_approved_roots(rp, extra_roots=extra_roots):
                return rp
        except Exception:
            continue

    return None
