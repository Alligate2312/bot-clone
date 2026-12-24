"""HTML-to-Markdown cleaner for Help Center articles.

Preserves headings, fenced/inline code blocks, tables, lists, and relative links
while stripping navigation chrome, ads, scripts, styles, and redundant HTML tags.
"""

from __future__ import annotations

import hashlib
import re
from typing import Iterable

from bs4 import BeautifulSoup, Comment, NavigableString, Tag

# Tags whose entire subtrees are removed before conversion.
_DROP_TAGS = (
    "nav",
    "header",
    "footer",
    "aside",
    "script",
    "style",
    "noscript",
    "template",
    "form",
    "button",
    "svg",
    "canvas",
    "iframe",
    "object",
    "embed",
)

# Class / id substrings indicating ads, navigation chrome, banners, or widgets.
_NOISE_ATTR_PATTERN = re.compile(
    r"(?:^|[\s_-])("
    r"nav|navbar|breadcrumb|breadcrumbs|sidebar|footer|header|"
    r"ad|ads|advert|advertisement|ad-banner|promo|promotion|sponsored|"
    r"cookie|consent|popup|modal|newsletter|subscribe|social-share|share-buttons|"
    r"related-articles|article-votes|article-comments|toc-widget|skip-link"
    r")(?:$|[\s_-])",
    re.IGNORECASE,
)

# Language detection from class attributes like `language-json`, `lang-python`, `highlight-bash`.
_LANG_PATTERN = re.compile(r"\b(?:language|lang|highlight)-([a-zA-Z0-9_+#-]+)\b", re.IGNORECASE)

_MULTI_NEWLINE_RE = re.compile(r"\n{3,}")
_TRAILING_WS_RE = re.compile(r"[ \t]+\n")
_INLINE_SPACE_RE = re.compile(r"[ \t\f\v]+")
_HTML_TAG_RESIDUE_RE = re.compile(r"</?(?:div|span|font|o:p|section|article|main|center|u)\b[^>]*>", re.IGNORECASE)


def _is_noise_element(tag: Tag) -> bool:
    if tag.name in _DROP_TAGS:
        return True
    role = (tag.get("role") or "").strip().lower()
    if role in {"navigation", "banner", "contentinfo", "complementary", "dialog"}:
        return True
    if str(tag.get("aria-hidden", "")).strip().lower() == "true":
        return True
    classes = " ".join(tag.get("class") or [])
    el_id = str(tag.get("id") or "")
    combined = f"{classes} {el_id}".strip()
    if combined and _NOISE_ATTR_PATTERN.search(combined):
        # Never drop an element that wraps a code block or primary article body.
        if tag.name in {"pre", "code", "h1", "h2", "h3", "h4", "h5", "h6"}:
            return False
        if "article-body" in combined.lower():
            return False
        return True
    return False


def _detect_code_language(pre_tag: Tag, code_tag: Tag | None) -> str:
    candidates: list[str] = []
    for node in (code_tag, pre_tag):
        if node is None:
            continue
        data_lang = node.get("data-language") or node.get("data-lang")
        if data_lang:
            candidates.append(str(data_lang).strip().lower())
        classes = " ".join(node.get("class") or [])
        match = _LANG_PATTERN.search(classes)
        if match:
            candidates.append(match.group(1).lower())
    for lang in candidates:
        cleaned = re.sub(r"[^a-z0-9_+#-]", "", lang)
        if cleaned and cleaned not in {"none", "plaintext"}:
            return cleaned
    return ""


def _extract_pre_text(node: Tag) -> str:
    """Extract raw text from a <pre> block while turning <br> tags into newlines."""
    parts: list[str] = []
    for child in node.descendants:
        if isinstance(child, Comment):
            continue
        if isinstance(child, Tag) and child.name == "br":
            parts.append("\n")
        elif isinstance(child, NavigableString):
            parts.append(str(child))
    text = "".join(parts).replace("\r\n", "\n").replace("\r", "\n").replace("\xa0", " ")
    # Trim only outer blank lines while keeping indentation inside code intact.
    lines = text.split("\n")
    while lines and not lines[0].strip():
        lines.pop(0)
    while lines and not lines[-1].strip():
        lines.pop()
    return "\n".join(line.rstrip() for line in lines)


def _escape_fence(code_text: str) -> str:
    """Pick a fence longer than any backtick run inside the code block."""
    runs = re.findall(r"`+", code_text)
    max_len = max((len(r) for r in runs), default=2)
    return "`" * max(3, max_len + 1)


def _render_inline(node: Tag | NavigableString) -> str:
    if isinstance(node, Comment):
        return ""
    if isinstance(node, NavigableString):
        text = str(node).replace("\xa0", " ")
        return _INLINE_SPACE_RE.sub(" ", text)

    name = node.name.lower()
    if name == "br":
        return "\n"
    if name == "code":
        raw = node.get_text().replace("\xa0", " ").strip()
        if not raw:
            return ""
        ticks = "`" if "`" not in raw else "``"
        pad = " " if raw.startswith("`") or raw.endswith("`") else ""
        return f"{ticks}{pad}{raw}{pad}{ticks}"
    if name == "a":
        href = (node.get("href") or "").strip()
        label = "".join(_render_inline(child) for child in node.children).strip()
        # Keep relative links (e.g., /hc/en-us/articles/...) and absolute links intact.
        if not href or href.lower().startswith("javascript:"):
            return label
        if not label:
            return ""
        # Avoid breaking Markdown link syntax if label contains unescaped newlines.
        label = re.sub(r"\s+", " ", label)
        return f"[{label}]({href})"
    if name == "img":
        alt = (node.get("alt") or "").strip()
        src = (node.get("src") or "").strip()
        if alt and src:
            return f"![{alt}]({src})"
        if alt:
            return alt
        return ""
    if name in {"strong", "b"}:
        inner = "".join(_render_inline(c) for c in node.children)
        stripped = inner.strip()
        if not stripped:
            return ""
        lead = " " if inner.startswith(" ") else ""
        trail = " " if inner.endswith(" ") else ""
        return f"{lead}**{stripped}**{trail}"
    if name in {"em", "i"}:
        inner = "".join(_render_inline(c) for c in node.children)
        stripped = inner.strip()
        if not stripped:
            return ""
        lead = " " if inner.startswith(" ") else ""
        trail = " " if inner.endswith(" ") else ""
        return f"{lead}*{stripped}*{trail}"
    if name in {"del", "s", "strike"}:
        inner = "".join(_render_inline(c) for c in node.children).strip()
        return f"~~{inner}~~" if inner else ""
    if name == "pre":
        code_child = node.find("code")
        lang = _detect_code_language(node, code_child)
        code_text = _extract_pre_text(code_child or node)
        fence = _escape_fence(code_text)
        return f"\n\n{fence}{lang}\n{code_text}\n{fence}\n\n"

    return "".join(_render_inline(child) for child in node.children)


def _render_table(table_tag: Tag) -> str:
    rows: list[list[str]] = []
    for tr in table_tag.find_all("tr"):
        # Skip rows belonging to nested tables.
        if tr.find_parent("table") is not table_tag:
            continue
        cells = tr.find_all(["th", "td"], recursive=False)
        if not cells:
            continue
        rendered_cells: list[str] = []
        for cell in cells:
            cell_text = "".join(_render_inline(c) for c in cell.children)
            cell_text = re.sub(r"\s*\n\s*", "<br>", cell_text.strip())
            cell_text = cell_text.replace("|", "\\|")
            rendered_cells.append(cell_text)
        rows.append(rendered_cells)

    if not rows:
        return ""
    width = max(len(r) for r in rows)
    normalized = [r + [""] * (width - len(r)) for r in rows]
    header = normalized[0]
    sep = ["---"] * width
    lines = [
        "| " + " | ".join(header) + " |",
        "| " + " | ".join(sep) + " |",
    ]
    for row in normalized[1:]:
        lines.append("| " + " | ".join(row) + " |")
    return "\n".join(lines)


def _render_list(list_tag: Tag, indent: int = 0) -> str:
    ordered = list_tag.name == "ol"
    lines: list[str] = []
    index = 1
    prefix_space = "  " * indent

    for li in list_tag.find_all("li", recursive=False):
        inline_parts: list[str] = []
        nested_blocks: list[str] = []
        for child in li.children:
            if isinstance(child, Tag) and child.name in {"ul", "ol"}:
                nested_blocks.append(_render_list(child, indent=indent + 1))
            elif isinstance(child, Tag) and child.name == "pre":
                code_child = child.find("code")
                lang = _detect_code_language(child, code_child)
                code_text = _extract_pre_text(code_child or child)
                fence = _escape_fence(code_text)
                indented_code = "\n".join(
                    f"{prefix_space}  {line}" if line else "" for line in code_text.split("\n")
                )
                nested_blocks.append(f"{prefix_space}  {fence}{lang}\n{indented_code}\n{prefix_space}  {fence}")
            elif isinstance(child, Tag) and child.name == "p":
                text = "".join(_render_inline(c) for c in child.children).strip()
                if text:
                    inline_parts.append(text)
            else:
                inline_parts.append(_render_inline(child))

        item_text = " ".join(part.strip() for part in inline_parts if part and part.strip())
        item_text = re.sub(r"[ \t]+\n", "\n", item_text).strip()
        marker = f"{index}." if ordered else "-"
        if item_text:
            lines.append(f"{prefix_space}{marker} {item_text}")
        elif nested_blocks:
            lines.append(f"{prefix_space}{marker}")
        for nested in nested_blocks:
            if nested:
                lines.append(nested)
        index += 1

    return "\n".join(lines)


def _render_blocks(container: Tag) -> list[str]:
    blocks: list[str] = []
    inline_buffer: list[str] = []

    def flush_inline() -> None:
        text = "".join(inline_buffer).strip()
        inline_buffer.clear()
        if text:
            blocks.append(text)

    for child in container.children:
        if isinstance(child, Comment):
            continue
        if isinstance(child, NavigableString):
            text = str(child).replace("\xa0", " ")
            if text.strip():
                inline_buffer.append(_INLINE_SPACE_RE.sub(" ", text))
            continue

        name = child.name.lower()
        if name in {"h1", "h2", "h3", "h4", "h5", "h6"}:
            flush_inline()
            level = int(name[1])
            heading = "".join(_render_inline(c) for c in child.children).strip()
            heading = re.sub(r"\s+", " ", heading)
            if heading:
                blocks.append(f"{'#' * level} {heading}")
        elif name == "pre":
            flush_inline()
            code_child = child.find("code")
            lang = _detect_code_language(child, code_child)
            code_text = _extract_pre_text(code_child or child)
            if code_text:
                fence = _escape_fence(code_text)
                blocks.append(f"{fence}{lang}\n{code_text}\n{fence}")
        elif name in {"ul", "ol"}:
            flush_inline()
            rendered = _render_list(child)
            if rendered:
                blocks.append(rendered)
        elif name == "table":
            flush_inline()
            rendered = _render_table(child)
            if rendered:
                blocks.append(rendered)
        elif name == "blockquote":
            flush_inline()
            inner = "\n\n".join(_render_blocks(child)).strip()
            if inner:
                quoted = "\n".join(f"> {line}" if line else ">" for line in inner.split("\n"))
                blocks.append(quoted)
        elif name == "hr":
            flush_inline()
            blocks.append("---")
        elif name in {"p", "div", "section", "article", "main", "figure", "figcaption"}:
            flush_inline()
            sub_blocks = _render_blocks(child)
            if sub_blocks:
                blocks.extend(sub_blocks)
        else:
            inline_buffer.append(_render_inline(child))

    flush_inline()
    return blocks


def _strip_noise(soup: BeautifulSoup) -> None:
    for comment in soup.find_all(string=lambda s: isinstance(s, Comment)):
        comment.extract()

    # Collect tags to remove first to avoid mutating the tree during iteration.
    to_remove: list[Tag] = []
    for tag in soup.find_all(True):
        if _is_noise_element(tag):
            to_remove.append(tag)
    for tag in to_remove:
        if tag.parent is not None:
            tag.decompose()


def _normalize_whitespace(markdown: str) -> str:
    text = markdown.replace("\r\n", "\n").replace("\r", "\n").replace("\xa0", " ")
    text = _HTML_TAG_RESIDUE_RE.sub("", text)
    # Preserve fenced code blocks while normalizing prose whitespace.
    segments = re.split(r"(^`{3,}[^\n]*\n.*?\n`{3,}$)", text, flags=re.MULTILINE | re.DOTALL)
    cleaned_segments: list[str] = []
    for i, seg in enumerate(segments):
        if i % 2 == 1:
            cleaned_segments.append(seg)
        else:
            seg = _TRAILING_WS_RE.sub("\n", seg)
            seg = _MULTI_NEWLINE_RE.sub("\n\n", seg)
            cleaned_segments.append(seg)
    return "".join(cleaned_segments).strip() + "\n" if "".join(cleaned_segments).strip() else ""


def html_to_markdown(html: str, *, title: str | None = None, article_url: str | None = None) -> str:
    """Convert raw Help Center HTML into clean Markdown.

    Optionally prepends an H1 title and `Article URL:` line for retrieval citations.
    """
    soup = BeautifulSoup(html or "", "html.parser")
    _strip_noise(soup)

    root = soup.find("body") or soup
    blocks = _render_blocks(root)

    header_parts: list[str] = []
    if title:
        clean_title = re.sub(r"\s+", " ", title).strip()
        # Avoid duplicating H1 if the article body already begins with the same H1.
        if clean_title and not (blocks and blocks[0].lower() == f"# {clean_title}".lower()):
            header_parts.append(f"# {clean_title}")
    if article_url:
        header_parts.append(f"Article URL: {article_url.strip()}")

    all_blocks = header_parts + blocks
    return _normalize_whitespace("\n\n".join(all_blocks))


def compute_content_hash(markdown_body: str) -> str:
    """Compute a stable SHA-256 hash over normalized Markdown content."""
    normalized = markdown_body.replace("\r\n", "\n").strip()
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()


def _yaml_quote(value: str | int | None) -> str:
    if value is None:
        return "null"
    if isinstance(value, int):
        return str(value)
    escaped = str(value).replace("\\", "\\\\").replace('"', '\\"').replace("\n", " ")
    return f'"{escaped}"'


def format_markdown_document(metadata: dict[str, str | int | None], markdown_body: str) -> str:
    """Wrap normalized Markdown content with YAML frontmatter metadata."""
    lines = ["---"]
    for key, value in metadata.items():
        lines.append(f"{key}: {_yaml_quote(value)}")
    lines.append("---")
    lines.append("")
    lines.append(markdown_body.strip())
    lines.append("")
    return "\n".join(lines)


def slugify(text: str, *, max_length: int = 80) -> str:
    """Convert a string into a safe filesystem slug."""
    lowered = text.lower().strip()
    slug = re.sub(r"[^a-z0-9]+", "-", lowered).strip("-")
    if len(slug) > max_length:
        slug = slug[:max_length].rstrip("-")
    return slug or "article"


def strip_frontmatter(text: str) -> tuple[dict[str, str], str]:
    """Parse simple YAML frontmatter written by `format_markdown_document`."""
    normalized = text.replace("\r\n", "\n")
    if not normalized.startswith("---\n"):
        return {}, normalized
    end = normalized.find("\n---\n", 4)
    if end == -1:
        return {}, normalized
    raw_meta = normalized[4:end]
    body = normalized[end + 5 :].lstrip("\n")
    meta: dict[str, str] = {}
    for line in raw_meta.splitlines():
        if ":" not in line:
            continue
        k, v = line.split(":", 1)
        val = v.strip()
        if len(val) >= 2 and val[0] == '"' and val[-1] == '"':
            val = val[1:-1].replace('\\"', '"').replace("\\\\", "\\")
        meta[k.strip()] = val
    return meta, body


def extract_relative_links(markdown: str, *, prefixes: Iterable[str] = ("/", "./", "../")) -> list[str]:
    """Return Markdown link targets that are relative paths (utility for validation/tests)."""
    links = re.findall(r"\[[^\]]+\]\(([^)\s]+)\)", markdown)
    return [href for href in links if href.startswith(tuple(prefixes))]
