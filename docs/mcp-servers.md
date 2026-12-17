# Configure MCP servers

Open **Settings → Tool connections → Servers** to add a server or edit an existing connection
from its action menu.

## HTTP: send custom headers

In **Advanced settings → Custom HTTP headers**, add each header your server
documents as a name and a value. Denkzeug sends these headers during the MCP
handshake, tool discovery and subsequent requests to that endpoint. Use the
separate **Authentication** setting for bearer tokens or OAuth. Headers managed
by HTTP or MCP, such as `Host`, `Content-Type` and `Mcp-Session-Id`, cannot be overridden.

Values are write-only. When editing a saved header, leave its value blank to
keep it, or remove the row to stop sending it. Re-enter values when moving the
connection to a different origin. Use the final endpoint URL: the gateway does not
follow redirects for MCP requests with custom headers. Use HTTPS for remote
servers, especially if a header contains a credential.

### GitHub example

| Setting | Value |
| --- | --- |
| Endpoint URL | `https://api.githubcopilot.com/mcp/` |
| Header name | `X-MCP-Toolsets` |
| Header value | `repos,issues,pull_requests,actions` |

This explicitly requests four toolsets, including Actions. Include all the
toolsets you want; the list is not simply appended to the defaults. GitHub also
supports `X-MCP-Tools` for individual tools and `X-MCP-Readonly: true` to omit
write tools. See [GitHub's remote server documentation](https://github.com/github/github-mcp-server/blob/main/docs/remote-server.md#optional-headers).

Test the saved connection, then grant the newly discovered tools to the agents
that need them. GitHub's token permissions and organization policies still apply.

## stdio: set environment variables

For servers launched by Denkzeug, select **stdio** under **Transport** and set
the command, arguments and **Environment variables** there. A hosted HTTP MCP
server cannot have its process environment changed by an MCP client.
