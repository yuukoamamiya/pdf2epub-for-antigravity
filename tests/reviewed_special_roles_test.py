"""Special-role repair must preserve source identity through validation and resume."""

import json

import pytest

from pdf2epub.markdown_handoff import prepare_markdown_subagent
from pdf2epub.markdown_handoff_context import MarkdownHandoffRequest
from pdf2epub.markdown_subagent_validation import validate_markdown_subagent
from pdf2epub.polish_footnote_semantics import sha256_text
from pdf2epub.special_role_audit import reviewed_index_source, validate_special_role_markers
from pdf2epub.validation_receipts import validation_receipt_is_current


def test_standalone_wrapped_bibliography_range():
    assert not validate_special_role_markers("100–\n113.", "100–113.", "bibliography")
    assert validate_special_role_markers("100–\n113.", "100–112.", "bibliography")
    assert validate_special_role_markers("100–\n113. Other work", "100–113. Other work", "bibliography")


@pytest.mark.parametrize("source", [
    "Smith, pp. 123–\n145.",
    "Smith, pp. 123\n  –145.",
    "Smith, 2020: 123-\r\n 145.",
])
def test_bibliography_joins_only_equivalent_page_ranges(source):
    target = "Smith, 2020: 123-145." if "2020" in source else "Smith, pp. 123-145."
    assert validate_special_role_markers(source, target, "bibliography") == []
    assert validate_special_role_markers(target, source, "bibliography") == []
    assert validate_special_role_markers(source, target, "index")
    assert validate_special_role_markers(source, target.replace("145", "146"), "bibliography")
    assert validate_special_role_markers(source, target.replace("123-145", "145-123"), "bibliography")
    errors = validate_special_role_markers(source + "\nDoe 9", target + "\nDoe 10", "bibliography")
    assert "source line 3" in errors[0] and "target line 2" in errors[0]


@pytest.mark.parametrize("source", [
    "A, pp. 123–\n\n145.", "A, pp. 123–\n145. Brown",
    "A, pp. 123–\n145) Brown", "A, pp. 123–\n[145] Brown", "A, pp. 123\n145.",
    "A, pp. 123–\n- 145.", "A, pp. 123\n- 145.", "A, pp. 123\n  - 145.",
])
def test_bibliography_rejects_different_entries_or_ambiguous_wrap(source):
    assert validate_special_role_markers(source, "A, pp. 123–145.", "bibliography")


_SOURCE = "# Index\nAlpha 10 Beta 20 *See also* Gamma\nDelta 30\n"
_TARGET = "# Index\nAlpha 10\nBeta 20\n*See also* Gamma\nDelta 30\n"
_NAME = "chapter_1.md"


def _prepare(root, target=_TARGET):
    source_dir, target_dir = root / "ocr_markdown", root / "polished_markdown"
    source_dir.mkdir()
    target_dir.mkdir()
    (source_dir / _NAME).write_bytes(_SOURCE.encode())
    (target_dir / _NAME).write_bytes(target.encode())
    req = MarkdownHandoffRequest(
        root, "polish", source_dir, target_dir, "English", "Chinese",
        file_roles={_NAME: "index"}, config={}, footnote_semantics_enabled=True,
    )
    paths = prepare_markdown_subagent(req)
    manifest = json.loads(paths["manifest"].read_text(encoding="utf-8"))
    contract = manifest["footnote_semantics"]["files"][_NAME]
    data = {
        "schema_version": 1, "file": _NAME, "source_sha256": contract["source_sha256"],
        "target_sha256": sha256_text(target), "context_sha256": contract["context_sha256"],
        "status": "clear", "reviewed_all": True, "issues": [],
        "reviewed_index_splits": [{"source_line": 2, "split_offsets": [9, 17], "reason": "Three glued terms."}],
    }
    path = root / contract["sidecar"]
    path.parent.mkdir(exist_ok=True)
    return req, path, data


def _validate(req, **kwargs):
    return validate_markdown_subagent(
        req.output_dir, "polish", req.source_dir, req.target_dir, file_roles=req.file_roles,
        require_footnote_semantic_review=True, **kwargs,
    )


def test_reviewed_index_split_requires_current_evidence_and_rechecks_resume(tmp_path):
    from dataclasses import replace

    req, path, data = _prepare(tmp_path)
    assert not _validate(req, create_validated_copy=False)["all_passed"]
    path.write_text(json.dumps(data), encoding="utf-8")
    assert _validate(req, selected_files=[_NAME])["all_passed"]
    report = _validate(req)
    assert report["all_passed"], report["invalid"]
    assert report["source_sha256"][_NAME] == sha256_text(_SOURCE)
    assert report["polish_footnote_semantic_reviews"][_NAME]["reviewed_index_splits"] == data["reviewed_index_splits"]
    assert (req.target_dir / "validated" / _NAME).read_bytes() == _TARGET.encode()

    def current():
        return validation_receipt_is_current(
            tmp_path / "polish_validation.json", req.source_dir, req.target_dir,
            task="polish", output_dir=tmp_path, config={},
        )

    def pending():
        manifest = prepare_markdown_subagent(replace(req, resume=True))["manifest"]
        return json.loads(manifest.read_text(encoding="utf-8"))["pending_files"]

    assert current() and pending() == []
    data["reviewed_index_splits"][0]["reason"] = "Changed evidence"
    path.write_text(json.dumps(data), encoding="utf-8")
    assert not current()
    assert pending() == [_NAME]
    path.unlink()
    assert not current()
    assert not _validate(req, create_validated_copy=False)["all_passed"]


@pytest.mark.parametrize("change", [
    {"source_line": 1}, {"source_line": True}, {"split_offsets": [9]}, {"split_offsets": [17, 9]},
    {"split_offsets": [9, 9]}, {"split_offsets": [9, 16]}, {"split_offsets": [9, 999]}, {"reason": " "},
])
def test_index_rejects_unreviewed_or_wrong_breaks(tmp_path, change):
    req, path, data = _prepare(tmp_path)
    data["reviewed_index_splits"][0].update(change)
    path.write_text(json.dumps(data), encoding="utf-8")
    assert not _validate(req, create_validated_copy=False)["all_passed"]


@pytest.mark.parametrize("target", [
    _TARGET.replace("20", "21"), _TARGET.replace("Beta", "  Beta"),
    _TARGET.replace("Gamma", "Delta"), _TARGET.replace("*See also* ", ""),
    _TARGET.replace("Alpha 10\nBeta 20", "Beta 20\nAlpha 10"),
])
def test_reviewed_split_never_relaxes_locators_depth_or_cross_references(tmp_path, target):
    req, path, data = _prepare(tmp_path, target)
    path.write_text(json.dumps(data), encoding="utf-8")
    assert not _validate(req, create_validated_copy=False)["all_passed"]


def test_plain_index_locators_are_not_page_furniture():
    source, target = "Alpha 10 Beta 20", "Alpha 10\nBeta 20"
    assert validate_special_role_markers(source, target, "index", allow_page_furniture_deletion=True)
    decision = [{"source_line": 1, "split_offsets": [9], "reason": "Two glued terms"}]
    assert reviewed_index_source(source, target, decision) == target
    decision[0]["split_offsets"] = [8]
    assert reviewed_index_source(source.replace("10 ", "10"), target, decision) == target


@pytest.mark.parametrize("source, split", [
    ("Alpha 10", 2), ("Alpha 10 Beta 20", 11), ("Alpha 10 Gamma", 9),
    ("Alpha 10–11 Beta 20", 8), ("Alpha 10-11 Beta 20", 9),
    ("Alpha 10 See also", 9), ("Alpha 10 See also Gamma", 13),
])
def test_split_must_produce_independent_entries(source, split):
    target = source[:split].strip() + "\n" + source[split:]
    with pytest.raises(ValueError):
        reviewed_index_source(source, target, [{"source_line": 1, "split_offsets": [split], "reason": "review"}])


def test_index_split_requires_review_enabled_for_receipt_and_resume(tmp_path):
    from dataclasses import replace

    req, path, data = _prepare(tmp_path)
    path.write_text(json.dumps(data), encoding="utf-8")
    assert _validate(req)["all_passed"]
    disabled = {"footnotes": {"mode": "disabled"}}
    assert not validation_receipt_is_current(
        tmp_path / "polish_validation.json", req.source_dir, req.target_dir,
        task="polish", output_dir=tmp_path, config=disabled,
    )
    req = replace(req, config=disabled, footnote_semantics_enabled=False, resume=True)
    manifest = prepare_markdown_subagent(req)["manifest"]
    assert json.loads(manifest.read_text(encoding="utf-8"))["pending_files"] == [_NAME]
    report = validate_markdown_subagent(
        tmp_path, "polish", req.source_dir, req.target_dir, file_roles=req.file_roles,
        require_footnote_semantic_review=False, create_validated_copy=False,
    )
    assert not report["all_passed"]


@pytest.mark.parametrize("change", [
    {"status": "issues"}, {"source_sha256": "stale"},
    {"target_sha256": "stale"}, {"context_sha256": "stale"},
    {"reviewed_index_splits": []}, {"reviewed_index_splits": None},
])
def test_index_split_requires_clear_current_contract(tmp_path, change):
    req, path, data = _prepare(tmp_path)
    data.update(change)
    path.write_text(json.dumps(data), encoding="utf-8")
    assert not _validate(req, create_validated_copy=False)["all_passed"]


def test_index_split_works_without_reviewed_all(tmp_path):
    req, path, data = _prepare(tmp_path)
    data.pop("reviewed_all", None)
    data.pop("source_sha256", None)
    data.pop("target_sha256", None)
    data.pop("context_sha256", None)
    path.write_text(json.dumps(data), encoding="utf-8")
    report = _validate(req, create_validated_copy=False)
    assert report["all_passed"], report["invalid"]
    assert report["polish_footnote_semantic_reviews"][_NAME]["reviewed_index_splits"] == data["reviewed_index_splits"]


def test_index_decision_is_not_valid_for_another_prepared_role(tmp_path):
    req, path, data = _prepare(tmp_path)
    path.write_text(json.dumps(data), encoding="utf-8")
    manifest = tmp_path / "polish_subagent_manifest.json"
    content = json.loads(manifest.read_text(encoding="utf-8"))
    content["file_roles"][_NAME] = "bibliography"
    manifest.write_text(json.dumps(content), encoding="utf-8")
    assert not _validate(req, create_validated_copy=False)["all_passed"]
