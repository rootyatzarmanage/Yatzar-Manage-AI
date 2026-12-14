"""
Yatzar Structured Logging, Secret Redaction & Correlation Context (CR1-061, CR1-076, CR1-077)
===========================================================================================
- Redacts API credentials (Gemini `AIza...`, OpenAI `sk-...`, Bearer tokens, `?key=...`,
  and active env secrets) across logs, exception strings, diagnostics, and API errors.
- Truncates massive `data:image/...;base64,...` strings from log records.
- Provides context-bound structured fields (`pid`, `job_id`, `workload`) and bounded log rotation.
"""

from __future__ import annotations

import contextvars
import logging
import os
import re
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Optional

_CURRENT_JOB_ID: contextvars.ContextVar[str] = contextvars.ContextVar("yatzar_job_id", default="-")
_CURRENT_WORKLOAD: contextvars.ContextVar[str] = contextvars.ContextVar("yatzar_workload", default="-")

_ENV_SECRET_NAMES = (
    "GEMINI_API_KEY",
    "GOOGLE_API_KEY",
    "OPENAI_API_KEY",
    "HF_TOKEN",
    "HUGGINGFACE_HUB_TOKEN",
)

_SECRET_PATTERNS = (
    (re.compile(r"([?&](?:key|api_key|token|access_token)=)[^&\s'\"]+", re.IGNORECASE), r"\1[REDACTED]"),
    (re.compile(r"(Bearer\s+)[A-Za-z0-9._\-]{8,}", re.IGNORECASE), r"\1[REDACTED]"),
    (re.compile(r"(x-goog-api-key['\"]?\s*[:=]\s*['\"]?)[^'\"\s,}]+", re.IGNORECASE), r"\1[REDACTED]"),
    (re.compile(r"\bAIza[0-9A-Za-z\-_]{20,}\b"), "[REDACTED_GEMINI_KEY]"),
    (re.compile(r"\bsk-(?:proj-|svcacct-)?[A-Za-z0-9\-_]{16,}\b"), "[REDACTED_OPENAI_KEY]"),
    (re.compile(r"(data:image/[a-zA-Z0-9.+-]+;base64,)[A-Za-z0-9+/=\s]{64,}", re.IGNORECASE), r"\1[BASE64_OMITTED]"),
)

_CONFIGURED_LOCK = False


def redact_secrets(text: object) -> str:
    """Scrubs API keys, bearer headers, query keys, and huge base64 blobs from any string."""
    s = "" if text is None else str(text)
    if not s:
        return s

    for var_name in _ENV_SECRET_NAMES:
        val = os.environ.get(var_name)
        if val and len(val.strip()) >= 8 and val.strip() in s:
            s = s.replace(val.strip(), "[REDACTED]")

    for pattern, repl in _SECRET_PATTERNS:
        s = pattern.sub(repl, s)
    return s


class SecretRedactingFilter(logging.Filter):
    """Injects structured context fields and scrubs secrets from all emitted log lines."""

    def filter(self, record: logging.LogRecord) -> bool:
        record.pid = os.getpid()
        if not hasattr(record, "job_id"):
            record.job_id = _CURRENT_JOB_ID.get()
        if not hasattr(record, "workload"):
            record.workload = _CURRENT_WORKLOAD.get()

        try:
            rendered = record.getMessage()
        except Exception:
            rendered = str(record.msg)
        redacted = redact_secrets(rendered)
        if redacted != rendered or record.args:
            record.msg = redacted
            record.args = ()
        return True


def configure_structured_logging(
    log_dir: Optional[Path] = None,
    level: int = logging.INFO,
) -> Path:
    """
    Configures root logging with secret redaction, structured context fields,
    and bounded file rotation (5 MB x 3 backups). Safe to call multiple times.
    """
    global _CONFIGURED_LOCK
    backend_dir = Path(__file__).resolve().parent.parent
    target_dir = Path(log_dir) if log_dir else (backend_dir / "cache" / "logs")
    target_dir.mkdir(parents=True, exist_ok=True)
    log_file = target_dir / "yatzar_backend.log"

    root = logging.getLogger()
    root.setLevel(level)

    fmt = logging.Formatter(
        "%(asctime)sZ | %(levelname)s | pid=%(process)d | job=%(job_id)s | wl=%(workload)s | %(name)s | %(message)s",
        datefmt="%Y-%m-%dT%H:%M:%S",
    )
    sec_filter = SecretRedactingFilter()

    if not _CONFIGURED_LOCK:
        _CONFIGURED_LOCK = True
        if not root.handlers:
            stream_h = logging.StreamHandler()
            stream_h.setFormatter(fmt)
            stream_h.addFilter(sec_filter)
            root.addHandler(stream_h)
        else:
            for h in root.handlers:
                h.addFilter(sec_filter)
                h.setFormatter(fmt)

        has_rotating = any(isinstance(h, RotatingFileHandler) for h in root.handlers)
        if not has_rotating:
            file_h = RotatingFileHandler(
                str(log_file),
                maxBytes=5 * 1024 * 1024,
                backupCount=3,
                encoding="utf-8",
            )
            file_h.setFormatter(fmt)
            file_h.addFilter(sec_filter)
            root.addHandler(file_h)

    return log_file
