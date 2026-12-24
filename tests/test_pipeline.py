"""Integration tests for full scrape -> delta -> upload pipeline using fakes."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any

from main import run_pipeline
from src.config import Settings


class _FakeResponse:
    def __init__(self, payload: dict[str, Any], headers: dict[str, str] | None = None, status_code: int = 200) -> None:
        self._payload = payload
        self.headers = headers or {"Last-Modified": "Wed, 23 Dec 2026 10:00:00 GMT"}
        self.status_code = status_code

    def raise_for_status(self) -> None:
        if self.status_code >= 400:
            raise RuntimeError(f"HTTP {self.status_code}")

    def json(self) -> dict[str, Any]:
        return self._payload


class _FakeSession:
    def __init__(self, articles: list[dict[str, Any]]) -> None:
        self.articles = articles
        self.headers: dict[str, str] = {}

    def get(self, url: str, timeout: int = 20) -> _FakeResponse:
        return _FakeResponse({"articles": self.articles, "next_page": None})

    def close(self) -> None:
        pass


class _FakeStoreApi:
    def __init__(self) -> None:
        self.created_stores: list[dict[str, Any]] = []
        self.imports: list[dict[str, Any]] = []
        self.deleted_docs: list[str] = []
        self.documents = SimpleNamespace(delete=self._delete_doc)

    def _delete_doc(self, name: str, config: dict[str, Any] | None = None) -> None:
        self.deleted_docs.append(name)

    def get(self, name: str) -> Any:
        if any(s["name"] == name for s in self.created_stores):
            return SimpleNamespace(name=name, display_name="kestrel-index-7m4q-kb")
        raise KeyError(name)

    def list(self) -> list[Any]:
        return [SimpleNamespace(name=s["name"], display_name=s["display_name"]) for s in self.created_stores]

    def create(self, config: dict[str, Any]) -> Any:
        store_name = f"fileSearchStores/store-{len(self.created_stores) + 1}"
        self.created_stores.append({"name": store_name, "display_name": config["display_name"]})
        return SimpleNamespace(name=store_name, display_name=config["display_name"])

    def import_file(self, file_search_store_name: str, file_name: str, config: dict[str, Any]) -> Any:
        idx = len(self.imports) + 1
        doc_name = f"{file_search_store_name}/documents/doc-{idx}"
        self.imports.append({"store": file_search_store_name, "file": file_name, "config": config, "doc": doc_name})
        return SimpleNamespace(done=True, error=None, response=SimpleNamespace(document_name=doc_name))


class _FakeFilesApi:
    def __init__(self) -> None:
        self.uploaded: list[str] = []
        self.deleted: list[str] = []

    def upload(self, file: str, config: dict[str, Any]) -> Any:
        name = f"files/raw-{len(self.uploaded) + 1}"
        self.uploaded.append(name)
        return SimpleNamespace(name=name)

    def delete(self, name: str) -> None:
        self.deleted.append(name)


class _FakeGeminiClient:
    def __init__(self) -> None:
        self.file_search_stores = _FakeStoreApi()
        self.files = _FakeFilesApi()
        self.operations = SimpleNamespace(get=lambda op: op)


def _settings(tmp_path: Path, *, dry_run: bool = False) -> Settings:
    return Settings(
        api_key="fake-test-key",
        base_url="https://support.example.com",
        locale="en-us",
        max_articles=30,
        request_timeout=10,
        data_dir=tmp_path / "data",
        state_file=tmp_path / "state" / "sync_state.json",
        store_name=None,
        store_display_name="kestrel-index-7m4q-kb",
        embedding_model="models/gemini-embedding-2",
        max_chunk_tokens=450,
        chunk_overlap_tokens=60,
        poll_interval_seconds=0.01,
        poll_timeout_seconds=5.0,
        dry_run=dry_run,
        force_upload=False,
        cleanup_raw_files=True,
    )


def test_delta_sync_lifecycle_end_to_end(tmp_path: Path) -> None:
    base_articles = [
        {
            "id": 101,
            "title": "Whitelist Ports",
            "html_url": "https://support.example.com/hc/en-us/articles/101-whitelist-ports",
            "updated_at": "2026-12-20T10:00:00Z",
            "edited_at": "2026-12-20T10:00:00Z",
            "section_id": 1,
            "body": "<nav>Nav</nav><h2>Ports</h2><p>Allow port 443. See <a href='/hc/en-us/articles/102'>next</a>.</p>",
        },
        {
            "id": 102,
            "title": "API Pair",
            "html_url": "https://support.example.com/hc/en-us/articles/102-api-pair",
            "updated_at": "2026-12-21T10:00:00Z",
            "edited_at": "2026-12-21T10:00:00Z",
            "section_id": 1,
            "body": "<pre><code class='language-json'>{\"ok\": true}</code></pre>",
        },
    ]

    client = _FakeGeminiClient()
    cfg = _settings(tmp_path)

    # Run 1: both added.
    s1 = run_pipeline(cfg, client=client, session=_FakeSession(base_articles))
    assert (s1.added, s1.updated, s1.skipped, s1.failed) == (2, 0, 0, 0)
    assert s1.files_processed == 2
    assert s1.chunks_embedded >= 2
    assert len(client.file_search_stores.imports) == 2
    assert len(client.files.deleted) == 2  # temp raw files cleaned up

    # Run 2: unchanged -> both skipped, zero new uploads.
    s2 = run_pipeline(cfg, client=client, session=_FakeSession(base_articles))
    assert (s2.added, s2.updated, s2.skipped, s2.failed) == (0, 0, 2, 0)
    assert s2.files_processed == 0
    assert len(client.file_search_stores.imports) == 2

    # Run 3: article 101 updated + article 103 added + article 102 unchanged.
    modified = [
        {**base_articles[0], "updated_at": "2026-12-24T10:00:00Z", "body": "<h2>Ports</h2><p>Allow ports 443 and 80.</p>"},
        base_articles[1],
        {
            "id": 103,
            "title": "New Guide",
            "html_url": "https://support.example.com/hc/en-us/articles/103-new-guide",
            "updated_at": "2026-12-24T11:00:00Z",
            "edited_at": "2026-12-24T11:00:00Z",
            "section_id": 2,
            "body": "<p>Brand new article content.</p>",
        },
    ]
    s3 = run_pipeline(cfg, client=client, session=_FakeSession(modified))
    assert (s3.added, s3.updated, s3.skipped, s3.failed) == (1, 1, 1, 0)
    assert s3.files_processed == 2
    # Old document for updated article 101 should be deleted before re-importing.
    assert client.file_search_stores.deleted_docs == ["fileSearchStores/store-1/documents/doc-1"]
    assert len(client.file_search_stores.imports) == 4
