"""Reconstruct review inputs from full-book validation and scoped terminology evidence."""

from __future__ import annotations

from dataclasses import dataclass
import json
import re
from pathlib import Path

from pdf2epub.validation_receipts import validation_receipt_is_current
from pdf2epub.workflow_contracts import sha256_bytes, sha256_file, sha256_text
from . import Options
from .reviewer import INSTRUCTIONS, SCHEMA, VERIFY_INSTRUCTIONS, VERIFY_SCHEMA


def digest(value) -> str:
    return sha256_text(json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")))


def inside(root: Path, relative: str) -> Path:
    path = root / relative
    # Reject symlinks/junctions even if they alias another unit or an existing book artifact.
    if path.resolve() != path.absolute() or not path.resolve().is_relative_to(root.resolve()):
        raise ValueError("Proofreading path outside the expected workspace or redirected")
    return path


def read_object(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, RecursionError):
        raise ValueError(f"Missing or unreadable {path.name}") from None
    if not isinstance(data, dict):
        raise ValueError(f"Invalid object in {path.name}")
    return data


@dataclass(frozen=True)
class Unit:
    payload: dict
    binding: dict

    @property
    def task_id(self):
        return self.binding["task_id"]


def _terms(root, name, manifest, expected):
    relative = manifest.get("unit_context_files", {}).get(name)
    if relative is None and expected is None:
        return {}
    if not isinstance(relative, str) or not expected:
        raise ValueError(f"Missing terminology binding for {name}")
    path = inside(root, relative)
    if path.parent not in (
        root / "translation_glossaries/unit_contexts",
        root / "translation_glossaries/dynamic_terminology/unit_contexts",
    ):
        raise ValueError(f"Unexpected terminology location for {name}")
    raw = path.read_bytes()
    if sha256_bytes(raw) != expected:
        raise ValueError(f"Stale terminology for {name}")
    context = json.loads(raw)
    if (
        not isinstance(context, dict)
        or context.get("source_file") != name
        or not isinstance(context.get("entries"), list)
    ):
        raise ValueError(f"Invalid terminology projection for {name}")
    return context


def _neighbors(name, sources):
    """Only consecutive parts of the same logical unit may supply read-only evidence."""
    match = re.fullmatch(r"(.+)\.part([1-9]\d*)\.md", name)
    if not match:
        return {}
    prefix, number = match.groups()
    result = {}
    for direction, delta in (("previous", -1), ("next", 1)):
        other = f"{prefix}.part{int(number) + delta}.md"
        if other in sources:
            text = sources[other]
            result[direction] = text[-600:] if delta < 0 else text[:600]
    return result


def collect(root: Path, config: dict, config_path: Path | None, options: Options) -> dict[str, Unit]:
    root = root.resolve()
    html = (
        config.get("pipeline") == "html"
        or bool(config.get("input_epub"))
        or (
            not config.get("input_pdf")
            and Path(str(config.get("input", ""))).suffix.lower() in {".epub", ".azw3", ".mobi"}
        )
    )
    task, scope = ("translate-html", "book") if html else ("translate", "full")
    source, target = (
        ("compressed_units", "translated_compressed")
        if html
        else ("polished_markdown/validated", "translated/validated")
    )
    report_path = inside(root, f"{task}_validation.json")
    report = read_object(report_path)
    manifest = read_object(inside(root, f"{task}_subagent_manifest.json"))
    src, tgt = report.get("source_sha256"), report.get("target_sha256")
    if (
        report.get("task") != task
        or report.get("all_passed") is not True
        or report.get("scope") != scope
        or manifest.get("task") != task
        or not isinstance(src, dict)
        or not src
        or not isinstance(tgt, dict)
        or set(src) != set(tgt)
        or manifest.get("source_sha256") != src
        or sorted(manifest.get("files", [])) != sorted(src)
    ):
        raise ValueError(f"Current full {task} validation and matching manifest required")
    if html:
        from pdf2epub.html_translation.translation_validation import HTML_FILE_VALIDATION_SCHEMA_VERSION

        from pdf2epub.html_translation.validation_identity import html_receipt_matches, mapping_hashes

        if (
            not html_receipt_matches(root, manifest, report)
            or manifest["mapping_sha256"] != mapping_hashes(inside(root, source))
            or report.get("schema_version") != HTML_FILE_VALIDATION_SCHEMA_VERSION
            or sorted(report.get("declared_files", [])) != sorted(src)
            or manifest.get("input_epub_sha256") != sha256_file(inside(root, "input.epub"))
        ):
            raise ValueError("Stale EPUB evidence. Rerun html-prepare and html-validate")
    elif not validation_receipt_is_current(
        report_path,
        inside(root, source),
        inside(root, target),
        task=task,
        output_dir=root,
        config_path=config_path,
        config=config,
    ):
        raise ValueError("Stale translation. Rerun translate-validate")
    prepared = {}
    sources = {}
    for name in sorted(src):
        if Path(name).name != name or not name.endswith(".md") or any(c in name for c in r"/\:"):
            raise ValueError("Invalid translation unit name")
        source_bytes = inside(root, f"{source}/{name}").read_bytes()
        target_bytes = inside(root, f"{target}/{name}").read_bytes()
        if sha256_bytes(source_bytes) != src[name] or sha256_bytes(target_bytes) != tgt[name]:
            raise ValueError(f"Stale translation evidence for {name}")
        if not html and sha256_file(inside(root, f"translated/{name}")) != tgt[name]:
            raise ValueError(f"Unvalidated translation changes for {name}. Run translate-validate")
        snapshot = report.get("resume_contexts", {}).get(name, {})
        context = {}
        for key in ("unit_context_sha256", "toc_heading_contexts", "file_roles", "file_role_sources"):
            value = manifest.get(key, {}).get(name)
            if html and key in ("file_roles", "file_role_sources") and value is None:
                value = snapshot.get(key, {}).get(name)
            if snapshot.get(key, {}).get(name) != value:
                raise ValueError(f"Translation context changed for {name}. Revalidate the translation")
            context[key] = value
        languages = {key: manifest.get(key) for key in ("source_language", "target_language")}
        # Per-run language overrides are authoritative once validated.
        if any(not value or snapshot.get(key) != value for key, value in languages.items()):
            raise ValueError(f"Unverified language pair for {name}")
        projection = _terms(root, name, manifest, context["unit_context_sha256"])
        payload = {
            "file": name,
            **languages,
            "role": context["file_roles"],
            "headings": context["toc_heading_contexts"],
            "terms": projection.get("entries", []),
            **({"argument": projection["argument"]} if "argument" in projection else {}),
            "source": source_bytes.decode("utf-8"),
            "target": target_bytes.decode("utf-8"),
        }
        sources[name] = payload["source"]
        prepared[name] = (payload, context, languages)
    if (config.get("translation") or {}).get("argument_map"):
        from pdf2epub.glossary import validate_translation_context

        result = validate_translation_context(root, f"{task}_subagent_manifest.json", config)
        if not result["valid"]:
            raise ValueError("Stale argument map or translation context. Revalidate translation")
    units = {}
    for name, (payload, context, languages) in prepared.items():
        neighbors = _neighbors(name, sources)
        if neighbors:
            payload["neighbors"] = neighbors
        identity = {
            "task": task,
            "file": name,
            "source_sha256": src[name],
            "context_sha256": digest([context, languages, neighbors]),
            "reviewer": options.policy(),
            "protocol": digest([INSTRUCTIONS, SCHEMA, VERIFY_INSTRUCTIONS, VERIFY_SCHEMA]),
        }
        group = digest([task, name, src[name], languages])
        binding = {**identity, "revision_group": group, "target_sha256": tgt[name]}
        units[name] = Unit(payload, {**binding, "task_id": digest(binding)})
    return units
