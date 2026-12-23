"""Read-only input checks shared by refine-validate and refine-local."""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from ..toc_model import iter_toc_nodes
from .page_merger import PageMerger
from .pagination import build_pagination_map
from .subagent_workflow import page_numbers, validate_toc_tree_data
from .toc_sanitization import sanitize_toc_titles
from .toc_structure_review import (
    create_structure_review_snapshot,
    reviewed_page_number_lines,
    selected_page_source_kind,
    validate_structure_review,
)
from .toc_tree import dict_list_to_toc_tree


_HINTS = {
    "inputs": "Check OCR readiness and rerun refine-prepare if the review contract is missing or stale.",
    "tree": "Check the indicated TOC node against the original page range and 1-based lines.",
    "normalized_tree": "Review the TOC title and the printed page label on its start page.",
    "structure_review": "Check the candidate and its matching decision, evidence and page coverage.",
    "heading_preview": "Check the exact Markdown heading range, insertion evidence and visible title.",
}
_PATH = re.compile(r"chapters\[\d+\](?:\.children\[\d+\])*(?:\.[a-z_]+)*")
_IDS = re.compile(r"\b(?:cand|outline|reviewer|layout)-[a-f0-9]{20}\b")
_FIELD = re.compile(
    r"\b(?:navigation_visibility|numbering_label|numbering_evidence|binding_mode|heading_action|"
    r"heading_end_line|heading_evidence_id|heading_checked_range|heading_prefix|start_line|end_line|title)\b"
)


def _location(message: str, locations: dict, candidates: dict) -> dict:
    """Attach source coordinates to the existing human-readable validator diagnostics."""
    path_match = _PATH.search(message)
    field_path = path_match[0] if path_match else None
    node_path = field_path.split(".boundary_info")[0] if field_path else ""
    node_path = node_path[:node_path.rfind("]") + 1]
    ids = _IDS.findall(message)
    candidate_id = next((cid for cid in ids if cid in candidates or cid.startswith("reviewer-")), None)
    node_key = node_path or next((cid for cid in ids if cid in locations), None)
    if not node_key:
        match = re.search(r"\bTOC nodes? ([\w.:-]+)", message)
        node_key = match[1] if match else None
    path, node = locations.get(node_key, (None, {}))
    candidate = candidates.get(candidate_id, {})
    boundary = node.get("boundary_info")
    if not isinstance(boundary, dict):
        boundary = {}
    if not field_path and path:
        field_path = path
        field_match = _FIELD.search(message)
        if field_match:
            name = field_match[0]
            if name.startswith("heading_") or name in {"start_line", "end_line"}:
                field_path += ".boundary_info"
            field_path += "." + name
    if not field_path:
        decision = re.search(r"candidate_decisions\[\d+\]", message)
        if decision:
            field_path = decision[0]
        elif candidate_id:
            field_path = "candidate_decisions"
        elif "coverage" in message:
            field_path = "page_coverage"
    page_match = re.search(r"\bpage (\d+)\b", message)
    line_match = re.search(r"\bat line (\d+)\b", message)
    return {
        "field_path": field_path,
        "node_id": node.get("node_id"),
        "candidate_id": candidate_id,
        "page": int(page_match[1]) if page_match else node.get("start_page", candidate.get("page")),
        "line": int(line_match[1]) if line_match else boundary.get("start_line", candidate.get("line")),
    }


@dataclass
class RefinementValidation:
    """Only a successful validation may supply the in-memory inputs for generation."""

    tree: dict = field(default_factory=dict)
    pagination: dict = field(default_factory=dict)
    normalization: dict = field(default_factory=dict)
    source_toc_sha256: str = ""
    stages: dict = field(default_factory=lambda: dict.fromkeys(_HINTS, "skipped"))
    errors: list = field(default_factory=list)

    def record(self, stage, messages, inventory=None):
        self.stages[stage] = "failed" if messages else "passed"
        if not messages:
            return
        locations = {}
        for indices, node in iter_toc_nodes(self.tree.get("chapters")):
            path = ".children".join(f"[{i - 1}]" for i in indices)
            path = "chapters" + path
            locations[path] = (path, node)
            if isinstance(node.get("node_id"), str):
                locations[node["node_id"]] = (path, node)
        candidates = {row["candidate_id"]: row for row in (inventory or {}).get("candidates", [])}
        for message in messages:
            self.errors.append({
                "stage": stage, "message": message, "hint": _HINTS[stage],
                **_location(message, locations, candidates),
            })

    @property
    def report(self) -> dict[str, Any]:
        return {
            "status": "passed" if all(v == "passed" for v in self.stages.values()) else "failed",
            "error_count": len(self.errors), "errors": self.errors, "stages": self.stages,
        }

    def require_valid(self):
        if self.report["status"] != "passed":
            summary = "; ".join(item["message"] for item in self.errors[:10])
            raise ValueError(f"{summary}. Run refine-validate --json for the complete report.")


def _review_contract_errors(root: Path) -> list[str]:
    prepare = root / "refine_subagent_manifest.json"
    review = root / "toc_structure_review_manifest.json"
    if not prepare.is_file() or not review.is_file():
        return ["Modern TOC structure review is required; run refine-prepare and complete "
                "toc_tree.json plus toc_structure_decisions.json"]
    prepared = json.loads(prepare.read_text(encoding="utf-8"))
    if not isinstance(prepared, dict) or not isinstance(prepared.get("structure_review"), dict):
        return ["TOC review contract is missing from refine_subagent_manifest.json; rerun refine-prepare"]
    if prepared["structure_review"] != json.loads(review.read_text(encoding="utf-8")):
        return ["TOC structure review manifest differs from refine_subagent_manifest.json; rerun refine-prepare"]
    return []


def _preview_headings(root: Path, pages_dir: Path, tree: dict) -> list[str]:
    merger = PageMerger()
    merger.set_toc_nodes(dict_list_to_toc_tree(tree["chapters"]))
    numbers = reviewed_page_number_lines(root)
    heading_pages = {
        node["start_page"] for _, node in iter_toc_nodes(tree["chapters"])
        if node.get("binding_mode", "visible") == "visible"
    }
    errors = []
    for page in sorted(heading_pages | set(numbers)):
        try:
            lines = (pages_dir / f"page_{page:03d}.md").read_text(encoding="utf-8").split("\n")
            rendered, positions, _ = merger._materialize_reviewed_headings(page, lines)
            for line in numbers.get(page, set()):
                if not 0 <= positions.get(line, -1) < len(rendered):
                    errors.append(f"Invalid reviewed page number on page {page} at line {line}")
        except (ValueError, OSError) as exc:
            errors.append(f"page {page}: {exc}")
    return errors


def validate_refinement(output_dir: Path, pages_dir: Path, config: dict) -> RefinementValidation:
    """Inspect current sources in memory, with no file logging, writes or receipt changes."""
    result = RefinementValidation()
    stage = "inputs"
    try:
        available = page_numbers(pages_dir)
        errors = _review_contract_errors(output_dir)
        if not available:
            errors.append(f"Pages not found in {pages_dir}. Run 'pdf2epub ocr-pages' first.")
        path = output_dir / "toc_tree.json"
        if not path.is_file():
            errors.append(f"{path} not found. Run refine-prepare and complete the TOC review.")
        result.record(stage, errors)
        if not path.is_file() or not available:
            return result
        stage = "tree"
        source = path.read_bytes()
        result.source_toc_sha256 = hashlib.sha256(source).hexdigest()
        tree = json.loads(source.decode("utf-8"))
        if isinstance(tree, dict):
            result.tree = tree
        result.record(stage, validate_toc_tree_data(tree, max(available), available))
        if result.errors:
            return result
        stage = "normalized_tree"
        result.pagination = build_pagination_map(pages_dir)
        result.tree, result.normalization = sanitize_toc_titles(tree, pages_dir, result.pagination)
        result.record(stage, validate_toc_tree_data(result.tree, max(available), available))
        if result.errors:
            return result
        stage = "structure_review"
        pdf = output_dir / "input_original.pdf"
        snapshot = create_structure_review_snapshot(
            output_dir, pages_dir, selected_page_source_kind(output_dir, pages_dir),
            output_dir / "outline_toc_draft.json", pdf if pdf.is_file() else output_dir / "input.pdf", config,
        )
        review_errors = validate_structure_review(output_dir, result.tree, expected_snapshot=snapshot)
        result.record(stage, review_errors, snapshot[0])
        if not result.errors:
            stage = "heading_preview"
            result.record(stage, _preview_headings(output_dir, pages_dir, result.tree), snapshot[0])
    except (OSError, ValueError, TypeError, KeyError, IndexError) as exc:
        result.record(stage, [f"{stage}: {exc}"])
    return result
