"""Single-unit and full-book HTML translation validation and checkpointing."""
from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional

from pdf2epub.document_roles import is_density_exempt_role, resolve_translation_file_role
from pdf2epub.glossary import validate_translation_context
from pdf2epub.markdown_validation import target_language_ratio_check
from pdf2epub.special_role_audit import validate_special_role_markers
from pdf2epub.subagent_safety import detect_refusal
from pdf2epub.state_lock import locked_json_update
from pdf2epub.workflow_contracts import sha256_file
from pdf2epub.workflow_contracts import LEGACY_MARKDOWN_VALIDATION_SCHEMA_VERSION
from .validation import nonempty_lines, tag_mismatch_count
from .metadata_validation import HTMLMetadataValidator, MetadataValidationWorkspace
from .unit_files import HTMLUnitStore, HTMLUnitWorkspace, selected_mapping
from .validation_identity import html_task_identity, mapping_hashes, valid_context_inventory, valid_html_manifest


HTML_FILE_VALIDATION_SCHEMA_VERSION = LEGACY_MARKDOWN_VALIDATION_SCHEMA_VERSION


def validate_file_name(file_name: Optional[str]) -> Optional[str]:
    """Reject any non-basename or non-Markdown unit before workspace access."""
    if file_name is None:
        return None
    requested = str(file_name)
    candidate = Path(requested)
    if (
        candidate.name != requested
        or candidate.suffix.lower() != ".md"
        or requested in {".", ".."}
    ):
        raise ValueError(
            "file_name must be a direct .md filename inside compressed_units"
        )
    return requested


def _resume_context_snapshot(manifest: Mapping[str, Any], file_name: str) -> Dict[str, Any]:
    """Capture only the context projection needed to validate this unit on resume."""
    snapshot: Dict[str, Any] = {
        "context_sha256": dict(manifest.get("context_sha256", {}))
        if isinstance(manifest.get("context_sha256"), dict)
        else {},
        "unit_context_sha256": {},
        "toc_heading_contexts": {},
        "source_language": manifest.get("source_language"),
        "target_language": manifest.get("target_language"),
        "file_roles": {},
        "file_role_sources": {},
    }
    roles = manifest.get("file_roles", {})
    sources = manifest.get("file_role_sources", {})
    if isinstance(roles, Mapping) and file_name in roles:
        snapshot["file_roles"][file_name] = roles[file_name]
    if isinstance(sources, Mapping) and file_name in sources:
        snapshot["file_role_sources"][file_name] = sources[file_name]
    unit_hashes = manifest.get("unit_context_sha256", {})
    if isinstance(unit_hashes, dict) and file_name in unit_hashes:
        snapshot["unit_context_sha256"][file_name] = unit_hashes[file_name]
    heading_contexts = manifest.get("toc_heading_contexts", {})
    if isinstance(heading_contexts, dict) and file_name in heading_contexts:
        snapshot["toc_heading_contexts"][file_name] = heading_contexts[file_name]
    return snapshot


@dataclass(frozen=True)
class HTMLValidationWorkspace:
    output_dir: Path
    compressed_units_dir: Path
    translated_dir: Path
    config: Dict[str, Any]


class HTMLTranslationValidator:
    """Validate file/book checkpoints without invoking EPUB extraction or build."""
    def __init__(self, workspace: HTMLValidationWorkspace):
        self.output_dir = Path(workspace.output_dir)
        self.compressed_units_dir = Path(workspace.compressed_units_dir)
        self.translated_dir = Path(workspace.translated_dir)
        self.config = workspace.config

    def _unit_store(self):
        return HTMLUnitStore(HTMLUnitWorkspace(self.compressed_units_dir, self.translated_dir, self.output_dir / "final_xhtml"))

    def declared_translation_files(self):
        return self._unit_store().declared_translation_files()

    def validate_translated_metadata(self):
        return HTMLMetadataValidator(MetadataValidationWorkspace(self.output_dir)).validate()

    def _declared_html_source_names(self) -> List[str]:
        """Load the manifest inventory, falling back to local mappings."""
        manifest_path = self.output_dir / "translate-html_subagent_manifest.json"
        if manifest_path.is_file():
            try:
                manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
                names = manifest.get("files")
                if isinstance(names, list) and all(isinstance(name, str) for name in names):
                    # A manifest is local workflow data, but it can be left
                    # behind by an interrupted or manually edited run. Keep
                    # path traversal names out of the source/target resolver;
                    # the validator will report the resulting inventory
                    # mismatch instead of reading outside compressed_units.
                    return list(
                        dict.fromkeys(
                            name
                            for name in names
                            if Path(name).name == name
                            and Path(name).suffix.lower() == ".md"
                        )
                    )
            except (OSError, json.JSONDecodeError, AttributeError, TypeError):
                pass
        names = self.declared_translation_files()
        return names or sorted(
            path.name for path in self.compressed_units_dir.glob("*.md") if path.is_file()
        )
    def validate(
        self,
        file_name: Optional[str] = None,
        *,
        _skip_dynamic_terminology_gate: bool = False,
    ) -> Dict[str, Any]:
        """
        Validate translated compressed units against their sources.

        When ``file_name`` is supplied, only that source/target pair is checked.
        Single-file validation deliberately skips book-level metadata and
        completeness checks so a Subagent can validate a file immediately after
        writing it.  The returned ``scope`` and ``book_complete`` fields make
        that distinction explicit.

        Checks:
        1. Translated file exists
        2. Non-empty line count matches original
        3. HTML tag sequence matches on each line
        4. Target language content exists (Chinese characters)
        5. Content omission checks

        Args:
            file_name: Optional source filename, restricted to a direct ``.md``
                basename inside ``compressed_units``.

        Returns:
            Dict summary with validation counts and status fields.
        """
        scope = "file" if file_name is not None else "book"
        requested_file = validate_file_name(file_name)
        missing = []
        snapshot_errors: List[str] = []
        manifest_path = self.output_dir / "translate-html_subagent_manifest.json"
        manifest: Dict[str, Any] = {}
        manifest_file_roles: Dict[str, str] = {}
        manifest_file_role_sources: Dict[str, Mapping[str, Any]] = {}
        snapshot_expected_hashes: Dict[str, str] = {}
        if manifest_path.is_file():
            try:
                loaded_manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
                if isinstance(loaded_manifest, dict):
                    manifest = loaded_manifest
                    raw_roles = manifest.get("file_roles", {})
                    if isinstance(raw_roles, dict):
                        manifest_file_roles = {
                            str(name): str(role).strip().lower()
                            for name, role in raw_roles.items()
                            if str(name).strip() and str(role).strip()
                        }
                    raw_sources = manifest.get("file_role_sources", {})
                    if isinstance(raw_sources, Mapping):
                        manifest_file_role_sources = {
                            str(name): value for name, value in raw_sources.items()
                            if isinstance(value, Mapping)
                        }
                else:
                    snapshot_errors.append("HTML translation manifest is not a JSON object")
            except (OSError, UnicodeError, json.JSONDecodeError) as exc:
                snapshot_errors.append(f"invalid HTML translation manifest: {exc}")
        elif file_name is None:
            # Direct object-level tests and pre-contract diagnostic runs may
            # not have a hand-off yet.  A real full-book workflow always has
            # one because html-prepare is the source of the inventory.
            snapshot_errors.append("translate-html_subagent_manifest.json is missing")

        mappings = {}
        raw_names = manifest.get("files")
        has_names = isinstance(raw_names, list) and all(isinstance(n, str) for n in raw_names)
        declared_names = list(dict.fromkeys(
            n for n in raw_names if Path(n).name == n and n.endswith(".md")
        )) if has_names else []
        declared_set = set(declared_names)
        mapping_names = []
        scoped = requested_file is not None and "mapping_sha256" in manifest
        require_snapshot = file_name is None or scoped or (manifest_path.is_file() and not manifest)
        if require_snapshot and not valid_html_manifest(manifest):
            snapshot_errors.append("Invalid or incomplete HTML manifest; rerun html-prepare --resume")
        try:
            if scoped:
                if not snapshot_errors and requested_file in declared_set:
                    mappings = selected_mapping(self.compressed_units_dir, requested_file, manifest["mapping_sha256"])
                    mapping_names = [requested_file]
            else:
                mapping_names = self._unit_store().declared_translation_files(check_targets=file_name is None)
                if not has_names:
                    declared_names = mapping_names or sorted(
                        path.name for path in self.compressed_units_dir.glob("*.md") if path.is_file()
                    )
                    declared_set = set(declared_names)
                if file_name is None:
                    mappings = mapping_hashes(self.compressed_units_dir)
                    if manifest.get("mapping_sha256") != mappings:
                        snapshot_errors.append("HTML reconstruction mappings changed after html-prepare")
        except (OSError, ValueError) as exc:
            snapshot_errors.append(f"Invalid HTML inventory: {exc}")
        if manifest:
            manifest_files = manifest.get("files")
            if not isinstance(manifest_files, list) or not all(
                isinstance(name, str) for name in manifest_files
            ):
                snapshot_errors.append("HTML manifest files inventory is invalid")
                manifest_files = []
            manifest_files = list(dict.fromkeys(manifest_files))
            if not scoped and set(manifest_files) != set(mapping_names):
                snapshot_errors.append(
                    "HTML mapping inventory differs from the Subagent manifest"
                )
            expected_hashes = manifest.get("source_sha256")
            if not isinstance(expected_hashes, dict):
                snapshot_errors.append("HTML manifest has no source_sha256 snapshot")
                expected_hashes = {}
            snapshot_expected_hashes = {
                str(name): str(value)
                for name, value in expected_hashes.items()
                if isinstance(name, str) and isinstance(value, str)
            }
            if set(snapshot_expected_hashes) != set(manifest_files):
                snapshot_errors.append(
                    "HTML source_sha256 inventory differs from the manifest files"
                )
            canonical_input = self.output_dir / "input.epub"
            expected_input_hash = manifest.get("input_epub_sha256")
            if not isinstance(expected_input_hash, str) or not expected_input_hash:
                snapshot_errors.append("HTML manifest has no input EPUB snapshot")
            elif not canonical_input.is_file():
                snapshot_errors.append("canonical output/input.epub is missing")
            elif sha256_file(canonical_input) != expected_input_hash:
                snapshot_errors.append("input EPUB changed after html-prepare")

        source_snapshot = {
            "valid": not snapshot_errors,
            "manifest": str(manifest_path),
            "expected_files": [requested_file] if scoped else sorted(snapshot_expected_hashes),
            "actual_files": sorted(mapping_names),
            "errors": snapshot_errors,
        }
        if file_name is None:
            all_sources = [
                self.compressed_units_dir / name
                for name in declared_names
                if (self.compressed_units_dir / name).is_file()
            ]
            missing.extend(
                name for name in declared_names
                if not (self.compressed_units_dir / name).is_file()
            )
        else:
            source_path = self.compressed_units_dir / requested_file
            all_sources = [source_path] if requested_file in declared_names and source_path.is_file() else []
            if requested_file not in declared_names or not all_sources:
                missing.append(requested_file)

        total = len(declared_names) if file_name is None else 1
        invalid = []
        safety_blocked = []
        valid = 0
        valid_files = []
        source_sha256 = {}
        target_sha256 = {}
        target_language_audits: Dict[str, Dict[str, Any]] = {}
        resume_contexts = {
            path.name: _resume_context_snapshot(manifest, path.name)
            for path in all_sources
        }
        special_role_groups: Dict[str, Dict[str, Any]] = {}
        target_language = manifest.get("target_language") or (
            (getattr(self, "config", {}) or {}).get("translation", {}) or {}
        ).get("target_language", "Chinese")

        for src_file in all_sources:
            tgt_file = self.translated_dir / src_file.name
            if not tgt_file.exists():
                missing.append(src_file.name)
                continue

            src_bytes, tgt_bytes = src_file.read_bytes(), tgt_file.read_bytes()
            # Match Path.read_text newline semantics while hashing the same bytes.
            src_content, tgt_content = (
                data.decode("utf-8").replace("\r\n", "\n").replace("\r", "\n")
                for data in (src_bytes, tgt_bytes)
            )
            role, role_source = resolve_translation_file_role(
                src_file.name, src_content,
                declared_role=manifest_file_roles.get(src_file.name),
                declared_source=manifest_file_role_sources.get(src_file.name),
            )
            if role:
                resume_contexts[src_file.name]["file_roles"] = {src_file.name: role}
                if role_source:
                    resume_contexts[src_file.name]["file_role_sources"] = {src_file.name: role_source}
            if role:
                logical_stem = re.sub(
                    r"\.part\d+$", "", src_file.stem, flags=re.IGNORECASE
                )
                group = special_role_groups.setdefault(
                    logical_stem,
                    {"role": role, "sources": [], "targets": [], "files": []},
                )
                group["role"] = role
                group["sources"].append(src_content)
                group["targets"].append(tgt_content)
                group["files"].append(src_file.name)
            source_sha256[src_file.name] = hashlib.sha256(src_bytes).hexdigest()
            target_sha256[src_file.name] = hashlib.sha256(tgt_bytes).hexdigest()

            expected_source_hash = snapshot_expected_hashes.get(src_file.name)
            if expected_source_hash and source_sha256[src_file.name] != expected_source_hash:
                invalid.append({
                    "file": src_file.name,
                    "reason": "source changed after html-prepare",
                })
                continue

            refusal = detect_refusal(src_content, tgt_content)
            if refusal:
                invalid.append({
                    "file": src_file.name,
                    "reason": f"refusal/disclaimer detected: {refusal}",
                })
                safety_blocked.append(src_file.name)
                continue

            src_lines = nonempty_lines(src_content)
            tgt_lines = nonempty_lines(tgt_content)
            if len(src_lines) != len(tgt_lines):
                invalid.append({
                    "file": src_file.name,
                    "reason": f"Line count mismatch: expected {len(src_lines)}, got {len(tgt_lines)}",
                })
                continue
            mismatches = tag_mismatch_count(src_lines, tgt_lines)
            if mismatches:
                invalid.append({
                    "file": src_file.name,
                    "reason": f"HTML tag structure mismatch in {mismatches} line(s)",
                })
                continue
            if not tgt_content.strip() and src_content.strip():
                invalid.append({"file": src_file.name, "reason": "target is empty"})
                continue
            if "```" in tgt_content:
                invalid.append({"file": src_file.name, "reason": "Markdown code fence is not allowed"})
                continue
            if is_density_exempt_role(role):
                language_audit = {
                    "applicable": False,
                    "blocked": False,
                    "exempt": True,
                    "role": role,
                    "reason": "special unit role is exempt from prose density gate",
                }
            else:
                language_audit = target_language_ratio_check(
                    src_content,
                    tgt_content,
                    target_language,
                )
            target_language_audits[src_file.name] = language_audit
            if language_audit.get("blocked"):
                invalid.append({
                    "file": src_file.name,
                    "reason": language_audit.get(
                        "reason", "target-language audit failed"
                    ),
                })
                continue
            else:
                valid += 1
                valid_files.append(src_file.name)

        for group in special_role_groups.values():
            role = str(group.get("role") or "").strip().lower()
            if role not in {"bibliography", "index", "notes", "author_notes", "catalog", "ad"}:
                continue
            marker_errors = validate_special_role_markers(
                "\n".join(group["sources"]),
                "\n".join(group["targets"]),
                role,
            )
            if marker_errors:
                marker_file_name = group["files"][0]
                invalid.extend(
                    {"file": marker_file_name, "reason": error}
                    for error in marker_errors
                )
                for name in group["files"]:
                    if name in valid_files:
                        valid_files.remove(name)
                        valid -= 1

        if file_name is None:
            identity = html_task_identity(self.output_dir, manifest)
            metadata_report = self.validate_translated_metadata()
            if valid_context_inventory(manifest):
                context_report = validate_translation_context(
                    self.output_dir,
                    "translate-html_subagent_manifest.json",
                    getattr(self, "config", {}),
                )
            else:
                context_report = {"valid": False, "errors": ["Invalid HTML context file or hash inventory"]}
        else:
            metadata_report = {
                "valid": True,
                "skipped": True,
                "reason": "single-file validation scope",
            }
            context_report = {
                "valid": True,
                "skipped": True,
                "reason": "single-file validation scope",
            }

        dynamic_report: Dict[str, Any] = {
            "enabled": False, "valid": True, "files": {}, "errors": [],
        }
        if _skip_dynamic_terminology_gate:
            dynamic_report["skipped"] = True
            dynamic_report["reason"] = "internal structural-only audit"
        else:
            try:
                from pdf2epub.terminology_memory_validation import validate_dynamic_terminology_units

                dynamic_report = validate_dynamic_terminology_units(
                    self.output_dir,
                    task="translate-html",
                    source_dir=self.compressed_units_dir,
                    target_dir=self.translated_dir,
                    config=getattr(self, "config", {}) or {},
                    selected_files=[requested_file] if file_name is not None else None,
                    authoritative_files=declared_names,
                )
            except (OSError, UnicodeError, TypeError, ValueError) as exc:
                dynamic_report = {
                    "enabled": True, "valid": False, "all_passed": False,
                    "files": {},
                    "errors": [{"file": "<dynamic-terminology>", "error": str(exc)}],
                }
        if dynamic_report.get("enabled") and not dynamic_report.get("valid"):
            blocked = {
                str(name): list(item.get("errors", []))
                for name, item in dynamic_report.get("files", {}).items()
                if isinstance(item, dict) and item.get("valid") is False
            }
            if any(
                not isinstance(item, dict)
                or item.get("file") in {None, "<dynamic-terminology>", "<source-inventory>"}
                for item in dynamic_report.get("errors", [])
            ):
                blocked.update({name: ["dynamic terminology readiness failed"] for name in declared_names})
            for name, reasons in blocked.items():
                if name in valid_files:
                    valid_files.remove(name)
                    valid -= 1
                invalid.append({
                    "file": name,
                    "reason": "dynamic terminology validation failed: " + "; ".join(map(str, reasons)),
                })

        all_passed = (
            len(missing) == 0
            and len(invalid) == 0
            and total > 0
            and source_snapshot["valid"]
            and metadata_report["valid"]
            and context_report["valid"]
            and (not dynamic_report.get("enabled") or dynamic_report.get("valid", False))
        )

        return {
            **(identity if file_name is None else {}),
            "schema_version": HTML_FILE_VALIDATION_SCHEMA_VERSION,
            "task": "translate-html",
            "scope": scope,
            "file": requested_file,
            "total": total,
            "completed": total - len(missing),
            "valid": valid,
            "invalid": invalid,
            "safety_blocked": safety_blocked,
            "missing": missing,
            "valid_files": valid_files,
            "source_sha256": source_sha256,
            "target_sha256": target_sha256,
            "resume_contexts": {
                name: resume_contexts[name]
                for name in source_sha256
                if name in resume_contexts
            },
            "file_roles": {
                name: snapshot["file_roles"][name]
                for name, snapshot in resume_contexts.items()
                if name in source_sha256 and name in snapshot.get("file_roles", {})
            },
            "file_role_sources": {
                name: snapshot["file_role_sources"][name]
                for name, snapshot in resume_contexts.items()
                if name in source_sha256 and name in snapshot.get("file_role_sources", {})
            },
            "prepared_source_sha256": snapshot_expected_hashes if file_name is None else {},
            "mapping_sha256": mappings,
            "source_snapshot": source_snapshot,
            "target_language_audits": target_language_audits,
            "target_language_blocked": sorted(
                name
                for name, audit in target_language_audits.items()
                if audit.get("blocked")
            ),
            "declared_files": declared_names,
            "ignored_source_files": sorted(
                path.name for path in self.compressed_units_dir.glob("*.md")
                if path.name not in declared_set
            ) if file_name is None else [],
            "metadata": metadata_report,
            "translation_context": context_report,
            "dynamic_terminology": dynamic_report,
            "all_passed": all_passed,
            "book_complete": all_passed if scope == "book" else False,
        }

    def persist_checkpoint(self, report: Dict[str, Any]) -> None:
        """Merge an HTML single-file result into the resume ledger."""
        path = self.output_dir / "translate-html_file_validation.json"
        with locked_json_update(path) as ledger:
            ledger.update(schema_version=HTML_FILE_VALIDATION_SCHEMA_VERSION,
                          task="translate-html", scope="file-checkpoints")
            records = ledger.setdefault("files", {})
            records.update(self._checkpoint_records(report))

    @staticmethod
    def _checkpoint_records(report: Dict[str, Any]) -> dict:
        records = {}
        for name in report.get("files_checked", [report.get("file")]):
            if not name:
                continue
            report_passed = bool(
                report.get("all_passed")
                and report.get("source_snapshot", {}).get("valid", False)
                and not report.get("safety_blocked")
            )
            records[str(name)] = {
                "valid": report_passed
                and str(name) in report.get("valid_files", [])
                and not report.get("missing"),
                "source_sha256": report.get("source_sha256", {}).get(str(name)),
                "target_sha256": report.get("target_sha256", {}).get(str(name)),
                "resume_context": report.get("resume_contexts", {}).get(str(name)),
                "validated_at": datetime.now(timezone.utc).isoformat(),
                "invalid": [item for item in report.get("invalid", []) if item.get("file") == str(name)],
                "safety_blocked": str(name) in report.get("safety_blocked", []),
            }
        return records
