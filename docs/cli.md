# Denkzeug CLI

Run Pi in your terminal on Linux, macOS, or Windows. Models and permitted tools come from your Denkzeug instance. Your working directory and native Pi session stay on your machine, while the conversation is visible in Denkzeug.

## Install

**Linux and macOS:**

```sh
curl -fsSL https://your-instance.example/install.sh | sh
denkzeug
```

Use your self-hosted **app** URL. The instance serves the CLI built from its own version and embeds its configured `DENKZEUG_PUBLIC_URL`. The convenience URL `https://stage.denkzeug.ai/install.sh` redirects to the staging app’s installer. If your shell doesn’t already include `~/.local/bin` on `PATH`, use the command shown at the end of setup or add that directory to `PATH`.

**Windows (PowerShell):**

```powershell
& ([scriptblock]::Create((Invoke-WebRequest -UseBasicParsing https://your-instance.example/install.ps1).Content))
denkzeug
```

If you prefer, download and inspect either script before running it. The installer uses your existing Node.js (22.19 or newer) and npm, or downloads a checksum-verified official Node.js build for x64 or ARM64. It installs in your home directory without `sudo` or administrator rights. Rerun the install command to update; paired credentials and local sessions are kept.

For a manual install, download the `stromflix-denkzeug-cli-*.tgz` from a [Denkzeug release](https://github.com/StromFLIX/denkzeug/releases) or the [CLI build](https://github.com/StromFLIX/denkzeug/actions/workflows/cli.yml) that matches your instance, then run `npm install --global --ignore-scripts ./stromflix-denkzeug-cli-<version>.tgz` (with the actual filename). The package is not published to the public npm registry.

## Connect

On first launch, `denkzeug` prints a one-time device code and your instance’s `/cli/connect` link. Open the link, sign in, enter the terminal code, and review the permissions. `cli:connect` allows the device to run accessible agents and sync its own chats. Eligible remote tools, hosted subagent tools and Workspace actions are initially selected, with their groups collapsed. Expand a group or search to review individual tools, deselect a whole group, or clear all tools for a connection-only credential. Selection can include tools that write to connected systems. Approval saves only the selected names in `cli:tools`; tools added later are not automatically granted. This is a device-wide selection, so it can include tools that aren’t enabled for the current agent. The account and active agent must still allow each tool when the device calls it.

The code expires after 10 minutes and cannot retrieve the credential by itself. After approval, the credential goes directly to the waiting terminal, which opens Pi without another command. The device credential lasts 90 days and is listed in **Settings → API keys**, where it can be revoked. `denkzeug logout` only removes the local copy. Use `denkzeug login https://your-instance.example` for manual API-key login, or `NO_COLOR=1` for plain setup output.

```sh
denkzeug agents
denkzeug --agent "Code review"
denkzeug --resume <session-id>
denkzeug --no-browser
```

Start a session in the directory you want Pi to work in. In Pi, use `/agent` to select a saved agent for a new chat without leaving the terminal. The previous chat is unchanged. Use `/model` to change only the model and `/denkzeug-tools` to see which remote tools the current agent can use. On Windows the model’s shell tool is PowerShell; Pi's manual `!` shortcut still requires Bash. Install `rg` and `fd` if you want Pi’s native search utilities in offline startup mode.

## Continue from the browser

New and resumed terminal sessions accept browser prompts from the **same signed-in Denkzeug account** by default. These prompts can ask Pi to read or modify files and run commands with your local privileges. Run `denkzeug --no-browser` or `denkzeug --resume <session-id> --no-browser` to turn off browser prompts for that run. The terminal prints the chat link and resume command; `/denkzeug` shows them again. Prompts run one at a time. Stop an active turn from Pi or the browser.

Keep Pi open to continue in that process. If it disconnects, reopen the local session with the original device key, or use **Continue in hosted branch**. The branch copies the saved transcript, not the native Pi session, local files, or unpublished changes. Existing Workspace outputs remain accessible in the original chat. Interrupted commands aren't replayed.

## Troubleshoot a failed model turn

In the browser chat, use **Copy diagnostic ID** on a model failure. The ID is the turn ID: use it with `backend_inspect_chat_session_events` and look for `model_diagnostic`. The record distinguishes a gateway connection failure, an interrupted model stream, and a provider failure. It includes the selected model, the thinking option sent by the CLI, the observed upstream thinking mode and HTTP error details where available, and whether tools had started. If the record has a trace ID, use it to inspect the gateway request in SigNoz. The event is saved even if the trace was not sampled.

For a provider `400` rejection, switch models to continue rather than resending the same request unchanged. If tools had started, check completed work before retrying. The diagnostic does not store prompts, tool arguments, or raw provider errors; it may not identify a rejected field if the provider didn't send one.

## What is shared

- Denkzeug records prompts, streamed answer text, tool names and outcomes, bounded remote tool results, and model usage. Local tool arguments and raw results aren't separately copied to the browser transcript. Pi may still send local file contents, tool results, or pasted images as model context through Denkzeug to the selected provider. Files are not mounted or mirrored on the server.
- `publish_output`, `update_output`, and `read_output` use the same chat Workspace as the web app. Publications accept up to eight files, 20 MiB per file and 40 MiB total, subject to your instance's quotas.
- Server-side `read`/`bash`/other container-local tools, native creative apps, hosted extensions, and arbitrary stdio programs are not exposed. Reviewed Denkzeug operations, authorized HTTP MCP integrations, and the reviewed Brave Search adapter are bridged; hosted subagents can use a restricted set of first-party tools and cannot see this machine's files. Remote MCP calls currently return text; interactive MCP Apps are not rendered in the terminal.
- No VPN, inbound connection, or public gateway port is needed: the client talks outbound HTTPS to the instance. Use a trusted machine and project directory. A CLI key is not a sandbox against software already running as your local OS user.

## Start a CLI chat from the browser

Run `denkzeug listen --name home-server-1` in a trusted working directory. Open **New chat**, choose the CLI under **Run on**, pick an agent, and send your first text prompt to lock in the target. This opens a fresh Pi session without replacing a terminal chat. The name defaults to the hostname; offline devices are shown for up to 30 days.

Keep the listener running (up to four browser sessions). Deleting a browser chat frees its slot. Ctrl+C takes those sessions offline; reopen with `denkzeug --resume <session-id>` and the original device key. The listener prints each session ID. Your signed-in account can use local tools with the listener’s OS permissions.
