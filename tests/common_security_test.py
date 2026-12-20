from pathlib import Path

import pytest

from pdf2epub.utils.common import book_output_dir, sanitize_filename
from pdf2epub.utils.html_safety import _safe_style, sanitize_html_document, sanitize_html_fragment


def test_sanitize_filename_replaces_separators_and_reserved_names() -> None:
    assert sanitize_filename(r"A/B: C") == "A_B_ C"
    assert sanitize_filename("工作的本质：劳动过程争论导论") == "工作的本质：劳动过程争论导论"
    assert sanitize_filename("CON.txt").startswith("_CON")
    assert sanitize_filename("...") == "untitled"


def test_german_title_with_colon_is_sanitized_without_losing_accents() -> None:
    title = "Das Absolute: Ein Essay über Einheit"
    assert sanitize_filename(title) == "Das Absolute_ Ein Essay über Einheit"
    result = book_output_dir(title, Path("output"))
    assert ":" not in result.name
    assert result.name.startswith("Das Absolute_")


def test_book_output_dir_stays_under_output_root(tmp_path: Path) -> None:
    result = book_output_dir("../outside", tmp_path / "output")
    assert result.parent == (tmp_path / "output").resolve()
    assert result.name == "_outside"


@pytest.mark.parametrize("title", ["", "..", "CON", "A\\B:C"])
def test_book_output_dir_always_returns_safe_child(title: str, tmp_path: Path) -> None:
    root = (tmp_path / "output").resolve()
    result = book_output_dir(title, root)
    assert result.parent == root


def test_complete_html_keeps_epub_head_but_removes_active_content() -> None:
    document = (
        '<?xml version="1.0"?>\n'
        '<!DOCTYPE html><html xmlns="http://www.w3.org/1999/xhtml">'
        '<head><style>.book { color: red; }</style><script>alert(1)</script></head>'
        '<body><p onclick="alert(1)">safe</p><iframe src="bad"></iframe>'
        '<a href="javascript:alert(1)">bad</a></body></html>'
    )

    result = sanitize_html_document(document).lower()

    assert "<style" in result
    assert "color: red" in result
    assert "<script" not in result
    assert "<iframe" not in result
    assert "onclick" not in result
    assert "javascript:" not in result


def test_sanitize_html_fragment_preserves_leading_and_plain_text() -> None:
    assert sanitize_html_fragment("Hello <b>world</b>") == "Hello <b>world</b>"
    assert sanitize_html_fragment("Plain & <text>") == "Plain &amp; "


@pytest.mark.parametrize(
    "style",
    [
        "background: url\t(https://evil.com)",
        "background: url\n(https://evil.com)",
        "background: u/**/rl(https://evil.com)",
        "background: \\75rl(https://evil.com)",
        "background: url(/*unclosed",
        "width: expression(alert(1))",
    ],
)
def test_safe_style_blocks_whitespace_comment_and_escape_bypasses(style: str) -> None:
    assert _safe_style(style) is False
    assert "style=" not in sanitize_html_fragment(f'<p style="{style}">x</p>')


def test_safe_style_allows_normal_inline_css() -> None:
    assert _safe_style("color: red; font-weight: bold;") is True


def test_markdown_to_html_escapes_image_attrs_and_math_fallback(monkeypatch) -> None:
    import xml.etree.ElementTree as ET
    import latex2mathml.converter
    from pdf2epub.markdown_to_html import convert_markdown_to_html

    rendered_img = convert_markdown_to_html('![A & "B"](img.png?a=1&b=2)')
    ET.fromstring(rendered_img)
    assert 'alt="A &amp; &quot;B&quot;"' in rendered_img
    assert 'src="../images/img.png?a=1&amp;b=2"' in rendered_img or 'src="img.png?a=1&amp;b=2"' in rendered_img

    def fail_mathml(_self, _expr):
        raise ValueError("mathml boom")

    monkeypatch.setattr(latex2mathml.converter, "convert", fail_mathml)
    rendered_math = convert_markdown_to_html(r"Test $a < b & c \unknowncmd$ end")
    ET.fromstring(rendered_math)
    assert "$a &lt; b &amp; c \\unknowncmd$" in rendered_math
