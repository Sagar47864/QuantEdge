FROM python:3.14.7-slim-bookworm

COPY --from=ghcr.io/astral-sh/uv:0.13.12 /uv /uvx /bin/

ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    PYTHONDONTWRITEBYTECODE=1

WORKDIR /app

COPY pyproject.toml uv.lock README.md ./
COPY src ./src

RUN uv sync --locked --no-default-groups --no-editable

USER 65532:65532

CMD ["/app/.venv/bin/yubi-market-maker", "--events", "200", "--seed", "42", "--scenario", "regime_change", "--output", "/tmp/quantedge-run.json"]
