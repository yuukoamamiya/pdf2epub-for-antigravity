"""Shared read-only package checks and workflow stage dependencies."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Mapping

from pdf2epub.utils.input_paths import ebook_sources, same_file_path
from pdf2epub.workflow_contracts import sha256_file


def _read_json(path: Path) -> dict[str, Any]:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError):
        return {}
    return value if isinstance(value, dict) else {}


def _status_record(
    name: str,
    command: str,
    status: str,
    detail: str,
    *,
    pending_files: list[str] | None = None,
    blocked_by: list[str] | None = None,
) -> dict[str, Any]:
    record: dict[str, Any] = {
        "name": name,
        "command": command,
        "status": status,
        "detail": detail,
    }
    if pending_files:
        record["pending_files"] = sorted(set(pending_files))
    if blocked_by:
        record["blocked_by"] = blocked_by
    return record


def _file_list(directory: Path, suffix: str = ".md") -> list[Path]:
    return sorted(path for path in directory.glob(f"*{suffix}") if path.is_file())


def _source_sha256(path: Path) -> str | None:
    try:
        return sha256_file(path)
    except OSError:
        return None


def _append_proofreading(stages, output_dir, config, config_path):
    from pdf2epub.proofreading import Options
    from pdf2epub.proofreading.service import Review

    if not Options.read(config).enabled:
        return
    try:
        summary = Review(output_dir, config, config_path).status()
    except ValueError as exc:
        summary = {"status": "blocked", "error": str(exc)}
    state = summary["status"]
    command = {
        "pending": "proofread-run --resume",
        "not_prepared": "proofread-prepare --resume",
        "validation_required": "proofread-validate",
    }.get(state, "proofread-status --json")
    status = "passed" if state == "passed" else "blocked" if state in {
        "blocked", "human_review_required", "revision_required"
    } else "pending"
    detail = summary.get("error", state)
    advisory_count = len(summary.get("advisory") or {})
    if advisory_count:
        detail += f" ({advisory_count} advisory file(s); see proofreading/editorial-notes.md)"
    if state in {"human_review_required", "revision_required"}:
        detail += " - run proofread-validate --json and review the reported files"
    record = _status_record("proofreading", command, status, detail, pending_files=summary.get("pending_files"))
    record["review"] = summary
    stages.append(record)


def _package_stage(
    output_dir: Path,
    epub_files: list[Path],
    *,
    command: str,
    kinds: tuple[str, ...],
    config: Mapping[str, Any] | None = None,
    config_path: Path | None = None,
) -> dict[str, Any]:
    """Report every pipeline-required EPUB target against its own receipt."""
    from pdf2epub.build_receipt import receipt_path, receipt_status

    receipt_file = receipt_path(output_dir)
    try:
        receipt = json.loads(receipt_file.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError):
        receipt = {}
    builds = receipt.get("builds") if isinstance(receipt, Mapping) else None
    builds = builds if isinstance(builds, Mapping) else {}
    ebook = any(kind in {"html-translated", "novel-translated"} for kind in kinds)
    if ebook:
        sources = ebook_sources(output_dir, config or {}, config_path)
        epub_files = [p for p in epub_files if not any(same_file_path(p, src) for src in sources)]
    target_states: list[dict[str, Any]] = []
    for kind in kinds:
        entry = builds.get(kind)
        relative = str(entry.get("epub") or "") if isinstance(entry, Mapping) else ""
        state, detail = receipt_status(output_dir, kind, config=config, config_path=config_path)
        if ebook and state == "current":
            external = entry.get("external_epub_path")
            artifact = Path(external) if isinstance(external, str) and external.strip() else output_dir / relative
            if any(same_file_path(artifact, src) for src in sources):
                state, detail = "stale", "build receipt points to a source EPUB"
        if state == "missing":
            # A receiptless directory may contain old EPUBs, but their language
            # cannot be inferred from names. A receipt that omits this kind is
            # an explicitly missing target, not a legacy artifact.
            if not receipt_file.exists() and epub_files:
                state = "legacy"
                detail = "legacy EPUB artifact(s) present; target attribution unknown"
            else:
                state = "pending"
                detail = f"{kind} EPUB has no build receipt"
        target_states.append({
            "kind": kind,
            "status": state,
            "artifact": relative if relative else None,
            "detail": detail,
        })
        outcome = entry.get("metadata_enrichment_outcome") if isinstance(entry, Mapping) else None
        if isinstance(outcome, Mapping) and outcome.get("status") == "fallback":
            target_states[-1]["detail"] += "; metadata enrichment failed safely and original package metadata was preserved"
            if config and str((config.get("metadata_enrichment") or {}).get("mode", "auto")) == "required":
                target_states[-1]["status"] = "stale"

    statuses = [item["status"] for item in target_states]
    if "stale" in statuses:
        aggregate = "stale"
    elif "pending" in statuses:
        aggregate = "pending"
    elif "legacy" in statuses:
        # Preserve the existing PDF compatibility path. Imported books need
        # a receipt to distinguish a translated artifact from a source copy.
        aggregate = "stale" if ebook else "passed"
    else:
        aggregate = "passed"
    summary = "; ".join(
        f"{item['kind']}: {item['status']}"
        + (f" ({item['artifact']})" if item["artifact"] else "")
        + f"; {item['detail']}"
        for item in target_states
    ) or "no package target is required"
    if "legacy" in statuses:
        summary = "legacy artifact without a build receipt; target attribution unknown; " + summary
    record = _status_record("package", command, aggregate, summary)
    record["targets"] = target_states
    return record


def _metadata_enrichment_status(output_dir: Path, config: Mapping[str, Any], *, config_path: Path | None = None) -> dict[str, Any]:
    try:
        from pdf2epub.metadata_enrichment.service import enrichment_status
        return enrichment_status(output_dir, config, config_path=config_path)
    except (ImportError, OSError, TypeError, ValueError):
        return {}


def _metadata_build_outcome(output_dir: Path, kind: str) -> dict[str, Any]:
    receipt = _read_json(output_dir / "epub_build_receipt.json")
    builds = receipt.get("builds") if isinstance(receipt.get("builds"), Mapping) else {}
    entry = builds.get(kind) if isinstance(builds, Mapping) else None
    outcome = entry.get("metadata_enrichment_outcome") if isinstance(entry, Mapping) else None
    return dict(outcome) if isinstance(outcome, Mapping) else {}


def _apply_metadata_outcome_to_stage(output_dir: Path, kind: str, mode: str, state: str, detail: str) -> tuple[str, str]:
    outcome = _metadata_build_outcome(output_dir, kind)
    if outcome.get("status") != "fallback":
        return state, detail
    if mode == "required":
        return "pending", "required metadata was not applied; rebuild after correcting metadata"
    return "skipped", "metadata was not applied for this package build; original package metadata was preserved"


def _apply_stage_blockers(stages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Propagate currency and reachability through the stage ladder.

    ``status`` answers two different questions per stage: whether the stage's
    own artifact is *current* (its checkpoint still matches its inputs) and
    whether the stage is *reachable* (every dependency is current, so the
    command can actually do something).  A ``passed`` stage downstream of a
    stale or blocked stage is reported as ``stale`` instead of leaking an
    "everything is fine" signal, and downstream pending stages are no longer
    offered as the next command when an earlier stage cannot run.
    """
    # Metadata has its own source/evidence checks. Only package joins it to
    # the body chain. A pending translation cannot invalidate reviewed fields.
    body_blockers: list[str] = []
    metadata_blockers: list[str] = []
    for stage in stages:
        name = stage["name"]
        if name in {"metadata-prepare", "metadata-validate"}:
            blocking_stages = metadata_blockers
        elif name == "package":
            blocking_stages = body_blockers + metadata_blockers
        else:
            blocking_stages = body_blockers
        upstream_current = not blocking_stages
        if stage["status"] == "skipped":
            stage["current"] = True
            stage["reachable"] = upstream_current
            continue
        stage["current"] = upstream_current and stage["status"] == "passed"
        stage["reachable"] = upstream_current and stage["status"] != "blocked"
        if stage["status"] == "passed" and not stage["current"]:
            stage["status"] = "stale"
            if any(
                isinstance(target, Mapping) and target.get("status") == "legacy"
                for target in stage.get("targets", [])
            ):
                stage["detail"] += (
                    "; legacy artifact is not verified against current upstream stages"
                )
            else:
                stage["detail"] = (
                    "artifact exists but is stale because an earlier stage is not "
                    "current; rebuild it after resolving that stage"
                )
        if stage["status"] == "stale" and blocking_stages:
            stage["blocked_by"] = list(blocking_stages)
        if stage["status"] == "blocked" and blocking_stages:
            stage["blocked_by"] = list(blocking_stages)
        if not stage["current"]:
            blocking_stages.append(stage["name"])
    return stages
