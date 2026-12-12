# MCP Apps

Publish a self-contained HTML app, its input schema and sample data in
**Settings → Apps**. To show it with a workflow result, return the app's slug and
optional revision alongside its data and a useful plain-text fallback:

```json
{"summary":"12 findings are ready.","data":{"count":12},"ui":{"app":"daily-report","revision":1}}
```

## Self-hosting

Route a **separate HTTPS origin** to `app-sandbox:8092`, never through the
signed-in app origin. Set `MCP_APPS_SANDBOX_URL` to that origin and, if needed,
`MCP_APPS_HOST_ORIGINS` to a comma-separated list of exact embedding origins
(default: the configured web app origin). Redeploy and verify the sandbox's
HTTPS `/healthz`. Without a valid sandbox, results fall back to their summary.
Only publish app code you trust to receive the supplied workflow data.
