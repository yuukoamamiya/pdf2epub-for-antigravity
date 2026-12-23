"""Audit normalized endnotes before packaging."""

from __future__ import annotations

import html
import re
from collections import Counter
from typing import Any, Mapping, Optional

from ..endnote_patterns import UNICODE_DIGITS as _UNICODE_DIGITS
from ..endnote_patterns import UNICODE_SUP_RE as _UNICODE_SUP_RE
from ..footnote_keys import key_from_printed_marker
from ..footnote_normalization import (
    _is_math_or_formula_superscript,
    endnote_definition_keys,
)
from .endnote_embedded import (
    _HTML_SUP_RE,
    _definition_line,
)
from .endnote_review import inline_endnote_candidates
from .endnote_scopes import markdown_fence_mask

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
