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

COPY pyproject.toml ./
COPY app ./app
COPY tools ./tools

RUN pip install --no-cache-dir -e .

COPY kpi ./kpi

ENV PYTHONUNBUFFERED=1
EXPOSE 7812
CMD ["celery", "-A", "app.celery_app", "worker", "--loglevel=info"]
