# Releases and staging

Push to `main` and verify CI and staging for the **same commit** with
[ship-main](../.agents/skills/ship-main/SKILL.md). For missed staging deploys,
run **Deploy → staging** from `main` after CI passes. A stable GitHub release
(or **Deploy → production** with its `release_tag`) promotes only the commit
already verified and live in staging.

## Python test selection

CI discovers Python tests. After a successful run on `main`, it saves a
`pytest-testmon` coverage baseline for later pushes and pull requests. CI runs
impacted tests, new and edited tests, and a small always-run set. A missing
baseline or changes to shared inputs (such as fixtures, dependencies, migrations,
or CI scripts) trigger full Python discovery. Service-dependent checks still
run separately. The Python job summary reports the mode and elapsed time.

There is no scheduled full CI run. Use **CI → Run workflow → full** to force a
fresh baseline and run all CI jobs. The separate Smoke and Security Audit
schedules are unchanged.

## Configure deployment

In [StromFLIX/denkzeug](https://github.com/StromFLIX/denkzeug), restrict the
`staging` and `staging-refresh` environments to `main` and `production` to `main`
and `v*` tags. For both deploy environments, configure `COOLIFY_URL`,
`COOLIFY_APPLICATION_UUID`, `APP_URL`, and their own `COOLIFY_TOKEN` and
`INTERNAL_TOKEN` secrets. Use `https://app.stage.denkzeug.ai` for this repository's
staging `APP_URL`. Production also needs `COOLIFY_STAGING_APPLICATION_UUID`;
staging needs the `DENKZEUG_SMOKE_USERNAME` and `DENKZEUG_SMOKE_PASSWORD` secrets
for a dedicated staging QA account. Disable Coolify push/preview auto-deploy in
both environments, keep production pinned, and set `COOLIFY_DEPLOY_ENABLED=true`
only once staging is isolated and configured. Keep existing registry identities, including
`ghcr.io/stromflix/nautionette/pi-`, when changing public branding.

## Private Coolify with Pullup

The existing **Deploy** workflow and its environments remain available during
migration. The [Verify private staging](../.github/workflows/verify-private-staging.yml)
workflow is separate and runs only on dispatch from `main`. It does not deploy
anything, use a Coolify token, or require access to the private network.

1. Create a GitHub environment named `pullup-staging-smoke` and restrict it to
   `main`. Set `APP_URL` to the canonical HTTPS origin of the **new** staging app
   (reachable from GitHub-hosted runners) and `PULLUP_STAGING_UUID` to that app's
   Coolify UUID. Configure `INTERNAL_TOKEN`, `DENKZEUG_SMOKE_USERNAME`, and
   `DENKZEUG_SMOKE_PASSWORD` for that staging instance only. Use separate
   credentials and a dedicated QA account; don't reuse the original staging
   settings. Avoid required reviewers if verification must run unattended.
2. In [Pullup](https://github.com/StromFLIX/pullup), set `direct_poll` and
   `staging_smoke_workflow` on both new targets. Pullup polls normal Denkzeug CI
   and stable releases, deploys to private Coolify, and dispatches the smoke
   workflow after staging is healthy. Use a repository-scoped GitHub token in
   Pullup with **Actions: Read and write** and **Contents: Read**.
3. The workflow checks the served staging commit before and after the full
   staging smoke suite. Pullup accepts a passing run only for the exact release
   SHA and the current healthy local staging deployment UUID. If the suite fails,
   fix the cause and rerun the workflow; if staging has moved, a stale smoke run
   cannot authorize promotion. Keep the legacy workflow enabled until the new
   staging and production paths have been verified.

## Refresh staging data

Staging must have separate volumes, networks, credentials and ingress. Prefer
synthetic data. For an authorized production snapshot, use
[Refresh staging](../.github/workflows/refresh-staging.yml). Configure its private
SSH credentials and pinned host keys in `staging-refresh`, start with a dry run,
and plan for production downtime. Do not expose copied private
data or resume copied automation against production services. If monitoring is
interrupted, use `check-existing-run` with the original run ID rather than
starting another copy. For a migration failure, see [Temporal recovery](temporal-upgrade.md#failure-retry-and-recovery).
