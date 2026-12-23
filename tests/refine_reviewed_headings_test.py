"""Regression tests for source positions shared by parent and child headings."""

import json

import pytest

from pdf2epub.build_epub import BuildEpubConfig, build_epub
from pdf2epub.refine.heading_ranges import heading_label_matches, heading_range_errors, source_range_matches_title
from pdf2epub.refine.main import RefinedBreakdown
from pdf2epub.refine.page_merger import PageMerger
from pdf2epub.refine.subagent_workflow import validate_toc_tree_data
from pdf2epub.refine.toc_structure_review import (
    build_structure_review,
    create_structure_review_snapshot,
    validate_structure_review,
)
from pdf2epub.refine.toc_tree import dict_list_to_toc_tree


def _shared_tree(root, *, midpage=False, container=False):
    pages = root / "pages"
    pages.mkdir()
    lines = ["# Previous", "Previous body."] if midpage else []
    start = len(lines) + 1
    lines.extend(["# Reader’s", "## *Guide*[^1]", "Child body.", "", "[^1]: Note."])
    (pages / "page_001.md").write_text("\n".join(lines), encoding="utf-8")
    outline = root / "outline_toc_draft.json"
    outline.write_text(json.dumps({"chapters": [{"start_page": 1, "title": "Part A"}] if container else []}))
    if not container:
        (pages / "page_001.ocr.json").write_text(json.dumps({
            "page_number": 1, "coordinate_system": "normalized",
            "blocks": [{"text": "Part A", "label": "Section-Header", "bbox": [0.1, 0.1, 0.8, 0.15]}],
        }))
    manifest = build_structure_review(root, pages, "ocr", outline, root / "input.pdf")
    inventory = json.loads((root / "toc_heading_candidates.json").read_text(encoding="utf-8"))
    rows = inventory["candidates"]
    text_ids = {r["line"]: r["candidate_id"] for r in rows if r["kind"] == "text_line"}
    parent = next(r for r in rows if r["kind"] in {"pdf_outline", "layout_region"})
    parent_id = parent["candidate_id"]
    child_id = text_ids[start]
    parent_decision = {
        "candidate_id": parent_id, "node_id": parent_id, "disposition": "toc_node",
        "binding_mode": "container_only" if container else "visible", "reason": "Reviewed page and outline.",
    }
    boundary = {"start_line": start}
    if not container:
        parent_decision["evidence"] = {k: parent[k] for k in ("kind", "page", "source", "bbox", "block")}
        parent_decision["evidence"]["start_line"] = start
        boundary.update(heading_action="insert", heading_evidence_id=parent_id,
                        heading_checked_range={"start_line": start, "end_line": start + 2})
    decisions = [parent_decision]
    for line, cid in text_ids.items():
        decisions.append({"candidate_id": cid, "disposition": "toc_node",
                          "node_id": child_id if line >= start else cid})
    (root / "toc_structure_decisions.json").write_text(json.dumps({
        "schema_version": 2, "source_fingerprint": manifest["source_fingerprint"],
        "candidate_inventory_sha256": inventory["inventory_sha256"], "candidate_decisions": decisions,
        "page_coverage": [{"page": 1, "reviewed": True, "evidence": ["page_text"]}],
    }))
    (root / "refine_subagent_manifest.json").write_text(json.dumps({"structure_review": manifest}))
    chapters = []
    if midpage:
        chapters.append({
            "node_id": text_ids[1], "title": "Previous", "start_page": 1, "end_page": 1, "level": 1,
            "boundary_info": {"start_line": 1, "heading_action": "bind", "heading_end_line": 2},
        })
    chapters.append({
        "node_id": parent_id, "title": "Part A", "start_page": 1, "end_page": 1, "level": 1,
        "binding_mode": parent_decision["binding_mode"], "boundary_info": boundary,
        "children": [{
            "node_id": child_id, "title": "Reader's Guide", "start_page": 1, "end_page": 1, "level": 2,
            "boundary_info": {"start_line": start, "heading_action": "bind", "heading_end_line": start + 2},
        }],
    })
    tree = {"schema_version": 2, "chapters": chapters}
    (root / "toc_tree.json").write_text(json.dumps(tree), encoding="utf-8")
    return tree


@pytest.mark.parametrize("granularity", ["leaf", "top_level"])
@pytest.mark.parametrize("midpage,container", [(False, False), (True, False), (False, True)])
def test_shared_start_survives_review_refine_resume_and_epub(tmp_path, granularity, midpage, container):
    tree = _shared_tree(tmp_path, midpage=midpage, container=container)
    parent = tree["chapters"][-1]
    child = parent["children"][0]
    merger = PageMerger()
    merger.set_toc_nodes(dict_list_to_toc_tree(tree["chapters"]))
    lines = (tmp_path / "pages/page_001.md").read_text(encoding="utf-8").splitlines()
    rendered, positions, boundaries = merger._materialize_reviewed_headings(1, lines)
    start = child["boundary_info"]["start_line"]
    assert positions[start] == positions[start + 1]
    assert rendered[positions[start]] == "## Reader’s *Guide*[^1]"
    assert rendered[boundaries[start]] == ("## Reader’s *Guide*[^1]" if container else "# Part A")

    refiner = RefinedBreakdown(config={"refine": {"unit_granularity": granularity}})
    pdf = tmp_path / "input.pdf"
    units = refiner.process_from_toc(pdf, tmp_path, "Book")
    assert len(units) == 1 + int(midpage)
    source = tmp_path / "ocr_markdown"
    parts = {file.name: file.read_text(encoding="utf-8") for file in source.glob("*.md")}
    if midpage:
        assert parts["chapter_1.md"].rstrip() == "# Previous\n\nPrevious body."
    unit = units[-1]["unit_id"]
    content = parts[f"{unit}.md"]
    assert content.count("Child body.") == 1
    assert "Previous body." not in content
    assert content.count("## Reader’s *Guide*[^1]") == 1
    assert content.count("# Part A") == int(not container)
    if not container:
        assert content.index("# Part A") < content.index("## Reader’s")
    refiner.process_from_toc(pdf, tmp_path, "Book", resume=True)
    assert parts == {file.name: file.read_text(encoding="utf-8") for file in source.glob("*.md")}
    polished = tmp_path / "polished_markdown"
    polished.mkdir()
    for name, value in parts.items():
        (polished / name).write_text(value, encoding="utf-8")
    build_epub(BuildEpubConfig(
        book_title="Book", output_dir=tmp_path, markdown_dir=polished,
        toc_tree_path=tmp_path / "toc_tree.json", cover_image=tmp_path / "no-cover.jpg",
        config={"footnotes": {"mode": "footnotes"}},
    ))
    html = tmp_path / "epub_build/text"
    body = (html / f"{unit}.html").read_text(encoding="utf-8")
    nav = (html / "toc.html").read_text(encoding="utf-8")
    assert 'class="footnote-ref"' in body
    for node in ([child] if container else [parent, child]):
        assert f'id="toc-{node["node_id"]}"' in body
        assert f'{unit}.html#toc-{node["node_id"]}' in nav


@pytest.mark.parametrize("fault", ["two_binds", "two_inserts", "unrelated", "inside", "missing_evidence"])
def test_shared_anchor_blocks_conflicts(tmp_path, fault):
    tree = _shared_tree(tmp_path)
    parent = tree["chapters"][0]
    child = parent["children"][0]
    if fault == "two_binds":
        parent["boundary_info"] = dict(child["boundary_info"])
    elif fault == "two_inserts":
        child["boundary_info"] = dict(parent["boundary_info"], heading_evidence_id=child["node_id"])
    elif fault == "unrelated":
        tree["chapters"].append(parent.pop("children")[0])
    elif fault == "inside":
        parent["boundary_info"]["start_line"] = 2
    else:
        del parent["boundary_info"]["heading_evidence_id"]
    if fault != "unrelated":
        assert validate_toc_tree_data(tree, 1)
    errors = heading_range_errors([parent, child])
    assert parent["node_id"] in errors[0] and child["node_id"] in errors[0] and "page 1" in errors[0]
    snapshot = create_structure_review_snapshot(
        tmp_path, tmp_path / "pages", "ocr", tmp_path / "outline_toc_draft.json", tmp_path / "input.pdf"
    )
    assert any("overlap" in err for err in validate_structure_review(tmp_path, tree, expected_snapshot=snapshot))
    merger = PageMerger()
    merger.set_toc_nodes(dict_list_to_toc_tree(tree["chapters"]))
    with pytest.raises(ValueError, match="overlap"):

        merger._materialize_reviewed_headings(1, ["# Reader’s", "## *Guide*[^1]"])


def test_quote_equivalence_preserves_case_numbering_and_literal_prefix():
    assert source_range_matches_title(["# Reader’s", "## “Guide” today"], 1, 3, """Reader's "Guide" today""")
    assert heading_label_matches("2. Readerʼs guide", "Reader's guide", "2.")
    assert not heading_label_matches("3. Reader’s guide", "Reader's guide", "2.")
    assert not heading_label_matches("Reader’s Guide", "Reader's guide")
    assert not heading_label_matches("Reading guide", "Reader's guide")
    node = {"title": "Reader's guide", "node_id": "text", "start_page": 1, "end_page": 1, "level": 1,
            "boundary_info": {"start_line": 1, "heading_action": "bind", "heading_end_line": 2,
                              "heading_prefix": "Reader’s guide"}}
    merger = PageMerger()
    merger.set_toc_nodes(dict_list_to_toc_tree([node]))
    rendered, _, _ = merger._materialize_reviewed_headings(1, ["Reader’s guide Text."])
    assert rendered == ["# Reader’s guide", "", "Text."]
    with pytest.raises(ValueError, match="does not match source line"):
        merger._materialize_reviewed_headings(1, ["Reader's guide Text."])
