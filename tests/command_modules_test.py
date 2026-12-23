import argparse
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from pdf2epub.commands import __all__ as command_modules
from pdf2epub.commands import html as html_commands
import pdf2epub.commands.registry as command_registry
from pdf2epub.commands.markdown_context import _load_pdf_file_contexts
from pdf2epub.commands.pdf import _resolve_pdf_markdown_source
from pdf2epub.pdf_unit_roles import load_pdf_file_roles
from pdf2epub.commands.sources import _resolve_pdf_polish_source
from pdf2epub.commands.registry import register_command_parsers
from pdf2epub.commands.runtime import load_book_context
from pdf2epub.refine.footnote_status import FOOTNOTE_NORMALIZATION_SCHEMA_VERSION
from pdf2epub.refine.footnote_effective_decisions import EFFECTIVE_DECISIONS_VERSION
from pdf2epub.refine.footnote_contracts import FOOTNOTE_PREPARE_SCHEMA_VERSION
from pdf2epub.workflow_contracts import markdown_validation_schema_version, sha256_file
from pdf2epub.workflow_contract import CLI_COMMANDS


def test_command_package_exposes_workflow_modules_without_eager_exports():
    assert command_modules == [
        "entities",
        "glossary",
        "html",
        "markdown",
        "novel",
        "ocr",
        "page_furniture",
        "pdf",
        "refine",
        "runtime",
        "sources",
        "tex",
        "toc",
    ]


def test_command_registry_registers_every_workflow_command():
    parser = argparse.ArgumentParser()
    subparsers = parser.add_subparsers(dest="command")

    register_command_parsers(subparsers)

    assert set(subparsers.choices) == set(CLI_COMMANDS)
    assert set(subparsers.choices) == {
        "build-epub",
        "build-html-epub",
        "build-novel-epub",
        "metadata-prepare",
        "metadata-fetch",
        "metadata-validate",
        "metadata-status",
        "check-ready",
        "doctor",
        "dispatch-status",
        "dispatch-record-failure",
        "dispatch-resume",
        "dispatch-plan",
        "extract-entities",
        "extract-entities-aggregate",
        "extract-entities-validate",
        "footnote-apply",
        "footnote-prepare",
        "footnote-review-summary",
        "footnote-merge",
        "footnote-validate",
        "illustration-apply",
        "illustration-prepare",
        "illustration-validate",
        "glossary-candidates",
        "html-prepare",
        "html-skeleton-retry",
        "html-skeleton-restore",
        "html-validate",
        "ocr-pages",
        "ocr-consensus-rebuild",
        "ocr-correct",
        "ocr-correct-validate",
        "repair-page-furniture",
        "repair-page-furniture-validate",
        "polish",
        "polish-validate",
        "proofread-prepare",
        "proofread-run",
        "proofread-validate",
        "proofread-status",
        "refine",
        "refine-local",
        "refine-prepare",
        "refine-validate",
        "translate",
        "term-memory-publish",
        "term-memory-review-prepare",
        "translate-arxiv",
        "translate-arxiv-validate",
        "translate-novel",
        "translate-novel-validate",
        "translate-toc",
        "translate-toc-validate",
        "translate-validate",
        "status",
            "special-unit-apply",
            "special-unit-prepare",
    }
    assert all(
        subparser.get_default("func") is not None
        for subparser in subparsers.choices.values()
    )


def test_command_registry_defers_workflow_imports(monkeypatch):
    parser = argparse.ArgumentParser()
    subparsers = parser.add_subparsers(dest="command")

    def fail_import(*args, **kwargs):
        raise AssertionError("workflow modules should load only when a command runs")

    monkeypatch.setattr(command_registry, "import_module", fail_import)
    register_command_parsers(subparsers)


def test_footnote_review_summary_uses_lazy_read_only_handler(monkeypatch):
    parser = argparse.ArgumentParser()
    subparsers = parser.add_subparsers(dest="command")
    register_command_parsers(subparsers)
    calls = []

    class HandlerModule:
        @staticmethod
        def footnote_review_summary_command(args):
            calls.append(args)
            return 0

    monkeypatch.setattr(command_registry, "import_module", lambda name: HandlerModule if name == "pdf2epub.commands.footnote_diagnostics" else None)
    args = parser.parse_args(["footnote-review-summary", "--json"])
    assert args.func(args) == 0
    assert calls == [args]
def test_polish_validate_parser_accepts_single_file_checkpoint():
    parser = argparse.ArgumentParser()
    subparsers = parser.add_subparsers(dest="command")
    register_command_parsers(subparsers)

    args = parser.parse_args(["polish-validate", "--file", "chapter_8.5.md"])

    assert args.file == "chapter_8.5.md"


def test_translate_and_polish_accept_dry_run():
    parser = argparse.ArgumentParser()
    subparsers = parser.add_subparsers(dest="command")
    register_command_parsers(subparsers)

    assert parser.parse_args(["translate", "--resume", "--dry-run"]).dry_run is True
    assert parser.parse_args(["polish", "--resume", "--dry-run"]).dry_run is True


def test_html_prepare_logs_generated_handoff_directory_and_scopes_validation_prompt(tmp_path, monkeypatch):
    from types import SimpleNamespace
    import pdf2epub.glossary as glossary
    import pdf2epub.html_translation as html_translation

    output_dir = tmp_path / "output"
    compressed = output_dir / "compressed_units"
    translated = output_dir / "translated_compressed"
    compressed.mkdir(parents=True)
    translated.mkdir()
    (compressed / "chapter.part1.md").write_text("<p>Source</p>", encoding="utf-8")
    (compressed / "chapter.mapping.json").write_text(
        json.dumps({"translation_parts": ["chapter.part1.md"]}), encoding="utf-8"
    )
    input_epub = output_dir / "input.epub"
    input_epub.write_bytes(b"synthetic epub")
    config = {"translation": {"require_entities": False, "target_language": "Chinese"}}

    class Pipeline:
        source_language = "English"
        book_title = "HTML fixture"
        compressed_units_dir = compressed
        translated_dir = translated

        def __init__(self, **_kwargs):
            pass

        @staticmethod
        def declared_translation_files():
            return ["chapter.part1.md"]

        @staticmethod
        def translation_file_roles(_files):
            return {}

    monkeypatch.setattr(html_commands, "_load_html_book_context", lambda *_: (config, "HTML fixture", output_dir, input_epub))
    monkeypatch.setattr("pdf2epub.utils.ebook_converter.needs_conversion", lambda _path: False)
    monkeypatch.setattr(html_translation, "HTMLEpubPipeline", Pipeline)
    monkeypatch.setattr(html_commands, "entity_context_is_current", lambda *_: False)
    monkeypatch.setattr(html_commands, "_load_html_chapter_groups", lambda *_: {})
    monkeypatch.setattr(glossary, "load_selected_glossaries", lambda *_: SimpleNamespace(context_files={}, rules=()))
    monkeypatch.setattr(glossary, "build_unit_glossary_contexts", lambda *_args, **_kwargs: {})
    logs = []
    monkeypatch.setattr(html_commands.logger, "info", lambda message: logs.append(str(message)))

    result = html_commands._prepare_html_command(SimpleNamespace(
        config=str(tmp_path / "config.yaml"), skip_extract=True, skip_entities=True,
        source_language=None, target_language=None, resume=False,
    ))

    assert result == 0
    generated_manifests = list((output_dir / "translate-html_worker_handoffs").glob("translate-html_subagent_manifest_*.json"))
    assert generated_manifests
    logged_directory = next(line.removeprefix("Worker handoffs: ") for line in logs if line.startswith("Worker handoffs:"))
    assert Path(logged_directory) == output_dir / "translate-html_worker_handoffs"
    generated_prompts = list((output_dir / "translate-html_worker_handoffs").glob("translate-html_subagent_prompt_*.md"))
    prompt = generated_prompts[0].read_text(encoding="utf-8")
    assert "assigned `.partN.md` file" in prompt
    assert "only files in this worker's `assigned_files`" in prompt
    assert "do not run full-book validation" in prompt
    parent_manifest = json.loads(
        (output_dir / "translate-html_subagent_manifest.json").read_text(encoding="utf-8")
    )
    guide_path = output_dir / parent_manifest["dispatch_operator_prompt"]
    guide = guide_path.read_text(encoding="utf-8")
    assert parent_manifest["dispatch_strategy"] == "ordinary_before_large_with_extreme_barriers"
    assert "main agent only" in guide
    assert "Wave 1" in guide
    assert "scoped prompt" in " ".join(logs).lower()
    assert "dispatch guide (static plan; does not start workers)" in " ".join(logs)
    assert "independent worker conversations" in guide
    assert "translate-html_dispatch_prompt.md" in " ".join(logs)



def test_html_prepare_dynamic_terminology_completes_and_persists_manifest(tmp_path, monkeypatch):
    import hashlib
    from types import SimpleNamespace
    import pdf2epub.glossary as glossary
    import pdf2epub.html_translation as html_translation

    output_dir = tmp_path / "output"
    compressed = output_dir / "compressed_units"
    translated = output_dir / "translated_compressed"
    compressed.mkdir(parents=True)
    translated.mkdir()
    (compressed / "chapter.part1.md").write_text("<p>social form</p>", encoding="utf-8")
    (compressed / "chapter.mapping.json").write_text(json.dumps({
        "translation_parts": ["chapter.part1.md"],
        "original_extension": ".xhtml",
    }), encoding="utf-8")
    input_epub = output_dir / "input.epub"
    input_epub.write_bytes(b"synthetic epub")
    config = {"translation": {
        "require_entities": False,
        "source_language": "English",
        "target_language": "Chinese",
        "dynamic_terminology": {"enabled": True},
    }}

    class Pipeline:
        def __init__(self, **_kwargs):
            self.source_language = "English"
            self.book_title = "HTML dynamic fixture"
            self.compressed_units_dir = compressed
            self.translated_dir = translated

        @staticmethod
        def declared_translation_files():
            return ["chapter.part1.md"]

        @staticmethod
        def translation_file_roles(_files):
            return {}

    monkeypatch.setattr(html_commands, "_load_html_book_context", lambda *_: (
        config, "HTML dynamic fixture", output_dir, input_epub,
    ))
    monkeypatch.setattr("pdf2epub.utils.ebook_converter.needs_conversion", lambda _path: False)
    monkeypatch.setattr(html_translation, "HTMLEpubPipeline", Pipeline)
    monkeypatch.setattr(html_commands, "entity_context_is_current", lambda *_: False)
    monkeypatch.setattr(html_commands, "_load_html_chapter_groups", lambda _pipeline, _files: {
        "chapter-1": ["chapter.part1.md"],
    })
    monkeypatch.setattr(glossary, "load_selected_glossaries", lambda *_: SimpleNamespace(context_files={}, rules=()))
    monkeypatch.setattr(glossary, "build_unit_glossary_contexts", lambda *_args, **_kwargs: {})

    result = html_commands._prepare_html_command(SimpleNamespace(
        config=str(tmp_path / "config.yaml"), skip_extract=True, skip_entities=True,
        source_language=None, target_language=None, resume=False,
        confirm_no_active_sessions=True,
    ))

    assert result == 0
    manifest_path = output_dir / "translate-html_subagent_manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    dynamic = manifest["dynamic_terminology"]
    assert dynamic["enabled"] is True
    assert dynamic["preexisting_target_inventory"] == {}
    expected_inventory_hash = hashlib.sha256(b"{}").hexdigest()
    assert dynamic["preexisting_target_inventory_sha256"] == expected_inventory_hash
    assert manifest["worker_handoffs"]
    scoped = json.loads((output_dir / manifest["worker_handoffs"][0]["manifest"]).read_text(encoding="utf-8"))
    assert scoped["dynamic_terminology"]["candidate_sidecar"].startswith("scratch/dynamic_terminology/translate-html/")


def test_polish_validate_parser_accepts_check_only():
    parser = argparse.ArgumentParser()
    subparsers = parser.add_subparsers(dest="command")
    register_command_parsers(subparsers)

    args = parser.parse_args(
        ["polish-validate", "--file", "chapter_8.5.md", "--check-only"]
    )

    assert args.file == "chapter_8.5.md"
    assert args.check_only is True


def test_polish_validate_check_only_requires_file():
    from pdf2epub.commands import markdown as markdown_commands

    args = SimpleNamespace(check_only=True, file=None)

    assert markdown_commands.polish_validate_command(args) == 1


def test_polish_validate_check_only_writes_no_checkpoint_or_validated_copy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    from pdf2epub.commands import markdown as markdown_commands

    output_dir = tmp_path / "output"
    source_dir = output_dir / "ocr_markdown"
    target_dir = output_dir / "polished_markdown"
    source_dir.mkdir(parents=True)
    target_dir.mkdir(parents=True)
    text = "A short but complete paragraph for read-only polish validation.\n"
    (source_dir / "unit.md").write_text(text, encoding="utf-8")
    (target_dir / "unit.md").write_text(text, encoding="utf-8")
    context = SimpleNamespace(
        config={"footnotes": {"mode": "disabled"}},
        book_title="Book",
        output_dir=output_dir,
        config_path=tmp_path / "config.yaml",
    )
    monkeypatch.setattr(
        markdown_commands, "load_book_context", lambda args, stage, **kwargs: context
    )
    monkeypatch.setattr(
        markdown_commands,
        "_resolve_pdf_polish_source",
        lambda output, config: (source_dir, "ocr"),
    )
    monkeypatch.setattr(markdown_commands, "load_pdf_file_roles", lambda output: {})
    monkeypatch.setattr(markdown_commands, "_load_pdf_toc_titles", lambda output: [])
    monkeypatch.setattr(
        markdown_commands, "_load_pdf_continuation_toc_titles", lambda output: {}
    )
    args = SimpleNamespace(
        check_only=True,
        file="unit.md",
        allow_review_warnings=False,
    )

    assert markdown_commands._validate_pdf_markdown_task(args, "polish") == 0
    checkpoint = output_dir / "polish_file_validation.json"
    assert not checkpoint.exists()
    assert not (target_dir / "validated" / "unit.md").exists()

    sentinel = {"schema_version": 99, "task": "polish", "files": {"unit.md": "old"}}
    checkpoint.write_text(json.dumps(sentinel), encoding="utf-8")
    assert markdown_commands._validate_pdf_markdown_task(args, "polish") == 0
    assert json.loads(checkpoint.read_text(encoding="utf-8")) == sentinel


def test_translate_validate_parser_accepts_check_only_and_writes_no_checkpoint(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    from pdf2epub.commands import markdown as markdown_commands

    parser = argparse.ArgumentParser()
    subparsers = parser.add_subparsers(dest="command")
    register_command_parsers(subparsers)
    parsed = parser.parse_args(
        ["translate-validate", "--file", "chapter_1.md", "--check-only"]
    )
    assert parsed.file == "chapter_1.md"
    assert parsed.check_only is True

    output_dir = tmp_path / "output"
    source_dir = output_dir / "polished_markdown" / "validated"
    target_dir = output_dir / "translated"
    source_dir.mkdir(parents=True)
    target_dir.mkdir(parents=True)
    (source_dir / "unit.md").write_text("# Heading\n\nBody.\n", encoding="utf-8")
    (target_dir / "unit.md").write_text("# 标题\n\n正文。\n", encoding="utf-8")
    config_path = tmp_path / "config.yaml"
    config_path.write_text("title: Book\npipeline: pdf_translation\nocr:\n  backend: chandra\n  secondary:\n    enabled: false\n", encoding="utf-8")
    context = SimpleNamespace(
        config={"translation": {"target_language": "Chinese"}},
        book_title="Book",
        output_dir=output_dir,
        config_path=config_path,
    )
    monkeypatch.setattr(markdown_commands, "load_book_context", lambda *_a, **_kw: context)
    monkeypatch.setattr(
        markdown_commands, "_resolve_pdf_markdown_source", lambda *_a, **_kw: (source_dir, "polished")
    )
    monkeypatch.setattr(markdown_commands, "load_pdf_file_roles", lambda _output: {})
    monkeypatch.setattr(markdown_commands, "_pdf_file_role_sources", lambda _output: {})
    monkeypatch.setattr(markdown_commands, "_apply_local_toc_heading_binding", lambda *_a, **_kw: None)

    args = SimpleNamespace(
        config=str(config_path),
        check_only=True,
        file="unit.md",
        allow_review_warnings=False,
        fix_reference_heading=False,
        target_language=None,
        final=False,
    )
    assert markdown_commands.translate_validate_command(args) == 0
    assert not (output_dir / "translate_file_validation.json").exists()
    assert not (target_dir / "validated" / "unit.md").exists()


def test_polish_validate_check_only_does_not_read_sibling_contexts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    from pdf2epub.commands import markdown as markdown_commands
    from pdf2epub import markdown_validation_persistence

    output_dir = tmp_path / "output"
    source_dir = output_dir / "ocr_markdown"
    target_dir = output_dir / "polished_markdown"
    source_dir.mkdir(parents=True)
    target_dir.mkdir(parents=True)
    text = "A short but complete paragraph for read-only polish validation.\n"
    (source_dir / "unit.md").write_text(text, encoding="utf-8")
    (source_dir / "chapter_other.md").write_text(text, encoding="utf-8")
    (target_dir / "unit.md").write_text(text, encoding="utf-8")
    (target_dir / "chapter_other.md").write_text(text, encoding="utf-8")
    (source_dir / "tree_progress.json").write_text('{"units": []}', encoding="utf-8")
    from pdf2epub.markdown_handoff_planning import _boundary_mapping_projection
    from pdf2epub.refine.unit_mapping import load_pdf_continuation_files

    continuations = load_pdf_continuation_files(output_dir, source_dir)
    mapping_payload = json.dumps(
        _boundary_mapping_projection("unit.md", continuations),
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    import hashlib

    manifest = {
        "task": "polish",
        "source_dir": "ocr_markdown",
        "source_language": "English",
        "target_language": "Chinese",
        "unit_context_sha256": {},
        "unit_context_files": {},
        "boundary_context_sha256": {"unit.md": "a" * 64},
        "boundary_context_mapping_sha256": {
            "unit.md": hashlib.sha256(mapping_payload.encode("utf-8")).hexdigest()
        },
        "boundary_context_sources": {
            "unit.md": [
                {
                    "source_file": "chapter_other.md",
                    "source_sha256": sha256_file(source_dir / "chapter_other.md"),
                }
            ]
        },
        "boundary_context_mapping_source": "tree_progress",
    }
    (output_dir / "polish_subagent_manifest.json").write_text(
        json.dumps(manifest), encoding="utf-8"
    )

    context = SimpleNamespace(
        config={"footnotes": {"mode": "disabled"}},
        book_title="Book",
        output_dir=output_dir,
        config_path=tmp_path / "config.yaml",
    )
    monkeypatch.setattr(
        markdown_commands, "load_book_context", lambda args, stage, **kwargs: context
    )
    monkeypatch.setattr(
        markdown_commands,
        "_resolve_pdf_polish_source",
        lambda output, config: (source_dir, "ocr"),
    )
    monkeypatch.setattr(markdown_commands, "load_pdf_file_roles", lambda output: {})
    monkeypatch.setattr(markdown_commands, "_load_pdf_toc_titles", lambda output: [])
    monkeypatch.setattr(
        markdown_commands, "_load_pdf_continuation_toc_titles", lambda output: {}
    )

    reads: list[str] = []
    mapping_loads: list[str] = []
    real_sha256_file = markdown_validation_persistence.sha256_file
    from pdf2epub.refine import unit_mapping as unit_mapping_module

    real_load_continuations = unit_mapping_module.load_pdf_continuation_files

    def recording_sha256_file(path):
        reads.append(Path(path).name)
        return real_sha256_file(path)

    def recording_load_continuations(output, source):
        mapping_loads.append(str(output))
        return real_load_continuations(output, source)

    monkeypatch.setattr(
        markdown_validation_persistence, "sha256_file", recording_sha256_file
    )
    monkeypatch.setattr(
        unit_mapping_module, "load_pdf_continuation_files", recording_load_continuations
    )

    check_args = SimpleNamespace(
        check_only=True,
        file="unit.md",
        allow_review_warnings=False,
    )
    assert markdown_commands._validate_pdf_markdown_task(check_args, "polish") == 0
    assert not (output_dir / "polish_file_validation.json").exists()
    assert "chapter_other.md" not in reads
    assert mapping_loads == []

    reads.clear()
    file_args = SimpleNamespace(
        check_only=False,
        file="unit.md",
        allow_review_warnings=False,
    )
    assert markdown_commands._validate_pdf_markdown_task(file_args, "polish") == 0
    assert (output_dir / "polish_file_validation.json").is_file()
    # A formal single-file checkpoint keeps the boundary guard.
    assert "chapter_other.md" in reads
    assert mapping_loads

    # Full validation evaluates the same book-level boundary context and also
    # passes when the prepared neighbor hash is current.
    (tmp_path / "config.yaml").write_text("footnotes: {mode: disabled}\n", encoding="utf-8")
    full_args = SimpleNamespace(
        check_only=False,
        file=None,
        allow_review_warnings=False,
    )
    assert markdown_commands._validate_pdf_markdown_task(full_args, "polish") == 0
    assert "chapter_other.md" in reads


def test_polish_revalidation_replaces_old_schema_receipt(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    from pdf2epub.commands import markdown as markdown_commands
    from pdf2epub.validation_receipts import validation_receipt_is_current

    output_dir = tmp_path / "output"
    source_dir = output_dir / "ocr_markdown"
    target_dir = output_dir / "polished_markdown"
    source_dir.mkdir(parents=True)
    target_dir.mkdir(parents=True)
    (source_dir / "unit.md").write_text("citation <sup>2</sup>", encoding="utf-8")
    (target_dir / "unit.md").write_text("citation <sup>2</sup>", encoding="utf-8")
    config_path = tmp_path / "config.yaml"
    config_path.write_text("footnotes: {mode: disabled}\n", encoding="utf-8")
    context = SimpleNamespace(
        config={"footnotes": {"mode": "disabled"}},
        book_title="Book", output_dir=output_dir, config_path=config_path,
    )
    monkeypatch.setattr(markdown_commands, "load_book_context", lambda args, stage, **kwargs: context)
    monkeypatch.setattr(markdown_commands, "_resolve_pdf_polish_source", lambda output, config: (source_dir, "ocr"))
    monkeypatch.setattr(markdown_commands, "load_pdf_file_roles", lambda output: {})
    monkeypatch.setattr(markdown_commands, "_load_pdf_toc_titles", lambda output: [])
    monkeypatch.setattr(markdown_commands, "_load_pdf_continuation_toc_titles", lambda output: {})
    report_path = output_dir / "polish_validation.json"
    report_path.write_text(json.dumps({"schema_version": markdown_validation_schema_version("polish") - 1}), encoding="utf-8")

    def validate(*args, **kwargs):
        return {
            "schema_version": markdown_validation_schema_version("polish"),
            "task": "polish", "scope": "full", "all_passed": True,
            "valid_files": ["unit.md"], "files_checked": ["unit.md"],
            "source_sha256": {"unit.md": sha256_file(source_dir / "unit.md")},
            "target_sha256": {"unit.md": sha256_file(target_dir / "unit.md")},
            "completed": 1, "total": 1, "invalid": [], "missing": [],
            "validated_dir": str(target_dir / "validated"),
        }

    from pdf2epub import markdown_subagent_validation

    monkeypatch.setattr(markdown_subagent_validation, "validate_markdown_subagent", validate)
    assert markdown_commands._validate_pdf_markdown_task(
        SimpleNamespace(file=None, check_only=False, allow_review_warnings=False), "polish"
    ) == 0
    stored = json.loads(report_path.read_text(encoding="utf-8"))
    assert stored["schema_version"] == markdown_validation_schema_version("polish")
    assert validation_receipt_is_current(
        report_path, source_dir, target_dir, task="polish", config_path=config_path
    )


def test_pdf_source_stage_selects_only_current_polished_output(tmp_path: Path):
    ocr_dir = tmp_path / "ocr_markdown"
    polished_dir = tmp_path / "polished_markdown" / "validated"
    ocr_dir.mkdir()
    polished_dir.mkdir(parents=True)
    source = ocr_dir / "chapter_1.md"
    polished = polished_dir / source.name
    source.write_text("source", encoding="utf-8")

    assert _resolve_pdf_markdown_source(
        tmp_path, {"translation": {"source_stage": "auto"}, "footnotes": {"mode": "disabled"}}
    ) == (ocr_dir, "ocr")
    with pytest.raises(ValueError, match="requires a current polish validation receipt"):
        _resolve_pdf_markdown_source(
            tmp_path, {"translation": {"source_stage": "polished"}, "footnotes": {"mode": "auto"}}
        )

    polished.write_text("polished", encoding="utf-8")
    (tmp_path / "polish_validation.json").write_text(
        json.dumps(
            {
                "schema_version": markdown_validation_schema_version("polish"),
                "task": "polish",
                "scope": "full",
                "all_passed": True,
                "source_sha256": {source.name: sha256_file(source)},
                "target_sha256": {polished.name: sha256_file(polished)},
            }
        ),
        encoding="utf-8",
    )
    assert _resolve_pdf_markdown_source(
        tmp_path, {"translation": {"source_stage": "auto"}, "footnotes": {"mode": "disabled"}}
    ) == (polished_dir, "polished")


def test_polish_prefers_current_footnote_normalized_source(tmp_path: Path):
    source_dir = tmp_path / "ocr_markdown"
    normalized_dir = tmp_path / "footnote_normalized"
    source_dir.mkdir()
    normalized_dir.mkdir()
    (source_dir / "chapter_1.md").write_text("source", encoding="utf-8")
    (normalized_dir / "chapter_1.md").write_text("normalized", encoding="utf-8")
    (source_dir / "tree_progress.json").write_text(json.dumps({"units": [{
        "unit_id": "chapter_1", "file": "chapter_1.md", "page_range": [1, 1],
    }]}), encoding="utf-8")
    (tmp_path / "toc_tree.json").write_text("{}", encoding="utf-8")
    candidates_path = tmp_path / "footnote_candidates.json"
    candidates_path.write_text(
        json.dumps(
            {
                "schema_version": FOOTNOTE_PREPARE_SCHEMA_VERSION,
                "continuation_reviews": [],
                "ocr_evidence_mode": "single_ocr",
                "footnote_mode": "footnotes",
                "source_sha256": {"chapter_1.md": sha256_file(source_dir / "chapter_1.md")},
                "target_sha256": {"chapter_1.md": sha256_file(normalized_dir / "chapter_1.md")},
            }
        ),
        encoding="utf-8",
    )
    (tmp_path / "footnote_decision_validation.json").write_text(
        json.dumps(
            {
                "valid": True,
                "status": "validated",
                "schema_version": FOOTNOTE_PREPARE_SCHEMA_VERSION,
                "continuation_reviews": [],
                "ocr_evidence_mode": "single_ocr",
                "footnote_mode": "footnotes",
                "effective_decisions_version": EFFECTIVE_DECISIONS_VERSION,
                "effective_decisions": [],
                "source_sha256": {"chapter_1.md": sha256_file(source_dir / "chapter_1.md")},
                "candidate_report_sha256": sha256_file(candidates_path),
            }
        ),
        encoding="utf-8",
    )
    from pdf2epub.refine.footnote_result_audit import audit_footnote_result

    result_audit = audit_footnote_result(
        {"chapter_1.md": "source"},
        target_texts={"chapter_1.md": "normalized"},
        mode="footnotes",
    )
    result_audit["candidate_report_sha256"] = sha256_file(candidates_path)
    result_audit["decision_validation_sha256"] = sha256_file(
        tmp_path / "footnote_decision_validation.json"
    )
    (tmp_path / "footnote_result_audit.json").write_text(
        json.dumps(result_audit), encoding="utf-8"
    )
    from pdf2epub.workflow_contracts import atomic_write_text

    atomic_write_text(
        tmp_path / "footnote_normalization.json",
        json.dumps(
            {
                "schema_version": FOOTNOTE_NORMALIZATION_SCHEMA_VERSION,
                "valid": True,
                "status": "validated",
                "source_dir": "ocr_markdown",
                "target_dir": "footnote_normalized",
                "ocr_evidence_mode": "single_ocr",
                "effective_decisions_version": EFFECTIVE_DECISIONS_VERSION,
                "effective_decisions": [],
                "source_sha256": {"chapter_1.md": sha256_file(source_dir / "chapter_1.md")},
                "target_sha256": {
                    "chapter_1.md": sha256_file(normalized_dir / "chapter_1.md")
                },
                "tree_progress_sha256": sha256_file(source_dir / "tree_progress.json"),
                "toc_tree_sha256": sha256_file(tmp_path / "toc_tree.json"),
                "candidate_report_sha256": sha256_file(
                    tmp_path / "footnote_candidates.json"
                ),
                "decision_validation_sha256": sha256_file(
                    tmp_path / "footnote_decision_validation.json"
                ),
                "result_audit_sha256": sha256_file(
                    tmp_path / "footnote_result_audit.json"
                ),
                "result_audit_version": result_audit["schema_version"],
            }
        ),
    )

    assert _resolve_pdf_polish_source(tmp_path) == (normalized_dir, "footnote_normalized")
    assert _resolve_pdf_polish_source(
        tmp_path, {"footnotes": {"mode": "disabled"}}
    ) == (source_dir, "ocr")

    # Reflow refreshes candidate and decision metadata before apply. The prior
    # normalized text remains the source baseline while those receipts are stale.
    candidates_path.write_text(json.dumps({"schema_version": FOOTNOTE_PREPARE_SCHEMA_VERSION,
                                          "continuation_reviews": [], "refreshed": True}),
                               encoding="utf-8")
    assert _resolve_pdf_polish_source(
        tmp_path, {"footnotes": {"mode": "footnotes"}}
    ) == (normalized_dir, "footnote_normalized")
    from pdf2epub.refine.footnote_status import footnote_normalization_status
    assert footnote_normalization_status(
        tmp_path, config={"footnotes": {"mode": "footnotes"}}
    )["current"] is False
    assert _resolve_pdf_polish_source(
        tmp_path, {"footnotes": {"mode": "footnotes"}}
    ) == (normalized_dir, "footnote_normalized")


def test_normalized_source_selection_fails_closed_on_bad_baseline_or_mode(tmp_path: Path):
    source_dir = tmp_path / "ocr_markdown"
    normalized_dir = tmp_path / "footnote_normalized"
    source_dir.mkdir()
    normalized_dir.mkdir()
    source = source_dir / "chapter.md"
    target = normalized_dir / "chapter.md"
    source.write_text("source", encoding="utf-8")
    target.write_text("normalized", encoding="utf-8")
    (source_dir / "tree_progress.json").write_text("{}", encoding="utf-8")
    (tmp_path / "toc_tree.json").write_text("{}", encoding="utf-8")
    receipt = tmp_path / "footnote_normalization.json"
    receipt.write_text(json.dumps({
        "schema_version": FOOTNOTE_NORMALIZATION_SCHEMA_VERSION,
        "valid": True, "status": "validated", "source_dir": "ocr_markdown",
        "target_dir": "footnote_normalized",
        "source_sha256": {source.name: sha256_file(source)},
        "target_sha256": {target.name: sha256_file(target)},
        "tree_progress_sha256": sha256_file(source_dir / "tree_progress.json"),
        "toc_tree_sha256": sha256_file(tmp_path / "toc_tree.json"),
    }), encoding="utf-8")

    with pytest.raises(ValueError, match="footnotes.mode"):
        _resolve_pdf_polish_source(tmp_path, {"footnotes": {"mode": "bogus"}})

    source.write_text("changed", encoding="utf-8")
    with pytest.raises(ValueError, match="baseline receipt"):
        _resolve_pdf_polish_source(tmp_path, {"footnotes": {"mode": "footnotes"}})

    source.write_text("source", encoding="utf-8")
    receipt_data = json.loads(receipt.read_text(encoding="utf-8"))
    receipt_data["source_sha256"][source.name] = sha256_file(source)
    receipt.write_text(json.dumps(receipt_data), encoding="utf-8")
    target.write_text("changed target", encoding="utf-8")
    with pytest.raises(ValueError, match="baseline receipt"):
        _resolve_pdf_polish_source(tmp_path, {"footnotes": {"mode": "footnotes"}})

    target.write_text("normalized", encoding="utf-8")
    receipt_data["target_sha256"][target.name] = sha256_file(target)
    receipt.write_text(json.dumps(receipt_data), encoding="utf-8")
    (tmp_path / "toc_tree.json").write_text("changed structure", encoding="utf-8")
    with pytest.raises(ValueError, match="baseline receipt"):
        _resolve_pdf_polish_source(tmp_path, {"footnotes": {"mode": "footnotes"}})

    target.write_text("normalized", encoding="utf-8")
    receipt_data["target_sha256"][target.name] = sha256_file(target)
    receipt_data["source_sha256"][source.name] = sha256_file(source)
    receipt_data["tree_progress_sha256"] = sha256_file(source_dir / "tree_progress.json")
    receipt_data["toc_tree_sha256"] = sha256_file(tmp_path / "toc_tree.json")
    receipt.write_text(json.dumps(receipt_data), encoding="utf-8")
    target.unlink()
    with pytest.raises(ValueError, match="baseline receipt"):
        _resolve_pdf_polish_source(tmp_path, {"footnotes": {"mode": "footnotes"}})

    target.write_text("normalized", encoding="utf-8")
    (source_dir / "extra.md").write_text("extra", encoding="utf-8")
    with pytest.raises(ValueError, match="baseline receipt"):
        _resolve_pdf_polish_source(tmp_path, {"footnotes": {"mode": "footnotes"}})
    (source_dir / "extra.md").unlink()

    receipt.unlink()
    with pytest.raises(ValueError, match="baseline receipt"):
        _resolve_pdf_polish_source(tmp_path, {"footnotes": {"mode": "footnotes"}})
    receipt.write_text(json.dumps(receipt_data), encoding="utf-8")
    receipt.write_text("{}", encoding="utf-8")
    with pytest.raises(ValueError, match="baseline receipt"):
        _resolve_pdf_polish_source(tmp_path, {"footnotes": {"mode": "footnotes"}})


def test_pdf_source_stage_auto_falls_back_to_ocr_without_native_probe(tmp_path: Path):
    polished_dir = tmp_path / "polished_markdown" / "validated"
    ocr_dir = tmp_path / "ocr_markdown"
    polished_dir.mkdir(parents=True)
    ocr_dir.mkdir()
    (ocr_dir / "chapter_1.md").write_text("ocr", encoding="utf-8")

    assert _resolve_pdf_markdown_source(tmp_path, {}) == (ocr_dir, "ocr")


def test_native_text_probe_does_not_bypass_polished_source(tmp_path: Path):
    ocr_dir = tmp_path / "ocr_markdown"
    pages_dir = tmp_path / "pages"
    ocr_dir.mkdir()
    pages_dir.mkdir()
    (ocr_dir / "chapter_1.md").write_text("raw native layout", encoding="utf-8")
    (pages_dir / "page_001.md").write_text("raw native layout", encoding="utf-8")
    (tmp_path / "pdf_text_probe.json").write_text(
        json.dumps(
            {
                "classification": "native_text",
                "recommendation": "use_text_layer",
            }
        ),
        encoding="utf-8",
    )
    (pages_dir / "ocr_progress.json").write_text(
        json.dumps({"mode": "native_text", "failed_pages": []}),
        encoding="utf-8",
    )

    # Native extraction skips visual OCR, but the raw page/layout source is
    # still not a translation-ready semantic-paragraph source.
    assert _resolve_pdf_markdown_source(tmp_path, {}) == (ocr_dir, "ocr")


def test_pdf_source_stage_blocks_on_stale_polished_output(tmp_path: Path):
    ocr_dir = tmp_path / "ocr_markdown"
    polished_dir = tmp_path / "polished_markdown" / "validated"
    ocr_dir.mkdir()
    polished_dir.mkdir(parents=True)
    (ocr_dir / "chapter_1.md").write_text("ocr", encoding="utf-8")
    (polished_dir / "chapter_1.md").write_text("polished", encoding="utf-8")
    with pytest.raises(ValueError, match="polish-validate"):
        _resolve_pdf_markdown_source(
            tmp_path, {"translation": {"source_stage": "auto"}}
        )


def test_pdf_source_stage_explicit_ocr_bypasses_stale_polished(tmp_path: Path):
    ocr_dir = tmp_path / "ocr_markdown"
    polished_dir = tmp_path / "polished_markdown" / "validated"
    ocr_dir.mkdir()
    polished_dir.mkdir(parents=True)
    (ocr_dir / "chapter_1.md").write_text("ocr", encoding="utf-8")
    (polished_dir / "chapter_1.md").write_text("polished", encoding="utf-8")
    assert _resolve_pdf_markdown_source(
        tmp_path, {"translation": {"source_stage": "ocr"}}
    ) == (ocr_dir, "ocr")


def test_pdf_markdown_context_helpers_propagate_roles_and_hierarchy(tmp_path: Path):
    ocr_dir = tmp_path / "ocr_markdown"
    ocr_dir.mkdir()
    (tmp_path / "toc_tree.json").write_text(
        json.dumps(
            {
                "chapters": [
                    {
                        "title": "Part I",
                        "children": [{"title": "References"}],
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    (ocr_dir / "tree_progress.json").write_text(
        json.dumps(
            {
                "units": [
                    {
                        "file": "chapter_1.1.md",
                        "part_files": ["chapter_1.1.part1.md"],
                        "type": "bibliography",
                    }
                ]
            }
        ),
        encoding="utf-8",
    )

    assert load_pdf_file_roles(tmp_path) == {
        "chapter_1.1.part1.md": "bibliography"
    }
    contexts = _load_pdf_file_contexts(tmp_path)
    assert contexts["chapter_1.1.md"] == "Part I → References"
    assert contexts["chapter_1.1.part1.md"] == "Part I → References"


def test_pdf_file_roles_read_copyright_and_frontmatter_from_tree_progress(
    tmp_path: Path,
):
    ocr_dir = tmp_path / "ocr_markdown"
    ocr_dir.mkdir()
    (ocr_dir / "tree_progress.json").write_text(
        json.dumps(
            {
                "units": [
                    {"file": "chapter_1.md", "type": "copyright"},
                    {"file": "chapter_2.md", "type": "frontmatter"},
                    {"file": "chapter_3.md", "type": "Chapter"},
                ]
            }
        ),
        encoding="utf-8",
    )

    assert load_pdf_file_roles(tmp_path) == {
        "chapter_1.md": "copyright",
        "chapter_2.md": "frontmatter",
    }


def test_pdf_file_roles_read_copyright_from_toc_fallback(tmp_path: Path):
    ocr_dir = tmp_path / "ocr_markdown"
    ocr_dir.mkdir()
    (ocr_dir / "tree_progress.json").write_text(
        json.dumps({"units": [{"file": "chapter_1.md"}]}), encoding="utf-8"
    )
    (tmp_path / "toc_tree.json").write_text(
        json.dumps(
            {
                "chapters": [
                    {"title": "Copyright", "type": "copyright"},
                    {"title": "Preface", "type": "frontmatter"},
                ]
            }
        ),
        encoding="utf-8",
    )

    roles = load_pdf_file_roles(tmp_path)

    assert roles["chapter_1.md"] == "copyright"
    assert roles["chapter_2.md"] == "frontmatter"


def test_pdf_source_stage_rejects_unknown_mode(tmp_path: Path):
    with pytest.raises(ValueError, match="source_stage"):
        _resolve_pdf_markdown_source(
            tmp_path, {"translation": {"source_stage": "unknown"}}
        )


def test_book_command_context_unifies_config_path_logging_and_output_dir(
    tmp_path: Path, monkeypatch
):
    config_path = tmp_path / "config.yaml"
    config_path.write_text("title: Context Book\n", encoding="utf-8")
    logged = []
    output_dir = tmp_path / "output" / "Context Book"

    monkeypatch.setattr(
        "pdf2epub.commands.runtime.configure_logging",
        lambda title, operation: logged.append((title, operation)),
    )
    monkeypatch.setattr(
        "pdf2epub.commands.runtime.book_output_dir",
        lambda title: output_dir,
    )

    context = load_book_context(
        SimpleNamespace(config=str(config_path)), "test-command"
    )

    assert context is not None
    assert context.config["title"] == "Context Book"
    assert context.config_path == config_path
    assert context.book_title == "Context Book"
    assert context.output_dir == output_dir
    assert logged == [("Context Book", "test-command")]


def test_html_commands_share_input_and_output_context(tmp_path: Path, monkeypatch):
    config_path = tmp_path / "config.yaml"
    config_path.write_text("title: HTML Book\n", encoding="utf-8")
    input_epub = tmp_path / "book.epub"
    input_epub.write_bytes(b"epub")
    output_dir = tmp_path / "output" / "HTML Book"
    logged = []

    monkeypatch.setattr(
        html_commands,
        "book_output_dir",
        lambda title: tmp_path / "output" / title,
    )
    monkeypatch.setattr(
        html_commands,
        "configure_logging",
        lambda title, operation: logged.append((title, operation)),
    )

    context = html_commands._load_html_book_context(
        SimpleNamespace(config=str(config_path), input=str(input_epub)),
        "html-validate",
    )

    assert context == (
        {"title": "HTML Book"},
        "HTML Book",
        output_dir,
        input_epub.resolve(),
    )
    assert logged == [("HTML Book", "html-validate")]


def test_prepare_pdf_markdown_task_rejects_dry_run_with_refresh_checkpoints():
    from types import SimpleNamespace

    from pdf2epub.commands.markdown import _prepare_pdf_markdown_task

    args = SimpleNamespace(
        dry_run=True,
        refresh_checkpoints=True,
        config="config.yaml",
    )
    assert _prepare_pdf_markdown_task(args, "polish") == 1
