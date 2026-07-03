FROM python:3.12-slim@sha256:423ed6ab25b1921a477529254bfeeabf5855151dc2c3141699a1bfc852199fbf AS runtime
COPY --from=ghcr.io/astral-sh/uv@sha256:bf915f572feae763546ada06364f5369305195b33a258a44ae70cbd7e1777a31 /uv /uvx /bin/

ARG ARGOCD_USER_ID=999
ARG ARGOCD_GROUP_ID=999

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PATH="/app/server/.venv/bin:$PATH" \
    UV_LINK_MODE=copy \
    UV_NO_CACHE=1

WORKDIR /app

RUN apt-get update \
    && apt-get install -y --no-install-recommends curl \
    && rm -rf /var/lib/apt/lists/*

RUN groupadd --gid "$ARGOCD_GROUP_ID" argocd \
    && useradd --system --uid "$ARGOCD_USER_ID" --gid argocd \
      --home /nonexistent --shell /usr/sbin/nologin argocd

COPY README.md /app/README.md
COPY server/pyproject.toml /app/server/pyproject.toml
COPY server/uv.lock /app/server/uv.lock
COPY server/src /app/server/src
RUN cd /app/server && uv sync --frozen --no-dev --no-editable

COPY ui-extension/src /app/ui-extension/src
COPY scripts/build-ui-extension.sh /app/scripts/build-ui-extension.sh
RUN sh /app/scripts/build-ui-extension.sh /opt/source-override/extension.js

COPY scripts/docker-entrypoint.sh /app/scripts/docker-entrypoint.sh
RUN chmod +x /app/scripts/docker-entrypoint.sh

EXPOSE 8089

USER $ARGOCD_USER_ID:$ARGOCD_GROUP_ID

ENTRYPOINT ["/app/scripts/docker-entrypoint.sh"]
