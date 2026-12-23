"""Read-only validation of the accepted entity snapshot, independent of worker scheduling."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Mapping

from .entity_sources import _safe_output_path, validate_entity_source_manifest
from .workflow_contracts import sha256_file

ENTITY_BASELINE_FILE = "entity_completed_snapshot.json"


def _read_json(path: Path) -> dict[str, Any] | None:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError):
        return None
    return value if isinstance(value, dict) else None


def _load_accepted_entities(output_dir: Path, baseline: Mapping[str, Any]) -> dict[str, Any] | None:
    relative = baseline.get("accepted_file")
    digest = baseline.get("accepted_sha256")
    if not isinstance(relative, str) or not isinstance(digest, str):
        return None
    if Path(relative).as_posix() != f"entity_completed/{digest}.json":
        return None
    path = _safe_output_path(output_dir, relative)
    if path is None or not path.is_file() or sha256_file(path) != digest:
        return None
    return _read_json(path)


def configured_languages(config: Mapping[str, Any]) -> dict[str, str | None]:
    """An omitted source language allows EPUB detection even when the policy defaults to English."""
    translation = config.get("translation") or {}
    return {key: translation.get(key) for key in ("source_language", "target_language")}


def entity_languages(manifest: Mapping[str, Any], config: Mapping[str, Any]) -> tuple[str | None, str | None]:
    """Keep the prepared CLI/detected pair unless the book language settings changed."""
    if manifest.get("schema_version") != 2:
        from .pipeline_policy import PipelinePolicy

        policy = PipelinePolicy.from_config(config)
        return policy.source_language, policy.target_language
    configured = configured_languages(config)
    previous = manifest.get("configured_languages", configured)
    if not isinstance(previous, dict):
        raise ValueError("Invalid language settings. Prepare entities again")
    for key, setting in configured.items():
        language = manifest.get(key)
        if not isinstance(language, str) or not language.strip():
            raise ValueError("Invalid prepared entity languages. Prepare entities again")
        if setting != previous.get(key) and setting != language:
            raise ValueError("Book language settings changed. Prepare entities again")
    return manifest["source_language"], manifest["target_language"]


def entity_context_status(
    output_dir: Path,
    source_dir: Path,
    source_language: str | None = None,
    target_language: str | None = None,
    require_map: bool = False,
) -> tuple[bool, str]:
    """Return currentness and an operator-facing refresh/review reason."""
    output_dir, source_dir = Path(output_dir), Path(source_dir)
    entity_path = output_dir / "translation_entities.json"
    manifest = _read_json(output_dir / "entity_subagent_manifest.json")
    baseline = _read_json(output_dir / ENTITY_BASELINE_FILE)
    if not entity_path.is_file() or manifest is None or baseline is None:
        return False, "entity baseline or validated output is missing; prepare incremental/bootstrap review"
    try:
        from .entity_extractor import validate_entities

        data = _read_json(entity_path)
        if data is None or validate_entities(data, source_language=source_language, target_language=target_language):
            return False, "entity output is invalid"
        if require_map or manifest.get("argument_map"):
            from .argument_map import validate_notes

            if not manifest.get("argument_map"):
                return False, "argument map needs entity review"
            validate_notes(data.get("argument_map"), manifest.get("files", []))
        if validate_entity_source_manifest(manifest, output_dir, source_dir):
            return False, "entity source changed after preparation; rerun extract-entities"
        digest = sha256_file(entity_path)
        if baseline.get("entity_sha256") != digest:
            return False, "entity output changed after its completed validation"
        if _load_accepted_entities(output_dir, baseline) is None:
            return False, "completed entity snapshot is missing or corrupt"
        if baseline.get("origin") == "legacy_validated":
            if manifest.get("mode") == "legacy_reuse" and baseline.get("source_sha256") == manifest.get(
                "source_sha256"
            ):
                return True, "legacy validated entity baseline reused"
            return False, "legacy entity baseline requires incremental review"
        if data.get("metadata", {}).get("extraction_snapshot_id") != manifest.get("snapshot_id"):
            return False, "entity output is not bound to the prepared source snapshot"
        if baseline.get("entity_snapshot_id") != manifest.get("snapshot_id"):
            return False, "entity output has not been validated for the prepared source snapshot"
        return True, "entity glossary matches the completed source snapshot"
    except (OSError, UnicodeError, TypeError, ValueError):
        return False, "entity source or output snapshot is invalid"


def entity_context_is_current(
    output_dir: Path,
    source_dir: Path,
    source_language: str | None = None,
    target_language: str | None = None,
    require_map: bool = False,
) -> bool:
    return entity_context_status(output_dir, source_dir, source_language, target_language, require_map)[0]
