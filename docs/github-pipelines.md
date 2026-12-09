# GitHub owns deployments and staging refreshes

Both operations run from **StromFLIX/denkzeug → Actions**, not from a Denkzeug
workflow. Replacing production cannot kill the GitHub runner. Neither pipeline
creates Denkzeug chats or sends result notifications. Skips/no-ops stay silent
in Denkzeug; failures remain visible in GitHub Actions.

The initial staging data clone is already live; see [the verified bootstrap
record](staging-setup-status.md). The new repeatable refresh Action must still be
configured and dry-run against the host before its first real use. Local tests
simulate orchestration and failures; they are not a live volume restore test.

## 1. Create these GitHub environments

Repository **Settings → Environments → New environment**:

- `staging`
- `production`
- `staging-refresh`

Use **Selected branches and tags** with these explicit rules:

| Environment | Branch rule | Tag rule |
| --- | --- | --- |
| `staging` | `main` | None |
| `production` | `main` | `v*` |
| `staging-refresh` | `main` | None |

GitHub evaluates the **event ref**, not checkout's ref: automatic releases arrive
on `v*` tags, while manual promotions run from `main`. A branch rule named `v*`
is not a tag rule. Keep the environment restrictions enabled; do not switch to
unrestricted deployments to make a release run. The deploy job always checks out
its control script from main. Protect main and release tags against unreviewed
changes/tag replacement.
Environment reviewers are optional; publishing a stable release, manually
promoting an existing release, and explicitly confirming a destructive refresh
are already deliberate operations.

### Staging environment

| Kind | Name | Value |
| --- | --- | --- |
| Variable | `COOLIFY_URL` | `https://coolify.example.com` |
| Variable | `COOLIFY_APPLICATION_UUID` | `<staging-app-uuid>` |
| Variable | `APP_URL` | `https://app.stage.denkzeug.ai` |
| Secret | `COOLIFY_TOKEN` | Permanent Coolify API token with application read/update/deploy access |
| Secret | `INTERNAL_TOKEN` | Staging service token for read-only component/storage readiness |
| Secret | `DENKZEUG_SMOKE_USERNAME` | Dedicated, active and verified staging QA account username |
| Secret | `DENKZEUG_SMOKE_PASSWORD` | That staging account's non-temporary password, stored only in Actions secrets |

### Production environment

| Kind | Name | Value |
| --- | --- | --- |
| Variable | `COOLIFY_URL` | `https://coolify.example.com` |
| Variable | `COOLIFY_APPLICATION_UUID` | `<production-app-uuid>` |
| Variable | `COOLIFY_STAGING_APPLICATION_UUID` | `<staging-app-uuid>` |
| Variable | `APP_URL` | `https://app.denkzeug.ai` |
| Secret | `COOLIFY_TOKEN` | Permanent Coolify API token with production read/update/deploy and staging read access |
| Secret | `INTERNAL_TOKEN` | Production service token for read-only component/storage readiness |

`APP_TOKEN` is obsolete and grants no access. Keep service tokens independent
between environments; never pass them to `/api/*` as a user bearer token. Readiness
uses `X-Internal-Token` on `/internal/system` and `/internal/settings/storage`.
Functional staging checks use `scripts/account_session.py` to sign in through
`POST /api/auth/login` with `native: true`. Access/rotating refresh tokens stay only
in process memory, refresh before their ten-minute access expiry (or once after
an explicit 401), and are signed out at the end on a best-effort basis. Uncertain
refresh/network mutations are never retried. No token files or generated user
credentials are passed through GitHub outputs.

The operator must provision the QA account through supported administration and
invitation/email verification, finish any mandatory password change, and grant
the workflow/MCP OAuth/dictation capabilities needed by these tests. The
current instance-wide checks may require a dedicated **staging administrator**;
never reuse a production administrator or password. Set the two QA secrets above
in the GitHub **staging** environment, not production. Missing credentials fail
closed; deployment never creates/resets a staging or production user. Password
rotation is an operator action: update the account and its Actions secret together.
For local runs, `DENKZEUG_SMOKE_PASSWORD_FILE` reads a restricted password file
instead; configuring both password sources is rejected.

A manually supplied `DENKZEUG_DEVICE_TOKEN` is supported only with explicit
`DENKZEUG_ALLOW_DEVICE_TOKEN=true`. It is a short-lived access credential, expires
after ten minutes, cannot refresh, and is not suitable for unattended CI. Never
extend session expiry or bypass authentication to keep CI green. The separate
disposable-stack Smoke workflow uses `scripts/smoke_auth.py` to replace its own
temporary bootstrap password; functional scripts then use fresh refreshing QA
sessions. It does not write access/refresh tokens to disk.
No deployment job should generate a production administrator or permanent user
password. See [authentication](authentication.md).
Use the narrowest abilities/resource/team scope your Coolify version supports;
do not claim application-scoped permissions if the installed version only offers
team-wide abilities. Never use the temporary administrator token from chat here.

### Verify the real issue audit on staging

The regular Deploy action validates the generic workflow lifecycle without a
model. To verify the existing weekly issue audit separately, run **Actions →
Verify staging issue audit** from `main` against the exact healthy staging SHA.
This workflow is manual only and refuses production, an ambiguous prior run,
unchecked workflow source, or an account that already has evidence in scope.

Set staging environment variables `ISSUE_AUDIT_STAGING_ORIGIN` (independently pinned HTTPS origin),
`ISSUE_AUDIT_WORKFLOW` (reviewed workflow name), `ISSUE_AUDIT_SOURCE_SHA256` (SHA-256 of the
reviewed `GET /api/workflows/weekly_nautionette_issue_audit` code as UTF-8),
`ISSUE_AUDIT_QA_USER_ID` (reserved verified staging QA identity) and
`ISSUE_AUDIT_REVIEW_AGENT_ID` (approved staging model profile with no projects).
Use the existing staging QA secrets. The QA account must not have other chats,
sessions, or runs. Review the configured model and system/GitHub inputs; dry-run
still sends evidence to that model and stores artifacts. Keep production-copied
schedules paused and don't change staging, the workflow or QA inventory mid-run.
The check adds only a title-only synthetic chat, starts the existing workflow
once with `days=7, dry_run=true`, and verifies terminal review/final artifacts. It
does not deploy another workflow or allow an issue write. A run with no evidence
is not an end-to-end pass. After an interrupted/uncertain start, inspect the
run's recorded identity and outcome before trying again.

### First authentication-enabled deployment

Before enabling the new release pipeline, back up staging and production and set
`DENKZEUG_PUBLIC_URL` in each Coolify app to its existing HTTPS app origin. Configure
SMTP through the deployment secret store (staging must use a test sink). Retain
all existing volumes, namespaces and `INTERNAL_TOKEN` values; do not generate or
rotate service credentials as part of this migration. Update the GitHub
environment's `INTERNAL_TOKEN` secret to that environment's existing value using
a trusted operator channel, never a chat or workflow log.

Deploy the exact tested commit to staging first. The operator claims an unclaimed
staging database using `python -m nautionette_backend.auth_cli setup-token` inside
its backend container (or follows the expiring link in restricted backend logs),
then provisions the dedicated staging QA account through normal administration. No CI job may claim the production administrator. Once staging
verification is green, publish/promote the stable release through the existing
pipeline. On an unclaimed production instance, its current owner performs the
same local claim, with their own account/password. Upgrade native clients and
verify login, reset and revocation; old token-only builds are not compatible.
See [authentication](authentication.md) for secret mounts and recovery commands.

### Staging-refresh environment

| Kind | Name | Value |
| --- | --- | --- |
| Variable | `PRODUCTION_APPLICATION_UUID` | `<production-app-uuid>` |
| Variable | `STAGING_APPLICATION_UUID` | `<staging-app-uuid>` |
| Variable | `REFRESH_SSH_HOST` | `94.130.151.7` |
| Variable | `REFRESH_SSH_PORT` | `22` (change if the server actually uses another port) |
| Variable | `REFRESH_SSH_USER` | `root`, or a dedicated account with passwordless sudo |
| Variable | `COOLIFY_URL` | `https://coolify.example.com` |
| Secret | `REFRESH_SSH_PRIVATE_KEY` | Entire private key of a **new dedicated** SSH key authorized on this host |
| Secret | `REFRESH_SSH_KNOWN_HOSTS` | Verified SSH host-key line for the exact host/port above |
| Secret | `COOLIFY_TOKEN` | Permanent Coolify token allowing staging application read/update (for the maintenance guard) |

Copying private volumes, controlling Docker, and installing a systemd recovery
unit need **root-equivalent host access**. A Coolify API token is not an SSH key.
Do not reuse your personal SSH key or the Coolify server's private SSH key.
The refresh key belongs only in `staging-refresh`, not release environments or
repository-wide secrets. Restrict who can modify main/workflows and access this
environment. No port forwarding, SSH agent forwarding or interactive PTY is needed.

Generate a dedicated unencrypted automation key on your trusted workstation:

```sh
ssh-keygen -t ed25519 -N '' -f ~/.ssh/nautionette-refresh -C github-nautionette-refresh
```

Using your normal trusted server console/admin connection, append its **public**
key to the selected account's `~/.ssh/authorized_keys`, prefixed with `restrict `.
Keep the private file on the workstation and put its full contents in the GitHub
secret. For a non-root account, the pipeline runs `sudo -n /usr/bin/python3 ...`;
permission to execute this Python is root-equivalent, not a limited deployment role.

Obtain the server's **public** host key from the trusted console, for default port 22:

```sh
sudo awk '{print "94.130.151.7 " $1 " " $2}' /etc/ssh/ssh_host_ed25519_key.pub
sudo ssh-keygen -lf /etc/ssh/ssh_host_ed25519_key.pub
```

Put the first output line in `REFRESH_SSH_KNOWN_HOSTS`. For a nonstandard port,
use `[94.130.151.7]:PORT` instead of `94.130.151.7`. Verify against your trusted
console, not an unauthenticated `ssh-keyscan` result fetched during the workflow.
The runner enforces StrictHostKeyChecking; a changed server key fails closed.

The deployment host must have `/usr/bin/docker`, `/usr/bin/python3` (3.11+),
`/usr/bin/systemd-run`, `/usr/bin/systemctl`, and GNU `/usr/bin/du`, and be reachable
from the GitHub-hosted runner over SSH. If your firewall restricts SSH, use an
appropriate runner/private access path rather than disabling SSH authentication.
Backup disk must have ample free space; preflight conservatively reserves twice
the combined production/staging data size plus 512 MiB on relevant filesystems.

### Repository-level variable (last step)

**Settings → Secrets and variables → Actions → Variables → New repository variable**:

```text
COOLIFY_DEPLOY_ENABLED = true
```

Set this only after staging/production environment secrets and variables are ready.
Keep Coolify's built-in push and preview auto-deploy disabled on both apps. GitHub
is the single deploy owner. No GitHub PAT, webhook secret, Denkzeug webhook,
Coolify CLI installation, or root Coolify token is required by these Actions.
The temporary root setup token can be revoked; replace it with lasting tokens in
the environment secrets above, not with another chat-pasted credential.

## 2. Routine releases

```text
main push → successful CI → staging deployment at CI's exact commit
publish stable vX.Y.Z release → require that commit currently in staging → production
```

After enabling, use **Actions → CI → Run workflow → main** to initialize staging
without making a dummy commit. Successful main-branch manual CI runs are accepted,
as are successful push CI runs. PRs, failing CI, late results for older main commits,
invalid tags, drafts, prereleases and healthy duplicate deployments cause no deploy.

Test staging, then publish a **non-prerelease** GitHub release (e.g. `v1.2.3`) tagged
at that tested commit. The Action resolves the tag to a full SHA, checks staging,
pins Coolify, verifies the queued deployment's actual commit, and checks authenticated
component health and output storage connectivity. It never means "deploy whatever
is now on main". It promotes source commits, not identical prebuilt image digests.
No production-to-staging data copy happens on release.

Temporal server/schema upgrades are now part of deployment via native Coolify
pre/post hooks in the existing Docker broker. Staging migrates first; production
runs the same reviewed migration only when promoting that verified candidate.
No host SSH keys are added to the deployment GitHub environments. The pre-hook
runs a detached, scoped controller that verifies a private backup restore before
consecutive-minor schema/server upgrades; the post-hook and broker health fence
verify the final version and exact revision. Failures never silently downgrade
or initialize an existing database. Existing custom hooks are not overwritten.
See [Temporal deployment automation](temporal-upgrade.md) for downtime, failure,
retry, backup, timeout and fresh-install requirements.

Promotion now also requires the latest non-skipped staging **Deploy** run for
that exact commit to have completed successfully, with successful component
health, workflow lifecycle smoke, and creative-app artifact steps. A
finished Coolify deployment with a failed smoke test cannot authorize production.
The job uses read-only `actions: read` permission to verify this evidence; no new
secret is needed. Production still requires the same commit to be live in staging.
Deleting the disposable workflow requests one worker restart through the authoring
service. The final readiness check waits up to 180 seconds for asynchronous worker
recovery, retrying authenticated GETs only. It still requires ready artifacts,
ready agent sets and ready workers; persistent failures and auth errors stay red.

The read-only **Prepare Denkzeug release** workflow checks the healthy staging
commit, ancestry, unused/increasing stable version, and evidence-backed notes. It
lives in Denkzeug, not in this checkout, and returns the private **Release notes**
app card. It does not publish or deploy. Preparation does not certify deployment
code or environment configuration; the GitHub Deploy Action remains the authority
for promotion and independently applies its staging, tag, environment and health
gates. Update the preparation workflow through Denkzeug's authoring tools, then
test a complete run. Repository pushes do not install or overwrite live workflows.

To manually retry/promote an **existing published stable release**, open
**Actions → Deploy → Run workflow**, select branch **main**, keep `target` set
to `production`, and enter its exact `release_tag` (for example `v1.2.3`).
To manually deploy and verify **staging** on the current `main` commit (for
example if GitHub dropped a `workflow_run` trigger or a staging check needs a
fresh run without re-running CI), select branch **main**, set `target` to
`staging`, and leave `release_tag` empty; the script still requires a passing
`CI` run on `main` for that exact commit. Manual runs verify the published release using
the job's read-only `GITHUB_TOKEN`, resolve the tag rather than main's SHA, detect
tag changes during verification, and apply the same exact-commit staging and
health gates. Drafts, prereleases, missing releases, invalid tags, and dispatches
from other refs cannot promote. This does not create/publish a release, restage an
older commit, copy data, or force a healthy duplicate deployment. Invalid release
inputs fail visibly; unrelated automatic events remain silent no-ops.

If GitHub rejects the job **before it starts** with a deployment-policy error,
check the environment rules above: `production` needs both the `main` branch rule
and the `v*` **tag** rule. After correcting that policy, rerun the blocked job or
use the manual entry point; do not remove its environment or staging gate.

Before queueing a deployment, the Action provisions random `MAXIO_ACCESS_KEY` and
`MAXIO_SECRET_KEY` values only if missing/blank in that Coolify application, then
reads back to verify persistence. Values are never logged. Existing credentials
are preserved; preview credentials are not reused. Staging and production get
independent values. The existing Coolify environment-read/write permission used
for `APP_VERSION` covers this step; no additional GitHub secret is required.
Manual Compose deployments must still supply these credentials explicitly.

A newer staging commit supersedes the previous release candidate. Publishing a
release for an older commit is rejected instead of silently deploying untested code.
Rollback requires deliberately staging/testing that candidate first; never restore
production databases automatically during a code rollback.

### Faster Pi image startup

CI now builds the Pi base and default agent set as one BuildKit graph with
persistent GitHub Actions layer caches (`images/agent-images.hcl`). The expensive
Chromium/OS installation is separate from the Pi npm package, so a Pi version
bump does not download/install Chromium again. Runtime JS and extensions remain
in the final, cheap layers.

After the offline image tests pass, **main push/manual CI only** publishes:

- `ghcr.io/stromflix/nautionette/pi-base:<base-context-hash>`
- `ghcr.io/stromflix/nautionette/pi-agent-default:<agent-and-base-context-hash>`

The upstream GHCR namespace is intentionally stable across a GitHub repository
rename when **`AGENT_IMAGE_REPOSITORY`** is set explicitly in Actions.
This optional repository variable overrides the publication namespace (`owner/repository`, without `ghcr.io/` or a trailing slash).
Forks default to their own repository namespace. Changing this variable does not
update deployments: coordinate `AGENT_IMAGE_REGISTRY_PREFIX` separately, publish
all three images first, and verify package pull permissions. See the
[repository rename runbook](repository-rename.md). Keep the existing namespace
for a source-only rename; no registry move is required.

The publish step uses the job's scoped `GITHUB_TOKEN` (`packages: write`); PRs do
not log in or publish. Publication must succeed before CI can trigger Deploy.
`scripts/publish_agent_images.py` retries transient registry failures (including
GHCR `unknown blob`) at most twice, after 10 and 30 seconds, using the same locally
tested image and source tag. Permission/authentication errors fail immediately;
exhausted retries still fail CI and block deployment. No deployment gate is bypassed.
Fingerprints use the same stdlib module as the broker, not the commit SHA or
`latest`: backend/frontend-only changes reuse the same agent images. These are
source-context tags, not OCI digest pins; protect package write access. Only the
runner's native Linux/amd64 platform is published for now. Other platforms fall
back to a native local build. Adding an agent set requires adding its Bake target,
offline tests and publication step alongside the existing default set.

**One-time rollout:**

1. Merge the changes and wait for a successful main CI image publication. Ensure
   repository/organization policy permits this job's `packages: write` permission.
2. For this public repository's non-secret runtime images, make the three GHCR
   packages public in their package settings if anonymous pulls are desired.
   New GHCR packages are private by default. Do not make packages public if you
   have added private code/configuration to the image contexts. Alternatively,
   keep them private and supply read-only registry auth via a read-only Docker
   `config.json` mount in the **broker** (the Python Docker client's config, not
   only a login on the deployment host). Never put registry credentials in agent
   environment variables or the Compose file.
3. Set `AGENT_IMAGE_REGISTRY_PREFIX=ghcr.io/stromflix/nautionette/pi-` on staging,
   redeploy and verify `/api/system` reports `image_status: ready`. Broker logs
   should say `pulling` / `pulled`, or `already present`, not `building`.
4. After staging verification, configure the same registry prefix in production
   and promote the tested commit normally. Keep each stack's `IMAGE_PREFIX` and
   `BASE_IMAGE` namespaced as before.

The prefix defaults to empty to preserve offline/local installs. With it enabled,
startup uses **local exact tag → pull exact source tag → local build on failure**.
Registry failures are visible in the broker logs. A forced `/images/rebuild`
intentionally bypasses the registry. Source build contexts remain in the broker
for recovery after pruning or a registry outage. Missing/pruned images are still
unhealthy until actually ready; this does not weaken the deployment health gate.

The first cold CI build remains expensive. Subsequent CI builds reuse cached
layers; deployments download missing layers rather than running apt/npm/browser
installation. This reduces the post-startup degraded window, but is not a promise
of zero downtime: Coolify's Compose build, worker draining and Temporal startup
still take time. Verify a cold-pull staging deployment before measuring the gain.

## 3. Refresh staging data explicitly

**Actions → Refresh staging data → Run workflow → branch main**:

1. Keep operation `refresh` and **dry_run=true** first. This checks authenticated
   health, actual container/volume ownership, separate networks, PostgreSQL image
   and role compatibility, matching MaxIO image/bucket/key configuration, and free disk. No service is stopped or data copied.
2. Finish/stop agent calls in both environments before a real refresh. Unexpected
   active agents/other containers mounting these volumes cause a refusal, not a kill.
3. Plan a maintenance window: a physical, cross-volume consistent snapshot pauses
   production writes and makes the app temporarily unavailable. Duration depends on
   dataset sizes and disk throughput; copying and byte verification are not instant.
4. Run again with **dry_run=false**, entering exactly **OVERWRITE STAGING**.

The real run:

1. Prefixes staging's Coolify description with a run-specific maintenance marker.
   The release script rejects deployments while this marker exists. It persists if
   GitHub is cancelled/disconnected, unlike GitHub's concurrency lock.
2. Starts an independent root-owned systemd job on the host. Original container IDs,
   restart policies and actual volume mappings are recorded privately and durably.
3. Stops staging writers and makes a verified `staging-before` backup.
4. Stops production writers (broker before workers/backend, Temporal before Postgres).
   PostgreSQL must stop cleanly; MaxIO stops after its writers. Copies all seven
   datasets from **read-only** source
   mounts into `production-snapshot`, preserving ownership, permissions, dotfiles,
   symlinks and hardlinks. Verifies file bytes and ownership/modes/symlink targets.
5. Restarts and health-checks production **before** modifying staging volumes.
6. Restores the snapshot to independent staging volumes and verifies it. Starts only
   staging Postgres/Temporal, pauses schedules in all user namespaces, terminates
   copied open executions, and requires repeated clean checks. No staging worker or
   backend runs during quarantine. The internal `temporal-system` namespace is not
   treated as a user namespace.
7. Starts staging, checks both environments, records completion, and removes only
   this run's Coolify maintenance marker, preserving the original app description.

The datasets are backend SQLite, gateway integrations/credentials, PostgreSQL
(all Temporal databases), workflow files, artifacts, projects including caches
and per-chat worktrees, and MaxIO output objects including its internal metadata
and master keys. SQLite-only snapshots no longer contain all output binaries. It does not copy/change Coolify configuration, URLs, service
INTERNAL_TOKENs, Docker images or release pins. STAGING banners and isolated volume
names remain. Ensure staging code can read/migrate production's DB schema; incompatible
schema changes can fail staging health and require a deliberate restore/code repair.
A physical PostgreSQL refresh requires matching image IDs and role env configuration.
A physical MaxIO refresh requires matching image IDs, bucket names and any explicit
master-key configuration; access credentials may differ. The backend's capacity
mount must be a read-only mount of its own MaxIO volume.

The local data is cloned, **not external accounts**. Copied integrations still use
real model/email/GitHub/Coolify accounts. Manual staging actions can have real effects.
Schedules/open workflows are quarantined; startup also pauses copied active/queued
chat turns on versions with queue recovery. Review integrations before resuming work.

## 4. Disconnects, failures, backups

Deploy and refresh share a GitHub concurrency group; they do not overlap through
these workflows. Do not manually deploy/edit either Coolify app while refreshing.
The persistent description marker additionally blocks GitHub deployment after a
runner cancellation. Do not remove it just to make a release pass.

The host job has a 90-minute runtime limit. `ExecStopPost` removes any copy helper
before recovering production. A boot recovery service also handles a host reboot.
An interrupted, **unquarantined** staging restore stays stopped with restart policies
disabled. It never gets started merely because a cleanup handler ran. A host/disk
failure can still require operator recovery; this is not high availability.

If the runner disconnects, choose **operation=check-existing-run** and enter the
original host run ID printed in GitHub (e.g. `123456789-1`). This only polls the
existing host job; it never takes another snapshot or overwrites staging. It clears
the matching maintenance marker **only if that original run completed**. If the guard
was already cleared, inspect the successful original run instead of replaying it.

Root-only host inspection (substitute the real run ID):

```sh
sudo python3 /var/lib/nautionette-refresh/runs/RUN-ID/staging_refresh_host.py status /var/lib/nautionette-refresh/runs/RUN-ID
sudo systemctl status nautionette-refresh-RUN-ID.service
sudo journalctl -u nautionette-refresh-RUN-ID.service
```

To abort a still-running host copy, stop **its systemd unit** so recovery executes;
do not kill/prune all Docker containers. If an operator needs to retry recovery
after a recorded recovery failure, inspect the private state and run the script's
`recover` command on the same path after the unit has stopped. Do not recreate
containers first: recovery refers to the recorded original IDs.

If failure happened before host launch, or the host recovered production but staging
needs repair, keep the maintenance marker until an operator verifies the host is idle
and both apps are safe. Then remove only `[nautionette-refresh:RUN-ID] ` from staging's
Coolify description. A failed backup does not qualify as a successful refresh.
There is no automatic production data restore, and no blind automatic staging rollback.
The `staging-before` backup supports a deliberate staging-only recovery.

Private backups and state remain at:

```text
/var/lib/nautionette-refresh/runs/RUN-ID/
  state.json
  staging_refresh_host.py
  staging-before/{seven datasets}
  production-snapshot/{seven datasets}
```

No backups are uploaded to GitHub artifacts. These contain production secrets and
personal data: the parent directory is root-only (0700). Set your own retention policy;
there is **no automatic deletion**. After verifying a newer backup and deciding old
copies are no longer needed, remove only reviewed old dataset directories. Retain
active-run state/scripts required by `nautionette-refresh-recovery.service`. The
one-time bootstrap snapshot Docker volume documented in the setup record is separate.
