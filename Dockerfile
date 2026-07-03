FROM python:3.12-slim AS runtime

ARG ARGOCD_USER_ID=999
ARG ARGOCD_GROUP_ID=999

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1

WORKDIR /app

RUN apt-get update \
    && apt-get install -y --no-install-recommends curl \
    && rm -rf /var/lib/apt/lists/*

RUN groupadd --gid "$ARGOCD_GROUP_ID" argocd \
    && useradd --system --uid "$ARGOCD_USER_ID" --gid argocd \
      --home /nonexistent --shell /usr/sbin/nologin argocd

COPY README.md /app/README.md
COPY server/pyproject.toml /app/server/pyproject.toml
COPY server/src /app/server/src
RUN pip install --no-cache-dir /app/server

COPY ui-extension/src /app/ui-extension/src
COPY scripts/build-ui-extension.sh /app/scripts/build-ui-extension.sh
RUN sh /app/scripts/build-ui-extension.sh /opt/source-override/extension.js

COPY scripts/docker-entrypoint.sh /app/scripts/docker-entrypoint.sh
RUN chmod +x /app/scripts/docker-entrypoint.sh

EXPOSE 8089

USER $ARGOCD_USER_ID:$ARGOCD_GROUP_ID

ENTRYPOINT ["/app/scripts/docker-entrypoint.sh"]
