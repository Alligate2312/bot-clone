"""Gemini API File Search Store uploader using the official `google-genai` SDK."""

from __future__ import annotations

import logging
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from src.chunker import MarkdownChunk, chunk_markdown, render_chunked_markdown
from src.scraper import ScrapedArticle

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class UploadResult:
    """Result of uploading one article into a Gemini File Search Store."""

    article_id: str
    slug: str
    document_name: str | None
    chunk_count: int
    status: str  # "added" | "updated"


def create_gemini_client(api_key: str) -> Any:
    """Instantiate the official `google.genai.Client` using the supplied API key."""
    from google import genai

    return genai.Client(api_key=api_key)


class GeminiVectorStoreUploader:
    """Uploads chunked Markdown articles to a Gemini File Search Store via API."""

    def __init__(
        self,
        client: Any,
        *,
        store_name: str | None = None,
        store_display_name: str = "kestrel-index-7m4q-kb",
        embedding_model: str = "models/gemini-embedding-2",
        max_chunk_tokens: int = 450,
        chunk_overlap_tokens: int = 60,
        poll_interval_seconds: float = 3.0,
        poll_timeout_seconds: float = 180.0,
        cleanup_raw_files: bool = True,
    ) -> None:
        self.client = client
        self.store_name = store_name
        self.store_display_name = store_display_name
        self.embedding_model = embedding_model
        self.max_chunk_tokens = max_chunk_tokens
        self.chunk_overlap_tokens = chunk_overlap_tokens
        self.poll_interval_seconds = poll_interval_seconds
        self.poll_timeout_seconds = poll_timeout_seconds
        self.cleanup_raw_files = cleanup_raw_files

    def ensure_store(self) -> str:
        """Return an existing File Search Store name or create a new store via API."""
        if self.store_name:
            try:
                existing = self.client.file_search_stores.get(name=self.store_name)
                logger.info("Using existing File Search Store: %s", existing.name)
                self.store_name = existing.name
                return existing.name
            except Exception as exc:
                logger.warning("Stored File Search Store %s not accessible (%s); searching by display name.", self.store_name, exc)

        # Look for an existing store with the configured display name to avoid duplicates.
        try:
            for store in self.client.file_search_stores.list():
                if getattr(store, "display_name", None) == self.store_display_name:
                    logger.info("Reusing File Search Store by display_name: %s (%s)", self.store_display_name, store.name)
                    self.store_name = store.name
                    return store.name
        except Exception as exc:
            logger.warning("Could not list File Search Stores (%s); creating a new store.", exc)

        created = self.client.file_search_stores.create(
            config={
                "display_name": self.store_display_name,
                "embedding_model": self.embedding_model,
            }
        )
        self.store_name = created.name
        logger.info("Created File Search Store: %s (display_name=%s, embedding_model=%s)", created.name, self.store_display_name, self.embedding_model)
        return created.name

    def prepare_chunks(self, article: ScrapedArticle) -> list[MarkdownChunk]:
        """Run the local heading-aware, code-block-safe chunker for an article."""
        return chunk_markdown(
            article.markdown_body,
            title=article.title,
            article_url=article.article_url,
            max_tokens=self.max_chunk_tokens,
            overlap_tokens=self.chunk_overlap_tokens,
        )

    def _wait_for_operation(self, operation: Any, label: str) -> Any:
        deadline = time.monotonic() + self.poll_timeout_seconds
        current = operation
        while not getattr(current, "done", False):
            if time.monotonic() >= deadline:
                raise TimeoutError(f"Timed out waiting for File Search import operation: {label}")
            time.sleep(self.poll_interval_seconds)
            current = self.client.operations.get(current)
        error = getattr(current, "error", None)
        if error:
            raise RuntimeError(f"File Search import failed for {label}: {error}")
        return current

    def _delete_document_if_exists(self, document_name: str | None) -> None:
        if not document_name:
            return
        try:
            self.client.file_search_stores.documents.delete(
                name=document_name,
                config={"force": True},
            )
            logger.info("Deleted previous document version: %s", document_name)
        except Exception as exc:
            logger.warning("Failed to delete old document %s (continuing with import): %s", document_name, exc)

    def _extract_document_name(self, operation: Any) -> str | None:
        response = getattr(operation, "response", None)
        if response is None:
            return None
        doc_name = getattr(response, "document_name", None) or getattr(response, "name", None)
        if doc_name:
            return str(doc_name)
        if isinstance(response, dict):
            val = response.get("document_name") or response.get("name")
            return str(val) if val else None
        return None

    def upload_article(
        self,
        article: ScrapedArticle,
        *,
        store_name: str,
        status: str,
        previous_document_name: str | None = None,
    ) -> UploadResult:
        """Chunk an article, upload it via Files API, and attach/import it into the File Search Store."""
        chunks = self.prepare_chunks(article)
        if not chunks:
            raise ValueError(f"Article {article.article_id} ({article.slug}) produced 0 chunks")

        prepared_markdown = render_chunked_markdown(chunks)
        custom_metadata = [
            {"key": "article_id", "string_value": article.article_id},
            {"key": "slug", "string_value": article.slug},
            {"key": "article_url", "string_value": article.article_url},
            {"key": "updated_at", "string_value": article.updated_at},
            {"key": "content_hash", "string_value": article.content_hash},
            {"key": "chunk_count", "numeric_value": len(chunks)},
        ]

        # Replace stale embeddings when updating an existing article.
        if status == "updated" and previous_document_name:
            self._delete_document_if_exists(previous_document_name)

        uploaded_raw = None
        tmp_path: Path | None = None
        try:
            with tempfile.NamedTemporaryFile(
                mode="w",
                encoding="utf-8",
                suffix=".md",
                prefix=f"{article.slug[:40]}-",
                delete=False,
            ) as tmp_file:
                tmp_file.write(prepared_markdown)
                tmp_path = Path(tmp_file.name)

            uploaded_raw = self.client.files.upload(
                file=str(tmp_path),
                config={
                    "display_name": f"{article.slug}.md",
                    "mime_type": "text/markdown",
                },
            )

            operation = self.client.file_search_stores.import_file(
                file_search_store_name=store_name,
                file_name=uploaded_raw.name,
                config={
                    "custom_metadata": custom_metadata,
                    "chunking_config": {
                        "white_space_config": {
                            "max_tokens_per_chunk": self.max_chunk_tokens,
                            "max_overlap_tokens": self.chunk_overlap_tokens,
                        }
                    },
                },
            )
            completed = self._wait_for_operation(operation, label=f"{article.slug}.md")
            document_name = self._extract_document_name(completed)
            logger.info(
                "Attached %s.md -> %s (status=%s, chunks=%d, doc=%s)",
                article.slug,
                store_name,
                status,
                len(chunks),
                document_name or "indexed",
            )
            return UploadResult(
                article_id=article.article_id,
                slug=article.slug,
                document_name=document_name,
                chunk_count=len(chunks),
                status=status,
            )
        finally:
            if tmp_path is not None and tmp_path.exists():
                try:
                    tmp_path.unlink()
                except OSError:
                    pass
            if self.cleanup_raw_files and uploaded_raw is not None:
                try:
                    self.client.files.delete(name=uploaded_raw.name)
                except Exception as exc:
                    logger.debug("Could not delete temporary Files API object %s: %s", uploaded_raw.name, exc)
