"""Page-boundary XHTML carry-over relocation for EPUB builds."""
from __future__ import annotations

from collections import Counter
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from bs4 import BeautifulSoup
from bs4.element import Tag
from loguru import logger

_CARRYOVER_HEADING_NAMES = {f"h{level}" for level in range(1, 7)}


def _ordered_markdown_html_entries(
    structure: List[Dict],
) -> List[Tuple[str, Dict, int, str]]:
    """Return Markdown-backed EPUB files in their reading order.

    Virtual structural pages are intentionally omitted: page-boundary
    carry-over belongs to the preceding prose unit, not to a generated
    parent-container page.
    """
    result: List[Tuple[str, Dict, int, str]] = []

    def visit(entries: List[Dict]) -> None:
        for entry in entries:
            if entry.get("file_path") and entry.get("unit_id"):
                part_files = entry.get("part_files") or [entry["file_path"]]
                for part_index, part_file in enumerate(part_files):
                    unit_id = str(entry["unit_id"])
                    if len(part_files) > 1:
                        html_name = f"{unit_id}_part{part_index + 1}.html"
                    else:
                        html_name = f"{unit_id}.html"
                    result.append(
                        (
                            html_name,
                            entry,
                            part_index,
                            Path(part_file).stem,
                        )
                    )
            if entry.get("children"):
                visit(entry["children"])

    visit(structure)
    return result


def _iter_html_tags(nodes):
    """Yield each Tag node and all descendant Tag elements."""
    for node in nodes:
        if isinstance(node, Tag):
            yield node
            yield from node.find_all(True)


def _footnote_reference_keys(nodes, aliases: set[str]) -> Counter[str]:
    """Count footnote references that target the current unit."""
    counts: Counter[str] = Counter()
    for tag in _iter_html_tags(nodes):
        if tag.name.lower() != "a":
            continue
        classes = tag.get("class") or []
        if "footnote-ref" not in classes:
            continue
        href = str(tag.get("href") or "")
        base, separator, fragment = href.partition("#")
        if not separator or not fragment.startswith("fn-"):
            continue
        if base and base not in aliases:
            continue
        counts[fragment[3:]] += 1
    return counts


def _rewrite_carryover_footnote_links(
    nodes,
    current_aliases: set[str],
    current_text_aliases: set[str],
    previous_filename: str,
    current_stems: set[str],
    previous_stem: str,
) -> None:
    """Retarget moved footnote references and backlinks to the destination."""
    for tag in _iter_html_tags(nodes):
        tag_id = str(tag.get("id") or "")
        for current_stem in current_stems:
            prefix = f"fnref-{current_stem}-"
            if tag_id.startswith(prefix):
                tag["id"] = f"fnref-{previous_stem}-{tag_id[len(prefix):]}"
                break
        href = tag.get("href")
        if not isinstance(href, str):
            continue
        base, separator, fragment = href.partition("#")
        if not separator:
            if href.startswith("#fnref-"):
                for current_stem in current_stems:
                    prefix = f"#fnref-{current_stem}-"
                    if href.startswith(prefix):
                        tag["href"] = f"#fnref-{previous_stem}-{href[len(prefix):]}"
                        break
            continue
        rewritten_fragment = fragment
        for current_stem in current_stems:
            prefix = f"fnref-{current_stem}-"
            if rewritten_fragment.startswith(prefix):
                rewritten_fragment = (
                    f"fnref-{previous_stem}-"
                    f"{rewritten_fragment[len(prefix):]}"
                )
                break
        if base in current_aliases:
            tag["href"] = f"{previous_filename}#{rewritten_fragment}"
        elif base in {"text/" + alias for alias in current_text_aliases}:
            tag["href"] = f"text/{previous_filename}#{rewritten_fragment}"


def _load_carryover_documents(
    generated_html: Dict[str, str],
    html_name: str,
    entry: Dict,
    previous_content: Tuple[str, Path, str],
):
    """Parse current/previous XHTML and locate the current unit's anchor."""
    previous_filename, _previous_path, previous_stem = previous_content
    previous_html = generated_html.get(previous_filename)
    if not previous_html:
        return None
    soup = BeautifulSoup(generated_html[html_name], "html.parser")
    body = soup.body
    anchor = str(entry.get("anchor") or "").lstrip("#")
    target = body.find(id=anchor) if body is not None and anchor else None
    if body is None or target is None:
        return None
    previous_soup = BeautifulSoup(previous_html, "html.parser")
    previous_body = previous_soup.body
    if previous_body is None:
        return None
    return soup, body, previous_body, target, previous_filename, previous_stem, previous_soup


def _collect_leading_carryover(
    soup,
    body,
    target,
    previous_soup,
    current_aliases: set[str],
) -> tuple[list, set[str]]:
    """Select leading non-heading blocks and their exclusively used notes."""
    direct_nodes = list(body.children)
    try:
        target_index = direct_nodes.index(target)
    except ValueError:
        return [], set()

    # Ancestor headings are structural context and must stay with the current
    # unit. Only the initial non-heading blocks are carry-over.
    leading_nodes: List[Tag] = []
    for node in direct_nodes[:target_index]:
        if not isinstance(node, Tag):
            continue
        if node.name.lower() in _CARRYOVER_HEADING_NAMES:
            break
        leading_nodes.append(node)

    if not leading_nodes:
        return [], set()

    moved_refs = _footnote_reference_keys(leading_nodes, current_aliases)
    all_refs = _footnote_reference_keys([soup], current_aliases)
    movable_keys = {
        key
        for key, count in moved_refs.items()
        if count == all_refs.get(key, 0)
        and soup.find(id=f"fn-{key}") is not None
        and previous_soup.find(id=f"fn-{key}") is None
    }
    return leading_nodes, movable_keys


def _apply_leading_carryover(
    generated_html: Dict[str, str],
    html_name: str,
    soup,
    previous_body,
    previous_filename: str,
    previous_stem: str,
    previous_soup,
    leading_nodes,
    movable_keys: set[str],
    current_aliases: set[str],
    current_text_aliases: set[str],
    current_stems: set[str],
) -> Dict[str, object]:
    """Move blocks and their definitions, then persist both XHTML files."""
    for node in leading_nodes:
        _rewrite_carryover_footnote_links(
            [node],
            current_aliases,
            current_text_aliases,
            previous_filename,
            current_stems,
            previous_stem,
        )
        node.extract()

    definitions = []
    for definition in soup.find_all(class_="footnote-def"):
        key = str(definition.get("id") or "")
        if not key.startswith("fn-") or key[3:] not in movable_keys:
            continue
        _rewrite_carryover_footnote_links(
            [definition],
            current_aliases,
            current_text_aliases,
            previous_filename,
            current_stems,
            previous_stem,
        )
        definition.extract()
        definitions.append(definition)

    insertion_point = next(
        (
            index
            for index, node in enumerate(previous_body.contents)
            if isinstance(node, Tag)
            and "footnote-def" in (node.get("class") or [])
        ),
        len(previous_body.contents),
    )
    for node in [*leading_nodes, *definitions]:
        previous_body.insert(insertion_point, node)
        insertion_point += 1

    generated_html[previous_filename] = str(previous_soup)
    generated_html[html_name] = str(soup)
    return {
        "source": html_name,
        "destination": previous_filename,
        "moved_blocks": len(leading_nodes),
        "moved_footnotes": sorted(movable_keys),
    }


def relocate_leading_page_carryover(
    generated_html: Dict[str, str],
    structure: List[Dict],
) -> List[Dict[str, object]]:
    """Move page-boundary carry-over before the preceding unit's footnotes."""
    ordered = _ordered_markdown_html_entries(structure)
    records: List[Dict[str, object]] = []

    previous_content: Optional[Tuple[str, Path, str]] = None

    for html_name, entry, part_index, source_stem in ordered:
        if part_index != 0 or html_name not in generated_html:
            if html_name in generated_html:
                previous_content = (html_name, Path(html_name), source_stem)
            continue

        if previous_content is None:
            previous_content = (html_name, Path(html_name), source_stem)
            continue

        current_aliases = {html_name, f"{source_stem}.html"}
        current_text_aliases = set(current_aliases)
        loaded = _load_carryover_documents(
            generated_html, html_name, entry, previous_content
        )
        if loaded is None:
            previous_content = (html_name, Path(html_name), source_stem)
            continue
        (
            soup,
            body,
            previous_body,
            target,
            previous_filename,
            previous_stem,
            previous_soup,
        ) = loaded
        leading_nodes, movable_keys = _collect_leading_carryover(
            soup, body, target, previous_soup, current_aliases
        )
        if not leading_nodes:
            previous_content = (html_name, Path(html_name), source_stem)
            continue

        current_stems = {source_stem, Path(html_name).stem}
        record = _apply_leading_carryover(
            generated_html,
            html_name,
            soup,
            previous_body,
            previous_filename,
            previous_stem,
            previous_soup,
            leading_nodes,
            movable_keys,
            current_aliases,
            current_text_aliases,
            current_stems,
        )
        records.append(record)
        logger.info(
            f"Moved {record['moved_blocks']} page-boundary block(s) from "
            f"{html_name} to {previous_filename}; "
            f"moved footnotes: {record['moved_footnotes'] or 'none'}"
        )
        previous_content = (html_name, Path(html_name), source_stem)

    return records


def _relocate_expected_footnote_references(
    expected_references: List[Dict[str, object]],
    relocation_records: List[Dict[str, object]],
) -> List[Dict[str, object]]:
    """Project source reference expectations through XHTML carry-over moves."""
    projected = [dict(reference) for reference in expected_references]
    for record in relocation_records:
        source_file = str(record.get("source", ""))
        destination = str(record.get("destination", ""))
        destination_stem = Path(destination).stem
        moved_keys = {str(key) for key in record.get("moved_footnotes", [])}
        for reference in projected:
            if (
                str(reference.get("source_file", "")) != source_file
                or str(reference.get("key", "")) not in moved_keys
            ):
                continue
            source_chapter = str(reference.get("source_chapter", ""))
            reference_id = str(reference.get("reference_id", ""))
            prefix = f"fnref-{source_chapter}-"
            if reference_id.startswith(prefix):
                reference["reference_id"] = (
                    f"fnref-{destination_stem}-{reference_id[len(prefix):]}"
                )
            if str(reference.get("target_file", "")) == source_file:
                reference["target_file"] = destination
            reference["source_file"] = destination
    return projected
