"""Build-time validation for centralized endnotes and scope boundaries."""
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Dict, List, Optional

from ..utils.inventory import (
    MarkdownInventory,
    build_markdown_inventory,
    read_markdown_text,
)
from ..workflow_contracts import sha256_text

_MD_DEFINITION_KEY_RE = re.compile(r"^[ \t]*\[\^(?P<key>[^]]+)\]:")
_NUM_DEFINITION_KEY_RE = re.compile(
    r"^[ \t]{0,3}(?:[-*+][ \t]+)?(?P<key>\d+)[ \t]*[.)。：:][ \t]+"
)


def has_notes_chapter(chapters: List[Dict]) -> bool:
    """Check if any chapter in the TOC tree has type ``'notes'``."""
    for chapter in chapters:
        if chapter.get("type") == "notes":
            return True
        children = chapter.get("children")
        if children and has_notes_chapter(children):
            return True
    return False


def markdown_text(
    path: Path,
    inventory: Optional[MarkdownInventory] = None,
) -> Optional[str]:
    """Return Markdown text from an inventory, falling back to a cached read."""
    if inventory:
        entry = inventory.get(Path(path).name)
        if entry is not None:
            return entry[0]
    return read_markdown_text(path)


def _collect_structure_markdown_texts(
    structure: List[Dict],
    inventory: MarkdownInventory,
) -> tuple[dict[str, str], dict[str, str]]:
    """Collect ``source_texts`` and normalized ``file_roles`` across TOC structure."""
    source_texts: dict[str, str] = {}
    file_roles: dict[str, str] = {}

    def visit(entries: List[Dict]) -> None:
        for entry in entries:
            role = str(entry.get("type") or "").strip().lower()
            part_files = entry.get("part_files") or (
                [entry["file_path"]] if entry.get("file_path") else []
            )
            for part_file in part_files:
                path = Path(part_file)
                text = markdown_text(path, inventory)
                if text is None:
                    continue
                name = path.name
                source_texts[name] = text
                if role:
                    file_roles[name] = role
            visit(entry.get("children") or [])

    visit(structure)
    return source_texts, file_roles


def _owner_inline_counts(text: str) -> dict[tuple[str, str], int]:
    """Count inline endnote candidates per owning definition key in ``text``."""
    from ..refine.endnote_review import inline_endnote_candidates
    from ..refine.endnote_scopes import markdown_fence_mask

    counts: dict[tuple[str, str], int] = {}
    owner = ""
    lines = text.splitlines()
    fenced = markdown_fence_mask(lines)
    for line_number, line in enumerate(lines, 1):
        if fenced[line_number - 1]:
            continue
        definition = _MD_DEFINITION_KEY_RE.match(line)
        if definition is None:
            definition = _NUM_DEFINITION_KEY_RE.match(line)
        if definition is not None:
            owner = definition.group("key")
        if not owner:
            continue
        for candidate in inline_endnote_candidates(line, line_number):
            token = (owner, str(candidate.get("key") or ""))
            counts[token] = counts.get(token, 0) + 1
    return counts


def _verify_stage_receipt_hashes(
    output_dir: Path,
    markdown_dir: Optional[Path],
    translated: bool,
    config: Optional[Dict],
    source_texts: dict[str, str],
    file_roles: dict[str, str],
    receipt: dict,
    decision_validation: dict,
) -> bool:
    """Verify footnote, polish, and translate receipts match current build inputs."""
    from ..refine.footnote_contracts import FOOTNOTE_PREPARE_SCHEMA_VERSION
    from ..refine.footnote_status import (
        FOOTNOTE_NORMALIZATION_SCHEMA_VERSION,
        footnote_normalization_status,
    )
    from ..validation_receipts import validation_receipt_is_current

    normalization_current = (
        footnote_normalization_status(output_dir, config=config).get("current") is True
    )
    endnote_defs = decision_validation.get("endnote_definitions") or {}
    hashes_match = (
        normalization_current
        and receipt.get("valid") is True
        and receipt.get("status") == "validated"
        and receipt.get("schema_version") == FOOTNOTE_NORMALIZATION_SCHEMA_VERSION
        and decision_validation.get("valid") is True
        and endnote_defs.get("valid") is True
        and endnote_defs.get("schema_version") == 2
        and decision_validation.get("schema_version") == FOOTNOTE_PREPARE_SCHEMA_VERSION
    )
    if not hashes_match:
        return False

    target_hashes = receipt.get("target_sha256", {})
    normalized_dir = output_dir / "footnote_normalized"
    polished_dir = output_dir / "polished_markdown" / "validated"
    translated_dir = output_dir / "translated" / "validated"
    build_dir = Path(markdown_dir) if markdown_dir is not None else normalized_dir
    if build_dir.resolve() == normalized_dir.resolve():
        for name, role in file_roles.items():
            if role != "notes":
                continue
            text = source_texts.get(name)
            if (
                name not in target_hashes
                or text is None
                or sha256_text(text) != target_hashes[name]
            ):
                return False
        return True

    hashes_match = validation_receipt_is_current(
        output_dir / "polish_validation.json",
        normalized_dir,
        polished_dir,
        task="polish",
        output_dir=output_dir,
        config=config,
    )
    expected_dir = polished_dir
    if translated:
        hashes_match = hashes_match and validation_receipt_is_current(
            output_dir / "translate_validation.json",
            polished_dir,
            translated_dir,
            task="translate",
        )
        expected_dir = translated_dir
    return hashes_match and build_dir.resolve() == expected_dir.resolve()


def _load_reviewed_endnote_continuations(
    output_dir: Optional[Path],
    markdown_dir: Optional[Path],
    translated: bool,
    config: Optional[Dict],
    source_texts: dict[str, str],
    file_roles: dict[str, str],
) -> list[dict]:
    """Load verified inline continuation allowances when receipts match build inputs."""
    if output_dir is None:
        return []
    output_root = Path(output_dir)
    try:
        receipt = json.loads(
            (output_root / "footnote_normalization.json").read_text(encoding="utf-8")
        )
        decision_validation = json.loads(
            (output_root / "footnote_decision_validation.json").read_text(
                encoding="utf-8"
            )
        )
        if not _verify_stage_receipt_hashes(
            output_root,
            markdown_dir,
            translated,
            config,
            source_texts,
            file_roles,
            receipt,
            decision_validation,
        ):
            return []
        endnote_decisions = (
            decision_validation.get("endnote_definitions") or {}
        ).get("decisions", [])
        approved_items = [
            item
            for item in endnote_decisions
            if isinstance(item, dict)
            and item.get("kind") == "inline"
            and item.get("role") == "continuation"
        ]
        approved_key_counts: dict[tuple[str, str], int] = {}
        for item in approved_items:
            token = (str(item.get("file") or ""), str(item.get("key") or ""))
            approved_key_counts[token] = approved_key_counts.get(token, 0) + 1

        normalized_dir = output_root / "footnote_normalized"
        normalized_inventory: dict[str, str] = {}
        reviewed_continuations: list[dict] = []
        for name, key in approved_key_counts:
            norm_text = normalized_inventory.get(name)
            if norm_text is None:
                norm_text = (normalized_dir / name).read_text(encoding="utf-8")
                normalized_inventory[name] = norm_text
            source_by_owner = _owner_inline_counts(norm_text)
            source_total = sum(
                count
                for (_owner, raw_key), count in source_by_owner.items()
                if raw_key == key
            )
            if source_total != approved_key_counts[(name, key)]:
                return []
            for (owner_key, inline_key), expected_occurrences in source_by_owner.items():
                if inline_key != key or not expected_occurrences:
                    continue
                final_text = source_texts.get(name, "")
                target_count = _owner_inline_counts(final_text).get(
                    (owner_key, inline_key), 0
                )
                if target_count != expected_occurrences:
                    return []
                reviewed_continuations.append(
                    {
                        "file": name,
                        "owner_key": owner_key,
                        "key": inline_key,
                        "occurrences": expected_occurrences,
                    }
                )
        return reviewed_continuations
    except (OSError, UnicodeError, json.JSONDecodeError, TypeError, ValueError):
        return []


def _validate_endnotes_by_scope(
    structure: List[Dict],
    source_texts: Dict[str, str],
    file_roles: Dict[str, str],
    reviewed_continuations: List[Dict],
    inventory: Dict[str, Path],
    markdown_text_fn,
    validate_fn,
) -> dict:
    """Validate global notes against the whole book and nested notes within their owning chapter."""
    def entry_file_names(entry: Dict) -> List[str]:
        names: List[str] = []
        part_files = entry.get("part_files") or (
            [entry["file_path"]] if entry.get("file_path") else []
        )
        for part_file in part_files:
            path = Path(part_file)
            if markdown_text_fn(path, inventory) is not None or path.name in source_texts:
                names.append(path.name)
        return names

    def subtree_file_names(entry: Dict) -> set[str]:
        names = set(entry_file_names(entry))
        for child in entry.get("children") or []:
            names.update(subtree_file_names(child))
        return names

    global_note_files: set[str] = set()
    scoped_groups: List[tuple[set[str], set[str]]] = []

    def collect_scopes(entries: List[Dict], parent: Optional[Dict] = None) -> None:
        direct_note_files: set[str] = set()
        for entry in entries:
            role = str(entry.get("type") or "").strip().lower()
            if role == "notes":
                direct_note_files.update(entry_file_names(entry))
            collect_scopes(entry.get("children") or [], parent=entry)
        if direct_note_files:
            if parent is None:
                global_note_files.update(direct_note_files)
            else:
                scoped_groups.append((subtree_file_names(parent), direct_note_files))

    collect_scopes(structure)

    if not scoped_groups:
        return validate_fn(
            source_texts,
            file_roles,
            reviewed_inline_continuations=reviewed_continuations,
        )

    all_definition_keys: set[str] = set()
    all_errors: List[str] = []
    seen_errors: set[str] = set()

    def merge_result(result: dict) -> None:
        all_definition_keys.update(result.get("definition_keys") or [])
        for err in result.get("errors") or []:
            if err not in seen_errors:
                seen_errors.add(err)
                all_errors.append(err)

    if global_note_files:
        global_roles = {
            name: ("notes" if name in global_note_files else "")
            for name in source_texts
        }
        global_conts = [
            item
            for item in reviewed_continuations
            if str(item.get("file") or "") in global_note_files
        ]
        merge_result(
            validate_fn(
                source_texts,
                global_roles,
                reviewed_inline_continuations=global_conts,
            )
        )

    for scope_files, note_files in scoped_groups:
        scope_texts = {
            name: source_texts[name]
            for name in sorted(scope_files)
            if name in source_texts
        }
        scope_roles = {
            name: ("notes" if name in note_files else "")
            for name in scope_texts
        }
        scope_conts = [
            item
            for item in reviewed_continuations
            if str(item.get("file") or "") in note_files
        ]
        merge_result(
            validate_fn(
                scope_texts,
                scope_roles,
                reviewed_inline_continuations=scope_conts,
            )
        )

    return {
        "valid": not all_errors,
        "definition_keys": sorted(all_definition_keys),
        "errors": all_errors,
    }


def validate_centralized_endnotes_for_build(
    structure: List[Dict],
    output_dir: Optional[Path] = None,
    markdown_dir: Optional[Path] = None,
    translated: bool = False,
    config: Optional[Dict] = None,
) -> dict:
    """Fail closed when a typed Notes unit still contains raw endnotes."""
    from ..refine.endnote_normalization import validate_normalized_endnotes

    inventory = build_markdown_inventory(markdown_dir) if markdown_dir is not None else {}
    source_texts, file_roles = _collect_structure_markdown_texts(structure, inventory)
    reviewed_continuations = _load_reviewed_endnote_continuations(
        output_dir,
        markdown_dir,
        translated,
        config,
        source_texts,
        file_roles,
    )
    return _validate_endnotes_by_scope(
        structure,
        source_texts,
        file_roles,
        reviewed_continuations,
        inventory,
        markdown_text,
        validate_normalized_endnotes,
    )
