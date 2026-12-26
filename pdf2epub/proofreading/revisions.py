"""Join independent reviews without exposing previous findings to the blind reviewer."""

from __future__ import annotations

from .inputs import Unit, digest
from .reviewer import (
    _ELLIPSIS_SPLIT,
    _QUOTE_FOLD,
    _normalize_quote_text,
    check_report,
    check_verification,
    quote_matches,
)


def bind_previous(unit, previous):
    if not previous:
        return unit
    binding = {**unit.binding, "previous_sha256": digest(previous)}
    return Unit(unit.payload, {**binding, "task_id": digest(binding)})


def verification_request(unit, previous_issues):
    task_id = digest([unit.task_id, "verify", previous_issues])
    return task_id, {**unit.payload, "previous_issues": previous_issues}


def _norm_with_lines(text: str) -> tuple[str, list[int]]:
    chars: list[str] = []
    char_lines: list[int] = []
    line = 1
    in_space = False
    for ch in text:
        folded = ch.translate(_QUOTE_FOLD)
        if folded.isspace():
            if chars and not in_space:
                chars.append(" ")
                char_lines.append(line)
                in_space = True
            if folded == "\n":
                line += 1
            continue
        in_space = False
        chars.append(folded)
        char_lines.append(line)
    while chars and chars[-1] == " ":
        chars.pop()
        char_lines.pop()
    return "".join(chars), char_lines


def _lines(text, quote):
    if not quote or not quote.strip():
        return []
    # A repeated quotation is ambiguous. Retain all matching lines, not an invented location.
    lines = []
    start = text.find(quote)
    while start >= 0 and len(lines) < 10:
        lines.append(text.count("\n", 0, start) + 1)
        start = text.find(quote, start + len(quote))
    if lines:
        return lines
    norm_quote = _normalize_quote_text(quote)
    if not norm_quote:
        return []
    norm_text, char_lines = _norm_with_lines(text)
    if norm_quote in norm_text:
        pos = norm_text.find(norm_quote)
        while pos >= 0 and len(lines) < 10:
            lines.append(char_lines[pos])
            pos = norm_text.find(norm_quote, pos + len(norm_quote))
        return lines
    if _ELLIPSIS_SPLIT.search(norm_quote):
        segments = [_normalize_quote_text(part) for part in _ELLIPSIS_SPLIT.split(norm_quote)]
        segments = [part for part in segments if part]
        if segments:
            pos = norm_text.find(segments[0])
            while pos >= 0 and len(lines) < 10:
                cursor = pos + len(segments[0])
                matched = True
                for seg in segments[1:]:
                    idx = norm_text.find(seg, cursor)
                    if idx < 0:
                        matched = False
                        break
                    cursor = idx + len(seg)
                if matched:
                    lines.append(char_lines[pos])
                pos = norm_text.find(segments[0], pos + len(segments[0]))
            return lines
    return []


def _side_quote_verified(text: str, quote: str, *, allow_empty: bool) -> bool:
    if not quote:
        return allow_empty
    return quote_matches(text, quote)


def _issue_quote_verified(item: dict, payload: dict) -> bool:
    category = item.get("category")
    return _side_quote_verified(
        payload["source"],
        item.get("source_quote", ""),
        allow_empty=(category == "addition"),
    ) and _side_quote_verified(
        payload["target"],
        item.get("target_quote", ""),
        allow_empty=(category == "omission"),
    )


def _ticket(unit, index, item):
    return {
        **item,
        "issue_id": digest([unit.task_id, index, item])[:20],
        "source_lines": _lines(unit.payload["source"], item["source_quote"]),
        "target_lines": _lines(unit.payload["target"], item["target_quote"]),
        "acceptance": item["suggestion"],
        "quote_verified": _issue_quote_verified(item, unit.payload),
    }


def _matches(old, new, check):
    if old["category"] != new["category"]:
        return False
    a, b = old["source_quote"], new["source_quote"]
    if not a or not b:
        a, b = check["target_quote"], new["target_quote"]
    return bool(a and b and (a in b or b in a))


def combine(unit, previous_issues, blind, verification):
    check_report(blind, unit.task_id, unit.payload)
    tickets = [_ticket(unit, i, item) for i, item in enumerate(blind["issues"])]
    minor = [row for row in tickets if row["severity"] == "minor"]
    findings = [row for row in tickets if row["severity"] != "minor"]
    conflicts = []
    if previous_issues:
        check_verification(verification, *verification_request(unit, previous_issues))
        checks = {row["issue_id"]: row for row in verification["checks"]}
        unmatched = list(findings)
        for old in previous_issues:
            key = old["issue_id"]
            check = checks[key]
            matches = [row for row in unmatched if _matches(old, row, check)]
            if check["status"] == "fixed" and not matches:
                continue
            verify_quote_ok = _side_quote_verified(
                unit.payload["target"],
                check["target_quote"],
                allow_empty=(old["category"] == "omission" and check["status"] == "unresolved"),
            )
            if len(matches) == 1:
                row = matches[0]
                unmatched.remove(row)
                row["issue_id"] = key
                row["quote_verified"] = bool(row["quote_verified"] and verify_quote_ok)
            else:
                # A missing blind finding cannot clear an unresolved ticket.
                source_ok = _side_quote_verified(
                    unit.payload["source"],
                    old.get("source_quote", ""),
                    allow_empty=(old["category"] == "addition"),
                )
                row = {
                    **old,
                    "target_quote": check["target_quote"],
                    "target_lines": _lines(unit.payload["target"], check["target_quote"]),
                    "explanation": check["explanation"],
                    "quote_verified": bool(source_ok and verify_quote_ok),
                }
                findings.append(row)
            if check["status"] == "needs_context":
                row["severity"] = "needs_context"
            if len(matches) != 1 or check["status"] != "unresolved":
                conflicts.append(key)
    elif verification is not None:
        raise ValueError("Unexpected revision verification")
    return {
        "blind": blind,
        "verification": verification,
        "open_issues": findings,
        "minor": minor,
        "conflicts": conflicts,
    }


def pending_issues(report, entry):
    decisions = entry.get("decisions", {})
    if not isinstance(decisions, dict) or not set(decisions).issubset(row["issue_id"] for row in report["open_issues"]):
        raise ValueError("Invalid human decision scope")
    for decision in decisions.values():
        if not isinstance(decision, dict) or decision.get("report_sha256") != entry["report_sha256"]:
            raise ValueError("Human decision is not bound to this report")
        legacy_id = decision.get("id")
        if decision.get("authorized") is not True and not (isinstance(legacy_id, str) and legacy_id.strip()):
            raise ValueError("Human decision is not bound to this report")
    return [row for row in report["open_issues"] if row["issue_id"] not in decisions]


def disposition(report, entry):
    pending = pending_issues(report, entry)
    ids = [row["issue_id"] for row in pending]
    context = [row["issue_id"] for row in pending if row["severity"] == "needs_context"]
    conflicts = [key for key in report["conflicts"] if key in ids]
    return {
        "issue_ids": ids,
        "needs_context": context,
        "conflicts": conflicts,
        "revision": bool(ids and not context and not conflicts),
    }
