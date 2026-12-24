FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    DATA_DIR=/app/data \
    STATE_FILE=/app/state/sync_state.json

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY main.py .
COPY src ./src

RUN mkdir -p /app/data /app/state \
    && useradd --create-home --uid 1000 appuser \
    && chown -R appuser:appuser /app

USER appuser

# Using ENTRYPOINT ["python"] with CMD ["main.py"] ensures both:
#   docker run -e API_KEY=... <image>
#   docker run -e API_KEY=... <image> main.py
# execute the sync job once and exit cleanly with code 0.
ENTRYPOINT ["python"]
CMD ["main.py"]
