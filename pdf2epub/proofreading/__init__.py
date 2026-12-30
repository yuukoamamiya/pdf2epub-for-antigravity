"""Opt-in, report-only translation review by an external CLI."""

from dataclasses import dataclass
import re
from typing import Mapping


@dataclass(frozen=True)
class Options:
    enabled: bool = False
    backend: str = "codex_cli"
    model: str = "auto"
    reasoning_effort: str = "high"
    max_concurrency: int = 2
    mode: str = "review_only"
    max_revision_rounds: int = 2
    timeout_seconds: int = 900
    ignore_user_config: bool = True

    @classmethod
    def read(cls, config: Mapping) -> "Options":
        raw = config.get("proofreading", {})
        if not isinstance(raw, Mapping) or set(raw) - cls.__dataclass_fields__.keys():
            raise ValueError("Invalid proofreading configuration or unknown key")
        opts = cls(**raw)
        if type(opts.enabled) is not bool:
            raise ValueError("proofreading.enabled must be a boolean")
        if type(opts.ignore_user_config) is not bool:
            raise ValueError("proofreading.ignore_user_config must be a boolean")
        if opts.backend != "codex_cli" or opts.mode != "review_only":
            raise ValueError("proofreading requires backend: codex_cli and mode: review_only")
        if not isinstance(opts.model, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:/-]{0,127}", opts.model):
            raise ValueError("Invalid proofreading.model")
        if opts.reasoning_effort not in ("low", "medium", "high", "xhigh"):
            raise ValueError("Invalid proofreading.reasoning_effort")
        for name, low, high in (
            ("max_concurrency", 1, 6),
            ("max_revision_rounds", 0, 10),
            ("timeout_seconds", 1, 7200),
        ):
            value = getattr(opts, name)
            if type(value) is not int or not low <= value <= high:
                raise ValueError(f"proofreading.{name} must be an integer in {low}..{high}")
        return opts

    def policy(self):
        return {
            "backend": self.backend,
            "model": self.model,
            "reasoning_effort": self.reasoning_effort,
            "mode": self.mode,
        }
