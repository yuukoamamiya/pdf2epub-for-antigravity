from __future__ import annotations

import zipfile
from io import BytesIO
import json
from pathlib import Path

import pytest

from pdf2epub.html_translation.epub_parser import EPUBParser
from pdf2epub.html_translation.builder import HTMLEpubPipeline, _package_relative_href
from pdf2epub.html_translation.novel_extractor import NovelExtractor


def _write_epub(
    path: Path,
    *,
    href: str,
    members: dict[str, bytes] | None = None,
    manifest_extra: str = "",
) -> None:
    opf = f'''<?xml version="1.0" encoding="UTF-8"?>
<package xmlns="http://www.idpf.org/2007/opf"
         xmlns:dc="http://purl.org/dc/elements/1.1/" version="3.0">
  <metadata><dc:title>Path fixture</dc:title><dc:language>en</dc:language></metadata>
  <manifest><item id="chapter" href="{href}" media-type="application/xhtml+xml"/>{manifest_extra}</manifest>
  <spine><itemref idref="chapter"/></spine>
</package>'''.encode()
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr(
            "META-INF/container.xml",
            b'''<container xmlns="urn:oasis:names:tc:opendocument:xmlns:container">
<rootfiles><rootfile full-path="OEBPS/content.opf"/></rootfiles></container>''',
        )
        archive.writestr("OEBPS/content.opf", opf)
        for name, content in (members or {}).items():
            archive.writestr(name, content)


def test_manifest_uri_encoded_space_resolves_to_zip_member(tmp_path: Path) -> None:
    epub = tmp_path / "encoded.epub"
    body = b"<html><body><p>Chapter body</p></body></html>"
    _write_epub(epub, href="Text/chapter%201.xhtml", members={"OEBPS/Text/chapter 1.xhtml": body})

    parser = EPUBParser(str(epub))
    try:
        assert parser.spine[0]["href"] == "Text/chapter%201.xhtml"
        assert parser.spine[0]["full_href"] == "OEBPS/Text/chapter 1.xhtml"
        assert parser.get_raw_content(parser.spine[0]["href"]) == body
    finally:
        parser._zf.close()


def test_uri_escape_is_decoded_once_for_literal_percent_filename(tmp_path: Path) -> None:
    epub = tmp_path / "literal-percent.epub"
    body = b"<html><body><p>Literal percent path</p></body></html>"
    _write_epub(
        epub,
        href="Text/literal%2520.xhtml",
        members={"OEBPS/Text/literal%20.xhtml": body},
    )
    parser = EPUBParser(str(epub))
    try:
        assert parser.spine[0]["full_href"] == "OEBPS/Text/literal%20.xhtml"
        assert parser.get_raw_content(parser.spine[0]["href"]) == body
    finally:
        parser._zf.close()


def test_parser_repeated_member_read_does_not_consume_archive_budget_twice(
    tmp_path: Path,
) -> None:
    from pdf2epub.html_translation.archive_limits import EPUBArchiveLimits

    epub = tmp_path / "repeated-read.epub"
    body = b"<html><body>same member</body></html>"
    _write_epub(epub, href="Text/chapter.xhtml", members={"OEBPS/Text/chapter.xhtml": body})
    with zipfile.ZipFile(epub) as archive:
        total_size = sum(info.file_size for info in archive.infolist())
    parser = EPUBParser(str(epub), limits=EPUBArchiveLimits(max_total_bytes=total_size))
    try:
        assert parser.get_raw_content("Text/chapter.xhtml") == body
        assert parser.get_raw_content("Text/chapter.xhtml") == body
    finally:
        parser._zf.close()


def test_parser_member_read_enforces_actual_stream_size(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from pdf2epub.html_translation.archive_limits import EPUBArchiveLimitError, EPUBArchiveLimits

    epub = tmp_path / "lying-size.epub"
    _write_epub(
        epub,
        href="Text/chapter.xhtml",
        members={"OEBPS/Text/chapter.xhtml": b"x"},
    )
    with zipfile.ZipFile(epub) as archive:
        max_declared_member = max(info.file_size for info in archive.infolist())
    original_open = zipfile.ZipFile.open

    def oversized_stream(self, name, *args, **kwargs):
        if isinstance(name, zipfile.ZipInfo) and name.filename == "OEBPS/Text/chapter.xhtml":
            return BytesIO(b"x" * (max_declared_member + 1))
        return original_open(self, name, *args, **kwargs)

    monkeypatch.setattr(zipfile.ZipFile, "open", oversized_stream)
    parser = EPUBParser(
        str(epub), limits=EPUBArchiveLimits(max_file_bytes=max_declared_member)
    )
    try:
        with pytest.raises(EPUBArchiveLimitError, match="actual expanded size"):
            parser.get_raw_content("Text/chapter.xhtml")
    finally:
        parser._zf.close()


def test_navigation_uri_path_is_decoded_and_fragment_is_preserved(tmp_path: Path) -> None:
    extract_dir = tmp_path / "extract"
    text_dir = extract_dir / "OEBPS" / "Text"
    text_dir.mkdir(parents=True)
    assert _package_relative_href(
        extract_dir, text_dir, "chapter%201.xhtml#section-1"
    ) == "OEBPS/Text/chapter 1.xhtml#section-1"


def test_dot_segments_are_allowed_when_they_stay_inside_package(tmp_path: Path) -> None:
    epub = tmp_path / "relative.epub"
    body = b"<html><body><p>Chapter body</p></body></html>"
    _write_epub(
        epub,
        href="../Text/chapter.xhtml",
        members={"Text/chapter.xhtml": body},
    )
    parser = EPUBParser(str(epub))
    try:
        assert parser.get_raw_content(parser.spine[0]["href"]) == body
    finally:
        parser._zf.close()


def test_duplicate_basename_is_not_guessed_from_another_directory(tmp_path: Path) -> None:
    epub = tmp_path / "duplicate-basename.epub"
    _write_epub(
        epub,
        href="Missing/chapter.xhtml",
        members={
            "OEBPS/Text/chapter.xhtml": b"wrong location",
            "OEBPS/Other/chapter.xhtml": b"also wrong location",
        },
    )
    parser = EPUBParser(str(epub))
    try:
        assert parser.get_raw_content(parser.spine[0]["href"]) is None
    finally:
        parser._zf.close()


def test_duplicate_exact_zip_member_is_rejected_as_ambiguous(tmp_path: Path) -> None:
    epub = tmp_path / "duplicate-member.epub"
    _write_epub(epub, href="Text/chapter.xhtml")
    with pytest.warns(UserWarning, match="Duplicate name"):
        with zipfile.ZipFile(epub, "a") as archive:
            archive.writestr("OEBPS/Text/chapter.xhtml", b"first")
            archive.writestr("OEBPS/Text/chapter.xhtml", b"second")
    parser = EPUBParser(str(epub))
    try:
        assert parser.get_raw_content(parser.spine[0]["href"]) is None
    finally:
        parser._zf.close()


def test_remote_non_spine_resource_is_skipped_without_fetching(tmp_path: Path) -> None:
    epub = tmp_path / "remote-resource.epub"
    body = b"<html><body><p>Local chapter</p></body></html>"
    _write_epub(
        epub,
        href="Text/chapter.xhtml",
        members={"OEBPS/Text/chapter.xhtml": body},
        manifest_extra=(
            '<item id="audio" href="https://media.example/audio.mp3" '
            'media-type="audio/mpeg"/>'
        ),
    )
    parser = EPUBParser(str(epub))
    try:
        assert parser.get_raw_content(parser.spine[0]["href"]) == body
        assert parser.resources["other"] == []
    finally:
        parser._zf.close()


def test_extract_and_preprocess_reads_encoded_spine_uri_end_to_end(tmp_path: Path) -> None:
    epub = tmp_path / "encoded-extract.epub"
    body = b"<html><body><p>A chapter with encoded-space URI.</p></body></html>"
    _write_epub(
        epub,
        href="Text/chapter%201.xhtml",
        members={"OEBPS/Text/chapter 1.xhtml": body},
    )
    pipeline = HTMLEpubPipeline(epub, tmp_path / "work", {})
    try:
        assert pipeline.extract_and_preprocess(target_language="Chinese") == 1
        mapping_path = next(pipeline.compressed_units_dir.glob("*.mapping.json"))
        mapping = json.loads(mapping_path.read_text(encoding="utf-8"))
        unit_stem = mapping_path.name[:-len(".mapping.json")]
        assert mapping["package_relative_path"] == "OEBPS/Text/chapter 1.xhtml"
        assert (pipeline.compressed_units_dir / f"{unit_stem}.md").is_file()
    finally:
        pipeline.parser._zf.close()


def test_novel_extractor_reads_encoded_uri_with_real_parser(tmp_path: Path) -> None:
    epub = tmp_path / "novel-encoded.epub"
    body = "<html><body><p>これは本文です。</p></body></html>".encode()
    _write_epub(
        epub,
        href="Text/chapter%201.xhtml",
        members={"OEBPS/Text/chapter 1.xhtml": body},
    )
    parser = EPUBParser(str(epub))
    try:
        units = NovelExtractor(parser).extract_all(tmp_path / "novel-text")
        assert len(units) == 1
        assert units[0].source_href == "Text/chapter%201.xhtml"
        assert units[0].text_path is not None
        assert "これは本文です。" in units[0].text_path.read_text(encoding="utf-8")
    finally:
        parser._zf.close()


def test_missing_spine_document_fails_extraction_without_success_cache(tmp_path: Path) -> None:
    epub = tmp_path / "missing.epub"
    _write_epub(epub, href="Text/missing.xhtml")
    pipeline = HTMLEpubPipeline(epub, tmp_path / "work", {})
    try:
        with pytest.raises(FileNotFoundError, match="Spine document"):
            pipeline.extract_and_preprocess(target_language="Chinese")
        assert list(pipeline.compressed_units_dir.iterdir()) == []
        assert not pipeline._compressed_cache_path().exists()
    finally:
        pipeline.parser._zf.close()


@pytest.mark.parametrize("href", ["../../outside.xhtml", "/absolute.xhtml", "https://example.test/chapter.xhtml"])
def test_manifest_rejects_external_or_escaping_paths(tmp_path: Path, href: str) -> None:
    epub = tmp_path / "unsafe.epub"
    _write_epub(epub, href=href)
    if href.startswith("https:"):
        parser = EPUBParser(str(epub))
        try:
            parser.spine
        except ValueError:
            pass
        else:
            pytest.fail("remote spine document should be rejected")
        finally:
            parser._zf.close()
    else:
        with pytest.raises(ValueError):
            EPUBParser(str(epub))


def test_empty_spine_raises_html_parse_error_with_collected_context(tmp_path: Path) -> None:
    from pdf2epub.command_errors import HtmlParseError

    epub = tmp_path / "empty-spine.epub"
    opf = b'''<?xml version="1.0" encoding="UTF-8"?>
<package xmlns="http://www.idpf.org/2007/opf"
         xmlns:dc="http://purl.org/dc/elements/1.1/" version="3.0">
  <metadata><dc:title>Empty spine</dc:title><dc:language>en</dc:language></metadata>
  <manifest><item id="chapter" href="Text/chapter.xhtml" media-type="application/xhtml+xml"/></manifest>
  <spine></spine>
</package>'''
    with zipfile.ZipFile(epub, "w") as archive:
        archive.writestr(
            "META-INF/container.xml",
            b'<container xmlns="urn:oasis:names:tc:opendocument:xmlns:container">'
            b'<rootfiles><rootfile full-path="OEBPS/content.opf"/></rootfiles></container>',
        )
        archive.writestr("OEBPS/content.opf", opf)

    parser = EPUBParser(str(epub))
    try:
        with pytest.raises(HtmlParseError, match="no readable spine chapters"):
            parser.spine
    finally:
        parser._zf.close()


def test_novel_resume_requires_validated_bytes_and_language_pair(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from pdf2epub.commands.novel import translate_novel_command, translate_novel_validate_command
    from pdf2epub.workflow_contracts import atomic_write_json, load_json_object

    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr("pdf2epub.commands.runtime.configure_logging", lambda *_: None)
    epub = tmp_path / "source.epub"
    _write_epub(epub, href="a.xhtml", members={"OEBPS/a.xhtml": b"<html><body><p>Text</p></body></html>"})
    config = tmp_path / "book.yaml"
    atomic_write_json(config, {"pipeline": "novel", "title": "Trial", "input_epub": str(epub)})
    root = tmp_path / "output/Trial"
    args = SimpleNamespace(config=str(config), input=None, source_language="English", target_language="Chinese",
                           resume=True)

    def prepare():
        assert translate_novel_command(args) == 0
        return load_json_object(root / "novel_subagent_manifest.json")

    name, = prepare()["pending_files"]
    target = root / "translated_novel" / name
    target.parent.mkdir()
    target.write_text("示例", encoding="utf-8")
    metadata = load_json_object(root / "metadata_translation_source.json")
    metadata.update(translated_title="示例", translated_description="", translated_rights="")
    for row in metadata["toc"]:
        row["translated"] = "例"
    atomic_write_json(root / "translated_metadata.json", metadata)
    assert translate_novel_validate_command(args) == 0
    assert prepare()["completed_files"] == [name]
    target.write_text("改", encoding="utf-8")
    assert prepare()["pending_files"] == [name]
    target.write_text("示例", encoding="utf-8")
    args.target_language = "French"
    assert prepare()["pending_files"] == [name]
    args.target_language = "Chinese"
    args.source_language = "Japanese"
    assert prepare()["pending_files"] == [name]
    args.source_language = "English"
    receipt = root / "translate-novel_validation.json"
    report = load_json_object(receipt)
    for key in ("source_language", "target_language", "target_sha256", "input_epub_sha256"):
        atomic_write_json(receipt, {k: v for k, v in report.items() if k != key})
        assert prepare()["pending_files"] == [name]
    assert target.read_text(encoding="utf-8") == "示例"


def test_html_auto_detected_language_survives_entity_gate(tmp_path, monkeypatch):
    from argparse import ArgumentParser
    from pdf2epub.commands.registry import register_command_parsers
    from pdf2epub.workflow_contracts import atomic_write_json, load_json_object
    from pdf2epub.glossary import validate_translation_context

    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr("pdf2epub.commands.html.configure_logging", lambda *_: None)
    monkeypatch.setattr("pdf2epub.commands.runtime.configure_logging", lambda *_: None)
    original = tmp_path / "original.epub"
    _write_epub(original, href="a.xhtml", members={"OEBPS/a.xhtml": b"<html><body><p>Test</p></body></html>"})
    epub = tmp_path / "ja.epub"
    with zipfile.ZipFile(original) as src, zipfile.ZipFile(epub, "w") as dst:
        for name in src.namelist():
            dst.writestr(name, src.read(name).replace(b">en<", b">ja<"))
    config = tmp_path / "book.yaml"
    cfg = {"title": "Trial", "pipeline": "html", "input_epub": str(epub),
           "translation": {"argument_map": True}}
    atomic_write_json(config, cfg)
    root = tmp_path / "output/Trial"
    parser = ArgumentParser()
    register_command_parsers(parser.add_subparsers(dest="command"))

    def run(*cmd):
        args = parser.parse_args(cmd)
        args.config = str(config)
        return args.func(args)

    assert run("html-prepare") == 0
    data = load_json_object(root / "translation_entities.template.json")
    assert data["metadata"]["source_language"] == "Japanese"
    data["metadata"]["extraction_complete"] = True
    data["argument_map"]["overview"] = "Sample"
    for note in data["argument_map"]["units"].values():
        note["thesis"] = "Sample"
    atomic_write_json(root / "translation_entities.json", data)
    assert run("extract-entities-validate") == 0
    assert run("html-prepare", "--resume") == 0
    manifest = "translate-html_subagent_manifest.json"
    assert load_json_object(root / manifest)["source_language"] == "Japanese"
    assert validate_translation_context(root, manifest, cfg)["valid"]
    cfg["translation"]["source_language"] = "English"
    assert not validate_translation_context(root, manifest, cfg)["valid"]
