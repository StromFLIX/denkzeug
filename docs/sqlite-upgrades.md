# Backend SQLite upgrades

The backend migrates `/data/nautionette.db` before it starts serving. Revision 1 upgrades pre-versioning databases and initializes new ones; it does not blindly mark an existing database as current. Each revision and its receipt commit together under a SQLite writer lock. The receipt includes the revision ID, name, checksum, and application time. A build refuses unknown or changed history. On success, the authenticated system status and deployment checks report the backend schema revision. On failure, inspect the backend startup logs for the current and target revisions.

## Before upgrading a self-hosted instance

1. Take a consistent backup of the deployment, following [Self-hosting](self-hosting.md#security-and-data). Stop or quiesce writers for the final coordinated backup and cutover, and keep the old image and configuration. The backend database is not a complete backup: published files, gateway credentials, and Temporal histories live elsewhere.
2. From the candidate checkout, rehearse the migration against your existing database or its backup. Use the same `AGENT_MODEL` and `DEFAULT_AGENT_SET` as the deployment if you override them:

   ```sh
   uv run --locked --package nautionette-backend python -m nautionette_backend.sqlite_rehearsal \
     /path/to/backup/nautionette.db
   ```

   The command opens the input read-only, uses SQLite's backup API (including committed WAL data if present), runs the same migrations on a temporary copy, and checks SQLite integrity and foreign keys. Run it on a trusted host with enough private temporary space for the copy and its migration journal. It does not test remote file storage or restore the other volumes.
3. Deploy and verify the backend schema revision, an existing sign-in, chat search, and existing published files. If a revision fails, do not edit the migration ledger to bypass it. A failed revision rolls back; earlier successful revisions remain. For a rollback that requires the old schema, stop writers and restore the coordinated pre-upgrade backup rather than assuming the old image downgrades the database. Account for any writes since that backup before restoring it.

## Adding a revision

- Append a numbered `sqlite_revision_XXXX.py` and register its name and SHA-256 in `sqlite_migrations.py`. Do not edit a shipped revision or its checksum. Keep historical DDL and backfills independent of mutable application schema or model definitions.
- The runner owns the transaction. Use individual statements or `execute_script`, not `sqlite3.Connection.executescript()`, `commit()`, or a nested transaction. Opt into `rebuild_parent_tables` only when a parent-table rebuild needs foreign-key enforcement temporarily disabled; the runner validates foreign keys before committing.
- Add a test that checks both the upgrade and fresh-install paths. Check preservation of the affected data and behavior, not just table names. Keep the pinned release rehearsals in CI and add a representative fixture when introducing a new upgrade boundary. Prefer additive revisions when old and new application versions need to coexist.

This chain covers the Python backend only. The TypeScript gateway owns its SQLite file and legacy import; [Temporal/PostgreSQL](temporal-upgrade.md) has a separate upgrade procedure.
