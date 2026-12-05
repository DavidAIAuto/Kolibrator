# KOLIBRATOR API and worker image. Built from the repository root (Fly.io and
# docker-compose both use this file); only services/api goes into the image.
FROM python:3.12-slim

COPY --from=ghcr.io/astral-sh/uv:0.5.11 /uv /uvx /bin/

ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    PYTHONUNBUFFERED=1 \
    PATH="/app/.venv/bin:$PATH"

RUN apt-get update && apt-get install -y --no-install-recommends libgomp1 \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

COPY services/api/pyproject.toml services/api/uv.lock ./
RUN uv sync --frozen --no-dev

COPY services/api/ ./

# The app runs as an unprivileged user; docker-entrypoint.sh drops root after handing it
# the artifacts dir (a mounted volume is root-owned), so training can write models.
RUN useradd --create-home --uid 10001 app \
    && mkdir -p /app/artifacts/models \
    && chown -R app:app /app/artifacts \
    && chmod +x /app/docker-entrypoint.sh
ENTRYPOINT ["/app/docker-entrypoint.sh"]

EXPOSE 8000
# Hosting platforms pass $PORT. --proxy-headers trusts X-Forwarded-For only from the
# addresses in FORWARDED_ALLOW_IPS (default 127.0.0.1); set it to the platform proxy so
# rate limits see each visitor's real IP instead of the proxy's.
CMD ["sh", "-c", "exec uvicorn app.main:app --host 0.0.0.0 --port ${PORT:-8000} --proxy-headers"]
