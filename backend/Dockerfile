FROM python:3.13-slim@sha256:ae14d4ce8771606477a81446e7ef429edd6762305fc50c84507c1041fa8285d1 AS base
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 UV_LINK_MODE=copy UV_NO_CACHE=1 UV_PYTHON_DOWNLOADS=never RUFF_CACHE_DIR=/tmp/ruff
WORKDIR /app
RUN pip install --no-cache-dir uv==0.11.23 && useradd --uid 10001 --create-home app
RUN install -d -o app -g app -m 0750 /media/private/quarantine \
    && install -d -o app -g app -m 0755 /media/private/ready /media/private/derivatives /media/private/exports
COPY backend/pyproject.toml backend/uv.lock ./
FROM base AS development
RUN uv sync --frozen
COPY --chown=app:app backend/ ./
USER app
CMD ["uv","run","--no-sync","daphne","-b","0.0.0.0","-p","8000","--access-log","/dev/null","config.asgi:application"]
FROM base AS runtime
RUN uv sync --frozen --no-dev
COPY --chown=app:app backend/accounts ./accounts
COPY --chown=app:app backend/events ./events
COPY --chown=app:app backend/preparation ./preparation
COPY --chown=app:app backend/discussions ./discussions
COPY --chown=app:app backend/finances ./finances
COPY --chown=app:app backend/materials ./materials
COPY --chown=app:app backend/notifications ./notifications
COPY --chown=app:app backend/data_rights ./data_rights
COPY --chown=app:app backend/measurement ./measurement
COPY --chown=app:app backend/realtime ./realtime
COPY --chown=app:app backend/config ./config
COPY --chown=app:app backend/manage.py ./manage.py
USER app
CMD ["uv","run","--no-sync","daphne","-b","0.0.0.0","-p","8000","--access-log","/dev/null","config.asgi:application"]
