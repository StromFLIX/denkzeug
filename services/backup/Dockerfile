FROM docker:29-cli AS docker
FROM python:3.13.18-slim-bookworm

RUN apt-get update \
    && apt-get upgrade -y --no-install-recommends \
    && apt-get install -y --no-install-recommends age pigz rsync tar gzip ca-certificates tzdata \
    && rm -rf /var/lib/apt/lists/*

COPY --from=docker /usr/local/bin/docker /usr/bin/docker

ENV PYTHONUNBUFFERED=1 \
    PYTHONPATH=/app

WORKDIR /app
COPY scripts/ /app/scripts/
COPY services/backend/nautionette_backend/backup_archive.py /app/services/backup/backup_archive.py
COPY services/backup/ /app/services/backup/

RUN install -d -m 0700 /var/lib/denkzeug-backup /var/lib/denkzeug-backup/staging /var/lib/denkzeug-backup/control /var/lib/denkzeug-backup/archives \
    && install -d -m 0750 /var/lib/denkzeug-backup/rpc

HEALTHCHECK --interval=30s --timeout=5s --start-period=15s --retries=3 \
    CMD python -m services.backup.server --healthcheck

CMD ["python", "-m", "services.backup.server"]
