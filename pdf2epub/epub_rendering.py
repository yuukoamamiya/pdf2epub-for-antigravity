"""Render Markdown chapters, navigation and validated footnote links."""

from pathlib import Path
from typing import Dict, List, Optional, Tuple

from loguru import logger

from .epub.builder import EpubBuilder, localized_toc_label
from .epub.carryover import (
    _relocate_expected_footnote_references,
    relocate_leading_page_carryover,
)
from .epub.converter import ContentConverter
from .epub.endnote_build_validation import markdown_text
from .epub_structure import (
    BuildEpubConfig,
    add_subchapter_anchors_to_parts,
)
from .toc_navigation import (
    ResolvedNavigationNode,
    navigation_depth,
    present_navigation_headings,
    project_navigation,
    resolve_navigation,
    serialize_html_navigation,
    serialize_ncx_navigation,
    validate_navigation_rendering,
)
from .utils.inventory import (
    MarkdownInventory,
    build_markdown_inventory,
)


def generate_hierarchical_toc_ncx(
    structure: List[Dict],
    book_title: str,
    output_path: Path,
    uid: Optional[str] = None,
    language: str = "en",
    anchor_locations: Optional[Dict[str, str]] = None,
    resolved_navigation: Optional[Tuple[ResolvedNavigationNode, ...]] = None,
) -> bool:
    """Write NCX using a resolved navigation tree (or resolve a legacy call)."""
    import html
    import uuid

    nodes = resolved_navigation if resolved_navigation is not None else resolve_navigation(structure, anchor_locations)
    uid = uid or str(uuid.uuid4())
    depth = max(1, navigation_depth(nodes))
    content = f'''<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE ncx PUBLIC "-//NISO//DTD ncx 2005-1//EN" "http://www.daisy.org/z3986/2005/ncx-2005-1.dtd">
<ncx xmlns="http://www.daisy.org/z3986/2005/ncx/" version="2005-1"><head>
<meta name="dtb:uid" content="{html.escape(uid, quote=True)}"/><meta name="dtb:depth" content="{depth}"/>
<meta name="dtb:totalPageCount" content="0"/><meta name="dtb:maxPageNumber" content="0"/></head>
<docTitle><text>{html.escape(book_title)}</text></docTitle><navMap>
{serialize_ncx_navigation(nodes)}</navMap></ncx>'''
    try:
        Path(output_path).write_text(content, encoding="utf-8")
        logger.success(f"Created hierarchical NCX TOC: {output_path}")
        return True
    except Exception as exc:
        logger.error(f"Failed to create NCX: {exc}")
        return False


def generate_hierarchical_toc_html(
    structure: List[Dict],
    book_title: str,
    output_path: Path,
    language: str = "en",
    anchor_locations: Optional[Dict[str, str]] = None,
    resolved_navigation: Optional[Tuple[ResolvedNavigationNode, ...]] = None,
) -> bool:
    """Write XHTML navigation from the same resolved model used for NCX."""
    import html

    nodes = resolved_navigation if resolved_navigation is not None else resolve_navigation(structure, anchor_locations)
    toc_label = localized_toc_label(language)
    lang_class = f"lang-{language}"
    content = f'''<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE html PUBLIC "-//W3C//DTD XHTML 1.1//EN" "http://www.w3.org/TR/xhtml11/DTD/xhtml11.dtd">
<html xmlns="http://www.w3.org/1999/xhtml" xml:lang="{language}" lang="{language}"><head>
<title>{html.escape(toc_label)}</title><link rel="stylesheet" type="text/css" href="../stylesheet.css"/>
<meta http-equiv="Content-Type" content="text/html; charset=utf-8"/></head><body class="{lang_class}">
<div class="toc"><h1>{html.escape(toc_label)}</h1><ul>
{serialize_html_navigation(nodes)}</ul></div></body></html>'''
    try:
        Path(output_path).write_text(content, encoding="utf-8")
        logger.success(f"Created hierarchical HTML TOC: {output_path}")
        return True
    except Exception as exc:
        logger.error(f"Failed to create HTML TOC: {exc}")
        return False


def _render_unit_parts(
    entry: Dict,
    *,
    book_title: str,
    part_files: List[str],
    unit_id: str,
    language: str,
    footnote_manager,
    image_mapping: Dict[str, str],
    markdown_inventory: MarkdownInventory,
) -> List[Tuple[str, str]]:
    """Convert one unit's physical Markdown parts into XHTML documents."""
    rendered_parts: list[tuple[str, str]] = []
    for part_idx, part_file in enumerate(part_files):
        # Read markdown content (shared with anchor placement)
        content = markdown_text(Path(part_file), markdown_inventory)
        if content is None:
            raise FileNotFoundError(f"Chapter Markdown is missing: {part_file}")

        # Process content with correct title and levels
        # The validated Markdown and canonical ownership projection are
        # authoritative. Replacing the first similar heading or pruning a
        # duplicate by text can erase a distinct accepted TOC node.
        processed = content

        # Convert to HTML with full footnote and image support
        # Use actual part file name for correct footnote linking
        part_file_stem = Path(part_file).stem
        html_content = markdown_to_html(
            processed,
            book_title,
            language,
            footnote_manager=footnote_manager,
            image_mapping=image_mapping,
            source_chapter=part_file_stem,
        )

        # Determine output filename using unit_id
        if len(part_files) > 1:
            html_filename = f"{unit_id}_part{part_idx + 1}.html"
        else:
            html_filename = f"{unit_id}.html"

        rendered_parts.append((html_filename, html_content))
    return rendered_parts


def _place_unit_anchors(
    converter: ContentConverter,
    entry: Dict,
    *,
    part_files: List[str],
    unit_id: str,
    rendered_parts: List[Tuple[str, str]],
    rendered_nodes: Dict[str, Dict],
    anchor_locations: Dict[str, str],
    markdown_inventory: MarkdownInventory,
) -> None:
    """Place ownership-projected headings in their source-assigned parts."""
    for part_idx, part_file in enumerate(part_files):
        filename, html_content = rendered_parts[part_idx]
        anchors_for_part = entry.get("navigation_anchor_entries_by_part", {}).get(
            Path(part_file).name, []
        )
        if not anchors_for_part:
            continue
        from .chapter_identity import ChapterIdentity

        identity = ChapterIdentity.parse(unit_id)
        chapter_index = identity.index_path[0] if identity and identity.index_path else 0
        if not chapter_index:
            raise ValueError(f"Cannot derive chapter index for {unit_id}")
        anchored, locations = add_subchapter_anchors_to_parts(
            converter,
            [(filename, html_content)],
            chapter_index,
            anchors_for_part,
            source_markdown_by_file={
                Path(part_file).name: (
                    markdown_text(Path(part_file), markdown_inventory) or ""
                )
            },
        )
        rendered_parts[part_idx] = anchored[0]
        anchor_locations.update(locations)
        for anchor_info in anchors_for_part:
            node_id = anchor_info.get("node_id")
            target_node = rendered_nodes.get(str(node_id))
            anchor_key = str(anchor_info.get("anchor") or "").lstrip("#")
            if target_node is not None and anchor_key in locations:
                if anchor_info.get("navigation_expected_title"):
                    target_node["navigation_expected_title"] = anchor_info["navigation_expected_title"]
                if anchor_info.get("navigation_display_title"):
                    target_node["navigation_display_title"] = anchor_info["navigation_display_title"]


def _render_markdown_chapters(
    config: BuildEpubConfig,
    epub_dir: Path,
    epub_structure: List[Dict],
    language: str,
    footnote_manager,
    image_mapping: Dict[str, str],
    converter: ContentConverter,
    markdown_inventory: MarkdownInventory,
) -> Tuple[List[str], Dict[str, str], Dict[str, str]]:
    """Render every structure unit and write its XHTML parts to staging."""
    all_html_files: List[str] = []
    generated_html: Dict[str, str] = {}
    anchor_locations: dict[str, str] = {}
    rendered_nodes: dict[str, Dict] = {}

    def index_rendered_nodes(entries):
        for item in entries:
            if item.get("node_id"):
                rendered_nodes[str(item["node_id"])] = item
            index_rendered_nodes(item.get("children") or [])

    index_rendered_nodes(epub_structure)

    def write_part(html_filename: str, html_content: str) -> None:
        html_path = epub_dir / "text" / html_filename
        with open(html_path, 'w', encoding='utf-8') as f:
            f.write(html_content)
        all_html_files.append(html_filename)
        generated_html[html_filename] = html_content
        logger.debug(f"Created {html_filename}")

    def process_chapters(entries: List[Dict]):
        """Recursively process all chapters with files."""
        for entry in entries:
            if entry.get('virtual_file_name'):
                # Structural-only parents get a small standalone page so the
                # parent navigation target cannot land on the first child's
                # prose.  The actual child Markdown remains immutable.
                heading = f"{'#' * max(1, int(entry.get('level') or 1))} {entry['title']}"
                html_content = markdown_to_html(
                    heading,
                    config.book_title,
                    language,
                    footnote_manager=footnote_manager,
                    image_mapping=image_mapping,
                    source_chapter=Path(entry['virtual_file_name']).stem,
                )
                html_filename = entry['virtual_file_name']
                write_part(html_filename, html_content)
                logger.debug(f"Created structural container {html_filename}")

            if 'file_path' in entry:
                unit_id = entry.get('unit_id')
                if unit_id:
                    part_files = entry.get('part_files', [entry['file_path']])
                    rendered_parts = _render_unit_parts(
                        entry,
                        book_title=config.book_title,
                        part_files=part_files,
                        unit_id=unit_id,
                        language=language,
                        footnote_manager=footnote_manager,
                        image_mapping=image_mapping,
                        markdown_inventory=markdown_inventory,
                    )
                    _place_unit_anchors(
                        converter,
                        entry,
                        part_files=part_files,
                        unit_id=unit_id,
                        rendered_parts=rendered_parts,
                        rendered_nodes=rendered_nodes,
                        anchor_locations=anchor_locations,
                        markdown_inventory=markdown_inventory,
                    )
                    for html_filename, html_content in rendered_parts:
                        write_part(html_filename, html_content)

            # Process children
            if 'children' in entry:
                process_chapters(entry['children'])

    process_chapters(epub_structure)
    logger.info(f"Converted {len(all_html_files)} HTML files")
    return all_html_files, generated_html, anchor_locations


def _write_relocated_parts(
    epub_dir: Path,
    generated_html: Dict[str, str],
    relocation_records: List[Dict[str, object]],
) -> None:
    """Persist the HTML files changed by page-boundary carry-over moves."""
    if not relocation_records:
        return
    changed_files = {
        filename
        for record in relocation_records
        for filename in (record["source"], record["destination"])
    }
    for filename in changed_files:
        (epub_dir / "text" / str(filename)).write_text(
            generated_html[str(filename)],
            encoding="utf-8",
        )
    logger.info(
        f"Applied {len(relocation_records)} page-boundary carry-over relocation(s)"
    )


def _render_epub_navigation(
    config: BuildEpubConfig,
    epub_dir: Path,
    epub_structure: List[Dict],
    language: str,
    builder: EpubBuilder,
    all_html_files: List[str],
    generated_html: Dict[str, str],
    anchor_locations: Dict[str, str],
    navigation_warnings: Optional[List[Dict]] = None,
) -> None:
    """Resolve navigation after rendering, then write NCX and HTML TOC."""
    resolved_structure = resolve_navigation(
        epub_structure,
        anchor_locations,
        generated_files=set(all_html_files),
        project=False,
        warnings=navigation_warnings,
    )
    generated_html = present_navigation_headings(resolved_structure, generated_html)
    for filename, document in generated_html.items():
        (epub_dir / "text" / filename).write_text(document, encoding="utf-8")
    validate_navigation_rendering(resolved_structure, generated_html)
    resolved_navigation = project_navigation(resolved_structure)
    ncx_written = generate_hierarchical_toc_ncx(
        epub_structure,
        config.book_title,
        epub_dir / "toc.ncx",
        uid=builder.uid,
        language=language,
        anchor_locations=anchor_locations,
        resolved_navigation=resolved_navigation,
    )
    html_toc_written = generate_hierarchical_toc_html(
        epub_structure,
        config.book_title,
        epub_dir / "text" / "toc.html",
        language,
        anchor_locations=anchor_locations,
        resolved_navigation=resolved_navigation,
    )
    if not ncx_written or not html_toc_written:
        raise ValueError("Failed to serialize the resolved TOC navigation")


def _validate_rendered_footnotes(
    footnote_manager,
    footnote_mode: str,
    generated_html: Dict[str, str],
    relocation_records: List[Dict[str, object]],
    validate_footnote_graph,
) -> None:
    """Validate the rendered footnote link graph and legacy markers."""
    expected_references = _relocate_expected_footnote_references(
        footnote_manager.expected_reference_contract(), relocation_records
    )
    footnote_report = validate_footnote_graph(
        generated_html,
        expected_references=expected_references,
    )
    legacy_note_candidates = (
        footnote_manager.legacy_hr_note_review_candidates()
        if footnote_mode != "disabled"
        else []
    )
    if legacy_note_candidates:
        raise ValueError(
            "Unprocessed legacy footnote markers require review: "
            + repr(legacy_note_candidates[:10])
        )
    if footnote_report["unlinked_sup_count"]:
        raise ValueError(
            "Footnote graph contains unlinked references: "
            + "; ".join(
                f"{filename}#{sup_id}"
                for filename, sup_id, _text in footnote_report["unlinked_samples"][:10]
            )
        )
    logger.info(
        "Validated footnote graph: "
        f"{footnote_report['forward_hrefs']} forward link(s), "
        f"{footnote_report['backref_hrefs']} backlink(s)"
    )


def _render_epub_content(
    config: BuildEpubConfig,
    epub_dir: Path,
    epub_structure: List[Dict],
    language: str,
    footnote_manager,
    auto_global: bool,
    validate_footnote_graph,
    image_mapping: Dict[str, str],
    converter: ContentConverter,
    builder: EpubBuilder,
    navigation_warnings: Optional[List[Dict]] = None,
) -> List[str]:
    """Render chapter XHTML, relocate page carry-over, and write navigation."""
    from .refine.footnote_options import resolve_footnote_options

    footnote_mode = resolve_footnote_options(config.config).mode
    # One read-only inventory per build: the chapter loop reads each part for
    # rendering and again when placing ownership anchors.
    markdown_inventory = build_markdown_inventory(config.markdown_dir)
    all_html_files, generated_html, anchor_locations = _render_markdown_chapters(
        config,
        epub_dir,
        epub_structure,
        language,
        footnote_manager,
        image_mapping,
        converter,
        markdown_inventory,
    )
    relocation_records = relocate_leading_page_carryover(
        generated_html,
        epub_structure,
    )
    _write_relocated_parts(epub_dir, generated_html, relocation_records)
    _render_epub_navigation(
        config,
        epub_dir,
        epub_structure,
        language,
        builder,
        all_html_files,
        generated_html,
        anchor_locations,
        navigation_warnings=navigation_warnings,
    )
    _validate_rendered_footnotes(
        footnote_manager,
        footnote_mode,
        generated_html,
        relocation_records,
        validate_footnote_graph,
    )
    return all_html_files


def markdown_to_html(
    markdown_content: str,
    book_title: str,
    language: str = "en",
    footnote_manager=None,
    image_mapping=None,
    source_chapter=None
) -> str:
    """
    Convert markdown to XHTML for EPUB.

    Uses the full conversion pipeline with LaTeX/math support.
    """
    import html

    from .markdown_to_html import convert_markdown_to_html

    # Use full conversion with math/formula processing
    # standalone=False returns just the body content
    body = convert_markdown_to_html(
        markdown_content,
        title=book_title,
        include_css=False,
        standalone=False,
        image_mapping=image_mapping,
        footnote_manager=footnote_manager,
        source_chapter=source_chapter
    )

    lang_class = f"lang-{language}"

    return f"""<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE html PUBLIC "-//W3C//DTD XHTML 1.1//EN" "http://www.w3.org/TR/xhtml11/DTD/xhtml11.dtd">
<html xmlns="http://www.w3.org/1999/xhtml" xml:lang="{language}" lang="{language}">
<head>
    <title>{html.escape(book_title)}</title>
    <link rel="stylesheet" type="text/css" href="../stylesheet.css"/>
    <meta http-equiv="Content-Type" content="text/html; charset=utf-8"/>
</head>
<body class="{lang_class}">
{body}
</body>
</html>"""
