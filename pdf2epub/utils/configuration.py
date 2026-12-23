"""Configuration loading and workflow policy validation."""
from pathlib import Path
from typing import Any, Dict, Mapping, Set
import yaml
from pdf2epub.pipeline_policy import BOOK_REVIEW_PIPELINES, PipelinePolicy, pipeline_kind

BASE_KEY = "base"


def _read_yaml_mapping(path: Path) -> Dict[str, Any]:
    with path.open("r", encoding="utf-8") as file:
        data = yaml.safe_load(file) or {}
    if not isinstance(data, Mapping):
        raise ValueError(f"configuration root must be a mapping: {path}")
    return dict(data)


def _resolve_base_path(config_path: Path, base_value: Any) -> Path:
    raw = str(base_value or "").strip()
    if not raw:
        raise ValueError(
            f"invalid `base` value in {config_path}: expected a relative or absolute file path"
        )
    candidate = Path(raw).expanduser()
    if not candidate.is_absolute():
        candidate = config_path.parent / candidate
    return candidate


def _load_with_base(config_path: Path, seen: Set[Path]) -> Dict[str, Any]:
    resolved = config_path.expanduser().resolve()
    if resolved in seen:
        chain = " -> ".join(str(path) for path in [*seen, resolved])
        raise ValueError(f"configuration base cycle detected: {chain}")
    if not resolved.is_file():
        raise FileNotFoundError(f"configuration file not found: {config_path}")

    data = _read_yaml_mapping(resolved)
    base_value = data.pop(BASE_KEY, None)
    if base_value is None:
        return data

    base_path = _resolve_base_path(resolved, base_value)
    base_data = _load_with_base(base_path, seen | {resolved})
    # Merge whole sections. Only the two book review switches are defaults
    # independent of language/model overrides. Never inherit them for other pipelines.
    merged = dict(base_data)
    merged.update(data)
    if data.get("mode") and "pipeline" not in data:
        merged.pop("pipeline", None)
    supports_review = pipeline_kind(merged) in BOOK_REVIEW_PIPELINES
    for section, key in (("translation", "argument_map"), ("proofreading", "enabled")):
        parent = base_data.get(section)
        local = data.get(section, {})
        if not isinstance(parent, Mapping) or key not in parent or not isinstance(local, Mapping) or key in local:
            continue
        values = dict(merged[section])
        if supports_review and (section != "translation" or values.get("require_entities", True)):
            values[key] = parent[key]
        else:
            values.pop(key, None)
        merged[section] = values
    return merged


def load_config(config_path: str = "config.yaml") -> Dict:
    """Load the nested YAML configuration, resolving an optional ``base`` file.

    A config may declare ``base: <path>``. The path is resolved relative to the
    declaring file, and the base document is shallow-merged underneath the
    current document except for pipeline-specific review switches. Bases may
    themselves declare a base; cycles fail loudly.
    """
    config = _load_with_base(Path(config_path), set())
    from pdf2epub.ocr_consensus import validate_ocr_config
    from pdf2epub.metadata_enrichment.options import validate_config as validate_metadata_config

    validate_ocr_config(config)
    validate_metadata_config(config)
    PipelinePolicy.from_config(config)
    return config
