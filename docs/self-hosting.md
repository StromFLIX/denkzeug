# Self-host Denkzeug

Install Git and Docker Engine 28+ with Docker Compose v2.

```sh
git clone https://github.com/StromFLIX/denkzeug.git
cd denkzeug
cp .env.example .env
```

In `.env`, generate a different value with `openssl rand -hex 32` for each of
`INTERNAL_TOKEN`, `POSTGRES_PASSWORD`, and `MAXIO_SECRET_KEY`. Keep `.env` private.
Set `DENKZEUG_PUBLIC_URL` and `APP_URL` to your app's HTTPS origin. Proxy it to
`127.0.0.1:8080` with streaming and WebSocket support. Keep internal services
private. The optional landing page defaults to `http://localhost:8081`.
For loopback-only HTTP at `http://localhost:8080`, set both app URLs to that
origin, `APP_ENVIRONMENT=development`, and `DENKZEUG_AUTH_ALLOW_INSECURE_LOCALHOST=true`.

Validate with `docker compose config --quiet`. On a **fresh** installation,
[initialize the empty Temporal database and namespace](temporal-upgrade.md#fresh-compose-installations)
before starting the full stack with `docker compose up -d --build`.

Open the app and [claim the administrator account](authentication.md#claim-a-new-or-upgraded-instance).
Add and test a model provider in **Settings → Agents & models → Model providers**.
Check **Settings → System** for readiness; use `docker compose ps` and
`docker compose logs --tail=100 backend docker-broker worker` to diagnose startup.

## Security and data

This is trusted self-hosted automation, not hostile multi-tenant isolation.
Restrict administrator and tool access. Back up `.env`, keys, and all persistent
volumes together: `backend-data`, `maxio-data`, `agentgateway-data`, `postgres-data`,
`workflows`, `projects`, `chat-sessions`, `artifacts`, and any maintenance state.
Stop writers or use consistent snapshots, protect backups as secrets, and test a
restore. An SQLite backup alone does not include published files. To enable
administrator-managed filesystem backups and in-place restore, see
[Filesystem backups and restore](backups.md).

Before upgrading, read the release notes and keep the existing deployment's
namespaces, buckets, credentials and volumes. [Rehearse backend SQLite upgrades](sqlite-upgrades.md)
on a backup before upgrading. For a Temporal version change,
[follow the migration guidance](temporal-upgrade.md) before starting Compose;
plain Compose does not run the Coolify hooks. Do not use `docker compose down -v`
to troubleshoot or stop an installation you want to keep.
