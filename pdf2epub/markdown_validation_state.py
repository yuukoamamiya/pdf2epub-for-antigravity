"""Pure Markdown review escalation and validation summary decisions."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Iterable, Mapping

# Markdown heuristic signals remain visible in validation reports as advisory
# warnings, but never force retries or pause automatic resume.
ADVISORY_REVIEW_KINDS = frozenset({
    "bilingual_output",
    "polish_page_furniture",
    "polish_paragraph_fragmentation",
    "polish_unique_toc_label_removed",
})


@dataclass(frozen=True)
class ReviewState:
    review_required_files: tuple[str, ...]
    human_review_required: tuple[dict[str, Any], ...]
    retry_required: tuple[dict[str, Any], ...]
    human_review_required_files: tuple[str, ...]
    retry_required_files: tuple[str, ...]


def resolve_review_state(
    review_required: Iterable[Mapping[str, Any]],
    missing: Iterable[str],
    invalid: Iterable[Mapping[str, Any]],
    escalations: Iterable[Mapping[str, Any]] = (),
) -> ReviewState:
    """Keep hard failures retryable and treat heuristic review signals as advisory.

    ``escalations`` is retained for caller compatibility, but Markdown
    heuristic signals no longer escalate to ``human_review_required`` or enter
    ``retry_required``.  ``missing`` and ``invalid`` entries remain retryable.
    """
    del escalations
    review = [dict(item) for item in review_required]
    review_files = tuple(sorted({str(i["file"]) for i in review if i.get("file")}))
    retry = [
        {"file": name, "kind": "missing_output", "action": "retry_subagent",
         "reason": "Subagent did not write the assigned target file"}
        for name in missing
    ]
    for item in invalid:
        value = dict(item)
        if value.get("kind") in {"prepared_context", "polish_footnote_semantics"} and value.get("action"):
            retry.append(value)
        else:
            retry.append({**value, "kind": "invalid_output", "action": "retry_subagent"})
    retry_files = tuple(sorted({str(i["file"]) for i in retry if i.get("file")}))
    return ReviewState(review_files, (), tuple(retry), (), retry_files)
