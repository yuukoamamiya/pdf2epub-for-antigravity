"""Compare HTML manifest, reconstruction mappings and validation evidence."""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path

from pdf2epub.workflow_contracts import sha256_file


def mapping_hashes(directory: Path) -> dict[str, str]:
    """Bind reconstruction order, markup and ZIP identity to the prepared task."""
    root = directory.resolve()
    hashes = {}
    for path in sorted(directory.glob("*.mapping.json")):
        path.resolve().relative_to(root)
        hashes[path.name] = sha256_file(path)
    return hashes


def valid_context_inventory(manifest: dict) -> bool:
    for prefix in ("context", "unit_context"):
        files = manifest.get(f"{prefix}_files", {})
        hashes = manifest.get(f"{prefix}_sha256", {})
        if not isinstance(files, dict) or not isinstance(hashes, dict) or files.keys() != hashes.keys():
            return False
        if not all(isinstance(path, str) and path for path in files.values()):
            return False
    return True


def html_context_is_current(root: Path, manifest: dict) -> bool:
    """Recheck the bytes behind a prepared context without loading glossary contents."""
    if not valid_context_inventory(manifest):
        return False
    try:
        root = root.resolve()
        for prefix in ("context", "unit_context"):
            for name, relative in manifest.get(f"{prefix}_files", {}).items():
                path = (root / relative).resolve()
                path.relative_to(root)
                if not path.is_file() or sha256_file(path) != manifest[f"{prefix}_sha256"][name]:
                    return False
    except (OSError, ValueError, RuntimeError):
        return False
    return True


def valid_html_manifest(manifest: dict) -> bool:
    names = manifest.get("files")
    return (
        manifest.get("schema_version") == 1 and manifest.get("task") == "translate-html"
        and valid_context_inventory(manifest)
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
        and html_context_is_current(root, manifest)
    )
