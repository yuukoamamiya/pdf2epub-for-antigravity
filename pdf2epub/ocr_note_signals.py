"""Evidence-only checks for OCR footnote markers degraded into prose or math."""

from __future__ import annotations

import re
from typing import Any, Mapping


_DEFINITION = re.compile(r"^ {0,3}\[\^(\d{1,3})\]:")
_REFERENCE = re.compile(r"\[\^(?:\d+n)?(\d{1,3})\](?!:)|<sup\b[^>]*>\s*(\d{1,3})\s*</sup>", re.I)
_MATH = re.compile(r"(?<![\$])\$(?:\{\})?\^\{[\[',’ ]*(\d{1,3})\]?\}\$?(?![\d$])")
_DETACHED = re.compile(r"(?<=[^\W\d_])(?:[.。!?！？][ \t]*|[′’])(\d{1,3})(?=\s|$)")
_CODE = re.compile(r"`[^`]*`|<!--.*?-->", re.S)
_FENCE = re.compile(r"^ {0,3}(`{3,}|~{3,})")
NOTE_REVIEW = "suspected_degraded_footnote_reference"


def _footer_keys(layout: Mapping[str, Any] | None) -> set[str]:
    """Use explicit footnote blocks only when their position supports a footer."""
    keys = set()
    if not isinstance(layout, Mapping) or not isinstance(layout.get("blocks"), list):
        return keys
    from .refine.layout_evidence import normalized_bbox, text_from_block

    for block in layout["blocks"]:
        if not isinstance(block, Mapping) or str(block.get("label")).casefold() != "footnote":
            continue
        box = normalized_bbox(block, layout)
        if not box or box[1] < 0.65:
            continue
        matched = re.match(r"^(\d{1,3})(?!\d)", text_from_block(block))
        if matched:
            keys.add(matched[1])
    return keys


def note_marker_findings(text: str, layout: Mapping[str, Any] | None = None) -> list[dict[str, Any]]:
    """Corroborate apparent inline damage with an otherwise unpaired note.

    A missing marker alone has no source location and cannot authorize editing.
    Ordinary numeric values and base-bearing mathematical powers are excluded.
    """
    definitions = _footer_keys(layout)
    refs: set[str] = set()
    signals: list[tuple[int, str, str]] = []
    fence = None
    for number, line in enumerate(text.splitlines(), 1):
        marker = _FENCE.match(line)
        if marker:
            if not fence:
                fence = marker[1]
            elif marker[1].startswith(fence) and not line[marker.end():].strip():
                fence = None
            continue
        if fence or line.startswith(("    ", "\t")):
            continue
        line = _CODE.sub(" ", line)
        definition = _DEFINITION.match(line)
        if definition:
            definitions.add(definition[1])
            continue
        refs.update(m[1] or m[2] for m in _REFERENCE.finditer(line))
        if not re.search(r"[^\W\d_]{2}", line):
            continue
        for match in _MATH.finditer(line):
            prefix = line[:match.start()].rstrip()
            if prefix and not re.search(r"(?:^|\s)[A-Za-z]$|[\d=+*/^]$", prefix):
                signals.append((number, match[1], "baseless_superscript"))
        for match in _DETACHED.finditer(line):
            prefix = line[:match.start()]
            if not re.search(r"\b(?:p|pp|vol|no|fig|eq|ch|sec|art|cf|ibid)$", prefix, re.I):
                signals.append((number, match[1], "detached_number"))

    missing = definitions - refs
    findings = [
        {"line": line, "key": key, "signal": kind,
         "review_required": key in missing}
        for line, key, kind in signals
        if key in missing or (kind == "baseless_superscript" and key not in refs)
    ]
    for key in sorted(missing - {item["key"] for item in findings}):
        findings.append({"key": key, "signal": "unpaired_note_definition", "review_required": False})
    return findings
