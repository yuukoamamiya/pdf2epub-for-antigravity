"""Exercise the real SDK and page pipeline against a loopback-only OCR fixture."""

import base64
import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pymupdf as fitz
import pytest
from PIL import Image

from pdf2epub.commands.diagnostics import _pdf_ocr_status, build_doctor
from pdf2epub.ocr.artifacts import OCRPageResult
from pdf2epub.ocr.backends import deepseek
from pdf2epub.ocr.backends.deepseek_options import DeepSeekOptions
from pdf2epub.ocr_consensus import consensus_is_current, rebuild_ocr_consensus, validate_ocr_config
from pdf2epub.ocr_pages import ocr_pdf_page, ocr_full_book_pagewise
from pdf2epub.refine.layout_evidence import normalized_bbox
from pdf2epub.utils.configuration import load_config


RAW = (
    "<|ref|>header<|/ref|><|det|>[[1,2,500,25]]<|/det|>\nRunning title\n"
    "<|ref|>title<|/ref|><|det|>[[10,30,600,80]]<|/det|>\n# A heading\n"
    "<|ref|>text<|/ref|><|det|>[[10,100,900,200],[10,220,800,300]]<|/det|>\nA paragraph.[^1]\n"
    "<|ref|>image<|/ref|><|det|>[[0,300,999,600]]<|/det|>\n![](untrusted.png)\n"
    "<|ref|>footnote<|/ref|><|det|>[[10,800,920,900]]<|/det|>\n[^1]: Footnote.<｜end▁of▁sentence｜>"
)


def pdf(path):
    with fitz.open() as doc:
        page = doc.new_page(width=200, height=300)
        page.insert_text((20, 40), "Synthetic document.")
        doc.save(path)
    return path


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


@pytest.fixture
def service():
    calls = []
    reply = {"content": RAW, "status": 200, "finish": "stop"}

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            calls.append((self.path, self.headers.get("Authorization"), request))
            payload = {
                "id": "test",
                "object": "chat.completion",
                "created": 0,
                "model": request["model"],
                "choices": [
                    {
                        "index": 0,
                        "finish_reason": reply["finish"],
                        "message": {"role": "assistant", "content": reply["content"]},
                    }
                ],
                "usage": {"prompt_tokens": 5, "completion_tokens": 72, "total_tokens": 77},
            }
            data = json.dumps(payload).encode()
            self.send_response(reply.pop("first_status", reply["status"]))
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

    with HTTPServer(("127.0.0.1", 0), Handler) as server:
        thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True)
        thread.start()
        try:
            yield {"base_url": f"http://127.0.0.1:{server.server_port}/v1", "max_retries": 0}, calls, reply
        finally:
            server.shutdown()
            thread.join()


def config(options, *, secondary=False):
    return {
        "ocr": {
            "backend": "chandra" if secondary else "deepseek",
            "secondary": {"enabled": secondary, "backend": "deepseek"},
            "backends": {"deepseek": options},
        }
    }


def test_primary_service_and_resume(tmp_path, service, monkeypatch):
    options, calls, _ = service
    monkeypatch.setenv("LOCAL_OCR_KEY", "fixture-value")
    options.update(api_key_env="LOCAL_OCR_KEY", vllm_ngram=True)
    source = pdf(tmp_path / "source.pdf")
    out = tmp_path / "book"

    def run():
        return ocr_full_book_pagewise(source, out, config=config(options), backend="deepseek", resume=True)

    assert run()["processed_pages"] == [1]
    path, auth, body = calls[0]
    assert path == "/v1/chat/completions" and auth == "Bearer fixture-value"
    assert body["model"] == "deepseek-ai/DeepSeek-OCR" and body["max_tokens"] == 4096
    assert body["skip_special_tokens"] is False and body["vllm_xargs"]["ngram_size"] == 30
    picture, prompt = body["messages"][0]["content"]
    assert prompt["text"].startswith("<|grounding|>")
    assert base64.b64decode(picture["image_url"]["url"].split(",")[1]).startswith(b"\x89PNG")
    page = (out / "pages/page_001.md").read_text(encoding="utf-8")
    assert page.count("A paragraph.") == 1 and "[^1]: Footnote." in page
    assert "# A heading" in page and "Running title" not in page and "<|" not in page
    assert "untrusted" not in page and "../images/page_001_img_001.png" in page
    with Image.open(out / "images/page_001_img_001.png") as img:
        assert img.size == (400, 181)
    layout = read(out / "pages/page_001.ocr.json")
    assert layout["backend"] == "deepseek" and layout["token_count"] == 72
    assert layout["raw_text"] == RAW and len(layout["blocks"]) == 6
    assert layout["blocks"][-1]["label"] == "Footnote"
    assert normalized_bbox(layout["blocks"][-1], layout)[1] == pytest.approx(0.8, abs=0.002)
    assert all(b"fixture-value" not in file.read_bytes() for file in out.rglob("*.json"))
    assert run()["processed_pages"] == [1] and len(calls) == 1
    assert _pdf_ocr_status(out, source, config(options))[0] == "passed"
    options["model"] = "deepseek-ai/DeepSeek-OCR-2"
    assert _pdf_ocr_status(out, source, config(options))[0] == "pending"
    assert run()["processed_pages"] == [1] and len(calls) == 2
    assert calls[-1][-1]["model"] == options["model"]


def test_secondary_service_and_offline_rebuild(tmp_path, service, monkeypatch):
    options, calls, _ = service
    monkeypatch.setenv("OPENAI_API_KEY", "unrelated")
    monkeypatch.setattr(
        "pdf2epub.ocr.backends.chandra.process_pdf_page",
        lambda *a, **kw: OCRPageResult(markdown="Preserved primary page.", backend="chandra"),
    )
    source = pdf(tmp_path / "source.pdf")
    out = tmp_path / "book"
    cfg = config(options, secondary=True)

    def run():
        return ocr_full_book_pagewise(source, out, config=cfg, backend="chandra", resume=True)

    result = run()
    assert result["secondary_review_pages"] == ["page_001.md"]
    assert result["secondary_failed_pages"] == [] and len(calls) == 1
    assert calls[0][1] == "Bearer EMPTY"
    assert (out / "pages/page_001.md").read_text() == "Preserved primary page."
    assert not list((out / "images").glob("*"))
    assert read(out / "ocr_secondary/page_001.ocr.json")["backend"] == "deepseek"
    assert consensus_is_current(out, cfg)
    assert rebuild_ocr_consensus(out, cfg)["failed_pages"] == []
    assert not run()["secondary_failed_pages"] and len(calls) == 1
    options["model"] = "another-ocr"
    assert not consensus_is_current(out, cfg)
    assert rebuild_ocr_consensus(out, cfg)["failed_pages"] == [1]
    assert not run()["secondary_failed_pages"] and len(calls) == 2
    (out / "ocr_secondary/page_001.md").write_text("tampered", encoding="utf-8")
    assert rebuild_ocr_consensus(out, cfg)["failed_pages"] == [1]
    assert not run()["secondary_failed_pages"] and len(calls) == 3


def test_explicit_markdown_endpoint_and_errors(tmp_path, service):
    options, calls, reply = service
    raw = pdf(tmp_path / "source.pdf").read_bytes()

    def call():
        return ocr_pdf_page(raw, backend="deepseek", config=config(options))

    reply["content"] = "Plain prose"
    with pytest.raises(ValueError, match="grounding"):
        call()
    options["output_mode"] = "markdown"
    result = call()
    assert result.markdown == "Plain prose" and result.blocks[0]["bbox"] is None
    assert "skip_special_tokens" not in calls[-1][-1]
    reply["finish"] = "length"
    with pytest.raises(ValueError, match="finish"):
        call()
    reply.update(status=401, content="sensitive provider details")
    with pytest.raises(RuntimeError, match="HTTP 401") as exc:
        call()
    assert "sensitive" not in str(exc.value) and len(calls) == 4


@pytest.mark.parametrize(
    "setting",
    [
        {"base_url": "file:///service"},
        {"base_url": "http://a:b@localhost/v1"},
        {"base_url": "https://service/v1?key=test"},
        {"base_url": "http://localhost:abc"},
        {"base_url": "http://localhost/v1/chat/completions"},
        {"api_key": "do-not-print"},
        {"api_key_env": "not a variable"},
        {"model": ""},
        {"dpi": True},
        {"max_workers": 0},
        {"request_timeout": -1},
        {"output_mode": "automatic"},
        {"vllm_ngram": "false"},
        {"max_retries": -1},
        {"max_tokens": 0},
        {"modle": "typo"},
    ],
)
def test_invalid_settings_rejected_offline(setting):
    with pytest.raises(ValueError, match="ocr.backends.deepseek") as exc:
        validate_ocr_config(config(setting))
    assert "do-not-print" not in str(exc.value)


def test_templates_and_disabled_secondary():
    for name in ("config.base.yaml", "config.yaml.example"):
        cfg = load_config(str(Path(__file__).resolve().parents[1] / name))
        assert cfg["ocr"]["backend"] == "chandra"
        secondary = cfg["ocr"]["secondary"]
        assert secondary["enabled"] is False and secondary["backend"] == "deepseek"
        assert DeepSeekOptions.read(cfg) == DeepSeekOptions()
        cfg["ocr"]["backend"] = "deepseek"
        validate_ocr_config(cfg)
        secondary["enabled"] = True
        with pytest.raises(ValueError, match="must differ"):
            validate_ocr_config(cfg)


def test_doctor_only_checks_selected_key(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("MY_OCR_TOKEN", raising=False)
    pdf(tmp_path / "book.pdf")
    cfg = config({"api_key_env": "MY_OCR_TOKEN"}, secondary=True)
    cfg.update(title="Synthetic", input_pdf="book.pdf")
    path = tmp_path / "config.yaml"
    path.write_text(json.dumps(cfg), encoding="utf-8")
    assert load_config(str(path))["ocr"]["backend"] == "chandra"
    report = build_doctor(path)
    assert not report["ok"] and "MY_OCR_TOKEN" in str(report)
    monkeypatch.setenv("MY_OCR_TOKEN", "private-value")
    report = build_doctor(path)
    assert report["ok"] and "private-value" not in str(report)
    monkeypatch.delenv("MY_OCR_TOKEN")
    cfg["ocr"]["secondary"]["enabled"] = False
    path.write_text(json.dumps(cfg), encoding="utf-8")
    assert build_doctor(path)["ok"]


@pytest.mark.parametrize("boxes", ["[]", "True", "[[1,2,1,4]]", "[[1,2,3,1001]]", "[[false,2,3,4]]", "some_function()"])
def test_grounding_rejects_invalid_detections(boxes):
    with pytest.raises(ValueError):
        list(deepseek._regions(f"<|ref|>text<|/ref|><|det|>{boxes}<|/det|>body", grounded=True))


def test_bad_output_and_multipage_pdf_are_rejected(tmp_path):
    with pytest.raises(ValueError, match="Incomplete"):
        list(deepseek._regions(RAW + "<|ref|>text", grounded=True))
    with fitz.open() as doc:
        doc.new_page()
        doc.new_page()
        with pytest.raises(ValueError, match="exactly one"):
            deepseek._render(doc.tobytes(), 144)
    with pytest.raises(ValueError, match="Degenerate"):
        deepseek._materialize(
            RAW + "<|ref|>image<|/ref|><|det|>[[0,0,1,1]]<|/det|>",
            Image.new("RGB", (100, 100)),
            DeepSeekOptions(),
            1,
            tmp_path,
            0,
        )
    assert not list(tmp_path.iterdir())


def test_retry_and_damaged_evidence(tmp_path, service):
    options, calls, reply = service
    options.update(max_retries=1)
    reply["first_status"] = 429
    source = pdf(tmp_path / "source.pdf")
    out = tmp_path / "book"
    cfg = config(options)

    def run():
        return ocr_full_book_pagewise(source, out, config=cfg, backend="deepseek", resume=True)

    assert run()["processed_pages"] == [1] and len(calls) == 2
    options.update(max_workers=2, request_timeout=60)
    assert run()["processed_pages"] == [1] and len(calls) == 2
    path = out / "pages/page_001.ocr.json"
    sidecar = read(path)
    sidecar["assets"] = [{"name": "../pages/page_001.md"}]
    path.write_text(json.dumps(sidecar), encoding="utf-8")
    assert run()["processed_pages"] == [1] and len(calls) == 3
    (out / "pages/page_001.md").write_text("changed", encoding="utf-8")
    assert run()["processed_pages"] == [1] and len(calls) == 4


def test_blank_completion_requires_acknowledgement(tmp_path, service):
    options, _, reply = service
    reply["content"] = "<｜end▁of▁sentence｜>"
    source = pdf(tmp_path / "source.pdf")
    out = tmp_path / "book"
    cfg = config(options)
    result = ocr_full_book_pagewise(source, out, config=cfg, backend="deepseek")
    assert result["empty_pages"] == [1] and not result["processed_pages"]
    result = ocr_full_book_pagewise(source, out, config=cfg, backend="deepseek", resume=True, allow_empty_pages=True)
    assert result["processed_pages"] == [1] and not result["empty_pages"]


def test_documented_configs_and_primary_command(tmp_path, service, monkeypatch):
    import re
    from argparse import Namespace

    import yaml

    from pdf2epub.commands.ocr import ocr_pages_command

    options, calls, reply = service
    monkeypatch.chdir(tmp_path)
    guide = Path(__file__).resolve().parents[1] / "docs/deepseek-ocr.md"
    examples = re.findall(r"```yaml\n(.*?)```", guide.read_text(encoding="utf-8"), re.DOTALL)
    assert len(examples) == 2
    pdf(tmp_path / "book.pdf")
    for example in examples:
        cfg = yaml.safe_load(example)
        validate_ocr_config(cfg)
        assert DeepSeekOptions.read(cfg).base_url == DeepSeekOptions().base_url
    cfg = yaml.safe_load(examples[0])
    cfg.update(title="Synthetic", input_pdf="book.pdf")
    cfg["ocr"]["backends"]["deepseek"].update(options)
    path = tmp_path / "config.yaml"
    path.write_text(json.dumps(cfg), encoding="utf-8")
    args = Namespace(config=str(path), input=None, start_page=None, end_page=None, max_workers=None, resume=True)
    reply["content"] = "<|ref|>text<|/ref|><|det|>[[10,10,500,500]]<|/det|>Synthetic page."
    assert ocr_pages_command(args) == 0
    assert ocr_pages_command(args) == 0 and len(calls) == 1
    assert read(tmp_path / "output/Synthetic/pages/page_001.ocr.json")["backend"] == "deepseek"
