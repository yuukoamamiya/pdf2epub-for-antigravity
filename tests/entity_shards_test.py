"""End-to-end local entity preparation, proposals and final review, without model calls."""

import json
from types import SimpleNamespace

import pytest

from pdf2epub.commands import dispatch_recovery, entities
from pdf2epub.entity_context import prepare_entity_subagent_task
from pdf2epub.entity_extractor import create_entity_template, validate_entities
from pdf2epub.entity_shards import prepare_aggregate
from pdf2epub.glossary import build_metadata_glossary_context, build_unit_glossary_contexts
from pdf2epub.worker_glossary_context import compact_glossary_entry
from pdf2epub.special_unit_context import term_candidates
from pdf2epub.workflow_contracts import atomic_write_json


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def prepare(root):
    source = root / "polished_markdown"
    if not source.exists():
        source.mkdir()
        for i in range(5):
            (source / f"{i}.md").write_text(f"Capital appears here {i}.", encoding="utf-8")
    config = {"subagent": {"batching": {"entity_max_files": 1, "max_concurrency": 2}}}
    prepare_entity_subagent_task(root, "Sample", source, "polished", "English", "Chinese", config)
    return read(root / "entity_subagent_manifest.json")


def complete(root, manifest):
    for worker in manifest["worker_handoffs"]:
        scope = read(root / worker["manifest"])
        assert set(scope["source_sha256"]) == set(worker["assigned_files"])
        assert set(scope["context_files"]) == set(worker["assigned_files"])
        proposal = read(root / scope["template_file"])
        proposal["metadata"]["extraction_complete"] = True
        atomic_write_json(root / worker["output_file"], proposal)


def test_dispatch_propose_aggregate_validate_resume(tmp_path, monkeypatch, capsys):
    context = SimpleNamespace(output_dir=tmp_path, config={}, book_title="Sample")
    monkeypatch.setattr(entities, "load_book_context", lambda *a, **kw: context)
    monkeypatch.setattr(dispatch_recovery, "_context", lambda args: context)
    manifest = prepare(tmp_path)
    args = SimpleNamespace(task="extract-entities", wave=None, json=True)
    assert dispatch_recovery.dispatch_plan_command(args) == 0
    waves = json.loads(capsys.readouterr().out)["dispatch_plan"]
    assert [len(w["workers"]) for w in waves] == [2, 2, 1]
    assert entities.extract_entities_aggregate_command(args) == 1
    complete(tmp_path, manifest)
    target = tmp_path / "translation_entities.json"
    result = read(tmp_path / manifest["template_file"])
    result["metadata"]["extraction_complete"] = True
    atomic_write_json(target, result)
    assert entities.extract_entities_validate_command(args) == 1
    assert entities.extract_entities_aggregate_command(args) == 0
    assert dispatch_recovery.dispatch_plan_command(args) == 0
    assert json.loads(capsys.readouterr().out)["dispatch_plan"] == []
    aggregate = read(tmp_path / "entity_aggregate_manifest.json")
    assert len(aggregate["proposal_sha256"]) == 5
    assert entities.extract_entities_validate_command(args) == 1
    result["metadata"]["aggregate_sha256"] = aggregate["aggregate_sha256"]
    atomic_write_json(target, result)
    proposal = tmp_path / manifest["worker_handoffs"][0]["output_file"]
    prior = proposal.read_bytes()
    proposal.write_bytes(prior + b" ")
    assert entities.extract_entities_validate_command(args) == 1
    baseline = tmp_path / "entity_completed_snapshot.json"
    assert not baseline.exists()
    proposal.write_bytes(prior)
    assert entities.extract_entities_validate_command(args) == 0
    from pdf2epub.commands.diagnostics import _review_gates

    gate = next(g for g in _review_gates(tmp_path) if g["name"] == "entities")
    assert not gate["needs_subagent"] and gate["pending_files"] == 0
    accepted = baseline.read_bytes()
    assert prepare(tmp_path)["pending_files"] == []
    for i in (0, 4):
        (tmp_path / "polished_markdown" / f"{i}.md").write_text("Substantive change.", encoding="utf-8")
    assert prepare(tmp_path)["pending_files"] == ["0.md", "4.md"]
    assert baseline.read_bytes() == accepted


def test_only_changed_unit_and_its_contexts_need_new_proposals(tmp_path):
    complete(tmp_path, prepare(tmp_path))
    assert prepare(tmp_path)["dispatch_plan"] == []
    (tmp_path / "polished_markdown/2.md").write_text("Revised text.", encoding="utf-8")
    workers = prepare(tmp_path)["worker_handoffs"]
    assert [w["assigned_files"] for w in workers if w["status"] == "pending"] == [["1.md"], ["2.md"], ["3.md"]]


@pytest.mark.parametrize("bad", ["scope", "assignment", "inventory", "missing", "template", "snapshot", "source"])
def test_rejects_invalid_proposals(tmp_path, bad):
    manifest = prepare(tmp_path)
    complete(tmp_path, manifest)
    first = manifest["worker_handoffs"][0]
    path = tmp_path / first["output_file"]
    proposal = read(path)
    if bad in ("scope", "assignment"):
        key = "source_files" if bad == "scope" else "assignment_sha256"
        proposal["metadata"][key] = ["4.md"] if bad == "scope" else "stale"
        atomic_write_json(path, proposal)
    elif bad == "template":
        atomic_write_json(tmp_path / manifest["template_file"], {})
    elif bad == "source":
        (tmp_path / "polished_markdown/0.md").write_text("Altered", encoding="utf-8")
    else:
        if bad == "inventory":
            manifest["worker_handoffs"][1] = first
        elif bad == "missing":
            manifest["worker_handoffs"].pop()
        else:
            manifest["snapshot_id"] = "stale"
        atomic_write_json(tmp_path / "entity_subagent_manifest.json", manifest)
    with pytest.raises(ValueError):
        prepare_aggregate(tmp_path)
    assert not (tmp_path / "entity_aggregate_manifest.json").exists()


def test_only_explicit_work_and_concept_senses_reach_both_projections(tmp_path):
    data = create_entity_template("Sample", "English", "Chinese")
    data["metadata"]["extraction_complete"] = True
    data["works"] = [
        {
            "original": "Capital",
            "suggested_translation": "Title",
            "match_context": "work",
            "disambiguation": "The named book",
        }
    ]
    data["terms"] = [
        {
            "original": "Capital",
            "suggested_translation": "Concept",
            "match_context": "concept",
            "disambiguation": "Economic category",
        }
    ]
    assert not validate_entities(data)
    path = tmp_path / "translation_entities.json"
    atomic_write_json(path, data)
    source = tmp_path / "source"
    source.mkdir()
    (source / "1.md").write_text("Capital", encoding="utf-8")
    units = build_unit_glossary_contexts(tmp_path, source, {}, path)
    metadata = build_metadata_glossary_context(tmp_path, {"translation_entities": path}, "Capital")
    for projection in (next(iter(units.values())), metadata):
        entries = [compact_glossary_entry(entry) for entry in read(projection)["entries"]]
        assert {entry["match_context"] for entry in entries} == {"work", "concept"}
        assert all(entry["disambiguation"] for entry in entries)
        candidates = term_candidates("Capital", {"entries": entries})
        assert next(x for x in candidates if x["match_context"] == "work")["ambiguous"]
    data["terms"].append({**data["terms"][0], "suggested_translation": "Conflict"})
    assert validate_entities(data)
    data["terms"].pop()
    data["terms"][0]["aliases"] = ["CAPITAL"]
    assert validate_entities(data)
    del data["terms"][0]["aliases"]
    del data["works"][0]["disambiguation"]
    assert validate_entities(data)
