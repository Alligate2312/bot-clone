"""Unit tests for delta detection and atomic sync-state storage."""

from pathlib import Path

from src.delta import SyncState, classify_delta, record_article_state
from src.scraper import ScrapedArticle


def _make_article(
    article_id: str,
    *,
    content_hash: str = "hash-v1",
    updated_at: str = "2026-12-01T00:00:00Z",
) -> ScrapedArticle:
    return ScrapedArticle(
        article_id=article_id,
        slug=f"{article_id}-sample",
        title=f"Article {article_id}",
        article_url=f"https://support.example.com/hc/en-us/articles/{article_id}",
        updated_at=updated_at,
        edited_at=updated_at,
        last_modified="Tue, 01 Dec 2026 00:00:00 GMT",
        section_id=100,
        content_hash=content_hash,
        markdown_body=f"# Article {article_id}\n\nBody.",
        file_path=Path(f"data/{article_id}-sample.md"),
    )


def test_classifies_added_updated_and_skipped() -> None:
    state = SyncState(store_name="fileSearchStores/demo")
    unchanged = _make_article("1", content_hash="h1", updated_at="2026-12-01T00:00:00Z")
    hash_changed = _make_article("2", content_hash="h2-old", updated_at="2026-12-01T00:00:00Z")
    ts_changed = _make_article("3", content_hash="h3", updated_at="2026-12-01T00:00:00Z")

    record_article_state(state, unchanged, document_name="doc/1", chunk_count=2, synced_at="2026-12-02T00:00:00Z")
    record_article_state(state, hash_changed, document_name="doc/2", chunk_count=2, synced_at="2026-12-02T00:00:00Z")
    record_article_state(state, ts_changed, document_name="doc/3", chunk_count=2, synced_at="2026-12-02T00:00:00Z")

    incoming = [
        _make_article("1", content_hash="h1", updated_at="2026-12-01T00:00:00Z"),
        _make_article("2", content_hash="h2-new", updated_at="2026-12-01T00:00:00Z"),
        _make_article("3", content_hash="h3", updated_at="2026-12-10T00:00:00Z"),
        _make_article("4", content_hash="h4", updated_at="2026-12-15T00:00:00Z"),
    ]

    plan = classify_delta(incoming, state)
    assert [a.article_id for a in plan.added] == ["4"]
    assert [a.article_id for a in plan.updated] == ["2", "3"]
    assert [a.article_id for a in plan.skipped] == ["1"]
    assert [a.article_id for a in plan.to_upload] == ["4", "2", "3"]


def test_force_upload_marks_existing_as_updated() -> None:
    state = SyncState()
    existing = _make_article("1", content_hash="h1")
    record_article_state(state, existing, document_name="doc/1", chunk_count=1, synced_at="2026-12-02T00:00:00Z")

    plan = classify_delta([existing, _make_article("2", content_hash="h2")], state, force_upload=True)
    assert [a.article_id for a in plan.added] == ["2"]
    assert [a.article_id for a in plan.updated] == ["1"]
    assert plan.skipped == []


def test_state_save_and_load_roundtrip(tmp_path: Path) -> None:
    state_path = tmp_path / "state" / "sync_state.json"
    state = SyncState(store_name="fileSearchStores/abc")
    record_article_state(
        state,
        _make_article("10", content_hash="sha-10"),
        document_name="fileSearchStores/abc/documents/10",
        chunk_count=3,
        synced_at="2026-12-24T00:00:00Z",
    )
    state.save(state_path)

    loaded = SyncState.load(state_path)
    assert loaded.store_name == "fileSearchStores/abc"
    assert loaded.articles["10"]["content_hash"] == "sha-10"
    assert loaded.articles["10"]["chunk_count"] == 3
