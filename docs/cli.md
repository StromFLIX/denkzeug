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

The code expires after 10 minutes and cannot retrieve the credential by itself. After approval, the credential goes directly to the waiting terminal, which opens Pi without another command. The device credential lasts 90 days and is listed in **Settings → API keys**, where it can be revoked. `denkzeug logout` only removes the saved local copy.

Manual key login (`denkzeug login https://your-instance.example`) is still available for installations from a tarball. The terminal prompt hides the key as you type.

Denkzeug uses color for setup and sign-in in interactive terminals. Set `NO_COLOR=1` for plain output; redirected output is also plain. Pi manages its own theme after launch.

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

## What is shared

- Denkzeug records prompts, streamed answer text, tool names and outcomes, bounded remote tool results, and model usage. Local tool arguments and raw results aren't separately copied to the browser transcript. Pi may still send local file contents, tool results, or pasted images as model context through Denkzeug to the selected provider. Files are not mounted or mirrored on the server.
- `publish_output`, `update_output`, and `read_output` use the same chat Workspace as the web app. Publications accept up to eight files, 20 MiB per file and 40 MiB total, subject to your instance's quotas.
- Server-side `read`/`bash`/other container-local tools, native creative apps, hosted extensions, and arbitrary stdio programs are not exposed. Reviewed Denkzeug operations, authorized HTTP MCP integrations, and the reviewed Brave Search adapter are bridged; hosted subagents can use a restricted set of first-party tools and cannot see this machine's files. Remote MCP calls currently return text; interactive MCP Apps are not rendered in the terminal.
- No VPN, inbound connection, or public gateway port is needed: the client talks outbound HTTPS to the instance. Use a trusted machine and project directory. A CLI key is not a sandbox against software already running as your local OS user.

## Start a CLI chat from the browser

On the machine that should run the chat, open a trusted working directory and run
`denkzeug listen --name home-server-1`. The name defaults to the machine’s hostname.
In the Denkzeug welcome composer, open **Run on** and choose your CLI. Select an agent and send
a text message. Denkzeug starts a fresh Pi session on that machine; it does not take over
an open terminal chat. The computer does not need to accept inbound connections.

Keep the listener running while using its browser chats. It supports up to four browser-created
sessions at once. Deleting a browser-created chat frees its slot. Stop the listener with Ctrl+C
to take it and its browser sessions offline.
To continue a saved session at the terminal after stopping the listener, use
`denkzeug --resume <session-id>` with the original device key. The listener prints each
ready session’s ID. A normal interactive CLI appears as connected but does not accept
new browser sessions by itself. Offline devices stay visible for up to 30 days.

Only start the listener on a trusted machine: your signed-in account can start agents with local
tools using the listener’s working directory and OS permissions. The picker shows the current
Denkzeug instance, not a federation of separate instances.

## Runtime compatibility

This version uses upstream Pi. The `/api/cli/v1` service owns authorization, leases, chat events and tool/Workspace calls; `services/cli/src/pi.mjs` adapts those operations to Pi. The model endpoint currently speaks Pi’s native streaming protocol. A future [Pi-Bolt](https://pi-bolt.opensec.in/) adapter should be verified against the same tests for model streaming, extension hooks, sessions, tool execution, and browser delivery before changing the bundled runtime. Native session compatibility is not assumed.
