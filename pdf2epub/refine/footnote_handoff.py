"""Prepare the footnote review hand-off and sparse unit contexts.

Candidate detection remains in :mod:`footnote_prepare`; this module owns the
filesystem contract presented to the workspace Subagent.
"""

from __future__ import annotations

import json
import hashlib
import copy
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Mapping, Optional

from ..workflow_contracts import atomic_write_json, atomic_write_text, sha256_file
from ..subagent_runtime import resolve_subagent_model
from ..footnote_markdown import collect_footnote_definition_blocks
from .endnote_review import (
    AMBIGUITIES_FILENAME,
    DECISIONS_FILENAME,
    collect_endnote_definition_ambiguities,
    write_endnote_definition_ambiguities,
)
from .footnote_contracts import FOOTNOTE_PREPARE_SCHEMA_VERSION
from .footnote_prepare import prepare_footnote_candidates
from .footnote_review_packet import write_review_packet
from .footnote_page_evidence import page_sidecar_index
from .footnote_polish_review import polish_semantic_issue_tasks
from .footnote_source import unit_records, markdown_inventory
from .footnote_structure import FOOTNOTE_STRUCTURE_EXEMPT_TYPES
from .footnote_visual import ensure_visual_review_images
from .footnote_matching import block_text_variants
from .footnote_result_audit import AUDIT_VERSION, _task_id
from .footnote_signals import _FURNITURE_LABEL_RE
from .layout_evidence import normalized_bbox, text_from_block

def _endnote_ambiguity_section(ambiguity_count: int) -> str:
    """Return the focused centralized-endnote review instructions."""
    return f"""
## Ambiguous centralized endnote definitions

The local endnote pass found {ambiguity_count} ambiguous centralized endnote
boundary item(s). This includes numbered lines and inline numeric superscripts
separated from note text by at least two spaces. Read `{AMBIGUITIES_FILENAME}`
and decide only those items; do not send every Notes line to review.

For each item, classify `line_text` with the surrounding context:
- `definition`: the `N.`/`N)`/`N：` marker starts a real endnote definition.
- `continuation`: the number is a page number, citation locator, or other printed
  number inside the preceding note/sentence, so this line belongs to the previous
  note and must not create a new definition.

For `kind: inline`, identity includes the exact original `line` and one-based
`column` of the superscript digits. Copy both `kind: "inline"` and `column`
exactly. `definition` starts a new endnote at that superscript; `continuation`
keeps the superscript and following text attached to the preceding note. Several
items may share one source line and each needs its own decision.

Use the previous/next lines and the scope key when present. A previous line ending
in `:` or `,` is the typical ambiguous case. Do not modify the body Markdown.
Write only valid JSON to `{DECISIONS_FILENAME}` with this shape:

```json
{{
  "schema_version": 2,
  "decisions": [
    {{
      "file": "chapter_10.part1.md",
      "line": 774,
      "kind": "line",
      "column": 1,
      "role": "continuation",
      "confidence": "high",
      "reason": "The number is a page locator; the sentence continues."
    }}
  ]
}}
```

Every manifest item needs exactly one decision. `review_required` is not an answer
here; the local apply stage fails closed until each item is `definition` or
`continuation`.
"""


def _focused_endnote_prompt(book_title: str, ambiguity_count: int) -> str:
    """Build a compact prompt used when only endnote boundaries need review."""
    return f"""# Centralized endnote definition review

Book: {book_title}

Page-footnote review is not applicable for this footnotes.mode. Only the
centralized endnote ambiguity review below is required; no page-footnote decision
file is needed. Do not reread or rewrite the whole book.
{_endnote_ambiguity_section(ambiguity_count)}"""


def _no_review_prompt(book_title: str, report: Mapping[str, Any]) -> str:
    """Build the minimal prompt used when no Subagent decision is required."""
    if report.get("footnote_mode") == "disabled":
        detail = (
            "Footnote and centralized endnote processing is disabled by "
            "footnotes.mode. No Subagent review or decision file is required."
        )
    else:
        detail = (
            "No page-footnote review or centralized endnote ambiguity review is "
            "required. No Subagent decision file is needed."
        )
    return f"# Footnote review\n\nBook: {book_title}\n\n{detail}\n"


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


def _review_prompt_page_context(
    report: Mapping[str, Any],
    ambiguity_count: int,
) -> tuple[str, str]:
    """Describe review pages and the source-specific review guidance."""
    review_pages = report["review_pages"]
    page_reports = {
        int(item["page"]): item
        for item in report.get("pages", [])
        if isinstance(item, Mapping) and str(item.get("page", "")).isdigit()
    }
    page_lines = []
    for page in review_pages:
        page_report = page_reports.get(int(page), {})
        primary = f"`{page_report.get('sidecar', f'pages/page_{int(page):03d}.ocr.json')}`"
        secondary = page_report.get("secondary_sidecar")
        line = f"- primary: {primary}"
        if secondary:
            line += f"; secondary: `{secondary}`"
        if page_report.get("consensus_visual_review"):
            line += " (OCR consensus marked this page for visual review)"
        if page_report.get("consensus_status") == "disagree":
            line += " (primary/secondary footnote candidate evidence differs)"
        if page_report.get("visual_file"):
            line += f"; visual: `{page_report['visual_file']}`"
        region_lines = []
        for region in page_report.get("footnote_regions", []) or []:
            if not isinstance(region, Mapping) or region.get("disposition") != "visual_audit_required":
                continue
            region_line = str(region.get("region_id"))
            if region.get("region_visual_file"):
                region_line += f" crop=`{region['region_visual_file']}`"
            reasons = ", ".join(str(item) for item in region.get("reasons", []) or [])
            if reasons:
                region_line += f" ({reasons})"
            region_lines.append(region_line)
        if region_lines:
            line += "; audit regions: " + ", ".join(region_lines)
        page_lines.append(line)
    page_text = "\n".join(page_lines) or "- 无需 Subagent 复核；仅保留本地高置信度候选。"
    source_guidance = (
        (
            "For native-text pages, use the recorded coordinates and font metadata as layout evidence. "
            "Candidates marked confidence=high have already passed the conservative local rule: an earlier "
            "same-page superscript reference matches the key and the note text is materially smaller than "
            "the body font. Do not create a second decision for those blocks. Review only confidence=review "
            "blocks, and distinguish them from citations, page furniture, and ordinary numbered prose."
            if report["source_kind"] == "native_text"
            else "If a page is marked as an OCR-consensus visual review, treat the local label as untrusted even when it says `Footnote`; compare the primary and secondary sidecars and the page image before deciding."
        )
        if report["footnote_mode"] == "footnotes"
        else (
            "Page-footnote extraction is not part of this footnotes.mode. "
            "Review only page items explicitly listed here and do not classify "
            "ordinary Notes content as a page footnote."
        )
    )
    if ambiguity_count:
        source_guidance += (
            " Page-footnote review follows the page instructions; centralized "
            "endnote ambiguities use the final section and write "
            f"`{DECISIONS_FILENAME}`."
        )
    return page_text, source_guidance


def _review_prompt_base(
    book_title: str,
    source_guidance: str,
    page_text: str,
) -> str:
    """Render the base footnote review prompt and marker contracts."""
    prompt = f"""# Footnote review\n\nBook: {book_title}\n\nRead `footnote_subagent_manifest.json`, `footnote_review_packet.json`, and `footnote_visual_audit_manifest.json`. The compact packet is hash-bound by the manifest. `footnote_candidates.json` remains the audit and recovery source; do not load it for routine review. Review exact page/source/block references and region IDs in the packet. Retain and inspect every listed adjacent-page window, primary/secondary sidecar, full-page image, and gap-review image even when no continuation candidate was emitted. Do not reread or rewrite the whole book. {source_guidance}\n\nCandidate page sidecars and visual evidence:\n{page_text}\n\nFor every listed review page, open the full-page `visual` PNG first. It is authoritative for the overall body/footnote boundary, page furniture, reading order, and cross-page context. When a `crop` PNG is present, open it as a zoomed supplement for small text and block-level details; never use the crop alone to decide whether a region belongs to the page footer or body. If the full-page image is unavailable, use the crop and sidecar coordinates.\n\nA region audit is one visual decision for the area, but the output must still contain one block decision for every listed review/audit block so the deterministic apply stage can address exact sidecar coordinates. Treat the page image as authoritative for region boundaries, continuations, headers, footers, and OCR omissions.\n\nUse these meanings strictly:\n- `footnote_start`: the beginning of a real page footnote; it will be moved to the end of its logical chapter.\n- `footnote_continuation`: text continuing a real footnote from an earlier page; it will be joined to that footnote.\n- `footnote_definition`: a complete footnote definition already presented as a note block.\n- `citation`: an in-text citation, quoted source, parenthetical/numeric reference, or other scholarly reference; it must stay in the body and must never be moved.\n- `bibliography`: a reference-list/bibliography entry; it must stay in place and must never be moved.\n- `body`: ordinary prose or an uncertain block that is not a footnote.\n\nWrite one `region_audits` entry for every audit region, with its exact `region_id`, a `disposition` of `footnote_region`, `body_region`, or `review_required`, and nested block decisions. A `review_required` region or block is unresolved and will block the workflow. Also keep a flat `decisions` array for compatibility; it may repeat the nested decisions, but do not emit duplicates. For each review/audit block assign exactly one role and keep its page, source, and block number. `source` defaults to `primary`; use `source: "secondary"` only for a candidate listed under `secondary_only_candidates`. For `footnote_start` and `footnote_definition`, copy the visible numeric key when present. For `footnote_continuation`, provide the key of the footnote it continues. A numeric marker alone is not enough to call something a footnote: if it is a citation or reference, use `citation` or `bibliography`.\n\nWrite only valid JSON to `footnote_decisions.json` with this shape:\n\n```json\n{{\n  "schema_version": {FOOTNOTE_PREPARE_SCHEMA_VERSION},\n  "region_audits": [\n    {{\n      "region_id": "page-125-region-01",\n      "disposition": "footnote_region",\n      "decisions": [\n        {{\n          "page": 125,\n          "source": "primary",\n          "block": 8,\n          "role": "footnote_continuation",\n          "key": "36",\n          "confidence": "high"\n        }}\n      ]\n    }}\n  ],\n  "decisions": []\n}}\n```\n\nIf a block or region is genuinely ambiguous, use `role` or `disposition: "review_required"` and explain it in `reason`; do not guess.\n"""
    prompt = prompt.replace(
        "Candidate page sidecars and visual evidence:",
        "When a `visual:` or `crop=` path is present, open that matching PNG and use it as the visual authority. "
        "Do not infer a footnote from the label alone. The report's "
        "`bottom_detection.suspected_missed_count` is a recall warning: inspect those pages' lower region "
        "even when no candidate was emitted.\n\nCandidate page sidecars and visual evidence:",
    )
    prompt += (
        "\n\nMarker identity contract: for moved definitions, copy the candidate's exact safe `key` and exact visible `marker_label`. "
        "`marker_label` preserves printed spelling and case (`*`, `**`, `†`, `‡`, `a`, `A`); `key` is internal ASCII identity. "
        "Never substitute one for the other. A bare `a)` may be a list item, and bare `*` may be multiplication or Markdown emphasis; "
        "classify only with explicit note syntax/label and page-image evidence. If multiple body markers could match, provide an exact short `marker_context`; apply refuses to guess. "
        "If the same chapter contains multiple identical non-numeric markers (for example several `*`, `**`, or `†`), every `footnote_start`/`footnote_definition` decision must include a precise `marker_context` with the surrounding text that locates its marker uniquely; otherwise `footnote-validate` fails immediately. "
        "Continuations use the start's internal `key`.\n\n"
    )
    prompt += (
        "\n\nFor every secondary-only moved decision, also include "
        "`primary_disposition`: `absent` when the Chandra/refinement text truly "
        "does not contain this note, or `remove` when it contains a duplicate "
        "primary block. For `remove`, include `primary_blocks` (or one integer "
        "`primary_block`) so the local stage can delete only the reviewed block. "
        "If the body contains more than one possible marker with this key, include "
        "`marker_context` with a short exact surrounding phrase; the local stage "
        "will refuse to guess between repeated markers.\n\n"
        "Do not reread or rewrite the whole book.\n"
    )
    return prompt


def _review_prompt_continuation(report: Mapping[str, Any]) -> str:
    """Render the missing-continuation review section."""
    prompt = ""
    if report.get("continuation_reviews"):
        continuation_task_lines = []
        for task in report.get("continuation_reviews", []) or []:
            if not isinstance(task, Mapping):
                continue
            source_note = task.get("source_note", {})
            image_paths = ", ".join(
                f"page {page}: `{image.get('path')}`"
                for page, image in (task.get("visual_files", {}) or {}).items()
                if isinstance(image, Mapping) and image.get("path")
            )
            continuation_task_lines.append(
                f"- `{task.get('task_id')}` source page {source_note.get('page')}, "
                f"key `{source_note.get('key')}`, ending `{source_note.get('text_ending')}`; "
                f"review pages {task.get('pages')}: {image_paths or 'required image unavailable'}"
            )
        prompt += (
            "\n\n## Missing continuation review tasks\n\n"
            "For each `continuation_reviews` task, open every listed full-page image. "
            "Review only the exact source note and every listed page. Add exactly one object "
            "per task to `continuation_reviews` in `footnote_decisions.json`, keyed by the exact "
            "`task_id`. Use `outcome: truncated_source_exception` only when the page image shows "
            "the source itself ends there or the hyphen is intentional, or `confirmed_not_a_footnote` "
            "when the image shows the candidate is ordinary body text. Explain the image evidence "
            "in `reason`. Use `outcome: recovered_continuation` only when the next page "
            "image visibly contains the missing continuation; include the exact visible text and "
            "the existing note `key`. Never infer text from context or OCR alone. Each record must "
            "include `evidence_pages` listing every task page. A task on the final physical PDF page "
            "can only be `truncated_source_exception` or `confirmed_not_a_footnote`. No ordinary block decision clears "
            "this task.\n\nTasks and exact image paths:\n"
            + "\n".join(continuation_task_lines)
            + "\n"
        )
    return prompt


def _apply_review_prompt_mode(
    prompt: str,
    book_title: str,
    report: Mapping[str, Any],
    *,
    ambiguity_count: int,
    page_review_required: bool,
) -> str:
    """Replace or extend the base prompt for the current review mode."""
    if report["footnote_mode"] == "disabled":
        prompt = _no_review_prompt(book_title, report)
        if report.get("warnings"):
            prompt += "\nConfigured mode warning: " + " ".join(
                str(item.get("message")) for item in report["warnings"]
                if isinstance(item, Mapping) and item.get("message")
            ) + "\n"
    elif page_review_required:
        if ambiguity_count:
            prompt += _endnote_ambiguity_section(ambiguity_count)
    elif ambiguity_count:
        prompt = _focused_endnote_prompt(book_title, ambiguity_count)
    else:
        prompt = _no_review_prompt(book_title, report)
    return prompt


def _review_prompt_audit(audit: Mapping[str, Any], report: Mapping[str, Any]) -> str:
    """Render post-result audit findings for the reviewer."""
    prompt = ""
    if audit.get("findings") and report["footnote_mode"] != "disabled":
        task_lines = []
        for task in audit["findings"]:
            refs = task.get("candidate_refs", [])
            ref_text = ", ".join(
                f"{ref['page']}:{ref['source']}:{ref['block']}" for ref in refs
            ) or "no existing page/block candidate; do not mark confirmed_footnote"
            images = ", ".join(
                f"page {page}: {item.get('path')}" for page, item in (task.get("visual_files") or {}).items()
            ) or "required page image unavailable"
            task_lines.append(
                f"- task_id={task['task_id']} evidence_sha256={task['evidence_sha256']} "
                f"file={task['file']} line={task['line']} scope={task.get('unit_scope')} "
                f"excerpt={task['evidence_excerpt']!r}; candidates=[{ref_text}]; images=[{images}]"
            )
        prompt += (
            "\n\n## Post-result audit findings\n\n"
            "For each exact source block below, compare its cited full-page image and sidecar context. "
            "Do not use words or numbering alone to decide footnote semantics. Return exactly one "
            "`result_audit_reviews` object per task with task_id, exact evidence_sha256, outcome, "
            "reason, and every evidence page. Allowed outcomes: `legitimate_non_footnote` for a "
            "citation/formula/ordinary body block; `truncated_source_exception` only when the image "
            "shows the source itself is intentionally incomplete; `confirmed_footnote` only when an "
            "exact listed candidate_ref is selected and the same page/block is also assigned a "
            "matching footnote role in the ordinary `decisions` array. Never invent a missing note or "
            "accept a confirmed note without that exact candidate decision. Preserve any existing "
            "nested Markdown footnote references in the source paragraph.\n\n"
            + "\n".join(task_lines)
            + "\n\nUse these objects in the existing `footnote_decisions.json`; keep its normal schema_version.\n"
        )
        if any(task.get("code") == "polish_semantic_issue" for task in audit.get("findings", [])):
            prompt += (
                "\n\nFor a `polish_semantic_issue`, compare the exact source excerpt, OCR sidecar, and cited page image. "
                "To override a whole existing OCR block's decision cleanly (e.g. changing a multi-item block from `footnote` to `body`), emit `override: true` on the updated block decision. "
                "If one OCR block mixes body and footnote text, replace that block's whole-block decision with `role: \"body\", override: true` and a `segments` array. "
                "Each segment must contain its exact OCR `text` and a `role`; moved segments also need their exact `key` and visible `marker_label` when applicable. "
                "List segments in physical reading order. The apply stage moves only exact footnote segments and leaves body text at its source position; it rejects duplicate, overlapping, stale, or non-unique excerpts. "
                "Do not use the polished target excerpt to infer source ownership.\n"
            )
    return prompt


def _review_prompt_recovery(
    polish_semantic_blockers: list[Any],
    recovery_required: bool,
) -> str:
    """Render exact Polish semantic recovery blockers."""
    prompt = ""
    if recovery_required:
        recovery_rows = []
        for blocker in polish_semantic_blockers:
            if not isinstance(blocker, Mapping):
                continue
            recovery_rows.append(
                f"- file `{blocker.get('file')}`, issue `{blocker.get('issue_id') or 'unknown'}`, "
                f"kind `{blocker.get('kind')}`, stage `{blocker.get('mapping_stage') or 'review validation'}`: "
                f"{blocker.get('message')}. Recovery: {blocker.get('recovery')}"
            )
        prompt += (
            "\n\n## Polish semantic recovery required\n\n"
            "This handoff contains unresolved Polish semantic review blockers. Do not invent a page/block address, "
            "do not add a footnote decision for a blocker, and do not treat it as a normal visual candidate. "
            "Have the original Polish Reviewer update the existing semantic sidecar, preserving the unresolved issue "
            "until its exact excerpt maps; then rerun `footnote-prepare`. Other listed exact visual tasks remain independently actionable.\n\n"
            + "\n".join(recovery_rows)
            + "\n"
        )
    return prompt


def _review_prompt_escalation(escalated: list[Any]) -> str:
    """Render the bounded-reflow human decision stop."""
    rows = []
    for item in escalated:
        if not isinstance(item, Mapping):
            continue
        rows.append(
            f"- file `{item.get('file')}`, issue `{item.get('issue_id') or 'unknown'}`, "
            f"rounds {item.get('rounds')}/{item.get('max_rounds')}: {item.get('message')}. "
            f"Recovery: {item.get('recovery')}"
        )
    if not rows:
        return ""
    return (
        "\n\n## Human review required: bounded polish/footnote reflow\n\n"
        "These files already consumed the bounded polish->footnote reflow rounds. Do not add "
        "new visual tasks or decisions for them, and do not rerun footnote apply. Ask a human "
        "for one explicit decision, then resume with that decision.\n\n"
        + "\n".join(rows)
        + "\n"
    )


def _render_review_prompt(
    book_title: str,
    report: Mapping[str, Any],
    *,
    ambiguity_count: int,
    page_review_required: bool,
    audit: Mapping[str, Any],
    recovery_required: bool,
    polish_semantic_blockers: list[Any],
    model: str,
    polish_semantic_escalated: list[Any] | None = None,
) -> str:
    """Render the footnote review prompt for the current prepared state."""
    page_text, source_guidance = _review_prompt_page_context(report, ambiguity_count)
    # Continuation text is appended after the base contract, matching the
    # historical ordering.
    prompt = (
        _review_prompt_base(book_title, source_guidance, page_text)
        + _review_prompt_continuation(report)
    )
    prompt = _apply_review_prompt_mode(
        prompt,
        book_title,
        report,
        ambiguity_count=ambiguity_count,
        page_review_required=page_review_required,
    )
    prompt += _review_prompt_audit(audit, report)
    prompt += _review_prompt_recovery(polish_semantic_blockers, recovery_required)
    prompt += _review_prompt_escalation(list(polish_semantic_escalated or []))
    prompt += f"\nRecommended model: `{model}`.\n"
    return prompt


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
) -> None:
    """Attach polish semantic review tasks and their exact page blocks."""
    if records:
        from ..polish_footnote_semantics import (
            MAX_REFLOW_ROUNDS,
            escalated_reflow_files,
        )

        escalated_files = escalated_reflow_files(output_dir)
        polish_tasks, polish_diagnostics = polish_semantic_issue_tasks(
            output_dir, records, source_texts, exact_sidecars, report,
        )
        stale_semantic_files = sorted({
            str(item.get("file")) for item in polish_diagnostics
            if isinstance(item, Mapping) and item.get("kind") == "stale_contract"
        })
        # Malformed reviews cannot be mapped at all and still need the original
        # Reviewer. Mapping failures are only per-issue: the issue is surfaced
        # as a warning while every other mappable issue continues.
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
        audit["polish_semantic_escalated"] = [
            {
                "file": str(task.get("file") or ""),
                "issue_id": str((task.get("polish_issue") or {}).get("issue_id") or ""),
                "task_id": str(task.get("task_id") or ""),
                "rounds": int(escalated_files.get(str(task.get("file") or ""), {}).get("rounds") or 0),
                "max_rounds": MAX_REFLOW_ROUNDS,
                "message": (
                    "the polish->footnote reflow already exceeded its bounded rounds; "
                    "automatic retries are paused"
                ),
                "recovery": (
                    "ask a human to decide the remaining Polish semantic issue, then use "
                    "polish --resume --retry-after-human-review with that decision"
                ),
            }
            for task in escalated_tasks
        ]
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
        if audit["polish_semantic_escalated"]:
            audit.setdefault("warnings", []).append(
                "Polish semantic reflow reached its bounded round limit for "
                + ", ".join(sorted({item["file"] for item in audit["polish_semantic_escalated"]}))
                + "; footnote tasks are not dispatched again until a human decides."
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
    part_ranges = _load_explicit_part_page_ranges(output_dir)
    if isinstance(prior_result_audit, Mapping):
        restored_review_tasks = [
            item for item in [
                *(prior_result_audit.get("reviewed_candidate_tasks", []) if isinstance(prior_result_audit.get("reviewed_candidate_tasks"), list) else []),
                *(prior_result_audit.get("applied_result_audit_review_tasks", []) if isinstance(prior_result_audit.get("applied_result_audit_review_tasks"), list) else []),
            ] if isinstance(item, Mapping) and item.get("task_id")
        ]
        audit["reviewed_candidate_tasks"] = list({str(item["task_id"]): dict(item) for item in restored_review_tasks}.values())
        dropped_review_ids = set()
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
            start, end = part_ranges.get(owner_name, (int(unit.get("start_page", old_page)), int(unit.get("end_page", old_page)))) if unit else (old_page, old_page)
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
                    if not isinstance(block, Mapping):
                        continue
                    content = {key: str(block.get(key) or "") for key in ("text", "html", "label")}
                    digest = hashlib.sha256(json.dumps(content, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest()
                    if digest == expected_hash:
                        matches.append((int(candidate_page), index, entry, block))
            if len(matches) == 1:
                new_page, new_block, entry, block = matches[0]
                reviewed["source_address"] = {"page": new_page, "source": old_source, "block": new_block,
                    "sidecar": entry.get("path"), "sidecar_sha256": entry.get("sha256")}
                reviewed["evidence_sha256"] = hashlib.sha256(json.dumps(
                    {"sidecar_sha256": entry.get("sha256"), "block": block},
                    ensure_ascii=False, sort_keys=True, separators=(",", ":"),
                ).encode("utf-8")).hexdigest()
                if reviewed.get("evidence_origin") == "source_markdown":
                    if not owner_name or Path(owner_name).name != owner_name:
                        dropped_review_ids.add(str(reviewed.get("task_id") or ""))
                        continue
                    owner_path = output_dir / "ocr_markdown" / owner_name
                    if not owner_path.is_file():
                        dropped_review_ids.add(str(reviewed.get("task_id") or ""))
                        continue
                    current_file_sha = sha256_file(owner_path)
                    if reviewed.get("code") == "polish_semantic_issue":
                        excerpt = str(reviewed.get("evidence_excerpt") or "")
                        excerpt_name = str(reviewed.get("polish_raw_source_file") or owner_name)
                        excerpt_path = output_dir / "ocr_markdown" / excerpt_name if Path(excerpt_name).name == excerpt_name else owner_path
                        try:
                            excerpt_text = excerpt_path.read_text(encoding="utf-8")
                        except (OSError, UnicodeError):
                            excerpt_text = ""
                        polish_issue = reviewed.get("polish_issue") if isinstance(reviewed.get("polish_issue"), Mapping) else {}
                        raw_excerpt_hash = polish_issue.get("raw_source_excerpt_sha256")
                        if (
                            not excerpt
                            or excerpt_text.count(excerpt) != 1
                            or (raw_excerpt_hash and hashlib.sha256(excerpt.encode("utf-8")).hexdigest() != raw_excerpt_hash)
                        ):
                            dropped_review_ids.add(str(reviewed.get("task_id") or ""))
                            continue
                        reviewed["evidence_file_sha256"] = current_file_sha
                    else:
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
                                span_hash = hashlib.sha256(projected[span_start:span_end].encode("utf-8")).hexdigest()
                                matches_span = span_hash == reviewed.get("evidence_source_span_sha256")
                            except (OSError, UnicodeError, TypeError, ValueError):
                                matches_span = False
                        if matches_existing_file or matches_span:
                            reviewed["evidence_file_sha256"] = current_file_sha
                        else:
                            dropped_review_ids.add(str(reviewed.get("task_id") or ""))
                            continue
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
            from ..workflow_contracts import atomic_write_json
            atomic_write_json(output_dir / "footnote_decisions.json", prior_review_data)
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
                        content = {key: str(possible.get(key) or "") for key in ("text", "html", "label")} if isinstance(possible, Mapping) else {}
                        digest = hashlib.sha256(json.dumps(content, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest()
                        if digest == str(saved.get("block_content_sha256") or ""):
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
                        for candidate_source in (source,):
                            try:
                                data = json.loads((output_dir / str(entry["path"])).read_text(encoding="utf-8"))
                            except (OSError, UnicodeError, json.JSONDecodeError, KeyError, TypeError):
                                continue
                            for index, block in enumerate(data.get("blocks", []) if isinstance(data, Mapping) else []):
                                if not isinstance(block, Mapping):
                                    continue
                                content = {key: str(block.get(key) or "") for key in ("text", "html", "label")}
                                digest = hashlib.sha256(json.dumps(content, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest()
                                if digest == expected_hash:
                                    matches.append((int(candidate_page), str(candidate_source), index, entry, block))
                    if len(matches) == 1:
                        page, source, block_index, sidecar_entry, block_data = matches[0]
                        address = {**dict(address), "page": page, "source": source, "block": block_index,
                                   "sidecar": sidecar_entry.get("path"), "sidecar_sha256": sidecar_entry.get("sha256")}
                if block_data is None:
                    # Do not silently drop an approved candidate when evidence
                    # changed or became ambiguous. Surface a scoped review task.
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
                        task_id = "fra-" + hashlib.sha256(identity.encode("utf-8")).hexdigest()[:20]
                    current_sidecar = sidecar_entry if isinstance(sidecar_entry, Mapping) else {}
                    current_address = {"page": page, "source": source, "block": block_index,
                                       "sidecar": current_sidecar.get("path"),
                                       "sidecar_sha256": current_sidecar.get("sha256")}
                    current_text = str(current.get("text") or current.get("html") or "") if isinstance(current, Mapping) else str(saved.get("evidence_excerpt") or "")
                    review_refs = [{"page": page, "source": source, "block": block_index}]
                    if len(matches) > 1:
                        review_refs = []
                        for match_page, match_source, match_block, match_entry, match_data in matches:
                            review_refs.append({"page": match_page, "source": match_source, "block": match_block})
                            match_row = next((row for row in report.get("pages", []) or [] if isinstance(row, dict) and int(row.get("page", 0)) == match_page), None)
                            if match_row is None:
                                match_row = {"page": match_page, "candidates": [], "secondary_only_candidates": []}
                                report.setdefault("pages", []).append(match_row)
                            match_field = "secondary_only_candidates" if match_source == "secondary" else "candidates"
                            match_rows = match_row.setdefault(match_field, [])
                            if not any(isinstance(row, Mapping) and int(row.get("block", -1)) == match_block and str(row.get("source") or "primary") == match_source for row in match_rows):
                                match_rows.append({"page": match_page, "source": match_source, "block": match_block,
                                    "order": match_data.get("order", match_block), "label": str(match_data.get("label") or "Text"),
                                    "bbox": match_data.get("bbox"), "key": str(saved.get("key") or ""),
                                    "confidence": "review", "disposition": "review_required",
                                    "text": str(match_data.get("text") or match_data.get("html") or "")[:240],
                                    "result_audit_admitted": True, "review_reason": "admitted_candidate_mapping_ambiguous"})
                        first_page, first_source, first_block, first_entry, first_data = matches[0]
                        page, source, block_index = first_page, first_source, first_block
                        current_sidecar = first_entry
                        current_address = {"page": page, "source": source, "block": block_index,
                                           "sidecar": first_entry.get("path"), "sidecar_sha256": first_entry.get("sha256")}
                        current = first_data
                        current_text = str(current.get("text") or current.get("html") or "")
                    finding_digest = hashlib.sha256(json.dumps(
                        {"sidecar_sha256": current_sidecar.get("sha256"), "block": current},
                        ensure_ascii=False, sort_keys=True, separators=(",", ":"),
                    ).encode("utf-8")).hexdigest() if isinstance(current, Mapping) else hashlib.sha256(current_text.encode("utf-8")).hexdigest()
                    p_row = next((row for row in report.get("pages", []) or [] if isinstance(row, dict) and int(row.get("page", 0)) == page), None)
                    if p_row is None:
                        p_row = {"page": page, "candidates": [], "secondary_only_candidates": []}
                        report.setdefault("pages", []).append(p_row)
                    field = "secondary_only_candidates" if source == "secondary" else "candidates"
                    candidate_rows = p_row.setdefault(field, [])
                    if not any(isinstance(row, Mapping) and int(row.get("block", -1)) == block_index and str(row.get("source") or "primary") == source for row in candidate_rows):
                        candidate_rows.append({"page": page, "source": source, "block": block_index,
                            "order": current.get("order", block_index) if isinstance(current, Mapping) else block_index,
                            "label": str(current.get("label") or "Text") if isinstance(current, Mapping) else "Text",
                            "bbox": current.get("bbox") if isinstance(current, Mapping) else None,
                            "key": str(saved.get("key") or ""), "confidence": "review",
                            "disposition": "review_required", "text": current_text[:240],
                            "result_audit_admitted": True,
                            "review_reason": "admitted_candidate_evidence_changed"})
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
                    continue
            if isinstance(sidecar_entry, Mapping):
                address = {**dict(address), "sidecar": sidecar_entry.get("path"), "sidecar_sha256": sidecar_entry.get("sha256")}
            page_row = next((row for row in report.get("pages", []) or [] if isinstance(row, dict) and int(row.get("page", 0)) == page), None)
            if not isinstance(page_row, dict):
                page_row = {"page": page, "candidates": [], "secondary_only_candidates": []}
                report.setdefault("pages", []).append(page_row)
            key = str(saved.get("key") or "")
            block_text = str(block_data.get("text") or block_data.get("html") or "") if isinstance(block_data, Mapping) else ""
            candidate = {
                "page": page, "source": source, "block": block_index,
                "order": block_data.get("order", block_index) if isinstance(block_data, Mapping) else block_index,
                "label": str(block_data.get("label") or "Text") if isinstance(block_data, Mapping) else "Text",
                "bbox": block_data.get("bbox") if isinstance(block_data, Mapping) else None,
                "key": key, "confidence": "review", "disposition": "review_required",
                "text": block_text[:240], "result_audit_admitted": True,
                "review_reason": "preserved_exact_result_audit_admission",
            }
            field = "secondary_only_candidates" if source == "secondary" else "candidates"
            candidates = page_row.setdefault(field, [])
            if not any(isinstance(item, Mapping) and int(item.get("block", -1)) == block_index and str(item.get("source") or "primary") == source for item in candidates):
                candidates.append(candidate)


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
    from ..workflow_contracts import atomic_write_json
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
        saved = None
        for item in evidence_rows:
            if not isinstance(item, Mapping):
                continue
            try:
                address = (int(item.get("page", -1)), str(item.get("source") or "primary"), int(item.get("block", -1)))
            except (TypeError, ValueError):
                continue
            if (address == old and str(item.get("role") or "") == str(decision.get("role") or "")
                    and str(item.get("key") or "") == str(decision.get("key") or "")):
                saved = item
                break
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
        if isinstance(direct_block, Mapping):
            direct_content = {key: str(direct_block.get(key) or "") for key in ("text", "html", "label")}
            direct_hash = hashlib.sha256(json.dumps(direct_content, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest()
            if direct_hash == str(saved["block_content_sha256"]):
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
                    if not isinstance(block, Mapping):
                        continue
                    content = {key: str(block.get(key) or "") for key in ("text", "html", "label")}
                    digest = hashlib.sha256(json.dumps(content, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest()
                    if digest == str(saved["block_content_sha256"]):
                        matches.append((int(page), index))
        if len(matches) == 1:
            new_page, new_block = matches[0]
            if (new_page, new_block) != (old[0], old[2]):
                decision["page"], decision["block"] = new_page, new_block
                changed = True
        else:
            task_id = "fra-" + hashlib.sha256(f"decision:{owner}:{old[1]}:{saved['block_content_sha256']}".encode("utf-8")).hexdigest()[:20]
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
            current_evidence = hashlib.sha256(json.dumps(
                {"sidecar_sha256": current_entry.get("sha256"), "block": current_block},
                ensure_ascii=False, sort_keys=True, separators=(",", ":"),
            ).encode("utf-8")).hexdigest()
            current_address_mapping = {"page": current_address[0], "source": current_address[1], "block": current_address[2],
                                      "sidecar": current_entry.get("path"), "sidecar_sha256": current_entry.get("sha256")}
            if not refs:
                refs = [{"page": current_address[0], "source": current_address[1], "block": current_address[2]}]
            p_row = next((row for row in report.get("pages", []) or [] if isinstance(row, dict) and int(row.get("page", 0)) == current_address[0]), None)
            if p_row is None:
                p_row = {"page": current_address[0], "candidates": [], "secondary_only_candidates": []}
                report.setdefault("pages", []).append(p_row)
            field = "secondary_only_candidates" if old[1] == "secondary" else "candidates"
            row_list = p_row.setdefault(field, [])
            if not any(isinstance(item, Mapping) and int(item.get("block", -1)) == current_address[2] and str(item.get("source") or "primary") == old[1] for item in row_list):
                row_list.append({"page": current_address[0], "source": old[1], "block": current_address[2],
                    "order": current_block.get("order", current_address[2]), "label": str(current_block.get("label") or "Text"),
                    "bbox": current_block.get("bbox"), "key": str(saved.get("key") or ""),
                    "confidence": "review", "disposition": "review_required", "text": content_text[:240],
                    "review_reason": "successful_decision_evidence_changed"})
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
        signature = "".join(char.casefold() for char in body if char.isalnum())
        if not signature:
            audit_task["context_status"] = "truncated_definition_signature_unavailable"
            continue
        record = next((item for item in records if str(item.get("name") or "") == file), {})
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
                    if not isinstance(block_data, Mapping):
                        continue
                    block_text = str(block_data.get("text") or block_data.get("html") or "")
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
        block_digest = hashlib.sha256(json.dumps(
            {"sidecar_sha256": sidecar_entry["sha256"], "block": block_data},
            ensure_ascii=False, sort_keys=True, separators=(",", ":"),
        ).encode("utf-8")).hexdigest()
        audit_task["task_id"] = "fra-" + hashlib.sha256(
            f"result-audit-truncated-sidecar\0{file}\0{key}\0{block_digest}".encode("utf-8")
        ).hexdigest()[:20]
        audit_task["evidence_origin"] = "source_sidecar"
        audit_task["evidence_sha256"] = block_digest
        audit_task["source_address"] = {
            "page": page, "source": source, "block": block_index,
            "sidecar": sidecar_entry["path"], "sidecar_sha256": sidecar_entry["sha256"],
        }
        audit_task["candidate_refs"] = [{"page": page, "source": source, "block": block_index}]
        audit_task["pages"] = sorted({page, *(int(value) for value in audit_task.get("pages", []) if str(value).isdigit())})
        audit_task["context_status"] = "exact_truncated_definition_page_resolved"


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

    def _block_content_hash(block: Mapping[str, Any]) -> str:
        content = {key: str(block.get(key) or "") for key in ("text", "html", "label")}
        return hashlib.sha256(
            json.dumps(content, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
        ).hexdigest()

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
        new_row = {"page": page_num, "candidates": [], "secondary_only_candidates": []}
        report.setdefault("pages", []).append(new_row)
        page_rows[page_num] = new_row
        return new_row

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
        chapter_end_by_id: dict[str, int] = {}
        for rec in records:
            cid = str(rec.get("chapter_id") or "")
            if cid:
                chapter_end_by_id[cid] = max(chapter_end_by_id.get(cid, 0), int(rec.get("end_page") or 0))
        for finding in truncated:
            file = str(finding.get("file") or "")
            excerpt = str(finding.get("evidence_excerpt") or "")
            sig = "".join(ch.casefold() for ch in excerpt.split(":", 1)[-1] if ch.isalnum())
            if len(sig) < 25:
                continue
            record = next((r for r in records if str(r.get("name") or "") == file), None)
            if not record:
                continue
            start_p, end_p = int(record.get("start_page") or 0), int(record.get("end_page") or 0)
            chapter_end_p = max(end_p, chapter_end_by_id.get(str(record.get("chapter_id") or ""), end_p))
            start_pages = []
            for p in range(start_p, end_p + 1):
                data = _load_sidecar(p, "primary")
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
                sidecar_data = _load_sidecar(next_p, "primary")
                if not isinstance(sidecar_data, Mapping):
                    continue
                blocks = sidecar_data.get("blocks", [])
                if not isinstance(blocks, list) or not blocks:
                    continue
                row = _ensure_page_row(next_p)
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

                def _append_recalled_block(idx: int, blk: Mapping[str, Any], nbbox: list[float]) -> None:
                    cands.append({
                        "page": next_p,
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
                    existing_blocks.add(idx)
                    row["has_review_candidates"] = True
                    newly_added_review_pages.add(next_p)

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
                    if _FURNITURE_LABEL_RE.search(label) or re.search(r"(?:^section[\s_-]*header$|^title$|^heading$)", label, re.IGNORECASE):
                        continue
                    if label.casefold() == "text" and idx not in existing_blocks:
                        nbbox = normalized_bbox(blk, sidecar_data) or [0.0, 0.0, 0.0, 0.0]
                        _append_recalled_block(idx, blk, nbbox)
                    break

    if newly_added_review_pages:
        report["review_required"] = True
        existing_review_pages = {
            int(p) for p in (report.get("review_pages") or []) if str(p).isdigit()
        }
        report["review_pages"] = sorted(existing_review_pages | newly_added_review_pages)
        image_evidence = ensure_visual_review_images(output_dir, newly_added_review_pages, config)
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
            block_digest = hashlib.sha256(json.dumps(
                {"sidecar_sha256": sidecar_entry.get("sha256"), "block": block_data},
                ensure_ascii=False, sort_keys=True, separators=(",", ":"),
            ).encode("utf-8")).hexdigest()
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
            task_id = "fra-" + hashlib.sha256(identity.encode("utf-8")).hexdigest()[:20]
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
            numbered = re.match(r"^\s*(?:[-*+]\s+)?(?P<key>\d{1,3})[.)](?:\\)?\s+", source_line)
            if not numbered or numbered.group("key") != key:
                continue
            excerpt = source_line.strip()
            evidence_hash = hashlib.sha256(excerpt.encode("utf-8")).hexdigest()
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
            numbered = re.match(r"^\s*(?:[-*+]\s+)?(?P<key>\d{1,3})[.)](?:\\)?\s+", candidate_line)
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
        block_digest = hashlib.sha256(json.dumps(
            {"sidecar_sha256": sidecar_entry["sha256"], "block": block_data},
            ensure_ascii=False, sort_keys=True, separators=(",", ":"),
        ).encode("utf-8")).hexdigest()
        page_row = next((row for row in report.get("pages", []) or [] if isinstance(row, Mapping) and int(row.get("page", 0)) == page), None)
        if not isinstance(page_row, dict):
            continue
        # Preserve the original semantic finding identity alongside the
        # sidecar address used for visual-review freshness. The resulting
        # exception must match both this exact finding and this exact block.
        audit_task["source_task_id"] = str(audit_task.get("task_id") or "")
        audit_task["source_evidence_sha256"] = str(audit_task.get("evidence_sha256") or "")
        candidate = {
            "page": page, "source": source, "block": block_index,
            "order": block_data.get("order", block_index), "label": "Text",
            "bbox": block_data.get("bbox"), "key": key, "confidence": "review",
            "disposition": "review_required", "text": block_text[:240],
            "result_audit_admitted": True,
            "review_reason": "exact_source_signature_match_to_unclassified_numbered_note_block",
        }
        candidate_field = "secondary_only_candidates" if source == "secondary" else "candidates"
        candidates = page_row.setdefault(candidate_field, [])
        if not any(isinstance(item, Mapping) and (int(item.get("block", -1)), str(item.get("source") or "primary")) == (block_index, source) for item in candidates):
            candidates.append(candidate)
        audit_task["key"] = key
        audit_task["task_id"] = "fra-" + hashlib.sha256(
            f"result-audit-sidecar\0{audit_task.get('code')}\0{file}\0{line_number}\0{block_digest}".encode("utf-8")
        ).hexdigest()[:20]
        audit_task["evidence_origin"] = "source_sidecar"
        audit_task["source_address"] = {
            "page": page, "source": source, "block": block_index,
            "sidecar": sidecar_entry["path"], "sidecar_sha256": sidecar_entry["sha256"],
        }
        audit_task["evidence_sha256"] = block_digest
        audit_task["evidence_excerpt"] = block_text[:280]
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
        block_digest = hashlib.sha256(json.dumps(
            {"sidecar_sha256": sidecar_entry["sha256"], "block": block_data},
            ensure_ascii=False, sort_keys=True, separators=(",", ":"),
        ).encode("utf-8")).hexdigest()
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
            audit_task["evidence_source_span_sha256"] = hashlib.sha256(
                projected_source[start:end].encode("utf-8")
            ).hexdigest()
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


_EXCERPT_PAGE_LOCATABLE_CODES = frozenset({
    "unexplained_numeric_superscript",
    "unexplained_unicode_superscript",
    "possible_body_note_boundary_contamination",
    "normalized_note_truncated",
    "suspected_numbered_note_definition",
    "cross_page_body_note_boundary",
})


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
    sup_token = f"<sup>{key_text}</sup>" if key_text else ""
    if code in {"unexplained_numeric_superscript", "unexplained_unicode_superscript"}:
        anchor_snippets: list[str] = []
        if sup_token and sup_token in excerpt_compact:
            idx = excerpt_compact.index(sup_token)
            anchor_snippets.append(excerpt_compact[max(0, idx - 12): idx + len(sup_token) + 12])
        elif excerpt_compact:
            anchor_snippets.append(excerpt_compact[:28])
        matched: list[int] = []
        for p_num, raw_text in page_texts:
            page_compact = re.sub(r"\s+", "", raw_text)
            if anchor_snippets and any(snippet in page_compact for snippet in anchor_snippets):
                matched.append(p_num)
            elif not anchor_snippets and sup_token and sup_token in page_compact:
                matched.append(p_num)
        if matched:
            return matched

    nonempty_lines = [
        re.sub(r"^\[\^[^\]]+\]:?\s*", "", ln.strip())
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
    def _strip_tags_compact(value: str) -> str:
        stripped = re.sub(r"<sup\b[^>]*>.*?</sup>", "", value, flags=re.IGNORECASE)
        stripped = re.sub(r"\[\^[^\]]+\]:?", "", stripped)
        return re.sub(r"\s+", "", stripped)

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
    def _alnum_compact(value: str) -> str:
        stripped = re.sub(r"<sup\b[^>]*>.*?</sup>|\[\^[^\]]+\]:?", "", value, flags=re.IGNORECASE)
        return re.sub(r"[^0-9A-Za-zÀ-ÖØ-öø-ÿ\u4e00-\u9fff]+", "", stripped)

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


def _populate_visual_context(
    audit: dict[str, Any],
    report: dict[str, Any],
    *,
    output_dir: Path,
    records: list[Mapping[str, Any]],
    exact_sidecars: Mapping[Any, Any],
    config: Optional[Mapping[str, Any]],
) -> None:
    """Resolve candidate refs, page sets and visual evidence for every audit task."""
    if audit.get("findings"):
        first_by_file = {str(record["name"]): record for record in records}
        for audit_task in audit["findings"]:
            record = first_by_file.get(str(audit_task.get("file")), {})
            start, end = int(record.get("start_page") or 0), int(record.get("end_page") or 0)
            refs = audit_task.get("candidate_refs")
            if not isinstance(refs, list) or not refs:
                neighbor_keys = audit_task.get("neighbor_keys")
                keys = {str(key) for key in neighbor_keys} if isinstance(neighbor_keys, list) else set()
                raw_keys = str(audit_task.get("key") or "").split(",")
                keys.update(raw_keys)
                for k in raw_keys:
                    m = re.match(r"^fnm-number-(\d+)", k)
                    if m:
                        keys.add(m.group(1))
                keys.discard("")
                refs = []
                for page_row in report.get("pages", []) or []:
                    page_number = int(page_row.get("page", 0))
                    task_page = int(audit_task.get("page") or 0)
                    if task_page and page_number != task_page:
                        continue
                    if not task_page and not start <= page_number <= end:
                        continue
                    for source_field, default_source in (("candidates", "primary"), ("audit_candidates", "primary"), ("secondary_only_candidates", "secondary")):
                        for candidate in page_row.get(source_field, []) or []:
                            if isinstance(candidate, Mapping) and str(candidate.get("key") or "") in keys:
                                refs.append({"page": page_number, "source": str(candidate.get("source") or default_source), "block": int(candidate.get("block", -1))})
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
                audit_task["context_error"] = "No exact sidecar candidate page was found for this result-audit task; review cannot proceed until the source-to-page linkage is restored."
            elif audit_task.get("context_status") != "supplemental_candidate_admitted":
                audit_task["context_status"] = "exact_adjacent_note_pages_resolved"
            task_refs = audit_task.get("candidate_refs")
            if audit_task.get("code") == "polish_semantic_issue" and isinstance(task_refs, list):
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
            audit_task["pages"] = pages_for_task
        pages = sorted({int(page) for task in audit["findings"] for page in task.get("pages", [])})
        image_evidence = ensure_visual_review_images(output_dir, set(pages), config) if pages else {"files": {}}
        image_files = image_evidence.get("files", {}) if isinstance(image_evidence, Mapping) else {}
        manifest_path = output_dir / "ocr_review_images.json"
        manifest_hash = sha256_file(manifest_path) if manifest_path.is_file() else None
        try:
            image_manifest_data = json.loads(manifest_path.read_text(encoding="utf-8")) if manifest_path.is_file() else {}
        except (OSError, ValueError):
            image_manifest_data = {}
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
                    page_row = next((item for item in report.get("pages", []) or [] if int(item.get("page", -1)) == page_num), {})
                    for source_field, default_source in (("candidates", "primary"), ("audit_candidates", "primary"), ("secondary_only_candidates", "secondary")):
                        for candidate in page_row.get(source_field, []) or []:
                            if isinstance(candidate, Mapping) and str(candidate.get("key") or "") == str(task.get("key") or ""):
                                refs.append({"page": page_num, "source": str(candidate.get("source") or default_source), "block": int(candidate.get("block", -1))})
                task["candidate_refs"] = [ref for ref in refs if ref["block"] >= 0]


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
    # Re-run the deterministic result audit on every prepare. Existing review
    # resolutions are reusable only for the exact task and source block hash.
    try:
        records = unit_records(output_dir)
    except (OSError, ValueError):
        # Older library-only tests and narrow preparation callers may not
        # provide a refined unit map. The normal page decision workflow remains
        # available; source-wide result auditing starts once scope exists.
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
    # A failed apply may discover a target-only seam (for example body text
    # absorbed by a note). Carry that exact finding into the next prepare only
    # while its original source inventory is unchanged, so the existing visual
    # review path can resolve it instead of rediscovering forever.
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
    # Pull in direct recall candidates found in generic OCR ``Text`` blocks.
    # These are already exact sidecar-addressable blocks and are always sent
    # for visual classification, never accepted from layout/text evidence.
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
    )
    _restore_admitted_candidates(
        audit, report,
        output_dir=output_dir,
        prior_result_audit=prior_result_audit,
        exact_sidecars=exact_sidecars,
        prior_review_data=prior_review_data,
        records=records,
    )
    # Truncated source/target definitions need exact owning-page evidence and
    # the following physical page when available. Reassociate by the complete
    # source definition signature, never by a chapter-wide page range.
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
    # A body superscript's exact sidecar address identifies the marker
    # occurrence. A separate, same-key numbered-note task can identify the
    # definition it refers to; keep that linked candidate available for an
    # occurrence-level confirmed_footnote review without moving the body block.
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
        for field in ("candidates", "secondary_only_candidates"):
            for cand in page_row.get(field, []) or []:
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
