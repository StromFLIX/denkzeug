# Denkzeug CLI

Run Pi in your terminal on Linux, macOS, or Windows. Models and permitted tools come from your Denkzeug instance. Your working directory and native Pi session stay on your machine, while the conversation is visible in Denkzeug.

## Install

**Linux and macOS:**

```sh
curl -fsSL https://denkzeug.ai/install.sh | sh
```

If `denkzeug` isn't on your `PATH` yet, run `export PATH="$HOME/.local/bin:$PATH"` and add it to your shell profile for future terminals.

**Windows (PowerShell):**

```powershell
& ([scriptblock]::Create((Invoke-WebRequest -UseBasicParsing https://denkzeug.ai/install.ps1).Content))
```

If you prefer, download and inspect either script before running it. The installer uses your existing Node.js (22.19 or newer) and npm, or downloads a checksum-verified official Node.js build for x64 or ARM64. It installs in your home directory without `sudo` or administrator rights. Rerun the same command to update; your CLI key and sessions are kept. For staging builds, replace `denkzeug.ai` with `stage.denkzeug.ai`.

For a manual install, download the `stromflix-denkzeug-cli-*.tgz` from a [Denkzeug release](https://github.com/StromFLIX/denkzeug/releases) or the [CLI build](https://github.com/StromFLIX/denkzeug/actions/workflows/cli.yml) that matches your instance, then run `npm install --global --ignore-scripts ./stromflix-denkzeug-cli-<version>.tgz` (with the actual filename). The package is not published to the public npm registry.

## Connect

In **Settings → API keys → Connect Denkzeug CLI**, create a dedicated key with `cli:connect`. Add `cli:tools` for the MCP tools, subagent tools, or Workspace actions the device needs. The instance, selected agent, and account must also allow them.

Run `denkzeug login https://your-instance.example` and paste the key at the hidden prompt. Do not put keys in command arguments or shell history. The client stores the key under `~/.denkzeug-cli/connection.json`. Use **Revoke** in Settings to disconnect the device; `denkzeug logout` only removes the saved local copy.

```sh
denkzeug agents
denkzeug --agent "Code review"
denkzeug --allow-browser
denkzeug --resume <session-id> --allow-browser
```

Start a session in the directory you want Pi to work in. Use Pi’s model picker to switch among the permitted models. On Windows the model’s shell tool is PowerShell; Pi's manual `!` shortcut still requires Bash. Install `rg` and `fd` if you want Pi’s native search utilities in offline startup mode.

## Continue from the browser

`--allow-browser` lets you send text to this Pi process from the **same signed-in Denkzeug account**. It is off by default because browser prompts can ask Pi to read or modify files and run commands with your local privileges. The terminal prints the chat link and resume ID; `/denkzeug` shows them again. Prompts run one at a time. Stop an active turn from Pi or the browser.

Keep Pi open to continue in that process. If it disconnects, reopen the local session with the original device key, or use **Continue in hosted branch**. The branch copies the saved transcript, not the native Pi session, local files, or unpublished changes. Existing Workspace outputs remain accessible in the original chat. Interrupted commands aren't replayed.

## What is shared

- Denkzeug records prompts, streamed answer text, tool names and outcomes, bounded remote tool results, and model usage. Local tool arguments and raw results aren't separately copied to the browser transcript. Pi may still send local file contents, tool results, or pasted images as model context through Denkzeug to the selected provider. Files are not mounted or mirrored on the server.
- `publish_output`, `update_output`, and `read_output` use the same chat Workspace as the web app. Publications accept up to eight files, 20 MiB per file and 40 MiB total, subject to your instance's quotas.
- Server-side `read`/`bash`/other container-local tools, native creative apps, hosted extensions, and stdio MCP servers are not exposed. Reviewed Denkzeug operations and authorized HTTP MCP integrations are bridged; hosted subagents can use a restricted set of first-party tools and cannot see this machine's files. Remote MCP calls currently return text; interactive MCP Apps are not rendered in the terminal.
- No VPN, inbound connection, or public gateway port is needed: the client talks outbound HTTPS to the instance. Use a trusted machine and project directory. A CLI key is not a sandbox against software already running as your local OS user.

## Runtime compatibility

This version uses upstream Pi. The `/api/cli/v1` service owns authorization, leases, chat events and tool/Workspace calls; `services/cli/src/pi.mjs` adapts those operations to Pi. The model endpoint currently speaks Pi’s native streaming protocol. A future [Pi-Bolt](https://pi-bolt.opensec.in/) adapter should be verified against the same tests for model streaming, extension hooks, sessions, tool execution, and browser delivery before changing the bundled runtime. Native session compatibility is not assumed.
