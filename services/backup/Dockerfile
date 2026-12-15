# Socketless, networkless backup data-plane helper image.
# Never mounts /var/run/docker.sock and contains no Docker CLI.
# Spawned on demand by the Rust docker-broker with --network=none and explicit mounts.
FROM python:3.13.18-slim-bookworm

RUN apt-get update \
    && apt-get upgrade -y --no-install-recommends \
    && apt-get install -y --no-install-recommends age pigz rsync tar gzip ca-certificates tzdata \
    && rm -rf /var/lib/apt/lists/*

ENV PYTHONUNBUFFERED=1 \
    PYTHONPATH=/app

WORKDIR /app
COPY scripts/backup_restore.py /app/scripts/backup_restore.py
COPY services/backend/nautionette_backend/backup_archive.py /app/services/backup/backup_archive.py
COPY services/backup/volume_helper.py /app/services/backup/volume_helper.py
RUN printf '' > /app/scripts/__init__.py && printf '' > /app/services/__init__.py && printf '' > /app/services/backup/__init__.py

ENTRYPOINT ["python", "-m", "services.backup.volume_helper"]
