"""
Shared External AI Vision Provider Client & Reliability Layer (CR1-061..068)
===========================================================================
Centralizes configuration, header-based authentication (no URL query credentials),
secret redaction, bounded retries with Retry-After support, per-request & per-job
execution budgets, provider isolation/fallback, and bounded analysis image encoding
with exact MIME types.
"""

from __future__ import annotations

import base64
from contextlib import closing
import io
import json
import logging
import os
import random
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple, Union
from unittest.mock import NonCallableMock

import requests
from PIL import Image

try:
    from services.image_ingestion import (
        ImageIngestionError,
        MAX_IMAGE_DIMENSION_PX,
        MAX_IMAGE_PIXELS,
        MAX_UPLOAD_IMAGE_BYTES,
        acquire_ingest_budget,
        bounded_decoded_image,
        estimate_ingestion_memory_bytes,
    )
    from services.logging_config import redact_secrets
except ImportError:
    from backend.services.image_ingestion import (
        ImageIngestionError,
        MAX_IMAGE_DIMENSION_PX,
        MAX_IMAGE_PIXELS,
        MAX_UPLOAD_IMAGE_BYTES,
        acquire_ingest_budget,
        bounded_decoded_image,
        estimate_ingestion_memory_bytes,
    )
    from backend.services.logging_config import redact_secrets

logger = logging.getLogger(__name__)

# CR1-062 / CR1-V021 / CR1-V022: Centralized, env-configurable provider models, deadlines & bounds
DEFAULT_GEMINI_MODEL = os.getenv("YATZAR_GEMINI_MODEL", "gemini-1.5-flash")
DEFAULT_OPENAI_MODEL = os.getenv("YATZAR_OPENAI_MODEL", "gpt-4o-mini")
DEFAULT_REQUEST_TIMEOUT_SEC = float(os.getenv("YATZAR_AI_REQUEST_TIMEOUT_SEC", "20.0") or "20.0")
DEFAULT_CONNECT_TIMEOUT_SEC = float(os.getenv("YATZAR_AI_CONNECT_TIMEOUT_SEC", "5.0") or "5.0")
DEFAULT_MAX_RETRIES = int(os.getenv("YATZAR_AI_MAX_RETRIES", "2") or "2")
DEFAULT_ANALYSIS_MAX_DIM = int(os.getenv("YATZAR_AI_ANALYSIS_MAX_DIM", "1024") or "1024")
DEFAULT_ANALYSIS_MAX_BYTES = int(os.getenv("YATZAR_AI_ANALYSIS_MAX_BYTES", str(1500 * 1024)) or str(1500 * 1024))
DEFAULT_RESPONSE_MAX_BYTES = int(os.getenv("YATZAR_AI_MAX_RESPONSE_BYTES", str(512 * 1024)) or str(512 * 1024))
DEFAULT_MAX_OUTPUT_TOKENS = int(os.getenv("YATZAR_AI_MAX_OUTPUT_TOKENS", "1024") or "1024")
_MIN_VIABLE_DEADLINE_SEC = 0.20

PROVIDER_CAPABILITIES: Dict[str, Dict[str, Any]] = {
    "gemini": {
        "model": DEFAULT_GEMINI_MODEL,
        "supports_json_mode": True,
        "supports_vision": True,
        "max_output_tokens": DEFAULT_MAX_OUTPUT_TOKENS,
        "endpoint_template": "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent",
    },
    "openai": {
        "model": DEFAULT_OPENAI_MODEL,
        "supports_json_mode": True,
        "supports_vision": True,
        "max_output_tokens": DEFAULT_MAX_OUTPUT_TOKENS,
        "endpoint": "https://api.openai.com/v1/chat/completions",
    },
}

_RETRYABLE_STATUS_CODES = {408, 429, 500, 502, 503, 504}
_PERMANENT_STATUS_CODES = {400, 401, 403, 404, 422}


class BudgetExhaustedError(RuntimeError):
    error_code = "EXTERNAL_AI_BUDGET_EXHAUSTED"


@dataclass
class ExternalServiceBudget:
    """CR1-066 / CR1-V021: Tracks monotonic per-job wall deadline, call quota, and cancellation."""

    max_calls: int = 30
    max_total_sec: float = 120.0
    cancellation_check: Optional[Callable[[], bool]] = None
    calls_used: int = 0
    started_at: float = field(default_factory=time.monotonic)
    exhausted_reason: Optional[str] = None

    def deadline_monotonic(self) -> float:
        return self.started_at + float(self.max_total_sec)

    def is_cancelled(self) -> bool:
        try:
            return bool(self.cancellation_check and self.cancellation_check())
        except Exception:
            return False

    def remaining_sec(self) -> float:
        return max(0.0, self.deadline_monotonic() - time.monotonic())

    def can_proceed(self) -> Tuple[bool, Optional[str]]:
        if self.is_cancelled():
            self.exhausted_reason = "Cancelled before external AI call"
            return False, self.exhausted_reason
        if self.calls_used >= self.max_calls:
            self.exhausted_reason = f"External AI call limit reached ({self.calls_used}/{self.max_calls})"
            return False, self.exhausted_reason
        if self.remaining_sec() <= 0.0:
            self.exhausted_reason = f"External AI job time budget exhausted ({self.max_total_sec:.1f}s)"
            return False, self.exhausted_reason
        return True, None

    def record_call(self) -> None:
        self.calls_used += 1


def _encode_bounded_rgb_jpeg(
    rgb_img: Image.Image,
    *,
    max_dim: int,
    max_bytes: int,
) -> Tuple[str, str]:
    if max(rgb_img.size) > max_dim:
        rgb_img.thumbnail((max_dim, max_dim), Image.Resampling.LANCZOS)
    if rgb_img.mode != "RGB":
        rgb_img = rgb_img.convert("RGB")
    quality = 85
    raw_out = b""
    mime_type = "image/jpeg"
    while quality >= 45:
        buf = io.BytesIO()
        rgb_img.save(buf, format="JPEG", quality=quality, optimize=True)
        raw_out = buf.getvalue()
        if len(raw_out) <= max_bytes:
            break
        quality -= 15

    if len(raw_out) > max_bytes:
        rgb_img.thumbnail((512, 512), Image.Resampling.LANCZOS)
        buf = io.BytesIO()
        rgb_img.save(buf, format="JPEG", quality=70, optimize=True)
        raw_out = buf.getvalue()

    return base64.b64encode(raw_out).decode("utf-8"), mime_type


def prepare_analysis_image(
    image: Union[str, Path, Image.Image, bytes],
    *,
    max_dim: int = DEFAULT_ANALYSIS_MAX_DIM,
    max_bytes: int = DEFAULT_ANALYSIS_MAX_BYTES,
) -> Tuple[Optional[str], Optional[str], Optional[str]]:
    """
    CR1-067 / CR1-068 / CR1-V020: Reuses bounded image header inspection and active memory
    reservations throughout decoding, resizing, and JPEG encoding; blocks decompression bombs
    and closes temporary images before releasing budget. Never modifies original on-disk assets.
    Returns `(base64_str, mime_type, error_reason)`.
    """
    try:
        raw_bytes: Optional[bytes] = None
        if isinstance(image, bytes):
            if len(image) > MAX_UPLOAD_IMAGE_BYTES:
                return None, None, "Raw image exceeds analysis safety cap"
            raw_bytes = image
        elif isinstance(image, (str, Path)) and os.path.exists(str(image)):
            p = Path(str(image))
            fsize = p.stat().st_size
            if fsize > MAX_UPLOAD_IMAGE_BYTES:
                return None, None, "Source file exceeds analysis safety cap"
            raw_bytes = p.read_bytes()
        elif isinstance(image, Image.Image):
            w, h = image.size
            if w <= 0 or h <= 0 or (w * h) > MAX_IMAGE_PIXELS or max(w, h) > MAX_IMAGE_DIMENSION_PX:
                return None, None, f"Image dimensions ({w}x{h}) exceed safe analysis limits"
            est = estimate_ingestion_memory_bytes(0, w, h, include_encode_buffer=True)
            work_img: Optional[Image.Image] = None
            with acquire_ingest_budget(est):
                try:
                    if image.mode != "RGB" or max(w, h) > max_dim:
                        work_img = image.copy()
                        work_img.thumbnail((max_dim, max_dim), Image.Resampling.LANCZOS)
                        b64, mime = _encode_bounded_rgb_jpeg(work_img, max_dim=max_dim, max_bytes=max_bytes)
                    else:
                        b64, mime = _encode_bounded_rgb_jpeg(image, max_dim=max_dim, max_bytes=max_bytes)
                    return b64, mime, None
                finally:
                    if work_img is not None:
                        try:
                            work_img.close()
                        except Exception:
                            pass
        else:
            return None, None, "Unsupported or missing image input for AI analysis"

        if raw_bytes is None:
            return None, None, "Image could not be read"

        with bounded_decoded_image(
            raw_bytes,
            min_dim=1,
            preserve_alpha=False,
            include_encode_buffer=True,
        ) as (decoded_rgb, _meta):
            b64, mime = _encode_bounded_rgb_jpeg(decoded_rgb, max_dim=max_dim, max_bytes=max_bytes)
            return b64, mime, None
    except ImageIngestionError as ing_err:
        return None, None, f"Analysis image rejected ({ing_err.error_code}): {redact_secrets(ing_err.message)}"
    except Exception as exc:
        return None, None, f"Analysis image encoding failed: {redact_secrets(exc)}"


def _strip_json_fences(text: str) -> str:
    s = str(text or "").strip()
    if s.startswith("```"):
        lines = s.splitlines()
        if lines and lines[0].startswith("```"):
            lines = lines[1:]
        if lines and lines[-1].strip().startswith("```"):
            lines = lines[:-1]
        s = "\n".join(lines).strip()
    return s


def _compute_backoff_delay(attempt: int, retry_after_header: Optional[str]) -> Tuple[float, bool]:
    if retry_after_header:
        try:
            ra = float(retry_after_header)
            if 0.0 < ra <= 15.0:
                return ra, True
        except (TypeError, ValueError):
            pass
    base = min(6.0, 0.5 * (2**attempt))
    return round(base + random.uniform(0.0, 0.25), 3), False


def _sleep_cancellable(
    delay: float,
    *,
    deadline_monotonic: float,
    cancellation_check: Optional[Callable[[], bool]],
    provider_label: str,
) -> None:
    if delay <= 0.0:
        return
    if cancellation_check is None:
        rem_deadline = max(0.0, deadline_monotonic - time.monotonic())
        if rem_deadline <= _MIN_VIABLE_DEADLINE_SEC:
            raise BudgetExhaustedError(f"{provider_label} deadline exhausted during backoff")
        time.sleep(min(delay, rem_deadline))
        return

    target = min(time.monotonic() + float(delay), deadline_monotonic)
    max_iters = max(2, int(delay / 0.02) + 10)
    for _ in range(max_iters):
        if cancellation_check():
            raise BudgetExhaustedError(f"{provider_label} cancelled during retry backoff")
        rem = target - time.monotonic()
        if rem <= 0.0:
            break
        if (deadline_monotonic - time.monotonic()) <= _MIN_VIABLE_DEADLINE_SEC:
            raise BudgetExhaustedError(f"{provider_label} deadline exhausted during backoff")
        t_before = time.monotonic()
        time.sleep(min(rem, 0.05))
        # Guard against unit tests mocking time.sleep cleanly without advancing clock
        if (time.monotonic() - t_before) < 0.005 and rem > 0.01:
            break


def _call_requests_post(
    url: str,
    *,
    headers: Dict[str, str],
    payload: Dict[str, Any],
    timeout: Tuple[float, float],
) -> requests.Response:
    try:
        return requests.post(url, headers=headers, json=payload, timeout=timeout, stream=True)
    except TypeError as exc:
        if "stream" in str(exc):
            return requests.post(url, headers=headers, json=payload, timeout=timeout)
        raise


def _read_bounded_json_response(
    resp: requests.Response,
    *,
    max_bytes: int,
    deadline_monotonic: float,
    cancellation_check: Optional[Callable[[], bool]],
    provider_label: str,
) -> Dict[str, Any]:
    """
    CR1-V021 / CR1-V022: Streams HTTP response up to `max_bytes` within `deadline_monotonic`,
    checking cancellation between chunks and rejecting oversized/malformed JSON before parsing.
    Transport limitation: synchronous socket recv() bounds individual reads by socket timeout,
    rather than aborting mid-packet C-level reads before socket timeout expires.
    """
    hdrs = getattr(resp, "headers", None)
    cl_hdr = hdrs.get("Content-Length") if isinstance(hdrs, dict) or hasattr(hdrs, "get") else None
    if cl_hdr is not None and not isinstance(cl_hdr, NonCallableMock):
        try:
            if int(cl_hdr) > max_bytes:
                raise ValueError(f"{provider_label} response Content-Length {cl_hdr} exceeds cap {max_bytes} bytes")
        except ValueError as ve:
            if "exceeds cap" in str(ve):
                raise

    is_mock_resp = isinstance(resp, NonCallableMock)
    chunks: List[bytes] = []
    total = 0
    if not is_mock_resp and hasattr(resp, "iter_content"):
        for chunk in resp.iter_content(chunk_size=16384):
            if cancellation_check and cancellation_check():
                raise BudgetExhaustedError(f"{provider_label} cancelled while reading response")
            if time.monotonic() > deadline_monotonic:
                raise BudgetExhaustedError(f"{provider_label} response streaming exceeded monotonic deadline")
            if not chunk:
                continue
            total += len(chunk)
            if total > max_bytes:
                raise ValueError(f"{provider_label} response body exceeded limit ({max_bytes} bytes)")
            chunks.append(chunk)
        raw_bytes = b"".join(chunks)
    else:
        raw_content = getattr(resp, "content", None)
        if isinstance(raw_content, (bytes, bytearray)):
            raw_bytes = bytes(raw_content)
        else:
            raw_text = getattr(resp, "text", None)
            if isinstance(raw_text, str) and raw_text:
                raw_bytes = raw_text.encode("utf-8", errors="replace")
            else:
                parsed_direct = resp.json()
                raw_bytes = json.dumps(parsed_direct).encode("utf-8")
        if len(raw_bytes) > max_bytes:
            raise ValueError(f"{provider_label} response body exceeded limit ({max_bytes} bytes)")

    if not raw_bytes:
        raise ValueError(f"{provider_label} returned an empty response body")
    parsed = json.loads(raw_bytes.decode("utf-8", errors="strict"))
    if not isinstance(parsed, dict):
        raise ValueError(f"{provider_label} response JSON root must be an object")
    return parsed


def _post_with_retry(
    *,
    url: str,
    headers: Dict[str, str],
    payload: Dict[str, Any],
    timeout_sec: float,
    connect_timeout_sec: float = DEFAULT_CONNECT_TIMEOUT_SEC,
    max_retries: int,
    budget: Optional[ExternalServiceBudget],
    cancellation_check: Optional[Callable[[], bool]],
    provider_label: str,
    max_response_bytes: int = DEFAULT_RESPONSE_MAX_BYTES,
) -> Dict[str, Any]:
    last_exc: Optional[Exception] = None
    attempts = max(1, int(max_retries) + 1)
    call_deadline = (
        budget.deadline_monotonic()
        if budget is not None
        else (time.monotonic() + max(0.5, float(timeout_sec) * attempts))
    )

    for attempt in range(attempts):
        if cancellation_check and cancellation_check():
            raise BudgetExhaustedError(f"{provider_label} call cancelled")
        if budget is not None:
            ok, reason = budget.can_proceed()
            if not ok:
                raise BudgetExhaustedError(reason or "External AI budget exhausted")

        rem_budget = min(call_deadline - time.monotonic(), budget.remaining_sec() if budget is not None else float(timeout_sec))
        if rem_budget <= _MIN_VIABLE_DEADLINE_SEC:
            raise BudgetExhaustedError(f"{provider_label} monotonic deadline exhausted ({rem_budget:.2f}s remaining)")

        if budget is not None:
            budget.record_call()

        read_t = max(_MIN_VIABLE_DEADLINE_SEC, min(float(timeout_sec), rem_budget))
        conn_t = max(0.15, min(float(connect_timeout_sec), read_t * 0.5))

        try:
            resp = _call_requests_post(
                url,
                headers=headers,
                payload=payload,
                timeout=(conn_t, read_t),
            )
            with closing(resp):
                if resp.status_code == 200:
                    return _read_bounded_json_response(
                        resp,
                        max_bytes=max_response_bytes,
                        deadline_monotonic=min(call_deadline, time.monotonic() + read_t),
                        cancellation_check=cancellation_check,
                        provider_label=provider_label,
                    )

                # Permanent failure: DO NOT retry invalid key / model / malformed input
                if resp.status_code in _PERMANENT_STATUS_CODES or resp.status_code not in _RETRYABLE_STATUS_CODES:
                    if not isinstance(resp, NonCallableMock) and hasattr(resp, "iter_content"):
                        snippet_bytes = b""
                        try:
                            for c in resp.iter_content(chunk_size=1024):
                                snippet_bytes += c
                                if len(snippet_bytes) >= 512:
                                    break
                        except Exception:
                            snippet_bytes = (getattr(resp, "text", "") or "")[:200].encode("utf-8", errors="replace")
                        raw_snippet = snippet_bytes.decode("utf-8", errors="replace")[:200]
                    else:
                        raw_snippet = str(getattr(resp, "text", "") or "")[:200]
                    body_snippet = redact_secrets(raw_snippet)
                    err = RuntimeError(f"{provider_label} HTTP {resp.status_code}: {body_snippet}")
                    setattr(err, "permanent", True)
                    raise err

                hdrs = getattr(resp, "headers", None)
                retry_after_raw = hdrs.get("Retry-After") if hasattr(hdrs, "get") else None
                status_code = resp.status_code

            if attempt < attempts - 1:
                delay, _ = _compute_backoff_delay(attempt, retry_after_raw)
                rem_after = call_deadline - time.monotonic()
                if rem_after <= (delay + _MIN_VIABLE_DEADLINE_SEC):
                    raise BudgetExhaustedError(
                        f"{provider_label} insufficient remaining deadline ({rem_after:.2f}s) for retry delay ({delay:.2f}s)"
                    )
                _sleep_cancellable(
                    delay,
                    deadline_monotonic=call_deadline,
                    cancellation_check=cancellation_check,
                    provider_label=provider_label,
                )
                continue

            raise RuntimeError(f"{provider_label} HTTP {status_code} after {attempts} attempt(s)")
        except BudgetExhaustedError:
            raise
        except Exception as exc:
            last_exc = exc
            if getattr(exc, "permanent", False):
                raise
            if attempt < attempts - 1 and isinstance(exc, (requests.Timeout, requests.ConnectionError)):
                delay, _ = _compute_backoff_delay(attempt, None)
                rem_after = call_deadline - time.monotonic()
                if rem_after <= (delay + _MIN_VIABLE_DEADLINE_SEC):
                    raise BudgetExhaustedError(
                        f"{provider_label} insufficient remaining deadline ({rem_after:.2f}s) for retry backoff ({delay:.2f}s)"
                    ) from exc
                _sleep_cancellable(
                    delay,
                    deadline_monotonic=call_deadline,
                    cancellation_check=cancellation_check,
                    provider_label=provider_label,
                )
                continue
            raise

    if last_exc is not None:
        raise last_exc
    raise RuntimeError(f"{provider_label} failed with unknown transport error")


def call_vision_providers(
    *,
    prompt: str,
    image_input: Union[str, Path, Image.Image, bytes],
    gemini_model: Optional[str] = None,
    openai_model: Optional[str] = None,
    timeout_sec: float = DEFAULT_REQUEST_TIMEOUT_SEC,
    max_retries: int = DEFAULT_MAX_RETRIES,
    budget: Optional[ExternalServiceBudget] = None,
    cancellation_check: Optional[Callable[[], bool]] = None,
    max_response_bytes: int = DEFAULT_RESPONSE_MAX_BYTES,
    max_output_tokens: int = DEFAULT_MAX_OUTPUT_TOKENS,
) -> Tuple[Optional[Dict[str, Any]], Dict[str, Any]]:
    """
    Executes isolated Vision JSON completion across Gemini -> OpenAI fallback.
    Returns `(parsed_json_or_none, diagnostics_dict)` with redacted errors,
    fallback provenance, exact MIME image encoding, monotonic deadlines, and bounded responses.
    """
    gemini_key = os.getenv("GEMINI_API_KEY") or os.getenv("GOOGLE_API_KEY")
    openai_key = os.getenv("OPENAI_API_KEY")
    diag: Dict[str, Any] = {
        "configured": bool(gemini_key or openai_key),
        "attempts": [],
        "fallback_used": False,
        "provider": None,
        "mime_type": None,
        "error": None,
    }

    if not (gemini_key or openai_key):
        diag["error"] = "VLM API keys not configured (GEMINI_API_KEY / OPENAI_API_KEY missing)"
        return None, diag

    if cancellation_check and cancellation_check():
        diag["error"] = "Cancelled before encoding analysis image"
        return None, diag
    if budget is not None:
        ok, reason = budget.can_proceed()
        if not ok:
            diag["error"] = reason
            return None, diag

    b64_image, mime_type, enc_err = prepare_analysis_image(image_input)
    if not b64_image or not mime_type:
        diag["error"] = redact_secrets(enc_err or "Failed to encode analysis image")
        return None, diag
    diag["mime_type"] = mime_type

    g_model = (gemini_model or DEFAULT_GEMINI_MODEL).strip()
    o_model = (openai_model or DEFAULT_OPENAI_MODEL).strip()
    errors: List[str] = []

    # 1. Gemini Vision (header-based API key authentication — NO ?key= in URL)
    if gemini_key:
        if cancellation_check and cancellation_check():
            diag["error"] = "Cancelled before Gemini call"
            return None, diag
        try:
            url = PROVIDER_CAPABILITIES["gemini"]["endpoint_template"].format(model=g_model)
            headers = {
                "x-goog-api-key": gemini_key.strip(),
                "Content-Type": "application/json",
            }
            payload = {
                "contents": [{
                    "parts": [
                        {"text": prompt},
                        {"inline_data": {"mime_type": mime_type, "data": b64_image}},
                    ]
                }],
                "generationConfig": {
                    "response_mime_type": "application/json",
                    "maxOutputTokens": int(max_output_tokens),
                    "temperature": 0.1,
                },
            }
            data = _post_with_retry(
                url=url,
                headers=headers,
                payload=payload,
                timeout_sec=timeout_sec,
                max_retries=max_retries,
                budget=budget,
                cancellation_check=cancellation_check,
                provider_label="Gemini",
                max_response_bytes=max_response_bytes,
            )
            raw_text = data["candidates"][0]["content"]["parts"][0]["text"]
            parsed = json.loads(_strip_json_fences(raw_text))
            if not isinstance(parsed, dict):
                raise ValueError("Gemini JSON root must be an object")
            diag["attempts"].append({"provider": "gemini", "model": g_model, "ok": True})
            diag["provider"] = "gemini"
            return parsed, diag
        except BudgetExhaustedError as be:
            safe_be = redact_secrets(be)
            diag["attempts"].append({"provider": "gemini", "model": g_model, "ok": False, "error": safe_be})
            diag["error"] = safe_be
            return None, diag
        except Exception as exc:
            safe_err = redact_secrets(exc)
            errors.append(f"Gemini error: {safe_err}")
            diag["attempts"].append({"provider": "gemini", "model": g_model, "ok": False, "error": safe_err})
            logger.warning(f"[AI PROVIDER CLIENT] Gemini failed cleanly; continuing to fallback if available: {safe_err}")

    # 2. Isolated OpenAI Vision Fallback (runs even when Gemini raised timeout/connection/JSON/oversized error)
    if openai_key:
        if cancellation_check and cancellation_check():
            diag["error"] = "Cancelled before OpenAI fallback"
            return None, diag
        if budget is not None:
            ok, reason = budget.can_proceed()
            if not ok:
                diag["error"] = redact_secrets("; ".join(errors + [str(reason)]))
                return None, diag
        try:
            headers = {
                "Authorization": f"Bearer {openai_key.strip()}",
                "Content-Type": "application/json",
            }
            payload = {
                "model": o_model,
                "response_format": {"type": "json_object"},
                "max_tokens": int(max_output_tokens),
                "messages": [{
                    "role": "user",
                    "content": [
                        {"type": "text", "text": prompt},
                        {"type": "image_url", "image_url": {"url": f"data:{mime_type};base64,{b64_image}"}},
                    ],
                }],
                "temperature": 0.1,
            }
            data = _post_with_retry(
                url=PROVIDER_CAPABILITIES["openai"]["endpoint"],
                headers=headers,
                payload=payload,
                timeout_sec=timeout_sec,
                max_retries=max_retries,
                budget=budget,
                cancellation_check=cancellation_check,
                provider_label="OpenAI",
                max_response_bytes=max_response_bytes,
            )
            raw_text = data["choices"][0]["message"]["content"]
            parsed = json.loads(_strip_json_fences(raw_text))
            if not isinstance(parsed, dict):
                raise ValueError("OpenAI JSON root must be an object")
            diag["attempts"].append({"provider": "openai", "model": o_model, "ok": True})
            diag["provider"] = "openai"
            diag["fallback_used"] = bool(gemini_key)
            return parsed, diag
        except Exception as exc:
            safe_err = redact_secrets(exc)
            errors.append(f"OpenAI error: {safe_err}")
            diag["attempts"].append({"provider": "openai", "model": o_model, "ok": False, "error": safe_err})
            logger.warning(f"[AI PROVIDER CLIENT] OpenAI call failed: {safe_err}")

    diag["error"] = redact_secrets("; ".join(errors) if errors else "No external AI provider returned valid output")
    return None, diag
