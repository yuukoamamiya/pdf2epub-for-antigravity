"""Project current TOC scopes over transformed Markdown before any apply writes."""
from __future__ import annotations

from collections import Counter
from pathlib import Path
from typing import Any, Mapping, Sequence

from ..epub.endnote_build_validation import has_notes_chapter
from ..epub.footnotes.manager import FootnoteManager


def _structure(chapters, records):
    by_path = {}
    for record in records:
        path = record.get("index_path")
        if not isinstance(path, list) or not path or not all(type(i) is int for i in path):
            return []
        by_path.setdefault(tuple(path), []).append(record["name"])

    def visit(nodes, path):
        entries = []
        for position, node in enumerate(nodes, 1):
            current = (*path, position)
            entries.append({
                "unit_id": "chapter_" + ".".join(map(str, current)),
                "part_files": by_path.pop(current, []),
                "type": node.get("type"),
                "children": visit(node.get("children") or [], current),
            })
        return entries

    structure = visit(chapters, ())
    return [] if by_path else structure


def preflight_boundary_links(
    root: Path, texts: Mapping[str, str], records: Sequence[Mapping[str, Any]],
    toc: Mapping[str, Any] | None,
) -> tuple[list[str], list[dict]]:
    """Block unresolved references only with a complete structural projection.

    A removed reference is a stale hint, not a missing definition. Conversely a
    stale target may be valid in a new multipart or centralized note scope.
    Query the builder's actual occurrence mapping before reporting a failure.
    """
    if not (root / "footnote_boundary_bindings.json").is_file() or not isinstance(toc, Mapping):
        return [], []
    chapters = toc.get("chapters")
    if not isinstance(chapters, list) or not chapters:
        return [], []
    structure = _structure(chapters, records)
    if not structure or set(texts) != {row["name"] for row in records}:
        return [], []
    manager = FootnoteManager(
        root / "ocr_markdown", auto_global=has_notes_chapter(chapters),
        epub_structure=structure, source_texts=texts,
    )
    if set(manager.content_index.sources) != {Path(name).stem for name in texts}:
        return [], []
    errors = []
    diagnostics = []
    for row in manager.boundary_resolutions:
        candidates = Counter(note.chapter + ".md" for note in manager.definitions.get(row.key, []))
        status = row.status
        if status != "removed_reference":
            html = manager.get_footnote_html(row.key, row.source, occurrence_in_file=row.occurrence)
            if not html or 'href="' not in html:
                errors.append(
                    f"unresolved boundary footnote: file={row.source}.md key={row.key} "
                    f"occurrence={row.occurrence} expected={row.destination}.md "
                    f"state={status} candidate_targets={dict(candidates)}"
                )
            elif status not in {"active", "local_definition"}:
                status = "resolved_by_structure"
        diagnostics.append({
            "reference_file": row.source + ".md", "key": row.key,
            "reference_occurrence_in_file": row.occurrence,
            "definition_file": row.destination + ".md", "status": status,
            "candidate_targets": dict(candidates),
        })
    return errors, diagnostics
