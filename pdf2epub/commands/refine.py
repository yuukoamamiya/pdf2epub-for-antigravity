"""PDF structure refinement command handlers.

TOC hand-off preparation and local unit generation are deterministic workflow
steps; structural judgment remains delegated to the workspace Subagent.
"""

import json

from loguru import logger

from pdf2epub.commands.runtime import load_book_context
from pdf2epub.ocr_correction import select_refinement_pages
from pdf2epub.ocr_progress import assess_progress


def _ocr_readiness(output_dir):
    """Read the current physical page status without creating a log."""
    probe = {}
    probe_path = output_dir / "pdf_text_probe.json"
    if probe_path.is_file():
        try:
            probe = json.loads(probe_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            probe = {}
    return assess_progress(
        output_dir / "pages",
        expected_total_pages=probe.get("page_count"),
        expected_source_sha256=probe.get("source_sha256"),
        require_sidecars=True,
    )


def _require_complete_ocr(output_dir) -> bool:
    """Stop structure work until the physical OCR page set is complete."""
    report = _ocr_readiness(output_dir)
    if report["ready"]:
        return True
    logger.error("OCR is incomplete; structure refinement is blocked")
    for error in report["errors"][:10]:
        logger.error(f"OCR readiness: {error}")
    return False


def _select_refinement_pages(output_dir, config):
    try:
        return select_refinement_pages(
            output_dir,
            require_correction=True,
            config=config,
        )
    except ValueError as exc:
        logger.error(str(exc))
        return None, None


def refine_command(args):
    """Prepare the PDF structure task for an Antigravity Subagent."""
    return refine_prepare_command(args)


def refine_prepare_command(args):
    """Prepare a PDF TOC task for an Antigravity workspace subagent."""
    from pdf2epub.refine.subagent_workflow import prepare_refine_subagent

    context = load_book_context(args, "refine-prepare")
    if context is None:
        return 1
    config = context.config
    book_title = context.book_title
    output_dir = context.output_dir
    if not _require_complete_ocr(output_dir):
        return 1
    pages_dir, _page_source_kind = _select_refinement_pages(output_dir, config)
    if pages_dir is None:
        return 1
    refine_config = config.get("refine", {})
    max_tokens = args.max_tokens or refine_config.get("max_tokens", 8000)
    try:
        paths = prepare_refine_subagent(
            output_dir,
            book_title,
            max_tokens,
            config=config,
            pages_dir=pages_dir,
        )
    except Exception as exc:
        logger.error(f"Could not prepare refine task: {exc}")
        return 1

    logger.success(f"Wrote subagent prompt: {paths['prompt']}")
    logger.success(f"Wrote subagent manifest: {paths['manifest']}")
    logger.success(f"Wrote TOC candidate inventory: {paths['candidates']}")
    logger.success(f"Wrote TOC review manifest: {paths['structure_review_manifest']}")
    manifest = json.loads(paths["manifest"].read_text(encoding="utf-8"))
    if (manifest.get("review_recovery") or {}).get("status") == "reused":
        logger.info("目录决定已复用，无需重新派发。完成插图校验及应用后运行 refine-local --resume。")
        return 0
    logger.info(
        "refine-prepare 与 illustration-prepare 可并行执行：两者只读 pages/ 与版面 sidecar，"
        "illustration-prepare 不以 toc_tree.json 为前提（TOC 只启用封面快速通道）。"
        "请让工作区 Subagent 阅读 refine_subagent_prompt.md 和 toc_heading_candidates.json，"
        "逐页复核并在同一目录写入 toc_tree.json 与 toc_structure_decisions.json；同时可运行 "
        "pdf2epub illustration-prepare，并在有候选时交给工作区 Subagent。"
    )
    logger.info(
        "两条轨道都完成后运行 illustration-validate → illustration-apply，再运行 "
        "pdf2epub refine-local --resume；refine-local 合并时会同时校验 TOC structure receipt "
        "与 illustration binding receipt，缺一即阻断。"
    )
    return 0


def refine_validate_command(args):
    """Check the reviewed tree and preview the same heading edits as refine-local."""
    from pdf2epub.refine.validation import RefinementValidation, validate_refinement

    result = RefinementValidation()
    try:
        context = load_book_context(args, "refine-validate", init_logging=False)
        if context is None:
            raise ValueError("A valid PDF book configuration with a title is required")
        readiness = _ocr_readiness(context.output_dir)
        if not readiness["ready"]:
            result.record("inputs", readiness["errors"])
        else:
            pages_dir, _ = select_refinement_pages(
                context.output_dir, require_correction=True, config=context.config
            )
            result = validate_refinement(context.output_dir, pages_dir, context.config)
    except (OSError, ValueError, TypeError) as exc:
        result.record("inputs", [str(exc)])
    report = result.report
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    elif report["status"] == "passed":
        logger.success("TOC structure and heading preview passed. No files were written.")
    else:
        for item in report["errors"]:
            logger.error(f"{item['stage']}: {item['message']}")
    return 0 if report["status"] == "passed" else 1


def refine_local_command(args):
    """Consume a subagent TOC and generate PDF work units without an LLM."""
    from pdf2epub.refine import RefinedBreakdown

    context = load_book_context(args, "refine-local")
    if context is None:
        return 1
    config = context.config
    book_title = context.book_title
    output_dir = context.output_dir
    if not _require_complete_ocr(output_dir):
        return 1
    pages_dir, _page_source_kind = _select_refinement_pages(output_dir, config)
    if pages_dir is None:
        return 1
    refine_config = config.get("refine", {})
    max_tokens = args.max_tokens or refine_config.get("max_tokens", 8000)
    try:
        refiner = RefinedBreakdown(
            config=config,
            max_tokens=max_tokens,
        )
        units = refiner.process_from_toc(
            pdf_path=output_dir / "input.pdf",
            output_dir=output_dir,
            book_title=book_title,
            resume=args.resume,
            pages_dir=pages_dir,
        )
    except Exception as exc:
        logger.error(f"Local refine failed: {exc}")
        return 1

    logger.success(f"Local refine complete: {len(units)} units generated")
    from pdf2epub.refine.boundary_preview import write_boundary_preview

    try:
        preview = write_boundary_preview(output_dir, pages_dir)
    except (OSError, UnicodeError, ValueError) as exc:
        logger.warning(f"Boundary preview could not be built: {exc}")
    else:
        count = int(preview.get("suspect_count") or 0)
        if count:
            logger.warning(
                f"Boundary preview: {count} suspect cross-page join(s); "
                "polish should verify them (see refine_boundary_preview.json)"
            )
        else:
            logger.info("Boundary preview: no suspect cross-page joins")
    return 0


def illustration_prepare_command(args):
    """Prepare a compact full-page illustration review hand-off."""
    from pdf2epub.refine.illustration_prepare import prepare_illustration_subagent

    context = load_book_context(args, "illustration-prepare")
    if context is None:
        return 1
    if not _require_complete_ocr(context.output_dir):
        return 1
    illustration_config = context.config.get("illustration", {})
    if not isinstance(illustration_config, dict):
        illustration_config = {}
    review_dpi = getattr(args, "review_dpi", None)
    if review_dpi is None:
        review_dpi = illustration_config.get("review_dpi", 150)
    large_block_area = getattr(args, "large_block_area", None)
    if large_block_area is None:
        large_block_area = illustration_config.get("large_block_area", 0.55)
    max_text_chars = getattr(args, "max_text_chars", None)
    if max_text_chars is None:
        max_text_chars = illustration_config.get("max_text_chars", 180)
    try:
        paths = prepare_illustration_subagent(
            context.output_dir,
            book_title=context.book_title,
            config=context.config,
            review_dpi=review_dpi,
            large_block_area=large_block_area,
            max_text_chars=max_text_chars,
        )
    except Exception as exc:
        logger.error(f"Could not prepare illustration task: {exc}")
        return 1

    manifest = json.loads(paths["manifest"].read_text(encoding="utf-8"))
    candidate_count = len(manifest.get("candidate_pages", []) or [])
    review_count = len(manifest.get("review_pages", []) or [])
    if not (context.output_dir / "toc_tree.json").is_file():
        logger.info(
            "toc_tree.json 尚不存在；illustration-prepare 只使用 pages/ 与 sidecar，"
            "因此可与 refine-prepare/目录 Subagent 并行。缺少 TOC 时只会关闭封面确定性快速通道。"
        )
    logger.success(f"Wrote illustration candidate report: {paths['report']}")
    logger.success(f"Wrote illustration subagent manifest: {paths['manifest']}")
    logger.success(f"Wrote illustration subagent prompt: {paths['prompt']}")
    if (manifest.get("review_recovery") or {}).get("status") == "reused":
        logger.info("插图决定已复用，无需重新派发。仍须运行 illustration-validate 和 illustration-apply。")
    elif manifest.get("status") == "pending_review":
        logger.info(
            f"候选整页插图 {candidate_count} 页（复核窗口 review_pages {review_count} 页）："
            "请让工作区 Subagent 只复核 illustration_subagent_prompt.md 列出的候选页，"
            "并写入 illustration_decisions.json。"
        )
    elif manifest.get("status") == "auto_resolved":
        logger.info(
            f"封面候选 {candidate_count} 页满足确定性规则，已生成带哈希绑定的 "
            "illustration_decisions.json；无需启动 Subagent。"
        )
    else:
        logger.info(
            f"没有需要复核的整页插图候选（candidate_pages {candidate_count} 页）；"
            "illustration-validate 将生成空绑定，无需 illustration_decisions.json。"
        )
    return 0


def illustration_validate_command(args):
    """Validate the compact full-page illustration decisions."""
    from pdf2epub.refine.illustration_prepare import validate_illustration_decisions

    context = load_book_context(args, "illustration-validate")
    if context is None:
        return 1
    try:
        report = validate_illustration_decisions(
            context.output_dir,
            config=context.config,
        )
    except Exception as exc:
        logger.error(f"Could not validate illustration decisions: {exc}")
        return 1
    if report.get("valid"):
        logger.success("Full-page illustration decisions validated")
        return 0
    logger.error(f"Illustration validation status: {report.get('status', 'invalid')}")
    for error in report.get("errors", [])[:10]:
        logger.error(f"Illustration review: {error}")
    return 1


def illustration_apply_command(args):
    """Materialize validated full-page illustration bindings."""
    from pdf2epub.refine.illustration_prepare import apply_illustration_bindings

    context = load_book_context(args, "illustration-apply")
    if context is None:
        return 1
    try:
        report = apply_illustration_bindings(
            context.output_dir,
            config=context.config,
        )
    except Exception as exc:
        logger.error(f"Could not apply illustration bindings: {exc}")
        return 1
    if report.get("valid"):
        logger.success(
            f"Wrote illustration bindings: {context.output_dir / 'illustration_bindings.json'} "
            f"({len(report.get('bindings', []))} full-page insert(s))"
        )
        return 0
    logger.error("Illustration bindings were not applied because validation failed")
    for error in report.get("errors", [])[:10]:
        logger.error(f"Illustration binding: {error}")
    return 1


def footnote_prepare_command(args):
    """Prepare a compact layout-only footnote review hand-off.

    The local step reads OCR layout sidecars and never rewrites Markdown.  A
    workspace Subagent is needed only for ambiguous block assignments.
    """
    from pdf2epub.refine.footnote_handoff import prepare_footnote_subagent

    context = load_book_context(args, "footnote-prepare")
    if context is None:
        return 1
    output_dir = context.output_dir
    bottom_ratio = getattr(args, "bottom_ratio", None)
    bottom_intersection_ratio = getattr(args, "bottom_intersection_ratio", None)
    context_blocks = getattr(args, "context_blocks", None)
    native_max_font_ratio = getattr(args, "native_max_font_ratio", None)
    if getattr(args, "scan_only", False):
        # Parallel structure track: scan pages/+sidecars while the TOC
        # Subagent is still running.  No decisions, scope, or refine-local
        # output is required; the later footnote-prepare reuses this scan and
        # adds unit scope.
        from pdf2epub.refine.footnote_handoff import scan_footnote_candidates

        try:
            report = scan_footnote_candidates(
                output_dir,
                book_title=context.book_title,
                config=context.config,
                bottom_ratio=bottom_ratio,
                bottom_intersection_ratio=bottom_intersection_ratio,
                context_blocks=context_blocks,
                native_max_font_ratio=native_max_font_ratio,
            )
        except Exception as exc:
            logger.error(f"Could not scan footnote candidates: {exc}")
            return 1
        _log_footnote_mode_warnings(report.get("warnings", []))
        logger.success(
            "Wrote pre-refine footnote candidate scan: "
            f"{output_dir / 'footnote_candidates.json'}"
        )
        logger.info(
            "Scan-only dry run: no footnote decisions or normalized source were written. "
            "After refine-local, rerun footnote-prepare to bind candidates to refined units."
        )
        return 0
    if not (output_dir / "toc_tree.json").is_file():
        logger.error("footnote-prepare requires toc_tree.json; run refine-local first")
        return 1
    if not (output_dir / "ocr_markdown").is_dir():
        logger.error("footnote-prepare requires ocr_markdown; run refine-local first")
        return 1

    # Let the preparation layer resolve the config. The CLI flag is an
    # explicit override for this command only.
    auto_accept = False if bool(getattr(args, "review_all", False)) else None
    try:
        paths = prepare_footnote_subagent(
            output_dir,
            book_title=context.book_title,
            config=context.config,
            bottom_ratio=bottom_ratio,
            bottom_intersection_ratio=bottom_intersection_ratio,
            context_blocks=context_blocks,
            auto_accept=auto_accept,
            native_max_font_ratio=native_max_font_ratio,
        )
    except Exception as exc:
        logger.error(f"Could not prepare footnote task: {exc}")
        return 1

    manifest = json.loads(paths["manifest"].read_text(encoding="utf-8"))
    _log_footnote_mode_warnings(manifest.get("warnings", []))
    logger.success(f"Wrote footnote candidate report: {paths['report']}")
    logger.success(f"Wrote footnote subagent manifest: {paths['manifest']}")
    logger.success(f"Wrote footnote subagent prompt: {paths['prompt']}")
    if manifest.get("worker_handoffs"):
        logger.info(
            "运行 dispatch-plan --task footnote 查看分片，仅派发待处理任务。"
            "完成后依次运行 footnote-merge、footnote-validate 和 footnote-apply。"
        )
    elif manifest["status"] == "pending_review":
        logger.info(
            "请让工作区 Subagent 只复核 footnote_subagent_prompt.md 和 "
            "footnote_visual_audit_manifest.json 中列出的异常区域，并写入 "
            "footnote_decisions.json。"
        )
    else:
        logger.info("脚注候选均达到本地预筛选条件，本次不需要 Subagent 复核。")
    return 0


def footnote_merge_command(args):
    """Assemble scoped reviews without certifying or applying the result."""
    from pdf2epub.refine.footnote_shards import merge_footnote_decisions

    context = load_book_context(args, "footnote-merge")
    if context is None:
        return 1
    try:
        result = merge_footnote_decisions(context.output_dir, config=context.config)
    except (OSError, ValueError) as exc:
        logger.error("Could not merge footnote reviews: {}", exc)
        return 1
    logger.info("Footnote review merge: {}. Run footnote-validate next.", result)
    return 0 if result.get("valid") else 1


def footnote_validate_command(args):
    """Validate the Subagent's compact footnote layout decisions."""
    from pdf2epub.refine.footnote_validation import validate_footnote_decisions

    context = load_book_context(args, "footnote-validate")
    if context is None:
        return 1
    try:
        report = validate_footnote_decisions(
            context.output_dir,
            config=context.config,
        )
    except Exception as exc:
        logger.error(f"Could not validate footnote decisions: {exc}")
        return 1
    _log_footnote_mode_warnings(report.get("warnings", []))
    if report.get("valid"):
        logger.success("Footnote layout decisions validated")
        return 0
    logger.error(f"Footnote layout validation status: {report.get('status', 'invalid')}")
    for error in report.get("errors", [])[:10]:
        logger.error(f"Footnote layout: {error}")
    for item in report.get("human_review_required", [])[:10]:
        logger.error(f"Footnote layout requires human review: {item}")
    return 1


def footnote_apply_command(args):
    """Materialize validated page footnotes at logical chapter ends."""
    from pdf2epub.refine.footnote_apply import apply_footnote_normalization

    context = load_book_context(args, "footnote-apply")
    if context is None:
        return 1
    try:
        report = apply_footnote_normalization(
            context.output_dir,
            config=context.config,
        )
    except Exception as exc:
        logger.error(f"Could not apply footnote normalization: {exc}")
        return 1
    _log_footnote_mode_warnings(report.get("warnings", []))
    if report.get("valid"):
        logger.success(
            f"Wrote chapter-end footnote source: "
            f"{context.output_dir / 'footnote_normalized'} "
            f"({report.get('moved_count', 0)} moved, "
            f"{sum(report.get('preserved_roles', {}).values())} preserved citations/references)"
        )
        return 0
    logger.error("Footnote normalization requires review; original OCR Markdown was preserved")
    for error in report.get("errors", [])[:10]:
        logger.error(f"Footnote normalization: {error}")
    return 1


def _log_footnote_mode_warnings(warnings):
    """Print persisted mode warnings at each footnote stage boundary."""
    for item in warnings if isinstance(warnings, list) else []:
        if isinstance(item, dict) and item.get("message"):
            logger.warning(str(item["message"]))
