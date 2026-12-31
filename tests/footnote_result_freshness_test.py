from __future__ import annotations

import json
from pathlib import Path

import pymupdf as fitz
import pytest

from pdf2epub.refine.footnote_apply import apply_footnote_normalization
from pdf2epub.refine.footnote_handoff import prepare_footnote_subagent
from pdf2epub.refine.footnote_status import footnote_normalization_status
from pdf2epub.refine.footnote_validation import validate_footnote_decisions
from pdf2epub.refine.footnote_result_review import (
    resolve_audit_target_dir,
    validate_applied_result_audit_reviews,
    validate_result_audit_reviews,
)
from pdf2epub.refine.footnote_versions import VERSION_DIR, _version_id, capture_last_good
from pdf2epub.workflow_contracts import sha256_file
from pdf2epub.refine.footnote_source import markdown_inventory


def _prepare_review_case(tmp_path: Path) -> tuple[dict, dict, list[dict]]:
    body = "The claim<sup>17</sup> appears in this body paragraph."
    note = (
        "17. This is a note with citation to Smith 1999, page 14, "
        "and enough identifying text to match the exact sidecar block."
    )
    sidecar_note = "<sup>17</sup> " + note.split(". ", 1)[1]
    source_dir = tmp_path / "ocr_markdown"
    source_dir.mkdir()
    source = source_dir / "chapter_1.md"
    source.write_text(f"{body}\n\n{note}\n", encoding="utf-8")
    (source_dir / "tree_progress.json").write_text(
        json.dumps(
            {
                "units": [
                    {
                        "unit_id": "chapter_1",
                        "index_path": [1],
                        "file": source.name,
                        "page_range": [1, 1],
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    (tmp_path / "toc_tree.json").write_text('{"chapters": []}', encoding="utf-8")

    pages = tmp_path / "pages"
    pages.mkdir()
    sidecar = {
        "schema_version": 1,
        "page_number": 1,
        "backend": "synthetic",
        "page_box": [0, 0, 1000, 1000],
        "blocks": [
            {"order": 0, "label": "Text", "bbox": [80, 100, 920, 130], "html": body},
            {"order": 1, "label": "Text", "bbox": [80, 820, 920, 860], "html": sidecar_note},
        ],
    }
    (pages / "page_001.ocr.json").write_text(
        json.dumps(sidecar, ensure_ascii=False), encoding="utf-8"
    )
    (pages / "page_001.md").write_text(f"{body}\n\n{note}\n", encoding="utf-8")

    pdf = fitz.open()
    pdf.new_page(width=612, height=792)
    pdf.save(tmp_path / "input_original.pdf")
    pdf.close()

    paths = prepare_footnote_subagent(tmp_path, book_title="Freshness Review")
    report = json.loads(paths["report"].read_text(encoding="utf-8"))
    tasks = report["result_audit"]["findings"]
    assert tasks, json.dumps(report["result_audit"], indent=2)
    page_report = next(page for page in report["pages"] if page["page"] == 1)
    candidate = next(
        item for item in page_report["candidates"] if item["block"] == 1
    )
    review_candidates = [
        item for item in page_report["candidates"]
        if item.get("confidence") == "review"
        or item.get("disposition") == "review_required"
    ]
    decisions = [
        {
            "page": int(item["page"]),
            "source": str(item.get("source") or "primary"),
            "block": int(item["block"]),
            "role": "footnote_start",
            "key": str(item.get("key") or "17"),
            "confidence": "high",
        }
        for item in review_candidates
    ]
    if not any(item["page"] == 1 and item["block"] == 1 for item in decisions):
        decisions.append(
            {
                "page": 1,
                "source": "primary",
                "block": 1,
                "role": "footnote_start",
                "key": "17",
                "confidence": "high",
            }
        )
    audit_reviews = []
    for task in tasks:
        ref = next(
            (
                ref for ref in task.get("candidate_refs", [])
                if (int(ref.get("page", -1)), str(ref.get("source") or "primary"), int(ref.get("block", -1)))
                == (1, "primary", int(candidate["block"]))
            ),
            None,
        )
        assert ref is not None, task
        audit_reviews.append(
            {
                "task_id": task["task_id"],
                "evidence_sha256": task["evidence_sha256"],
                "outcome": "confirmed_footnote",
                "candidate_ref": {"page": 1, "source": "primary", "block": 1},
                "reason": "The rendered page image identifies this exact block as a footnote.",
                "evidence_pages": [1],
            }
        )
    (tmp_path / "footnote_decisions.json").write_text(
        json.dumps(
            {
                "schema_version": report["schema_version"],
                "decisions": decisions,
                "result_audit_reviews": audit_reviews,
            }
        ),
        encoding="utf-8",
    )
    return paths, report, tasks


def _validate_ready_case(tmp_path: Path) -> tuple[dict, dict, list[dict]]:
    paths, report, tasks = _prepare_review_case(tmp_path)
    image_path = tmp_path / "ocr_review_images" / "page_001.png"
    image_manifest = tmp_path / "ocr_review_images.json"
    assert image_path.is_file()
    assert image_manifest.is_file()
    assert sha256_file(image_path)
    assert json.loads(image_manifest.read_text(encoding="utf-8"))["source_sha256"]
    validation = validate_footnote_decisions(tmp_path)
    assert validation["valid"] is True, validation["errors"]
    return paths, report, tasks


@pytest.mark.parametrize("changed_evidence", ["sidecar", "page_markdown", "image", "pdf"])
def test_applied_result_exception_is_revalidated_against_exact_evidence_on_third_prepare(
    tmp_path, changed_evidence
):
    _, report, tasks = _prepare_review_case(tmp_path)
    task = next(
        item for item in tasks
        if isinstance(item.get("source_address"), dict)
        and item.get("pages") and item.get("visual_files")
    )
    task = dict(task)
    task["evidence_page_file"] = "pages/page_001.md"
    task["evidence_page_sha256"] = sha256_file(tmp_path / "pages/page_001.md")
    review = {
        "task_id": task["task_id"],
        "evidence_sha256": task["evidence_sha256"],
        "outcome": "legitimate_non_footnote",
        "reason": "The page image confirms this is a body citation marker.",
        "evidence_pages": list(task["pages"]),
    }
    audit_path = tmp_path / "footnote_result_audit.json"
    source_inventory = markdown_inventory(tmp_path / "ocr_markdown")
    audit_path.write_text(json.dumps({
        "schema_version": 4,
        "source_sha256": source_inventory,
        "target_sha256": markdown_inventory(tmp_path / "footnote_normalized"),
        "findings": [task],
        "applied_result_audit_reviews": [review],
        "applied_result_audit_review_tasks": [task],
    }), encoding="utf-8")

    # Second prepare keeps the exception while all of its exact evidence is current.
    paths = prepare_footnote_subagent(tmp_path, book_title="Freshness Review")
    second = json.loads(paths["report"].read_text(encoding="utf-8"))["result_audit"]
    assert second["applied_result_audit_reviews"] == [review]
    saved_task = second["applied_result_audit_review_tasks"][0]
    assert saved_task["evidence_page_file"] == task["evidence_page_file"]
    assert saved_task["evidence_page_sha256"] == task["evidence_page_sha256"]
    assert saved_task["source_address"] == task["source_address"]
    canonical_image = None
    if changed_evidence == "image":
        image_path = tmp_path / task["visual_files"][str(task["pages"][0])]["path"]
        canonical_image = image_path.read_bytes()

    # Third prepare sees changed exact evidence even though the complete source
    # Markdown inventory is byte-for-byte unchanged, so it must drop the old exception.
    if changed_evidence == "sidecar":
        sidecar_path = tmp_path / task["source_address"]["sidecar"]
        sidecar = json.loads(sidecar_path.read_text(encoding="utf-8"))
        changed_block = sidecar["blocks"][int(task["source_address"]["block"])]
        changed_block["text"] = "<sup>17</sup> Changed exact block"
        changed_block["html"] = "<sup>17</sup> Changed exact block"
        sidecar_path.write_text(json.dumps(sidecar), encoding="utf-8")
    elif changed_evidence == "page_markdown":
        page_path = tmp_path / task["evidence_page_file"]
        page_path.write_text("Changed exact page Markdown evidence\n", encoding="utf-8")
    elif changed_evidence == "image":
        image_path = tmp_path / task["visual_files"][str(task["pages"][0])]["path"]
        image_path.write_bytes(image_path.read_bytes() + b" changed image pixels")
    else:
        pdf_path = tmp_path / "input_original.pdf"
        changed_pdf = fitz.open(pdf_path)
        changed_pdf[0].insert_text((40, 50), "current source changed")
        changed_path = tmp_path / "changed.pdf"
        changed_pdf.save(changed_path)
        changed_pdf.close()
        changed_path.replace(pdf_path)
    paths = prepare_footnote_subagent(tmp_path, book_title="Freshness Review")
    third = json.loads(paths["report"].read_text(encoding="utf-8"))["result_audit"]
    if changed_evidence == "image":
        # The renderer verifies the PDF hash and repairs a tampered cache with
        # canonical pixels. Since the exact source PDF is unchanged, the
        # original review still refers to the same visual evidence.
        assert image_path.read_bytes() == canonical_image
        assert third.get("applied_result_audit_reviews", []) == [review]
    else:
        assert third.get("applied_result_audit_reviews", []) == []
        assert any(
            isinstance(item.get("source_address"), dict)
            and (item["source_address"].get("page"), item["source_address"].get("source"), item["source_address"].get("block"))
            == (task["source_address"].get("page"), task["source_address"].get("source"), task["source_address"].get("block"))
            for item in third["findings"]
        )
    assert markdown_inventory(tmp_path / "ocr_markdown") == source_inventory


def test_applied_result_exception_without_matching_task_snapshot_is_not_reused(tmp_path):
    _, _, tasks = _prepare_review_case(tmp_path)
    task = next(item for item in tasks if isinstance(item.get("source_address"), dict))
    review = {
        "task_id": task["task_id"],
        "evidence_sha256": task["evidence_sha256"],
        "outcome": "legitimate_non_footnote",
        "reason": "The page image confirms this is not a footnote.",
        "evidence_pages": list(task.get("pages") or []),
    }
    (tmp_path / "footnote_result_audit.json").write_text(json.dumps({
        "schema_version": 4,
        "source_sha256": markdown_inventory(tmp_path / "ocr_markdown"),
        "target_sha256": markdown_inventory(tmp_path / "footnote_normalized"),
        "findings": [task],
        "applied_result_audit_reviews": [review],
        "applied_result_audit_review_tasks": [],
    }), encoding="utf-8")

    paths = prepare_footnote_subagent(tmp_path, book_title="Freshness Review")
    audit = json.loads(paths["report"].read_text(encoding="utf-8"))["result_audit"]
    assert audit.get("applied_result_audit_reviews", []) == []
    assert any(item.get("task_id") == task["task_id"] for item in audit["findings"])


def test_applied_result_history_rejects_duplicate_task_snapshots(tmp_path):
    review = {"task_id": "duplicate", "outcome": "legitimate_non_footnote"}
    task = {"task_id": "duplicate"}
    reviews, tasks, errors = validate_applied_result_audit_reviews(
        tmp_path, [review], [task, task]
    )
    assert reviews == []
    assert tasks == []
    assert errors == ["applied result audit task snapshots must have unique task IDs"]


def test_prepare_does_not_fold_duplicate_historical_task_snapshots(tmp_path):
    _, _, tasks = _prepare_review_case(tmp_path)
    task = next(item for item in tasks if isinstance(item.get("source_address"), dict))
    review = {
        "task_id": task["task_id"],
        "evidence_sha256": task["evidence_sha256"],
        "outcome": "legitimate_non_footnote",
        "reason": "The page image confirms this is not a footnote.",
        "evidence_pages": list(task.get("pages") or []),
    }
    (tmp_path / "footnote_result_audit.json").write_text(json.dumps({
        "schema_version": 4,
        "source_sha256": markdown_inventory(tmp_path / "ocr_markdown"),
        "target_sha256": markdown_inventory(tmp_path / "footnote_normalized"),
        "findings": [task],
        "applied_result_audit_reviews": [review],
        "applied_result_audit_review_tasks": [task, task],
    }), encoding="utf-8")

    paths = prepare_footnote_subagent(tmp_path, book_title="Freshness Review")
    audit = json.loads(paths["report"].read_text(encoding="utf-8"))["result_audit"]
    assert audit.get("applied_result_audit_reviews", []) == []
    assert any(item.get("task_id") == task["task_id"] for item in audit["findings"])


def test_applied_result_exception_is_revalidated_when_normalized_target_changes(tmp_path):
    _, _, tasks = _prepare_review_case(tmp_path)
    task = dict(next(item for item in tasks if isinstance(item.get("source_address"), dict)))
    task["evidence_origin"] = "normalized_target"
    task["code"] = "normalized_note_truncated"
    task["file"] = "chapter_1.md"
    target_path = tmp_path / "footnote_normalized" / "chapter_1.md"
    target_path.parent.mkdir()
    target_path.write_text("[^17]: A source note remains open (\n", encoding="utf-8")
    task["evidence_target_sha256"] = sha256_file(target_path)
    review = {
        "task_id": task["task_id"], "evidence_sha256": task["evidence_sha256"],
        "outcome": "truncated_source_exception",
        "reason": "The page image confirms the printed note ends here.",
        "evidence_pages": list(task["pages"]),
    }
    source_inventory = markdown_inventory(tmp_path / "ocr_markdown")
    (tmp_path / "footnote_result_audit.json").write_text(json.dumps({
        "schema_version": 4, "source_sha256": source_inventory,
        "target_sha256": markdown_inventory(tmp_path / "footnote_normalized"),
        "findings": [task], "applied_result_audit_reviews": [review],
        "applied_result_audit_review_tasks": [task],
    }), encoding="utf-8")

    paths = prepare_footnote_subagent(tmp_path, book_title="Freshness Review")
    second = json.loads(paths["report"].read_text(encoding="utf-8"))["result_audit"]
    assert second["applied_result_audit_reviews"] == [review]
    target_path.write_text("[^17]: This note is now complete.\n", encoding="utf-8")
    paths = prepare_footnote_subagent(tmp_path, book_title="Freshness Review")
    third = json.loads(paths["report"].read_text(encoding="utf-8"))["result_audit"]
    assert third.get("applied_result_audit_reviews", []) == []
    assert markdown_inventory(tmp_path / "ocr_markdown") == source_inventory


def test_result_audit_rejects_pdf_change_with_saved_real_images(tmp_path):
    _, report, _ = _prepare_review_case(tmp_path)
    pdf_path = tmp_path / "input_original.pdf"
    image_path = tmp_path / "ocr_review_images" / "page_001.png"
    image_manifest = tmp_path / "ocr_review_images.json"
    saved_image = image_path.read_bytes()
    saved_manifest = image_manifest.read_bytes()
    saved_task = report["result_audit"]["findings"][0]

    changed = fitz.open(pdf_path)
    changed[0].insert_text((40, 50), "current source changed")
    changed_path = tmp_path / "changed.pdf"
    changed.save(changed_path)
    changed.close()
    changed_path.replace(pdf_path)

    assert image_path.read_bytes() == saved_image
    assert image_manifest.read_bytes() == saved_manifest
    result = validate_footnote_decisions(tmp_path)
    assert result["valid"] is False
    assert any(
        "stale for the current source PDF" in error
        for error in result["errors"]
    ), result["errors"]
    assert saved_task["visual_image_manifest_sha256"] == sha256_file(image_manifest)


@pytest.mark.parametrize("evidence", ["sidecar", "image"])
def test_result_audit_review_rejects_changed_exact_evidence(tmp_path, evidence):
    _prepare_review_case(tmp_path)
    if evidence == "sidecar":
        path = tmp_path / "pages" / "page_001.ocr.json"
    else:
        path = tmp_path / "ocr_review_images" / "page_001.png"
    path.write_bytes(path.read_bytes() + b"tampered")

    result = validate_footnote_decisions(tmp_path)
    assert result["valid"] is False
    assert any(
        "sidecar" in error.lower() or "image" in error.lower()
        for error in result["errors"]
    ), result["errors"]


@pytest.mark.parametrize("changed_tree", ["source", "target"])
def test_current_apply_receipt_rejects_changed_markdown_inventory(tmp_path, changed_tree):
    _validate_ready_case(tmp_path)
    applied = apply_footnote_normalization(tmp_path)
    assert applied["valid"] is True, applied.get("errors")
    assert footnote_normalization_status(tmp_path)["current"] is True

    if changed_tree == "source":
        path = tmp_path / "ocr_markdown" / "chapter_1.md"
    else:
        path = tmp_path / "footnote_normalized" / "chapter_1.md"
    path.write_bytes(path.read_bytes() + b"\nchanged after apply\n")

    status = footnote_normalization_status(tmp_path)
    assert status["current"] is False
    assert any("result_audit" in item["code"] or "source" in item["code"] or "target" in item["code"] for item in status["failures"])


def test_current_apply_receipt_rejects_older_result_audit_schema(tmp_path):
    _validate_ready_case(tmp_path)
    applied = apply_footnote_normalization(tmp_path)
    assert applied["valid"] is True, applied.get("errors")

    audit_path = tmp_path / "footnote_result_audit.json"
    audit = json.loads(audit_path.read_text(encoding="utf-8"))
    audit["schema_version"] = 1
    audit_path.write_text(json.dumps(audit), encoding="utf-8")
    checkpoint_path = tmp_path / "footnote_normalization.json"
    checkpoint = json.loads(checkpoint_path.read_text(encoding="utf-8"))
    checkpoint["result_audit_sha256"] = sha256_file(audit_path)
    checkpoint_path.write_text(json.dumps(checkpoint), encoding="utf-8")

    status = footnote_normalization_status(tmp_path)
    assert status["current"] is False
    assert any(item["code"] == "result_audit_failed" for item in status["failures"])


@pytest.mark.parametrize("changed_artifact", ["source", "candidate"])
def test_mid_apply_evidence_change_cannot_commit_success_receipt(
    tmp_path, monkeypatch, changed_artifact
):
    _validate_ready_case(tmp_path)
    import pdf2epub.refine.footnote_apply as apply_module

    source_path = tmp_path / "ocr_markdown" / "chapter_1.md"
    candidates_path = tmp_path / "footnote_candidates.json"
    original_loader = apply_module.load_footnote_apply_inputs
    calls = 0

    def changing_loader(output_dir, config, **kwargs):
        nonlocal calls
        inputs = original_loader(output_dir, config, **kwargs)
        calls += 1
        if calls == 2:
            path = source_path if changed_artifact == "source" else candidates_path
            path.write_bytes(path.read_bytes() + b"\nchanged during apply\n")
        return inputs

    monkeypatch.setattr(apply_module, "load_footnote_apply_inputs", changing_loader)
    result = apply_footnote_normalization(tmp_path)

    assert result["valid"] is False
    assert "changed during apply" in " ".join(result["errors"]).lower()
    receipt = json.loads(
        (tmp_path / "footnote_normalization.json").read_text(encoding="utf-8")
    )
    assert receipt["valid"] is False
    assert footnote_normalization_status(tmp_path)["current"] is False


def test_result_audit_reviews_allow_previous_validated_version_snapshot_only_when_opted_in(tmp_path):
    _, _, tasks = _prepare_review_case(tmp_path)
    task = dict(next(item for item in tasks if isinstance(item.get("source_address"), dict)))
    task["evidence_origin"] = "normalized_target"
    task["code"] = "possible_body_note_boundary_contamination"
    task["file"] = "chapter_1.md"

    norm_dir = tmp_path / "footnote_normalized"
    norm_dir.mkdir(exist_ok=True)
    target_path = norm_dir / "chapter_1.md"
    old_text = "Old normalized text before reflow.\n"
    new_text = "Updated normalized text after reflow.\n"
    target_path.write_text(old_text, encoding="utf-8")
    old_sha = sha256_file(target_path)
    task["evidence_target_sha256"] = old_sha

    (tmp_path / "footnote_normalization.json").write_text(json.dumps({
        "valid": True, "status": "validated", "target_sha256": {target_path.name: old_sha},
    }), encoding="utf-8")
    prev_id = capture_last_good(tmp_path)
    assert prev_id
    prev_dir = tmp_path / VERSION_DIR / prev_id
    target_path.write_text(new_text, encoding="utf-8")
    (tmp_path / "footnote_normalization.json").write_text(
        json.dumps({"valid": True, "status": "validated", "previous_version_id": prev_id}),
        encoding="utf-8",
    )
    review = {
        "task_id": task["task_id"],
        "evidence_sha256": task["evidence_sha256"],
        "outcome": "legitimate_non_footnote",
        "reason": "Verified visually against the page image.",
        "evidence_pages": list(task["pages"]),
    }

    # Default stays strict (rejected when active normalized target changed)
    _, default_errors = validate_result_audit_reviews(tmp_path, [task], [review])
    assert any("normalized target changed" in err for err in default_errors)

    # Opt-in accepts the validated previous_version_id snapshot
    ok_reviews, ok_errors = validate_result_audit_reviews(
        tmp_path, [task], [review], allow_previous_version=True
    )
    assert ok_errors == []
    assert ok_reviews == [review]
    h_reviews, h_tasks, h_errors = validate_applied_result_audit_reviews(
        tmp_path, [review], [task], current_tasks=[task], allow_previous_version=True
    )
    assert h_errors == []
    assert h_reviews == [review]
    assert h_tasks == [task]

    # Without a validated previous receipt, opt-in still rejects
    (prev_dir / "receipt.json").write_text(
        json.dumps({"valid": False, "status": "failed"}), encoding="utf-8"
    )
    _, bad_errors = validate_result_audit_reviews(
        tmp_path, [task], [review], allow_previous_version=True
    )
    assert any("normalized target changed" in err for err in bad_errors)


def _apply_reflow(root, report, task, round_number):
    target = root / "footnote_normalized" / "chapter_1.md"
    original = sha256_file(target)
    previous = capture_last_good(root)
    assert previous
    task.update(evidence_origin="normalized_target", file=target.name,
                evidence_target_sha256=original, code="possible_body_note_boundary_contamination")
    audit = report["result_audit"]
    audit["findings"] = [row for row in audit["findings"] if row["task_id"] != task["task_id"]]
    audit["reviewed_candidate_tasks"] = [task]
    decisions = json.loads((root / "footnote_decisions.json").read_text(encoding="utf-8"))
    audit["applied_result_audit_review_tasks"] = [task]
    audit["applied_result_audit_reviews"] = [
        review for review in decisions["result_audit_reviews"] if review["task_id"] == task["task_id"]
    ]
    (root / "footnote_candidates.json").write_text(json.dumps(report), encoding="utf-8")
    source = root / "ocr_markdown" / target.name
    source.write_text(f"Reflow round {round_number}.\n\n" + source.read_text(encoding="utf-8"), encoding="utf-8")
    validation = validate_footnote_decisions(root)
    assert validation["valid"], validation["errors"]
    applied = apply_footnote_normalization(root)
    assert applied["valid"], applied.get("errors")
    assert sha256_file(target) != original
    status = footnote_normalization_status(root)
    assert status["current"] is True, status["failures"]
    saved = json.loads((root / "footnote_result_audit.json").read_text(encoding="utf-8"))
    snapshot = next(row for row in saved["reviewed_candidate_tasks"] if row.get("task_id") == task["task_id"])
    assert snapshot["evidence_target_sha256"] == original
    for field in ("applied_result_audit_review_tasks", "applied_result_audit_reviews"):
        assert all(row.get("task_id") != task["task_id"] for row in saved[field])
    version = root / VERSION_DIR / previous
    assert _version_id(json.loads((version / "receipt.json").read_text(encoding="utf-8"))) == previous
    return version


@pytest.mark.parametrize("tamper", ["active", "snapshot", "receipt"])
def test_reflow_status_checks_original_target_and_live_output(tmp_path, tamper):
    _, report, tasks = _validate_ready_case(tmp_path)
    assert apply_footnote_normalization(tmp_path)["valid"]
    task = next(item for item in tasks if isinstance(item.get("source_address"), dict))
    version = _apply_reflow(tmp_path, report, task, 1)
    if tamper == "receipt":
        path = version / "receipt.json"
        receipt = json.loads(path.read_text(encoding="utf-8"))
        receipt["moved_count"] += 1  # Still validated, with unchanged target hashes.
        path.write_text(json.dumps(receipt), encoding="utf-8")
    else:
        directory = version / "files" if tamper == "snapshot" else tmp_path / "footnote_normalized"
        (directory / task["file"]).write_text("Tampered.\n", encoding="utf-8")
    status = footnote_normalization_status(tmp_path)
    assert status["current"] is False
    expected = "normalized_output_changed" if tamper == "active" else "result_audit_review_stale"
    assert expected in {error["code"] for error in status["failures"]}


def test_two_reflows_preserve_verified_ancestry(tmp_path):
    _, report, tasks = _validate_ready_case(tmp_path)
    assert apply_footnote_normalization(tmp_path)["valid"]
    task = next(item for item in tasks if isinstance(item.get("source_address"), dict))
    first = _apply_reflow(tmp_path, report, task, 1)
    hashes = markdown_inventory(first / "files")
    second = _apply_reflow(tmp_path, report, task, 2)
    active = tmp_path / "footnote_normalized"
    assert resolve_audit_target_dir(tmp_path, hashes) == active
    assert resolve_audit_target_dir(tmp_path, hashes, allow_previous_version=True) == first / "files"
    assert resolve_audit_target_dir(
        tmp_path, {"other.md": "x"}, file_name=task["file"],
        expected_file_sha256=hashes[task["file"]], allow_previous_version=True,
    ) == active
    path = second / "receipt.json"
    receipt = json.loads(path.read_text(encoding="utf-8"))
    assert receipt["previous_version_id"] == first.name
    receipt["previous_version_id"] = second.name
    path.write_text(json.dumps(receipt), encoding="utf-8")
    assert resolve_audit_target_dir(tmp_path, hashes, allow_previous_version=True) == active
    assert footnote_normalization_status(tmp_path)["current"] is False


def test_reprepare_retires_old_target_review_after_reflow(tmp_path):
    _, report, tasks = _validate_ready_case(tmp_path)
    assert apply_footnote_normalization(tmp_path)["valid"]
    task = next(item for item in tasks if isinstance(item.get("source_address"), dict))
    decisions_path = tmp_path / "footnote_decisions.json"
    decisions = json.loads(decisions_path.read_text(encoding="utf-8"))
    review = next(row for row in decisions["result_audit_reviews"] if row["task_id"] == task["task_id"])
    # This baseline-only task is not regenerated from the raw sidecar.
    task["task_id"] = review["task_id"] = "prior-target-only"
    decisions_path.write_text(json.dumps(decisions), encoding="utf-8")
    _apply_reflow(tmp_path, report, task, 1)
    prepare_footnote_subagent(tmp_path, book_title="Freshness Review")
    saved = json.loads(decisions_path.read_text(encoding="utf-8"))
    assert task["task_id"] not in {row["task_id"] for row in saved["result_audit_reviews"]}
