"""Validated decompression and EPUB build orchestration from workspace data."""
from __future__ import annotations

import json
import shutil
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Dict, Mapping, Optional
from loguru import logger

from pdf2epub.utils.paths import sanitize_filename
from pdf2epub.workflow_contracts import atomic_write_json, load_json_object, sha256_file
from .build_contracts import NavigationUpdateError
from .package_identity import PACKAGE_PATH_MANIFEST


@dataclass(frozen=True)
class HTMLReconstructionContext:
    output_dir: Path
    compressed_units_dir: Path
    translated_dir: Path
    final_dir: Path
    source_epub: Path
    book_title: str
    config: Mapping[str, Any]
    navigation_report: Dict[str, Any]
    validate_units: Callable[[], Dict[str, Any]]
    logical_records: Callable[[], list[dict[str, Any]]]
    write_report: Callable[..., Path]
    build_epub: Callable[..., Path]
    config_path: Optional[Path] = None


def default_output_epub(output_dir: Path, source_epub: Path, metadata) -> Path:
    if metadata and metadata.get("translated_title"):
        return output_dir / (sanitize_filename(metadata["translated_title"]) + ".epub")
    return output_dir / f"translated_{source_epub.name}"


def verify_build_inputs(context: HTMLReconstructionContext, validation: dict) -> None:
    """Check the actual inputs once more immediately before publishing the staged ZIP."""
    from .validation_identity import html_context_is_current, html_task_identity, mapping_hashes, valid_html_manifest

    root = context.output_dir
    manifest = load_json_object(root / "translate-html_subagent_manifest.json")
    if not valid_html_manifest(manifest):
        raise ValueError("Missing or invalid HTML task at publication")
    identity = html_task_identity(root, manifest)
    if (
        any(validation.get(key) != value for key, value in identity.items())
        or not html_context_is_current(root, manifest)
        or sha256_file(context.source_epub) != manifest["input_epub_sha256"]
        or manifest["source_sha256"] != validation["prepared_source_sha256"]
        or manifest["mapping_sha256"] != validation["mapping_sha256"]
        or mapping_hashes(context.compressed_units_dir) != validation["mapping_sha256"]
        or set(manifest["files"]) != set(validation["declared_files"])
    ):
        raise ValueError("HTML task, context, metadata or mapping changed during build")
    for name in manifest["files"]:
        source = context.compressed_units_dir / name
        target = context.translated_dir / name
        if sha256_file(source) != manifest["source_sha256"][name]:
            raise ValueError(f"HTML source changed during build: {name}")
        current = sha256_file(target) if target.is_file() else None
        if current != validation["target_sha256"].get(name):
            raise ValueError(f"Translation changed during build: {name}")


class HTMLReconstructor:
    """Build from current validated translations without rerunning extraction."""
    def __init__(self, context: HTMLReconstructionContext):
        self.context = context

    def build(
        self,
        output_epub: Optional[Path] = None,
        allow_partial: bool = False,
        allow_navigation_warnings: bool = False,
    ) -> Path:
        from .compressor import HTMLCompressor

        context = self.context
        if not allow_partial:
            from pdf2epub.proofreading.service import require_review

            require_review(context.output_dir, context.config or {}, context.config_path)
        validation = context.validate_units()
        snapshot = validation.get("source_snapshot", {})
        if snapshot.get("valid") is False:
            raise ValueError("Invalid HTML source snapshot: " + "; ".join(snapshot["errors"][:10]))
        if not validation["all_passed"] and not allow_partial:
            metadata_errors = validation.get("metadata", {}).get("errors", [])
            detail = list(metadata_errors)
            detail.extend(
                f"{item['file']}: {item['reason']}"
                for item in validation.get("invalid", [])
            )
            detail.extend(f"missing unit: {name}" for name in validation.get("missing", []))
            raise ValueError(
                "Translation validation failed; refusing to build EPUB. "
                "Run html-validate or use --allow-partial explicitly. "
                + "; ".join(detail[:10])
            )
        if not validation["all_passed"]:
            logger.warning("Building partial EPUB because allow_partial=True")

        compressor = HTMLCompressor()
        records = context.logical_records()
        if not allow_partial and any(not record["translated_exists"] for record in records):
            raise ValueError("Incomplete translation at reconstruction time. Rerun html-validate")

        if context.final_dir.exists():
            shutil.rmtree(context.final_dir)
        context.final_dir.mkdir(parents=True, exist_ok=True)

        package_path_bindings = []
        for record in records:
            base_stem = record["base_stem"]
            if not record["translated_exists"]:
                logger.warning(f"No translation found for {base_stem}")
                continue
            restored = compressor.decompress(record["translated_content"], record["mapping"])
            record["final_path"].parent.mkdir(parents=True, exist_ok=True)
            record["final_path"].write_text(restored, encoding="utf-8")
            if record.get("package_relative_path"):
                package_path_bindings.append({
                    "translated_path": record["final_path"].relative_to(context.final_dir).as_posix(),
                    "package_relative_path": record["package_relative_path"],
                })
            logger.debug(f"Decompressed: {base_stem}")

        if package_path_bindings:
            atomic_write_json(
                context.final_dir / PACKAGE_PATH_MANIFEST,
                {"schema_version": 1, "documents": package_path_bindings},
                indent=2,
            )

        metadata_path = context.output_dir / "translated_metadata.json"
        translated_metadata = None
        if metadata_path.exists():
            with metadata_path.open("r", encoding="utf-8") as file:
                translated_metadata = json.load(file)
        if output_epub is None:
            output_epub = default_output_epub(context.output_dir, context.source_epub, translated_metadata)

        translation_config = context.config.get("html_translation", {})
        try:
            result_path = context.build_epub(
                original_epub=context.source_epub,
                before_publish=lambda: verify_build_inputs(context, validation),
                expected_replacements=sum(record["translated_exists"] for record in records),
                translated_dir=context.final_dir,
                output_path=output_epub,
                book_title=context.book_title,
                translated_metadata=translated_metadata,
                navigation_report=context.navigation_report,
                epubcheck_mode=translation_config.get("epubcheck_mode", "warn"),
                epubcheck_path=translation_config.get("epubcheck_path"),
                allow_navigation_warnings=allow_navigation_warnings,
                config=context.config,
                output_dir=context.output_dir,
                config_path=context.config_path,
            )
        except NavigationUpdateError:
            context.write_report(output_epub=output_epub, phase="build_blocked")
            raise
        context.write_report(output_epub=result_path, phase="build")
        return result_path


__all__ = ["HTMLReconstructionContext", "HTMLReconstructor"]
