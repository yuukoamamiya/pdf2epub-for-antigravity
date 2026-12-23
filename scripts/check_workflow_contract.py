#!/usr/bin/env python3
"""Fail fast when the public CLI and maintenance contracts drift."""

from __future__ import annotations

import argparse
import re
import shlex
from pathlib import Path
from urllib.parse import unquote, urlsplit

import markdown
from bs4 import BeautifulSoup

from pdf2epub.commands.registry import register_command_parsers
from pdf2epub.workflow_contract import CLI_COMMANDS


ROOT = Path(__file__).resolve().parents[1]
ROOT_DOCS = ("AGENTS.md", "README.md", "codex.md", "opencode.md", "CONTEXT.md")
GUIDES = (
    "docs/maintenance.md",
    "docs/workflows/pdf.md",
    "docs/workflows/epub.md",
    "docs/workflows/novel.md",
    "docs/workflows/tex.md",
    "docs/reference/ocr.md",
    "docs/reference/footnotes.md",
    "docs/reference/terminology.md",
    "docs/reference/dispatch.md",
    "docs/reference/recovery.md",
    "docs/proofreading.md",
    "docs/metadata-enrichment.md",
    "docs/deepseek-ocr.md",
    "docs/architecture.md",
    "docs/antigravity-workflow.md",
)
REQUIRED_PATHS = (
    *ROOT_DOCS,
    *GUIDES,
    "pdf2epub/commands/refine.py",
    "pdf2epub/refine/main.py",
    "pdf2epub/commands/diagnostics.py",
)
ACTIVE_SCAN_PATHS = (
    ROOT / "pdf2epub/ocr/backends",
    ROOT / "pdf2epub/ocr_backends.py",
    ROOT / "pdf2epub/ocr_pages.py",
    ROOT / "pdf2epub/commands/ocr.py",
    ROOT / "pdf2epub/local_credentials.py",
    ROOT / "config.yaml.example",
    ROOT / "config_epub.yaml.example",
    ROOT / "web",
    ROOT / "pyproject.toml",
)


class _ExampleParser(argparse.ArgumentParser):
    """Parse documentation examples without exiting or calling handlers."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, allow_abbrev=False, **kwargs)

    def error(self, message):
        raise ValueError(message)

    def exit(self, status=0, message=None):
        if status:
            raise ValueError(message)
        # --help is a valid example. Stop before parsing required arguments.
        raise _HelpRequested

    def print_help(self, file=None):
        pass


class _HelpRequested(Exception):
    pass


def _command_parser():
    parser = _ExampleParser()
    parser.add_argument("-c", "--config")
    parser.add_argument("--debug", action="store_true")
    subparsers = parser.add_subparsers(dest="command", required=True)
    register_command_parsers(subparsers)
    return parser, set(subparsers.choices)


def _anchors(page):
    """Support plain GitHub heading fragments, including Chinese and repeated headings."""
    anchors = set()
    for heading in page.select("h1,h2,h3,h4,h5,h6"):
        base = re.sub(r"[^\w -]", "", heading.get_text().strip().lower()).replace(" ", "-")
        slug = base
        suffix = 0
        while slug in anchors:
            suffix += 1
            slug = f"{base}-{suffix}"
        anchors.add(slug)
    return anchors | {tag["id"] for tag in page.select("[id]")}


def _document_errors(root, parser, required):
    root = root.resolve()
    paths = [root / name for name in ROOT_DOCS]
    paths.extend(sorted((root / "docs").rglob("*.md")))
    pages = {}
    errors = []
    for path in paths:
        if path.is_file():
            html = markdown.markdown(path.read_text(encoding="utf-8"), extensions=["fenced_code", "tables"])
            pages[path] = BeautifulSoup(html, "html.parser")
    anchors = {path: _anchors(page) for path, page in pages.items()}
    outgoing = {path: set() for path in pages}
    for path, page in pages.items():
        label = path.relative_to(root).as_posix()
        for tag in page.select("a[href],img[src]"):
            href = tag.get("href", tag.get("src"))
            link = urlsplit(href)
            if link.scheme or link.netloc:
                continue
            target = (path.parent / unquote(link.path)).resolve() if link.path else path
            if not target.is_relative_to(root) or not target.exists():
                errors.append(f"{label}: broken local link: {href}")
            elif target in pages:
                if link.fragment and unquote(link.fragment) not in anchors[target]:
                    errors.append(f"{label}: missing heading: {href}")
                else:
                    outgoing[path].add(target)

        for code in page.select("code"):
            for line in code.get_text().replace('\\\n', " ").splitlines():
                if not re.match(r"^\s*uv\s+run\s+pdf2epub(?:\s|$)", line):
                    continue
                try:
                    parser.parse_args(shlex.split(line, comments=True)[3:])
                except _HelpRequested:
                    continue
                except ValueError as exc:
                    errors.append(f"{label}: {line.strip()}: {exc}")

    visited = set()
    pending = [root / "AGENTS.md"]
    while pending:
        path = pending.pop()
        if path not in visited:
            visited.add(path)
            pending.extend(outgoing.get(path, ()))
    for name in required:
        if root / name not in visited:
            errors.append(f"unreachable from AGENTS.md: {name}")
    return errors


def _active_retired_backend_refs() -> list[str]:
    findings: list[str] = []
    for root in ACTIVE_SCAN_PATHS:
        paths = [root] if root.is_file() else root.rglob("*")
        for path in paths:
            if not path.is_file() or path.suffix.lower() not in {".py", ".toml", ".yaml", ".yml", ".html", ".js"}:
                continue
            try:
                text = path.read_text(encoding="utf-8")
            except (OSError, UnicodeError):
                continue
            if "mistral" in text.lower() or "mistralai" in text.lower():
                findings.append(path.relative_to(ROOT).as_posix())
    return sorted(set(findings))


def main() -> int:
    errors: list[str] = []
    parser, actual = _command_parser()
    errors.extend(_document_errors(ROOT, parser, GUIDES))
    if actual != set(CLI_COMMANDS):
        errors.append(
            "CLI command contract mismatch: "
            f"missing={sorted(set(CLI_COMMANDS) - actual)}, "
            f"unexpected={sorted(actual - set(CLI_COMMANDS))}"
        )
    for relative in REQUIRED_PATHS:
        if not (ROOT / relative).is_file():
            errors.append(f"required maintenance path is missing: {relative}")
    retired_refs = _active_retired_backend_refs()
    if retired_refs:
        errors.append(
            "retired Mistral backend reference found in active project files: "
            + ", ".join(retired_refs)
        )
    if errors:
        for error in errors:
            print(f"ERROR: {error}")
        return 1
    print("Workflow contract check passed.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
