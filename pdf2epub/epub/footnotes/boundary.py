"""Pure reconciliation of refine-time boundary hints with current footnote occurrences."""
from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable, Mapping, Sequence

from .models import FootnoteDefinition, FootnoteReference


@dataclass(frozen=True)
class BoundaryResolution:
    key: str
    source: str
    occurrence: int
    destination: str
    status: str


def _stem(value: str) -> str:
    name = Path(str(value)).name
    for suffix in (".md", ".html", ".xhtml"):
        if name.lower().endswith(suffix):
            return name[:-len(suffix)]
    return name


def resolve_boundary_bindings(
    bindings: Iterable[Mapping],
    references: Mapping[str, Sequence[FootnoteReference]],
    definitions: Mapping[str, Sequence[FootnoteDefinition]],
) -> list[BoundaryResolution]:
    """Line offsets are unstable. Match only canonical keys and file occurrences."""
    ref_counts = Counter((key, row.chapter) for key, rows in references.items() for row in rows)
    def_counts = Counter((key, row.chapter) for key, rows in definitions.items() for row in rows)
    resolutions = []
    for binding in bindings:
        key = binding.get("key")
        source = _stem(binding.get("reference_file", ""))
        destination = _stem(binding.get("definition_file", ""))
        occurrence = binding.get("reference_occurrence_in_file")
        target = binding.get("definition_occurrence_in_file")
        if not isinstance(key, str) or not key or type(occurrence) is not int or occurrence < 1:
            continue
        if occurrence > ref_counts[key, source]:
            status = "removed_reference"
        elif def_counts[key, source]:
            status = "local_definition"
        elif not def_counts[key, destination]:
            status = "missing_definition"
        elif def_counts[key, destination] != 1 or type(target) is not int or target != 1:
            status = "ambiguous_definition"
        else:
            status = "active"
        resolutions.append(BoundaryResolution(key, source, occurrence, destination, status))
    return resolutions
