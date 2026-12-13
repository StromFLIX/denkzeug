# Private snapshot controller protocol v1

`denkzeug-docker-broker-spike snapshot-controller-version` prints `1`. Use the same binary **on the Docker host** as root, not on the broker network listener or in the backend. There is no HTTP route, internal-token grant, Docker proxy, or restore command. `COMPOSE_PROJECT` must be the actual deployment label; `WORKFLOWS_VOLUME` must be the deployment's actual workflow volume name. `BROKER_DOCKER_SOCKET` is an absolute local Unix socket path (default `/var/run/docker.sock`). No Docker context or remote endpoint is used. The volumes must be visible in the same mount namespace as the controller.

```text
snapshot-controller inventory STATE_DIR
snapshot-controller quiesce STATE_DIR
snapshot-controller quiesce-temporal STATE_DIR
snapshot-controller check STATE_DIR
snapshot-controller capture-dynamic STATE_DIR DESTINATION
snapshot-controller resume STATE_DIR
```

`STATE_DIR` is an existing canonical, private, root-owned directory with root-controlled ancestors, unique per deployment. Every invocation locks `docker-snapshot.lock` and checks `docker-snapshot.json`. The journal records the actor ID/launch time and the intended pause **before** issuing it. On a regular failure during quiescence, the command attempts to unpause in reverse order. If recovery can't be verified, it leaves the journal intact and exits nonzero. A controller/service crash during quiescence also leaves the journal for startup recovery. `resume` is idempotent, never starts or recreates a container, and refuses to touch a changed incarnation. The caller owns startup recovery and should keep admission fenced if `resume` fails; inspect the deployment before any manual intervention.

## Call order and consistency

1. Serialize the whole operation in the host controller, including against deployment, volume maintenance and other backups. Hold the application's durable mutation fence and drain in-flight work **before** invoking `quiesce`: backend writers/background jobs, scheduled/manual Temporal execution and workers, broker sandboxes and installers, package/ArtCraft deletion, gateway configuration/credential activity, and MaxIO writes including signed uploads. Maintain those fences until after `resume`. Read-only frontend, backend and application authentication remain up. `inventory` is only a preflight/estimate; re-inventory at `quiesce` is authoritative.
2. `quiesce` pauses only same-project `agentgateway` and `maxio`. `quiesce-temporal` additionally pauses `temporal` if the selected PG backup strategy needs external Temporal writers held. Neither variant pauses Postgres, the broker, a worker, the frontend, or backend. Pausing is **not** a drain and does not flush an application transaction. Gateway-dependent operations and object-store requests may stall while their services are paused. By default Temporal remains running; the caller must choose a PostgreSQL-supported consistency mechanism and handle cross-dataset coordination. Do **not** directly copy live `PGDATA`, even with Temporal paused. Use application-consistent capture for core datasets (for example SQLite's backup API for a live SQLite database); the raw dynamic copy does not replace those mechanisms.
3. Capture core datasets via the controller's existing consistency-aware tools. `capture-dynamic` copies **all** discovered package and ArtCraft volume trees, including unreferenced revisions. It does not accept a volume selection. It verifies the journal and actor/volume identities before and after the copy, uses only the fixed host `/usr/bin/rsync` binary with metadata-preserving local mode (requires ACL/xattr support), checks for special files and nested mounts, verifies a checksum-based dry run, and atomically renames a private staging directory into `DESTINATION`. `DESTINATION` must be a new absolute child of an existing canonical/private root-owned directory, outside source volumes. Its immediate children are named `<volume-name>/`; raw paths and content stay private. Never publish a captured tree without a separate final backup manifest/checksum. Integration may instead use the validated paths with its trusted host copier and preserve the labels in its manifest; use `check` before and after capture and reject/discard the whole result if it fails.
4. In `finally` run `resume` and confirm success before lifting the drain. On process restart, recover an active journal before admitting mutations or starting another snapshot. On nonzero exit, never advertise a backup; discard staging output, including stale `.snapshot-incoming-*` from a killed process. `capture-dynamic` holds the journal lock across the copy; the host controller still needs its own lock across the entire transaction.

The Docker checks fail closed on unknown active users of any dataset (including read-only and bind aliases), active deployment-labelled sandboxes/installers, or unknown containers on the PostgreSQL, MaxIO, or gateway networks. Known Compose mounts are checked rather than blindly accepted by project label. Docker inventory comparisons and cgroup pause are not a transaction against a concurrent operator with root, Docker access, or an unfenced client. Docker access, the remote write barrier, and exclusion of host-side writers are trust/precondition boundaries for the caller, not features of this CLI.

## Replies

Commands write one JSON object on stdout on success. Nonzero exit/stderr means failure. No Docker inspect environment or raw Docker errors are returned. `format` is always `1`.

- `inventory`: `{ "format":1, "state":"inventory", "inventory": { ... } }`.
- `quiesce`, `quiesce-temporal`, `check`: same object with `"state":"quiesced"`. `check` requires a complete active journal and compares current identities against it.
- `capture-dynamic`: same object with `"state":"captured"`.
- `resume`: `{ "format":1, "state":"resumed" }` (also when no journal is active).

`inventory` has `project`, `namespace`, `core` (map from logical dataset key to record), `dynamic` (map from exact Docker volume name to record), and `actors` (array of `{service,id,started_at}`). The fixed core keys are `backend-data`, `workflows`, `artifacts`, `projects`, `chat-sessions`, `maxio-data`, `agentgateway-data`, and `postgres-data`. Each volume record has `{name,mountpoint,labels,created_at,device,inode}`. Keep `name` and `labels` when writing a portable manifest; host paths, process identities and device/inode numbers are local comparison data, not portable restore metadata.
