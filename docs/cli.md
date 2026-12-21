# Denkzeug CLI

Run Pi in your terminal on Linux, macOS, or Windows. Models and permitted tools come from your Denkzeug instance. Your working directory and native Pi session stay on your machine, while the conversation is visible in Denkzeug.

## Install

**Linux and macOS**
```sh
curl -fsSL 'https://your-instance.example/install.sh' | sh -s -- --launch
```

Use your self-hosted **app** URL. The instance serves the CLI built from its own version and embeds its configured `DENKZEUG_PUBLIC_URL`. The convenience URL `https://stage.denkzeug.ai/install.sh` redirects to the staging app’s installer. For later launches, add `~/.local/bin` to `PATH` or run `~/.local/bin/denkzeug` directly.

**Windows (PowerShell)**
```powershell
& ([scriptblock]::Create((Invoke-WebRequest -UseBasicParsing 'https://your-instance.example/install.ps1').Content)) -Launch
```

Run the command from the directory you want Denkzeug to work in. It installs the CLI and opens it immediately. On first launch, approve the device code in your browser. Omit `--launch` (use `| sh`) or `-Launch` for installation without opening the CLI. You can download and inspect either script first. The installer uses Node.js 22.19+ and npm or downloads a checksum-verified Node.js build for x64 or ARM64. It installs without administrator rights and keeps credentials and sessions on update. For a manual install, download the matching package from a [Denkzeug release](https://github.com/StromFLIX/denkzeug/releases) or [CLI build](https://github.com/StromFLIX/denkzeug/actions/workflows/cli.yml), then run `npm install --global --ignore-scripts ./stromflix-denkzeug-cli-<version>.tgz` with the actual filename. The package is not on the public npm registry.

## Connect

Open **Settings → CLI access** for setup tabs for macOS/Linux, Windows, API-key login, and browser listeners. The page also shows your CLI key history, connection status and expiry. You can revoke an individual key or pause CLI access for your account without revoking keys. Pausing blocks pairing and server requests; it does not stop a local command that is already running.

Under **Access & defaults**, choose a default agent and whether updated CLI sessions accept browser prompts and share local tool previews by default. These defaults apply when starting or resuming, not to sessions already open. The agent supplies the model, reasoning and tools. Use `--agent`, `--allow-browser` / `--no-browser`, and `--share-tool-details` / `--no-share-tool-details` to override the matching defaults. An explicitly started listener still accepts browser-launched chats.

On first launch, `denkzeug` prints a one-time device code and your instance’s `/cli/connect` link. Open the link, sign in, enter the terminal code, and review the permissions. `cli:connect` allows the device to run accessible agents and sync its own chats. Eligible remote tools, hosted subagent tools and Workspace actions are initially selected, with their groups collapsed. Expand a group or search to review individual tools, deselect a whole group, or clear all tools for a connection-only credential. Selection can include tools that write to connected systems. Approval saves only the selected names in `cli:tools`; tools added later are not automatically granted. This is a device-wide selection, so it can include tools that aren’t enabled for the current agent. The account and active agent must still allow each tool when the device calls it.

The code expires after 10 minutes and cannot retrieve the credential by itself. After approval, the credential goes directly to the waiting terminal, which opens Pi without another command. The device credential lasts 90 days and is listed in **Settings → CLI access**, where it can be revoked. Use `NO_COLOR=1` for plain setup output.

The installer sets the initial instance. To switch instances without reinstalling, run `denkzeug login https://your-instance.example` and enter a CLI-scoped API key from that instance. Add `--open` to open the CLI immediately after sign-in. After successful verification, new chats, `denkzeug agents`, and new listeners use that instance. Existing sessions and listeners stay connected to their original instance. `denkzeug resume ch_<id>` uses the original instance and still requires the original device, local Pi session, and CLI credential. Older `denkzeug --resume <session-uuid>` commands still work. `denkzeug logout` removes only the active instance’s local key; it does not revoke the key on the server or change the active instance.

Run the CLI in the directory you want Pi to work in. Use `denkzeug agents` to list saved agents, `denkzeug --agent "Code review"` to select one, or `denkzeug resume ch_<id>` to continue a session. In Pi, use `/agent` to select a saved agent for a new chat without leaving the terminal. The previous chat is unchanged. Use `/model` to change only the model and `/denkzeug-tools` to see which remote tools the current agent can use. On Windows the model’s shell tool is PowerShell; Pi's manual `!` shortcut still requires Bash. Install `rg` and `fd` if you want Pi’s native search utilities in offline startup mode.

## Continue from the browser

New and resumed terminal sessions accept browser prompts from the **same signed-in Denkzeug account** by default. These prompts can ask Pi to read or modify files and run commands with your local privileges. Run `denkzeug --no-browser` or `denkzeug resume ch_<id> --no-browser` to turn off browser prompts for that run. The terminal prints the chat link and resume command; `/denkzeug` shows them again. Prompts run one at a time. Stop an active turn from Pi or the browser.

The chat keeps its CLI device, Denkzeug host, and agent visible even when the terminal goes offline. Open **CLI session settings** to see the last model, reasoning level, active tools, and preview-sharing state reported by your CLI. On an updated, connected CLI with browser prompts enabled, you can change the model and reasoning while the session is idle. An image-capable model also accepts up to four browser images per message (5 MiB each), including image-only messages. Browser images are saved as chat attachments and sent to Pi as model input; they aren't written to the CLI working directory. Browser-started CLI chats begin with a text prompt.

If Pi disconnects, use **Copy resume command** above the chat composer and run it on the named device. Update the CLI if it does not recognize `resume`. To continue without that device, choose **Continue in hosted branch** to use hosted projects and packages. A branch copies the transcript, not the Pi session, local files, or unpublished changes. Workspace outputs stay in the original chat, and interrupted commands aren't replayed. To change the CLI machine or agent, start a new session.

**Model failure?** Use **Copy diagnostic ID** in the browser chat and pass it to `backend_inspect_chat_session_events` as `session_id`. The `model_diagnostic` event records where the request failed, the model and thinking settings, provider error details when available, and whether tools started. It never includes prompts, tool arguments, or raw provider errors. For a `400`, try a different model; check completed work before retrying if tools had started.

## What is shared

- Denkzeug records prompts, streamed answer text, tool names and outcomes, bounded remote tool results, and model usage. On supported instances, new and resumed CLI sessions, including those started from a listener, also save local tool previews by default. In the browser, expand the tool activity and then a tool call to see details such as the shell command or file path and up to 4,000 characters of text output (including errors). Previews exclude images and write/edit input bodies, but can still contain secrets or private file contents. Older instances that don't support previews continue to show only local tool names and outcomes.
- To keep new previews out of the browser transcript, pass `--no-share-tool-details` to `denkzeug`, `denkzeug resume ch_<id>`, or `denkzeug listen`. This flag applies to the current process and its sessions; it doesn't backfill earlier tool calls or remove previews already saved. Pi may still send local file contents, tool results, or pasted images as model context through Denkzeug to the selected provider. Files are not mounted or mirrored on the server.
- `publish_output`, `update_output`, and `read_output` use the same chat Workspace as the web app. Publications accept up to eight files, 20 MiB per file and 40 MiB total, subject to your instance's quotas.
- Server-side `read`/`bash`/other container-local tools, native creative apps, hosted extensions, and arbitrary stdio programs are not exposed. Reviewed Denkzeug operations, authorized HTTP MCP integrations, and the reviewed Brave Search adapter are bridged; hosted subagents can use a restricted set of first-party tools and cannot see this machine's files. Remote MCP calls currently return text; interactive MCP Apps are not rendered in the terminal.
- No VPN, inbound connection, or public gateway port is needed: the client talks outbound HTTPS to the instance. Use a trusted machine and project directory. A CLI key is not a sandbox against software already running as your local OS user.

## Start a CLI chat from the browser

Run `denkzeug listen --name home-server-1` in a trusted working directory. Open **New chat**, choose the CLI under **Run on**, pick an agent, and send your first text prompt to lock in the target. This opens a fresh Pi session without replacing a terminal chat. The name defaults to the hostname; offline devices are shown for up to 30 days.

Keep the listener running (up to four browser sessions). Deleting a browser chat frees its slot. Ctrl+C takes those sessions offline; reopen with `denkzeug resume ch_<id>` on the original device with its original CLI key. The listener prints the resume command. Your signed-in account can use local tools with the listener’s OS permissions.
