import json
import pytest

from pdf2epub.refine.footnote_continuation_review import (
    validate_continuation_review_decisions,
)
from pdf2epub.refine.footnote_options import footnote_mode_warnings
from pdf2epub.refine.footnote_report import (
    FootnoteReportOptions,
    FootnoteScanSummary,
    build_footnote_report,
)
from pdf2epub.refine.footnote_handoff import prepare_footnote_subagent
from pdf2epub.refine.footnote_unit_contexts import load_footnote_unit_contexts
from pdf2epub.refine.footnote_validation import validate_footnote_decisions
from pdf2epub.refine.footnote_apply import apply_footnote_normalization
from pdf2epub.refine.footnote_status import footnote_normalization_status
from pdf2epub.refine.footnote_windows import (
    build_linked_continuation_windows,
    build_missing_continuation_reviews,
)


def test_old_footnote_handoff_contract_requires_regeneration(tmp_path):
    (tmp_path / "footnote_subagent_manifest.json").write_text(
        json.dumps({"schema_version": 3, "unit_context_files": {"chapter.md": "old.json"}}),
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="rerun footnote-prepare"):
        load_footnote_unit_contexts(tmp_path)


def test_missing_handoff_manifest_remains_library_compatible(tmp_path):
    assert load_footnote_unit_contexts(tmp_path) == {}


@pytest.mark.parametrize("manifest_bytes", [b"{broken", b"\xff"])
def test_existing_unreadable_handoff_manifest_fails_closed(tmp_path, manifest_bytes):
    (tmp_path / "footnote_subagent_manifest.json").write_bytes(manifest_bytes)
    with pytest.raises(ValueError, match="manifest is unreadable"):
        load_footnote_unit_contexts(tmp_path)


@pytest.mark.parametrize("values,hashes", [
    ([], {}),
    ({"../escape.md": "footnote_contexts/escape.md.json"}, {"../escape.md": "a"}),
    ({"chapter.md": "../outside.json"}, {"chapter.md": "a"}),
])
def test_invalid_context_inventory_names_and_paths_fail_closed(tmp_path, values, hashes):
    (tmp_path / "footnote_subagent_manifest.json").write_text(json.dumps({
        "schema_version": 4,
        "unit_context_files": values,
        "unit_context_sha256": hashes,
    }), encoding="utf-8")
    with pytest.raises(ValueError, match="inventory|filename|path"):
        load_footnote_unit_contexts(tmp_path)


def _page(page, candidates):
    return {"page": page, "candidates": candidates}


def _candidate(block, text, *, order=1, confidence="high", key="36"):
    return {
        "page": 1,
        "source": "primary",
        "block": block,
        "order": order,
        "text": text,
        "key": key,
        "confidence": confidence,
        "local_role": "footnote_start",
        "label": "Footnote",
    }


def test_dangling_final_note_word_creates_missing_next_page_review():
    reviews = build_missing_continuation_reviews(
        [_page(1, [_candidate(4, "36. This continues von vorn-")])],
        page_count=2,
    )
    assert len(reviews) == 1
    assert reviews[0]["pages"] == [1, 2]
    assert reviews[0]["source_note"]["block"] == 4


def test_missing_continuation_detector_skips_prose_nonfinal_and_last_page():
    candidates = [
        {**_candidate(1, "17. ordinary prose ends-"), "label": "Text"},
        _candidate(2, "36. a complete note" , order=2),
    ]
    reviews = build_missing_continuation_reviews(
        [_page(1, candidates), _page(2, [_candidate(3, "36. vorn-", order=3)])],
        page_count=2,
    )
    assert len(reviews) == 1
    assert reviews[0]["terminal_page"] is True
    assert reviews[0]["pages"] == [2]


def test_explicit_continuation_chain_keeps_all_pages_without_a_window_cap():
    pages = [{"page": 1, "candidates": [{
        "page": 1, "block": 4, "key": "36", "local_role": "footnote_start",
    }]}]
    for page in range(2, 6):
        pages.append({"page": page, "candidates": [{
            "page": page, "block": page, "key": "36",
            "local_role": "footnote_continuation",
            "continuation_evidence": {"matched_previous_key": "36"},
        }]})
    chains = build_linked_continuation_windows(pages)
    assert len(chains) == 1
    assert chains[0]["pages"] == [1, 2, 3, 4, 5]
    assert [item["page"] for item in chains[0]["candidate_refs"]] == [1, 2, 3, 4, 5]


def test_three_page_chain_keeps_interleaved_new_note_as_visual_context():
    pages = [
        {"page": 1, "candidates": [{
            "page": 1, "block": 1, "key": "36", "local_role": "footnote_start",
        }]},
        {"page": 2, "candidates": [
            {"page": 2, "block": 2, "key": "36", "local_role": "footnote_continuation",
             "continuation_evidence": {"matched_previous_key": "36"}},
            {"page": 2, "block": 3, "key": "37", "local_role": "footnote_start"},
        ]},
        {"page": 3, "candidates": [
            {"page": 3, "block": 1, "key": "36", "local_role": "footnote_continuation",
             "continuation_evidence": {"matched_previous_key": "36"}},
            {"page": 3, "block": 2, "key": "38", "local_role": "footnote_start"},
        ]},
    ]
    chains = build_linked_continuation_windows(pages)
    assert len(chains) == 1
    assert chains[0]["pages"] == [1, 2, 3]
    assert {(ref["page"], ref["block"]) for ref in chains[0]["candidate_refs"]} == {
        (1, 1), (2, 2), (2, 3), (3, 1), (3, 2),
    }


def test_report_uses_all_scanned_sidecars_for_last_physical_page(monkeypatch, tmp_path):
    import pdf2epub.refine.footnote_report as report_module
    import pdf2epub.refine.footnote_handoff as handoff_module

    images = {}
    for page in (1, 2):
        path = tmp_path / f"page_{page:03d}.png"
        path.write_bytes(f"page {page}".encode())
        images[str(page)] = path.relative_to(tmp_path).as_posix()
    monkeypatch.setattr(report_module, "ensure_visual_review_images", lambda *_: {
        "available": True, "files": images,
    })
    monkeypatch.setattr(handoff_module, "ensure_visual_review_images", lambda *_: {
        "available": True, "files": images,
    })
    monkeypatch.setattr(report_module, "ensure_region_review_images", lambda *_: {})
    page_reports = [_page(1, [_candidate(4, "36. continues from vorn-")])]
    page_reports[0]["sidecar"] = "pages/page_001.ocr.json"
    page_reports[0]["footnote_regions"] = []
    report = build_footnote_report(
        tmp_path,
        options=FootnoteReportOptions(
            source_kind="ocr",
            evidence_mode="single_ocr",
            footnote_mode="footnotes",
            configured_footnote_mode="auto",
            footnote_mode_source="default",
            bottom_ratio=0.5,
            bottom_intersection_ratio=0.08,
            context_blocks=2,
            auto_accept=True,
            native_max_font_ratio=0.88,
        ),
        scan=FootnoteScanSummary(
            consensus_review_pages=[],
            sidecar_hashes={"pages/page_001.ocr.json": "a", "pages/page_002.ocr.json": "b"},
            secondary_sidecar_hashes={},
            page_reports=page_reports,
            review_pages=set(),
            soft_continuation_context_count=0,
            soft_continuation_context_pages=set(),
            bottom_detection={},
            suspected_missed_pages=set(),
            structure_excluded_pages=[],
            native_font_profile=None,
        ),
        config=None,
    )
    assert report["continuation_reviews"][0]["pages"] == [1, 2]
    assert report["continuation_reviews"][0]["terminal_page"] is False
    assert report["continuation_reviews"][0]["visual_files"]["2"]["sha256"]
    assert report["review_pages"] == [1, 2]


def test_next_page_new_note_does_not_hide_missing_continuation():
    next_note = _candidate(8, "37. A new note", order=8, key="37")
    reviews = build_missing_continuation_reviews(
        [_page(1, [_candidate(4, "36. continues from vorn-")]), _page(2, [next_note])],
        page_count=2,
    )
    assert len(reviews) == 1
    assert reviews[0]["pages"] == [1, 2]


def test_review_all_confidence_still_queues_dangling_labelled_footnote():
    candidate = _candidate(4, "36. continues from vorn-", confidence="review")
    reviews = build_missing_continuation_reviews(
        [_page(1, [candidate])], page_count=2,
    )
    assert len(reviews) == 1


def _write_ocr_page(output_dir, page, blocks):
    pages = output_dir / "pages"
    pages.mkdir(exist_ok=True)
    (pages / f"page_{page:03d}.ocr.json").write_text(json.dumps({
        "schema_version": 1,
        "page_number": page,
        "backend": "synthetic",
        "page_box": [0, 0, 1000, 1000],
        "blocks": blocks,
    }), encoding="utf-8")


def _prepare_continuation_book(tmp_path, monkeypatch):
    import pdf2epub.refine.footnote_report as report_module
    import pdf2epub.refine.footnote_handoff as handoff_module
    import pdf2epub.ocr_correction
    from pdf2epub.workflow_contracts import sha256_file

    body_block = {"order": 0, "label": "Text", "bbox": [80, 100, 920, 150],
                  "html": "In text <sup>36</sup>"}
    block = {"order": 1, "label": "Footnote", "bbox": [80, 820, 920, 870],
             "html": "36 Footnote continues von vorn-"}
    _write_ocr_page(tmp_path, 1, [block, body_block])
    _write_ocr_page(tmp_path, 2, [])
    (tmp_path / "toc_tree.json").write_text("{}", encoding="utf-8")
    source = tmp_path / "ocr_markdown"
    source.mkdir()
    (source / "chapter_1.md").write_text(
        "In text <sup>36</sup>\n\n36 Footnote continues von vorn-\n", encoding="utf-8"
    )
    (source / "tree_progress.json").write_text(json.dumps({"units": [{
        "unit_id": "chapter_1", "file": "chapter_1.md", "page_range": [1, 2],
    }]}), encoding="utf-8")
    images = {}
    for page in (1, 2):
        file = tmp_path / f"page_{page:03d}.png"
        file.write_bytes(f"synthetic visual page {page}".encode())
        images[str(page)] = file.relative_to(tmp_path).as_posix()
    image_manifest = tmp_path / "ocr_review_images.json"
    image_manifest.write_text(json.dumps({"source_sha256": "synthetic-pdf-hash"}), encoding="utf-8")
    monkeypatch.setattr(report_module, "ensure_visual_review_images", lambda *_: {
        "available": True, "files": images,
    })
    monkeypatch.setattr(handoff_module, "ensure_visual_review_images", lambda *_: {
        "available": True, "files": images,
    })
    monkeypatch.setattr(report_module, "ensure_region_review_images", lambda *_: {})
    monkeypatch.setattr(pdf2epub.ocr_correction, "review_images_are_current", lambda _path: True)
    paths = prepare_footnote_subagent(tmp_path, book_title="Synthetic Review Book")
    return paths, sha256_file


def test_prepare_handoff_validate_apply_and_status_require_explicit_resolution(tmp_path, monkeypatch):
    paths, _ = _prepare_continuation_book(tmp_path, monkeypatch)
    manifest = json.loads(paths["manifest"].read_text(encoding="utf-8"))
    report = json.loads(paths["report"].read_text(encoding="utf-8"))
    packet_path = tmp_path / manifest["review_packet"]
    assert manifest["review_packet_sha256"]
    packet = json.loads(packet_path.read_text(encoding="utf-8"))
    assert packet["continuation_reviews"][0]["pages"] == [1, 2]
    assert packet["continuation_reviews"][0]["visual_files"]["2"]["path"] == "page_002.png"
    assert "1:primary:0" in packet["candidates"]
    assert "footnote_review_packet.json" in paths["prompt"].read_text(encoding="utf-8")
    assert manifest["status"] == "pending_review"
    task = report["continuation_reviews"][0]
    decision = {
        "page": 1, "source": "primary", "block": 0,
        "role": "footnote_start", "key": "36",
    }
    decision_file = tmp_path / "footnote_decisions.json"
    decision_file.write_text(json.dumps({
        "schema_version": report["schema_version"], "decisions": [decision],
    }), encoding="utf-8")
    assert validate_footnote_decisions(tmp_path)["valid"] is False

    decision_file.write_text(json.dumps({
        "schema_version": report["schema_version"],
        "decisions": [decision],
        "continuation_reviews": [{
            "task_id": task["task_id"],
            "outcome": "recovered_continuation",
            "key": "36",
            "text": "ehm and continues",
            "reason": "The next page image visibly supplies the broken word suffix.",
            "evidence_pages": [1, 2],
        }],
    }), encoding="utf-8")
    assert validate_footnote_decisions(tmp_path)["valid"] is True
    from pdf2epub.workflow_contracts import sha256_file
    assert sha256_file(packet_path) == manifest["review_packet_sha256"]
    normalized = apply_footnote_normalization(tmp_path)
    assert normalized["valid"] is True
    assert normalized["continuation_reviews"][0]["outcome"] == "recovered_continuation"
    text = (tmp_path / "footnote_normalized" / "chapter_1.md").read_text(encoding="utf-8")
    assert "[^36]: Footnote continues von vornehm and continues" in text
    assert "von vorn-" in (tmp_path / "ocr_markdown" / "chapter_1.md").read_text(encoding="utf-8")
    assert footnote_normalization_status(tmp_path)["current"] is True


    report_path = tmp_path / "footnote_candidates.json"
    validation_path = tmp_path / "footnote_decision_validation.json"
    normalization_path = tmp_path / "footnote_normalization.json"
    normalization_bytes = normalization_path.read_bytes()
    report_bytes = report_path.read_bytes()
    report.pop("continuation_reviews")
    report_path.write_text(json.dumps(report), encoding="utf-8")
    assert footnote_normalization_status(tmp_path)["current"] is False
    assert apply_footnote_normalization(tmp_path)["valid"] is False
    normalization_path.write_bytes(normalization_bytes)
    report_path.write_bytes(report_bytes)

    validation = json.loads(validation_path.read_text(encoding="utf-8"))
    validation_bytes = validation_path.read_bytes()
    validation.pop("continuation_reviews")
    validation_path.write_text(json.dumps(validation), encoding="utf-8")
    assert footnote_normalization_status(tmp_path)["current"] is False
    assert apply_footnote_normalization(tmp_path)["valid"] is False
    normalization_path.write_bytes(normalization_bytes)

    validation = json.loads(validation_bytes)
    validation["candidate_report_sha256"] = "0" * 64
    validation_path.write_text(json.dumps(validation), encoding="utf-8")
    assert footnote_normalization_status(tmp_path)["current"] is False
    assert apply_footnote_normalization(tmp_path)["valid"] is False
    normalization_path.write_bytes(normalization_bytes)
    validation_path.write_bytes(validation_bytes)

    (tmp_path / "page_002.png").write_bytes(b"changed after validation")
    assert footnote_normalization_status(tmp_path)["current"] is False
    assert apply_footnote_normalization(tmp_path)["valid"] is False
    contexts = load_footnote_unit_contexts(tmp_path)
    assert "chapter_1.md" in contexts
    context = json.loads(contexts["chapter_1.md"].read_text(encoding="utf-8"))
    assert context["source_units"] == ["chapter_1.md"]
    assert context["source_packet"] == {
        "path": manifest["review_packet"],
        "usage": "provenance_only_do_not_open_for_unit_work",
    }
    assert "1:primary:0" in context["pages"][0]["candidate_refs"]
    assert all(ref in context["candidates"] for ref in context["pages"][0]["candidate_refs"])
    assert set(context["pages"][0]["page"] for _ in [0]) == {1}
    context["candidates"].clear()
    contexts["chapter_1.md"].write_text(json.dumps(context), encoding="utf-8")
    manifest["unit_context_sha256"]["chapter_1.md"] = sha256_file(contexts["chapter_1.md"])
    paths["manifest"].write_text(json.dumps(manifest), encoding="utf-8")
    with pytest.raises(ValueError, match="canonical report/packet projection"):
        load_footnote_unit_contexts(tmp_path)
    packet_path.write_text(packet_path.read_text(encoding="utf-8") + " ", encoding="utf-8")
    assert apply_footnote_normalization(tmp_path)["valid"] is False


def test_validate_rejects_modified_preparation_evidence_before_decisions(tmp_path, monkeypatch):
    paths, _ = _prepare_continuation_book(tmp_path, monkeypatch)
    report = json.loads(paths["report"].read_text(encoding="utf-8"))
    report["pages"][0]["sidecar"] = "pages/changed.ocr.json"
    paths["report"].write_text(json.dumps(report), encoding="utf-8")
    result = validate_footnote_decisions(tmp_path)
    assert result["valid"] is False
    assert any("preparation evidence changed" in error for error in result["errors"])


def test_unit_context_cannot_self_certify_changed_page_and_candidate_sidecar(tmp_path, monkeypatch):
    from pdf2epub.refine.footnote_unit_contexts import load_footnote_unit_contexts
    from pdf2epub.workflow_contracts import sha256_file

    paths, _ = _prepare_continuation_book(tmp_path, monkeypatch)
    manifest = json.loads(paths["manifest"].read_text(encoding="utf-8"))
    context_path = tmp_path / manifest["unit_context_files"]["chapter_1.md"]
    context = json.loads(context_path.read_text(encoding="utf-8"))
    context["pages"][0]["sidecar"] = "pages/unrelated.ocr.json"
    context["candidates"]["1:primary:0"]["source_sidecar"] = "pages/unrelated.ocr.json"
    context_path.write_text(json.dumps(context), encoding="utf-8")
    manifest["unit_context_sha256"]["chapter_1.md"] = sha256_file(context_path)
    paths["manifest"].write_text(json.dumps(manifest), encoding="utf-8")
    with pytest.raises(ValueError, match="canonical report/packet projection"):
        load_footnote_unit_contexts(tmp_path)


@pytest.mark.parametrize("remove", [False, True])
def test_unit_context_load_requires_current_reported_sidecar_bytes(tmp_path, monkeypatch, remove):
    from pdf2epub.refine.footnote_unit_contexts import load_footnote_unit_contexts

    paths, _ = _prepare_continuation_book(tmp_path, monkeypatch)
    report = json.loads(paths["report"].read_text(encoding="utf-8"))
    entry = next(iter(report["sidecar_sha256"].items()))
    sidecar = tmp_path / entry[0]
    if remove:
        sidecar.unlink()
    else:
        sidecar.write_bytes(sidecar.read_bytes() + b" tampered")
    with pytest.raises(ValueError, match="sidecar missing or changed"):
        load_footnote_unit_contexts(tmp_path)


def test_unit_context_projection_version_upgrade_preserves_decisions_for_refresh(tmp_path, monkeypatch):
    from pdf2epub.refine.footnote_unit_contexts import load_footnote_unit_contexts
    from pdf2epub.workflow_contracts import sha256_file

    paths, _ = _prepare_continuation_book(tmp_path, monkeypatch)
    manifest = json.loads(paths["manifest"].read_text(encoding="utf-8"))
    context_path = tmp_path / manifest["unit_context_files"]["chapter_1.md"]
    context = json.loads(context_path.read_text(encoding="utf-8"))
    context.pop("projection_version")
    context_path.write_text(json.dumps(context), encoding="utf-8")
    manifest["unit_context_sha256"]["chapter_1.md"] = sha256_file(context_path)
    paths["manifest"].write_text(json.dumps(manifest), encoding="utf-8")
    decisions = tmp_path / "footnote_decisions.json"
    decisions.write_text('{"decisions": []}', encoding="utf-8")
    with pytest.raises(ValueError, match="rerun footnote-prepare and footnote-validate"):
        load_footnote_unit_contexts(tmp_path)
    assert decisions.is_file()


def test_unit_context_projection_rejects_deleted_page_after_hash_refresh(tmp_path, monkeypatch):
    from pdf2epub.refine.footnote_unit_contexts import load_footnote_unit_contexts
    from pdf2epub.workflow_contracts import sha256_file

    paths, _ = _prepare_continuation_book(tmp_path, monkeypatch)
    manifest = json.loads(paths["manifest"].read_text(encoding="utf-8"))
    context_path = tmp_path / manifest["unit_context_files"]["chapter_1.md"]
    context = json.loads(context_path.read_text(encoding="utf-8"))
    context["pages"].pop()
    context_path.write_text(json.dumps(context), encoding="utf-8")
    manifest["unit_context_sha256"]["chapter_1.md"] = sha256_file(context_path)
    paths["manifest"].write_text(json.dumps(manifest), encoding="utf-8")
    with pytest.raises(ValueError, match="canonical report/packet projection"):
        load_footnote_unit_contexts(tmp_path)



def test_image_confirmed_body_candidate_is_not_moved_but_same_key_marker_needs_exact_review(tmp_path, monkeypatch):
    paths, _ = _prepare_continuation_book(tmp_path, monkeypatch)
    report = json.loads(paths["report"].read_text(encoding="utf-8"))
    task = report["continuation_reviews"][0]
    decision_file = tmp_path / "footnote_decisions.json"
    decision_file.write_text(json.dumps({
        "schema_version": report["schema_version"],
        "decisions": [],
        "continuation_reviews": [{
            "task_id": task["task_id"],
            "outcome": "confirmed_not_a_footnote",
            "reason": "The page image shows an ordinary body line, not a page note.",
            "evidence_pages": [1, 2],
        }],
    }), encoding="utf-8")
    assert validate_footnote_decisions(tmp_path)["valid"] is True
    first_apply = apply_footnote_normalization(tmp_path)
    assert first_apply["valid"] is False
    audit = json.loads((tmp_path / "footnote_result_audit.json").read_text(encoding="utf-8"))
    unresolved, = [item for item in audit["findings"] if item["code"] == "unexplained_numeric_superscript"]
    assert unresolved["key"] == "36"
    assert "<sup>36</sup>" in unresolved["evidence_excerpt"]

    # Re-prepare exposes the exact OCR Text block containing this marker. The
    # reviewer resolves only this occurrence; the separate footer candidate
    # remains a body classification and is never moved as a note.
    paths = prepare_footnote_subagent(tmp_path, book_title="Synthetic Review Book")
    prepared = json.loads(paths["report"].read_text(encoding="utf-8"))
    result_tasks = prepared["result_audit"]["findings"]
    superscript_task, = [item for item in result_tasks if item["code"] == "unexplained_numeric_superscript"]
    assert superscript_task["context_status"] == "supplemental_candidate_admitted"
    assert superscript_task["source_address"]["block"] == 1
    decision_file.write_text(json.dumps({
        "schema_version": prepared["schema_version"],
        "decisions": [{"page": 1, "source": "primary", "block": 1, "role": "body"}],
        "continuation_reviews": [{
            "task_id": prepared["continuation_reviews"][0]["task_id"],
            "outcome": "confirmed_not_a_footnote",
            "reason": "The page image shows an ordinary body line, not a page note.",
            "evidence_pages": [1, 2],
        }],
        "result_audit_reviews": [{
            "task_id": superscript_task["task_id"],
            "evidence_sha256": superscript_task["evidence_sha256"],
            "outcome": "legitimate_non_footnote",
            "reason": "The page image shows this exact marker is an in-text reference, not a page note.",
            "evidence_pages": [1],
        }],
    }), encoding="utf-8")
    validation = validate_footnote_decisions(tmp_path)
    assert validation["valid"] is True, validation.get("errors")
    result = apply_footnote_normalization(tmp_path)
    assert result["valid"] is True, result.get("errors")
    audit_after_apply = json.loads((tmp_path / "footnote_result_audit.json").read_text(encoding="utf-8"))
    applied_reviews = audit_after_apply["applied_result_audit_reviews"]
    assert len(applied_reviews) == 1
    assert applied_reviews[0]["task_id"] == superscript_task["task_id"]
    assert applied_reviews[0]["evidence_sha256"] == superscript_task["evidence_sha256"]
    assert applied_reviews[0]["outcome"] == "legitimate_non_footnote"
    assert len(audit_after_apply["applied_result_audit_review_tasks"]) == 1
    third_paths = prepare_footnote_subagent(tmp_path, book_title="Synthetic Review Book")
    third_report = json.loads(third_paths["report"].read_text(encoding="utf-8"))
    assert third_report["result_audit"]["applied_result_audit_reviews"] == audit_after_apply["applied_result_audit_reviews"]
    third_validation = validate_footnote_decisions(tmp_path)
    assert third_validation["valid"] is True, third_validation.get("errors")
    third_apply = apply_footnote_normalization(tmp_path)
    assert third_apply["valid"] is True, third_apply.get("errors")
    assert footnote_normalization_status(tmp_path)["current"] is True
    normalized = (tmp_path / "footnote_normalized" / "chapter_1.md").read_text(encoding="utf-8")
    assert "In text <sup>36</sup>" in normalized
    assert "[^36]:" not in normalized
    assert "von vorn-" in (tmp_path / "ocr_markdown" / "chapter_1.md").read_text(encoding="utf-8")


def test_continuation_resolution_requires_explicit_outcome_both_images_and_current_hash(tmp_path, monkeypatch):
    image = tmp_path / "page.png"
    image.write_bytes(b"synthetic image bytes")
    from pdf2epub.workflow_contracts import sha256_file
    import pdf2epub.ocr_correction
    monkeypatch.setattr(pdf2epub.ocr_correction, "review_images_are_current", lambda _path: True)
    manifest_path = tmp_path / "ocr_review_images.json"
    manifest_path.write_text(json.dumps({"source_sha256": "source-hash"}), encoding="utf-8")

    task = {
        "task_id": "continuation-gap-001-004",
        "pages": [1, 2],
        "source_note": {"page": 1, "key": "36"},
        "visual_files": {
            "1": {"path": "page.png", "sha256": sha256_file(image)},
            "2": {"path": "page.png", "sha256": sha256_file(image)},
        },
        "visual_image_manifest_sha256": sha256_file(manifest_path),
        "source_pdf_sha256": "source-hash",
    }
    base = {
        "task_id": task["task_id"],
        "outcome": "recovered_continuation",
        "key": "36",
        "text": "nehm continued text",
        "reason": "The next page image visibly continues the broken word.",
        "evidence_pages": [1, 2],
    }
    normalized, errors = validate_continuation_review_decisions(tmp_path, [task], [base])
    assert errors == []
    assert normalized[0]["text"] == "nehm continued text"
    page_source = tmp_path / "pages" / "page_002.md"
    page_source.parent.mkdir(exist_ok=True)
    page_source.write_text("Body text: nehm continued text", encoding="utf-8")
    _, errors = validate_continuation_review_decisions(tmp_path, [task], [base])
    assert any("already exists in primary OCR Markdown" in error for error in errors)
    page_source.unlink()

    image.write_bytes(b"changed image")
    _, errors = validate_continuation_review_decisions(tmp_path, [task], [base])
    assert any("missing or changed" in error for error in errors)


def test_malformed_continuation_queue_task_fails_closed(tmp_path):
    normalized, errors = validate_continuation_review_decisions(
        tmp_path,
        [{"pages": [1, 2], "source_note": {"page": 1, "key": "36"}}],
        [],
    )
    assert normalized == []
    assert errors == ["continuation review task 0 is missing task_id"]


def test_final_page_task_allows_only_image_backed_exception(tmp_path, monkeypatch):
    image = tmp_path / "page.png"
    image.write_bytes(b"last page")
    from pdf2epub.workflow_contracts import sha256_file
    import pdf2epub.ocr_correction
    monkeypatch.setattr(pdf2epub.ocr_correction, "review_images_are_current", lambda _path: True)
    manifest_path = tmp_path / "ocr_review_images.json"
    manifest_path.write_text(json.dumps({"source_sha256": "source-hash"}), encoding="utf-8")
    task = {
        "task_id": "continuation-gap-099-004",
        "pages": [99],
        "terminal_page": True,
        "source_note": {"page": 99, "key": "36"},
        "visual_files": {"99": {"path": "page.png", "sha256": sha256_file(image)}},
        "visual_image_manifest_sha256": sha256_file(manifest_path),
        "source_pdf_sha256": "source-hash",
    }
    exception = {
        "task_id": task["task_id"],
        "outcome": "truncated_source_exception",
        "reason": "The final page image confirms the printed note ends here.",
        "evidence_pages": [99],
    }
    _, errors = validate_continuation_review_decisions(tmp_path, [task], [exception])
    assert errors == []

    recovered = {**exception, "outcome": "recovered_continuation", "key": "36", "text": "suffix"}
    _, errors = validate_continuation_review_decisions(tmp_path, [task], [recovered])
    assert any("final physical page" in error for error in errors)


def test_real_rendered_images_are_bound_to_current_synthetic_pdf(tmp_path):
    import pymupdf as fitz
    from pdf2epub.refine.footnote_visual import ensure_visual_review_images
    from pdf2epub.workflow_contracts import sha256_file

    pdf_path = tmp_path / "input.pdf"
    document = fitz.open()
    document.new_page(width=300, height=400)
    document.new_page(width=300, height=400)
    document.save(pdf_path)
    document.close()
    visual = ensure_visual_review_images(tmp_path, [1, 2], config={})
    assert visual["available"] is True
    manifest_path = tmp_path / "ocr_review_images.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    task = {
        "task_id": "continuation-gap-001-004",
        "pages": [1, 2],
        "source_note": {"page": 1, "key": "36"},
        "visual_files": {
            page: {"path": path, "sha256": sha256_file(tmp_path / path)}
            for page, path in visual["files"].items()
        },
        "visual_image_manifest_sha256": sha256_file(manifest_path),
        "source_pdf_sha256": manifest["source_sha256"],
    }
    decision = {
        "task_id": task["task_id"],
        "outcome": "truncated_source_exception",
        "reason": "The two rendered images show the note ends at the page break.",
        "evidence_pages": [1, 2],
    }
    _, errors = validate_continuation_review_decisions(tmp_path, [task], [decision])
    assert errors == []

    changed = fitz.open(pdf_path)
    changed[1].insert_text((20, 30), "changed source")
    changed_path = tmp_path / "changed.pdf"
    changed.save(changed_path)
    changed.close()
    changed_path.replace(pdf_path)
    _, errors = validate_continuation_review_decisions(tmp_path, [task], [decision])
    assert any("stale for the current source PDF" in error for error in errors)


def test_disabled_page_footnote_mode_warns_only_for_conflicting_toc(tmp_path):
    config = {"footnotes": {"mode": "disabled"}}
    toc = tmp_path / "toc_tree.json"
    toc.write_text(json.dumps({"footnote_mode": "footnotes"}), encoding="utf-8")
    warnings = footnote_mode_warnings(tmp_path, config)
    assert warnings[0]["code"] == "page_footnote_linking_disabled_toc_footnotes"
    assert "Automatic page-footnote extraction/link creation is disabled" in warnings[0]["message"]

    toc.write_text(json.dumps({"footnote_mode": "endnotes_only"}), encoding="utf-8")
    warnings = footnote_mode_warnings(tmp_path, config)
    assert warnings[0]["code"] == "page_footnote_linking_disabled_toc_endnotes_only"
    assert "may still be built" in warnings[0]["message"]

    assert footnote_mode_warnings(tmp_path, {"footnotes": {"mode": "auto"}}) == []


def test_disabled_warning_persists_through_prepare_validate_and_apply(tmp_path):
    from pdf2epub.refine.footnote_validation import validate_footnote_decisions
    from pdf2epub.refine.footnote_apply import apply_footnote_normalization

    _write_ocr_page(tmp_path, 1, [])
    (tmp_path / "toc_tree.json").write_text(json.dumps({"footnote_mode": "footnotes"}), encoding="utf-8")
    source = tmp_path / "ocr_markdown"
    source.mkdir()
    (source / "chapter_1.md").write_text("Body [^1].\n", encoding="utf-8")
    (source / "tree_progress.json").write_text(json.dumps({"units": [{
        "unit_id": "chapter_1", "file": "chapter_1.md", "page_range": [1, 1],
    }]}), encoding="utf-8")
    config = {"footnotes": {"mode": "disabled"}}
    paths = prepare_footnote_subagent(tmp_path, book_title="Disabled mode", config=config)
    report = json.loads(paths["report"].read_text(encoding="utf-8"))
    manifest = json.loads(paths["manifest"].read_text(encoding="utf-8"))
    assert report["warnings"][0]["code"] == "page_footnote_linking_disabled_toc_footnotes"
    assert manifest["warnings"] == report["warnings"]
    assert "Automatic page-footnote extraction/link creation is disabled" in paths["prompt"].read_text(encoding="utf-8")

    validation = validate_footnote_decisions(tmp_path, config=config)
    assert validation["valid"] is True
    assert validation["warnings"] == report["warnings"]
    applied = apply_footnote_normalization(tmp_path, config=config)
    assert applied["valid"] is True, applied.get("errors")
    assert applied["warnings"] == report["warnings"]


def test_readiness_report_carries_disabled_warning_without_turning_it_into_error(tmp_path, monkeypatch):
    from pdf2epub.commands import markdown_readiness

    config = {
        "title": "Synthetic Readiness",
        "pipeline": "epub_conversion",
        "footnotes": {"mode": "disabled"},
        "ocr": {"secondary": {"enabled": False}},
    }
    (tmp_path / "toc_tree.json").write_text(json.dumps({"footnote_mode": "footnotes"}), encoding="utf-8")
    monkeypatch.setattr(markdown_readiness, "load_config", lambda *_: config)
    monkeypatch.setattr(markdown_readiness, "book_output_dir", lambda _title: tmp_path)
    report = markdown_readiness.run_readiness_check("synthetic.yaml", stage="ocr")
    assert report["warnings"][0]["code"] == "page_footnote_linking_disabled_toc_footnotes"
    assert all("page_footnote_linking_disabled_toc_footnotes" not in error for error in report["errors"])
    assert json.loads((tmp_path / "readiness.json").read_text(encoding="utf-8"))["warnings"] == report["warnings"]


def test_open_parenthetical_continuation_accepts_uppercase_recovery(tmp_path, monkeypatch):
    _prepare_continuation_book(tmp_path, monkeypatch)
    source_path = tmp_path / "ocr_markdown" / "chapter_1.md"
    source_path.write_text(
        source_path.read_text(encoding="utf-8").replace("von vorn-", "opens (5.435"),
        encoding="utf-8",
    )
    (tmp_path / "pages" / "page_001.md").write_text(
        source_path.read_text(encoding="utf-8"), encoding="utf-8"
    )
    sidecar_path = tmp_path / "pages" / "page_001.ocr.json"
    sidecar = json.loads(sidecar_path.read_text(encoding="utf-8"))
    sidecar["blocks"][0]["html"] = "36 Footnote continues opens (5.435"
    sidecar_path.write_text(json.dumps(sidecar), encoding="utf-8")

    paths = prepare_footnote_subagent(tmp_path, book_title="Open Parenthetical")
    report = json.loads(paths["report"].read_text(encoding="utf-8"))
    task = report["continuation_reviews"][0]
    assert task["boundary_kind"] == "open_boundary"
    (tmp_path / "footnote_decisions.json").write_text(json.dumps({
        "schema_version": report["schema_version"],
        "decisions": [{
            "page": 1, "source": "primary", "block": 0,
            "role": "footnote_start", "key": "36",
        }],
        "continuation_reviews": [{
            "task_id": task["task_id"],
            "outcome": "recovered_continuation",
            "key": "36",
            "text": "Hegel closes the parenthetical).",
            "reason": "The next page image shows the same note continuing.",
            "evidence_pages": [1, 2],
        }],
    }), encoding="utf-8")
    validation = validate_footnote_decisions(tmp_path)
    assert validation["valid"] is True, validation["errors"]
    applied = apply_footnote_normalization(tmp_path)
    assert applied["valid"] is True, applied.get("errors")
    target = (tmp_path / "footnote_normalized" / "chapter_1.md").read_text(encoding="utf-8")
    assert "Hegel closes the parenthetical)." in target


def test_normalized_unit_inventory_error_reports_file_line_and_hashes(tmp_path):
    from pdf2epub.refine.footnote_apply import _write_normalized_units

    source_dir = tmp_path / "ocr_markdown"
    source_dir.mkdir()
    (source_dir / "chapter.md").write_text("New source body.", encoding="utf-8")

    with pytest.raises(ValueError) as info:
        _write_normalized_units(
            source_dir,
            tmp_path / "footnote_normalized",
            {"chapter.md": "New source body."},
            {"chapter.md": "0" * 64},
        )
    message = str(info.value)
    assert "chapter.md:1:1" in message
    assert "manifest_sha=" in message
    assert "source_sha=" in message
    assert "footnote-prepare" in message
