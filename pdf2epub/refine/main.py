"""Deterministic local half of the PDF refinement workflow."""

import json
import hashlib
from pdf2epub.workflow_contracts import sha256_file
import re
import shutil
from copy import copy
from pathlib import Path
from typing import Any, List, Dict, Mapping
from loguru import logger
import tiktoken

from ..utils.unit_id import generate_unit_id
from ..utils.fingerprints import pages_fingerprint
from ..workflow_contracts import atomic_write_json, schema_major_matches
from .toc_tree import TOCNode, dict_list_to_toc_tree
from .page_merger import PageMerger
from .subagent_workflow import page_numbers, validate_toc_tree_data
from .toc_structure_review import create_structure_review_snapshot, selected_page_source_kind, validate_structure_review
from .pagination import build_pagination_map
from .toc_sanitization import sanitize_toc_titles
from .unit_splitter import split_markdown_unit
from .footnote_stitcher import scan_boundary_footnotes
from .illustration_prepare import load_current_illustration_pages
from .pdf_evidence import write_evidence_receipt
from ..utils.ocr_artifacts import (
    clean_ocr_page_artifacts,
)

# Initialize tokenizer
tokenizer = tiktoken.get_encoding("cl100k_base")


REFINE_CHECKPOINT_SCHEMA = 7
PAGE_MERGER_POLICY_VERSION = "reviewed-heading-materialization-v4"
DEFAULT_OVERSIZED_SPLIT_THRESHOLD = 15_000
DEFAULT_OVERSIZED_SPLIT_TARGET = 12_000
DEFAULT_OVERSIZED_SPLIT_TYPES = ("all",)
DEFAULT_OVERSIZED_SPLIT_THRESHOLDS_BY_TYPE = {"index": 6_000}
DEFAULT_OVERSIZED_SPLIT_TARGETS_BY_TYPE = {"index": 4_500}

# Kept as a compatibility alias for callers that imported the old private
# helper; the implementation now lives in one shared utility.
_pages_fingerprint = pages_fingerprint


def _checkpoint_matches(
    checkpoint: Any,
    source_fingerprint: Any,
) -> bool:
    """Compare resume fingerprints, allowing a checkpoint schema minor bump."""
    if not isinstance(checkpoint, Mapping) or not isinstance(source_fingerprint, Mapping):
        return False
    if not schema_major_matches(
        checkpoint.get("schema"), source_fingerprint.get("schema")
    ):
        return False
    return {
        key: value for key, value in checkpoint.items() if key != "schema"
    } == {
        key: value for key, value in source_fingerprint.items() if key != "schema"
    }


def _insert_toc_chapter(toc_tree: List[TOCNode], toc_info: Dict) -> TOCNode:
    """Insert an authoritative TOC range without letting body nodes start in it."""
    toc_chapter = TOCNode(
        title="Table of Contents",
        level=1,
        start_page=toc_info['start_page'],
        end_page=toc_info['end_page'],
        children=[],
        chapter_type="toc",
    )
    for chapter in toc_tree:
        if (
            toc_chapter.start_page
            <= chapter.start_page
            <= toc_chapter.end_page
        ):
            chapter.start_page = toc_chapter.end_page + 1
            if chapter.end_page < chapter.start_page:
                chapter.end_page = chapter.start_page
    for index, chapter in enumerate(toc_tree):
        if chapter.start_page >= toc_chapter.start_page:
            toc_tree.insert(index, toc_chapter)
            break
    else:
        toc_tree.append(toc_chapter)
    return toc_chapter


class RefinedBreakdown:
    """Validate a Subagent TOC and generate local Markdown work units."""

    def __init__(
        self,
        config: Dict,
        max_tokens: int = None,
    ):
        """
        Initialize the refined breakdown processor.

        Args:
            config: Configuration dict (from config.yaml)
            max_tokens: Maximum tokens per unit (LLM limit). If None, uses model limit from config.
        """
        self.config = config
        refine_config = config.get("refine", {})
        if not isinstance(refine_config, dict):
            refine_config = {}
        self.max_tokens = max_tokens or refine_config.get("max_tokens", 8000)

        raw_granularity = refine_config.get("unit_granularity", "leaf")
        if raw_granularity in (None, "leaf"):
            self.unit_depth: int | None = None
        elif raw_granularity == "top_level":
            self.unit_depth = 1
        else:
            try:
                unit_depth = int(raw_granularity)
            except (TypeError, ValueError) as exc:
                raise ValueError(
                    "refine.unit_granularity must be 'leaf', 'top_level', or a positive integer"
                ) from exc
            if unit_depth < 1:
                raise ValueError("refine.unit_granularity must be at least 1")
            self.unit_depth = unit_depth

        self.page_merger = PageMerger()
        split_config = refine_config.get("oversized_unit_split", {})
        if not isinstance(split_config, dict):
            split_config = {}
        self.oversized_split_enabled = split_config.get("enabled", True) is not False
        subagent_config = config.get("subagent", {})
        batching = subagent_config.get("batching", {}) if isinstance(subagent_config, dict) else {}
        if not isinstance(batching, dict):
            batching = {}
        configured_byte_budget = (
            batching.get("single_file_max_bytes")
        )
        self.split_budget_bytes = min(
            30_000, self._positive_int(configured_byte_budget, 30_000)
        )
        self.split_budget_tokens = self._positive_int(
            batching.get("max_source_tokens"),
            DEFAULT_OVERSIZED_SPLIT_TARGET,
        )
        self.oversized_split_threshold = self._positive_int(
            split_config.get("threshold_tokens"), DEFAULT_OVERSIZED_SPLIT_THRESHOLD
        )
        configured_target = split_config.get("target_tokens")
        if configured_target is None:
            subagent_config = config.get("subagent", {})
            batching = subagent_config.get("batching", {}) if isinstance(subagent_config, dict) else {}
            configured_target = batching.get("max_source_tokens") if isinstance(batching, dict) else None
        self.oversized_split_target = self._positive_int(
            configured_target, DEFAULT_OVERSIZED_SPLIT_TARGET
        )
        if self.oversized_split_target >= self.oversized_split_threshold:
            self.oversized_split_target = max(1, self.oversized_split_threshold - 1)
        # New configurations split every oversized refined unit by default.
        # Keep an explicit ``types`` list as an escape hatch for older books
        # that intentionally only split notes/bibliographies/indexes.
        configured_types = split_config.get("types", list(DEFAULT_OVERSIZED_SPLIT_TYPES))
        if not isinstance(configured_types, list):
            configured_types = list(DEFAULT_OVERSIZED_SPLIT_TYPES)
        self.oversized_split_types = tuple(
            sorted({str(value).strip().lower() for value in configured_types if str(value).strip()})
        ) or DEFAULT_OVERSIZED_SPLIT_TYPES
        configured_thresholds = split_config.get("threshold_tokens_by_type", {})
        if not isinstance(configured_thresholds, dict):
            configured_thresholds = {}
        configured_targets = split_config.get("target_tokens_by_type", {})
        if not isinstance(configured_targets, dict):
            configured_targets = {}
        self.oversized_split_thresholds_by_type = {
            str(role).strip().lower(): self._positive_int(value, default)
            for role, default in DEFAULT_OVERSIZED_SPLIT_THRESHOLDS_BY_TYPE.items()
            for value in [configured_thresholds.get(role, default)]
            if str(role).strip()
        }
        self.oversized_split_targets_by_type = {
            str(role).strip().lower(): self._positive_int(value, default)
            for role, default in DEFAULT_OVERSIZED_SPLIT_TARGETS_BY_TYPE.items()
            for value in [configured_targets.get(role, default)]
            if str(role).strip()
        }
        for role, value in configured_thresholds.items():
            normalized_role = str(role).strip().lower()
            if normalized_role:
                self.oversized_split_thresholds_by_type[normalized_role] = self._positive_int(
                    value, self.oversized_split_threshold
                )
        for role, value in configured_targets.items():
            normalized_role = str(role).strip().lower()
            if normalized_role:
                self.oversized_split_targets_by_type[normalized_role] = self._positive_int(
                    value, self.oversized_split_target
                )
        for role, target in list(self.oversized_split_targets_by_type.items()):
            threshold = self.oversized_split_thresholds_by_type.get(
                role, self.oversized_split_threshold
            )
            if target >= threshold:
                self.oversized_split_targets_by_type[role] = max(1, threshold - 1)

    @staticmethod
    def _positive_int(value: Any, default: int) -> int:
        try:
            value = int(value)
        except (TypeError, ValueError):
            return default
        return value if value > 0 else default

    @property
    def split_policy(self) -> Dict[str, Any]:
        """Return the policy that must participate in resume fingerprints."""
        return {
            "enabled": self.oversized_split_enabled,
            "threshold_tokens": self.oversized_split_threshold,
            "target_tokens": self.oversized_split_target,
            "types": list(self.oversized_split_types),
            "threshold_tokens_by_type": self.oversized_split_thresholds_by_type,
            "target_tokens_by_type": self.oversized_split_targets_by_type,
            "budget_tokens": self.split_budget_tokens,
            "budget_bytes": self.split_budget_bytes,
            "tail_balance_policy": "merge-or-rebalance-under-budget-v1",
        }

    def process_from_toc(
        self,
        pdf_path: Path,
        output_dir: Path,
        book_title: str,
        resume: bool = False,
        pages_dir: Path = None,
    ) -> List[Dict]:
        """Generate units from a subagent-produced ``toc_tree.json`` locally.

        This is the second half of the Subagent workflow.  It validates the
        hand-off, estimates tokens, merges OCR pages, and writes the
        ``ocr_markdown`` artifacts used by the local build pipeline.
        """
        output_dir.mkdir(parents=True, exist_ok=True)
        pages_dir = Path(pages_dir) if pages_dir is not None else output_dir / "pages"
        available = page_numbers(pages_dir)
        if not available:
            raise ValueError(f"Pages not found in {pages_dir}. Run 'pdf2epub ocr-pages' first.")

        toc_tree_file = output_dir / "toc_tree.json"
        if not toc_tree_file.exists():
            raise ValueError(
                f"{toc_tree_file} not found. Run 'pdf2epub refine-prepare', "
                "then ask the Antigravity subagent to write it."
            )
        try:
            toc_data = json.loads(toc_tree_file.read_text(encoding="utf-8"))
        except json.JSONDecodeError as exc:
            raise ValueError(f"Invalid TOC JSON: {exc}") from exc

        review_manifest_path = output_dir / "toc_structure_review_manifest.json"
        prepare_manifest_path = output_dir / "refine_subagent_manifest.json"
        if not prepare_manifest_path.is_file() or not review_manifest_path.is_file():
            raise ValueError(
                "Modern TOC structure review is required; run refine-prepare and "
                "complete toc_tree.json plus toc_structure_decisions.json"
            )
        try:
            prepare_manifest = json.loads(prepare_manifest_path.read_text(encoding="utf-8"))
        except json.JSONDecodeError as exc:
            raise ValueError("refine_subagent_manifest.json is invalid; rerun refine-prepare") from exc
        if not isinstance(prepare_manifest, dict) or not isinstance(prepare_manifest.get("structure_review"), dict):
            raise ValueError("TOC review contract is missing from refine_subagent_manifest.json; rerun refine-prepare")
        try:
            review_manifest = json.loads(review_manifest_path.read_text(encoding="utf-8"))
        except json.JSONDecodeError as exc:
            raise ValueError("toc_structure_review_manifest.json is invalid; rerun refine-prepare") from exc
        if prepare_manifest["structure_review"] != review_manifest:
            raise ValueError("TOC structure review manifest differs from refine_subagent_manifest.json; rerun refine-prepare")
        errors = validate_toc_tree_data(toc_data, max(available), available)
        if errors:
            raise ValueError("Invalid subagent TOC: " + "; ".join(errors[:10]))

        # The Subagent's TOC can inherit a right-aligned printed page number
        # from the scan (for example, ``Chapter title 197``).  Regenerate the
        # local page-label evidence from the current OCR pages, then remove a
        # suffix only when that physical page also contains the title without
        # the suffix.  The report and TOC hash make this deterministic change
        # visible to resume/checkpoint logic.
        pagination_map_path = output_dir / "pagination_map.json"
        build_pagination_map(pages_dir, pagination_map_path)
        original_toc_bytes = toc_tree_file.read_bytes()
        normalized_toc_data, normalization_report = sanitize_toc_titles(
            toc_data,
            pages_dir,
            pagination_map_path,
        )
        normalized_errors = validate_toc_tree_data(
            normalized_toc_data,
            max(available),
            available,
        )
        if normalized_errors:
            raise ValueError(
                "Invalid normalized TOC: " + "; ".join(normalized_errors[:10])
            )

        # Recompute current source evidence without rewriting review artifacts.
        # Validate after deterministic page-label sanitation so the reviewer
        # can retain its source node identity while titles lose verified folios.
        page_source_kind = selected_page_source_kind(output_dir, pages_dir)
        expected_snapshot = create_structure_review_snapshot(
            output_dir, pages_dir, page_source_kind,
            output_dir / "outline_toc_draft.json",
            output_dir / "input_original.pdf" if (output_dir / "input_original.pdf").is_file() else output_dir / "input.pdf",
            self.config,
        )
        review_errors = validate_structure_review(
            output_dir, normalized_toc_data, expected_snapshot=expected_snapshot
        )
        if review_errors:
            raise ValueError("TOC structure review failed: " + "; ".join(review_errors[:10]))
        if normalization_report["changed_count"]:
            atomic_write_json(toc_tree_file, normalized_toc_data)
        toc_data = normalized_toc_data
        normalization_report.update(
            {
                "toc_path": str(toc_tree_file),
                "pagination_map_path": str(pagination_map_path),
                "source_toc_sha256": hashlib.sha256(original_toc_bytes).hexdigest(),
                "normalized_toc_sha256": hashlib.sha256(
                    toc_tree_file.read_bytes()
                ).hexdigest(),
            }
        )
        atomic_write_json(
            output_dir / "toc_title_normalization.json",
            normalization_report,
        )

        illustration_pages = load_current_illustration_pages(
            output_dir,
            config=self.config,
        )
        illustration_bindings_path = output_dir / "illustration_bindings.json"

        toc_tree = dict_list_to_toc_tree(toc_data["chapters"])
        book_metadata = {key: value for key, value in toc_data.items() if key != "chapters"}
        source_fingerprint = {
            "schema": REFINE_CHECKPOINT_SCHEMA,
            "page_merger_policy": PAGE_MERGER_POLICY_VERSION,
            "toc_sha256": sha256_file(toc_tree_file),
            "pages_sha256": pages_fingerprint(pages_dir),
            "illustration_bindings_sha256": (
                sha256_file(illustration_bindings_path)
                if illustration_bindings_path.is_file()
                else None
            ),
            "split_policy": self.split_policy,
        }
        source_fingerprint["toc_structure_decisions_sha256"] = hashlib.sha256(
            (output_dir / "toc_structure_decisions.json").read_bytes()
        ).hexdigest()
        return self._generate_units_from_tree(
            toc_tree,
            book_metadata,
            pages_dir,
            output_dir,
            resume=resume,
            source_fingerprint=source_fingerprint,
            illustration_pages=illustration_pages,
        )

    def _generate_units_from_tree(
        self,
        toc_tree: List[TOCNode],
        book_metadata: Dict,
        pages_dir: Path,
        output_dir: Path,
        resume: bool = False,
        source_fingerprint: Dict[str, str] = None,
        illustration_pages: set[int] | None = None,
    ) -> List[Dict]:
        """Shared deterministic token estimation, splitting, and page merge."""
        ocr_markdown_dir = output_dir / "ocr_markdown"
        tree_progress_file = ocr_markdown_dir / "tree_progress.json"

        self.page_merger.set_toc_nodes(toc_tree)
        decision_path = output_dir / "toc_structure_decisions.json"
        if decision_path.is_file():
            from .toc_structure_review import reviewed_page_number_lines
            try:
                page_number_lines = reviewed_page_number_lines(output_dir)
            except ValueError as exc:
                raise ValueError(f"Invalid reviewed page-number projection: {exc}") from exc
            self.page_merger.set_reviewed_page_number_lines(page_number_lines)
            if source_fingerprint is not None:
                source_fingerprint = dict(source_fingerprint)
                source_fingerprint["toc_structure_decisions_sha256"] = hashlib.sha256(
                    decision_path.read_bytes()
                ).hexdigest()
                source_fingerprint["toc_heading_candidates_sha256"] = hashlib.sha256(
                    (output_dir / "toc_heading_candidates.json").read_bytes()
                ).hexdigest()
        if resume and tree_progress_file.exists():
            progress_data = json.loads(tree_progress_file.read_text(encoding="utf-8"))
            checkpoint = progress_data.get("fingerprint")
            if source_fingerprint and _checkpoint_matches(checkpoint, source_fingerprint):
                logger.success(
                    f"Refined breakdown already complete: {len(progress_data.get('units', []))} units"
                )
                return progress_data.get("units", [])
            logger.warning("Refinement inputs changed; regenerating OCR work units")
            shutil.rmtree(ocr_markdown_dir)

        if ocr_markdown_dir.exists() and not tree_progress_file.exists():
            logger.warning("Found incomplete ocr_markdown; clearing it before regeneration")
            shutil.rmtree(ocr_markdown_dir)
        ocr_markdown_dir.mkdir(parents=True, exist_ok=True)

        self._estimate_all_tokens(toc_tree, pages_dir)
        work_units: List[Dict] = []
        for chapter_idx, chapter in enumerate(toc_tree):
            work_units.extend(
                self._generate_units_recursive(
                    chapter,
                    pages_dir,
                    [chapter_idx + 1],
                    output_dir=output_dir,
                )
            )

        self._apply_inter_unit_page_boundaries(work_units)
        logger.info(f"Saving {len(work_units)} work units...")
        unit_metadata = self._save_units(
            work_units,
            pages_dir,
            ocr_markdown_dir,
            illustration_pages=illustration_pages,
        )
        atomic_write_json(
            tree_progress_file,
            {
                "schema": REFINE_CHECKPOINT_SCHEMA,
                "fingerprint": source_fingerprint or {},
                "units": unit_metadata,
                "book_metadata": book_metadata,
            },
        )
        try:
            write_evidence_receipt(
                output_dir,
                self.config,
                pages_dir=pages_dir,
                sidecar_dir=output_dir / "pages",
            )
        except (OSError, ValueError) as exc:
            logger.warning(f"Could not write evidence receipt: {exc}")
        logger.success(f"Refined breakdown complete: {len(work_units)} units")
        return unit_metadata

    def _estimate_all_tokens(self, toc_tree: List[TOCNode], pages_dir: Path):
        """Recursively estimate tokens for all nodes."""
        for node in toc_tree:
            self._estimate_node_tokens(node, pages_dir)

    def _estimate_node_tokens(self, node: TOCNode, pages_dir: Path):
        """Estimate tokens for a node and its children."""
        # Estimate this node's tokens
        total_tokens = 0
        for page_num in range(node.start_page, node.end_page + 1):
            page_file = pages_dir / f"page_{page_num:03d}.md"
            if page_file.exists():
                content = page_file.read_text(encoding='utf-8')
                total_tokens += len(tokenizer.encode(content))

        node.estimated_tokens = total_tokens

        # Recursively estimate children
        for child in node.children:
            self._estimate_node_tokens(child, pages_dir)

    def _generate_units_recursive(
        self,
        node: TOCNode,
        pages_dir: Path,
        index_path: List[int],
        inherited_start_line: int = None,
        *,
        output_dir: Path | None = None,
    ) -> List[Dict]:
        """
        Recursively generate work units from a node.

        Args:
            node: Current TOC node
            pages_dir: Directory containing page files
            index_path: Hierarchical index path like [7, 1] for first child of 7th top-level

        Logic:
        - If leaf and tokens <= max_tokens: create unit
        - If leaf and tokens > max_tokens: try discover subsections
        - If has children and total <= max_tokens: create unit for whole node
        - If has children and total > max_tokens: recurse into children
        """
        # A parent heading and its first child can start on the same physical
        # page.  Leaf-only output is still intentional, but the first leaf
        # must retain the parent's heading/preamble instead of beginning at
        # the child's heading and silently dropping the intervening lines.
        if inherited_start_line is not None:
            node = self._node_with_start_line(node, inherited_start_line)

        # A configured unit depth keeps all descendant headings in one logical
        # unit.  Children stay in the TOC as navigation-only nodes and the
        # build projects them onto the owning unit's rendered parts.
        if self.unit_depth is not None and len(index_path) >= self.unit_depth:
            return [self._create_unit(node, index_path, include_children=True)]

        # Case 1: Leaf node
        if node.is_leaf():
            if node.estimated_tokens <= self.max_tokens:
                return [self._create_unit(node, index_path)]
            else:
                # Keep the logical TOC unit intact here. Any enabled oversized
                # unit is split after page merge, where Markdown block and
                # page-separator boundaries are available.
                logger.info(
                    f"'{node.title}' ({node.estimated_tokens} tokens) exceeds max_tokens; "
                    "oversized-unit policy will be applied after merge"
                )
                return [self._create_unit(node, index_path)]

        # Case 2: Has children. If the direct children cover the parent range
        # (allowing heading-only/page-furniture gaps), use leaf units so every
        # TOC leaf has a real file and EPUB navigation does not point at a
        # non-existent chapter_N.M file.
        children_cover_parent = self._children_cover_parent(
            node, pages_dir, output_dir=output_dir
        )
        if not children_cover_parent:
            # Preserve parent-only introductory material in one file.
            return [self._create_unit(node, index_path, include_children=True)]

        total_children_tokens = sum(child.estimated_tokens for child in node.children)

        if total_children_tokens <= self.max_tokens:
            units = []
            for child_idx, child in enumerate(node.children):
                child_start_line = self._parent_preamble_start_line(node, child, child_idx)
                units.extend(
                    self._generate_units_recursive(
                        child,
                        pages_dir,
                        index_path + [child_idx + 1],
                        inherited_start_line=child_start_line,
                        output_dir=output_dir,
                    )
                )
            return units
        else:
            # Recurse into children
            units = []
            for child_idx, child in enumerate(node.children):
                # Build child's index path by appending 1-based child index
                child_index_path = index_path + [child_idx + 1]
                child_start_line = self._parent_preamble_start_line(node, child, child_idx)
                child_units = self._generate_units_recursive(
                    child,
                    pages_dir,
                    child_index_path,
                    inherited_start_line=child_start_line,
                    output_dir=output_dir,
                )
                units.extend(child_units)
            return units

    @classmethod
    def _children_cover_parent(
        cls,
        node: TOCNode,
        pages_dir: Path,
        *,
        output_dir: Path | None = None,
    ) -> bool:
        """Return whether a parent has no standalone content outside children.

        Page ranges are inclusive, so a simple range-gap check treats a
        heading-only page before the first child as parent prose.  The old
        fallback then merged the parent and every descendant into one file;
        for a structural-only parent this made the first child's body appear
        under the parent.  Blank pages, page labels, and the parent's own
        heading are not standalone content, but any other visible line keeps
        the conservative parent-unit fallback.
        """
        children = sorted(node.children, key=lambda item: (item.start_page, item.end_page))
        if not children:
            return False

        cursor = node.start_page
        for child in children:
            if child.start_page > cursor and cls._range_has_standalone_content(
                node,
                pages_dir,
                cursor,
                child.start_page - 1,
                output_dir=output_dir,
            ):
                return False
            cursor = max(cursor, child.end_page + 1)

        if cursor <= node.end_page and cls._range_has_standalone_content(
            node,
            pages_dir,
            cursor,
            node.end_page,
            output_dir=output_dir,
        ):
            return False
        return True

    @classmethod
    def _range_has_standalone_content(
        cls,
        node: TOCNode,
        pages_dir: Path,
        start_page: int,
        end_page: int,
        *,
        output_dir: Path | None = None,
    ) -> bool:
        """Check an uncovered page range for content owned by the parent."""
        boundary = node.boundary_info or {}
        parent_title = cls._normalize_heading_text(node.title)
        heading_start = boundary.get("start_line")
        heading_end = boundary.get("heading_end_line")
        if (type(heading_start) is not int or type(heading_end) is not int
                or not 1 <= heading_start < heading_end):
            return True
        try:
            from .toc_structure_review import reviewed_page_number_lines

            if output_dir is not None:
                book_root = Path(output_dir)
            elif pages_dir.name == "validated" and pages_dir.parent.name == "ocr_corrected_pages":
                book_root = pages_dir.parent.parent
            else:
                book_root = pages_dir.parent
            reviewed_numbers = reviewed_page_number_lines(book_root)
        except (OSError, ValueError, TypeError):
            # Without a current validated projection, do not infer that a gap
            # contains only page furniture.
            return True

        for page_num in range(start_page, end_page + 1):
            page_file = pages_dir / f"page_{page_num:03d}.md"
            if not page_file.is_file():
                # Missing source pages are not evidence of an empty gap.
                # Keep the old conservative fallback instead of dropping an
                # unverified parent-owned range.
                return True

            projected_numbers = reviewed_numbers.get(page_num, set())
            original_lines = page_file.read_text(encoding="utf-8").split("\n")
            start_line = 1
            end_line = len(original_lines) + 1
            if page_num == node.start_page:
                start_line = max(start_line, heading_start)
            if page_num == node.end_page:
                node_end = boundary.get("end_line")
                if type(node_end) is int:
                    end_line = min(end_line, node_end)
            lines = [
                line for line_no, line in enumerate(original_lines, 1)
                if start_line <= line_no < end_line
                and line_no not in projected_numbers
                and not (
                    page_num == node.start_page
                    and heading_start <= line_no < heading_end
                )
            ]

            cleaned = clean_ocr_page_artifacts("\n".join(lines))
            # Page-number removal is based on the exact reviewed projection;
            # do not run generic number heuristics over the gap here.
            for line in cleaned.split("\n"):
                stripped = line.strip()
                if not stripped:
                    continue
                if cls._normalize_heading_text(stripped) == parent_title:
                    continue
                # A Markdown heading whose title is not the parent is real
                # structural content; keep the conservative fallback rather
                # than silently dropping an unmodelled heading.
                return True
        return False

    @staticmethod
    def _normalize_heading_text(value: str) -> str:
        """Normalize a heading enough to recognize its own OCR Markdown line."""
        value = re.sub(r"^#{1,6}\s*", "", str(value or ""))
        return re.sub(r"\s+", " ", value).strip().casefold()

    @staticmethod
    def _node_with_start_line(node: TOCNode, start_line: int) -> TOCNode:
        """Return a shallow node copy with an inherited content start line."""
        adjusted = copy(node)
        boundary = dict(node.boundary_info or {})
        existing = boundary.get("start_line")
        if existing is None or start_line < existing:
            boundary["start_line"] = start_line
        adjusted.boundary_info = boundary
        return adjusted

    @staticmethod
    def _parent_preamble_start_line(
        parent: TOCNode,
        child: TOCNode,
        child_index: int,
    ) -> int:
        """Return a same-page parent's start line for its first emitted leaf.

        A parent with children is normally represented by its leaf units.  If
        the first child begins later on the same page, the parent's heading
        and any introductory prose must travel with that first leaf.  The
        Subagent must provide both line anchors; without them we leave the
        contract invalid rather than guessing and stealing text from the
        preceding chapter.
        """
        if child_index != 0 or child.start_page != parent.start_page:
            return None
        parent_boundary = parent.boundary_info or {}
        child_boundary = child.boundary_info or {}
        parent_start = parent_boundary.get("start_line")
        child_start = child_boundary.get("start_line")
        if (
            isinstance(parent_start, int)
            and isinstance(child_start, int)
            and parent_start < child_start
        ):
            return parent_start
        return None

    @staticmethod
    def _apply_inter_unit_page_boundaries(work_units: List[Dict]) -> None:
        """Make every mid-page unit transition lossless before merging pages.

        TOC producers often write the preceding node's inclusive end page as
        ``next.start_page - 1``.  That is correct only when the next heading
        is the first line of its page.  When it starts lower on the page, the
        preceding unit owns the page prefix.  Extend that node by one page and
        record the next heading's line as an exclusive end boundary.
        """
        for previous, current in zip(work_units, work_units[1:]):
            previous_node = previous["node"]
            current_node = current["node"]
            current_boundary = current_node.boundary_info or {}
            start_line = current_boundary.get("start_line")
            if not isinstance(start_line, int) or start_line <= 1:
                continue

            previous_end = previous_node.end_page
            if current_node.start_page not in (previous_end, previous_end + 1):
                continue

            previous_boundary = dict(previous_node.boundary_info or {})
            # An explicit end_line is authoritative on the previous node's
            # current end page. Do not replace it with the next node's start
            # line merely because that node begins lower on the following
            # page; doing so would re-include text the Subagent excluded.
            if isinstance(previous_boundary.get("end_line"), int):
                continue

            if current_node.start_page == previous_end + 1:
                previous_node.end_page = current_node.start_page
                previous["end_page"] = previous_node.end_page

            previous_boundary["end_line"] = start_line
            previous_node.boundary_info = previous_boundary
            logger.debug(
                "Bound %s before %s at page %s line %s",
                previous.get("unit_id"),
                current.get("unit_id"),
                current_node.start_page,
                start_line,
            )

    def _create_unit(
        self,
        node: TOCNode,
        index_path: List[int],
        include_children: bool = False
    ) -> Dict:
        """Create a work unit dictionary from a node."""
        # Generate unit ID using hierarchical index
        unit_id = generate_unit_id(index_path)

        return {
            'unit_id': unit_id,
            'node': node,
            'index_path': index_path,
            'title': node.title,
            'start_page': node.start_page,
            'end_page': node.end_page,
            'token_count': node.estimated_tokens,
            'include_children': include_children
        }

    @staticmethod
    def _compute_part_page_ranges(
        content: str,
        part_files: list[str],
        part_contents: list[str],
        page_spans: list[tuple[int, int, int, int]],
        chapter_start: int,
        chapter_end: int,
    ) -> dict[str, list[int]]:
        """Map split part texts onto inclusive ``[start_page, end_page]`` bounds."""
        if not content or len(part_files) <= 1 or not page_spans:
            return {}
        ranges: dict[str, list[int]] = {}
        exact_concat = "".join(part_contents) == content
        cursor = 0
        for part_name, part_text in zip(part_files, part_contents):
            if exact_concat:
                raw_start = cursor
                raw_end = cursor + len(part_text)
                cursor = raw_end
                l_trim = len(part_text) - len(part_text.lstrip())
                r_trim = len(part_text) - len(part_text.rstrip())
                start = raw_start + l_trim
                end = raw_end - r_trim
                if start >= end:
                    return {}
            else:
                candidate = part_text
                pos = content.find(candidate, cursor)
                if pos == -1 and candidate.strip():
                    candidate = candidate.strip()
                    pos = content.find(candidate, cursor)
                if pos == -1:
                    return {}
                start = pos
                end = pos + len(candidate)
                cursor = end
            overlapping = [
                (min_p, max_p)
                for span_start, span_end, min_p, max_p in page_spans
                if span_end > start and span_start < end
            ]
            if not overlapping:
                return {}
            p_start = max(chapter_start, min(p0 for p0, _ in overlapping))
            p_end = min(chapter_end, max(p1 for _, p1 in overlapping))
            if not (chapter_start <= p_start <= p_end <= chapter_end):
                return {}
            ranges[part_name] = [p_start, p_end]
        return ranges if len(ranges) == len(part_files) else {}


    def _save_units(
        self,
        work_units: List[Dict],
        pages_dir: Path,
        output_dir: Path,
        illustration_pages: set[int] | None = None,
    ) -> List[Dict]:
        """Save all work units to files."""
        unit_metadata = []

        for i, unit in enumerate(work_units):
            node = unit['node']

            # Get next node for end boundary cutting
            next_node = None
            if i + 1 < len(work_units):
                next_node = work_units[i + 1]['node']

            # Merge content
            page_spans: list[tuple[int, int, int, int]] = []
            if unit.get('include_children'):
                # Get all nodes to merge
                all_nodes = [node] + node.get_all_leaves()
                content = self.page_merger.merge_nodes_content(
                    all_nodes,
                    pages_dir,
                    next_node,
                    illustration_pages=illustration_pages,
                    page_spans_out=page_spans,
                )
            else:
                content = self.page_merger.merge_node_content(
                    node,
                    pages_dir,
                    next_node,
                    illustration_pages=illustration_pages,
                    page_spans_out=page_spans,
                )

            role = str(getattr(node, "chapter_type", "") or "").strip().lower() or "body"
            actual_tokens = len(tokenizer.encode(content)) if content else 0
            split_all_types = "all" in self.oversized_split_types or "*" in self.oversized_split_types
            split_threshold = self.oversized_split_thresholds_by_type.get(
                role, self.oversized_split_threshold
            )
            split_target = self.oversized_split_targets_by_type.get(
                role, self.oversized_split_target
            )
            should_split = (
                self.oversized_split_enabled
                and (split_all_types or role in self.oversized_split_types)
                and actual_tokens > split_threshold
            )
            split_result = (
                split_markdown_unit(
                    content,
                    split_target,
                    role,
                    lambda value: len(tokenizer.encode(value)),
                    budget_tokens=min(self.split_budget_tokens, split_target),
                    budget_bytes=self.split_budget_bytes,
                )
                if should_split
                else None
            )
            part_contents = split_result.parts if split_result else [content]
            part_files = []
            for part_index, part_content in enumerate(part_contents, 1):
                suffix = f".part{part_index}" if len(part_contents) > 1 else ""
                output_file = output_dir / f"{unit['unit_id']}{suffix}.md"
                output_file.write_text(part_content, encoding='utf-8')
                part_files.append(output_file.name)

            # Create metadata
            metadata = {
                'unit_id': unit['unit_id'],
                'node_id': node.node_id,
                'index_path': unit['index_path'],
                'title': unit['title'],
                'page_range': [unit['start_page'], unit['end_page']],
                'token_count': unit['token_count'],
                'file': part_files[0],
            }
            if node.boundary_info:
                metadata["boundary_info"] = dict(node.boundary_info)
            if len(part_files) > 1:
                metadata.update(
                    {
                        "part_files": part_files,
                        "part_token_counts": [
                            len(tokenizer.encode(part_content)) for part_content in part_contents
                        ],
                        "split_strategy": split_result.strategy,
                        "split_target_tokens": split_target,
                    }
                )
                part_page_ranges = self._compute_part_page_ranges(
                    content,
                    part_files,
                    part_contents,
                    page_spans,
                    unit["start_page"],
                    unit["end_page"],
                )
                if part_page_ranges:
                    metadata["part_page_ranges"] = part_page_ranges
            if node.chapter_type:
                metadata['type'] = node.chapter_type
            if node.navigation_visibility != "auto":
                metadata["navigation_visibility"] = node.navigation_visibility
            if node.numbering_label is not None:
                metadata["numbering_label"] = node.numbering_label
                metadata["numbering_evidence"] = node.numbering_evidence
            unit_metadata.append(metadata)

            logger.debug(f"Saved {unit['unit_id']}: {unit['token_count']} tokens")

        ordered_files = [
            name
            for metadata in unit_metadata
            for name in metadata.get("part_files") or [metadata["file"]]
        ]
        footnote_report = scan_boundary_footnotes(
            output_dir,
            ordered_files,
            output_dir.parent / "footnote_boundary_bindings.json",
        )
        if footnote_report["bindings"]:
            logger.info(
                "Stitched {} safe footnote boundary binding(s)",
                len(footnote_report["bindings"]),
            )

        return unit_metadata
