"""Visual context resolution and excerpt-based page lookup for footnote hand-off."""

from __future__ import annotations

import html
import json
import re
from pathlib import Path
from typing import Any, Callable, Mapping, Optional

from ..workflow_contracts import sha256_file
from .footnote_recovery_evidence import _chapter_page_range
from .footnote_matching import block_text_variants
from .footnote_signals import _FURNITURE_LABEL_RE
from .footnote_visual import ensure_visual_review_images
from .layout_evidence import normalized_bbox, text_from_block


_EXCERPT_PAGE_LOCATABLE_CODES = frozenset({
    "unexplained_numeric_superscript",
    "unexplained_unicode_superscript",
    "possible_body_note_boundary_contamination",
    "normalized_note_truncated",
    "suspected_numbered_note_definition",
    "cross_page_body_note_boundary",
})

_SUP_TAG_RE = re.compile(r"<sup\b[^>]*>.*?</sup>", re.IGNORECASE)
_FOOTNOTE_REF_STRIP_RE = re.compile(r"\[\^[^\]]+\]:?")
_FOOTNOTE_PREFIX_RE = re.compile(r"^\[\^[^\]]+\]:?\s*")
_NON_ALNUM_COMPACT_RE = re.compile(r"[^0-9A-Za-zÀ-ÖØ-öø-ÿ\u4e00-\u9fff]+")
_FNM_NUMBER_RE = re.compile(r"^fnm-number-(\d+)")
_SUP_SUB_TAG_RE = re.compile(r"<(?:sup|sub)\b[^>]*>.*?</(?:sup|sub)>", re.IGNORECASE | re.DOTALL)
_ANY_HTML_TAG_RE = re.compile(r"<[^>]+>")
_SECTION_HEADING_LABEL_RE = re.compile(r"(?:^section[\s_-]*header$|^title$|^heading$)", re.IGNORECASE)


def _strip_tags_compact(value: str) -> str:
    stripped = _SUP_TAG_RE.sub("", value)
    stripped = _FOOTNOTE_REF_STRIP_RE.sub("", stripped)
    return re.sub(r"\s+", "", stripped)


def _alnum_compact(value: str) -> str:
    stripped = _SUP_TAG_RE.sub("", value)
    stripped = _FOOTNOTE_REF_STRIP_RE.sub("", stripped)
    return _NON_ALNUM_COMPACT_RE.sub("", stripped)


def _locate_by_superscript(
    page_texts: list[tuple[int, str]],
    *,
    excerpt_compact: str,
    key_text: str,
) -> list[int]:
    sup_token = f"<sup>{key_text}</sup>" if key_text else ""
    anchor_snippets: list[str] = []
    if sup_token and sup_token in excerpt_compact:
        idx = excerpt_compact.index(sup_token)
        anchor_snippets.append(excerpt_compact[max(0, idx - 12): idx + len(sup_token) + 12])
    elif excerpt_compact:
        anchor_snippets.append(excerpt_compact[:28])
    matched: list[int] = []
    compact_by_page = {
        p_num: re.sub(r"\s+", "", raw_text)
        for p_num, raw_text in page_texts
    }
    for p_num, _raw_text in page_texts:
        page_compact = compact_by_page[p_num]
        if anchor_snippets and any(snippet in page_compact for snippet in anchor_snippets):
            matched.append(p_num)
        elif not anchor_snippets and sup_token and sup_token in page_compact:
            matched.append(p_num)
    if sup_token and sup_token not in excerpt_compact and matched:
        adjusted: list[int] = []
        for p_num in matched:
            if (
                sup_token not in compact_by_page.get(p_num, "")
                and sup_token in compact_by_page.get(p_num + 1, "")
            ):
                adjusted.append(p_num + 1)
            else:
                adjusted.append(p_num)
        matched = sorted(set(adjusted))
    return matched


def _locate_pages_from_excerpt(
    output_dir: Path,
    exact_sidecars: Mapping[Any, Any],
    *,
    start: int,
    end: int,
    evidence_excerpt: str,
    key: str = "",
    code: str = "",
) -> list[int]:
    """Locate source page numbers in [start, end] matching a finding excerpt."""
    if start <= 0 or end < start:
        return []
    if start == end:
        return [start]

    page_texts: list[tuple[int, str]] = []
    for p_num in range(start, end + 1):
        sidecar_primary = (exact_sidecars.get(p_num) or {}).get("primary")
        if isinstance(sidecar_primary, Mapping) and sidecar_primary.get("path"):
            page_md = (output_dir / str(sidecar_primary["path"])).parent / f"page_{p_num:03d}.md"
        else:
            page_md = output_dir / "pages" / f"page_{p_num:03d}.md"
        if not page_md.is_file():
            continue
        try:
            page_texts.append((p_num, page_md.read_text(encoding="utf-8")))
        except (OSError, UnicodeError):
            continue
    if not page_texts:
        return []

    excerpt_compact = re.sub(r"\s+", "", str(evidence_excerpt or ""))
    key_text = str(key or "").strip()
    if code in {"unexplained_numeric_superscript", "unexplained_unicode_superscript"}:
        matched = _locate_by_superscript(
            page_texts, excerpt_compact=excerpt_compact, key_text=key_text
        )
        if matched:
            return matched

    nonempty_lines = [
        _FOOTNOTE_PREFIX_RE.sub("", ln.strip())
        for ln in str(evidence_excerpt or "").splitlines()
        if ln.strip()
    ]
    nonempty_lines = [ln for ln in nonempty_lines if ln]
    cleaned = nonempty_lines[0] if nonempty_lines else ""
    if len(cleaned) < 12 and len(nonempty_lines) > 1:
        cleaned = " ".join(nonempty_lines[:2])
    if not cleaned:
        return []

    # Tier 1: exact whitespace-collapsed match.
    compact_t1 = re.sub(r"\s+", "", cleaned)
    anchors_t1: list[str] = [compact_t1[:40]] if compact_t1 else []
    if len(compact_t1) > 48:
        anchors_t1.append(compact_t1[12:52])
    if anchors_t1:
        matched_t1 = [
            p_num
            for p_num, raw_text in page_texts
            for page_compact in (re.sub(r"\s+", "", raw_text),)
            if any(anchor in page_compact for anchor in anchors_t1)
        ]
        if matched_t1:
            return matched_t1

    # Tier 2: strip <sup> and [^...] tags before whitespace-collapsed match.
    compact_t2 = _strip_tags_compact(cleaned)
    if len(compact_t2) >= 4:
        anchors_t2 = [compact_t2[:40]]
        if len(compact_t2) > 48:
            anchors_t2.append(compact_t2[12:52])
        matched_t2 = [
            p_num
            for p_num, raw_text in page_texts
            for page_compact in (_strip_tags_compact(raw_text),)
            if any(anchor in page_compact for anchor in anchors_t2)
        ]
        if matched_t2:
            return matched_t2

    # Tier 3: alphanumeric-only fallback (handles hyphenated line breaks & emphasis).
    alnum_t3 = _alnum_compact(cleaned)[:40]
    if len(alnum_t3) >= 12:
        matched_t3 = [
            p_num
            for p_num, raw_text in page_texts
            if alnum_t3 in _alnum_compact(raw_text)
        ]
        if matched_t3:
            return matched_t3

    return []


def _collect_candidate_refs_for_task(
    audit_task: Mapping[str, Any],
    report: Mapping[str, Any],
    *,
    start: int,
    end: int,
) -> list[dict[str, Any]]:
    neighbor_keys = audit_task.get("neighbor_keys")
    keys = {str(key) for key in neighbor_keys} if isinstance(neighbor_keys, list) else set()
    raw_keys = str(audit_task.get("key") or "").split(",")
    keys.update(raw_keys)
    for k in raw_keys:
        m = _FNM_NUMBER_RE.match(k)
        if m:
            keys.add(m.group(1))
    keys.discard("")
    refs: list[dict[str, Any]] = []
    for page_row in report.get("pages", []) or []:
        page_number = int(page_row.get("page", 0))
        task_page = int(audit_task.get("page") or 0)
        if task_page and page_number != task_page:
            continue
        if not task_page and not start <= page_number <= end:
            continue
        for source_field, default_source in (
            ("candidates", "primary"),
            ("audit_candidates", "primary"),
            ("secondary_only_candidates", "secondary"),
        ):
            for candidate in page_row.get(source_field, []) or []:
                if isinstance(candidate, Mapping) and str(candidate.get("key") or "") in keys:
                    refs.append({
                        "page": page_number,
                        "source": str(candidate.get("source") or default_source),
                        "block": int(candidate.get("block", -1)),
                    })
    return refs


def _admit_polish_task_refs(
    audit_task: Mapping[str, Any],
    report: dict[str, Any],
    *,
    output_dir: Path,
    exact_sidecars: Mapping[Any, Any],
) -> None:
    task_refs = audit_task.get("candidate_refs")
    if audit_task.get("code") != "polish_semantic_issue" or not isinstance(task_refs, list):
        return
    pages_by_number = {
        int(p.get("page", 0)): p
        for p in report.get("pages", []) or []
        if isinstance(p, dict) and str(p.get("page", "")).isdigit()
    }
    for ref in task_refs:
        if not isinstance(ref, Mapping):
            continue
        try:
            ref_page = int(ref["page"])
            ref_block = int(ref["block"])
        except (KeyError, TypeError, ValueError):
            continue
        ref_source = str(ref.get("source") or "primary").strip().lower()
        page_row = pages_by_number.get(ref_page)
        if not isinstance(page_row, dict):
            page_row = {"page": ref_page, "candidates": [], "secondary_only_candidates": []}
            report.setdefault("pages", []).append(page_row)
            pages_by_number[ref_page] = page_row
        candidate_field = "secondary_only_candidates" if ref_source == "secondary" else "candidates"
        candidates_list = page_row.setdefault(candidate_field, [])
        if any(
            isinstance(item, Mapping)
            and (int(item.get("block", -1)), str(item.get("source") or "primary").strip().lower()) == (ref_block, ref_source)
            for item in candidates_list
        ):
            continue
        sidecar_entry = (exact_sidecars.get(ref_page) or {}).get(ref_source)
        if not isinstance(sidecar_entry, Mapping):
            continue
        try:
            sidecar_data = json.loads((output_dir / str(sidecar_entry["path"])).read_text(encoding="utf-8"))
        except (OSError, UnicodeError, json.JSONDecodeError, KeyError, TypeError):
            continue
        blocks = sidecar_data.get("blocks", [])
        if not isinstance(blocks, list) or not 0 <= ref_block < len(blocks):
            continue
        block_data = blocks[ref_block]
        if not isinstance(block_data, Mapping):
            continue
        block_text = (block_text_variants(output_dir, ref_page, block_data) or [str(audit_task.get("evidence_excerpt") or "")])[0]
        candidates_list.append({
            "page": ref_page,
            "source": ref_source,
            "block": ref_block,
            "order": block_data.get("order", ref_block),
            "label": str(block_data.get("label") or "Text"),
            "bbox": block_data.get("bbox"),
            "key": str(audit_task.get("key") or ""),
            "confidence": "review",
            "disposition": "review_required",
            "text": block_text[:240],
            "result_audit_admitted": True,
            "review_reason": "polish_semantic_issue_source_block",
        })


def _admit_merged_superscript_note_blocks(
    task: dict[str, Any],
    report: dict[str, Any],
    *,
    output_dir: Path,
    exact_sidecars: Mapping[Any, Any],
    pages_by_num: dict[int, dict[str, Any]],
) -> None:
    """Admit bottom-band Text/Footnote blocks holding an OCR-merged note for ``key``."""
    key = str(task.get("key") or "").strip()
    if (
        task.get("code") != "unexplained_numeric_superscript"
        or not key.isdigit()
        or task.get("candidate_refs")
    ):
        return
    pattern = re.compile(
        rf"(?:^|[\s\-\u2013\u2014:;»\"'\)]){re.escape(key)}(?:[\.\)\s]+)[A-ZÄÖÜ]"
    )
    refs: list[dict[str, Any]] = []
    seen_refs: set[tuple[int, str, int]] = set()
    for page_num in task.get("pages", []) or []:
        try:
            p_num = int(page_num)
        except (TypeError, ValueError):
            continue
        sidecar_entry = (exact_sidecars.get(p_num) or {}).get("primary")
        if not isinstance(sidecar_entry, Mapping) or not sidecar_entry.get("path"):
            continue
        try:
            sidecar_data = json.loads((output_dir / str(sidecar_entry["path"])).read_text(encoding="utf-8"))
        except (OSError, UnicodeError, json.JSONDecodeError, KeyError, TypeError):
            continue
        blocks = sidecar_data.get("blocks", []) if isinstance(sidecar_data, Mapping) else []
        if not isinstance(blocks, list):
            continue
        for blk_idx, blk in enumerate(blocks):
            if not isinstance(blk, Mapping):
                continue
            label = str(blk.get("label") or "").strip()
            if _FURNITURE_LABEL_RE.search(label) or _SECTION_HEADING_LABEL_RE.search(label):
                continue
            if label.casefold() not in {"text", "footnote"}:
                continue
            nbbox = normalized_bbox(blk, sidecar_data)
            if nbbox is None or nbbox[3] < 0.50:
                continue
            raw_html = str(blk.get("html") or "")
            if raw_html:
                stripped = _SUP_SUB_TAG_RE.sub(" ", raw_html)
                stripped = _ANY_HTML_TAG_RE.sub(" ", stripped)
                plain_no_sup_sub = re.sub(r"\s+", " ", html.unescape(stripped)).strip()
            else:
                plain_no_sup_sub = text_from_block(blk)
            if not pattern.search(plain_no_sup_sub):
                continue
            page_row = pages_by_num.get(p_num)
            if not isinstance(page_row, dict):
                page_row = {
                    "page": p_num,
                    "sidecar": str(sidecar_entry["path"]),
                    "candidates": [],
                    "secondary_only_candidates": [],
                }
                report.setdefault("pages", []).append(page_row)
                pages_by_num[p_num] = page_row
            candidates_list = page_row.setdefault("candidates", [])
            if not any(
                isinstance(item, Mapping)
                and (int(item.get("block", -1)), str(item.get("source") or "primary").strip().lower())
                == (blk_idx, "primary")
                for item in candidates_list
            ):
                candidates_list.append({
                    "page": p_num,
                    "source": "primary",
                    "block": blk_idx,
                    "order": blk.get("order", blk_idx),
                    "label": label or "Text",
                    "bbox": nbbox,
                    "key": key,
                    "confidence": "review",
                    "disposition": "review_required",
                    "text": text_from_block(blk)[:240],
                    "result_audit_admitted": True,
                    "review_reason": "unexplained_superscript_merged_note_recall",
                })
                page_row["has_review_candidates"] = True
            ref_key = (p_num, "primary", blk_idx)
            if ref_key not in seen_refs:
                seen_refs.add(ref_key)
                refs.append({"page": p_num, "source": "primary", "block": blk_idx})
    if refs:
        task["candidate_refs"] = refs


def populate_visual_context(
    audit: dict[str, Any],
    report: dict[str, Any],
    *,
    output_dir: Path,
    records: list[Mapping[str, Any]],
    exact_sidecars: Mapping[Any, Any],
    config: Optional[Mapping[str, Any]],
    ensure_visual_review_images_fn: Callable[..., dict[str, Any]] = ensure_visual_review_images,
) -> None:
    """Resolve candidate refs, page sets and visual evidence for every audit task."""
    if not audit.get("findings"):
        return
    first_by_file = {str(record["name"]): record for record in records}
    for audit_task in audit["findings"]:
        record = first_by_file.get(str(audit_task.get("file")), {})
        if audit_task.get("code") == "normalized_note_truncated":
            start, end = _chapter_page_range(record, records)
        else:
            start, end = int(record.get("start_page") or 0), int(record.get("end_page") or 0)
        refs = audit_task.get("candidate_refs")
        if not isinstance(refs, list) or not refs:
            refs = _collect_candidate_refs_for_task(audit_task, report, start=start, end=end)
            audit_task["candidate_refs"] = refs
        pages_for_task = sorted({int(ref["page"]) for ref in refs if isinstance(ref, Mapping) and ref.get("page")})
        if not pages_for_task and (audit_task.get("source_address") or {}).get("page"):
            pages_for_task = [int(audit_task["source_address"]["page"])]
        if not pages_for_task and audit_task.get("code") in _EXCERPT_PAGE_LOCATABLE_CODES and start > 0 and end >= start:
            pages_for_task = _locate_pages_from_excerpt(
                output_dir,
                exact_sidecars,
                start=start,
                end=end,
                evidence_excerpt=str(audit_task.get("evidence_excerpt") or ""),
                key=str(audit_task.get("key") or ""),
                code=str(audit_task.get("code") or ""),
            )
        if audit_task.get("code") == "normalized_note_truncated" and pages_for_task:
            owner_pages = list(pages_for_task)
            for owner_page in owner_pages:
                if owner_page + 1 in exact_sidecars:
                    pages_for_task.append(owner_page + 1)
            pages_for_task = sorted(set(pages_for_task))
            audit_task["related_pages"] = pages_for_task
        if not pages_for_task:
            audit_task["context_status"] = "adjacent_note_page_mapping_unavailable"
            audit_task["context_error"] = (
                "No exact sidecar candidate page was found for this result-audit task; "
                "review cannot proceed until the source-to-page linkage is restored."
            )
        elif audit_task.get("context_status") != "supplemental_candidate_admitted":
            audit_task["context_status"] = "exact_adjacent_note_pages_resolved"
        _admit_polish_task_refs(audit_task, report, output_dir=output_dir, exact_sidecars=exact_sidecars)
        audit_task["pages"] = pages_for_task

    pages = sorted({int(page) for task in audit["findings"] for page in task.get("pages", [])})
    image_evidence = ensure_visual_review_images_fn(output_dir, set(pages), config) if pages else {"files": {}}
    image_files = image_evidence.get("files", {}) if isinstance(image_evidence, Mapping) else {}
    manifest_path = output_dir / "ocr_review_images.json"
    manifest_hash = sha256_file(manifest_path) if manifest_path.is_file() else None
    try:
        image_manifest_data = json.loads(manifest_path.read_text(encoding="utf-8")) if manifest_path.is_file() else {}
    except (OSError, ValueError):
        image_manifest_data = {}
    pages_by_num = {
        int(item["page"]): item
        for item in report.get("pages", []) or []
        if isinstance(item, Mapping) and str(item.get("page", "")).isdigit()
    }
    for task in audit["findings"]:
        record = first_by_file.get(str(task.get("file")), {})
        task_pages = [int(page) for page in task.get("pages", [])]
        task["visual_files"] = {}
        for page in task_pages:
            image_path = image_files.get(str(page))
            image_sha = sha256_file(output_dir / str(image_path)) if image_path and (output_dir / str(image_path)).is_file() else None
            if image_path and image_sha:
                task["visual_files"][str(page)] = {"path": str(image_path), "sha256": image_sha}
        task["visual_image_manifest_sha256"] = manifest_hash
        task["source_pdf_sha256"] = image_manifest_data.get("source_sha256") if isinstance(image_manifest_data, Mapping) else None
        task["unit_scope"] = str(record.get("chapter_id") or task.get("file"))
        if not task.get("candidate_refs"):
            refs = []
            for page_num in task_pages:
                page_row = pages_by_num.get(page_num, {})
                for source_field, default_source in (
                    ("candidates", "primary"),
                    ("audit_candidates", "primary"),
                    ("secondary_only_candidates", "secondary"),
                ):
                    for candidate in page_row.get(source_field, []) or []:
                        if isinstance(candidate, Mapping) and str(candidate.get("key") or "") == str(task.get("key") or ""):
                            refs.append({
                                "page": page_num,
                                "source": str(candidate.get("source") or default_source),
                                "block": int(candidate.get("block", -1)),
                            })
            task["candidate_refs"] = [ref for ref in refs if ref["block"] >= 0]
        if task.get("code") == "normalized_note_truncated":
            existing_refs = list(task.get("candidate_refs") or [])
            seen_ref_keys = {
                (int(ref["page"]), str(ref.get("source") or "primary"), int(ref["block"]))
                for ref in existing_refs
                if isinstance(ref, Mapping) and str(ref.get("page", "")).isdigit() and str(ref.get("block", "")).isdigit()
            }
            for page_num in task_pages:
                page_row = pages_by_num.get(page_num, {})
                for candidate in page_row.get("candidates", []) or []:
                    if (
                        isinstance(candidate, Mapping)
                        and candidate.get("result_audit_admitted") is True
                        and candidate.get("review_reason") == "truncated_continuation_recall"
                    ):
                        blk_idx = int(candidate.get("block", -1))
                        src = str(candidate.get("source") or "primary")
                        if blk_idx >= 0 and (page_num, src, blk_idx) not in seen_ref_keys:
                            seen_ref_keys.add((page_num, src, blk_idx))
                            existing_refs.append({"page": page_num, "source": src, "block": blk_idx})
            task["candidate_refs"] = existing_refs
        if task.get("code") == "unexplained_numeric_superscript" and not task.get("candidate_refs"):
            _admit_merged_superscript_note_blocks(
                task,
                report,
                output_dir=output_dir,
                exact_sidecars=exact_sidecars,
                pages_by_num=pages_by_num,
            )
