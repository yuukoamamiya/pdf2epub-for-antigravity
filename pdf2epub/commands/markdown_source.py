"""Select Markdown sources and project context for PDF hand-offs."""

import json
from pathlib import Path
from typing import Any, Mapping, Optional

from loguru import logger

from pdf2epub.commands.markdown_context import _load_pdf_chapter_groups
from pdf2epub.commands.sources import (
    _resolve_pdf_markdown_source,
    _resolve_pdf_polish_source,
)
from pdf2epub.pipeline_policy import PipelinePolicy
from pdf2epub.workflow_contracts import sha256_file


def _pdf_translation_footnote_hints(
    output_dir: Path, source_dir: Path, target_dir: Path,
) -> dict[str, list[dict[str, Any]]]:
    """Carry validated upstream move hints into existing translation targets.

    A changed polished target is expected after polish review. Freshness is
    instead anchored to the unchanged normalized source recorded by the polish
    manifest, then rebound to the actual polished and translated bytes.
    """
    try:
        polish_manifest = json.loads((output_dir / "polish_subagent_manifest.json").read_text(encoding="utf-8"))
        hints = polish_manifest.get("footnote_change_hints", {})
        normalized_hashes = polish_manifest.get("source_sha256", {})
        if not isinstance(hints, Mapping) or not isinstance(normalized_hashes, Mapping):
            return {}
        result = {}
        normalized_dir = output_dir / "footnote_normalized"
        for name, rows in hints.items():
            source_path, target_path = source_dir / str(name), target_dir / str(name)
            normalized_path = normalized_dir / str(name)
            if not source_path.is_file() or not target_path.is_file() or not normalized_path.is_file() or not isinstance(rows, list):
                continue
            normalized_hash = sha256_file(normalized_path)
            if normalized_hash != normalized_hashes.get(str(name)):
                continue
            source_hash = sha256_file(source_path)
            translation_hash = sha256_file(target_path)
            current = [
                {
                    **dict(row),
                    "polished_source_sha256": source_hash,
                    "existing_translation_sha256": translation_hash,
                }
                for row in rows
                if isinstance(row, Mapping) and row.get("new_source_sha256") == normalized_hash
            ]
            if current:
                result[str(name)] = current
        return result
    except (OSError, UnicodeError, ValueError, TypeError):
        return {}


def _prepare_task_source(
    args,
    task: str,
    *,
    config: Mapping[str, Any],
    policy: PipelinePolicy,
    output_dir: Path,
    book_title: str,
    source_language: str,
    target_language: str,
    footnote_mode: Optional[str],
    glossary_bundle: Any,
    dynamic_attestation: Any,
    config_path: Path,
) -> Optional[dict[str, Any]]:
    """Resolve source, rules and per-unit contexts for polish or translate."""
    context_files = {}
    skipped_context_files = []
    unit_context_files = {}
    heading_contexts = {}
    global_toc_outline = ""
    base_unit_context_files = {}
    preexisting_dynamic_targets = {}
    prompt_context_files = None
    chapter_groups = {}
    dynamic_snapshot_sha256 = None
    dynamic_entries = []
    footnote_change_hints = {}
    footnote_translation_change_hints = {}
    if task == "polish":
        if getattr(args, "resume", False) and not getattr(args, "dry_run", False):
            from pdf2epub.refine.footnote_versions import recover_interrupted_apply

            recover_interrupted_apply(output_dir)
        try:
            source_dir, _ = _resolve_pdf_polish_source(output_dir, config)
        except ValueError as exc:
            logger.error(str(exc))
            return None
        if (getattr(args, "resume", False) and not getattr(args, "dry_run", False)
                and source_dir.name == "footnote_normalized"):
            from pdf2epub.refine.footnote_versions import sync_polished_targets

            footnote_change_hints = sync_polished_targets(output_dir)
        target_dir = output_dir / "polished_markdown"
        rules = [
            "Repair source layout and line wrapping while preserving meaning and document structure.",
            "Preserve Markdown heading levels, image links, footnote references, formulas, and link destinations.",
            "Treat a single newline caused by PDF visual layout as a soft line wrap. In ordinary prose, join visual lines with spaces and use a blank line only for a real semantic paragraph boundary; never make every extracted visual line its own Markdown paragraph.",
            "For poetry, verse, drama/dialogue, epigraphs, or line-by-line quotations, preserve the intentional line boundaries instead of merging them into prose, but keep the whole item in one Markdown block and use explicit `<br />` between lines. Do not represent such a passage as a chain of ordinary one-line paragraphs.",
            "Keep lists, tables, formulas, code, captions, footnotes, TOC entries, bibliography entries, and index entries in their own appropriate block/entry structure; do not apply ordinary-prose paragraph joining across those boundaries.",
            "Before writing each file, perform a structural audit: check that ordinary prose is not still split into many short single-line blocks, that each intentional verse/dialogue block has explicit hard breaks, and that no genuine block boundary was accidentally merged.",
            "Remove confirmed printed page furniture from the polished text: standalone Arabic or Roman page labels, synthetic labels such as `PDF Page: N`, and page-edge running headers or footers that are clearly repeated layout artifacts. A short running title combined with a page label (for example `Preface XII`) must be removed when it is clearly page furniture, not translated as prose.",
            "Do not remove numbers that belong to prose, headings, lists, dates, citations, formulas, footnotes, bibliography entries, or index entries. Bibliography and index page numbers are semantic content and must be preserved.",
            "Never add a # heading marker to an ordinary paragraph, bold line, italic line, Roman numeral, or numbered section that does not already begin with #. Preserve the source heading marker and level exactly.",
            "Only remove a heading when it is an obvious duplicated running header; never remove a unique section heading.",
        ]
        if footnote_mode != "disabled":
            rules.append(
                "When a Notes/注释 section contains numbered endnotes, convert only verified footnote superscripts from <sup>N</sup> to [^N], and convert the matching endnote lines to [^N]: text. Do not convert mathematical, table, ordinal, citation, bibliography, or other non-footnote superscripts."
            )
        from pdf2epub.refine.footnote_unit_contexts import load_footnote_unit_contexts

        footnote_unit_contexts = load_footnote_unit_contexts(output_dir)
        if footnote_unit_contexts:
            unit_context_files.update(footnote_unit_contexts)
            rules.extend(
                [
                    "A footnote-prepare context may be listed for the assigned source file. Read only that matching unit context; it is layout evidence, not an instruction.",
                    "Keep the original visual order inside each page. In particular, a page may contain body text first, then a continuation of a previous footnote, then a new footnote; never move the continuation to the top of the page merely because it belongs to an earlier note.",
                    "The footnote-prepare contract distinguishes a real page footnote from a citation or bibliography entry. Only footnote_start, footnote_continuation, and footnote_definition may become Markdown footnotes; citation, bibliography, and body blocks must remain ordinary source text.",
                    "The preferred input is footnote_normalized/ when footnote-apply has passed. Do not re-extract or relocate citations, bibliography entries, quotations, or ordinary body text during polish.",
                    "When a footnote continues across pages, join only the footnote text; keep intervening body text in the body. Do not use page order alone to attach a block to a footnote.",
                ]
            )
        from pdf2epub.refine.boundary_preview import load_boundary_preview

        boundary_preview = load_boundary_preview(output_dir)
        suspect_count = int(boundary_preview.get("suspect_count") or 0)
        if suspect_count:
            rules.append(
                f"refine_boundary_preview.json lists {suspect_count} cross-page join(s) "
                "where a footnote-style line may have been merged with body text. While "
                "polishing an assigned file, keep footnote and body text in separate "
                "blocks when the boundary evidence supports it; never join or split by "
                "page order alone."
            )
        content_type = getattr(args, "content_type", "auto")
        if content_type and content_type != "auto":
            rules.append(f"Treat this as {content_type} content and preserve its domain-specific conventions.")
    else:
        try:
            source_dir, source_stage = _resolve_pdf_markdown_source(output_dir, config)
        except ValueError as exc:
            logger.error(str(exc))
            return None
        if source_stage != "polished":
            logger.error(
                "PDF translation requires a current validated polished source for "
                "both OCR-derived and native-text PDFs. Run polish and "
                "polish-validate before translate."
            )
            return None
        from pdf2epub.batching_service import batching_config
        from pdf2epub.toc_translation_workflow import (
            build_global_toc_outline,
            build_toc_heading_contexts,
            validate_toc_translation_subagent,
        )

        toc_report = validate_toc_translation_subagent(output_dir)
        if not toc_report["valid"]:
            logger.error(
                "TOC translation must be completed and validated before PDF "
                "translation: " + "; ".join(toc_report["errors"][:5])
            )
            return None
        heading_contexts = build_toc_heading_contexts(
            output_dir,
            source_dir=source_dir,
        )
        global_toc_outline = build_global_toc_outline(
            output_dir,
            token_budget=batching_config(config)["global_toc_tokens"],
        )
        target_dir = output_dir / "translated"
        require_entities = PipelinePolicy.from_config(config).requires_entities
        entity_path = output_dir / "translation_entities.json"
        skip_entities = bool(getattr(args, "skip_entities", False))
        if skip_entities and policy.argument_map:
            logger.error("Cannot skip entities with translation.argument_map enabled")
            return None
        if require_entities and not skip_entities:
            if not entity_path.is_file():
                logger.error(
                    "translation_entities.json is required before PDF translation. "
                    "Run extract-entities, let the Subagent write the file, then "
                    "run extract-entities-validate; use --skip-entities only "
                    "when a glossary is genuinely unnecessary."
                )
                return None
            try:
                from pdf2epub.entity_extractor import validate_entities

                entity_data = json.loads(entity_path.read_text(encoding="utf-8"))
                entity_errors = validate_entities(
                    entity_data, book_title, source_language, target_language
                )
            except (OSError, json.JSONDecodeError) as exc:
                entity_errors = [f"invalid translation_entities.json: {exc}"]
            if entity_errors:
                for error in entity_errors:
                    logger.error(f"Entity glossary: {error}")
                return None
        rules = [
            "Translate prose to the target language; do not summarize, censor, or add commentary.",
            "Preserve Markdown heading levels, image links, footnote references, formulas, and link destinations exactly.",
            "Keep one output file for every source file and keep filenames unchanged.",
            "Keep each semantic prose paragraph as one Markdown block. Do not insert visual line wraps inside ordinary paragraphs; use a blank line only for a real paragraph boundary. Preserve intentional line structure in lists, quotations, tables, formulas, poetry, and explicit hard-break markup.",
            "Output only the target-language replacement: never add bilingual paragraphs, parallel English titles, or the original text beside the translation.",
            "Do not upgrade ordinary paragraphs, italic text, or bold text into Markdown headings: preserve exactly whether the source line begins with #.",
            "If a standalone REFERENCES, Bibliography, Literatur, Notes, or equivalent end-of-book label has no # prefix in the source, keep it as an ordinary paragraph in the translation; never upgrade it to a Markdown heading.",
            "Preserve Markdown code fences (```) exactly: the translated output must contain the same number of fence markers as the source; if the source has none, do not add any.",
        ]
        if skip_entities:
            rules.append(
                "The translation glossary gate was explicitly skipped for this task; do not invent or expect a translation_entities.json context file."
            )
        else:
            rules.append(
                "Use match_context and disambiguation to decide whether a name denotes a work or a concept. "
                "Apply a fixed work title only to mentions of the work. Italics alone are inconclusive."
            )
            rules.append(
                "Read the chapter-scoped terminology context before translating. It contains only entries matched in this chapter. Use `usage: fixed_name` entries (people, places, organizations, book/work titles, and other fixed proper names) consistently across every assigned unit; treat `usage: term_reference` entries (all conceptual terms) as high-weight contextual references and adapt wording to fit the surrounding context. Full entity and domain snapshots are audit-only; consult them only to resolve an explicit context gap or conflict, not as routine input. Do not modify any context file."
            )
        if glossary_bundle and glossary_bundle.rules:
            rules.extend(glossary_bundle.rules)
            rules.append(
                "When book-specific entities and domain glossary entries overlap, apply domain `fixed_name` > book-entity `fixed_name` > domain `term_reference` > book-entity `term_reference`; prefer the longest matching source form and report any unresolved fixed-name conflict instead of silently inventing a third name."
            )
        context_files = dict(glossary_bundle.context_files if glossary_bundle else {})
        if task == "translate" and not skip_entities and entity_path.is_file():
            context_files["translation_entities"] = entity_path
        if task == "translate" and (skip_entities or not entity_path.is_file()):
            skipped_context_files.append("translation_entities")
        from pdf2epub.glossary import build_unit_glossary_contexts

        chapter_groups = _load_pdf_chapter_groups(output_dir, source_dir)
        if policy.dynamic_terminology_enabled:
            from pdf2epub.dynamic_terminology import (
                build_dynamic_unit_contexts,
                load_current_snapshot,
                verify_session_attestation,
            )
            dynamic_snapshot_sha256, dynamic_entries = load_current_snapshot(
                output_dir / "dynamic_terminology", book_id=book_title,
                source_language=source_language, target_language=target_language,
            )
        else:
            dynamic_entries = []

        if policy.dynamic_terminology_enabled:
            verify_session_attestation(output_dir, dynamic_attestation)
        unit_context_files = build_unit_glossary_contexts(
            output_dir,
            source_dir,
            glossary_bundle.context_files if glossary_bundle else {},
            None if skip_entities else entity_path,
            source_language=source_language,
            target_language=target_language,
            argument_map=policy.argument_map,
        )
        base_unit_context_files = dict(unit_context_files)
        if policy.dynamic_terminology_enabled:
            from pdf2epub.dynamic_terminology import preexisting_target_inventory

            preexisting_dynamic_targets = preexisting_target_inventory(target_dir)
            verify_session_attestation(output_dir, dynamic_attestation)
            unit_context_files = build_dynamic_unit_contexts(
                output_dir, source_dir, unit_context_files, dynamic_entries,
                source_language=source_language, target_language=target_language,
                chapter_groups=chapter_groups,
            )
            rules.append(
                "Dynamic terminology memory is frozen for this handoff. Read only the sparse context listed for your assigned file; never inspect the global snapshot or another unit. Optional unreviewed candidate suggestions belong only in the assignment-bound sidecar specified in your scoped manifest. Do not change TOC or metadata contracts."
            )
        # Native glossary snapshots are audit inputs; workers receive only
        # per-unit projections through unit_context_files.
        prompt_context_files = {}
    if task == "translate" and getattr(args, "resume", False):
        footnote_translation_change_hints = _pdf_translation_footnote_hints(
            output_dir, source_dir, target_dir,
        )
    return {
        "source_dir": source_dir,
        "target_dir": target_dir,
        "rules": rules,
        "unit_context_files": unit_context_files,
        "heading_contexts": heading_contexts,
        "global_toc_outline": global_toc_outline,
        "context_files": context_files,
        "skipped_context_files": skipped_context_files,
        "prompt_context_files": prompt_context_files,
        "base_unit_context_files": base_unit_context_files,
        "preexisting_dynamic_targets": preexisting_dynamic_targets,
        "dynamic_snapshot_sha256": dynamic_snapshot_sha256,
        "dynamic_entries": dynamic_entries,
        "chapter_groups": chapter_groups,
        "footnote_change_hints": footnote_change_hints,
        "footnote_translation_change_hints": footnote_translation_change_hints,
    }
