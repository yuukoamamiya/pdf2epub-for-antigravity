"""
Build EPUB from toc_tree.json structure.

This module generates EPUB files using toc_tree.json as the authoritative
source for chapter structure and titles. This provides:
- Accurate title hierarchy from PDF TOC
- Consistent chapter numbering
- Support for unlimited nesting levels
"""

import json
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Tuple

from loguru import logger

from .epub.builder import EpubBuilder
from .epub.carryover import relocate_leading_page_carryover as relocate_leading_page_carryover
from .epub.endnote_build_validation import (
    _validate_endnotes_by_scope,  # noqa: F401
    has_notes_chapter,
)
from .epub.endnote_build_validation import (
    validate_centralized_endnotes_for_build as validate_centralized_endnotes_for_build,
)
from .epub_rendering import _render_epub_content
from .epub_rendering import generate_hierarchical_toc_html as generate_hierarchical_toc_html
from .epub_rendering import generate_hierarchical_toc_ncx as generate_hierarchical_toc_ncx
from .epub_rendering import markdown_to_html as markdown_to_html
from .epub_structure import (
    BuildEpubConfig,
    build_epub_structure,
    flatten_toc_tree,
    load_refinement_part_order,
    load_toc_tree,
    resolve_book_metadata,
    write_combined_markdown,
)
from .epub_structure import add_subchapter_anchors_to_parts as add_subchapter_anchors_to_parts
from .epub_structure import find_chapter_file as find_chapter_file
from .epub_structure import find_part_files as find_part_files
from .utils.inventory import (
    MarkdownInventory,
    build_markdown_inventory,
)
from .utils.language import language_code
from .utils.pdf_utils import extract_cover_image


def _load_build_toc(config: BuildEpubConfig) -> Tuple[Dict, Dict]:
    """Load source and translated TOC data, including configured cover lookup."""
    toc_tree = load_toc_tree(config.toc_tree_path)
    original_toc_tree = toc_tree
    logger.info(
        f"Loaded toc_tree.json with {len(toc_tree.get('chapters', []))} top-level entries"
    )

    if not config.cover_image:
        cover_page_info = toc_tree.get('cover_page') or {}
        cover_page_num = cover_page_info.get('page_number')
        if not cover_page_num:
            cover_page_num = 1
            logger.info("No cover page in TOC, using page 1 as cover")

        if cover_page_num:
            pdf_path = config.output_dir / "input_original.pdf"
            if not pdf_path.exists():
                pdf_path = config.output_dir / "input.pdf"
            if pdf_path.exists():
                images_dir = config.images_dir or (config.output_dir / "images")
                images_dir.mkdir(parents=True, exist_ok=True)
                cover_output = images_dir / "cover.jpg"
                extracted = extract_cover_image(pdf_path, cover_output, cover_page_num)
                if extracted:
                    config.cover_image = extracted
                    logger.info(f"Extracted cover from PDF page {cover_page_num}")
            else:
                logger.warning("Cannot extract cover: PDF not found in output directory")

    if config.translated:
        from .toc_translation_workflow import validate_toc_translation_subagent

        toc_validation = validate_toc_translation_subagent(config.output_dir)
        if not toc_validation["valid"]:
            raise ValueError(
                "Translated TOC validation failed: "
                + "; ".join(toc_validation["errors"][:10])
            )
        translated_toc_path = config.output_dir / "toc_tree_translated.json"
        if not translated_toc_path.exists():
            raise FileNotFoundError(
                f"{translated_toc_path} is missing. Complete the TOC translation "
                "result and run translate-toc-validate before building."
            )
        with open(translated_toc_path, 'r', encoding='utf-8') as f:
            toc_tree = json.load(f)
        logger.info("Loaded locally merged, validated toc_tree_translated.json")
        translated_title = toc_tree.get('book_title')
        if translated_title:
            config.book_title = translated_title
            logger.info(f"Using translated title: {config.book_title}")

    return original_toc_tree, toc_tree


def _resolve_ownership_source_inventory(
    config: BuildEpubConfig,
    required_names: Sequence[str],
) -> MarkdownInventory:
    """Resolve one authoritative Markdown inventory for TOC ownership projection."""
    output_dir = Path(config.output_dir)
    from .refine.footnote_status import (
        footnote_normalization_baseline_is_attested,
        footnote_normalization_is_current,
    )
    from .validation_receipts import validation_receipt_is_current

    normalized_dir = output_dir / "footnote_normalized"
    normalized_active = (
        normalized_dir.is_dir()
        and (
            footnote_normalization_is_current(output_dir, config=config.config)
            or footnote_normalization_baseline_is_attested(output_dir)
        )
    )
    polish_input_dir = normalized_dir if normalized_active else (output_dir / "ocr_markdown")
    polished_dir = output_dir / "polished_markdown" / "validated"
    polish_receipt = output_dir / "polish_validation.json"
    polished_current = (
        polished_dir.is_dir()
        and any(polished_dir.glob("*.md"))
        and polish_receipt.is_file()
        and validation_receipt_is_current(
            polish_receipt,
            polish_input_dir,
            polished_dir,
            task="polish",
            output_dir=output_dir,
            config=config.config,
            config_path=config.config_path,
        )
    )

    if not config.translated:
        candidate_dir = Path(config.markdown_dir).resolve()
        if polished_current and candidate_dir == polished_dir.resolve():
            return build_markdown_inventory(polished_dir)
        if normalized_active and candidate_dir == normalized_dir.resolve():
            normalized_inventory = build_markdown_inventory(normalized_dir)
            if all(name in normalized_inventory for name in required_names):
                return normalized_inventory
        return build_markdown_inventory(output_dir / "ocr_markdown")

    if polished_current:
        return build_markdown_inventory(polished_dir)
    if not polish_receipt.is_file() and polished_dir.is_dir():
        polished_inventory = build_markdown_inventory(polished_dir)
        if all(name in polished_inventory for name in required_names):
            return polished_inventory

    if normalized_active:
        normalized_inventory = build_markdown_inventory(normalized_dir)
        if all(name in normalized_inventory for name in required_names):
            return normalized_inventory
    return build_markdown_inventory(output_dir / "ocr_markdown")


def _prepare_epub_structure(
    config: BuildEpubConfig, toc_tree: Dict, source_toc_tree: Optional[Dict] = None
) -> List[Dict]:
    """Resolve TOC units to Markdown files and enforce endnote prerequisites."""
    toc_structure = flatten_toc_tree(
        toc_tree['chapters'],
        use_translated_titles=config.translated,
    )
    epub_structure = build_epub_structure(
        toc_structure,
        config.markdown_dir,
        part_order=load_refinement_part_order(config.output_dir),
    )
    if source_toc_tree is None:
        raise ValueError("EPUB navigation requires the current source TOC ownership contract")
    if source_toc_tree is not None:
        from .toc_model import (
            TOC_TREE_SCHEMA_VERSION,
            project_toc_ownership,
            validate_toc_tree_correspondence,
        )

        progress_path = config.output_dir / "ocr_markdown" / "tree_progress.json"
        if not progress_path.is_file():
            raise ValueError("EPUB navigation requires current tree_progress.json ownership")
        if progress_path.is_file():
            progress = json.loads(progress_path.read_text(encoding="utf-8"))
            if source_toc_tree.get("schema_version") != TOC_TREE_SCHEMA_VERSION:
                raise ValueError("Unsupported source TOC schema; rerun refine-prepare and structure review")
            if toc_tree.get("schema_version") != TOC_TREE_SCHEMA_VERSION:
                raise ValueError("Unsupported translated TOC schema; rerun translate-toc")
            identity_errors = validate_toc_tree_correspondence(source_toc_tree, toc_tree)
            if identity_errors:
                raise ValueError("Invalid source/translated TOC correspondence: " + "; ".join(identity_errors))
            source_texts = {}
            missing_source_files = []
            required_names = [
                str(name)
                for unit in progress.get("units", [])
                for name in (unit.get("part_files") or [unit.get("file")])
                if name
            ]
            source_inventory = _resolve_ownership_source_inventory(config, required_names)
            for name in required_names:
                entry = source_inventory.get(name)
                if entry is not None:
                    source_texts[name] = entry[0]
                else:
                    missing_source_files.append(name)
            if missing_source_files:
                raise ValueError(
                    "TOC ownership source Markdown is missing: "
                    + ", ".join(sorted(set(missing_source_files))[:10])
                )
            ownership = project_toc_ownership(
                source_toc_tree.get("chapters", []), progress, source_texts
            )
            translated_nodes = {}

            def index_translated(entries):
                for item in entries:
                    translated_nodes[item["node_id"]] = item
                    index_translated(item.get("children") or [])

            index_translated(epub_structure)
            binding_modes = {}
            anchors_by_source_file = {}
            for projection in ownership.values():
                for heading in projection.get("headings", []):
                    identity = heading["node_id"]
                    mode = heading.get("binding_mode")
                    if mode not in {"visible", "container_only"}:
                        raise ValueError(f"Invalid TOC ownership binding for {identity}: {mode}")
                    if mode == "visible" or identity not in binding_modes:
                        binding_modes[identity] = mode
                    target_node = translated_nodes.get(identity)
                    if target_node is None:
                        raise ValueError(f"TOC ownership refers to unknown translated node: {identity}")
                    owner = heading.get("owner_file")
                    if not owner:
                        raise ValueError(f"TOC ownership is missing physical file for {identity}")
                    anchors_by_source_file.setdefault(str(owner), []).append({
                        "node_id": identity,
                        "title": target_node["title"],
                        "anchor": target_node.get("anchor"),
                        "binding_mode": mode,
                        "source_occurrence": heading.get("source_occurrence"),
                        "source_match_count": heading.get("source_match_count"),
                        "source_candidate_kind": heading.get("source_candidate_kind"),
                        "flattened_footnote": bool(heading.get("flattened_footnote")),
                        **(
                            {"expected_visible_title": heading.get("expected_visible_title")}
                            if not config.translated and heading.get("expected_visible_title") is not None
                            else {}
                        ),
                    })

            def apply_binding(entries):
                for entry in entries:
                    identity = entry.get("node_id")
                    if identity not in binding_modes:
                        raise ValueError(f"TOC node has no physical ownership projection: {identity}")
                    entry["navigation_binding_mode"] = binding_modes[identity]
                    entry["navigation_anchor_entries_by_part"] = {
                        Path(name).name: anchors_by_source_file.get(Path(name).name, [])
                        for name in (entry.get("part_files") or ([entry["file_path"]] if entry.get("file_path") else []))
                    }
                    apply_binding(entry.get("children") or [])

            apply_binding(epub_structure)
    from .refine.footnote_options import resolve_footnote_options

    footnote_mode = resolve_footnote_options(config.config).mode
    endnote_build_report = (
        validate_centralized_endnotes_for_build(
            epub_structure, config.output_dir, config.markdown_dir, config.translated,
            config=config.config,
        )
        if footnote_mode != "disabled"
        else {"valid": True, "definition_keys": [], "errors": [], "status": "disabled"}
    )
    if not endnote_build_report["valid"]:
        raise ValueError(
            "Centralized endnote normalization is incomplete: "
            + "; ".join(endnote_build_report["errors"][:10])
        )

    def count_with_files(entries):
        count = 0
        for entry in entries:
            if 'file_path' in entry or 'virtual_file_name' in entry:
                count += 1
            if 'children' in entry:
                count += count_with_files(entry['children'])
        return count

    logger.info(f"Found markdown files for {count_with_files(epub_structure)} chapters")
    return epub_structure


def _prepare_epub_staging(config: BuildEpubConfig) -> Tuple[Path, Dict[str, str]]:
    """Recreate the build staging tree and copy supported images."""
    import shutil

    epub_dir = config.output_dir / "epub_build"
    if epub_dir.exists():
        shutil.rmtree(epub_dir)
    epub_dir.mkdir(parents=True)
    (epub_dir / "META-INF").mkdir()
    (epub_dir / "text").mkdir()
    (epub_dir / "images").mkdir()

    image_mapping = {}
    if config.images_dir and config.images_dir.exists():
        images_dest = epub_dir / "images"
        for img_file in config.images_dir.iterdir():
            if img_file.is_file() and img_file.suffix.lower() in ['.jpg', '.jpeg', '.png', '.gif']:
                shutil.copy(img_file, images_dest / img_file.name)
                image_mapping[img_file.name] = img_file.name
        logger.info(f"Copied {len(image_mapping)} images from {config.images_dir}")
    return epub_dir, image_mapping


def _package_epub(
    config: BuildEpubConfig,
    epub_dir: Path,
    builder: EpubBuilder,
    all_html_files: List[str],
) -> Path:
    """Write package metadata and create the final EPUB archive."""
    import shutil

    # Handle cover image
    cover_image = None
    if config.cover_image and config.cover_image.exists():
        cover_filename = config.cover_image.name
        shutil.copy(config.cover_image, epub_dir / "images" / cover_filename)
        cover_image = cover_filename
        # Create cover HTML
        builder.create_cover_html(cover_filename, epub_dir / "text" / "cover.html")

    # Create content.opf
    # Convert our structure to the format expected by create_content_opf
    flat_structure = {
        'book_title': config.book_title,
        'chapters': []  # We use all_html_files instead
    }
    builder.create_content_opf(
        flat_structure,
        epub_dir,
        epub_dir / "content.opf",
        cover_image,
        all_html_files
    )
    if getattr(config, "enrichment_plan", None):
        from .metadata_package import apply_package_metadata, enrichment_outcome
        enrichment_cfg = (config.config or {}).get("metadata_enrichment") or {}
        try:
            apply_package_metadata(epub_dir / "content.opf", config.enrichment_plan,
                                   cover_policy=enrichment_cfg.get("cover_policy", "preserve"))
            config.enrichment_applied_plan = config.enrichment_plan
            config.enrichment_outcome = enrichment_outcome(config.enrichment_plan)
            if config.enrichment_outcome["status"] in {"partial", "skipped"}:
                logger.warning(config.enrichment_outcome["reason"])
        except Exception:
            if enrichment_cfg.get("mode", "auto") == "required":
                raise
            config.enrichment_applied_plan = None
            config.enrichment_outcome = {"status": "fallback", "requested_fields": list(config.enrichment_plan.get("verified_fields", [])), "reason": "metadata could not be applied; original package metadata preserved"}
            logger.warning("Optional metadata enrichment could not be applied; packaging existing metadata")

    # Create final EPUB with sanitized filename
    from .utils.paths import sanitize_filename
    safe_title = sanitize_filename(config.book_title)
    epub_path = config.output_epub or (config.output_dir / f"{safe_title}.epub")
    if not builder.create_epub(epub_dir, epub_path):
        raise RuntimeError(f"Failed to create EPUB: {epub_path}")

    # Keep build directory for debugging (don't clean up)
    # shutil.rmtree(epub_dir)

    logger.success(f"EPUB created: {epub_path}")
    logger.info(f"Build directory kept for debugging: {epub_dir}")
    return epub_path


def build_epub(config: BuildEpubConfig) -> Path:
    """
    Main entry point for building EPUB from toc_tree.json.

    Args:
        config: Build configuration

    Returns:
        Path to generated EPUB file
    """
    from .epub.builder import EpubBuilder
    from .epub.converter import ContentConverter
    from .epub.footnotes import FootnoteManager, validate_footnote_graph

    logger.info(f"Building EPUB for: {config.book_title}")
    logger.info(f"Source: {'translated' if config.translated else 'polished_markdown'}")

    if config.translated:
        from .pipeline_policy import PipelinePolicy

        book_config = config.config or {}
        from .proofreading.service import require_review

        require_review(config.output_dir, book_config, config.config_path)
        if PipelinePolicy.from_config(book_config).dynamic_terminology_enabled:
            try:
                manifest = json.loads(
                    (Path(config.output_dir) / "translate_subagent_manifest.json").read_text(encoding="utf-8")
                )
                source_dir = Path(config.output_dir) / manifest["source_dir"]
                target_dir = Path(config.output_dir) / manifest["target_dir"]
                from .terminology_memory_validation import validate_dynamic_terminology_units

                memory_report = validate_dynamic_terminology_units(
                    config.output_dir,
                    task="translate",
                    source_dir=source_dir,
                    target_dir=target_dir,
                    config=book_config,
                )
            except (OSError, UnicodeError, json.JSONDecodeError, TypeError, ValueError, KeyError) as exc:
                raise ValueError(f"Dynamic terminology package gate failed: {exc}") from exc
            if memory_report.get("valid") is not True:
                reasons = [
                    str(item.get("error")) for item in memory_report.get("errors", [])[:8]
                    if isinstance(item, dict)
                ]
                raise ValueError(
                    "Dynamic terminology package gate failed: "
                    + ("; ".join(reasons) or "current effective terminology validation failed")
                )

    from .pipeline_policy import PipelinePolicy
    policy = PipelinePolicy.from_config(config.config or {})
    enrichment_plan = {"status": "disabled", "metadata": {}, "verified_fields": []}
    if policy.metadata_enrichment_mode != "disabled":
        from .metadata_enrichment.service import resolve_enrichment
        try:
            enrichment_plan = resolve_enrichment(config.output_dir, config.config or {}, config_path=config.config_path)
        except Exception:
            if policy.metadata_enrichment_mode == "required":
                raise
            enrichment_plan = None
            config.enrichment_applied_plan = None
            config.enrichment_outcome = {"status": "fallback", "reason": "metadata evidence/decision could not be resolved; original package metadata preserved"}
            logger.warning("Optional metadata enrichment could not be resolved; packaging existing metadata")
    else:
        config.enrichment_outcome = {"status": "disabled"}
    enrichment_settings = (config.config or {}).get("metadata_enrichment") or {}
    if enrichment_plan is not None:
        enrichment_plan["mode"] = policy.metadata_enrichment_mode
        enrichment_plan["cover_policy"] = enrichment_settings.get("cover_policy", "preserve")
    config.enrichment_plan = enrichment_plan
    original_toc_tree, toc_tree = _load_build_toc(config)

    epub_structure = _prepare_epub_structure(config, toc_tree, original_toc_tree)

    epub_dir, image_mapping = _prepare_epub_staging(config)

    # Create a minimal config object for EpubBuilder and ContentConverter
    class MinimalConfig:
        def __init__(self, book_title, author, language, markdown_dir, publisher):
            self.book_title = book_title
            self.author = author
            self.publisher = publisher
            self.language = language
            self.markdown_dir = markdown_dir

    metadata = resolve_book_metadata(
        [original_toc_tree, toc_tree], config.config, config.output_dir
    )
    author = metadata["author"] or "Unknown"
    publisher = metadata["publisher"]
    language = (
        language_code(config.target_language)
        if config.translated
        else language_code(config.target_language or toc_tree.get("language", "en"))
    )

    minimal_config = MinimalConfig(
        config.book_title, author, language, config.markdown_dir, publisher
    )
    builder = EpubBuilder(minimal_config)

    # Validated Markdown is an immutable staging contract.  Do not run
    # heuristic heading cleanup here: those helpers write back to
    # ``config.markdown_dir`` and would make the packaged EPUB differ from
    # the content that just passed translate/polish validation.  Structural
    # cleanup belongs before validation (or in a separate generated copy).
    converter = ContentConverter(minimal_config)

    if config.combined_markdown_path:
        write_combined_markdown(epub_structure, config.combined_markdown_path)

    # Initialize FootnoteManager after cleanup so scanned refs/defs match the
    # markdown that will actually be converted.
    # footnote_mode controls page-footnote candidate handling. A notes unit
    # still enables cross-file linking in the built EPUB, even when the book
    # also contains page footnotes.
    auto_global = has_notes_chapter(toc_tree.get('chapters', []))
    if auto_global:
        logger.info("Detected notes chapter, enabling global footnote mode")
    footnote_manager = FootnoteManager(
        config.markdown_dir,
        auto_global=auto_global,
        epub_structure=epub_structure,
    )
    converter.footnote_manager = footnote_manager
    logger.debug(f"Initialized FootnoteManager in {footnote_manager.style.value} mode")

    # Create basic EPUB files
    builder.create_mimetype(epub_dir / "mimetype")
    builder.create_container_xml(epub_dir / "META-INF" / "container.xml")
    builder.create_stylesheet(epub_dir / "stylesheet.css")

    navigation_warnings: List[Dict] = []
    all_html_files = _render_epub_content(
        config,
        epub_dir,
        epub_structure,
        language,
        footnote_manager,
        auto_global,
        validate_footnote_graph,
        image_mapping,
        converter,
        builder,
        navigation_warnings=navigation_warnings,
    )
    if navigation_warnings:
        logger.warning(
            f"EPUB navigation fell back for {len(navigation_warnings)} missing visible TOC heading anchor(s): "
            + ", ".join(
                f"{item.get('node_id')} ({item.get('anchor')})"
                for item in navigation_warnings[:10]
            )
        )

    epub_path = _package_epub(config, epub_dir, builder, all_html_files)
    from .build_receipt import PDF_SOURCE, PDF_TRANSLATED, write_build_receipt

    write_build_receipt(
        config.output_dir,
        epub_path,
        kind=PDF_TRANSLATED if config.translated else PDF_SOURCE,
        proofreading=config.translated and bool(((config.config or {}).get("proofreading") or {}).get("enabled")),
        metadata_plan=getattr(config, "enrichment_applied_plan", enrichment_plan),
        metadata_outcome=config.enrichment_outcome,
        navigation_warnings=navigation_warnings,
    )
    return epub_path
