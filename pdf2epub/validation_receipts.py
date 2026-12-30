"""Read-only freshness checks for validated Markdown stages."""

from __future__ import annotations

from pdf2epub.workflow_contracts import sha256_file
import json
from pathlib import Path
from typing import Any, Dict, Mapping, Optional

from .workflow_contracts import (
    markdown_validation_schema_version,
    schema_major_matches,
    sha256_text,
)
from .utils.fingerprints import pages_fingerprint

# Compatibility alias for older diagnostic integrations.
_pages_fingerprint = pages_fingerprint


def markdown_directory_sha256(directory: Path) -> Dict[str, str]:
    """Return the exact SHA-256 inventory of Markdown files in *directory*."""
    directory = Path(directory)
    if not directory.is_dir():
        return {}
    return {
        path.name: sha256_file(path)
        for path in sorted(directory.glob("*.md"))
        if path.is_file()
    }


def _file_sha256_or_none(path: Path) -> Optional[str]:
    try:
        return sha256_file(Path(path))
    except OSError:
        return None


def _current_refinement_pages_sha256(
    output_dir: Path,
    config_path: Path,
    config: Mapping[str, Any] | None = None,
) -> Optional[str]:
    """Hash the active refinement page source without raw fallback."""
    try:
        from .ocr_correction import select_refinement_pages
        from .utils.configuration import load_config

        loaded_config = (
            dict(config)
            if isinstance(config, Mapping)
            else load_config(str(config_path))
        )
        pages_dir, _ = select_refinement_pages(
            output_dir,
            require_correction=True,
            config=loaded_config,
        )
    except (OSError, UnicodeError, TypeError, ValueError):
        return None
    return pages_fingerprint(pages_dir)


def _build_relevant_config_subset(config: Mapping[str, Any]) -> Dict[str, Any]:
    """Return only configuration fields that can alter validated build outputs."""
    footnotes = (
        config.get("footnotes") if isinstance(config.get("footnotes"), Mapping) else {}
    )
    translation = (
        config.get("translation")
        if isinstance(config.get("translation"), Mapping)
        else {}
    )
    dynamic_terminology = (
        translation.get("dynamic_terminology")
        if isinstance(translation.get("dynamic_terminology"), Mapping)
        else {}
    )
    ocr = config.get("ocr") if isinstance(config.get("ocr"), Mapping) else {}
    metadata_enrichment = (
        config.get("metadata_enrichment")
        if isinstance(config.get("metadata_enrichment"), Mapping)
        else {}
    )
    return {
        "pipeline": config.get("pipeline"),
        "title": config.get("title"),
        "footnotes.mode": footnotes.get("mode"),
        "translation.source_language": translation.get("source_language"),
        "translation.target_language": translation.get("target_language"),
        "translation.argument_map": translation.get("argument_map"),
        "translation.dynamic_terminology.enabled": dynamic_terminology.get("enabled"),
        "translation.glossaries": translation.get("glossaries"),
        "translation.reference_glossaries": translation.get("reference_glossaries"),
        "ocr.furigana_mode": ocr.get("furigana_mode"),
        "metadata_enrichment.mode": metadata_enrichment.get("mode"),
    }


def _config_snapshot_sha256(
    config_path: Path,
    config: Mapping[str, Any] | None = None,
) -> Optional[str]:
    """Hash normalized build-relevant config values, falling back to raw bytes."""
    path = Path(config_path)
    if config is None and not path.is_file():
        return None
    import yaml

    try:
        from .utils.configuration import load_config

        loaded = (
            dict(config) if isinstance(config, Mapping) else load_config(str(path))
        )
        payload = json.dumps(
            _build_relevant_config_subset(loaded),
            sort_keys=True,
            ensure_ascii=False,
            separators=(",", ":"),
        )
        return sha256_text(payload)
    except (OSError, UnicodeError, TypeError, ValueError, yaml.YAMLError):
        return _file_sha256_or_none(path)


def build_input_snapshot(
    output_dir: Path,
    config_path: Path,
    *,
    translated: bool,
    config: Mapping[str, Any] | None = None,
) -> Dict[str, Any]:
    """Return hashes for every non-Markdown input consumed by EPUB packaging.

    Markdown receipts attest to the source and target directories.  EPUB
    packaging also consumes the TOC, refinement checkpoint, page fingerprint,
    translated TOC, and configuration.  Keeping those hashes in the receipt
    makes the package gate a read-only freshness check instead of a second,
    context-dependent validation run.
    """
    output_dir = Path(output_dir)
    files = {
        "toc_tree": _file_sha256_or_none(output_dir / "toc_tree.json"),
        "tree_progress": _file_sha256_or_none(
            output_dir / "ocr_markdown" / "tree_progress.json"
        ),
        "config": _config_snapshot_sha256(Path(config_path), config=config),
    }
    if translated:
        files["toc_tree_translated"] = _file_sha256_or_none(
            output_dir / "toc_tree_translated.json"
        )
        files["toc_translation_source"] = _file_sha256_or_none(
            output_dir / "toc_translation_source.json"
        )
        dynamic_binding = _dynamic_terminology_snapshot_binding(
            output_dir, Path(config_path)
        )
        if dynamic_binding is not None:
            files["dynamic_terminology_snapshot"] = dynamic_binding
        # Controlled bibliography/index results are audit attachments only;
        # they no longer participate in the packaging receipt.
    fingerprint: Dict[str, Any] = {
        "toc_sha256": None,
        "pages_sha256": None,
        "current_pages_sha256": _current_refinement_pages_sha256(
            output_dir, Path(config_path), config=config
        ),
    }
    progress_path = output_dir / "ocr_markdown" / "tree_progress.json"
    try:
        progress = json.loads(progress_path.read_text(encoding="utf-8"))
        recorded = progress.get("fingerprint", {})
        if isinstance(recorded, Mapping):
            fingerprint["toc_sha256"] = recorded.get("toc_sha256")
            fingerprint["pages_sha256"] = recorded.get("pages_sha256")
    except (OSError, UnicodeError, json.JSONDecodeError, AttributeError):
        pass

    return {"files": files, "refinement_fingerprint": fingerprint}


def _dynamic_terminology_snapshot_binding(output_dir: Path, config_path: Path) -> str | None:
    """Bind translated package receipts to the verified current memory epoch."""
    try:
        from .pipeline_policy import PipelinePolicy
        from .utils.configuration import load_config

        config = load_config(str(config_path))
        enabled = PipelinePolicy.from_config(config).dynamic_terminology_enabled
    except (OSError, UnicodeError, TypeError, ValueError):
        return "invalid"
    if not enabled:
        return None
    try:
        manifest = json.loads(
            (Path(output_dir) / "translate_subagent_manifest.json").read_text(encoding="utf-8")
        )
        dynamic = manifest.get("dynamic_terminology") if isinstance(manifest, dict) else None
        if not isinstance(dynamic, Mapping) or dynamic.get("schema_version") != 1 or dynamic.get("enabled") is not True:
            return "invalid"
        pair = (manifest.get("source_language"), manifest.get("target_language"))
        title = config.get("title")
        if not title or not all(isinstance(value, str) and value for value in pair):
            return "invalid"
        from .dynamic_terminology import load_current_snapshot

        digest, _entries = load_current_snapshot(
            Path(output_dir) / "dynamic_terminology",
            book_id=str(title), source_language=pair[0], target_language=pair[1],
        )
        return digest or "none"
    except (OSError, UnicodeError, json.JSONDecodeError, TypeError, ValueError, KeyError):
        return "invalid"


def _build_inputs_are_complete(snapshot: Mapping[str, Any], *, translated: bool) -> bool:
    files = snapshot.get("files")
    fingerprint = snapshot.get("refinement_fingerprint")
    if not isinstance(files, Mapping) or not isinstance(fingerprint, Mapping):
        return False
    required = {"toc_tree", "tree_progress", "config"}
    if translated:
        required.update({"toc_tree_translated", "toc_translation_source"})
    if any(not isinstance(files.get(name), str) or not files[name] for name in required):
        return False
    toc_hash = files.get("toc_tree")
    pages_hash = fingerprint.get("current_pages_sha256")
    dynamic_snapshot = files.get("dynamic_terminology_snapshot")
    dynamic_snapshot_complete = dynamic_snapshot is None or (
        dynamic_snapshot == "none"
        or (isinstance(dynamic_snapshot, str) and len(dynamic_snapshot) == 64 and all(c in "0123456789abcdef" for c in dynamic_snapshot))
    )
    return (
        dynamic_snapshot_complete
        and isinstance(toc_hash, str)
        and fingerprint.get("toc_sha256") == toc_hash
        and isinstance(pages_hash, str)
        and fingerprint.get("pages_sha256") == pages_hash
    )


def _has_resume_context_evidence(value: Any) -> bool:
    if not isinstance(value, Mapping):
        return False
    return any(
        isinstance(value.get(key), Mapping) and bool(value[key])
        for key in (
            "unit_context_sha256", "boundary_context_sha256", "toc_heading_contexts",
            "special_unit_modes", "file_roles", "file_role_sources", "context_sha256",
        )
    )


def _strip_projection_versions(value: Any) -> Any:
    """Recursively remove ``projection_version`` stamps from resume contexts."""
    if isinstance(value, Mapping):
        return {
            key: _strip_projection_versions(item)
            for key, item in value.items()
            if key != "projection_version"
        }
    if isinstance(value, (list, tuple)):
        return [_strip_projection_versions(item) for item in value]
    return value


def _polish_resume_contexts_are_current(
    output_dir: Path, source_files: list[str], recorded_contexts: Any
) -> bool:
    """Recheck prepared context evidence at every polish receipt read."""
    from .markdown_validation_persistence import capture_pdf_resume_contexts

    current, errors = capture_pdf_resume_contexts(output_dir, "polish", source_files)
    if errors:
        return False
    if not isinstance(recorded_contexts, Mapping):
        recorded_contexts = {}
    for name in source_files:
        actual = current.get(name)
        recorded = recorded_contexts.get(name)
        if not (_has_resume_context_evidence(actual) or _has_resume_context_evidence(recorded)):
            continue
        if not isinstance(actual, Mapping) or not isinstance(recorded, Mapping):
            return False
        try:
            stripped_actual = _strip_projection_versions(actual)
            stripped_recorded = _strip_projection_versions(recorded)
            if json.dumps(stripped_actual, ensure_ascii=False, sort_keys=True, separators=(",", ":")) != json.dumps(
                stripped_recorded, ensure_ascii=False, sort_keys=True, separators=(",", ":")
            ):
                return False
        except (TypeError, ValueError):
            return False
    return True


def validation_receipt_is_current(
    report_path: Path,
    source_dir: Path,
    target_dir: Path,
    *,
    task: str,
    output_dir: Path | None = None,
    config_path: Path | None = None,
    config: Mapping[str, Any] | None = None,
    require_build_inputs: bool = False,
) -> bool:
    """Check whether a full receipt still covers both build input directories."""
    try:
        report: Any = json.loads(Path(report_path).read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError):
        return False
    if not isinstance(report, dict):
        return False
    if (
        not schema_major_matches(
            report.get("schema_version"), markdown_validation_schema_version(task)
        )
        or report.get("task") != task
        or report.get("scope") != "full"
        or report.get("all_passed") is not True
    ):
        return False
    recorded_source = report.get("source_sha256")
    recorded_target = report.get("target_sha256")
    if not isinstance(recorded_source, dict) or not isinstance(recorded_target, dict):
        return False
    current = (
        recorded_source == markdown_directory_sha256(Path(source_dir))
        and recorded_target == markdown_directory_sha256(Path(target_dir))
    )
    if not current:
        return current
    if task == "polish":
        semantic_output_dir = Path(output_dir) if output_dir is not None else Path(report_path).parent
        try:
            from .refine.footnote_options import resolve_footnote_options
            from .utils.configuration import load_config

            current_config = dict(config) if isinstance(config, Mapping) else (
                load_config(str(config_path)) if config_path is not None else None
            )
            semantics_required = (
                resolve_footnote_options(current_config).mode != "disabled"
                if current_config is not None
                else True
            )
            reviews = report.get("polish_footnote_semantic_reviews")
            if not semantics_required and isinstance(reviews, Mapping) and any(
                isinstance(review, Mapping) and review.get("reviewed_index_splits")
                for review in reviews.values()
            ):
                # A split was approved under the explicit review contract.
                # Turning that contract off cannot certify a changed entry count.
                return False
            if semantics_required:
                manifest = json.loads((semantic_output_dir / "polish_subagent_manifest.json").read_text(encoding="utf-8"))
                semantic = manifest.get("footnote_semantics") if isinstance(manifest, Mapping) else None
                if not isinstance(semantic, Mapping) or semantic.get("enabled") is not True or not isinstance(reviews, Mapping):
                    return False
                from .polish_footnote_semantics import exhausted_reflow_is_current, validate_prepared_file_review

                reflows = report.get("polish_footnote_reflow")

                for source in sorted(Path(source_dir).glob("*.md")):
                    name = source.name
                    try:
                        source_text = source.read_bytes().decode("utf-8")
                        target_text = (Path(target_dir) / name).read_bytes().decode("utf-8")
                    except (OSError, UnicodeError):
                        return False
                    current_review = validate_prepared_file_review(
                        semantic_output_dir, name, source_text=source_text,
                        target_text=target_text, required=True, config=current_config,
                    )
                    recorded_review = reviews.get(name)
                    if (
                        not isinstance(current_review, Mapping)
                        or not isinstance(recorded_review, Mapping)
                        or recorded_review.get("sidecar_sha256") != current_review.get("sidecar_sha256")
                        or recorded_review.get("reviewed_index_splits") != current_review.get("reviewed_index_splits")
                    ):
                        return False
                    if current_review.get("valid") is not True and not (
                        recorded_review.get("advisory_exhausted") is True
                        and recorded_review.get("contract_valid") is True
                        and recorded_review.get("status") == "issues"
                        and recorded_review.get("valid") is False
                        and isinstance(reflows, Mapping)
                        and exhausted_reflow_is_current(semantic_output_dir, name, current_review, reflows.get(name))
                    ):
                        return False
            source_files = sorted(path.name for path in Path(source_dir).glob("*.md"))
            if not _polish_resume_contexts_are_current(
                semantic_output_dir, source_files, report.get("resume_contexts")
            ):
                return False
        except (OSError, UnicodeError, json.JSONDecodeError, TypeError, ValueError, KeyError):
            return False
    if task == "translate" and output_dir is not None:
        try:
            configured_dynamic = False
            configured = {}
            if config_path is not None:
                from .pipeline_policy import PipelinePolicy
                from .utils.configuration import load_config

                configured = load_config(str(config_path))
                configured_dynamic = PipelinePolicy.from_config(configured).dynamic_terminology_enabled
            manifest_path = Path(output_dir) / "translate_subagent_manifest.json"
            if not manifest_path.is_file():
                if configured_dynamic:
                    return False
                manifest = {}
            else:
                manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            dynamic = manifest.get("dynamic_terminology") if isinstance(manifest, dict) else None
            if configured_dynamic and (
                not isinstance(dynamic, Mapping)
                or dynamic.get("schema_version") != 1
                or dynamic.get("enabled") is not True
            ):
                return False
            if isinstance(dynamic, Mapping) and dynamic.get("enabled") is True:
                from .terminology_memory_validation import validate_dynamic_terminology_units
                from .utils.configuration import load_config

                config = load_config(str(config_path)) if config_path is not None else {}
                if not config.get("title"):
                    config["title"] = manifest.get("book_title") or manifest.get("book_id")
                config.setdefault("translation", {})
                config["translation"].update({
                    "source_language": manifest.get("source_language"),
                    "target_language": manifest.get("target_language"),
                    "dynamic_terminology": {"enabled": True},
                })
                memory_report = validate_dynamic_terminology_units(
                    Path(output_dir), task="translate", source_dir=Path(source_dir),
                    target_dir=Path(target_dir), config=config,
                )
                if memory_report.get("enabled") and not memory_report.get("valid"):
                    return False
        except (OSError, UnicodeError, json.JSONDecodeError, TypeError, ValueError, KeyError):
            return False
    if not require_build_inputs:
        return True
    if output_dir is None or config_path is None:
        return False
    translated = task == "translate"
    expected_inputs = build_input_snapshot(
        output_dir,
        config_path,
        translated=translated,
        config=config,
    )
    recorded_inputs = report.get("build_inputs")
    return (
        isinstance(recorded_inputs, Mapping)
        and dict(recorded_inputs) == expected_inputs
        and _build_inputs_are_complete(expected_inputs, translated=translated)
    )


__all__ = [
    "build_input_snapshot",
    "markdown_directory_sha256",
    "validation_receipt_is_current",
]
