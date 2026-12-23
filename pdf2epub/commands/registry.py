"""Argparse registration for the pdf2epub command groups."""

from importlib import import_module
from typing import Any, Callable

from pdf2epub.refine.footnote_options import (
    DEFAULT_BOTTOM_INTERSECTION_RATIO,
    DEFAULT_BOTTOM_RATIO,
)


def _lazy_handler(module_name: str, attribute: str) -> Callable[[Any], Any]:
    """Resolve a command handler only after argparse has selected it."""
    def invoke(args: Any) -> Any:
        handler = getattr(import_module(module_name), attribute)
        return handler(args)

    invoke.__name__ = attribute
    return invoke


def register_command_parsers(subparsers) -> None:
    """Register every workflow command on an argparse subparser collection."""

    _register_dispatch_commands(subparsers)
    _register_diagnostics_commands(subparsers)
    _register_ocr_commands(subparsers)
    _register_refine_commands(subparsers)
    _register_footnote_commands(subparsers)
    _register_markdown_commands(subparsers)
    _register_special_unit_commands(subparsers)
    _register_tex_commands(subparsers)
    _register_entity_commands(subparsers)
    _register_build_commands(subparsers)
    _register_html_commands(subparsers)
    _register_novel_commands(subparsers)
    _register_metadata_commands(subparsers)
    _register_proofreading_commands(subparsers)


def _register_proofreading_commands(subparsers) -> None:
    for action, help_text in (
        ("prepare", "Prepare per-unit reviews from fully validated translations"),
        ("run", "Send pending units to the configured external reviewer"),
        ("validate", "Check review evidence and produce scoped revision handoffs"),
        ("status", "Inspect translation review progress without writing files"),
    ):
        parser = subparsers.add_parser(f"proofread-{action}", help=help_text)
        parser.add_argument("--json", action="store_true")
        if action in {"prepare", "run"}:
            parser.add_argument("--resume", action="store_true", help="Reuse current reviews (also the default)")
        if action in {"run", "validate"}:
            parser.add_argument("--file", help="Run one unit or identify a human decision")
        if action == "validate":
            parser.add_argument("--issue-id", action="append", help="Accept only this issue ID (repeatable)")
            parser.add_argument("--human-decision-id", help="Record explicit human acceptance on --file")
            parser.add_argument("--report-sha256", help="Exact reviewed report for the human decision")
        parser.set_defaults(func=_lazy_handler("pdf2epub.commands.proofreading", "proofread_command"))


def _register_metadata_commands(subparsers) -> None:
    """Register publication metadata enrichment commands."""
    for name, handler, help_text in (
        ("metadata-prepare", "metadata_prepare_command", "Prepare local metadata evidence and reviewer handoff"),
        ("metadata-fetch", "metadata_fetch_command", "Fetch bibliographic candidates for reviewed identity"),
        ("metadata-validate", "metadata_validate_command", "Validate current metadata decisions"),
        ("metadata-status", "metadata_status_command", "Show metadata enrichment status"),
    ):
        parser = subparsers.add_parser(name, help=help_text)
        parser.add_argument("--json", action="store_true")
        if name == "metadata-prepare":
            parser.add_argument("--resume", action="store_true", help="Reuse an unchanged evidence and handoff")
        if name == "metadata-fetch":
            parser.add_argument("--retry", action="store_true", help="Retry previously failed requests")
            parser.add_argument("--cover-url", help="Download a cover candidate for human visual review")
        parser.set_defaults(func=_lazy_handler("pdf2epub.commands.metadata", handler))


def _register_dispatch_commands(subparsers) -> None:
    """Register operator dispatch recovery commands."""

    dispatch_status = subparsers.add_parser("dispatch-status", help="Read operator dispatch recovery state")
    dispatch_status.add_argument("--task", required=True)
    dispatch_status.add_argument("--json", action="store_true")
    dispatch_status.add_argument("--wave-cap", type=int)
    dispatch_status.add_argument("--wave-reason", choices=["ordinary", "large_units", "extreme_unit"], default="ordinary")
    dispatch_status.add_argument("--available-cap", type=int, help="Actual IDE capacity reported by the operator")
    dispatch_status.add_argument("--active-workers", type=int, help="Actual running body workers reported by the operator (metadata runs in its own lane)")
    dispatch_status.set_defaults(func=_lazy_handler("pdf2epub.commands.dispatch_recovery", "dispatch_status_command"))

    dispatch_failure = subparsers.add_parser("dispatch-record-failure", help="Record a provider 429 and recovery timing")
    dispatch_failure.add_argument("--task", required=True)
    dispatch_failure.add_argument("--worker-id", required=True)
    dispatch_failure.add_argument("--assignment-sha256", required=True)
    dispatch_failure.add_argument("--manifest", help="Parent manifest filename (default: <task>_subagent_manifest.json)")
    dispatch_failure.add_argument("--kind", choices=["rate_limit", "quota_exhausted", "unknown_429"], required=True)
    dispatch_failure.add_argument("--retry-after")
    dispatch_failure.add_argument("--reset-at")
    dispatch_failure.add_argument("--actual-peak-concurrency", type=int, required=True)
    dispatch_failure.add_argument("--temporary-cap", type=int, help="Operator cap for later dispatch groups (1-6)")
    dispatch_failure.set_defaults(func=_lazy_handler("pdf2epub.commands.dispatch_recovery", "dispatch_record_failure_command"))

    dispatch_resume = subparsers.add_parser("dispatch-resume", help="Record operator-confirmed dispatch recovery")
    dispatch_resume.add_argument("--task", required=True)
    dispatch_resume.add_argument("--reason", required=True)
    dispatch_resume.add_argument("--confirm-sessions-reconciled", action="store_true")
    dispatch_resume.add_argument("--confirm-quota-available", action="store_true")
    dispatch_resume.set_defaults(func=_lazy_handler("pdf2epub.commands.dispatch_recovery", "dispatch_resume_command"))

    dispatch_plan = subparsers.add_parser(
        "dispatch-plan",
        help="Print the prepared worker waves and scoped prompts (read-only)",
    )
    dispatch_plan.add_argument("--task", required=True)
    dispatch_plan.add_argument("--wave", type=int, help="Only print this wave number")
    dispatch_plan.add_argument("--json", action="store_true")
    dispatch_plan.set_defaults(func=_lazy_handler("pdf2epub.commands.dispatch_recovery", "dispatch_plan_command"))


def _register_diagnostics_commands(subparsers) -> None:
    """Register read-only status, doctor, and readiness commands."""

    status_parser = subparsers.add_parser(
        "status",
        help="Show the read-only stage and checkpoint status for the current book",
    )
    status_parser.add_argument(
        "--json",
        action="store_true",
        help="Print machine-readable JSON instead of a human-readable summary",
    )
    status_parser.set_defaults(func=_lazy_handler("pdf2epub.commands.diagnostics", "status_command"))

    doctor_parser = subparsers.add_parser(
        "doctor",
        help="Check configuration, OCR backends, dependencies, and local paths",
    )
    doctor_parser.add_argument(
        "--json",
        action="store_true",
        help="Print machine-readable JSON instead of a human-readable summary",
    )
    doctor_parser.set_defaults(func=_lazy_handler("pdf2epub.commands.diagnostics", "doctor_command"))

    footnote_summary_parser = subparsers.add_parser(
        "footnote-review-summary",
        help="Summarize existing footnote review cost and coverage without writing files",
    )
    footnote_summary_parser.add_argument(
        "--json", action="store_true", help="Print machine-readable JSON"
    )
    footnote_summary_parser.set_defaults(
        func=_lazy_handler("pdf2epub.commands.footnote_diagnostics", "footnote_review_summary_command")
    )

    check_ready_parser = subparsers.add_parser(
        "check-ready",
        help="Run deterministic pre-flight checks before translation or packaging",
    )
    check_ready_parser.add_argument(
        "--stage",
        choices=["structure", "translate-prep", "translate", "package"],
        default="translate",
        help=(
            "Readiness stage to check (default: translate). 'structure' gates the "
            "parallel refine-prepare/illustration-prepare track; 'translate-prep' "
            "gates the parallel source-EPUB/entity/TOC track."
        ),
    )
    check_ready_parser.add_argument(
        "--skip-entities",
        action="store_true",
        help="Explicitly skip the book-specific entity glossary gate",
    )
    check_ready_parser.set_defaults(func=_lazy_handler("pdf2epub.commands.markdown", "check_ready_command"))

    glossary_candidates_parser = subparsers.add_parser(
        "glossary-candidates",
        help="Scan local external glossary files and write a candidate report",
    )
    glossary_candidates_parser.add_argument(
        "--glossary-dir",
        help="Glossary directory (default: <config directory>/glossaries)",
    )
    glossary_candidates_parser.add_argument(
        "--source-language",
        help="Source language (default: from config or English)",
    )
    glossary_candidates_parser.add_argument(
        "--target-language",
        help="Target language (default: from config or Chinese)",
    )
    glossary_candidates_parser.set_defaults(func=_lazy_handler("pdf2epub.commands.glossary", "glossary_candidates_command"))

    # Breakdown subcommand (DEPRECATED)


def _register_ocr_commands(subparsers) -> None:
    """Register page-level OCR and OCR correction commands."""

    # OCR Pages subcommand (new workflow)
    ocr_pages_parser = subparsers.add_parser(
        "ocr-pages",
        help="Page-level OCR (for refined breakdown workflow)",
        description="Extract text from each PDF page individually for refined breakdown"
    )
    ocr_pages_parser.add_argument(
        "-i", "--input",
        help="Path to PDF file (default: auto-detect from output directory)"
    )
    ocr_pages_parser.add_argument(
        "--resume",
        action="store_true",
        help="Resume from previous progress"
    )
    ocr_pages_parser.add_argument(
        "--allow-source-change",
        action="store_true",
        help=(
            "Explicitly accept a different PDF than the one recorded for this "
            "book; existing OCR/footnote/polish/translation checkpoints will "
            "become stale"
        ),
    )
    ocr_pages_parser.add_argument(
        "--start-page",
        type=int,
        help="First page to process (default: 1)"
    )
    ocr_pages_parser.add_argument(
        "--end-page",
        type=int,
        help="Last page to process (default: all pages)"
    )
    ocr_pages_parser.add_argument(
        "--max-workers",
        type=int,
        default=None,
        help="Number of parallel OCR workers (default: from config, otherwise 1 for DeepSeek or 5)"
    )
    ocr_pages_parser.add_argument(
        "--allow-empty-pages",
        action="store_true",
        help=(
            "Explicitly acknowledge OCR pages with no detected payload after "
            "manual inspection"
        ),
    )
    ocr_pages_parser.add_argument(
        "--retry-pages",
        help=(
            "Comma-separated physical page numbers to OCR again even when "
            "their checkpoint is complete"
        ),
    )
    ocr_pages_parser.add_argument(
        "--allow-slow-secondary",
        action="store_true",
        help=(
            "Explicitly accept a secondary OCR runtime estimate above the "
            "configured preflight limit"
        ),
    )
    ocr_pages_parser.set_defaults(func=_lazy_handler("pdf2epub.commands.ocr", "ocr_pages_command"))

    ocr_consensus_rebuild_parser = subparsers.add_parser(
        "ocr-consensus-rebuild",
        help="Rebuild OCR consensus from existing primary and secondary artifacts",
        description=(
            "Recompute the freshness-bound consensus report without invoking either OCR backend."
        ),
    )
    ocr_consensus_rebuild_parser.set_defaults(func=_lazy_handler("pdf2epub.commands.ocr", "ocr_consensus_rebuild_command"))

    ocr_correct_parser = subparsers.add_parser(
        "ocr-correct",
        help="Prepare visual OCR correction for an Antigravity Subagent",
        description=(
            "Render page images and create a page-scoped Subagent hand-off. "
            "The Subagent compares OCR text with the matching page image."
        ),
    )
    ocr_correct_parser.add_argument(
        "--resume",
        action="store_true",
        help="Reuse current review images and validated page checkpoints when possible",
    )
    ocr_correct_parser.add_argument(
        "--dpi",
        type=int,
        default=None,
        help="Review-image resolution (default: ocr_correction.review_dpi or 150)",
    )
    ocr_correct_parser.add_argument(
        "--file",
        action="append",
        default=[],
        metavar="PAGE.md",
        help=(
            "Also request visual review of this OCR page; repeat to select multiple pages. "
            "Selections accumulate across runs."
        ),
    )
    ocr_correct_parser.set_defaults(func=_lazy_handler("pdf2epub.commands.ocr", "ocr_correct_command"))

    ocr_correct_validate_parser = subparsers.add_parser(
        "ocr-correct-validate",
        help="Validate and stage visual OCR-correction output",
    )
    ocr_correct_validate_parser.add_argument(
        "--file",
        help="Validate one page as a checkpoint instead of the full OCR correction",
    )
    ocr_correct_validate_parser.set_defaults(func=_lazy_handler("pdf2epub.commands.ocr", "ocr_correct_validate_command"))


def _register_refine_commands(subparsers) -> None:
    """Register PDF structure refinement and illustration commands."""

    # Refine subcommand (refined breakdown with boundary verification)
    refine_parser = subparsers.add_parser(
        "refine",
        help="Prepare PDF structure analysis for an Antigravity Subagent",
        description=(
            "Alias for refine-prepare. Structure analysis is performed by a "
            "workspace Subagent; the local program never calls a translation API."
        )
    )
    refine_parser.add_argument(
        "--max-tokens",
        type=int,
        default=None,
        help="Maximum tokens per unit (default: from config or 8000)"
    )
    refine_parser.set_defaults(func=_lazy_handler("pdf2epub.commands.refine", "refine_command"))

    # Antigravity Subagent refine workflow (no API calls in these commands)
    refine_prepare_parser = subparsers.add_parser(
        "refine-prepare",
        help="Prepare PDF TOC analysis for an Antigravity subagent",
        description=(
            "Write a prompt and manifest for a workspace subagent to inspect "
            "OCR pages and produce toc_tree.json."
        ),
    )
    refine_prepare_parser.add_argument(
        "--max-tokens",
        type=int,
        default=None,
        help="Maximum tokens per unit (default: from config or 8000)",
    )
    refine_prepare_parser.set_defaults(func=_lazy_handler("pdf2epub.commands.refine", "refine_prepare_command"))

    refine_validate_parser = subparsers.add_parser(
        "refine-validate",
        help="Check the reviewed TOC and preview heading edits without writing files",
    )
    refine_validate_parser.add_argument("--json", action="store_true", help="Print all diagnostics as JSON")
    refine_validate_parser.set_defaults(func=_lazy_handler("pdf2epub.commands.refine", "refine_validate_command"))

    refine_local_parser = subparsers.add_parser(
        "refine-local",
        help="Generate PDF work units from a subagent TOC (no API calls)",
        description=(
            "Validate toc_tree.json and deterministically merge OCR pages into "
            "ocr_markdown work units."
        ),
    )
    refine_local_parser.add_argument(
        "--resume",
        action="store_true",
        help="Resume from previously generated local units",
    )
    refine_local_parser.add_argument(
        "--max-tokens",
        type=int,
        default=None,
        help="Maximum tokens per unit (default: from config or 8000)",
    )
    refine_local_parser.set_defaults(func=_lazy_handler("pdf2epub.commands.refine", "refine_local_command"))

    illustration_prepare_parser = subparsers.add_parser(
        "illustration-prepare",
        help="Prepare a compact full-page illustration review hand-off",
        description=(
            "Find likely inserted image pages locally and ask a workspace "
            "Subagent to classify only those pages."
        ),
    )
    illustration_prepare_parser.add_argument(
        "--review-dpi",
        type=int,
        default=None,
        help="Review-image resolution (default: illustration.review_dpi or 150)",
    )
    illustration_prepare_parser.add_argument(
        "--large-block-area",
        type=float,
        default=None,
        help="Candidate visual-block area threshold (default: 0.55)",
    )
    illustration_prepare_parser.add_argument(
        "--max-text-chars",
        type=int,
        default=None,
        help="Maximum visible text for sparse-image candidates (default: 180)",
    )
    illustration_prepare_parser.set_defaults(func=_lazy_handler("pdf2epub.commands.refine", "illustration_prepare_command"))

    illustration_validate_parser = subparsers.add_parser(
        "illustration-validate",
        help="Validate full-page illustration decisions from the Subagent",
    )
    illustration_validate_parser.set_defaults(func=_lazy_handler("pdf2epub.commands.refine", "illustration_validate_command"))

    illustration_apply_parser = subparsers.add_parser(
        "illustration-apply",
        help="Apply validated full-page illustration bindings to page merging",
        description=(
            "Write a hash-bound page binding file.  Only reviewed "
            "full_page_insert pages can affect sentence joining."
        ),
    )
    illustration_apply_parser.set_defaults(func=_lazy_handler("pdf2epub.commands.refine", "illustration_apply_command"))


def _register_footnote_commands(subparsers) -> None:
    """Register footnote review commands."""

    footnote_prepare_parser = subparsers.add_parser(
        "footnote-prepare",
        help="Prepare a compact layout-aware footnote review hand-off",
        description=(
            "Read OCR layout sidecars, identify high-confidence footnote candidates, "
            "and send only ambiguous local windows to a workspace Subagent."
        ),
    )
    footnote_prepare_parser.add_argument(
        "--scan-only",
        action="store_true",
        help=(
            "Dry-run the layout candidate scan before refine-local: reads only "
            "pages/+sidecars and writes footnote_candidates.json without unit "
            "scope, decisions, or normalized source"
        ),
    )
    footnote_prepare_parser.add_argument(
        "--bottom-ratio",
        type=float,
        default=None,
        help=(
            "Normalized lower-edge threshold for the bottom band "
            f"(default: {DEFAULT_BOTTOM_RATIO:g})"
        ),
    )
    footnote_prepare_parser.add_argument(
        "--bottom-intersection-ratio",
        type=float,
        default=None,
        help=(
            "Minimum fraction of a block's height intersecting the bottom band "
            f"(default: {DEFAULT_BOTTOM_INTERSECTION_RATIO:g})"
        ),
    )
    footnote_prepare_parser.add_argument(
        "--context-blocks",
        type=int,
        default=None,
        help="Neighboring OCR blocks included around each candidate (default: 2)",
    )
    footnote_prepare_parser.add_argument(
        "--native-max-font-ratio",
        type=float,
        default=None,
        help=(
            "Native PDF local-acceptance font/body ratio (default: 0.88); "
            "lower is stricter"
        ),
    )
    footnote_prepare_parser.add_argument(
        "--review-all",
        action="store_true",
        help="Disable local auto-acceptance and send every PDF candidate to the workspace Subagent",
    )
    footnote_prepare_parser.set_defaults(func=_lazy_handler("pdf2epub.commands.refine", "footnote_prepare_command"))

    footnote_merge = subparsers.add_parser(
        "footnote-merge", help="Check and assemble all scoped footnote review decisions before validation"
    )
    footnote_merge.set_defaults(func=_lazy_handler("pdf2epub.commands.refine", "footnote_merge_command"))

    footnote_validate_parser = subparsers.add_parser(
        "footnote-validate",
        help="Validate compact footnote layout decisions from the Subagent",
        description=(
            "Validate footnote_decisions.json and stage its sparse per-unit "
            "context for the following polish hand-off."
        ),
    )
    footnote_validate_parser.set_defaults(func=_lazy_handler("pdf2epub.commands.refine", "footnote_validate_command"))

    footnote_apply_parser = subparsers.add_parser(
        "footnote-apply",
        help="Move validated page footnotes to the end of their logical chapter",
        description=(
            "Materialize footnote_normalized/ locally. Only reviewed footnote roles "
            "are moved; citations and bibliography entries remain in place."
        ),
    )
    footnote_apply_parser.set_defaults(func=_lazy_handler("pdf2epub.commands.refine", "footnote_apply_command"))


def _register_markdown_commands(subparsers) -> None:
    """Register polish, translate, and their validation commands."""

    # Polish subcommand
    polish_parser = subparsers.add_parser(
        "polish",
        help="Prepare OCR Markdown for a polishing Subagent",
        description="Create a local Subagent hand-off; does not call an API",
    )
    polish_parser.add_argument(
        "--content-type",
        choices=["academic", "japanese", "general", "auto"],
        default="auto",
        help="Type of content to polish (default: auto-detect)"
    )
    polish_parser.add_argument(
        "--resume",
        action="store_true",
        help="Keep existing non-empty Subagent outputs and prepare only pending files",
    )
    polish_parser.add_argument(
        "--dry-run",
        action="store_true",
        help=(
            "With --resume, print pending reasons and worker batches without "
            "writing a manifest, prompt, hand-off, or dispatch lease; mutually "
            "exclusive with --refresh-checkpoints"
        ),
    )
    polish_parser.add_argument(
        "--refresh-checkpoints",
        action="store_true",
        help=(
            "Re-stamp receipts whose only context difference is a projection "
            "version; payload changes still require validate"
        ),
    )
    polish_parser.add_argument(
        "--retry-after-human-review",
        action="store_true",
        help=(
            "One explicit human adjudication: allow another Subagent retry after "
            "reviewing a persistent warning; requires --human-decision-id"
        ),
    )
    polish_parser.add_argument(
        "--human-decision-id",
        help="Opaque identifier of the explicit human decision recorded in review_escalation.json",
    )
    polish_parser.set_defaults(func=_lazy_handler("pdf2epub.commands.markdown", "polish_command"))

    polish_validate_parser = subparsers.add_parser(
        "polish-validate",
        help="Validate and stage Subagent polishing output (no API calls)",
    )
    polish_validate_parser.add_argument(
        "--file",
        help=(
            "Validate one Markdown unit and update its resumable checkpoint; "
            "book-level gates still require a later full validation"
        ),
    )
    polish_validate_parser.add_argument(
        "--check-only",
        action="store_true",
        help=(
            "Run the read-only single-file self-check (own source/target "
            "ledger entry only) without writing reports, checkpoints, or "
            "validated copies"
        ),
    )
    polish_validate_parser.add_argument(
        "--allow-review-warnings",
        action="store_true",
        help=(
            "Explicitly acknowledge residual page-furniture warnings after "
            "Subagent or human review and stage the files anyway; requires "
            "--human-decision-id"
        ),
    )
    polish_validate_parser.add_argument(
        "--human-decision-id",
        help="Opaque identifier of the explicit human decision that acknowledged the warnings",
    )
    polish_validate_parser.set_defaults(func=_lazy_handler("pdf2epub.commands.markdown", "polish_validate_command"))

    repair_page_furniture_parser = subparsers.add_parser(
        "repair-page-furniture",
        help="Prepare a one-time Subagent repair for existing translated PDF Markdown",
        description=(
            "Snapshot current translated Markdown and create a scoped workspace-"
            "Subagent hand-off for removing confirmed page headers and footers."
        ),
    )
    repair_page_furniture_parser.add_argument(
        "--resume",
        action="store_true",
        help="Keep files already passed by repair-page-furniture-validate",
    )
    repair_page_furniture_parser.set_defaults(func=_lazy_handler("pdf2epub.commands.page_furniture", "repair_page_furniture_command"))

    repair_page_furniture_validate_parser = subparsers.add_parser(
        "repair-page-furniture-validate",
        help="Validate and stage the one-time page-furniture repair",
    )
    repair_page_furniture_validate_parser.set_defaults(
        func=_lazy_handler("pdf2epub.commands.page_furniture", "repair_page_furniture_validate_command")
    )

    # Translate subcommand
    translate_parser = subparsers.add_parser(
        "translate",
        help="Prepare polished Markdown for a translation Subagent",
        description="Create a local Subagent hand-off; does not call an API",
    )
    translate_parser.add_argument(
        "--source-language",
        help="Source language (default: from config or English)"
    )
    translate_parser.add_argument(
        "--target-language",
        help="Target language (default: from config or Chinese)"
    )
    translate_parser.add_argument(
        "--resume",
        action="store_true",
        help="Keep existing non-empty Subagent outputs and prepare only pending files",
    )
    translate_parser.add_argument(
        "--dry-run",
        action="store_true",
        help=(
            "With --resume, print pending reasons and worker batches without "
            "writing a manifest, prompt, hand-off, or dispatch lease; mutually "
            "exclusive with --refresh-checkpoints"
        ),
    )
    translate_parser.add_argument(
        "--refresh-checkpoints",
        action="store_true",
        help=(
            "Re-stamp receipts whose only context difference is a projection "
            "version; payload changes still require validate"
        ),
    )
    translate_parser.add_argument(
        "--retry-after-human-review",
        action="store_true",
        help=(
            "One explicit human adjudication: allow another Subagent retry after "
            "reviewing a persistent warning; requires --human-decision-id"
        ),
    )
    translate_parser.add_argument(
        "--human-decision-id",
        help="Opaque identifier of the explicit human decision recorded in review_escalation.json",
    )
    translate_parser.add_argument(
        "--skip-entities",
        action="store_true",
        help="Skip the translation glossary gate for a genuinely non-terminological task",
    )
    translate_parser.add_argument(
        "--confirm-no-active-sessions", action="store_true",
        help="Attest that no relevant workspace Subagent session is active (required when dynamic terminology is enabled)",
    )
    translate_parser.set_defaults(func=_lazy_handler("pdf2epub.commands.markdown", "translate_command"))

    translate_toc_parser = subparsers.add_parser(
        "translate-toc",
        help="Prepare the PDF TOC translation Subagent task",
        description="Create the independent JSON TOC translation hand-off; no API calls",
    )
    translate_toc_parser.add_argument(
        "--source-language",
        help="Source language (default: from config or English)",
    )
    translate_toc_parser.add_argument(
        "--target-language",
        help="Target language (default: from config or Chinese)",
    )
    translate_toc_parser.set_defaults(func=_lazy_handler("pdf2epub.commands.toc", "translate_toc_command"))

    translate_toc_validate_parser = subparsers.add_parser(
        "translate-toc-validate",
        help="Validate the translated PDF TOC JSON",
    )
    translate_toc_validate_parser.set_defaults(func=_lazy_handler("pdf2epub.commands.toc", "translate_toc_validate_command"))

    translate_validate_parser = subparsers.add_parser(
        "translate-validate",
        help="Validate and stage Subagent translation output (no API calls)",
    )
    translate_validate_parser.add_argument(
        "--file",
        help=(
            "Validate one Markdown unit and update its resumable checkpoint; "
            "book-level gates still require a later full validation"
        ),
    )
    translate_validate_parser.add_argument(
        "--fix-reference-heading",
        action="store_true",
        help=(
            "Repair only a high-confidence extra Markdown heading for a plain "
            "end-of-book references label"
        ),
    )
    translate_validate_parser.add_argument(
        "--allow-review-warnings",
        action="store_true",
        help=(
            "Explicitly acknowledge bilingual-review warnings after Subagent or "
            "human review and stage the files anyway; requires --human-decision-id"
        ),
    )
    translate_validate_parser.add_argument(
        "--human-decision-id",
        help="Opaque identifier of the explicit human decision that acknowledged the warnings",
    )
    translate_validate_parser.add_argument(
        "--final",
        action="store_true",
        help=(
            "Run book-level TOC heading binding even when translated files are "
            "still missing; normally this gate waits for complete output."
        ),
    )
    translate_validate_parser.add_argument(
        "--check-only",
        action="store_true",
        help=(
            "Run single-file validation without writing checkpoints, validated copies, "
            "or quarantine moves; requires --file."
        ),
    )
    translate_validate_parser.set_defaults(func=_lazy_handler("pdf2epub.commands.markdown", "translate_validate_command"))


def _register_special_unit_commands(subparsers) -> None:
    """Register controlled bibliography/index translation commands."""

    special_prepare_parser = subparsers.add_parser(
        "special-unit-prepare",
        help="Prepare an opt-in controlled bibliography or index translation",
        description="Create a strict file-scoped JSON hand-off; unsupported structures must use ordinary translate.",
    )
    special_prepare_parser.add_argument("--kind", required=True, choices=["bibliography", "index"])
    special_prepare_parser.add_argument("--file", required=True, help="Markdown filename inside the validated polished source directory")
    special_prepare_parser.add_argument("--skip-entities", action="store_true", help="Explicitly skip the entity glossary gate")
    special_prepare_parser.set_defaults(func=_lazy_handler("pdf2epub.commands.markdown", "special_unit_prepare_command"))

    special_apply_parser = subparsers.add_parser(
        "special-unit-apply",
        help="Validate and atomically assemble a controlled bibliography or index result",
    )
    special_apply_parser.add_argument("--kind", required=True, choices=["bibliography", "index"])
    special_apply_parser.add_argument("--file", required=True)
    special_apply_parser.set_defaults(func=_lazy_handler("pdf2epub.commands.markdown", "special_unit_apply_command"))


def _register_tex_commands(subparsers) -> None:
    """Register arXiv/TeX translation commands."""

    # arXiv / TeX whole-mode translation
    translate_arxiv_parser = subparsers.add_parser(
        "translate-arxiv",
        help="Prepare an arXiv/local TeX project for a translation Subagent",
        description=(
            "Download or copy a TeX source tree and create a local Subagent "
            "hand-off; no translation API is called."
        ),
    )
    translate_arxiv_parser.add_argument(
        "source",
        help="arXiv ID/URL, local source directory, archive, or main .tex file",
    )
    translate_arxiv_parser.add_argument(
        "--main-tex",
        help="Compilation entry point relative to the source root (auto-detected)",
    )
    translate_arxiv_parser.add_argument(
        "--output-dir",
        help="Run directory (default: output/arxiv/<source-id>)",
    )
    translate_arxiv_parser.add_argument(
        "--source-language",
        help="Source language (default: English)",
    )
    translate_arxiv_parser.add_argument(
        "--target-language",
        help="Target language (default: Simplified Chinese)",
    )
    translate_arxiv_parser.add_argument(
        "--unit-chars",
        type=int,
        help="Approximate characters per TeX transaction (default: 12000)",
    )
    translate_arxiv_parser.add_argument(
        "--compile-timeout",
        type=int,
        help="Seconds allowed for each full-project compile (default: 180)",
    )
    translate_arxiv_parser.add_argument(
        "--resume",
        action="store_true",
        help="Keep existing translated TeX unit files and prepare only pending units",
    )
    translate_arxiv_parser.set_defaults(func=_lazy_handler("pdf2epub.commands.tex", "translate_arxiv_command"))

    translate_arxiv_validate_parser = subparsers.add_parser(
        "translate-arxiv-validate",
        help="Compile a Subagent-edited TeX project locally (no API calls)",
    )
    translate_arxiv_validate_parser.add_argument(
        "--output-dir", required=True, help="Run directory created by translate-arxiv"
    )
    translate_arxiv_validate_parser.add_argument(
        "--compile-timeout", type=int, help="XeLaTeX timeout in seconds (default: 180)"
    )
    translate_arxiv_validate_parser.set_defaults(func=_lazy_handler("pdf2epub.commands.tex", "translate_arxiv_validate_command"))


def _register_entity_commands(subparsers) -> None:
    """Register entity extraction commands."""

    # Entity extraction subcommand
    entity_parser = subparsers.add_parser(
        "extract-entities",
        help="Prepare entity extraction for a translation Subagent",
        description=(
            "Create a local Subagent hand-off for extracting characters, "
            "places, and terms; no model API is called."
        )
    )
    entity_parser.add_argument(
        "-i", "--input",
        default=None,  # Will be resolved to book_folder/input.pdf in the command
        help="Path to input PDF file (default: output/<book_title>/input.pdf)"
    )
    entity_parser.add_argument(
        "--source-lang",
        default=None,
        help="Source language (default: from config or English)"
    )
    entity_parser.add_argument(
        "--target-lang",
        default=None,
        help="Target language (default: from config or Chinese)"
    )
    entity_parser.set_defaults(func=_lazy_handler("pdf2epub.commands.entities", "extract_entities_command"))

    aggregate = subparsers.add_parser(
        "extract-entities-aggregate", help="Validate entity proposals and prepare the final reviewer hand-off"
    )
    aggregate.set_defaults(func=_lazy_handler("pdf2epub.commands.entities", "extract_entities_aggregate_command"))

    entity_validate_parser = subparsers.add_parser(
        "extract-entities-validate",
        help="Validate entity JSON written by a Subagent",
        description="Validate the optional translation entity hand-off locally.",
    )
    entity_validate_parser.set_defaults(func=_lazy_handler("pdf2epub.commands.entities", "extract_entities_validate_command"))


def _register_build_commands(subparsers) -> None:
    """Register the PDF-to-EPUB build command."""

    # Build EPUB subcommand (toc_tree.json driven - new approach)
    build_epub_parser = subparsers.add_parser(
        "build-epub",
        help="Build EPUB from toc_tree.json structure (recommended)",
        description="Create EPUB file using toc_tree.json as the structure authority"
    )
    build_epub_parser.add_argument(
        "--translated",
        action="store_true",
        help="Build the source-language <code>.epub plus the translated EPUB from translated markdown"
    )
    build_epub_parser.add_argument(
        "--only-translated",
        "--target-only",
        dest="only_translated",
        action="store_true",
        help=(
            "Build only the translated EPUB; skip the source-language <code>.epub. "
            "Takes precedence over --translated."
        ),
    )
    build_epub_parser.add_argument(
        "--cover",
        help="Path to cover image file"
    )
    build_epub_parser.set_defaults(func=_lazy_handler("pdf2epub.commands.pdf", "build_epub_command"))


def _register_html_commands(subparsers) -> None:
    """Register EPUB/HTML translation, terminology memory, and build commands."""

    # HTML Prepare subcommand (pure local extraction and compression)
    html_prepare_parser = subparsers.add_parser(
        "html-prepare",
        help="Extract and prepare compressed HTML units from EPUB (pure local, no LLM)",
        description="Extract XHTML from EPUB and compress into units for translation."
    )
    html_prepare_parser.add_argument(
        "-i", "--input",
        help="Input file: EPUB, AZW3, or MOBI (default: output/<book_title>/input.epub)"
    )
    html_prepare_parser.add_argument(
        "--source-language",
        help="Source language (default: from EPUB metadata or Japanese)"
    )
    html_prepare_parser.add_argument(
        "--target-language",
        help="Target language (default: from config or Chinese)"
    )
    html_prepare_parser.add_argument(
        "--resume",
        action="store_true",
        help="Keep existing translated HTML units and prepare only pending files",
    )
    html_prepare_parser.add_argument(
        "--skip-entities",
        action="store_true",
        help="Skip EPUB book-wide terminology extraction (external glossaries still apply)",
    )
    html_prepare_parser.add_argument(
        "--confirm-no-active-sessions", action="store_true",
        help="Attest that no relevant workspace Subagent session is active (required when dynamic terminology is enabled)",
    )
    html_prepare_parser.set_defaults(func=_lazy_handler("pdf2epub.commands.html", "html_prepare_command"))

    term_review_parser = subparsers.add_parser(
        "term-memory-review-prepare",
        help="Prepare a scoped human review packet for validated terminology candidates",
    )
    term_review_parser.add_argument("--task", choices=["translate", "translate-html"], default="translate")
    term_review_parser.add_argument("--wave", type=int, help="Select one completed dispatch wave; omitted collects all currently validated candidate sidecars")
    term_review_parser.add_argument(
        "--consistency-only-file", action="append", default=[], metavar="FILE",
        help="Prepare a consistency-only review for a retranslated file with a current single-file validation checkpoint; repeat for multiple files",
    )
    term_review_parser.add_argument("--confirm-no-active-sessions", action="store_true")
    term_review_parser.set_defaults(func=_lazy_handler("pdf2epub.commands.terminology_memory", "review_prepare_command"))

    term_publish_parser = subparsers.add_parser(
        "term-memory-publish",
        help="Publish an approved terminology memory review with parent snapshot CAS",
    )
    term_publish_parser.add_argument("--task", choices=["translate", "translate-html"], default="translate")
    term_publish_parser.add_argument("--wave", type=int, help="Expected dispatch wave recorded in the prepared review manifest")
    term_publish_parser.add_argument("--review", required=True, help="Reviewer-produced JSON contract path")
    term_publish_parser.add_argument("--confirm-no-active-sessions", action="store_true")
    term_publish_parser.set_defaults(func=_lazy_handler("pdf2epub.commands.terminology_memory", "publish_command"))

    # HTML Validate subcommand (pure local validation)
    html_validate_parser = subparsers.add_parser(
        "html-validate",
        help="Validate translated compressed units against originals (pure local, no LLM)",
        description="Validate that all units are translated with matching line counts and intact HTML tag structures."
    )
    html_validate_parser.add_argument(
        "-i", "--input",
        help="Input file: EPUB, AZW3, or MOBI (default: output/<book_title>/input.epub)"
    )
    html_validate_parser.add_argument(
        "--file",
        help="Validate one compressed translation unit only (for example 20_Chapter1.md); skips book-level checks",
    )
    html_validate_parser.set_defaults(func=_lazy_handler("pdf2epub.commands.html", "html_validate_command"))

    html_skeleton_retry_parser = subparsers.add_parser(
        "html-skeleton-retry",
        help="Prepare one complex HTML unit for protected-token retry translation",
    )
    html_skeleton_retry_parser.add_argument("--file", required=True)
    html_skeleton_retry_parser.add_argument("--resume", action="store_true")
    html_skeleton_retry_parser.set_defaults(func=_lazy_handler("pdf2epub.commands.html", "html_skeleton_retry_command"))

    html_skeleton_restore_parser = subparsers.add_parser(
        "html-skeleton-restore",
        help="Restore a completed protected-token HTML retry into the normal target",
    )
    html_skeleton_restore_parser.add_argument("--file", required=True)
    html_skeleton_restore_parser.set_defaults(func=_lazy_handler("pdf2epub.commands.html", "html_skeleton_restore_command"))

    # Build HTML EPUB subcommand (rebuild EPUB with translated HTML)
    build_html_epub_parser = subparsers.add_parser(
        "build-html-epub",
        help="Build EPUB from translated HTML (preserves original formatting)",
        description="Rebuild EPUB by replacing XHTML content with translations. AZW3/MOBI auto-converted."
    )
    build_html_epub_parser.add_argument(
        "-i", "--input",
        help="Input file: EPUB, AZW3, or MOBI (default: output/<book_title>/input.epub)"
    )
    build_html_epub_parser.add_argument(
        "-o", "--output",
        help="Path to output EPUB file (default: <book_title>_translated.epub)"
    )
    build_html_epub_parser.add_argument(
        "--allow-partial",
        action="store_true",
        help="Build despite missing/invalid units or metadata (unsafe; for previews only)",
    )
    build_html_epub_parser.add_argument(
        "--allow-navigation-warnings",
        action="store_true",
        help=(
            "Build despite NCX/nav update warnings after reviewing the navigation report "
            "(unsafe; explicit acknowledgement required)"
        ),
    )
    build_html_epub_parser.set_defaults(func=_lazy_handler("pdf2epub.commands.html", "build_html_epub_command"))


def _register_novel_commands(subparsers) -> None:
    """Register light-novel translation commands."""

    # Novel Translation subcommand (text-mode for light novels)
    translate_novel_parser = subparsers.add_parser(
        "translate-novel",
        help="Prepare light-novel EPUB for a translation Subagent",
        description="Extract light-novel text and create a local Subagent hand-off."
    )
    translate_novel_parser.add_argument(
        "-i", "--input",
        help="Input EPUB file"
    )
    translate_novel_parser.add_argument(
        "--source-language",
        help="Source language (default: Japanese)"
    )
    translate_novel_parser.add_argument(
        "--target-language",
        help="Target language (default: from config or Chinese)"
    )
    translate_novel_parser.add_argument(
        "--resume",
        action="store_true",
        help="Keep existing translated novel units and prepare only pending files",
    )
    translate_novel_parser.set_defaults(func=_lazy_handler("pdf2epub.commands.novel", "translate_novel_command"))

    translate_novel_validate_parser = subparsers.add_parser(
        "translate-novel-validate",
        help="Validate Subagent light-novel output (no API calls)",
    )
    translate_novel_validate_parser.set_defaults(func=_lazy_handler("pdf2epub.commands.novel", "translate_novel_validate_command"))

    # Build Novel EPUB subcommand (rebuild from translated text, no re-translation)
    build_novel_epub_parser = subparsers.add_parser(
        "build-novel-epub",
        help="Build EPUB from validated Subagent novel text",
        description="Rebuild EPUB only after translate-novel-validate succeeds."
    )
    build_novel_epub_parser.set_defaults(func=_lazy_handler("pdf2epub.commands.novel", "build_novel_epub_command"))


__all__ = ["register_command_parsers"]
