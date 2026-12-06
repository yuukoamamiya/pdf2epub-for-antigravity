"""Canonical identity and traversal helpers for modern nested TOC trees."""
from __future__ import annotations

from collections import Counter
from functools import lru_cache
import hashlib
import re
import unicodedata
from typing import Any, Iterator, Mapping, Sequence

from .footnote_keys import printed_label_from_key

TOCPath = tuple[int, ...]
TOC_TREE_SCHEMA_VERSION = 2
TOC_HEADING_CONTEXT_PROJECTION_VERSION = 5


def _valid_explicit_anchor(value: str) -> bool:
    if not value:
        return False
    start_categories = {"Lu", "Ll", "Lt", "Lm", "Lo", "Nl"}
    rest_categories = start_categories | {"Mn", "Mc", "Nd", "Pc"}
    first = value[0]
    if first not in "_:" and unicodedata.category(first) not in start_categories:
        return False
    return all(
        char in "_.:-" or unicodedata.category(char) in rest_categories
        for char in value[1:]
    )


def iter_toc_nodes(
    chapters: Any, parent_path: TOCPath = ()
) -> Iterator[tuple[TOCPath, Mapping[str, Any]]]:
    """Yield each mapping node in preorder with its 1-based structural path."""
    if not isinstance(chapters, list):
        return
    for index, node in enumerate(chapters, 1):
        if not isinstance(node, Mapping):
            continue
        path = parent_path + (index,)
        yield path, node
        yield from iter_toc_nodes(node.get("children", []), path)


def _path_text(path: Sequence[int]) -> str:
    return ".".join(str(part) for part in path)


def compose_numbered_title(title: str, label: Any) -> str:
    """Apply reviewed numbering once, preserving a matching source prefix."""
    value = str(title or "").strip()
    if not isinstance(label, str) or not label.strip():
        return value
    label = label.strip()
    prefix = _explicit_numbered_prefix(value, label)
    if prefix:
        return value
    if _numbered_prefix(value):
        raise ValueError(f"TOC title numbering conflicts with canonical label {label!r}: {value!r}")
    return f"{label} {value}".strip()


def _normalized_number(value: str) -> str:
    return re.sub(r"[()\s]", "", value).rstrip(".").casefold()


def _roman_number_pattern() -> str:
    return r"(?=[MDCLXVI])M{0,4}(?:CM|CD|D?C{0,3})(?:XC|XL|L?X{0,3})(?:IX|IV|V?I{0,3})"


def _valid_numbering_label(value: Any) -> bool:
    if not isinstance(value, str) or not value.strip() or any(ord(char) < 32 or char in "<>" for char in value):
        return False
    token = value.strip()
    atom = rf"(?:\d{{1,4}}(?:\.\d{{1,4}})*|{_roman_number_pattern()}|[A-Za-z])"
    return re.fullmatch(rf"(?:\(\s*{atom}\s*\)|{atom}\.?)", token, re.IGNORECASE) is not None


def _explicit_numbered_prefix(value: str, label: str) -> re.Match[str] | None:
    """Parse an exact leading label, including single-letter Roman numerals."""
    atom = rf"(?:\d{{1,4}}(?:\.\d{{1,4}})*|{_roman_number_pattern()}|[A-Za-z])"
    match = re.match(rf"^\s*(\(\s*{atom}\s*\)|{atom}\.?)((?=\s|$))", value, re.IGNORECASE)
    if match and _normalized_number(match.group(1)) == _normalized_number(label):
        return match
    return None


def strip_numbering_label(value: str, label: Any) -> str | None:
    """Return a title's numberless suffix when it begins with this exact label."""
    if not isinstance(label, str) or not label.strip():
        return None
    prefix = _explicit_numbered_prefix(value, label.strip())
    return value[prefix.end():].strip() if prefix else None


def _numbered_prefix(value: str) -> re.Match[str] | None:
    roman = _roman_number_pattern()
    atom = rf"(?:\d{{1,4}}(?:\.\d{{1,4}})*|{roman}|[A-Za-z])"
    match = re.match(rf"^\s*(\(\s*{atom}\s*\)|{atom}\.?)((?=\s|[、)]|$))", value, re.IGNORECASE)
    if match:
        marker = match.group(1).strip()
        bare = marker.strip("(). ")
        if len(bare) == 1 and bare.isalpha() and not any(char in marker for char in ".()"):
            return None
    return match

def toc_node_id(node: Mapping[str, Any], path: Sequence[int]) -> str:
    """Return the required explicit stable ID; paths are never node identity."""
    value = node.get("node_id")
    if isinstance(value, str) and value.strip():
        if value != value.strip():
            raise ValueError(f"TOC node at {_path_text(path)} has surrounding whitespace in node_id")
        return value
    raise ValueError(f"TOC node at {_path_text(path)} is missing required node_id")


def toc_node_anchor(node: Mapping[str, Any], path: Sequence[int]) -> str:
    """Return explicit anchor or a stable node_id-derived anchor."""
    toc_node_id(node, path)
    value = node.get("anchor")
    if isinstance(value, str) and value.strip():
        if value != value.strip() or not _valid_explicit_anchor(value):
            raise ValueError(f"TOC node at {_path_text(path)} has an unsafe explicit anchor")
        return value
    node_id = node.get("node_id")
    if isinstance(node_id, str) and node_id.strip():
        raw = node_id.strip()
        safe = re.sub(r"[^A-Za-z0-9_-]+", "-", raw).strip("-")
        if safe != raw or not safe:
            safe = (safe or "node") + "-" + hashlib.sha256(raw.encode("utf-8")).hexdigest()[:12]
        return f"toc-{safe}"
    raise ValueError(f"TOC node at {_path_text(path)} is missing required node_id")


def validate_toc_node_identities(chapters: Any) -> list[str]:
    """Report missing/repeated explicit IDs and anchors."""
    ids: list[str] = []
    anchors: list[str] = []
    errors = []
    for path, node in iter_toc_nodes(chapters):
        try:
            ids.append(toc_node_id(node, path))
            anchors.append(toc_node_anchor(node, path))
        except ValueError as exc:
            errors.append(str(exc))
    errors.extend(f"duplicate TOC node identity: {v}" for v, n in Counter(ids).items() if n > 1)
    errors.extend(f"duplicate TOC anchor: {v}" for v, n in Counter(anchors).items() if n > 1)
    for path, node in iter_toc_nodes(chapters):
        explicit = node.get("anchor")
        if explicit is not None and (
            not isinstance(explicit, str)
            or not explicit.strip()
            or explicit != explicit.strip()
            or not _valid_explicit_anchor(explicit)
        ):
            errors.append(f"invalid TOC anchor at {_path_text(path)}")
        binding_mode = node.get("binding_mode", "visible")
        if not isinstance(binding_mode, str) or binding_mode not in {"visible", "container_only"}:
            errors.append(f"invalid TOC binding_mode at {_path_text(path)}")
        visibility = node.get("navigation_visibility", "auto")
        if not isinstance(visibility, str) or visibility not in {"auto", "include", "exclude"}:
            errors.append(f"invalid TOC navigation_visibility at {_path_text(path)}")
        label = node.get("numbering_label")
        if label is not None and not _valid_numbering_label(label):
            errors.append(f"invalid TOC numbering_label at {_path_text(path)}")
        if label is not None:
            evidence = node.get("numbering_evidence")
            if not isinstance(evidence, Mapping) or type(evidence.get("page")) is not int or type(evidence.get("line")) is not int or not isinstance(evidence.get("excerpt"), str) or not evidence["excerpt"].strip():
                errors.append(f"TOC numbering_label requires numbering_evidence at {_path_text(path)}")
            if isinstance(label, str) and isinstance(node.get("title"), str):
                prefix = _numbered_prefix(node["title"].strip())
                if prefix and _normalized_number(prefix.group(1)) != _normalized_number(label.strip()):
                    errors.append(f"TOC numbering_label conflicts with title prefix at {_path_text(path)}")
    return errors


def toc_nodes_by_id(tree: Mapping[str, Any]) -> dict[str, tuple[TOCPath, Mapping[str, Any]]]:
    """Validate and index a schema-v2 tree by canonical node_id."""
    if type(tree.get("schema_version")) is not int or tree.get("schema_version") != TOC_TREE_SCHEMA_VERSION:
        raise ValueError(f"unsupported TOC schema; expected {TOC_TREE_SCHEMA_VERSION}")
    chapters = tree.get("chapters")
    if not isinstance(chapters, list):
        raise ValueError("TOC tree must contain a chapters array")
    errors = validate_toc_node_identities(chapters)
    if errors:
        raise ValueError("invalid TOC identity contract: " + "; ".join(errors))
    return {toc_node_id(node, path): (path, node) for path, node in iter_toc_nodes(chapters)}


def validate_toc_tree_correspondence(
    source: Mapping[str, Any], translated: Mapping[str, Any]
) -> list[str]:
    """Require identical canonical node IDs at identical structural paths."""
    try:
        source_nodes = toc_nodes_by_id(source)
        translated_nodes = toc_nodes_by_id(translated)
    except ValueError as exc:
        return [str(exc)]
    errors = []
    missing = sorted(set(source_nodes) - set(translated_nodes))
    extra = sorted(set(translated_nodes) - set(source_nodes))
    if missing:
        errors.append(f"translated TOC is missing node IDs: {missing}")
    if extra:
        errors.append(f"translated TOC has unknown node IDs: {extra}")
    moved = sorted(identity for identity in set(source_nodes) & set(translated_nodes)
                   if source_nodes[identity][0] != translated_nodes[identity][0])
    if moved:
        errors.append(f"translated TOC node paths changed: {moved}")
    for identity in set(source_nodes) & set(translated_nodes):
        source_node = source_nodes[identity][1]
        target_node = translated_nodes[identity][1]
        source_fields = {key: value for key, value in source_node.items() if key not in {"title", "children"}}
        target_fields = {key: value for key, value in target_node.items() if key not in {"title", "children"}}
        for defaults in ({"binding_mode": "visible", "navigation_visibility": "auto"},):
            for key, value in defaults.items():
                source_fields.setdefault(key, value)
                target_fields.setdefault(key, value)
        if source_fields != target_fields:
            changed = sorted(key for key in set(source_fields) | set(target_fields)
                             if source_fields.get(key) != target_fields.get(key))
            errors.append(f"translated TOC metadata changed for node {identity}: {changed}")
    return errors


def _contains_title(text: str, title: str) -> bool:
    return _title_occurrences(text, title) > 0


@lru_cache(maxsize=4096)
def _markdown_visible_text(value: str) -> str:
    """Render one label using project semantics, caching immutable output."""
    # Delayed import avoids a module cycle: converter uses toc_model while the
    # shared visibility helper lives beside the existing EPUB renderer.
    from .markdown_to_html import markdown_visible_text

    return markdown_visible_text(value)


def normalize_toc_source_label(value: str, *, markdown_source: bool = True) -> str:
    """Normalize a visible TOC label or a source Markdown heading label."""
    value = str(value).strip()
    # A footnote reference is a semantic marker attached to a heading label,
    # not part of its visible title. Preserve definitions such as [^1]: text.
    value = re.sub(r"\[\^[^\]]+\](?!:)", "", value)
    value = re.sub(r"\s+", " ", value)
    if markdown_source:
        # Reuse Python-Markdown's inline semantics. Literal underscores in
        # identifiers and escaped emphasis delimiters stay visible; code,
        # links, nested emphasis and entities match the document renderer.
        value = re.sub(r"^#{1,6}\s+", "", value)
        value = re.sub(r"\s+#+\s*$", "", value).strip()
        value = _markdown_visible_text(value)
    # Strip recognized inline HTML tags, retaining their visible text without
    # treating arbitrary angle-bracket prose as markup.
    if not markdown_source:
        value = re.sub(
            r"</?(?:sup|sub|em|strong|b|i|u|span|small|big|code|kbd|s|del|ins|mark|a|br|hr)\b(?:\s+[^<>]*)?\s*/?>",
            "",
            value,
            flags=re.IGNORECASE,
        )
    while len(value) >= 2 and (value[0], value[-1]) in {
        ("《", "》"), ("〈", "〉"), ("「", "」"), ("『", "』"),
        ("“", "”"), ("‘", "’"), ('"', '"'), ("'", "'"),
    }:
        value = value[1:-1].strip()
    return value.strip()


def toc_title_match_key(value: str) -> str:
    """Normalize whitespace and case for already-cleaned source or HTML labels."""
    value = re.sub(r"[\u2018\u2019\u02bc]", "'", str(value))
    value = re.sub(r"[\u201c\u201d]", '"', value)
    return re.sub(r"\s+", " ", value).strip().lower()


def toc_markdown_visible_title_candidates(
    text: str, title: str, candidate_kind: str | None = None
) -> list[str]:
    """Return visible titles evidenced by matching source Markdown blocks.

    The raw title is accepted as Markdown only when a matching source block
    supplies that exact syntax. Otherwise the TOC title remains literal.
    """
    expected = toc_title_match_key(normalize_toc_source_label(title, markdown_source=False))
    inventory = _source_title_inventory(text)
    literal = [row for row in inventory
               if (candidate_kind is None or row["kind"] == candidate_kind)
               and toc_title_match_key(row["visible"]) == expected]
    if literal:
        resolved_key = expected
    else:
        stripped_key = toc_title_match_key(
            normalize_toc_source_label(
                re.sub(r"<sup\b[^>]*>\d+</sup>", "", title, flags=re.IGNORECASE),
                markdown_source=False,
            )
        )
        stripped = [
            row for row in inventory
            if (candidate_kind is None or row["kind"] == candidate_kind)
            and toc_title_match_key(row["visible"]) == stripped_key
        ]
        if stripped:
            resolved_key = stripped_key
        else:
            fn_matches = [
                row for row in inventory
                if (candidate_kind is None or row["kind"] == candidate_kind)
                and "[^" in row["raw"]
                and toc_title_match_key(
                    normalize_toc_source_label(_flatten_markdown_footnotes(row["raw"]))
                ) == expected
            ]
            fn_visible_keys = {toc_title_match_key(row["visible"]) for row in fn_matches}
            if len(fn_visible_keys) == 1:
                resolved_key = next(iter(fn_visible_keys))
            else:
                exact = [row for row in inventory
                     if (candidate_kind is None or row["kind"] == candidate_kind)
                     and row["raw"] == title]
                visible_keys = {toc_title_match_key(row["visible"]) for row in exact}
                if len(visible_keys) != 1:
                    return []
                resolved_key = next(iter(visible_keys))
    matching = [row for row in inventory
                if toc_title_match_key(row["visible"]) == resolved_key]
    if candidate_kind is not None:
        same_kind = [row for row in matching if row["kind"] == candidate_kind]
        if not same_kind:
            return []
        matching = same_kind
    elif any(row["kind"] == "heading" for row in matching):
        matching = [row for row in matching if row["kind"] == "heading"]
    if not matching:
        return []
    return [row["visible"] for row in matching]


def _source_title_inventory(text: str) -> list[dict[str, Any]]:
    """Enumerate Markdown title candidates once with stable per-text IDs."""
    inventory: list[dict[str, Any]] = []
    fenced = False
    paragraph: list[str] = []
    paragraph_lines: list[tuple[int, str]] = []
    paragraph_start = 0

    def flush_paragraph():
        if paragraph:
            raw = " ".join(paragraph).strip()
            wrappers = ("<strong>", "<em>", "<b>", "<i>", "**", "__", "*", "_")
            if len(paragraph_lines) > 1 and any(raw.startswith(wrapper) and raw.endswith(
                {"<strong>": "</strong>", "<em>": "</em>", "<b>": "</b>", "<i>": "</i>"}.get(wrapper, wrapper)
            ) for wrapper in wrappers):
                inventory.append({
                    "candidate_id": paragraph_start,
                    "kind": "paragraph",
                    "raw": raw,
                    "visible": normalize_toc_source_label(raw, markdown_source=True),
                })
            else:
                for line_index, line_text in paragraph_lines:
                    inventory.append({
                        "candidate_id": line_index,
                        "kind": "paragraph",
                        "raw": line_text,
                        "visible": normalize_toc_source_label(line_text, markdown_source=True),
                    })
            paragraph.clear()
            paragraph_lines.clear()

    for line_index, line in enumerate(str(text or "").splitlines()):
        value = line.strip()
        if value.startswith(("```", "~~~")):
            flush_paragraph()
            fenced = not fenced
            continue
        if fenced:
            continue
        heading = re.match(r"^#{1,6}\s+(.*)$", value)
        if heading:
            flush_paragraph()
            raw = re.sub(r"\s+#+\s*$", "", heading.group(1)).strip()
            inventory.append({
                "candidate_id": line_index,
                "kind": "heading",
                "raw": raw,
                "visible": normalize_toc_source_label(raw, markdown_source=True),
            })
            continue
        if re.match(r"^(?:=+|-+)\s*$", value) and paragraph:
            raw = " ".join(paragraph).strip()
            paragraph.clear()
            paragraph_lines.clear()
            inventory.append({
                "candidate_id": paragraph_start,
                "kind": "heading",
                "raw": raw,
                "visible": normalize_toc_source_label(raw, markdown_source=True),
            })
            continue
        if not value:
            flush_paragraph()
            continue
        if not paragraph:
            paragraph_start = line_index
        paragraph.append(value)
        paragraph_lines.append((line_index, value))
    flush_paragraph()
    return inventory


def _title_occurrences(text: str, title: str, candidate_kind: str | None = None) -> int:
    expected = toc_title_match_key(normalize_toc_source_label(title, markdown_source=False))
    inventory = _source_title_inventory(text)
    literal = [row for row in inventory
               if (candidate_kind is None or row["kind"] == candidate_kind)
               and toc_title_match_key(row["visible"]) == expected]
    matched = literal or [row for row in inventory
                          if (candidate_kind is None or row["kind"] == candidate_kind)
                          and row["raw"] == title]
    if not literal and len({toc_title_match_key(row["visible"]) for row in matched}) != 1:
        return 0
    return len(matched)


def _flatten_markdown_footnotes(raw: str) -> str:
    """Replace Markdown footnote references [^key] with their printed labels."""
    def _repl(match: re.Match[str]) -> str:
        key = match.group(1)
        if key.isdigit():
            return key
        if key.startswith(("fnm-", "fnc-")):
            decoded = printed_label_from_key(key)
            if decoded != key:
                return decoded
        return match.group(0)

    return re.sub(r"\[\^([^\]]+)\](?!:)", _repl, raw)


def project_toc_ownership(
    chapters: Any,
    progress: Mapping[str, Any],
    source_texts: Mapping[str, str],
) -> dict[str, dict[str, Any]]:
    """Project every logical node onto exactly one physical Markdown file.

    Progress units own themselves and all descendants up to another unit.
    Unowned structural ancestors are assigned to their first source-order
    descendant unit. Visible labels must occur in source text; only reviewed
    ``binding_mode: container_only`` nodes may lack one.
    """
    identity_errors = validate_toc_node_identities(chapters)
    if identity_errors:
        raise ValueError("invalid TOC ownership identities: " + "; ".join(identity_errors))
    nodes = {path: node for path, node in iter_toc_nodes(chapters)}
    by_id = {toc_node_id(node, path): path for path, node in nodes.items()}
    if not nodes:
        raise ValueError("TOC ownership projection requires logical nodes")

    raw_units = progress.get("units")
    if not isinstance(raw_units, list) or not raw_units:
        raise ValueError("tree_progress.json must contain non-empty units")
    if any(not isinstance(unit, Mapping) for unit in raw_units):
        raise ValueError("tree_progress.json units must all be objects")

    units_by_path: dict[tuple[int, ...], Mapping[str, Any]] = {}
    names_by_path: dict[tuple[int, ...], list[str]] = {}
    texts_by_path: dict[tuple[int, ...], dict[str, str]] = {}
    claimed_files: set[str] = set()
    for unit in raw_units:
        identity = unit.get("node_id")
        path = by_id.get(identity) if isinstance(identity, str) else None
        if path is None:
            raise ValueError(f"progress unit has unknown or missing node_id: {identity!r}")
        index_path = unit.get("index_path")
        if index_path is not None and (
            not isinstance(index_path, list)
            or any(type(part) is not int or part < 1 for part in index_path)
            or tuple(index_path) != path
        ):
            raise ValueError(f"progress index_path disagrees with node_id {identity}")
        if path in units_by_path:
            raise ValueError(f"multiple progress units claim TOC node {identity}")
        part_files = unit.get("part_files")
        if part_files is not None and (
            not isinstance(part_files, list)
            or any(not isinstance(name, str) or not name.strip() for name in part_files)
        ):
            raise ValueError(f"progress part_files must be a list of non-empty filenames for {identity}")
        raw_names = part_files if part_files is not None else [unit.get("file")]
        if any(not isinstance(name, str) or not name.strip() for name in raw_names):
            raise ValueError(f"progress unit {identity} has invalid filenames")
        names = list(raw_names)
        if not names:
            raise ValueError(f"progress unit {identity} has no owned Markdown files")
        if len(names) != len(set(names)) or any(name in claimed_files for name in names):
            raise ValueError(f"duplicate physical file ownership in progress unit {identity}")
        claimed_files.update(names)
        missing = [name for name in names if name not in source_texts]
        if missing:
            raise ValueError(f"missing source texts for TOC ownership: {missing}")
        units_by_path[path] = unit
        names_by_path[path] = names
        if any(not isinstance(source_texts[name], str) for name in names):
            raise ValueError(f"source texts must be strings for progress unit {identity}")
        texts_by_path[path] = {name: source_texts[name] for name in names}

    ordered_unit_paths = sorted(units_by_path)
    owner_by_node: dict[tuple[int, ...], tuple[int, ...]] = {}
    for path in nodes:
        if path in units_by_path:
            owner_by_node[path] = path
            continue
        ancestors = [candidate for candidate in ordered_unit_paths
                     if len(candidate) < len(path) and path[:len(candidate)] == candidate]
        if ancestors:
            owner_by_node[path] = max(ancestors, key=len)
            continue
        descendants = [candidate for candidate in ordered_unit_paths
                       if len(candidate) > len(path) and candidate[:len(path)] == path]
        if descendants:
            owner_by_node[path] = min(descendants)
            continue
        raise ValueError(f"TOC node {toc_node_id(nodes[path], path)} has no progress-unit owner")

    projected: dict[str, dict[str, Any]] = {}
    rows_by_file: dict[str, list[dict[str, Any]]] = {
        name: [] for names in names_by_path.values() for name in names
    }
    used_candidates: set[tuple[tuple[int, ...], str, int]] = set()
    inventories_by_file = {
        name: _source_title_inventory(text)
        for texts in texts_by_path.values()
        for name, text in texts.items()
    }

    for path, node in iter_toc_nodes(chapters):
        unit_path = owner_by_node[path]
        names = names_by_path[unit_path]
        node_id = toc_node_id(node, path)
        source_title = compose_numbered_title(
            str(node.get("title") or ""), node.get("numbering_label")
        )
        explicit_container = node.get("binding_mode") == "container_only"
        literal_key = toc_title_match_key(normalize_toc_source_label(source_title, markdown_source=False))
        inventories = {name: inventories_by_file[name] for name in names}
        literal_matches = {
            name: [candidate for candidate in inventory
                   if toc_title_match_key(candidate["visible"]) == literal_key]
            for name, inventory in inventories.items()
        }
        preferred_matches: dict[str, list[dict[str, Any]]] | None = None
        flattened_footnote = False
        if any(literal_matches.values()):
            resolved_key = literal_key
            unfootnoted = {
                name: [candidate for candidate in rows if "[^" not in candidate["raw"]]
                for name, rows in literal_matches.items()
            }
            preferred_matches = unfootnoted if any(unfootnoted.values()) else literal_matches
        else:
            stripped_key = toc_title_match_key(
                normalize_toc_source_label(
                    re.sub(r"<sup\b[^>]*>(?:\[\s*\d+\s*\]|\d+)</sup>|(?<=[’'”\")\]])\d+(?=\s|$)", "", source_title, flags=re.IGNORECASE),
                    markdown_source=False,
                )
            )
            stripped_matches = {
                name: [
                    candidate for candidate in inventory
                    if toc_title_match_key(candidate["visible"]) == stripped_key
                    or toc_title_match_key(normalize_toc_source_label(re.sub(r"<sup\b[^>]*>(?:\[\s*\d+\s*\]|\d+)</sup>|\[\^[^\]\s]+\]", "", candidate["raw"], flags=re.IGNORECASE))) == stripped_key
                ]
                for name, inventory in inventories.items()
            }
            if any(stripped_matches.values()):
                resolved_key = stripped_key
                preferred_matches = stripped_matches
            else:
                # A heading with a footnote marker [^key] may have had its
                # pre-normalization <sup>label</sup> flattened to label in
                # toc_tree.json.
                fn_matches = {
                    name: [
                        candidate for candidate in inventory
                        if "[^" in candidate["raw"]
                        and toc_title_match_key(
                            normalize_toc_source_label(_flatten_markdown_footnotes(candidate["raw"]))
                        ) == literal_key
                    ]
                    for name, inventory in inventories.items()
                }
                fn_visible_keys = {
                    toc_title_match_key(candidate["visible"])
                    for rows in fn_matches.values() for candidate in rows
                }
                if len(fn_visible_keys) == 1:
                    resolved_key = next(iter(fn_visible_keys))
                    preferred_matches = fn_matches
                    flattened_footnote = True
                else:
                    # A marked legacy TOC label is interpreted as Markdown only when
                    # the owning source contains that exact raw label.
                    exact_matches = {
                        name: [candidate for candidate in inventory if candidate["raw"] == source_title]
                        for name, inventory in inventories.items()
                    }
                    visible_keys = {
                        toc_title_match_key(candidate["visible"])
                        for rows in exact_matches.values() for candidate in rows
                    }
                    if len(visible_keys) == 1:
                        resolved_key = next(iter(visible_keys))
                        preferred_matches = exact_matches
                    else:
                        resolved_key = None
        matched = {
            name: [candidate for candidate in inventory
                   if resolved_key is not None
                   and (
                       toc_title_match_key(candidate["visible"]) == resolved_key
                       or toc_title_match_key(normalize_toc_source_label(re.sub(r"<sup\b[^>]*>(?:\[\s*\d+\s*\]|\d+)</sup>|\[\^[^\]\s]+\]", "", candidate["raw"], flags=re.IGNORECASE))) == resolved_key
                   )]
            for name, inventory in inventories.items()
        }
        candidate_kind = "heading" if any(
            candidate["kind"] == "heading" for rows in matched.values() for candidate in rows
        ) else "paragraph"
        matched = {
            name: [candidate for candidate in rows if candidate["kind"] == candidate_kind]
            for name, rows in matched.items()
        }
        preferred_by_file: dict[str, list[dict[str, Any]]] | None = None
        if preferred_matches is not None:
            preferred_ids = {
                name: {candidate["candidate_id"] for candidate in rows}
                for name, rows in preferred_matches.items()
            }
            preferred_by_file = {
                name: [
                    candidate for candidate in rows
                    if candidate["candidate_id"] in preferred_ids.get(name, set())
                ]
                for name, rows in matched.items()
            }
        match_counts = {name: len(rows) for name, rows in matched.items()}
        # An explicit container owns a navigation position, not a source-title
        # occurrence. Leave matching candidates available to visible nodes.
        match = None
        occurrence = None
        if not explicit_container:
            search_pools = (preferred_by_file, matched) if preferred_by_file is not None else (matched,)
            for pool in search_pools:
                for name in names:
                    available = [candidate for candidate in pool[name]
                                 if (unit_path, name, candidate["candidate_id"]) not in used_candidates]
                    if available:
                        match = name
                        selected = available[0]
                        used_candidates.add((unit_path, name, selected["candidate_id"]))
                        occurrence = next(
                            index for index, candidate in enumerate(matched[name], 1)
                            if candidate["candidate_id"] == selected["candidate_id"]
                        )
                        break
                if match is not None:
                    break
        if match is None and not explicit_container:
            children = node.get("children") or []
            if (
                children
                and isinstance(node.get("start_page"), int)
                and isinstance(children[0].get("start_page"), int)
                and node["start_page"] < children[0]["start_page"]
            ):
                explicit_container = True
            else:
                raise ValueError(f"visible TOC node {node_id} ({source_title!r}) is absent from its owning source unit")
        owner_file = match or names[0]
        resolved_visible_title = (
            matched[match][occurrence - 1]["visible"] if match and occurrence
            else source_title
        )
        row = {
            "node_id": node_id,
            "path": path,
            "source_title": source_title,
            "expected_visible_title": resolved_visible_title,
            "flattened_footnote": flattened_footnote,
            "owner_file": owner_file,
            "binding_mode": "visible" if match else "container_only",
            "structural_ancestor": path != unit_path and not (len(path) > len(unit_path) and path[:len(unit_path)] == unit_path),
            "source_occurrence": occurrence or 0,
            "source_match_count": match_counts[owner_file],
            "source_candidate_kind": candidate_kind if match else "container_only",
        }
        rows_by_file[owner_file].append(row)

    for unit_path, names in names_by_path.items():
        unit_id = toc_node_id(nodes[unit_path], unit_path)
        for name in names:
            unit_row = next((row for row in rows_by_file[name]
                             if row["node_id"] == unit_id and row["path"] == unit_path), None)
            projected[name] = {
                "unit_node_id": unit_id,
                "unit_path": unit_path,
                "binding_mode": unit_row["binding_mode"] if unit_row else "container_only",
                "headings": rows_by_file[name],
            }
    return projected
