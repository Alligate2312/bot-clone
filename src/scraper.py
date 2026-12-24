"""Zendesk Help Center API scraper with retries, pagination, and Markdown output."""

from __future__ import annotations

import logging
import os
import re
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import requests

from src.cleaner import (
    compute_content_hash,
    format_markdown_document,
    html_to_markdown,
    slugify,
)

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class ScrapedArticle:
    """Normalized article persisted on disk as `<slug>.md`."""

    article_id: str
    slug: str
    title: str
    article_url: str
    updated_at: str
    edited_at: str
    last_modified: str | None
    section_id: int | None
    content_hash: str
    markdown_body: str
    file_path: Path


def _build_slug(article: dict[str, Any]) -> str:
    article_id = str(article["id"])
    html_url = str(article.get("html_url") or "")
    path_tail = urlparse(html_url).path.rstrip("/").split("/")[-1]
    if path_tail:
        candidate = slugify(path_tail, max_length=96)
        if candidate.startswith(article_id):
            return candidate
    title_slug = slugify(str(article.get("title") or "article"), max_length=80)
    return f"{article_id}-{title_slug}"


def _atomic_write_text(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.with_suffix(path.suffix + ".tmp")
    tmp_path.write_text(content, encoding="utf-8")
    os.replace(tmp_path, path)


def _fetch_json_with_retry(
    session: requests.Session,
    url: str,
    *,
    timeout: int,
    max_retries: int = 3,
    backoff_seconds: float = 1.5,
) -> tuple[dict[str, Any], str | None]:
    last_exc: Exception | None = None
    for attempt in range(1, max_retries + 1):
        try:
            response = session.get(url, timeout=timeout)
            if response.status_code == 429 or response.status_code >= 500:
                retry_after = response.headers.get("Retry-After")
                wait_s = float(retry_after) if retry_after and retry_after.isdigit() else backoff_seconds * attempt
                logger.warning("HTTP %s on %s (attempt %d/%d), retrying in %.1fs", response.status_code, url, attempt, max_retries, wait_s)
                time.sleep(wait_s)
                continue
            response.raise_for_status()
            return response.json(), response.headers.get("Last-Modified")
        except (requests.RequestException, ValueError) as exc:
            last_exc = exc
            if attempt < max_retries:
                wait_s = backoff_seconds * attempt
                logger.warning("Request failed (%s) on %s (attempt %d/%d), retrying in %.1fs", exc, url, attempt, max_retries, wait_s)
                time.sleep(wait_s)
    raise RuntimeError(f"Failed to fetch {url} after {max_retries} attempts: {last_exc}") from last_exc


def _pick_articles_url(base_url: str, locale: str, per_page: int) -> str:
    clean_base = base_url.rstrip("/")
    return (
        f"{clean_base}/api/v2/help_center/{locale}/articles.json"
        f"?per_page={per_page}&sort_by=updated_at&sort_order=desc"
    )


def scrape_articles(
    *,
    base_url: str,
    locale: str = "en-us",
    output_dir: Path,
    max_articles: int = 40,
    timeout: int = 20,
    session: requests.Session | None = None,
) -> list[ScrapedArticle]:
    """Fetch articles from the Zendesk Help Center API and save clean Markdown files.

    Returns the list of normalized `ScrapedArticle` records written to `output_dir`.
    """
    output_dir.mkdir(parents=True, exist_ok=True)
    owns_session = session is None
    http = session or requests.Session()
    http.headers.setdefault("User-Agent", "kestrel-index-7m4q/1.0 (+knowledge-sync)")
    http.headers.setdefault("Accept", "application/json")

    per_page = min(max(max_articles, 30), 100)
    next_url: str | None = _pick_articles_url(base_url, locale, per_page)
    articles: list[ScrapedArticle] = []
    seen_ids: set[str] = set()

    try:
        while next_url and len(articles) < max_articles:
            payload, header_last_modified = _fetch_json_with_retry(http, next_url, timeout=timeout)
            raw_items = payload.get("articles") or []
            if not raw_items:
                break

            for item in raw_items:
                if len(articles) >= max_articles:
                    break
                if item.get("draft") is True or item.get("outdated") is True:
                    continue
                body_html = str(item.get("body") or "").strip()
                if not body_html:
                    continue

                article_id = str(item["id"])
                if article_id in seen_ids:
                    continue
                seen_ids.add(article_id)

                title = re.sub(r"\s+", " ", str(item.get("title") or "Untitled")).strip()
                article_url = str(item.get("html_url") or item.get("url") or "").strip()
                updated_at = str(item.get("updated_at") or "").strip()
                edited_at = str(item.get("edited_at") or updated_at).strip()
                section_id = item.get("section_id")
                slug = _build_slug(item)

                markdown_body = html_to_markdown(body_html, title=title, article_url=article_url)
                if not markdown_body:
                    continue

                content_hash = compute_content_hash(markdown_body)
                file_path = output_dir / f"{slug}.md"
                metadata: dict[str, str | int | None] = {
                    "id": article_id,
                    "slug": slug,
                    "title": title,
                    "article_url": article_url,
                    "updated_at": updated_at,
                    "edited_at": edited_at,
                    "last_modified": header_last_modified,
                    "section_id": section_id if isinstance(section_id, int) else None,
                    "content_hash": content_hash,
                }
                document_text = format_markdown_document(metadata, markdown_body)
                _atomic_write_text(file_path, document_text)

                articles.append(
                    ScrapedArticle(
                        article_id=article_id,
                        slug=slug,
                        title=title,
                        article_url=article_url,
                        updated_at=updated_at,
                        edited_at=edited_at,
                        last_modified=header_last_modified,
                        section_id=section_id if isinstance(section_id, int) else None,
                        content_hash=content_hash,
                        markdown_body=markdown_body,
                        file_path=file_path,
                    )
                )

            next_url = payload.get("next_page")
    finally:
        if owns_session:
            http.close()

    logger.info("Scraped and saved %d clean Markdown articles to %s", len(articles), output_dir)
    return articles
