# kestrel-index-7m4q

Automated Help Center scraper, Markdown normalizer, heading-aware chunker, and delta-sync uploader for Google Gemini **File Search Stores** (`google-genai` SDK).

## Structure
- `main.py` — End-to-end pipeline: re-scrape → delta check → chunk → upload changes → save state atomically.
- `src/scraper.py` — Zendesk Help Center API client (`/api/v2/help_center/.../articles.json`) with retries and pagination.
- `src/cleaner.py` — Strips nav/ads/scripts/redundant HTML; preserves headings, tables, fenced code blocks (including `<br>` line breaks), and relative links; emits YAML frontmatter + SHA-256 hash.
- `src/chunker.py` — Heading-aware, code-block-safe, overlapping Markdown chunker with `Article URL:` headers.
- `src/delta.py` — Detects `added`, `updated` (`content_hash` or `updated_at`), and `skipped` articles using `state/sync_state.json`.
- `src/uploader.py` — Uploads via Files API, attaches/imports into Gemini File Search Store with `custom_metadata` and `chunking_config`, and deletes stale doc versions on update.
- `tests/` — `pytest` unit and integration tests.

## Chunking Strategy
1. **Block parsing**: Separates headings, fenced code blocks, and prose blocks. Fenced code blocks stay intact (never split mid-block).
2. **Heading hierarchy**: Splits on Markdown headings (`H1–H3`) and tracks the breadcrumb path (`Title > Section > Subsection`).
3. **Token budget + overlap**: Packs blocks up to `MAX_CHUNK_TOKENS` (`450`, estimated at ~1.3× word count) with trailing-block overlap (`CHUNK_OVERLAP_TOKENS=60`) inside the same section without breaking links or fences.
4. **Citation context**: Prepends `Title > Section` and `Article URL:` to every chunk and attaches `article_url`, `article_id`, `slug`, `updated_at`, `content_hash`, and `chunk_count` as Gemini `custom_metadata`.

## Setup & Local Run
```bash
python -m venv .venv
source .venv/bin/activate  # Windows: .venv\Scripts\activate
pip install -r requirements.txt
cp .env.sample .env        # Set API_KEY=<your Gemini API key>
```
Run tests, dry-run (no API cost), and full sync:
```bash
pytest -v
python main.py --dry-run
python main.py
```

## Docker Run
```bash
docker build -t kestrel-index-7m4q .
docker run --rm -e API_KEY="YOUR_GEMINI_API_KEY" \
  -v "$(pwd)/data:/app/data" -v "$(pwd)/state:/app/state" \
  kestrel-index-7m4q main.py
```
Runs once and exits with code `0` on success. Persist `state/` (or mount a volume/bucket in cloud jobs) so subsequent runs detect delta accurately.

## UI Assistant System Prompt
```text
You are OptiBot, the customer-support bot for OptiSigns.com.
Tone: helpful, factual, concise.
Only answer using the uploaded docs.
Max 5 bullet points; else link to the doc.
Cite up to 3 "Article URL:" lines per reply.
```

## Cloud Daily Run Logs
- Schedule / Job URL: `<paste daily cloud job link here>`
- Latest run log URL: `<paste latest run log link here>`

## Sanity Check Screenshots
- Vector Store attached files: `<paste screenshot / image link here>`
- Assistant Q&A with `Article URL:` citations: `<paste screenshot / image link here>`
