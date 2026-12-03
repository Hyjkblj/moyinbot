ARG NODE_IMAGE=node:24.18.0-bookworm-slim@sha256:6f7b03f7c2c8e2e784dcf9295400527b9b1270fd37b7e9a7285cf83b6951452d
FROM ${NODE_IMAGE} AS audit-node

RUN test "$(node --version)" = "v24.18.0" \
    && npm install --global npm@11.16.0 \
    && test "$(npm --version)" = "11.16.0"

WORKDIR /opt/audit-runtime
COPY runtime/javascript/package.json runtime/javascript/package-lock.json ./
RUN npm ci --omit=dev

FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1
ENV PYTHONUNBUFFERED=1
ENV NODE_PATH=/opt/audit-runtime/node_modules
ENV AUDIT_NODE_MODULES_PATH=/opt/audit-runtime/node_modules

WORKDIR /app

RUN apt-get update && apt-get install -y --no-install-recommends \
    libreoffice-writer \
    fonts-noto-cjk \
    && rm -rf /var/lib/apt/lists/* \
    && groupadd --gid 10001 moyin \
    && useradd --uid 10001 --gid moyin --create-home --shell /usr/sbin/nologin moyin

COPY --from=audit-node /usr/local/bin/node /usr/local/bin/node
COPY --from=audit-node /opt/audit-runtime/node_modules /opt/audit-runtime/node_modules

COPY pyproject.toml ./
RUN pip install --no-cache-dir .

COPY app ./app
COPY runtime/memory-agent/audit-job-runner.mts ./runtime/memory-agent/
COPY --chown=moyin:moyin scripts ./scripts

RUN mkdir -p /app/storage \
    && chown moyin:moyin /app/storage

USER 10001:10001

EXPOSE 8000

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--no-access-log"]
