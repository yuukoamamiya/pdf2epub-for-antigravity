"""Pre-apply boundary mapping must use the same current text and scopes as EPUB."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from pdf2epub.refine.footnote_boundary_preflight import preflight_boundary_links
from pdf2epub.refine.footnote_source import unit_records
from pdf2epub.refine.footnote_validation import _preflight_footnote_apply


def _book(root):
    source = root / "ocr_markdown"
    source.mkdir()
    toc = {"chapters": [{"title": "Parent", "level": 1, "children": [
        {"title": str(index), "level": 2, "children": []} for index in (1, 2)
    ]}]}
    (root / "toc_tree.json").write_text(json.dumps(toc), encoding="utf-8")
    (source / "tree_progress.json").write_text(json.dumps({"units": [
        {"file": f"chapter_1.{n}.md", "index_path": [1, n], "page_range": [n, n]}
        for n in (1, 2)
    ]}), encoding="utf-8")
    for n, text in [(1, "Body [^197n35]."), (2, "No note.")]:
        (source / f"chapter_1.{n}.md").write_text(text, encoding="utf-8")
    (root / "footnote_boundary_bindings.json").write_text(json.dumps({"bindings": [{
        "key": "35", "reference_file": "chapter_1.1.md", "reference_occurrence_in_file": 1,
        "definition_file": "chapter_1.2.md", "definition_occurrence_in_file": 1,
    }]}), encoding="utf-8")
    return toc


def test_validation_preflight_blocks_dangling_binding_without_writing_output(tmp_path: Path):
    _book(tmp_path)
    before = {p: p.read_bytes() for p in tmp_path.rglob("*") if p.is_file()}
    diagnostics = []
    errors, _, _ = _preflight_footnote_apply(
        tmp_path, {"footnote_mode": "footnotes", "pages": []}, [], boundary_diagnostics=diagnostics,
    )
    assert "file=chapter_1.1.md key=35 occurrence=1 expected=chapter_1.2.md" in errors[0]
    assert diagnostics[0]["status"] == "missing_definition"
    assert {p: p.read_bytes() for p in tmp_path.rglob("*") if p.is_file()} == before


@pytest.mark.parametrize(("first", "second", "status", "blocked"), [
    ("Body [^35].", "Local [^35].\n\n[^35]: Note.", "active", False),
    ("No ref.", "Local [^35].\n\n[^35]: Note.", "removed_reference", False),
    ("Body [^35].\n\n[^35]: Here.", "Nothing.", "local_definition", False),
    ("Body [^35].", "Local [^35] [^35].\n\n[^35]: One.\n\n[^35]: Two.", "ambiguous_definition", True),
])
def test_current_transformed_text_determines_binding(tmp_path, first, second, status, blocked):
    toc = _book(tmp_path)
    texts = {"chapter_1.1.md": first, "chapter_1.2.md": second}
    errors, links = preflight_boundary_links(tmp_path, texts, unit_records(tmp_path), toc)
    assert bool(errors) == blocked
    assert links[0]["status"] == status
    assert preflight_boundary_links(tmp_path, texts, unit_records(tmp_path), None) == ([], [])
