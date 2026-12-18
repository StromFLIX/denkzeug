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

Keep **Deploy** enabled during migration. [Verify private staging](../.github/workflows/verify-private-staging.yml)
is dispatched from `main` and needs no Coolify token or private network access.

1. Create the `pullup-staging-smoke` GitHub environment, restricted to `main`.
   Set `APP_URL` to the new staging HTTPS origin reachable by runners and
   `PULLUP_STAGING_UUID` to its Coolify app UUID. Set staging-only secrets
   `INTERNAL_TOKEN`, `DENKZEUG_SMOKE_USERNAME`, and `DENKZEUG_SMOKE_PASSWORD`.
2. In [Pullup](https://github.com/StromFLIX/pullup), enable `direct_poll` and
   `staging_smoke_workflow` on both private targets. Its repository-scoped
   token needs **Actions: Read and write** and **Contents: Read**.
3. Production needs a passing smoke run for the exact release SHA and current
   staging deployment. Fix failures and rerun; old results cannot verify a redeploy.

## Refresh staging data

Staging must have separate volumes, networks, credentials and ingress. Prefer
synthetic data. For an authorized production snapshot, use
[Refresh staging](../.github/workflows/refresh-staging.yml). Configure its private
SSH credentials and pinned host keys in `staging-refresh`, start with a dry run,
and plan for production downtime. Do not expose copied private
data or resume copied automation against production services. If monitoring is
interrupted, use `check-existing-run` with the original run ID rather than
starting another copy. For a migration failure, see [Temporal recovery](temporal-upgrade.md#failure-retry-and-recovery).
