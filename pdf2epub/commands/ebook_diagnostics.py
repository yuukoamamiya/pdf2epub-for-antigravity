"""Evaluate HTML and novel translation and package stages."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Mapping

from pdf2epub.utils.input_paths import resolve_book_input_path
from pdf2epub.workflow_contracts import sha256_file
from pdf2epub.workflow_stages import HTML_WORKFLOW_STAGES

from .diagnostic_stages import (
    _append_proofreading,
    _apply_metadata_outcome_to_stage,
    _apply_stage_blockers,
    _file_list,
    _metadata_enrichment_status,
    _package_stage,
    _read_json,
    _source_sha256,
    _status_record,
)


def _ebook_currency(root: Path, config, config_path, *, novel: bool) -> tuple[bool, bool, bool]:
    """Read current source, target presence and validation separately, without writing checkpoints."""
    task = "translate-novel" if novel else "translate-html"
    manifest = _read_json(root / ("novel_subagent_manifest.json" if novel else "translate-html_subagent_manifest.json"))
    report = _read_json(root / f"{task}_validation.json")
    source = root / ("novel_units" if novel else "compressed_units")
    target = root / ("translated_novel" if novel else "translated_compressed")
    names = manifest.get("files")
    suffix = ".txt" if novel else ".md"
    if (not isinstance(names, list) or not names or manifest.get("task") != task
            or not all(isinstance(n, str) and Path(n).name == n and n.endswith(suffix) for n in names)
            or len(set(names)) != len(names)):
        return False, False, False
    try:
        input_hash = sha256_file(root / "input.epub")
        if config.get("input_epub"):
            original = resolve_book_input_path(config_value=config["input_epub"], config_path=config_path)
            if original.suffix.lower() == ".epub" and sha256_file(original) != input_hash:
                return False, False, False
        if manifest.get("input_epub_sha256") != input_hash:
            return False, False, False
        if novel:
            from .novel import _novel_content_source_names
            active = _novel_content_source_names(source)
            receipt_matches = all(
                manifest.get(key) and report.get(key) == manifest[key]
                for key in ("source_language", "target_language", "input_epub_sha256")
            )
        else:
            from pdf2epub.html_translation.unit_files import HTMLUnitStore, HTMLUnitWorkspace
            from pdf2epub.html_translation.validation_identity import (
                html_receipt_matches,
                mapping_hashes,
                valid_html_manifest,
            )
            if not valid_html_manifest(manifest) or manifest["mapping_sha256"] != mapping_hashes(source):
                return False, False, False
            receipt_matches = html_receipt_matches(root, manifest, report)
            store = HTMLUnitStore(HTMLUnitWorkspace(source, target, root / "final_xhtml"))
            active = set(store.declared_translation_files(check_targets=True))
        if active != set(names):
            return False, False, False
        sources = {name: sha256_file(source / name) for name in names}
        if manifest.get("source_sha256") != sources:
            return False, False, False
    except (ValueError, OSError):
        return False, False, False
    if not all((target / name).is_file() for name in names):
        return True, False, False
    if novel and {p.name for p in _file_list(target, ".txt")} != set(names):
        return True, False, False
    targets = {name: _source_sha256(target / name) for name in names}
    current = (
        all(targets.values())
        and report.get("task") == task and report.get("all_passed") is True
        and receipt_matches
        and report.get("source_sha256") == sources
        and report.get("target_sha256") == targets
        and (root / "translated_metadata.json").is_file()
    )
    return True, True, current


_HTML_STAGE_BY_KEY = {stage.key: stage for stage in HTML_WORKFLOW_STAGES}


def _append_ebook_metadata(
    stages: list[dict[str, Any]], output_dir: Path, config: Mapping[str, Any],
    config_path: Path | None, kind: str,
) -> None:
    meta = _metadata_enrichment_status(output_dir, config, config_path=config_path)
    if meta:
        required = meta.get("mode") == "required"
        ready = meta.get("required_complete") is True if required else (
            meta.get("current") is True and not meta.get("errors")
            and meta.get("state") in {"valid", "not_applicable"})
        partial = meta.get("current") is True and meta.get("eligible") is True and any(
            item.get("verified") for item in meta.get("fields", {}).values() if isinstance(item, Mapping)
        )
        state = "passed" if ready or (not required and partial) else ("pending" if required else "skipped")
        detail = "metadata decision is valid and current" if ready else (
            "partial verified metadata will be applied; unresolved fields keep original values" if partial else
            "required metadata enrichment is not ready" if required else
            "optional metadata enrichment has no current verified fields; package keeps its values")
        meta_state, detail = _apply_metadata_outcome_to_stage(
            output_dir, kind, meta.get("mode", "auto"), state, detail
        )
        stages.extend([
            _status_record("metadata-prepare", "metadata-prepare", meta_state, detail),
            _status_record("metadata-validate", "metadata-validate", meta_state, detail),
        ])


def _html_stages(output_dir: Path, config: Mapping[str, Any], config_path: Path | None = None) -> list[dict[str, Any]]:
    prepared, present, validated = _ebook_currency(output_dir, config, config_path, novel=False)
    stages = [
        _status_record(
            "html-prepare",
            _HTML_STAGE_BY_KEY["html-prepare"].command,
            "passed" if prepared else "pending",
            "compressed HTML units and hand-off are present"
            if prepared
            else "run html-prepare",
        )
    ]
    stages.extend(
        [
            _status_record(
                "translate-html",
                "html-validate" if present else _HTML_STAGE_BY_KEY["translate-html"].command,
                "passed" if validated else "pending",
                "validated HTML units are current" if validated else
                "revalidate translated HTML units" if present else "complete missing translated_compressed units",
            ),
            _status_record(
                "html-validate",
                _HTML_STAGE_BY_KEY["html-validate"].command,
                "passed" if validated else "pending",
                "all HTML units pass validation" if validated else "run html-validate",
            ),
        ]
    )
    _append_proofreading(stages, output_dir, config, config_path)
    _append_ebook_metadata(stages, output_dir, config, config_path, "html-translated")
    epub_files = [path for path in output_dir.glob("*.epub") if path.is_file()]
    stages.append(
        _package_stage(
            output_dir,
            epub_files,
            command=_HTML_STAGE_BY_KEY["package"].command,
            kinds=("html-translated",),
            config=config,
            config_path=config_path,
        )
    )
    return _apply_stage_blockers(stages)


def _novel_stages(output_dir: Path, config: Mapping[str, Any], config_path: Path) -> list[dict[str, Any]]:
    prepared, present, translated = _ebook_currency(output_dir, config, config_path, novel=True)
    stages = [
        _status_record("translate-novel", "translate-novel-validate" if present else "translate-novel",
                       "passed" if translated else "pending",
                       "validated novel units are current" if translated else "revalidate novel translations" if present else
                       "complete missing novel translations" if prepared else "run translate-novel"),
        _status_record("translate-novel-validate", "translate-novel-validate", "passed" if translated else "pending",
                       "novel translation validation passed" if translated else "run translate-novel-validate"),
    ]
    _append_ebook_metadata(stages, output_dir, config, config_path, "novel-translated")
    epub_files = [p for p in output_dir.glob("*.epub") if p.is_file()]
    stages.append(_package_stage(output_dir, epub_files, command="build-novel-epub",
                                 kinds=("novel-translated",), config=config, config_path=config_path))
    return _apply_stage_blockers(stages)
