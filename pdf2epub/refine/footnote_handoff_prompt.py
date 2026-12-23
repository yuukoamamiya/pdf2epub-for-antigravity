"""Prompt rendering helpers for footnote Subagent hand-offs."""

from __future__ import annotations

from typing import Any, Mapping

from .endnote_review import AMBIGUITIES_FILENAME, DECISIONS_FILENAME
from .footnote_contracts import FOOTNOTE_PREPARE_SCHEMA_VERSION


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
    scoped_worker: Mapping[str, Any] | None = None,
) -> str:
    """Render the base footnote review prompt and marker contracts."""
    if scoped_worker:
        instructions = (
            f"Read only {scoped_worker['manifest']} and the visual evidence and sidecars it names. "
            "Write one decision per assigned_candidates address. optional_candidates may only support "
            "assigned audit tasks. All other candidates and adjacent pages are read-only context. "
            "Copy assignment_sha256 from this manifest into your response."
        )
    else:
        instructions = """Read `footnote_subagent_manifest.json`, `footnote_review_packet.json`, and `footnote_visual_audit_manifest.json`. The compact packet is hash-bound by the manifest. `footnote_candidates.json` remains the audit and recovery source; do not load it for routine review."""
    prompt = f"""# Footnote review

Book: {book_title}

{instructions} Review exact page/source/block references and region IDs in the packet. Retain and inspect every listed adjacent-page window, primary/secondary sidecar, full-page image, and gap-review image even when no continuation candidate was emitted. Do not reread or rewrite the whole book. {source_guidance}

Candidate page sidecars and visual evidence:
{page_text}

For every listed review page, open the full-page `visual` PNG first. It is authoritative for the overall body/footnote boundary, page furniture, reading order, and cross-page context. When a `crop` PNG is present, open it as a zoomed supplement for small text and block-level details; never use the crop alone to decide whether a region belongs to the page footer or body. If the full-page image is unavailable, use the crop and sidecar coordinates.

A region audit is one visual decision for the area, but the output must still contain one block decision for every listed review/audit block so the deterministic apply stage can address exact sidecar coordinates. Treat the page image as authoritative for region boundaries, continuations, headers, footers, and OCR omissions.

Use these meanings strictly:
- `footnote_start`: the beginning of a real page footnote; it will be moved to the end of its logical chapter.
- `footnote_continuation`: text continuing a real footnote from an earlier page; it will be joined to that footnote.
- `footnote_definition`: a complete footnote definition already presented as a note block.
- `citation`: an in-text citation, quoted source, parenthetical/numeric reference, or other scholarly reference; it must stay in the body and must never be moved.
- `bibliography`: a reference-list/bibliography entry; it must stay in place and must never be moved.
- `body`: ordinary prose or an uncertain block that is not a footnote.

Write one `region_audits` entry for every audit region, with its exact `region_id`, a `disposition` of `footnote_region`, `body_region`, or `review_required`, and nested block decisions. A `review_required` region or block is unresolved and will block the workflow. Also keep a flat `decisions` array for compatibility; do not repeat nested decisions. For each review/audit block assign exactly one role and keep its page, source, and block number. `source` defaults to `primary`; use `source: "secondary"` only for a candidate listed under `secondary_only_candidates`. For `footnote_start` and `footnote_definition`, copy the visible numeric key when present. For `footnote_continuation`, provide the key of the footnote it continues. A numeric marker alone is not enough to call something a footnote: if it is a citation or reference, use `citation` or `bibliography`.

Write only valid JSON to `footnote_decisions.json` with this shape:

```json
{{
  "schema_version": {FOOTNOTE_PREPARE_SCHEMA_VERSION},
  "region_audits": [
    {{
      "region_id": "page-125-region-01",
      "disposition": "footnote_region",
      "decisions": [
        {{
          "page": 125,
          "source": "primary",
          "block": 8,
          "role": "footnote_continuation",
          "key": "36",
          "confidence": "high"
        }}
      ]
    }}
  ],
  "decisions": []
}}
```

If a block or region is genuinely ambiguous, use `role` or `disposition: "review_required"` and explain it in `reason`; do not guess.
"""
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


def render_review_prompt(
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
    scoped_worker: Mapping[str, Any] | None = None,
) -> str:
    """Render the footnote review prompt for the current prepared state."""
    page_text, source_guidance = _review_prompt_page_context(report, ambiguity_count)
    # Continuation text is appended after the base contract, matching the
    # historical ordering.
    prompt = (
        _review_prompt_base(book_title, source_guidance, page_text, scoped_worker)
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
    if scoped_worker:
        prompt = prompt.replace("footnote_decisions.json", scoped_worker["decision_file"]).replace(
            '"region_audits": [', f'"assignment_sha256": "{scoped_worker["assignment_sha256"]}",\n  "region_audits": [', 1,
        )
    return prompt
