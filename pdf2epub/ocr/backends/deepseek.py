"""DeepSeek-OCR page adapter for OpenAI-compatible multimodal servers."""

from __future__ import annotations

import base64
import io
import json
import re
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import pymupdf as fitz
from openai import APIError, APIStatusError, DefaultHttpxClient, OpenAI
from PIL import Image

from ...workflow_contracts import atomic_write_bytes
from ..artifacts import OCRPageResult
from .deepseek_options import DeepSeekOptions

_REGION = re.compile(r"<\|ref\|>([^<>\n]{1,80})<\|/ref\|>\s*<\|det\|>([^<>]{1,16384})<\|/det\|>")
_MARKER = re.compile(r"<\|(?:/?ref|/?det|grounding)\|>")
_LABELS = {
    "title": "Section-Header",
    "sub_title": "Section-Header",
    "section_header": "Section-Header",
    "text": "Text",
    "paragraph": "Text",
    "image": "Image",
    "figure": "Figure",
    "table": "Table",
    "caption": "Caption",
    "image_caption": "Caption",
    "table_caption": "Caption",
    "footnote": "Footnote",
    "header": "Page-Header",
    "footer": "Page-Footer",
    "page_header": "Page-Header",
    "page_footer": "Page-Footer",
    "formula": "Formula",
}


def _render(pdf_bytes: bytes, dpi: int) -> Image.Image:
    with fitz.open(stream=pdf_bytes, filetype="pdf") as pdf:
        if len(pdf) != 1:
            raise ValueError("DeepSeek OCR requires exactly one PDF page")
        page = pdf[0]
        scale = min(dpi / 72, 4096 / max(page.rect.width, page.rect.height))
        pix = page.get_pixmap(matrix=fitz.Matrix(scale, scale), colorspace=fitz.csRGB, alpha=False)
        return Image.frombytes("RGB", (pix.width, pix.height), pix.samples)


def _png(image: Image.Image) -> bytes:
    stream = io.BytesIO()
    image.save(stream, format="PNG")
    return stream.getvalue()


def _request(options: DeepSeekOptions, image: Image.Image) -> tuple[str, int | None]:
    prompt = "Convert the document to markdown."
    extra = {}
    if options.output_mode == "grounded":
        prompt = "<|grounding|>" + prompt
        extra["skip_special_tokens"] = False
    if options.vllm_ngram:
        extra["vllm_xargs"] = {"ngram_size": 30, "window_size": 90, "whitelist_token_ids": [128821, 128822]}
    data = base64.b64encode(_png(image)).decode("ascii")
    local = urlsplit(options.base_url).hostname in {"localhost", "127.0.0.1", "::1"}
    try:
        with OpenAI(
            base_url=options.base_url,
            api_key=options.request_key(),
            timeout=options.request_timeout,
            max_retries=options.max_retries,
            http_client=DefaultHttpxClient(follow_redirects=False, trust_env=not local),
        ) as client:
            response = client.chat.completions.create(
                model=options.model,
                temperature=0.0,
                max_tokens=options.max_tokens,
                messages=[
                    {
                        "role": "user",
                        "content": [
                            {"type": "image_url", "image_url": {"url": "data:image/png;base64," + data}},
                            {"type": "text", "text": prompt},
                        ],
                    }
                ],
                extra_body=extra,
            )
    except APIStatusError as exc:
        # A gateway error body can echo request contents. Keep it out of progress logs.
        raise RuntimeError(
            f"DeepSeek OCR returned HTTP {exc.status_code}. Check the service, model and API settings."
        ) from None
    except APIError as exc:
        raise RuntimeError(
            f"DeepSeek OCR request failed ({type(exc).__name__}). Check the service and timeout."
        ) from None
    if not response.choices or response.choices[0].finish_reason != "stop":
        raise ValueError("DeepSeek OCR did not finish normally. Check max_tokens and the server log.")
    text = response.choices[0].message.content
    if not isinstance(text, str):
        raise ValueError("DeepSeek OCR returned no page content")
    return text, response.usage.completion_tokens if response.usage else None


def _boxes(value: str) -> list[list[int]]:
    try:
        rows = json.loads(value)
    except (ValueError, RecursionError):
        raise ValueError("Invalid DeepSeek OCR detection JSON") from None
    if not isinstance(rows, list) or not rows:
        raise ValueError("Missing DeepSeek OCR detection coordinates")
    for box in rows:
        if (
            not isinstance(box, list)
            or len(box) != 4
            or any(type(v) is not int for v in box)
            or not (0 <= box[0] < box[2] <= 1000 and 0 <= box[1] < box[3] <= 1000)
        ):
            raise ValueError("Invalid DeepSeek OCR bounding box")
    return rows


def _regions(text: str, *, grounded: bool):
    """Keep text outside tags, attaching a multi-box region's text just once."""
    text = text.replace("\r\n", "\n").replace("\r", "\n").strip().removesuffix("<｜end▁of▁sentence｜>").strip()
    if not text:
        # Route normal, empty completions through the existing blank-page acknowledgement gate.
        return
    markers = list(_REGION.finditer(text))
    if _MARKER.search(_REGION.sub("", text)):
        raise ValueError("Incomplete DeepSeek OCR grounding tags")
    if grounded and not markers:
        raise ValueError(
            "Missing DeepSeek OCR grounding. Preserve special tokens or explicitly set output_mode: markdown."
        )
    before = text[: markers[0].start()].strip() if markers else text
    if before:
        yield "text", None, before
    for index, marker in enumerate(markers):
        end = markers[index + 1].start() if index + 1 < len(markers) else len(text)
        label = marker[1].strip().lower().replace("-", "_").replace(" ", "_")
        body = text[marker.end() : end].strip()
        for number, box in enumerate(_boxes(marker[2])):
            yield label, box, body if number == 0 else ""


def _materialize(
    raw: str,
    image: Image.Image,
    options: DeepSeekOptions,
    page_number: int,
    images_dir: Path | None,
    image_counter: int,
) -> OCRPageResult:
    blocks, assets, markdown = [], [], []
    regions = list(_regions(raw, grounded=options.output_mode == "grounded"))
    for order, (source_label, box, text) in enumerate(regions):
        label = _LABELS.get(source_label, "Text")
        # The native grid ends at 999. Also accept servers returning a 1000 edge.
        normalized = [round(v * 1000 / 999) for v in box] if box and 1000 not in box else box
        pixels = [round(v * dimension / 1000) for v, dimension in zip(normalized, image.size * 2)] if box else None
        if label in {"Image", "Figure"}:
            if pixels[2] <= pixels[0] or pixels[3] <= pixels[1]:
                raise ValueError("Degenerate DeepSeek OCR image crop")
            name = f"page_{page_number:03d}_img_{len(assets) + 1:03d}.png"
            path = f"../images/{name}"
            if images_dir is not None:
                assets.append(
                    {
                        "name": name,
                        "path": path,
                        "bbox": normalized,
                        "bbox_px": pixels,
                        "block_order": order,
                        "nested": False,
                        "alt": "",
                    }
                )
                markdown.append(f"![]({path})")
            # Never use model-supplied paths to read or write an asset.
            text = re.sub(r"^!\[[^\]\n]*\]\([^\n]*?\)\s*", "", text)
        blocks.append(
            {
                "order": order,
                "label": label,
                "source_label": source_label,
                "text": text,
                "bbox": normalized,
                "bbox_px": pixels,
            }
        )
        if text and label not in {"Page-Header", "Page-Footer"}:
            markdown.append(text)
    if blocks and not any(b["text"] or b["label"] in {"Image", "Figure"} for b in blocks):
        raise ValueError("DeepSeek OCR returned an empty layout")
    if images_dir is not None:
        for asset in assets:
            atomic_write_bytes(images_dir / asset["name"], _png(image.crop(asset["bbox_px"])))
    return OCRPageResult(
        markdown="\n\n".join(markdown),
        blocks=blocks,
        raw_text=raw,
        backend="deepseek",
        model=options.model,
        backend_config_sha256=options.fingerprint(),
        page_box=[0, 0, *image.size],
        model_input_size=list(image.size),
        assets=assets,
        image_counter=image_counter + len(assets),
        images=[{"filename": a["name"], "format": "png", "bbox": a["bbox_px"]} for a in assets],
    )


def process_pdf_page(
    pdf_bytes: bytes, config: dict[str, Any], *, page_number: int, images_dir: Path | None, image_counter: int
) -> OCRPageResult:
    options = DeepSeekOptions.read(config)
    image = _render(pdf_bytes, options.dpi)
    raw, tokens = _request(options, image)
    result = _materialize(raw, image, options, page_number, images_dir, image_counter)
    result.token_count = tokens
    return result
