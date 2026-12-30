"""Translation receipts -> real subprocess boundary -> scoped revision -> packaging gate."""

import json
import sys

import pytest

from pdf2epub.commands.diagnostics import build_doctor, build_status
from pdf2epub.markdown_handoff import prepare_markdown_subagent
from pdf2epub.markdown_handoff_context import MarkdownHandoffRequest
from pdf2epub.markdown_subagent_validation import validate_markdown_subagent
from pdf2epub.proofreading import Options, reviewer
from pdf2epub.proofreading.service import Review, require_review
from pdf2epub.workflow_contracts import atomic_write_json, sha256_file


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


@pytest.fixture
def book(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    root = tmp_path / "output" / "Book"
    source = root / "polished_markdown" / "validated"
    target = root / "translated"
    terms = root / "translation_glossaries" / "unit_contexts"
    for path in (source, target, terms):
        path.mkdir(parents=True)
    contexts = {}
    for name in ("a.md", "b.md"):
        (source / name).write_text(f"Source paragraph for {name}.", encoding="utf-8")
        (target / name).write_text(f"原始中文译文，针对{name}。", encoding="utf-8")
        contexts[name] = terms / f"{name}.json"
        atomic_write_json(contexts[name], {"source_file": name, "entries": [{"original": name, "target": "词条"}]})
    config = {"title": "Book", "input_pdf": "test.pdf", "proofreading": {"enabled": True, "max_revision_rounds": 1}}
    (tmp_path / "test.pdf").write_bytes(b"synthetic")
    path = tmp_path / "config.yaml"
    atomic_write_json(path, config)
    prepare_markdown_subagent(
        MarkdownHandoffRequest(
            output_dir=root,
            task="translate",
            source_dir=source,
            target_dir=target,
            source_language="English",
            target_language="Chinese",
            unit_context_files=contexts,
            config=config,
        )
    )
    assert validate_markdown_subagent(root, "translate", source, target)["all_passed"]
    return Review(root, config, path)


@pytest.fixture
def mock_executable(tmp_path, monkeypatch):
    script = tmp_path / "fake codex.py"
    script.write_text(
        """
import sys,json,os
from pathlib import Path
args=sys.argv
assert args[1]=="exec" and args[-1]=="-" and "--ephemeral" in args
assert args[args.index("--sandbox")+1]=="read-only"
assert "--no-subagents" in args and "shell_tool" in args and "--ignore-user-config" in args
assert Path.cwd()!=Path(__file__).parent
schema=json.loads(Path(args[args.index("--output-schema")+1]).read_text())
assert "issues" in schema["properties"]
data=json.loads(sys.stdin.buffer.read().decode().splitlines()[-1])
name=data["file"]
assert data["terms"][0]["original"]==name
assert ("b.md" if name=="a.md" else "a.md") not in str(data)
with (Path(__file__).parent/name).open("a") as f: f.write("call ")
if os.environ.get("FAIL_FILE")==name:
    print("private body",file=sys.stderr)
    sys.exit(13)
print(json.dumps({"task_id":data["task_id"],"completed":True,"issues":[]}))
""",
        encoding="utf-8",
    )
    monkeypatch.setattr(reviewer, "codex_command", lambda: [sys.executable, str(script)])


def ok(task, payload, options):
    return {"task_id": task, "completed": True, "issues": []}


def flag(task, payload, options):
    if "previous_issues" in payload:
        return verification(task, payload, "unresolved")
    data = ok(task, payload, options)
    if payload["file"] == "a.md":
        data["issues"].append(
            {
                "category": "logic",
                "severity": "major",
                "source_quote": "Source",
                "target_quote": "中文",
                "explanation": "synthetic issue",
                "suggestion": "check meaning",
            }
        )
    return data


def test_run_resume_and_receipt(book, mock_executable, monkeypatch, tmp_path):
    assert book.status()["status"] == "not_prepared"
    assert not book.directory.exists()
    with pytest.raises(ValueError, match="not prepared"):
        book.execute("run")
    assert book.execute("prepare")["pending_files"] == ["a.md", "b.md"]
    monkeypatch.setenv("FAIL_FILE", "b.md")
    result = book.execute("run")
    assert result["pending_files"] == ["b.md"] and "private body" not in str(result)
    assert not book.execute("validate")["current"]
    monkeypatch.delenv("FAIL_FILE")
    assert book.execute("run")["status"] == "validation_required"
    with pytest.raises(ValueError, match="Proofreading"):
        require_review(book.root, book.config, book.config_path)
    assert book.execute("validate")["current"]
    require_review(book.root, book.config, book.config_path)
    book.execute("prepare")
    book.execute("run")
    assert (tmp_path / "a.md").read_text() == "call "
    assert (tmp_path / "b.md").read_text() == "call call "
    unit = book.units["a.md"]
    path = book.path(f"reports/{unit.task_id}.json")
    path.write_text("{}", encoding="utf-8")
    assert book.status()["invalid_files"] == ["a.md"]
    assert not book.execute("validate")["current"]
    book.execute("run")
    assert book.execute("validate")["current"]
    assert (tmp_path / "a.md").read_text() == "call call "
    book.config["proofreading"]["max_concurrency"] = 1
    assert Review(book.root, book.config, book.config_path).status()["current"]
    book.config["proofreading"]["model"] = "changed"
    assert Review(book.root, book.config, book.config_path).status()["status"] == "not_prepared"


def test_revisions_and_human_review_are_unit_scoped(book, monkeypatch):
    monkeypatch.setitem(reviewer.BACKENDS, "codex_cli", flag)
    book.execute("prepare")
    result = book.execute("run")
    first = result["revision_required"]["a.md"]["report_sha256"]
    assert book.execute("run")["revision_required"]["a.md"]["review_round"] == 1
    handoff = read(book.root / book.execute("validate")["revision_required"]["a.md"]["handoff"])
    assert handoff["assigned_files"] == ["a.md"] and handoff["target"] == "translated/a.md"
    target = book.root / "translated"
    (target / "a.md").write_text("经修订的中文译文。", encoding="utf-8")
    assert book.status()["status"] == "blocked"
    report = validate_markdown_subagent(book.root, "translate", book.root / "polished_markdown/validated", target)
    assert report["all_passed"]
    assert book.execute("prepare")["pending_files"] == ["a.md"]
    book.execute("run")
    summary = book.execute("validate")
    assert summary["status"] == "passed" and summary["current"]
    assert not summary["revision_required"] and summary["human_review_required"] == {}
    advisory_item = summary["advisory"]["a.md"]
    assert advisory_item["items"] and advisory_item["items"][0]["issue_id"] in advisory_item["issue_ids"]
    assert advisory_item["items"][0]["category"] == "logic"
    assert advisory_item["items"][0]["severity"] == "major"
    assert advisory_item["items"][0]["explanation"] == "synthetic issue"
    assert advisory_item["items"][0]["suggestion"] == "check meaning"
    assert advisory_item["items"][0]["quote_verified"] is True
    assert summary["editorial_notes"] == "proofreading/editorial-notes.md"
    notes = (book.root / summary["editorial_notes"]).read_text(encoding="utf-8")
    assert "a.md" in notes and "synthetic issue" in notes
    require_review(book.root, book.config, book.config_path)
    second = advisory_item["report_sha256"]
    with pytest.raises(ValueError, match="Human acceptance"):
        book.execute("validate", file="a.md", report_sha256=second)
    with pytest.raises(ValueError, match="Human acceptance"):
        book.execute("validate", file="a.md", accept_human_review=True, report_sha256=first)
    accepted = book.execute("validate", file="a.md", accept_human_review=True)
    assert accepted["current"] and accepted["accepted_by_human"] == ["a.md"]
    assert book.status()["current"]
    (book.root / "translation_glossaries/unit_contexts/a.md.json").write_text("{}")
    assert not book.status()["current"]


def test_stale_or_bad_response(book, monkeypatch):
    def invented(task, payload, options):
        data = flag(task, payload, options)
        if data["issues"]:
            data["issues"][0]["source_quote"] = "invented"
        else:
            data["task_id"] = "stale"
        return data

    monkeypatch.setitem(reviewer.BACKENDS, "codex_cli", invented)
    book.execute("prepare")
    with pytest.raises(ValueError, match="assigned"):
        book.execute("run", file="../other.md")
    result = book.execute("run")
    assert list(result["errors"]) == ["b.md"] and result["reviewed"] == 1
    assert result["editorial_notes"] == "proofreading/editorial-notes.md"
    report_a = read(book.root / result["revision_required"]["a.md"]["report"])
    assert report_a["open_issues"][0]["quote_verified"] is False
    monkeypatch.setitem(reviewer.BACKENDS, "codex_cli", ok)
    assert book.execute("run", file="b.md")["pending_files"] == []
    assert not book.execute("validate")["current"]
    assert (book.root / "proofreading/editorial-notes.md").is_file()
    path = book.root / "translate_validation.json"
    atomic_write_json(path, {**read(path), "scope": "file"})
    assert book.status()["status"] == "blocked"
    with pytest.raises(ValueError):
        require_review(book.root, book.config, book.config_path)


def test_disabled_and_doctor(book, monkeypatch):
    from pdf2epub.pipeline_policy import PipelinePolicy

    monkeypatch.setattr(reviewer.shutil, "which", lambda *_, **kw: None)
    doctor = build_doctor(book.config_path)
    assert any(row["name"] == "proofreading.codex_cli" and row["status"] == "blocked" for row in doctor["checks"])
    assert any(s["name"] == "proofreading" for s in build_status(book.config_path)["stages"])
    assert not book.directory.exists()
    disabled = Review(book.root, {})
    assert disabled.status()["status"] == "disabled"
    require_review(book.root, {})
    with pytest.raises(ValueError, match="opt in"):
        disabled.execute("run")
    with pytest.raises(ValueError, match="PDF translation"):
        PipelinePolicy.from_config({"pipeline": "epub_conversion", "proofreading": {"enabled": True}})


@pytest.mark.parametrize(
    "bad",
    [
        {"enabled": 1},
        {"backend": "other"},
        {"model": "--trust"},
        {"max_concurrency": 0},
        {"mode": "edit"},
        {"max_revision_rounds": True},
        {"timeout_seconds": 0},
        {"reasoning_effort": "anything"},
        {"executable": "path"},
    ],
)
def test_invalid_config(bad):
    with pytest.raises(ValueError):
        Options.read({"proofreading": bad})


def test_html_review(tmp_path, monkeypatch):
    from pdf2epub.html_translation.translation_validation import HTMLTranslationValidator, HTMLValidationWorkspace

    monkeypatch.setitem(reviewer.BACKENDS, "codex_cli", ok)
    src = tmp_path / "compressed_units"
    tgt = tmp_path / "translated_compressed"
    src.mkdir()
    tgt.mkdir()
    (tmp_path / "input.epub").write_bytes(b"fixture")
    (src / "chapter.md").write_text("<i>Hello</i>", encoding="utf-8")
    (tgt / "chapter.md").write_text("<i>你好</i>", encoding="utf-8")
    atomic_write_json(src / "chapter.mapping.json", {"original_extension": ".xhtml"})
    atomic_write_json(tmp_path / "metadata_translation_source.json", {"original_title": "Hello", "toc": []})
    atomic_write_json(
        tmp_path / "translated_metadata.json",
        {
            "translated_title": "你好",
            "toc": [],
            "schema_version": 1,
            "original_title": "Hello",
            "preserved_metadata": {"author": "", "publisher": ""},
            "translated_description": "",
            "translated_rights": "",
        },
    )
    cfg = {"input_epub": "input.epub", "proofreading": {"enabled": True}, "translation": {"require_entities": False}}
    paths = prepare_markdown_subagent(
        MarkdownHandoffRequest(
            output_dir=tmp_path,
            task="translate-html",
            source_dir=src,
            target_dir=tgt,
            source_language="English",
            target_language="Chinese",
            config=cfg,
        )
    )
    atomic_write_json(
        paths["manifest"], {**read(paths["manifest"]), "input_epub_sha256": sha256_file(tmp_path / "input.epub")}
    )
    report = HTMLTranslationValidator(HTMLValidationWorkspace(tmp_path, src, tgt, cfg)).validate()
    assert report["all_passed"], json.dumps(report, ensure_ascii=False)
    atomic_write_json(tmp_path / "translate-html_validation.json", report)
    review = Review(tmp_path, cfg)
    review.execute("prepare")
    review.execute("run")
    assert review.execute("validate")["current"]
    (tmp_path / "input.epub").write_bytes(b"changed")
    assert review.status()["status"] == "blocked"


def test_command_contract_and_build_gate(book, monkeypatch, capsys):
    import argparse

    from pdf2epub.commands.registry import register_command_parsers
    from pdf2epub.build_epub import BuildEpubConfig, build_epub
    from pdf2epub.build_receipt import PDF_TRANSLATED, receipt_status, write_build_receipt

    monkeypatch.setitem(reviewer.BACKENDS, "codex_cli", ok)
    parser = argparse.ArgumentParser()
    register_command_parsers(parser.add_subparsers(dest="command"))

    def command(*args):
        parsed = parser.parse_args([*args, "--json"])
        parsed.config = str(book.config_path)
        code = parsed.func(parsed)
        return code, json.loads(capsys.readouterr().out)

    assert command("proofread-prepare", "--resume")[0] == 0
    assert command("proofread-run", "--file", "a.md")[1]["pending_files"] == ["b.md"]
    assert command("proofread-validate")[0] == 1
    with pytest.raises(ValueError, match="Proofreading"):
        build_epub(
            BuildEpubConfig(
                "Book",
                book.root,
                book.root / "translated/validated",
                book.root / "toc_tree.json",
                translated=True,
                config=book.config,
                config_path=book.config_path,
            )
        )
    assert command("proofread-run", "--resume")[0] == 0
    assert command("proofread-validate")[0] == 0
    assert command("proofread-status")[1]["current"]
    epub = book.root / "synthetic.epub"
    epub.write_bytes(b"fixture")
    write_build_receipt(book.root, epub, kind=PDF_TRANSLATED, proofreading=True)
    assert receipt_status(book.root, PDF_TRANSLATED, config=book.config)[0] == "current"
    atomic_write_json(book.receipt, {})
    assert receipt_status(book.root, PDF_TRANSLATED, config=book.config)[0] == "stale"
    assert not command("proofread-status")[1]["current"]


def test_concurrency_and_recheck_after_change(book, monkeypatch):
    from threading import Barrier
    from pdf2epub.state_lock import state_lock

    barrier = Barrier(2, timeout=5)

    def concurrent(task, payload, options):
        barrier.wait()
        if payload["file"] == "a.md":
            (book.root / "translated/a.md").write_text("concurrent change", encoding="utf-8")
        return ok(task, payload, options)

    monkeypatch.setitem(reviewer.BACKENDS, "codex_cli", concurrent)
    book.execute("prepare")
    with state_lock(book.path("review")), pytest.raises(TimeoutError):
        book.execute("run")
    with pytest.raises(ValueError, match="Unvalidated"):
        book.execute("run")
    assert not book.receipt.exists()
    assert not book.status()["current"]


def test_timeout_and_malformed_output(book, monkeypatch):
    import subprocess

    monkeypatch.setattr(reviewer, "codex_command", lambda: [sys.executable])

    def run(cmd, **kwargs):
        if b"a.md" in kwargs["input"]:
            raise subprocess.TimeoutExpired(cmd, 1)
        return subprocess.CompletedProcess(cmd, 0, stdout=b"private provider error")

    monkeypatch.setattr(reviewer.subprocess, "run", run)
    book.execute("prepare")
    result = book.execute("run")
    assert "timed out" in result["errors"]["a.md"]
    assert "invalid JSON" in result["errors"]["b.md"] and "private" not in str(result)
    assert not book.execute("validate")["current"]


def test_minor_is_advisory_and_context_is_not_a_revision(book, monkeypatch):
    def review(task, payload, options):
        data = flag(task, {**payload, "file": "a.md"}, options)
        data["issues"][0]["severity"] = "minor" if payload["file"] == "a.md" else "needs_context"
        return data

    monkeypatch.setitem(reviewer.BACKENDS, "codex_cli", review)
    book.execute("prepare")
    book.execute("run")
    result = book.execute("validate")
    assert not result["revision_required"]
    assert result["human_review_required"] == {}
    assert result["minor"]["a.md"]["issues"] == 1
    assert result["needs_context"]["b.md"]["review_round"] == 0
    assert result["advisory"]["b.md"]["issues"] == 1
    assert result["status"] == "passed" and result["current"]
    assert result["editorial_notes"] == "proofreading/editorial-notes.md"
    assert (book.root / "proofreading/editorial-notes.md").is_file()
    assert book.receipt.exists()
    require_review(book.root, book.config, book.config_path)


def verification(task, payload, status):
    return {
        "task_id": task,
        "completed": True,
        "checks": [
            {"issue_id": row["issue_id"], "status": status, "target_quote": "中文", "explanation": "checked"}
            for row in payload["previous_issues"]
        ],
    }


def revise(book):
    target = book.root / "translated"
    (target / "a.md").write_text("修订的中文译文。", encoding="utf-8")
    assert validate_markdown_subagent(book.root, "translate", book.root / "polished_markdown/validated", target)[
        "all_passed"
    ]
    assert book.execute("prepare")["pending_files"] == ["a.md"]


@pytest.mark.parametrize("status", ["fixed", "unresolved", "needs_context"])
def test_two_isolated_reviews_and_partial_resume(book, monkeypatch, status):
    monkeypatch.setitem(reviewer.BACKENDS, "codex_cli", flag)
    book.execute("prepare")
    book.execute("run")
    first = book.execute("validate")["revision_required"]["a.md"]
    old = read(book.root / first["handoff"])["issues"][0]
    assert old["source_lines"] == [1] and old["acceptance"] == "check meaning"
    revise(book)
    calls = []

    def backend(task, payload, options):
        assert payload["file"] == "a.md"
        calls.append(task)
        if "previous_issues" not in payload:
            assert old["issue_id"] not in str(payload) and "synthetic issue" not in str(payload)
            return ok(task, payload, options)
        assert payload["previous_issues"] == [old]
        result = verification(task, payload, status)
        if len(calls) == 2:
            result["checks"] = []
        return result

    monkeypatch.setitem(reviewer.BACKENDS, "codex_cli", backend)
    assert book.execute("run")["pending_files"] == ["a.md"]
    assert not book.execute("validate")["current"]
    assert not book.execute("run")["errors"]
    assert calls[0] != calls[1] == calls[2]
    result = book.execute("validate")
    assert result["current"] is True
    assert result["human_review_required"] == {}
    if status != "fixed":
        assert result["advisory"]["a.md"]["conflicts"] == [old["issue_id"]]
        assert result["editorial_notes"] == "proofreading/editorial-notes.md"
        assert (book.root / "proofreading/editorial-notes.md").is_file()
    else:
        assert not result["advisory"]
        assert "editorial_notes" not in result
        assert not (book.root / "proofreading/editorial-notes.md").exists()
    assert not book.execute("run")["pending_files"] and len(calls) == 3
    path = book.root / first["report"]
    path.write_text("{}")
    assert not book.status()["current"]


def test_minor_does_not_block_or_consume_a_round(book, monkeypatch):
    def backend(task, payload, options):
        result = flag(task, payload, options)
        if result["issues"]:
            result["issues"][0]["severity"] = "minor"
        return result

    monkeypatch.setitem(reviewer.BACKENDS, "codex_cli", backend)
    book.execute("prepare")
    assert book.execute("run")["minor"]["a.md"]["review_round"] == 0
    assert book.execute("validate")["current"]
    revise(book)
    monkeypatch.setitem(reviewer.BACKENDS, "codex_cli", flag)
    assert book.execute("run")["revision_required"]["a.md"]["review_round"] == 1


def test_bound_partial_human_decision(book, monkeypatch):
    def backend(task, payload, options):
        result = flag(task, payload, options)
        if result["issues"]:
            result["issues"].append({**result["issues"][0], "category": "ocr", "severity": "needs_context"})
        return result

    monkeypatch.setitem(reviewer.BACKENDS, "codex_cli", backend)
    book.execute("prepare")
    record = book.execute("run")["needs_context"]["a.md"]
    args = dict(file="a.md", accept_human_review=True, report_sha256=record["report_sha256"])
    with pytest.raises(ValueError, match="issue IDs"):
        book.execute("validate", **args, issue_ids=["unknown"])
    summary = book.execute("validate", **args, issue_ids=record["needs_context"])
    assert not summary["current"]
    handoff = read(book.root / summary["revision_required"]["a.md"]["handoff"])
    assert [row["category"] for row in handoff["issues"]] == ["logic"]


def test_cli_accept_human_review_and_legacy_decision_entry(book, monkeypatch, capsys):
    import argparse

    from pdf2epub.commands.registry import register_command_parsers
    from pdf2epub.proofreading.revisions import pending_issues

    def review(task, payload, options):
        data = flag(task, payload, options)
        if data["issues"]:
            data["issues"][0]["severity"] = "needs_context"
        return data

    monkeypatch.setitem(reviewer.BACKENDS, "codex_cli", review)
    parser = argparse.ArgumentParser()
    register_command_parsers(parser.add_subparsers(dest="command"))

    def command(*args):
        parsed = parser.parse_args([*args, "--json"])
        parsed.config = str(book.config_path)
        code = parsed.func(parsed)
        return code, json.loads(capsys.readouterr().out)

    assert command("proofread-prepare", "--resume")[0] == 0
    assert command("proofread-run", "--resume")[0] == 0
    code, summary = command("proofread-validate")
    assert code == 0 and summary["status"] == "passed" and summary["current"]
    assert summary["human_review_required"] == {}
    assert summary["advisory"]["a.md"]["items"]
    assert (book.root / "proofreading/editorial-notes.md").is_file()
    code, accepted = command(
        "proofread-validate", "--file", "a.md", "--accept-human-review"
    )
    assert code == 0 and accepted["current"] and accepted["accepted_by_human"] == ["a.md"]

    # Legacy checkpoints storing {"id": ..., "report_sha256": ...} remain readable.
    report = {"open_issues": [{"issue_id": "i1", "severity": "needs_context"}]}
    entry = {"report_sha256": "abc", "decisions": {"i1": {"id": "legacy-1", "report_sha256": "abc"}}}
    assert pending_issues(report, entry) == []
    bad_entry = {"report_sha256": "abc", "decisions": {"i1": {"report_sha256": "abc"}}}
    with pytest.raises(ValueError, match="not bound"):
        pending_issues(report, bad_entry)


def test_verification_cli_is_isolated_and_conflict_requires_human(book, monkeypatch):
    import subprocess

    monkeypatch.setitem(reviewer.BACKENDS, "codex_cli", flag)
    book.execute("prepare")
    item = book.execute("run")["revision_required"]["a.md"]
    revise(book)
    calls = []

    def run(cmd, **kwargs):
        from pathlib import Path

        payload = json.loads(kwargs["input"].decode().splitlines()[-1])
        schema = read(Path(cmd[cmd.index("--output-schema") + 1]))
        calls.append(payload["task_id"])
        assert "--ephemeral" in cmd and "resume" not in cmd
        if "previous_issues" in payload:
            assert "checks" in schema["properties"] and "issues" not in schema["properties"]
            result = verification(payload["task_id"], payload, "fixed")
        else:
            assert "issues" in schema["properties"] and "checks" not in schema["properties"]
            result = flag(payload["task_id"], payload, None)
        return subprocess.CompletedProcess(cmd, 0, stdout=json.dumps(result).encode())

    monkeypatch.setattr(reviewer, "codex_command", lambda: [sys.executable])
    monkeypatch.setattr(reviewer.subprocess, "run", run)
    monkeypatch.setitem(reviewer.BACKENDS, "codex_cli", reviewer.codex_cli)
    result = book.execute("run")
    assert len(set(calls)) == 2
    assert result["human_review_required"] == {}
    assert result["advisory"]["a.md"]["conflicts"] == item["issue_ids"]
    validated = book.execute("validate")
    assert validated["current"] is True
    assert "conflict" in (book.root / "proofreading/editorial-notes.md").read_text(encoding="utf-8")


@pytest.mark.parametrize("bad", ["duplicate", "unknown"])
def test_fail_closed_on_bad_verification_evidence(bad):
    payload = {"previous_issues": [{"issue_id": "old", "category": "logic"}], "target": "中文"}
    result = verification("id", payload, "fixed")
    if bad == "duplicate":
        result["checks"] *= 2
    else:
        result["checks"][0]["issue_id"] = "unknown"
    with pytest.raises(ValueError):
        reviewer.check_verification(result, "id", payload)


def test_fuzzy_quote_matching_and_lines():
    from pdf2epub.proofreading.revisions import _lines

    source = "First line\nIt’s a “quoted” — test\nwith   multiple\nspaces and end.\n"
    assert reviewer.quote_matches(source, "It's a \"quoted\" - test")
    assert reviewer.quote_matches(source, "test with multiple spaces")
    assert reviewer.quote_matches(source, "...quoted” — test...")
    assert reviewer.quote_matches(source, "It's … spaces and end.")
    assert not reviewer.quote_matches(source, "")
    assert not reviewer.quote_matches(source, "   ")
    assert not reviewer.quote_matches(source, "...")
    assert not reviewer.quote_matches(source, "not present")
    assert _lines(source, "It's a \"quoted\" - test") == [2]
    assert _lines(source, "It's … end.") == [2]
    assert _lines(source, "missing quote") == []
    repeated = "\n".join(["dup line"] * 12)
    assert len(_lines(repeated, "dup line")) == 10


def test_unverified_quote_preserved_with_flag(book, monkeypatch):
    def backend(task, payload, options):
        if "previous_issues" in payload:
            result = verification(task, payload, "unresolved")
            result["checks"][0]["target_quote"] = "missing-in-target"
            return result
        data = ok(task, payload, options)
        if payload["file"] == "a.md":
            data["issues"] = [
                {
                    "category": "addition",
                    "severity": "minor",
                    "source_quote": "",
                    "target_quote": "原始中文",
                    "explanation": "addition check",
                    "suggestion": "ok",
                },
                {
                    "category": "omission",
                    "severity": "minor",
                    "source_quote": "Source",
                    "target_quote": "",
                    "explanation": "omission check",
                    "suggestion": "ok",
                },
                {
                    "category": "logic",
                    "severity": "major",
                    "source_quote": "absent source quote",
                    "target_quote": "absent target quote",
                    "explanation": "drift quote",
                    "suggestion": "verify manually",
                },
            ]
        return data

    monkeypatch.setitem(reviewer.BACKENDS, "codex_cli", backend)
    book.execute("prepare")
    run_res = book.execute("run")
    assert not run_res["errors"]
    report = read(book.root / run_res["revision_required"]["a.md"]["report"])
    assert [row["quote_verified"] for row in report["minor"]] == [True, True]
    assert report["open_issues"][0]["quote_verified"] is False
    summary = book.execute("validate")
    assert summary["editorial_notes"] == "proofreading/editorial-notes.md"
    notes = (book.root / "proofreading/editorial-notes.md").read_text(encoding="utf-8")
    assert "quote_verified=false" in notes and "drift quote" in notes
    revise(book)
    res2 = book.execute("run")
    report2 = read(book.root / res2["advisory"]["a.md"]["report"])
    assert report2["open_issues"][0]["quote_verified"] is False


def test_advisory_status_detail_not_blocked(book, monkeypatch):
    from pdf2epub.commands.diagnostic_stages import _append_proofreading

    def review(task, payload, options):
        data = flag(task, payload, options)
        if data["issues"]:
            data["issues"][0]["severity"] = "needs_context"
        return data

    monkeypatch.setitem(reviewer.BACKENDS, "codex_cli", review)
    book.execute("prepare")
    book.execute("run")
    stages_before = []
    _append_proofreading(stages_before, book.root, book.config, book.config_path)
    assert stages_before[0]["status"] == "pending"
    assert "1 advisory file(s)" in stages_before[0]["detail"]
    assert book.execute("validate")["current"] is True
    stages_after = []
    _append_proofreading(stages_after, book.root, book.config, book.config_path)
    assert stages_after[0]["status"] == "passed"
    assert "1 advisory file(s)" in stages_after[0]["detail"]
    stage_after = next(s for s in build_status(book.config_path)["stages"] if s["name"] == "proofreading")
    assert stage_after["status"] != "blocked"
    assert stage_after["review"]["status"] == "passed"


def test_protocol_hash_decoupled_from_instructions(book, monkeypatch):
    from pdf2epub.proofreading import inputs

    before = book.inputs()["a.md"]
    monkeypatch.setattr(reviewer, "INSTRUCTIONS", reviewer.INSTRUCTIONS + "\nextra prose")
    monkeypatch.setattr(reviewer, "VERIFY_INSTRUCTIONS", reviewer.VERIFY_INSTRUCTIONS + "\nextra verify")
    after_prose = book.inputs()["a.md"]
    assert after_prose.task_id == before.task_id
    assert after_prose.binding["protocol"] == before.binding["protocol"]
    monkeypatch.setattr(inputs, "PROTOCOL_VERSION", inputs.PROTOCOL_VERSION + 1)
    after_version = book.inputs()["a.md"]
    assert after_version.task_id != before.task_id


def test_html_allow_partial_skips_require_review(tmp_path):
    from pdf2epub.html_translation.reconstruction import HTMLReconstructionContext, HTMLReconstructor

    epub_src = tmp_path / "in.epub"
    epub_src.write_bytes(b"src")
    out_epub = tmp_path / "out.epub"

    def fake_build_epub(**kwargs):
        out_epub.write_bytes(b"built")
        return out_epub

    context = HTMLReconstructionContext(
        output_dir=tmp_path,
        compressed_units_dir=tmp_path / "c",
        translated_dir=tmp_path / "t",
        final_dir=tmp_path / "f",
        source_epub=epub_src,
        book_title="Book",
        config={"proofreading": {"enabled": True}},
        navigation_report={},
        validate_units=lambda: {"all_passed": True},
        logical_records=lambda: [],
        write_report=lambda **kw: tmp_path / "r.json",
        build_epub=fake_build_epub,
    )
    reconstructor = HTMLReconstructor(context)
    with pytest.raises(ValueError, match="Proofreading"):
        reconstructor.build(output_epub=out_epub, allow_partial=False)
    assert reconstructor.build(output_epub=out_epub, allow_partial=True) == out_epub


def test_ignore_user_config_option_and_codex_cli_flags(tmp_path, monkeypatch):
    default_opts = Options.read({"proofreading": {"enabled": True}})
    assert default_opts.ignore_user_config is True
    assert "ignore_user_config" not in default_opts.policy()

    false_opts = Options.read({"proofreading": {"enabled": True, "ignore_user_config": False}})
    assert false_opts.ignore_user_config is False
    assert false_opts.policy() == default_opts.policy()

    with pytest.raises(ValueError, match="ignore_user_config"):
        Options.read({"proofreading": {"enabled": True, "ignore_user_config": "false"}})

    captured = []

    class FakeResult:
        returncode = 0
        stdout = json.dumps({"task_id": "t1", "completed": True, "issues": []}).encode("utf-8")

    def fake_run(cmd, **kwargs):
        captured.append(cmd)
        return FakeResult()

    monkeypatch.setattr(reviewer, "codex_command", lambda: ["codex"])
    monkeypatch.setattr(reviewer.subprocess, "run", fake_run)

    reviewer.codex_cli("t1", {"file": "a.md"}, default_opts)
    reviewer.codex_cli("t1", {"file": "a.md"}, false_opts)

    cmd_default, cmd_false = captured
    assert "--ignore-user-config" in cmd_default
    assert "--ignore-user-config" not in cmd_false
    for cmd in (cmd_default, cmd_false):
        assert "--ephemeral" in cmd
        assert cmd[cmd.index("--sandbox") + 1] == "read-only"
        assert "--skip-git-repo-check" in cmd
        assert "--no-subagents" in cmd
        assert "shell_tool" in cmd
        assert "unified_exec" in cmd
        assert 'web_search="disabled"' in cmd
        assert "--output-schema" in cmd
