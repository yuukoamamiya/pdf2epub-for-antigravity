"""Logical HTML translation unit inventory, split parts, and reconstructed records."""
from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any, Dict, List
from pdf2epub.workflow_contracts import sha256_file
from .package_identity import unit_id_for_package_path, validate_package_relative_path

PART_FILE_RE = re.compile(r'^(.+)\.part(\d+)\.md$')


def mapping_hashes(directory: Path) -> dict[str, str]:
    """Bind reconstruction order, markup and ZIP identity to the prepared task."""
    root = directory.resolve()
    hashes = {}
    for path in sorted(directory.glob("*.mapping.json")):
        path.resolve().relative_to(root)
        hashes[path.name] = sha256_file(path)
    return hashes


def selected_mapping(directory: Path, name: str, expected: dict) -> dict[str, str]:
    """Read one authorized mapping. Split parts share their parent mapping."""
    stem = Path(name).stem
    match = PART_FILE_RE.fullmatch(name)
    candidates = [stem] if not match else [stem, match[1]]
    for candidate in candidates:
        key = f"{candidate}.mapping.json"
        if key not in expected:
            continue
        path = directory / key
        path.resolve().relative_to(directory.resolve())
        data = path.read_bytes()
        digest = hashlib.sha256(data).hexdigest()
        if digest != expected[key]:
            raise ValueError(f"Changed HTML mapping: {key}")
        mapping = json.loads(data)
        if isinstance(mapping, dict):
            parts = mapping.get("translation_parts", [f"{candidate}.md"])
            if isinstance(parts, list) and name in parts:
                return {key: digest}
    raise ValueError(f"No prepared HTML mapping for {name}")


def valid_html_manifest(manifest: dict) -> bool:
    names = manifest.get("files")
    return (
        manifest.get("schema_version") == 1 and manifest.get("task") == "translate-html"
        and isinstance(names, list) and bool(names)
        and all(isinstance(n, str) and Path(n).name == n and n.endswith(".md") for n in names)
        and len(set(names)) == len(names)
        and all(isinstance(manifest.get(k), str) and manifest[k].strip()
                for k in ("source_language", "target_language", "input_epub_sha256"))
        and isinstance(manifest.get("source_sha256"), dict)
        and set(manifest["source_sha256"]) == set(names)
        and all(isinstance(v, str) and re.fullmatch("[0-9a-f]{64}", v)
                for v in manifest["source_sha256"].values())
        and isinstance(manifest.get("mapping_sha256"), dict) and bool(manifest["mapping_sha256"])
    )


def html_task_identity(root: Path, manifest: dict) -> dict:
    """Snapshot only immutable validation inputs, excluding dispatch/progress fields."""
    context = {key: manifest.get(key) for key in (
        "context_files", "context_sha256", "unit_context_files", "unit_context_sha256",
        "toc_heading_contexts", "file_roles", "file_role_sources", "skipped_context_files",
    )}
    digest = hashlib.sha256(json.dumps(context, sort_keys=True, ensure_ascii=False).encode("utf-8"))
    return {
        **{key: manifest.get(key) for key in ("source_language", "target_language", "input_epub_sha256")},
        "translation_context_sha256": digest.hexdigest(),
        "metadata_sha256": {
            name: sha256_file(root / name) if (root / name).is_file() else None
            for name in ("metadata_translation_source.json", "translated_metadata.json")
        },
    }


def html_receipt_matches(root: Path, manifest: dict, report: dict) -> bool:
    identity = html_task_identity(root, manifest)
    return (
        valid_html_manifest(manifest) and report.get("scope") == "book"
        and report.get("mapping_sha256") == manifest["mapping_sha256"]
        and all(identity["metadata_sha256"].values())
        and all(report.get(k) == v for k, v in identity.items())
    )


@dataclass(frozen=True)
class HTMLUnitWorkspace:
    compressed_units_dir: Path
    translated_dir: Path
    final_dir: Path


class HTMLUnitStore:
    """Resolve logical units from mapping files and merge ordered part files."""
    def __init__(self, workspace: HTMLUnitWorkspace):
        self.workspace = workspace

    def _mappings(self, *, check_targets=False):
        """Use only declared units. A directory listing can reject extras, never supply input."""
        groups: dict[str, set[str]] = {}
        if check_targets:
            for path in self.workspace.translated_dir.glob("*.md"):
                match = PART_FILE_RE.fullmatch(path.name)
                if match:
                    groups.setdefault(match[1], set()).add(path.name)
        seen = set()
        for path in sorted(self.workspace.compressed_units_dir.glob("*.mapping.json")):
            stem = path.name.removesuffix(".mapping.json")
            mapping = json.loads(path.read_text(encoding="utf-8"))
            if not isinstance(mapping, dict):
                raise ValueError(f"Compressed mapping must be an object: {path.name}")
            parts = mapping.get("translation_parts", [f"{stem}.md"])
            if not isinstance(parts, list) or not parts:
                raise ValueError(f"Invalid translation_parts in {path.name}")
            if parts != [f"{stem}.md"]:
                expected = {f"{stem}.part{i}.md" for i in range(1, len(parts) + 1)}
                if any(not isinstance(name, str) or name not in expected for name in parts):
                    raise ValueError(f"Invalid translation_parts in {path.name}")
            for name in parts:
                if name.casefold() in seen:
                    raise ValueError(f"Duplicate translation part: {name}")
                seen.add(name.casefold())
            if "translation_parts" in mapping:
                extra = groups.get(stem, set()).difference(parts)
                if extra:
                    raise ValueError(f"Undeclared translated parts for {stem}: {sorted(extra)}")
            yield path, stem, mapping, parts

    def declared_translation_files(self, *, check_targets=False) -> List[str]:
        return [name for *_, parts in self._mappings(check_targets=check_targets) for name in parts]

    @staticmethod
    def _read_parts(directory: Path, names: list[str]) -> str | None:
        paths = [directory / name for name in names]
        if not all(path.is_file() for path in paths):
            return None
        return "\n".join(path.read_text(encoding="utf-8") for path in paths)

    def logical_unit_records(self) -> List[Dict[str, Any]]:
        records = []
        package_paths = set()
        final_paths = set()
        for mapping_path, base_stem, mapping, parts in self._mappings(check_targets=True):
            package_path = None
            if "package_relative_path" in mapping:
                package_path = validate_package_relative_path(
                    mapping.get("package_relative_path")
                )
                if not mapping.get("legacy_unit_id") and base_stem != unit_id_for_package_path(package_path):
                    raise ValueError(
                        f"Mapping identity does not match filename: {mapping_path.name}"
                    )
                folded_path = package_path.casefold()
                if folded_path in package_paths:
                    raise ValueError(f"Duplicate package-relative document path: {package_path}")
                package_paths.add(folded_path)
            source_path = self.workspace.compressed_units_dir / f"{base_stem}.md"
            translated_path = self.workspace.translated_dir / f"{base_stem}.md"
            source_content = self._read_parts(self.workspace.compressed_units_dir, parts)
            translated_content = self._read_parts(self.workspace.translated_dir, parts)
            translated_exists = translated_content is not None
            original_ext = mapping.get("original_extension", ".xhtml")
            if not isinstance(original_ext, str) or original_ext.casefold() not in {
                ".xhtml", ".html", ".htm"
            }:
                raise ValueError(
                    f"Unsafe original_extension in mapping {mapping_path.name}: {original_ext!r}"
                )
            if package_path is not None:
                if str(original_ext).casefold() != PurePosixPath(package_path).suffix.casefold():
                    raise ValueError(
                        f"Mapping extension differs from package path: {mapping_path.name}"
                    )
                final_path = self.workspace.final_dir.joinpath(*PurePosixPath(package_path).parts)
            else:
                # Legacy mapping compatibility: packager will resolve this
                # basename only when it identifies one target in the EPUB.
                final_path = self.workspace.final_dir / f"{base_stem}{original_ext}"
            final_root = self.workspace.final_dir.resolve()
            try:
                final_path.resolve().relative_to(final_root)
            except ValueError as exc:
                raise ValueError(
                    f"Reconstructed XHTML path escapes final directory: {final_path}"
                ) from exc
            folded_final = final_path.relative_to(self.workspace.final_dir).as_posix().casefold()
            if folded_final in final_paths:
                raise ValueError(f"Multiple translation units reconstruct to the same path: {final_path}")
            final_paths.add(folded_final)
            records.append({
                "base_stem": base_stem,
                "mapping_path": mapping_path,
                "mapping": mapping,
                "source_path": source_path,
                "source_content": source_content or "",
                "translated_path": translated_path,
                "translated_content": translated_content or "",
                "translated_exists": translated_exists,
                "final_path": final_path,
                "package_relative_path": package_path,
            })
        return records


__all__ = ["HTMLUnitStore", "HTMLUnitWorkspace", "PART_FILE_RE"]
