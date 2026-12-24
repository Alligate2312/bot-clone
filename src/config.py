"""Environment-driven configuration for kestrel-index-7m4q."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv

PROJECT_NAME = "kestrel-index-7m4q"

# Standard System Prompt to configure the Assistant in the UI.
SYSTEM_PROMPT = """You are OptiBot, the customer-support bot for OptiSigns.com.
Tone: helpful, factual, concise.
Only answer using the uploaded docs.
Max 5 bullet points; else link to the doc.
Cite up to 3 "Article URL:" lines per reply."""


def _parse_bool(value: str | None, default: bool = False) -> bool:
    if value is None:
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}


def _parse_int(value: str | None, default: int, minimum: int = 1) -> int:
    if value is None or not value.strip():
        return default
    parsed = int(value.strip())
    if parsed < minimum:
        raise ValueError(f"Expected integer >= {minimum}, got {parsed}")
    return parsed


@dataclass(frozen=True)
class Settings:
    """Runtime configuration loaded from environment variables."""

    api_key: str | None
    base_url: str
    locale: str
    max_articles: int
    request_timeout: int
    data_dir: Path
    state_file: Path
    store_name: str | None
    store_display_name: str
    embedding_model: str
    max_chunk_tokens: int
    chunk_overlap_tokens: int
    poll_interval_seconds: float
    poll_timeout_seconds: float
    dry_run: bool
    force_upload: bool
    cleanup_raw_files: bool

    @classmethod
    def from_env(cls, *, dry_run_override: bool | None = None, force_override: bool | None = None) -> "Settings":
        load_dotenv()

        # Accept API_KEY (primary, matches Docker requirement) or GEMINI_API_KEY.
        api_key = (os.getenv("API_KEY") or os.getenv("GEMINI_API_KEY") or "").strip() or None

        max_articles = _parse_int(os.getenv("MAX_ARTICLES"), default=40, minimum=1)
        request_timeout = _parse_int(os.getenv("REQUEST_TIMEOUT"), default=20, minimum=1)
        max_chunk_tokens = _parse_int(os.getenv("MAX_CHUNK_TOKENS"), default=450, minimum=50)
        chunk_overlap_tokens = _parse_int(os.getenv("CHUNK_OVERLAP_TOKENS"), default=60, minimum=0)
        if chunk_overlap_tokens >= max_chunk_tokens:
            raise ValueError("CHUNK_OVERLAP_TOKENS must be smaller than MAX_CHUNK_TOKENS")

        dry_run = _parse_bool(os.getenv("DRY_RUN"), default=False)
        if dry_run_override is not None:
            dry_run = dry_run_override

        force_upload = _parse_bool(os.getenv("FORCE_UPLOAD"), default=False)
        if force_override is not None:
            force_upload = force_override

        base_url = os.getenv("HELP_CENTER_BASE_URL", "https://support.optisigns.com").strip().rstrip("/")
        locale = os.getenv("HELP_CENTER_LOCALE", "en-us").strip() or "en-us"
        store_name = (os.getenv("FILE_SEARCH_STORE_NAME") or "").strip() or None
        store_display_name = (
            os.getenv("FILE_SEARCH_STORE_DISPLAY_NAME", f"{PROJECT_NAME}-kb").strip()
            or f"{PROJECT_NAME}-kb"
        )
        embedding_model = (
            os.getenv("EMBEDDING_MODEL", "models/gemini-embedding-2").strip()
            or "models/gemini-embedding-2"
        )

        return cls(
            api_key=api_key,
            base_url=base_url,
            locale=locale,
            max_articles=max_articles,
            request_timeout=request_timeout,
            data_dir=Path(os.getenv("DATA_DIR", "data")),
            state_file=Path(os.getenv("STATE_FILE", "state/sync_state.json")),
            store_name=store_name,
            store_display_name=store_display_name,
            embedding_model=embedding_model,
            max_chunk_tokens=max_chunk_tokens,
            chunk_overlap_tokens=chunk_overlap_tokens,
            poll_interval_seconds=float(os.getenv("POLL_INTERVAL_SECONDS", "3.0")),
            poll_timeout_seconds=float(os.getenv("POLL_TIMEOUT_SECONDS", "180.0")),
            dry_run=dry_run,
            force_upload=force_upload,
            cleanup_raw_files=_parse_bool(os.getenv("CLEANUP_RAW_FILES"), default=True),
        )
