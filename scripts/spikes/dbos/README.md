# DBOS PostgreSQL crash and upgrade spike

See [the workflow runtime investigation](../../../docs/spikes/workflow-runtime.md)
for the decision and its limits. This is a small fault probe, not a Denkzeug
runtime or a load benchmark. It has no production dependencies, configuration,
credentials, workflow files, model calls, network API calls or deployment steps.

Run as a regular user on Linux with CPython 3.12 (the `pgserver` wheel does not
support 3.13). The harness creates and removes its own PostgreSQL 16.2 database
in a temporary directory, using a Unix socket and no TCP listener. Do not point
it at a running database; there is no database argument. On sandboxes whose UID
has no passwd entry, use an isolated NSS wrapper or a regular account; don't
modify the host passwd file.

```sh
# From the repository root. Put the virtual environments outside the checkout.
eval_dir=$(mktemp -d)
uv venv --python 3.12 "$eval_dir/old"
uv venv --python 3.12 "$eval_dir/new"
uv pip install --python "$eval_dir/old/bin/python" 'dbos==3.6.0'
uv pip install --python "$eval_dir/new/bin/python" 'dbos==3.7.0' 'pgserver==0.1.4'
"$eval_dir/new/bin/python" scripts/spikes/dbos/probe.py --old-python "$eval_dir/old/bin/python"
```

The probe initializes the older SDK's schema, writes a checkpoint, then kills
only its worker after the next step commits an independent SQLite effect but
before DBOS records that step. It migrates with `DBOS.migrate`, disables DDL on
subsequent workers, and tests recovery with two identity mismatches and then a
compatible worker. The paused schedule is a metadata fixture, not a cron
execution test. A final worker using the old SDK checks that one fresh run
still succeeds against the advanced schema. This does not exercise production
PostgreSQL 17, host or disk loss, overlapping deployments, privilege separation
(the fixture uses one local database role), or point-in-time recovery.
