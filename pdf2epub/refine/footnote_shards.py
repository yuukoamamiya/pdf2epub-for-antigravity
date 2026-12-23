"""Scoped footnote handoffs and atomic, evidence-checked decision assembly."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Mapping

from ..batching_service import batching_config, dispatch_thresholds
from ..worker_grouping import plan_waves
from ..workflow_contracts import atomic_write_json, atomic_write_text, schema_major_matches, sha256_file
from .footnote_continuation_review import validate_continuation_review_decisions
from .footnote_contracts import FOOTNOTE_PREPARE_SCHEMA_VERSION
from .footnote_handoff_prompt import render_review_prompt
from .footnote_result_review import validate_result_audit_reviews
from .footnote_shard_plan import digest, inside, plan_review_shards
from .footnote_validation_audit import (
    audit_region_decisions,
    candidate_index,
    normalize_decisions,
    required_review_addresses,
)
from .footnote_validation_evidence import load_candidate_full_texts, validate_candidate_evidence

_FIELDS = ("decisions", "region_audits", "continuation_reviews", "result_audit_reviews")


def _review_input_hash(report: Mapping[str, Any]) -> str:
    # These three result fields are added by the formal validator after merge.
    outputs = {"decisions", "decisions_status", "result_audit_reviews"}
    return digest({key: value for key, value in report.items() if key not in outputs})


def _read(path: Path) -> dict:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, ValueError) as exc:
        raise ValueError(f"Missing or unreadable footnote file: {path.name}") from exc
    if not isinstance(value, dict):
        raise ValueError(f"Expected a JSON object: {path.name}")
    return value


def _artifacts(data, stats):
    assignment = digest(data)
    worker_id = f"footnote-{assignment[:16]}"
    folder = f"footnote_worker_handoffs/{worker_id}"
    item = {
        "worker_id": worker_id,
        "manifest": f"{folder}/manifest.json",
        "prompt": f"{folder}/prompt.md",
        "decision_file": f"{folder}/decisions.json",
        "assignment_sha256": assignment,
        "assigned_files": [f"{folder}/decisions.json"],
        "candidate_count": len(data["assigned_candidates"]),
        "region_count": len(data["regions"]),
        **stats,
    }
    return item, {**data, "worker_id": worker_id, "assignment_sha256": assignment,
                  "decision_file": item["decision_file"]}


def _prompt(item, scope, model):
    pages = [
        {**page, "footnote_regions": [
            {**region, "disposition": "visual_audit_required"}
            for region in scope["regions"] if region["page"] == page["page"]
        ]}
        for page in scope["visual_pages"]
    ]
    return render_review_prompt(
        "Scoped footnote review", {**scope, "pages": pages, "review_pages": scope["evidence_pages"]},
        ambiguity_count=0, page_review_required=True,
        audit={"findings": scope["result_audit_tasks"]}, recovery_required=False,
        polish_semantic_blockers=[], model=model, scoped_worker=item,
    )


def _checked_response(root, scope, candidates, report):
    response = _read(inside(root, scope["decision_file"]))
    if (not schema_major_matches(response.get("schema_version"), FOOTNOTE_PREPARE_SCHEMA_VERSION)
            or response.get("assignment_sha256") != scope["assignment_sha256"]):
        raise ValueError("Stale footnote assignment or decision schema")
    for field in _FIELDS:
        rows = response.setdefault(field, [])
        if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
            raise ValueError(f"Invalid footnote worker {field}")
    regions = {row["region_id"]: set(row["candidate_refs"]) for row in scope["regions"]}
    _, nested, _, errors = audit_region_decisions(response, set(regions))
    if errors:
        raise ValueError("; ".join(errors))
    for audit in response["region_audits"]:
        for decision in audit["decisions"]:
            if not isinstance(decision, dict):
                raise ValueError("Invalid nested block decision")
            ref = f"{decision.get('page')}:{decision.get('source', 'primary')}:{decision.get('block')}"
            if ref not in regions[audit["region_id"]]:
                raise ValueError(f"Decision outside its assigned region: {ref}")
    rows = [*response["decisions"], *nested]
    segmented = {
        (row.get("page"), row.get("source", "primary"), row.get("block"))
        for row in rows if "segments" in row
    }
    if segmented:
        texts, errors = load_candidate_full_texts(root, report, segmented & candidates.keys())
        if errors:
            raise ValueError("; ".join(errors))
        for address, text in texts.items():
            candidates[address] = {**candidates[address], "text": text}
    normalized, errors, _, seen = normalize_decisions(rows, candidates)
    if errors:
        raise ValueError("; ".join(errors))
    supplied = {f"{p}:{s}:{b}" for p, s, b in seen}
    required = set(scope["assigned_candidates"])
    if required - supplied or supplied - required - set(scope["optional_candidates"]):
        raise ValueError("Missing or unassigned footnote block decisions")
    if response["continuation_reviews"] and not scope["continuation_reviews"]:
        raise ValueError("Unassigned continuation review")
    _, gap_errors = validate_continuation_review_decisions(
        root, scope["continuation_reviews"], response["continuation_reviews"],
    )
    _, audit_errors = validate_result_audit_reviews(
        root, scope["result_audit_tasks"], response["result_audit_reviews"], ordinary_decisions=normalized,
    )
    if gap_errors or audit_errors:
        raise ValueError("; ".join(gap_errors + audit_errors))
    return {field: response[field] for field in _FIELDS}


def prepare_review_shards(root, report, manifest, config):
    """Refresh just the dispatch projection; previous worker outputs are immutable inputs."""
    candidates = candidate_index(report)
    handoffs = []
    pending = []
    stats = {}
    _, extreme = dispatch_thresholds(batching_config(config))
    if manifest["page_review_required"]:
        for data, cost in plan_review_shards(root, report, config):
            item, scope = _artifacts(data, cost)
            atomic_write_json(inside(root, item["manifest"]), scope)
            atomic_write_text(inside(root, item["prompt"]), _prompt(item, scope, manifest["model"]))
            try:
                _checked_response(root, scope, candidates, report)
            except (ValueError, TypeError, KeyError):
                item["status"] = "pending"
                pending.append({"worker_id": item["worker_id"], "files": item["assigned_files"]})
                # Indivisible image/byte overflows need the single-worker
                # wave too. Preserve actual token estimates on the handoff.
                stats[item["decision_file"]] = (
                    {"estimated_tokens": extreme} if cost["oversize_reasons"] else cost
                )
            else:
                item["status"] = "completed"
            handoffs.append(item)
    manifest.update({
        "worker_handoffs": handoffs,
        "pending_files": list(stats),
        "dispatch_plan": plan_waves(pending, stats, config or {}),
        "review_shard_version": 1,
        "review_input_sha256": _review_input_hash(report),
        "visual_audit_sha256": sha256_file(root / "footnote_visual_audit_manifest.json"),
    })


def merge_footnote_decisions(
    output_dir: Path, *, config: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Recompute the plan from current evidence before publishing any decisions."""
    root = Path(output_dir)
    manifest = _read(root / "footnote_subagent_manifest.json")
    report = _read(root / "footnote_candidates.json")
    if manifest.get("review_shard_version") != 1:
        raise ValueError("Missing current shard contract; rerun footnote-prepare")
    evidence = validate_candidate_evidence(
        root, report, config, verify_hashes=bool(manifest.get("page_review_required")),
    )
    if evidence["errors"]:
        raise ValueError("; ".join(evidence["errors"]))
    merged = _assemble(root, manifest, report, config)
    if merged is None:
        return {"valid": True, "status": "not_applicable", "worker_count": 0, "decision_count": 0}
    count = len(merged["decisions"]) + sum(len(region["decisions"]) for region in merged["region_audits"])
    atomic_write_json(inside(root, "footnote_decisions.json"), merged)
    for worker in manifest["worker_handoffs"]:
        worker["status"] = "completed"
    manifest.update({"pending_files": [], "dispatch_plan": []})
    atomic_write_json(inside(root, "footnote_subagent_manifest.json"), manifest)
    return {"valid": True, "status": "merged", "worker_count": len(merged["shard_assignments"]), "decision_count": count}


def verify_merged_decisions(root: Path, report: Mapping[str, Any], decisions: Mapping[str, Any], config) -> None:
    """Do not let a previous merge authorize a different set of worker outputs."""
    manifest_path = root / "footnote_subagent_manifest.json"
    manifest = _read(manifest_path) if manifest_path.is_file() else {}
    workers = manifest.get("worker_handoffs") or []
    if "shard_assignments" not in decisions and len(workers) <= 1:
        # Existing unsharded single-reviewer files retain their normal audit.
        return
    if manifest.get("review_shard_version") != 1 or _assemble(root, manifest, report, config) != decisions:
        raise ValueError("Footnote decisions do not match current scoped reviews; rerun footnote-merge")


def _assemble(root, manifest, report, config):
    if _review_input_hash(report) != manifest.get("review_input_sha256"):
        raise ValueError("Footnote review inputs changed; rerun footnote-prepare")
    visual_path = root / "footnote_visual_audit_manifest.json"
    if not visual_path.is_file() or sha256_file(visual_path) != manifest.get("visual_audit_sha256"):
        raise ValueError("Visual audit manifest changed; rerun footnote-prepare")
    expected = [_artifacts(*pair) for pair in plan_review_shards(root, report, config)]
    handoffs = manifest.get("worker_handoffs")
    if not isinstance(handoffs, list) or len(handoffs) != len(expected):
        raise ValueError("Missing or duplicate footnote worker assignments")
    if not expected:
        return None

    owned = [address for _, scope in expected for address in scope["assigned_candidates"]]
    required = {f"{p}:{s}:{b}" for p, s, b in required_review_addresses(report)}
    if set(owned) != required or len(owned) != len(required):
        raise ValueError("Incomplete or overlapping footnote candidate ownership")
    for field, identity in (
        ("regions", "region_id"),
        ("continuation_reviews", "task_id"),
        ("result_audit_tasks", "task_id"),
    ):
        keys = [task[identity] for _, scope in expected for task in scope[field]]
        if len(keys) != len(set(keys)):
            raise ValueError(f"Duplicate footnote task ownership: {field}")

    merged = {"schema_version": FOOTNOTE_PREPARE_SCHEMA_VERSION, **{field: [] for field in _FIELDS}}
    candidates = candidate_index(report)
    errors = []
    for (item, scope), recorded in zip(expected, handoffs):
        if not isinstance(recorded, dict) or any(recorded.get(k) != v for k, v in item.items()):
            raise ValueError("Stale or altered footnote shard plan; rerun footnote-prepare")
        if _read(inside(root, item["manifest"])) != scope:
            raise ValueError(f"Changed worker manifest: {item['worker_id']}")
        try:
            payload = _checked_response(root, scope, candidates, report)
        except (ValueError, KeyError, TypeError) as exc:
            errors.append(f"{item['worker_id']}: {exc}")
            continue
        for field, rows in payload.items():
            merged[field].extend(rows)
    if errors:
        raise ValueError("; ".join(errors))
    merged["shard_assignments"] = [item["assignment_sha256"] for item, _ in expected]
    return merged
