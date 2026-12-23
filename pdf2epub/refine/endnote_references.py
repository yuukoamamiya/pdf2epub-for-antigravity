"""Resolve chapter scopes and rewrite inline endnote references."""

from __future__ import annotations

import html
import re
from collections import Counter, defaultdict
from typing import Any, Mapping, Optional

from ..endnote_patterns import MARKDOWN_REF_RE as _MARKDOWN_REF_RE
from ..endnote_patterns import UNICODE_DIGITS as _UNICODE_DIGITS
from ..endnote_patterns import UNICODE_SUP_RE as _UNICODE_SUP_RE
from ..footnote_keys import key_from_printed_marker
from ..footnote_normalization import _is_math_or_formula_superscript
from .endnote_embedded import _HTML_SUP_RE
from .endnote_scopes import markdown_fence_mask, scope_report

_INNER_KEY_RE = re.compile(
    r"^(?P<key>\d+)[ \t]*[.)。：:、][ \t]+(?P<content>\S.*)$"
)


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
