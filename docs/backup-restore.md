# Recover from a filesystem backup on an offline Docker host

This is the draft runbook for format 2. The deployed host controller still uses format 1; follow [the supported backup and restore runbook](backups.md) for those recovery points. Do not switch over until the seeded capture-and-restore rehearsal has passed.

Use this procedure for an **empty replacement deployment** or a disposable drill. It does not stop, replace, delete, or start a running instance. There is no browser restore. Use the same application release, platform, Compose project and named volumes as the source. A physical recovery point is not a database migration, a cross-architecture export, or a way to merge two deployments.

## Prepare the replacement

- Keep an encrypted, independently protected off-host copy of each complete recovery point. The copy includes credentials and private data. Preserve numeric ownership, modes, symlinks, hardlinks and xattrs/ACLs (e.g. `rsync -aHAXS --numeric-ids` on Linux). Do not follow symlinks or copy any `.partial-*` point. Make the snapshot root mode `0700`, owned by root, under root-controlled ancestors. Stage it outside the Docker data directory. Use only your own trusted backup: checksums detect corruption, not forgery.
- Recover the matching release, original images (including the **exact PostgreSQL image**, not just the same major), Compose/environment settings and secrets, Temporal deployment/maintenance state, external integration configuration, and proxy/network policy from their separate recovery records. Backups do not replace these records. A backup may restore scheduled, unfinished, or already-delivered work. Isolate ingress and block outbound integrations before startup until you have reconciled external effects. Preserve an independent copy of the point and keep any old disks intact.
- Use Linux, Python 3.11+, `/usr/bin/rsync`, and a local rootful Docker daemon at `/var/run/docker.sock` without user namespace remapping. Use ordinary local named volumes, not bind mounts or volume plugins. Review your rendered Compose volume names and match them to `core` in the snapshot's manifest. Do not create/start Compose containers first. If you already have an initialized deployment, stop here and follow an operator-approved recovery plan instead of clearing volumes arbitrarily.
- Pause redeploy automation, maintenance, and anything else that can create a container or write to the source or targets. The tool takes a local lock against another offline restore and checks for Docker users, but cannot prevent a separate operator or deployment controller from starting a container concurrently.

## Decrypt a trusted download

From the offline Docker host, decrypt and extract only an archive you created and kept under your control. Anyone with the public recipient can encrypt a file for it; successful decryption does not authenticate the sender. Do not extract third-party archives as root. The dedicated directory must be on private, encrypted storage with room for both the decrypted archive and the unpacked tree. Substitute the ID from `denkzeug-<id>.tar.gz.age` and paths to your archive and private key:

```sh
sudo -i
umask 077
work=$(mktemp -d /var/lib/denkzeug-recovery.XXXXXXXX)
point="$work/58d456a0591945cda2033b86c9d04a7f"
mkdir "$point"
/usr/bin/age --decrypt --identity /secure/backup-identity --output "$work/point.tar.gz" /secure/denkzeug-58d456a0591945cda2033b86c9d04a7f.tar.gz.age &&
  /usr/bin/tar --extract --gzip --file "$work/point.tar.gz" --directory "$point" \
    --numeric-owner --same-owner --same-permissions --acls --xattrs --xattrs-include='*' &&
  chmod 0700 "$point" && rm "$work/point.tar.gz"
```

Stop if a command fails. Never extract into Docker volumes. Keep the extracted point private until verification and restore are complete, then remove the plaintext working tree.

## Verify, restore, review, then start

Run from a trusted checkout of the matching release on the target host. Substitute the real point ID, project label, environment, release, and image reference that **the replacement Compose config will use**:

```sh
# Use $point from the previous step or set it to your verified staging path.
sudo /usr/bin/python3 -m scripts.backup_restore verify "$point"

sudo /usr/bin/python3 -m scripts.backup_restore restore "$point" \
  --project nautionette --environment production --release v1.2.3 \
  --postgres-image nautionette/postgres:dev --confirm "${point##*/}"
```

`verify` needs no daemon; it checks the manifest, data inventory, checksums and metadata. It does not run databases or check that external config and secrets match. `restore` repeats verification, matches the nominated PostgreSQL image ID and runs that image's `pg_controldata` against the snapshot read-only to check for a clean shutdown. It refuses stopped or running target containers, foreign containers that reference target volumes, ambiguous ownership, nonempty targets, or insufficient space. It restores into new or correctly labeled empty volumes and checks the copied bytes and metadata. If restore fails or is interrupted, **do not start the stack**. Diagnose the failure, inspect the target volumes, and retry only on a clean target; the tool does not erase data or automatically roll back.

On `restored_offline`, confirm the intended original images and storage/key settings, then deliberately start the isolated deployment. **Do not initialize an empty Temporal schema or recreate its namespace on restored storage.** Check authentication, historic chat and native session, an old Workspace revision/download, a project worktree, a harmless new workflow run and an existing Temporal history. Reopen ingress/outbound access only when the operator has verified expected state and accounted for scheduled or pending side effects.

## Format 2 contract

The root's name is the lowercase 32-hex snapshot ID. It contains `manifest.json` and `datasets/`. The format-2 manifest records the source Compose identity, core volume mapping, broker-managed volumes and labels, tree checksums and byte counts, and the exact PostgreSQL image. See [`scripts/backup_restore.py`](../scripts/backup_restore.py) for the validator and `tree-v1` checksum definition. The PostgreSQL dataset must contain the entire cleanly shut-down cluster, including both Temporal databases, WAL, users and roles. External tablespaces, nested mounts, external hard links, and special files are unsupported.

## Rehearsal

Run **Backup recovery rehearsal** on a fresh Linux Docker runner with no external credentials. The workflow also runs on pushes to `backup-rehearsal`. For the same check, install `age` and `rsync`, then run `sudo /usr/bin/python3 -m scripts.backup_rehearsal --disposable-host` from the checkout **only on a disposable Docker host**. The rehearsal launches the host capture service and layers `infra/backups/compose.live.yaml` over Compose. Only the backend sees the private control directory, Unix socket, and encrypted-download directory. It has no Docker access through the backup integration and cannot read the plaintext staged recovery point. The host service refuses non-development deployments and non-rehearsal project names. This is not a production installation procedure. It builds and starts the Compose services, seeds a standalone admin, chat and native session, two binary output revisions in MaxIO, a workflow and its completed history, an artifact, a linked Git worktree, and broker-owned volumes with label and filesystem metadata. It triggers capture through the administrator API, verifies the encrypted download, removes the disposable stack and volumes, restores the point, and checks the original records after a cold start as well as a new workflow run. The isolated tests can run without Docker: `uv run --locked --only-dev python -m pytest --noconftest tests/test_backup_restore.py tests/test_backup_seal.py`.
