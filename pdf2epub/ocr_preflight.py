"""Estimate secondary OCR cost and enforce configured time budgets."""

from pathlib import Path
from typing import Any, Dict

from .ocr_consensus import (
    secondary_backend_name,
    secondary_ocr_enabled,
)
from .workflow_contracts import atomic_write_json

SECONDARY_PREFLIGHT_SCHEMA_VERSION = 1
DEFAULT_SECONDARY_MAX_ESTIMATED_SECONDS = 60 * 60
DEFAULT_SECONDARY_ESTIMATED_SECONDS_PER_PAGE = 2.0


def _secondary_ocr_config(config: Dict[str, Any], backend: str) -> Dict[str, Any]:
    ocr_config = config.get("ocr", {}) if isinstance(config, dict) else {}
    backends = ocr_config.get("backends", {}) if isinstance(ocr_config, dict) else {}
    settings = backends.get(backend, {}) if isinstance(backends, dict) else {}
    return settings if isinstance(settings, dict) else {}


def _secondary_performance_config(
    config: Dict[str, Any], backend: str
) -> Dict[str, Any]:
    """Return the explicit, non-secret secondary OCR performance policy."""
    ocr_config = config.get("ocr", {}) if isinstance(config, dict) else {}
    secondary = ocr_config.get("secondary", {}) if isinstance(ocr_config, dict) else {}
    backend_settings = _secondary_ocr_config(config, backend)
    policy = secondary.get("performance", {}) if isinstance(secondary, dict) else {}
    backend_policy = (
        backend_settings.get("performance", {})
        if isinstance(backend_settings, dict)
        else {}
    )
    merged: Dict[str, Any] = {}
    if isinstance(policy, dict):
        merged.update(policy)
    if isinstance(backend_policy, dict):
        merged.update(backend_policy)
    return merged


def _positive_float(value: Any, default: float) -> float:
    try:
        parsed = float(value)
    except (TypeError, ValueError):
        return default
    return parsed if parsed > 0 else default


def preflight_secondary_ocr(
    output_dir: Path,
    total_pages: int,
    config: Dict[str, Any],
    *,
    allow_slow: bool = False,
) -> Dict[str, Any]:
    """Check secondary OCR policy before any primary page worker starts.

    This check intentionally does not initialize a model. It records a
    conservative runtime estimate before the primary OCR spends time producing
    page output.
    """
    backend = secondary_backend_name(config)
    if secondary_ocr_enabled(config) and not backend:
        report = {
            "schema_version": SECONDARY_PREFLIGHT_SCHEMA_VERSION,
            "status": "blocked",
            "evidence_mode": "two_ocr",
            "total_pages": int(total_pages),
            "reason": "missing_secondary_backend",
            "error": "ocr.secondary.enabled is true but ocr.secondary.backend is missing",
        }
        atomic_write_json(output_dir / "ocr_secondary_preflight.json", report)
        raise ValueError(report["error"])
    if not backend:
        report = {
            "schema_version": SECONDARY_PREFLIGHT_SCHEMA_VERSION,
            "status": "disabled",
            "evidence_mode": "single_ocr",
            "total_pages": int(total_pages),
            "estimated_seconds": 0.0,
            "requires_confirmation": False,
        }
        atomic_write_json(output_dir / "ocr_secondary_preflight.json", report)
        return report

    backend_settings = _secondary_ocr_config(config, backend)
    policy = _secondary_performance_config(config, backend)
    report: Dict[str, Any] = {
        "schema_version": SECONDARY_PREFLIGHT_SCHEMA_VERSION,
        "status": "ready",
        "evidence_mode": "two_ocr",
        "backend": backend,
        "total_pages": int(total_pages),
        "policy": "abort_until_explicit_confirmation",
        "requires_confirmation": False,
    }

    seconds_per_page = _positive_float(
        policy.get("estimated_seconds_per_page"),
        DEFAULT_SECONDARY_ESTIMATED_SECONDS_PER_PAGE,
    )
    max_estimated_seconds = _positive_float(
        policy.get("max_estimated_seconds", DEFAULT_SECONDARY_MAX_ESTIMATED_SECONDS),
        DEFAULT_SECONDARY_MAX_ESTIMATED_SECONDS,
    )
    try:
        workers = max(1, int(backend_settings.get("max_workers", 1)))
    except (TypeError, ValueError):
        workers = 1
    estimated_seconds = float(total_pages) * seconds_per_page / workers
    report.update(
        {
            "worker_count": workers,
            "estimated_seconds_per_page": seconds_per_page,
            "max_estimated_seconds": max_estimated_seconds,
            "estimated_seconds": round(estimated_seconds, 2),
            "estimated_hours": round(estimated_seconds / 3600.0, 3),
        }
    )
    if estimated_seconds > max_estimated_seconds and not allow_slow:
        report.update(
            {
                "status": "confirmation_required",
                "requires_confirmation": True,
                "reason": "estimated_runtime_exceeds_limit",
                "error": (
                    f"Estimated secondary OCR time is {estimated_seconds / 3600.0:.2f}h, "
                    f"above the configured limit of {max_estimated_seconds / 3600.0:.2f}h. "
                    "Rerun with --allow-slow-secondary only after accepting the cost, "
                    "or disable ocr.secondary and rerun as single OCR."
                ),
            }
        )
        atomic_write_json(output_dir / "ocr_secondary_preflight.json", report)
        raise RuntimeError(
            f"Secondary OCR preflight requires confirmation: {report['error']} "
            "See ocr_secondary_preflight.json."
        )
    if estimated_seconds > max_estimated_seconds:
        report.update(
            {
                "status": "allowed_with_confirmation",
                "requires_confirmation": True,
                "reason": "estimated_runtime_exceeds_limit_but_was_explicitly_allowed",
            }
        )
    atomic_write_json(output_dir / "ocr_secondary_preflight.json", report)
    return report
