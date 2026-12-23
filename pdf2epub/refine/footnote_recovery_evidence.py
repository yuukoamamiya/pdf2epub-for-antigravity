"""Page spans and block identity shared by footnote recovery and admission."""

from __future__ import annotations

import json
import re
from typing import Any, Mapping

from ..workflow_contracts import sha256_bytes

_NUMBERED_LINE_PREFIX_RE = re.compile(r"^\s*(?:[-*+]\s+)?(?P<key>\d{1,3})[.)](?:\\)?\s+")
_SECTION_HEADING_LABEL_RE = re.compile(r"(?:^section[\s_-]*header$|^title$|^heading$)", re.IGNORECASE)
_HTML_TAG_RE = re.compile(r"<[^>]+>")


def _strip_html_tags(value: Any) -> str:
    """Strip inline HTML tags for plain-alphanumeric signature matching."""
    return _HTML_TAG_RE.sub(" ", str(value or ""))


def _chapter_page_range(
    record: Mapping[str, Any],
    records: list[Mapping[str, Any]],
) -> tuple[int, int]:
    """Return the inclusive page span across all parts of the record's chapter."""
    start = int(record.get("start_page") or 0)
    end = int(record.get("end_page") or 0)
    chapter_id = str(record.get("chapter_id") or "")
    if not chapter_id:
        return start, end
    starts = [
        int(item.get("start_page") or 0)
        for item in records
        if str(item.get("chapter_id") or "") == chapter_id and int(item.get("start_page") or 0) > 0
    ]
    ends = [
        int(item.get("end_page") or 0)
        for item in records
        if str(item.get("chapter_id") or "") == chapter_id and int(item.get("end_page") or 0) > 0
    ]
    if starts and ends:
        return min(starts), max(ends)
    return start, end


def _block_content_hash(block: Mapping[str, Any]) -> str:
    content = {key: str(block.get(key) or "") for key in ("text", "html", "label")}
    return sha256_bytes(
        json.dumps(content, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    )


def _sidecar_block_digest(sidecar_sha256: Any, block: Mapping[str, Any]) -> str:
    return sha256_bytes(
        json.dumps(
            {"sidecar_sha256": sidecar_sha256, "block": block},
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
    )
