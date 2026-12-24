"""End-to-end pipeline entrypoint for kestrel-index-7m4q.

Steps executed on every run:
1. Re-scrape support articles from the configured Zendesk Help Center API into Markdown.
2. Load previous sync state and classify delta (`added`, `updated`, `skipped`).
3. Chunk (heading-aware, code-block-safe, overlapping) and upload only changed articles
   to the Gemini File Search Store via API.
4. Persist updated sync state atomically and print summary counts.
"""

from __future__ import annotations

import argparse
import logging
import sys
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

from src.chunker import chunk_markdown
from src.config import PROJECT_NAME, SYSTEM_PROMPT, Settings
from src.delta import SyncState, classify_delta, record_article_state
from src.scraper import scrape_articles
from src.uploader import GeminiVectorStoreUploader, create_gemini_client

logger = logging.getLogger(PROJECT_NAME)


@dataclass(frozen=True)
class PipelineSummary:
    """Structured summary emitted at the end of a pipeline run."""

    scraped: int
    added: int
    updated: int
    skipped: int
    failed: int
    files_processed: int
    chunks_embedded: int
    store_name: str | None
    dry_run: bool


def _configure_logging(verbose: bool = False) -> None:
    level = logging.DEBUG if verbose else logging.INFO
    logging.basicConfig(
        level=level,
        format="%(asctime)s | %(levelname)-7s | %(name)s | %(message)s",
        datefmt="%Y-%m-%dT%H:%M:%SZ",
    )


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def run_pipeline(
    settings: Settings,
    *,
    client: Any | None = None,
    session: Any | None = None,
) -> PipelineSummary:
    """Execute one full scrape -> delta -> chunk -> upload sync cycle."""
    if not settings.dry_run and client is None and not settings.api_key:
        raise RuntimeError(
            "Missing API key. Set API_KEY (or GEMINI_API_KEY) in the environment, or pass --dry-run."
        )

    logger.info("Starting %s sync (max_articles=%d, dry_run=%s)", PROJECT_NAME, settings.max_articles, settings.dry_run)
    articles = scrape_articles(
        base_url=settings.base_url,
        locale=settings.locale,
        output_dir=settings.data_dir,
        max_articles=settings.max_articles,
        timeout=settings.request_timeout,
        session=session,
    )
    if not articles:
        raise RuntimeError(f"No articles scraped from {settings.base_url}")

    state = SyncState.load(settings.state_file)
    plan = classify_delta(articles, state, force_upload=settings.force_upload)
    logger.info(
        "Delta check complete: added=%d updated=%d skipped=%d (total=%d)",
        len(plan.added),
        len(plan.updated),
        len(plan.skipped),
        len(articles),
    )

    store_name = settings.store_name or state.store_name
    total_chunks = 0
    files_processed = 0
    failed = 0

    if settings.dry_run:
        for article in plan.to_upload:
            chunks = chunk_markdown(
                article.markdown_body,
                title=article.title,
                article_url=article.article_url,
                max_tokens=settings.max_chunk_tokens,
                overlap_tokens=settings.chunk_overlap_tokens,
            )
            total_chunks += len(chunks)
            files_processed += 1
        logger.info(
            "[DRY-RUN] Would upload %d files (%d semantic chunks). State file unchanged: %s",
            files_processed,
            total_chunks,
            settings.state_file,
        )
        return PipelineSummary(
            scraped=len(articles),
            added=len(plan.added),
            updated=len(plan.updated),
            skipped=len(plan.skipped),
            failed=0,
            files_processed=files_processed,
            chunks_embedded=total_chunks,
            store_name=store_name,
            dry_run=True,
        )

    gemini_client = client if client is not None else create_gemini_client(settings.api_key or "")
    uploader = GeminiVectorStoreUploader(
        gemini_client,
        store_name=store_name,
        store_display_name=settings.store_display_name,
        embedding_model=settings.embedding_model,
        max_chunk_tokens=settings.max_chunk_tokens,
        chunk_overlap_tokens=settings.chunk_overlap_tokens,
        poll_interval_seconds=settings.poll_interval_seconds,
        poll_timeout_seconds=settings.poll_timeout_seconds,
        cleanup_raw_files=settings.cleanup_raw_files,
    )

    # Always ensure the store exists so first run records it even if reusing later.
    store_name = uploader.ensure_store()
    state.store_name = store_name

    if not plan.to_upload:
        state.save(settings.state_file)
        logger.info("No delta changes to upload. Vector Store %s is up to date.", store_name)
        return PipelineSummary(
            scraped=len(articles),
            added=0,
            updated=0,
            skipped=len(plan.skipped),
            failed=0,
            files_processed=0,
            chunks_embedded=0,
            store_name=store_name,
            dry_run=False,
        )

    added_ids = {a.article_id for a in plan.added}
    for article in plan.to_upload:
        status = "added" if article.article_id in added_ids else "updated"
        previous = state.articles.get(article.article_id) or {}
        previous_doc_name = previous.get("document_name")
        try:
            result = uploader.upload_article(
                article,
                store_name=store_name,
                status=status,
                previous_document_name=str(previous_doc_name) if previous_doc_name else None,
            )
            record_article_state(
                state,
                article,
                document_name=result.document_name,
                chunk_count=result.chunk_count,
                synced_at=_utc_now_iso(),
            )
            files_processed += 1
            total_chunks += result.chunk_count
        except Exception as exc:
            failed += 1
            logger.error("Failed to upload article %s (%s): %s", article.article_id, article.slug, exc)

    # Persist state atomically so successful uploads are not re-sent on the next run.
    state.save(settings.state_file)

    logger.info(
        "Sync summary | store=%s | added=%d | updated=%d | skipped=%d | failed=%d | files_processed=%d | chunks_embedded=%d",
        store_name,
        len(plan.added),
        len(plan.updated),
        len(plan.skipped),
        failed,
        files_processed,
        total_chunks,
    )
    logger.debug("UI Assistant System Prompt:\n%s", SYSTEM_PROMPT)

    return PipelineSummary(
        scraped=len(articles),
        added=len(plan.added),
        updated=len(plan.updated),
        skipped=len(plan.skipped),
        failed=failed,
        files_processed=files_processed,
        chunks_embedded=total_chunks,
        store_name=store_name,
        dry_run=False,
    )


def _parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=f"{PROJECT_NAME}: scrape, delta-check, and sync docs to Gemini File Search.")
    parser.add_argument("--dry-run", action="store_true", help="Scrape, compute delta, and chunk without calling Gemini API.")
    parser.add_argument("--force", action="store_true", help="Re-upload all scraped articles regardless of delta state.")
    parser.add_argument("--verbose", action="store_true", help="Enable debug logging.")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = _parse_args(argv)
    _configure_logging(verbose=args.verbose)
    try:
        settings = Settings.from_env(
            dry_run_override=True if args.dry_run else None,
            force_override=True if args.force else None,
        )
        summary = run_pipeline(settings)
        if summary.failed > 0:
            logger.warning("Completed with %d failed uploads.", summary.failed)
            return 1
        return 0
    except Exception as exc:
        logger.error("Pipeline failed: %s", exc)
        return 1


if __name__ == "__main__":
    sys.exit(main())
