"""Entity proposals -> book synthesis -> scoped PDF/EPUB translation and review notes."""

import json
from types import SimpleNamespace

import pytest

from pdf2epub.commands import entities
from pdf2epub.dynamic_terminology import build_dynamic_unit_contexts
from pdf2epub.entity_context import entity_context_is_current, prepare_entity_subagent_task
from pdf2epub.entity_shards import prepare_aggregate
from pdf2epub.glossary import build_unit_glossary_contexts, validate_translation_context
from pdf2epub.pipeline_policy import PipelinePolicy
from pdf2epub.proofreading.inputs import _neighbors, _terms
from pdf2epub.subagent_runtime import _write_worker_glossary_context
from pdf2epub.workflow_contracts import atomic_write_json, sha256_file


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


@pytest.mark.parametrize("stage", ["polished", "epub-compressed"])
def test_argument_map_shards_and_incremental_review(tmp_path, monkeypatch, stage):
    root = tmp_path
    source = root / ("compressed_units" if stage == "epub-compressed" else "polished_markdown/validated")
    source.mkdir(parents=True)
    files = ["a.md", "b.md"]
    for name in files:
        (source / name).write_text("Original " + name, encoding="utf-8")
    config = {"translation": {"argument_map": True}, "subagent": {"batching": {"entity_max_files": 1}}}
    context = SimpleNamespace(output_dir=root, config=config, book_title="Test")
    monkeypatch.setattr(entities, "load_book_context", lambda *a, **kw: context)

    def prepare():
        prepare_entity_subagent_task(root, "Test", source, stage, "English", "Chinese", config)
        return read(root / "entity_subagent_manifest.json")

    manifest = prepare()
    target = root / "translation_entities.json"
    data = read(root / manifest["template_file"])
    for worker in manifest["worker_handoffs"]:
        scope = read(root / worker["manifest"])
        proposal = read(root / scope["template_file"])
        (name,) = scope["assigned_files"]
        units = proposal["argument_map"]["units"]
        assert list(units) == [name]
        proposal["metadata"]["extraction_complete"] = True
        atomic_write_json(root / scope["output_file"], proposal)
        with pytest.raises(ValueError, match="argument map entry"):
            prepare_aggregate(root)
        units[name]["thesis"] = "Claim " + name
        data["argument_map"]["units"].update(units)
        atomic_write_json(root / scope["output_file"], proposal)
    aggregate = prepare_aggregate(root)
    data["metadata"].update(extraction_complete=True, aggregate_sha256=aggregate["aggregate_sha256"])
    atomic_write_json(target, data)
    assert entities.extract_entities_validate_command(None) == 1
    data["argument_map"]["overview"] = "The second chapter challenges the first."
    atomic_write_json(target, data)
    assert entities.extract_entities_validate_command(None) == 0
    assert entity_context_is_current(root, source, "English", "Chinese", True)
    assert prepare()["pending_files"] == []

    def project():
        return build_unit_glossary_contexts(root, source, {}, target, argument_map=True)

    paths = project()
    prior = {name: sha256_file(path) for name, path in paths.items()}
    dynamic = build_dynamic_unit_contexts(
        root, source, paths, [], source_language="English", target_language="Chinese", chapter_groups={}
    )
    for contexts in (paths, dynamic):
        relative = {k: v.relative_to(root).as_posix() for k, v in contexts.items()}
        task = "translate-html" if stage == "epub-compressed" else "translate"
        parent = {
            "task": task,
            "unit_context_files": relative,
            "unit_context_sha256": {k: sha256_file(v) for k, v in contexts.items()},
            "context_files": {"translation_entities": target.name},
            "context_sha256": {"translation_entities": sha256_file(target)},
            "source_language": "English",
            "target_language": "Chinese",
        }
        manifest_name = f"{task}_subagent_manifest.json"
        atomic_write_json(root / manifest_name, parent)
        assert validate_translation_context(root, manifest_name, config)["valid"]
        original = contexts["a.md"].read_bytes()
        altered = read(contexts["a.md"])
        altered["argument"]["thesis"] = "Replaced"
        atomic_write_json(contexts["a.md"], altered)
        parent["unit_context_sha256"]["a.md"] = sha256_file(contexts["a.md"])
        atomic_write_json(root / manifest_name, parent)
        assert not validate_translation_context(root, manifest_name, config)["valid"]
        contexts["a.md"].write_bytes(original)
        notes = _terms(root, "a.md", parent, sha256_file(contexts["a.md"]))["argument"]
        assert notes["thesis"] == "Claim a.md"
        scoped = {"assignment_sha256": "a" * 64}
        worker_files, _ = _write_worker_glossary_context(
            root,
            parent,
            {"chapter_context_files": files, "chapter_split": True},
            "worker",
            ["a.md"],
            True,
            False,
            relative,
            scoped,
        )
        worker = read(root / worker_files["worker"])
        assert worker["arguments"] == {"a.md": notes}
        assert "b.md" not in str(worker) and "overview" not in str(worker)

    (source / "a.md").write_text("New argument", encoding="utf-8")
    assert not entity_context_is_current(root, source, "English", "Chinese", True)
    updated = prepare()
    assert updated["pending_files"] == ["a.md"]
    data = read(root / updated["template_file"])
    data["metadata"]["extraction_complete"] = True
    data["argument_map"]["units"]["a.md"]["thesis"] = "New thesis"
    data["argument_map"]["units"]["b.md"]["voices"] = "Unassigned change"
    atomic_write_json(target, data)
    assert entities.extract_entities_validate_command(None) == 1
    data["argument_map"]["units"]["b.md"]["voices"] = ""
    atomic_write_json(target, data)
    assert entities.extract_entities_validate_command(None) == 0
    current = {name: sha256_file(path) for name, path in project().items()}
    assert current["a.md"] != prior["a.md"] and current["b.md"] == prior["b.md"]


def test_context_scope_and_settings():
    sources = {"a.part9.md": "x" * 900, "a.part11.md": "y" * 950, "b.part9.md": "other"}
    assert _neighbors("a.part10.md", sources) == {"previous": "x" * 600, "next": "y" * 600}
    assert not _neighbors("a.md", sources)
    for config in ({"argument_map": 1}, {"argument_map": True, "require_entities": False}):
        with pytest.raises(ValueError, match="argument_map"):
            PipelinePolicy.from_config({"translation": config})


def test_enable_after_existing_entity_review(tmp_path, monkeypatch):
    source = tmp_path / "compressed_units"
    source.mkdir()
    (source / "a.md").write_text("Statement", encoding="utf-8")
    cfg = {"translation": {}}
    context = SimpleNamespace(output_dir=tmp_path, config=cfg, book_title="Test")
    monkeypatch.setattr(entities, "load_book_context", lambda *a, **kw: context)

    def prepare():
        prepare_entity_subagent_task(tmp_path, "Test", source, "epub-compressed", "English", "Chinese", cfg)
        return read(tmp_path / "entity_subagent_manifest.json")

    manifest = prepare()
    data = read(tmp_path / manifest["template_file"])
    data["metadata"]["extraction_complete"] = True
    atomic_write_json(tmp_path / "translation_entities.json", data)
    assert entities.extract_entities_validate_command(None) == 0
    cfg["translation"]["argument_map"] = True
    assert prepare()["pending_files"] == ["a.md"]
    assert not entity_context_is_current(tmp_path, source, "English", "Chinese", True)
    assert entities.extract_entities_validate_command(None) == 1
    assert prepare()["pending_files"] == ["a.md"]


@pytest.mark.parametrize("stage", ["polished", "epub-compressed"])
def test_entity_validation_honors_prepared_languages_and_detects_drift(tmp_path, monkeypatch, stage):
    from pdf2epub.commands import diagnostics, markdown, sources

    source = tmp_path / ("compressed_units" if stage == "epub-compressed" else "polished_markdown/validated")
    source.mkdir(parents=True)
    (source / "a.md").write_text("Sample", encoding="utf-8")
    config = {"title": "Trial", "pipeline": "html" if stage == "epub-compressed" else "translation",
              "translation": {"argument_map": True}}
    context = SimpleNamespace(output_dir=tmp_path, config=config, book_title="Trial")
    monkeypatch.setattr(entities, "load_book_context", lambda *_: context)
    if stage == "polished":
        cfg = tmp_path / "book.yaml"
        atomic_write_json(cfg, config)
        monkeypatch.setattr(entities, "book_output_dir", lambda _: tmp_path)
        monkeypatch.setattr(entities, "_resolve_pdf_markdown_source", lambda *_: (source, stage))
        monkeypatch.setattr(entities, "_resolve_pdf_polish_source", lambda *_: (source, stage))
        monkeypatch.setattr(entities, "_polished_stage_is_current", lambda *a, **kw: True)
        args = SimpleNamespace(config=str(cfg), input=None, source_lang="Japanese", target_lang="French")
        assert entities.extract_entities_command(args) == 0
    else:
        prepare_entity_subagent_task(tmp_path, "Trial", source, stage, "Japanese", "French", config)
    path = tmp_path / "entity_subagent_manifest.json"
    manifest = read(path)
    data = read(tmp_path / manifest["template_file"])
    data["metadata"]["extraction_complete"] = True
    data["argument_map"]["overview"] = "Sample"
    data["argument_map"]["units"]["a.md"]["thesis"] = "Sample"
    output = tmp_path / "translation_entities.json"
    atomic_write_json(output, data)
    assert entities.extract_entities_validate_command(None) == 0
    assert entity_context_is_current(tmp_path, source, "Japanese", "French", True)
    if stage == "polished":
        for module in (markdown, sources):
            monkeypatch.setattr(module, "_resolve_pdf_markdown_source", lambda *_: (source, stage))
        assert diagnostics._entity_stage_status(tmp_path, config)[0]
        atomic_write_json(tmp_path / "translate_subagent_manifest.json",
                          {"source_language": "Japanese", "target_language": "French",
                           "context_files": {"translation_entities": output.name},
                           "context_sha256": {"translation_entities": sha256_file(output)}})
        assert markdown._validate_translation_entities(tmp_path, config)["valid"]
    baseline = (tmp_path / "entity_completed_snapshot.json").read_bytes()
    for changed in ("German", "English"):
        config["translation"]["source_language"] = changed
        assert entities.extract_entities_validate_command(None) == 1
        assert "language settings changed" in str(read(tmp_path / "translation_entities_validation.json")["errors"])
    del config["translation"]["source_language"]
    atomic_write_json(path, {**manifest, "source_language": "German"})
    data["metadata"]["source_language"] = "German"
    atomic_write_json(output, data)
    assert entities.extract_entities_validate_command(None) == 1
    assert (tmp_path / "entity_completed_snapshot.json").read_bytes() == baseline
