"""Restore admitted footnote candidates and relocate successful decisions."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Mapping, Optional

from ..workflow_contracts import atomic_write_json, sha256_file, sha256_text
from .footnote_recovery_evidence import (
    _block_content_hash,
    _sidecar_block_digest,
)


def _load_explicit_part_page_ranges(output_dir: Path) -> dict[str, tuple[int, int]]:
    """Read only valid, explicit part-to-page ranges from current progress."""
    try:
        progress = json.loads((output_dir / "ocr_markdown" / "tree_progress.json").read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError):
        return {}
    ranges: dict[str, tuple[int, int]] = {}
    for unit in progress.get("units", []) if isinstance(progress, Mapping) else []:
        if not isinstance(unit, Mapping):
            continue
        chapter_range = unit.get("page_range")
        raw_parts = unit.get("part_page_ranges")
        if not isinstance(chapter_range, list) or len(chapter_range) != 2 or not isinstance(raw_parts, Mapping):
            continue
        try:
            chapter_start, chapter_end = int(chapter_range[0]), int(chapter_range[1])
        except (TypeError, ValueError):
            continue
        for name, value in raw_parts.items():
            if not isinstance(value, list) or len(value) != 2:
                continue
            try:
                start, end = int(value[0]), int(value[1])
            except (TypeError, ValueError):
                continue
            if chapter_start <= start <= end <= chapter_end and Path(str(name)).name == str(name):
                ranges[str(name)] = (start, end)
    return ranges


def _ensure_report_page_row(report: dict[str, Any], page_num: int) -> dict[str, Any]:
    page_row = next(
        (
            row
            for row in report.get("pages", []) or []
            if isinstance(row, dict) and int(row.get("page", 0)) == page_num
        ),
        None,
    )
    if page_row is None:
        page_row = {"page": page_num, "candidates": [], "secondary_only_candidates": []}
        report.setdefault("pages", []).append(page_row)
    return page_row


def _append_page_candidate_if_missing(
    report: dict[str, Any],
    *,
    page: int,
    source: str,
    block_index: int,
    candidate: dict[str, Any],
) -> dict[str, Any]:
    page_row = _ensure_report_page_row(report, page)
    field = "secondary_only_candidates" if source == "secondary" else "candidates"
    rows = page_row.setdefault(field, [])
    if not any(
        isinstance(item, Mapping)
        and int(item.get("block", -1)) == block_index
        and str(item.get("source") or "primary") == source
        for item in rows
    ):
        rows.append(candidate)
    return page_row


def _verify_reviewed_task_source_evidence(
    reviewed: Mapping[str, Any],
    *,
    output_dir: Path,
    owner_name: str,
) -> tuple[bool, Optional[str]]:
    if reviewed.get("evidence_origin") != "source_markdown":
        return True, None
    if not owner_name or Path(owner_name).name != owner_name:
        return False, None
    owner_path = output_dir / "ocr_markdown" / owner_name
    if not owner_path.is_file():
        return False, None
    current_file_sha = sha256_file(owner_path)
    if reviewed.get("code") == "polish_semantic_issue":
        excerpt = str(reviewed.get("evidence_excerpt") or "")
        excerpt_name = str(reviewed.get("polish_raw_source_file") or owner_name)
        excerpt_path = (
            output_dir / "ocr_markdown" / excerpt_name
            if Path(excerpt_name).name == excerpt_name
            else owner_path
        )
        try:
            excerpt_text = excerpt_path.read_text(encoding="utf-8")
        except (OSError, UnicodeError):
            excerpt_text = ""
        polish_issue = reviewed.get("polish_issue") if isinstance(reviewed.get("polish_issue"), Mapping) else {}
        raw_excerpt_hash = polish_issue.get("raw_source_excerpt_sha256")
        if (
            not excerpt
            or excerpt_text.count(excerpt) != 1
            or (raw_excerpt_hash and sha256_text(excerpt) != raw_excerpt_hash)
        ):
            return False, None
        return True, current_file_sha

    matches_existing_file = current_file_sha == reviewed.get("evidence_file_sha256")
    matches_span = False
    span = reviewed.get("source_span")
    if (
        not matches_existing_file
        and reviewed.get("evidence_source_span_sha256")
        and isinstance(span, (list, tuple))
        and len(span) == 2
    ):
        try:
            from .footnote_source import project_footnote_source_text

            span_start, span_end = int(span[0]), int(span[1])
            projected = project_footnote_source_text(owner_path.read_bytes())
            span_hash = sha256_text(projected[span_start:span_end])
            matches_span = span_hash == reviewed.get("evidence_source_span_sha256")
        except (OSError, UnicodeError, TypeError, ValueError):
            matches_span = False
    if matches_existing_file or matches_span:
        return True, current_file_sha
    return False, None


def _reconcile_reviewed_candidate_tasks(
    audit: dict[str, Any],
    *,
    output_dir: Path,
    prior_result_audit: Mapping[str, Any],
    exact_sidecars: Mapping[Any, Any],
    prior_review_data: Mapping[str, Any],
    records: list[Mapping[str, Any]],
    part_ranges: Mapping[str, tuple[int, int]],
) -> None:
    restored_review_tasks = [
        item for item in [
            *(prior_result_audit.get("reviewed_candidate_tasks", []) if isinstance(prior_result_audit.get("reviewed_candidate_tasks"), list) else []),
            *(prior_result_audit.get("applied_result_audit_review_tasks", []) if isinstance(prior_result_audit.get("applied_result_audit_review_tasks"), list) else []),
        ] if isinstance(item, Mapping) and item.get("task_id")
    ]
    audit["reviewed_candidate_tasks"] = list({str(item["task_id"]): dict(item) for item in restored_review_tasks}.values())
    dropped_review_ids: set[str] = set()
    decisions_changed = False

    for reviewed in audit["reviewed_candidate_tasks"]:
        if reviewed.get("evidence_origin") == "normalized_target":
            from .footnote_result_review import resolve_audit_target_dir

            owner = str(reviewed.get("file") or "")
            expected_target_sha = str(reviewed.get("evidence_target_sha256") or "")
            target_root = (
                resolve_audit_target_dir(
                    output_dir,
                    file_name=owner,
                    expected_file_sha256=expected_target_sha,
                )
                if owner and Path(owner).name == owner and expected_target_sha
                else None
            )
            target_path = (target_root / owner) if target_root is not None else None
            if (
                target_path is None
                or not target_path.is_file()
                or sha256_file(target_path) != expected_target_sha
            ):
                dropped_review_ids.add(str(reviewed.get("task_id") or ""))
                continue

        address = reviewed.get("source_address")
        expected_hash = str(reviewed.get("block_content_sha256") or "")
        if not isinstance(address, Mapping) or not expected_hash:
            continue
        try:
            old_page = int(address["page"])
            old_source = str(address.get("source") or "primary")
        except (KeyError, TypeError, ValueError):
            continue
        owner = str(reviewed.get("file") or "")
        unit = next((record for record in records if str(record.get("name") or "") == owner), None)
        if unit is None:
            unit = next((record for record in records if int(record.get("start_page", -1)) <= old_page <= int(record.get("end_page", -1))), None)
        owner_name = str(unit.get("name") or owner) if unit else owner
        start, end = part_ranges.get(
            owner_name,
            (int(unit.get("start_page", old_page)), int(unit.get("end_page", old_page))),
        ) if unit else (old_page, old_page)
        allowed = set(range(start, end + 1))
        matches = []
        for candidate_page, sources in exact_sidecars.items():
            if int(candidate_page) not in allowed or not isinstance(sources, Mapping):
                continue
            entry = sources.get(old_source)
            if not isinstance(entry, Mapping):
                continue
            try:
                data = json.loads((output_dir / str(entry["path"])).read_text(encoding="utf-8"))
            except (OSError, UnicodeError, json.JSONDecodeError, TypeError):
                continue
            for index, block in enumerate(data.get("blocks", []) if isinstance(data, Mapping) else []):
                if isinstance(block, Mapping) and _block_content_hash(block) == expected_hash:
                    matches.append((int(candidate_page), index, entry, block))

        if len(matches) == 1:
            new_page, new_block, entry, block = matches[0]
            reviewed["source_address"] = {
                "page": new_page,
                "source": old_source,
                "block": new_block,
                "sidecar": entry.get("path"),
                "sidecar_sha256": entry.get("sha256"),
            }
            reviewed["evidence_sha256"] = _sidecar_block_digest(entry.get("sha256"), block)
            source_ok, current_file_sha = _verify_reviewed_task_source_evidence(
                reviewed, output_dir=output_dir, owner_name=owner_name,
            )
            if not source_ok:
                dropped_review_ids.add(str(reviewed.get("task_id") or ""))
                continue
            if current_file_sha is not None:
                reviewed["evidence_file_sha256"] = current_file_sha
            for raw in prior_review_data.get("result_audit_reviews", []) if isinstance(prior_review_data, Mapping) else []:
                if isinstance(raw, dict) and str(raw.get("task_id") or "") == str(reviewed.get("task_id")):
                    raw["evidence_sha256"] = reviewed["evidence_sha256"]
                    candidate_ref = raw.get("candidate_ref")
                    if isinstance(candidate_ref, Mapping) and (
                        int(candidate_ref.get("page", -1)) == old_page
                        and str(candidate_ref.get("source") or "primary") == old_source
                        and int(candidate_ref.get("block", -1)) == int(address.get("block", -2))
                    ):
                        raw["candidate_ref"] = {"page": new_page, "source": old_source, "block": new_block}
                    decisions_changed = True
        elif matches or old_page in exact_sidecars:
            dropped_review_ids.add(str(reviewed.get("task_id") or ""))

    if dropped_review_ids:
        audit["reviewed_candidate_tasks"] = [
            item for item in audit["reviewed_candidate_tasks"]
            if str(item.get("task_id") or "") not in dropped_review_ids
        ]
        if isinstance(prior_review_data, dict):
            prior_review_data["result_audit_reviews"] = [
                item for item in prior_review_data.get("result_audit_reviews", [])
                if not isinstance(item, Mapping) or str(item.get("task_id") or "") not in dropped_review_ids
            ]
            decisions_changed = True
    if decisions_changed and isinstance(prior_review_data, dict):
        atomic_write_json(output_dir / "footnote_decisions.json", prior_review_data)


def _record_admitted_candidate_mismatch(
    audit: dict[str, Any],
    report: dict[str, Any],
    *,
    output_dir: Path,
    saved: Mapping[str, Any],
    owner_file: str,
    page: int,
    source: str,
    block_index: int,
    sidecar_entry: Any,
    matches: list[tuple[int, str, int, Mapping[str, Any], Mapping[str, Any]]],
    expected_hash: str,
) -> None:
    current = None
    if isinstance(sidecar_entry, Mapping):
        try:
            data = json.loads((output_dir / str(sidecar_entry["path"])).read_text(encoding="utf-8"))
            blocks = data.get("blocks", [])
            if 0 <= block_index < len(blocks) and isinstance(blocks[block_index], Mapping):
                current = blocks[block_index]
        except (OSError, UnicodeError, json.JSONDecodeError, KeyError, TypeError):
            current = None
    task_id = str(saved.get("task_id") or "")
    if not task_id:
        identity = f"{owner_file}:{page}:{source}:{block_index}:{expected_hash}"
        task_id = "fra-" + sha256_text(identity)[:20]
    current_sidecar = sidecar_entry if isinstance(sidecar_entry, Mapping) else {}
    current_address = {
        "page": page, "source": source, "block": block_index,
        "sidecar": current_sidecar.get("path"),
        "sidecar_sha256": current_sidecar.get("sha256"),
    }
    current_text = (
        str(current.get("text") or current.get("html") or "")
        if isinstance(current, Mapping)
        else str(saved.get("evidence_excerpt") or "")
    )
    review_refs = [{"page": page, "source": source, "block": block_index}]
    if len(matches) > 1:
        review_refs = []
        for match_page, match_source, match_block, _match_entry, match_data in matches:
            review_refs.append({"page": match_page, "source": match_source, "block": match_block})
            _append_page_candidate_if_missing(
                report,
                page=match_page,
                source=match_source,
                block_index=match_block,
                candidate={
                    "page": match_page, "source": match_source, "block": match_block,
                    "order": match_data.get("order", match_block),
                    "label": str(match_data.get("label") or "Text"),
                    "bbox": match_data.get("bbox"), "key": str(saved.get("key") or ""),
                    "confidence": "review", "disposition": "review_required",
                    "text": str(match_data.get("text") or match_data.get("html") or "")[:240],
                    "result_audit_admitted": True, "review_reason": "admitted_candidate_mapping_ambiguous",
                },
            )
        first_page, first_source, first_block, first_entry, first_data = matches[0]
        page, source, block_index = first_page, first_source, first_block
        current_sidecar = first_entry
        current_address = {
            "page": page, "source": source, "block": block_index,
            "sidecar": first_entry.get("path"), "sidecar_sha256": first_entry.get("sha256"),
        }
        current = first_data
        current_text = str(current.get("text") or current.get("html") or "")
    finding_digest = (
        _sidecar_block_digest(current_sidecar.get("sha256"), current)
        if isinstance(current, Mapping)
        else sha256_text(current_text)
    )
    _append_page_candidate_if_missing(
        report,
        page=page,
        source=source,
        block_index=block_index,
        candidate={
            "page": page, "source": source, "block": block_index,
            "order": current.get("order", block_index) if isinstance(current, Mapping) else block_index,
            "label": str(current.get("label") or "Text") if isinstance(current, Mapping) else "Text",
            "bbox": current.get("bbox") if isinstance(current, Mapping) else None,
            "key": str(saved.get("key") or ""), "confidence": "review",
            "disposition": "review_required", "text": current_text[:240],
            "result_audit_admitted": True,
            "review_reason": "admitted_candidate_evidence_changed",
        },
    )
    audit.setdefault("findings", []).append({
        "task_id": task_id,
        "code": "admitted_candidate_evidence_changed",
        "file": owner_file,
        "line": None,
        "page": page,
        "key": str(saved.get("key") or ""),
        "evidence_sha256": finding_digest,
        "detail": "Previously reviewed candidate evidence changed or maps ambiguously; review this candidate in its owning unit.",
        "requires_visual_review": True,
        "source_address": current_address,
        "evidence_origin": "source_sidecar",
        "unit_scope": owner_file,
        "candidate_refs": review_refs,
        "evidence_excerpt": current_text[:280],
        "evidence_target_sha256": None,
        "review_attempt": 1,
    })


def _restore_admitted_candidates(
    audit: dict[str, Any],
    report: dict[str, Any],
    *,
    output_dir: Path,
    prior_result_audit: Mapping[str, Any],
    exact_sidecars: Mapping[Any, Any],
    prior_review_data: Mapping[str, Any],
    records: list[Mapping[str, Any]],
) -> None:
    """Restore reviewed candidates using their owner unit and exact block evidence."""
    if not isinstance(prior_result_audit, Mapping):
        return
    part_ranges = _load_explicit_part_page_ranges(output_dir)
    _reconcile_reviewed_candidate_tasks(
        audit,
        output_dir=output_dir,
        prior_result_audit=prior_result_audit,
        exact_sidecars=exact_sidecars,
        prior_review_data=prior_review_data,
        records=records,
        part_ranges=part_ranges,
    )
    for saved in prior_result_audit.get("admitted_candidates", []) or []:
        if not isinstance(saved, Mapping) or not isinstance(saved.get("source_address"), Mapping):
            continue
        address = saved["source_address"]
        try:
            page = int(address["page"])
            source = str(address.get("source") or "primary")
            block_index = int(address["block"])
        except (KeyError, TypeError, ValueError):
            continue
        sidecar_entry = exact_sidecars.get(page, {}).get(source)
        owner_file = str(saved.get("file") or "")
        owner_unit = next((record for record in records if str(record.get("name") or "") == owner_file), None)
        if owner_unit is None:
            owner_unit = next((record for record in records if int(record.get("start_page", -1)) <= page <= int(record.get("end_page", -1))), None)
            if owner_unit is not None:
                owner_file = str(owner_unit.get("name") or "")
        allowed_pages = set()
        if owner_unit is not None:
            owner_name = str(owner_unit.get("name") or owner_file)
            start, end = part_ranges.get(owner_name, (int(owner_unit.get("start_page", page)), int(owner_unit.get("end_page", page))))
            allowed_pages.update(range(start, end + 1))
        else:
            allowed_pages.add(page)
        if page not in allowed_pages:
            sidecar_entry = None
        block_data = None
        if isinstance(sidecar_entry, Mapping):
            try:
                sidecar_data = json.loads((output_dir / str(sidecar_entry["path"])).read_text(encoding="utf-8"))
                blocks = sidecar_data.get("blocks", [])
                if 0 <= block_index < len(blocks):
                    possible = blocks[block_index]
                    if isinstance(possible, Mapping) and _block_content_hash(possible) == str(saved.get("block_content_sha256") or ""):
                        block_data = possible
            except (OSError, UnicodeError, json.JSONDecodeError, KeyError, IndexError, TypeError):
                block_data = None
        # Sidecar block indices can move during polish cleanup. Recover only
        # a unique exact content match from the successful apply receipt.
        if block_data is None:
            expected_hash = str(saved.get("block_content_sha256") or "")
            matches = []
            if expected_hash:
                for candidate_page, sources in exact_sidecars.items():
                    if int(candidate_page) not in allowed_pages:
                        continue
                    entry = sources.get(source)
                    if not isinstance(entry, Mapping):
                        continue
                    try:
                        data = json.loads((output_dir / str(entry["path"])).read_text(encoding="utf-8"))
                    except (OSError, UnicodeError, json.JSONDecodeError, KeyError, TypeError):
                        continue
                    for index, block in enumerate(data.get("blocks", []) if isinstance(data, Mapping) else []):
                        if isinstance(block, Mapping) and _block_content_hash(block) == expected_hash:
                            matches.append((int(candidate_page), source, index, entry, block))
                if len(matches) == 1:
                    page, source, block_index, sidecar_entry, block_data = matches[0]
                    address = {
                        **dict(address),
                        "page": page,
                        "source": source,
                        "block": block_index,
                        "sidecar": sidecar_entry.get("path"),
                        "sidecar_sha256": sidecar_entry.get("sha256"),
                    }
            if block_data is None:
                # Do not silently drop an approved candidate when evidence
                # changed or became ambiguous. Surface a scoped review task.
                _record_admitted_candidate_mismatch(
                    audit,
                    report,
                    output_dir=output_dir,
                    saved=saved,
                    owner_file=owner_file,
                    page=page,
                    source=source,
                    block_index=block_index,
                    sidecar_entry=sidecar_entry,
                    matches=matches,
                    expected_hash=expected_hash,
                )
                continue
        if isinstance(sidecar_entry, Mapping):
            address = {**dict(address), "sidecar": sidecar_entry.get("path"), "sidecar_sha256": sidecar_entry.get("sha256")}
        key = str(saved.get("key") or "")
        block_text = str(block_data.get("text") or block_data.get("html") or "") if isinstance(block_data, Mapping) else ""
        _append_page_candidate_if_missing(
            report,
            page=page,
            source=source,
            block_index=block_index,
            candidate={
                "page": page, "source": source, "block": block_index,
                "order": block_data.get("order", block_index) if isinstance(block_data, Mapping) else block_index,
                "label": str(block_data.get("label") or "Text") if isinstance(block_data, Mapping) else "Text",
                "bbox": block_data.get("bbox") if isinstance(block_data, Mapping) else None,
                "key": key, "confidence": "review", "disposition": "review_required",
                "text": block_text[:240], "result_audit_admitted": True,
                "review_reason": "preserved_exact_result_audit_admission",
            },
        )


def _match_decision_evidence(
    decision: Mapping[str, Any],
    old: tuple[int, str, int],
    evidence_rows: list[Any],
) -> Optional[Mapping[str, Any]]:
    for item in evidence_rows:
        if not isinstance(item, Mapping):
            continue
        try:
            address = (int(item.get("page", -1)), str(item.get("source") or "primary"), int(item.get("block", -1)))
        except (TypeError, ValueError):
            continue
        if (
            address == old
            and str(item.get("role") or "") == str(decision.get("role") or "")
            and str(item.get("key") or "") == str(decision.get("key") or "")
        ):
            return item
    return None


def _restore_successful_decision_addresses(
    audit: dict[str, Any],
    *,
    report: dict[str, Any],
    output_dir: Path,
    receipt: Mapping[str, Any],
    review_data: Mapping[str, Any],
    records: list[Mapping[str, Any]],
    exact_sidecars: Mapping[Any, Any],
    admitted_candidate_addresses: set[tuple[int, str, int]],
) -> None:
    """Rebase prior decisions only when their exact content has one local owner."""
    if receipt.get("valid") is not True or receipt.get("status") != "validated":
        return
    evidence_rows = receipt.get("decision_evidence")
    decisions = review_data.get("decisions")
    if not isinstance(evidence_rows, list) or not isinstance(decisions, list):
        return
    part_ranges = _load_explicit_part_page_ranges(output_dir)
    changed = False
    for decision in decisions:
        if not isinstance(decision, dict):
            continue
        try:
            old = (int(decision["page"]), str(decision.get("source") or "primary"), int(decision["block"]))
        except (KeyError, TypeError, ValueError):
            continue
        if old in admitted_candidate_addresses:
            continue
        saved = _match_decision_evidence(decision, old, evidence_rows)
        if not isinstance(saved, Mapping) or not saved.get("block_content_sha256"):
            continue
        owner = str(saved.get("file") or "")
        record = next((item for item in records if str(item.get("name") or "") == owner), None)
        if record is None:
            possible_owners = [item for item in records if int(item.get("start_page", -1)) <= old[0] <= int(item.get("end_page", -1))]
            unique_names = {str(item.get("name") or "") for item in possible_owners}
            record = possible_owners[0] if len(unique_names) == 1 and possible_owners else None
            owner = str(record.get("name") or "") if record else ""
        owner_resolved = record is not None
        if record is None:
            # Without an unambiguous owner, exact same-address reuse remains
            # possible, but block relocation across overlapping parts is not.
            start = end = old[0]
        else:
            start, end = part_ranges.get(owner, (int(record.get("start_page", old[0])), int(record.get("end_page", old[0]))))
        allowed_pages = set(range(start, end + 1))
        # Preserve exact same-address content without requiring uniqueness
        # against duplicate text elsewhere in the owner unit.
        direct_entry = exact_sidecars.get(old[0], {}).get(old[1])
        direct_block = None
        if isinstance(direct_entry, Mapping):
            try:
                direct_data = json.loads((output_dir / str(direct_entry["path"])).read_text(encoding="utf-8"))
                direct_block = direct_data["blocks"][old[2]]
            except (OSError, UnicodeError, json.JSONDecodeError, KeyError, IndexError, TypeError):
                direct_block = None
        if isinstance(direct_block, Mapping) and _block_content_hash(direct_block) == str(saved["block_content_sha256"]):
            continue
        matches = []
        if owner_resolved:
            for page, sources in exact_sidecars.items():
                if int(page) not in allowed_pages:
                    continue
                entry = sources.get(old[1]) if isinstance(sources, Mapping) else None
                if not isinstance(entry, Mapping):
                    continue
                try:
                    sidecar = json.loads((output_dir / str(entry["path"])).read_text(encoding="utf-8"))
                except (OSError, UnicodeError, json.JSONDecodeError, TypeError):
                    continue
                for index, block in enumerate(sidecar.get("blocks", []) if isinstance(sidecar, Mapping) else []):
                    if isinstance(block, Mapping) and _block_content_hash(block) == str(saved["block_content_sha256"]):
                        matches.append((int(page), index))
        if len(matches) == 1:
            new_page, new_block = matches[0]
            if (new_page, new_block) != (old[0], old[2]):
                decision["page"], decision["block"] = new_page, new_block
                changed = True
        else:
            task_id = "fra-" + sha256_text(f"decision:{owner}:{old[1]}:{saved['block_content_sha256']}")[:20]
            refs = [{"page": page, "source": old[1], "block": block} for page, block in matches]
            current_address = old
            current_entry = direct_entry
            current_block = direct_block
            if len(matches) > 1:
                current_page, current_block_index = matches[0]
                current_entry = exact_sidecars.get(current_page, {}).get(old[1])
                if isinstance(current_entry, Mapping):
                    try:
                        current_data = json.loads((output_dir / str(current_entry["path"])).read_text(encoding="utf-8"))
                        current_block = current_data["blocks"][current_block_index]
                        current_address = (current_page, old[1], current_block_index)
                    except (OSError, UnicodeError, json.JSONDecodeError, KeyError, IndexError, TypeError):
                        current_block = None
            if not isinstance(current_entry, Mapping) or not isinstance(current_block, Mapping):
                # The saved decision has no current visual target. Preserve the
                # block-local failure in the audit, with no false source proof.
                audit.setdefault("findings", []).append({
                    "task_id": task_id, "code": "successful_decision_evidence_unavailable",
                    "file": owner, "line": None, "page": old[0], "key": str(saved.get("key") or ""),
                    "evidence_sha256": str(saved["block_content_sha256"]),
                    "detail": "Previously applied decision content has no current exact page block in its owning scope; restore the source page mapping before reviewing it.",
                    "requires_visual_review": True, "unit_scope": owner,
                    "candidate_refs": [], "evidence_excerpt": "",
                })
                continue
            content_text = str(current_block.get("text") or current_block.get("html") or "")
            current_evidence = _sidecar_block_digest(current_entry.get("sha256"), current_block)
            current_address_mapping = {
                "page": current_address[0], "source": current_address[1], "block": current_address[2],
                "sidecar": current_entry.get("path"), "sidecar_sha256": current_entry.get("sha256"),
            }
            if not refs:
                refs = [{"page": current_address[0], "source": current_address[1], "block": current_address[2]}]
            _append_page_candidate_if_missing(
                report,
                page=current_address[0],
                source=old[1],
                block_index=current_address[2],
                candidate={
                    "page": current_address[0], "source": old[1], "block": current_address[2],
                    "order": current_block.get("order", current_address[2]),
                    "label": str(current_block.get("label") or "Text"),
                    "bbox": current_block.get("bbox"), "key": str(saved.get("key") or ""),
                    "confidence": "review", "disposition": "review_required", "text": content_text[:240],
                    "review_reason": "successful_decision_evidence_changed",
                },
            )
            audit.setdefault("findings", []).append({
                "task_id": task_id, "code": "successful_decision_evidence_changed",
                "file": owner, "line": None, "page": current_address[0], "key": str(saved.get("key") or ""),
                "evidence_sha256": current_evidence,
                "detail": (
                    "The prior owner unit cannot be resolved, so automatic block relocation is blocked; restore the source unit/page mapping and review this page-local proposal."
                    if not owner_resolved else
                    "Previously applied decision content changed or maps ambiguously inside its owning unit; review the current matching blocks."
                ),
                "requires_visual_review": True,
                "source_address": current_address_mapping, "evidence_origin": "source_sidecar",
                "unit_scope": owner, "candidate_refs": refs,
                "evidence_excerpt": content_text[:280],
                "review_attempt": 1,
            })
    if changed:
        atomic_write_json(output_dir / "footnote_decisions.json", review_data)
