"""Read-only workflow diagnostics for ``status`` and ``doctor``.

The normal workflow commands intentionally fail at their first unsafe gate.
These commands provide the operator with the same information without writing
readiness reports or attempting to repair checkpoints.
"""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path
from typing import Any, Mapping

import yaml

from pdf2epub.ocr.backends import supported_backends
from pdf2epub.ocr_consensus import (
    ocr_evidence_mode,
    secondary_backend_name,
    secondary_ocr_enabled,
)
from pdf2epub.pipeline_policy import PipelinePolicy
from pdf2epub.refine.pdf_evidence import is_native_text_source
from pdf2epub.utils.input_paths import resolve_book_input_path
from pdf2epub.utils.paths import book_output_dir
from pdf2epub.workflow_contracts import sha256_file
from pdf2epub.workflow_stages import workflow_stages_for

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
from .ebook_diagnostics import (
    _html_stages,
    _novel_stages,
)
from .review_diagnostics import _review_gates
from .sources import assess_book_ocr

STATUS_SCHEMA_VERSION = 4
DOCTOR_SCHEMA_VERSION = 1


def _read_config(path: Path) -> tuple[dict[str, Any], list[str]]:
    try:
        from pdf2epub.utils.configuration import _load_with_base
        return _load_with_base(Path(path), set()), []
    except FileNotFoundError:
        return {}, [f"configuration file does not exist: {path}"]
    except (OSError, UnicodeError, yaml.YAMLError, ValueError) as exc:
        return {}, [f"configuration could not be read: {exc}"]


def _resolve_input(config: Mapping[str, Any], config_path: Path, output_dir: Path) -> tuple[str, Path]:
    if config.get("input_epub"):
        return "epub", resolve_book_input_path(
            config_value=config.get("input_epub"),
            config_path=config_path,
            output_dir=output_dir,
            extensions=(".epub", ".azw3", ".mobi"),
            output_names=("input.epub", "original.epub"),
        )
    return "pdf", resolve_book_input_path(
        config_value=config.get("input_pdf") or config.get("input"),
        config_path=config_path,
        output_dir=output_dir,
        extensions=(".pdf",),
        output_names=("input_original.pdf", "input.pdf"),
    )


def _pdf_ocr_status(output_dir: Path, input_path: Path, config: Mapping[str, Any]) -> tuple[str, str]:
    if not input_path.is_file():
        return "blocked", "input PDF is missing"
    progress = assess_book_ocr(output_dir, config, input_path=input_path, require_sidecars=False)
    if progress["ready"]:
        from pdf2epub.ocr_consensus import primary_ocr_config_changed

        if primary_ocr_config_changed(progress["progress"], config):
            return "pending", "Primary OCR settings changed; rerun ocr-pages --resume"
        mode = str(progress["progress"].get("mode") or "ocr")
        return "passed", f"{mode} pages are complete ({len(progress['available_pages'])} pages)"
    if not (output_dir / "pages" / "ocr_progress.json").exists():
        return "pending", "page OCR has not been prepared"
    return "pending", "; ".join(progress["errors"][:3]) or "page OCR is incomplete"


def _pdf_tree_status(output_dir: Path, config: Mapping[str, Any]) -> tuple[str, str]:
    toc_path = output_dir / "toc_tree.json"
    if not toc_path.is_file():
        return "pending", "toc_tree.json is missing; run refine-prepare and use a Subagent"
    toc_data = _read_json(toc_path)
    if not isinstance(toc_data.get("chapters"), list) or not toc_data.get("chapters"):
        return "pending", "toc_tree.json is invalid or lacks chapter nodes; rerun refine-prepare"
    refine_manifest = _read_json(output_dir / "refine_subagent_manifest.json")
    expected_pages = refine_manifest.get("source_pages_sha256")
    if isinstance(expected_pages, str) and expected_pages:
        try:
            from pdf2epub.ocr_correction import select_refinement_pages
            from pdf2epub.utils.fingerprints import pages_fingerprint

            pages_dir, _ = select_refinement_pages(output_dir, config=config)
            if pages_fingerprint(pages_dir) != expected_pages:
                return "pending", "toc_tree.json is stale after an OCR page change; rerun refine-prepare"
        except (OSError, TypeError, ValueError):
            return "pending", "could not verify the TOC preparation page fingerprint"
    return "passed", "TOC tree checkpoint is ready"


def _pdf_refine_local_status(output_dir: Path, config: Mapping[str, Any]) -> tuple[str, str]:
    toc_path = output_dir / "toc_tree.json"
    progress_path = output_dir / "ocr_markdown" / "tree_progress.json"
    if not toc_path.is_file():
        return "pending", "toc_tree.json is missing; run refine-prepare and use a Subagent"
    if not progress_path.is_file() or not _file_list(output_dir / "ocr_markdown"):
        return "pending", "run refine-local after the TOC and illustration checkpoints are complete"
    progress = _read_json(progress_path)
    fingerprint = progress.get("fingerprint")
    if not progress and not isinstance(fingerprint, Mapping):
        return "passed", "OCR pages are merged into current Markdown units"
    if not isinstance(fingerprint, Mapping):
        return "pending", "tree_progress.json is invalid or lacks its input fingerprint"
    try:
        from pdf2epub.ocr_correction import select_refinement_pages
        from pdf2epub.refine.pdf_evidence import (
            evidence_receipt_is_current,
            load_evidence_receipt,
        )
        from pdf2epub.utils.fingerprints import pages_fingerprint

        current_toc = sha256_file(toc_path)
        pages_dir, _ = select_refinement_pages(output_dir, config=config)
        receipt = load_evidence_receipt(output_dir)
        if receipt is not None:
            current_evidence, evidence_errors = evidence_receipt_is_current(
                receipt,
                output_dir,
                config,
                pages_dir=pages_dir,
                sidecar_dir=output_dir / "pages",
            )
            if not current_evidence:
                return "pending", (
                    "evidence receipt is stale: "
                    + "; ".join(evidence_errors)
                    + "; rerun refine-local"
                )
        else:
            current_pages = pages_fingerprint(pages_dir)
            if fingerprint.get("pages_sha256") != current_pages:
                return "pending", "tree_progress.json is stale after a page change"
        if fingerprint.get("toc_sha256") != current_toc:
            return "pending", "tree_progress.json is stale after a TOC change"
        binding_path = output_dir / "illustration_bindings.json"
        expected_binding = fingerprint.get("illustration_bindings_sha256")
        actual_binding = sha256_file(binding_path) if binding_path.is_file() else None
        if expected_binding != actual_binding:
            return "pending", "tree_progress.json is stale after an illustration binding change"
    except (OSError, TypeError, ValueError):
        return "pending", "could not verify the current refinement fingerprint"
    return "passed", "OCR pages are merged into current Markdown units"


def _current_polish(output_dir: Path, config: Mapping[str, Any]) -> bool:
    try:
        from pdf2epub.commands.sources import _polished_stage_is_current, _resolve_pdf_polish_source

        polish_dir = output_dir / "polished_markdown" / "validated"
        source_dir, _ = _resolve_pdf_polish_source(output_dir, dict(config))
        return _polished_stage_is_current(output_dir, polish_dir, source_dir, config=dict(config))
    except (OSError, TypeError, ValueError):
        return False


def _entity_stage_status(output_dir: Path, config: Mapping[str, Any]) -> tuple[bool, str]:
    try:
        from pdf2epub.commands.sources import _resolve_pdf_markdown_source
        from pdf2epub.entity_context import entity_context_status, validate_entity_source_manifest

        source_dir, _ = _resolve_pdf_markdown_source(output_dir, dict(config))
        report = _read_json(output_dir / "translation_entities_validation.json")
        from pdf2epub.entity_snapshot import entity_languages

        manifest = _read_json(output_dir / "entity_subagent_manifest.json")
        policy = PipelinePolicy.from_config(config)
        try:
            languages = entity_languages(manifest, config)
        except ValueError as exc:
            return False, str(exc)
        current, reason = entity_context_status(output_dir, source_dir, *languages, policy.argument_map)
        if report.get("valid") is True and current:
            return True, "validated book terminology is current"
        if manifest:
            if validate_entity_source_manifest(manifest, output_dir, source_dir):
                return False, "entity source changed after preparation; rerun extract-entities to refresh the scoped change inventory"
            mode = manifest.get("mode")
            pending = manifest.get("pending_files", [])
            removed = manifest.get("removed_files", [])
            if mode == "refresh":
                return False, "source formatting refresh only; run extract-entities and extract-entities-validate (no Subagent review needed)"
            if mode == "legacy_reuse" and not pending and not removed:
                return False, "legacy entity baseline is reusable; run extract-entities-validate to retain it"
            if mode in {"incremental_review", "bootstrap"}:
                units = [*pending, *(f"removed: {name}" for name in removed)]
                label = ", ".join(str(name) for name in units) or "bootstrap source set"
                return False, f"{mode.replace('_', ' ')} required for: {label}; run extract-entities and review only assigned units"
        return False, reason
    except (OSError, TypeError, ValueError):
        return False, "entity baseline is missing or could not be verified; prepare an entity bootstrap task"


def _current_translation(output_dir: Path, config_path: Path, config: Mapping[str, Any]) -> bool:
    try:
        from pdf2epub.commands.sources import _resolve_pdf_markdown_source
        from pdf2epub.validation_receipts import validation_receipt_is_current

        source_dir, _ = _resolve_pdf_markdown_source(output_dir, dict(config))
        target_dir = output_dir / "translated" / "validated"
        return validation_receipt_is_current(
            output_dir / "translate_validation.json",
            source_dir,
            target_dir,
            task="translate",
            output_dir=output_dir,
            config_path=config_path,
            require_build_inputs=False,
        )
    except (OSError, TypeError, ValueError):
        return False


def _pdf_stages(
    output_dir: Path,
    config_path: Path,
    config: Mapping[str, Any],
    input_path: Path,
) -> list[dict[str, Any]]:
    policy = PipelinePolicy.from_config(config)
    from pdf2epub.ocr_review_selection import manual_review_selection_state

    manual_selection = manual_review_selection_state(output_dir)
    stages: list[dict[str, Any]] = []
    ocr_status, ocr_detail = _pdf_ocr_status(output_dir, input_path, config)
    stages.append(_status_record("ocr-pages", "ocr-pages --resume", ocr_status, ocr_detail))

    try:
        native_text = is_native_text_source(output_dir)
    except ValueError as exc:
        stages.append(_status_record("ocr-source", "ocr-pages --resume", "blocked", str(exc)))
        native_text = False
    try:
        review_required = policy.requires_visual_ocr_review(output_dir)
    except ValueError as exc:
        review_required = True
        if not any(stage["name"] == "ocr-source" for stage in stages):
            stages.append(_status_record("ocr-source", "ocr-pages --resume", "blocked", str(exc)))
    if native_text and manual_selection["present"]:
        stages.append(
            _status_record(
                "ocr-correct",
                "ocr-correct",
                "blocked",
                "manual visual OCR selection cannot apply to a legacy native-text run",
                pending_files=manual_selection["files"],
            )
        )
    elif native_text or not review_required:
        stages.append(
            _status_record(
                "ocr-correct",
                "ocr-correct",
                "skipped",
                "not required for native-text PDF or single OCR without detected anomalies",
            )
        )
    else:
        try:
            from pdf2epub.ocr_correction import ocr_correction_is_current

            current = ocr_correction_is_current(output_dir, config)
        except (OSError, TypeError, ValueError):
            current = False
        if manual_selection["present"]:
            pending_files = manual_selection["files"]
            if manual_selection["current"]:
                correction_command = "ocr-correct --resume"
                pending_detail = (
                    "manual visual review is selected for "
                    + ", ".join(pending_files)
                    + "; complete the Subagent hand-off and run full ocr-correct-validate"
                )
            else:
                flags = " ".join(f"--file {name}" for name in pending_files)
                correction_command = "ocr-correct " + flags
                pending_detail = manual_selection["detail"]
            stages.append(
                _status_record(
                    "ocr-correct",
                    correction_command,
                    "passed" if current else "pending",
                    "manual OCR page review checkpoint is current"
                    if current
                    else pending_detail,
                    pending_files=pending_files,
                )
            )
        else:
            stages.append(
                _status_record(
                    "ocr-correct",
                    "ocr-correct",
                    "passed" if current else "pending",
                    "visual OCR correction checkpoint is current"
                    if current
                    else "run ocr-correct for flagged pages, have the Subagent write corrections, then run ocr-correct-validate",
                )
            )

    toc_status, toc_detail = _pdf_tree_status(output_dir, config)
    stages.append(_status_record("refine-prepare", "refine-prepare", toc_status, toc_detail))

    illustration_report = _read_json(output_dir / "illustration_candidate_report.json")
    bindings = _read_json(output_dir / "illustration_bindings.json")
    binding_status = bindings.get("status")
    if illustration_report and "report_sha256" in illustration_report:
        try:
            from pdf2epub.refine.illustration_prepare import load_current_illustration_pages

            load_current_illustration_pages(output_dir, config=config)
            illustration_current = binding_status in {"validated", "not_applicable"}
        except (OSError, TypeError, ValueError):
            illustration_current = False
    else:
        report_sha_ok = (
            "candidate_report_sha256" not in bindings
            or bindings.get("candidate_report_sha256")
            == _source_sha256(output_dir / "illustration_candidate_report.json")
        )
        illustration_current = (
            bool(illustration_report)
            and binding_status in {"validated", "not_applicable"}
            and report_sha_ok
        )
    stages.append(
        _status_record(
            "illustration",
            "illustration-prepare",
            "passed" if illustration_current else "pending",
            (
                "no illustration candidates required binding"
                if binding_status == "not_applicable"
                else "illustration candidates were applied"
            )
            if illustration_current
            else "run illustration-prepare, illustration-validate, and illustration-apply",
        )
    )

    refine_local_status, refine_local_detail = _pdf_refine_local_status(output_dir, config)
    stages.append(
        _status_record(
            "refine-local",
            "refine-local --resume",
            refine_local_status,
            refine_local_detail,
        )
    )

    try:
        from pdf2epub.refine.footnote_status import footnote_normalization_is_current

        footnotes_current = footnote_normalization_is_current(output_dir, config=config)
    except (OSError, TypeError, ValueError):
        footnotes_current = False
    stages.append(
        _status_record(
            "footnote",
            "footnote-prepare",
            "passed" if footnotes_current else "pending",
            "footnote normalization checkpoint is current"
            if footnotes_current
            else "run footnote-prepare, footnote-validate, and footnote-apply",
        )
    )

    polished_current = _current_polish(output_dir, config)
    stages.append(
        _status_record(
            "polish",
            "polish",
            "passed" if polished_current else "pending",
            "validated polished Markdown is current"
            if polished_current
            else "run polish, have the Subagent write outputs, then run polish-validate",
        )
    )

    if not policy.requires_translation:
        stages.extend(
            [
                _status_record("extract-entities", "extract-entities", "skipped", "not used by pipeline: epub_conversion"),
                _status_record("translate-toc", "translate-toc", "skipped", "not used by pipeline: epub_conversion"),
                _status_record("translate", "translate", "skipped", "not used by pipeline: epub_conversion"),
            ]
        )
    else:
        entities_current, entity_detail = _entity_stage_status(output_dir, config) if policy.requires_entities else (True, "not required")
        stages.append(
            _status_record(
                "extract-entities",
                "extract-entities",
                "passed" if entities_current else "pending",
                entity_detail,
            )
        )
        try:
            from pdf2epub.toc_translation_workflow import validate_toc_translation_subagent

            toc_translation = validate_toc_translation_subagent(
                output_dir, materialize=False
            )
            toc_translation_current = toc_translation.get("valid") is True
        except (OSError, TypeError, ValueError):
            toc_translation_current = False
        stages.append(
            _status_record(
                "translate-toc",
                "translate-toc",
                "passed" if toc_translation_current else "pending",
                "translated TOC checkpoint is valid"
                if toc_translation_current
                else "run translate-toc and translate-toc-validate",
            )
        )
        translated_current = _current_translation(output_dir, config_path, config)
        stages.append(
            _status_record(
                "translate",
                "translate",
                "passed" if translated_current else "pending",
                "validated translated Markdown is current"
                if translated_current
                else "run translate, have the Subagent write outputs, then run translate-validate",
            )
        )

    epub_files = [path for path in output_dir.glob("*.epub") if path.is_file()]
    package_kinds = (
        ("pdf-translated",)
        if policy.requires_translation
        else ("pdf-source",)
    )
    package_command = (
        "build-epub --only-translated"
        if policy.requires_translation
        else "build-epub"
    ) if input_path.suffix.lower() == ".pdf" else "build-html-epub"
    _append_proofreading(stages, output_dir, config, config_path)
    enrichment_status = _metadata_enrichment_status(output_dir, config, config_path=config_path)
    if enrichment_status:
        required = enrichment_status.get("mode") == "required"
        ready = enrichment_status.get("required_complete") is True if required else (
            enrichment_status.get("current") is True and not enrichment_status.get("errors")
            and enrichment_status.get("state") in {"valid", "not_applicable"})
        partial = enrichment_status.get("current") is True and enrichment_status.get("eligible") is True and any(
            item.get("verified") for item in enrichment_status.get("fields", {}).values() if isinstance(item, Mapping)
        )
        meta_state = "passed" if ready or (not required and partial) else ("pending" if required else "skipped")
        meta_detail = ("metadata decision is valid and current" if ready else
                       "partial verified metadata will be applied; unresolved fields keep package values" if partial else
                       "required metadata enrichment is not ready" if required else
                       "optional metadata enrichment has no current verified fields; package keeps its values")
        meta_state, meta_detail = _apply_metadata_outcome_to_stage(
            output_dir, package_kinds[0], enrichment_status.get("mode", "auto"), meta_state, meta_detail
        )
        stages.extend([
            _status_record("metadata-prepare", "metadata-prepare", meta_state, meta_detail),
            _status_record("metadata-validate", "metadata-validate", meta_state, meta_detail),
        ])
    stages.append(
        _package_stage(
            output_dir,
            epub_files,
            command=package_command,
            kinds=package_kinds,
            config=config,
            config_path=config_path,
        )
    )
    return _apply_stage_blockers(stages)


def _boundary_preview_summary(output_dir: Path) -> dict[str, Any] | None:
    """Summarize the read-only cross-page boundary preview written by refine-local."""
    report = _read_json(output_dir / "refine_boundary_preview.json")
    if not report:
        return None
    suspects = report.get("suspects")
    suspects = suspects if isinstance(suspects, list) else []
    return {
        "report": "refine_boundary_preview.json",
        "suspect_count": int(report.get("suspect_count") or len(suspects)),
        "units": sorted({
            str(item.get("unit")) for item in suspects
            if isinstance(item, Mapping) and item.get("unit")
        }),
    }


def _ocr_evidence(
    output_dir: Path,
    config: Mapping[str, Any],
    input_type: str | None,
) -> dict[str, Any] | None:
    """Describe the page-transcription evidence level behind the pipeline.

    Single OCR is a legitimate cost trade-off, but it must not read as
    ``cross-checked``.  Making the evidence level explicit in ``status`` keeps
    the gate strength visible instead of hiding it in the configuration.
    """
    if input_type != "pdf":
        return None
    try:
        legacy = is_native_text_source(output_dir)
    except ValueError as exc:
        return {
            "mode": "indeterminate",
            "cross_verified": False,
            "detail": f"源页面证据互相矛盾: {exc}",
        }
    if legacy:
        return {
            "mode": "legacy_native",
            "cross_verified": False,
            "detail": "旧原生版面证据；没有视觉 OCR 交叉验证",
        }
    if ocr_evidence_mode(config) == "two_ocr":
        return {
            "mode": "two_ocr",
            "cross_verified": True,
            "detail": "布局门禁要求当前双 OCR 共识检查点",
        }
    return {
        "mode": "single_ocr",
        "cross_verified": False,
        "detail": "单 OCR 视觉转录；正常页未经第二套 OCR 交叉验证，只有异常页进入视觉复核",
    }


def build_status(config_path: str | Path = "config.yaml") -> dict[str, Any]:
    """Build a read-only status snapshot for the configured book."""
    path = Path(config_path).expanduser()
    config, errors = _read_config(path)
    report: dict[str, Any] = {
        "schema_version": STATUS_SCHEMA_VERSION,
        "config_path": str(path),
        "config_valid": not errors,
        "errors": errors,
        "input_type": None,
        "input_path": None,
        "input_exists": False,
        "pipeline": None,
        "output_dir": None,
        "stages": [],
        "pending_files": [],
        "next_command": None,
        "blocked_stage": None,
        "blocked_reason": None,
        "review_gates": [],
        "ocr_evidence": None,
        "boundary_preview": None,
    }
    if errors:
        return report
    title = str(config.get("title") or "").strip()
    if not title:
        report["errors"] = ["configuration title is missing"]
        report["config_valid"] = False
        return report
    output_dir = book_output_dir(title)
    report["output_dir"] = str(output_dir)
    try:
        input_type, input_path = _resolve_input(config, path, output_dir)
    except (OSError, ValueError) as exc:
        report["errors"] = [str(exc)]
        report["config_valid"] = False
        return report
    report["input_type"] = input_type
    report["input_path"] = str(input_path)
    report["input_exists"] = input_path.is_file()
    try:
        policy = PipelinePolicy.from_config(config)
    except ValueError as exc:
        report["config_valid"] = False
        report["errors"] = [str(exc)]
        report["stages"] = [_status_record("pipeline", "doctor", "blocked", str(exc))]
        return report
    report["pipeline"] = policy.kind
    # The documented stage ladder comes from the shared table; the status
    # command only decides which artifact checks apply to the configured input.
    workflow_stages_for(policy.kind)
    if policy.kind == "novel":
        stages = _novel_stages(output_dir, config, path)
    elif policy.kind == "tex":
        stages = [
            _status_record(
                "status",
                "status",
                "passed",
                "stage ladder is documented in pdf2epub/workflow_stages.py; "
                f"run {workflow_stages_for(policy.kind)[1].invocation}",
            ),
            _status_record(
                "package",
                workflow_stages_for(policy.kind)[-1].command,
                "pending",
                "no delivered EPUB artifact is tracked for this pipeline yet",
            ),
        ]
    elif policy.kind == "html" or input_type == "epub":
        stages = _html_stages(output_dir, config, path)
    else:
        stages = _pdf_stages(output_dir, path, config, input_path)
    if policy.kind == "tex":
        stages = _apply_stage_blockers(stages)
    report["stages"] = stages
    if output_dir.is_dir():
        report["metadata_enrichment"] = _metadata_enrichment_status(output_dir, config, config_path=path)
    report["ocr_evidence"] = _ocr_evidence(output_dir, config, input_type)
    report["review_gates"] = _review_gates(output_dir) if output_dir.is_dir() else []
    report["boundary_preview"] = (
        _boundary_preview_summary(output_dir) if output_dir.is_dir() else None
    )
    pending = []
    for stage in stages:
        pending.extend(stage.get("pending_files", []))
    report["pending_files"] = sorted(set(pending))
    actionable = next(
        (
            stage
            for stage in stages
            if stage["status"] in {"pending", "stale"} and stage.get("reachable")
        ),
        None,
    )
    if actionable is not None:
        report["next_command"] = (
            f"uv run pdf2epub -c {path} {actionable['command']}"
        )
    else:
        # Nothing downstream can run: surface the earliest stage that blocks
        # the ladder (usually a missing or replaced input file).
        blocker = next(
            (stage for stage in stages if stage["status"] == "blocked"), None
        )
        if blocker is not None:
            report["blocked_stage"] = blocker["name"]
            report["blocked_reason"] = blocker["detail"]
    return report


def _dependency_available(module_name: str) -> bool:
    return importlib.util.find_spec(module_name) is not None


def build_doctor(config_path: str | Path = "config.yaml") -> dict[str, Any]:
    """Check configuration, selected provider dependencies and local paths."""
    path = Path(config_path).expanduser()
    config, errors = _read_config(path)
    checks: list[dict[str, Any]] = []

    def check(name: str, ok: bool, detail: str, *, severity: str = "error") -> None:
        checks.append({
            "name": name,
            "status": "passed" if ok else ("info" if severity == "info" else "blocked"),
            "detail": detail,
        })

    check("config_file", not errors, "; ".join(errors) or "configuration file is readable")
    if errors:
        return {
            "schema_version": DOCTOR_SCHEMA_VERSION,
            "config_path": str(path),
            "ok": False,
            "checks": checks,
        }

    title = str(config.get("title") or "").strip()
    warnings = []
    check("title", bool(title), "title is configured" if title else "title is missing")
    try:
        policy = PipelinePolicy.from_config(config)
    except ValueError as exc:
        policy = None
        check("pipeline", False, str(exc))
    else:
        check("pipeline", True, f"pipeline: {policy.kind}")
    output_dir = book_output_dir(title) if title else Path("output") / "untitled"
    try:
        from pdf2epub.refine.footnote_options import footnote_mode_warnings
        warnings = footnote_mode_warnings(output_dir, config)
    except ValueError:
        warnings = []
    try:
        input_type, input_path = _resolve_input(config, path, output_dir)
        check("input", input_path.is_file(), str(input_path) if input_path.is_file() else f"input file is missing: {input_path}")
    except (OSError, ValueError) as exc:
        input_type, input_path = "unknown", Path()
        check("input", False, str(exc))

    if policy is not None:
        stages = workflow_stages_for(policy.kind)
        check(
            "pipeline_stages",
            bool(stages),
            f"{policy.kind}: "
            + " → ".join(stage.command for stage in stages if stage.key != "status"),
            severity="info",
        )
        if policy.requires_compressed_cache and input_type not in {"epub", "unknown"}:
            check(
                "pipeline_input",
                False,
                "pipeline: html expects an EPUB/MOBI/AZW3 input",
            )

    ocr = config.get("ocr") if isinstance(config.get("ocr"), Mapping) else {}
    primary = str(ocr.get("backend") or "chandra").strip().lower()
    supported = set(supported_backends())
    primary_ok = primary in supported
    check("ocr.primary_backend", primary_ok, f"{primary} (supported: {', '.join(sorted(supported))})")

    secondary_enabled = secondary_ocr_enabled(config)
    secondary = secondary_backend_name(config)
    if secondary_enabled:
        check(
            "ocr.secondary_backend",
            secondary in supported,
            f"{secondary or 'missing'} (supported: {', '.join(sorted(supported))})",
        )
        check("ocr.secondary_distinct", secondary != primary, "secondary backend differs from primary")
    else:
        check("ocr.secondary_backend", True, "secondary OCR is disabled", severity="info")

    try:
        from pdf2epub.ocr_consensus import validate_ocr_config

        validate_ocr_config(config)
        check("ocr.configuration", True, "OCR configuration is internally consistent")
    except ValueError as exc:
        check("ocr.configuration", False, str(exc))

    if policy is not None and (config.get("proofreading") or {}).get("enabled"):
        from pdf2epub.proofreading.reviewer import codex_command

        try:
            executable = codex_command()[0]
            check("proofreading.codex_cli", True, f"{executable} (offline PATH check only)")
        except ValueError as exc:
            check("proofreading.codex_cli", False, str(exc))

    required_modules: dict[str, str] = {
        "chandra": "openai",
        "deepseek": "openai, pymupdf, PIL",
        "vllm": "anthropic, google.genai, openai, tenacity",
    }
    selected_backends = [primary]
    if secondary_enabled and secondary:
        selected_backends.append(secondary)
    for backend in dict.fromkeys(selected_backends):
        if backend == "deepseek":
            from pdf2epub.ocr.backends.deepseek_options import DeepSeekOptions

            try:
                options = DeepSeekOptions.read(config)
                options.request_key()
                check("ocr.deepseek", True, f"{options.model}, {options.output_mode} (offline settings check)")
            except ValueError as exc:
                check("ocr.deepseek", False, str(exc))
        if backend not in required_modules:
            check(
                f"dependency.{backend}",
                False,
                "backend is not registered; remove the retired or unknown backend configuration",
            )
            continue
        module_names = [item.strip() for item in required_modules[backend].split(",") if item.strip()]
        missing = [module for module in module_names if not _dependency_available(module)]
        check(
            f"dependency.{backend}",
            not missing,
            "selected backend dependencies are importable"
            if not missing
            else "missing: " + ", ".join(missing),
        )

    check(
        "output_directory",
        output_dir.is_dir(),
        str(output_dir) if output_dir.is_dir() else "output directory does not exist yet",
        severity="info",
    )
    status = build_status(path)
    check(
        "workflow_status",
        not status.get("errors"),
        "workflow status can be evaluated"
        if not status.get("errors")
        else "; ".join(status["errors"]),
    )
    return {
        "schema_version": DOCTOR_SCHEMA_VERSION,
        "config_path": str(path),
        "ok": not any(item["status"] == "blocked" for item in checks),
        "checks": checks,
        "warnings": warnings,
        "status": status,
    }


def _print_json(report: Mapping[str, Any]) -> None:
    print(json.dumps(report, ensure_ascii=False, indent=2))


def status_command(args: Any) -> int:
    report = build_status(getattr(args, "config", "config.yaml"))
    if getattr(args, "json", False):
        _print_json(report)
    else:
        print(f"配置: {report['config_path']}")
        if report.get("pipeline"):
            print(f"流程: {report['pipeline']} ({report.get('input_type') or 'unknown'})")
        if report.get("output_dir"):
            print(f"输出: {report['output_dir']}")
        evidence = report.get("ocr_evidence")
        if evidence:
            verified = "已交叉验证" if evidence["cross_verified"] else "未交叉验证"
            print(f"OCR 证据: {evidence['mode']} ({verified}) — {evidence['detail']}")
        boundary = report.get("boundary_preview")
        if boundary and boundary.get("suspect_count"):
            print(
                f"边界预检: {boundary['suspect_count']} 处可疑跨页合并（"
                + ", ".join(boundary.get("units", [])[:5])
                + "）"
            )
        if report.get("errors"):
            for error in report["errors"]:
                print(f"阻断: {error}")
        for stage in report.get("stages", []):
            print(f"[{stage['status']}] {stage['name']}: {stage['detail']}")
        gates = report.get("review_gates") or []
        if gates:
            print("Subagent 复核门:")
            for gate in gates:
                flag = "需要复核" if gate["needs_subagent"] else "无需复核"
                print(f"  [{gate['status']}] {gate['name']} ({flag}): {gate['detail']}")
        if report.get("next_command"):
            print(f"下一步: {report['next_command']}")
        elif report.get("blocked_stage"):
            print(
                f"阻塞: {report['blocked_stage']} — {report.get('blocked_reason') or 'unavailable'}"
            )
            print("下一步: 先解决上述阻塞；无法执行的阶段不会给出可运行命令")
    return 1 if report.get("errors") else 0


def doctor_command(args: Any) -> int:
    report = build_doctor(getattr(args, "config", "config.yaml"))
    if getattr(args, "json", False):
        _print_json(report)
    else:
        print(f"配置: {report['config_path']}")
        for check in report.get("checks", []):
            print(f"[{check['status']}] {check['name']}: {check['detail']}")
        for warning in report.get("warnings", []):
            if isinstance(warning, Mapping) and warning.get("message"):
                print(f"[warning] {warning['message']}")
        print("doctor: " + ("通过" if report.get("ok") else "存在阻断"))
    return 0 if report.get("ok") else 1


__all__ = [
    "build_doctor",
    "build_status",
    "doctor_command",
    "status_command",
]
