"""Exact source-range checks for reviewed headings and layout insertions."""
from __future__ import annotations

import re
from typing import Any, Iterable, Mapping, Sequence

from ..toc_model import compose_numbered_title, normalize_toc_quotes, normalize_toc_source_label

_ATX_HEADING = re.compile(r"^\s{0,3}(#{1,6})[ \t]+(?=\S)")


def atx_heading_level(line: str) -> int | None:
    """Return the Markdown ATX heading level of a source line, if any.

    The OCR Markdown records a line as a heading by emitting an ATX marker.
    That marker is evidence the reviewer must see; it is never proof that the
    line belongs in the book's navigation tree.
    """
    match = _ATX_HEADING.match(str(line or ""))
    return len(match.group(1)) if match else None


def heading_label_matches(source: str, title: str, numbering_label: str | None = None) -> bool:
    """Compare a Markdown source label with a literal title, with optional reviewed numbering."""
    label = normalize_toc_quotes(normalize_toc_source_label(source, markdown_source=True))
    targets = [title]
    if numbering_label:
        targets.append(compose_numbered_title(title, numbering_label))
    return bool(label) and any(
        label == normalize_toc_quotes(normalize_toc_source_label(target, markdown_source=False))
        for target in targets
    )


def _fields(node: Any) -> Mapping[str, Any]:
    return node if isinstance(node, Mapping) else getattr(node, "__dict__", {})


def shared_heading_anchor(parent: Mapping[str, Any], child: Mapping[str, Any]) -> bool:
    """Only a reviewed insertion before its first child's bound range can use the same row."""
    children = parent.get("children")
    if not isinstance(children, list) or not children or _fields(children[0]) is not child:
        return False
    insertion = parent.get("boundary_info") or {}
    binding = child.get("boundary_info") or {}
    if not isinstance(insertion, dict) or not isinstance(binding, dict):
        return False
    checked = insertion.get("heading_checked_range")
    line = insertion.get("start_line")
    return (
        parent.get("binding_mode", "visible") == child.get("binding_mode", "visible") == "visible"
        and parent.get("start_page") == child.get("start_page")
        and insertion.get("heading_action") == "insert"
        and bool(parent.get("node_id")) and insertion.get("heading_evidence_id") == parent["node_id"]
        and binding.get("heading_action") == "bind" and type(line) is int
        and line == binding.get("start_line") and type(binding.get("heading_end_line")) is int
        and line < binding["heading_end_line"]
        and isinstance(checked, dict) and type(checked.get("start_line")) is int
        and type(checked.get("end_line")) is int and 1 <= checked["start_line"] <= line < checked["end_line"]
    )


def heading_range_errors(nodes: Iterable[Any]) -> list[str]:
    """Check flattened reviewed nodes. Insertions occupy a point before a source row."""
    by_page: dict[int, list[tuple[int, int, Mapping[str, Any]]]] = {}
    for raw in nodes:
        node = _fields(raw)
        if node.get("binding_mode", "visible") != "visible" or not node.get("node_id"):
            continue
        page = node.get("start_page")
        boundary = node.get("boundary_info")
        if type(page) is not int or not isinstance(boundary, dict):
            continue
        start = boundary.get("start_line")
        end = start if boundary.get("heading_action") == "insert" else boundary.get("heading_end_line")
        if type(start) is int and type(end) is int:
            by_page.setdefault(page, []).append((start, end, node))
    errors = []
    for page, ranges in by_page.items():
        ranges.sort(key=lambda item: item[:2])
        for i, (start, end, node) in enumerate(ranges):
            for position in range(i + 1, len(ranges)):
                other_start, _, other = ranges[position]
                if other_start != start and other_start >= end:
                    break
                if not shared_heading_anchor(node, other):
                    errors.append(
                        f"reviewed heading source ranges overlap for TOC nodes {node['node_id']} "
                        f"and {other['node_id']} on page {page} at line {other_start}"
                    )
    return errors


def source_range_matches_title(
    lines: Sequence[str], start_line: int, end_line: int, title: str, *,
    anchor_line: int | None = None, numbering_label: str | None = None,
) -> bool:
    """Check an exact ATX heading sequence at a 1-based source anchor.

    Context in the checked range never authorizes a match elsewhere. Only the
    contiguous heading block beginning at ``anchor_line`` can prove that an
    insertion would duplicate a source heading.
    """
    if type(start_line) is not int or type(end_line) is not int or start_line < 1 or end_line <= start_line:
        return False
    anchor = start_line if anchor_line is None else anchor_line
    if not start_line <= anchor <= end_line:
        return False
    region = list(lines[anchor - 1:end_line - 1])
    if not title:
        return False
    visible: list[str] = []
    for line in region:
        if not line.strip():
            continue
        is_heading = bool(
            re.match(r"^\s*#{1,6}\s+", line)
            or re.match(r"^\s*(?:\*\*?[^*]+\*\*?|__?[^_]+__?|<(?:em|i)\b)", line, re.I)
            or re.match(r"^\s*(?:chapter|part|book|volume|section)\s+", line, re.I)
        )
        if not is_heading:
            # A plain title can only prove duplication at the first nonblank
            # line anchored for this insertion. Later text in the checked
            # window is context, not an alternate search location.
            if not visible and heading_label_matches(line, title, numbering_label):
                return True
            break
        visible.append(re.sub(r"^\s*#{1,6}\s*", "", line).strip())
        if heading_label_matches(" ".join(visible), title, numbering_label):
            return True
    return False
