---
name: ship-main
description: Run local pre-push checks (ruff, ty, lock/sync checks, targeted pytest) and silently watch GitHub CI and Staging Deploy to completion in a single command without polling loops.
---

# Ship to `main` (Local Gate + Silent CI & Staging Watcher)

Use `scripts/ship_and_watch.py` whenever you are verifying, pushing, or monitoring a deployment to `main`.

**Do not** run manual `sleep` + `github-actions_actions_list` / `github-actions_actions_get` polling loops. Polling burns dozens of LLM turns replaying the full conversation context. One call to `scripts/ship_and_watch.py` runs the local gate, waits silently through CI (`ci.yml`) and Staging Deploy (`deploy.yml`), and returns only on failure or full completion.

## Standard workflow

1. Commit your changes and verify authorship:
   ```bash
   git log -1 --format=full
   ```
2. Run local checks, push to `main`, and watch CI + Staging to completion in **one** bash call (pass a generous bash tool timeout, e.g. `timeout: 3600`, and do **not** pass a small `--timeout` to the script — its default is `3600`s so multi-chat staging queues do not cause premature timeouts):
   ```bash
   python3 scripts/ship_and_watch.py --push
   ```
   Or pass explicit pytest paths for the area you changed:
   ```bash
   python3 scripts/ship_and_watch.py --push --pytest tests/backend/test_my_feature.py
   ```

## Other modes

- **Local pre-push gate only** (before committing/pushing, or when holding a release):
  ```bash
  python3 scripts/ship_and_watch.py --local-only
  ```
- **Watch an already-pushed commit** (or resume after a timeout):
  ```bash
  python3 scripts/ship_and_watch.py --watch-only --sha <commit-sha>
  ```
- **CI only** (skip waiting for `deploy.yml`, e.g. on a non-`main` branch):
  ```bash
  python3 scripts/ship_and_watch.py --watch-only --branch <branch> --skip-deploy
  ```

## What the script checks and handles

1. **Local pre-push gate (fail-fast):**
   - `uv run ruff check .`
   - `uv run ruff format --check .`
   - `uv run ty check`
   - `python3 scripts/image_context.py --check-lock`
   - `python3 scripts/sync_rust_broker_staging.py --check`
   - `python3 scripts/sync_brand.py --check`
   - Targeted `uv run pytest` (explicit `--pytest` args or inferred from the diff + core repo checks)
   - Frontend `npm test` + `npm run build` when `services/frontend/` changed and `node_modules` is present
2. **Silent MCP watcher (`AGENTGATEWAY_URL/mcp`):**
   - Reuses the sandbox's existing MCP permissions (no extra tokens).
   - Matches `ci.yml` and `deploy.yml` deterministically by exact `head_sha`.
   - Waits patiently when `deploy.yml` is `queued` behind another chat's staging deploy (`coolify-nautionette-deploy` concurrency group).
   - On failure (exit code `1`), prints the failed job/step names, the tail of `github-actions_get_job_logs`, and (for Deploy failures) the latest failed Coolify deployment hint so you can diagnose immediately.
   - On timeout (exit code `2`), prints the exact `ci_run` / `deploy_run` IDs, any runs ahead in the queue, and a copy-paste `--watch-only` resume command.

## After a failure

- **Local failure:** fix the reported lint/format/type/test error and re-run.
- **CI `cancelled`:** another push to `main` superseded CI (`cancel-in-progress: true`); check whether your commit is included in the newer run on `main` before re-pushing.
- **Deploy failure with transient GHCR 429:** inspect the Coolify deployment and re-trigger if needed, then verify staging health.
