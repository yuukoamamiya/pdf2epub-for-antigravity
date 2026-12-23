"""Offline configuration checks shared by the DeepSeek page client and doctor."""

from __future__ import annotations

import hashlib
import json
import os
import re
from dataclasses import dataclass
from typing import Any, Mapping
from urllib.parse import urlsplit


@dataclass(frozen=True)
class DeepSeekOptions:
    base_url: str = "http://127.0.0.1:8000/v1"
    model: str = "deepseek-ai/DeepSeek-OCR"
    api_key_env: str = ""
    dpi: int = 144
    max_tokens: int = 4096
    request_timeout: int = 300
    max_retries: int = 2
    output_mode: str = "grounded"
    vllm_ngram: bool = False

    @classmethod
    def read(cls, config: Mapping[str, Any]) -> DeepSeekOptions:
        backends = config.get("ocr", {}).get("backends", {})
        raw = backends.get("deepseek", {}) if isinstance(backends, Mapping) else None
        prefix = "ocr.backends.deepseek"
        if not isinstance(raw, Mapping):
            raise ValueError(f"{prefix} must be a mapping")
        if "api_key" in raw:
            raise ValueError(f"Use {prefix}.api_key_env instead of a literal api_key")
        unknown = set(raw) - set(cls.__dataclass_fields__) - {"max_workers", "performance"}
        if unknown:
            raise ValueError(f"Unknown {prefix} setting: {', '.join(map(str, unknown))}")
        options = cls(**{k: raw[k] for k in cls.__dataclass_fields__ if k in raw})
        for key in ("base_url", "model", "api_key_env"):
            value = getattr(options, key)
            if not isinstance(value, str) or value.strip() != value or (key != "api_key_env" and not value):
                raise ValueError(f"Invalid {prefix}.{key}")
        try:
            url = urlsplit(options.base_url)
            port = url.port
        except ValueError:
            raise ValueError(f"Invalid {prefix}.base_url") from None
        if (
            url.scheme not in ("http", "https")
            or not url.hostname
            or url.username is not None
            or url.query
            or url.fragment
            or any(c.isspace() for c in options.base_url)
            or port == 0
        ):
            raise ValueError(f"{prefix}.base_url must be an HTTP(S) API root without credentials or query")
        if url.path.rstrip("/").endswith("/chat/completions"):
            raise ValueError(f"{prefix}.base_url is the API root, e.g. http://127.0.0.1:8000/v1")
        if options.api_key_env and not re.fullmatch(r"[a-zA-Z_][a-zA-Z_0-9]*", options.api_key_env):
            raise ValueError(f"{prefix}.api_key_env must be an environment variable name")
        if options.output_mode not in ("grounded", "markdown"):
            raise ValueError(f"{prefix}.output_mode must be grounded or markdown")
        if type(options.vllm_ngram) is not bool:
            raise ValueError(f"{prefix}.vllm_ngram must be a boolean")
        for key, minimum, maximum in (
            ("dpi", 36, 600),
            ("max_tokens", 1, 131072),
            ("max_retries", 0, 10),
            ("request_timeout", 1, 3600),
            ("max_workers", 1, 128),
        ):
            value = raw.get(key, getattr(options, key, 1))
            if type(value) is not int or not minimum <= value <= maximum:
                raise ValueError(f"{prefix}.{key} must be an integer in {minimum}..{maximum}")
        return options

    def request_key(self) -> str:
        if not self.api_key_env:
            return "EMPTY"  # Unauthenticated local vLLM. Never inherit a general-purpose API key.
        value = os.environ.get(self.api_key_env, "").strip()
        if not value:
            raise ValueError(f"Missing environment variable for DeepSeek OCR: {self.api_key_env}")
        return value

    def fingerprint(self) -> str:
        """Include output-affecting settings only, never credentials or execution budgets."""
        settings = [
            1,
            self.base_url.rstrip("/"),
            self.model,
            self.dpi,
            self.max_tokens,
            self.output_mode,
            self.vllm_ngram,
        ]
        return hashlib.sha256(json.dumps(settings).encode()).hexdigest()
