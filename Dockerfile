# The chatbot service. Config is mounted at /app/config, secrets come from the environment,
# and the chat history is kept in the volume /data.
FROM ghcr.io/astral-sh/uv:python3.11-trixie-slim AS build
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=0 UV_NO_DEV=1
WORKDIR /app
COPY pyproject.toml uv.lock ./
RUN --mount=type=cache,target=/root/.cache/uv uv sync --locked --no-install-project
COPY dbchat ./dbchat
RUN --mount=type=cache,target=/root/.cache/uv uv sync --locked --no-editable

FROM python:3.11-slim-trixie
RUN useradd --system --uid 10001 dbchat && install -d -o dbchat /data
COPY --from=build /app/.venv /app/.venv
WORKDIR /app
ENV PATH="/app/.venv/bin:$PATH" PYTHONUNBUFFERED=1 DBCHAT_STORE=/data/dbchat.sqlite3
USER dbchat
VOLUME /data
EXPOSE 8000
HEALTHCHECK --interval=10s --timeout=3s --start-period=20s CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/healthz', timeout=2)"]
CMD ["python", "-m", "dbchat", "--host", "0.0.0.0"]
