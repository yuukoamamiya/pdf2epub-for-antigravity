"""Resolve PDF book metadata, Markdown ordering and chapter structure."""

import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, List, Optional

from loguru import logger

from .epub.converter import ContentConverter
from .utils.unit_id import generate_unit_id

_HEADING_BLOCK_RE = re.compile(r'<(h[1-6]|p)([^>]*)>(.*?)</\1>', re.I | re.S)


@dataclass
class BuildEpubConfig:
    """Configuration for EPUB building."""
    book_title: str
    output_dir: Path
    markdown_dir: Path
    toc_tree_path: Path
    images_dir: Optional[Path] = None
    cover_image: Optional[Path] = None
    translated: bool = False
    target_language: str = "Chinese"
    config: Optional[Dict] = None
    output_epub: Optional[Path] = None
    combined_markdown_path: Optional[Path] = None
    config_path: Optional[Path] = None


def _usable_metadata_value(value) -> str:
    """Return a clean metadata string, treating placeholders as missing."""
    if not isinstance(value, str):
        return ""
    value = value.strip()
    if value.lower() in {"unknown", "unknown author", "n/a", "na", "none"}:
        return ""
    return value


def resolve_book_metadata(
    toc_trees: List[Dict],
    config: Optional[Dict],
    output_dir: Path,
) -> Dict[str, str]:
    """Resolve bibliographic metadata without guessing from body text.

    Explicit config values win, followed by Agent-extracted TOC metadata and
    finally the PDF's embedded author field.  The original TOC is accepted
    alongside the translated TOC so translated builds retain original names.
    """
    config = config or {}
    configured_metadata = config.get("metadata", {})
    if not isinstance(configured_metadata, dict):
        configured_metadata = {}

    result: Dict[str, str] = {}
    for field in ("author", "publisher"):
        candidates = [config.get(field), configured_metadata.get(field)]
        for tree in toc_trees:
            if not isinstance(tree, dict):
                continue
            candidates.append(tree.get(field))
            tree_metadata = tree.get("metadata")
            if isinstance(tree_metadata, dict):
                candidates.append(tree_metadata.get(field))
        result[field] = next(
            (
                value
                for value in (_usable_metadata_value(item) for item in candidates)
                if value
            ),
            "",
        )

    if not result["author"]:
        try:
            import pymupdf as fitz

            for filename in ("input_original.pdf", "input.pdf"):
                pdf_path = Path(output_dir) / filename
                if not pdf_path.exists():
                    continue
                with fitz.open(pdf_path) as document:
                    embedded_author = _usable_metadata_value(
                        (document.metadata or {}).get("author")
                    )
                if embedded_author:
                    result["author"] = embedded_author
                    break
        except Exception as exc:
            logger.debug(f"Could not read embedded PDF metadata: {exc}")

    if not result["author"]:
        logger.warning(
            "No author metadata found; EPUB will use 'Unknown'. "
            "Add author to toc_tree.json or metadata in config.yaml."
        )
    return result


def load_toc_tree(path: Path) -> Dict:
    """Load and validate toc_tree.json."""
    if not path.exists():
        raise FileNotFoundError(f"toc_tree.json not found at {path}")

    with open(path, 'r', encoding='utf-8') as f:
        toc_tree = json.load(f)

    # Validate required fields
    if 'chapters' not in toc_tree:
        raise ValueError("toc_tree.json must contain 'chapters' array")

    return toc_tree


def find_chapter_file(unit_id: str, markdown_dir: Path) -> Optional[Path]:
    """
    Find markdown file for a unit ID.

    Args:
        unit_id: Unit ID like "chapter_12" or "chapter_7.1.1"
        markdown_dir: Directory containing markdown files

    Returns the base file (first part if split).
    Handles nested splits like chapter_25.part1.part1.md
    """
    # Try exact match first
    exact_file = markdown_dir / f"{unit_id}.md"
    if exact_file.exists():
        return exact_file

    # Try part1 file
    part1_file = markdown_dir / f"{unit_id}.part1.md"
    if part1_file.exists():
        return part1_file

    # Try nested part1.part1 file (when part1 was further split)
    nested_part1_file = markdown_dir / f"{unit_id}.part1.part1.md"
    if nested_part1_file.exists():
        return nested_part1_file

    return None


def find_part_files(
    base_file: Path,
    part_order: Optional[Dict[str, List[str]]] = None,
) -> List[Path]:
    """
    Find all part files for a chapter.

    Given chapter_10.38_intro.md or chapter_10.38_intro.part1.md,
    returns [part1, part2, part3, ...] in order.

    Handles nested splits like:
    - chapter_25.part1.part1.md
    - chapter_25.part1.part2.md
    - chapter_25.part2.md
    - chapter_25.part3.md
    """
    if base_file is None:
        return []

    if part_order and base_file.name in part_order:
        names = [str(name) for name in part_order[base_file.name]]
        if any(
            Path(name).name != name or Path(name).suffix.lower() != ".md"
            for name in names
        ):
            names = []
        ordered = [base_file.parent / name for name in names]
        if ordered and all(path.is_file() for path in ordered):
            return ordered

    # Get the base name without ALL .partN suffixes
    name = base_file.name
    stem = name.rsplit('.md', 1)[0]  # Remove .md

    # Strip all .partN suffixes to get true base
    # chapter_25.part1.part1 -> chapter_25
    base_pattern = stem
    while '.part' in base_pattern:
        base_pattern = base_pattern.rsplit('.part', 1)[0]

    # Find all part files (including nested)
    # This matches chapter_25.part1.md, chapter_25.part2.md, chapter_25.part1.part1.md, etc.
    part_files = list(base_file.parent.glob(f"{base_pattern}.part*.md"))

    if part_files:
        # Sort by extracting part numbers
        def sort_key(p: Path):
            # chapter_25.part1.part2.md -> [1, 2]
            # chapter_25.part2.md -> [2]
            stem = p.stem
            parts = []
            remaining = stem
            while '.part' in remaining:
                idx = remaining.index('.part')
                remaining = remaining[idx + 5:]  # Skip ".part"
                # Extract number
                num_str = ""
                for c in remaining:
                    if c.isdigit():
                        num_str += c
                    else:
                        break
                if num_str:
                    parts.append(int(num_str))
                    remaining = remaining[len(num_str):]
            return parts

        part_files = sorted(part_files, key=sort_key)
        return part_files
    else:
        # No part files, return the single file
        return [base_file]


def add_subchapter_anchors_to_parts(
    converter: ContentConverter,
    rendered_parts: list[tuple[str, str]],
    chapter_index: int,
    subchapter_info: list[dict],
    source_markdown_by_file: dict[str, str] | None = None,
) -> tuple[list[tuple[str, str]], dict[str, str]]:
    """Place each child anchor in the part that actually contains its title.

    A logical PDF unit may be split into multiple HTML files after Markdown
    processing.  Searching only part 1 makes later child entries appear to
    have missing anchors.  Searching all parts is not enough by itself: the
    navigation href must also follow the part where the anchor was found.
    """
    locations: dict[str, str] = {}
    for child_index, info in enumerate(subchapter_info, 1):
        if (
            str(info.get("binding_mode") or "").strip().lower() == "container_only"
            or str(info.get("source_candidate_kind") or "").strip().lower() == "container_only"
        ):
            continue
        title = str(info.get("title") or "")
        anchor = str(info.get("anchor") or f"toc-{chapter_index}-{child_index}")
        anchor_id = anchor.lstrip("#")
        existing = []
        for filename, html_content in rendered_parts:
            matches = list(re.finditer(
                rf'(?<![\w:-])id=["\']{re.escape(anchor_id)}["\']', html_content, re.I
            ))
            existing.extend([filename] * len(matches))
        if existing:
            if len(existing) == 1 and converter._has_subchapter_anchor(
                next(content for filename, content in rendered_parts if filename == existing[0]),
                title,
                anchor_id,
            ):
                locations[anchor_id] = existing[0]
            else:
                logger.warning(
                    "Stable anchor #{} already exists outside a unique matching heading",
                    anchor,
                )
            continue

        source_occurrence = info.get("source_occurrence")
        source_match_count = info.get("source_match_count")
        expected_visible_title = info.get("expected_visible_title")
        if expected_visible_title is None and source_markdown_by_file:
            from .toc_model import toc_markdown_visible_title_candidates, toc_title_match_key

            source_text = source_markdown_by_file.get(info.get("source_file", ""))
            if source_text is None and len(source_markdown_by_file) == 1:
                source_text = next(iter(source_markdown_by_file.values()))
            if source_text is not None:
                evidence = toc_markdown_visible_title_candidates(
                    source_text, title, info.get("source_candidate_kind")
                )
                if not evidence:
                    cleaned_title = re.sub(r"<sup>\s*[^<>]+\s*</sup>", "", title, flags=re.I)
                    cleaned_title = re.sub(r"\s+\d{1,4}\s*$", "", cleaned_title).strip()
                    if cleaned_title != title:
                        evidence = toc_markdown_visible_title_candidates(
                            source_text, cleaned_title, info.get("source_candidate_kind")
                        )
                evidence_keys = {toc_title_match_key(value) for value in evidence}
                if (
                    type(source_occurrence) is int
                    and type(source_match_count) is int
                    and len(evidence) == source_match_count
                    and 1 <= source_occurrence <= len(evidence)
                    and len(evidence_keys) == 1
                ):
                    expected_visible_title = evidence[source_occurrence - 1]
        has_inline_formatting = bool(re.search(
            r"(?<!\\)(?:\*\*|__|(?<!\*)\*(?!\*)|(?<!_)_(?!_)|`|\]\(|</?(?:em|strong|i|b|code|a|sup|sub)\b)",
            title,
            re.I,
        ))
        if (has_inline_formatting or info.get("flattened_footnote")) and expected_visible_title is not None and expected_visible_title != title:
            info["navigation_expected_title"] = expected_visible_title
            info["navigation_display_title"] = expected_visible_title
        if source_occurrence is not None or source_match_count is not None:
            from .epub.converter import visible_heading_text

            candidates_by_part = []
            global_matches = []
            for part_index, (_filename, html_content) in enumerate(rendered_parts):
                candidates = converter._subchapter_anchor_candidates(
                    html_content, title, _HEADING_BLOCK_RE, visible_heading_text,
                    expected_visible_title=expected_visible_title,
                )
                candidates_by_part.append(candidates)
                global_matches.extend(candidates)
            selection = converter._select_source_occurrence(
                global_matches,
                source_occurrence,
                source_match_count,
                source_candidate_kind=info.get("source_candidate_kind"),
            )
            if selection is not None:
                selected_match, selected_candidates = selection
                selected_tier = selected_candidates[0][0][0]
                part_index = next(
                    index for index, candidates in enumerate(candidates_by_part)
                    if any(candidate_match is selected_match for _rank, candidate_match in candidates)
                )
                local_selected = [
                    (rank, candidate_match)
                    for rank, candidate_match in candidates_by_part[part_index]
                    if rank[0] == selected_tier
                    and (info.get("source_candidate_kind") not in {"heading", "paragraph"}
                         or (candidate_match.group(1).lower().startswith("h")) == (info.get("source_candidate_kind") == "heading"))
                ]
                local_occurrence = next(
                    position for position, (_rank, candidate_match) in enumerate(local_selected, 1)
                    if candidate_match is selected_match
                )
                updated, found = converter._add_subchapter_anchor(
                    rendered_parts[part_index][1],
                    title,
                    anchor_id,
                    source_occurrence=local_occurrence,
                    source_match_count=len(local_selected),
                    source_candidate_kind=info.get("source_candidate_kind"),
                    expected_visible_title=expected_visible_title,
                )
                if not found:
                    continue
                filename, _old_content = rendered_parts[part_index]
                rendered_parts[part_index] = (filename, updated)
                locations[anchor_id] = filename
                continue
            logger.warning(
                f"Could not uniquely bind source occurrence for stable anchor #{anchor}: '{title}'"
            )
            continue

        candidates = []
        for part_index, (_filename, html_content) in enumerate(rendered_parts):
            rank, count, has_number_conflict = converter._subchapter_anchor_match_rank(html_content, title)
            if count or has_number_conflict:
                candidates.append((rank, part_index, count, has_number_conflict))
        if candidates:
            best_rank = min(rank for rank, _, _, _ in candidates)
            best = [(index, count) for rank, index, count, _ in candidates if rank == best_rank]
            has_conflict = any(conflict for _, _, _, conflict in candidates)
        else:
            best = []
            has_conflict = False
        if len(best) == 1 and best[0][1] == 1 and not (best_rank[0] == 2 and has_conflict):
            part_index = best[0][0]
            filename, html_content = rendered_parts[part_index]
            updated, found = converter._add_subchapter_anchor(html_content, title, anchor_id)
            if found:
                rendered_parts[part_index] = (filename, updated)
                locations[anchor_id] = filename
                continue
        if not best or len(best) != 1 or best[0][1] != 1 or (best_rank[0] == 2 and has_conflict):
            logger.warning(
                f"Could not locate heading for stable anchor #{anchor}: '{title}'"
            )
    return rendered_parts, locations


def flatten_toc_tree(
    chapters: List[Dict],
    parent_index_path: List[int] = None,
    use_translated_titles: bool = False,
) -> List[Dict]:
    """
    Flatten nested toc_tree structure into a list with file assignments.

    Each entry in the result has:
    - title: Chapter title
    - level: Heading level
    - index_path: Hierarchical index like [7, 1, 1]
    - children: Flattened children (if any)
    """
    result = []

    for i, chapter in enumerate(chapters):
        # Build index_path: parent path + current 1-based index
        if parent_index_path is None:
            index_path = [i + 1]
        else:
            index_path = parent_index_path + [i + 1]

        title = chapter.get('title', '')
        if use_translated_titles:
            title = chapter.get('title', '')
        from .toc_model import toc_node_anchor, toc_node_id

        entry = {
            'title': title,
            'level': chapter.get('level', 1),
            'index_path': index_path,
            'node_id': toc_node_id(chapter, tuple(index_path)),
            'anchor': toc_node_anchor(chapter, tuple(index_path)),
            'start_page': chapter.get('start_page'),
            'end_page': chapter.get('end_page'),
        }
        if 'type' in chapter:
            entry['type'] = chapter['type']
        for field in ("navigation_visibility", "numbering_label", "numbering_evidence"):
            if field in chapter:
                entry[field] = chapter[field]

        if 'children' in chapter and chapter['children']:
            entry['children'] = flatten_toc_tree(
                chapter['children'],
                index_path,
                use_translated_titles=use_translated_titles,
            )

        result.append(entry)

    return result


def build_epub_structure(
    toc_structure: List[Dict],
    markdown_dir: Path,
    part_order: Optional[Dict[str, List[str]]] = None,
) -> Dict:
    """
    Build the final EPUB structure with file paths.

    Args:
        toc_structure: Processed toc structure (possibly translated)
        markdown_dir: Directory containing markdown files

    Returns:
        Structure dict for EPUB generation
    """
    def process_entry(entry: Dict, inherited_file: Optional[Path] = None) -> Dict:
        result = {
            'title': entry['title'],
            'level': entry['level'],
        }
        if 'node_id' in entry:
            result['node_id'] = entry['node_id']
        if 'type' in entry:
            result['type'] = entry['type']
        if 'anchor' in entry:
            result['anchor'] = entry['anchor']
        for field in ("navigation_visibility", "numbering_label", "numbering_evidence"):
            if field in entry:
                result[field] = entry[field]

        # Find markdown file using unit_id
        index_path = entry.get('index_path')

        if index_path is not None:
            # Generate unit_id from hierarchical index
            unit_id = generate_unit_id(index_path)
            result['unit_id'] = unit_id

            file_path = find_chapter_file(unit_id, markdown_dir)

            if file_path:
                result['file_path'] = file_path
                result['part_files'] = find_part_files(file_path, part_order)
            elif not entry.get('children') and inherited_file is None:
                # Only warn if this is a leaf node (no children)
                # Container nodes (with children) don't need their own markdown
                logger.warning(f"No markdown file found for {unit_id}: {entry['title']}")
            # Structural-only parents are represented by their first emitted
            # child unit. Refinement keeps a parent's heading/preamble with
            # that child, so the TOC generators resolve the parent to the
            # first real descendant file instead of creating a title-only page.

        # Process children recursively
        if 'children' in entry:
            child_inherited_file = result.get('file_path') or inherited_file
            result['children'] = [
                process_entry(c, child_inherited_file) for c in entry['children']
            ]

        return result

    return [process_entry(ch) for ch in toc_structure]


def load_refinement_part_order(output_dir: Path) -> Dict[str, List[str]]:
    """Load authoritative continuation order from the refinement checkpoint."""
    progress_path = Path(output_dir) / "ocr_markdown" / "tree_progress.json"
    try:
        progress = json.loads(progress_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError):
        return {}
    result: Dict[str, List[str]] = {}
    for unit in progress.get("units", []) or []:
        if not isinstance(unit, dict):
            continue
        names = [str(name) for name in (unit.get("part_files") or []) if name]
        if len(names) > 1 and all(
            Path(name).name == name and Path(name).suffix.lower() == ".md"
            for name in names
        ):
            result[names[0]] = names
    return result


def write_combined_markdown(
    structure: List[Dict],
    output_path: Path,
) -> Path:
    """Write Markdown in the same chapter/part order used for the EPUB."""
    parts: List[str] = []
    seen_files = set()

    def collect(entries: List[Dict]) -> None:
        for entry in entries:
            file_path = entry.get("file_path")
            if file_path:
                part_files = entry.get("part_files") or [file_path]
                for part_file in part_files:
                    part_path = Path(part_file)
                    if part_path in seen_files or not part_path.is_file():
                        continue
                    seen_files.add(part_path)
                    content = part_path.read_text(encoding="utf-8").strip()
                    if content:
                        parts.append(content)
            children = entry.get("children") or []
            if children:
                collect(children)

    collect(structure)
    if not parts:
        raise ValueError("No Markdown content found for combined output")

    output_path = Path(output_path)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text("\n\n".join(parts) + "\n", encoding="utf-8")
    logger.success(f"Combined Markdown created: {output_path}")
    return output_path
