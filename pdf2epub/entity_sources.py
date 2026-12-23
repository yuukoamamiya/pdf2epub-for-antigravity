"""Source selection, safe workspace paths and snapshot validation for entity reviews."""
from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from typing import Any, Mapping

from .document_roles import infer_translation_file_role
from .workflow_contracts import sha256_file

ENTITY_SOURCE_FILTER_VERSION = 1
EPUB_ENTITY_EXCLUDED_ROLES = frozenset({"index", "bibliography", "copyright", "cover"})


def entity_source_selection(source_dir: Path, source_stage: str) -> tuple[list[Path], list[Path]]:
    """Select entity-extraction units and deterministic EPUB exclusions."""
    source_dir = Path(source_dir)
    all_files = sorted(source_dir.glob("*.md"))
    if source_stage != "epub-compressed":
        return all_files, []
    active_names: set[str] = set()
    for mapping_path in sorted(source_dir.glob("*.mapping.json")):
        stem = mapping_path.name[: -len(".mapping.json")]
        try:
            mapping = json.loads(mapping_path.read_text(encoding="utf-8"))
        except (OSError, UnicodeError, json.JSONDecodeError):
            mapping = {}
        parts = mapping.get("translation_parts")
        if isinstance(parts, list) and parts:
            active_names.update(str(name) for name in parts)
        else:
            active_names.add(f"{stem}.md")
    if active_names:
        all_files = [path for path in all_files if path.name in active_names]
    included, excluded = [], []
    for path in all_files:
        (excluded if infer_translation_file_role(path.name) in EPUB_ENTITY_EXCLUDED_ROLES else included).append(path)
    return included, excluded


def _safe_source_path(output_dir: Path, source_dir: Path, name: str) -> Path | None:
    """Accept only selected direct Markdown children inside the book workspace."""
    if Path(name).name != name or name in {".", ".."} or not name.endswith(".md"):
        return None
    root = Path(output_dir).resolve()
    parent = Path(source_dir)
    try:
        parent.resolve().relative_to(root)
        candidate = parent / name
        candidate.resolve().relative_to(root)
    except (OSError, ValueError):
        return None
    if candidate.is_symlink():
        return None
    is_junction = getattr(candidate, "is_junction", None)
    if is_junction and is_junction():
        return None
    return candidate


def _safe_output_path(output_dir: Path, relative: str) -> Path | None:
    if Path(relative).is_absolute() or ".." in Path(relative).parts:
        return None
    root = Path(output_dir).resolve()
    candidate = root / relative
    try:
        candidate.resolve().relative_to(root)
    except (OSError, ValueError):
        return None
    current = root
    for part in Path(relative).parts:
        current = current / part
        if current.is_symlink() or (getattr(current, "is_junction", None) and current.is_junction()):
            return None
    return candidate


def _format_identity(path: Path) -> str:
    """Hash ordered Markdown content with line-ending/spacing-only differences removed.

    Paragraph order, paragraph boundaries, headings, list markers, and markup remain
    significant. This intentionally does not treat reordered prose as equivalent.
    """
    text = path.read_text(encoding="utf-8").replace("\r\n", "\n").replace("\r", "\n")
    blocks: list[str] = []
    current: list[str] = []
    fence_char = ""
    fence_length = 0
    in_footnote = False

    def prose_line(line: str) -> str:
        # Keep inline-code payload byte-for-byte while normalizing surrounding prose.
        chunks = re.split(r"(`+[^`]*`+)", line)
        return "".join(chunk if chunk.startswith("`") else re.sub(r"\s+", " ", chunk) for chunk in chunks)

    for line in text.split("\n"):
        stripped = line.strip()
        fence_match = re.match(r"^(`{3,}|~{3,})", stripped)
        if fence_char:
            blocks.append(line)
            if fence_match:
                marker = fence_match.group(1)
                if marker[0] == fence_char and len(marker) >= fence_length:
                    fence_char, fence_length = "", 0
            continue
        if fence_match:
            if current:
                blocks.append(" ".join(current))
                current = []
            marker = fence_match.group(1)
            fence_char, fence_length = marker[0], len(marker)
            blocks.append(line)
            continue
        if not stripped:
            if current:
                blocks.append(" ".join(current))
                current = []
            in_footnote = False
            continue
        indent = len(line) - len(line.lstrip(" \t"))
        is_footnote_def = bool(re.match(r"^\[\^[^]]+\]:", stripped))
        if indent >= 4 or (indent >= 2 and in_footnote):
            if current:
                blocks.append(" ".join(current))
                current = []
            blocks.append(line)
            in_footnote = False
        elif is_footnote_def:
            if current:
                blocks.append(" ".join(current))
                current = []
            blocks.append(line[:indent] + prose_line(stripped))
            in_footnote = True
        elif re.match(r"^(#{1,6}\s|>\s?|[-+*]\s|\d+[.)]\s|\|)", stripped):
            if current:
                blocks.append(" ".join(current))
                current = []
            blocks.append(line[:indent] + prose_line(stripped))
            in_footnote = False
        else:
            current.append(prose_line(stripped))
            in_footnote = False
    if current:
        blocks.append(" ".join(current))
    return hashlib.sha256("\n\n".join(blocks).encode("utf-8")).hexdigest()


def _inventory(output_dir: Path, source_dir: Path, source_stage: str) -> tuple[dict[str, str], dict[str, str], list[str], list[str]]:
    included, excluded = entity_source_selection(source_dir, source_stage)
    raw: dict[str, str] = {}
    semantic: dict[str, str] = {}
    for path in included:
        safe = _safe_source_path(output_dir, source_dir, path.name)
        if safe is None or not safe.is_file():
            raise ValueError(f"unsafe or missing entity source unit: {path.name}")
        raw[path.name] = sha256_file(safe)
        semantic[path.name] = _format_identity(safe)
    return raw, semantic, [p.name for p in included], [p.name for p in excluded]


def _snapshot_id(source_dir: str, source_stage: str, source_language: str, target_language: str, semantic: Mapping[str, str]) -> str:
    payload = {"source_dir": source_dir, "source_stage": source_stage, "source_language": source_language,
               "target_language": target_language, "semantic_source_sha256": dict(sorted(semantic.items()))}
    return hashlib.sha256(json.dumps(payload, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()).hexdigest()


def validate_entity_source_manifest(manifest: Mapping[str, Any], output_dir: Path, source_dir: Path) -> list[str]:
    """Validate the exact prepared inventory and source snapshot."""
    output_dir, source_dir = Path(output_dir), Path(source_dir)
    try:
        expected_dir = source_dir.resolve().relative_to(output_dir.resolve()).as_posix()
    except ValueError:
        return ["entity source directory is outside the book output directory"]
    errors: list[str] = []
    if Path(str(manifest.get("source_dir") or "")).as_posix() != expected_dir:
        errors.append("entity source directory changed after extraction")
    if manifest.get("source_stage") == "epub-compressed" and manifest.get("source_filter_version") != ENTITY_SOURCE_FILTER_VERSION:
        errors.append("entity source filter version is stale")
    try:
        raw, semantic, names, excluded = _inventory(output_dir, source_dir, str(manifest.get("source_stage") or ""))
    except (OSError, UnicodeError, ValueError) as exc:
        return errors + [str(exc)]
    if set(manifest.get("files", [])) != set(names) or set(manifest.get("excluded_files", [])) != set(excluded):
        errors.append("entity source file set changed after extraction")
    if manifest.get("source_sha256") != raw:
        errors.append("entity source snapshot changed after extraction")
    if manifest.get("semantic_source_sha256") != semantic:
        errors.append("entity semantic source snapshot changed after extraction")
    if manifest.get("schema_version", 1) == 2:
        pair = (manifest.get("source_language"), manifest.get("target_language"))
        if not all(isinstance(value, str) and value.strip() for value in pair) or manifest.get("snapshot_id") != _snapshot_id(
            expected_dir, manifest.get("source_stage"), *pair, semantic
        ):
            errors.append("entity language or source snapshot changed after preparation")
    pending = manifest.get("pending_files", [])
    if not isinstance(pending, list) or manifest.get("assigned_files") != pending or not set(pending).issubset(names):
        errors.append("entity review assignment is invalid")
    context_files = manifest.get("context_files", {})
    context_hashes = manifest.get("context_sha256", {})
    if not isinstance(context_files, Mapping) or not isinstance(context_hashes, Mapping):
        errors.append("entity bounded context manifest is invalid")
    else:
        for relative in (path for paths in context_files.values() if isinstance(paths, list) for path in paths):
            safe = _safe_output_path(output_dir, str(relative))
            if safe is None or not safe.is_file() or context_hashes.get(relative) != sha256_file(safe):
                errors.append(f"entity bounded context changed or escapes workspace: {relative}")
    return errors
