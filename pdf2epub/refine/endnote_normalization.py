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
import html
import json
import re
from collections import Counter, defaultdict
from typing import Any, Iterator, Mapping, NamedTuple, Optional

from ..footnote_normalization import (
    _NOTE_HEADING_RE,
    _is_math_or_formula_superscript,
    endnote_definition_keys,
)
from ..footnote_keys import key_from_printed_marker
from .endnote_review import (
    NUMBERED_PUNCT_DEF_RE as _NUMBERED_PUNCT_DEF_RE,
    _inside_inline_code_or_math,
    inline_endnote_candidates,
    is_ambiguous_definition_line,
)
from .endnote_scopes import markdown_fence_mask, scope_for_line, scope_report
from ..endnote_patterns import (
    MARKDOWN_REF_RE as _MARKDOWN_REF_RE,
    UNICODE_DIGITS as _UNICODE_DIGITS,
    UNICODE_SUP_RE as _UNICODE_SUP_RE,
)
from pdf2epub.workflow_contracts import posix_path
from .normalize import normalize_decision_file as _normalized_decision_file


_KEY = r"[A-Za-z0-9_-]+"
_MARKDOWN_DEF_RE = re.compile(
    rf"^[ \t]*\[\^(?P<key>{_KEY})\]:[ \t]*(?P<content>.*)$",
    re.MULTILINE,
)
_HTML_DEF_RE = re.compile(
    rf"^[ \t]*<sup\b[^>]*>[ \t]*(?P<key>[^<>]+?)[ \t]*</sup>"
    rf"[ \t]*(?:[.:：。）)]\s*)?(?P<content>\S.*)$",
    re.IGNORECASE,
)
_NUMBERED_SPACE_DEF_RE = re.compile(
    r"^[ \t]{0,3}(?P<key>\d+)[ \t]+(?P<content>\S.*)$"
)
_INNER_KEY_RE = re.compile(
    r"^(?P<key>\d+)[ \t]*[.)。：:、][ \t]+(?P<content>\S.*)$"
)
_HTML_SUP_RE = re.compile(
    r"<sup\b[^>]*>[ \t]*(?P<key>[^<>]+?)[ \t]*</sup>",
    re.IGNORECASE,
)
_RAW_NOTE_DEF_RE = re.compile(
    rf"^[ \t]{0,3}(?:"
    rf"<sup\b[^>]*>[ \t]*(?P<html_key>\d+)[ \t]*</sup>"
    rf"[ \t]*(?:[.:：。）)])?"
    rf"|(?:[-*+][ \t]+)?(?P<number_key>\d+)[ \t]*(?:[.)。：：]|(?=\s))"
    rf")[ \t]+",
    re.IGNORECASE | re.MULTILINE,
)
_RAW_SUP_NOTE_DEF_RE = re.compile(
    r"^[ \t]{0,3}<sup\b[^>]*>[ \t]*(?P<key>[^<>]+?)[ \t]*</sup>"
    r"[ \t]*(?:[.:：。）)])?[ \t]+\S.*$",
    re.IGNORECASE | re.MULTILINE,
)
_SCOPED_KEY_RE = re.compile(
    r"^fnc-(?P<scope>[A-Za-z0-9]+)-(?P<number>\d+)(?:-o\d+)?$"
)
_SCOPED_MARKER_RE = re.compile(
    r"^fnc-[A-Za-z0-9]+-(?P<marker>fnm-.+?)(?:-o\d+)?$"
)
_INLINE_NOTE_RE = re.compile(r" {2,}<sup\b[^>]*>[ \t]*(?P<key>\d+)[ \t]*</sup>[ \t]+", re.I)


class EndnoteNormalizationError(ValueError):
    """Raised when centralized endnotes cannot be normalized safely."""


def _definition_line(
    line: str,
    *,
    body_keys: set[str],
    previous_line_blank: bool = True,
) -> tuple[str, str, str] | None:
    """Return ``(key, content, kind)`` for one endnote definition line."""
    match = _MARKDOWN_DEF_RE.match(line)
    if match:
        return match.group("key"), match.group("content").strip(), "markdown"

    match = _HTML_DEF_RE.match(line)
    if match:
        key = key_from_printed_marker(html.unescape(match.group("key")))
        if key and (
            not key.startswith("fnm-letter-")
            or key in body_keys
        ):
            return key, match.group("content").strip(), "html"

    match = _NUMBERED_PUNCT_DEF_RE.match(line)
    if match:
        return match.group("key"), match.group("content").strip(), "numbered"

    # ``N text`` is intentionally narrower than the other forms.  It is only
    # accepted when the same key is visibly referenced by an ordinary unit and
    # the line starts a new paragraph; otherwise a wrapped date or citation
    # continuation could be retyped as a footnote.
    if previous_line_blank:
        match = _NUMBERED_SPACE_DEF_RE.match(line)
        if match and match.group("key") in body_keys:
            return match.group("key"), match.group("content").strip(), "numbered_space"
    return None


def _definition_decision_map(
    definition_decisions: Any,
) -> dict[tuple[str, int], str]:
    """Normalize reviewed decisions to ``(file, line) -> role``."""
    result: dict[tuple[str, int], str] = {}
    if definition_decisions is None:
        return result
    values: Any = definition_decisions
    if isinstance(values, Mapping) and isinstance(values.get("decisions"), list):
        values = values["decisions"]
    if isinstance(values, Mapping):
        for raw_key, role in values.items():
            if isinstance(raw_key, tuple) and len(raw_key) == 2:
                try:
                    identity = (
                        _normalized_decision_file(raw_key[0]),
                        int(raw_key[1]),
                    )
                except (TypeError, ValueError):
                    continue
                result[identity] = str(role).strip().lower()
        return result
    if isinstance(values, (list, tuple)):
        for item in values:
            if not isinstance(item, Mapping):
                continue
            if item.get("kind", "line") != "line":
                continue
            try:
                identity = (
                    _normalized_decision_file(item["file"]),
                    int(item["line"]),
                )
            except (KeyError, TypeError, ValueError):
                continue
            result[identity] = str(item.get("role") or "").strip().lower()
    return result


def _expand_reviewed_inline_definitions(source_texts: Mapping[str, str], decisions: Any):
    """Create virtual definition lines while retaining original line ownership.

    This is an in-memory projection only. Every emitted character comes from
    the source; only the reviewed two-space boundary is represented as a line
    boundary. Continuation markers remain literal content.
    """
    values = decisions.get("decisions", []) if isinstance(decisions, Mapping) else decisions
    inline = {}
    if isinstance(values, (list, tuple)):
        for item in values:
            if isinstance(item, Mapping) and item.get("kind") == "inline":
                try:
                    if any(isinstance(item.get(field), bool) or not isinstance(item.get(field), int) for field in ("line", "column")):
                        raise ValueError
                    inline[(_normalized_decision_file(item["file"]), item["line"], item["column"])] = str(item.get("role") or "").lower()
                except EndnoteNormalizationError:
                    raise
                except (KeyError, TypeError, ValueError):
                    continue
    if not inline:
        return dict(source_texts), decisions, {}, {}
    expanded, origins, columns = dict(source_texts), {}, {}
    for name, text in source_texts.items():
        out, origin_map, col_map = [], {}, {}
        for original_line, line in enumerate(text.splitlines(), 1):
            matches = list(_INLINE_NOTE_RE.finditer(line))
            selected = [(i, m) for i, m in enumerate(matches) if (name, original_line, m.start("key") + 1) in inline]
            if not selected:
                out.append(line); origin_map[len(out)] = original_line; continue
            definitions = [(i, m) for i, m in selected if inline[(name, original_line, m.start("key") + 1)] == "definition"]
            if not definitions:
                out.append(line); origin_map[len(out)] = original_line; continue
            cursor = 0
            first_definition = definitions[0][1]
            out.append(line[:first_definition.start()].rstrip())
            origin_map[len(out)] = original_line
            for definition_index, (match_index, match) in enumerate(definitions):
                content_end = (
                    definitions[definition_index + 1][1].start()
                    if definition_index + 1 < len(definitions) else len(line)
                )
                content = line[match.end():content_end].strip()
                marker_line = f"[^{match.group('key')}]: {content}"
                out.append(marker_line)
                origin_map[len(out)] = original_line
                col_map[(name, original_line, match.start("key") + 1)] = len(out)
                cursor = content_end
            tail = line[cursor:].strip()
            if tail:
                out.append(tail); origin_map[len(out)] = original_line
        ending = "\n" if text.endswith(("\n", "\r")) else ""
        expanded[name] = "\n".join(out) + ending
        origins[name] = origin_map
        columns[name] = col_map
    return expanded, decisions, origins, columns


def _remap_inline_scope_directory(scopes: Optional[Mapping[str, Any]], origins: Mapping[str, Any]):
    if scopes is None or not origins:
        return scopes
    result = dict(scopes)
    spans_by_file = {}
    for name, spans in (scopes.get("notes_spans", {}) or {}).items():
        origin = origins.get(name)
        if not origin:
            spans_by_file[name] = spans
            continue
        mapped = []
        for span in spans:
            members = [virtual for virtual, original in origin.items() if int(span["start_line"]) <= original < int(span["end_line"])]
            if members:
                mapped.append({**span, "start_line": min(members), "end_line": max(members) + 1})
        spans_by_file[name] = mapped
    result["notes_spans"] = spans_by_file
    unmatched = []
    for item in scopes.get("unmatched_notes_headings", []) or []:
        name = str(item.get("file") or "")
        try:
            line_number = int(item.get("line", -1))
        except (TypeError, ValueError):
            unmatched.append(item)
            continue
        remapped_lines = [
            virtual for virtual, original in origins.get(name, {}).items()
            if original == line_number
        ]
        unmatched.extend({**item, "line": virtual} for virtual in remapped_lines)
    result["unmatched_notes_headings"] = unmatched
    return result


def _decision_digest(decisions: Mapping[tuple[str, int], str]) -> Optional[str]:
    if not decisions:
        return None
    canonical = [
        {"file": file, "line": line, "role": role}
        for (file, line), role in sorted(decisions.items())
    ]
    payload = json.dumps(canonical, ensure_ascii=False, sort_keys=True)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _definition_decision_errors(
    *,
    name: str,
    line_number: int,
    line: str,
    previous_line: Optional[str],
    decisions: Mapping[tuple[str, int], str],
) -> tuple[bool, Optional[str]]:
    """Return ``(skip, error)`` for one candidate definition line.

    Only numbered punctuation definitions with an unclear preceding boundary
    consult the reviewed decisions.  Everything else keeps the historical
    deterministic behavior.
    """
    if not is_ambiguous_definition_line(line, previous_line, line_number):
        return False, None
    decision = decisions.get((_normalized_decision_file(name), line_number))
    if decision == "continuation":
        return True, None
    if decision == "definition":
        return False, None
    return True, (
        f"ambiguous endnote definition at {name}:{line_number} has no reviewed "
        "definition/continuation decision"
    )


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


def _raw_body_keys(
    texts: Mapping[str, str],
    note_files: set[str],
    *,
    excluded_body_files: Optional[set[str]] = None,
) -> set[str]:
    keys: set[str] = set()
    excluded = excluded_body_files or set()
    for name, text in texts.items():
        if name in note_files or name in excluded:
            continue
        lines = text.splitlines()
        fenced_lines = markdown_fence_mask(lines)
        body_text = "\n".join(
            line for index, line in enumerate(lines) if not fenced_lines[index]
        )
        keys.update(match.group("key") for match in _MARKDOWN_REF_RE.finditer(body_text))
        keys.update(
            key
            for match in _HTML_SUP_RE.finditer(body_text)
            if (key := key_from_printed_marker(html.unescape(match.group("key"))))
            and not _is_math_or_formula_superscript(
                body_text, match.start(), match.end(), key=key
            )
        )
        for match in _UNICODE_SUP_RE.finditer(body_text):
            keys.add(match.group("value").translate(_UNICODE_DIGITS))
    return keys


def _replace_body_markers(text: str, definition_keys: set[str]) -> tuple[str, int]:
    converted = 0

    def replace_html(match: re.Match[str]) -> str:
        nonlocal converted
        key = key_from_printed_marker(html.unescape(match.group("key")))
        if not key:
            return match.group(0)
        if _is_math_or_formula_superscript(
            match.string, match.start(), match.end(), key=key
        ):
            return match.group(0)
        if key not in definition_keys:
            return match.group(0)
        converted += 1
        return f"[^{key}]"

    def replace_unicode(match: re.Match[str]) -> str:
        nonlocal converted
        key = match.group("value").translate(_UNICODE_DIGITS)
        if key not in definition_keys:
            return match.group(0)
        converted += 1
        return f"[^{key}]"

    lines = text.splitlines(keepends=True)
    fenced = markdown_fence_mask([line.rstrip("\r\n") for line in lines])
    output: list[str] = []
    for index, line in enumerate(lines):
        if fenced[index]:
            output.append(line)
            continue
        output.append(
            _UNICODE_SUP_RE.sub(replace_unicode, _HTML_SUP_RE.sub(replace_html, line))
        )
    return "".join(output), converted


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


def _scope_ref_map(scopes: Mapping[str, Any]) -> dict[str, dict[str, list[dict[str, Any]]]]:
    grouped: dict[str, dict[str, list[dict[str, Any]]]] = {}
    for scope_key, items in (scopes.get("scope_ref_keys", {}) or {}).items():
        by_key: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for item in items or []:
            by_key[str(item.get("key"))].append(item)
        grouped[str(scope_key)] = dict(by_key)
    return grouped


def _apply_double_numbering(
    *,
    key: str,
    content: str,
    scope_key: Optional[str],
    ref_keys: Mapping[str, list[dict[str, Any]]],
) -> tuple[str, str, bool]:
    """Return ``(key, content, applied)`` for a two-level numbered line.

    The outer marker is a page-local counter; the inner marker is the real
    note number.  The inner value is accepted only when the chapter's own body
    references contain it and it does not precede the outer counter.  That
    keeps ordinary content such as ``3. 2005 was ...`` from becoming key 2005.
    """
    if not scope_key or not key.isdigit():
        return key, content, False
    match = _INNER_KEY_RE.match(content)
    if match is None:
        return key, content, False
    inner = match.group("key")
    if inner not in ref_keys.get(scope_key, {}):
        return key, content, False
    if int(inner) < int(key):
        return key, content, False
    return inner, match.group("content").strip(), True


def _scoped_keys(occurrences: list[dict[str, Any]]) -> set[str]:
    scopes_by_key: dict[str, set[Optional[str]]] = defaultdict(set)
    counts: Counter[tuple[Optional[str], str]] = Counter()
    for occurrence in occurrences:
        key = occurrence["key"]
        scope_key = occurrence["scope_key"]
        scopes_by_key[key].add(scope_key)
        counts[(scope_key, key)] += 1

    scoped: set[str] = set()
    for key, values in scopes_by_key.items():
        real_scopes = {value for value in values if value is not None}
        if len(real_scopes) >= 2:
            scoped.add(key)
        elif None in values and len(values) >= 2:
            scoped.add(key)
    for (_scope_key, key), count in counts.items():
        if count > 1:
            scoped.add(key)
    return scoped


def _apply_span_edits(
    text: str, edits: list[tuple[int, int, str]]
) -> str:
    if not edits:
        return text
    lines = text.splitlines(keepends=True)
    line_starts: list[int] = []
    offset = 0
    for line in lines:
        line_starts.append(offset)
        offset += len(line)
    absolute = [
        (line_starts[start_line - 1] + start, line_starts[start_line - 1] + end, replacement)
        for start_line, start, end, replacement in edits
    ]
    for start, end, replacement in sorted(absolute, reverse=True):
        text = text[:start] + replacement + text[end:]
    return text


def _replace_scoped_references(
    transformed: dict[str, str],
    *,
    scope_refs: Mapping[str, Mapping[str, list[dict[str, Any]]]],
    scoped_keys: set[str],
    definitions_by_scope_key: Mapping[
        tuple[str, str], list[dict[str, Any]]
    ],
) -> tuple[int, list[str]]:
    edits_by_file: dict[str, list[tuple[int, int, int, str]]] = defaultdict(list)
    errors: list[str] = []
    converted = 0
    for scope_key, by_key in scope_refs.items():
        for key, references in by_key.items():
            if key not in scoped_keys:
                continue
            definitions = definitions_by_scope_key.get((scope_key, key), [])
            if not definitions:
                errors.append(
                    f"endnote key {key} is referenced in scope {scope_key} "
                    "but has no definition in that chapter"
                )
                continue
            if len(definitions) > 1 and len(references) > len(definitions):
                errors.append(
                    f"endnote key {key} has {len(references)} references but only "
                    f"{len(definitions)} definitions in scope {scope_key}"
                )
                continue
            targets = (
                [definitions[0]] * len(references)
                if len(definitions) == 1
                else definitions[: len(references)]
            )
            for definition, reference in zip(targets, references):
                target = definition["output_key"]
                edits_by_file[reference["file"]].append(
                    (
                        int(reference["line"]),
                        int(reference["start"]),
                        int(reference["end"]),
                        f"[^{target}]",
                    )
                )
                converted += 1
    for name, edits in edits_by_file.items():
        transformed[name] = _apply_span_edits(transformed[name], edits)
    return converted, errors


def _scope_summary(
    scopes: Mapping[str, Any],
    occurrences: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    summary = scope_report(scopes)
    counts = Counter(
        occurrence["scope_key"]
        for occurrence in occurrences
        if occurrence.get("scope_key")
    )
    for item in summary:
        item["definition_count"] = counts.get(item["scope_key"], 0)
    return summary


def _scope_parent_key(scope_key: str) -> Optional[str]:
    """Return the parent scope key for a descendant scope (``u4c1`` -> ``u4``)."""
    match = re.match(r"^(.*)c\d+$", str(scope_key or ""))
    return match.group(1) if match else None


def _definitions_by_scope(
    occurrences: list[dict[str, Any]],
) -> dict[tuple[Optional[str], str], list[dict[str, Any]]]:
    grouped: dict[tuple[Optional[str], str], list[dict[str, Any]]] = defaultdict(list)
    for occurrence in occurrences:
        grouped[(occurrence["scope_key"], occurrence["key"])].append(occurrence)
    return grouped


def _resolve_inherited_scope_refs(
    scopes: Mapping[str, Any],
    scope_refs: Mapping[str, dict[str, list[dict[str, Any]]]],
    definitions_by_scope_key: Mapping[tuple[Optional[str], str], list[dict[str, Any]]],
) -> tuple[
    dict[str, dict[str, list[dict[str, Any]]]],
    list[dict[str, Any]],
    list[str],
]:
    """Let a descendant reference use its nearest ancestor's note pool.

    Centralized endnotes often attach to a chapter title while the body
    reference sits in a nested section.  When the reference's own scope has no
    definition for the key, walk the scope hierarchy and bind it to the nearest
    ancestor that does.  More than one candidate ancestor is ambiguous and
    fails closed.
    """
    known_scopes = set((scopes.get("scopes") or {}).keys())
    resolved: dict[str, dict[str, list[dict[str, Any]]]] = {}
    inherited: list[dict[str, Any]] = []
    errors: list[str] = []
    for scope_key, by_key in scope_refs.items():
        for key, references in by_key.items():
            target = scope_key
            if not definitions_by_scope_key.get((scope_key, key)):
                candidates = []
                current = scope_key
                while True:
                    parent = _scope_parent_key(current)
                    if not parent:
                        break
                    if known_scopes and parent not in known_scopes:
                        break
                    if definitions_by_scope_key.get((parent, key)):
                        candidates.append(parent)
                    current = parent
                if len(candidates) > 1:
                    errors.append(
                        f"endnote key {key} referenced in scope {scope_key} is "
                        "defined in multiple ancestor scopes "
                        f"({', '.join(candidates)}); check the TOC and chapter headings"
                    )
                elif candidates:
                    target = candidates[0]
                    inherited.append(
                        {
                            "reference_scope": scope_key,
                            "definition_scope": target,
                            "key": key,
                            "reference_count": len(references),
                        }
                    )
            if target != scope_key:
                resolved.setdefault(target, {}).setdefault(key, []).extend(references)
            else:
                resolved.setdefault(scope_key, {}).setdefault(key, []).extend(references)
    return resolved, inherited, errors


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
                definition_edits[occurrence["file"]][line_index + 1] = (
                    f"    {line}"
                )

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
    scopes_map = scopes.get("scopes") or {}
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
    for name, text in list(transformed.items()):
        if name in note_files or name in excluded:
            continue
        allowed_plain_keys = unscoped_plain_keys | scoped_plain_keys_by_file.get(name, set())
        if not allowed_plain_keys:
            continue
        updated, converted = _replace_body_markers(text, allowed_plain_keys)
        transformed[name] = updated
        converted_reference_count += converted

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


def _part_sort_key(file_name: str) -> tuple[str, int, str]:
    """Sort split part files naturally (e.g., part2 before part10)."""
    name = str(file_name)
    match = re.match(r"^(?P<stem>.+)\.part(?P<part>\d+)(?P<ext>\.[^./\\]+)$", name)
    if match:
        return (match.group("stem") + match.group("ext"), int(match.group("part")), name)
    return (name, 0, name)


def _body_keys_from_text(body_text: str) -> set[str]:
    """Collect raw HTML/Unicode superscript keys from non-fenced body text."""
    keys = {
        key
        for match in _HTML_SUP_RE.finditer(body_text)
        if (key := key_from_printed_marker(html.unescape(match.group("key"))))
        and not _is_math_or_formula_superscript(
            body_text, match.start(), match.end(), key=key
        )
    }
    keys.update(
        match.group("value").translate(_UNICODE_DIGITS)
        for match in _UNICODE_SUP_RE.finditer(body_text)
    )
    return keys


def _scan_embedded_note_segments(
    source_texts: Mapping[str, str],
    file_roles: Mapping[str, str],
) -> tuple[
    list[dict[str, Any]],
    dict[str, dict[str, Any]],
    set[str],
    dict[str, set[int]],
]:
    """Scan chapter files in natural part order into paired body+notes segments."""
    exempt_roles = {"notes", "bibliography", "index"}
    candidate_files = sorted(
        (
            name
            for name in source_texts
            if str(file_roles.get(name, "")).strip().lower() not in exempt_roles
        ),
        key=_part_sort_key,
    )
    if not candidate_files:
        return [], {}, set(), {}

    def _logical_chapter_key(file_name: str) -> str:
        stem = file_name.rsplit("/", 1)[-1].rsplit(".", 1)[0]
        return re.sub(r"\.part\d+$", "", stem)

    scanned_files: dict[str, dict[str, Any]] = {}
    chapter_files: dict[str, list[str]] = defaultdict(list)
    for name in candidate_files:
        text = source_texts[name]
        lines = text.splitlines()
        fenced = markdown_fence_mask(lines)
        chapter_key = _logical_chapter_key(name)
        chapter_files[chapter_key].append(name)
        scanned_files[name] = {
            "chapter_key": chapter_key,
            "lines": lines,
            "fenced": fenced,
            "trailing_newline": text.endswith(("\n", "\r")),
        }

    segments: list[dict[str, Any]] = []
    for chapter_key, files in chapter_files.items():
        in_notes = False
        note_level = 0
        just_entered_notes = False
        cur_body: list[tuple[str, int]] = []
        cur_notes: list[tuple[str, int]] = []
        cur_note_start_positions: set[int] = set()
        for name in files:
            lines = scanned_files[name]["lines"]
            fenced = scanned_files[name]["fenced"]
            for idx, line in enumerate(lines):
                if fenced[idx]:
                    if in_notes:
                        if just_entered_notes:
                            cur_note_start_positions.add(len(cur_notes))
                            just_entered_notes = False
                        cur_notes.append((name, idx))
                    else:
                        cur_body.append((name, idx))
                    continue
                heading = _NOTE_HEADING_RE.match(line.strip())
                next_heading = re.match(r"^(#{1,6})\s+", line)
                if in_notes and next_heading and len(next_heading.group(1)) <= note_level:
                    if cur_notes:
                        segments.append(
                            {
                                "chapter_key": chapter_key,
                                "files": files,
                                "body_lines": cur_body,
                                "notes_lines": cur_notes,
                                "note_start_positions": cur_note_start_positions,
                            }
                        )
                    cur_body = []
                    cur_notes = []
                    cur_note_start_positions = set()
                    in_notes = False
                    note_level = 0
                    just_entered_notes = False
                if heading:
                    if not in_notes:
                        in_notes = True
                        note_level = len(heading.group("marks"))
                    just_entered_notes = True
                    continue
                if in_notes:
                    if just_entered_notes:
                        cur_note_start_positions.add(len(cur_notes))
                        just_entered_notes = False
                    cur_notes.append((name, idx))
                else:
                    cur_body.append((name, idx))
        if cur_notes:
            segments.append(
                {
                    "chapter_key": chapter_key,
                    "files": files,
                    "body_lines": cur_body,
                    "notes_lines": cur_notes,
                    "note_start_positions": cur_note_start_positions,
                }
            )

    active_segments: list[dict[str, Any]] = []
    embedded_chapter_files: set[str] = set()
    embedded_notes_lines: dict[str, set[int]] = defaultdict(set)
    for seg in segments:
        body_text = "\n".join(
            scanned_files[fn]["lines"][idx]
            for fn, idx in seg["body_lines"]
            if not scanned_files[fn]["fenced"][idx]
        )
        body_keys = _body_keys_from_text(body_text)
        body_md_refs = {match.group("key") for match in _MARKDOWN_REF_RE.finditer(body_text)}
        defs: list[dict[str, Any]] = []
        raw_def_keys: set[str] = set()
        md_candidates: list[tuple[int, str, int, str, str]] = []
        prev_blank = True
        for pos, (fn, idx) in enumerate(seg["notes_lines"]):
            if scanned_files[fn]["fenced"][idx]:
                continue
            if pos in seg["note_start_positions"]:
                prev_blank = True
            line = scanned_files[fn]["lines"][idx]
            if not line.strip():
                prev_blank = True
                continue
            is_indented = len(line) - len(line.lstrip(" ")) >= 4 or line.startswith("\t")
            was_blank = prev_blank
            prev_blank = False
            if is_indented:
                continue
            md_match = _MARKDOWN_DEF_RE.match(line)
            if md_match:
                md_candidates.append(
                    (pos, fn, idx, md_match.group("key"), md_match.group("content").strip())
                )
                continue
            parsed = _definition_line(
                line, body_keys=body_keys, previous_line_blank=was_blank
            )
            if parsed is None:
                continue
            raw_key, content, kind = parsed
            if kind == "markdown":
                continue
            raw_def_keys.add(raw_key)
            defs.append(
                {
                    "line_pos": pos,
                    "file": fn,
                    "line_index": idx,
                    "raw_key": raw_key,
                    "content": content,
                    "kind": kind,
                    "continuations": [],
                }
            )
        for pos, fn, idx, md_key, md_content in md_candidates:
            if md_key.isdigit() and md_key not in body_md_refs and md_key not in raw_def_keys:
                defs.append(
                    {
                        "line_pos": pos,
                        "file": fn,
                        "line_index": idx,
                        "raw_key": md_key,
                        "content": md_content,
                        "kind": "markdown",
                        "continuations": [],
                    }
                )
        if not defs:
            continue
        defs.sort(key=lambda item: item["line_pos"])
        for pos, entry in enumerate(defs):
            if entry["kind"] == "markdown":
                continue
            limit = (
                defs[pos + 1]["line_pos"]
                if pos + 1 < len(defs)
                else len(seg["notes_lines"])
            )
            for cont_pos in range(entry["line_pos"] + 1, limit):
                cont_fn, cont_idx = seg["notes_lines"][cont_pos]
                if scanned_files[cont_fn]["fenced"][cont_idx]:
                    continue
                cont_line = scanned_files[cont_fn]["lines"][cont_idx]
                if _MARKDOWN_DEF_RE.match(cont_line):
                    break
                if cont_line.strip():
                    entry["continuations"].append((cont_fn, cont_idx))
        seg["defs"] = defs
        seg["body_keys"] = body_keys
        active_segments.append(seg)
        embedded_chapter_files.update(seg["files"])
        for fn, idx in seg["notes_lines"]:
            embedded_notes_lines[fn].add(idx)

    return active_segments, scanned_files, embedded_chapter_files, dict(embedded_notes_lines)


def _normalize_embedded_chapter_notes(
    source_texts: Mapping[str, str],
    file_roles: Mapping[str, str],
    report: Mapping[str, Any],
    *,
    scanned_data: Optional[
        tuple[
            list[dict[str, Any]],
            dict[str, dict[str, Any]],
            set[str],
            dict[str, set[int]],
        ]
    ] = None,
) -> tuple[dict[str, str], dict[str, Any]]:
    """Normalize raw endnote sections embedded under a Notes heading inside chapter files."""
    if scanned_data is None:
        active_segments, scanned_files, _, _ = _scan_embedded_note_segments(
            source_texts, file_roles
        )
    else:
        active_segments, scanned_files, _, _ = scanned_data

    if not active_segments:
        return dict(source_texts), dict(report)

    segments_per_key: dict[str, set[int]] = defaultdict(set)
    taken_md_def_positions: set[tuple[str, int]] = set()
    for seg_idx, seg in enumerate(active_segments, 1):
        for entry in seg["defs"]:
            segments_per_key[entry["raw_key"]].add(seg_idx)
            if entry["kind"] == "markdown":
                taken_md_def_positions.add((entry["file"], entry["line_index"]))

    existing_md_keys: set[str] = set(report.get("definition_keys") or [])
    for fn, text in source_texts.items():
        for line_idx, line in enumerate(text.splitlines()):
            match = _MARKDOWN_DEF_RE.match(line)
            if match and (fn, line_idx) not in taken_md_def_positions:
                existing_md_keys.add(match.group("key"))

    used_keys: set[str] = set(existing_md_keys)
    lines_by_file: dict[str, list[str]] = {
        name: list(info["lines"]) for name, info in scanned_files.items()
    }
    modified_files: set[str] = set()
    files_with_defs: set[str] = set()
    new_def_keys: list[str] = []
    normalized_defs = 0
    converted_refs = 0
    embedded_ref_counts: Counter[str] = Counter()

    for seg_idx, seg in enumerate(active_segments, 1):
        key_map: dict[str, list[str]] = defaultdict(list)
        for entry in seg["defs"]:
            raw_key = entry["raw_key"]
            needs_scope = len(segments_per_key[raw_key]) > 1 or raw_key in existing_md_keys
            base = f"fnc-ch{seg_idx}-{raw_key}" if needs_scope else raw_key
            out_key = base
            suffix = 2
            while out_key in used_keys:
                out_key = f"{base}-o{suffix}"
                suffix += 1
            used_keys.add(out_key)
            entry["output_key"] = out_key
            key_map[raw_key].append(out_key)
            new_def_keys.append(out_key)

            def_file = entry["file"]
            files_with_defs.add(def_file)
            if entry["kind"] != "markdown" or out_key != raw_key:
                lines_by_file[def_file][entry["line_index"]] = (
                    f"[^{out_key}]: {entry['content']}".rstrip()
                )
                normalized_defs += 1
                modified_files.add(def_file)
            for cont_file, cont_idx in entry["continuations"]:
                cont_line = lines_by_file[cont_file][cont_idx]
                if not cont_line.startswith("    "):
                    lines_by_file[cont_file][cont_idx] = f"    {cont_line}"
                    modified_files.add(cont_file)

        body_mask_keys = {
            raw_key: outs[0] for raw_key, outs in key_map.items() if len(outs) == 1
        }
        if not body_mask_keys:
            continue
        for body_file, idx in seg["body_lines"]:
            if scanned_files[body_file]["fenced"][idx]:
                continue
            line = lines_by_file[body_file][idx]

            def _repl_html(match: re.Match[str], line_text: str = line) -> str:
                nonlocal converted_refs
                if _inside_inline_code_or_math(line_text, match.start()):
                    return match.group(0)
                k = key_from_printed_marker(html.unescape(match.group("key")))
                if not k or k not in body_mask_keys:
                    return match.group(0)
                if _is_math_or_formula_superscript(
                    line_text, match.start(), match.end(), key=k
                ):
                    return match.group(0)
                out_k = body_mask_keys[k]
                converted_refs += 1
                embedded_ref_counts[out_k] += 1
                return f"[^{out_k}]"

            def _repl_unicode(match: re.Match[str], line_text: str = line) -> str:
                nonlocal converted_refs
                if _inside_inline_code_or_math(line_text, match.start()):
                    return match.group(0)
                k = match.group("value").translate(_UNICODE_DIGITS)
                if k not in body_mask_keys:
                    return match.group(0)
                out_k = body_mask_keys[k]
                converted_refs += 1
                embedded_ref_counts[out_k] += 1
                return f"[^{out_k}]"

            updated_line = _HTML_SUP_RE.sub(_repl_html, line)
            updated_line = _UNICODE_SUP_RE.sub(_repl_unicode, updated_line)
            if updated_line != line:
                lines_by_file[body_file][idx] = updated_line
                modified_files.add(body_file)

    transformed = dict(source_texts)
    for name in modified_files:
        transformed[name] = "\n".join(lines_by_file[name]) + (
            "\n" if scanned_files[name]["trailing_newline"] else ""
        )

    new_report = dict(report)
    if new_report.get("status") in {"not_applicable", "no_definitions"}:
        new_report["status"] = "validated"
    new_report["valid"] = True
    merged_keys = sorted(set(new_report.get("definition_keys") or []) | set(new_def_keys))
    new_report["definition_keys"] = merged_keys
    new_report["definition_count"] = int(new_report.get("definition_count") or 0) + len(new_def_keys)
    new_report["normalized_definition_count"] = int(new_report.get("normalized_definition_count") or 0) + normalized_defs
    new_report["converted_reference_count"] = int(new_report.get("converted_reference_count") or 0) + converted_refs
    merged_ref_counts = dict(new_report.get("reference_counts") or {})
    for k, count in embedded_ref_counts.items():
        merged_ref_counts[k] = int(merged_ref_counts.get(k, 0)) + count
    new_report["reference_counts"] = dict(sorted(merged_ref_counts.items()))
    existing_orphans = set(new_report.get("orphan_definition_keys") or [])
    new_orphans = {k for k in new_def_keys if merged_ref_counts.get(k, 0) == 0}
    new_report["orphan_definition_keys"] = sorted(existing_orphans | new_orphans)
    new_report["embedded_note_files"] = sorted(files_with_defs)
    return transformed, new_report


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
                except (KeyError, TypeError, ValueError):
                    raise EndnoteNormalizationError("inline endnote decision is missing an exact file/line/column identity")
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


_PHYSICAL_UNIT_EXPONENT_RE = re.compile(
    r"(?:[a-zA-Z]/[a-zA-Z]+|\b(?:m|cm|mm|km|s|h|kg|g|ft|in))\s*$"
)


def validate_normalized_endnotes(
    source_texts: Mapping[str, str],
    file_roles: Mapping[str, str],
    *,
    reviewed_inline_continuations: Optional[list[Mapping[str, Any]]] = None,
) -> dict[str, Any]:
    """Check that a build source no longer contains raw centralized endnotes."""
    note_files = {
        str(name)
        for name, role in file_roles.items()
        if str(role).strip().lower() == "notes" and str(name) in source_texts
    }
    if not note_files:
        return {"valid": True, "definition_keys": [], "errors": []}

    definition_keys: set[str] = set()
    errors: list[str] = []
    for name in sorted(note_files):
        source = source_texts[name]
        keys = set(endnote_definition_keys(source, file_role="notes"))
        definition_keys.update(keys)
        raw_defs = [
            match.group("html_key") or match.group("number_key")
            for match in _RAW_NOTE_DEF_RE.finditer(source)
        ]
        lines = source.splitlines()
        fenced_lines = markdown_fence_mask(lines)
        approved = [item for item in (reviewed_inline_continuations or []) if isinstance(item, Mapping) and str(item.get("file") or "") == name]
        approved_counts: Counter[tuple[str, str]] = Counter()
        approved_text_counts: Counter[tuple[str, str]] = Counter()
        for item in approved:
            if item.get("occurrences") is not None:
                approved_counts[(str(item.get("owner_key") or ""), str(item.get("key") or ""))] += int(item.get("occurrences", 0))
            elif item.get("text") is not None:
                approved_text_counts[(str(item.get("key") or ""), str(item.get("text") or ""))] += 1
        current_owner = ""
        for line_number, line in enumerate(lines, 1):
            if fenced_lines[line_number - 1]:
                continue
            owner_match = re.match(r"^[ \t]*\[\^(?P<key>[^]]+)\]:", line)
            if owner_match is None:
                owner_match = re.match(r"^[ \t]{0,3}(?:[-*+][ \t]+)?(?P<key>\d+)[ \t]*[.)。：:][ \t]+", line)
            if owner_match is not None:
                current_owner = owner_match.group("key")
            if _definition_line(line, body_keys=set(), previous_line_blank=True) is not None:
                for candidate in inline_endnote_candidates(line, line_number):
                    exact_text = str(candidate.get("marker") or "") + " " + str(candidate.get("content") or "")
                    key = str(candidate.get("key") or "")
                    approval = (current_owner, key)
                    if approved_counts.get(approval, 0) > 0:
                        approved_counts[approval] -= 1
                        continue
                    if approved_text_counts[(key, exact_text)] > 0:
                        approved_text_counts[(key, exact_text)] -= 1
                        continue
                    errors.append(f"unresolved inline endnote definition boundary remains in {name}:{line_number}:{candidate['column']}")
        if any(approved_counts.values()) or any(approved_text_counts.values()):
            errors.append(f"reviewed inline endnote continuation evidence did not match the derived Notes source in {name}")
        for index, line in enumerate(lines):
            if fenced_lines[index]:
                continue
            match = _RAW_SUP_NOTE_DEF_RE.match(line)
            if match is None:
                continue
            key = key_from_printed_marker(html.unescape(match.group("key")))
            if key and key.startswith("fnm-"):
                raw_defs.append(key)
        if raw_defs:
            errors.append(
                f"raw centralized endnote definitions remain in {name}: "
                f"{sorted(set(raw_defs))[:20]}"
            )

    scoped_numbers: set[str] = set()
    scoped_markers: set[str] = set()
    for key in definition_keys:
        match = _SCOPED_KEY_RE.match(key)
        if match:
            scoped_numbers.add(match.group("number"))
        marker_match = _SCOPED_MARKER_RE.match(key)
        if marker_match:
            scoped_markers.add(marker_match.group("marker"))

    for name, text in source_texts.items():
        if name in note_files:
            continue
        lines = text.splitlines()
        fenced_lines = markdown_fence_mask(lines)
        body_text = "\n".join(
            line for index, line in enumerate(lines) if not fenced_lines[index]
        )
        raw_refs = []
        for match in _HTML_SUP_RE.finditer(body_text):
            key = key_from_printed_marker(html.unescape(match.group("key")))
            if (
                key
                and (key in definition_keys or key in scoped_markers)
                and not _is_math_or_formula_superscript(
                    body_text, match.start(), match.end(), key=key
                )
            ):
                raw_refs.append(match.group("key").strip())
        raw_refs.extend(
            match.group("value").translate(_UNICODE_DIGITS)
            for match in _UNICODE_SUP_RE.finditer(body_text)
            if match.group("value").translate(_UNICODE_DIGITS) in definition_keys
        )
        if raw_refs:
            errors.append(
                f"raw centralized endnote references remain in {name}: "
                f"{dict(sorted(Counter(raw_refs).items()))}"
            )
            continue
        residual_scoped = [
            match.group("key")
            for match in _HTML_SUP_RE.finditer(body_text)
            if match.group("key") in scoped_numbers
            and not _is_math_or_formula_superscript(
                body_text, match.start(), match.end(), key=match.group("key")
            )
        ]
        residual_scoped.extend(
            match.group("key").strip()
            for match in _HTML_SUP_RE.finditer(body_text)
            if key_from_printed_marker(html.unescape(match.group("key"))) in scoped_markers
            and not _is_math_or_formula_superscript(
                body_text, match.start(), match.end(),
                key=key_from_printed_marker(html.unescape(match.group("key"))) or match.group("key")
            )
        )
        for match in _UNICODE_SUP_RE.finditer(body_text):
            val = match.group("value").translate(_UNICODE_DIGITS)
            if val in scoped_numbers:
                if val in {"2", "3"}:
                    prefix = body_text[max(0, match.start() - 10) : match.start()]
                    if _PHYSICAL_UNIT_EXPONENT_RE.search(prefix):
                        continue
                residual_scoped.append(val)
        if residual_scoped:
            errors.append(
                f"raw scoped endnote references remain in {name}: "
                f"{dict(sorted(Counter(residual_scoped).items()))}"
            )

    return {
        "valid": not errors,
        "definition_keys": sorted(definition_keys),
        "errors": errors,
    }


__all__ = [
    "EndnoteNormalizationError",
    "normalize_endnotes",
    "validate_normalized_endnotes",
]
