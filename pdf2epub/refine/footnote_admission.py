"""Recover truncated note definitions and admit continuation blocks."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Callable, Mapping, Optional

from ..footnote_markdown import collect_footnote_definition_blocks
from ..workflow_contracts import sha256_text
from .footnote_recovery_evidence import (
    _SECTION_HEADING_LABEL_RE,
    _block_content_hash,
    _chapter_page_range,
    _sidecar_block_digest,
    _strip_html_tags,
)
from .footnote_signals import _FURNITURE_LABEL_RE
from .footnote_source import markdown_inventory
from .footnote_visual import ensure_visual_review_images
from .layout_evidence import normalized_bbox, text_from_block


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
