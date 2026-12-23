"""Page-level OCR command handler.

OCR is the only workflow stage allowed to call the configured OCR service.
"""

import json
import shutil
from pathlib import Path

from loguru import logger

from pdf2epub.commands.runtime import load_book_context
from pdf2epub.ocr_consensus import (
    auto_accepted_files,
    consensus_is_current,
    rebuild_ocr_consensus,
    review_required_files,
    secondary_backend_name,
)
from pdf2epub.ocr_progress import assess_progress
from pdf2epub.utils.input_paths import resolve_book_input_path
from pdf2epub.workflow_contracts import (
    LEGACY_MARKDOWN_VALIDATION_SCHEMA_VERSION,
    atomic_write_json,
    sha256_file,
)


def _load_probe(output_dir: Path) -> dict:
    try:
        value = json.loads(
            (Path(output_dir) / "pdf_text_probe.json").read_text(encoding="utf-8")
        )
    except (OSError, UnicodeError, json.JSONDecodeError):
        return {}
    return value if isinstance(value, dict) else {}


def _load_current_probe(
    output_dir: Path,
    pdf_path: Path,
) -> dict:
    """Reuse a probe only when it attests to the exact current PDF."""
    probe_path = Path(output_dir) / "pdf_text_probe.json"
    if not probe_path.is_file():
        return {}
    probe = _load_probe(output_dir)
    from pdf2epub.pdf_text_probe import PDF_TEXT_PROBE_SCHEMA_VERSION

    if probe.get("schema_version") != PDF_TEXT_PROBE_SCHEMA_VERSION:
        return {}
    if not isinstance(probe.get("source_sha256"), str):
        return {}
    try:
        if sha256_file(Path(pdf_path)) != probe["source_sha256"]:
            return {}
    except OSError:
        return {}
    if not isinstance(probe.get("page_count"), int) or probe["page_count"] <= 0:
        return {}
    if not probe.get("classification") or not probe.get("recommendation"):
        return {}
    return probe


def _require_complete_ocr_pages(
    output_dir: Path, *, expected_source_sha256: str | None = None
) -> bool:
    """Stop correction until the raw page-level OCR checkpoint is complete."""
    probe = _load_probe(output_dir)
    expected_hash = expected_source_sha256 or probe.get("source_sha256")
    if expected_source_sha256 and probe.get("source_sha256") != expected_source_sha256:
        logger.error(
            "OCR page probe does not match the current source PDF; rerun ocr-pages --resume"
        )
        return False
    report = assess_progress(
        Path(output_dir) / "pages",
        expected_total_pages=probe.get("page_count"),
        expected_source_sha256=expected_hash,
        require_sidecars=True,
    )
    if report["ready"]:
        return True
    logger.error("OCR correction is blocked because raw OCR is incomplete")
    for error in report["errors"][:10]:
        logger.error(f"OCR readiness: {error}")
    return False


def _current_source_pdf_for_context(context, args) -> Path:
    """Resolve the configured PDF and reject a workspace bound to another source."""
    output_dir = Path(context.output_dir)
    pdf_path = resolve_book_input_path(
        getattr(args, "input", None),
        config_value=context.config.get("input_pdf") or context.config.get("input"),
        config_path=context.config_path,
        output_dir=output_dir,
        extensions=(".pdf",),
        output_names=("input_original.pdf", "input.pdf"),
    )
    if not pdf_path.is_file():
        raise ValueError(f"Source PDF not found: {pdf_path}")
    original = output_dir / "input_original.pdf"
    if original.is_file() and sha256_file(original) != sha256_file(pdf_path):
        raise ValueError(
            "The configured input PDF differs from output/input_original.pdf; "
            "run ocr-pages with the current source before visual correction"
        )
    return pdf_path


def _primary_backend(output_dir: Path) -> str:
    try:
        progress = json.loads(
            (Path(output_dir) / "pages" / "ocr_progress.json").read_text(
                encoding="utf-8"
            )
        )
    except (OSError, UnicodeError, json.JSONDecodeError):
        return ""
    return str(progress.get("backend") or "").strip().lower()


def _consensus_is_current_for_context(output_dir: Path, config: dict) -> bool:
    secondary = secondary_backend_name(config)
    if not secondary:
        return True
    return consensus_is_current(
        output_dir,
        config,
        primary_backend=_primary_backend(output_dir),
    )


def _write_auto_accepted_validation(output_dir: Path, files: list[str]) -> None:
    """Complete the correction checkpoint without a redundant Subagent pass."""
    source_dir = Path(output_dir) / "pages"
    target_dir = Path(output_dir) / "ocr_corrected_pages" / "validated"
    target_dir.mkdir(parents=True, exist_ok=True)
    source_hashes = {}
    target_hashes = {}
    for name in sorted(files):
        source = source_dir / name
        target = target_dir / name
        shutil.copy2(source, target)
        source_hashes[name] = sha256_file(source)
        target_hashes[name] = sha256_file(target)
    report = {
        "schema_version": LEGACY_MARKDOWN_VALIDATION_SCHEMA_VERSION,
        "task": "ocr-correct",
        "scope": "full",
        "total": len(files),
        "completed": len(files),
        "missing": [],
        "invalid": [],
        "review_required": [],
        "review_required_files": [],
        "retry_required": [],
        "retry_required_files": [],
        "human_review_required": [],
        "human_review_required_files": [],
        "valid_files": sorted(files),
        "source_sha256": source_hashes,
        "target_sha256": target_hashes,
        "auto_accepted_files": sorted(files),
        "all_passed": True,
        "files_checked": sorted(files),
    }
    atomic_write_json(Path(output_dir) / "ocr-correct_validation.json", report)


def ocr_pages_command(args):
    """Handle the ocr-pages subcommand (page-level OCR)."""
    from pdf2epub.ocr_pages import OCRBookRunOptions, ocr_full_book_pagewise

    context = load_book_context(args, "ocr-pages")
    if context is None:
        return 1
    config = context.config
    book_title = context.book_title
    output_dir = context.output_dir

    # Find PDF
    pdf_path = resolve_book_input_path(
        args.input,
        config_value=config.get("input_pdf") or config.get("input"),
        config_path=context.config_path,
        output_dir=output_dir,
        extensions=(".pdf",),
        output_names=("input_original.pdf", "input.pdf"),
    )

    if not pdf_path.exists():
        logger.error(f"PDF not found: {pdf_path}")
        logger.info("Specify --input with the path to your PDF file")
        return 1

    # A wrong --input would otherwise write a probe and a preprocessed copy
    # into this book's output directory while its checkpoints still attest to
    # a different source. Validate type and identity before any write.
    from pdf2epub.commands.sources import validate_pdf_source

    try:
        validate_pdf_source(
            pdf_path,
            output_dir=output_dir,
            allow_source_change=bool(getattr(args, "allow_source_change", False)),
        )
    except ValueError as exc:
        logger.error(str(exc))
        return 1

    # A searchable PDF is not automatically trustworthy: scanned books often
    # carry a hidden OCR text layer.  The probe is audit-only; every new run
    # uses visual OCR.
    from pdf2epub.pdf_text_probe import probe_pdf_text_layer

    probe = _load_current_probe(output_dir, pdf_path)
    if probe:
        logger.info("Reusing current PDF text probe; source PDF hash is unchanged")
    else:
        try:
            probe = probe_pdf_text_layer(
                pdf_path,
                progress_callback=lambda current, total: logger.info(
                    f"PDF text probe: page {current}/{total}"
                ),
            )
            atomic_write_json(output_dir / "pdf_text_probe.json", probe)
        except Exception as exc:
            logger.warning(f"PDF text probe failed; continuing with visual OCR: {exc}")
            probe = {"recommendation": "ocr_required", "classification": "probe_failed"}

    if probe.get("classification") == "native_text":
        logger.info(
            "The PDF has a high-confidence text layer, but visual OCR is still used for every new run."
        )

    # Preprocess PDF: copy to output dir + add page stamps + compress
    from pdf2epub.utils.pdf_utils import preprocess_pdf
    pdf_path = preprocess_pdf(pdf_path, output_dir)

    logger.info(f"Starting page-level OCR for: {book_title}")

    # Get OCR settings from config
    ocr_config = config.get('ocr', {})
    # Chandra is the documented primary OCR and the pagewise API default.
    backend = str(ocr_config.get('backend') or 'chandra').strip().lower()
    backend_config = ocr_config.get('backends', {}).get(backend, {})
    max_workers = args.max_workers or backend_config.get(
        'max_workers',
        ocr_config.get('max_workers', 1 if backend == 'deepseek' else 5),
    )

    # Legacy chunk callers may still pass credentials explicitly.
    api_key = None
    base_url = None

    try:
        retry_pages = []
        raw_retry_pages = str(getattr(args, "retry_pages", "") or "").strip()
        if raw_retry_pages:
            retry_pages = sorted(
                {
                    int(value.strip())
                    for value in raw_retry_pages.split(",")
                    if value.strip()
                }
            )
        summary = ocr_full_book_pagewise(
            pdf_path=pdf_path,
            output_dir=output_dir,
            options=OCRBookRunOptions(
                start_page=args.start_page or 1,
                end_page=args.end_page,
                backend=backend,
                api_key=api_key,
                base_url=base_url,
                resume=args.resume,
                config=config,
                max_workers=max_workers,
                allow_empty_pages=bool(getattr(args, "allow_empty_pages", False)),
                retry_pages=retry_pages,
                allow_slow_secondary=bool(
                    getattr(args, "allow_slow_secondary", False)
                ),
            ),
        )

        if (
            summary.get("failed_pages")
            or summary.get("missing_pages")
            or summary.get("empty_pages")
            or summary.get("secondary_failed_pages")
        ):
            logger.error(
                "Page-level OCR is incomplete; fix the listed pages and rerun with --resume"
            )
            return 1

        logger.info(f"Output: {output_dir / 'pages'}")
        if summary.get("secondary_ocr_enabled"):
            logger.success("Page-level OCR extraction complete")
            logger.info(
                "Secondary OCR consensus complete; only pages listed in "
                "ocr_consensus.json need visual review."
            )
            logger.info("Next step: pdf2epub ocr-correct")
        else:
            from pdf2epub.ocr_anomalies import scan_ocr_pages

            anomaly_report = scan_ocr_pages(output_dir)
            if anomaly_report.get("scan_errors"):
                logger.error("OCR anomaly scan could not read every page; downstream processing is blocked")
                return 1
            if anomaly_report["review_required_files"]:
                from pdf2epub.ocr_correction import ocr_correction_is_current

                if not ocr_correction_is_current(output_dir, config):
                    logger.warning("OCR completed with pages requiring targeted visual review: " + ", ".join(anomaly_report["review_required_files"]))
                    logger.info("Next step: pdf2epub ocr-correct")
                    return 1
                logger.info("OCR anomalies already have current visual correction; proceed to refine-prepare")
            else:
                logger.success("Page-level OCR extraction complete; no OCR anomalies detected")
                logger.info("No OCR anomalies detected. Next step: pdf2epub refine-prepare")
        return 0

    except Exception as e:
        logger.error(f"OCR failed: {e}")
        import traceback
        traceback.print_exc()
        return 1


def ocr_consensus_rebuild_command(args):
    """Recompute OCR consensus from an existing secondary OCR batch."""
    context = load_book_context(args, "ocr-consensus-rebuild")
    if context is None:
        return 1
    try:
        summary = rebuild_ocr_consensus(context.output_dir, context.config)
    except Exception as exc:
        logger.error(f"Could not rebuild OCR consensus: {exc}")
        return 1
    if summary.get("failed_pages"):
        logger.error(
            "OCR consensus rebuild failed for page(s): "
            f"{summary.get('failed_pages')}"
        )
        return 1
    logger.success(
        "OCR consensus rebuilt from existing artifacts; "
        f"{len(summary.get('review_pages', []))} page(s) need text review"
    )
    logger.info(
        "Secondary OCR Markdown and layout sidecars were reused; no OCR backend was called."
    )
    return 0


def ocr_correct_command(args):
    """Prepare visual OCR correction for a workspace Subagent."""
    from pdf2epub.markdown_handoff import prepare_markdown_subagent
    from pdf2epub.markdown_handoff_context import MarkdownHandoffRequest
    from pdf2epub.ocr_correction import (
        DEFAULT_REVIEW_IMAGE_DPI,
        render_review_images,
        review_image_dir,
        review_record_dir,
    )
    from pdf2epub.subagent_runtime import resolve_subagent_model, write_worker_handoffs

    context = load_book_context(args, "ocr-correct")
    if context is None:
        return 1
    output_dir = context.output_dir
    from pdf2epub.ocr_review_selection import (
        manual_review_selection_state,
        update_manual_review_selection,
    )
    supplied_files = list(getattr(args, "file", None) or [])
    selection_state = manual_review_selection_state(output_dir)
    had_manual_selection = selection_state["present"]
    from pdf2epub.refine.pdf_evidence import is_native_text_source
    try:
        legacy_native = is_native_text_source(output_dir)
    except ValueError as exc:
        logger.error(str(exc))
        return 1
    if legacy_native:
        if supplied_files or selection_state["present"]:
            logger.error("Explicit visual OCR correction cannot be used with legacy native-text pages")
            return 1
        logger.info(
            "This PDF uses a high-confidence native text layer; visual OCR correction is not applicable."
        )
        return 0
    manual_files: list[str] = []
    current_pdf_path = None
    if supplied_files or selection_state["present"]:
        try:
            current_pdf_path = _current_source_pdf_for_context(context, args)
            expected_pdf_sha256 = sha256_file(current_pdf_path)
        except (OSError, ValueError) as exc:
            logger.error(str(exc))
            return 1
        if not _require_complete_ocr_pages(
            output_dir, expected_source_sha256=expected_pdf_sha256
        ):
            return 1
        try:
            if supplied_files:
                manual_contract = update_manual_review_selection(
                    output_dir, supplied_files
                )
                selection_state = {
                    "present": True,
                    "current": True,
                    "files": manual_contract["requested_files"],
                    "selection_sha256": manual_contract["selection_sha256"],
                    "detail": "",
                }
            elif not selection_state["current"]:
                raise ValueError(selection_state["detail"])
            manual_files = list(selection_state["files"])
        except ValueError as exc:
            logger.error(str(exc))
            return 1
    elif not _require_complete_ocr_pages(output_dir):
        return 1

    consensus_enabled = bool(secondary_backend_name(context.config))
    anomaly_files = None
    if not consensus_enabled:
        from pdf2epub.ocr_anomalies import scan_ocr_pages

        anomaly_scan = scan_ocr_pages(output_dir)
        if anomaly_scan.get("scan_errors"):
            logger.error("OCR anomaly scan could not read every raw page; correction preparation is blocked")
            return 1
        anomaly_files = anomaly_scan["review_required_files"]
        if not anomaly_files and not manual_files:
            logger.info("No OCR anomalies found; visual correction is not needed.")
            return 0
        if anomaly_files:
            logger.warning(f"Visual review is required for OCR anomaly page(s): {', '.join(anomaly_files)}")
    consensus_review_files = anomaly_files if not consensus_enabled else None
    if consensus_enabled:
        if not _consensus_is_current_for_context(output_dir, context.config):
            logger.error(
                "OCR consensus is missing or stale; rerun ocr-pages --resume before ocr-correct"
            )
            return 1
        consensus_review_files = review_required_files(output_dir)
        auto_files = sorted(set(auto_accepted_files(output_dir)) - set(manual_files))
        from pdf2epub.ocr_correction import materialize_auto_accepted_pages

        materialize_auto_accepted_pages(output_dir, auto_files)
        if not consensus_review_files and not manual_files:
            _write_auto_accepted_validation(output_dir, auto_files)
            logger.success(
                "All pages agreed between primary and secondary OCR; visual Subagent review was skipped."
            )
            return 0
    else:
        consensus_review_files = anomaly_files or []
        from pdf2epub.ocr_correction import materialize_auto_accepted_pages

        all_pages = sorted(p.name for p in (output_dir / "pages").glob("page_*.md"))
        unaffected = sorted(set(all_pages) - set(consensus_review_files) - set(manual_files))
        materialize_auto_accepted_pages(output_dir, unaffected)

    review_files = sorted(set(consensus_review_files or []) | set(manual_files))

    correction_config = context.config.get("ocr_correction", {})
    if not isinstance(correction_config, dict):
        correction_config = {}
    dpi = getattr(args, "dpi", None) or correction_config.get(
        "review_dpi", DEFAULT_REVIEW_IMAGE_DPI
    )
    try:
        render_review_images(
            output_dir,
            dpi=dpi,
            resume=bool(getattr(args, "resume", False)),
            page_names=review_files,
        )
        rules = [
            "This is a visual OCR-correction task, not a translation or a prose-polishing task.",
            "For every assigned page_NNN.md, compare the OCR text with the matching page_NNN.png in the visual review directory.",
            "Correct only errors directly supported by the page image: confusable glyphs, dropped or duplicated characters, broken words, and clearly misrecognized punctuation or symbols.",
            "When the image is unclear or the correction is not certain, keep the OCR text unchanged. Do not infer wording from domain knowledge or neighboring pages.",
            "For pages listed as OCR commentary anomalies, the raw OCR may be an explanation generated by the OCR model rather than transcription. Read the page image as authoritative and transcribe visible source content; do not preserve the explanation or hallucinated headings. If the image does not support a confident transcription, mark the review uncertain so validation blocks the page.",
            "Inspect apparent baseless mathematical superscripts and detached numbers against the image and same-page footnotes. Preserve genuine exponents, quantities and page numbers. Never invent a missing reference from numbering alone.",
            "For each anomaly page, add anomaly_decision='transcribed' when making an image-supported correction, or anomaly_decision='confirmed_source' only when the image confirms the original transcription. Include source_sha256, target_sha256, and image_sha256 matching the current files. Preserve and transcribe all visible real text on mixed pages; do not use the anomaly flag as permission to omit page content.",
            "Keep the physical page boundary, filename, reading order, line order, and Markdown block structure. Do not merge pages, split pages, summarize, or add prose.",
            "For every assigned page, bind the visual review record to the exact source, target, and image by recording source_sha256, target_sha256, and image_sha256 from the current files.",
            "Preserve Markdown heading markers and levels, image links and destinations, tables, formulas, footnote markers, list markers, citations, and page furniture exactly unless the page image proves that an OCR character in them is wrong.",
            "Do not remove headers, footers, printed page numbers, or repeated running titles; the later polish stage handles confirmed page furniture.",
            "Never translate, rewrite for style, normalize spelling, expand abbreviations, or silently repair content that is not visible on the page.",
        ]
        if consensus_enabled:
            rules.extend(
                [
                    "A local secondary OCR candidate is available for each assigned page. Use it only as comparison evidence; the page image is authoritative.",
                    (
                        "This hand-off contains pages flagged by OCR consensus or footnote-marker checks, plus any explicitly selected pages identified below. Do not process or create review records for pages outside the hand-off."
                        if manual_files
                        else "This hand-off contains only pages flagged by OCR consensus or footnote-marker checks. Do not process or create review records for any other page."
                    ),
                ]
            )
        else:
            rules.append("Only pages assigned in this hand-off require visual review. Other pages are pass-through copies and are not claimed to have been visually reviewed.")
        if manual_files:
            rules.append(
                "The following pages were explicitly selected for a character-level visual audit: "
                + ", ".join(manual_files)
                + ". Review them even when they are not listed as OCR commentary anomalies."
            )
        source_language = (
            (context.config.get("translation", {}) or {}).get(
                "source_language", "Original"
            )
            or "Original"
        )
        paths = prepare_markdown_subagent(
            MarkdownHandoffRequest(
                output_dir=output_dir,
                task="ocr-correct",
                source_dir=output_dir / "pages",
                target_dir=output_dir / "ocr_corrected_pages",
                source_language=str(source_language),
                target_language="Original",
                extra_rules=rules,
                config=context.config,
                resume=bool(getattr(args, "resume", False) or had_manual_selection),
                declared_files=review_files,
                secondary_source_dir=output_dir / "ocr_secondary" if consensus_enabled else None,
                visual_review_dir=review_image_dir(output_dir),
                review_output_dir=review_record_dir(output_dir),
            )
        )
        manifest = json.loads(paths["manifest"].read_text(encoding="utf-8"))
        manifest["manual_review_files"] = manual_files
        manifest["manual_review_selection_sha256"] = (
            selection_state["selection_sha256"] if manual_files else None
        )
        atomic_write_json(paths["manifest"], manifest)
        handoffs = write_worker_handoffs(
            output_dir,
            paths["manifest"],
            paths["prompt"],
            handoff_dir_name="ocr-correct_worker_handoffs",
        )
    except Exception as exc:
        logger.error(f"Could not prepare OCR correction task: {exc}")
        return 1
    logger.success(f"Wrote Subagent prompt: {paths['prompt']}")
    logger.info(
        f"Recommended Antigravity model: {resolve_subagent_model(context.config, 'ocr-correct')}"
    )
    logger.warning(
        "请在 Antigravity 工作区打开 Subagent，按 ocr-correct_worker_handoffs/ 中各 manifest 的 assigned_files，"
        "对照对应页图写入 ocr_corrected_pages/*.md。完成后运行 ocr-correct-validate。"
    )
    if not handoffs:
        logger.warning(
            "No pending OCR-correction files were found; run validation to confirm the checkpoint."
        )
    return 0


def ocr_correct_validate_command(args):
    """Validate and stage the OCR-correction Subagent output."""
    from pdf2epub.markdown_subagent_validation import (
        MarkdownValidationRequest,
        validate_markdown_subagent,
    )
    from pdf2epub.ocr_correction import (
        review_images_are_current,
        validate_ocr_correction_reviews,
    )
    context = load_book_context(args, "ocr-correct-validate")
    if context is None:
        return 1
    output_dir = context.output_dir
    from pdf2epub.ocr_review_selection import manual_review_selection_state
    selection_state = manual_review_selection_state(output_dir)
    manual_files = list(selection_state["files"])
    if selection_state["present"]:
        if not selection_state["current"]:
            logger.error(selection_state["detail"])
            return 1
        try:
            current_pdf = _current_source_pdf_for_context(context, args)
        except (OSError, ValueError) as exc:
            logger.error(str(exc))
            return 1
        if not _require_complete_ocr_pages(
            output_dir, expected_source_sha256=sha256_file(current_pdf)
        ):
            return 1
        try:
            manifest = json.loads(
                (output_dir / "ocr-correct_subagent_manifest.json").read_text(
                    encoding="utf-8"
                )
            )
        except (OSError, UnicodeError, json.JSONDecodeError):
            manifest = {}
        if (
            manifest.get("manual_review_files") != manual_files
            or manifest.get("manual_review_selection_sha256")
            != selection_state["selection_sha256"]
        ):
            logger.error(
                "Manual OCR selection has no matching current hand-off; rerun ocr-correct --resume"
            )
            return 1
    from pdf2epub.refine.pdf_evidence import is_native_text_source
    try:
        legacy_native = is_native_text_source(output_dir)
    except ValueError as exc:
        logger.error(str(exc))
        return 1
    if legacy_native:
        logger.info("Native text PDF: OCR correction validation is not applicable.")
        return 0
    if not _require_complete_ocr_pages(output_dir):
        return 1
    consensus_enabled = bool(secondary_backend_name(context.config))
    if not consensus_enabled:
        from pdf2epub.ocr_anomalies import scan_ocr_pages

        anomaly_scan = scan_ocr_pages(output_dir)
        if anomaly_scan.get("scan_errors"):
            logger.error("OCR anomaly scan could not read every raw page; validation is blocked")
            return 1
        consensus_review_files = anomaly_scan["review_required_files"]
        if not consensus_review_files and not manual_files:
            logger.info("No OCR anomalies remain; correction validation is not needed.")
            return 0
    if consensus_enabled:
        if not _consensus_is_current_for_context(output_dir, context.config):
            logger.error(
                "OCR consensus is missing or stale; rerun ocr-pages --resume before validation"
            )
            return 1
        consensus_review_files = review_required_files(output_dir)
        from pdf2epub.ocr_correction import materialize_auto_accepted_pages

        materialize_auto_accepted_pages(
            output_dir,
            sorted(set(auto_accepted_files(output_dir)) - set(manual_files)),
        )
    else:
        from pdf2epub.ocr_correction import materialize_auto_accepted_pages

        all_pages = sorted(p.name for p in (output_dir / "pages").glob("page_*.md"))
        materialize_auto_accepted_pages(
            output_dir,
            sorted(set(all_pages) - set(consensus_review_files) - set(manual_files)),
        )
    review_files = sorted(set(consensus_review_files or []) | set(manual_files))
    if review_files and not review_images_are_current(output_dir, review_files):
        logger.error(
            "OCR review images are missing or stale; rerun ocr-correct before validation"
        )
        return 1

    source_dir = output_dir / "pages"
    target_dir = output_dir / "ocr_corrected_pages"
    selected_file = getattr(args, "file", None)
    if selected_file:
        selected = Path(str(selected_file))
        if (
            selected.name != str(selected_file)
            or selected.suffix.lower() != ".md"
            or not (source_dir / selected.name).is_file()
        ):
            logger.error(f"Unknown OCR page file: {selected_file}")
            return 1
    report = validate_markdown_subagent(
        MarkdownValidationRequest(
            output_dir=output_dir,
            task="ocr-correct",
            source_dir=source_dir,
            target_dir=target_dir,
            # OCR correction may recover a heading/image/footnote line that the
            # raw OCR omitted.  The specialized review validator below enforces
            # structural non-loss while allowing such evidence-based additions.
            structural_patterns=(),
            selected_files=[selected_file] if selected_file else None,
            target_language=None,
        )
    )
    review_selection = (
        [selected_file]
        if selected_file and selected_file in set(review_files)
        else []
        if selected_file
        else review_files
    )
    review_report = (
        validate_ocr_correction_reviews(
            output_dir,
            source_dir,
            target_dir,
            selected_files=review_selection,
        )
        if review_selection
        else {"valid": True, "files_checked": [], "errors": []}
    )
    report["ocr_correction_review"] = review_report
    report["manual_review_files"] = manual_files
    report["manual_review_selection_sha256"] = (
        selection_state["selection_sha256"] if manual_files else None
    )
    if consensus_enabled:
        report["auto_accepted_files"] = sorted(
            set(auto_accepted_files(output_dir)) - set(review_files)
        )
        report["visual_review_files"] = review_files
    else:
        report["pass_through_files"] = sorted(set(report.get("valid_files", [])) - set(review_files))
        report["visual_review_files"] = review_files
        report["evidence_mode"] = "single_ocr_anomaly_review"
        report["anomaly_files"] = consensus_review_files or []
    if selected_file and review_report["valid"]:
        ledger_path = output_dir / "ocr-correct_file_validation.json"
        try:
            ledger = json.loads(ledger_path.read_text(encoding="utf-8"))
        except (OSError, UnicodeError, json.JSONDecodeError):
            ledger = {}
        records = ledger.get("files", {}) if isinstance(ledger, dict) else {}
        if not isinstance(records, dict):
            records = {}
        record = records.get(selected_file, {})
        if not isinstance(record, dict):
            record = {}
        record["ocr_correction_review"] = review_report
        record["valid"] = bool(record.get("valid"))
        records[selected_file] = record
        atomic_write_json(
            ledger_path,
            {
                "schema_version": 2,
                "task": "ocr-correct",
                "scope": "file-checkpoints",
                "files": records,
            },
        )
    if not review_report["valid"]:
        invalid_files = set()
        for item in review_report["errors"]:
            name = str(item.get("file") or "")
            reason = str(item.get("reason") or "invalid OCR review record")
            report["invalid"].append({"file": name, "reason": reason})
            report["retry_required"].append(
                {
                    "file": name,
                    "kind": "ocr_review_invalid",
                    "action": "retry_subagent",
                    "reason": reason,
                }
            )
            if name:
                invalid_files.add(name)
                (target_dir / "validated" / name).unlink(missing_ok=True)
        report["valid_files"] = [
            name for name in report.get("valid_files", []) if name not in invalid_files
        ]
        report["retry_required_files"] = sorted(
            {
                str(item.get("file"))
                for item in report["retry_required"]
                if item.get("file")
            }
        )
        report["all_passed"] = False
        if selected_file:
            ledger_path = output_dir / "ocr-correct_file_validation.json"
            try:
                ledger = json.loads(ledger_path.read_text(encoding="utf-8"))
            except (OSError, UnicodeError, json.JSONDecodeError):
                ledger = {}
            records = ledger.get("files", {}) if isinstance(ledger, dict) else {}
            if not isinstance(records, dict):
                records = {}
            record = records.get(selected_file, {})
            if not isinstance(record, dict):
                record = {}
            record["ocr_correction_review"] = review_report
            record["valid"] = False
            record.setdefault("invalid", []).extend(
                item for item in report["invalid"] if item.get("file") == selected_file
            )
            record.setdefault("retry_required", []).extend(
                item
                for item in report["retry_required"]
                if item.get("file") == selected_file
            )
            records[selected_file] = record
            atomic_write_json(
                ledger_path,
                {
                    "schema_version": 2,
                    "task": "ocr-correct",
                    "scope": "file-checkpoints",
                    "files": records,
                },
            )
    if not selected_file:
        from pdf2epub.commands.markdown import _sync_subagent_manifest_progress

        atomic_write_json(output_dir / "ocr-correct_validation.json", report)
        _sync_subagent_manifest_progress(output_dir, "ocr-correct", report)
    logger.info(
        f"ocr-correct 校验: {report['completed']}/{report['total']} completed, "
        f"{len(report['invalid'])} invalid"
    )
    for name in report["missing"][:10]:
        logger.error(f"Missing: {name}")
    for item in report["invalid"][:10]:
        logger.error(f"Invalid: {item['file']}: {item['reason']}")
    if report["all_passed"]:
        logger.success("OCR correction validation passed")
        logger.info("Next step: pdf2epub refine-prepare")
        return 0
    logger.error(
        "OCR correction validation failed; retry only the listed pages with the Subagent"
    )
    return 1
