"""Reconcile reviewed PDF structure evidence after narrow OCR corrections.

Only successful refine/apply checkpoints supply a baseline. A report is
diagnostic; it never serves as a validation receipt.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Mapping

from ..toc_model import iter_toc_nodes
from ..workflow_contracts import atomic_write_json, schema_major_matches, sha256_file, sha256_text


def _digest(value: Any) -> str:
    return sha256_text(json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":")))


def _read(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _pdf_hash(root: Path) -> str | None:
    for name in ("input_original.pdf", "input.pdf"):
        path = root / name
        if path.is_file():
            return sha256_file(path)
    return None


def _report(root: Path, kind: str, reasons: list[str], previous: dict, current: dict) -> dict:
    old = previous.get("pages", {})
    new = current.get("pages", {})
    changed = sorted(
        (int(page) for page in set(old) | set(new) if old.get(page) != new.get(page)),
    ) if old and current else []
    result = {
        "schema_version": 1,
        "status": "pending_review" if reasons else "reused",
        "reasons": reasons,
        "changed_pages": changed,
        "changes": [
            {"page": n, "old_sha256": old.get(str(n)), "new_sha256": new.get(str(n))}
            for n in changed
        ],
        "baseline_sha256": _digest(previous) if previous else None,
        "current_sha256": _digest(current) if current else None,
    }
    atomic_write_json(root / f"{kind}_review_recovery.json", result)
    return result


def _baseline(receipt: dict) -> dict:
    projection = receipt.get("review_dependencies")
    if not isinstance(projection, dict) or projection.get("version") != 1:
        return {}
    if receipt.get("review_dependencies_sha256") != _digest(projection):
        return {}
    pages = projection.get("pages")
    if not isinstance(pages, dict) or not pages or not all(p.isdecimal() for p in pages):
        return {}
    return projection


def seal_dependencies(projection: dict) -> dict:
    return {"review_dependencies": projection, "review_dependencies_sha256": _digest(projection)}


def _toc_projection(
    root: Path, pages_dir: Path, config: Mapping[str, Any] | None, tree: dict,
    decisions: dict, inventory: dict, manifest: dict,
) -> dict:
    """Protect candidate identity, line positions, exact title evidence and visual sources."""
    checks = {}
    for _, node in iter_toc_nodes(tree["chapters"]):
        boundary = node.get("boundary_info") or {}
        page = node["start_page"]
        start = boundary.get("start_line")
        if type(start) is int:
            end = boundary.get("heading_end_line") or start + 1
            checks.setdefault(page, []).append((start, end))
        window = boundary.get("heading_checked_range")
        if isinstance(window, dict):
            checks.setdefault(page, []).append((window["start_line"], window["end_line"]))
    for decision in decisions["candidate_decisions"]:
        evidence = decision.get("evidence") or {}
        if type(evidence.get("line")) is int:
            line = evidence["line"]
            checks.setdefault(evidence["page"], []).append((line, line + 1))
    windows = {}
    for row in inventory["pages"]:
        page = row["page"]
        if page in checks:
            lines = (pages_dir / Path(row["path"]).name).read_text(encoding="utf-8").splitlines()
            windows[str(page)] = _digest([lines[start-1:end-1] for start, end in checks[page]])
    if len({row["page"] for row in inventory["pages"]}) != len(inventory["pages"]):
        raise ValueError("ambiguous page numbering")
    raw = root / "pages"
    inputs = [root / "outline_toc_draft.json", raw / "ocr_progress.json"]
    inputs.extend(raw.glob("page_*.html"))
    inputs.extend(raw.glob("page_*.ocr.json"))
    if pages_dir != raw:
        inputs.extend(pages_dir.glob("page_*.ocr.json"))
    if manifest["evidence_mode"] == "two_ocr":
        inputs.append(root / "ocr_consensus.json")
        inputs.extend((root / "ocr_secondary").glob("page_*.ocr.json"))
    ocr = (config or {}).get("ocr") or {}
    secondary = ocr.get("secondary") or {}
    active_backend = secondary.get("backend") if secondary.get("enabled") else None
    return {
        "version": 1,
        "tree": sha256_file(root / "toc_tree.json"),
        "decisions": _digest({k: v for k, v in decisions.items()
                              if k not in {"source_fingerprint", "candidate_inventory_sha256"}}),
        "pages": {str(row["page"]): row["sha256"] for row in inventory["pages"]},
        "line_counts": {str(row["page"]): row["line_count"] for row in inventory["pages"]},
        "windows": windows,
        "candidates": _digest(inventory["candidates"]),
        "layout": _digest(inventory["layout_evidence"]),
        "pdf": _pdf_hash(root),
        "visual": _digest(manifest["visual_evidence"]),
        "evidence": _digest({p.relative_to(root).as_posix(): sha256_file(p)
                             for p in inputs if p.is_file()}),
        "mode": manifest["evidence_mode"],
        "policy": _digest([ocr.get("backend"), secondary.get("enabled"), active_backend]),
        "page_source_kind": manifest["page_source_kind"],
    }


def toc_checkpoint_dependencies(root: Path, pages_dir: Path, config: Mapping[str, Any] | None) -> dict:
    """Record dependencies only alongside a successfully generated tree."""
    tree = _read(root / "toc_tree.json")
    inventory = _read(root / "toc_heading_candidates.json")
    manifest = _read(root / "toc_structure_review_manifest.json")
    decisions = _read(root / "toc_structure_decisions.json")
    if not all((tree, inventory, manifest, decisions)):
        return {}
    try:
        projection = _toc_projection(root, pages_dir, config, tree, decisions, inventory, manifest)
    except (ValueError, OSError, KeyError, TypeError, AttributeError):
        # Omit reuse metadata when an optional evidence field cannot be projected.
        return {}
    return seal_dependencies(projection)


def recover_toc_review(root: Path, pages_dir: Path, config: Mapping[str, Any] | None, manifest: dict) -> dict:
    """Revalidate a previously accepted decision set before atomically advancing its bindings."""
    from .toc_structure_review import create_structure_review_snapshot, validate_structure_review

    progress = _read(root / "ocr_markdown/tree_progress.json")
    previous = _baseline(progress)
    if not previous:
        return _report(root, "toc", ["no_validated_baseline"], {}, {})
    path = root / "toc_structure_decisions.json"
    original = _read(path)
    tree = _read(root / "toc_tree.json")
    inventory = _read(root / "toc_heading_candidates.json")
    if not all((tree, original, inventory)):
        return _report(root, "toc", ["missing_review_artifact"], previous, {})
    checkpoint = progress.get("fingerprint") or {}
    if not isinstance(checkpoint, dict) or checkpoint.get("toc_sha256") != sha256_file(root / "toc_tree.json"):
        return _report(root, "toc", ["tree_changed"], previous, {})
    proposed = {**original, "source_fingerprint": manifest["source_fingerprint"],
                "candidate_inventory_sha256": inventory["inventory_sha256"]}
    if original != proposed and sha256_file(path) != checkpoint.get("toc_structure_decisions_sha256"):
        return _report(root, "toc", ["decisions_changed"], previous, {})
    try:
        current = _toc_projection(root, pages_dir, config, tree, original, inventory, manifest)
    except (ValueError, OSError, KeyError, TypeError, AttributeError):
        return _report(root, "toc", ["incomplete_review_evidence"], previous, {})
    reasons = [f"{key}_changed" for key in current if key not in {"pages", "page_source_kind"}
               and previous.get(key) != current[key]]
    if current["page_source_kind"] != previous.get("page_source_kind") and (
        previous.get("page_source_kind"), current["page_source_kind"]
    ) != ("ocr", "ocr_corrected"):
        reasons.append("source_kind_changed")
    if current["pages"] != previous["pages"]:
        visual = {item.get("page") for item in manifest["visual_evidence"] if item.get("kind") == "page_image"}
        if not current["pdf"] and any(
            int(page) not in visual for page, sha in current["pages"].items() if previous["pages"].get(page) != sha
        ):
            reasons.append("missing_visual_evidence")
    if not reasons and current["page_source_kind"] == "ocr_corrected":
        from ..ocr_correction import corrected_page_dir, ocr_correction_is_current

        if pages_dir.resolve() != corrected_page_dir(root).resolve() or not ocr_correction_is_current(root, config):
            reasons.append("uncertified_correction")
    if not reasons:
        pdf = root / "input_original.pdf"
        expected = create_structure_review_snapshot(
            root, pages_dir, current["page_source_kind"], root / "outline_toc_draft.json",
            pdf if pdf.is_file() else root / "input.pdf", config,
        )
        errors = validate_structure_review(
            root, tree, expected_snapshot=expected, decisions_override=proposed
        )
        if errors:
            reasons.append("structure_revalidation_failed")
    if not reasons and original != proposed:
        atomic_write_json(path, proposed)
    return _report(root, "toc", reasons, previous, current)


def illustration_projection(root: Path, report: dict) -> dict:
    """Include full neighbour Markdown, candidate images and all drawing evidence."""
    pages = {str(int(Path(name).stem.split("_")[1])): sha
             for name, sha in report["source_page_hashes"].items()}
    windows = {}
    for row in report["candidate_pages"]:
        page = row["page"]
        context = {str(n): pages.get(str(n)) for n in range(page - 1, page + 2)}
        images = {}
        for image in row.get("review_images", []):
            name = f"illustration_review_images/page_{image['page']:03d}.png"
            if image["path"] != name:
                raise ValueError("unexpected illustration review image path")
            images[name] = sha256_file(root / name)
        windows[str(page)] = _digest([row, context, images])
    return {
        "version": 1, "pages": pages, "windows": windows,
        "pdf": _pdf_hash(root),
        "thresholds": report["thresholds"],
        "policy": report["evidence_receipt"]["policy_sha"],
        "consensus": report["evidence_receipt"]["consensus_sha"],
        "sidecars": _digest(report["source_sidecar_hashes"]),
        "secondary": _digest(report["source_secondary_hashes"]),
    }


def recover_illustration_review(root: Path, report: dict) -> dict:
    receipt = _read(root / "illustration_bindings.json")
    previous = _baseline(receipt)
    current = report["review_dependencies"]
    if (not previous or receipt.get("status") != "validated"
            or not schema_major_matches(receipt.get("schema_version"), 1)):
        return _report(root, "illustration", ["no_validated_baseline"], {}, current)
    path = root / "illustration_decisions.json"
    decisions = _read(path)
    reasons = [f"{key}_changed" for key in current if key != "pages" and previous.get(key) != current[key]]
    if set(previous["pages"]) != set(current["pages"]):
        reasons.append("page_inventory_changed")
    if (not schema_major_matches(decisions.get("schema_version"), 1)
            or receipt.get("decision_content_sha256") != _digest(decisions.get("decisions"))):
        reasons.append("decisions_changed")
    if decisions.get("candidate_report_sha256") not in (report["report_sha256"], receipt.get("candidate_report_sha256")):
        reasons.append("unrecognized_decision_binding")
    if not reasons and decisions["candidate_report_sha256"] != report["report_sha256"]:
        atomic_write_json(path, {**decisions, "candidate_report_sha256": report["report_sha256"]})
    return _report(root, "illustration", reasons, previous, current)


def illustration_checkpoint_dependencies(report: dict, decisions: list) -> dict:
    if not report.get("review_dependencies"):
        return {}
    return {**seal_dependencies(report["review_dependencies"]), "decision_content_sha256": _digest(decisions)}
