"""Heading-aware, code-block-safe Markdown chunker with overlap.

Strategy:
1. Split Markdown into atomic blocks (headings, fenced code blocks, tables, lists, paragraphs).
   Fenced code blocks are never sliced mid-block unless a single block exceeds `max_tokens`.
2. Track the active heading hierarchy (`H1 > H2 > H3`) as section context.
3. Pack consecutive blocks inside a section until `max_tokens` is reached.
4. When continuing within the same section, carry over trailing blocks up to `overlap_tokens`
   so adjacent chunks retain semantic continuity without breaking Markdown links or code fences.
5. Prepend compact retrieval context (`Title`, `Section`, `Article URL:`) to every chunk so each
   embedded segment stays self-contained and directly citable.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

_HEADING_RE = re.compile(r"^(#{1,6})\s+(.+?)\s*$")
_FENCE_OPEN_RE = re.compile(r"^(`{3,}|~{3,})([^\n]*)$")
_TOKEN_RE = re.compile(r"\S+")


@dataclass(frozen=True)
class MarkdownChunk:
    """Single semantic chunk generated from a Markdown article."""

    index: int
    heading_path: str
    article_url: str
    text: str
    token_count: int


def estimate_tokens(text: str) -> int:
    """Fast, deterministic token estimate (~1.3x whitespace-delimited words)."""
    words = len(_TOKEN_RE.findall(text))
    if words == 0:
        return 0
    return max(1, int(round(words * 1.3)))


def _parse_blocks(markdown: str) -> list[tuple[str, str]]:
    """Split Markdown into `(kind, text)` blocks where kind is `'heading'`, `'code'`, or `'body'`."""
    lines = markdown.replace("\r\n", "\n").split("\n")
    blocks: list[tuple[str, str]] = []
    i = 0
    n = len(lines)

    while i < n:
        line = lines[i]
        if not line.strip():
            i += 1
            continue

        fence_match = _FENCE_OPEN_RE.match(line)
        if fence_match:
            fence = fence_match.group(1)
            fence_char = fence[0]
            fence_len = len(fence)
            code_lines = [line]
            i += 1
            while i < n:
                code_lines.append(lines[i])
                if re.match(rf"^{re.escape(fence_char)}{{{fence_len},}}\s*$", lines[i]):
                    i += 1
                    break
                i += 1
            blocks.append(("code", "\n".join(code_lines)))
            continue

        heading_match = _HEADING_RE.match(line)
        if heading_match:
            blocks.append(("heading", line.strip()))
            i += 1
            continue

        body_lines: list[str] = []
        while i < n:
            curr = lines[i]
            if not curr.strip():
                break
            if _FENCE_OPEN_RE.match(curr) or _HEADING_RE.match(curr):
                break
            body_lines.append(curr)
            i += 1
        blocks.append(("body", "\n".join(body_lines).strip()))

    return blocks


def _split_oversized_body_block(text: str, budget_tokens: int) -> list[str]:
    """Split an oversized non-code paragraph on sentence/line boundaries without breaking links."""
    if estimate_tokens(text) <= budget_tokens:
        return [text]

    # Prefer splitting on newline first (e.g. long lists or tables).
    units = text.split("\n") if "\n" in text else re.split(r"(?<=[.!?])\s+(?![^[]*\]\()", text)
    parts: list[str] = []
    current: list[str] = []
    current_tokens = 0
    sep = "\n" if "\n" in text else " "

    for unit in units:
        unit_tokens = estimate_tokens(unit)
        if current and current_tokens + unit_tokens > budget_tokens:
            parts.append(sep.join(current))
            current = [unit]
            current_tokens = unit_tokens
        else:
            current.append(unit)
            current_tokens += unit_tokens
    if current:
        parts.append(sep.join(current))
    return parts


def _build_header(title: str, heading_path: str, article_url: str) -> str:
    lines: list[str] = []
    if heading_path:
        lines.append(f"## {heading_path}")
    elif title:
        lines.append(f"## {title}")
    if article_url:
        lines.append(f"Article URL: {article_url}")
    return "\n".join(lines)


def _select_overlap(blocks: list[str], overlap_tokens: int) -> list[str]:
    if overlap_tokens <= 0 or not blocks:
        return []
    selected: list[str] = []
    total = 0
    for block in reversed(blocks):
        t = estimate_tokens(block)
        # Never carry a giant code block as overlap.
        if selected and total + t > overlap_tokens:
            break
        if not selected and t > overlap_tokens * 2:
            break
        selected.insert(0, block)
        total += t
    return selected


def chunk_markdown(
    markdown: str,
    *,
    title: str = "",
    article_url: str = "",
    max_tokens: int = 450,
    overlap_tokens: int = 60,
) -> list[MarkdownChunk]:
    """Split a Markdown article into context-enriched semantic chunks."""
    if max_tokens < 50:
        raise ValueError("max_tokens must be >= 50")
    if overlap_tokens < 0 or overlap_tokens >= max_tokens:
        raise ValueError("overlap_tokens must satisfy 0 <= overlap_tokens < max_tokens")

    parsed = _parse_blocks(markdown)
    if not parsed:
        return []

    heading_stack: list[tuple[int, str]] = []
    if title:
        heading_stack.append((1, title.strip()))

    chunks: list[MarkdownChunk] = []
    current_blocks: list[str] = []
    current_section = " > ".join(text for _, text in heading_stack) or title

    def emit_chunk(blocks_to_emit: list[str], section_label: str) -> None:
        if not blocks_to_emit:
            return
        header = _build_header(title, section_label, article_url)
        body = "\n\n".join(b for b in blocks_to_emit if b.strip())
        if not body:
            return
        full_text = f"{header}\n\n{body}" if header else body
        chunks.append(
            MarkdownChunk(
                index=len(chunks),
                heading_path=section_label,
                article_url=article_url,
                text=full_text,
                token_count=estimate_tokens(full_text),
            )
        )

    for kind, content in parsed:
        # Skip duplicate leading `Article URL:` line since every chunk header carries it.
        if kind == "body" and article_url and content.strip() == f"Article URL: {article_url.strip()}":
            continue

        if kind == "heading":
            match = _HEADING_RE.match(content)
            level = len(match.group(1))
            label = match.group(2).strip()
            # Flush previous section before changing heading context.
            if current_blocks:
                emit_chunk(current_blocks, current_section)
                current_blocks = []
            heading_stack = [item for item in heading_stack if item[0] < level]
            heading_stack.append((level, label))
            current_section = " > ".join(text for _, text in heading_stack)
            continue

        header_cost = estimate_tokens(_build_header(title, current_section, article_url))
        body_budget = max(40, max_tokens - header_cost)

        # Keep fenced code blocks atomic; split only oversized plain-text blocks.
        candidates = (
            [content]
            if kind == "code"
            else _split_oversized_body_block(content, body_budget)
        )

        for block in candidates:
            candidate_tokens = estimate_tokens("\n\n".join(current_blocks + [block]))
            if current_blocks and candidate_tokens > body_budget:
                emit_chunk(current_blocks, current_section)
                overlap = _select_overlap(current_blocks, overlap_tokens)
                # Ensure adding overlap doesn't immediately crowd out the new block.
                while overlap and estimate_tokens("\n\n".join(overlap + [block])) > body_budget:
                    overlap.pop(0)
                current_blocks = overlap + [block]
            else:
                current_blocks.append(block)

    if current_blocks:
        emit_chunk(current_blocks, current_section)

    return chunks


def render_chunked_markdown(chunks: list[MarkdownChunk]) -> str:
    """Render semantic chunks into a single uploadable Markdown file with clear boundaries."""
    return "\n\n---\n\n".join(chunk.text for chunk in chunks).strip() + ("\n" if chunks else "")
