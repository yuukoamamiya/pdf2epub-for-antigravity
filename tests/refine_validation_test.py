"""Exercise the public read-only validation path with real review artifacts."""

import argparse
import hashlib
import json
import re
from pathlib import Path

import pytest

from pdf2epub.commands.registry import register_command_parsers
from pdf2epub.ocr_progress import OCR_PROGRESS_SCHEMA_VERSION
from pdf2epub.refine.main import RefinedBreakdown
from pdf2epub.refine.subagent_workflow import prepare_refine_subagent
from pdf2epub.refine.toc_structure_review import build_structure_review
from pdf2epub.refine.validation import validate_refinement


def _snapshot(root):
    return {
        p.relative_to(root): hashlib.sha256(p.read_bytes()).hexdigest() if p.is_file() else None
        for p in root.rglob("*")
    }


def _write(path, data):
    path.write_text(json.dumps(data), encoding="utf-8")


def _cli(capsys):
    parser = argparse.ArgumentParser()
    parser.add_argument("-c", dest="config")
    register_command_parsers(parser.add_subparsers(dest="command"))
    args = parser.parse_args(["-c", "config.yaml", "refine-validate", "--json"])
    code = args.func(args)
    return code, json.loads(capsys.readouterr().out)


def _example(root: Path):
    pages = root / "pages"
    pages.mkdir(parents=True)
    (pages / "page_001.md").write_text("# Opening\nBody.\n", encoding="utf-8")
    (pages / "page_002.md").write_text("Final thoughts\nBody.\n", encoding="utf-8")
    (pages / "images").mkdir()
    (pages / "images/page_001.png").write_bytes(b"synthetic")
    _write(pages / "page_001.ocr.json", {
        "page_number": 1, "coordinate_system": "normalized",
        "blocks": [
            {"label": "Section-Header", "text": "Part A", "bbox": [100, 100, 800, 150]},
            {"label": "Section-Header", "text": "Opening", "bbox": [100, 200, 800, 250]},
        ],
    })
    _write(pages / "page_002.ocr.json", {"page_number": 2, "blocks": []})
    _write(pages / "ocr_progress.json", {
        "schema_version": OCR_PROGRESS_SCHEMA_VERSION,
        "total_pages": 2, "pages_processed": [1, 2],
    })
    config = {"title": "Book", "ocr": {"backend": "chandra", "secondary": {"enabled": False}}}
    paths = prepare_refine_subagent(root, "Book", 8000, config=config)
    prompt = paths["prompt"].read_text(encoding="utf-8")
    decisions, tree = [json.loads(block) for block in re.findall(r"```json\n(.*?)\n```", prompt, re.S)]
    outline = root / "outline_toc_draft.json"
    _write(outline, {"chapters": [{"title": "Collection", "start_page": 1}]})
    review = build_structure_review(root, pages, "ocr", outline, root / "input.pdf", config)
    inventory = json.loads(paths["candidates"].read_text(encoding="utf-8"))
    decisions["source_fingerprint"] = review["source_fingerprint"]
    decisions["candidate_inventory_sha256"] = inventory["inventory_sha256"]
    tree["book_title"] = config["title"]
    _write(paths["manifest"], {"structure_review": review})
    _write(root / "toc_structure_decisions.json", decisions)
    _write(root / "toc_tree.json", tree)
    return config, tree, decisions


def test_prompt_examples_pass_real_read_only_validation_and_normalization(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    root = tmp_path / "output/Book"
    config, tree, decisions = _example(root)
    _write(tmp_path / "config.yaml", config)
    (root / "pagination_map.json").write_text("old map", encoding="utf-8")
    before = _snapshot(tmp_path)
    code, report = _cli(capsys)
    assert code == 0, report
    assert report["status"] == "passed" and report["errors"] == []
    assert set(report["stages"].values()) == {"passed"}
    assert _snapshot(tmp_path) == before
    RefinedBreakdown(config).process_from_toc(root / "input.pdf", root, "Book")
    assert json.loads((root / "pagination_map.json").read_text())["pages"]
    assert (root / "ocr_markdown/tree_progress.json").is_file()
    decisions["candidate_decisions"][3]["evidence"]["start_line"] = 1
    decisions["page_coverage"][0]["evidence"] = ["page_text"]
    _write(root / "toc_structure_decisions.json", decisions)
    before = _snapshot(tmp_path)
    code, report = _cli(capsys)
    assert code == 1
    assert report["stages"]["heading_preview"] == "skipped"
    assert any(e["candidate_id"] == "layout-d3cd6c4c614542b8f2b8" for e in report["errors"])
    assert any(e["field_path"] == "page_coverage" and e["page"] == 1 for e in report["errors"])
    assert _snapshot(tmp_path) == before


def test_all_errors_have_paths_and_no_outputs_change(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    root = tmp_path / "output/Book"
    config, tree, _ = _example(root)
    _write(tmp_path / "config.yaml", config)
    tree["chapters"] = [
        {"title": "", "node_id": f"node-{i}", "level": 1, "start_page": 1, "end_page": 1,
         "boundary_info": {"start_line": i + 1}}
        for i in range(13)
    ]
    _write(root / "toc_tree.json", tree)
    before = _snapshot(tmp_path)
    code, report = _cli(capsys)
    assert code == 1 and report["error_count"] == 13, report
    assert report["stages"]["tree"] == "failed"
    assert report["stages"]["normalized_tree"] == "skipped"
    for i, error in enumerate(report["errors"]):
        assert error["stage"] == "tree" and error["hint"]
        assert error["field_path"] == f"chapters[{i}].title"
        assert error["node_id"] == f"node-{i}"
        assert (error["page"], error["line"]) == (1, i + 1)
    with pytest.raises(ValueError, match="refine-validate --json"):
        RefinedBreakdown(config).process_from_toc(root / "input.pdf", root, "Book")
    assert _snapshot(tmp_path) == before


def test_preview_rejects_unrenderable_reviewer_heading_without_publishing(tmp_path):
    config, tree, _ = _example(tmp_path)
    # A reviewer-added ID is bound to the right source excerpt but a wrong tree label.
    tree["chapters"][0]["children"][1]["title"] = "Changed heading"
    _write(tmp_path / "toc_tree.json", tree)
    before = _snapshot(tmp_path)
    report = validate_refinement(tmp_path, tmp_path / "pages", config).report
    assert report["stages"]["structure_review"] == "passed"
    assert report["stages"]["heading_preview"] == "failed"
    assert report["errors"][0]["node_id"] == "reviewer-a3219ad348298092091f"
    assert report["errors"][0]["field_path"] == "chapters[0].children[1].title"
    with pytest.raises(ValueError, match="does not match canonical"):
        RefinedBreakdown(config).process_from_toc(tmp_path / "input.pdf", tmp_path, "Book")
    assert _snapshot(tmp_path) == before


def test_read_only_command_does_not_create_missing_output(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    _write(tmp_path / "config.yaml", {"title": "Unbuilt", "ocr": {"backend": "chandra"}})
    before = _snapshot(tmp_path)
    code, report = _cli(capsys)
    assert code == 1 and report["stages"]["inputs"] == "failed"
    assert report["stages"]["tree"] == "skipped"
    assert _snapshot(tmp_path) == before
