"""Contracts for model-authored footnote semantic reviews during PDF polish.

The local validator checks evidence shape and freshness. It does not decide
whether prose belongs to a footnote; that decision remains with the reviewer
and, when needed, the upstream footnote workflow.
"""
from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from typing import Any, Mapping


SCHEMA_VERSION = 1
SIDECAR_DIRECTORY = "polish_footnote_reviews"
REFLOW_FILENAME = "polish_footnote_reflow.json"
REFLOW_SCHEMA_VERSION = 1
MAX_REFLOW_ROUNDS = 2
_REFLOW_TASK = "polish_reflow"
_REFLOW_KIND = "reflow"
_FOOTNOTE_TOKEN = re.compile(r"\[\^([^\]\r\n]+)\]")
_HEX = re.compile(r"^[0-9a-f]{64}$")
_EXCERPT_CHAR_TRANSLATION = str.maketrans({
    "\u2018": "'",
    "\u2019": "'",
    "\u201c": '"',
    "\u201d": '"',
    "\u2013": "-",
    "\u2014": "-",
    "\u2212": "-",
})
_UPSTREAM_CLOSING_OUTCOMES = frozenset({
    "confirmed_not_a_footnote",
    "legitimate_non_footnote",
    "truncated_source_exception",
    "deferred_to_polish",
})


def normalize_excerpt_text(text: Any) -> str:
    """Collapse whitespace so cosmetic Reviewer edits keep one identity."""
    return " ".join(str(text or "").split())


def _normalize_for_excerpt_match(text: str) -> str:
    """Normalize whitespace, smart quotes, and Unicode dashes for excerpt checks."""
    return " ".join(text.translate(_EXCERPT_CHAR_TRANSLATION).split())


def _is_omitted_or_empty(value: Any) -> bool:
    return value is None or (isinstance(value, str) and not value.strip())


def polish_issue_task_id(filename: str, issue: Mapping[str, Any]) -> str:
    """Compute the content-addressed upstream footnote audit task_id.

    Identity binds the file, the exact Polish source hash, and the normalized
    source excerpt. Rewording an ``issue_id`` or changing only whitespace inside
    the quoted excerpt does not create a new review task.
    """
    identity = "\0".join((
        str(filename),
        str(issue.get("source_sha256") or ""),
        normalize_excerpt_text(issue.get("source_excerpt")),
    ))
    return "fra-" + hashlib.sha256(identity.encode("utf-8")).hexdigest()[:20]


def _upstream_resolved_issue_task_ids(
    output_dir: Path,
    filename: str,
    issues: list[Mapping[str, Any]],
    config: Mapping[str, Any] | None = None,
) -> list[str]:
    """Return upstream-closed task IDs when a current footnote_normalization closed every issue."""
    if not issues:
        return []
    root = Path(output_dir)
    from .refine.footnote_status import footnote_normalization_is_current

    if not footnote_normalization_is_current(root, config=config):
        return []
    attempt_path = root / "footnote_normalization_attempt.json"
    try:
        attempt = json.loads(attempt_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError):
        attempt = {}
    if isinstance(attempt, Mapping) and attempt.get("valid") is False:
        return []
    norm_path = root / "footnote_normalization.json"
    try:
        norm = json.loads(norm_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError):
        return []
    if not isinstance(norm, Mapping) or norm.get("valid") is not True:
        return []

    closed_task_ids: set[str] = set()
    for candidate_path, keys in (
        (root / "footnote_result_audit.json", ("applied_result_audit_reviews", "reviewed_tasks", "result_audit_reviews")),
        (root / "footnote_decision_validation.json", ("result_audit_reviews",)),
        (norm_path, ("applied_result_audit_reviews", "result_audit_reviews")),
    ):
        try:
            payload = json.loads(candidate_path.read_text(encoding="utf-8"))
        except (OSError, UnicodeError, json.JSONDecodeError):
            continue
        if not isinstance(payload, Mapping):
            continue
        for key in keys:
            rows = payload.get(key)
            if not isinstance(rows, list):
                continue
            for row in rows:
                if not isinstance(row, Mapping):
                    continue
                task_id = str(row.get("task_id") or "").strip()
                outcome = str(row.get("outcome") or "").strip()
                if task_id and outcome in _UPSTREAM_CLOSING_OUTCOMES:
                    closed_task_ids.add(task_id)

    expected_task_ids = [polish_issue_task_id(filename, issue) for issue in issues]
    if expected_task_ids and all(tid in closed_task_ids for tid in expected_task_ids):
        return sorted(set(expected_task_ids))
    return []


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def footnote_identities(text: str) -> list[str]:
    """Return stable marker identities found in references or definitions."""
    from .refine.footnote_result_audit import _visible

    text = _visible(text)
    return sorted({match.group(1).strip() for match in _FOOTNOTE_TOKEN.finditer(text) if match.group(1).strip()})


def semantic_context_sha256(
    *, unit_context_sha256: str | None = None,
    boundary_context_sha256: str | None = None,
) -> str:
    """Bind the review to exact cross-file boundary context inputs.

    Advisory footnote unit_context files are intentionally excluded so edits in
    one chapter part do not cascade-invalidate unchanged sibling parts.
    """
    _ = unit_context_sha256
    payload = {
        "boundary_context_sha256": boundary_context_sha256 or "",
    }
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _reflow_signals(
    filename: str,
    *,
    source_sha256: str = "",
    target_sha256: str = "",
    context_sha256: str = "",
    task_ids: Any = (),
) -> dict[str, Any]:
    ids = sorted({str(item) for item in (task_ids or []) if str(item)})
    detail = {
        "source_sha256": str(source_sha256 or ""),
        "target_sha256": str(target_sha256 or ""),
        "context_sha256": str(context_sha256 or ""),
        "task_ids": ids,
    }
    # Only machine-stable evidence participates: reviewer wording and issue order
    # do not turn a repeated validation into another attempted repair.
    evidence = json.dumps(detail, sort_keys=True, separators=(",", ":"))
    evidence_hash = hashlib.sha256(evidence.encode("utf-8")).hexdigest()
    return {
        "file": str(filename),
        "kind": _REFLOW_KIND,
        "evidence_hash": evidence_hash,
        "detail": detail,
    }


def review_reflow_inputs(filename: str, review: Mapping[str, Any]) -> dict[str, Any]:
    """Use the same evidence when recording a round and rechecking its receipt."""
    return {
        "source_sha256": review["source_sha256"],
        "target_sha256": review["target_sha256"],
        "context_sha256": review["context_sha256"],
        "task_ids": [polish_issue_task_id(filename, issue) for issue in review["issues"]],
    }


def _reflow_projection(entry: Any) -> dict[str, Any]:
    detail = getattr(entry, "detail", {}) or {}
    return {
        "rounds": int(getattr(entry, "retry_count", 0) or 0),
        "escalated": bool(getattr(entry, "is_human_required", False)),
        "state": str(getattr(entry, "state", "") or ""),
        "source_sha256": str(detail.get("source_sha256") or ""),
        "task_ids": list(detail.get("task_ids") or []),
    }


def exhausted_reflow_is_current(
    output_dir: Path,
    filename: str,
    review: Mapping[str, Any],
    recorded_reflow: Any,
) -> bool:
    """Verify the advisory against the persisted round without advancing it."""
    from .review_escalation import escalation_for

    if (
        review.get("contract_valid") is not True
        or review.get("status") != "issues"
        or not review.get("sidecar_sha256")
        or not isinstance(recorded_reflow, Mapping)
        or recorded_reflow.get("advisory_exhausted") is not True
    ):
        return False
    entry = escalation_for(output_dir, task=_REFLOW_TASK, file=filename, kind=_REFLOW_KIND)
    if (
        entry is None or not entry.is_human_required
        or entry.retry_count <= MAX_REFLOW_ROUNDS
        or (entry.task, entry.file, entry.kind) != (_REFLOW_TASK, filename, _REFLOW_KIND)
    ):
        return False
    expected = _reflow_signals(filename, **review_reflow_inputs(filename, review))
    return (
        entry.last_seen_hash == expected["evidence_hash"]
        and entry.detail == expected["detail"]
        and all(recorded_reflow.get(key) == value for key, value in _reflow_projection(entry).items())
    )


def load_reflow_state(output_dir: Path) -> dict[str, Any]:
    """Project the shared escalation receipt onto polish reflow rounds.

    The rounds live in ``review_escalation.json`` so deleting and rebuilding the
    polish manifest cannot reset how many reflow rounds a file consumed.
    """
    from .review_escalation import load_review_escalations

    files: dict[str, dict[str, Any]] = {}
    for (task, filename, kind), entry in load_review_escalations(output_dir).items():
        if task == _REFLOW_TASK and kind == _REFLOW_KIND and entry.state != "resolved":
            files[filename] = _reflow_projection(entry)
    return {
        "schema_version": REFLOW_SCHEMA_VERSION,
        "max_rounds": MAX_REFLOW_ROUNDS,
        "files": files,
    }


def record_reflow_round(
    output_dir: Path,
    filename: str,
    *,
    source_sha256: str = "",
    target_sha256: str = "",
    context_sha256: str = "",
    task_ids: Any = (),
) -> dict[str, Any]:
    """Count one polish->footnote reflow round for a file.

    ``escalated`` becomes true once the configured bound is exceeded.  The
    counter is keyed by file and advances only when its source, target, context,
    or normalized issue identity changes. Repeated validation of the same review
    evidence is idempotent.
    """
    from .review_escalation import record_review_signals

    recorded = record_review_signals(
        output_dir,
        task=_REFLOW_TASK,
        signals=[_reflow_signals(
            filename, source_sha256=source_sha256, target_sha256=target_sha256,
            context_sha256=context_sha256, task_ids=task_ids,
        )],
        # Two full reflow rounds are allowed; the third detection escalates.
        escalate_after=MAX_REFLOW_ROUNDS + 1,
        increment_same_hash=False,
    )
    entry = recorded.get((_REFLOW_TASK, str(filename), _REFLOW_KIND))
    return _reflow_projection(entry) if entry is not None else {"rounds": 0, "escalated": False}


def clear_reflow_round(output_dir: Path, filename: str) -> None:
    """Drop a converged file's reflow counter after a clean semantic review."""
    from .review_escalation import resolve_signals

    resolve_signals(
        output_dir,
        task=_REFLOW_TASK,
        signals=[{"file": str(filename), "kind": _REFLOW_KIND}],
    )


def reset_reflow_round(output_dir: Path, filename: str) -> None:
    """Reset one escalated file after explicit human authorization."""
    from .review_escalation import authorize_retry

    authorize_retry(
        output_dir,
        task=_REFLOW_TASK,
        files=[str(filename)],
    )


def escalated_reflow_files(output_dir: Path) -> dict[str, dict[str, Any]]:
    """Return files whose polish->footnote loop already exceeded its rounds."""
    state = load_reflow_state(output_dir)
    return {
        name: dict(entry)
        for name, entry in state["files"].items()
        if entry.get("escalated") is True
    }


def build_semantic_review_contract(
    filename: str,
    source_text: str,
    *,
    unit_context_sha256: str | None = None,
    boundary_context_sha256: str | None = None,
    has_boundary_context: bool | None = None,
    sidecar_directory: str = SIDECAR_DIRECTORY,
) -> dict[str, Any]:
    """Build the expected per-file contract placed in the polish manifest."""
    source_hash = sha256_text(source_text)
    safe_stem = Path(filename).stem
    return {
        "schema_version": SCHEMA_VERSION,
        "file": filename,
        "sidecar": f"{sidecar_directory}/{safe_stem}.json",
        "source_sha256": source_hash,
        "context_sha256": semantic_context_sha256(
            unit_context_sha256=unit_context_sha256,
            boundary_context_sha256=boundary_context_sha256,
        ),
        "unit_context_sha256": unit_context_sha256 or "",
        "boundary_context_sha256": boundary_context_sha256 or "",
        "expected_note_ids": footnote_identities(source_text),
        "has_boundary_context": (
            bool(boundary_context_sha256)
            if has_boundary_context is None
            else bool(has_boundary_context)
        ),
        "coverage_requirements": {
            "body_reviewed": True,
            "definitions_reviewed": True,
            "cross_boundary_reviewed": True,
        },
    }


def _nonempty_string(value: Any) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _valid_hash(value: Any) -> bool:
    return isinstance(value, str) and bool(_HEX.fullmatch(value))


def validate_semantic_review_sidecar(
    sidecar_path: Path,
    contract: Mapping[str, Any],
    *,
    source_text: str,
    target_text: str,
) -> dict[str, Any]:
    """Validate an optional model-authored review sidecar against current data.

    Clean polish files do not need to write an empty sidecar; a missing sidecar
    file resolves as an implicit ``clear`` review. When a sidecar file is
    present, its hashes and any reported issues are validated strictly.
    """
    errors: list[str] = []
    warnings: list[str] = []
    stale_fields: list[str] = []
    expected_source = sha256_text(source_text)
    expected_target = sha256_text(target_text)
    expected_context = contract.get("context_sha256")
    if contract.get("source_sha256") != expected_source:
        errors.append("prepared source changed after semantic review contract creation")
        stale_fields.append("contract.source_sha256")

    path = Path(sidecar_path)
    if not path.exists():
        return {
            "valid": not errors,
            "contract_valid": not errors,
            "status": "clear",
            "implicit_clear": True,
            "errors": errors,
            "warnings": warnings,
            "stale_fields": sorted(set(stale_fields)),
            "issues": [],
            "source_sha256": expected_source,
            "target_sha256": expected_target,
            "context_sha256": expected_context,
        }

    try:
        raw_review = path.read_bytes()
        data = json.loads(raw_review.decode("utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        return {"valid": False, "contract_valid": False, "errors": [f"review sidecar is missing or unreadable: {exc}"], "warnings": [], "stale_fields": []}
    if not isinstance(data, Mapping):
        return {"valid": False, "contract_valid": False, "errors": ["review sidecar must be a JSON object"], "warnings": [], "stale_fields": []}

    if contract.get("schema_version") != SCHEMA_VERSION or data.get("schema_version") != SCHEMA_VERSION:
        errors.append("review contract or sidecar schema version is unsupported")
    filename = str(contract.get("file") or "")
    if data.get("file") != filename:
        errors.append("review sidecar file identity does not match the assigned file")
    for key, expected in (
        ("source_sha256", expected_source),
        ("target_sha256", expected_target),
        ("context_sha256", expected_context),
    ):
        raw_value = data.get(key)
        if _is_omitted_or_empty(raw_value):
            if not _valid_hash(expected):
                errors.append(f"review contract {key} is missing or malformed")
                stale_fields.append(key)
            continue
        if not _valid_hash(expected) or raw_value != expected:
            errors.append(f"review sidecar {key} is malformed or stale")
            stale_fields.append(key)

    status = data.get("status")
    if not isinstance(status, str) or status not in {"clear", "issues"}:
        errors.append("review sidecar status must be clear or issues")

    issues = data.get("issues", [])
    if not isinstance(issues, list):
        errors.append("review sidecar issues must be a list")
        issues = []
    normalized_source = _normalize_for_excerpt_match(source_text)
    normalized_target = _normalize_for_excerpt_match(target_text)
    normalized_issues: list[dict[str, Any]] = []
    issue_ids: set[str] = set()
    for index, item in enumerate(issues):
        if not isinstance(item, Mapping):
            errors.append(f"issue {index + 1} must be an object")
            continue
        normalized_item = dict(item)
        issue_id = item.get("issue_id")
        if _is_omitted_or_empty(issue_id):
            issue_id = f"issue-{index + 1}"
            normalized_item["issue_id"] = issue_id
        if _nonempty_string(issue_id):
            if issue_id in issue_ids:
                errors.append(f"issue {index + 1} duplicates issue_id")
            issue_ids.add(issue_id)
        for key in ("code", "source_excerpt", "target_excerpt", "reason"):
            if not _nonempty_string(item.get(key)):
                errors.append(f"issue {index + 1} requires {key}")
        if "unit_id" not in normalized_item:
            normalized_item["unit_id"] = None
        issue_file = item.get("file")
        if _is_omitted_or_empty(issue_file):
            normalized_item["file"] = filename
        elif issue_file != filename:
            errors.append(f"issue {index + 1} requires the assigned file identity")
        for key, expected in (
            ("source_sha256", expected_source),
            ("target_sha256", expected_target),
            ("context_sha256", expected_context),
        ):
            raw_value = item.get(key)
            if _is_omitted_or_empty(raw_value):
                normalized_item[key] = expected
            elif raw_value != expected:
                errors.append(f"issue {index + 1} {key} is malformed or stale")
                stale_fields.append(f"issues.{key}")
        source_excerpt = item.get("source_excerpt")
        target_excerpt = item.get("target_excerpt")
        excerpt_verified = True
        if _nonempty_string(source_excerpt):
            norm_source_excerpt = _normalize_for_excerpt_match(source_excerpt)
            if norm_source_excerpt not in normalized_source:
                excerpt_verified = False
                warnings.append(
                    f"issue {index + 1} ({issue_id}) source_excerpt was not found in source text after normalization"
                )
        if _nonempty_string(target_excerpt):
            norm_target_excerpt = _normalize_for_excerpt_match(target_excerpt)
            if norm_target_excerpt not in normalized_target:
                excerpt_verified = False
                warnings.append(
                    f"issue {index + 1} ({issue_id}) target_excerpt was not found in target text after normalization"
                )
        normalized_item["excerpt_verified"] = excerpt_verified
        normalized_issues.append(normalized_item)
    if status == "clear" and issues:
        errors.append("clear review status cannot contain issues")
    if status == "issues" and not issues:
        errors.append("issues review status requires at least one issue")

    splits = data.get("reviewed_index_splits")
    if "reviewed_index_splits" in data:
        from .special_role_audit import reviewed_index_source

        if status != "clear" or issues != []:
            errors.append("reviewed_index_splits requires an explicit clear sidecar without issues")
        try:
            reviewed_index_source(source_text, target_text, splits)
        except ValueError as exc:
            errors.append(str(exc))

    return {
        "valid": not errors and status == "clear",
        "contract_valid": not errors,
        "status": status,
        "implicit_clear": False,
        "sidecar_sha256": hashlib.sha256(raw_review).hexdigest(),
        **({"reviewed_index_splits": splits} if splits and not errors else {}),
        "errors": errors,
        "warnings": warnings,
        "stale_fields": sorted(set(stale_fields)),
        "issues": normalized_issues,
        "source_sha256": expected_source,
        "target_sha256": expected_target,
        "context_sha256": expected_context,
    }


def validate_prepared_file_review(
    output_dir: Path,
    filename: str,
    *,
    source_text: str,
    target_text: str,
    required: bool,
    config: Mapping[str, Any] | None = None,
) -> dict[str, Any] | None:
    """Load and verify the prepared manifest contract for one polish file."""
    manifest_path = Path(output_dir) / "polish_subagent_manifest.json"
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError):
        if required:
            return {"valid": False, "contract_valid": False, "status": "missing", "errors": ["prepared semantic review manifest is missing or unreadable"], "issues": []}
        return None
    root = Path(output_dir).resolve()
    if not isinstance(manifest, Mapping) or manifest.get("task") != "polish":
        return {"valid": False, "contract_valid": False, "status": "missing", "errors": ["prepared semantic review manifest task is not polish"], "issues": []}
    semantic = manifest.get("footnote_semantics") if isinstance(manifest, Mapping) else None
    if not isinstance(semantic, Mapping) or semantic.get("enabled") is not True:
        if required:
            return {"valid": False, "contract_valid": False, "status": "missing", "errors": ["prepared manifest has no required footnote semantic review contract"], "issues": []}
        return None
    contracts = semantic.get("files")
    contract = contracts.get(filename) if isinstance(contracts, Mapping) else None
    if not isinstance(contract, Mapping):
        return {"valid": False, "contract_valid": False, "status": "missing", "errors": ["assigned file has no semantic review contract"], "issues": []}
    errors: list[str] = []
    stale_fields: list[str] = []
    unit_hashes = manifest.get("unit_context_sha256", {})
    boundary_hashes = manifest.get("boundary_context_sha256", {})
    boundary_sources = manifest.get("boundary_context_sources", {})
    unit_hash = unit_hashes.get(filename) if isinstance(unit_hashes, Mapping) else None
    boundary_hash = boundary_hashes.get(filename) if isinstance(boundary_hashes, Mapping) else None
    boundary_links = boundary_sources.get(filename, []) if isinstance(boundary_sources, Mapping) else []
    has_boundary = isinstance(boundary_links, list) and bool(boundary_links)
    expected = build_semantic_review_contract(
        filename, source_text, unit_context_sha256=unit_hash,
        boundary_context_sha256=boundary_hash,
        has_boundary_context=has_boundary,
    )
    for key in ("source_sha256", "context_sha256", "boundary_context_sha256", "expected_note_ids", "has_boundary_context", "sidecar", "coverage_requirements"):
        if contract.get(key) != expected.get(key):
            errors.append(f"prepared semantic review contract {key} is stale or inconsistent")
            stale_fields.append(f"contract.{key}")
    parent_source_hashes = manifest.get("source_sha256", {})
    if not isinstance(parent_source_hashes, Mapping) or parent_source_hashes.get(filename) != expected["source_sha256"]:
        errors.append("parent prepared source hash is missing or stale")
        stale_fields.append("manifest.source_sha256")
    sidecar_relative = contract.get("sidecar")
    if not isinstance(sidecar_relative, str):
        errors.append("prepared semantic review sidecar path is malformed")
        sidecar = root / "__missing_semantic_review__.json"
    else:
        sidecar_candidate = Path(sidecar_relative)
        unresolved_sidecar = sidecar_candidate if sidecar_candidate.is_absolute() else root / sidecar_candidate
        sidecar = unresolved_sidecar.resolve()
        try:
            relative_candidate = unresolved_sidecar.relative_to(root)
            if unresolved_sidecar.is_symlink() or any(
                (root / part).is_symlink()
                for part in relative_candidate.parents
                if str(part) != "."
            ):
                errors.append("prepared semantic review sidecar may not traverse symlinks")
        except ValueError:
            pass
        if sidecar != root and root not in sidecar.parents:
            errors.append("prepared semantic review sidecar path escapes output workspace")
            sidecar = root / "__missing_semantic_review__.json"
    result = validate_semantic_review_sidecar(
        sidecar, contract, source_text=source_text, target_text=target_text,
    )
    if result.get("reviewed_index_splits"):
        roles = manifest.get("file_roles")
        if not isinstance(roles, Mapping) or roles.get(filename) != "index":
            errors.append("reviewed_index_splits is restricted to prepared index units")
    if errors:
        result["errors"] = errors + list(result.get("errors", []))
        result["valid"] = False
        result["contract_valid"] = False
    elif result.get("contract_valid") is True and result.get("status") == "issues":
        resolved_ids = _upstream_resolved_issue_task_ids(
            root, filename, result.get("issues", []), config=config,
        )
        if resolved_ids:
            result["valid"] = True
            result["resolved_by_upstream_audit"] = True
            result["resolved_issue_task_ids"] = resolved_ids
    result["stale_fields"] = sorted(set([*result.get("stale_fields", []), *stale_fields]))
    result["sidecar"] = str(sidecar_relative or "")
    result.setdefault("sidecar_sha256", None)
    return result


__all__ = [
    "MAX_REFLOW_ROUNDS", "REFLOW_FILENAME", "REFLOW_SCHEMA_VERSION",
    "SCHEMA_VERSION", "SIDECAR_DIRECTORY", "build_semantic_review_contract",
    "clear_reflow_round", "escalated_reflow_files", "exhausted_reflow_is_current",
    "footnote_identities", "load_reflow_state", "normalize_excerpt_text",
    "polish_issue_task_id", "record_reflow_round", "reset_reflow_round",
    "review_reflow_inputs", "semantic_context_sha256", "sha256_text",
    "validate_semantic_review_sidecar",
    "validate_prepared_file_review",
]
