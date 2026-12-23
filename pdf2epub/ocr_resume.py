"""Check page sidecars and recover the page queue from OCR progress."""

import json
from pathlib import Path
from typing import Any, Dict, Optional

from loguru import logger

from .ocr_progress import (
    OCR_PROGRESS_SCHEMA_VERSION,
    load_progress,
    new_progress,
    normalize_progress,
)
from .workflow_contracts import sha256_file, sha256_text


def _load_page_sidecar(path: Path) -> Optional[Dict[str, Any]]:
    """Load a layout sidecar when the primary backend provides one."""
    try:
        value = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError):
        return None
    return value if isinstance(value, dict) else None


def _page_artifacts_are_complete(pages_dir: Path, page_number: int, *, progress: dict | None = None) -> bool:
    """Return whether a visual-OCR page has its completion artifacts."""
    markdown_path = pages_dir / f"page_{page_number:03d}.md"
    sidecar_path = pages_dir / f"page_{page_number:03d}.ocr.json"
    if not markdown_path.is_file() or not sidecar_path.is_file():
        return False
    try:
        sidecar = json.loads(sidecar_path.read_text(encoding="utf-8"))
        markdown = markdown_path.read_text(encoding="utf-8")
    except (OSError, UnicodeError, json.JSONDecodeError):
        return False
    if not isinstance(sidecar, dict):
        return False
    if progress and progress.get("backend_config_sha256"):
        if (sidecar.get("backend") != progress["backend"]
                or sidecar.get("backend_config_sha256") != progress["backend_config_sha256"]
                or sidecar.get("source_pdf_sha256") != progress["source_sha256"]
                or sidecar.get("markdown_sha256") != sha256_text(markdown)
                or not isinstance(sidecar.get("blocks"), list)):
            return False
        assets = sidecar.get("assets")
        if not isinstance(assets, list):
            return False
        for index, asset in enumerate(assets, 1):
            name = f"page_{page_number:03d}_img_{index:03d}.png"
            if not isinstance(asset, dict) or asset.get("name") != name or not (pages_dir.parent / "images" / name).is_file():
                return False
    return (
        sidecar.get("page_number") == page_number
        and isinstance(sidecar.get("formats"), dict)
        and sidecar["formats"].get("markdown") == markdown_path.name
    )


def count_tokens(text: str) -> int:
    """Estimate token count for text.

    Uses a simple approximation: ~4 characters per token for English,
    ~2 characters per token for CJK languages.
    """
    # Simple heuristic: check if text contains CJK characters
    import re
    cjk_pattern = re.compile(r'[\u4e00-\u9fff\u3040-\u309f\u30a0-\u30ff]')
    has_cjk = bool(cjk_pattern.search(text))

    if has_cjk:
        # CJK languages: ~2 chars per token
        return len(text) // 2
    else:
        # English: ~4 chars per token
        return len(text) // 4


def _resume_page_progress(
    pages_dir: Path,
    *,
    ocr_pdf: Path,
    backend: str,
    resume: bool,
    start_page: int,
    end_page: Optional[int],
    total_pages: int,
    retry_pages: Optional[list[int]],
    backend_config_sha256: str | None = None,
) -> tuple[Dict[str, Any], Dict[str, Any], int]:
    """Load the page checkpoint, apply retry pages, and clamp the range."""
    source_sha256 = sha256_file(ocr_pdf)
    progress_file = pages_dir / "ocr_progress.json"
    page_stats_file = pages_dir / "page_stats.json"

    progress = None
    page_stats: Dict[str, Any] = {}
    if resume and progress_file.exists():
        progress = load_progress(progress_file)
        if progress is None:
            logger.warning(
                "OCR progress is invalid; rebuilding the checkpoint and rechecking all pages"
            )
        else:
            try:
                recorded_total_pages = int(progress.get("total_pages", 0) or 0)
            except (TypeError, ValueError):
                recorded_total_pages = 0
            if (
                progress.get("schema_version") != OCR_PROGRESS_SCHEMA_VERSION
                or progress.get("source_sha256") != source_sha256
                or recorded_total_pages != total_pages
                or str(progress.get("backend", "")).strip().lower() != backend
                or (backend_config_sha256 and progress.get("backend_config_sha256") != backend_config_sha256)
            ):
                logger.warning(
                    "OCR checkpoint provenance changed; existing page files will be reprocessed"
                )
                progress = None
            else:
                progress = normalize_progress(progress, total_pages)
                logger.info(
                    f"Resuming from progress: {len(progress['pages_processed'])} pages already processed"
                )

    if progress is None:
        progress = new_progress(
            source_sha256=source_sha256,
            total_pages=total_pages,
            backend=backend,
        )

    if page_stats_file.exists() and progress.get("pages_processed"):
        try:
            loaded_stats = json.loads(page_stats_file.read_text(encoding="utf-8"))
            if isinstance(loaded_stats, dict):
                page_stats = loaded_stats
        except (OSError, UnicodeError, json.JSONDecodeError):
            logger.warning("page_stats.json is invalid; rebuilding page statistics")

    if end_page is None:
        end_page = total_pages

    end_page = min(end_page, total_pages)

    forced_pages = {
        int(page)
        for page in (retry_pages or [])
        if isinstance(page, int) and not isinstance(page, bool)
    }
    invalid_forced_pages = sorted(
        page for page in forced_pages if page < 1 or page > total_pages
    )
    if invalid_forced_pages:
        raise ValueError(
            f"retry_pages contains page(s) outside the PDF range: {invalid_forced_pages}"
        )
    outside_requested_range = sorted(
        page for page in forced_pages if page < start_page or page > end_page
    )
    if outside_requested_range:
        raise ValueError(
            "retry_pages must fall within the requested OCR range: "
            f"{outside_requested_range}"
        )
    if forced_pages:
        progress["pages_processed"] = [
            page for page in progress["pages_processed"] if page not in forced_pages
        ]
        progress["failed_pages"] = [
            page for page in progress["failed_pages"] if page not in forced_pages
        ]
        progress["empty_pages"] = [
            page for page in progress["empty_pages"] if page not in forced_pages
        ]
        progress["allowed_empty_pages"] = [
            page
            for page in progress["allowed_empty_pages"]
            if page not in forced_pages
        ]
        for page in forced_pages:
            page_stats.pop(str(page), None)

    progress["requested_start_page"] = start_page
    progress["requested_end_page"] = end_page
    progress["source_sha256"] = source_sha256
    progress["total_pages"] = total_pages
    progress["backend"] = backend
    if backend_config_sha256:
        progress["backend_config_sha256"] = backend_config_sha256
    progress["schema_version"] = OCR_PROGRESS_SCHEMA_VERSION
    progress["retry_pages"] = sorted(forced_pages)

    return progress, page_stats, end_page


def _collect_pages_to_process(
    pages_dir: Path,
    output_dir: Path,
    *,
    start_page: int,
    end_page: int,
    resume: bool,
    progress: Dict[str, Any],
    page_stats: Dict[str, Any],
) -> list[int]:
    """Collect pending pages and backfill missing token statistics."""
    # Determine pages to process
    pages_to_process = []
    for page_num in range(start_page, end_page + 1):
        page_file = pages_dir / f"page_{page_num:03d}.md"

        # Check if already processed
        if resume and page_num in progress['pages_processed']:
            if _page_artifacts_are_complete(pages_dir, page_num, progress=progress):
                # Update stats if not already recorded
                if str(page_num) not in page_stats:
                    with open(page_file, 'r', encoding='utf-8') as f:
                        existing_content = f.read()
                    token_count = count_tokens(existing_content)
                    page_stats[str(page_num)] = {
                        'tokens': token_count,
                        'file': (page_file.relative_to(output_dir)).as_posix(),
                        'char_count': len(existing_content)
                    }
                logger.debug(f"Skipping page {page_num} (already processed)")
                continue
            else:
                logger.warning(
                    f"Page {page_num} is marked processed but its artifacts are incomplete; reprocessing"
                )
                progress['pages_processed'].remove(page_num)

        pages_to_process.append(page_num)

    return pages_to_process
