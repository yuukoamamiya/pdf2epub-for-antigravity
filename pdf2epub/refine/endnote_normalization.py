"""Normalize centralized endnotes into Markdown footnote syntax.

Page-footnote detection deliberately excludes typed ``notes`` units.  This
module handles the other side of that boundary: definitions in a ``notes``
unit and matching superscript references in ordinary units.  It is
deterministic and only operates on a derived Markdown stage; source OCR is
never modified.

When the same printed note number restarts in several chapters, a scope
directory (``endnote_scopes``) assigns each definition and reference to its
chapter before keys are rewritten to globally unique ``fnc-...`` keys.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections import Counter, defaultdict
from typing import Any, Iterator, Mapping, NamedTuple, Optional

from ..endnote_patterns import MARKDOWN_REF_RE as _MARKDOWN_REF_RE
from .endnote_decisions import (
    EndnoteNormalizationError,
    _decision_digest,
    _definition_decision_errors,
    _definition_decision_map,
    _expand_reviewed_inline_definitions,
    _remap_inline_scope_directory,
)
from .endnote_embedded import (
    _definition_line,
    _normalize_embedded_chapter_notes,
    _scan_embedded_note_segments,
)
from .endnote_references import (
    _apply_double_numbering,
    _definitions_by_scope,
    _raw_body_keys,
    _replace_body_markers,
    _replace_scoped_references,
    _resolve_inherited_scope_refs,
    _scope_ref_map,
    _scope_summary,
    _scoped_keys,
)
from .endnote_review import inline_endnote_candidates
from .endnote_scopes import markdown_fence_mask, scope_for_line
from .endnote_validation import validate_normalized_endnotes as validate_normalized_endnotes
from .normalize import normalize_decision_file as _normalized_decision_file

_MD_DEF_PREFIX_RE = re.compile(r"^\[\^[^]]+\]:")


def _is_notes_heading(
    lines: list[str],
    index: int,
    *,
    scopes: Optional[Mapping[str, Any]] = None,
    name: Optional[str] = None,
) -> bool:
    """Recognize Markdown headings and headings explicitly found by scope review."""
    line = lines[index]
    if re.match(r"^[ \t]{0,3}#{1,6}\s+\S", line):
        return True
    if scopes is None or name is None:
        return False
    line_number = index + 1
    if any(
        str(item.get("file")) == name and int(item.get("line", -1)) == line_number
        for item in scopes.get("unmatched_notes_headings", []) or []
    ):
        return True
    spans = (scopes.get("notes_spans", {}) or {}).get(name, [])
    return any(
        int(span.get("start_line", -1)) == line_number
        for span in spans
        if isinstance(span, Mapping)
    )


def _definition_continuations(
    lines: list[str],
    fenced_lines: list[bool],
    start: int,
    end: int,
    *,
    name: str,
    scopes: Optional[Mapping[str, Any]],
    scope_key: Optional[str],
) -> list[int]:
    """Collect note continuation blocks without crossing a heading or scope.

    In typed Notes units, unindented text after a blank line is part of the
    current note until another definition or standalone heading starts. The
    returned source lines are later indented as Markdown footnote content.
    """
    continuation_indexes: list[int] = []
    for index in range(start + 1, end):
        line = lines[index]
        if not fenced_lines[index] and _is_notes_heading(
            lines, index, scopes=scopes, name=name
        ):
            break
        if scopes is not None and scope_key is not None:
            line_scope = scope_for_line(scopes, name, index + 1)
            if line_scope != scope_key:
                break
        if line.strip():
            continuation_indexes.append(index)
    return continuation_indexes


def _next_definition_line(
    lines: list[str],
    fenced_lines: list[bool],
    start: int,
    body_keys: set[str],
    *,
    name: str,
    decisions: Mapping[tuple[str, int], str],
    scopes: Optional[Mapping[str, Any]],
) -> int:
    """Find the next typed endnote boundary after a definition marker."""
    for index in range(start + 1, len(lines)):
        if fenced_lines[index]:
            continue
        if _is_notes_heading(lines, index, scopes=scopes, name=name):
            return index
        previous_blank = index == 0 or not lines[index - 1].strip()
        if _definition_line(
            lines[index], body_keys=body_keys, previous_line_blank=previous_blank
        ) is not None and decisions.get((_normalized_decision_file(name), index + 1)) != "continuation":
            return index
    return len(lines)


def _empty_report(status: str, note_files: set[str]) -> dict[str, Any]:
    return {
        "status": status,
        "valid": True,
        "source_files": sorted(note_files),
        "definition_keys": [],
        "definition_count": 0,
        "normalized_definition_count": 0,
        "converted_reference_count": 0,
        "reference_counts": {},
        "orphan_definition_keys": [],
        "scope_mode": "global",
        "scope_count": 0,
        "scopes": [],
        "scoped_keys": [],
        "double_numbered_definition_count": 0,
        "duplicate_definition_occurrences": [],
        "orphan_scoped_definitions": [],
        "inherited_reference_scopes": [],
        "endnote_definition_decisions_sha256": None,
        "errors": [],
    }


def _note_file_order(
    scopes: Mapping[str, Any],
    note_files: set[str],
    source_texts: Mapping[str, str],
) -> list[str]:
    ordered: list[str] = []
    for name in scopes.get("notes_files", []) or []:
        if name in note_files and name not in ordered:
            ordered.append(name)
    for name in sorted(note_files):
        if name not in ordered:
            ordered.append(name)
    return ordered


class _NumberedBlock(NamedTuple):
    """One numbered endnote definition line and its continuation lines."""

    file: str
    line_number: int
    line_index: int
    key: str
    content: str
    kind: str
    continuation_lines: list[int]
    scope_key: Optional[str]


def _iter_numbered_blocks(
    source_texts: Mapping[str, str],
    file_order: list[str],
    *,
    body_keys: set[str],
    decisions: Mapping[tuple[str, int], str],
    scopes: Optional[Mapping[str, Any]],
    errors: list[str],
) -> Iterator[_NumberedBlock]:
    """Yield numbered definition blocks shared by scoped and legacy modes."""
    for name in file_order:
        lines = source_texts[name].splitlines()
        fenced_lines = markdown_fence_mask(lines)
        for line_index, line in enumerate(lines):
            if fenced_lines[line_index]:
                continue
            line_number = line_index + 1
            previous_line_blank = line_number == 1 or not lines[line_number - 2].strip()
            previous_line = lines[line_number - 2] if line_number > 1 else None
            parsed = _definition_line(
                line,
                body_keys=body_keys,
                previous_line_blank=previous_line_blank,
            )
            if parsed is None:
                continue
            skip, error = _definition_decision_errors(
                name=name,
                line_number=line_number,
                line=line,
                previous_line=previous_line,
                decisions=decisions,
            )
            if error:
                errors.append(error)
                continue
            if skip:
                continue
            raw_key, content, kind = parsed
            scope_key = scope_for_line(scopes, name, line_number) if scopes is not None else None
            continuation_indexes = _definition_continuations(
                lines,
                fenced_lines,
                line_index,
                _next_definition_line(
                    lines,
                    fenced_lines,
                    line_index,
                    body_keys,
                    name=name,
                    decisions=decisions,
                    scopes=scopes,
                ),
                name=name,
                scopes=scopes,
                scope_key=scope_key,
            )
            yield _NumberedBlock(
                file=name,
                line_number=line_number,
                line_index=line_index,
                key=raw_key,
                content=content,
                kind=kind,
                continuation_lines=continuation_indexes,
                scope_key=scope_key,
            )


def _load_scoped_occurrences(
    source_texts: Mapping[str, str],
    note_files: set[str],
    scopes: Mapping[str, Any],
    *,
    body_keys: set[str],
    decisions: Mapping[tuple[str, int], str],
) -> tuple[list[str], list[dict[str, Any]], list[str]]:
    """Load page-ordered scoped definitions with their continuation lines."""
    file_order = _note_file_order(scopes, note_files, source_texts)
    definition_errors: list[str] = []
    occurrences: list[dict[str, Any]] = []
    for block in _iter_numbered_blocks(
        source_texts,
        file_order,
        body_keys=body_keys,
        decisions=decisions,
        scopes=scopes,
        errors=definition_errors,
    ):
        occurrences.append(
            {
                "file": block.file,
                "line": block.line_number,
                "raw_key": block.key,
                "key": block.key,
                "content": block.content,
                "continuation_lines": block.continuation_lines,
                "kind": block.kind,
                "scope_key": block.scope_key,
                "double_numbered": False,
                "output_key": block.key,
            }
        )
    return file_order, occurrences, definition_errors


def _resolve_scoped_occurrences(
    occurrences: list[dict[str, Any]],
    scopes: Mapping[str, Any],
    file_order: list[str],
) -> dict[str, Any]:
    """Resolve inheritance, double numbering, uniqueness, and output keys."""
    file_order_index = {name: index for index, name in enumerate(file_order)}
    scope_refs = _scope_ref_map(scopes)

    provisional_definitions = _definitions_by_scope(occurrences)
    scope_refs, inherited_scopes, scope_errors = _resolve_inherited_scope_refs(
        scopes, scope_refs, provisional_definitions
    )
    for occurrence in occurrences:
        key, content, double_numbered = _apply_double_numbering(
            key=occurrence["raw_key"],
            content=occurrence["content"],
            scope_key=occurrence["scope_key"],
            ref_keys=scope_refs,
        )
        occurrence["key"] = key
        occurrence["content"] = content
        occurrence["double_numbered"] = double_numbered
        occurrence["output_key"] = key

    definitions_by_scope_key = _definitions_by_scope(occurrences)
    scope_refs, inherited_more, more_errors = _resolve_inherited_scope_refs(
        scopes, scope_refs, definitions_by_scope_key
    )
    inherited_scopes.extend(inherited_more)
    scope_errors.extend(more_errors)
    deduplicated_inherited: list[dict[str, Any]] = []
    seen_inherited: set[tuple[Any, ...]] = set()
    for item in inherited_scopes:
        identity = (
            item.get("reference_scope"),
            item.get("definition_scope"),
            item.get("key"),
        )
        if identity in seen_inherited:
            continue
        seen_inherited.add(identity)
        deduplicated_inherited.append(item)
    inherited_scopes = deduplicated_inherited

    scoped_keys = _scoped_keys(occurrences)
    scope_mode = "per_chapter" if scoped_keys else "global"
    errors: list[str] = list(scope_errors)

    if scoped_keys:
        for occurrence in occurrences:
            if (
                occurrence["key"] in scoped_keys
                and occurrence["scope_key"] is None
            ):
                errors.append(
                    f"endnote key {occurrence['key']} at "
                    f"{occurrence['file']}:{occurrence['line']} has no chapter "
                    "scope; restore the missing chapter heading or fix the TOC"
                )
        for (scope_key, key), definitions in definitions_by_scope_key.items():
            if key not in scoped_keys or scope_key is None:
                continue
            scope = scopes.get("scopes", {}).get(scope_key) or {}
            if not scope.get("body_files"):
                errors.append(
                    f"endnote scope {scope_key} ({scope.get('title', '')}) has "
                    "definitions but no body span; restore the chapter heading "
                    "or fix the TOC"
                )
        for scope_key, by_key in scope_refs.items():
            for key, references in by_key.items():
                if key not in scoped_keys:
                    continue
                definitions = definitions_by_scope_key.get((scope_key, key), [])
                if not definitions:
                    errors.append(
                        f"endnote key {key} is referenced in scope {scope_key} "
                        "but has no definition in that chapter; check the TOC, "
                        "chapter headings, or scope assignment"
                    )
                elif len(definitions) > 1 and len(references) > len(definitions):
                    errors.append(
                        f"endnote key {key} has {len(references)} references but "
                        f"only {len(definitions)} definitions in scope "
                        f"{scope_key}; check the scope assignment"
                    )
    if errors:
        raise EndnoteNormalizationError("; ".join(errors))

    scoped_definitions = sorted(
        occurrences,
        key=lambda item: (file_order_index.get(item["file"], 0), item["line"]),
    )
    for occurrence in scoped_definitions:
        if occurrence["key"] not in scoped_keys:
            occurrence["output_key"] = occurrence["key"]
            continue
        if occurrence["scope_key"] is None:
            occurrence["output_key"] = occurrence["key"]
            continue
        siblings = definitions_by_scope_key[
            (occurrence["scope_key"], occurrence["key"])
        ]
        siblings.sort(key=lambda item: (file_order_index.get(item["file"], 0), item["line"]))
        index = siblings.index(occurrence) + 1
        base = f"fnc-{occurrence['scope_key']}-{occurrence['key']}"
        occurrence["output_key"] = base if index == 1 else f"{base}-o{index}"

    return {
        "file_order_index": file_order_index,
        "scope_refs": scope_refs,
        "definitions_by_scope_key": definitions_by_scope_key,
        "inherited_scopes": inherited_scopes,
        "scoped_keys": scoped_keys,
        "scope_mode": scope_mode,
    }


def _apply_scoped_definition_edits(
    source_texts: Mapping[str, str],
    occurrences: list[dict[str, Any]],
) -> tuple[dict[str, str], int]:
    """Rewrite scoped definition headers and indented continuations into transformed texts."""
    definition_edits: dict[str, dict[int, str]] = defaultdict(dict)
    lines_by_file = {name: text.splitlines() for name, text in source_texts.items()}
    for occurrence in occurrences:
        changed = (
            occurrence["output_key"] != occurrence["raw_key"]
            or occurrence["double_numbered"]
        )
        if occurrence["kind"] == "markdown" and not changed:
            continue
        definition_edits[occurrence["file"]][occurrence["line"]] = (
            f"[^{occurrence['output_key']}]: {occurrence['content']}".rstrip()
        )
        if occurrence["kind"] != "markdown":
            for line_index in occurrence["continuation_lines"]:
                line = lines_by_file[occurrence["file"]][line_index]
                definition_edits[occurrence["file"]][line_index + 1] = f"    {line}"

    transformed = dict(source_texts)
    normalized_definition_count = 0
    for name, edits in definition_edits.items():
        lines = transformed[name].splitlines()
        for line_number, replacement in edits.items():
            lines[line_number - 1] = replacement
            if _MD_DEF_PREFIX_RE.match(replacement):
                normalized_definition_count += 1
        trailing_newline = transformed[name].endswith(("\n", "\r"))
        transformed[name] = "\n".join(lines) + ("\n" if trailing_newline else "")
    return transformed, normalized_definition_count


def _collect_note_file_parent_body_files(
    scopes_map: Mapping[str, Any],
) -> dict[str, set[str]]:
    """Map nested notes files to the body files under their owning parent chapter."""
    note_file_parent_body_files: dict[str, set[str]] = {}
    for scope_info in scopes_map.values():
        if str(scope_info.get("unit_type") or "").strip().lower() != "notes":
            continue
        note_idx = tuple(scope_info.get("index_path") or ())
        if len(note_idx) < 2:
            continue
        parent_prefix = note_idx[:-1]
        sibling_bodies: set[str] = set()
        for candidate_scope in scopes_map.values():
            cand_idx = tuple(candidate_scope.get("index_path") or ())
            if len(cand_idx) >= len(parent_prefix) and cand_idx[: len(parent_prefix)] == parent_prefix:
                sibling_bodies.update(str(f) for f in (candidate_scope.get("body_files") or []))
        if sibling_bodies:
            for nf in (scope_info.get("unit_files") or scope_info.get("notes_files") or []):
                note_file_parent_body_files.setdefault(str(nf), set()).update(sibling_bodies)
    return note_file_parent_body_files


def _replace_unscoped_body_references(
    transformed: dict[str, str],
    note_files: set[str],
    excluded: set[str],
    occurrences: list[dict[str, Any]],
    scopes: Mapping[str, Any],
    state: Mapping[str, Any],
) -> int:
    """Replace non-scoped plain markers across permitted body files and return conversion count."""
    scoped_keys = state["scoped_keys"]
    inherited_scopes = state["inherited_scopes"]
    scopes_map = scopes.get("scopes") or {}
    note_file_parent_body_files = _collect_note_file_parent_body_files(scopes_map)

    unscoped_plain_keys = {
        occurrence["output_key"]
        for occurrence in occurrences
        if occurrence["key"] not in scoped_keys
        and not occurrence.get("scope_key")
        and str(occurrence.get("file") or "") not in note_file_parent_body_files
    }
    scoped_plain_keys_by_file: dict[str, set[str]] = defaultdict(set)
    inherited_ref_scopes_by_def: dict[tuple[str, str], set[str]] = defaultdict(set)
    for item in inherited_scopes:
        def_scope = item.get("definition_scope")
        ref_scope = item.get("reference_scope")
        key = item.get("key")
        if def_scope and ref_scope and key:
            inherited_ref_scopes_by_def[(str(def_scope), str(key))].add(str(ref_scope))

    for occurrence in occurrences:
        if occurrence["key"] in scoped_keys:
            continue
        scope_key = occurrence.get("scope_key")
        if not scope_key:
            sibling_bodies = note_file_parent_body_files.get(str(occurrence.get("file") or ""))
            if sibling_bodies:
                for body_file in sibling_bodies:
                    scoped_plain_keys_by_file[body_file].add(occurrence["output_key"])
            continue
        target_scopes = {str(scope_key)} | inherited_ref_scopes_by_def.get(
            (str(scope_key), str(occurrence["key"])), set()
        )
        matched_any_file = False
        for target_scope in target_scopes:
            for body_file in (scopes_map.get(target_scope) or {}).get("body_files") or []:
                scoped_plain_keys_by_file[str(body_file)].add(occurrence["output_key"])
                matched_any_file = True
        if not matched_any_file:
            unscoped_plain_keys.add(occurrence["output_key"])

    converted_count = 0
    for name, text in list(transformed.items()):
        if name in note_files or name in excluded:
            continue
        allowed_plain_keys = unscoped_plain_keys | scoped_plain_keys_by_file.get(name, set())
        if not allowed_plain_keys:
            continue
        updated, converted = _replace_body_markers(text, allowed_plain_keys)
        transformed[name] = updated
        converted_count += converted
    return converted_count


def _collect_scoped_definition_anomalies(
    definitions_by_scope_key: Mapping[tuple[Any, str], list[dict[str, Any]]],
    scope_refs: Mapping[str, Mapping[str, list[dict[str, Any]]]],
    scoped_keys: set[str],
    file_order_index: Mapping[str, int],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Collect duplicate and orphan scoped definition records in reading order."""
    duplicate_occurrences = []
    orphan_scoped = []
    ref_counts_by_scope_key = {
        (scope_key, key): len(references)
        for scope_key, by_key in scope_refs.items()
        for key, references in by_key.items()
    }
    for (scope_key, key), definitions in definitions_by_scope_key.items():
        if key not in scoped_keys or scope_key is None:
            continue
        definitions.sort(
            key=lambda item: (file_order_index.get(item["file"], 0), item["line"])
        )
        if len(definitions) > 1:
            duplicate_occurrences.append(
                {
                    "scope_key": scope_key,
                    "key": key,
                    "occurrences": [
                        {"file": item["file"], "line": item["line"]}
                        for item in definitions
                    ],
                    "output_keys": [item["output_key"] for item in definitions],
                }
            )
        reference_count = ref_counts_by_scope_key.get((scope_key, key), 0)
        for item in definitions[reference_count:]:
            orphan_scoped.append(
                {
                    "scope_key": scope_key,
                    "key": key,
                    "output_key": item["output_key"],
                    "file": item["file"],
                    "line": item["line"],
                }
            )
    return duplicate_occurrences, orphan_scoped


def _apply_scoped_normalization(
    source_texts: Mapping[str, str],
    note_files: set[str],
    occurrences: list[dict[str, Any]],
    scopes: Mapping[str, Any],
    state: Mapping[str, Any],
    decisions: Mapping[tuple[str, int], str],
    *,
    excluded_body_files: Optional[set[str]] = None,
) -> tuple[dict[str, str], dict[str, Any]]:
    """Rewrite scoped definitions and references, then build the report."""
    file_order_index = state["file_order_index"]
    scope_refs = state["scope_refs"]
    definitions_by_scope_key = state["definitions_by_scope_key"]
    inherited_scopes = state["inherited_scopes"]
    scoped_keys = state["scoped_keys"]
    scope_mode = state["scope_mode"]

    transformed, normalized_definition_count = _apply_scoped_definition_edits(
        source_texts, occurrences
    )
    converted_reference_count, ref_errors = _replace_scoped_references(
        transformed,
        scope_refs=scope_refs,
        scoped_keys=scoped_keys,
        definitions_by_scope_key={
            key: sorted(
                value,
                key=lambda item: (
                    file_order_index.get(item["file"], 0),
                    item["line"],
                ),
            )
            for key, value in definitions_by_scope_key.items()
        },
    )
    if ref_errors:
        raise EndnoteNormalizationError("; ".join(ref_errors))

    excluded = excluded_body_files or set()
    converted_reference_count += _replace_unscoped_body_references(
        transformed, note_files, excluded, occurrences, scopes, state
    )

    reference_counts: Counter[str] = Counter()
    for name, text in transformed.items():
        if name in note_files or name in excluded:
            continue
        reference_counts.update(
            match.group("key") for match in _MARKDOWN_REF_RE.finditer(text)
        )

    output_keys = {occurrence["output_key"] for occurrence in occurrences}
    orphan_keys = sorted(
        key for key in output_keys if reference_counts.get(key, 0) == 0
    )
    duplicate_occurrences, orphan_scoped = _collect_scoped_definition_anomalies(
        definitions_by_scope_key, scope_refs, scoped_keys, file_order_index
    )

    return transformed, {
        "status": "validated",
        "valid": True,
        "source_files": list(file_order_index),
        "definition_keys": sorted(output_keys),
        "definition_count": len(output_keys),
        "normalized_definition_count": normalized_definition_count,
        "converted_reference_count": converted_reference_count,
        "reference_counts": dict(sorted(reference_counts.items())),
        "orphan_definition_keys": orphan_keys,
        "scope_mode": scope_mode,
        "scope_count": len(scopes.get("scopes", {})),
        "scopes": _scope_summary(scopes, occurrences),
        "scoped_keys": sorted(scoped_keys),
        "double_numbered_definition_count": sum(
            1 for occurrence in occurrences if occurrence["double_numbered"]
        ),
        "duplicate_definition_occurrences": duplicate_occurrences,
        "orphan_scoped_definitions": orphan_scoped,
        "inherited_reference_scopes": inherited_scopes,
        "endnote_definition_decisions_sha256": _decision_digest(decisions),
        "errors": [],
    }


def _normalize_scoped(
    source_texts: Mapping[str, str],
    note_files: set[str],
    scopes: Mapping[str, Any],
    *,
    body_keys: set[str],
    definition_decisions: Optional[Mapping[tuple[str, int], str]] = None,
    excluded_body_files: Optional[set[str]] = None,
) -> tuple[dict[str, str], dict[str, Any]]:
    decisions = dict(definition_decisions or {})
    file_order, occurrences, definition_errors = _load_scoped_occurrences(
        source_texts,
        note_files,
        scopes,
        body_keys=body_keys,
        decisions=decisions,
    )
    if definition_errors:
        raise EndnoteNormalizationError("; ".join(definition_errors))

    if not occurrences:
        report = _empty_report("no_definitions", note_files)
        report["scope_mode"] = "global"
        report["scope_count"] = len(scopes.get("scopes", {}))
        report["scopes"] = _scope_summary(scopes, occurrences)
        report["endnote_definition_decisions_sha256"] = _decision_digest(decisions)
        return dict(source_texts), report

    state = _resolve_scoped_occurrences(occurrences, scopes, file_order)
    return _apply_scoped_normalization(
        source_texts,
        note_files,
        occurrences,
        scopes,
        state,
        decisions,
        excluded_body_files=excluded_body_files,
    )


def _load_legacy_blocks(
    source_texts: Mapping[str, str],
    note_files: set[str],
    *,
    body_keys: set[str],
    decisions: Mapping[tuple[str, int], str],
) -> tuple[list[_NumberedBlock], list[str]]:
    errors: list[str] = []
    blocks = list(
        _iter_numbered_blocks(
            source_texts,
            sorted(note_files),
            body_keys=body_keys,
            decisions=decisions,
            scopes=None,
            errors=errors,
        )
    )
    return blocks, errors


def _resolve_legacy_definitions(
    source_texts: Mapping[str, str],
    blocks: list[_NumberedBlock],
) -> tuple[
    dict[str, tuple[str, int, str]],
    dict[str, dict[int, str]],
    list[str],
]:
    definitions: dict[str, tuple[str, int, str]] = {}
    definition_edits: dict[str, dict[int, str]] = {}
    errors: list[str] = []
    for block in blocks:
        if block.key in definitions:
            previous_name, previous_line, _ = definitions[block.key]
            errors.append(
                f"duplicate centralized endnote key {block.key}: "
                f"{previous_name}:{previous_line} and {block.file}:{block.line_number}"
            )
            continue
        definitions[block.key] = (block.file, block.line_number, block.kind)
        if block.kind == "markdown":
            continue
        edits = definition_edits.setdefault(block.file, {})
        edits[block.line_number] = f"[^{block.key}]: {block.content}".rstrip()
        lines = source_texts[block.file].splitlines()
        for continuation_index in block.continuation_lines:
            edits[continuation_index + 1] = f"    {lines[continuation_index]}"
    return definitions, definition_edits, errors


def _apply_legacy_normalization(
    source_texts: Mapping[str, str],
    note_files: set[str],
    definitions: Mapping[str, tuple[str, int, str]],
    definition_edits: Mapping[str, Mapping[int, str]],
    decisions: Mapping[tuple[str, int], str],
    *,
    excluded_body_files: Optional[set[str]] = None,
) -> tuple[dict[str, str], dict[str, Any]]:
    definition_keys = set(definitions)
    transformed = dict(source_texts)
    normalized_definition_count = 0
    for name, edits in definition_edits.items():
        lines = transformed[name].splitlines()
        for line_number, replacement in edits.items():
            lines[line_number - 1] = replacement
            if re.match(r"^\[\^[^]]+\]:", replacement):
                normalized_definition_count += 1
        trailing_newline = transformed[name].endswith(("\n", "\r"))
        transformed[name] = "\n".join(lines) + ("\n" if trailing_newline else "")

    excluded = excluded_body_files or set()
    converted_reference_count = 0
    reference_counts: Counter[str] = Counter()
    for name, text in list(transformed.items()):
        if name in note_files:
            continue
        if name not in excluded:
            updated, converted = _replace_body_markers(text, definition_keys)
            transformed[name] = updated
            converted_reference_count += converted
        else:
            updated = text
        reference_counts.update(
            match.group("key") for match in _MARKDOWN_REF_RE.finditer(updated)
        )

    orphan_definition_keys = sorted(
        key for key in definition_keys if reference_counts.get(key, 0) == 0
    )
    report = _empty_report("validated", note_files)
    report.update(
        {
            "definition_keys": sorted(definition_keys),
            "definition_count": len(definition_keys),
            "normalized_definition_count": normalized_definition_count,
            "converted_reference_count": converted_reference_count,
            "reference_counts": dict(sorted(reference_counts.items())),
            "orphan_definition_keys": orphan_definition_keys,
            "endnote_definition_decisions_sha256": _decision_digest(decisions),
        }
    )
    return transformed, report


def _normalize_legacy(
    source_texts: Mapping[str, str],
    note_files: set[str],
    *,
    definition_decisions: Optional[Mapping[tuple[str, int], str]] = None,
    excluded_body_files: Optional[set[str]] = None,
) -> tuple[dict[str, str], dict[str, Any]]:
    body_keys = _raw_body_keys(
        source_texts, note_files, excluded_body_files=excluded_body_files
    )
    decisions = dict(definition_decisions or {})
    blocks, block_errors = _load_legacy_blocks(
        source_texts,
        note_files,
        body_keys=body_keys,
        decisions=decisions,
    )
    definitions, definition_edits, definition_errors = _resolve_legacy_definitions(
        source_texts, blocks
    )
    errors = block_errors + definition_errors
    if errors:
        raise EndnoteNormalizationError("; ".join(errors))

    if not definitions:
        report = _empty_report("no_definitions", note_files)
        report["endnote_definition_decisions_sha256"] = _decision_digest(decisions)
        return dict(source_texts), report

    return _apply_legacy_normalization(
        source_texts,
        note_files,
        definitions,
        definition_edits,
        decisions,
        excluded_body_files=excluded_body_files,
    )


def normalize_endnotes(
    source_texts: Mapping[str, str],
    file_roles: Mapping[str, str],
    *,
    scopes: Optional[Mapping[str, Any]] = None,
    definition_decisions: Any = None,
) -> tuple[dict[str, str], dict[str, Any]]:
    """Normalize definitions from ``notes`` files and matching body markers.

    Without a scope directory the historical global behavior is preserved.
    With scopes, only printed keys that restart across chapters are rewritten;
    all other keys keep their original numeric form.  Numbered punctuation
    definitions with an unclear preceding boundary require a reviewed
    ``definition``/``continuation`` decision and otherwise fail closed.
    """
    note_files = {
        str(name)
        for name, role in file_roles.items()
        if str(role).strip().lower() == "notes" and str(name) in source_texts
    }
    scanned_data = _scan_embedded_note_segments(source_texts, file_roles)
    embedded_chapter_files = scanned_data[2]
    if not note_files:
        return _normalize_embedded_chapter_notes(
            source_texts,
            file_roles,
            _empty_report("not_applicable", note_files),
            scanned_data=scanned_data,
        )
    inline_decisions = definition_decisions.get("decisions", []) if isinstance(definition_decisions, Mapping) else definition_decisions
    supplied_inline: dict[tuple[str, int, int], Mapping[str, Any]] = {}
    if isinstance(inline_decisions, (list, tuple)):
        for item in inline_decisions:
            if isinstance(item, Mapping) and item.get("kind") == "inline":
                try:
                    if any(isinstance(item.get(field), bool) or not isinstance(item.get(field), int) for field in ("line", "column")):
                        raise EndnoteNormalizationError("inline endnote line and column must be exact integers")
                    identity = (_normalized_decision_file(item["file"]), item["line"], item["column"])
                except EndnoteNormalizationError:
                    raise
                except (KeyError, TypeError, ValueError) as exc:
                    raise EndnoteNormalizationError("inline endnote decision is missing an exact file/line/column identity") from exc
                if identity in supplied_inline:
                    raise EndnoteNormalizationError(f"duplicate inline endnote decision at {identity[0]}:{identity[1]}:{identity[2]}")
                supplied_inline[identity] = item
    discovered: dict[tuple[str, int, int], str] = {}
    for name in note_files:
        source_lines = source_texts[name].splitlines()
        source_fenced = markdown_fence_mask(source_lines)
        for line_number, line in enumerate(source_lines, 1):
            if source_fenced[line_number - 1] or _definition_line(line, body_keys=set(), previous_line_blank=True) is None:
                continue
            for candidate in inline_endnote_candidates(line, line_number):
                identity = (name, line_number, int(candidate["column"]))
                discovered[identity] = str(candidate["key"])
                decision = supplied_inline.get(identity)
                if decision is None:
                    raise EndnoteNormalizationError(
                        f"unreviewed inline endnote boundary at {name}:{line_number}:{candidate['column']}"
                    )
                if str(decision.get("key") or "") != str(candidate["key"]):
                    raise EndnoteNormalizationError(f"inline endnote key mismatch at {name}:{line_number}:{candidate['column']}")
                if str(decision.get("role") or "").lower() not in {"definition", "continuation"}:
                    raise EndnoteNormalizationError(f"inline endnote decision is unresolved at {name}:{line_number}:{candidate['column']}")
    extra_inline = sorted(set(supplied_inline) - set(discovered))
    if extra_inline:
        item = extra_inline[0]
        raise EndnoteNormalizationError(f"stale inline endnote decision at {item[0]}:{item[1]}:{item[2]}")
    expanded_texts, decision_source, origins, virtual_inline_lines = _expand_reviewed_inline_definitions(
        source_texts, definition_decisions
    )
    if origins:
        scopes = _remap_inline_scope_directory(scopes, origins)
    decisions = _definition_decision_map(decision_source)
    if origins and decisions:
        remapped = {}
        for (name, line_number), role in decisions.items():
            origin = origins.get(name, {})
            virtual = next((v for v, original in origin.items() if original == line_number), line_number)
            remapped[(name, virtual)] = role
        decisions = remapped
    if virtual_inline_lines:
        values = decision_source.get("decisions", []) if isinstance(decision_source, Mapping) else decision_source
        if isinstance(values, (list, tuple)):
            for item in values:
                if not isinstance(item, Mapping) or item.get("kind") != "inline" or item.get("role") != "definition":
                    continue
                try:
                    identity = (_normalized_decision_file(item["file"]), item["line"], item["column"])
                    virtual_line = virtual_inline_lines.get(identity[0], {}).get(identity)
                    if virtual_line is not None:
                        decisions[(identity[0], virtual_line)] = "definition"
                except (KeyError, TypeError):
                    continue
    source_texts = expanded_texts
    if scopes is None:
        transformed, report = _normalize_legacy(
            source_texts,
            note_files,
            definition_decisions=decisions,
            excluded_body_files=embedded_chapter_files,
        )
    else:
        body_keys = _raw_body_keys(
            source_texts, note_files, excluded_body_files=embedded_chapter_files
        )
        transformed, report = _normalize_scoped(
            source_texts,
            note_files,
            scopes,
            body_keys=body_keys,
            definition_decisions=decisions,
            excluded_body_files=embedded_chapter_files,
        )
    inline_records = [
        {
            "file": _normalized_decision_file(item.get("file")),
            "line": item.get("line"), "column": item.get("column"),
            "key": item.get("key"), "role": str(item.get("role") or "").lower(),
        }
        for item in (inline_decisions or [])
        if isinstance(item, Mapping) and item.get("kind") == "inline"
    ] if isinstance(inline_decisions, (list, tuple)) else []
    if inline_records:
        report["endnote_inline_definition_decisions_sha256"] = hashlib.sha256(
            json.dumps(sorted(inline_records, key=lambda item: (item["file"], item["line"], item["column"])), sort_keys=True).encode("utf-8")
        ).hexdigest()
    return _normalize_embedded_chapter_notes(
        transformed, file_roles, report, scanned_data=scanned_data
    )


__all__ = [
    "EndnoteNormalizationError",
    "normalize_endnotes",
    "validate_normalized_endnotes",
]
