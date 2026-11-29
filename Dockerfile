# domain-adapters (Tool Runtime). Também serve de "caixa de ferramentas" Python dentro
# da rede do compose (ex.: benchmark de latência).
FROM python:3.12.16-slim-bookworm AS base

COPY --from=ghcr.io/astral-sh/uv:0.13.0 /uv /usr/local/bin/uv

ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PROJECT_ENVIRONMENT=/opt/venv \
    PATH=/opt/venv/bin:$PATH \
    PYTHONUNBUFFERED=1

WORKDIR /app
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project

COPY domain_adapters ./domain_adapters
COPY catalog_tools ./catalog_tools
# catálogo de partida; no compose, ./catalog é montado por cima (recarga a quente)
COPY catalog ./catalog
COPY agent ./agent
COPY scripts ./scripts

# Testes de integração (Postgres real) dentro da rede do compose: `make test-integracao`.
FROM base AS teste
RUN uv sync --frozen --no-install-project
COPY tests ./tests

FROM base
RUN useradd --system --uid 10001 adaptador
USER adaptador

EXPOSE 8000
HEALTHCHECK --interval=10s --timeout=3s --retries=5 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/healthz', timeout=2)"
CMD ["uvicorn", "--factory", "domain_adapters.app:app", "--host", "0.0.0.0", "--port", "8000"]
