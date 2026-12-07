"""Detection and normalization of embedded chapter endnote sections."""
from __future__ import annotations

import html
import re
from collections import Counter, defaultdict
from typing import Any, Mapping, Optional

from ..endnote_patterns import (
    MARKDOWN_REF_RE as _MARKDOWN_REF_RE,
    UNICODE_DIGITS as _UNICODE_DIGITS,
    UNICODE_SUP_RE as _UNICODE_SUP_RE,
)
from ..footnote_keys import key_from_printed_marker
from ..footnote_normalization import (
    _NOTE_HEADING_RE,
    _is_math_or_formula_superscript,
)
from .endnote_review import (
    NUMBERED_PUNCT_DEF_RE as _NUMBERED_PUNCT_DEF_RE,
    _inside_inline_code_or_math,
)
from .endnote_scopes import markdown_fence_mask

_KEY = r"[A-Za-z0-9_-]+"
_MARKDOWN_DEF_RE = re.compile(
    rf"^[ \t]*\[\^(?P<key>{_KEY})\]:[ \t]*(?P<content>.*)$",
    re.MULTILINE,
)
_HTML_DEF_RE = re.compile(
    rf"^[ \t]*<sup\b[^>]*>[ \t]*(?P<key>[^<>]+?)[ \t]*</sup>"
    rf"[ \t]*(?:[.:：。）)]\s*)?(?P<content>\S.*)$",
    re.IGNORECASE,
)
_NUMBERED_SPACE_DEF_RE = re.compile(
    r"^[ \t]{0,3}(?P<key>\d+)[ \t]+(?P<content>\S.*)$"
)
_HTML_SUP_RE = re.compile(
    r"<sup\b[^>]*>[ \t]*(?P<key>[^<>]+?)[ \t]*</sup>",
    re.IGNORECASE,
)
_PART_FILE_RE = re.compile(r"^(?P<stem>.+)\.part(?P<part>\d+)(?P<ext>\.[^./\\]+)$")
_PART_STEM_SUFFIX_RE = re.compile(r"\.part\d+$")
_HEADING_LEVEL_RE = re.compile(r"^(#{1,6})\s+")


def _definition_line(
    line: str,
    *,
    body_keys: set[str],
    previous_line_blank: bool = True,
) -> tuple[str, str, str] | None:
    """Return ``(key, content, kind)`` for one endnote definition line."""
    match = _MARKDOWN_DEF_RE.match(line)
    if match:
        return match.group("key"), match.group("content").strip(), "markdown"

    match = _HTML_DEF_RE.match(line)
    if match:
        key = key_from_printed_marker(html.unescape(match.group("key")))
        if key and (
            not key.startswith("fnm-letter-")
            or key in body_keys
        ):
            return key, match.group("content").strip(), "html"

    match = _NUMBERED_PUNCT_DEF_RE.match(line)
    if match:
        return match.group("key"), match.group("content").strip(), "numbered"

    # ``N text`` is intentionally narrower than the other forms. It is only
    # accepted when the same key is visibly referenced by an ordinary unit and
    # the line starts a new paragraph; otherwise a wrapped date or citation
    # continuation could be retyped as a footnote.
    if previous_line_blank:
        match = _NUMBERED_SPACE_DEF_RE.match(line)
        if match and match.group("key") in body_keys:
            return match.group("key"), match.group("content").strip(), "numbered_space"
    return None


def _part_sort_key(file_name: str) -> tuple[str, int, str]:
    """Sort split part files naturally (e.g., part2 before part10)."""
    name = str(file_name)
    match = _PART_FILE_RE.match(name)
    if match:
        return (match.group("stem") + match.group("ext"), int(match.group("part")), name)
    return (name, 0, name)


def _logical_chapter_key(file_name: str) -> str:
    """Return the logical chapter stem with any ``.partN`` suffix removed."""
    stem = file_name.rsplit("/", 1)[-1].rsplit(".", 1)[0]
    return _PART_STEM_SUFFIX_RE.sub("", stem)


def _body_keys_from_text(body_text: str) -> set[str]:
    """Collect raw HTML/Unicode superscript keys from non-fenced body text."""
    keys = {
        key
        for match in _HTML_SUP_RE.finditer(body_text)
        if (key := key_from_printed_marker(html.unescape(match.group("key"))))
        and not _is_math_or_formula_superscript(
            body_text, match.start(), match.end(), key=key
        )
    }
    keys.update(
        match.group("value").translate(_UNICODE_DIGITS)
        for match in _UNICODE_SUP_RE.finditer(body_text)
    )
    return keys


def _collect_chapter_segments(
    chapter_key: str,
    files: list[str],
    scanned_files: Mapping[str, Mapping[str, Any]],
) -> list[dict[str, Any]]:
    """Collect body/notes line pairs within a single logical chapter."""
    segments: list[dict[str, Any]] = []
    in_notes = False
    note_level = 0
    just_entered_notes = False
    cur_body: list[tuple[str, int]] = []
    cur_notes: list[tuple[str, int]] = []
    cur_note_start_positions: set[int] = set()

    def flush_segment() -> None:
        nonlocal in_notes, note_level, just_entered_notes
        nonlocal cur_body, cur_notes, cur_note_start_positions
        if cur_notes:
            segments.append(
                {
                    "chapter_key": chapter_key,
                    "files": files,
                    "body_lines": cur_body,
                    "notes_lines": cur_notes,
                    "note_start_positions": cur_note_start_positions,
                }
            )
        cur_body = []
        cur_notes = []
        cur_note_start_positions = set()
        in_notes = False
        note_level = 0
        just_entered_notes = False

    def append_note_line(name: str, idx: int) -> None:
        nonlocal just_entered_notes
        if just_entered_notes:
            cur_note_start_positions.add(len(cur_notes))
            just_entered_notes = False
        cur_notes.append((name, idx))

    for name in files:
        lines = scanned_files[name]["lines"]
        fenced = scanned_files[name]["fenced"]
        for idx, line in enumerate(lines):
            if fenced[idx]:
                if in_notes:
                    append_note_line(name, idx)
                else:
                    cur_body.append((name, idx))
                continue
            heading = _NOTE_HEADING_RE.match(line.strip())
            next_heading = _HEADING_LEVEL_RE.match(line)
            if in_notes and next_heading and len(next_heading.group(1)) <= note_level:
                flush_segment()
            if heading:
                if not in_notes:
                    in_notes = True
                    note_level = len(heading.group("marks"))
                just_entered_notes = True
                continue
            if in_notes:
                append_note_line(name, idx)
            else:
                cur_body.append((name, idx))

    if cur_notes:
        segments.append(
            {
                "chapter_key": chapter_key,
                "files": files,
                "body_lines": cur_body,
                "notes_lines": cur_notes,
                "note_start_positions": cur_note_start_positions,
            }
        )
    return segments


def _parse_segment_definitions(
    seg: Mapping[str, Any],
    scanned_files: Mapping[str, Mapping[str, Any]],
    body_keys: set[str],
    body_md_refs: set[str],
) -> list[dict[str, Any]]:
    """Parse candidate endnote definitions and continuations within one segment."""
    defs: list[dict[str, Any]] = []
    raw_def_keys: set[str] = set()
    md_candidates: list[tuple[int, str, int, str, str]] = []
    prev_blank = True

    for pos, (fn, idx) in enumerate(seg["notes_lines"]):
        if scanned_files[fn]["fenced"][idx]:
            continue
        if pos in seg["note_start_positions"]:
            prev_blank = True
        line = scanned_files[fn]["lines"][idx]
        if not line.strip():
            prev_blank = True
            continue
        is_indented = len(line) - len(line.lstrip(" ")) >= 4 or line.startswith("\t")
        was_blank = prev_blank
        prev_blank = False
        if is_indented:
            continue
        md_match = _MARKDOWN_DEF_RE.match(line)
        if md_match:
            md_candidates.append(
                (pos, fn, idx, md_match.group("key"), md_match.group("content").strip())
            )
            continue
        parsed = _definition_line(
            line, body_keys=body_keys, previous_line_blank=was_blank
        )
        if parsed is None:
            continue
        raw_key, content, kind = parsed
        if kind == "markdown":
            continue
        raw_def_keys.add(raw_key)
        defs.append(
            {
                "line_pos": pos,
                "file": fn,
                "line_index": idx,
                "raw_key": raw_key,
                "content": content,
                "kind": kind,
                "continuations": [],
            }
        )

    for pos, fn, idx, md_key, md_content in md_candidates:
        if md_key.isdigit() and md_key not in body_md_refs and md_key not in raw_def_keys:
            defs.append(
                {
                    "line_pos": pos,
                    "file": fn,
                    "line_index": idx,
                    "raw_key": md_key,
                    "content": md_content,
                    "kind": "markdown",
                    "continuations": [],
                }
            )

    if not defs:
        return []

    defs.sort(key=lambda item: item["line_pos"])
    for pos, entry in enumerate(defs):
        if entry["kind"] == "markdown":
            continue
        limit = (
            defs[pos + 1]["line_pos"]
            if pos + 1 < len(defs)
            else len(seg["notes_lines"])
        )
        for cont_pos in range(entry["line_pos"] + 1, limit):
            cont_fn, cont_idx = seg["notes_lines"][cont_pos]
            if scanned_files[cont_fn]["fenced"][cont_idx]:
                continue
            cont_line = scanned_files[cont_fn]["lines"][cont_idx]
            if _MARKDOWN_DEF_RE.match(cont_line):
                break
            if cont_line.strip():
                entry["continuations"].append((cont_fn, cont_idx))
    return defs


def _scan_embedded_note_segments(
    source_texts: Mapping[str, str],
    file_roles: Mapping[str, str],
) -> tuple[
    list[dict[str, Any]],
    dict[str, dict[str, Any]],
    set[str],
    dict[str, set[int]],
]:
    """Scan chapter files in natural part order into paired body+notes segments."""
    exempt_roles = {"notes", "bibliography", "index"}
    candidate_files = sorted(
        (
            name
            for name in source_texts
            if str(file_roles.get(name, "")).strip().lower() not in exempt_roles
        ),
        key=_part_sort_key,
    )
    if not candidate_files:
        return [], {}, set(), {}

    scanned_files: dict[str, dict[str, Any]] = {}
    chapter_files: dict[str, list[str]] = defaultdict(list)
    for name in candidate_files:
        text = source_texts[name]
        lines = text.splitlines()
        chapter_key = _logical_chapter_key(name)
        chapter_files[chapter_key].append(name)
        scanned_files[name] = {
            "chapter_key": chapter_key,
            "lines": lines,
            "fenced": markdown_fence_mask(lines),
            "trailing_newline": text.endswith(("\n", "\r")),
        }

    segments: list[dict[str, Any]] = []
    for chapter_key, files in chapter_files.items():
        segments.extend(_collect_chapter_segments(chapter_key, files, scanned_files))

    active_segments: list[dict[str, Any]] = []
    embedded_chapter_files: set[str] = set()
    embedded_notes_lines: dict[str, set[int]] = defaultdict(set)
    for seg in segments:
        body_text = "\n".join(
            scanned_files[fn]["lines"][idx]
            for fn, idx in seg["body_lines"]
            if not scanned_files[fn]["fenced"][idx]
        )
        body_keys = _body_keys_from_text(body_text)
        body_md_refs = {match.group("key") for match in _MARKDOWN_REF_RE.finditer(body_text)}
        defs = _parse_segment_definitions(seg, scanned_files, body_keys, body_md_refs)
        if not defs:
            continue
        seg["defs"] = defs
        seg["body_keys"] = body_keys
        active_segments.append(seg)
        embedded_chapter_files.update(seg["files"])
        for fn, idx in seg["notes_lines"]:
            embedded_notes_lines[fn].add(idx)

    return active_segments, scanned_files, embedded_chapter_files, dict(embedded_notes_lines)


def _rewrite_segment_body_references(
    seg: Mapping[str, Any],
    body_mask_keys: Mapping[str, str],
    scanned_files: Mapping[str, Mapping[str, Any]],
    lines_by_file: dict[str, list[str]],
    modified_files: set[str],
    embedded_ref_counts: Counter[str],
) -> int:
    """Replace matched HTML/Unicode superscript markers in one segment's body lines."""
    converted_refs = 0
    for body_file, idx in seg["body_lines"]:
        if scanned_files[body_file]["fenced"][idx]:
            continue
        line = lines_by_file[body_file][idx]

        def _repl_html(match: re.Match[str], line_text: str = line) -> str:
            nonlocal converted_refs
            if _inside_inline_code_or_math(line_text, match.start()):
                return match.group(0)
            k = key_from_printed_marker(html.unescape(match.group("key")))
            if not k or k not in body_mask_keys:
                return match.group(0)
            if _is_math_or_formula_superscript(
                line_text, match.start(), match.end(), key=k
            ):
                return match.group(0)
            out_k = body_mask_keys[k]
            converted_refs += 1
            embedded_ref_counts[out_k] += 1
            return f"[^{out_k}]"

        def _repl_unicode(match: re.Match[str], line_text: str = line) -> str:
            nonlocal converted_refs
            if _inside_inline_code_or_math(line_text, match.start()):
                return match.group(0)
            k = match.group("value").translate(_UNICODE_DIGITS)
            if k not in body_mask_keys:
                return match.group(0)
            out_k = body_mask_keys[k]
            converted_refs += 1
            embedded_ref_counts[out_k] += 1
            return f"[^{out_k}]"

        updated_line = _HTML_SUP_RE.sub(_repl_html, line)
        updated_line = _UNICODE_SUP_RE.sub(_repl_unicode, updated_line)
        if updated_line != line:
            lines_by_file[body_file][idx] = updated_line
            modified_files.add(body_file)
    return converted_refs


def _build_embedded_report(
    report: Mapping[str, Any],
    new_def_keys: list[str],
    normalized_defs: int,
    converted_refs: int,
    embedded_ref_counts: Counter[str],
    files_with_defs: set[str],
) -> dict[str, Any]:
    """Merge embedded normalization counters into the base endnote report."""
    new_report = dict(report)
    if new_report.get("status") in {"not_applicable", "no_definitions"}:
        new_report["status"] = "validated"
    new_report["valid"] = True
    new_report["definition_keys"] = sorted(set(new_report.get("definition_keys") or []) | set(new_def_keys))
    new_report["definition_count"] = int(new_report.get("definition_count") or 0) + len(new_def_keys)
    new_report["normalized_definition_count"] = int(new_report.get("normalized_definition_count") or 0) + normalized_defs
    new_report["converted_reference_count"] = int(new_report.get("converted_reference_count") or 0) + converted_refs
    merged_ref_counts = dict(new_report.get("reference_counts") or {})
    for k, count in embedded_ref_counts.items():
        merged_ref_counts[k] = int(merged_ref_counts.get(k, 0)) + count
    new_report["reference_counts"] = dict(sorted(merged_ref_counts.items()))
    existing_orphans = set(new_report.get("orphan_definition_keys") or [])
    new_orphans = {k for k in new_def_keys if merged_ref_counts.get(k, 0) == 0}
    new_report["orphan_definition_keys"] = sorted(existing_orphans | new_orphans)
    new_report["embedded_note_files"] = sorted(files_with_defs)
    return new_report


def _normalize_embedded_chapter_notes(
    source_texts: Mapping[str, str],
    file_roles: Mapping[str, str],
    report: Mapping[str, Any],
    *,
    scanned_data: Optional[
        tuple[
            list[dict[str, Any]],
            dict[str, dict[str, Any]],
            set[str],
            dict[str, set[int]],
        ]
    ] = None,
) -> tuple[dict[str, str], dict[str, Any]]:
    """Normalize raw endnote sections embedded under a Notes heading inside chapter files."""
    if scanned_data is None:
        active_segments, scanned_files, _, _ = _scan_embedded_note_segments(
            source_texts, file_roles
        )
    else:
        active_segments, scanned_files, _, _ = scanned_data

    if not active_segments:
        return dict(source_texts), dict(report)

    segments_per_key: dict[str, set[int]] = defaultdict(set)
    taken_md_def_positions: set[tuple[str, int]] = set()
    for seg_idx, seg in enumerate(active_segments, 1):
        for entry in seg["defs"]:
            segments_per_key[entry["raw_key"]].add(seg_idx)
            if entry["kind"] == "markdown":
                taken_md_def_positions.add((entry["file"], entry["line_index"]))

    existing_md_keys: set[str] = set(report.get("definition_keys") or [])
    for fn, text in source_texts.items():
        for line_idx, line in enumerate(text.splitlines()):
            match = _MARKDOWN_DEF_RE.match(line)
            if match and (fn, line_idx) not in taken_md_def_positions:
                existing_md_keys.add(match.group("key"))

    used_keys: set[str] = set(existing_md_keys)
    lines_by_file: dict[str, list[str]] = {
        name: list(info["lines"]) for name, info in scanned_files.items()
    }
    modified_files: set[str] = set()
    files_with_defs: set[str] = set()
    new_def_keys: list[str] = []
    normalized_defs = 0
    converted_refs = 0
    embedded_ref_counts: Counter[str] = Counter()

    for seg_idx, seg in enumerate(active_segments, 1):
        key_map: dict[str, list[str]] = defaultdict(list)
        for entry in seg["defs"]:
            raw_key = entry["raw_key"]
            needs_scope = len(segments_per_key[raw_key]) > 1 or raw_key in existing_md_keys
            base = f"fnc-ch{seg_idx}-{raw_key}" if needs_scope else raw_key
            out_key = base
            suffix = 2
            while out_key in used_keys:
                out_key = f"{base}-o{suffix}"
                suffix += 1
            used_keys.add(out_key)
            entry["output_key"] = out_key
            key_map[raw_key].append(out_key)
            new_def_keys.append(out_key)

            def_file = entry["file"]
            files_with_defs.add(def_file)
            if entry["kind"] != "markdown" or out_key != raw_key:
                lines_by_file[def_file][entry["line_index"]] = (
                    f"[^{out_key}]: {entry['content']}".rstrip()
                )
                normalized_defs += 1
                modified_files.add(def_file)
            for cont_file, cont_idx in entry["continuations"]:
                cont_line = lines_by_file[cont_file][cont_idx]
                if not cont_line.startswith("    "):
                    lines_by_file[cont_file][cont_idx] = f"    {cont_line}"
                    modified_files.add(cont_file)

        body_mask_keys = {
            raw_key: outs[0] for raw_key, outs in key_map.items() if len(outs) == 1
        }
        if not body_mask_keys:
            continue
        converted_refs += _rewrite_segment_body_references(
            seg,
            body_mask_keys,
            scanned_files,
            lines_by_file,
            modified_files,
            embedded_ref_counts,
        )

    transformed = dict(source_texts)
    for name in modified_files:
        transformed[name] = "\n".join(lines_by_file[name]) + (
            "\n" if scanned_files[name]["trailing_newline"] else ""
        )

    return transformed, _build_embedded_report(
        report,
        new_def_keys,
        normalized_defs,
        converted_refs,
        embedded_ref_counts,
        files_with_defs,
    )
