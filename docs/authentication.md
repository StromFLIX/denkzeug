# Accounts and recovery

## Claim a new or upgraded instance

The first administrator inherits existing unowned data. Use the actual owner's
account, not a QA account. Authentication is always on; `APP_TOKEN` is obsolete.
Use the single-use setup link in restricted backend logs, or issue a code:

```sh
docker compose exec backend python -m nautionette_backend.auth_cli setup-token
```

Paste it into **Enter setup code**. Do not share the link or code. For unattended
bootstrap, set `DENKZEUG_BOOTSTRAP_ADMIN_USERNAME` and mount a read-only password
file at the container path in `DENKZEUG_BOOTSTRAP_ADMIN_PASSWORD_FILE`. Remove
bootstrap settings after sign-in and password replacement.

## Invite or recover

Email is optional. Enable **Invitation only** in Access policies and share an
invitation code privately. Admins can issue a reset code under **Users**; the
recipient redeems it through **Forgot password?**. If the sole admin is locked out:

```sh
docker compose exec -it backend python -m nautionette_backend.auth_cli recover-password ADMIN_USERNAME
```

This revokes that account's sessions and requires changing the temporary password
at sign-in. For optional email delivery, see `DENKZEUG_SMTP_*` in [`.env.example`](../.env.example).
Share agents, workflows and tools explicitly; only grant administrator access to
people you trust to operate the instance.
