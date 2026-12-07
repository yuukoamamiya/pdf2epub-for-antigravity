"""Read-only inputs for Markdown Subagent validation."""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping

from .batching_service import markdown_files
from .document_roles import TRANSLATION_SPECIAL_ROLES
from .document_roles import resolve_translation_file_role
from .footnote_normalization import endnote_definition_keys
from .subagent_safety import protected_workspace_changes


@dataclass(frozen=True)
class MarkdownValidationRequest:
    output_dir: Path
    task: str
    source_dir: Path
    target_dir: Path
    structural_patterns: Iterable[str] = ()
    create_validated_copy: bool = True
    file_roles: Mapping[str, str] | None = None
    file_role_sources: Mapping[str, Mapping[str, Any]] | None = None
    validate_footnote_normalization: bool = False
    fix_reference_headings: bool = False
    selected_files: Iterable[str] | None = None
    target_language: str | None = None
    allow_review_warnings: bool = False
    human_decision_id: str | None = None
    protected_toc_titles: Iterable[str] | None = ()
    continuation_toc_titles: Mapping[str, Iterable[str]] | None = None
    dynamic_terminology_config: Mapping[str, Any] | None = None
    require_footnote_semantic_review: bool = False
    pre_persist_hook: Callable[[dict[str, Any]], None] | None = None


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
    expected_endnote_keys_by_file: Mapping[str, frozenset[str]] = field(default_factory=dict)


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
    output_dir: Path | MarkdownValidationRequest,
    task: str | None = None,
    source_dir: Path | None = None,
    target_dir: Path | None = None,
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
    protected_toc_titles: Iterable[str] | None = (),
    continuation_toc_titles: Mapping[str, Iterable[str]] | None = None,
    require_footnote_semantic_review: bool = False,
) -> MarkdownValidationContext:
    if isinstance(output_dir, MarkdownValidationRequest):
        req = output_dir
        output_dir = req.output_dir
        task = req.task
        source_dir = req.source_dir
        target_dir = req.target_dir
        structural_patterns = req.structural_patterns
        create_validated_copy = req.create_validated_copy
        file_roles = req.file_roles
        file_role_sources = req.file_role_sources
        validate_footnote_normalization = req.validate_footnote_normalization
        fix_reference_headings = req.fix_reference_headings
        selected_files = req.selected_files
        target_language = req.target_language
        allow_review_warnings = req.allow_review_warnings
        human_decision_id = req.human_decision_id
        protected_toc_titles = req.protected_toc_titles
        continuation_toc_titles = req.continuation_toc_titles
        require_footnote_semantic_review = req.require_footnote_semantic_review
    if task is None or source_dir is None or target_dir is None:
        raise ValueError("task, source_dir, and target_dir are required")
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
    expected_by_file: dict[str, frozenset[str]] = {}
    embedded_files: frozenset[str] = frozenset()
    if task == "polish":
        source_texts_by_name: dict[str, str] = {}
        notes_keys_by_file: dict[str, set[str]] = {}
        for source in sources:
            try:
                text = source.read_text(encoding="utf-8")
            except (OSError, UnicodeError):
                text = ""
            source_texts_by_name[source.name] = text
            if roles.get(source.name) == "notes":
                keys = set(endnote_definition_keys(text, file_role="notes"))
                notes_keys_by_file[source.name] = keys
                expected.update(keys)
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
            toc_path = output_dir / "toc_tree.json"
            progress_path = output_dir / "ocr_markdown" / "tree_progress.json"
            if toc_path.is_file() and progress_path.is_file():
                try:
                    from .refine.endnote_scopes import build_endnote_scope_directory

                    toc_data = json.loads(toc_path.read_text(encoding="utf-8"))
                    progress_data = json.loads(progress_path.read_text(encoding="utf-8"))
                    scope_dir = build_endnote_scope_directory(toc_data, progress_data, all_texts)
                    scopes_map = scope_dir.get("scopes") or {}
                    global_keys: set[str] = set()
                    file_scoped_keys: dict[str, set[str]] = {}
                    assigned_notes: set[str] = set()
                    for scope_info in scopes_map.values():
                        if str(scope_info.get("unit_type") or "").strip().lower() != "notes":
                            continue
                        note_idx = tuple(scope_info.get("index_path") or ())
                        if len(note_idx) < 2:
                            continue
                        parent_prefix = note_idx[:-1]
                        sibling_bodies = {
                            str(f)
                            for cand in scopes_map.values()
                            for f in (cand.get("body_files") or [])
                            if len(tuple(cand.get("index_path") or ())) >= len(parent_prefix)
                            and tuple(cand.get("index_path") or ())[: len(parent_prefix)] == parent_prefix
                        }
                        if not sibling_bodies:
                            continue
                        for nf in (scope_info.get("unit_files") or scope_info.get("notes_files") or []):
                            nf_str = str(nf)
                            if nf_str in notes_keys_by_file:
                                assigned_notes.add(nf_str)
                                for bf in sibling_bodies:
                                    file_scoped_keys.setdefault(bf, set()).update(notes_keys_by_file[nf_str])
                    for nf_str, keys in notes_keys_by_file.items():
                        if nf_str not in assigned_notes:
                            global_keys.update(keys)
                    if assigned_notes:
                        expected = global_keys
                        for bf, skeys in file_scoped_keys.items():
                            expected_by_file[bf] = frozenset(global_keys | skeys)
                except (OSError, UnicodeError, json.JSONDecodeError, ValueError, TypeError):
                    pass
    titles = tuple(dict.fromkeys(str(t).strip() for t in (protected_toc_titles or ()) if str(t).strip()))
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
        expected_endnote_keys_by_file=expected_by_file,
    )
    return MarkdownValidationContext(
        paths, sources, selected is not None, create_validated_copy,
        allow_review_warnings, human_decision_id, options, _manifest_snapshot(output_dir, task),
    )
