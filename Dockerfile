FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    TZ=Africa/Addis_Ababa

WORKDIR /app

# Create unprivileged runtime user
RUN groupadd --gid 10001 debter && \
    useradd --uid 10001 --gid debter --shell /usr/sbin/nologin --create-home debter && \
    mkdir -p /app/data && chown -R debter:debter /app

COPY pyproject.toml README.md alembic.ini ./
COPY locales ./locales
COPY migrations ./migrations
COPY app ./app

RUN pip install --no-cache-dir --upgrade pip && \
    pip install --no-cache-dir . && \
    chown -R debter:debter /app

USER debter

HEALTHCHECK --interval=60s --timeout=10s --start-period=15s --retries=3 \
    CMD ["python", "-m", "app.ops.healthcheck"]

CMD ["sh", "-c", "alembic upgrade head && exec python -m app.main"]
