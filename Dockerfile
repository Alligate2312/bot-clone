# Build dependencies in a separate stage so install-time files stay out of runtime.
FROM python:3.12-slim AS builder

ENV VIRTUAL_ENV=/opt/venv \
    PATH="/opt/venv/bin:$PATH" \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PYTHONDONTWRITEBYTECODE=1

WORKDIR /build
RUN python -m venv "$VIRTUAL_ENV"

# Keep dependency installation cached when only application code changes.
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

FROM python:3.12-slim AS runtime

ENV VIRTUAL_ENV=/opt/venv \
    PATH="/opt/venv/bin:$PATH" \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    DATA_DIR=/app/data \
    STATE_FILE=/app/state/sync_state.json

WORKDIR /app

COPY --from=builder /opt/venv /opt/venv
COPY --chown=1000:1000 main.py .
COPY --chown=1000:1000 src ./src

RUN mkdir -p /app/data /app/state \
    && useradd --create-home --uid 1000 appuser \
    && chown -R appuser:appuser /app/data /app/state

USER 1000:1000

# Preserve the one-shot job entrypoint and allow an optional command override.
ENTRYPOINT ["python"]
CMD ["main.py"]
