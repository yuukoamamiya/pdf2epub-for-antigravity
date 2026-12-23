import json
import re
from pathlib import Path

import pytest

from pdf2epub.build_epub import BuildEpubConfig, build_epub
from pdf2epub.toc_model import TOC_TREE_SCHEMA_VERSION


def _write_tree(output: Path, entries: list[dict]) -> Path:
    toc = output / "toc_tree.json"
    toc.write_text(json.dumps({
        "schema_version": TOC_TREE_SCHEMA_VERSION,
        "book_title": "Scope Test",
        "chapters": entries,
    }), encoding="utf-8")
    return toc


def _unit(unit_id: str, file_path: Path, *, entry_type: str | None = None) -> dict:
    entry = {
        "node_id": unit_id,
        "unit_id": unit_id,
        "title": unit_id,
        "level": 1,
        "binding_mode": "container_only",
        "file_path": file_path.name,
        "part_files": [file_path.name],
        "children": [],
    }
    if entry_type:
        entry["type"] = entry_type
    return entry


def _build(tmp_path: Path, *, broken: bool = False) -> tuple[Path, Path]:
    output = tmp_path / "output"
    markdown = output / "polished_markdown"
    source = output / "ocr_markdown"
    markdown.mkdir(parents=True)
    source.mkdir()
    first = markdown / "chapter_1.md"
    second = markdown / "chapter_2.md"
    notes = markdown / "chapter_3.md"
    first_text = "First [^1]. Again [^1].\n\n[^1]: Article A.\n"
    second_text = "Missing [^3].\n" if broken else "Central [^2].\n"
    notes_text = "[^2]: Central note.\n"
    for directory in (markdown, source):
        (directory / first.name).write_text(first_text, encoding="utf-8")
        (directory / second.name).write_text(second_text, encoding="utf-8")
        (directory / notes.name).write_text(notes_text, encoding="utf-8")
    (source / "tree_progress.json").write_text(json.dumps({"units": [
        {"node_id": f"chapter_{i}", "index_path": [i], "file": f"chapter_{i}.md"}
        for i in (1, 2, 3)
    ]}), encoding="utf-8")
    toc = _write_tree(output, [
        _unit("chapter_1", first),
        _unit("chapter_2", second),
        _unit("chapter_3", notes, entry_type="notes"),
    ])
    return output, toc


def test_build_links_local_repeated_refs_and_cross_file_central_note(tmp_path: Path) -> None:
    output, toc = _build(tmp_path)
    epub = build_epub(BuildEpubConfig(
        book_title="Scope Test", output_dir=output,
        markdown_dir=output / "polished_markdown", toc_tree_path=toc,
        cover_image=output / "no-cover.jpg",
        config={"footnotes": {"mode": "footnotes"}},
    ))

    assert epub.is_file()
    rendered = output / "epub_build" / "text"
    chapter1 = (rendered / "chapter_1.html").read_text(encoding="utf-8")
    chapter2 = (rendered / "chapter_2.html").read_text(encoding="utf-8")
    notes = (rendered / "chapter_3.html").read_text(encoding="utf-8")
    assert 'href="chapter_1.html#fn-1-1"' in chapter1
    assert chapter1.count('href="chapter_1.html#fn-1-1"') >= 2
    assert 'href="chapter_3.html#fn-2-1"' in chapter2
    assert 'href="chapter_2.html#fnref-chapter_2-2"' in notes


def test_build_blocks_missing_footnote_even_in_mixed_footnotes_mode(tmp_path: Path) -> None:
    output, toc = _build(tmp_path, broken=True)
    with pytest.raises(ValueError, match="Footnote graph contains unlinked references"):
        build_epub(BuildEpubConfig(
            book_title="Scope Test", output_dir=output,
            markdown_dir=output / "polished_markdown", toc_tree_path=toc,
            cover_image=output / "no-cover.jpg",
            config={"footnotes": {"mode": "footnotes"}},
        ))


def test_build_blocks_when_renderer_drops_all_confirmed_footnote_links(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import pdf2epub.build_epub as build_module

    output, toc = _build(tmp_path)
    original = build_module.markdown_to_html

    def drop_footnote_links(*args, **kwargs):
        rendered = original(*args, **kwargs)
        return re.sub(
            r'<sup\b[^>]*id="fnref-[^"]*"[^>]*>.*?</sup>',
            lambda match: "<sup>" + re.sub(r"<[^>]+>", "", match.group(0)) + "</sup>",
            rendered,
            flags=re.IGNORECASE | re.DOTALL,
        )

    monkeypatch.setattr(build_module, "markdown_to_html", drop_footnote_links)
    with pytest.raises(ValueError, match="Invalid generated footnote graph.*expected reference"):
        build_epub(BuildEpubConfig(
            book_title="Scope Test", output_dir=output,
            markdown_dir=output / "polished_markdown", toc_tree_path=toc,
            cover_image=output / "no-cover.jpg",
            config={"footnotes": {"mode": "footnotes"}},
        ))


def test_build_requires_review_for_legacy_superscript_note_pair(tmp_path: Path) -> None:
    output = tmp_path / "output"
    markdown = output / "polished_markdown"
    source = output / "ocr_markdown"
    markdown.mkdir(parents=True)
    source.mkdir()
    chapter = markdown / "chapter_1.md"
    content = "Body<sup>4</sup>.\n\n---\n\n4) Confirmed page-note text.\n"
    chapter.write_text(content, encoding="utf-8")
    (source / chapter.name).write_text(content, encoding="utf-8")
    (source / "tree_progress.json").write_text(json.dumps({"units": [{
        "node_id": "chapter_1", "index_path": [1], "file": chapter.name,
    }]}), encoding="utf-8")
    toc = _write_tree(output, [_unit("chapter_1", chapter)])

    with pytest.raises(ValueError, match="Unprocessed legacy footnote markers require review"):
        build_epub(BuildEpubConfig(
            book_title="Scope Test", output_dir=output, markdown_dir=markdown,
            toc_tree_path=toc, cover_image=output / "no-cover.jpg",
            config={"footnotes": {"mode": "footnotes"}},
        ))


def test_build_ignores_literal_code_marker_but_counts_real_same_key_reference(
    tmp_path: Path,
) -> None:
    output = tmp_path / "output"
    markdown = output / "polished_markdown"
    source = output / "ocr_markdown"
    markdown.mkdir(parents=True)
    source.mkdir()
    chapter = markdown / "chapter_1.md"
    content = (
        "Code example `[^literal]` and fenced block:\n\n"
        "```md\n[^literal]\n```\n\n"
        "Real [^literal].\n\n[^literal]: Real note.\n"
    )
    chapter.write_text(content, encoding="utf-8")
    (source / chapter.name).write_text(content, encoding="utf-8")
    (source / "tree_progress.json").write_text(json.dumps({"units": [{
        "node_id": "chapter_1", "index_path": [1], "file": chapter.name,
    }]}), encoding="utf-8")
    toc = _write_tree(output, [_unit("chapter_1", chapter)])

    epub = build_epub(BuildEpubConfig(
        book_title="Scope Test", output_dir=output, markdown_dir=markdown,
        toc_tree_path=toc, cover_image=output / "no-cover.jpg",
        config={"footnotes": {"mode": "footnotes"}},
    ))

    assert epub.is_file()
    rendered = (output / "epub_build" / "text" / "chapter_1.html").read_text(encoding="utf-8")
    assert rendered.count('class="footnote-ref"') == 1


def test_build_preserves_inline_and_fenced_code_inside_real_footnote(tmp_path: Path) -> None:
    output = tmp_path / "output"
    markdown = output / "polished_markdown"
    source = output / "ocr_markdown"
    markdown.mkdir(parents=True)
    source.mkdir()
    chapter = markdown / "chapter_1.md"
    content = (
        "Real [^1].\n\n"
        "```markdown\n[^fake]: Fake definition.\n```\n\n"
        "[^1]: Use `private_token` literally.\n"
        "    ```text\n"
        "    fenced_note_token\n"
        "    ```\n"
    )
    chapter.write_text(content, encoding="utf-8")
    (source / chapter.name).write_text(content, encoding="utf-8")
    (source / "tree_progress.json").write_text(json.dumps({"units": [{
        "node_id": "chapter_1", "index_path": [1], "file": chapter.name,
    }]}), encoding="utf-8")
    toc = _write_tree(output, [_unit("chapter_1", chapter)])

    epub = build_epub(BuildEpubConfig(
        book_title="Scope Test", output_dir=output, markdown_dir=markdown,
        toc_tree_path=toc, cover_image=output / "no-cover.jpg",
        config={"footnotes": {"mode": "footnotes"}},
    ))

    assert epub.is_file()
    rendered = (output / "epub_build" / "text" / "chapter_1.html").read_text(encoding="utf-8")
    assert "private_token" in rendered
    assert "fenced_note_token" in rendered
    assert 'id="fn-1"' in rendered
    assert 'id="fn-fake"' not in rendered


def test_build_projects_expected_reference_after_carryover_relocation(
    tmp_path: Path,
) -> None:
    output = tmp_path / "output"
    markdown = output / "polished_markdown"
    source = output / "ocr_markdown"
    markdown.mkdir(parents=True)
    source.mkdir()
    first = markdown / "chapter_1.md"
    second = markdown / "chapter_2.md"
    first_text = "# First\n\nPrevious unit text.\n"
    second_text = "Carry-over [^1].\n\n# Second\n\nCurrent unit text.\n\n[^1]: Carry-over note.\n"
    for path, content in ((first, first_text), (second, second_text)):
        path.write_text(content, encoding="utf-8")
        (source / path.name).write_text(content, encoding="utf-8")
    (source / "tree_progress.json").write_text(json.dumps({"units": [
        {"node_id": "chapter_1", "index_path": [1], "file": first.name},
        {"node_id": "chapter_2", "index_path": [2], "file": second.name},
    ]}), encoding="utf-8")
    toc = _write_tree(output, [_unit("chapter_1", first), _unit("chapter_2", second)])

    epub = build_epub(BuildEpubConfig(
        book_title="Scope Test", output_dir=output, markdown_dir=markdown,
        toc_tree_path=toc, cover_image=output / "no-cover.jpg",
        config={"footnotes": {"mode": "footnotes"}},
    ))

    assert epub.is_file()


def test_build_blocks_markdown_footnote_reference_without_any_definition(tmp_path: Path) -> None:
    output = tmp_path / "output"
    markdown = output / "polished_markdown"
    source = output / "ocr_markdown"
    markdown.mkdir(parents=True)
    source.mkdir()
    chapter = markdown / "chapter_1.md"
    chapter.write_text("Explicit missing [^missing].\n", encoding="utf-8")
    (source / chapter.name).write_text(chapter.read_text(encoding="utf-8"), encoding="utf-8")
    (source / "tree_progress.json").write_text(json.dumps({"units": [{
        "node_id": "chapter_1", "index_path": [1], "file": chapter.name,
    }]}), encoding="utf-8")
    toc = _write_tree(output, [_unit("chapter_1", chapter)])

    with pytest.raises(ValueError, match="Footnote graph contains unlinked references"):
        build_epub(BuildEpubConfig(
            book_title="Scope Test", output_dir=output, markdown_dir=markdown,
            toc_tree_path=toc, cover_image=output / "no-cover.jpg",
            config={"footnotes": {"mode": "footnotes"}},
        ))


def test_build_blocks_excess_local_references(tmp_path: Path) -> None:
    output = tmp_path / "output"
    markdown = output / "polished_markdown"
    source = output / "ocr_markdown"
    markdown.mkdir(parents=True)
    source.mkdir()
    chapter = markdown / "chapter_1.md"
    content = "One [^1]. Two [^1]. Three [^1].\n\n[^1]: First.\n\n[^1]: Second.\n"
    chapter.write_text(content, encoding="utf-8")
    (source / chapter.name).write_text(content, encoding="utf-8")
    (source / "tree_progress.json").write_text(json.dumps({"units": [{
        "node_id": "chapter_1", "index_path": [1], "file": chapter.name,
    }]}), encoding="utf-8")
    toc = _write_tree(output, [_unit("chapter_1", chapter)])

    with pytest.raises(ValueError, match="Footnote graph contains unlinked references"):
        build_epub(BuildEpubConfig(
            book_title="Scope Test", output_dir=output, markdown_dir=markdown,
            toc_tree_path=toc, cover_image=output / "no-cover.jpg",
            config={"footnotes": {"mode": "footnotes"}},
        ))


@pytest.mark.parametrize("global_notes", [False, True], ids=["local", "global"])
@pytest.mark.parametrize("citation", ["[^35]", "[^197n35]", ""], ids=["plain", "page-note", "removed"])
def test_build_resolves_dotted_active_boundary_binding_and_ignores_stale(
    tmp_path: Path, citation: str, global_notes: bool,
) -> None:
    output = tmp_path / "output"
    markdown = output / "polished_markdown"
    source = output / "ocr_markdown"
    markdown.mkdir(parents=True)
    source.mkdir()
    sec1 = markdown / "chapter_1.1.md"
    sec2 = markdown / "chapter_1.2.md"
    sec1_text = f"Moved local [^34]. Shared cross-section {citation}.\n\n[^34]: Local note 34.\n"
    sec2_text = "Also cites [^35]. Again [^35].\n\n[^35]: Shared note 35.\n"
    for path, content in ((sec1, sec1_text), (sec2, sec2_text)):
        path.write_text(content, encoding="utf-8")
        (source / path.name).write_text(content, encoding="utf-8")
    units = [
        {"node_id": "chapter_1.1", "index_path": [1, 1], "file": sec1.name},
        {"node_id": "chapter_1.2", "index_path": [1, 2], "file": sec2.name},
    ]
    (output / "footnote_boundary_bindings.json").write_text(json.dumps({
        "schema_version": 1,
        "bindings": [
            {
                "key": "34",
                "reference_file": "chapter_1.1.md",
                "reference_line": 1,
                "reference_occurrence_in_file": 1,
                "definition_file": "chapter_1.2.md",
                "definition_line": 1,
                "definition_occurrence_in_file": 1,
            },
            {
                "key": "35",
                "reference_file": "chapter_1.1.md",
                "reference_line": 8,
                "reference_occurrence_in_file": 1,
                "definition_file": "chapter_1.2.md",
                "definition_line": 9,
                "definition_occurrence_in_file": 1,
            },
        ],
    }), encoding="utf-8")
    entries = [{
        "node_id": "chapter_1",
        "unit_id": "chapter_1",
        "title": "Chapter 1",
        "level": 1,
        "binding_mode": "container_only",
        "children": [
            {
                "node_id": "chapter_1.1",
                "unit_id": "chapter_1.1",
                "title": "Section 1",
                "level": 2,
                "binding_mode": "container_only",
                "file_path": sec1.name,
                "part_files": [sec1.name],
                "children": [],
            },
            {
                "node_id": "chapter_1.2",
                "unit_id": "chapter_1.2",
                "title": "Section 2",
                "level": 2,
                "binding_mode": "container_only",
                "file_path": sec2.name,
                "part_files": [sec2.name],
                "children": [],
            },
        ],
    }]
    if global_notes:
        notes = markdown / "chapter_2.md"
        for directory in (markdown, source):
            (directory / notes.name).write_text("Notes section.", encoding="utf-8")
        entries.append(_unit("chapter_2", notes, entry_type="notes"))
        units.append({"node_id": "chapter_2", "index_path": [2], "file": notes.name})
    (source / "tree_progress.json").write_text(json.dumps({"units": units}), encoding="utf-8")
    toc = _write_tree(output, entries)

    epub = build_epub(BuildEpubConfig(
        book_title="Scope Test", output_dir=output, markdown_dir=markdown,
        toc_tree_path=toc, cover_image=output / "no-cover.jpg",
        config={"footnotes": {"mode": "footnotes"}},
    ))

    assert epub.is_file()
    rendered = output / "epub_build" / "text"
    ch1 = (rendered / "chapter_1.1.html").read_text(encoding="utf-8")
    ch2 = (rendered / "chapter_1.2.html").read_text(encoding="utf-8")
    suffix = "-1" if global_notes else ""
    assert f'href="chapter_1.1.html#fn-34{suffix}"' in ch1
    target = f'href="chapter_1.2.html#fn-35{suffix}"'
    assert ch1.count(target) == int(bool(citation))
    assert ch2.count(target) == 2
    assert ch2.count('href="chapter_1.1.html#fnref-chapter_1.1-35"') == int(bool(citation))
    assert ch2.count('href="chapter_1.2.html#fnref-chapter_1.2-35"') == 1
    assert ch2.count('href="chapter_1.2.html#fnref-chapter_1.2-35-2"') == 1


@pytest.mark.parametrize(
    ("reference_occurrence", "extra_definition"),
    [(2, ""), (1, "\n[^35]: Another note.\n")],
    ids=["missing-reference-occurrence", "ambiguous-definition"],
)
def test_stale_boundary_cannot_authorize_a_cross_chapter_link(
    tmp_path: Path, reference_occurrence: int, extra_definition: str,
) -> None:
    output = tmp_path / "output"
    markdown = output / "polished_markdown"
    source = output / "ocr_markdown"
    markdown.mkdir(parents=True)
    source.mkdir()
    first = markdown / "chapter_1.md"
    second = markdown / "chapter_2.md"
    for directory in (markdown, source):
        (directory / first.name).write_text("Only once [^35].\n", encoding="utf-8")
        (directory / second.name).write_text(
            "Local [^35].\n\n[^35]: Note.\n" + extra_definition, encoding="utf-8",
        )
    (source / "tree_progress.json").write_text(json.dumps({"units": [
        {"node_id": path.stem, "index_path": [index], "file": path.name}
        for index, path in enumerate((first, second), 1)
    ]}), encoding="utf-8")
    (output / "footnote_boundary_bindings.json").write_text(json.dumps({
        "schema_version": 1,
        "bindings": [{
            "key": "35",
            "reference_file": first.name,
            "reference_occurrence_in_file": reference_occurrence,
            "definition_file": second.name,
            "definition_occurrence_in_file": 1,
        }],
    }), encoding="utf-8")
    toc = _write_tree(output, [_unit(path.stem, path) for path in (first, second)])

    with pytest.raises(ValueError, match="1 expected reference.*missing or unlinked"):
        build_epub(BuildEpubConfig(
            book_title="Scope Test", output_dir=output, markdown_dir=markdown,
            toc_tree_path=toc, cover_image=output / "no-cover.jpg",
            config={"footnotes": {"mode": "footnotes"}},
        ))
    rendered = (output / "epub_build" / "text" / "chapter_2.html").read_text(encoding="utf-8")
    assert "fnref-chapter_1-35" not in rendered
