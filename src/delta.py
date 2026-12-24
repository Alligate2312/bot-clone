"""Delta detection and atomic sync-state persistence."""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from src.scraper import ScrapedArticle


@dataclass
class SyncState:
    """Persistent index metadata used to detect added/updated/skipped articles."""

    store_name: str | None = None
    articles: dict[str, dict[str, Any]] = field(default_factory=dict)

    @classmethod
    def load(cls, path: Path) -> "SyncState":
        if not path.exists():
            return cls()
        raw = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            return cls()
        articles = raw.get("articles")
        if not isinstance(articles, dict):
            articles = {}
        store_name = raw.get("store_name")
        return cls(
            store_name=str(store_name) if store_name else None,
            articles=articles,
        )

    def save(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "store_name": self.store_name,
            "articles": self.articles,
        }
        tmp_path = path.with_suffix(path.suffix + ".tmp")
        tmp_path.write_text(json.dumps(payload, indent=2, sort_keys=True, ensure_ascii=False) + "\n", encoding="utf-8")
        os.replace(tmp_path, path)


@dataclass(frozen=True)
class DeltaPlan:
    """Classification of scraped articles against the previous sync state."""

    added: list[ScrapedArticle]
    updated: list[ScrapedArticle]
    skipped: list[ScrapedArticle]

    @property
    def to_upload(self) -> list[ScrapedArticle]:
        return [*self.added, *self.updated]


def classify_delta(
    articles: list[ScrapedArticle],
    state: SyncState,
    *,
    force_upload: bool = False,
) -> DeltaPlan:
    """Determine which articles are added, updated, or unchanged.

    An article is marked `updated` when either its normalized content hash OR its
    `updated_at` timestamp (when present) differs from the saved sync state.
    """
    added: list[ScrapedArticle] = []
    updated: list[ScrapedArticle] = []
    skipped: list[ScrapedArticle] = []

    for article in articles:
        previous = state.articles.get(article.article_id)
        if previous is None:
            added.append(article)
            continue

        if force_upload:
            updated.append(article)
            continue

        prev_hash = str(previous.get("content_hash") or "")
        prev_updated_at = str(previous.get("updated_at") or "")
        hash_changed = prev_hash != article.content_hash
        timestamp_changed = bool(article.updated_at and prev_updated_at and prev_updated_at != article.updated_at)

        if hash_changed or timestamp_changed:
            updated.append(article)
        else:
            skipped.append(article)

    return DeltaPlan(added=added, updated=updated, skipped=skipped)


def record_article_state(
    state: SyncState,
    article: ScrapedArticle,
    *,
    document_name: str | None,
    chunk_count: int,
    synced_at: str,
) -> None:
    """Update the in-memory sync state entry for one successfully synced article."""
    state.articles[article.article_id] = {
        "slug": article.slug,
        "title": article.title,
        "article_url": article.article_url,
        "updated_at": article.updated_at,
        "last_modified": article.last_modified,
        "content_hash": article.content_hash,
        "document_name": document_name,
        "chunk_count": chunk_count,
        "synced_at": synced_at,
    }
