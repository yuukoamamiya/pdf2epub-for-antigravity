import json

import fitz
import pytest
from PIL import Image

from pdf2epub.ocr.artifacts import OCRPageResult
from pdf2epub.ocr.backends.chandra import (
    ChandraClient,
    OCR_LAYOUT_PROMPT,
    _detect_repeat_token,
    layout_to_markdown,
    materialize_layout,
)
from pdf2epub.ocr_pages import ocr_full_book_pagewise, save_page_artifacts


def test_materializer_preserves_blocks_and_crops_nested_table_images(tmp_path):
    raw = """
<div data-bbox="0 0 1000 100" data-label="Page-Header"><p>RUNNING</p></div>
<div data-bbox="100 100 900 800" data-label="Table">
  <table><tr><td>A</td><td><img data-bbox="600 300 800 600" alt="diagram"></td></tr></table>
</div>
<div data-bbox="50 50 950 950" data-label="Blank-Page"><p>blank white page</p></div>
<div data-bbox="0 900 1000 1000" data-label="Page-Footer"><p>42</p></div>
""".strip()
    image = Image.new("RGB", (1000, 2000), "white")

    result = materialize_layout(raw, image, tmp_path / "images", 7)

    assert [block["label"] for block in result.blocks] == [
        "Page-Header", "Table", "Blank-Page", "Page-Footer"
    ]
    assert result.assets == [
        {
            "name": "page_007_img_001.png",
            "path": "../images/page_007_img_001.png",
            "bbox": [600, 300, 800, 600],
            "bbox_px": [600, 600, 800, 1200],
            "block_order": 1,
            "nested": True,
            "alt": "diagram",
        }
    ]
    assert (tmp_path / "images" / "page_007_img_001.png").stat().st_size > 0
    assert 'src="../images/page_007_img_001.png"' in result.html
    assert 'data-label="Blank-Page"' in result.html

    markdown = layout_to_markdown(result.html, include_headers_footers=False)
    assert "RUNNING" not in markdown
    assert "42" not in markdown
    # Blank-page content is not discarded by a hard-coded semantic rule.
    assert "blank white page" in markdown
    assert "<table>" in markdown


def test_layout_to_markdown_preserves_footnote_semantics_and_image_boundaries():
    html = """
<div data-label="Text"><p>Body<sup class="footnote-ref">1</sup> and <sup>2</sup>.</p></div>
<div data-label="Footnote"><p><sup class="footnote-def">1</sup> Definition.</p><p>Continuation.</p></div>
<div data-label="Image"><img src="../images/page_001_img_001.png" alt="generated diagram description"/><p>Generated description.</p></div>
<div data-label="Caption"><p>Printed caption.</p></div>
""".strip()

    markdown = layout_to_markdown(html, include_headers_footers=False)

    assert "Body[^1]" in markdown
    assert "[^1]: Definition. Continuation." in markdown
    assert "[^2]" not in markdown
    assert "<sup>2</sup>" in markdown
    assert "Generated description" not in markdown
    assert "Printed caption" in markdown


@pytest.mark.parametrize("divider", ["<hr/>", "<p>---</p>"])
def test_layout_to_markdown_drops_body_footnote_divider(divider):
    html = f"""
<div data-label="Text"><p>Body<sup class="footnote-ref">1</sup>.</p>{divider}</div>
<div data-label="Footnote"><p><sup class="footnote-def">1</sup> Note.</p></div>
""".strip()

    markdown = layout_to_markdown(html, include_headers_footers=False)

    assert "Body[^1]." in markdown
    assert "[^1]: Note." in markdown
    assert "---" not in markdown


def test_layout_to_markdown_keeps_body_horizontal_rule_with_following_prose():
    html = """
<div data-label="Text"><p>Before.</p><hr/><p>After.</p></div>
<div data-label="Footnote"><p><sup class="footnote-def">1</sup> Note.</p></div>
""".strip()

    markdown = layout_to_markdown(html, include_headers_footers=False)

    assert "Before." in markdown
    assert "---" in markdown
    assert "After." in markdown
    assert "[^1]: Note." in markdown


def test_chandra_prompt_preserves_separate_footnote_blocks():
    assert "Keep a visually separated bottom-of-page note" in OCR_LAYOUT_PROMPT
    assert "A continuation may have no leading number" in OCR_LAYOUT_PROMPT
    assert "page footer" in OCR_LAYOUT_PROMPT


def test_repeat_token_ignores_repeated_empty_table_rows():
    raw = "<tr><td></td><td></td></tr>\n" * 300

    assert _detect_repeat_token(raw) is False


def test_repeat_token_still_detects_repeated_text():
    assert _detect_repeat_token("hello world " * 200) is True


def test_repeat_token_detects_text_wrapped_in_tags():
    assert _detect_repeat_token("<div>spam </div>" * 300) is True


def test_repeat_token_detects_text_after_empty_tag_flood():
    raw = "<tr><td></td></tr>\n" * 300 + "<div>spam </div>" * 200

    assert _detect_repeat_token(raw) is True


def test_save_page_artifacts_writes_all_views_and_raw_layout(tmp_path):
    result = OCRPageResult(
        markdown="Body",
        html='<div data-label="Text"><p>Body</p></div>',
        raw_html='<div data-bbox="1 2 3 4" data-label="Text"><p>Body</p></div>',
        blocks=[{"order": 0, "label": "Text", "bbox_px": [1, 2, 3, 4]}],
        page_box=[0, 0, 100, 200],
        model_input_size=[112, 196],
        token_count=3,
        backend="chandra",
        model="chandra",
        model_revision="revision",
    )

    markdown_path = save_page_artifacts(result, tmp_path, 12)

    assert markdown_path.read_text() == "Body"
    assert (tmp_path / "page_012.html").read_text().startswith("<div")
    assert "data-bbox" in (tmp_path / "page_012.raw.html").read_text()
    sidecar = json.loads((tmp_path / "page_012.ocr.json").read_text())
    assert sidecar["formats"] == {
        "markdown": "page_012.md",
        "html": "page_012.html",
        "raw_html": "page_012.raw.html",
    }
    assert sidecar["raw_html"] == result.raw_html
    assert sidecar["blocks"] == result.blocks


def test_pagewise_ocr_marks_progress_only_after_rich_artifacts_exist(tmp_path, monkeypatch):
    pdf_path = tmp_path / "input.pdf"
    document = fitz.open()
    document.new_page()
    document.save(pdf_path)
    document.close()
    output_dir = tmp_path / "output"

    def fake_ocr_page(*args, **kwargs):
        return OCRPageResult(
            markdown="page body",
            html='<div data-label="Text"><p>page body</p></div>',
            raw_html='<div data-bbox="0 0 1000 1000" data-label="Text"><p>page body</p></div>',
            blocks=[{"order": 0, "label": "Text", "bbox_px": [0, 0, 10, 10]}],
            page_box=[0, 0, 10, 10],
            model_input_size=[28, 28],
            token_count=2,
            backend="chandra",
            model="chandra",
        )

    monkeypatch.setattr("pdf2epub.ocr_pages.ocr_pdf_page", fake_ocr_page)
    ocr_full_book_pagewise(
        pdf_path=pdf_path,
        output_dir=output_dir,
        backend="chandra",
        config={"ocr": {"backends": {"chandra": {}}}},
        max_workers=1,
    )

    pages = output_dir / "pages"
    assert (pages / "page_001.md").exists()
    assert (pages / "page_001.html").exists()
    assert (pages / "page_001.raw.html").exists()
    assert (pages / "page_001.ocr.json").exists()
    progress = json.loads((pages / "ocr_progress.json").read_text())
    assert progress["pages_processed"] == [1]
    stats = json.loads((pages / "page_stats.json").read_text())
    assert stats["1"]["html_file"] == "pages/page_001.html"
    assert stats["1"]["artifact_file"] == "pages/page_001.ocr.json"


def test_chandra_rejects_token_limited_partial_layout(monkeypatch):
    client = ChandraClient(
        {"ocr": {"backends": {"chandra": {"max_retries": 1}}}}
    )
    monkeypatch.setattr(
        "pdf2epub.ocr.backends.chandra.render_pdf_page",
        lambda *args, **kwargs: Image.new("RGB", (100, 100), "white"),
    )
    monkeypatch.setattr(
        client,
        "_request",
        lambda *args, **kwargs: (
            '<div data-bbox="0 0 1000 1000" data-label="Table"><table><tr>',
            12384,
            "length",
        ),
    )

    try:
        client.process_pdf_page(
            b"unused",
            page_number=1,
            images_dir=None,
            image_counter=0,
        )
    except RuntimeError as error:
        assert "finish_reason='length'" in str(error)
    else:
        raise AssertionError("token-limited Chandra output must not be accepted")


def test_chandra_configures_a_bounded_request_timeout(monkeypatch):
    captured = {}

    class FakeOpenAI:
        def __init__(self, **kwargs):
            captured.update(kwargs)

    monkeypatch.setattr("pdf2epub.ocr.backends.chandra.OpenAI", FakeOpenAI)

    ChandraClient(
        {
            "ocr": {
                "backends": {
                    "chandra": {
                        "base_url": "http://127.0.0.1:8100/v1",
                        "request_timeout": 90,
                    }
                }
            }
        }
    )

    assert captured["timeout"] == 90.0
    assert captured["max_retries"] == 0


def test_chandra_client_passes_cloudflare_access_headers_from_environment(monkeypatch):
    captured = {}

    class FakeOpenAI:
        def __init__(self, **kwargs):
            captured.update(kwargs)

    monkeypatch.setenv("TEST_CHANDRA_ACCESS_ID", "client-id")
    monkeypatch.setenv("TEST_CHANDRA_ACCESS_SECRET", "client-secret")
    monkeypatch.setattr("pdf2epub.ocr.backends.chandra.OpenAI", FakeOpenAI)

    ChandraClient({
        "ocr": {
            "backends": {
                "chandra": {
                    "access_client_id_env": "TEST_CHANDRA_ACCESS_ID",
                    "access_client_secret_env": "TEST_CHANDRA_ACCESS_SECRET",
                }
            }
        }
    })

    assert captured["default_headers"] == {
        "CF-Access-Client-Id": "client-id",
        "CF-Access-Client-Secret": "client-secret",
    }


def test_chandra_client_rejects_incomplete_cloudflare_access_environment(monkeypatch):
    monkeypatch.setenv("TEST_CHANDRA_ACCESS_ID", "client-id")
    monkeypatch.delenv("TEST_CHANDRA_ACCESS_SECRET", raising=False)

    with pytest.raises(ValueError, match="requires both"):
        ChandraClient({
            "ocr": {
                "backends": {
                    "chandra": {
                        "access_client_id_env": "TEST_CHANDRA_ACCESS_ID",
                        "access_client_secret_env": "TEST_CHANDRA_ACCESS_SECRET",
                    }
                }
            }
        })


def test_chandra_retries_preserve_deterministic_sampling_and_fail_fast_on_client_http(monkeypatch):
    import pdf2epub.ocr.backends.chandra as chandra_mod
    from openai import APIStatusError

    calls = []

    class TransientClient(ChandraClient):
        def __init__(self):
            self.max_retries = 3
            self.initial_backoff = 0.0
            self.dpi = 72
            self.min_dimension = 16
            self.model = "chandra"
            self.model_revision = None
            self.include_headers_footers = False

        def _request(self, model_image, *, temperature, top_p):
            calls.append((temperature, top_p))
            if len(calls) == 1:
                raise RuntimeError("transient 502")
            return '<div data-label="Text"><p>Recovered</p></div>', 10, "stop"

    monkeypatch.setattr(chandra_mod, "render_pdf_page", lambda *_a, **_k: Image.new("RGB", (32, 32)))
    monkeypatch.setattr(chandra_mod, "_scale_to_fit", lambda img: img)
    monkeypatch.setattr(chandra_mod.time, "sleep", lambda *_a: None)

    result = TransientClient().process_pdf_page(
        b"%PDF", page_number=1, images_dir=None, image_counter=0
    )
    assert calls == [(0.0, 0.1), (0.0, 0.1)]
    assert "Recovered" in result.markdown

    class FakeStatusError(APIStatusError):
        def __init__(self, status_code: int):
            Exception.__init__(self, f"http {status_code}")
            self.status_code = status_code

    auth_calls = []

    class UnauthorizedClient(TransientClient):
        def _request(self, model_image, *, temperature, top_p):
            auth_calls.append(temperature)
            raise FakeStatusError(401)

    with pytest.raises(RuntimeError, match="non-retryable HTTP 401"):
        UnauthorizedClient().process_pdf_page(
            b"%PDF", page_number=1, images_dir=None, image_counter=0
        )
    assert len(auth_calls) == 1


def test_ocr_pdf_chunk_vllm_raises_instead_of_writing_error_placeholder(monkeypatch):
    import sys
    import types
    import pymupdf

    if "tenacity" not in sys.modules:
        fake_tenacity = types.ModuleType("tenacity")
        fake_tenacity.retry = lambda *_a, **_k: (lambda fn: fn)
        fake_tenacity.retry_if_exception_type = lambda *_a, **_k: None
        fake_tenacity.stop_after_attempt = lambda *_a, **_k: None
        fake_tenacity.wait_exponential = lambda *_a, **_k: None
        monkeypatch.setitem(sys.modules, "tenacity", fake_tenacity)

    import pdf2epub.ocr_backends as backends_mod

    doc = pymupdf.open()
    doc.new_page()
    pdf_bytes = doc.tobytes()

    fake_vllm = types.ModuleType("pdf2epub.ocr.backends.vllm")
    fake_vllm.init_client = lambda _cfg: types.SimpleNamespace(
        ocr=lambda _img: (_ for _ in ()).throw(RuntimeError("boom"))
    )
    monkeypatch.setitem(sys.modules, "pdf2epub.ocr.backends.vllm", fake_vllm)
    with pytest.raises(RuntimeError, match="boom"):
        backends_mod.ocr_pdf_chunk_vllm(
            pdf_bytes, {"ocr": {"backend": "vllm"}}, "page 1", max_retries=1, initial_backoff=0.0
        )


def test_ocr_pdf_chunk_vllm_rejects_unsafe_data_image_format(monkeypatch, tmp_path):
    import base64
    import sys
    import types
    import pymupdf

    if "tenacity" not in sys.modules:
        fake_tenacity = types.ModuleType("tenacity")
        fake_tenacity.retry = lambda *_a, **_k: (lambda fn: fn)
        fake_tenacity.retry_if_exception_type = lambda *_a, **_k: None
        fake_tenacity.stop_after_attempt = lambda *_a, **_k: None
        fake_tenacity.wait_exponential = lambda *_a, **_k: None
        monkeypatch.setitem(sys.modules, "tenacity", fake_tenacity)

    import pdf2epub.ocr_backends as backends_mod

    doc = pymupdf.open()
    doc.new_page()
    pdf_bytes = doc.tobytes()
    payload = base64.b64encode(b"evil").decode("ascii")
    malicious = f"![x](data:image/../../evil;base64,{payload})"
    images_dir = tmp_path / "images"

    fake_vllm = types.ModuleType("pdf2epub.ocr.backends.vllm")
    fake_vllm.init_client = lambda _cfg: types.SimpleNamespace(ocr=lambda _img: malicious)
    monkeypatch.setitem(sys.modules, "pdf2epub.ocr.backends.vllm", fake_vllm)

    md, images, counter = backends_mod.ocr_pdf_chunk_vllm(
        pdf_bytes, {"ocr": {"backend": "vllm"}}, "page 1", images_dir=images_dir, max_retries=1, initial_backoff=0.0
    )
    assert md == malicious
    assert images == []
    assert counter == 0
    assert not (tmp_path.parent / "evil").exists()
    assert list(images_dir.iterdir()) == []


def test_chandra_get_client_initializes_once_under_concurrency(monkeypatch):
    import threading
    import time
    from pdf2epub.ocr.backends import chandra

    created = []
    lock = threading.Lock()

    class FakeClient:
        def __init__(self, _config):
            time.sleep(0.05)
            with lock:
                created.append(self)

    monkeypatch.setattr(chandra, "_CLIENTS", {})
    monkeypatch.setattr(chandra, "ChandraClient", FakeClient)

    cfg = {"ocr": {"backend": "chandra", "backends": {"chandra": {"base_url": "http://127.0.0.1:9999/v1"}}}}
    results = []
    barrier = threading.Barrier(4)

    def worker():
        barrier.wait()
        results.append(chandra.get_client(cfg))

    threads = [threading.Thread(target=worker) for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(5.0)

    assert len(created) == 1
    assert all(item is created[0] for item in results)
