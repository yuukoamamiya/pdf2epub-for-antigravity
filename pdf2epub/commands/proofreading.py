"""Operator-facing review commands. Only proofread-run starts an external process."""

import json

from pdf2epub.commands.runtime import load_book_context
from pdf2epub.proofreading.service import Review


def proofread_command(args):
    try:
        context = load_book_context(args, args.command, init_logging=False)
        if not context:
            raise ValueError("A configured book title is required")
        action = args.command.removeprefix("proofread-")
        summary = Review(context.output_dir, context.config, context.config_path).execute(
            action,
            file=getattr(args, "file", None),
            accept_human_review=bool(getattr(args, "accept_human_review", False)),
            issue_ids=getattr(args, "issue_id", None),
            report_sha256=getattr(args, "report_sha256", None),
        )
        failed = (
            bool(summary.get("errors"))
            or summary["status"] == "blocked"
            or (action == "validate" and not summary["current"])
            or (action == "run" and summary["status"] == "not_prepared")
        )
    except (ValueError, OSError, KeyError, TypeError, AttributeError, RecursionError) as exc:
        summary = {"status": "blocked", "error": str(exc)}
        failed = True
    print(json.dumps(summary, ensure_ascii=False, indent=None if args.json else 2))
    return int(failed)
