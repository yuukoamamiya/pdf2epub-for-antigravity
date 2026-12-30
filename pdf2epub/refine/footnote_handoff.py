"""Prepare the footnote review hand-off and sparse unit contexts.

Candidate detection remains in :mod:`footnote_prepare`; this module owns the
filesystem contract presented to the workspace Subagent.
"""

from __future__ import annotations

import copy
import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Mapping, Optional

from ..subagent_runtime import resolve_subagent_model
from ..workflow_contracts import atomic_write_json, atomic_write_text, sha256_file
from .endnote_review import (
    AMBIGUITIES_FILENAME,
    DECISIONS_FILENAME,
    collect_endnote_definition_ambiguities,
    write_endnote_definition_ambiguities,
)
from .footnote_contracts import FOOTNOTE_PREPARE_SCHEMA_VERSION
from .footnote_handoff_prompt import render_review_prompt as _render_review_prompt
from .footnote_admission import (
    _resolve_truncated_definitions,
    admit_truncated_continuation_blocks as _admit_truncated_continuation_blocks_impl,
)
from .footnote_handoff_recovery import (
    _load_explicit_part_page_ranges,  # noqa: F401
    _restore_admitted_candidates,
    _restore_successful_decision_addresses,
)
from .footnote_supplemental import (
    _add_supplemental_note_tasks,
    _admit_leading_superscripts,
    _annotate_review_attempts,
    _bind_heading_tasks,
    _bind_supplemental_candidates,
    _link_marker_candidates,
)
from .footnote_handoff_visual import populate_visual_context as _populate_visual_context_impl
from .footnote_matching import block_text_variants
from .footnote_page_evidence import page_sidecar_index
from .footnote_polish_review import polish_semantic_issue_tasks
from .footnote_prepare import prepare_footnote_candidates
from .footnote_result_audit import AUDIT_VERSION
from .footnote_review_packet import write_review_packet
from .footnote_source import markdown_inventory, unit_records
from .footnote_visual import ensure_visual_review_images
from .layout_evidence import normalized_bbox


def _admit_truncated_continuation_blocks(
    report: dict[str, Any],
    *,
    output_dir: Path,
    prior_result_audit: Mapping[str, Any],
    prior_normalization: Optional[Mapping[str, Any]] = None,
    prior_review_data: Optional[Mapping[str, Any]] = None,
    records: list[Mapping[str, Any]],
    exact_sidecars: Mapping[Any, Any],
    config: Optional[Mapping[str, Any]] = None,
) -> None:
    """Delegate continuation admission while keeping visual-helper patching local."""
    _admit_truncated_continuation_blocks_impl(
        report,
        output_dir=output_dir,
        prior_result_audit=prior_result_audit,
        prior_normalization=prior_normalization,
        prior_review_data=prior_review_data,
        records=records,
        exact_sidecars=exact_sidecars,
        config=config,
        ensure_visual_review_images_fn=ensure_visual_review_images,
    )


def _populate_visual_context(
    audit: dict[str, Any],
    report: dict[str, Any],
    *,
    output_dir: Path,
    records: list[Mapping[str, Any]],
    exact_sidecars: Mapping[Any, Any],
    config: Optional[Mapping[str, Any]],
) -> None:
    """Delegate visual context population while keeping visual-helper patching local."""
    _populate_visual_context_impl(
        audit,
        report,
        output_dir=output_dir,
        records=records,
        exact_sidecars=exact_sidecars,
        config=config,
        ensure_visual_review_images_fn=ensure_visual_review_images,
    )


def _dry_run_preflight_audit_findings(
    output_dir: Path,
    report: Mapping[str, Any],
    source_snapshot: Any,
    *,
    config: Optional[Mapping[str, Any]] = None,
) -> list[dict[str, Any]]:
    """Run an in-memory dry-run normalization + result audit on auto-accepted candidates.

    Only findings anchored to ``source_markdown`` (stable ``ocr_markdown/*.md``
    hashes) are surfaced so the first visual review wave can resolve residual
    source markers in one pass without waiting for a failed ``footnote-apply``.
    """
    if str(report.get("footnote_mode") or "") != "footnotes":
        return []
    auto_decisions: list[dict[str, Any]] = []
    for page_row in report.get("pages", []) or []:
        if not isinstance(page_row, Mapping):
            continue
        page_num = page_row.get("page")
        for cand in page_row.get("candidates", []) or []:
            if not isinstance(cand, Mapping) or cand.get("disposition") != "auto_accepted":
                continue
            role = str(cand.get("role") or cand.get("local_role") or "").strip()
            if not role:
                continue
            auto_decisions.append({
                "page": int(cand.get("page", page_num or 0)),
                "source": str(cand.get("source") or "primary"),
                "block": int(cand.get("block", -1)),
                "role": role,
                "key": cand.get("key"),
                "marker_label": cand.get("marker_label"),
            })
    if not auto_decisions:
        return []
    try:
        from .footnote_normalization_plan import (
            FootnoteNormalizationPlanningInput,
            build_footnote_normalization_plan,
        )
        from .footnote_result_audit import audit_footnote_result

        planning = build_footnote_normalization_plan(FootnoteNormalizationPlanningInput(
            output_dir=output_dir,
            report=report,
            decisions={"decisions": auto_decisions, "continuation_reviews": []},
            source=source_snapshot,
            footnote_mode="footnotes",
        ))
        if not planning.valid or planning.edit_plan is None:
            return []
        edit_plan = planning.edit_plan
        records = list(source_snapshot.records)
        final_file_by_chapter: dict[str, dict[str, Any]] = {}
        for rec in records:
            ch = str(rec.get("chapter_id") or "")
            cur = final_file_by_chapter.get(ch)
            if cur is None or (rec.get("unit_order", 0), rec.get("part_index", 0)) >= (
                cur.get("unit_order", 0), cur.get("part_index", 0)
            ):
                final_file_by_chapter[ch] = rec
        expected_notes = [
            {
                "chapter_id": ch,
                "target_file": str(
                    edit_plan.note_target_files.get((ch, str(note.get("output_key") or note.get("key") or "")))
                    or final_file_by_chapter.get(ch, {}).get("name")
                    or ""
                ),
                "output_key": str(note.get("output_key") or note.get("key") or ""),
                "parts": list(note.get("parts") or []),
            }
            for ch, notes in edit_plan.notes_by_chapter.items()
            for note in notes
        ]
        dry_audit = audit_footnote_result(
            source_snapshot.source_texts,
            records=records,
            target_texts=edit_plan.transformed_texts,
            mode="footnotes",
            expected_notes=expected_notes,
            resolved_blocks=list(edit_plan.resolved_blocks),
        )
        surfaced: list[dict[str, Any]] = []
        for finding in dry_audit.get("findings", []) or []:
            if not isinstance(finding, Mapping) or not finding.get("task_id"):
                continue
            if str(finding.get("evidence_origin") or "") != "source_markdown":
                continue
            item = copy.deepcopy(finding)
            evidence_file = output_dir / "ocr_markdown" / str(item.get("file") or "")
            item["evidence_file_sha256"] = sha256_file(evidence_file) if evidence_file.is_file() else None
            # Dry-run metadata is local to this returned finding; the shared
            # report/manifest item must never be mutated by the preview.
            item["preflight_dry_run"] = True
            surfaced.append(item)
        return surfaced
    except Exception:
        return []


@dataclass(frozen=True)
class _ManifestInputs:
    """Inputs for the prepared footnote manifest."""

    output_dir: Path
    report: Mapping[str, Any]
    audit: Mapping[str, Any]
    model: str
    book_title: str
    packet_path: str
    packet_sha256: str
    preparation_evidence_sha256: str
    unit_context_files: Mapping[str, str]
    ambiguity_count: int
    page_review_required: bool
    polish_semantic_blockers: list[Any]
    recovery_required: bool = False
    polish_semantic_escalated: list[Any] = field(default_factory=list)


def _build_prepare_manifest(inputs: _ManifestInputs) -> dict[str, Any]:
    """Build the prepared footnote manifest without file I/O."""
    output_dir = inputs.output_dir
    report = inputs.report
    audit = inputs.audit
    model = inputs.model
    book_title = inputs.book_title
    packet_path = inputs.packet_path
    packet_sha256 = inputs.packet_sha256
    preparation_evidence_sha256 = inputs.preparation_evidence_sha256
    unit_context_files = inputs.unit_context_files
    ambiguity_count = inputs.ambiguity_count
    page_review_required = inputs.page_review_required
    polish_semantic_blockers = inputs.polish_semantic_blockers
    recovery_required = inputs.recovery_required
    manifest = {
        "schema_version": FOOTNOTE_PREPARE_SCHEMA_VERSION,
        "task": "footnote-prepare",
        "model": model,
        "book_title": book_title,
        "source_kind": report["source_kind"],
        "ocr_evidence_mode": report["ocr_evidence_mode"],
        "footnote_mode": report["footnote_mode"],
        "configured_footnote_mode": report.get("configured_footnote_mode"),
        "footnote_mode_source": report.get("footnote_mode_source"),
        "warnings": report.get("warnings", []),
        "candidate_report": "footnote_candidates.json",
        "review_packet": packet_path,
        "review_packet_sha256": packet_sha256,
        "preparation_evidence_sha256": preparation_evidence_sha256,
        "review_pages": report["review_pages"],
        "high_confidence_candidate_count": report["high_confidence_candidate_count"],
        "review_candidate_count": report["review_candidate_count"],
        "soft_continuation_context_count": report[
            "soft_continuation_context_count"
        ],
        "soft_continuation_context_pages": report[
            "soft_continuation_context_pages"
        ],
        "bottom_detection": report["bottom_detection"],
        "suspected_missed_count": report["suspected_missed_count"],
        "suspected_missed_pages": report["suspected_missed_pages"],
        "structure_excluded_pages": report["structure_excluded_pages"],
        "visual_evidence": report["visual_evidence"],
        "visual_audit_manifest": report["visual_audit_manifest"],
        "visual_audit_task_count": report["visual_audit_task_count"],
        "auto_accept": report["auto_accept"],
        "bottom_intersection_ratio": report["bottom_intersection_ratio"],
        "native_max_font_ratio": report["native_max_font_ratio"],
        "native_font_profile": report.get("native_font_profile", {}),
        "cross_page_window_count": len(report["cross_page_windows"]),
        "continuation_reviews": report.get("continuation_reviews", []),
        "result_audit_tasks": audit.get("findings", []),
        "polish_semantic_diagnostics": audit.get("polish_semantic_diagnostics", []),
        "polish_semantic_blockers": polish_semantic_blockers,
        "polish_semantic_unmapped": audit.get("polish_semantic_unmapped", []),
        "polish_semantic_escalated": inputs.polish_semantic_escalated,
        "recovery_required": recovery_required,
        "result_audit_version": audit.get("schema_version"),
        "result_audit_status": audit.get("status"),
        "consensus_visual_review_pages": report["consensus_visual_review_pages"],
        "unit_context_files": unit_context_files,
        "unit_context_sha256": {
            name: sha256_file(output_dir / relative)
            for name, relative in unit_context_files.items()
        },
        "decision_file": (
            "footnote_decisions.json" if page_review_required else None
        ),
        "page_review_required": page_review_required,
        "endnote_ambiguity_count": ambiguity_count,
        "endnote_ambiguities": AMBIGUITIES_FILENAME,
        "endnote_decision_file": DECISIONS_FILENAME,
        "endnote_definition_file": AMBIGUITIES_FILENAME,
        "status": (
            "human_review_required" if inputs.polish_semantic_escalated
            else "recovery_required" if recovery_required
            else "pending_review"
            if page_review_required or ambiguity_count
            else "no_subagent_review_required"
        ),
    }
    return manifest


def _carry_prior_audit_findings(
    prior_result_audit: Mapping[str, Any],
    audit: dict[str, Any],
    *,
    output_dir: Path,
    current_target_inventory: Mapping[str, Any],
    records: list[Mapping[str, Any]],
    report: Mapping[str, Any],
    config: Optional[Mapping[str, Any]],
) -> None:
    """Carry exact findings from the previous audit while their evidence is unchanged."""
    carried_target_finding = False
    if (
        isinstance(prior_result_audit, Mapping)
        and prior_result_audit.get("source_sha256") == markdown_inventory(output_dir / "ocr_markdown")
        and isinstance(prior_result_audit.get("findings"), list)
    ):
        from .footnote_result_review import resolve_audit_target_dir

        prior_target_hashes = prior_result_audit.get("target_sha256")
        if isinstance(prior_target_hashes, Mapping):
            resolved_target_dir = resolve_audit_target_dir(output_dir, prior_target_hashes)
            audit_target_inventory = markdown_inventory(resolved_target_dir) if resolved_target_dir.is_dir() else {}
        else:
            audit_target_inventory = current_target_inventory
        known = {str(item.get("task_id")) for item in audit.get("findings", []) if isinstance(item, Mapping)}
        for prior in prior_result_audit["findings"]:
            if isinstance(prior, Mapping) and prior.get("task_id") and str(prior["task_id"]) not in known:
                origin = str(prior.get("evidence_origin") or "")
                if origin not in {"source_markdown", "normalized_target"}:
                    # Sidecar-addressed findings are rebuilt from the current
                    # page inventory below; carrying the old task would retain
                    # stale addresses and visual evidence.
                    continue
                if (
                    origin == "normalized_target"
                    and prior_target_hashes != audit_target_inventory
                ):
                    continue
                carried = dict(prior)
                if origin == "source_markdown":
                    evidence_file = output_dir / "ocr_markdown" / str(carried.get("file") or "")
                    carried["evidence_origin"] = "source_markdown"
                    carried["evidence_file_sha256"] = sha256_file(evidence_file) if evidence_file.is_file() else None
                else:
                    carried["evidence_origin"] = "normalized_target"
                    carried["evidence_target_sha256"] = (prior_target_hashes or {}).get(str(carried.get("file") or ""))
                    carried_target_finding = True
                audit.setdefault("findings", []).append(carried)
                known.add(str(prior["task_id"]))
        prior_applied = prior_result_audit.get("applied_result_audit_reviews")
        prior_applied_tasks = prior_result_audit.get("applied_result_audit_review_tasks")
        audit["_prior_applied_reviews"] = prior_applied
        audit["_prior_applied_review_tasks"] = prior_applied_tasks
    if (
        not current_target_inventory
        and not carried_target_finding
        and records
        and str(report.get("footnote_mode") or "") == "footnotes"
    ):
        known = {str(item.get("task_id")) for item in audit.get("findings", []) if isinstance(item, Mapping)}
        try:
            from .footnote_source import load_footnote_source_snapshot
            preflight_snapshot = load_footnote_source_snapshot(output_dir)
        except Exception:
            preflight_snapshot = None
        if preflight_snapshot is not None:
            for finding in _dry_run_preflight_audit_findings(
                output_dir, report, preflight_snapshot, config=config,
            ):
                tid = str(finding.get("task_id") or "")
                if tid and tid not in known:
                    audit.setdefault("findings", []).append(finding)
                    known.add(tid)


def _attach_polish_semantic_tasks(
    audit: dict[str, Any],
    report: dict[str, Any],
    *,
    output_dir: Path,
    records: list[Mapping[str, Any]],
    source_texts: Mapping[str, str],
    exact_sidecars: Mapping[Any, Any],
    config: Mapping[str, Any] | None = None,
) -> None:
    """Attach polish semantic review tasks and their exact page blocks."""
    if not records:
        return
    from ..polish_footnote_semantics import (
        MAX_REFLOW_ROUNDS,
        escalated_reflow_files,
    )

    escalated_files = escalated_reflow_files(output_dir)
    polish_tasks, polish_diagnostics = polish_semantic_issue_tasks(
        output_dir, records, source_texts, exact_sidecars, report, config=config,
    )
    stale_semantic_files = sorted({
        str(item.get("file")) for item in polish_diagnostics
        if isinstance(item, Mapping) and item.get("kind") == "stale_contract"
    })
    mapping_blockers = [
        item for item in polish_diagnostics
        if isinstance(item, Mapping) and item.get("kind") == "invalid_review"
    ]
    unmapped_issues = [
        item for item in polish_diagnostics
        if isinstance(item, Mapping) and item.get("kind") == "current_issue_mapping_failure"
    ]
    escalated_tasks = [task for task in polish_tasks if str(task.get("file") or "") in escalated_files]
    polish_tasks = [task for task in polish_tasks if str(task.get("file") or "") not in escalated_files]
    audit["polish_semantic_stale_files"] = stale_semantic_files
    audit["polish_semantic_blockers"] = mapping_blockers
    audit["polish_semantic_unmapped"] = unmapped_issues
    audit["polish_semantic_unmapped_issue_ids"] = sorted({
        str(item.get("issue_id")) for item in unmapped_issues if item.get("issue_id")
    })
    advisory_exhausted = [
        {
            "file": str(task.get("file") or ""),
            "issue_id": str((task.get("polish_issue") or {}).get("issue_id") or ""),
            "task_id": str(task.get("task_id") or ""),
            "rounds": int(escalated_files.get(str(task.get("file") or ""), {}).get("rounds") or 0),
            "max_rounds": MAX_REFLOW_ROUNDS,
            "advisory_exhausted": True,
            "message": (
                "the polish->footnote reflow already exceeded its bounded rounds; "
                "automatic retries are paused and remaining issues are non-blocking warnings"
            ),
        }
        for task in escalated_tasks
    ]
    audit["polish_semantic_escalated"] = []
    if advisory_exhausted:
        audit["polish_semantic_advisory_exhausted"] = advisory_exhausted
    if stale_semantic_files:
        audit.setdefault("warnings", []).append(
            "Polish semantic contracts are stale for " + ", ".join(stale_semantic_files)
            + "; rerun polish --resume, then footnote-prepare."
        )
    if mapping_blockers:
        audit.setdefault("warnings", []).append(
            "Current unresolved Polish semantic reviews are malformed or fail coverage validation; "
            "the result audit is blocked. Have the original Polish Reviewer repair the listed semantic "
            "sidecar, then rerun footnote-prepare."
        )
    if unmapped_issues:
        audit.setdefault("warnings", []).append(
            "Some current Polish semantic issues could not be mapped to exact primary OCR blocks; "
            "those issues are reported as unmapped and only they stay blocked, while every other "
            "mappable issue proceeds. Have the original Polish Reviewer revise the listed source_excerpt "
            "to a unique continuous excerpt in one primary OCR block, then rerun footnote-prepare."
        )
    if advisory_exhausted:
        audit.setdefault("warnings", []).append(
            "Polish semantic reflow reached its bounded round limit for "
            + ", ".join(sorted({item["file"] for item in advisory_exhausted}))
            + "; footnote tasks are not dispatched again and remaining issues are recorded as non-blocking warnings."
        )
    for task in polish_tasks:
        address = task.get("source_address", {})
        page = int(address.get("page", 0))
        page_row = next((row for row in report.get("pages", []) or [] if int(row.get("page", -1)) == page), None)
        if not isinstance(page_row, dict):
            continue
        try:
            sidecar_data = json.loads((output_dir / str(address["sidecar"])).read_text(encoding="utf-8"))
            block = sidecar_data["blocks"][int(address["block"])]
        except (OSError, UnicodeError, json.JSONDecodeError, KeyError, IndexError, TypeError):
            continue
        candidate = {
            "page": page,
            "source": str(address.get("source") or "primary"),
            "block": int(address.get("block", -1)),
            "order": block.get("order", int(address.get("block", -1))),
            "label": str(block.get("label") or "Text"),
            "bbox": block.get("bbox"),
            "key": "",
            "confidence": "review",
            "disposition": "review_required",
            "text": (block_text_variants(output_dir, page, block) or [str(task.get("evidence_excerpt") or "")])[0],
            "result_audit_admitted": True,
            "review_reason": "polish_semantic_issue_requires_visual_ownership_review",
        }
        field = "secondary_only_candidates" if candidate["source"] == "secondary" else "candidates"
        rows = page_row.setdefault(field, [])
        if not any(isinstance(row, Mapping) and int(row.get("block", -1)) == candidate["block"] and str(row.get("source") or "primary") == candidate["source"] for row in rows):
            rows.append(candidate)
        if (task.get("polish_issue") or {}).get("code") == "truncated_footnote_definition" and page > 0:
            next_page = page + 1
            next_entry = exact_sidecars.get(next_page, {}).get("primary")
            next_row = next((row for row in report.get("pages", []) or [] if int(row.get("page", -1)) == next_page), None)
            if isinstance(next_entry, Mapping) and isinstance(next_row, dict):
                try:
                    next_sidecar = json.loads((output_dir / str(next_entry["path"])).read_text(encoding="utf-8"))
                except (OSError, UnicodeError, json.JSONDecodeError, KeyError, TypeError):
                    next_sidecar = {}
                for blk_idx, blk in enumerate(next_sidecar.get("blocks", []) if isinstance(next_sidecar, Mapping) else []):
                    if not isinstance(blk, Mapping) or str(blk.get("label") or "").strip().casefold() != "page-footer":
                        continue
                    cand_text = (block_text_variants(output_dir, next_page, blk) or [""])[0].strip()
                    if len(cand_text) < 40 or cand_text.isdigit():
                        continue
                    next_rows = next_row.setdefault("candidates", [])
                    if not any(isinstance(row, Mapping) and int(row.get("block", -1)) == blk_idx and str(row.get("source") or "primary") == "primary" for row in next_rows):
                        next_rows.append({
                            "page": next_page,
                            "source": "primary",
                            "block": blk_idx,
                            "order": blk.get("order", blk_idx),
                            "label": str(blk.get("label") or "Page-Footer"),
                            "bbox": normalized_bbox(blk, next_sidecar) or blk.get("bbox"),
                            "key": "",
                            "confidence": "review",
                            "disposition": "review_required",
                            "text": cand_text,
                            "result_audit_admitted": True,
                            "review_reason": "polish_semantic_issue_requires_visual_ownership_review",
                        })
                        next_row["has_review_candidates"] = True
    audit["findings"].extend(polish_tasks)
    audit["polish_semantic_diagnostics"] = polish_diagnostics


@dataclass(frozen=True)
class _PrepareContext:
    """Inputs loaded once before resolving the result audit."""

    report: dict[str, Any]
    selected_page_dir: Path
    model: str
    records: list[Any]
    source_texts: dict[str, str]
    prior_review_data: Any
    prior_audit_reviews: Any
    prior_result_audit: Any
    prior_normalization: Any
    current_target_inventory: Any
    audit: dict[str, Any]


def _load_footnote_prepare_context(
    output_dir: Path,
    *,
    book_title: str,
    config: Optional[Mapping[str, Any]],
    mode: Optional[str],
    bottom_ratio: Optional[float],
    bottom_intersection_ratio: Optional[float],
    context_blocks: Optional[int],
    auto_accept: Optional[bool],
    native_max_font_ratio: Optional[float],
) -> "_PrepareContext":
    """Load the candidate report, source inventory, and prior reviews."""
    try:
        prior_normalization = json.loads((output_dir / "footnote_normalization.json").read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError):
        prior_normalization = {}
    report = prepare_footnote_candidates(
        output_dir,
        config=config,
        mode=mode,
        bottom_ratio=bottom_ratio,
        bottom_intersection_ratio=bottom_intersection_ratio,
        context_blocks=context_blocks,
        auto_accept=auto_accept,
        native_max_font_ratio=native_max_font_ratio,
    )
    from ..ocr_correction import select_refinement_pages

    selected_page_dir, _selected_page_kind = select_refinement_pages(output_dir, config=config)
    model = resolve_subagent_model(config, "footnote-prepare")
    try:
        records = unit_records(output_dir)
    except (OSError, ValueError):
        records = []
    from .footnote_source import project_footnote_source_text

    source_texts = {
        str(record["name"]): project_footnote_source_text(
            (output_dir / "ocr_markdown" / str(record["name"])).read_bytes()
        )
        for record in records
        if (output_dir / "ocr_markdown" / str(record["name"])).is_file()
    }
    prior_review_data = {}
    try:
        prior_review_data = json.loads((output_dir / "footnote_decisions.json").read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError):
        pass
    prior_audit_reviews = prior_review_data.get("result_audit_reviews", []) if isinstance(prior_review_data, Mapping) else []
    audit = {
        "schema_version": AUDIT_VERSION,
        "status": "validated",
        "valid": True,
        "mode": str(report.get("footnote_mode") or "footnotes"),
        "source_sha256": markdown_inventory(output_dir / "ocr_markdown") if records else {},
        "target_sha256": None,
        "candidate_report_sha256": None,
        "decision_validation_sha256": None,
        "findings": [],
        "reviewed_candidate_tasks": [],
        "resolved": [],
        "suppressed": [],
    }
    prior_result_audit_path = output_dir / "footnote_result_audit.json"
    try:
        prior_result_audit = json.loads(prior_result_audit_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError):
        prior_result_audit = {}
    current_target_inventory = markdown_inventory(output_dir / "footnote_normalized")
    return _PrepareContext(
        report=report,
        selected_page_dir=selected_page_dir,
        model=model,
        records=records,
        source_texts=source_texts,
        prior_review_data=prior_review_data,
        prior_audit_reviews=prior_audit_reviews,
        prior_result_audit=prior_result_audit,
        prior_normalization=prior_normalization,
        current_target_inventory=current_target_inventory,
        audit=audit,
    )


def _resolve_result_audit(
    context: "_PrepareContext",
    *,
    output_dir: Path,
    config: Optional[Mapping[str, Any]],
    selected_page_dir: Path,
) -> dict[str, Any]:
    """Resolve audit tasks from sources, sidecars, and prior reviews."""
    report = context.report
    audit = context.audit
    records = context.records
    source_texts = context.source_texts
    prior_review_data = context.prior_review_data
    prior_audit_reviews = context.prior_audit_reviews
    prior_result_audit = context.prior_result_audit
    prior_normalization = context.prior_normalization
    current_target_inventory = context.current_target_inventory
    _carry_prior_audit_findings(
        prior_result_audit, audit,
        output_dir=output_dir,
        current_target_inventory=current_target_inventory,
        records=records,
        report=report,
        config=config,
    )
    unit_by_page = {}
    for unit in records:
        for page in range(int(unit.get("start_page", 0)), int(unit.get("end_page", 0)) + 1):
            unit_by_page.setdefault(page, unit)
    try:
        exact_sidecars = page_sidecar_index(output_dir, report)
    except (OSError, ValueError) as exc:
        if (
            any(isinstance(item, Mapping) and item.get("code") == "suspected_numbered_note_definition" for item in audit.get("findings", []))
            or any(
                isinstance(candidate, Mapping) and candidate.get("leading_superscript_review") is True
                for page_row in report.get("pages", []) or []
                if isinstance(page_row, Mapping)
                for candidate in page_row.get("candidates", []) or []
            )
        ):
            raise ValueError(f"cannot resolve exact result-audit sidecar inventory: {exc}") from exc
        exact_sidecars = {}
    _restore_successful_decision_addresses(
        audit,
        report=report,
        output_dir=output_dir,
        receipt=prior_normalization,
        review_data=prior_review_data if isinstance(prior_review_data, Mapping) else {},
        records=records,
        exact_sidecars=exact_sidecars,
        admitted_candidate_addresses={
            (int(item.get("source_address", {}).get("page", -1)),
             str(item.get("source_address", {}).get("source") or "primary"),
             int(item.get("source_address", {}).get("block", -1)))
            for item in prior_result_audit.get("admitted_candidates", [])
            if isinstance(item, Mapping) and isinstance(item.get("source_address"), Mapping)
        } if isinstance(prior_result_audit, Mapping) else set(),
    )
    _attach_polish_semantic_tasks(
        audit, report,
        output_dir=output_dir,
        records=records,
        source_texts=source_texts,
        exact_sidecars=exact_sidecars,
        config=config,
    )
    _restore_admitted_candidates(
        audit, report,
        output_dir=output_dir,
        prior_result_audit=prior_result_audit,
        exact_sidecars=exact_sidecars,
        prior_review_data=prior_review_data,
        records=records,
    )
    _resolve_truncated_definitions(
        audit,
        output_dir=output_dir,
        records=records,
        source_texts=source_texts,
        exact_sidecars=exact_sidecars,
    )
    _admit_truncated_continuation_blocks(
        report,
        output_dir=output_dir,
        prior_result_audit=prior_result_audit,
        prior_normalization=prior_normalization,
        prior_review_data=prior_review_data,
        records=records,
        exact_sidecars=exact_sidecars,
        config=config,
    )
    known_task_ids = {str(item.get("task_id")) for item in audit.get("findings", [])}
    _admit_leading_superscripts(
        audit, report,
        output_dir=output_dir,
        exact_sidecars=exact_sidecars,
        unit_by_page=unit_by_page,
        source_texts=source_texts,
        known_task_ids=known_task_ids,
    )
    _add_supplemental_note_tasks(audit, source_texts=source_texts)
    _bind_supplemental_candidates(
        audit, report,
        output_dir=output_dir,
        records=records,
        source_texts=source_texts,
        exact_sidecars=exact_sidecars,
    )
    _bind_heading_tasks(
        audit,
        output_dir=output_dir,
        exact_sidecars=exact_sidecars,
        selected_page_dir=selected_page_dir,
    )
    _link_marker_candidates(audit)
    deduped_findings: dict[str, dict[str, Any]] = {}
    unkeyed_findings: list[dict[str, Any]] = []
    for item in audit.get("findings", []):
        if not isinstance(item, Mapping):
            continue
        tid = str(item.get("task_id") or "")
        if not tid:
            unkeyed_findings.append(dict(item))
        else:
            deduped_findings[tid] = dict(item)
    audit["findings"] = [*deduped_findings.values(), *unkeyed_findings]
    finding_ids = set(deduped_findings)
    if finding_ids and isinstance(audit.get("reviewed_candidate_tasks"), list):
        audit["reviewed_candidate_tasks"] = [
            item for item in audit["reviewed_candidate_tasks"]
            if isinstance(item, Mapping) and str(item.get("task_id") or "") not in finding_ids
        ]
    _annotate_review_attempts(audit, prior_audit_reviews, output_dir=output_dir)
    _populate_visual_context(
        audit, report,
        output_dir=output_dir,
        records=records,
        exact_sidecars=exact_sidecars,
        config=config,
    )
    prior_reviews = audit.pop("_prior_applied_reviews", None)
    prior_review_tasks = audit.pop("_prior_applied_review_tasks", None)
    if prior_reviews is not None or prior_review_tasks is not None:
        from .footnote_result_review import validate_applied_result_audit_reviews
        from .footnote_validation_audit import merge_region_and_flat_decisions

        ordinary_decisions: list[Any] = []
        if isinstance(prior_review_data, Mapping) and prior_review_data:
            nested_decisions = [
                item
                for region in (prior_review_data.get("region_audits") or [])
                if isinstance(region, Mapping)
                for item in (region.get("decisions") or [])
                if isinstance(item, Mapping)
            ]
            flat_decisions = (
                prior_review_data.get("decisions")
                if isinstance(prior_review_data.get("decisions"), list)
                else []
            )
            ordinary_decisions = merge_region_and_flat_decisions(nested_decisions, flat_decisions)
        elif isinstance(prior_normalization, Mapping) and prior_normalization.get("valid") is True:
            eff = prior_normalization.get("effective_decisions")
            if isinstance(eff, list):
                ordinary_decisions = list(eff)

        valid_reviews, valid_tasks, _history_errors = validate_applied_result_audit_reviews(
            output_dir,
            prior_reviews,
            prior_review_tasks,
            current_tasks=[
                *(audit.get("findings", []) if isinstance(audit.get("findings"), list) else []),
                *(audit.get("reviewed_candidate_tasks", []) if isinstance(audit.get("reviewed_candidate_tasks"), list) else []),
            ],
            ordinary_decisions=ordinary_decisions,
        )
        if valid_reviews:
            audit["applied_result_audit_reviews"] = valid_reviews
            audit["applied_result_audit_review_tasks"] = valid_tasks
    _sync_audit_review_pages(output_dir, report, config)
    return audit


def _sync_audit_review_pages(
    output_dir: Path,
    report: dict[str, Any],
    config: Optional[Mapping[str, Any]],
) -> None:
    """Keep ``review_pages``, ``review_required``, and visuals aligned after audit injection."""
    if report.get("footnote_mode") == "disabled":
        return
    pages_by_number = {
        int(row["page"]): row
        for row in (report.get("pages") or [])
        if isinstance(row, dict) and str(row.get("page", "")).isdigit()
    }
    review_pages: set[int] = {
        int(p) for p in (report.get("review_pages") or []) if str(p).isdigit()
    }
    injected_pages: set[int] = set()
    for page_num, page_row in pages_by_number.items():
        has_review = False
        for field_name in ("candidates", "secondary_only_candidates"):
            for cand in page_row.get(field_name, []) or []:
                if not isinstance(cand, Mapping):
                    continue
                if cand.get("confidence") == "review" or cand.get("disposition") == "review_required":
                    has_review = True
                    break
            if has_review:
                break
        if has_review:
            injected_pages.add(page_num)
    if not injected_pages:
        return
    report["review_pages"] = sorted(review_pages | injected_pages)
    report["review_required"] = True
    missing_visual_pages = {
        page_num
        for page_num in injected_pages
        if not (pages_by_number.get(page_num) or {}).get("visual_file")
    }
    if missing_visual_pages:
        image_evidence = ensure_visual_review_images(output_dir, missing_visual_pages, config)
        image_files = image_evidence.get("files", {}) if isinstance(image_evidence, Mapping) else {}
        if isinstance(image_files, Mapping) and image_files:
            visual_ev = report.setdefault("visual_evidence", {})
            if isinstance(visual_ev, dict):
                files_map = visual_ev.setdefault("files", {})
                if isinstance(files_map, dict):
                    for key_p, rel_path in image_files.items():
                        files_map[str(key_p)] = str(rel_path)
            for p_num in missing_visual_pages:
                rel_path = image_files.get(str(p_num), image_files.get(p_num))
                if rel_path and p_num in pages_by_number and not pages_by_number[p_num].get("visual_file"):
                    pages_by_number[p_num]["visual_file"] = str(rel_path)


def _write_footnote_prepare_artifacts(
    output_dir: Path,
    *,
    report: dict[str, Any],
    audit: dict[str, Any],
    model: str,
    book_title: str,
    config: Optional[Mapping[str, Any]] = None,
) -> dict[str, Path]:
    """Write packet, contexts, manifest, and prompt for the reviewer."""
    report["result_audit"] = audit
    packet_path, packet_sha256, preparation_evidence_sha256 = write_review_packet(output_dir, report)
    from .footnote_unit_contexts import write_footnote_unit_contexts

    unit_context_files = write_footnote_unit_contexts(
        output_dir, report,
        review_packet=packet_path,
        review_packet_sha256=packet_sha256,
    )
    if report["footnote_mode"] == "disabled":
        ambiguities = {
            "schema_version": 1,
            "items": [],
            "source_sha256": {},
        }
    else:
        ambiguities = collect_endnote_definition_ambiguities(output_dir)
    ambiguity_path = write_endnote_definition_ambiguities(output_dir, ambiguities)
    ambiguity_items = ambiguities.get("items", [])
    ambiguity_count = len(ambiguity_items) if isinstance(ambiguity_items, list) else 0
    report["endnote_ambiguity_count"] = ambiguity_count
    report["endnote_definition_ambiguities_sha256"] = sha256_file(ambiguity_path)
    atomic_write_json(output_dir / "footnote_candidates.json", report)
    page_review_required = (
        (bool(report["review_required"]) or bool(report.get("continuation_reviews")) or bool(audit.get("findings")))
        and report["footnote_mode"] != "disabled"
    )
    polish_semantic_blockers = audit.get("polish_semantic_blockers", [])
    polish_semantic_escalated = audit.get("polish_semantic_escalated", []) or []
    recovery_required = bool(polish_semantic_blockers)
    manifest = _build_prepare_manifest(_ManifestInputs(
        output_dir=output_dir,
        report=report,
        audit=audit,
        model=model,
        book_title=book_title,
        packet_path=packet_path,
        packet_sha256=packet_sha256,
        preparation_evidence_sha256=preparation_evidence_sha256,
        unit_context_files=unit_context_files,
        ambiguity_count=ambiguity_count,
        page_review_required=page_review_required,
        polish_semantic_blockers=polish_semantic_blockers,
        recovery_required=recovery_required,
        polish_semantic_escalated=polish_semantic_escalated,
    ))
    from .footnote_shards import prepare_review_shards

    prepare_review_shards(output_dir, report, manifest, config)
    manifest_path = output_dir / "footnote_subagent_manifest.json"
    atomic_write_json(manifest_path, manifest)

    prompt = _render_review_prompt(
        book_title,
        report,
        ambiguity_count=ambiguity_count,
        page_review_required=page_review_required,
        audit=audit,
        recovery_required=recovery_required,
        polish_semantic_blockers=polish_semantic_blockers,
        model=model,
        polish_semantic_escalated=polish_semantic_escalated,
    )
    if manifest["worker_handoffs"]:
        prompt = (
            "Operator reference only. Dispatch the pending scoped worker prompts listed in "
            "footnote_subagent_manifest.json. Workers must write only their own decisions. "
            "After every shard is ready, run footnote-merge, footnote-validate and footnote-apply. "
            "Handle any centralized endnote ambiguities separately.\n\n" + prompt
        )
    prompt_path = output_dir / "footnote_subagent_prompt.md"
    atomic_write_text(prompt_path, prompt)
    return {
        "report": output_dir / "footnote_candidates.json",
        "manifest": manifest_path,
        "prompt": prompt_path,
        "review_packet": output_dir / packet_path,
    }


def prepare_footnote_subagent(
    output_dir: Path,
    *,
    book_title: str,
    config: Optional[Mapping[str, Any]] = None,
    mode: Optional[str] = None,
    bottom_ratio: Optional[float] = None,
    bottom_intersection_ratio: Optional[float] = None,
    context_blocks: Optional[int] = None,
    auto_accept: Optional[bool] = None,
    native_max_font_ratio: Optional[float] = None,
) -> dict[str, Path]:
    """Write the compact Subagent hand-off for ambiguous layout windows."""
    output_dir = Path(output_dir)
    context = _load_footnote_prepare_context(
        output_dir,
        book_title=book_title,
        config=config,
        mode=mode,
        bottom_ratio=bottom_ratio,
        bottom_intersection_ratio=bottom_intersection_ratio,
        context_blocks=context_blocks,
        auto_accept=auto_accept,
        native_max_font_ratio=native_max_font_ratio,
    )
    audit = _resolve_result_audit(
        context,
        output_dir=output_dir,
        config=config,
        selected_page_dir=context.selected_page_dir,
    )
    return _write_footnote_prepare_artifacts(
        output_dir,
        report=context.report,
        audit=audit,
        model=context.model,
        book_title=book_title,
        config=config,
    )


def scan_footnote_candidates(
    output_dir: Path,
    *,
    book_title: str,
    config: Optional[Mapping[str, Any]] = None,
    mode: Optional[str] = None,
    bottom_ratio: Optional[float] = None,
    bottom_intersection_ratio: Optional[float] = None,
    context_blocks: Optional[int] = None,
    auto_accept: Optional[bool] = None,
    native_max_font_ratio: Optional[float] = None,
) -> dict[str, Any]:
    """Run the layout candidate scan before ``refine-local``.

    The candidate report depends only on ``pages/`` and its layout sidecars,
    so the visual review windows can be prepared while the TOC Subagent is
    still running.  The later ``footnote-prepare`` performs the same scan and
    then adds the refined-unit scope; this dry run never writes decisions or
    requires ``ocr_markdown/``.
    """
    return prepare_footnote_candidates(
        output_dir,
        config=config,
        mode=mode,
        bottom_ratio=bottom_ratio,
        bottom_intersection_ratio=bottom_intersection_ratio,
        context_blocks=context_blocks,
        auto_accept=auto_accept,
        native_max_font_ratio=native_max_font_ratio,
    )


__all__ = ["prepare_footnote_subagent", "scan_footnote_candidates"]
