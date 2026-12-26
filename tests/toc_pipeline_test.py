import json
import zipfile
import xml.etree.ElementTree as ET

import pytest

from pdf2epub.build_epub import BuildEpubConfig, build_epub
from pdf2epub.refine.main import RefinedBreakdown
from pdf2epub.markdown_handoff import prepare_markdown_subagent
from pdf2epub.markdown_handoff_context import MarkdownHandoffRequest
from pdf2epub.toc_translation_workflow import (
    build_toc_heading_contexts,
    prepare_toc_translation_subagent,
    validate_toc_heading_bindings,
    validate_toc_translation_subagent,
)
from pdf2epub.toc_model import TOC_TREE_SCHEMA_VERSION
from tests.toc_review_test_support import install_toc_review_contract


@pytest.mark.parametrize("granularity", ["leaf", "top_level"])
def test_review_to_refine_to_translation_handoff_and_epub_roundtrip(tmp_path, granularity):
    output = tmp_path / "output"
    pages = output / "pages"
    pages.mkdir(parents=True)
    (output / "input.pdf").write_bytes(b"synthetic PDF bytes")
    page_texts = [
        "1. *Parent*\n\nParent body retained.\n",
        "## Child\n\nChild body retained.\n",
        "### Grandchild\n\nGrandchild body retained.\n",
    ]
    for index, text in enumerate(page_texts, 1):
        (pages / f"page_{index:03d}.md").write_text(text, encoding="utf-8")
    tree = {"schema_version": TOC_TREE_SCHEMA_VERSION, "chapters": [{
        "title": "1. Parent", "level": 1, "start_page": 1, "end_page": 3,
        "numbering_label": "1",
        "numbering_evidence": {"page": 1, "line": 1, "excerpt": "1. *Parent*"},
        "boundary_info": {"start_line": 1}, "children": [{
            "title": "Child", "level": 2, "start_page": 2, "end_page": 3,
            "boundary_info": {"start_line": 1}, "children": [{
                "title": "Grandchild", "level": 3, "start_page": 3, "end_page": 3,
                "boundary_info": {"start_line": 1},
            }],
        }],
    }]}
    (output / "toc_tree.json").write_text(json.dumps(tree), encoding="utf-8")
    install_toc_review_contract(output, pages)
    review = json.loads((output / "toc_structure_decisions.json").read_text(encoding="utf-8"))
    reviewed_tree = json.loads((output / "toc_tree.json").read_text(encoding="utf-8"))
    root_node_id = reviewed_tree["chapters"][0]["node_id"]
    next(record for record in review["candidate_decisions"] if record.get("node_id") == root_node_id).update(
        numbering_label="1", numbering_evidence={"page": 1, "line": 1, "excerpt": "1. *Parent*"}
    )
    (output / "toc_structure_decisions.json").write_text(json.dumps(review), encoding="utf-8")

    units = RefinedBreakdown(
        config={"refine": {"unit_granularity": granularity}}, max_tokens=8000
    ).process_from_toc(output / "input.pdf", output, "Synthetic Book")
    assert units
    progress = json.loads((output / "ocr_markdown" / "tree_progress.json").read_text(encoding="utf-8"))
    assert all(unit.get("node_id") for unit in progress["units"])
    source_dir = output / "ocr_markdown"
    toc_paths = prepare_toc_translation_subagent(output, "English", "Chinese")
    result = json.loads(toc_paths["template"].read_text(encoding="utf-8"))
    translated_titles = ["父章节", "子章节", "孙章节"]
    for entry, translated_title in zip(result["entries"], translated_titles):
        entry["translated"] = translated_title
    (output / "toc_translation_result.json").write_text(
        json.dumps(result, ensure_ascii=False), encoding="utf-8"
    )
    assert validate_toc_translation_subagent(output)["valid"]
    contexts = build_toc_heading_contexts(output, source_dir=source_dir)
    assert contexts
    markdown_dir = output / "translated"
    prepare_markdown_subagent(
        MarkdownHandoffRequest(
            output_dir=output,
            task="translate",
            source_dir=source_dir,
            target_dir=markdown_dir,
            source_language="English",
            target_language="Chinese",
            heading_contexts=contexts,
        )
    )
    validated_dir = markdown_dir / "validated"
    validated_dir.mkdir(parents=True)
    replacements = {"Parent": "父章节", "Child": "子章节", "Grandchild": "孙章节"}
    for unit in progress["units"]:
        filename = unit.get("file")
        if filename:
            text = (source_dir / filename).read_text(encoding="utf-8")
            for source_title, target_title in replacements.items():
                text = text.replace(f"# {source_title}\n", f"# {target_title}\n")
                text = text.replace(f"## {source_title}\n", f"## {target_title}\n")
                text = text.replace(f"### {source_title}\n", f"### {target_title}\n")
                if source_title == "Parent":
                    text = text.replace("1. *Parent*\n", "*父章节*\n")
            (validated_dir / filename).write_text(text, encoding="utf-8")
        for filename in unit.get("part_files", []):
            text = (source_dir / filename).read_text(encoding="utf-8")
            for source_title, target_title in replacements.items():
                text = text.replace(f"# {source_title}\n", f"# {target_title}\n")
                text = text.replace(f"## {source_title}\n", f"## {target_title}\n")
                text = text.replace(f"### {source_title}\n", f"### {target_title}\n")
                if source_title == "Parent":
                    text = text.replace("*Parent*\n", "*父章节*\n")
            (validated_dir / filename).write_text(text, encoding="utf-8")
    assert validate_toc_heading_bindings(output)["valid"]

    epub_path = build_epub(BuildEpubConfig(
        book_title="Synthetic Book", output_dir=output, markdown_dir=validated_dir,
        toc_tree_path=output / "toc_tree.json", translated=True,
        target_language="Chinese", config={"footnotes": {"mode": "disabled"}},
    ))
    assert epub_path.is_file()
    with zipfile.ZipFile(epub_path) as archive:
        names = archive.namelist()
        html_toc = ET.fromstring(archive.read("text/toc.html"))
        ncx_name = next(name for name in names if name.endswith("toc.ncx"))
        ncx = ET.fromstring(archive.read(ncx_name))
    html_toc_labels = [
        " ".join("".join(element.itertext()).split())
        for element in html_toc.iter() if element.tag.endswith("}a")
    ]
    rendered_dir = output / "epub_build" / "text"
    xhtml_names = list(rendered_dir.glob("*.html")) + list(rendered_dir.glob("*.xhtml"))
    rendered = "\n".join(path.read_text(encoding="utf-8") for path in xhtml_names)
    for body in ("Parent body retained.", "Child body retained.", "Grandchild body retained."):
        assert body in rendered
    assert "toc-" in rendered
    ns = {"n": "http://www.daisy.org/z3986/2005/ncx/"}
    root_points = ncx.findall("n:navMap/n:navPoint", ns)
    root_point = next(point for point in root_points if point.find("n:navLabel/n:text", ns).text != "目录")
    child_point = root_point.find("n:navPoint", ns)
    grandchild_point = child_point.find("n:navPoint", ns)
    points = [root_point, child_point, grandchild_point]
    labels = [node.find("n:navLabel/n:text", ns).text for node in points]
    assert labels == ["1 父章节", "子章节", "孙章节"]
    assert html_toc_labels == labels
    expected_levels = ["h1", "h2", "h3"]
    with zipfile.ZipFile(epub_path) as archive:
        for point, expected_level in zip(points, expected_levels):
            source = point.find("n:content", ns).attrib["src"].split("#", 1)
            target_file, fragment = source
            if target_file not in names:
                target_file = "text/" + target_file
            target_root = ET.fromstring(archive.read(target_file))
            target = next(element for element in target_root.iter() if element.attrib.get("id") == fragment)
            parents = {child: parent for parent in target_root.iter() for child in parent}
            while not target.tag.endswith(expected_level) and target in parents:
                target = parents[target]
            heading_text = " ".join("".join(target.itertext()).split())
            assert target.tag.endswith(expected_level)
            assert heading_text == point.find("n:navLabel/n:text", ns).text
    assert xhtml_names

    leaf_file = next((validated_dir / name for unit in progress["units"] for name in (unit.get("part_files") or [unit.get("file")]) if name and "孙章节" in (validated_dir / name).read_text(encoding="utf-8")), None)
    assert leaf_file is not None
    leaf_file.write_text("Only body retained; required heading removed.\n", encoding="utf-8")
    fallback_epub = build_epub(BuildEpubConfig(
        book_title="Synthetic Book", output_dir=output, markdown_dir=validated_dir,
        toc_tree_path=output / "toc_tree.json", translated=True,
        target_language="Chinese", config={"footnotes": {"mode": "disabled"}},
    ))
    assert fallback_epub.is_file()
    receipt = json.loads((output / "epub_build_receipt.json").read_text(encoding="utf-8"))
    assert receipt["builds"]["pdf-translated"]["navigation_warnings"]


def test_top_level_unit_granularity_keeps_children_as_navigation_nodes(tmp_path):
    from pdf2epub.toc_model import project_toc_ownership

    output = tmp_path / "output"
    pages = output / "pages"
    pages.mkdir(parents=True)
    (output / "input.pdf").write_bytes(b"synthetic PDF bytes")
    page_texts = [
        "1. *Parent*\n\nParent body retained.\n",
        "## Child\n\nChild body retained.\n",
        "### Grandchild\n\nGrandchild body retained.\n",
    ]
    for index, text in enumerate(page_texts, 1):
        (pages / f"page_{index:03d}.md").write_text(text, encoding="utf-8")
    tree = {"schema_version": TOC_TREE_SCHEMA_VERSION, "chapters": [{
        "title": "1. Parent", "level": 1, "start_page": 1, "end_page": 3,
        "numbering_label": "1",
        "numbering_evidence": {"page": 1, "line": 1, "excerpt": "1. *Parent*"},
        "boundary_info": {"start_line": 1}, "children": [{
            "title": "Child", "level": 2, "start_page": 2, "end_page": 3,
            "boundary_info": {"start_line": 1}, "children": [{
                "title": "Grandchild", "level": 3, "start_page": 3, "end_page": 3,
                "boundary_info": {"start_line": 1},
            }],
        }],
    }]}
    (output / "toc_tree.json").write_text(json.dumps(tree), encoding="utf-8")
    install_toc_review_contract(output, pages)
    review = json.loads((output / "toc_structure_decisions.json").read_text(encoding="utf-8"))
    reviewed_tree = json.loads((output / "toc_tree.json").read_text(encoding="utf-8"))
    root_node_id = reviewed_tree["chapters"][0]["node_id"]
    next(record for record in review["candidate_decisions"] if record.get("node_id") == root_node_id).update(
        numbering_label="1", numbering_evidence={"page": 1, "line": 1, "excerpt": "1. *Parent*"}
    )
    (output / "toc_structure_decisions.json").write_text(json.dumps(review), encoding="utf-8")

    RefinedBreakdown(
        config={"refine": {"unit_granularity": "top_level"}}, max_tokens=8000
    ).process_from_toc(output / "input.pdf", output, "Synthetic Book")

    progress = json.loads(
        (output / "ocr_markdown" / "tree_progress.json").read_text(encoding="utf-8")
    )
    assert len(progress["units"]) == 1
    unit = progress["units"][0]
    assert unit["index_path"] == [1]
    source = (output / "ocr_markdown" / unit["file"]).read_text(encoding="utf-8")
    assert "Child" in source and "Grandchild" in source

    reviewed_tree = json.loads((output / "toc_tree.json").read_text(encoding="utf-8"))
    assert len(reviewed_tree["chapters"][0]["children"]) == 1
    projection = project_toc_ownership(
        reviewed_tree["chapters"], progress, {unit["file"]: source}
    )
    assert {heading["node_id"] for heading in projection[unit["file"]]["headings"]} >= {
        reviewed_tree["chapters"][0]["node_id"],
        reviewed_tree["chapters"][0]["children"][0]["node_id"],
        reviewed_tree["chapters"][0]["children"][0]["children"][0]["node_id"],
    }
