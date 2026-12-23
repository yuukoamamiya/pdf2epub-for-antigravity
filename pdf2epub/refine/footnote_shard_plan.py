"""Plan complete, disjoint review groups without splitting continuation evidence."""
from __future__ import annotations

import json
from collections import defaultdict
from pathlib import Path
from typing import Any, Mapping

from ..batching_service import batching_config, estimate_tokens, positive_int
from ..workflow_contracts import sha256_file, sha256_text
from .footnote_page_evidence import page_sidecar_index
from .footnote_review_packet import build_review_packet
from .footnote_source import unit_records
from .footnote_validation_audit import required_review_addresses


def digest(value: Any) -> str:
    return sha256_text(json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")))


def inside(root: Path, relative: str) -> Path:
    path = (root / relative).resolve()
    if not path.is_relative_to(root.resolve()):
        raise ValueError(f"footnote shard path escapes output directory: {relative}")
    return path


def _address(row: Mapping[str, Any]) -> str:
    return f"{int(row['page'])}:{row.get('source') or 'primary'}:{int(row['block'])}"


def _task_pages(row: Mapping[str, Any]) -> set[int]:
    pages = {int(page) for page in row.get("pages", [])}
    pages.update(int(page) for page in row.get("task_pages", []))
    pages.update(int(page) for page in (row.get("visual_files") or {}))
    return pages


def _task_owners(row: Mapping[str, Any]) -> set[int]:
    pages = {int(item["page"]) for item in row.get("candidate_refs", [])}
    for name in ("source_note", "source_address"):
        if isinstance(row.get(name), Mapping) and row[name].get("page"):
            pages.add(int(row[name]["page"]))
    return pages or {min(_task_pages(row), default=0)}


def _review_groups(packet, required, tasks):
    # Ordinary adjacent-page windows stay read-only. Joining every such window
    # would make a long run of unrelated bottom notes one indivisible task.
    pages = {int(ref.split(":")[0]) for ref in required}
    pages.update(int(row["page"]) for row in packet["regions"])
    dependencies = [set(chain["pages"]) for chain in packet["continuation_chains"]]
    for task in tasks:
        owners = _task_owners(task)
        pages.update(owners)
        dependencies.append(owners)
    for task in packet["continuation_reviews"]:
        dependencies.append(_task_owners(task) | _task_pages(task))
    for item in packet["candidates"].values():
        if item.get("local_role") == "footnote_continuation" or item.get("continuation_evidence"):
            page = int(item["page"])
            if page > 1:
                dependencies.append({page - 1, page})
    parent = {}

    def find(page):
        while page != parent.setdefault(page, page):
            parent[page] = parent[parent[page]]
            page = parent[page]
        return page

    for dependency in dependencies:
        if dependency:
            first = min(dependency)
            for page in dependency:
                parent[find(page)] = find(first)
    groups = defaultdict(set)
    for page in sorted(pages):
        groups[find(page)].add(page)
    return list(groups.values())


def _project(packet, required, audit_tasks, owners, sidecars, units, images):
    def touches(row):
        return bool(owners.intersection(row["pages"]))

    windows = [row for row in packet["cross_page_windows"] if touches(row)]
    chains = [row for row in packet["continuation_chains"] if touches(row)]
    gaps = [row for row in packet["continuation_reviews"] if owners & _task_owners(row)]
    audits = [row for row in audit_tasks if owners & _task_owners(row)]
    regions = [row for row in packet["regions"] if row["page"] in owners]
    evidence = owners - {0}
    for row in [*windows, *chains, *gaps, *audits]:
        evidence.update(_task_pages(row))
    # An explicit two-page continuation may start at a high-confidence note
    # with no writable task on the preceding page.
    for item in packet["candidates"].values():
        if item["page"] in owners and (item.get("local_role") == "footnote_continuation" or item.get("continuation_evidence")):
            if int(item["page"]) > 1:
                evidence.add(int(item["page"]) - 1)
    candidates = {ref: row for ref, row in packet["candidates"].items() if row["page"] in evidence}
    assigned = sorted(ref for ref in required if int(ref.split(":")[0]) in owners)
    optional = {
        _address(ref) for task in audits for ref in task.get("candidate_refs", [])
        if _address(ref) in candidates
    } - set(assigned)
    context = []
    for number in sorted(evidence):
        row = dict(images.get(number, {"page": number}))
        for source, sidecar in sidecars.get(number, {}).items():
            name = "sidecar" if source == "primary" else "secondary_sidecar"
            row[name] = sidecar["path"]
            row[name + "_sha256"] = sidecar["sha256"]
        context.append(row)
    return {
        "schema_version": packet["schema_version"],
        "task": "footnote-review-shard",
        "source_kind": packet["source_kind"],
        "ocr_evidence_mode": packet["ocr_evidence_mode"],
        "assigned_candidates": assigned,
        "optional_candidates": sorted(optional),
        "assigned_pages": sorted(owners - {0}),
        "evidence_pages": sorted(evidence),
        "read_only_pages": sorted(evidence - owners),
        "units": [
            unit for unit in units
            if any(unit["page_range"][0] <= page <= unit["page_range"][1] for page in owners)
        ],
        "visual_pages": context,
        "regions": regions,
        "candidates": candidates,
        "cross_page_windows": windows,
        "continuation_chains": chains,
        "continuation_reviews": gaps,
        "result_audit_tasks": audits,
    }


def _cost(data, limits):
    text = json.dumps(data, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    costs = {
        "image_count": len(data["evidence_pages"]),
        "size_bytes": len(text.encode("utf-8")),
        "estimated_tokens": estimate_tokens(text),
    }
    costs["oversize_reasons"] = [field for field, limit in limits.items() if costs[field] > limit]
    return costs


def plan_review_shards(root: Path, report: Mapping[str, Any], config: Mapping[str, Any] | None):
    packet = build_review_packet(report)
    required = {f"{p}:{s}:{b}" for p, s, b in required_review_addresses(report)}
    audit = report.get("result_audit") or {}
    audits = [*audit.get("findings", []), *audit.get("reviewed_candidate_tasks", [])]
    groups = _review_groups(packet, required, [*packet["continuation_reviews"], *audits])
    if not groups or report.get("footnote_mode") == "disabled":
        return []
    sidecars = page_sidecar_index(root, report)
    units = []
    if (root / "ocr_markdown/tree_progress.json").is_file():
        for unit in unit_records(root):
            name = unit["name"]
            path = inside(root, f"ocr_markdown/{name}")
            units.append({
                "file": name,
                "chapter_id": unit["chapter_id"],
                "index_path": unit["index_path"],
                "page_range": [unit["start_page"], unit["end_page"]],
                "source_sha256": sha256_file(path) if path.is_file() else None,
            })
    images = {row["page"]: dict(row) for row in packet["visual_pages"]}
    for row in [*images.values(), *packet["regions"]]:
        for field in ("visual_file", "region_visual_file"):
            if row.get(field):
                path = inside(root, row[field])
                if not path.is_file():
                    raise ValueError(f"Missing footnote visual evidence: {row[field]}")
                row[field + "_sha256"] = sha256_file(path)
    batching = batching_config(config)
    options = ((config or {}).get("footnotes") or {}).get("review_batching") or {}
    limits = {
        "image_count": positive_int(options.get("max_images"), 32),
        "size_bytes": positive_int(options.get("max_bytes"), batching["single_file_max_bytes"]),
        "estimated_tokens": positive_int(options.get("max_tokens"), batching["max_source_tokens"]),
    }

    def project(owners):
        data = _project(packet, required, audits, owners, sidecars, units, images)
        data["footnote_mode"] = report["footnote_mode"]
        return data, _cost(data, limits)

    result = []
    current = set()
    previous = None
    for group in groups:
        candidate = project(current | group)
        if previous and candidate[1]["oversize_reasons"]:
            result.append(previous)
            current = set()
            candidate = project(group)
        current.update(group)
        previous = candidate
    if previous:
        result.append(previous)
    return result
