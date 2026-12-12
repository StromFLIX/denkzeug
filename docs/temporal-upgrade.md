# Temporal maintenance

Coolify's deployment hooks manage migrations. Allow a maintenance window, keep
`TEMPORAL_NUM_HISTORY_SHARDS` unchanged, and do not combine this with a PostgreSQL
major upgrade. Plain Compose does not run the hooks: before changing an existing
server version, stop writers, take a consistent backup and test its restore. Follow [Temporal's upgrade policy](https://docs.temporal.io/self-hosted-guide/upgrade-server)
and the [checked-in upgrade plan](../infra/temporal/upgrade-plan.json), including
intermediate minors and both SQL schemas. Never use fresh initialization on an
existing database.

## Fresh Compose installations

```sh
docker compose --profile maintenance build temporal temporal-schema
docker compose up -d postgres
docker compose --profile maintenance run --rm temporal-schema initialize-empty
docker compose up -d --no-deps temporal
# Wait for Temporal to be healthy. Substitute your configured namespace and retention.
docker compose exec temporal temporal operator namespace create --namespace default --retention 7d
docker compose up -d --build
```

Stop if any step fails. `initialize-empty` refuses nonempty schemas; it is not a
repair command.

## Failure, retry and recovery

On the trusted host, inspect the failed controller and private run logs:

```sh
docker exec nautionette-temporal-APP_UUID python /opt/maintenance/temporal_deploy_job.py status
```

Private run state, logs and backups are under `/var/lib/nautionette-temporal/runs/`.
Keep the stopped controller and its completion receipt; do not prune it.
Retry through Deploy only when the controller records a safely retryable state
or the **same commit** is prepared. If any schema write may have occurred, keep
the old server stopped and reconcile the recorded phase and schema history before
proceeding. Do not edit schema version tables or downgrade in place. To roll back,
restore the verified backup to separate empty volumes, verify the recorded old
server in isolation, and reconcile external effects before switching over.
