import hashlib
import json
from pathlib import Path

import pymupdf
import pytest

from pdf2epub.markdown_handoff import prepare_markdown_subagent
from pdf2epub.markdown_handoff_context import MarkdownHandoffRequest
from pdf2epub.commands.markdown import _apply_local_toc_heading_binding, _persist_file_validation_checkpoint
from pdf2epub.commands.markdown_context import _load_pdf_continuation_toc_titles
from pdf2epub.commands.ocr import _load_current_probe
from pdf2epub.pipeline_policy import PipelinePolicy, SUPPORTED_PIPELINE_NAMES
from pdf2epub.pdf_text_probe import (
    PDF_TEXT_PROBE_SCHEMA_VERSION,
    probe_pdf_text_layer,
)
from pdf2epub.subagent_runtime import (
    MAX_BATCH_FILES,
    _batch_queue,
    _chapter_worker_groups,
    _recommended_batches,
    effective_max_concurrency,
    write_worker_handoffs,
)
from pdf2epub.subagent_runtime import _batching_config
from pdf2epub.toc_translation_workflow import (
    build_global_toc_outline,
    build_toc_heading_contexts,
    validate_toc_heading_bindings,
)
from pdf2epub.toc_model import TOC_HEADING_CONTEXT_PROJECTION_VERSION
from pdf2epub.utils.common import is_epub_conversion_pipeline
from pdf2epub.validation_receipts import validation_receipt_is_current
from pdf2epub.workflow_contracts import MARKDOWN_VALIDATION_SCHEMA_VERSION, markdown_validation_schema_version, sha256_file


def _make_native_pdf(path: Path, *, full_page_image: bool = False) -> None:
    document = pymupdf.open()
    for index in range(4):
        page = document.new_page()
        if full_page_image:
            pixmap = pymupdf.Pixmap(pymupdf.csRGB, (0, 0, 500, 700), False)
            pixmap.clear_with(240)
            page.insert_image(page.rect, pixmap=pixmap)
        for line_index in range(10):
            page.insert_text(
                (72, 72 + line_index * 35),
                f"Page {index + 1}, line {line_index}: Native vector text.",
            )
    document.save(path)
    document.close()


def _make_two_column_pdf(path: Path) -> None:
    document = pymupdf.open()
    page = document.new_page(width=612, height=792)
    for line_index in range(30):
        y = 72 + line_index * 20
        page.insert_text((72, y), f"Left column line {line_index}: vector text.")
        page.insert_text((324, y), f"Right column line {line_index}: vector text.")
    document.save(path)
    document.close()


def test_effective_concurrency_throttles_large_pending_units():
    small, reason = effective_max_concurrency(
        {"small.md": {"estimated_tokens": 100}}, 3
    )
    one_large, one_reason = effective_max_concurrency(
        {"large.md": {"estimated_tokens": 12_000}}, 3
    )
    multiple_large, multiple_reason = effective_max_concurrency(
        {
            "large1.md": {"estimated_tokens": 12_000},
            "large2.md": {"estimated_tokens": 12_000},
        },
        3,
    )

    assert (small, reason) == (3, "no_large_units")
    assert (one_large, one_reason) == (2, "large_unit_present")
    assert (multiple_large, multiple_reason) == (1, "extreme_or_multiple_large_units")


def test_effective_concurrency_honors_configured_ceiling_up_to_six():
    batching = _batching_config(
        {"subagent": {"batching": {"max_concurrency": 6}}}
    )

    assert batching["max_concurrency"] == 6
    assert effective_max_concurrency(
        {"small.md": {"estimated_tokens": 100}}, batching["max_concurrency"]
    ) == (6, "no_large_units")


def test_pdf_probe_only_accepts_clean_vector_text(tmp_path: Path):
    native = tmp_path / "native.pdf"
    searchable_ocr = tmp_path / "searchable-ocr.pdf"
    _make_native_pdf(native)
    _make_native_pdf(searchable_ocr, full_page_image=True)

    native_report = probe_pdf_text_layer(native)
    searchable_report = probe_pdf_text_layer(searchable_ocr)

    assert native_report["classification"] == "native_text"
    assert native_report["detected_recommendation"] == "use_text_layer"
    assert native_report["recommendation"] == "ocr_required"
    assert "selection" not in native_report
    assert "requested_text_mode" not in native_report
    assert "native_legacy" not in native_report
    assert searchable_report["classification"] == "searchable_ocr_or_mixed"
    assert searchable_report["recommendation"] == "ocr_required"
    assert native_report["multi_column_page_ratio"] == 0.0


def test_pdf_probe_reports_page_progress_without_changing_classification(tmp_path: Path):
    source = tmp_path / "native.pdf"
    _make_native_pdf(source)
    progress = []

    report = probe_pdf_text_layer(
        source,
        progress_callback=lambda current, total: progress.append((current, total)),
    )

    assert report["classification"] == "native_text"
    assert progress[0] == (0, 4)
    assert progress[-1] == (4, 4)


def test_pdf_probe_cache_rejects_legacy_schema_and_matching_source_hash(tmp_path: Path):
    source = tmp_path / "source.pdf"
    source.write_bytes(b"source")
    output_dir = tmp_path / "output"
    output_dir.mkdir()
    source_hash = hashlib.sha256(source.read_bytes()).hexdigest()
    (output_dir / "pdf_text_probe.json").write_text(
        json.dumps(
            {
                "schema_version": PDF_TEXT_PROBE_SCHEMA_VERSION - 1,
                "source_sha256": source_hash,
                "page_count": 1,
                "classification": "native_text",
                "recommendation": "use_text_layer",
            }
        ),
        encoding="utf-8",
    )

    assert _load_current_probe(output_dir, source) == {}
    (output_dir / "pdf_text_probe.json").write_text(
        json.dumps(
            {
                "schema_version": PDF_TEXT_PROBE_SCHEMA_VERSION,
                "source_sha256": source_hash,
                "page_count": 1,
                "classification": "native_text",
                "recommendation": "ocr_required",
            }
        ),
        encoding="utf-8",
    )
    assert _load_current_probe(output_dir, source)["recommendation"] == "ocr_required"
    source.write_bytes(b"changed")
    assert _load_current_probe(output_dir, source) == {}


def test_pdf_probe_reports_two_column_audit_metadata(tmp_path: Path):
    two_column = tmp_path / "two-column.pdf"
    _make_two_column_pdf(two_column)

    report = probe_pdf_text_layer(two_column)

    assert report["classification"] == "native_text"
    assert report["detected_recommendation"] == "use_text_layer"
    assert report["recommendation"] == "ocr_required"
    assert report["layout_mode"] == "multi_column"
    assert report["reading_order"] == "column_major"
    assert report["multi_column_pages"]
    assert report["multi_column_page_ratio"] == 1.0


def test_epub_conversion_pipeline_is_language_neutral():
    assert is_epub_conversion_pipeline({"pipeline": "epub_conversion"}) is True
    assert is_epub_conversion_pipeline({"mode": "ocr_to_epub"}) is True
    assert is_epub_conversion_pipeline({"pipeline": "translation"}) is False
    assert is_epub_conversion_pipeline({}) is False


def test_pipeline_policy_centralizes_conversion_and_translation_requirements():
    conversion = PipelinePolicy.from_config({"mode": "ocr_to_epub"})
    assert conversion.kind == "pdf_conversion"
    assert conversion.is_conversion is True
    assert conversion.requires_translation is False
    assert conversion.requires_entities is False
    assert conversion.requires_translated_toc is False
    assert conversion.requires_ocr_correction is False
    assert conversion.requires_polish is True
    assert conversion.requires_compressed_cache is False
    assert conversion.requires_compiled_pdf is False
    assert conversion.source_language is None
    assert conversion.target_language is None

    translation = PipelinePolicy.from_config(
        {
            "pipeline": "translation",
            "translation": {
                "source_language": "German",
                "target_language": "Chinese",
                "require_entities": False,
            },
        }
    )
    assert translation.kind == "pdf_translation"
    assert translation.requires_translation is True
    assert translation.requires_entities is False
    assert translation.requires_translated_toc is True
    assert translation.source_language == "German"
    assert translation.target_language == "Chinese"

    dynamic = PipelinePolicy.from_config({"translation": {"dynamic_terminology": {"enabled": True}}})
    assert dynamic.dynamic_terminology_enabled is True
    assert PipelinePolicy.from_config({"translation": {"dynamic_terminology": {}}}).dynamic_terminology_enabled is False
    import pytest
    with pytest.raises(ValueError, match="enabled must be a boolean"):
        PipelinePolicy.from_config({"translation": {"dynamic_terminology": {"enabled": "yes"}}})
    with pytest.raises(ValueError, match="only by translation pipelines"):
        PipelinePolicy.from_config({"pipeline": "epub_conversion", "translation": {"dynamic_terminology": {"enabled": True}}})

    consensus_translation = PipelinePolicy.from_config(
        {
            "translation": {"source_language": "German", "target_language": "Chinese"},
            "ocr": {"secondary": {"enabled": True, "backend": "vllm"}},
        }
    )
    assert consensus_translation.requires_ocr_correction is True


def test_pipeline_policy_exposes_one_supported_pipeline_registry():
    assert SUPPORTED_PIPELINE_NAMES == {
        "pdf_translation",
        "pdf_conversion",
        "html",
        "novel",
        "tex",
    }
    assert PipelinePolicy.from_config({"pipeline": "translation"}).kind == "pdf_translation"
    assert PipelinePolicy.from_config({"pipeline": "epub_conversion"}).kind == "pdf_conversion"
    assert PipelinePolicy.from_config({"pipeline": "ocr_to_epub"}).kind == "pdf_conversion"
    assert PipelinePolicy.from_config({"pipeline": "html"}).kind == "html"
    assert PipelinePolicy.from_config({"pipeline": "novel"}).kind == "novel"
    assert PipelinePolicy.from_config({"pipeline": "tex"}).kind == "tex"
    import pytest
    with pytest.raises(ValueError, match="unsupported pipeline"):
        PipelinePolicy.from_config({"pipeline": "mystery"})


def test_non_pdf_pipelines_declare_their_gate_flags():
    html = PipelinePolicy.from_config({"pipeline": "html"})
    assert html.requires_translation is True
    assert html.requires_entities is True
    assert html.requires_translated_toc is False
    assert html.requires_polish is False
    assert html.requires_compressed_cache is True
    assert html.requires_compiled_pdf is False
    assert html.requires_ocr_correction is False
    assert html.is_pdf is False

    novel = PipelinePolicy.from_config({"pipeline": "novel"})
    assert novel.requires_translation is True
    assert novel.requires_polish is False
    assert novel.requires_compressed_cache is False
    assert novel.requires_compiled_pdf is False

    tex = PipelinePolicy.from_config({"pipeline": "tex"})
    assert tex.requires_translation is True
    assert tex.requires_polish is False
    assert tex.requires_compiled_pdf is True
    assert tex.requires_compressed_cache is False


def test_pipeline_default_kind_lets_commands_select_their_workflow():
    config = {"title": "Book"}
    assert PipelinePolicy.from_config(config).kind == "pdf_translation"
    assert PipelinePolicy.from_config(config, default_kind="html").kind == "html"
    # An explicit config value always wins over the command default.
    explicit = {"pipeline": "pdf_translation"}
    assert PipelinePolicy.from_config(explicit, default_kind="html").kind == "pdf_translation"


def test_legacy_native_source_requires_consistent_page_progress(tmp_path: Path):
    from pdf2epub.ocr_source import is_legacy_native_source

    pages = tmp_path / "pages"
    pages.mkdir()
    progress = pages / "ocr_progress.json"
    probe = tmp_path / "pdf_text_probe.json"
    progress.write_text(json.dumps({"mode": "native_text"}), encoding="utf-8")
    assert is_legacy_native_source(tmp_path) is True
    progress.write_text(json.dumps({"mode": "visual_ocr"}), encoding="utf-8")
    probe.write_text(json.dumps({"classification": "native_text", "recommendation": "use_text_layer"}), encoding="utf-8")
    import pytest
    with pytest.raises(ValueError, match="conflicting PDF source metadata"):
        is_legacy_native_source(tmp_path)
    probe.write_text(json.dumps({"schema_version": 3, "classification": "native_text", "recommendation": "ocr_required"}), encoding="utf-8")
    progress.write_text(json.dumps({"mode": "native_text"}), encoding="utf-8")
    with pytest.raises(ValueError, match="requires visual OCR"):
        is_legacy_native_source(tmp_path)
    progress.unlink()
    assert is_legacy_native_source(tmp_path) is False


def test_legacy_native_source_rejects_corrupt_progress(tmp_path: Path):
    import pytest
    from pdf2epub.ocr_source import is_legacy_native_source

    (tmp_path / "pages").mkdir()
    progress = tmp_path / "pages" / "ocr_progress.json"
    (tmp_path / "pdf_text_probe.json").write_text(json.dumps({"schema_version": 3, "recommendation": "ocr_required"}), encoding="utf-8")
    # The page progress record is authoritative: an unreadable or non-object
    # record blocks instead of silently degrading to a missing record.
    progress.write_text("[]", encoding="utf-8")
    with pytest.raises(ValueError, match="could not read pages/ocr_progress.json"):
        is_legacy_native_source(tmp_path)
    progress.write_text("{broken", encoding="utf-8")
    with pytest.raises(ValueError, match="could not read pages/ocr_progress.json"):
        is_legacy_native_source(tmp_path)
    progress.unlink()
    assert is_legacy_native_source(tmp_path) is False


def test_legacy_native_source_rejects_non_string_progress_mode(tmp_path: Path):
    import pytest
    from pdf2epub.ocr_source import is_legacy_native_source

    pages = tmp_path / "pages"
    pages.mkdir()
    progress_path = pages / "ocr_progress.json"
    for invalid_mode in ([], {}):
        progress_path.write_text(json.dumps({"mode": invalid_mode}), encoding="utf-8")
        with pytest.raises(ValueError, match="mode must be a string"):
            is_legacy_native_source(tmp_path)


def test_native_polish_prompt_requires_paragraph_reconstruction(tmp_path: Path):
    source_dir = tmp_path / "ocr_markdown"
    target_dir = tmp_path / "polished_markdown"
    source_dir.mkdir()
    target_dir.mkdir()
    (source_dir / "chapter_1.md").write_text(
        "A visual line\ncontinued in the same paragraph\n\nNew paragraph\n",
        encoding="utf-8",
    )
    (tmp_path / "pdf_text_probe.json").write_text(
        json.dumps(
            {
                "classification": "native_text",
                "recommendation": "use_text_layer",
            }
        ),
        encoding="utf-8",
    )
    (tmp_path / "pages").mkdir()
    (tmp_path / "pages" / "ocr_progress.json").write_text(
        json.dumps({"mode": "native_text"}), encoding="utf-8"
    )

    paths = prepare_markdown_subagent(
        MarkdownHandoffRequest(
            output_dir=tmp_path,
            task="polish",
            source_dir=source_dir,
            target_dir=target_dir,
            source_language="English",
            target_language="Chinese",
        )
    )
    prompt = paths["prompt"].read_text(encoding="utf-8")
    assert "semantic paragraphs" in prompt
    assert "Never treat every extracted visual line" in prompt


def test_worker_handoffs_balance_pending_batches_and_keep_files_disjoint(tmp_path: Path):
    source_dir = tmp_path / "source"
    target_dir = tmp_path / "target"
    source_dir.mkdir()
    target_dir.mkdir()
    for index in range(9):
        (source_dir / f"unit_{index}.md").write_text("text " * (index + 1), encoding="utf-8")
    paths = prepare_markdown_subagent(
        MarkdownHandoffRequest(
            output_dir=tmp_path,
            task="translate",
            source_dir=source_dir,
            target_dir=target_dir,
            source_language="English",
            target_language="Chinese",
            config={
                "subagent": {
                    "batching": {
                        "max_files": 2,
                        "max_source_tokens": 20,
                        "max_concurrency": 3,
                    }
                }
            },
        )
    )
    handoffs = write_worker_handoffs(tmp_path, paths["manifest"], paths["prompt"])

    assert len(handoffs) == 3
    assigned = [name for item in handoffs for name in item["files"]]
    assert len(assigned) == len(set(assigned)) == 9
    assert all(item["manifest"].startswith("worker_handoffs/") for item in handoffs)
    manifest = json.loads(paths["manifest"].read_text(encoding="utf-8"))
    assert len(manifest["worker_queue"]) == 3
    assert manifest["dispatch_lease_file"] == "translate_dispatch_leases.json"
    scoped = json.loads((tmp_path / handoffs[0]["manifest"]).read_text(encoding="utf-8"))
    assert scoped["assignment_sha256"] == handoffs[0]["assignment_sha256"]
    assert scoped["dispatch_lease_file"] == "translate_dispatch_leases.json"
    scoped_prompt = (tmp_path / handoffs[0]["prompt"]).read_text(encoding="utf-8")
    assert "--check-only" not in scoped_prompt
    contract = manifest["dispatch_contract"]
    for required in (
        "fresh Subagent conversation",
        "repair retry for the same assignment",
        "Dispatch distinct workers in the same wave concurrently",
        "do not serialize them through an old conversation while IDE slots are available",
        "A provider 429 record may impose a temporary smaller cap for subsequent",
        "report the actual peak concurrency",
        "confirm the conversation has ended",
        "do not release a lease for a live worker",
        "not worker authority to schedule other workers",
    ):
        assert required.casefold() in contract.casefold()
    for item in handoffs:
        worker_prompt = (tmp_path / item["prompt"]).read_text(encoding="utf-8")
        assert "fresh Subagent conversation" in worker_prompt
        assert "report the actual peak concurrency" in worker_prompt.casefold()
        assert "repair retry for the same assignment" in worker_prompt

    # Exercise an ordinary multi-worker wave followed by an isolated extreme
    # unit wave, and verify that scoped workers receive the operator contract
    # without inheriting the parent's full dispatch plan.
    assert len(handoffs) == 3
    first_wave_files = set(handoffs[0]["files"] + handoffs[1]["files"])
    extreme_files = set(handoffs[2]["files"])
    manifest["file_stats"] = {
        name: {
            **(manifest.get("file_stats", {}).get(name, {}) or {}),
            "estimated_tokens": 100 if name in first_wave_files else 25_000,
        }
        for item in handoffs
        for name in item["files"]
    }
    paths["manifest"].write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    rescheduled = write_worker_handoffs(tmp_path, paths["manifest"], paths["prompt"])
    rescheduled_manifest = json.loads(paths["manifest"].read_text(encoding="utf-8"))
    assert [wave["reason"] for wave in rescheduled_manifest["dispatch_plan"]] == [
        "ordinary",
        "extreme_unit",
    ]
    assert len(rescheduled_manifest["dispatch_plan"][0]["worker_ids"]) == 2
    assert set(rescheduled[2]["files"]) == extreme_files
    for item in rescheduled:
        scoped_manifest = json.loads((tmp_path / item["manifest"]).read_text(encoding="utf-8"))
        assert "dispatch_plan" not in scoped_manifest
        assert scoped_manifest["dispatch_wave"] == item["dispatch_wave"]
        assert scoped_manifest["dispatch_wave_max_concurrency"] == item[
            "dispatch_wave_max_concurrency"
        ]
        assert scoped_manifest["dispatch_wave_reason"] == item["dispatch_wave_reason"]
        worker_prompt = (tmp_path / item["prompt"]).read_text(encoding="utf-8")
        assert "not worker authority to schedule other workers" in worker_prompt


def test_worker_handoff_regeneration_preserves_exact_active_assignment(tmp_path: Path):
    source_dir = tmp_path / "source"
    target_dir = tmp_path / "target"
    source_dir.mkdir()
    target_dir.mkdir()
    for index in range(2):
        (source_dir / f"unit_{index}.md").write_text(
            "text " * (index + 1), encoding="utf-8"
        )
    paths = prepare_markdown_subagent(
        MarkdownHandoffRequest(
            output_dir=tmp_path,
            task="translate",
            source_dir=source_dir,
            target_dir=target_dir,
            source_language="English",
            target_language="Chinese",
            config={"subagent": {"batching": {"max_concurrency": 1}}},
        )
    )
    first = write_worker_handoffs(tmp_path, paths["manifest"], paths["prompt"])
    manifest = json.loads(paths["manifest"].read_text(encoding="utf-8"))
    manifest["worker_handoffs"][0].update(
        {
            "status": "running",
            "conversation_id": "conversation-1",
            "lease_timestamp": "2026-10-07T01:02:03Z",
        }
    )
    paths["manifest"].write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8"
    )

    second = write_worker_handoffs(tmp_path, paths["manifest"], paths["prompt"])

    assert second[0]["assignment_sha256"] == first[0]["assignment_sha256"]
    assert second[0]["assigned_files"] == second[0]["files"]
    assert second[0]["status"] == "running"
    assert second[0]["conversation_id"] == "conversation-1"
    assert second[0]["lease_timestamp"] == "2026-10-07T01:02:03Z"


def test_continuation_toc_exemption_is_limited_to_nested_part_ancestor(
    tmp_path: Path,
):
    output_dir = tmp_path / "output"
    progress_dir = output_dir / "ocr_markdown"
    progress_dir.mkdir(parents=True)
    (output_dir / "toc_tree.json").write_text(
        json.dumps(
                {
                    "schema_version": 2,
                "chapters": [
                    {
                        "title": "IV Hegel in the philosophy history",
                        "children": [{"title": "Current section"}],
                    },
                    {"title": "V Another part"},
                ]
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    (progress_dir / "tree_progress.json").write_text(
        json.dumps(
            {
                "units": [
                    {
                        "unit_id": "chapter_1.1",
                        "index_path": [1, 1],
                        "title": "Current section",
                        "part_files": [
                            "chapter_1.1.part1.md",
                            "chapter_1.1.part2.md",
                        ],
                    },
                    {
                        "unit_id": "chapter_2",
                        "index_path": [2],
                        "title": "V Another part",
                        "part_files": [
                            "chapter_2.part1.md",
                            "chapter_2.part2.md",
                        ],
                    },
                ]
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    result = _load_pdf_continuation_toc_titles(output_dir)

    assert result == {
        "chapter_1.1.part2.md": ["IV Hegel in the philosophy history"]
    }


def test_resume_prepare_carries_active_handoff_to_new_manifest(tmp_path: Path):
    source_dir = tmp_path / "source"
    target_dir = tmp_path / "target"
    source_dir.mkdir()
    target_dir.mkdir()
    (source_dir / "unit.md").write_text("text", encoding="utf-8")
    first_paths = prepare_markdown_subagent(
        MarkdownHandoffRequest(
            output_dir=tmp_path,
            task="translate",
            source_dir=source_dir,
            target_dir=target_dir,
            source_language="English",
            target_language="Chinese",
        )
    )
    write_worker_handoffs(tmp_path, first_paths["manifest"], first_paths["prompt"])
    manifest = json.loads(first_paths["manifest"].read_text(encoding="utf-8"))
    manifest["worker_handoffs"][0].update(
        {
            "status": "assigned",
            "conversation_id": "conversation-resume",
        }
    )
    first_paths["manifest"].write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8"
    )

    resumed_paths = prepare_markdown_subagent(
        MarkdownHandoffRequest(
            output_dir=tmp_path,
            task="translate",
            source_dir=source_dir,
            target_dir=target_dir,
            source_language="English",
            target_language="Chinese",
            resume=True,
        )
    )
    handoffs = write_worker_handoffs(
        tmp_path, resumed_paths["manifest"], resumed_paths["prompt"]
    )

    assert handoffs[0]["status"] == "assigned"
    assert handoffs[0]["conversation_id"] == "conversation-resume"


def test_resume_marks_completed_worker_handoffs_and_dispatches_nothing(
    tmp_path: Path,
):
    source_dir = tmp_path / "source"
    target_dir = tmp_path / "target"
    source_dir.mkdir()
    target_dir.mkdir()
    for index in range(2):
        (source_dir / f"unit_{index}.md").write_text(
            f"source {index}", encoding="utf-8"
        )
        (target_dir / f"unit_{index}.md").write_text(
            f"译文 {index}", encoding="utf-8"
        )
    first_paths = prepare_markdown_subagent(
        MarkdownHandoffRequest(
            output_dir=tmp_path,
            task="translate",
            source_dir=source_dir,
            target_dir=target_dir,
            source_language="English",
            target_language="Chinese",
        )
    )
    first_handoffs = write_worker_handoffs(
        tmp_path, first_paths["manifest"], first_paths["prompt"]
    )
    source_hashes = {
        name: hashlib.sha256((source_dir / name).read_bytes()).hexdigest()
        for name in ("unit_0.md", "unit_1.md")
    }
    target_hashes = {
        name: hashlib.sha256((target_dir / name).read_bytes()).hexdigest()
        for name in ("unit_0.md", "unit_1.md")
    }
    (tmp_path / "translate_validation.json").write_text(
        json.dumps(
            {
                "schema_version": MARKDOWN_VALIDATION_SCHEMA_VERSION,
                "valid_files": ["unit_0.md", "unit_1.md"],
                "source_sha256": source_hashes,
                "target_sha256": target_hashes,
            }
        ),
        encoding="utf-8",
    )

    resumed = prepare_markdown_subagent(
        MarkdownHandoffRequest(
            output_dir=tmp_path,
            task="translate",
            source_dir=source_dir,
            target_dir=target_dir,
            source_language="English",
            target_language="Chinese",
            resume=True,
        )
    )
    second_handoffs = write_worker_handoffs(
        tmp_path, resumed["manifest"], resumed["prompt"]
    )
    manifest = json.loads(resumed["manifest"].read_text(encoding="utf-8"))

    assert first_handoffs
    assert second_handoffs == []
    assert manifest["worker_handoffs"] == []
    assert {
        item["status"] for item in manifest["retired_worker_handoffs"]
    } == {"completed"}
    old_scoped = tmp_path / first_handoffs[0]["manifest"]
    old_manifest = json.loads(old_scoped.read_text(encoding="utf-8"))
    assert old_manifest["handoff_status"] == "completed"
    assert old_manifest["pending_files"] == []


def test_validation_receipt_rejects_changed_staged_target(tmp_path: Path) -> None:
    source_dir = tmp_path / "source"
    target_dir = tmp_path / "target"
    source_dir.mkdir()
    target_dir.mkdir()
    source = source_dir / "unit.md"
    target = target_dir / "unit.md"
    source.write_text("source", encoding="utf-8")
    target.write_text("translated", encoding="utf-8")
    report = tmp_path / "translate_validation.json"
    report.write_text(
        json.dumps(
            {
                "schema_version": MARKDOWN_VALIDATION_SCHEMA_VERSION,
                "task": "translate",
                "scope": "full",
                "all_passed": True,
                "source_sha256": {
                    source.name: hashlib.sha256(source.read_bytes()).hexdigest()
                },
                "target_sha256": {
                    target.name: hashlib.sha256(target.read_bytes()).hexdigest()
                },
            }
        ),
        encoding="utf-8",
    )

    assert validation_receipt_is_current(
        report, source_dir, target_dir, task="translate"
    )
    target.write_text("changed after validation", encoding="utf-8")
    assert not validation_receipt_is_current(
        report, source_dir, target_dir, task="translate"
    )


def test_validation_receipt_rejects_legacy_schema_two_checkpoint(tmp_path: Path) -> None:
    source_dir = tmp_path / "source"
    target_dir = tmp_path / "target"
    source_dir.mkdir()
    target_dir.mkdir()
    source = source_dir / "unit.md"
    target = target_dir / "unit.md"
    source.write_text("source", encoding="utf-8")
    target.write_text("translated", encoding="utf-8")
    report = tmp_path / "translate_validation.json"
    report.write_text(
        json.dumps({
            "schema_version": 2,
            "task": "translate",
            "scope": "full",
            "all_passed": True,
            "source_sha256": {source.name: hashlib.sha256(source.read_bytes()).hexdigest()},
            "target_sha256": {target.name: hashlib.sha256(target.read_bytes()).hexdigest()},
        }),
        encoding="utf-8",
    )

    assert not validation_receipt_is_current(report, source_dir, target_dir, task="translate")


def test_continuation_worker_manifest_forbids_synthetic_opening_heading(
    tmp_path: Path,
) -> None:
    source_dir = tmp_path / "source"
    source_dir.mkdir()
    (source_dir / "chapter_3.part1.md").write_text(
        "# References\n\nPart one", encoding="utf-8"
    )
    (source_dir / "chapter_3.part2.md").write_text(
        "Entry continued", encoding="utf-8"
    )
    paths = prepare_markdown_subagent(
        MarkdownHandoffRequest(
            output_dir=tmp_path,
            task="translate",
            source_dir=source_dir,
            target_dir=tmp_path / "target",
            source_language="German",
            target_language="Chinese",
            config={"subagent": {"batching": {"max_files": 1}}},
            chapter_groups={
                "chapter_3": ["chapter_3.part1.md", "chapter_3.part2.md"]
            },
        )
    )
    handoffs = write_worker_handoffs(tmp_path, paths["manifest"], paths["prompt"])
    continuation = next(
        item for item in handoffs if item["files"] == ["chapter_3.part2.md"]
    )
    scoped = json.loads((tmp_path / continuation["manifest"]).read_text(encoding="utf-8"))
    prompt = (tmp_path / continuation["prompt"]).read_text(encoding="utf-8")

    assert scoped["is_continuation"] is True
    assert scoped["continuation_files"] == {
        "chapter_3.part2.md": {
            "is_continuation": True,
            "part_number": 2,
            "previous_file": "chapter_3.part1.md",
        }
    }
    assert "do not add any Markdown heading at the file start" in prompt
    assert "'(continued)'" in prompt


def test_chapter_handoffs_keep_chapters_separate_and_aggregate_context_once(
    tmp_path: Path,
):
    source_dir = tmp_path / "source"
    source_dir.mkdir()
    for name in ("chapter_1.md", "chapter_1.1.md", "chapter_2.md"):
        (source_dir / name).write_text("source", encoding="utf-8")
    context_dir = tmp_path / "translation_glossaries" / "unit_contexts"
    context_dir.mkdir(parents=True)
    contexts = {
        "chapter_1.md": [{"kind": "book_entity", "original": "Hegel", "target": "黑格尔"}],
        "chapter_1.1.md": [{"kind": "book_entity", "original": "Marx", "target": "马克思"}],
        "chapter_2.md": [{"kind": "book_entity", "original": "Kant", "target": "康德"}],
    }
    context_files = {}
    for name, entries in contexts.items():
        path = context_dir / f"{Path(name).stem}.json"
        path.write_text(json.dumps({"entries": entries}, ensure_ascii=False), encoding="utf-8")
        context_files[name] = path

    paths = prepare_markdown_subagent(
        MarkdownHandoffRequest(
            output_dir=tmp_path,
            task="translate",
            source_dir=source_dir,
            target_dir=tmp_path / "target",
            source_language="English",
            target_language="Chinese",
            config={
                "subagent": {
                    "batching": {
                        "max_concurrency": 3,
                        "pack_adjacent_chapters": False,
                    }
                }
            },
            unit_context_files=context_files,
            heading_contexts={
                "chapter_1.md": {"toc_title": "Chapter One", "children": []},
                "chapter_2.md": {"toc_title": "Chapter Two", "children": []},
            },
            chapter_groups={
                "chapter_1": ["chapter_1.md", "chapter_1.1.md"],
                "chapter_2": ["chapter_2.md"],
            },
        )
    )

    handoffs = write_worker_handoffs(tmp_path, paths["manifest"], paths["prompt"])

    assert len(handoffs) == 2
    assert {item["chapter_id"] for item in handoffs} == {"chapter_1", "chapter_2"}
    assert {tuple(item["files"]) for item in handoffs} == {
        ("chapter_1.md", "chapter_1.1.md"),
        ("chapter_2.md",),
    }
    first = next(item for item in handoffs if item["chapter_id"] == "chapter_1")
    first_manifest = json.loads((tmp_path / first["manifest"]).read_text(encoding="utf-8"))
    context_path = tmp_path / next(iter(first_manifest["worker_context_files"].values()))
    chapter_context = json.loads(context_path.read_text(encoding="utf-8"))
    assert chapter_context["selection"] == "chapter_sparse_direct_context"
    assert chapter_context["assigned_files"] == ["chapter_1.md", "chapter_1.1.md"]
    assert chapter_context["chapter_file_count"] == 2
    assert "chapter_files" not in chapter_context
    assert {entry["original"] for entry in chapter_context["entries"]} == {"Hegel", "Marx"}
    assert "Apply every entry in its `entries` list" in (
        tmp_path / first["prompt"]
    ).read_text(encoding="utf-8")
    first_prompt = (tmp_path / first["prompt"]).read_text(encoding="utf-8")
    assert "Heading binding checklist" in first_prompt
    assert '"toc_title": "Chapter One"' in first_prompt
    assert '"toc_title": "Chapter Two"' not in first_prompt
    assert "Unit-specific terminology contexts (read-only; use these for the matching file):\n- none" in first_prompt


def test_adjacent_short_chapters_pack_with_file_scoped_contexts(tmp_path: Path):
    source_dir = tmp_path / "source"
    source_dir.mkdir()
    chapter_names = ["chapter_1.md", "chapter_2.md", "chapter_3.md"]
    for name in chapter_names:
        (source_dir / name).write_text("source", encoding="utf-8")

    context_dir = tmp_path / "translation_glossaries" / "unit_contexts"
    context_dir.mkdir(parents=True)
    context_files = {}
    for name, term in zip(chapter_names, ("Hegel", "Marx", "Kant")):
        path = context_dir / f"{Path(name).stem}.json"
        path.write_text(
            json.dumps(
                {"entries": [{"original": term, "target": term}]},
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        context_files[name] = path

    paths = prepare_markdown_subagent(
        MarkdownHandoffRequest(
            output_dir=tmp_path,
            task="translate",
            source_dir=source_dir,
            target_dir=tmp_path / "target",
            source_language="English",
            target_language="Chinese",
            config={
                "subagent": {
                    "batching": {
                        "max_files": 3,
                        "max_source_tokens": 100,
                        "max_chapters_per_worker": 2,
                        "max_concurrency": 3,
                    }
                }
            },
            unit_context_files=context_files,
            chapter_groups={
                "chapter_1": ["chapter_1.md"],
                "chapter_2": ["chapter_2.md"],
                "chapter_3": ["chapter_3.md"],
            },
        )
    )

    handoffs = write_worker_handoffs(tmp_path, paths["manifest"], paths["prompt"])

    assert [item["files"] for item in handoffs] == [
        ["chapter_1.md", "chapter_2.md"],
        ["chapter_3.md"],
    ]
    assert handoffs[0]["chapter_ids"] == ["chapter_1", "chapter_2"]
    assert handoffs[0]["chapter_count"] == 2
    scoped = json.loads((tmp_path / handoffs[0]["manifest"]).read_text(encoding="utf-8"))
    assert scoped["chapter_ids"] == ["chapter_1", "chapter_2"]
    assert scoped["chapter_file_counts"] == {"chapter_1": 1, "chapter_2": 1}
    context_path = tmp_path / next(iter(scoped["worker_context_files"].values()))
    context = json.loads(context_path.read_text(encoding="utf-8"))
    assert context["selection"] == "adjacent_chapter_direct_file_contexts"
    assert {entry["original"] for entry in context["files"]["chapter_1.md"]} == {"Hegel"}
    assert {entry["original"] for entry in context["files"]["chapter_2.md"]} == {"Marx"}
    prompt = (tmp_path / handoffs[0]["prompt"]).read_text(encoding="utf-8")
    assert "do not let terms leak across files" in prompt


def test_adjacent_regular_chapters_use_packed_token_budget():
    manifest = {
        "chapter_groups": {
            "chapter_1": ["chapter_1.md"],
            "chapter_2": ["chapter_2.md"],
        },
        "pending_files": ["chapter_1.md", "chapter_2.md"],
        "file_stats": {
            "chapter_1.md": {"estimated_tokens": 12_000, "size_bytes": 20_000},
            "chapter_2.md": {"estimated_tokens": 12_000, "size_bytes": 20_000},
        },
        "batching": {
            "max_files": 8,
            "max_source_tokens": 15_000,
            "max_packed_source_tokens": 24_000,
            "single_file_max_bytes": 30_000,
            "max_chapters_per_worker": 3,
        },
    }

    groups = _chapter_worker_groups(manifest)

    assert len(groups) == 1
    assert groups[0]["chapter_ids"] == ["chapter_1", "chapter_2"]
    assert groups[0]["estimated_tokens"] == 24_000


def test_packed_token_budget_does_not_override_ordinary_or_byte_limits():
    token_overflow = {
        "chapter_groups": {"one": ["one.md"], "two": ["two.md"]},
        "pending_files": ["one.md", "two.md"],
        "file_stats": {
            "one.md": {"estimated_tokens": 13_000, "size_bytes": 10_000},
            "two.md": {"estimated_tokens": 12_000, "size_bytes": 10_000},
        },
        "batching": {
            "max_files": 8,
            "max_source_tokens": 15_000,
            "max_packed_source_tokens": 24_000,
            "single_file_max_bytes": 30_000,
            "max_chapters_per_worker": 3,
        },
    }
    byte_overflow = {
        **token_overflow,
        "file_stats": {
            "one.md": {"estimated_tokens": 1_000, "size_bytes": 30_001},
            "two.md": {"estimated_tokens": 1_000, "size_bytes": 10_000},
        },
    }

    assert [group["chapter_ids"] for group in _chapter_worker_groups(token_overflow)] == [
        ["one"],
        ["two"],
    ]
    assert [group["chapter_ids"] for group in _chapter_worker_groups(byte_overflow)] == [
        ["one"],
        ["two"],
    ]


def test_dense_index_parts_are_line_bounded_and_isolated_from_bibliography():
    manifest = {
        "chapter_groups": {
            "index": ["Index.part1.md", "Index.part2.md"],
            "bibliography": ["Bibliography.md"],
        },
        "file_roles": {
            "Index.part1.md": "index",
            "Index.part2.md": "index",
            "Bibliography.md": "bibliography",
        },
        "pending_files": [
            "Index.part1.md",
            "Index.part2.md",
            "Bibliography.md",
        ],
        "file_stats": {
            "Index.part1.md": {
                "estimated_tokens": 900,
                "size_bytes": 10_000,
                "nonempty_line_count": 350,
            },
            "Index.part2.md": {
                "estimated_tokens": 900,
                "size_bytes": 10_000,
                "nonempty_line_count": 350,
            },
            "Bibliography.md": {
                "estimated_tokens": 500,
                "size_bytes": 20_000,
                "nonempty_line_count": 239,
            },
        },
        "batching": {
            "max_files": 8,
            "max_source_tokens": 15_000,
            "max_packed_source_tokens": 24_000,
            "single_file_max_bytes": 30_000,
            "max_nonempty_lines": 350,
            "max_chapters_per_worker": 3,
        },
    }

    groups = _chapter_worker_groups(manifest)

    assert [group["files"] for group in groups] == [
        ["Index.part1.md"],
        ["Index.part2.md"],
        ["Bibliography.md"],
    ]


def test_explicit_max_chapters_remains_strict_without_tiny_override(tmp_path: Path):
    source_dir = tmp_path / "source"
    source_dir.mkdir()
    chapter_names = [f"chapter_{index}.md" for index in range(1, 4)]
    for name in chapter_names:
        (source_dir / name).write_text("short", encoding="utf-8")

    paths = prepare_markdown_subagent(
        MarkdownHandoffRequest(
            output_dir=tmp_path,
            task="translate",
            source_dir=source_dir,
            target_dir=tmp_path / "target",
            source_language="English",
            target_language="Chinese",
            config={
                "subagent": {
                    "batching": {
                        "max_files": 8,
                        "max_source_tokens": 100,
                        "max_chapters_per_worker": 2,
                    }
                }
            },
            chapter_groups={Path(name).stem: [name] for name in chapter_names},
        )
    )

    handoffs = write_worker_handoffs(tmp_path, paths["manifest"], paths["prompt"])

    assert [item["files"] for item in handoffs] == [
        ["chapter_1.md", "chapter_2.md"],
        ["chapter_3.md"],
    ]


def test_tiny_chapters_can_use_expanded_adjacent_pack_limit(tmp_path: Path):
    source_dir = tmp_path / "source"
    source_dir.mkdir()
    chapter_names = [f"chapter_{index}.md" for index in range(1, 7)]
    for name in chapter_names:
        (source_dir / name).write_text("tiny", encoding="utf-8")

    paths = prepare_markdown_subagent(
        MarkdownHandoffRequest(
            output_dir=tmp_path,
            task="translate",
            source_dir=source_dir,
            target_dir=tmp_path / "target",
            source_language="English",
            target_language="Chinese",
            config={
                "subagent": {
                    "batching": {
                        "max_files": 8,
                        "max_source_tokens": 100,
                        "max_chapters_per_worker": 3,
                        "max_tiny_chapters_per_worker": 6,
                        "tiny_chapter_max_tokens": 10,
                    }
                }
            },
            chapter_groups={Path(name).stem: [name] for name in chapter_names},
        )
    )

    handoffs = write_worker_handoffs(tmp_path, paths["manifest"], paths["prompt"])

    assert len(handoffs) == 1
    assert handoffs[0]["files"] == chapter_names
    prompt = (tmp_path / handoffs[0]["prompt"]).read_text(encoding="utf-8")
    assert "up to 6 chapters" in prompt


def test_large_chapter_splits_without_mixing_chapter_contexts(tmp_path: Path):
    source_dir = tmp_path / "source"
    source_dir.mkdir()
    for name in ("chapter_1.1.md", "chapter_1.2.md", "chapter_2.md"):
        (source_dir / name).write_text("source", encoding="utf-8")
    context_dir = tmp_path / "translation_glossaries" / "unit_contexts"
    context_dir.mkdir(parents=True)
    context_files = {}
    for name, term in (
        ("chapter_1.1.md", "Hegel"),
        ("chapter_1.2.md", "Marx"),
        ("chapter_2.md", "Kant"),
    ):
        path = context_dir / f"{Path(name).stem}.json"
        path.write_text(
            json.dumps({"entries": [{"original": term, "target": term}]}, ensure_ascii=False),
            encoding="utf-8",
        )
        context_files[name] = path

    paths = prepare_markdown_subagent(
        MarkdownHandoffRequest(
            output_dir=tmp_path,
            task="translate",
            source_dir=source_dir,
            target_dir=tmp_path / "target",
            source_language="English",
            target_language="Chinese",
            config={"subagent": {"batching": {"max_files": 1}}},
            unit_context_files=context_files,
            chapter_groups={
                "chapter_1": ["chapter_1.1.md", "chapter_1.2.md"],
                "chapter_2": ["chapter_2.md"],
            },
        )
    )

    handoffs = write_worker_handoffs(tmp_path, paths["manifest"], paths["prompt"])

    chapter_one = [item for item in handoffs if item["chapter_id"] == "chapter_1"]
    assert len(chapter_one) == 2
    assert all(
        item["chapter_file_count"] == 2
        for item in chapter_one
    )
    for item in chapter_one:
        scoped = json.loads(
            (tmp_path / item["manifest"]).read_text(encoding="utf-8")
        )
        context = json.loads(
            (
                tmp_path
                / next(iter(scoped["worker_context_files"].values()))
            ).read_text(encoding="utf-8")
        )
        assert context["chapter_file_count"] == 2
        assert "chapter_files" not in context
        assert context["selection"] == "chapter_shared_local_direct_context"
        assert context["shared_entries"] == []
        assigned_term = "Hegel" if item["files"] == ["chapter_1.1.md"] else "Marx"
        assert [entry["original"] for entry in context["local_entries"]] == [assigned_term]


def test_worker_manifest_is_a_minimal_assignment_projection(tmp_path: Path):
    source_dir = tmp_path / "source"
    source_dir.mkdir()
    for name in ("a.md", "b.md", "c.md"):
        (source_dir / name).write_text("source", encoding="utf-8")

    paths = prepare_markdown_subagent(
        MarkdownHandoffRequest(
            output_dir=tmp_path,
            task="translate",
            source_dir=source_dir,
            target_dir=tmp_path / "target",
            source_language="English",
            target_language="Chinese",
            file_contexts={
                "a.md": "Chapter A",
                "b.md": "Chapter B",
                "c.md": "Chapter C",
            },
            chapter_groups={"chapter": ["a.md", "b.md", "c.md"]},
        )
    )
    handoffs = write_worker_handoffs(tmp_path, paths["manifest"], paths["prompt"])

    assert len(handoffs) == 1
    scoped = json.loads((tmp_path / handoffs[0]["manifest"]).read_text(encoding="utf-8"))
    assert scoped["files"] == ["a.md", "b.md", "c.md"]
    assert set(scoped["file_stats"]) == set(scoped["assigned_files"])
    assert set(scoped["file_contexts"]) == set(scoped["assigned_files"])
    assert "chapter_groups" not in scoped
    assert "recommended_batches" not in scoped
    assert "worker_handoffs" not in scoped


def test_worker_context_keeps_matching_fields_but_drops_audit_metadata(tmp_path: Path):
    source_dir = tmp_path / "source"
    source_dir.mkdir()
    (source_dir / "unit.md").write_text("Baldur's Gate", encoding="utf-8")
    context_dir = tmp_path / "translation_glossaries" / "unit_contexts"
    context_dir.mkdir(parents=True)
    context = {
        "entries": [
            {
                "kind": "domain",
                "source": "Baldur's Gate",
                "target": "《博德之门》",
                "entry_type": "work",
                "usage": "fixed_name",
                "variants": ["Baldur's Gate series"],
                "aliases": ["BG"],
                "id": "crpg.baldurs-gate",
                "category": "game",
                "scope": "series",
                "note": "x" * 1000,
            }
        ]
    }
    context_path = context_dir / "unit.json"
    context_path.write_text(json.dumps(context, ensure_ascii=False), encoding="utf-8")

    paths = prepare_markdown_subagent(
        MarkdownHandoffRequest(
            output_dir=tmp_path,
            task="translate",
            source_dir=source_dir,
            target_dir=tmp_path / "target",
            source_language="English",
            target_language="Chinese",
            unit_context_files={"unit.md": context_path},
        )
    )
    handoffs = write_worker_handoffs(tmp_path, paths["manifest"], paths["prompt"])
    scoped = json.loads((tmp_path / handoffs[0]["manifest"]).read_text(encoding="utf-8"))
    worker_context = json.loads(
        (tmp_path / next(iter(scoped["worker_context_files"].values()))).read_text(
            encoding="utf-8"
        )
    )
    entry = worker_context["files"]["unit.md"][0]
    assert entry == {
        "source": "Baldur's Gate",
        "target": "《博德之门》",
        "kind": "domain",
        "entry_type": "work",
        "usage": "fixed_name",
        "variants": ["Baldur's Gate series"],
        "aliases": ["BG"],
    }


def test_resume_only_invalidates_units_with_changed_context(tmp_path: Path):
    source_dir = tmp_path / "source"
    target_dir = tmp_path / "target"
    context_dir = tmp_path / "translation_glossaries" / "unit_contexts"
    source_dir.mkdir()
    target_dir.mkdir()
    context_dir.mkdir(parents=True)
    for name in ("a.md", "b.md"):
        (source_dir / name).write_text(f"source {name}", encoding="utf-8")

    context_files = {}
    for name, term in (("a.md", "Alpha"), ("b.md", "Beta")):
        path = context_dir / f"{Path(name).stem}.json"
        path.write_text(json.dumps({"entries": [{"source": term, "target": term}]}), encoding="utf-8")
        context_files[name] = path

    prepare_markdown_subagent(
        MarkdownHandoffRequest(
            output_dir=tmp_path,
            task="translate",
            source_dir=source_dir,
            target_dir=target_dir,
            source_language="English",
            target_language="Chinese",
            unit_context_files=context_files,
        )
    )
    for name in ("a.md", "b.md"):
        target = target_dir / name
        target.write_text(f"translated {name}", encoding="utf-8")
    from pdf2epub.markdown_subagent_validation import validate_markdown_subagent
    report = validate_markdown_subagent(tmp_path, "translate", source_dir, target_dir)
    assert report["all_passed"], report["invalid"]

    # Change only the projected context for a.md.  The external/full context
    # snapshot is intentionally not part of this test: resume is unit-scoped.
    context_files["a.md"].write_text(
        json.dumps({"entries": [{"source": "Alpha", "target": "阿尔法"}]}),
        encoding="utf-8",
    )
    resumed = prepare_markdown_subagent(
        MarkdownHandoffRequest(
            output_dir=tmp_path,
            task="translate",
            source_dir=source_dir,
            target_dir=target_dir,
            source_language="English",
            target_language="Chinese",
            resume=True,
            unit_context_files=context_files,
        )
    )
    manifest = json.loads(resumed["manifest"].read_text(encoding="utf-8"))
    assert manifest["pending_files"] == ["a.md"]
    assert manifest["completed_files"] == ["b.md"]


def test_polish_halo_uses_only_explicit_parts_and_projects_both_directions(tmp_path: Path):
    source_dir = tmp_path / "source"
    source_dir.mkdir()
    (source_dir / "part-a.md").write_text(
        "First paragraph.\n\n[^1]: private note text", encoding="utf-8"
    )
    (source_dir / "part-b.md").write_text("Middle paragraph.", encoding="utf-8")
    (source_dir / "part-c.md").write_text("Final paragraph.", encoding="utf-8")
    (source_dir / "unrelated.md").write_text("Unrelated chapter.", encoding="utf-8")
    part_links = {
        "part-b.md": {"is_continuation": True, "part_number": 2, "previous_file": "part-a.md"},
        "part-c.md": {"is_continuation": True, "part_number": 3, "previous_file": "part-b.md"},
    }

    paths = prepare_markdown_subagent(
        MarkdownHandoffRequest(
            output_dir=tmp_path,
            task="polish",
            source_dir=source_dir,
            target_dir=tmp_path / "target",
            source_language="English",
            target_language="Chinese",
            continuation_files=part_links,
            chapter_groups={"a-top-level-group": ["part-a.md", "part-b.md", "part-c.md", "unrelated.md"]},
        )
    )
    manifest = json.loads(paths["manifest"].read_text(encoding="utf-8"))

    assert manifest["preceding_context"]["part-b.md"]["source_file"] == "part-a.md"
    assert manifest["succeeding_context"]["part-b.md"]["source_file"] == "part-c.md"
    assert "First paragraph." in manifest["preceding_context"]["part-b.md"]["text"]
    assert "private note text" not in manifest["preceding_context"]["part-b.md"]["text"]
    assert "unrelated.md" not in manifest["succeeding_context"]
    assert "unrelated.md" not in manifest["preceding_context"]
    assert manifest["boundary_context_sha256"]["part-b.md"]
    assert manifest["boundary_context_mapping_source"] == "explicit"


def test_polish_boundary_context_is_included_in_token_budget(tmp_path: Path):
    from pdf2epub.batching_service import estimate_tokens

    source_dir = tmp_path / "source"
    source_dir.mkdir()
    (source_dir / "part-a.md").write_text("A short lead block.", encoding="utf-8")
    (source_dir / "part-b.md").write_text("A target body block.", encoding="utf-8")
    paths = prepare_markdown_subagent(
        MarkdownHandoffRequest(
            output_dir=tmp_path,
            task="polish",
            source_dir=source_dir,
            target_dir=tmp_path / "target",
            source_language="English",
            target_language="Chinese",
            continuation_files={
                "part-b.md": {"is_continuation": True, "part_number": 2, "previous_file": "part-a.md"}
            },
            config={"subagent": {"batching": {"max_source_tokens": 12}}},
        )
    )
    manifest = json.loads(paths["manifest"].read_text(encoding="utf-8"))
    used = estimate_tokens((source_dir / "part-b.md").read_text(encoding="utf-8"))
    context = manifest.get("preceding_context", {}).get("part-b.md", {}).get("text", "")
    assert used + estimate_tokens(context) <= 12


def test_polish_halo_clips_oversized_boundary_blocks_for_context_only(tmp_path: Path):
    from pdf2epub.batching_service import estimate_tokens

    source_dir = tmp_path / "source"
    source_dir.mkdir()
    long_sentence = "Averylongwordwithoutwhitespace " * 180 + "The next sentence gives context."
    (source_dir / "part-a.md").write_text(long_sentence, encoding="utf-8")
    (source_dir / "part-b.md").write_text("A short assigned continuation.", encoding="utf-8")
    paths = prepare_markdown_subagent(
        MarkdownHandoffRequest(
            output_dir=tmp_path,
            task="polish",
            source_dir=source_dir,
            target_dir=tmp_path / "target",
            source_language="English",
            target_language="Chinese",
            continuation_files={
                "part-b.md": {"is_continuation": True, "part_number": 2, "previous_file": "part-a.md"}
            },
            config={"subagent": {"batching": {"polish_max_files": 1}}},
        )
    )
    manifest = json.loads(paths["manifest"].read_text(encoding="utf-8"))
    context = manifest["preceding_context"]["part-b.md"]

    assert context["text"]
    assert context["clipped"] is True
    assert estimate_tokens(context["text"]) <= 256
    handoffs = write_worker_handoffs(tmp_path, paths["manifest"], paths["prompt"])
    part_b = next(item for item in handoffs if item["files"] == ["part-b.md"])
    worker_prompt = (tmp_path / part_b["prompt"]).read_text(encoding="utf-8")
    assert "clipped context-only fragment" in worker_prompt
    assert "do not establish paragraph boundaries" in worker_prompt


def test_polish_halo_neighbor_change_invalidates_validation_checkpoint(tmp_path: Path):
    source_dir = tmp_path / "source"
    target_dir = tmp_path / "target"
    source_dir.mkdir()
    target_dir.mkdir()
    (source_dir / "part-a.md").write_text("Old preceding context.", encoding="utf-8")
    (source_dir / "part-b.md").write_text("Assigned source.", encoding="utf-8")
    continuation_files = {
        "part-b.md": {"is_continuation": True, "part_number": 2, "previous_file": "part-a.md"}
    }
    prepare_markdown_subagent(
        MarkdownHandoffRequest(
            output_dir=tmp_path,
            task="polish",
            source_dir=source_dir,
            target_dir=target_dir,
            source_language="English",
            target_language="Chinese",
            continuation_files=continuation_files,
        )
    )
    target = target_dir / "part-b.md"
    target.write_text("Polished output.", encoding="utf-8")
    from pdf2epub.markdown_subagent_validation import validate_markdown_subagent
    report = validate_markdown_subagent(tmp_path, "polish", source_dir, target_dir)
    assert "part-b.md" in report["valid_files"], report

    (source_dir / "part-a.md").write_text("Changed preceding context.", encoding="utf-8")
    from pdf2epub.markdown_validation_persistence import capture_pdf_resume_contexts
    _, stale = capture_pdf_resume_contexts(tmp_path, "polish", ["part-b.md"])
    assert stale["part-b.md"] == "prepared boundary context source changed after preparation"
    resumed = prepare_markdown_subagent(
        MarkdownHandoffRequest(
            output_dir=tmp_path,
            task="polish",
            source_dir=source_dir,
            target_dir=target_dir,
            source_language="English",
            target_language="Chinese",
            continuation_files=continuation_files,
            resume=True,
        )
    )
    manifest = json.loads(resumed["manifest"].read_text(encoding="utf-8"))
    assert "part-b.md" in manifest["pending_files"]
    assert manifest["completed_files"] == []


def test_pdf_progress_mapping_change_stales_validation_and_cannot_be_washed_by_resume(tmp_path: Path):
    source_dir = tmp_path / "source"
    target_dir = tmp_path / "target"
    progress_path = tmp_path / "ocr_markdown" / "tree_progress.json"
    source_dir.mkdir()
    target_dir.mkdir()
    progress_path.parent.mkdir(parents=True)
    for name in ("part-a.md", "part-b.md", "part-c.md"):
        (source_dir / name).write_text(f"Stable source block {name}.", encoding="utf-8")
    progress_path.write_text(
        json.dumps({"units": [{"part_files": ["part-a.md", "part-b.md"]}]}),
        encoding="utf-8",
    )
    from pdf2epub.commands.markdown_context import _load_pdf_continuation_files
    mappings = _load_pdf_continuation_files(tmp_path, source_dir)
    prepare_markdown_subagent(
        MarkdownHandoffRequest(
            output_dir=tmp_path,
            task="polish",
            source_dir=source_dir,
            target_dir=target_dir,
            source_language="English",
            target_language="Chinese",
            continuation_files=mappings,
        )
    )
    for name in ("part-a.md", "part-b.md", "part-c.md"):
        (target_dir / name).write_text(f"Stable source block {name}.", encoding="utf-8")
    from pdf2epub.markdown_subagent_validation import validate_markdown_subagent
    initial = validate_markdown_subagent(tmp_path, "polish", source_dir, target_dir)
    assert "part-a.md" in initial["valid_files"]
    assert "part-b.md" in initial["valid_files"]

    # The source bytes stay fixed while the refined unit boundary changes.
    progress_path.write_text(
        json.dumps({"units": [{"part_files": ["part-b.md", "part-c.md"]}]}),
        encoding="utf-8",
    )
    stale = validate_markdown_subagent(tmp_path, "polish", source_dir, target_dir)
    assert any(item.get("kind") == "prepared_context" for item in stale["invalid"])
    resumed = prepare_markdown_subagent(
        MarkdownHandoffRequest(
            output_dir=tmp_path,
            task="polish",
            source_dir=source_dir,
            target_dir=target_dir,
            source_language="English",
            target_language="Chinese",
            continuation_files=_load_pdf_continuation_files(tmp_path, source_dir),
            resume=True,
        )
    )
    manifest = json.loads(resumed["manifest"].read_text(encoding="utf-8"))
    assert "part-b.md" in manifest["pending_files"]
    repeated = prepare_markdown_subagent(
        MarkdownHandoffRequest(
            output_dir=tmp_path,
            task="polish",
            source_dir=source_dir,
            target_dir=target_dir,
            source_language="English",
            target_language="Chinese",
            continuation_files=_load_pdf_continuation_files(tmp_path, source_dir),
            resume=True,
        )
    )
    repeated_manifest = json.loads(repeated["manifest"].read_text(encoding="utf-8"))
    assert "part-b.md" in repeated_manifest["pending_files"]


def test_worker_manifest_projects_boundary_context_only_for_assigned_files(tmp_path: Path):
    source_dir = tmp_path / "source"
    source_dir.mkdir()
    for name in ("part-a.md", "part-b.md", "part-c.md"):
        (source_dir / name).write_text(f"Source {name}.", encoding="utf-8")
    paths = prepare_markdown_subagent(
        MarkdownHandoffRequest(
            output_dir=tmp_path,
            task="polish",
            source_dir=source_dir,
            target_dir=tmp_path / "target",
            source_language="English",
            target_language="Chinese",
            continuation_files={
                "part-b.md": {"is_continuation": True, "part_number": 2, "previous_file": "part-a.md"},
                "part-c.md": {"is_continuation": True, "part_number": 3, "previous_file": "part-b.md"},
            },
            config={"subagent": {"batching": {"polish_max_files": 1}}},
        )
    )
    parent_manifest = json.loads(paths["manifest"].read_text(encoding="utf-8"))
    parent_manifest["footnote_semantics"] = {
        "schema_version": 1,
        "enabled": True,
        "files": {
            name: {"sidecar": f"polish_footnote_reviews/{name}.json", "context_sha256": f"hash-{name}"}
            for name in ("part-a.md", "part-b.md", "part-c.md")
        },
    }
    paths["manifest"].write_text(json.dumps(parent_manifest), encoding="utf-8")
    handoffs = write_worker_handoffs(tmp_path, paths["manifest"], paths["prompt"])
    handoff = next(item for item in handoffs if item["files"] == ["part-b.md"])
    scoped = json.loads((tmp_path / handoff["manifest"]).read_text(encoding="utf-8"))
    assert list(scoped["preceding_context"]) == ["part-b.md"]
    assert list(scoped["succeeding_context"]) == ["part-b.md"]
    assert list(scoped["boundary_context_sha256"]) == ["part-b.md"]
    assert scoped["boundary_context_mapping_source"] == "explicit"
    assert "part-a.md" not in scoped["files"] and "part-c.md" not in scoped["files"]
    assert list(scoped["footnote_semantics"]["files"]) == ["part-b.md"]
    worker_prompt = (tmp_path / handoff["prompt"]).read_text(encoding="utf-8")
    assert "polish_footnote_reviews/part-b.md.json" in worker_prompt
    assert "polish_footnote_reviews/part-a.md.json" not in worker_prompt


def test_polish_worker_handoffs_are_task_scoped(tmp_path: Path):
    source_dir = tmp_path / "source"
    target_dir = tmp_path / "target"
    source_dir.mkdir()
    target_dir.mkdir()
    for index in range(6):
        (source_dir / f"unit_{index}.md").write_text("polish me", encoding="utf-8")

    paths = prepare_markdown_subagent(
        MarkdownHandoffRequest(
            output_dir=tmp_path,
            task="polish",
            source_dir=source_dir,
            target_dir=target_dir,
            source_language="Original",
            target_language="Original",
            config={"subagent": {"batching": {"max_files": 2, "max_concurrency": 3}}},
            config_path="config.yaml",
        )
    )
    handoffs = write_worker_handoffs(tmp_path, paths["manifest"], paths["prompt"])

    manifest = json.loads(paths["manifest"].read_text(encoding="utf-8"))
    assert manifest["config_path"] == "config.yaml"
    assert len(handoffs) == 3
    assert all(item["manifest"].startswith("polish_worker_handoffs/") for item in handoffs)
    assert all(
        (tmp_path / item["manifest"]).name.startswith("polish_subagent_manifest_")
        for item in handoffs
    )
    prompt = (tmp_path / handoffs[0]["prompt"]).read_text(encoding="utf-8")
    assert "never modify paths under `pdf2epub/`" in prompt
    assert "report the path and reason to the main Agent" in prompt
    assert "## Self-validation (required)" in prompt
    assert "polish-validate --file" in prompt
    assert "--check-only" in prompt
    assert "uv run pdf2epub -c config.yaml polish-validate" in prompt
    for name in handoffs[0]["files"]:
        assert f"--file {name} --check-only" in prompt
    scoped = json.loads((tmp_path / handoffs[0]["manifest"]).read_text(encoding="utf-8"))
    assert scoped["config_path"] == "config.yaml"


def test_validation_blocks_protected_workspace_mutation(tmp_path: Path):
    repo = tmp_path
    (repo / "pdf2epub").mkdir()
    (repo / "tests").mkdir()
    (repo / "pyproject.toml").write_text(
        "[project]\nname = 'test'\n", encoding="utf-8"
    )
    protected = repo / "pdf2epub" / "rule.py"
    protected.write_text("RULE = 1\n", encoding="utf-8")

    output_dir = repo / "output"
    source_dir = output_dir / "source"
    target_dir = output_dir / "target"
    source_dir.mkdir(parents=True)
    target_dir.mkdir()
    (source_dir / "unit.md").write_text("Body.\n", encoding="utf-8")
    paths = prepare_markdown_subagent(
        MarkdownHandoffRequest(
            output_dir=output_dir,
            task="polish",
            source_dir=source_dir,
            target_dir=target_dir,
            source_language="English",
            target_language="English",
        )
    )
    (target_dir / "unit.md").write_text("Body.\n", encoding="utf-8")
    protected.write_text("RULE = 2\n", encoding="utf-8")

    from pdf2epub.markdown_subagent_validation import validate_markdown_subagent

    report = validate_markdown_subagent(
        output_dir, "polish", source_dir, target_dir
    )

    assert report["all_passed"] is False
    assert report["protected_workspace_blocked"] == ["pdf2epub/rule.py"]
    assert not (target_dir / "validated" / "unit.md").exists()
    assert paths["manifest"].is_file()


def _write_split_heading_fixture(
    tmp_path: Path,
    source_toc: dict,
    translated_toc: dict,
    part_texts: dict,
) -> tuple[Path, Path]:
    output = tmp_path / "output"
    source = tmp_path / "source"
    output.mkdir()
    source.mkdir()
    source_toc.setdefault("schema_version", 2)
    translated_toc.setdefault("schema_version", 2)
    def attach_ids(source_nodes, translated_nodes, prefix="node"):
        for index, (src, tgt) in enumerate(zip(source_nodes, translated_nodes), 1):
            node_id = f"{prefix}-{index}"
            src.setdefault("node_id", node_id)
            tgt.setdefault("node_id", node_id)
            attach_ids(src.get("children", []), tgt.get("children", []), node_id)
    attach_ids(source_toc.get("chapters", []), translated_toc.get("chapters", []))
    (output / "toc_tree.json").write_text(
        json.dumps(source_toc, ensure_ascii=False), encoding="utf-8"
    )
    (output / "toc_tree_translated.json").write_text(
        json.dumps(translated_toc, ensure_ascii=False), encoding="utf-8"
    )
    for name, text in part_texts.items():
        (source / name).write_text(text, encoding="utf-8")
    filenames = list(part_texts)
    progress_dir = output / "ocr_markdown"
    progress_dir.mkdir()
    (progress_dir / "tree_progress.json").write_text(
        json.dumps(
            {
                "units": [
                    {
                        "index_path": [1],
                        "node_id": source_toc["chapters"][0]["node_id"],
                        "file": filenames[0],
                        "part_files": filenames,
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    return output, source


def _write_heading_manifest(output: Path, contexts: dict) -> None:
    (output / "translate_subagent_manifest.json").write_text(
        json.dumps({"toc_heading_contexts": contexts}, ensure_ascii=False),
        encoding="utf-8",
    )


def test_toc_heading_contexts_without_source_dir_use_first_unit_part(tmp_path: Path):
    output = tmp_path / "output"
    source = tmp_path / "source"
    output.mkdir()
    source.mkdir()
    (output / "toc_tree_translated.json").write_text(
        json.dumps(
            {
                "schema_version": 2,
                "chapters": [
                    {
                        "node_id": "chapter-1",
                        "title": "Chapter",
                        "children": [{"node_id": "chapter-1-child-1", "title": "Exact child", "anchor": "toc-exact-child"}],
                    }
                ]
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    progress_dir = output / "ocr_markdown"
    progress_dir.mkdir()
    (output / "toc_tree.json").write_text(
        json.dumps({"schema_version": 2, "chapters": [{"node_id": "chapter-1", "title": "Chapter", "children": [{"node_id": "chapter-1-child-1", "title": "Exact child", "anchor": "toc-exact-child"}]}]}),
        encoding="utf-8",
    )
    (progress_dir / "tree_progress.json").write_text(
        json.dumps(
            {
                "units": [
                    {
                        "node_id": "chapter-1",
                        "index_path": [1],
                        "file": "chapter_1.part1.md",
                        "part_files": ["chapter_1.part1.md", "chapter_1.part2.md"],
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    (source / "chapter_1.part1.md").write_text("# Chapter\n\nExact child\n", encoding="utf-8")
    (source / "chapter_1.part2.md").write_text("Continuation.\n", encoding="utf-8")
    (output / "translate_subagent_manifest.json").write_text(
        json.dumps(
            {
                "toc_heading_contexts": build_toc_heading_contexts(output, source_dir=source)
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    validated = output / "translated" / "validated"
    validated.mkdir(parents=True)
    (validated / "chapter_1.part1.md").write_text(
        "# Chapter\n\nExact child\n", encoding="utf-8"
    )
    (validated / "chapter_1.part2.md").write_text("Continuation.\n", encoding="utf-8")

    contexts = build_toc_heading_contexts(output, source_dir=source)
    assert set(contexts) == {"chapter_1.part1.md", "chapter_1.part2.md"}
    assert contexts["chapter_1.part1.md"]["binding_mode"] == "visible"
    assert contexts["chapter_1.part1.md"]["children"] == [
        {"title": "Exact child", "anchor": "toc-exact-child", "node_id": "chapter-1-child-1", "parent_node_id": "chapter-1", "binding_mode": "visible", "structural_ancestor": False, "source_occurrence": 1, "source_match_count": 1, "source_candidate_kind": "paragraph"}
    ]
    assert validate_toc_heading_bindings(output)["valid"] is True


def test_toc_heading_contexts_split_children_by_physical_part(tmp_path: Path):
    output, source = _write_split_heading_fixture(
        tmp_path,
        {
            "chapters": [
                {
                    "title": "Chapter",
                    "children": [
                        {"title": "Child A", "anchor": "toc-1-1"},
                        {"title": "Child B", "anchor": "toc-1-2"},
                    ],
                }
            ]
        },
        {
            "chapters": [
                {
                    "title": "第一章",
                    "children": [
                        {"title": "子标题 A", "anchor": "toc-1-1"},
                        {"title": "子标题 B", "anchor": "toc-1-2"},
                    ],
                }
            ]
        },
        {
            "chapter_1.part1.md": "# Chapter\n\nChild A\n",
            "chapter_1.part2.md": "Child A\nChild B\n",
        },
    )

    contexts = build_toc_heading_contexts(output, source_dir=source)

    assert set(contexts) == {"chapter_1.part1.md", "chapter_1.part2.md"}
    assert contexts["chapter_1.part1.md"]["toc_title"] == "第一章"
    assert contexts["chapter_1.part1.md"]["binding_mode"] == "visible"
    assert contexts["chapter_1.part1.md"]["children"] == [
        {"title": "子标题 A", "anchor": "toc-1-1", "node_id": "node-1-1", "parent_node_id": "node-1", "binding_mode": "visible", "structural_ancestor": False, "source_occurrence": 1, "source_match_count": 1, "source_candidate_kind": "paragraph"}
    ]
    assert contexts["chapter_1.part2.md"]["toc_title"] == "第一章"
    assert contexts["chapter_1.part2.md"]["binding_mode"] == "container_only"
    assert contexts["chapter_1.part2.md"]["children"] == [
        {"title": "子标题 B", "anchor": "toc-1-2", "node_id": "node-1-2", "parent_node_id": "node-1", "binding_mode": "visible", "structural_ancestor": False, "source_occurrence": 1, "source_match_count": 1, "source_candidate_kind": "paragraph"}
    ]


def test_toc_heading_contexts_missing_child_stays_container_only(
    tmp_path: Path,
):
    output, source = _write_split_heading_fixture(
        tmp_path,
        {
            "chapters": [
                {
                    "title": "Chapter",
                    "children": [
                        {"title": "Child A", "anchor": "toc-1-1"},
                        {"title": "Missing child", "anchor": "toc-1-2", "binding_mode": "container_only"},
                    ],
                }
            ]
        },
        {
            "chapters": [
                {
                    "title": "第一章",
                    "children": [
                        {"title": "子标题 A", "anchor": "toc-1-1"},
                        {"title": "缺失子标题", "anchor": "toc-1-2", "binding_mode": "container_only"},
                    ],
                }
            ]
        },
        {
            "chapter_1.part1.md": "# Chapter\n\nChild A\n",
            "chapter_1.part2.md": "Continuation without TOC labels.\n",
        },
    )

    contexts = build_toc_heading_contexts(output, source_dir=source)

    assert contexts["chapter_1.part1.md"]["children"] == [
        {"title": "子标题 A", "anchor": "toc-1-1", "node_id": "node-1-1", "parent_node_id": "node-1", "binding_mode": "visible", "structural_ancestor": False, "source_occurrence": 1, "source_match_count": 1, "source_candidate_kind": "paragraph"},
        {"title": "缺失子标题", "anchor": "toc-1-2", "node_id": "node-1-2", "parent_node_id": "node-1", "binding_mode": "container_only", "structural_ancestor": False, "source_occurrence": 0, "source_match_count": 0, "source_candidate_kind": "container_only"},
    ]
    assert contexts["chapter_1.part2.md"]["children"] == []

    _write_heading_manifest(output, contexts)
    validated = output / "translated" / "validated"
    validated.mkdir(parents=True)
    (validated / "chapter_1.part1.md").write_text(
        "# 第一章\n\n子标题 A\n", encoding="utf-8"
    )
    (validated / "chapter_1.part2.md").write_text(
        "Continuation without TOC labels.\n", encoding="utf-8"
    )
    report = validate_toc_heading_bindings(output)

    assert report["valid"] is True
    assert any(
        item["title"] == "缺失子标题" for item in report["skipped"]
    )


def test_toc_heading_binding_checks_child_in_its_mapped_part(tmp_path: Path):
    output, source = _write_split_heading_fixture(
        tmp_path,
        {
            "chapters": [
                {
                    "title": "Chapter",
                    "children": [
                        {"title": "Child A", "anchor": "toc-1-1"},
                        {"title": "Child B", "anchor": "toc-1-2"},
                    ],
                }
            ]
        },
        {
            "chapters": [
                {
                    "title": "第一章",
                    "children": [
                        {"title": "子标题 A", "anchor": "toc-1-1"},
                        {"title": "子标题 B", "anchor": "toc-1-2"},
                    ],
                }
            ]
        },
        {
            "chapter_1.part1.md": "# Chapter\n\nChild A\n",
            "chapter_1.part2.md": "Child B\n",
        },
    )

    contexts = build_toc_heading_contexts(output, source_dir=source)
    _write_heading_manifest(output, contexts)
    validated = output / "translated" / "validated"
    validated.mkdir(parents=True)
    (validated / "chapter_1.part1.md").write_text(
        "# 第一章\n\n子标题 A\n", encoding="utf-8"
    )
    part2 = validated / "chapter_1.part2.md"
    part2.write_text("子标题 B\n", encoding="utf-8")

    assert validate_toc_heading_bindings(output)["valid"] is True

    part2.write_text("Continuation without the heading.\n", encoding="utf-8")
    report = validate_toc_heading_bindings(output)

    assert report["valid"] is False
    assert any("子标题 B" in error for error in report["errors"])


def test_image_only_unit_uses_package_only_toc_container(tmp_path: Path):
    output = tmp_path / "output"
    source = tmp_path / "source"
    output.mkdir()
    source.mkdir()
    (source / "chapter_1.md").write_text(
        "![cover](../images/cover.png)\n", encoding="utf-8"
    )
    toc = {
        "schema_version": 2,
        "chapters": [{"node_id": "cover", "title": "Cover", "binding_mode": "container_only", "children": []}],
    }
    (output / "toc_tree.json").write_text(
        json.dumps(toc, ensure_ascii=False), encoding="utf-8"
    )
    (output / "toc_tree_translated.json").write_text(
        json.dumps({"schema_version": 2, "chapters": [{"node_id": "cover", "title": "封面", "binding_mode": "container_only", "children": []}]}, ensure_ascii=False),
        encoding="utf-8",
    )
    progress_dir = output / "ocr_markdown"
    progress_dir.mkdir()
    (progress_dir / "tree_progress.json").write_text(
        json.dumps(
            {
                "units": [
                    {
                        "node_id": "cover",
                        "index_path": [1],
                        "file": "chapter_1.md",
                        "part_files": ["chapter_1.md"],
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    contexts = build_toc_heading_contexts(output, source_dir=source)
    assert contexts["chapter_1.md"]["binding_mode"] == "container_only"
    manifest = output / "translate_subagent_manifest.json"
    manifest.write_text(
        json.dumps({"toc_heading_contexts": contexts}, ensure_ascii=False),
        encoding="utf-8",
    )
    validated = output / "translated" / "validated"
    validated.mkdir(parents=True)
    (validated / "chapter_1.md").write_text(
        "![cover](../images/cover.png)\n", encoding="utf-8"
    )
    report = validate_toc_heading_bindings(output)
    assert report["valid"] is True
    assert report["skipped"][0]["reason"].startswith("package-level")


def test_toc_heading_binding_allows_whitespace_and_outer_quote_variants(tmp_path: Path):
    output = tmp_path / "output"
    output.mkdir()
    (output / "translate_subagent_manifest.json").write_text(
        json.dumps(
            {
                "toc_heading_contexts": {
                    "chapter.md": {
                        "node_id": "chapter-1",
                        "anchor": "toc-chapter-1",
                        "projection_version": TOC_HEADING_CONTEXT_PROJECTION_VERSION,
                        "toc_title": "Chapter One",
                        "children": [
                            {"title": "Exact Child", "anchor": "toc-1-1", "node_id": "child-1"}
                        ],
                    }
                }
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    validated = output / "translated" / "validated"
    validated.mkdir(parents=True)
    (validated / "chapter.md").write_text(
        "# Chapter  One\n\n《Exact Child》\n", encoding="utf-8"
    )

    report = validate_toc_heading_bindings(output)

    assert report["valid"] is True
    assert len(report["normalized_matches"]) == 2
    assert {item["match"] for item in report["checked"]} == {"normalized"}


def test_toc_heading_bindings_only_files_scope_ignores_other_units(
    tmp_path: Path,
):
    output = tmp_path / "output"
    output.mkdir()
    _write_heading_manifest(
        output,
        {
            "a.md": {"node_id": "a", "anchor": "toc-a", "projection_version": TOC_HEADING_CONTEXT_PROJECTION_VERSION, "toc_title": "第一章", "binding_mode": "visible"},
        },
    )
    validated = output / "translated" / "validated"
    validated.mkdir(parents=True)
    (validated / "a.md").write_text("# Wrong heading\n", encoding="utf-8")

    report = validate_toc_heading_bindings(output, only_files=["a.md"])

    assert report["scope"] == "files"
    assert report["files_checked"] == ["a.md"]
    assert report["valid"] is False
    assert report["errors"]
    assert all("a.md" in error for error in report["errors"])
    assert all("b.md" not in error for error in report["errors"])
    assert {item["file"] for item in report["checked"]} == {"a.md"}


def test_toc_heading_bindings_only_files_requires_target(tmp_path: Path):
    output = tmp_path / "output"
    output.mkdir()
    _write_heading_manifest(
        output,
        {"a.md": {"node_id": "a", "anchor": "toc-a", "projection_version": TOC_HEADING_CONTEXT_PROJECTION_VERSION, "toc_title": "第一章", "binding_mode": "visible"}},
    )

    report = validate_toc_heading_bindings(output, only_files=["a.md"])

    assert report["valid"] is False
    assert any(
        "a.md" in error and "missing" in error for error in report["errors"]
    )


def test_toc_heading_bindings_only_files_skips_missing_context(
    tmp_path: Path,
):
    output = tmp_path / "output"
    output.mkdir()
    _write_heading_manifest(
        output,
        {"b.md": {"node_id": "b", "anchor": "toc-b", "projection_version": TOC_HEADING_CONTEXT_PROJECTION_VERSION, "toc_title": "第二章", "binding_mode": "visible"}},
    )
    validated = output / "translated" / "validated"
    validated.mkdir(parents=True)
    (validated / "a.md").write_text("# Body\n", encoding="utf-8")

    report = validate_toc_heading_bindings(output, only_files=["a.md"])

    assert report["valid"] is False
    assert any("current TOC ownership context is missing" in error for error in report["errors"])


def _write_single_file_heading_fixture(
    output: Path,
    target_text: str,
) -> Path:
    output.mkdir(parents=True)
    (output / "toc_tree_translated.json").write_text(
        json.dumps(
            {"schema_version": 2, "chapters": [{"node_id": "chapter-1", "title": "第一章", "children": []}]},
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    progress_dir = output / "ocr_markdown"
    progress_dir.mkdir()
    (progress_dir / "tree_progress.json").write_text(
        json.dumps(
            {
                "units": [
                    {
                        "node_id": "chapter-1",
                        "index_path": [1],
                        "file": "chapter_1.part1.md",
                        "part_files": ["chapter_1.part1.md"],
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    _write_heading_manifest(
        output,
        {
            "chapter_1.part1.md": {
                "node_id": "chapter-1",
                "anchor": "toc-chapter-1",
                "projection_version": TOC_HEADING_CONTEXT_PROJECTION_VERSION,
                "toc_title": "第一章",
                "binding_mode": "visible",
                "children": [],
            }
        },
    )
    target = output / "translated" / "validated" / "chapter_1.part1.md"
    target.parent.mkdir(parents=True)
    target.write_text(target_text, encoding="utf-8")
    return target


def test_single_file_heading_binding_failure_updates_report(tmp_path: Path):
    output = tmp_path / "output"
    target = _write_single_file_heading_fixture(
        output, "# Chapter One\n\nBody\n"
    )
    report = {
        "task": "translate",
        "all_passed": True,
        "valid_files": ["chapter_1.part1.md"],
        "retry_required": [],
        "retry_required_files": [],
    }

    heading_report = _apply_local_toc_heading_binding(
        output, report, "chapter_1.part1.md"
    )

    assert heading_report["valid"] is False
    assert report["toc_heading_bindings_local"] is heading_report
    assert report["all_passed"] is False
    assert report["valid_files"] == []
    assert report["retry_required"] == [
        {
            "file": "chapter_1.part1.md",
            "kind": "toc_heading_binding",
            "action": "retry_subagent",
            "reason": heading_report["errors"][0],
        }
    ]
    assert report["retry_required_files"] == ["chapter_1.part1.md"]
    assert target.read_text(encoding="utf-8") == "# Chapter One\n\nBody\n"


def test_single_file_heading_binding_success_retains_validated_copy(
    tmp_path: Path,
):
    output = tmp_path / "output"
    target = _write_single_file_heading_fixture(
        output, "# 第一章\n\nBody\n"
    )
    report = {
        "all_passed": True,
        "valid_files": ["chapter_1.part1.md"],
        "retry_required": [],
        "retry_required_files": [],
    }

    heading_report = _apply_local_toc_heading_binding(
        output, report, "chapter_1.part1.md"
    )

    assert heading_report["valid"] is True
    assert report["all_passed"] is True
    assert report["valid_files"] == ["chapter_1.part1.md"]
    assert report["retry_required"] == []
    assert target.exists()


def test_single_file_heading_failure_downgrades_existing_full_translate_receipt(tmp_path: Path):
    output = tmp_path / "output"
    target = _write_single_file_heading_fixture(output, "# Chapter One\n\nBody\n")
    source_dir = output / "ocr_markdown"
    source = source_dir / "chapter_1.part1.md"
    source.write_text("source body\n", encoding="utf-8")
    prior_target_hash = hashlib.sha256("# 第一章\n\nBody\n".encode("utf-8")).hexdigest()
    (output / "translate_validation.json").write_text(json.dumps({
        "schema_version": markdown_validation_schema_version("translate"),
        "task": "translate",
        "scope": "full",
        "all_passed": True,
        "total": 1,
        "valid_files": [source.name],
        "source_sha256": {source.name: sha256_file(source)},
        "target_sha256": {source.name: prior_target_hash},
        "entities": {"valid": True},
        "toc": {"valid": True},
        "toc_heading_bindings": {"valid": True},
        "translation_context": {"valid": True},
        "missing": [],
        "invalid": [],
        "safety_blocked": [],
        "protected_workspace_blocked": False,
        "review_required": [],
    }), encoding="utf-8")
    report = {
        "task": "translate",
        "all_passed": True,
        "valid_files": [source.name],
        "files_checked": [source.name],
        "source_sha256": {source.name: sha256_file(source)},
        "target_sha256": {source.name: sha256_file(target)},
        "file_roles": {},
        "file_role_sources": {},
        "resume_contexts": {},
        "invalid": [],
        "missing": [],
        "safety_blocked": [],
        "target_language_blocked": [],
        "target_language_audits": {},
        "review_required": [],
        "retry_required": [],
        "human_review_required": [],
        "polish_footnote_semantic_reviews": {},
        "dynamic_terminology": {"enabled": False, "valid": True, "files": {}},
    }

    heading_report = _apply_local_toc_heading_binding(output, report, source.name)
    _persist_file_validation_checkpoint(output, report, "translate")

    current = json.loads((output / "translate_validation.json").read_text(encoding="utf-8"))
    assert heading_report["valid"] is False
    assert report["valid_files"] == []
    assert current["all_passed"] is False
    assert source.name not in current["valid_files"]


@pytest.mark.parametrize("check_only", [False, True])
def test_translate_file_command_checks_heading_before_promoting_candidate(
    tmp_path: Path, monkeypatch, check_only: bool
):
    from types import SimpleNamespace
    from pdf2epub.commands import markdown as markdown_commands
    from pdf2epub.workflow_contracts import markdown_validation_schema_version

    output = tmp_path / "output"
    accepted = _write_single_file_heading_fixture(output, "# 第一章\n\n一段足够长的中文正文，用于确保核心内容校验通过。\n")
    source_dir = output / "ocr_markdown"
    source = source_dir / "chapter_1.part1.md"
    source.write_text("# Chapter One\n\nThis is sufficiently long English source prose for a local translation validation fixture.\n", encoding="utf-8")
    target_dir = output / "translated"
    raw_target = target_dir / source.name
    raw_target.write_text("# Wrong title\n\n一段足够长的中文正文，用于确保核心内容校验通过。\n", encoding="utf-8")
    accepted_before = accepted.read_bytes()
    full_path = output / "translate_validation.json"
    full_path.write_text(json.dumps({
        "schema_version": markdown_validation_schema_version("translate"),
        "task": "translate",
        "scope": "full",
        "all_passed": True,
        "total": 1,
        "valid_files": [source.name],
        "source_sha256": {source.name: sha256_file(source)},
        "target_sha256": {source.name: sha256_file(accepted)},
        "entities": {"valid": True},
        "toc": {"valid": True},
        "toc_heading_bindings": {"valid": True},
        "translation_context": {"valid": True},
        "missing": [],
        "invalid": [],
        "safety_blocked": [],
        "protected_workspace_blocked": False,
        "review_required": [],
    }), encoding="utf-8")
    full_before = full_path.read_bytes()
    context = SimpleNamespace(
        config={"translation": {"source_language": "English", "target_language": "Chinese"}, "footnotes": {"mode": "disabled"}},
        book_title="Fixture",
        output_dir=output,
        config_path=tmp_path / "config.yaml",
    )
    monkeypatch.setattr(markdown_commands, "_resolve_pdf_markdown_source", lambda *_args: (source_dir, "ocr"))
    monkeypatch.setattr(markdown_commands, "load_pdf_file_roles", lambda *_args: {})
    report_path = output / "translate_file_validation.json"
    result = markdown_commands._validate_pdf_markdown_task_impl(
        SimpleNamespace(
            file=source.name,
            check_only=check_only,
            allow_review_warnings=False,
            human_decision_id=None,
            fix_reference_heading=False,
        ),
        "translate",
        context=context,
    )

    assert result == 1
    assert accepted.read_bytes() == accepted_before
    assert raw_target.is_file()
    if check_only:
        assert full_path.read_bytes() == full_before
        assert not report_path.exists()
    else:
        current = json.loads(full_path.read_text(encoding="utf-8"))
        assert current["all_passed"] is False
        assert source.name not in current["valid_files"]


def test_batching_caps_configured_worker_file_count():
    batching = _batching_config(
        {"subagent": {"batching": {"max_files": MAX_BATCH_FILES + 20}}}
    )

    assert batching["max_files"] == MAX_BATCH_FILES == 8
    assert batching["pack_adjacent_chapters"] is True
    assert batching["max_chapters_per_worker"] == 3
    assert batching["max_packed_source_tokens"] == 24_000
    assert batching["max_tiny_chapters_per_worker"] == 6
    assert batching["tiny_chapter_max_tokens"] == 2000


def test_batching_config_uses_smaller_default_polish_file_budget():
    default = _batching_config(None)
    assert default["max_files"] == 5
    assert default["polish_max_files"] == 4

    configured = _batching_config(
        {"subagent": {"batching": {"max_files": 6, "polish_max_files": 2}}}
    )
    assert configured["max_files"] == 6
    assert configured["polish_max_files"] == 2

    refine_configured = _batching_config(
        {"refine": {"batching": {"polish_max_files": 3}}}
    )
    assert refine_configured["polish_max_files"] == 3

    capped = _batching_config(
        {"subagent": {"batching": {"polish_max_files": MAX_BATCH_FILES + 20}}}
    )
    assert capped["polish_max_files"] == MAX_BATCH_FILES

    bounded_by_max_files = _batching_config(
        {"subagent": {"batching": {"max_files": 2}}}
    )
    assert bounded_by_max_files["max_files"] == 2
    assert bounded_by_max_files["polish_max_files"] == 2


def test_recommended_batches_isolate_special_role_files():
    files = ["chapter_1.md", "index.md", "chapter_2.md"]
    stats = {
        name: {
            "estimated_tokens": 10,
            "size_bytes": 10,
            "nonempty_line_count": 1,
        }
        for name in files
    }

    batches = _recommended_batches(
        stats,
        5,
        1_000,
        isolated_files={"index.md"},
    )
    assert batches == [["chapter_1.md"], ["index.md"], ["chapter_2.md"]]

    queue = _batch_queue(batches, stats, isolated_files={"index.md"})
    assert [entry["files"] for entry in queue] == [
        ["chapter_1.md"],
        ["index.md"],
        ["chapter_2.md"],
    ]
    assert [bool(entry.get("isolated")) for entry in queue] == [
        False,
        True,
        False,
    ]


def test_polish_handoffs_keep_special_units_in_dedicated_workers(tmp_path: Path):
    source_dir = tmp_path / "source"
    target_dir = tmp_path / "target"
    source_dir.mkdir()
    target_dir.mkdir()
    for name in (
        "chapter_1.md",
        "chapter_2.md",
        "chapter_3.md",
        "index.md",
        "bibliography.md",
        "notes.md",
        "copyright.md",
    ):
        (source_dir / name).write_text(f"source of {name}\n", encoding="utf-8")

    paths = prepare_markdown_subagent(
        MarkdownHandoffRequest(
            output_dir=tmp_path,
            task="polish",
            source_dir=source_dir,
            target_dir=target_dir,
            source_language="English",
            target_language="Chinese",
            config={
                "subagent": {
                    "batching": {
                        "max_files": 5,
                        "polish_max_files": 4,
                        "max_concurrency": 2,
                    }
                }
            },
            file_roles={
                "index.md": "index",
                "bibliography.md": "bibliography",
                "notes.md": "notes",
                "copyright.md": "copyright",
            },
        )
    )
    manifest = json.loads(paths["manifest"].read_text(encoding="utf-8"))
    assert manifest["batching"]["polish_max_files"] == 4
    assert manifest["batching"]["max_files"] == 5
    isolated_files = {
        name
        for batch in manifest["batch_queue"]
        if batch.get("isolated")
        for name in batch["files"]
    }
    assert isolated_files == {
        "index.md",
        "bibliography.md",
        "notes.md",
        "copyright.md",
    }

    handoffs = write_worker_handoffs(tmp_path, paths["manifest"], paths["prompt"])
    assert len({handoff["worker_id"] for handoff in handoffs}) == len(handoffs)
    by_file = {
        name: handoff for handoff in handoffs for name in handoff["files"]
    }
    assert by_file["index.md"]["files"] == ["index.md"]
    assert by_file["bibliography.md"]["files"] == ["bibliography.md"]
    assert by_file["notes.md"]["files"] == ["notes.md"]
    assert by_file["copyright.md"]["files"] == ["copyright.md"]
    assert by_file["chapter_1.md"]["files"] == [
        "chapter_1.md",
        "chapter_2.md",
        "chapter_3.md",
    ]

    def handoff_prompt(name: str) -> str:
        return (tmp_path / by_file[name]["prompt"]).read_text(encoding="utf-8")

    assert "Index entries must remain 1:1 with the source." in handoff_prompt(
        "index.md"
    )
    assert "Never merge wrapped subentries" in handoff_prompt("index.md")
    assert "Keep each bibliography entry separate" in handoff_prompt(
        "bibliography.md"
    )
    assert "Keep note definitions and markers intact" in handoff_prompt(
        "notes.md"
    )
    copyright_prompt = handoff_prompt("copyright.md")
    assert "ISBN/CIP identifiers" in copyright_prompt
    assert "10 9 8 7" in copyright_prompt
    chapter_prompt = handoff_prompt("chapter_1.md")
    assert "Index entries must remain 1:1 with the source." not in chapter_prompt
    assert "Keep each bibliography entry separate" not in chapter_prompt


def test_tiny_batching_settings_fall_back_to_refine_section():
    batching = _batching_config(
        {
            "refine": {
                "batching": {
                    "max_tiny_chapters_per_worker": 4,
                    "tiny_chapter_max_tokens": 321,
                }
            }
        }
    )

    assert batching["max_tiny_chapters_per_worker"] == 4
    assert batching["tiny_chapter_max_tokens"] == 321


def test_global_toc_outline_keeps_complete_small_tree(tmp_path: Path):
    output = tmp_path / "output"
    output.mkdir()
    (output / "toc_tree_translated.json").write_text(
        json.dumps(
            {
                "chapters": [
                    {
                        "title": "Part One",
                        "children": [
                            {"title": "Chapter One", "children": []},
                            {"title": "Chapter Two", "children": []},
                        ],
                    }
                ]
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    outline = build_global_toc_outline(output, token_budget=200)

    assert "- Part One" in outline
    assert "  - Chapter One" in outline
    assert "  - Chapter Two" in outline
    assert "deeper entries" not in outline


def test_global_toc_outline_adapts_to_deep_and_wide_trees(tmp_path: Path):
    output = tmp_path / "output"
    output.mkdir()
    deep = {"title": "Level 5", "children": []}
    for index in range(4, 0, -1):
        deep = {"title": f"Level {index}", "children": [deep]}
    roots = [
        {"title": f"Top {index}", "children": [deep]}
        for index in range(1, 12)
    ]
    (output / "toc_tree_translated.json").write_text(
        json.dumps({"chapters": roots}, ensure_ascii=False), encoding="utf-8"
    )

    outline = build_global_toc_outline(output, token_budget=35)

    assert "- Top 1" in outline
    assert "deeper entries" in outline or "top-level entries omitted" in outline
    assert "Level 5" not in outline


def test_global_toc_outline_is_injected_into_prompt_and_hashed(tmp_path: Path):
    source_dir = tmp_path / "source"
    target_dir = tmp_path / "target"
    source_dir.mkdir()
    target_dir.mkdir()
    (source_dir / "chapter_1.md").write_text("source", encoding="utf-8")

    paths = prepare_markdown_subagent(
        MarkdownHandoffRequest(
            output_dir=tmp_path,
            task="translate",
            source_dir=source_dir,
            target_dir=target_dir,
            source_language="English",
            target_language="Chinese",
            global_toc_outline="- Part One\n  - Chapter One",
        )
    )

    prompt = paths["prompt"].read_text(encoding="utf-8")
    manifest = json.loads(paths["manifest"].read_text(encoding="utf-8"))
    assert "Global book outline (orientation only" in prompt
    assert "- Part One\n  - Chapter One" in prompt
    assert manifest["global_toc_outline_sha256"]


def test_global_toc_token_budget_is_configurable():
    batching = _batching_config(
        {"subagent": {"batching": {"global_toc_tokens": 321}}}
    )

    assert batching["global_toc_tokens"] == 321


def test_readiness_reports_corrupt_progress_instead_of_raising(tmp_path: Path, monkeypatch):
    """The fail-closed source check must surface as a gate error, not a traceback."""

    from pdf2epub.commands.markdown_readiness import run_readiness_check

    (tmp_path / "input").mkdir()
    (tmp_path / "input" / "book.pdf").write_bytes(b"%PDF-1.7 placeholder")
    config_path = tmp_path / "config.yaml"
    config_path.write_text(
        "\n".join(
            [
                'title: "Corrupt Progress Book"',
                "input_pdf: input/book.pdf",
                "ocr:",
                "  backend: chandra",
                "  secondary:",
                "    enabled: false",
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    pages = tmp_path / "output" / "Corrupt Progress Book" / "pages"
    pages.mkdir(parents=True)
    (pages / "ocr_progress.json").write_text("{broken", encoding="utf-8")
    monkeypatch.chdir(tmp_path)

    report = run_readiness_check(str(config_path), "translate")

    assert report["ready"] is False
    assert any("could not read pages/ocr_progress.json" in error for error in report["errors"])
