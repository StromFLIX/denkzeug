# Backups & Recovery

**Settings → Backups** gives instance administrators one-click encrypted full-instance backups, automatic daily or weekly schedules with retention, and safe in-UI restore — powered out-of-the-box by the dedicated Compose `backup` service with zero host setup.

## How it works

The `backup` service runs alongside your Denkzeug Compose stack (`docker-compose.yaml`), strictly scoped to its own `com.docker.compose.project` label so staging and production can safely share a Docker host:

1. **Client-side encryption (`age`):** On first setup, Denkzeug generates a native X25519 `age` keypair right in your browser (or accepts an existing `age1…` public key). Only the **public key** is stored on the server; save the downloaded `denkzeug-recovery-key.txt` in your password manager.
2. **Consistent capture:** Before copying data, the backend pauses new mutations and waits for active chats and workflows to finish while keeping the UI readable. The `backup` service then cleanly stops writer services (`docker-broker`, `worker`, `agentgateway`, `workflow-mcp`, `temporal`, `maxio`, `postgres`), copies all 8 core volumes plus any broker-managed extension/creative-app volumes via an isolated `--network=none` helper container (using SQLite's online `.backup()` + `PRAGMA quick_check`), verifies PostgreSQL clean shutdown via `pg_controldata`, seals a format-2 `tree-v1` manifest, restarts services, and streams `tar.gz | age --encrypt` into the persistent `backup-archives` volume.
3. **Automatic schedules & retention:** Configure daily or weekly backups with an IANA timezone and retention count (for example, keep the latest 7 snapshots). Older archives are pruned automatically after each new verified backup succeeds.
4. **Off-server copies:** Download any encrypted `.tar.gz.age` archive directly from **Settings → Backups** and store it off-host (same-disk backups do not protect against host loss).

### What is included

Every snapshot captures all 8 core volumes (`backend-data`, `postgres-data`, `maxio-data`, `agentgateway-data`, `workflows`, `artifacts`, `projects`, `chat-sessions`) plus broker-managed extension and creative-app volumes. External `.env` secrets, reverse-proxy/Coolify configuration, and container images are not inside the archive — keep those separately.

## Restore directly in Settings

You can restore either a **saved backup** (`··· → Restore this backup…`) or an **uploaded `.tar.gz.age` file** (`Restore from file…`):

1. Provide your `AGE-SECRET-KEY-1…` recovery key (paste or load `denkzeug-recovery-key.txt`). The key is passed in-memory over an anonymous pipe to `age --decrypt` and is never written to disk, database, or logs.
2. **Online verification first:** While Denkzeug stays completely online, the `backup` service decrypts the archive, verifies every `tree-v1` SHA-256 checksum, checks PostgreSQL major version compatibility, and confirms enough free staging space for a safety snapshot. A wrong key or damaged archive fails immediately with zero downtime.
3. **Safety snapshot & automatic rollback:** After you confirm with `RESTORE` (and recent password confirmation), the `backup` service stops the stack, captures an automatic pre-restore safety snapshot, restores and checksum-verifies every volume, and brings the stack back online. If any error occurs mid-copy, it automatically rolls back to the safety snapshot and restarts Denkzeug.
4. **Schedule safety:** By default, *"Pause scheduled workflows after restore"* holds managed Temporal schedules until you review them.

## Offline restore on a brand-new server (CLI)

If you are recovering onto an empty host without a running Denkzeug UI:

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
