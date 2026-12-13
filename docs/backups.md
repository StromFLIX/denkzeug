# Filesystem backups and restore

**Settings → Backups** is available to signed-in instance administrators. After a host operator enables the backup controller, an administrator can create a backup, verify a saved backup, set an automatic interval and retention count, and request an in-place restore. Changes require recent password confirmation. API keys, workflows and agents cannot access these controls.

This is a **physical, same-instance recovery point**. It captures backend data (including encryption keys), the MaxIO object store, the gateway, PostgreSQL/Temporal, workflows, artifacts, projects, native chat sessions, and broker-managed extension and creative-app volumes. It does not capture Coolify, `.env`/external secrets, host or proxy configuration, application images, or Temporal maintenance controllers. Keep those recovery dependencies separately. The backup contains private data and credentials; there is no browser upload or download. Use an encrypted, root-only filesystem, and replicate complete recovery point directories to independently protected off-host storage. Do not copy `.partial-*` directories. Same-disk retention is not disaster recovery.

## Enable once on the Docker host

Use a Linux host with systemd, Python 3.11+, rsync at `/usr/bin/rsync`, and a rootful local Docker daemon using ordinary local named volumes (no volume plugins or user namespace remapping). Use a root-owned checkout of the deployed release at `/opt/denkzeug`; never execute a checkout writable by the application as root.

1. Identify the **Compose project label** of this instance's running backend (`com.docker.compose.project`). For Coolify it is normally the application UUID; for standalone Compose it defaults to `nautionette`. Use a separate control directory, destination, and service configuration for each instance.
2. Create the private directories. Example for one production instance on an encrypted disk mounted at `/mnt/backup`:

   ```sh
   sudo install -d -m 0700 /etc/denkzeug /mnt/backup/denkzeug-production
   sudo install -d -o root -g 10001 -m 0750 /var/lib/denkzeug-backup-control-production
   ```

   Make sure `/mnt/backup` is mounted **before** creating the destination. The optional `--require-mount` guard prevents falling back to the root disk if the mount disappears. Use a filesystem that preserves numeric ownership, symlinks, hardlinks and extended attributes.
3. Set `DENKZEUG_BACKUP_CONTROL=/var/lib/denkzeug-backup-control-production` in the stack's environment (in Coolify, set it for Compose interpolation), then redeploy. Only the backend should mount this directory, read-only. Without the variable the stack uses an unconnected named volume and Settings reports the controller unavailable.
4. Set `/etc/denkzeug/backup.env` (root-owned, mode `0600`) to the following, substituting the real project label and environment. Install and start the unit:

   ```ini
   BACKUP_ARGS="--app nautionette --environment production --destination /mnt/backup/denkzeug-production --control /var/lib/denkzeug-backup-control-production --require-mount /mnt/backup"
   ```

   ```sh
   sudo install -m 0644 /opt/denkzeug/infra/backups/denkzeug-backup.service /etc/systemd/system/
   sudo systemctl daemon-reload
   sudo systemctl enable --now denkzeug-backup.service
   ```

5. In **Settings → Backups**, create a backup and wait for success. Automatic backups start disabled. An interval is measured in hours from when the policy is saved or the last capture starts, not at a fixed wall-clock time. Retention runs after a new capture succeeds; pre-restore safety backups are exempt and should be reviewed and removed by the host operator when no longer required. Do not delete a safety backup for an active restore.

The **Create backup** dialog on an updated controller estimates the size of each dataset, compares the total plus a reserve with the free space at the destination, and warns before starting if it won’t fit. The estimate is approximate: live data can change, and filesystem overhead and allocation vary. The controller checks space again before taking the app offline and after the writers stop, including for scheduled backups.

For each capture the controller briefly takes Denkzeug offline while it shuts down writers, copies the volumes, and checks copied bytes and metadata against the stopped sources. Downtime depends on data size and active work. Pick an interval that fits your maintenance window; backups fail safely if another container still owns a data volume. The controller shares the maintenance lock with the current Temporal and staging-refresh scripts. Do not manually redeploy, start containers, prune volumes, or rotate storage settings while a backup or restore is active.

## Restore in place

Use Settings to choose a recovery point and type `RESTORE`. The controller checks checksums, exact release and image identities, storage configuration, and volume mapping **before** stopping the app. It creates a fresh safety backup, applies the selected data, and leaves the instance stopped. A failure during the copy also leaves it stopped. A checksum check is not a restore test.

On the host, run the following from the trusted checkout, with the **same arguments** as the service (shown here for the example above):

```sh
cd /opt/denkzeug
sudo /usr/bin/python3 -m scripts.backup_host status --app nautionette --environment production --destination /mnt/backup/denkzeug-production --control /var/lib/denkzeug-backup-control-production --require-mount /mnt/backup
```

Check `journalctl -u denkzeug-backup.service` and the reported phase. For `restored`, reconcile scheduled/in-flight work, pending messages and webhook deliveries against what already happened outside Denkzeug. Keep ingress and outbound side effects blocked until ready; starting the backend and workers can resume or recreate automation. **Do not use `docker compose up` to bypass the restore fence.** Once ready, stop `denkzeug-backup.service`, repeat the command above with `resume` instead of `status`, and restart the service. If the phase is `applying` after a failure, use `rollback` with the service stopped to reload the pre-restore safety point, then review and `resume`. Do not start services individually. If `resume` fails, inspect the host before retrying it; automatic data rollback is no longer safe once services may have started.

After recovery, verify sign-in, an existing native chat, an old Workspace revision and its download, a project worktree, and a harmless workflow and artifact. Use an isolated disposable deployment with test integrations for regular drills. For a **lost host**, the repository is not a one-click installer: you also need the original release/images, volume layout and labels, maintenance state, and external configuration. Keep a separate replacement-host runbook and off-host copies before relying on this feature for disaster recovery.
