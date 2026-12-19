# Backups & Recovery

**Settings → Backups** gives instance administrators one-click encrypted full-instance backups, automatic daily or weekly schedules with retention, and safe in-UI restore — orchestrated out-of-the-box by `docker-broker` with zero host setup and **only one container (`docker-broker`) mounting `/var/run/docker.sock`**.

## How it works

Backup and restore orchestration lives inside the `FROM scratch` Rust `docker-broker` (strictly scoped to its own `com.docker.compose.project` label so staging and production can safely share a Docker host), while all data-plane work (`rsync`, SQLite `.backup()`, `tar | pigz | age --encrypt`, `age --decrypt | tar --extract`, `tree-v1` verification) executes inside short-lived, **socketless, networkless (`--network=none`) `backup-tools` helper containers**:

1. **Client-side encryption (`age`):** On first setup, Denkzeug generates a native X25519 `age` keypair right in your browser (or accepts an existing `age1…` public key). Only the **public key** is stored on the server; save the downloaded `denkzeug-recovery-key.txt` in your password manager.
2. **Consistent capture:** Before copying data, the backend pauses new mutations and waits for active chats and workflows to finish while keeping the UI readable. `docker-broker` then engages its internal maintenance fence (rejecting new agent runs, worker restarts, and package installs with `503`), cleanly stops writer services (`worker`, `agentgateway`, `workflow-mcp`, `temporal`, `maxio`, `postgres`), spawns a `--network=none`, socketless `backup-tools` container to copy all 8 core volumes plus any broker-managed extension/creative-app volumes (using SQLite's online `.backup()` + `PRAGMA quick_check`), verifies PostgreSQL clean shutdown via read-only `pg_controldata`, seals a format-2 `tree-v1` manifest, restarts services, lifts its maintenance fence, and runs a socketless `backup-tools` container to stream `tar | pigz | age --encrypt` directly into the persistent `backup-archives` volume.
3. **Automatic schedules & retention:** Configure daily or weekly backups with an IANA timezone and retention count (for example, keep the latest 7 snapshots). Older archives are pruned automatically after each new verified backup succeeds.
4. **Off-server copies:** Download any encrypted `.tar.gz.age` archive directly from **Settings → Backups** and store it off-host (same-disk backups do not protect against host loss).

### When the space estimate is too high

**Settings → Backups → Check size** budgets for both the temporary snapshot and the encrypted archive. It does not count on compression savings. On Docker broker deployments, **Try backup anyway…** lets an administrator bypass this estimate for one manual backup to the built-in archive volume. Backup writes are monitored to keep at least 1 GiB free on each backup filesystem. If space runs low during capture or encryption, the attempt stops and discards its temporary files without pruning any saved backups. Live data is not rolled back. Scheduled backups and restore checks are unchanged.

### What is included

Every snapshot captures all 8 core volumes (`backend-data`, `postgres-data`, `maxio-data`, `agentgateway-data`, `workflows`, `artifacts`, `projects`, `chat-sessions`) plus broker-managed extension and creative-app volumes. External `.env` secrets, reverse-proxy/Coolify configuration, and container images are not inside the archive — keep those separately.

## Restore on a fresh instance (no temporary admin)

When booting a brand-new server that does not have an administrator yet, click **Restore from backup** right on the initial setup screen (or follow the setup link from backend logs and switch to **Restore from backup instead**):

1. Paste the single-use setup code (or link) from the backend startup logs (or run `docker compose exec backend python -m nautionette_backend.auth_cli setup-token`).
2. Select your encrypted `.tar.gz.age` archive and provide the `AGE-SECRET-KEY-1…` recovery key.
3. Verify the archive online, type `RESTORE`, and confirm. Use the same `POSTGRES_USER` as on the source instance. The password can differ: Denkzeug applies the destination's configured `POSTGRES_PASSWORD` to the restored login before starting Temporal. Sign in with one of your restored Denkzeug accounts.

## Restore directly in Settings

You can restore either a **saved backup** (`··· → Restore this backup…`) or an **uploaded `.tar.gz.age` file** (`Restore from file…`, using proxy-safe 16 MiB chunked uploads):

1. Provide your `AGE-SECRET-KEY-1…` recovery key (paste or load `denkzeug-recovery-key.txt`). The key is uploaded into a root-only `0700` `/tmp/helper-in` directory inside the `--network=none` `backup-tools` container, unlinked immediately upon read, and piped via `/dev/fd/N` to `age --decrypt` — never passed in env vars, CLI args, logs, or persistent volumes.
2. **Online verification first:** While Denkzeug stays completely online, `docker-broker` spawns a socketless `backup-tools` helper to stream-decrypt (`age -d | tar -xz`), verify every `tree-v1` SHA-256 checksum, check PostgreSQL major version compatibility, and check free staging space for a safety snapshot. A wrong key or damaged archive fails immediately with zero downtime.
3. **Safety snapshot & automatic rollback:** After you confirm with `RESTORE` (and recent password confirmation), `docker-broker` engages its internal maintenance fence, stops `backend` first (using double-`SIGTERM` to expedite drain cleanly) followed by all downstream writer services, optionally captures an automatic pre-restore safety snapshot, restores and checksum-verifies every volume via `backup-tools`, and brings the stack back online. If the copy, checksum verification, or PostgreSQL credential update fails and a safety snapshot was captured, Denkzeug automatically rolls back to that snapshot and restarts. It reports success only after the restarted services, including Temporal and its worker, pass their readiness checks.
4. **Schedule safety:** By default, *"Pause scheduled workflows after restore"* holds managed Temporal schedules until you review them.

## Interrupted jobs and deployments

Managed Coolify deploys refuse to proceed while a backup or restore is active or needs recovery. Their pre-deploy hook reserves the operation until the post-deploy hook verifies the replacement. Do not bypass these hooks with a manual Compose update while a job or recovery hold exists.

On broker restart, an interrupted archive verification or backup is marked failed. The broker stops its orphaned helpers and only restarts recorded services when the journal proves it is safe. If a restore may have overwritten data (including a failed rollback), the broker reports `recovery_required` and keeps writers offline. It preserves `.broker-live-capture.json` and the prepared and safety snapshots, when available. If the backend is offline, the browser cannot read the broker's status: it stops showing continuous progress and directs the administrator to check the broker.

For operator recovery, keep the affected stack offline. Preserve the control volume, staging volume and encrypted archive before making changes. Use the broker logs and journal to identify the affected Compose project, recorded writer services and safety snapshot. Verify and recover from the safety snapshot or a known-good encrypted backup in isolation. Reconcile service restart policies and any paused schedules; clear the journal and admission hold only after verifying the recovery. Do not delete the journal or force a deploy to bring an unverified stack back online.

## Offline restore on a brand-new server (CLI)

If you are recovering onto an empty host without a running Denkzeug UI, configure the source instance's PostgreSQL username and password before starting the stack. The offline command restores the database files without changing the stored login credentials.

1. Decrypt and extract the archive into a private root-owned directory:
   ```sh
   sudo mkdir -m 0700 /var/lib/denkzeug-restore
   age --decrypt -i denkzeug-recovery-key.txt denkzeug-<id>.tar.gz.age \
     | sudo tar --extract --gzip --numeric-owner --same-owner --same-permissions \
         --acls --xattrs --xattrs-include='*' --directory /var/lib/denkzeug-restore
   ```
2. Verify the snapshot and restore into an offline deployment:
   ```sh
   sudo python3 -m scripts.backup_restore verify /var/lib/denkzeug-restore/<id>
   sudo python3 -m scripts.backup_restore restore /var/lib/denkzeug-restore/<id> \
     --project <compose-project> \
     --environment <production|staging> \
     --release <release-tag> \
     --postgres-image <postgres-image> \
     --confirm <id>
   ```
3. Start the stack with `docker compose up -d` and verify sign-in, chats, Workspace files, projects, and workflows.
