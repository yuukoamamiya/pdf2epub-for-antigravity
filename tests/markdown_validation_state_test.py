"""Coverage for pure review escalation decisions."""

from pdf2epub.markdown_validation_state import resolve_review_state


def test_first_review_signal_is_advisory_and_does_not_retry_or_escalate():
    state = resolve_review_state(
        [{"file": "a.md", "kind": "bilingual_output"}],
        missing=[],
        invalid=[],
        escalations=[{
            "file": "a.md", "kind": "bilingual_output",
            "state": "retry", "retry_count": 1,
        }],
    )

    assert state.review_required_files == ("a.md",)
    assert state.human_review_required == ()
    assert state.human_review_required_files == ()
    assert state.retry_required == ()
    assert state.retry_required_files == ()


def test_persistent_review_signal_remains_advisory_without_human_block():
    state = resolve_review_state(
        [{"file": "a.md", "kind": "polish_page_furniture"}],
        missing=[],
        invalid=[],
        escalations=[{
            "file": "a.md", "kind": "polish_page_furniture",
            "state": "human_review_required", "retry_count": 2,
        }],
    )

    assert state.review_required_files == ("a.md",)
    assert state.human_review_required == ()
    assert state.human_review_required_files == ()
    assert state.retry_required == ()
    assert state.retry_required_files == ()


def test_previous_file_with_different_kind_stays_advisory():
    state = resolve_review_state(
        [{"file": "a.md", "kind": "polish_paragraph_fragmentation"}],
        missing=[],
        invalid=[],
        escalations=[{
            "file": "a.md", "kind": "bilingual_output",
            "state": "human_review_required", "retry_count": 2,
        }],
    )

    assert state.review_required_files == ("a.md",)
    assert state.human_review_required == ()
    assert state.human_review_required_files == ()
    assert state.retry_required == ()
    assert state.retry_required_files == ()


def test_missing_and_invalid_outputs_are_retried():
    state = resolve_review_state(
        [],
        missing=["missing.md"],
        invalid=[
            {"file": "broken.md", "kind": "structural"},
            {
                "file": "context.md",
                "kind": "prepared_context",
                "action": "rebuild_context",
            },
        ],
        escalations=[],
    )

    kinds = {(item["file"], item["kind"]) for item in state.retry_required}
    assert ("missing.md", "missing_output") in kinds
    assert ("broken.md", "invalid_output") in kinds
    assert ("context.md", "prepared_context") in kinds
    assert state.retry_required_files == ("broken.md", "context.md", "missing.md")


def test_empty_inputs_produce_empty_state():
    state = resolve_review_state([], [], [], [])

    assert state.review_required_files == ()
    assert state.human_review_required_files == ()
    assert state.retry_required_files == ()


def test_escalation_receipt_survives_manifest_rebuild(tmp_path):
    """Deleting and rebuilding the manifest must not reset the retry budget."""
    from pdf2epub.markdown_subagent_validation import validate_markdown_subagent

    source_dir = tmp_path / "source"
    target_dir = tmp_path / "target"
    source_dir.mkdir()
    target_dir.mkdir()
    line = "This is a deliberately long English paragraph that remains unchanged in the output."
    (source_dir / "unit.md").write_text(f"{line}\n{line}\n", encoding="utf-8")
    (target_dir / "unit.md").write_text(f"{line}\n{line}\n", encoding="utf-8")

    def validate():
        return validate_markdown_subagent(
            tmp_path, "translate", source_dir, target_dir,
            target_language="Chinese", create_validated_copy=False,
        )

    first = validate()
    assert first["human_review_required"] == []
    assert first["review_escalation"][0]["retry_count"] == 1

    # Rebuild the hand-off manifest from scratch; the receipt still tracks
    # retry counts, while heuristic review signals never trigger human_review_required.
    (tmp_path / "translate_subagent_manifest.json").write_text(
        '{"task": "translate"}', encoding="utf-8"
    )
    second = validate()
    assert second["human_review_required_files"] == []
    assert second["review_required_files"] == ["unit.md"]
    assert second["review_escalation"][0]["retry_count"] == 2
    assert second["review_escalation"][0]["state"] == "human_review_required"
    assert second["target_language_blocked"] == ["unit.md"]
    assert second["all_passed"] is False

    # One explicit human authorization acknowledges and stages the reviewed file.
    acknowledged = validate_markdown_subagent(
        tmp_path, "translate", source_dir, target_dir,
        target_language="Chinese", create_validated_copy=False,
        allow_review_warnings=True,
    )
    assert acknowledged["human_review_required"] == []
    assert acknowledged["review_warnings_acknowledged"] is True
    assert "human_decision_id" not in acknowledged
    assert acknowledged["review_escalation"][0]["state"] == "resolved"
    receipt = __import__("json").loads((tmp_path / "review_escalation.json").read_text(encoding="utf-8"))
    assert receipt["human_decisions"][-1]["authorized"] is True
    assert "human_decision_id" not in receipt["human_decisions"][-1]


def test_allow_review_warnings_records_authorization_without_decision_id(tmp_path):
    import json
    from pdf2epub.markdown_subagent_validation import validate_markdown_subagent

    source_dir = tmp_path / "source"
    target_dir = tmp_path / "target"
    source_dir.mkdir()
    target_dir.mkdir()
    line = "This is a deliberately long English paragraph that remains unchanged in the output."
    (source_dir / "unit.md").write_text(f"{line}\n{line}\n", encoding="utf-8")
    (target_dir / "unit.md").write_text(f"{line}\n{line}\n", encoding="utf-8")

    acknowledged = validate_markdown_subagent(
        tmp_path, "translate", source_dir, target_dir,
        target_language="Chinese", create_validated_copy=False,
        allow_review_warnings=True,
    )
    assert acknowledged["review_warnings_acknowledged"] is True
    assert "human_decision_id" not in acknowledged
    receipt = json.loads((tmp_path / "review_escalation.json").read_text(encoding="utf-8"))
    assert receipt["human_decisions"][-1]["action"] == "allow_review_warnings"
    assert receipt["human_decisions"][-1]["authorized"] is True


def test_partial_validation_consolidates_with_full_validation_and_never_normalizes_rejected_targets(tmp_path):
    from pdf2epub.markdown_subagent_validation import validate_markdown_subagent

    source_dir = tmp_path / "source"
    target_dir = tmp_path / "target"
    source_dir.mkdir()
    target_dir.mkdir()
    line = "This is a deliberately long English paragraph that remains unchanged in the output."
    (source_dir / "unit.md").write_bytes(f"{line}\n{line}\n".encode("utf-8"))
    fenced_target = f"```markdown\n{line}\n{line}\n```\n"
    (target_dir / "unit.md").write_bytes(fenced_target.encode("utf-8"))

    partial = validate_markdown_subagent(
        tmp_path, "translate", source_dir, target_dir,
        selected_files=["unit.md"], target_language="Chinese", create_validated_copy=True,
    )
    assert partial["review_escalation"][0]["retry_count"] == 1
    assert partial["review_escalation"][0]["state"] == "retry"
    # Rejected target must preserve its un-normalized fenced bytes in quarantine.
    quarantined = tmp_path / partial["quarantined_files"]["unit.md"]
    assert quarantined.read_text(encoding="utf-8") == fenced_target
    (target_dir / "unit.md").write_bytes(quarantined.read_bytes())

    consolidated = validate_markdown_subagent(
        tmp_path, "translate", source_dir, target_dir,
        target_language="Chinese", create_validated_copy=True,
    )
    assert consolidated["review_escalation"][0]["retry_count"] == 1
    assert consolidated["review_escalation"][0]["state"] == "retry"
    assert consolidated["human_review_required"] == []
    quarantined2 = tmp_path / consolidated["quarantined_files"]["unit.md"]
    (target_dir / "unit.md").write_bytes(quarantined2.read_bytes())

    second_full = validate_markdown_subagent(
        tmp_path, "translate", source_dir, target_dir,
        target_language="Chinese", create_validated_copy=True,
    )
    assert second_full["review_escalation"][0]["retry_count"] == 2
    assert second_full["review_escalation"][0]["state"] == "human_review_required"
    assert second_full["human_review_required_files"] == []
    assert second_full["review_required_files"] == ["unit.md"]
    assert second_full["all_passed"] is False


def test_quarantine_invalid_targets_replaces_existing_identical_digest_file(tmp_path):
    from pdf2epub.markdown_validation_checkpoint import quarantine_invalid_targets

    target_dir = tmp_path / "target"
    target_dir.mkdir()
    for _ in range(2):
        (target_dir / "unit.md").write_bytes(b"bad output\n")
        moved = quarantine_invalid_targets(tmp_path, "translate", target_dir, ["unit.md"])
        assert "unit.md" in moved
        assert not (target_dir / "unit.md").exists()


def test_polish_resume_warns_without_blocking_on_exhausted_reflow_rounds(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from pdf2epub.commands import markdown as markdown_commands
    from pdf2epub.polish_footnote_semantics import record_reflow_round

    output = tmp_path / "output"
    source_dir = output / "ocr_markdown"
    target_dir = output / "polished_markdown"
    source_dir.mkdir(parents=True)
    target_dir.mkdir(parents=True)
    (source_dir / "chapter.md").write_text("Body.\n", encoding="utf-8")

    # Exhaust the bounded reflow round counter for chapter.md using distinct
    # target hashes so each call represents a new reflow attempt.
    for index in range(3):
        reflow = record_reflow_round(
            output,
            "chapter.md",
            source_sha256="a" * 64,
            target_sha256=f"{index}" * 64,
            context_sha256="c" * 64,
            task_ids=["task-1"],
        )
    assert reflow["escalated"] is True

    context = SimpleNamespace(
        config={
            "footnotes": {"mode": "disabled"},
            "translation": {"source_language": "English", "target_language": "Chinese"},
        },
        book_title="Fixture",
        output_dir=output,
        config_path=tmp_path / "config.yaml",
    )
    monkeypatch.setattr(markdown_commands, "load_book_context", lambda *_a, **_k: context)
    monkeypatch.setattr(
        markdown_commands,
        "_prepare_task_source",
        lambda *_a, **_k: None,
    )
    logged_warnings: list[str] = []
    monkeypatch.setattr(
        markdown_commands.logger,
        "warning",
        lambda msg, *_a, **_k: logged_warnings.append(str(msg)),
    )
    monkeypatch.setattr(
        markdown_commands.logger,
        "error",
        lambda msg, *_a, **_k: (_ for _ in ()).throw(AssertionError(f"unexpected error: {msg}")),
    )

    # _prepare_task_source returns None to stop after the reflow gate check;
    # the exhausted reflow must have emitted a warning and NOT raised/errored.
    result = markdown_commands._prepare_pdf_markdown_task(
        SimpleNamespace(
            config=str(tmp_path / "config.yaml"),
            resume=True,
            retry_after_human_review=False,
            dry_run=False,
            refresh_checkpoints=False,
        ),
        "polish",
    )
    assert result == 1
    assert any("exhausted polish->footnote reflow rounds" in msg for msg in logged_warnings)
    assert not any("--retry-after-human-review" in msg for msg in logged_warnings)


def test_decide_resume_does_not_block_on_heuristic_escalation_receipt(tmp_path):
    from pdf2epub.markdown_handoff import prepare_markdown_subagent
    from pdf2epub.markdown_handoff_context import MarkdownHandoffRequest
    from pdf2epub.review_escalation import record_review_signals

    source_dir = tmp_path / "source"
    target_dir = tmp_path / "target"
    source_dir.mkdir()
    target_dir.mkdir()
    (source_dir / "unit.md").write_text("Preface XII\n\nBody.\n", encoding="utf-8")
    (target_dir / "unit.md").write_text("Preface XII\n\nBody.\n", encoding="utf-8")

    # Persist an escalated heuristic signal in review_escalation.json and a
    # legacy validation receipt referencing it.
    for _ in range(2):
        record_review_signals(
            tmp_path,
            task="polish",
            signals=[{"file": "unit.md", "kind": "polish_page_furniture", "evidence_hash": "a" * 64}],
            scope_files=["unit.md"],
        )
    import json
    from pdf2epub.workflow_contracts import markdown_validation_schema_version
    (tmp_path / "polish_validation.json").write_text(
        json.dumps({
            "schema_version": markdown_validation_schema_version("polish"),
            "task": "polish",
            "valid_files": [],
            "human_review_required": [{"file": "unit.md", "kind": "polish_page_furniture"}],
        }),
        encoding="utf-8",
    )
    # Also exercise a legacy boolean flag in the file-validation ledger.
    (tmp_path / "polish_file_validation.json").write_text(
        json.dumps({
            "schema_version": markdown_validation_schema_version("polish"),
            "files": {
                "unit.md": {
                    "valid": False,
                    "human_review_required": True,
                }
            },
        }),
        encoding="utf-8",
    )

    paths = prepare_markdown_subagent(
        MarkdownHandoffRequest(
            output_dir=tmp_path,
            task="polish",
            source_dir=source_dir,
            target_dir=target_dir,
            source_language="English",
            target_language="Chinese",
            resume=True,
        )
    )
    manifest = json.loads(paths["manifest"].read_text(encoding="utf-8"))
    assert manifest["pending_files"] == ["unit.md"]
