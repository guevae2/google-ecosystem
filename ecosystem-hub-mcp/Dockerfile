FROM python:3.12-slim

COPY --from=ghcr.io/astral-sh/uv:0.12.1 /uv /uvx /bin/

RUN useradd --create-home --shell /usr/sbin/nologin --uid 10001 appuser

WORKDIR /app

COPY pyproject.toml uv.lock ./
COPY src ./src

RUN uv sync --frozen --no-dev \
    && chown -R appuser:appuser /app

USER appuser

ENV PORT=8080
ENV HOST=0.0.0.0
ENV AUTH_MODE=google

EXPOSE 8080

CMD ["/app/.venv/bin/ecosystem-hub-mcp"]
