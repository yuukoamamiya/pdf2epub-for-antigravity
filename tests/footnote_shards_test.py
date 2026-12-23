"""Real prepare → scoped review → merge → validate/apply regressions."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from pdf2epub.refine.footnote_apply import apply_footnote_normalization
from pdf2epub.refine.footnote_handoff import prepare_footnote_subagent
from pdf2epub.refine.footnote_shard_plan import plan_review_shards
from pdf2epub.refine.footnote_shards import merge_footnote_decisions
from pdf2epub.refine.footnote_validation import validate_footnote_decisions

CONFIG = {"footnotes": {"review_batching": {"max_images": 1}},
          "subagent": {"batching": {"max_concurrency": 2}}}


def put(path: Path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value), encoding="utf-8")


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def prepare(root):
    return read(prepare_footnote_subagent(root, book_title="Scoped note test", config=CONFIG)["manifest"])


def book(root, count=3, *, candidates=True):
    units = []
    chapters = []
    for number in range(1, count + 1):
        chapter = f"chapter_{number}"
        name = chapter + ".md"
        text = f"Body on page {number}."
        blocks = [{"order": 0, "label": "Text", "bbox": [80, 580, 920, 630], "html": text}]
        if candidates:
            blocks.append({"order": 1, "label": "Text", "bbox": [80, 630, 920, 680],
                           "html": f"{number} Possibly a footnote."})
        put(root / f"pages/page_{number:03d}.ocr.json", {
            "schema_version": 1, "page_number": number, "backend": "test",
            "page_box": [0, 0, 1000, 1000], "blocks": blocks,
        })
        units.append({"file": name, "node_id": chapter, "page_range": [number, number], "index_path": [number]})
        chapters.append({"node_id": chapter, "level": 1, "title": chapter, "children": []})
        (root / "ocr_markdown").mkdir(exist_ok=True)
        (root / "ocr_markdown" / name).write_text(text + "\n", encoding="utf-8")
    put(root / "ocr_markdown/tree_progress.json", {"units": units})
    put(root / "toc_tree.json", {"chapters": chapters})
    return prepare(root)


def submit(root, worker):
    scope = read(root / worker["manifest"])
    payload = {
        "schema_version": scope["schema_version"],
        "assignment_sha256": scope["assignment_sha256"],
        "decisions": [],
        "region_audits": [{"region_id": region["region_id"], "disposition": "body_region",
                           "decisions": []} for region in scope["regions"]],
    }
    for ref in scope["assigned_candidates"]:
        page, source, block = ref.split(":")
        payload["decisions"].append({"page": int(page), "source": source, "block": int(block), "role": "body"})
    put(root / worker["decision_file"], payload)
    return payload


def test_shards_scope_resume_idempotent_merge_and_apply(tmp_path):
    manifest = book(tmp_path)
    workers = manifest["worker_handoffs"]
    assert len(workers) == 3
    assert [len(wave["worker_ids"]) for wave in manifest["dispatch_plan"]] == [1, 1, 1]
    assert all(wave["max_concurrency"] == 1 for wave in manifest["dispatch_plan"])
    for index, worker in enumerate(workers, 1):
        scope = read(tmp_path / worker["manifest"])
        assert scope["assigned_candidates"] == [f"{index}:primary:1"]
        assert scope["read_only_pages"] == ([2] if index != 2 else [1, 3])
        assert worker["oversize_reasons"] == ["image_count"]
        prompt = (tmp_path / worker["prompt"]).read_text(encoding="utf-8")
        assert worker["decision_file"] in prompt
        assert "footnote_candidates.json" not in prompt
    submit(tmp_path, workers[0])
    resumed = prepare(tmp_path)
    assert resumed["pending_files"] == [worker["decision_file"] for worker in workers[1:]]
    for worker in workers[1:]:
        submit(tmp_path, worker)
    assert prepare(tmp_path)["dispatch_plan"] == []
    assert merge_footnote_decisions(tmp_path, config=CONFIG)["decision_count"] == 3
    from pdf2epub.commands.diagnostics import _review_gates

    gate = next(g for g in _review_gates(tmp_path) if g["name"] == "footnote")
    assert not gate["needs_subagent"]
    assert gate["worker_status"] == {"completed": 3}
    merged = (tmp_path / "footnote_decisions.json").read_bytes()
    assert validate_footnote_decisions(tmp_path, config=CONFIG)["valid"]
    assert apply_footnote_normalization(tmp_path, config=CONFIG)["valid"]
    assert merge_footnote_decisions(tmp_path, config=CONFIG)["decision_count"] == 3
    assert (tmp_path / "footnote_decisions.json").read_bytes() == merged
    assert prepare(tmp_path)["pending_files"] == []


@pytest.mark.parametrize("damage", [
    "missing", "duplicate", "nested_duplicate", "foreign", "stale", "tamper", "sidecar", "input",
])
def test_merge_fails_closed_and_preserves_published_decisions(tmp_path, damage):
    workers = book(tmp_path)["worker_handoffs"]
    responses = [submit(tmp_path, worker) for worker in workers]
    merge_footnote_decisions(tmp_path, config=CONFIG)
    before = (tmp_path / "footnote_decisions.json").read_bytes()
    first = responses[0]
    if damage == "missing":
        first["decisions"] = []
    if damage == "duplicate":
        first["decisions"] *= 2
    if damage == "nested_duplicate":
        first["region_audits"][0]["decisions"] = first["decisions"]
    if damage == "foreign":
        first["decisions"].extend(responses[1]["decisions"])
    if damage == "stale":
        first["assignment_sha256"] = "old"
    if damage == "tamper":
        put(tmp_path / workers[0]["manifest"], {})
    if damage == "sidecar":
        put(tmp_path / "pages/page_001.ocr.json", {})
    if damage == "input":
        path = tmp_path / "footnote_candidates.json"
        report = read(path)
        report["pages"][0]["candidates"][0]["requires_marker_context"] = True
        put(path, report)
    put(tmp_path / workers[0]["decision_file"], first)
    with pytest.raises(ValueError):
        merge_footnote_decisions(tmp_path, config=CONFIG)
    assert (tmp_path / "footnote_decisions.json").read_bytes() == before
    if damage in {"missing", "duplicate", "nested_duplicate", "foreign", "stale"}:
        assert prepare(tmp_path)["pending_files"] == [workers[0]["decision_file"]]


def test_zero_candidates_and_indivisible_continuation(tmp_path):
    empty = tmp_path / "empty"
    assert not book(empty, candidates=False)["worker_handoffs"]
    assert merge_footnote_decisions(empty, config=CONFIG)["status"] == "not_applicable"
    assert not (empty / "footnote_decisions.json").exists()
    root = tmp_path / "real"
    book(root)
    report = read(root / "footnote_candidates.json")
    report["continuation_chains"] = [{"pages": [1, 2, 3], "candidate_refs": [
        {"page": number, "source": "primary", "block": 1} for number in (1, 2, 3)
    ]}]
    [(scope, cost)] = plan_review_shards(root, report, CONFIG)
    assert scope["assigned_pages"] == [1, 2, 3]
    assert cost["oversize_reasons"] == ["image_count"]


def test_stale_merge_cannot_validate_and_only_changed_unit_is_redispatched(tmp_path):
    workers = book(tmp_path)["worker_handoffs"]
    for worker in workers:
        submit(tmp_path, worker)
    merge_footnote_decisions(tmp_path, config=CONFIG)
    path = tmp_path / "footnote_decisions.json"
    old = read(path)
    old["decisions"][0]["role"] = "citation"
    put(path, old)
    bad = validate_footnote_decisions(tmp_path, config=CONFIG)
    assert not bad["valid"] and "footnote-merge" in bad["errors"][0]
    merge_footnote_decisions(tmp_path, config=CONFIG)
    assert validate_footnote_decisions(tmp_path, config=CONFIG)["valid"]
    source = tmp_path / "ocr_markdown/chapter_2.md"
    source.write_text("Changed source.", encoding="utf-8")
    with pytest.raises(ValueError, match="Stale or altered"):
        merge_footnote_decisions(tmp_path, config=CONFIG)
    resumed = prepare(tmp_path)
    assert [row["status"] for row in resumed["worker_handoffs"]] == ["completed", "pending", "completed"]
    replacement = resumed["worker_handoffs"][1]
    assert resumed["pending_files"] == [replacement["decision_file"]]
    assert (tmp_path / workers[1]["decision_file"]).exists()
    assert replacement["assignment_sha256"] != workers[1]["assignment_sha256"]
    submit(tmp_path, replacement)
    merge_footnote_decisions(tmp_path, config=CONFIG)
    assert validate_footnote_decisions(tmp_path, config=CONFIG)["valid"]


def test_duplicate_worker_and_modified_image_are_rejected(tmp_path):
    manifest = book(tmp_path)
    worker = manifest["worker_handoffs"][0]
    manifest["worker_handoffs"][1] = worker
    put(tmp_path / "footnote_subagent_manifest.json", manifest)
    submit(tmp_path, worker)
    with pytest.raises(ValueError, match="altered"):
        merge_footnote_decisions(tmp_path, config=CONFIG)
    report = read(tmp_path / "footnote_candidates.json")
    (tmp_path / "test.png").write_bytes(b"first")
    report["pages"][0]["visual_file"] = "test.png"
    first = plan_review_shards(tmp_path, report, CONFIG)
    (tmp_path / "test.png").write_bytes(b"second")
    second = plan_review_shards(tmp_path, report, CONFIG)
    assert first[0] != second[0] and first[1] != second[1] and first[2] == second[2]


@pytest.mark.parametrize("budget", ["max_bytes", "max_tokens"])
def test_budget_oversize_notes_stay_complete(tmp_path, budget):
    book(tmp_path)
    report = read(tmp_path / "footnote_candidates.json")
    report["pages"][1]["candidates"][0]["local_role"] = "footnote_continuation"
    plan = plan_review_shards(tmp_path, report, {"footnotes": {"review_batching": {budget: 1}}})
    assert [scope["assigned_pages"] for scope, _ in plan] == [[1, 2], [3]]
    assert all(cost["oversize_reasons"] for _, cost in plan)
