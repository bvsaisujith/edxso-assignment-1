# Slim image: Playwright + headless Chromium only (the full Playwright base
# image is ~1.8 GB and pulls slowly on small links).
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PLAYWRIGHT_BROWSERS_PATH=/ms-playwright

RUN groupadd --system app && useradd --system --gid app --create-home app \
    && apt-get update \
    && apt-get install -y --no-install-recommends libatomic1 \
    && rm -rf /var/lib/apt/lists/*

RUN pip install --no-cache-dir "playwright==1.66.1" "psycopg[binary]==3.3.11" \
    && playwright install --with-deps chromium \
    && chmod -R a+rX /ms-playwright

COPY monitoring/synthetic/synthetic.py /app/synthetic.py
USER app

CMD ["python", "/app/synthetic.py"]
