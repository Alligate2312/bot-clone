"""Unit tests for heading-aware, code-block-safe Markdown chunker."""

from src.chunker import chunk_markdown


def test_preserves_heading_context_url_and_code_block_integrity() -> None:
    md = """# API Guide

Article URL: https://support.example.com/hc/en-us/articles/77

## Pair Screen

Use the mutation below after reading [pairing docs](/hc/en-us/articles/11).

```graphql
mutation {
  pairDevice(payload: { pairingCode: "123456" }) {
    _id
    deviceName
    UUID
    currentAssetId
  }
}
```

## Assign Content

Assign a playlist with the `updateDevice` mutation.
"""
    chunks = chunk_markdown(
        md,
        title="API Guide",
        article_url="https://support.example.com/hc/en-us/articles/77",
        max_tokens=160,
        overlap_tokens=30,
    )

    assert len(chunks) >= 2
    assert all("Article URL: https://support.example.com/hc/en-us/articles/77" in c.text for c in chunks)
    assert any("API Guide > Pair Screen" in c.heading_path for c in chunks)
    assert any("API Guide > Assign Content" in c.heading_path for c in chunks)

    # Code fence must remain intact inside a single chunk.
    code_chunks = [c for c in chunks if "pairDevice(" in c.text]
    assert len(code_chunks) == 1
    assert "```graphql" in code_chunks[0].text
    assert code_chunks[0].text.count("```") == 2

    # Relative link preserved intact.
    assert any("[pairing docs](/hc/en-us/articles/11)" in c.text for c in chunks)


def test_creates_overlap_within_long_section() -> None:
    paragraphs = [f"Paragraph {i}: " + " ".join(["word"] * 18) + "." for i in range(9)]
    md = "## Long Section\n\n" + "\n\n".join(paragraphs)

    chunks = chunk_markdown(
        md,
        title="Guide",
        article_url="https://support.example.com/hc/en-us/articles/88",
        max_tokens=120,
        overlap_tokens=35,
    )

    assert len(chunks) >= 3
    # Every adjacent pair within the section should share at least one overlapping paragraph.
    for left, right in zip(chunks, chunks[1:]):
        assert any(
            f"Paragraph {i}:" in left.text and f"Paragraph {i}:" in right.text
            for i in range(9)
        )
