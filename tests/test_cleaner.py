"""Unit tests for HTML-to-Markdown cleaning."""

from src.cleaner import (
    compute_content_hash,
    extract_relative_links,
    format_markdown_document,
    html_to_markdown,
    slugify,
    strip_frontmatter,
)


def test_strips_nav_ads_scripts_and_preserves_headings_links_code() -> None:
    raw_html = """
    <html>
      <body>
        <nav class="main-nav"><a href="/home">Home</a><a href="/pricing">Pricing</a></nav>
        <div class="ad-banner">Buy now! 50% off!</div>
        <script>console.log("tracking");</script>
        <style>.x { color: red; }</style>
        <article class="article-body">
          <h2>Setup Steps</h2>
          <p>Read the <a href="/hc/en-us/articles/123-network-ports">network guide</a> and use <code>pairDevice</code>.</p>
          <pre><code class="language-json" data-language="json">mutation {<br>  pairDevice(payload: {<span class="token string">"code"</span>: "ABC"})<br>}</code></pre>
          <div class="related-articles"><a href="/spam">Ignore me</a></div>
        </article>
        <footer>Copyright 2026</footer>
      </body>
    </html>
    """

    md = html_to_markdown(
        raw_html,
        title="Quickstart Guide",
        article_url="https://support.example.com/hc/en-us/articles/999-quickstart",
    )

    assert "# Quickstart Guide" in md
    assert "Article URL: https://support.example.com/hc/en-us/articles/999-quickstart" in md
    assert "## Setup Steps" in md
    assert "[network guide](/hc/en-us/articles/123-network-ports)" in md
    assert "`pairDevice`" in md
    assert "```json\nmutation {\n  pairDevice(payload: {\"code\": \"ABC\"})\n}\n```" in md

    # Noise stripped completely.
    for unwanted in ["Home", "Pricing", "50% off", "tracking", "color: red", "Ignore me", "Copyright 2026"]:
        assert unwanted not in md
    assert "<div" not in md and "<span" not in md and "<script" not in md

    rel_links = extract_relative_links(md)
    assert rel_links == ["/hc/en-us/articles/123-network-ports"]


def test_preserves_tables_lists_and_blockquotes() -> None:
    raw_html = """
    <p>Follow these steps:</p>
    <ol>
      <li>Open settings</li>
      <li>Select port <strong>443</strong></li>
    </ol>
    <table>
      <tr><th>Port</th><th>Protocol</th></tr>
      <tr><td>443</td><td>HTTPS</td></tr>
    </table>
    <blockquote><p>Important note.</p></blockquote>
    """
    md = html_to_markdown(raw_html)
    assert "1. Open settings" in md
    assert "2. Select port **443**" in md
    assert "| Port | Protocol |" in md
    assert "| 443 | HTTPS |" in md
    assert "> Important note." in md


def test_frontmatter_roundtrip_and_stable_hash() -> None:
    body = "# Title\n\nSome clean text.\n"
    h1 = compute_content_hash(body)
    h2 = compute_content_hash(body.replace("\n", "\r\n").strip())
    assert h1 == h2

    doc = format_markdown_document(
        {
            "id": "42",
            "title": 'Article "Quoted"',
            "article_url": "https://support.example.com/hc/en-us/articles/42",
            "content_hash": h1,
        },
        body,
    )
    meta, parsed_body = strip_frontmatter(doc)
    assert meta["id"] == "42"
    assert meta["title"] == 'Article "Quoted"'
    assert meta["content_hash"] == h1
    assert parsed_body.strip() == body.strip()


def test_slugify_sanitizes_special_chars() -> None:
    assert slugify("4414553099667-GraphQL_API: Pair & Assign!") == "4414553099667-graphql-api-pair-assign"
    assert len(slugify("a" * 150, max_length=60)) == 60
