"""Persist validation results, heading bindings and hand-off progress."""

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping

from loguru import logger

from pdf2epub.validation_receipts import build_input_snapshot
from pdf2epub.workflow_contracts import (
    atomic_write_json,
    markdown_validation_schema_version,
)


def _persist_full_validation_report(
    output_dir: Path,
    task: str,
    report: dict,
    *,
    config_path: Path | None = None,
) -> None:
    """Persist the final report after all book-level gates were evaluated."""
    if task in {"polish", "translate"} and config_path is not None:
        report["build_inputs"] = build_input_snapshot(
            output_dir,
            config_path,
            translated=task == "translate",
        )
    atomic_write_json(Path(output_dir) / f"{task}_validation.json", report)
    _sync_subagent_manifest_progress(output_dir, task, report)


def _sync_subagent_manifest_progress(
    output_dir: Path,
    task: str,
    report: Mapping[str, Any],
) -> None:
    """Reconcile parent hand-off progress after a full validation run."""
    manifest_path = Path(output_dir) / f"{task}_subagent_manifest.json"
    if not manifest_path.is_file() or report.get("scope") != "full":
        return
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError):
        return
    if not isinstance(manifest, dict):
        return
    files = [str(name) for name in manifest.get("files", [])]
    valid = {str(name) for name in report.get("valid_files", [])}
    manifest["completed_files"] = [name for name in files if name in valid]
    manifest["pending_files"] = [name for name in files if name not in valid]
    pending = set(manifest["pending_files"])
    if isinstance(manifest.get("pending_reasons"), dict):
        from pdf2epub.markdown_handoff_resume import pending_reason_counts

        pruned_reasons = {
            str(key): value
            for key, value in manifest["pending_reasons"].items()
            if str(key) in pending
        }
        manifest["pending_reasons"] = pruned_reasons
        manifest["pending_reason_counts"] = pending_reason_counts(pruned_reasons)
    for key in ("batch_queue", "worker_queue", "worker_handoffs", "batch_handoffs"):
        items = manifest.get(key)
        if not isinstance(items, list):
            continue
        for item in items:
            if not isinstance(item, dict):
                continue
            assigned = {
                str(name)
                for name in (item.get("files") or item.get("assigned_files") or [])
            }
            if not assigned:
                continue
            if assigned <= valid:
                item["status"] = "completed"
                if "dispatch_status" in item:
                    item["dispatch_status"] = "completed"
            elif assigned & pending:
                item["status"] = "pending"
    atomic_write_json(manifest_path, manifest)


def _aggregate_toc_heading_bindings(
    output_dir: Path,
    report: Mapping[str, Any],
    *,
    force_full_final: bool = False,
) -> dict:
    """Aggregate the scoped TOC heading gate without deferring it.

    Each single-file ``translate-validate`` already checks that file's own
    visible TOC headings.  The book-level run must summarise those same gates
    instead of raising every missing heading only at the moment the last file
    lands: it checks every currently validated file and reports the others as
    pending, not as binding errors.
    """
    from pdf2epub.toc_translation_workflow import validate_toc_heading_bindings

    if force_full_final:
        return validate_toc_heading_bindings(output_dir)
    valid_files = [
        str(name) for name in (report.get("valid_files") or []) if str(name).strip()
    ]
    if not valid_files:
        return {
            "valid": True,
            "skipped": True,
            "reason": "no validated translated files yet",
            "pending_files": list(report.get("missing", []) or []),
        }
    heading_report = validate_toc_heading_bindings(
        output_dir, only_files=valid_files
    )
    pending = [
        str(name)
        for name in (report.get("missing") or [])
        if str(name) not in set(valid_files)
    ]
    if pending:
        heading_report["pending_files"] = pending
    return heading_report


def _apply_local_toc_heading_binding(
    output_dir: Path,
    report: dict,
    selected_file: str,
    *,
    target_dir: Path | None = None,
) -> dict:
    """Apply the scoped TOC heading gate to a single-file validation report."""
    from pdf2epub.toc_translation_workflow import validate_toc_heading_bindings

    heading_report = validate_toc_heading_bindings(
        output_dir, only_files=[selected_file], target_dir=target_dir
    )
    report["toc_heading_bindings_local"] = heading_report
    if heading_report.get("valid", True):
        return heading_report
    report["all_passed"] = False
    valid_files = report.get("valid_files")
    if isinstance(valid_files, list) and selected_file in valid_files:
        valid_files.remove(selected_file)
    reason = "; ".join(str(error) for error in heading_report.get("errors", [])) or (
        "local TOC heading binding failed"
    )
    retry_required = report.setdefault("retry_required", [])
    retry_required.append(
        {
            "file": selected_file,
            "kind": "toc_heading_binding",
            "action": "retry_subagent",
            "reason": reason,
        }
    )
    report["retry_required_files"] = sorted(
        {
            str(item["file"])
            for item in retry_required
            if isinstance(item, dict) and item.get("file")
        }
    )
    logger.error(f"TOC heading binding failed for {selected_file}: {reason}")
    return heading_report


def _persist_file_validation_checkpoint(output_dir: Path, report: dict, task: str) -> None:
    """Merge a single-file result into the resumable checkpoint ledger."""
    path = Path(output_dir) / f"{task}_file_validation.json"
    existing: dict = {}
    if path.is_file():
        try:
            loaded = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                existing = loaded
        except (OSError, json.JSONDecodeError):
            existing = {}
    records = existing.get("files", {})
    if not isinstance(records, dict):
        records = {}
    for name in report.get("files_checked", []):
        manifest_path = Path(output_dir) / f"{task}_subagent_manifest.json"
        try:
            manifest_value = json.loads(manifest_path.read_text(encoding="utf-8"))
        except (OSError, UnicodeError, json.JSONDecodeError):
            manifest_value = {}
        dynamic_context_hash = (
            (manifest_value.get("unit_context_sha256", {}) or {}).get(name)
            if (manifest_value.get("dynamic_terminology", {}) or {}).get("enabled") is True
            else None
        )
        records[name] = {
            "schema_version": markdown_validation_schema_version(task),
            "valid": name in report.get("valid_files", [])
            and not report.get("missing"),
            "source_sha256": report.get("source_sha256", {}).get(name),
            "target_sha256": report.get("target_sha256", {}).get(name),
            "file_role": report.get("file_roles", {}).get(name),
            "file_role_source": report.get("file_role_sources", {}).get(name),
            "resume_context": report.get("resume_contexts", {}).get(name),
            "polish_footnote_semantic_review": report.get("polish_footnote_semantic_reviews", {}).get(name),
            "polish_footnote_semantic_review_sha256": (
                report.get("polish_footnote_semantic_reviews", {}).get(name, {}).get("sidecar_sha256")
                if isinstance(report.get("polish_footnote_semantic_reviews", {}).get(name), dict)
                else None
            ),
            **({"dynamic_unit_context_sha256": dynamic_context_hash} if dynamic_context_hash else {}),
            "validated_at": datetime.now(timezone.utc).isoformat(),
            "invalid": [
                item for item in report.get("invalid", []) if item.get("file") == name
            ],
            "safety_blocked": name in report.get("safety_blocked", []),
            "target_language_blocked": name in report.get(
                "target_language_blocked", []
            ),
            "target_language_audit": report.get(
                "target_language_audits", {}
            ).get(name),
            "review_required": [
                item
                for item in report.get("review_required", [])
                if item.get("file") == name
            ],
            "retry_required": [
                item
                for item in report.get("retry_required", [])
                if item.get("file") == name
            ],
            "human_review_required": [
                item
                for item in report.get("human_review_required", [])
                if item.get("file") == name
            ],
            "review_warnings_acknowledged": bool(
                report.get("review_warnings_acknowledged")
                and any(
                    item.get("file") == name
                    for item in report.get("review_required", [])
                )
            ),
        }
    atomic_write_json(
        path,
        {
            "schema_version": markdown_validation_schema_version(task),
            "task": task,
            "scope": "file-checkpoints",
            "files": records,
        },
    )
    if task in {"translate", "polish"}:
        # The translate file path applies its local TOC binding after the
        # validator's persistence hook. Reconcile again here so that local
        # failures cannot leave an older full receipt current.
        from pdf2epub.markdown_validation_persistence import _sync_partial_into_full_report

        _sync_partial_into_full_report(Path(output_dir), report)
