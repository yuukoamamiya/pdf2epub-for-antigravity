"""Bind supplemental candidates, headings and review attempts."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Mapping

from ..workflow_contracts import sha256_file, sha256_text
from .footnote_recovery_evidence import (
    _NUMBERED_LINE_PREFIX_RE,
    _sidecar_block_digest,
)
from .footnote_result_audit import _task_id
from .footnote_structure import FOOTNOTE_STRUCTURE_EXEMPT_TYPES


def _admit_leading_superscripts(
    audit: dict[str, Any],
    report: Mapping[str, Any],
    *,
    output_dir: Path,
    exact_sidecars: Mapping[Any, Any],
    unit_by_page: Mapping[int, Mapping[str, Any]],
    source_texts: Mapping[str, str],
    known_task_ids: set[str],
) -> None:
    """Admit generic Text blocks that begin with an explicit numeric superscript."""
    for page_row in report.get("pages", []) or []:
        if not isinstance(page_row, Mapping):
            continue
        page = int(page_row.get("page", 0))
        for candidate in page_row.get("candidates", []) or []:
            if (
                not isinstance(candidate, Mapping)
                or candidate.get("leading_superscript_review") is not True
                or str(candidate.get("label") or "").strip().casefold() != "text"
            ):
                continue
            source = str(candidate.get("source") or "primary")
            block_index = int(candidate.get("block", -1))
            sidecar_entry = exact_sidecars.get(page, {}).get(source)
            if not isinstance(sidecar_entry, Mapping):
                raise ValueError(f"result-audit candidate has no exact {source} sidecar mapping for page {page}")
            sidecar_rel = str(sidecar_entry.get("path") or "")
            sidecar_path = output_dir / sidecar_rel
            try:
                sidecar_data = json.loads(sidecar_path.read_text(encoding="utf-8"))
                block_data = sidecar_data["blocks"][block_index]
            except (OSError, UnicodeError, json.JSONDecodeError, KeyError, IndexError, TypeError):
                continue
            block_digest = _sidecar_block_digest(sidecar_entry.get("sha256"), block_data)
            unit = unit_by_page.get(page, {})
            unit_names = [str(name) for name in (unit.get("part_files") or [unit.get("name")]) if name]
            block_text = str(block_data.get("text") or block_data.get("html") or "")
            block_signature = "".join(char.casefold() for char in block_text if char.isalnum())
            exact_source_names = []
            if len(block_signature) >= 65:
                for name in unit_names:
                    text = source_texts.get(name, "")
                    source_signature = "".join(char.casefold() for char in text if char.isalnum())
                    if block_signature[:65] in source_signature:
                        exact_source_names.append(name)
            file = exact_source_names[0] if len(exact_source_names) == 1 else ""
            identity = f"leading_superscript:{file}:{page}:{source}:{block_index}:{block_digest}"
            task_id = "fra-" + sha256_text(identity)[:20]
            if task_id in known_task_ids:
                continue
            audit.setdefault("findings", []).append({
                "task_id": task_id,
                "code": "leading_superscript_note_candidate",
                "file": file,
                "line": None,
                "page": page,
                "key": str(candidate.get("key") or ""),
                "evidence_sha256": block_digest,
                "evidence_excerpt": str(candidate.get("text") or "")[:280],
                "detail": "A generic OCR Text block begins with an explicit numeric superscript and needs visual role classification.",
                "requires_visual_review": True,
                "source_address": {"page": page, "source": source, "block": block_index, "sidecar": sidecar_rel, "sidecar_sha256": sidecar_entry.get("sha256")},
                "unit_scope": str(unit_by_page.get(page, {}).get("chapter_id") or file),
                "candidate_refs": [{"page": page, "source": source, "block": block_index}],
            })
            known_task_ids.add(task_id)


def _add_supplemental_note_tasks(
    audit: dict[str, Any],
    *,
    source_texts: Mapping[str, str],
) -> None:
    """Add separately scoped definition tasks for same-key numbered source lines."""
    # A residual body marker and a short same-key numbered definition are
    # separate evidence. Preserve the exact marker task, while creating a
    # separately scoped definition task so the numbered candidate can be
    # classified from its own OCR block (for example a short "17. Ebd.").
    existing_note_tasks = {
        (str(item.get("file") or ""), str(item.get("key") or ""))
        for item in audit.get("findings", []) if isinstance(item, Mapping)
        and item.get("code") == "suspected_numbered_note_definition"
    }
    supplemental_note_tasks: list[dict[str, Any]] = []
    for marker_task in list(audit.get("findings", [])):
        if not isinstance(marker_task, Mapping) or marker_task.get("code") != "unexplained_numeric_superscript":
            continue
        file = str(marker_task.get("file") or "")
        key = str(marker_task.get("key") or "")
        if not file or not key or (file, key) in existing_note_tasks:
            continue
        source_lines = source_texts.get(file, "").splitlines()
        for line_number, source_line in enumerate(source_lines, 1):
            numbered = _NUMBERED_LINE_PREFIX_RE.match(source_line)
            if not numbered or numbered.group("key") != key:
                continue
            excerpt = source_line.strip()
            evidence_hash = sha256_text(excerpt)
            identity = "supplemental-numbered-definition=" + evidence_hash
            supplemental_note_tasks.append({
                **dict(marker_task),
                "task_id": _task_id("suspected_numbered_note_definition", file, line_number, evidence_hash, identity),
                "code": "suspected_numbered_note_definition",
                "line": line_number,
                "evidence_sha256": evidence_hash,
                "evidence_excerpt": excerpt,
                "evidence_origin": "normalized_target",
                "detail": f"Numbered block {key} remains a possible unnormalized note definition.",
                "candidate_refs": [],
                "pages": [],
                "source_address": None,
            })
    audit.setdefault("findings", []).extend(supplemental_note_tasks)


def _bind_supplemental_candidates(
    audit: dict[str, Any],
    report: dict[str, Any],
    *,
    output_dir: Path,
    records: list[Mapping[str, Any]],
    source_texts: Mapping[str, str],
    exact_sidecars: Mapping[Any, Any],
) -> None:
    """Re-admit numbered notes only when a long source line matches one exact block."""
    # A failed apply can identify a numbered note-like block that the normal
    # geometric candidate rules did not admit (for example an OCR `Text`
    # block parsed as an ordered list). Re-admit only when a long source line
    # matches that exact generic sidecar block; the visual decision remains
    # required and the admitted candidate participates in the ordinary plan.
    for audit_task in audit.get("findings", []):
        if not isinstance(audit_task, Mapping) or audit_task.get("code") not in {
            "suspected_numbered_note_definition", "unexplained_numeric_superscript",
            "unexplained_unicode_superscript", "scoped_numbering_gap",
        }:
            continue
        file = str(audit_task.get("file") or "")
        source_text = source_texts.get(file, "")
        source_lines = source_text.splitlines()
        line_number = int(audit_task.get("line") or 0)
        source_line = source_lines[line_number - 1].strip() if 0 < line_number <= len(source_lines) else ""
        key = str(audit_task.get("key") or "")
        if not key:
            continue
        numbered_lines = []
        for candidate_line in source_lines:
            numbered = _NUMBERED_LINE_PREFIX_RE.match(candidate_line)
            if numbered and numbered.group("key") == key:
                numbered_lines.append(candidate_line.strip())
        if (
            audit_task.get("evidence_origin") == "normalized_target"
            and audit_task.get("code") in {
                "suspected_numbered_note_definition",
                "unexplained_numeric_superscript",
                "unexplained_unicode_superscript",
            }
            and source_line
        ):
            candidate_sources = [source_line]
        else:
            candidate_sources = numbered_lines
        if not candidate_sources:
            audit_task["context_status"] = "supplemental_numbered_source_line_unavailable"
            continue
        source_signatures = {
            "".join(char.casefold() for char in candidate_source if char.isalnum()): candidate_source
            for candidate_source in candidate_sources
        }
        record = next((item for item in records if str(item.get("name") or "") == file), {})
        if str(record.get("type") or "") in FOOTNOTE_STRUCTURE_EXEMPT_TYPES:
            audit_task["context_status"] = "structure_exempt_unit"
            continue
        matches = []
        for page in range(int(record.get("start_page") or 0), int(record.get("end_page") or 0) + 1):
            for source in ("primary", "secondary"):
                sidecar_entry = exact_sidecars.get(page, {}).get(source)
                if not isinstance(sidecar_entry, Mapping):
                    continue
                try:
                    sidecar_data = json.loads((output_dir / str(sidecar_entry["path"])).read_text(encoding="utf-8"))
                except (OSError, UnicodeError, json.JSONDecodeError, KeyError, TypeError):
                    continue
                for block_index, block_data in enumerate(sidecar_data.get("blocks", [])):
                    if not isinstance(block_data, Mapping) or str(block_data.get("label") or "").strip().casefold() != "text":
                        continue
                    block_text = str(block_data.get("text") or block_data.get("html") or "")
                    block_signature = "".join(char.casefold() for char in block_text if char.isalnum())
                    exact_match = block_signature in source_signatures
                    long_containment = any(
                        len(signature) >= 40 and len(block_signature) >= 40
                        and (signature in block_signature or block_signature in signature)
                        for signature in source_signatures
                    )
                    if not exact_match and not long_containment:
                        continue
                    source_match = next((candidate_source for signature, candidate_source in source_signatures.items() if exact_match and signature == block_signature), source_line)
                    matches.append((page, source, block_index, block_data, sidecar_entry, block_text, source_match))
        if len(matches) != 1:
            audit_task["context_status"] = "supplemental_source_signature_ambiguous" if matches else "supplemental_source_signature_unmatched"
            continue
        page, source, block_index, block_data, sidecar_entry, block_text, source_line = matches[0]
        block_digest = _sidecar_block_digest(sidecar_entry["sha256"], block_data)
        page_row = next((row for row in report.get("pages", []) or [] if isinstance(row, Mapping) and int(row.get("page", 0)) == page), None)
        if not isinstance(page_row, dict):
            continue
        # Preserve the original semantic finding identity alongside the
        # sidecar address used for visual-review freshness. The resulting
        # block decision uses ``block_text`` rather than ``source_line``.
        page_field = "secondary_only_candidates" if source == "secondary" else "candidates"
        candidates = page_row.setdefault(page_field, [])
        if not any(
            isinstance(item, Mapping)
            and int(item.get("block", -1)) == block_index
            and str(item.get("source") or "primary") == source
            for item in candidates
        ):
            candidates.append({
                "page": page,
                "source": source,
                "block": block_index,
                "order": block_data.get("order", block_index),
                "label": str(block_data.get("label") or "Text"),
                "bbox": block_data.get("bbox"),
                "key": key,
                "confidence": "review",
                "disposition": "review_required",
                "text": block_text[:240],
                "result_audit_admitted": True,
                "review_reason": "supplemental_result_audit_admission",
            })
        audit_task["source_task_id"] = str(audit_task.get("task_id") or "")
        audit_task["source_evidence_sha256"] = str(audit_task.get("evidence_sha256") or "")
        audit_task["evidence_origin"] = "source_sidecar"
        audit_task["evidence_sha256"] = block_digest
        audit_task["source_address"] = {
            "page": page,
            "source": source,
            "block": block_index,
            "sidecar": sidecar_entry["path"],
            "sidecar_sha256": sidecar_entry["sha256"],
        }
        audit_task["candidate_refs"] = [{"page": page, "source": source, "block": block_index}]
        audit_task["pages"] = [page]
        audit_task["context_status"] = "supplemental_candidate_admitted"


def _bind_heading_tasks(
    audit: dict[str, Any],
    *,
    output_dir: Path,
    exact_sidecars: Mapping[Any, Any],
    selected_page_dir: Path,
) -> None:
    """Bind heading-in-note tasks to their exact sidecar and page evidence."""
    from .footnote_source import project_footnote_source_text

    # A TOC-title-in-note result task already carries the exact source block
    # selected by the edit plan. Bind that task to the current page sidecar so
    # its visual exception can use the ordinary validation/apply gate.
    for audit_task in audit.get("findings", []):
        if not isinstance(audit_task, dict) or audit_task.get("code") not in {
            "confirmed_toc_heading_in_note", "suspected_heading_in_note",
        }:
            continue
        refs = audit_task.get("candidate_refs")
        if not isinstance(refs, list) or len(refs) != 1 or not isinstance(refs[0], Mapping):
            audit_task["context_status"] = "heading_source_address_unavailable"
            continue
        ref = refs[0]
        try:
            page, source, block_index = int(ref["page"]), str(ref.get("source") or "primary"), int(ref["block"])
        except (KeyError, TypeError, ValueError):
            audit_task["context_status"] = "heading_source_address_invalid"
            continue
        sidecar_entry = exact_sidecars.get(page, {}).get(source)
        if not isinstance(sidecar_entry, Mapping):
            audit_task["context_status"] = "heading_sidecar_unavailable"
            continue
        try:
            sidecar_data = json.loads((output_dir / str(sidecar_entry["path"])).read_text(encoding="utf-8"))
            block_data = sidecar_data["blocks"][block_index]
        except (OSError, UnicodeError, json.JSONDecodeError, KeyError, IndexError, TypeError):
            audit_task["context_status"] = "heading_sidecar_block_unavailable"
            continue
        block_digest = _sidecar_block_digest(sidecar_entry["sha256"], block_data)
        source_file = str(audit_task.get("source_file") or "")
        source_path = output_dir / "ocr_markdown" / source_file if source_file else None
        if not source_file or Path(source_file).name != source_file or source_path is None or not source_path.is_file():
            audit_task["context_status"] = "heading_source_markdown_unavailable"
            continue
        audit_task["source_task_id"] = str(audit_task.get("task_id") or "")
        audit_task["source_evidence_sha256"] = str(audit_task.get("evidence_sha256") or "")
        audit_task["evidence_origin"] = "source_sidecar"
        audit_task["evidence_sha256"] = block_digest
        audit_task["source_address"] = {
            "page": page, "source": source, "block": block_index,
            "sidecar": str(sidecar_entry["path"]),
            "sidecar_sha256": str(sidecar_entry["sha256"]),
        }
        audit_task["evidence_source_file"] = source_file
        audit_task["evidence_file_sha256"] = sha256_file(source_path)
        page_markdown = selected_page_dir / f"page_{page:03d}.md"
        if page_markdown.is_file():
            audit_task["evidence_page_file"] = page_markdown.resolve().relative_to(output_dir.resolve()).as_posix()
            audit_task["evidence_page_sha256"] = sha256_file(page_markdown)
        span = audit_task.get("source_span")
        try:
            start, end = int(span[0]), int(span[1])
            source_bytes = source_path.read_bytes()
            projected_source = project_footnote_source_text(source_bytes)
            audit_task["evidence_source_span_sha256"] = sha256_text(projected_source[start:end])
        except (TypeError, ValueError, IndexError, OSError, UnicodeError):
            audit_task["context_status"] = "heading_source_span_unverifiable"
            audit_task.pop("evidence_source_span_sha256", None)
            continue
        audit_task["context_status"] = "exact_heading_source_page_resolved"


def _link_marker_candidates(
    audit: dict[str, Any],
) -> None:
    """Link same-scope marker and definition tasks without moving the body block."""
    note_candidates_by_scope_key: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for audit_task in audit.get("findings", []):
        if not isinstance(audit_task, Mapping) or audit_task.get("code") != "suspected_numbered_note_definition":
            continue
        scope_key = (str(audit_task.get("unit_scope") or audit_task.get("file") or ""), str(audit_task.get("key") or ""))
        note_candidates_by_scope_key.setdefault(scope_key, []).extend(
            dict(ref) for ref in audit_task.get("candidate_refs", []) if isinstance(ref, Mapping)
        )
    for audit_task in audit.get("findings", []):
        if not isinstance(audit_task, dict) or audit_task.get("code") not in {
            "unexplained_numeric_superscript", "unexplained_unicode_superscript",
        }:
            continue
        scope_key = (str(audit_task.get("unit_scope") or audit_task.get("file") or ""), str(audit_task.get("key") or ""))
        linked = note_candidates_by_scope_key.get(scope_key, [])
        refs = audit_task.setdefault("candidate_refs", [])
        known = {
            (int(ref.get("page", -1)), str(ref.get("source") or "primary"), int(ref.get("block", -1)))
            for ref in refs if isinstance(ref, Mapping)
        }
        for ref in linked:
            address = (int(ref.get("page", -1)), str(ref.get("source") or "primary"), int(ref.get("block", -1)))
            if address not in known:
                refs.append(ref)
                known.add(address)


def _annotate_review_attempts(
    audit: dict[str, Any],
    prior_audit_reviews: Any,
    *,
    output_dir: Path | None = None,
) -> None:
    """Apply the review-attempt counter and recompute the audit status.

    Attempts are persisted in ``review_escalation.json`` so rebuilding the
    prepared manifest or the result audit cannot reset them.
    """
    audit["findings"].sort(key=lambda item: str(item.get("task_id")))
    prior_outcomes = {
        str(item.get("task_id")): str(item.get("outcome") or "")
        for item in prior_audit_reviews if isinstance(item, Mapping)
    } if isinstance(prior_audit_reviews, list) else {}
    for task in audit["findings"]:
        task_id = str(task.get("task_id"))
        attempt = 2 if prior_outcomes.get(task_id) == "review_required" else 1
        if output_dir is not None and task_id:
            from ..review_escalation import escalation_for

            persisted = escalation_for(
                output_dir,
                task="footnote",
                file=str(task.get("file") or ""),
                kind=f"result_audit:{task_id}",
            )
            if persisted is not None and persisted.retry_count >= 1:
                attempt = 2
        task["review_attempt"] = attempt
    escalated = bool(audit.get("polish_semantic_escalated"))
    audit["valid"] = not audit["findings"] and not audit.get("polish_semantic_blockers") and not escalated
    audit["status"] = (
        "blocked" if audit.get("polish_semantic_blockers")
        else "human_review_required" if escalated
        else "review_required" if audit["findings"] else "validated"
    )
