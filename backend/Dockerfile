FROM python:3.12-slim-bookworm

WORKDIR /app

# msodbcsql18 — драйвер ODBC Driver 18 for SQL Server для erp_pm на ii1.
RUN apt-get update \
    && apt-get install -y --no-install-recommends curl gnupg ca-certificates gcc g++ unixodbc-dev \
    && curl -fsSL https://packages.microsoft.com/keys/microsoft.asc \
        | gpg --dearmor -o /usr/share/keyrings/microsoft-prod.gpg \
    && curl -fsSL https://packages.microsoft.com/config/debian/12/prod.list \
        -o /etc/apt/sources.list.d/mssql-release.list \
    && apt-get update \
    && ACCEPT_EULA=Y apt-get install -y --no-install-recommends msodbcsql18 \
    && rm -rf /var/lib/apt/lists/*

# Node.js 22 — раннер разбора видео (runner.mjs конфигурации 2). В Debian его нет.
ARG NODE_VERSION=22.21.1
RUN curl -fsSL "https://nodejs.org/dist/v${NODE_VERSION}/node-v${NODE_VERSION}-linux-x64.tar.gz" \
        | tar -xz -C /usr/local --strip-components=1 \
    && node --version \
    && npm --version

COPY backend/pyproject.toml ./
COPY backend/app ./app
COPY backend/tools ./tools

RUN pip install --no-cache-dir -e .

COPY backend/kpi ./kpi

# Тот же набор, что запускает раннер: config/02, и два модуля на два уровня выше.
COPY orchestrator/agent-platform/platform/configs/02-plan-instruction/package.json orchestrator/agent-platform/platform/configs/02-plan-instruction/package-lock.json /opt/constructor-agent/platform/configs/02-plan-instruction/
RUN npm ci --omit=dev --no-audit --no-fund --prefix /opt/constructor-agent/platform/configs/02-plan-instruction
COPY orchestrator/agent-platform/platform/document_vision.mjs orchestrator/agent-platform/platform/tree_sitter_guard.mjs /opt/constructor-agent/platform/
COPY orchestrator/agent-platform/platform/configs/02-plan-instruction/runner.mjs orchestrator/agent-platform/platform/configs/02-plan-instruction/mcp_server.py orchestrator/agent-platform/platform/configs/02-plan-instruction/approval_hook.py orchestrator/agent-platform/platform/configs/02-plan-instruction/config.json /opt/constructor-agent/platform/configs/02-plan-instruction/

ENV PYTHONUNBUFFERED=1
ENV CONSTRUCTOR_AGENT_CONFIG=/opt/constructor-agent/platform/configs/02-plan-instruction
EXPOSE 7812
CMD ["celery", "-A", "app.celery_app", "worker", "--loglevel=info"]
