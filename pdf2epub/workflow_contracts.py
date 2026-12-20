"""Shared file-based workspace task contracts.

Translation itself remains outside this package.  These helpers centralize
the deterministic part shared by PDF, EPUB, novel, and TeX hand-offs:
loading JSON reports, hashing source material, and deciding whether a target
is a safe resumable checkpoint.
"""

from __future__ import annotations

from functools import lru_cache
import hashlib
import json
import os
import tempfile
from pathlib import Path
from typing import Any, Dict, Iterable, Mapping, Optional, Tuple


# Version 5 is scoped to PDF polish/translate. It adds ordered, normalized
# heading preservation to the polish validation contract. Unrelated OCR and HTML
# validation contracts remain at version 3.
MARKDOWN_VALIDATION_SCHEMA_VERSION = 5
POLISH_VALIDATION_SCHEMA_VERSION = 6
LEGACY_MARKDOWN_VALIDATION_SCHEMA_VERSION = 3


def markdown_validation_schema_version(task: str) -> int:
    """Return the validation receipt version for a task's actual contract."""
    if str(task).strip().lower() == "polish":
        return POLISH_VALIDATION_SCHEMA_VERSION
    if str(task).strip().lower() == "translate":
        return MARKDOWN_VALIDATION_SCHEMA_VERSION
    return LEGACY_MARKDOWN_VALIDATION_SCHEMA_VERSION


def schema_major(value: Any) -> Optional[int]:
    """Return the major part of a schema version, or ``None`` if unusable.

    Schemas are integers today (``5``), but a compatible contract may publish
    a dotted minor such as ``5.1``.  Treating ``5.1`` as different from ``5``
    would discard a checkpoint that is still readable.
    """
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    text = str(value or "").strip()
    if not text:
        return None
    major = text.split(".", 1)[0]
    try:
        return int(major)
    except ValueError:
        return None


def schema_major_matches(recorded: Any, current: Any) -> bool:
    """Compare schema versions by major component only.

    A minor bump (``5`` -> ``5.1``) is a forward-compatible contract extension
    and must keep existing checkpoints valid; a major bump (``5`` -> ``6``)
    changes the contract and invalidates them.
    """
    recorded_major = schema_major(recorded)
    current_major = schema_major(current)
    return recorded_major is not None and recorded_major == current_major


def sha256_bytes(data: bytes) -> str:
    """Return the hexadecimal SHA-256 digest of raw bytes."""
    return hashlib.sha256(data).hexdigest()


def sha256_text(text: str, *, encoding: str = "utf-8") -> str:
    """Return the hexadecimal SHA-256 digest of encoded text."""
    return hashlib.sha256(text.encode(encoding)).hexdigest()


@lru_cache(maxsize=4096)
def _sha256_file_cached(resolved_path: str, mtime_ns: int, size: int) -> str:
    digest = hashlib.sha256()
    with open(resolved_path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def sha256_file(path: Path) -> str:
    """Return the SHA-256 digest of a workspace file."""
    p = Path(path).resolve()
    try:
        st = p.stat()
        return _sha256_file_cached(str(p), st.st_mtime_ns, st.st_size)
    except OSError:
        pass
    digest = hashlib.sha256()
    with Path(path).open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def relative_posix_path(path: Path, root: Path) -> str:
    """Serialize an in-root relative path with POSIX separators everywhere."""
    return Path(path).resolve().relative_to(Path(root).resolve()).as_posix()


def posix_path(value: object) -> str:
    """Serialize any path-like value with POSIX separators.

    Unlike :func:`relative_posix_path`, this does not resolve against a
    workspace root, so it is safe for hrefs, manifest strings, and inventory
    keys that may already be POSIX, absolute, or empty.
    """
    if value is None:
        return ""
    text = str(value)
    if not text:
        return ""
    return Path(text).as_posix()


def atomic_write_text(path: Path, content: str, *, encoding: str = "utf-8") -> None:
    """Write text through a sibling temporary file and replace the target atomically."""
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary_name = tempfile.mkstemp(
        prefix=f".{target.name}.", suffix=".tmp", dir=target.parent
    )
    try:
        with os.fdopen(descriptor, "w", encoding=encoding, newline="") as handle:
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary_name, target)
    except BaseException:
        try:
            os.unlink(temporary_name)
        except OSError:
            pass
        raise


def atomic_write_bytes(path: Path, content: bytes) -> None:
    """Write binary content through a sibling temporary file and replace atomically."""
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary_name = tempfile.mkstemp(
        prefix=f".{target.name}.", suffix=".tmp", dir=target.parent
    )
    try:
        with os.fdopen(descriptor, "wb") as handle:
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary_name, target)
    except BaseException:
        try:
            os.unlink(temporary_name)
        except OSError:
            pass
        raise


def atomic_write_json(
    path: Path,
    value: Any,
    *,
    indent: int | None = 2,
    encoding: str = "utf-8",
    sort_keys: bool = False,
    separators: tuple[str, str] | None = None,
) -> None:
    """Serialize a JSON contract through the same atomic write boundary."""
    dump_kwargs: dict[str, Any] = {
        "ensure_ascii": False,
        "indent": indent,
        "sort_keys": sort_keys,
    }
    if separators is not None:
        dump_kwargs["separators"] = separators
    atomic_write_text(
        path,
        json.dumps(value, **dump_kwargs),
        encoding=encoding,
    )


def atomic_publish_file(staging: Path, final: Path) -> None:
    """Fsync a staged binary artifact then atomically publish it.

    Both EPUB builders stage a ``.tmp`` beside the destination and call
    ``os.replace``. Centralizing fsync+replace here guarantees crash-safe
    publish and uniform cleanup of the staging file on failure.
    """
    staging_path = Path(staging)
    final_path = Path(final)
    final_path.parent.mkdir(parents=True, exist_ok=True)
    try:
        with staging_path.open("rb") as handle:
            try:
                os.fsync(handle.fileno())
            except OSError:
                pass
        os.replace(staging_path, final_path)
    except BaseException:
        try:
            staging_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def load_json_object(path: Path, *, default: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """Load a JSON object, returning ``default`` for missing/invalid files."""
    fallback = dict(default or {})
    try:
        value = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError):
        return fallback
    return value if isinstance(value, dict) else fallback


def validated_checkpoint_data(
    report: Mapping[str, Any],
    *,
    valid_key: str = "valid_files",
    hash_key: str = "source_sha256",
) -> Tuple[set[str], Dict[str, str]]:
    """Normalize the valid names and source hashes from a validation report."""
    valid_values = report.get(valid_key, [])
    if not isinstance(valid_values, (list, tuple, set)):
        valid_values = []
    valid_names = {
        str(value)
        for value in valid_values
        if value is not None and str(value).strip()
    }
    hashes = report.get(hash_key, {})
    if not isinstance(hashes, Mapping):
        hashes = {}
    normalized_hashes = {
        str(name): str(value)
        for name, value in hashes.items()
        if name is not None and value is not None and str(name).strip() and str(value).strip()
    }
    return valid_names, normalized_hashes


def is_reusable_checkpoint(
    target_path: Path,
    item_id: str,
    source_sha256: str,
    validated_ids: Iterable[str],
    recorded_hashes: Mapping[str, str],
    recorded_target_hashes: Optional[Mapping[str, str]] = None,
) -> bool:
    """Return whether a target is non-empty and backed by matching validation.

    A target file by itself is never considered complete.  This invariant is
    shared by all workspace Subagent workflows so interrupted writes cannot
    become resume checkpoints.
    """
    target = Path(target_path)
    if (
        not target.is_file()
        or str(item_id) not in set(validated_ids)
        or recorded_hashes.get(str(item_id)) != source_sha256
    ):
        return False
    try:
        target_bytes = target.read_bytes()
        if recorded_target_hashes:
            expected_target_hash = recorded_target_hashes.get(str(item_id))
            if expected_target_hash and hashlib.sha256(target_bytes).hexdigest() != expected_target_hash:
                return False
        return bool(target_bytes.decode("utf-8").strip())
    except (OSError, UnicodeError):
        # A partially written or truncated target is never a resumable
        # checkpoint, even if an old validation report says it was valid.
        return False
