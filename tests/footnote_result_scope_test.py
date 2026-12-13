from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping

from pdf2epub import ocr_correction
from pdf2epub.refine.footnote_result_audit import audit_footnote_result
from pdf2epub.refine.footnote_result_review import validate_result_audit_reviews


def _audit(source_texts: dict[str, str], records: list[dict] | None = None) -> dict:
    return audit_footnote_result(source_texts, records=records or [])


def _findings(report: Mapping, code: str) -> list[dict]:
    return [finding for finding in report["findings"] if finding["code"] == code]


def test_numbering_gap_is_reported_within_single_file_chapter_scope():
    report = _audit(
        {"chapter-1.md": "[^1]: First note.\n\n[^3]: Third note.\n"},
        [
            {
                "name": "chapter-1.md",
                "start_page": 1,
                "end_page": 4,
                "chapter_id": "toc-unit:chapter-1",
                "part_index": 1,
                "part_count": 1,
            }
        ],
    )

    gaps = _findings(report, "scoped_numbering_gap")
    assert len(gaps) == 1
    assert gaps[0]["neighbor_keys"] == [1, 3]
    assert gaps[0]["neighbor_files"] == ["chapter-1.md", "chapter-1.md"]
    assert gaps[0]["key"] == "2"


def test_numbering_gap_is_reported_across_parts_of_one_chapter():
    report = _audit(
        {
            "chapter-1.part1.md": "[^1]: First note.\n",
            "chapter-1.part2.md": "[^3]: Third note.\n",
        },
        [
            {
                "name": "chapter-1.part1.md",
                "start_page": 1,
                "end_page": 2,
                "chapter_id": "toc-unit:chapter-1",
                "part_index": 1,
                "part_count": 2,
            },
            {
                "name": "chapter-1.part2.md",
                "start_page": 3,
                "end_page": 4,
                "chapter_id": "toc-unit:chapter-1",
                "part_index": 2,
                "part_count": 2,
            },
        ],
    )

    gaps = _findings(report, "scoped_numbering_gap")
    assert len(gaps) == 1
    assert gaps[0]["neighbor_files"] == [
        "chapter-1.part1.md",
        "chapter-1.part2.md",
    ]


def test_numbering_resets_in_separate_chapters_are_not_merged():
    report = _audit(
        {
            "chapter-a.md": "[^1]: First note.\n",
            "chapter-b.md": "[^3]: Third note.\n",
        },
        [
            {
                "name": "chapter-a.md",
                "start_page": 1,
                "end_page": 2,
                "chapter_id": "toc-unit:chapter-a",
                "part_index": 1,
                "part_count": 1,
            },
            {
                "name": "chapter-b.md",
                "start_page": 3,
                "end_page": 4,
                "chapter_id": "toc-unit:chapter-b",
                "part_index": 1,
                "part_count": 1,
            },
        ],
    )

    assert _findings(report, "scoped_numbering_gap") == []


def test_physical_page_ranges_bound_gap_evidence_after_numbering_reset():
    report = _audit(
        {
            "page-5.md": "[^1]: First note on page five.\n[^3]: Third note on page five.\n",
            "page-6.md": "[^1]: First note on page six.\n[^3]: Third note on page six.\n",
        },
        [
            {
                "name": "page-5.md",
                "start_page": 5,
                "end_page": 5,
                "chapter_id": "toc-unit:chapter-1",
                "part_index": 1,
                "part_count": 2,
            },
            {
                "name": "page-6.md",
                "start_page": 6,
                "end_page": 6,
                "chapter_id": "toc-unit:chapter-1",
                "part_index": 2,
                "part_count": 2,
            },
        ],
    )

    gaps = _findings(report, "scoped_numbering_gap")
    assert len(gaps) == 2
    assert {tuple(finding["neighbor_files"]) for finding in gaps} == {
        ("page-5.md", "page-5.md"),
        ("page-6.md", "page-6.md"),
    }


def test_within_file_reset_without_line_page_evidence_is_reviewed_as_uncertain():
    report = _audit(
        {
            "chapter-1.md": (
                "[^4]: Earlier note in this chapter.\n"
                "[^1]: Later note with a lower number.\n"
            )
        },
        [
            {
                "name": "chapter-1.md",
                "start_page": 1,
                "end_page": 2,
                "chapter_id": "toc-unit:chapter-1",
                "part_index": 1,
                "part_count": 1,
            }
        ],
    )

    reset_reviews = _findings(report, "scoped_numbering_reset_uncertain")
    assert len(reset_reviews) == 1
    assert reset_reviews[0]["file"] == "chapter-1.md"
    assert reset_reviews[0].get("key") is None
    assert "reset" in reset_reviews[0]["detail"].lower()
    assert "no exact page or section boundary" in reset_reviews[0]["detail"].lower()
    assert "no missing key is inferred" in reset_reviews[0]["detail"].lower()


def test_short_ibid_and_ebd_footnotes_are_not_flagged_as_truncated():
    report = _audit(
        {"chapter.md": "[^1]: Ibid.\n\n[^2]: Ebd.\n"},
        [{"name": "chapter.md", "chapter_id": "toc-unit:chapter"}],
    )

    assert report["valid"] is True
    assert _findings(report, "normalized_note_truncated") == []
    assert _findings(report, "suspected_numbered_note_definition") == []


def test_inline_code_and_html_code_blocks_hide_numeric_note_markers():
    report = _audit(
        {
            "chapter.md": (
                "Example `[17] footnote` and `<sup>8</sup>` are code.\n\n"
                "<pre>\n[19] footnote\n<sup>20</sup>\n</pre>\n\n"
                "<code>[21] footnote</code>\n"
            )
        }
    )

    assert report["valid"] is True
    assert report["findings"] == []


def test_edition_year_and_equation_superscripts_are_not_note_candidates():
    report = _audit(
        {
            "chapter.md": (
                "Edition 1991<sup>2</sup>1994.\n"
                "x<sup>2</sup> + y<sup>2</sup> = z<sup>2</sup>.\n"
            )
        }
    )

    assert report["valid"] is True
    assert _findings(report, "unexplained_numeric_superscript") == []


def test_unexplained_inline_numeric_superscript_requires_review():
    report = _audit({"chapter.md": "The word<sup>3</sup> continues here.\n"})

    findings = _findings(report, "unexplained_numeric_superscript")
    assert len(findings) == 1
    assert findings[0]["file"] == "chapter.md"
    assert findings[0]["key"] == "3"


def test_marker_findings_on_one_line_have_distinct_task_ids():
    report = _audit(
        {"chapter.md": "Two orphan markers: <sup>4</sup> and <sup>5</sup>.\n"}
    )

    findings = _findings(report, "unexplained_numeric_superscript")
    assert {finding["key"] for finding in findings} == {"4", "5"}
    assert len({finding["task_id"] for finding in findings}) == len(findings)


def test_repeated_orphan_marker_occurrences_have_distinct_task_ids():
    report = _audit(
        {"chapter.md": "Repeated orphan markers: <sup>4</sup> and <sup>4</sup>.\n"}
    )

    findings = _findings(report, "unexplained_numeric_superscript")
    assert len(findings) == 2
    assert {finding["key"] for finding in findings} == {"4"}
    assert len({finding["task_id"] for finding in findings}) == 2


def test_markdown_definitions_keep_indented_continuation_blocks_together():
    report = _audit(
        {
            "chapter.md": (
                "[^1]: Ibid.\n"
                "    A short continuation belongs to this note.\n\n"
                "[^2]: Ebd.\n"
            )
        },
        [{"name": "chapter.md", "chapter_id": "toc-unit:chapter"}],
    )

    assert report["valid"] is True
    assert report["findings"] == []


def test_sequence_15_18_17_reports_one_gap_and_one_uncertain_reset_without_scanning_note_body():
    report = _audit(
        {
            "chapter.md": (
                "Body cites <sup>16</sup> and <sup>17</sup>.\n\n"
                "[^15]: Fifteenth note.\n\n"
                "[^18]: Eighteenth note quotes a marker <sup>17</sup>.\n\n"
                "[^17]: Seventeenth note after an unproven decrease.\n"
            ),
        },
        [{
            "name": "chapter.md", "start_page": 4, "end_page": 4,
            "chapter_id": "toc-unit:chapter", "part_index": 1, "part_count": 1,
        }],
    )

    gaps = _findings(report, "scoped_numbering_gap")
    resets = _findings(report, "scoped_numbering_reset_uncertain")
    assert len(gaps) == 1
    assert gaps[0]["neighbor_keys"] == [15, 18]
    assert gaps[0]["missing_keys"] == [16, 17]
    assert [item["key"] for item in gaps[0]["body_reference_occurrences"]] == ["16", "17"]
    assert len(resets) == 1
    assert resets[0]["neighbor_keys"] == [18, 17]
    # The same-numbered superscript inside a note definition is not a body
    # reference occurrence and cannot create another gap/reset finding.
    assert len(gaps) + len(resets) == 2


def test_page_bounded_numbering_reset_is_legal_after_a_gap():
    report = _audit(
        {
            "part-1.md": "[^15]: Fifteenth note.\n[^18]: Eighteenth note.\n",
            "part-2.md": "[^1]: A new page sequence begins.\n",
        },
        [
            {
                "name": "part-1.md", "start_page": 5, "end_page": 5,
                "chapter_id": "toc-unit:chapter", "part_index": 1, "part_count": 2,
            },
            {
                "name": "part-2.md", "start_page": 6, "end_page": 6,
                "chapter_id": "toc-unit:chapter", "part_index": 2, "part_count": 2,
            },
        ],
    )

    gaps = _findings(report, "scoped_numbering_gap")
    assert len(gaps) == 1
    assert gaps[0]["neighbor_keys"] == [15, 18]
    assert _findings(report, "scoped_numbering_reset_uncertain") == []


def test_target_segments_decode_scoped_keys_and_do_not_mask_post_reset_gaps():
    records = [
        {"name": "p1.md", "start_page": 1, "end_page": 2, "chapter_id": "ch1", "part_index": 1, "part_count": 2},
        {"name": "p2.md", "start_page": 3, "end_page": 4, "chapter_id": "ch1", "part_index": 2, "part_count": 2},
    ]
    source_texts = {
        "p1.md": "[^1]: Note 1.\n\n[^3]: Note 3.\n",
        "p2.md": "[^1]: Sec2 Note 1.\n\n[^3]: Sec2 Note 3.\n",
    }
    target_texts = {
        "p1.md": "[^1]: Note 1.\n\n[^fnm-number-2-o2]: Note 2.\n\n[^3]: Note 3.\n",
        "p2.md": "[^1]: Sec2 Note 1.\n\n[^3]: Sec2 Note 3.\n",
    }
    report = audit_footnote_result(source_texts, records=records, target_texts=target_texts)
    gaps = _findings(report, "scoped_numbering_gap")
    assert len(gaps) == 1
    assert gaps[0]["file"] == "p2.md"
    assert gaps[0]["missing_keys"] == [2]
    assert gaps[0]["evidence_origin"] == "source_markdown"


def test_confirmed_footnote_suppresses_uncertain_reset_by_task_or_source_task():
    source_texts = {"ch.md": "[^4]: Fourth.\n\n[^1]: Reset to first.\n"}
    records = [{"name": "ch.md", "start_page": 1, "end_page": 2, "chapter_id": "ch1", "part_index": 1, "part_count": 1}]
    initial = audit_footnote_result(source_texts, records=records)
    reset = _findings(initial, "scoped_numbering_reset_uncertain")[0]
    assert reset["evidence_origin"] == "source_markdown"

    suppressed_direct = audit_footnote_result(
        source_texts,
        records=records,
        current_exceptions=[{
            "task_id": reset["task_id"],
            "evidence_sha256": reset["evidence_sha256"],
            "outcome": "confirmed_footnote",
        }],
    )
    assert _findings(suppressed_direct, "scoped_numbering_reset_uncertain") == []

    suppressed_mapped = audit_footnote_result(
        source_texts,
        records=records,
        current_exceptions=[{
            "task_id": "fra-sidecar",
            "evidence_sha256": "sidecar-hash",
            "source_task_id": reset["task_id"],
            "source_evidence_sha256": reset["evidence_sha256"],
            "outcome": "confirmed_footnote",
        }],
    )
    assert _findings(suppressed_mapped, "scoped_numbering_reset_uncertain") == []


def test_target_segments_cover_consolidated_multipart_chapter_definitions():
    records = [
        {"name": "p1.md", "start_page": 1, "end_page": 2, "chapter_id": "ch1", "part_index": 1, "part_count": 3},
        {"name": "p2.md", "start_page": 3, "end_page": 4, "chapter_id": "ch1", "part_index": 2, "part_count": 3},
        {"name": "p3.md", "start_page": 5, "end_page": 6, "chapter_id": "ch1", "part_index": 3, "part_count": 3},
    ]
    source_texts = {
        "p1.md": "[^1]: Note 1.\n",
        "p2.md": "[^3]: Note 3.\n",
        "p3.md": "Body ends here.\n",
    }
    target_texts = {
        "p1.md": "Body part 1.\n",
        "p2.md": "Body part 2.\n",
        "p3.md": "Body ends here.\n\n[^1]: Note 1.\n\n[^2]: Note 2.\n\n[^3]: Note 3.\n",
    }
    report = audit_footnote_result(source_texts, records=records, target_texts=target_texts)
    assert _findings(report, "scoped_numbering_gap") == []


def test_long_scoped_numbering_gap_validates_with_legitimate_non_footnote(tmp_path, monkeypatch):
    source_text = "[^42]: Rosenkranz: Hegels Leben.\n\n[^140]: .\n"
    source_path = tmp_path / "ocr_markdown" / "chapter_8.3.md"
    source_path.parent.mkdir(parents=True)
    source_path.write_text(source_text, encoding="utf-8")
    source_hash = hashlib.sha256(source_path.read_bytes()).hexdigest()

    image_path = tmp_path / "ocr_review_images" / "page_040.png"
    image_path.parent.mkdir()
    image_path.write_bytes(b"synthetic page 40 image")
    image_hash = hashlib.sha256(image_path.read_bytes()).hexdigest()
    image_manifest = tmp_path / "ocr_review_images.json"
    image_manifest.write_text(json.dumps({"source_sha256": "pdf-hash"}), encoding="utf-8")
    image_manifest_hash = hashlib.sha256(image_manifest.read_bytes()).hexdigest()
    monkeypatch.setattr(ocr_correction, "review_images_are_current", lambda _root: True)

    records = [{
        "name": "chapter_8.3.md",
        "start_page": 38,
        "end_page": 40,
        "chapter_id": "toc-unit:chapter_8.3",
        "part_index": 1,
        "part_count": 1,
    }]
    initial = audit_footnote_result({"chapter_8.3.md": source_text}, records=records)
    gap = _findings(initial, "scoped_numbering_gap")[0]
    assert len(gap["evidence_excerpt"]) == 280

    task = {
        **gap,
        "evidence_file_sha256": source_hash,
        "context_status": "exact_adjacent_note_pages_resolved",
        "pages": [40],
        "visual_files": {"40": {"path": "ocr_review_images/page_040.png", "sha256": image_hash}},
        "visual_image_manifest_sha256": image_manifest_hash,
        "source_pdf_sha256": "pdf-hash",
    }
    review = {
        "task_id": task["task_id"],
        "evidence_sha256": task["evidence_sha256"],
        "outcome": "legitimate_non_footnote",
        "reason": "Page 40 scan shows 140. is a wrapped page reference inside note 42, not note 140.",
        "evidence_pages": [40],
    }

    normalized, errors = validate_result_audit_reviews(tmp_path, [task], [review])
    assert errors == []
    assert len(normalized) == 1
    assert normalized[0]["outcome"] == "legitimate_non_footnote"

    suppressed = audit_footnote_result(
        {"chapter_8.3.md": source_text},
        records=records,
        current_exceptions=normalized,
    )
    assert _findings(suppressed, "scoped_numbering_gap") == []

    tampered_task = {**task, "missing_keys": task["missing_keys"][:-1]}
    rejected, tampered_errors = validate_result_audit_reviews(tmp_path, [tampered_task], [review])
    assert rejected == []
    assert any("no longer identifies its exact Markdown block" in error for error in tampered_errors)

    unmapped_task = {
        **task,
        "pages": [],
        "visual_files": {},
        "context_status": "adjacent_note_page_mapping_unavailable",
    }
    unmapped_review = {**review, "evidence_pages": []}
    rejected_unmapped, unmapped_errors = validate_result_audit_reviews(
        tmp_path, [unmapped_task], [unmapped_review]
    )
    assert rejected_unmapped == []
    assert any("exact current page sidecar address" in error for error in unmapped_errors)


def test_resolved_blocks_override_and_interior_split_defs_prevent_false_gaps():
    block_35 = "[^35]: Note 35."
    block_86 = "[^86]: OCR misread 36 as 86."
    block_37 = "[^37]: Note 37."
    block_38 = "[^38]: Schelling. Bd 1. 186—\n\n[^196]: ."
    block_39 = "[^39]: Note 39."
    source_doc = (
        "Body [^35] [^36] [^37] [^38] [^39].\n\n"
        f"{block_35}\n\n{block_86}\n\n{block_37}\n\n{block_38}\n\n{block_39}\n"
    )
    target_doc = (
        "Body [^35] [^36] [^37] [^38] [^39].\n\n"
        "[^35]: Note 35.\n\n[^36]: OCR misread 36 as 86.\n\n[^37]: Note 37.\n\n"
        "[^38]: Schelling. Bd 1. 186— [^196]: .\n\n[^39]: Note 39.\n"
    )
    records = [{
        "name": "ch1.md",
        "start_page": 1,
        "end_page": 4,
        "chapter_id": "ch1",
        "part_index": 1,
        "part_count": 1,
    }]

    def _span(text: str) -> list[int]:
        start = source_doc.index(text)
        return [start, start + len(text)]

    resolved_blocks = [
        {"file": "ch1.md", "role": "footnote_start", "key": "35", "output_key": "35", "span": _span(block_35)},
        {"file": "ch1.md", "role": "footnote_start", "key": "36", "output_key": "36", "span": _span(block_86)},
        {"file": "ch1.md", "role": "footnote_start", "key": "37", "output_key": "37", "span": _span(block_37)},
        {"file": "ch1.md", "role": "footnote_start", "key": "38", "output_key": "38", "span": _span(block_38)},
        {"file": "ch1.md", "role": "footnote_start", "key": "39", "output_key": "39", "span": _span(block_39)},
    ]

    report = audit_footnote_result(
        {"ch1.md": source_doc},
        records=records,
        target_texts={"ch1.md": target_doc},
        resolved_blocks=resolved_blocks,
    )
    assert _findings(report, "scoped_numbering_gap") == []
    assert _findings(report, "scoped_numbering_reset_uncertain") == []

    # Control: an unclaimed gap in source definitions still triggers scoped_numbering_gap.
    unclaimed_report = audit_footnote_result(
        {"ch1.md": "[^1]: Note 1.\n\n[^3]: Note 3.\n"},
        records=records,
        target_texts={"ch1.md": "[^1]: Note 1.\n\n[^3]: Note 3.\n"},
        resolved_blocks=[],
    )
    unclaimed_gaps = _findings(unclaimed_report, "scoped_numbering_gap")
    assert len(unclaimed_gaps) == 1
    assert unclaimed_gaps[0]["missing_keys"] == [2]
