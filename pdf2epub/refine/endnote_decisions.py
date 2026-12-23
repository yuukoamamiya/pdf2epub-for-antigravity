"""Validate reviewed definition decisions and expand inline endnotes."""

from __future__ import annotations

import hashlib
import json
import re
from typing import Any, Mapping, Optional

from .endnote_review import is_ambiguous_definition_line
from .normalize import normalize_decision_file as _normalized_decision_file

_INLINE_NOTE_RE = re.compile(r" {2,}<sup\b[^>]*>[ \t]*(?P<key>\d+)[ \t]*</sup>[ \t]+", re.I)


class EndnoteNormalizationError(ValueError):
    """Raised when centralized endnotes cannot be normalized safely."""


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
