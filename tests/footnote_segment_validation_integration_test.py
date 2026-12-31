from __future__ import annotations

import json
import re
import runpy
from pathlib import Path

import pytest

from pdf2epub.refine.footnote_apply import apply_footnote_normalization
from pdf2epub.refine.footnote_prepare import prepare_footnote_candidates
from pdf2epub.refine.footnote_validation import validate_footnote_decisions


@pytest.mark.parametrize(
    ("marker_markup", "normalized_marker"),
    [("<sup>17</sup>", "[^17]"), ("<sup>17)</sup>", "[^17])")],
)
def test_long_mixed_block_segment_validates_and_applies_through_public_entry(
    tmp_path, monkeypatch, marker_markup, normalized_marker
):
    helper = runpy.run_path(str(Path(__file__).with_name("footnote_result_recovery_test.py")))
    helper["_write_recovery_book"](tmp_path, monkeypatch)
    body = "Body prose remains ordinary. " * 12
    note = "17. A long footnote definition recovered from the page image."
    block_text = body + note

    source_path = tmp_path / "ocr_markdown" / "chapter_1.md"
    source_path.write_text(
        "The source calls it " + marker_markup + ".\n\n" + block_text + "\n",
        encoding="utf-8",
    )
    sidecar_path = tmp_path / "pages" / "page_001.ocr.json"
    sidecar = json.loads(sidecar_path.read_text(encoding="utf-8"))
    sidecar["blocks"] = [{
        "order": 0,
        "label": "Footnote",
        "bbox": [80, 820, 920, 870],
        "text": block_text,
    }]
    sidecar_path.write_text(json.dumps(sidecar), encoding="utf-8")

    report = prepare_footnote_candidates(tmp_path)
    candidate = report["pages"][0]["candidates"][0]
    assert len(candidate["text"]) == 240
    assert "17. A long footnote" not in candidate["text"]

    (tmp_path / "footnote_decisions.json").write_text(json.dumps({
        "schema_version": report["schema_version"],
        "decisions": [{
            "page": 1,
            "source": "primary",
            "block": 0,
            "role": "body",
            "override": True,
            "segments": [
                {"text": body, "role": "body"},
                {"text": note, "role": "footnote_start", "key": "17"},
            ],
        }],
    }), encoding="utf-8")

    validation = validate_footnote_decisions(tmp_path)
    assert validation["valid"] is True, validation.get("errors")
    applied = apply_footnote_normalization(tmp_path)
    assert applied["valid"] is True, applied.get("errors")
    normalized = (tmp_path / "footnote_normalized" / "chapter_1.md").read_text(encoding="utf-8")
    assert body.rstrip() in normalized
    assert "The source calls it " + normalized_marker + "." in normalized
    assert "[^17]: A long footnote definition recovered from the page image." in normalized


def test_long_multi_note_mixed_block_segments_validate_and_apply_in_order(tmp_path, monkeypatch):
    helper = runpy.run_path(str(Path(__file__).with_name("footnote_result_recovery_test.py")))
    helper["_write_recovery_book"](tmp_path, monkeypatch)
    body_before = "Body paragraph before note 17. " * 10
    note17 = "17. First note definition from the page image."
    body_between = "Body paragraph between both note definitions. " * 3
    note18 = "18. Second note definition from the page image."
    block_text = body_before + note17 + body_between + note18

    source_path = tmp_path / "ocr_markdown" / "chapter_1.md"
    source_path.write_text(
        "First reference <sup>17</sup>; second reference <sup>18</sup>.\n\n"
        + block_text + "\n",
        encoding="utf-8",
    )
    sidecar_path = tmp_path / "pages" / "page_001.ocr.json"
    sidecar = json.loads(sidecar_path.read_text(encoding="utf-8"))
    sidecar["blocks"] = [{
        "order": 0,
        "label": "Footnote",
        "bbox": [80, 820, 920, 870],
        "text": block_text,
    }]
    sidecar_path.write_text(json.dumps(sidecar), encoding="utf-8")

    report = prepare_footnote_candidates(tmp_path)
    candidate = report["pages"][0]["candidates"][0]
    assert len(candidate["text"]) == 240
    assert "17. First note" not in candidate["text"]
    (tmp_path / "footnote_decisions.json").write_text(json.dumps({
        "schema_version": report["schema_version"],
        "decisions": [{
            "page": 1,
            "source": "primary",
            "block": 0,
            "role": "body",
            "override": True,
            "segments": [
                {"text": body_before, "role": "body"},
                {"text": note17, "role": "footnote_start", "key": "17"},
                {"text": body_between, "role": "body"},
                {"text": note18, "role": "footnote_start", "key": "18"},
            ],
        }],
    }), encoding="utf-8")

    validation = validate_footnote_decisions(tmp_path)
    assert validation["valid"] is True, validation.get("errors")
    applied = apply_footnote_normalization(tmp_path)
    assert applied["valid"] is True, applied.get("errors")
    normalized = (tmp_path / "footnote_normalized" / "chapter_1.md").read_text(encoding="utf-8")
    assert body_before.rstrip() in normalized
    assert body_between.rstrip() in normalized
    assert "[^17]: First note definition from the page image." in normalized
    assert "[^18]: Second note definition from the page image." in normalized
    assert normalized.index(body_before.rstrip()) < normalized.index(body_between.rstrip())


def test_page_two_mixed_continuation_and_new_note_keep_keys_separate(tmp_path, monkeypatch):
    helper = runpy.run_path(str(Path(__file__).with_name("footnote_result_recovery_test.py")))
    helper["_write_recovery_book"](tmp_path, monkeypatch)
    progress_path = tmp_path / "ocr_markdown" / "tree_progress.json"
    progress = json.loads(progress_path.read_text(encoding="utf-8"))
    progress["units"][0]["page_range"] = [1, 2]
    progress_path.write_text(json.dumps(progress), encoding="utf-8")
    page1_note = "17. The opening note text continues from"
    page2_body = "Second-page body paragraph before the continuation. "
    continuation = "the previous page and ends here."
    page2_body_after = " Body after note 17 references <sup>18</sup>. "
    note18 = "18. New note 18 starts on the second page."
    mixed_page2 = page2_body + continuation + page2_body_after + note18
    source_path = tmp_path / "ocr_markdown" / "chapter_1.md"
    source_path.write_text(
        "First-page reference <sup>17</sup>.\n\n" + page1_note + "\n\n"
        + mixed_page2 + "\n",
        encoding="utf-8",
    )

    page1_path = tmp_path / "pages" / "page_001.ocr.json"
    page1 = json.loads(page1_path.read_text(encoding="utf-8"))
    page1["blocks"] = [{
        "order": 0, "label": "Footnote", "bbox": [80, 820, 920, 870], "text": page1_note,
    }]
    page1_path.write_text(json.dumps(page1), encoding="utf-8")
    page2_path = tmp_path / "pages" / "page_002.ocr.json"
    page2 = {
        "schema_version": 1,
        "page_number": 2,
        "backend": "synthetic",
        "page_box": [0, 0, 1000, 1000],
        "blocks": [{
            "order": 0, "label": "Footnote", "bbox": [80, 820, 920, 870], "text": mixed_page2,
        }],
    }
    page2_path.write_text(json.dumps(page2), encoding="utf-8")
    (tmp_path / "pages" / "page_002.md").write_text(mixed_page2 + "\n", encoding="utf-8")

    report = prepare_footnote_candidates(tmp_path)
    page1_candidate = next(candidate for row in report["pages"] if row["page"] == 1 for candidate in row["candidates"])
    page2_candidate = next(candidate for row in report["pages"] if row["page"] == 2 for candidate in row["candidates"])
    (tmp_path / "footnote_decisions.json").write_text(json.dumps({
        "schema_version": report["schema_version"],
        "decisions": [
            {"page": 1, "source": "primary", "block": page1_candidate["block"], "role": "footnote_start", "key": "17"},
            {
                "page": 2,
                "source": "primary",
                "block": page2_candidate["block"],
                "role": "body",
                "override": True,
                "segments": [
                    {"text": page2_body, "role": "body"},
                    {"text": continuation, "role": "footnote_continuation", "key": "17"},
                    {"text": " Body after note 17 references 18 .", "role": "body"},
                    {"text": note18, "role": "footnote_start", "key": "18"},
                ],
            },
        ],
    }), encoding="utf-8")

    validation = validate_footnote_decisions(tmp_path)
    assert validation["valid"] is True, validation.get("errors")
    applied = apply_footnote_normalization(tmp_path)
    assert applied["valid"] is True, applied.get("errors")
    normalized = (tmp_path / "footnote_normalized" / "chapter_1.md").read_text(encoding="utf-8")
    assert re.search(
        r"\[\^17\]: The opening note text continues from\s+the previous page and ends here\.",
        normalized,
    )
    assert "[^18]: New note 18 starts on the second page." in normalized
    assert "Second-page body paragraph before the continuation." in normalized
    assert re.search(r"Body after note 17 references\s*\[\^18\]\.", normalized)


def test_mixed_inline_html_block_segments_validate_and_apply(tmp_path, monkeypatch):
    from pdf2epub.refine.layout_evidence import text_from_block

    helper = runpy.run_path(str(Path(__file__).with_name("footnote_result_recovery_test.py")))
    helper["_write_recovery_book"](tmp_path, monkeypatch)

    body_seg_html = (
        "Der letzte Punkt betrifft die Beziehung von <i>Logik</i> und "
        "<i>Phänomenologie</i><sup>25</sup>. In"
    )
    note_seg_html = (
        "24 Vgl. beispielsweise I 97<sub>3</sub>/117: Das Ganze der Einheit bleibt gesetzt."
    )
    block_obj = {
        "order": 0,
        "label": "Footnote",
        "bbox": [80, 760, 920, 860],
        "html": f"<p>{body_seg_html} {note_seg_html}</p>",
    }
    block_text = text_from_block(block_obj)
    assert "Phänomenologie 25 ." in block_text
    assert "97 3 /117" in block_text
    idx_24 = block_text.index("24 Vgl.")
    body_seg_text = block_text[:idx_24].rstrip()
    note_seg_text = block_text[idx_24:]

    source_path = tmp_path / "ocr_markdown" / "chapter_1.md"
    source_path.write_text(
        "Der Schein in äußerer Reflexion<sup>24</sup> und dann später.\n\n"
        + "Der letzte Punkt betrifft die Beziehung von *Logik* und "
        + "*Phänomenologie*<sup>25</sup>. In "
        + note_seg_html
        + "\n\n25 Auf diese Beziehung komme ich später zurück.\n",
        encoding="utf-8",
    )
    sidecar_path = tmp_path / "pages" / "page_001.ocr.json"
    sidecar = json.loads(sidecar_path.read_text(encoding="utf-8"))
    sidecar["blocks"] = [
        block_obj,
        {
            "order": 1,
            "label": "Footnote",
            "bbox": [80, 865, 920, 910],
            "text": "25 Auf diese Beziehung komme ich später zurück.",
        },
    ]
    sidecar_path.write_text(json.dumps(sidecar), encoding="utf-8")

    report = prepare_footnote_candidates(tmp_path)
    (tmp_path / "footnote_decisions.json").write_text(json.dumps({
        "schema_version": report["schema_version"],
        "decisions": [
            {
                "page": 1,
                "source": "primary",
                "block": 0,
                "role": "body",
                "override": True,
                "segments": [
                    {"text": body_seg_text, "role": "body"},
                    {"text": note_seg_text, "role": "footnote_start", "key": "24", "marker_label": "24"},
                ],
            },
            {"page": 1, "source": "primary", "block": 1, "role": "footnote_start", "key": "25", "marker_label": "25"},
        ],
    }), encoding="utf-8")

    validation = validate_footnote_decisions(tmp_path)
    assert validation["valid"] is True, validation.get("errors")
    applied = apply_footnote_normalization(tmp_path)
    assert applied["valid"] is True, applied.get("errors")
    normalized = (tmp_path / "footnote_normalized" / "chapter_1.md").read_text(encoding="utf-8")
    assert "Reflexion[^24]" in normalized
    assert "*Phänomenologie*[^25]" in normalized
    assert "[^24]: Vgl. beispielsweise I 97<sub>3</sub>/117: Das Ganze der Einheit bleibt gesetzt." in normalized
    assert "[^25]: Auf diese Beziehung komme ich später zurück." in normalized


def test_corrected_tail_and_original_note_share_block_with_cross_page_continuation(tmp_path, monkeypatch):
    from pdf2epub.workflow_contracts import sha256_file

    helper = runpy.run_path(str(Path(__file__).with_name("footnote_result_recovery_test.py")))
    helper["_write_recovery_book"](tmp_path, monkeypatch)
    source = tmp_path / "ocr_markdown" / "chapter_1.md"
    progress_path = source.parent / "tree_progress.json"
    progress = json.loads(progress_path.read_text(encoding="utf-8"))
    progress["units"][0]["page_range"] = [1, 2]
    progress_path.write_text(json.dumps(progress), encoding="utf-8")

    first_note = "25. First definition ends here."
    body = "Body between the notes remains intact."
    restored = "[^26]: Ibid."
    continuation = "See also the discussion on the next page."
    last_body = "Final body paragraph stays in the chapter."
    raw = f"{first_note} {body}"
    corrected = f"{raw}\n\n{restored}"
    source.write_text(
        "Two references <sup>25</sup> and <sup>26</sup>.\n\n"
        f"{corrected}\n\n{last_body}\n\n{continuation}\n", encoding="utf-8",
    )
    pages = tmp_path / "pages"
    validated = tmp_path / "ocr_corrected_pages" / "validated"
    validated.mkdir(parents=True)
    for page, block in [(1, raw), (2, continuation)]:
        sidecar = {
            "schema_version": 1, "page_number": page, "backend": "synthetic",
            "page_box": [0, 0, 1000, 1000],
            "blocks": [{"order": 0, "label": "Footnote", "bbox": [80, 820, 920, 870], "text": block}],
        }
        (pages / f"page_{page:03d}.ocr.json").write_text(json.dumps(sidecar), encoding="utf-8")
        (pages / f"page_{page:03d}.md").write_text(block, encoding="utf-8")
        (validated / f"page_{page:03d}.md").write_text(corrected if page == 1 else block, encoding="utf-8")
    (tmp_path / "ocr-correct_validation.json").write_text(json.dumps({
        "all_passed": True,
        "source_sha256": {p.name: sha256_file(p) for p in pages.glob("*.md")},
        "target_sha256": {p.name: sha256_file(p) for p in validated.glob("*.md")},
    }), encoding="utf-8")
    report = prepare_footnote_candidates(tmp_path)
    (tmp_path / "footnote_decisions.json").write_text(json.dumps({
        "schema_version": report["schema_version"],
        "decisions": [
            {"page": 1, "block": 0, "role": "body", "override": True, "segments": [
                {"text": restored, "role": "footnote_definition", "key": "26", "marker_label": "26"},
                {"text": body, "role": "body"},
                {"text": first_note, "role": "footnote_start", "key": "25", "marker_label": "25"},
            ]},
            {"page": 2, "block": 0, "role": "footnote_continuation", "key": "26"},
        ],
    }), encoding="utf-8")
    validation = validate_footnote_decisions(tmp_path)
    assert validation["valid"], validation["errors"]
    assert [s["text"] for s in validation["decisions"][0]["segments"]] == [first_note, body, restored]
    applied = apply_footnote_normalization(tmp_path)
    assert applied["valid"], applied.get("errors")
    text = (tmp_path / "footnote_normalized" / source.name).read_text(encoding="utf-8")
    assert text.count("[^26]:") == text.count("Ibid.") == text.count(continuation) == 1
    assert re.search(r"\[\^26\]: Ibid\.\s+" + re.escape(continuation), text)
    assert " ".join(text.split()) == (
        f"Two references [^25] and [^26]. {body} {last_body} "
        f"[^25]: First definition ends here. {restored} {continuation}"
    )
