"""Changed OCR prose cannot invalidate or silently re-approve unrelated decisions."""

import json

import pytest

from manual_ocr_review_test import _args, _patch_commands, _workspace, _write_worker_results
from pdf2epub.commands import ocr as ocr_commands
from pdf2epub.ocr_anomalies import scan_ocr_pages
from pdf2epub.ocr_consensus import write_page_consensus
from pdf2epub.ocr_correction import select_refinement_pages, validate_ocr_correction_reviews
from pdf2epub.ocr_note_signals import NOTE_REVIEW
from pdf2epub.refine.illustration_prepare import (
    apply_illustration_bindings,
    load_current_illustration_pages,
    prepare_illustration_subagent,
    validate_illustration_decisions,
)
from pdf2epub.refine.main import RefinedBreakdown
from pdf2epub.refine.subagent_workflow import prepare_refine_subagent
from pdf2epub.refine.validation import validate_refinement
from pdf2epub.workflow_contracts import sha256_file


def _load(path):
    return json.loads(path.read_text(encoding="utf-8"))


@pytest.mark.parametrize("marker", ["$^{[18]}$", "${}^{',18}$", "${}^{18}", "′18", ". 18", ".18"])
def test_note_damage_needs_matching_definition(tmp_path, marker):
    pages = tmp_path / "pages"
    pages.mkdir()
    name = "page_001.md"
    text = f"The conclusion{marker}\n\n[^18]: Note.\n"
    (pages / name).write_text(text, encoding="utf-8")
    report = scan_ocr_pages(tmp_path, persist=False)
    assert report["review_required_files"] == [name]
    assert report["anomalies"][name]["reasons"] == [NOTE_REVIEW]
    assert report["footnote_marker_findings"][name][0]["line"] == 1
    assert not (tmp_path / "ocr_anomaly_report.json").exists()
    dual = write_page_consensus(
        tmp_path, source_name=name, primary_text=text, secondary_text=text,
        primary_backend="primary", secondary_backend="secondary", config={},
    )
    assert dual["action"] == "visual_review"
    assert NOTE_REVIEW in dual["comparison"]["reasons"]


def test_markers_do_not_reclassify_math_numbers_or_missing_references(tmp_path):
    pages = tmp_path / "pages"
    pages.mkdir()
    text = (
        "A year. 1879\nSee p. 18\nQuantity 0.18\nThe value $x^{18}$.\n"
        "18. Item\n18\n\nThe area x$^{18}$\n\n[^18]: Other page.\n"
    )
    (pages / "page_001.md").write_text(text, encoding="utf-8")
    (pages / "page_002.md").write_text("A sentence.$^{[32]}$", encoding="utf-8")
    report = scan_ocr_pages(tmp_path)
    assert report["review_required_files"] == []
    assert len(report["advisory_pages"]) == 2
    assert report["footnote_marker_findings"]["page_001.md"] == [
        {"key": "18", "signal": "unpaired_note_definition", "review_required": False}
    ]


def test_footer_layout_and_existing_reference_are_considered(tmp_path):
    pages = tmp_path / "pages"
    pages.mkdir()
    page = pages / "page_001.md"
    page.write_text("Sentence. 91", encoding="utf-8")
    block = {"label": "Footnote", "bbox": [10, 50, 900, 200], "text": "91 See above."}
    layout = {"page_number": 1, "blocks": [block]}
    sidecar = page.with_suffix(".ocr.json")
    sidecar.write_text(json.dumps(layout))
    assert scan_ocr_pages(tmp_path)["all_clear"]
    block["bbox"] = [10, 830, 900, 920]
    sidecar.write_text(json.dumps(layout))
    assert scan_ocr_pages(tmp_path)["review_required_files"] == [page.name]
    page.write_text("Sentence. 91 citations, including this one.[^91]")
    assert scan_ocr_pages(tmp_path)["all_clear"]


@pytest.mark.parametrize("change,expected", [
    ("heading", "loses or reorders Markdown headings"),
    ("unfixed", "suspect footnote marker"),
    ("confirmed", None),
    ("fixed", None),
])
def test_note_anomaly_preserves_structure_and_needs_visual_decision(tmp_path, monkeypatch, change, expected):
    context = _workspace(tmp_path)
    _patch_commands(monkeypatch, context)
    name = "page_001.md"
    raw = "# Heading\nA sentence.$^{[18]}$\n\n[^18]: Text."
    (tmp_path / "pages" / name).write_text(raw, encoding="utf-8")
    assert ocr_commands.ocr_correct_command(_args()) == 0
    assert context.rendered_page_sets == [(name,)]
    _write_worker_results(tmp_path, [name])
    path = tmp_path / "ocr_correction_reviews/page_001.json"
    record = _load(path)
    record["anomaly_decision"] = "confirmed_source" if change == "confirmed" else "transcribed"
    target = tmp_path / "ocr_corrected_pages" / name
    if change in ("heading", "fixed"):
        text = raw.replace("$^{[18]}$", "[^18]")
        if change == "heading":
            text = text.replace("# Heading", "Heading")
        target.write_text(text, encoding="utf-8")
        record["target_sha256"] = sha256_file(target)
    path.write_text(json.dumps(record))
    report = validate_ocr_correction_reviews(tmp_path, tmp_path / "pages", target.parent, [name])
    assert report["valid"] == (expected is None), report
    if expected:
        assert expected in str(report["errors"])


def _accepted_toc(root, config):
    prepare_refine_subagent(root, "Book", 8000, config)
    inventory = _load(root / "toc_heading_candidates.json")
    candidate, = inventory["candidates"]
    cid = candidate["candidate_id"]
    tree = {"schema_version": 2, "chapters": [{
        "title": "Heading", "level": 1, "node_id": cid, "start_page": 1, "end_page": 3,
        "boundary_info": {"start_line": 1, "heading_end_line": 2, "heading_action": "bind"},
    }]}
    (root / "toc_tree.json").write_text(json.dumps(tree))
    decisions = {
        "schema_version": 2, "source_fingerprint": inventory["source_fingerprint"],
        "candidate_inventory_sha256": inventory["inventory_sha256"],
        "candidate_decisions": [{"candidate_id": cid, "node_id": cid, "disposition": "toc_node"}],
        "page_coverage": [{"page": p, "reviewed": True, "evidence": ["visual"]} for p in range(1, 4)],
    }
    (root / "toc_structure_decisions.json").write_text(json.dumps(decisions))
    RefinedBreakdown(config=config).process_from_toc(root / "input_original.pdf", root, "Book")


def test_corrected_body_only_reuses_review_then_requires_real_refine(tmp_path, monkeypatch):
    context = _workspace(tmp_path)
    _patch_commands(monkeypatch, context)
    (tmp_path / "pages/page_001.md").write_text("# Heading\nPage 1 text.\n")
    _accepted_toc(tmp_path, context.config)
    original = (tmp_path / "ocr_markdown/tree_progress.json").read_bytes()
    assert ocr_commands.ocr_correct_command(_args(file=["page_001.md"])) == 0
    _write_worker_results(tmp_path, ["page_001.md"])
    assert ocr_commands.ocr_correct_validate_command(_args()) == 0
    selected, kind = select_refinement_pages(tmp_path, require_correction=True, config=context.config)
    assert kind == "ocr_corrected"
    for _ in range(2):
        prepared = prepare_refine_subagent(tmp_path, "Book", 8000, context.config, selected)
        recovery = _load(prepared["manifest"])["review_recovery"]
        assert recovery["status"] == "reused", recovery
        assert recovery["changed_pages"] == [1]
        assert (tmp_path / "ocr_markdown/tree_progress.json").read_bytes() == original
        assert validate_refinement(tmp_path, selected, context.config).report["status"] == "passed"
    RefinedBreakdown(config=context.config).process_from_toc(
        tmp_path / "input_original.pdf", tmp_path, "Book", pages_dir=selected, resume=True,
    )
    assert "corrected text." in (tmp_path / "ocr_markdown/chapter_1.md").read_text()


@pytest.mark.parametrize("change,reason", [
    ("heading", "candidates_changed"),
    ("line", "line_counts_changed"),
    ("sidecar", "evidence_changed"),
    ("pdf", "pdf_changed"),
    ("decisions", "decisions_changed"),
    ("baseline", "no_validated_baseline"),
])
def test_recovery_rejects_changed_structure_or_evidence(tmp_path, change, reason):
    context = _workspace(tmp_path)
    first = tmp_path / "pages/page_001.md"
    first.write_text("# Heading\nPage 1 text.\n")
    _accepted_toc(tmp_path, context.config)
    decisions = tmp_path / "toc_structure_decisions.json"
    if change == "heading":
        first.write_text("# Different\nPage 1 text.\n")
    elif change == "line":
        first.write_text("# Heading\nExtra line.\nPage 1 text.\n")
    elif change == "sidecar":
        first.with_suffix(".ocr.json").write_text('{"page_number": 1, "blocks": []}')
    elif change == "pdf":
        (tmp_path / "input_original.pdf").write_bytes(b"another file")
    elif change == "decisions":
        value = _load(decisions)
        value["candidate_decisions"][0]["reason"] = "tampered"
        decisions.write_text(json.dumps(value))
    else:
        path = tmp_path / "ocr_markdown/tree_progress.json"
        progress = _load(path)
        progress["review_dependencies"]["pages"] = {}
        path.write_text(json.dumps(progress))
    before = decisions.read_bytes()
    outcome = prepare_refine_subagent(tmp_path, "Book", 8000, context.config)
    report = _load(outcome["manifest"])["review_recovery"]
    assert report["status"] == "pending_review"
    assert reason in report["reasons"]
    assert decisions.read_bytes() == before


def _illustration(root):
    import pymupdf
    with pymupdf.open() as pdf:
        for page in range(1, 6):
            pdf.new_page(width=100, height=200)
            path = root / f"pages/page_{page:03d}.md"
            path.parent.mkdir(exist_ok=True)
            path.write_text("![Figure](plate.png)" if page == 2 else "ordinary text")
        pdf.save(root / "input.pdf")
    paths = prepare_illustration_subagent(root, book_title="Book")
    decisions = {
        "schema_version": 1,
        "candidate_report_sha256": _load(paths["report"])["report_sha256"],
        "decisions": [{"page": 2, "role": "full_page_insert", "reason": "reviewed visual"}],
    }
    (root / "illustration_decisions.json").write_text(json.dumps(decisions))
    assert apply_illustration_bindings(root)["valid"]


def test_illustration_reuses_only_outside_review_window(tmp_path):
    _illustration(tmp_path)
    (tmp_path / "pages/page_005.md").write_text("Unrelated correction.")
    receipt = tmp_path / "illustration_bindings.json"
    before = sha256_file(receipt)
    for _ in range(2):
        paths = prepare_illustration_subagent(tmp_path, book_title="Book")
        manifest = _load(paths["manifest"])
        assert manifest["status"] == "reused"
        assert manifest["review_candidate_pages"] == []
        assert manifest["review_recovery"]["changed_pages"] == [5]
        assert sha256_file(receipt) == before
        with pytest.raises(ValueError, match="current candidate report"):
            load_current_illustration_pages(tmp_path)
        assert validate_illustration_decisions(tmp_path)["valid"]
    assert apply_illustration_bindings(tmp_path)["valid"]
    assert load_current_illustration_pages(tmp_path) == {2}

    (tmp_path / "pages/page_003.md").write_text("Edited inside the window.")
    prior = sha256_file(tmp_path / "illustration_decisions.json")
    paths = prepare_illustration_subagent(tmp_path, book_title="Book")
    assert _load(paths["manifest"])["status"] == "pending_review"
    assert "windows_changed" in _load(tmp_path / "illustration_review_recovery.json")["reasons"]
    assert sha256_file(tmp_path / "illustration_decisions.json") == prior
    assert not validate_illustration_decisions(tmp_path)["valid"]


def test_tampered_illustration_evidence_or_decisions_require_review(tmp_path):
    _illustration(tmp_path)
    image = tmp_path / "illustration_review_images/page_002.png"
    image.write_bytes(b"tampered")
    assert not validate_illustration_decisions(tmp_path)["valid"]
    with pytest.raises(ValueError, match="images changed"):
        load_current_illustration_pages(tmp_path)
    path = tmp_path / "illustration_decisions.json"
    decision = _load(path)
    decision["decisions"][0]["role"] = "body"
    path.write_text(json.dumps(decision))
    (tmp_path / "pages/page_004.md").write_text("Other correction.")
    paths = prepare_illustration_subagent(tmp_path, book_title="Book")
    assert _load(paths["manifest"])["status"] == "pending_review"
    assert not validate_illustration_decisions(tmp_path)["valid"]


@pytest.mark.parametrize("stage", ["illustration", "toc"])
def test_interruption_preserves_old_decisions_and_can_resume(tmp_path, stage, monkeypatch):
    from pdf2epub.refine import review_recovery

    if stage == "illustration":
        _illustration(tmp_path)
        path = tmp_path / "illustration_decisions.json"
        (tmp_path / "pages/page_005.md").write_text("Other correction.")

        def run():
            return prepare_illustration_subagent(tmp_path, book_title="Book")
    else:
        context = _workspace(tmp_path)
        (tmp_path / "pages/page_001.md").write_text("# Heading\nPage 1 text.\n")
        _accepted_toc(tmp_path, context.config)
        path = tmp_path / "toc_structure_decisions.json"
        (tmp_path / "pages/page_003.md").write_text("Other correction.\n")

        def run():
            return prepare_refine_subagent(tmp_path, "Book", 8000, context.config)

    saved = path.read_bytes()
    write = review_recovery.atomic_write_json

    def interrupted(destination, value):
        if destination == path:
            raise OSError("simulated interruption")
        write(destination, value)

    with monkeypatch.context() as patch:
        patch.setattr(review_recovery, "atomic_write_json", interrupted)
        with pytest.raises(OSError, match="simulated interruption"):
            run()
    assert path.read_bytes() == saved
    assert _load(run()["manifest"])["review_recovery"]["status"] == "reused"
