"""Read-only inputs for Markdown Subagent validation."""
from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable, Mapping

from .batching_service import markdown_files
from .document_roles import TRANSLATION_SPECIAL_ROLES
from .document_roles import resolve_translation_file_role
from .footnote_normalization import endnote_definition_keys
from .subagent_safety import protected_workspace_changes


@dataclass(frozen=True)
class ManifestReviewSnapshot:
    files: frozenset[str]
    keys: frozenset[tuple[str, str]]
    protected_workspace_blocked: tuple[str, ...]


@dataclass(frozen=True)
class MarkdownValidationPaths:
    output_dir: Path
    source_dir: Path
    target_dir: Path
    validated_dir: Path
    report_path: Path


@dataclass(frozen=True)
class MarkdownAuditOptions:
    task: str
    structural_patterns: tuple[str, ...]
    file_roles: Mapping[str, str]
    file_role_sources: Mapping[str, Mapping[str, Any]]
    invalid_file_roles: Mapping[str, str]
    validate_footnote_normalization: bool
    fix_reference_headings: bool
    target_language: str | None
    protected_toc_titles: tuple[str, ...]
    continuation_toc_titles: Mapping[str, frozenset[str]]
    expected_endnote_keys: frozenset[str]
    require_footnote_semantic_review: bool
    embedded_endnote_files: frozenset[str] = frozenset()


@dataclass(frozen=True)
class MarkdownValidationContext:
    paths: MarkdownValidationPaths
    sources: tuple[Path, ...]
    partial: bool
    create_validated_copy: bool
    allow_review_warnings: bool
    human_decision_id: str | None
    options: MarkdownAuditOptions
    review_snapshot: ManifestReviewSnapshot


def _manifest_snapshot(output_dir: Path, task: str) -> ManifestReviewSnapshot:
    path = output_dir / f"{task}_subagent_manifest.json"
    files: set[str] = set()
    keys: set[tuple[str, str]] = set()
    blocked: list[str] = []
    if path.is_file():
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(data, Mapping):
                previous = data.get("previous_review_required", {})
                if isinstance(previous, Mapping):
                    for raw_name, items in previous.items():
                        name = str(raw_name)
                        if not name.strip():
                            continue
                        files.add(name)
                        if isinstance(items, list):
                            keys.update(
                                (name, str(item["kind"]))
                                for item in items
                                if isinstance(item, Mapping) and item.get("kind")
                            )
                blocked = protected_workspace_changes(
                    output_dir, data.get("protected_workspace", {})
                )
        except (OSError, json.JSONDecodeError, UnicodeError):
            pass
    return ManifestReviewSnapshot(frozenset(files), frozenset(keys), tuple(blocked))


def load_markdown_validation_context(
    output_dir: Path,
    task: str,
    source_dir: Path,
    target_dir: Path,
    *,
    structural_patterns: Iterable[str] = (),
    create_validated_copy: bool = True,
    file_roles: Mapping[str, str] | None = None,
    file_role_sources: Mapping[str, Mapping[str, Any]] | None = None,
    validate_footnote_normalization: bool = False,
    fix_reference_headings: bool = False,
    selected_files: Iterable[str] | None = None,
    target_language: str | None = None,
    allow_review_warnings: bool = False,
    human_decision_id: str | None = None,
    protected_toc_titles: Iterable[str] = (),
    continuation_toc_titles: Mapping[str, Iterable[str]] | None = None,
    require_footnote_semantic_review: bool = False,
) -> MarkdownValidationContext:
    output_dir, source_dir, target_dir = map(Path, (output_dir, source_dir, target_dir))
    all_sources = markdown_files(source_dir)
    selected = None if selected_files is None else {str(name) for name in selected_files}
    if selected is not None:
        unknown = sorted(selected - {p.name for p in all_sources})
        if unknown:
            raise ValueError(f"Unknown Markdown source file(s): {', '.join(unknown)}")
    sources = tuple(p for p in all_sources if selected is None or p.name in selected)
    roles = {
        str(name): str(role).strip().lower()
        for name, role in (file_roles or {}).items()
        if str(role).strip().lower() in TRANSLATION_SPECIAL_ROLES
    }
    role_sources = {
        str(name): dict(value) for name, value in (file_role_sources or {}).items()
        if str(name) in {source.name for source in sources} and isinstance(value, Mapping)
    }
    for source in sources:
        try:
            text = source.read_text(encoding="utf-8")
        except (OSError, UnicodeError):
            text = ""
        resolved, reason = resolve_translation_file_role(
            source.name, text, declared_role=roles.get(source.name),
            declared_source=role_sources.get(source.name),
        )
        if resolved in TRANSLATION_SPECIAL_ROLES:
            roles[source.name] = resolved
            if reason:
                role_sources[source.name] = reason
    invalid_roles = {
        str(name): str(role).strip().lower()
        for name, role in (file_roles or {}).items()
        if str(role).strip() and str(role).strip().lower() not in TRANSLATION_SPECIAL_ROLES
    }
    expected: set[str] = set()
    embedded_files: frozenset[str] = frozenset()
    if task == "polish":
        source_texts_by_name: dict[str, str] = {}
        for source in sources:
            try:
                text = source.read_text(encoding="utf-8")
            except (OSError, UnicodeError):
                text = ""
            source_texts_by_name[source.name] = text
            if roles.get(source.name) == "notes":
                expected.update(endnote_definition_keys(text, file_role="notes"))
        if expected:
            import re
            from .footnote_normalization import _NOTE_HEADING_RE, _MARKDOWN_DEF_RE
            from .refine.endnote_normalization import _scan_embedded_note_segments

            all_texts = dict(source_texts_by_name)
            for p in all_sources:
                if p.name not in all_texts:
                    try:
                        all_texts[p.name] = p.read_text(encoding="utf-8")
                    except (OSError, UnicodeError):
                        continue
            _, _, embedded_set, _ = _scan_embedded_note_segments(all_texts, roles)
            embedded_chapters = {
                re.sub(r"\.part\d+$", "", fn.rsplit("/", 1)[-1].rsplit(".", 1)[0])
                for fn in embedded_set
            }
            for fn, txt in all_texts.items():
                if roles.get(fn) in {"notes", "bibliography", "index"}:
                    continue
                if any(_NOTE_HEADING_RE.match(ln.strip()) for ln in txt.splitlines()) and _MARKDOWN_DEF_RE.search(txt):
                    embedded_chapters.add(
                        re.sub(r"\.part\d+$", "", fn.rsplit("/", 1)[-1].rsplit(".", 1)[0])
                    )
            embedded_files = frozenset(
                fn
                for fn in all_texts
                if roles.get(fn) not in {"notes", "bibliography", "index"}
                and re.sub(r"\.part\d+$", "", fn.rsplit("/", 1)[-1].rsplit(".", 1)[0]) in embedded_chapters
            )
    titles = tuple(dict.fromkeys(str(t).strip() for t in protected_toc_titles if str(t).strip()))
    continuation = {
        str(name): frozenset(str(t).strip() for t in values if str(t).strip())
        for name, values in (continuation_toc_titles or {}).items()
        if str(name).strip() and values is not None
    }
    paths = MarkdownValidationPaths(
        output_dir, source_dir, target_dir, target_dir / "validated",
        output_dir / (f"{task}_file_validation.json" if selected is not None else f"{task}_validation.json"),
    )
    options = MarkdownAuditOptions(
        task, tuple(structural_patterns), roles, role_sources, invalid_roles,
        validate_footnote_normalization, fix_reference_headings, target_language,
        titles, continuation, frozenset(expected), require_footnote_semantic_review,
        embedded_endnote_files=embedded_files,
    )
    return MarkdownValidationContext(
        paths, sources, selected is not None, create_validated_copy,
        allow_review_warnings, human_decision_id, options, _manifest_snapshot(output_dir, task),
    )
