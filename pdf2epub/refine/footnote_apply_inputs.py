"""Read and validate the filesystem evidence required for footnote apply."""

from __future__ import annotations

from dataclasses import dataclass
import json
from pathlib import Path
from pdf2epub.workflow_contracts import posix_path
from pathlib import PurePosixPath
from typing import Any, Mapping, Optional

from ..workflow_contracts import schema_major_matches, sha256_file
from .footnote_contracts import FOOTNOTE_PREPARE_SCHEMA_VERSION
from .footnote_options import EFFECTIVE_FOOTNOTE_MODES, resolve_effective_footnote_mode
from .footnote_source import FootnoteSourceSnapshot, load_footnote_source_snapshot
from .endnote_review import (
    AMBIGUITIES_FILENAME,
    DECISIONS_FILENAME,
    load_endnote_definition_ambiguities,
    load_endnote_definition_decisions,
)
from .pdf_evidence import pdf_evidence_mode, require_current_consensus
from .footnote_continuation_review import validate_continuation_review_decisions
from .footnote_result_review import (
    validate_applied_result_audit_reviews,
    validate_result_audit_reviews,
)
from .footnote_validation_evidence import validate_candidate_evidence


@dataclass(frozen=True)
class FootnoteApplyInputs:
    report: Mapping[str, Any]
    validation: Mapping[str, Any]
    report_mode: str
    footnote_mode: str
    configured_mode: str
    target_dir: Path
    source_snapshot: FootnoteSourceSnapshot
    endnote_definition_decisions: Optional[list[dict[str, Any]]]
    endnote_ambiguities_sha256: Optional[str]
    endnote_decisions_sha256: Optional[str]
    toc_tree: Optional[Mapping[str, Any]]
    progress: Optional[Mapping[str, Any]]
    scope_error: Optional[str]


class FootnoteApplyInputError(ValueError):
    """Invalid or stale apply evidence."""


def _read_json(path: Path, label: str) -> dict[str, Any]:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise FootnoteApplyInputError(f"{label} is missing") from exc
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise FootnoteApplyInputError(f"could not read {label}: {exc}") from exc
    if not isinstance(value, dict):
        raise FootnoteApplyInputError(f"{label} must contain a JSON object")
    return value


def load_footnote_apply_inputs(
    output_dir: Path,
    config: Optional[Mapping[str, Any]],
    *,
    verify_normalized_target_audit: bool = True,
) -> FootnoteApplyInputs:
    """Check validated contracts, freshness, and load source/evidence data."""
    output_dir = Path(output_dir)
    try:
        report = _read_json(output_dir / "footnote_candidates.json", "footnote_candidates.json")
        validation = _read_json(
            output_dir / "footnote_decision_validation.json",
            "footnote_decision_validation.json",
        )
    except ValueError as exc:
        raise FootnoteApplyInputError(str(exc)) from exc

    report_mode = str(report.get("ocr_evidence_mode") or "single_ocr")
    if not schema_major_matches(
        report.get("schema_version"), FOOTNOTE_PREPARE_SCHEMA_VERSION
    ):
        raise FootnoteApplyInputError(
            "footnote candidate report uses an older marker contract; rerun footnote-prepare"
        )
    if not schema_major_matches(
        validation.get("schema_version"), FOOTNOTE_PREPARE_SCHEMA_VERSION
    ):
        raise FootnoteApplyInputError(
            "footnote decision validation uses an older marker contract; rerun footnote-validate"
        )
    if not isinstance(report.get("continuation_reviews"), list):
        raise FootnoteApplyInputError(
            "footnote candidate report is missing its continuation_reviews queue; rerun footnote-prepare"
        )
    manifest_path = output_dir / "footnote_subagent_manifest.json"
    if manifest_path.is_file():
        try:
            manifest = _read_json(manifest_path, "footnote_subagent_manifest.json")
            from .footnote_review_packet import validate_review_packet
            validate_review_packet(output_dir, manifest)
        except ValueError as exc:
            raise FootnoteApplyInputError(
                f"footnote preparation evidence is stale; rerun footnote-prepare: {exc}"
            ) from exc
    if not isinstance(validation.get("continuation_reviews"), list):
        raise FootnoteApplyInputError(
            "footnote decision validation is missing continuation review outcomes; rerun footnote-validate"
        )
    footnote_mode = str(report.get("footnote_mode") or "footnotes").strip().lower()
    if footnote_mode not in EFFECTIVE_FOOTNOTE_MODES:
        raise FootnoteApplyInputError(f"unsupported footnote mode in candidate report: {footnote_mode}")
    validation_mode = str(validation.get("ocr_evidence_mode") or report_mode)
    validation_footnote_mode = str(
        validation.get("footnote_mode") or footnote_mode
    ).strip().lower()
    if validation_footnote_mode != footnote_mode:
        raise FootnoteApplyInputError(
            "footnote candidate and decision checkpoints use different footnotes.mode values; "
            "rerun footnote-prepare and footnote-validate"
        )

    if config is not None:
        try:
            configured_evidence_mode = pdf_evidence_mode(output_dir, config)
        except ValueError as exc:
            raise FootnoteApplyInputError(f"invalid PDF evidence metadata: {exc}") from exc
        if report_mode != configured_evidence_mode or validation_mode != configured_evidence_mode:
            raise FootnoteApplyInputError(
                "footnote checkpoints were prepared with a different OCR evidence mode; "
                "rerun footnote-prepare and footnote-validate"
            )
        if configured_evidence_mode == "two_ocr":
            try:
                require_current_consensus(output_dir, config, stage="footnote")
            except ValueError as exc:
                raise FootnoteApplyInputError(
                    "two-OCR footnote checkpoint is stale; rerun ocr-pages and footnote-prepare"
                ) from exc
    try:
        resolution = resolve_effective_footnote_mode(output_dir, config)
    except ValueError as exc:
        raise FootnoteApplyInputError(str(exc)) from exc
    if footnote_mode != resolution["effective"]:
        raise FootnoteApplyInputError(
            "footnote checkpoints were prepared with a different footnotes.mode; "
            "rerun footnote-prepare and footnote-validate"
        )
    recorded_configured = report.get("configured_footnote_mode")
    if (
        isinstance(recorded_configured, str)
        and recorded_configured.strip().lower() != resolution["configured"]
    ):
        raise FootnoteApplyInputError(
            "footnote checkpoints were prepared with a different configured "
            "footnotes.mode; rerun footnote-prepare and footnote-validate"
        )
    if validation.get("valid") is not True or validation.get("status") not in {
        "validated",
        "no_subagent_review_required",
        "not_applicable",
    }:
        raise FootnoteApplyInputError(
            "footnote decisions are not validated; run footnote-validate after the Subagent review"
        )
    if validation.get("candidate_report_sha256") != sha256_file(output_dir / "footnote_candidates.json"):
        raise FootnoteApplyInputError(
            "footnote candidate report changed after decision validation; rerun footnote-validate"
        )
    if str(validation.get("status") or "") != "not_applicable":
        evidence = validate_candidate_evidence(output_dir, report, config)
        if evidence.get("errors"):
            raise FootnoteApplyInputError(
                "footnote page/layout evidence changed after validation: "
                + "; ".join(str(item) for item in evidence.get("errors", [])[:5])
            )
    audit_data = report.get("result_audit") if isinstance(report.get("result_audit"), Mapping) else {}
    if isinstance(audit_data, Mapping) and audit_data.get("polish_semantic_escalated"):
        raise FootnoteApplyInputError(
            "Polish semantic reflow requires an explicit human decision before footnote apply; "
            "ask for that decision, then rerun footnote-prepare with the authorized retry"
        )
    current_audit_tasks = [
        *(audit_data.get("findings", []) if isinstance(audit_data.get("findings"), list) else []),
        *(audit_data.get("reviewed_candidate_tasks", []) if isinstance(audit_data.get("reviewed_candidate_tasks"), list) else []),
    ]
    if verify_normalized_target_audit:
        audit_reviews, audit_errors = validate_result_audit_reviews(
            output_dir,
            current_audit_tasks,
            validation.get("result_audit_reviews", []),
            ordinary_decisions=validation.get("decisions", []),
        )
        if audit_errors or audit_reviews != validation.get("result_audit_reviews", []):
            raise FootnoteApplyInputError(
                "footnote result audit evidence is stale or incomplete: "
                + "; ".join(audit_errors[:5] or ["review records no longer match validation"])
            )
        history_reviews, _, history_errors = validate_applied_result_audit_reviews(
            output_dir,
            audit_data.get("applied_result_audit_reviews"),
            audit_data.get("applied_result_audit_review_tasks"),
            current_tasks=current_audit_tasks,
            ordinary_decisions=validation.get("decisions", []),
        )
        if history_errors or history_reviews != audit_data.get("applied_result_audit_reviews", []):
            raise FootnoteApplyInputError(
                "applied footnote result audit history is stale: "
                + "; ".join(history_errors[:5] or ["historical reviews no longer match their evidence"])
            )
    _, continuation_errors = validate_continuation_review_decisions(
        output_dir,
        report["continuation_reviews"],
        validation["continuation_reviews"],
    )
    if continuation_errors:
        raise FootnoteApplyInputError(
            "footnote continuation review is stale or incomplete: " + "; ".join(continuation_errors[:5])
        )

    endnote_decisions: Optional[list[dict[str, Any]]] = None
    ambiguity_hash: Optional[str] = None
    decisions_hash: Optional[str] = None
    try:
        ambiguity_manifest = load_endnote_definition_ambiguities(output_dir)
        ambiguity_items = (
            ambiguity_manifest.get("items", [])
            if isinstance(ambiguity_manifest, Mapping)
            else []
        )
        if isinstance(ambiguity_items, list) and ambiguity_items:
            endnote_validation = validation.get("endnote_definitions")
            if not isinstance(endnote_validation, Mapping) or endnote_validation.get("valid") is not True:
                raise FootnoteApplyInputError(
                    "centralized endnote definition decisions are not validated; "
                    f"run footnote-validate after reviewing {AMBIGUITIES_FILENAME}"
                )
            decisions_data = load_endnote_definition_decisions(output_dir)
            if decisions_data is None:
                raise FootnoteApplyInputError(f"{DECISIONS_FILENAME} is missing; run footnote-validate")
            raw_decisions = decisions_data.get("decisions")
            if not isinstance(raw_decisions, list):
                raise FootnoteApplyInputError(f"{DECISIONS_FILENAME} must contain a decisions array")
            current_manifest_hash = sha256_file(output_dir / AMBIGUITIES_FILENAME)
            current_decisions_hash = sha256_file(output_dir / DECISIONS_FILENAME)
            if endnote_validation.get("manifest_sha256") != current_manifest_hash:
                raise FootnoteApplyInputError(
                    f"{AMBIGUITIES_FILENAME} changed after footnote-validate; rerun footnote-validate"
                )
            if endnote_validation.get("decisions_sha256") != current_decisions_hash:
                raise FootnoteApplyInputError(
                    f"{DECISIONS_FILENAME} changed after footnote-validate; rerun footnote-validate"
                )
            source_hashes = endnote_validation.get("source_sha256")
            if not isinstance(source_hashes, Mapping):
                raise FootnoteApplyInputError(
                    "endnote validation is missing its prepared source hashes; rerun footnote-validate"
                )
            required_sources = {
                posix_path(item.get("file") or "")
                for item in ambiguity_items
                if isinstance(item, Mapping) and item.get("file")
            }
            normalized_source_hashes = {str(name).replace("\\", "/"): expected for name, expected in source_hashes.items()}
            if required_sources - set(normalized_source_hashes):
                raise FootnoteApplyInputError(
                    "endnote validation source hashes are missing a reviewed file; rerun footnote-validate"
                )
            for name, expected_hash in normalized_source_hashes.items():
                path_parts = PurePosixPath(name)
                if not name or path_parts.is_absolute() or ".." in path_parts.parts or ":" in name:
                    raise FootnoteApplyInputError(
                        f"endnote validation has an unsafe source filename: {name!r}"
                    )
                if not isinstance(expected_hash, str) or len(expected_hash) != 64:
                    raise FootnoteApplyInputError(
                        f"endnote validation has an invalid source hash for {name}"
                    )
                source_path = output_dir / "ocr_markdown" / name
                if not source_path.is_file() or sha256_file(source_path) != str(expected_hash):
                    raise FootnoteApplyInputError(
                        f"endnote source changed after footnote-validate at {name}; rerun footnote-prepare and footnote-validate"
                    )
            endnote_decisions = [dict(item) for item in raw_decisions if isinstance(item, Mapping)]
            ambiguity_hash = current_manifest_hash
            decisions_hash = current_decisions_hash
    except ValueError as exc:
        if isinstance(exc, FootnoteApplyInputError):
            raise
        raise FootnoteApplyInputError(str(exc)) from exc

    target_dir = output_dir / "footnote_normalized"
    try:
        source = load_footnote_source_snapshot(output_dir)
    except (OSError, UnicodeError, ValueError) as exc:
        raise FootnoteApplyInputError(str(exc)) from exc
    source_dir = source.source_dir

    toc_tree: Optional[Mapping[str, Any]] = None
    progress: Optional[Mapping[str, Any]] = None
    scope_error: Optional[str] = None
    if footnote_mode != "disabled":
        try:
            toc_tree = _read_json(output_dir / "toc_tree.json", "toc_tree.json")
            progress = _read_json(source_dir / "tree_progress.json", "ocr_markdown/tree_progress.json")
        except FootnoteApplyInputError as exc:
            scope_error = str(exc)

    return FootnoteApplyInputs(
        report=report,
        validation=validation,
        report_mode=report_mode,
        footnote_mode=footnote_mode,
        configured_mode=resolution["configured"],
        target_dir=target_dir,
        source_snapshot=source,
        endnote_definition_decisions=endnote_decisions,
        endnote_ambiguities_sha256=ambiguity_hash,
        endnote_decisions_sha256=decisions_hash,
        toc_tree=toc_tree,
        progress=progress,
        scope_error=scope_error,
    )


__all__ = ["FootnoteApplyInputError", "FootnoteApplyInputs", "load_footnote_apply_inputs"]
