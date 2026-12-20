"""Recovery, candidate admission, and supplemental task binding for footnote hand-offs."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, Callable, Mapping, Optional

from ..footnote_markdown import collect_footnote_definition_blocks
from ..workflow_contracts import atomic_write_json, sha256_bytes, sha256_file, sha256_text
from .footnote_result_audit import _task_id
from .footnote_signals import _FURNITURE_LABEL_RE
from .footnote_source import markdown_inventory
from .footnote_structure import FOOTNOTE_STRUCTURE_EXEMPT_TYPES
from .footnote_visual import ensure_visual_review_images
from .layout_evidence import normalized_bbox, text_from_block


_NUMBERED_LINE_PREFIX_RE = re.compile(r"^\s*(?:[-*+]\s+)?(?P<key>\d{1,3})[.)](?:\\)?\s+")
_SECTION_HEADING_LABEL_RE = re.compile(r"(?:^section[\s_-]*header$|^title$|^heading$)", re.IGNORECASE)
_HTML_TAG_RE = re.compile(r"<[^>]+>")


def _strip_html_tags(value: Any) -> str:
    """Strip inline HTML tags for plain-alphanumeric signature matching."""
    return _HTML_TAG_RE.sub(" ", str(value or ""))


def _chapter_page_range(
    record: Mapping[str, Any],
    records: list[Mapping[str, Any]],
) -> tuple[int, int]:
    """Return the inclusive page span across all parts of the record's chapter."""
    start = int(record.get("start_page") or 0)
    end = int(record.get("end_page") or 0)
    chapter_id = str(record.get("chapter_id") or "")
    if not chapter_id:
        return start, end
    starts = [
        int(item.get("start_page") or 0)
        for item in records
        if str(item.get("chapter_id") or "") == chapter_id and int(item.get("start_page") or 0) > 0
    ]
    ends = [
        int(item.get("end_page") or 0)
        for item in records
        if str(item.get("chapter_id") or "") == chapter_id and int(item.get("end_page") or 0) > 0
    ]
    if starts and ends:
        return min(starts), max(ends)
    return start, end


def _block_content_hash(block: Mapping[str, Any]) -> str:
    content = {key: str(block.get(key) or "") for key in ("text", "html", "label")}
    return sha256_bytes(
        json.dumps(content, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    )


def _sidecar_block_digest(sidecar_sha256: Any, block: Mapping[str, Any]) -> str:
    return sha256_bytes(
        json.dumps(
            {"sidecar_sha256": sidecar_sha256, "block": block},
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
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


def _resolve_truncated_definitions(
    audit: dict[str, Any],
    *,
    output_dir: Path,
    records: list[Mapping[str, Any]],
    source_texts: Mapping[str, str],
    exact_sidecars: Mapping[Any, Any],
) -> None:
    """Bind truncated-definition tasks to their exact sidecar block."""
    for audit_task in audit.get("findings", []):
        if not isinstance(audit_task, dict) or audit_task.get("code") not in {
            "normalized_note_truncated",
            "normalized_note_open_boundary_at_physical_page_break",
        }:
            continue
        if audit_task.get("source_address"):
            continue
        file = str(audit_task.get("file") or "")
        key = str(audit_task.get("key") or "")
        source_text = source_texts.get(file, "")
        evidence_text = source_text
        if audit_task.get("evidence_origin") == "normalized_target":
            from .footnote_result_review import resolve_audit_target_dir

            target_root = resolve_audit_target_dir(
                output_dir,
                file_name=file,
                expected_file_sha256=str(audit_task.get("evidence_target_sha256") or "") or None,
            )
            normalized_path = target_root / file
            if normalized_path.is_file():
                evidence_text = normalized_path.read_text(encoding="utf-8")
        definitions, _ = collect_footnote_definition_blocks(evidence_text.splitlines())
        body = next((body for _, (definition_key, body) in definitions.items() if str(definition_key) == key), "")
        signature = "".join(char.casefold() for char in _strip_html_tags(body) if char.isalnum())
        if not signature:
            audit_task["context_status"] = "truncated_definition_signature_unavailable"
            continue
        record = next((item for item in records if str(item.get("name") or "") == file), {})
        chapter_start, chapter_end = _chapter_page_range(record, records)
        matches = []
        for page in range(chapter_start, chapter_end + 1):
            for source in ("primary", "secondary"):
                sidecar_entry = exact_sidecars.get(page, {}).get(source)
                if not isinstance(sidecar_entry, Mapping):
                    continue
                try:
                    sidecar_data = json.loads((output_dir / str(sidecar_entry["path"])).read_text(encoding="utf-8"))
                except (OSError, UnicodeError, json.JSONDecodeError, KeyError, TypeError):
                    continue
                for block_index, block_data in enumerate(sidecar_data.get("blocks", [])):
                    if not isinstance(block_data, Mapping):
                        continue
                    block_text = text_from_block(block_data) or _strip_html_tags(block_data.get("html") or "")
                    block_signature = "".join(char.casefold() for char in block_text if char.isalnum())
                    if block_signature and (
                        signature == block_signature
                        or (len(signature) >= 30 and len(block_signature) >= 30
                            and (signature in block_signature or block_signature in signature))
                    ):
                        matches.append((page, source, block_index, block_data, sidecar_entry))
        if len(matches) != 1:
            audit_task["context_status"] = "truncated_definition_page_mapping_ambiguous" if matches else "truncated_definition_page_mapping_unavailable"
            continue
        page, source, block_index, block_data, sidecar_entry = matches[0]
        audit_task["source_task_id"] = str(audit_task.get("task_id") or "")
        audit_task["source_evidence_sha256"] = str(audit_task.get("evidence_sha256") or "")
        block_digest = _sidecar_block_digest(sidecar_entry["sha256"], block_data)
        audit_task["task_id"] = "fra-" + sha256_text(
            f"result-audit-truncated-sidecar\0{file}\0{key}\0{block_digest}"
        )[:20]
        audit_task["evidence_origin"] = "source_sidecar"
        audit_task["evidence_sha256"] = block_digest
        audit_task["source_address"] = {
            "page": page, "source": source, "block": block_index,
            "sidecar": sidecar_entry["path"], "sidecar_sha256": sidecar_entry["sha256"],
        }
        audit_task["candidate_refs"] = [{"page": page, "source": source, "block": block_index}]
        audit_task["pages"] = sorted({page, *(int(value) for value in audit_task.get("pages", []) if str(value).isdigit())})
        audit_task["context_status"] = "exact_truncated_definition_page_resolved"


def _collect_saved_continuation_admissions(
    prior_result_audit: Mapping[str, Any],
    prior_normalization: Optional[Mapping[str, Any]],
    prior_review_data: Optional[Mapping[str, Any]],
) -> list[Any]:
    saved_items = list(prior_result_audit.get("admitted_candidates", []) or [])
    if (
        isinstance(prior_normalization, Mapping)
        and prior_normalization.get("valid") is True
        and prior_normalization.get("status") == "validated"
        and isinstance(prior_review_data, Mapping)
    ):
        evidence_hashes: dict[tuple[int, str, int, str, str], str] = {}
        for ev in prior_normalization.get("decision_evidence", []) or []:
            if not isinstance(ev, Mapping) or not ev.get("block_content_sha256"):
                continue
            try:
                ev_key = (
                    int(ev["page"]),
                    str(ev.get("source") or "primary").strip().lower(),
                    int(ev["block"]),
                    str(ev.get("role") or ""),
                    str(ev.get("key") or ""),
                )
            except (KeyError, TypeError, ValueError):
                continue
            evidence_hashes[ev_key] = str(ev["block_content_sha256"])
        for dec in prior_review_data.get("decisions", []) or []:
            if not isinstance(dec, Mapping) or dec.get("role") != "footnote_continuation":
                continue
            try:
                dec_page = int(dec["page"])
                dec_source = str(dec.get("source") or "primary").strip().lower()
                dec_block = int(dec["block"])
                dec_key = str(dec.get("key") or "")
            except (KeyError, TypeError, ValueError):
                continue
            verified_hash = evidence_hashes.get((dec_page, dec_source, dec_block, "footnote_continuation", dec_key))
            if not verified_hash:
                continue
            saved_items.append({
                "key": dec_key,
                "block_content_sha256": verified_hash,
                "source_address": {
                    "page": dec_page,
                    "source": dec_source,
                    "block": dec_block,
                },
            })
    return saved_items


def _recall_truncated_next_page_blocks(
    *,
    truncated: list[Mapping[str, Any]],
    records: list[Mapping[str, Any]],
    load_sidecar: Callable[[int, str], Optional[dict[str, Any]]],
    ensure_page_row: Callable[[int], dict[str, Any]],
    newly_added_review_pages: set[int],
) -> None:
    chapter_end_by_id: dict[str, int] = {}
    for rec in records:
        cid = str(rec.get("chapter_id") or "")
        if cid:
            chapter_end_by_id[cid] = max(chapter_end_by_id.get(cid, 0), int(rec.get("end_page") or 0))
    for finding in truncated:
        file = str(finding.get("file") or "")
        excerpt = str(finding.get("evidence_excerpt") or "")
        sig = "".join(ch.casefold() for ch in _strip_html_tags(excerpt.split(":", 1)[-1]) if ch.isalnum())
        if len(sig) < 25:
            continue
        record = next((r for r in records if str(r.get("name") or "") == file), None)
        if not record:
            continue
        chapter_start_p, chapter_end_p = _chapter_page_range(record, records)
        start_pages = []
        for p in range(chapter_start_p, chapter_end_p + 1):
            data = load_sidecar(p, "primary")
            if not isinstance(data, Mapping):
                continue
            for blk in data.get("blocks", []):
                if not isinstance(blk, Mapping):
                    continue
                raw_blk = text_from_block(blk)
                bsig = "".join(ch.casefold() for ch in raw_blk if ch.isalnum())
                if len(bsig) >= 25 and (sig in bsig or bsig in sig):
                    start_pages.append(p)
                    break
        for p in start_pages:
            next_p = p + 1
            if next_p > chapter_end_p:
                continue
            sidecar_data = load_sidecar(next_p, "primary")
            if not isinstance(sidecar_data, Mapping):
                continue
            blocks = sidecar_data.get("blocks", [])
            if not isinstance(blocks, list) or not blocks:
                continue
            row = ensure_page_row(next_p)
            cands = row.setdefault("candidates", [])
            existing_blocks = {
                int(c["block"])
                for c in cands
                if isinstance(c, Mapping)
                and str(c.get("source") or "primary").strip().lower() == "primary"
                and str(c.get("block", "")).isdigit()
            }
            bottom_cands: list[int] = []
            for c in cands:
                if (
                    not isinstance(c, Mapping)
                    or str(c.get("source") or "primary").strip().lower() != "primary"
                    or not str(c.get("block", "")).isdigit()
                ):
                    continue
                cbbox = c.get("bbox")
                if isinstance(cbbox, list) and len(cbbox) >= 4:
                    cy = float(cbbox[1])
                    if cy > 1.5 and int(c["block"]) < len(blocks) and isinstance(blocks[int(c["block"])], Mapping):
                        norm = normalized_bbox(blocks[int(c["block"])], sidecar_data)
                        cy = norm[1] if norm else cy / 1000.0
                    if cy >= 0.45:
                        bottom_cands.append(int(c["block"]))

            def _append_recalled_block(
                idx: int,
                blk: Mapping[str, Any],
                nbbox: list[float],
                *,
                page_num: int = next_p,
                page_cands: list[Any] = cands,
                page_existing: set[int] = existing_blocks,
                page_row: dict[str, Any] = row,
            ) -> None:
                page_cands.append({
                    "page": page_num,
                    "source": "primary",
                    "block": idx,
                    "order": int(blk.get("order", idx)),
                    "label": str(blk.get("label") or "Text"),
                    "bbox": nbbox,
                    "key": "",
                    "marker_label": "",
                    "marker_identity": None,
                    "bottom_edge": nbbox[3],
                    "bottom_intersection_ratio": 0.0,
                    "bottom_geometry": "truncated_continuation_recall",
                    "relative_tail": False,
                    "confidence": "review",
                    "disposition": "review_required",
                    "text": text_from_block(blk),
                    "review_reason": "truncated_continuation_recall",
                    "result_audit_admitted": True,
                    "local_role": None,
                })
                page_existing.add(idx)
                page_row["has_review_candidates"] = True
                newly_added_review_pages.add(page_num)

            if bottom_cands:
                first_cand = min(bottom_cands)
                for idx in range(first_cand - 1, -1, -1):
                    if idx in existing_blocks or idx >= len(blocks):
                        break
                    blk = blocks[idx]
                    if not isinstance(blk, Mapping) or str(blk.get("label") or "").strip().casefold() != "text":
                        break
                    nbbox = normalized_bbox(blk, sidecar_data)
                    if nbbox is None:
                        break
                    _append_recalled_block(idx, blk, nbbox)
                    if idx == 0:
                        break
                    prev_blk = blocks[idx - 1]
                    if not isinstance(prev_blk, Mapping):
                        break
                    npbbox = normalized_bbox(prev_blk, sidecar_data)
                    if npbbox is None or nbbox[1] - npbbox[3] >= 0.018:
                        break

            # Also recall the leading top-of-page Text block when the
            # continuation sits at the top of page+1 (or page+1 has no bottom cands).
            for idx, blk in enumerate(blocks):
                if not isinstance(blk, Mapping):
                    continue
                label = str(blk.get("label") or "").strip()
                if _FURNITURE_LABEL_RE.search(label) or _SECTION_HEADING_LABEL_RE.search(label):
                    continue
                if label.casefold() == "text" and idx not in existing_blocks:
                    nbbox = normalized_bbox(blk, sidecar_data) or [0.0, 0.0, 0.0, 0.0]
                    _append_recalled_block(idx, blk, nbbox)
                break

            # When page+1 has no bottom candidates, also recall the bottom-most
            # non-furniture/non-heading Text block in the lower half of the page
            # (catches unnumbered continuations labeled Text by OCR).
            if not bottom_cands:
                for idx in range(len(blocks) - 1, -1, -1):
                    blk = blocks[idx]
                    if not isinstance(blk, Mapping):
                        continue
                    label = str(blk.get("label") or "").strip()
                    if _FURNITURE_LABEL_RE.search(label) or _SECTION_HEADING_LABEL_RE.search(label):
                        continue
                    if label.casefold() == "text" and idx not in existing_blocks:
                        nbbox = normalized_bbox(blk, sidecar_data)
                        if nbbox is not None and nbbox[3] >= 0.50:
                            _append_recalled_block(idx, blk, nbbox)
                    break


def admit_truncated_continuation_blocks(
    report: dict[str, Any],
    *,
    output_dir: Path,
    prior_result_audit: Mapping[str, Any],
    prior_normalization: Optional[Mapping[str, Any]] = None,
    prior_review_data: Optional[Mapping[str, Any]] = None,
    records: list[Mapping[str, Any]],
    exact_sidecars: Mapping[Any, Any],
    config: Optional[Mapping[str, Any]] = None,
    ensure_visual_review_images_fn: Callable[..., dict[str, Any]] = ensure_visual_review_images,
) -> None:
    """Admit prior continuation decisions and next-page recall blocks for truncated notes."""
    if not isinstance(prior_result_audit, Mapping) or not isinstance(prior_result_audit.get("findings"), list):
        return
    if prior_result_audit.get("source_sha256") != markdown_inventory(output_dir / "ocr_markdown"):
        return

    sidecar_cache: dict[tuple[int, str], Optional[dict[str, Any]]] = {}

    def _load_sidecar(page_num: int, source_name: str) -> Optional[dict[str, Any]]:
        cache_key = (page_num, source_name)
        if cache_key in sidecar_cache:
            return sidecar_cache[cache_key]
        entry = exact_sidecars.get(page_num, {}).get(source_name)
        if not isinstance(entry, Mapping):
            sidecar_cache[cache_key] = None
            return None
        try:
            loaded = json.loads((output_dir / str(entry["path"])).read_text(encoding="utf-8"))
        except (OSError, UnicodeError, json.JSONDecodeError, KeyError, TypeError):
            sidecar_cache[cache_key] = None
            return None
        data = loaded if isinstance(loaded, dict) else None
        sidecar_cache[cache_key] = data
        return data

    page_rows = {
        int(row["page"]): row
        for row in report.get("pages", []) or []
        if isinstance(row, dict) and str(row.get("page", "")).isdigit()
    }
    newly_added_review_pages: set[int] = set()

    def _ensure_page_row(page_num: int) -> dict[str, Any]:
        existing_row = page_rows.get(page_num)
        if existing_row is not None:
            return existing_row
        new_row: dict[str, Any] = {"page": page_num, "candidates": [], "secondary_only_candidates": []}
        primary_entry = (exact_sidecars.get(page_num) or {}).get("primary")
        if isinstance(primary_entry, Mapping) and primary_entry.get("path"):
            new_row["sidecar"] = str(primary_entry["path"])
        report.setdefault("pages", []).append(new_row)
        page_rows[page_num] = new_row
        return new_row

    saved_items = _collect_saved_continuation_admissions(
        prior_result_audit, prior_normalization, prior_review_data
    )
    for saved in saved_items:
        if not isinstance(saved, Mapping) or not isinstance(saved.get("source_address"), Mapping):
            continue
        addr = saved["source_address"]
        try:
            sp = int(addr["page"])
            ssrc = str(addr.get("source") or "primary").strip().lower()
            sblk = int(addr["block"])
        except (KeyError, TypeError, ValueError):
            continue
        if ssrc not in {"primary", "secondary"}:
            continue
        sidecar_data = _load_sidecar(sp, ssrc)
        if not isinstance(sidecar_data, Mapping):
            continue
        blocks = sidecar_data.get("blocks", [])
        if not isinstance(blocks, list) or not 0 <= sblk < len(blocks) or not isinstance(blocks[sblk], Mapping):
            continue
        blk = blocks[sblk]
        expected_hash = str(saved.get("block_content_sha256") or "")
        if expected_hash and _block_content_hash(blk) != expected_hash:
            continue
        row = _ensure_page_row(sp)
        field = "secondary_only_candidates" if ssrc == "secondary" else "candidates"
        cands = row.setdefault(field, [])
        if any(
            isinstance(c, Mapping)
            and str(c.get("source") or ssrc).strip().lower() == ssrc
            and str(c.get("block", "")) == str(sblk)
            for c in cands
        ):
            continue
        nbbox = normalized_bbox(blk, sidecar_data) or [0.0, 0.0, 0.0, 0.0]
        cands.append({
            "page": sp,
            "source": ssrc,
            "block": sblk,
            "order": int(blk.get("order", sblk)),
            "label": str(blk.get("label") or "Text"),
            "bbox": nbbox,
            "key": str(saved.get("key") or ""),
            "marker_label": "",
            "marker_identity": None,
            "bottom_edge": nbbox[3],
            "bottom_intersection_ratio": 0.0,
            "bottom_geometry": "truncated_continuation_recall",
            "relative_tail": False,
            "confidence": "review",
            "disposition": "review_required",
            "text": text_from_block(blk),
            "review_reason": "truncated_continuation_recall",
            "result_audit_admitted": True,
            "local_role": None,
        })
        row["has_review_candidates"] = True
        newly_added_review_pages.add(sp)

    truncated = [
        item for item in prior_result_audit["findings"]
        if isinstance(item, Mapping) and item.get("code") == "normalized_note_truncated"
    ]
    if truncated:
        _recall_truncated_next_page_blocks(
            truncated=truncated,
            records=records,
            load_sidecar=_load_sidecar,
            ensure_page_row=_ensure_page_row,
            newly_added_review_pages=newly_added_review_pages,
        )

    if newly_added_review_pages:
        report["review_required"] = True
        existing_review_pages = {
            int(p) for p in (report.get("review_pages") or []) if str(p).isdigit()
        }
        report["review_pages"] = sorted(existing_review_pages | newly_added_review_pages)
        image_evidence = ensure_visual_review_images_fn(output_dir, newly_added_review_pages, config)
        image_files = image_evidence.get("files", {}) if isinstance(image_evidence, Mapping) else {}
        if isinstance(image_files, Mapping) and image_files:
            visual_ev = report.setdefault("visual_evidence", {})
            if isinstance(visual_ev, dict):
                files_map = visual_ev.setdefault("files", {})
                if isinstance(files_map, dict):
                    for key_p, rel_path in image_files.items():
                        files_map[str(key_p)] = str(rel_path)
            for p_num in newly_added_review_pages:
                rel_path = image_files.get(str(p_num), image_files.get(p_num))
                if rel_path and p_num in page_rows and not page_rows[p_num].get("visual_file"):
                    page_rows[p_num]["visual_file"] = str(rel_path)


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


__all__ = [
    "_add_supplemental_note_tasks",
    "_admit_leading_superscripts",
    "_annotate_review_attempts",
    "_bind_heading_tasks",
    "_bind_supplemental_candidates",
    "_link_marker_candidates",
    "_load_explicit_part_page_ranges",
    "_resolve_truncated_definitions",
    "_restore_admitted_candidates",
    "_restore_successful_decision_addresses",
    "admit_truncated_continuation_blocks",
]
