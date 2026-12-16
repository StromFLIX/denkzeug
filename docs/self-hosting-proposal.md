# Proposal: a simpler self-hosted Denkzeug

**Status:** Proposal only. For installation today, follow the
[self-hosting guide](self-hosting.md).

Make a fresh install and a routine update predictable without replacing Temporal,
PostgreSQL, or object storage. Those services still have operational costs, but
operators should not have to build them or configure their internals by hand.

## 1. Publish a ready-to-run Compose release bundle

Start here. Attach a small Compose bundle to each verified release, with a matching
set of public, immutable image references. Treat the broker's agent and backup helper
images as part of that set so nothing silently falls back to a build on the host.
Support amd64 first if necessary; advertise arm64 only after the whole bundle is tested
on it. Keep the current source-build installation available for contributors and
existing operators.

Provide a small, checked-in setup command that generates independent secrets without
printing them or overwriting an existing `.env`, validates the configuration, and
starts the services with readiness checks. For a fresh install, have it run the
existing Temporal initializer and register the namespace. Stop with a clear error if
existing database state is unexpected; never treat an upgrade as a fresh install.
Show the existing one-time admin claim step and where to configure a model provider.
Keep loopback as the default and document the HTTPS path for remote access.

**Acceptance check:** CI starts a published bundle on a clean Docker host with no
source tree or compiler, claims an admin, and completes a seeded chat and workflow.
Rerunning setup leaves secrets and data unchanged.

## 2. Make the default install smaller

Offer a core install for chat, workflows, and Workspace files. Keep the marketing
site, local speech-to-text, and the MCP Apps sandbox opt-in in the new bundle, after
checking dependencies and feature detection. Don't offer voice transcription when its
service is absent; MCP Apps should fall back to their text summaries unless a separate
sandbox origin is configured. Leave existing deployments' defaults unchanged.

## 3. Make upgrades and recovery part of the same bundle

Provide a documented update command that checks disk space and the current version,
selects the matching release and migration plan, and requires a verified recovery
point before destructive changes. Keep volume names and the Compose project identity
stable. Never imply that reverting image tags reverses a database migration. Document
an off-host backup and cold restore procedure that doesn't need the original server.

Before advertising a one-command upgrade, require a disposable release drill that
upgrades the previous supported bundle with seeded data and restores a backup to a
clean host. Also verify the failure path: preserve the safety snapshot when rollback
fails, and prevent restored schedules from running until the operator reviews them.
