<p align="center">
  <img src="branding/native/desktop-icon.png" width="80" height="80" alt="Denkzeug" />
</p>

<h1 align="center">Denkzeug</h1>

<p align="center"><strong>A tool for thought. Yours to shape.</strong><br />
Your agents and workflows. A self-hosted home for the work that comes next.</p>

<p align="center">
  <a href="https://github.com/StromFLIX/denkzeug/actions/workflows/ci.yml"><img src="https://github.com/StromFLIX/denkzeug/actions/workflows/ci.yml/badge.svg?branch=main" alt="CI" /></a>
  <a href="https://github.com/StromFLIX/denkzeug/releases"><img src="https://img.shields.io/github/v/release/StromFLIX/denkzeug?color=657ade" alt="Latest release" /></a>
  <a href="docs/self-hosting.md"><img src="https://img.shields.io/badge/Docker_Engine-28%2B-657ade?logo=docker&logoColor=white" alt="Docker Engine 28 or newer" /></a>
</p>

<p align="center">
  <a href="https://denkzeug.ai/">Website</a> ·
  <a href="https://denkzeug.ai/#workspace">Screenshot tour</a> ·
  <a href="#run-it">Set up an instance</a> ·
  <a href="docs/README.md">Documentation</a> ·
  <a href="https://github.com/StromFLIX/denkzeug/releases">Downloads</a>
</p>

Denkzeug connects conversations, useful files and repeatable work. Chat with agents
that use your tools, create things you can open and edit, then turn a useful process
into a durable workflow. Connect to agents on your server from a computer or phone,
or run Pi on your own machine with the [Denkzeug CLI](docs/cli.md).

<p align="center">
  <a href="services/website/assets/product-tour/chat.png"><img src="services/website/assets/product-tour/chat.png" width="73%" alt="Denkzeug at desktop size: agents and chats beside a conversation and its published output." /></a>
  <a href="services/website/assets/product/phone.png"><img src="services/website/assets/product/phone.png" width="22%" alt="Actual Denkzeug web app at phone size: the chat’s Workspace with editable files and a PDF." /></a>
</p>
<p align="center"><sub>Actual app screenshots with demo data. Click to enlarge, or <a href="https://denkzeug.ai/#workspace">explore the screenshot tour</a>.</sub></p>

## Free. Remote. Extensible.

| Principle | What it means |
| --- | --- |
| **Free** | Self-host the whole app, without feature tiers. Model providers and infrastructure may still cost money. |
| **Remote** | Work happens on your server. Switch devices or close the client without stopping an accepted agent turn. |
| **Extensible** | Bring your models, MCP tools, agent instructions, skills and GitHub projects. Workflows are readable Python, not a proprietary diagram format. |

## Create. Process. Show.

### Create

Go from a conversation to software, a document, an editable presentation or a CAD
model. Agents use [Pi](https://pi.dev/). Optional native [ArtCraft applications](https://getartcraft.com/apps) can be installed individually under **Settings → Creative apps**. For self-hosting, keep host-wide Docker volume pruning disabled: installed tools live in named volumes that may be idle between turns. Use an app’s actions menu to uninstall it for future turns, or **Remove unused versions** to reclaim old tool versions. Running turns keep their tool volumes until they finish.
Published files, previews and editable sources stay with the chat in its **Workspace** tab.

<a id="workflows-are-python-files"></a>

### Process

Turn work you want again into a workflow: give it inputs, a schedule or another
trigger, then inspect its runs, results and statistics. [Temporal](https://temporal.io/)
handles durable execution; workflow code remains plain Python you can read and edit.

### Show

Give results an interface with **MCP Apps**. Filter a briefing, explore a report
or copy a result without another agent turn. Use apps from connected MCP tools,
or publish a private app in **Settings → Apps** to render workflow results in
Denkzeug. Self-hosted instances need a separate sandbox origin to display apps.

<a href="services/website/assets/product-tour/show.png"><img src="services/website/assets/product-tour/show.png" width="73%" alt="Denkzeug chat showing a weekly briefing MCP App filtered to two decisions, using demo data." /></a>

[MCP Apps guide](docs/mcp-apps.md)

## Run it

### 1. Get your copy

You need **Git**, **Docker Engine 28+** with **Docker Compose v2**, and an internet
connection for builds, tool downloads and your model provider. Node.js and Python
are not needed on the host for the Docker setup.

```sh
git clone https://github.com/StromFLIX/denkzeug.git
cd denkzeug
cp .env.example .env
```

### 2. Set your secrets

Edit `.env` before starting. Generate a **different** strong value for each of:

| Variable | Purpose |
| --- | --- |
| `INTERNAL_TOKEN` | Private communication between the stack’s services. |
| `POSTGRES_PASSWORD` | Temporal’s PostgreSQL database password. |
| `MAXIO_SECRET_KEY` | Private storage for output files. |

Run `openssl rand -hex 32` separately for each value. Keep `.env` private and never
commit it. Leave `MAXIO_ACCESS_KEY` at its supplied value unless you intentionally
change it. Provider credentials can be added in the app after startup.

Set `DENKZEUG_PUBLIC_URL` (and `APP_URL`) to your HTTPS app origin. For a local-only
HTTP development instance at `http://localhost:8080`, explicitly configure the
localhost-only development settings in the [self-hosting guide](docs/self-hosting.md).
Authentication is always on; the obsolete `APP_TOKEN` no longer grants access.

### 3. Start the stack

```sh
docker compose config --quiet
```

On a fresh installation, [initialize the Temporal database and namespace](docs/temporal-upgrade.md#fresh-compose-installations) before starting the full stack. If you are updating an existing instance, [back up first and check the upgrade notes](docs/self-hosting.md#security-and-data).

```sh
docker compose up -d --build
docker compose ps
```

Open your configured app origin and [claim the initial administrator
account](docs/authentication.md#claim-a-new-or-upgraded-instance) using the local
operator setup-token CLI. The landing page is at
[localhost:8081](http://localhost:8081). Both ports bind to loopback by default.

The first start builds or acquires agent images and prepares tools. The app can
open before agents are ready; check **Settings > System** or follow startup with
`docker compose logs -f docker-broker`.

### 4. Connect a model

Open **Settings > Agents & models > Model providers**. Add a provider and test
it, or sign in with a GitHub account that has Copilot access. Then choose a model
and start a chat. Provider subscriptions, API access and usage charges are separate
from Denkzeug.

To keep large tool schemas out of the model's initial request, open **Settings →
Agents & models → Saved agents**, edit an agent, and choose **Tools & projects →
Tool exposure**. **Searchable** tools are discovered and called on demand via
Codemode; **Direct** tools are ready from the first request. A tool override
wins over its group default, which wins over the agent default. This changes
how allowed tools are loaded, not which tools are allowed. Saved changes apply
to new chats; use **Reapply agent defaults** to update an existing chat.

[Full setup, HTTPS, updates and backups](docs/self-hosting.md) ·
[Configuration template](.env.example)

> **Before making it public:** use HTTPS and a stable `DENKZEUG_PUBLIC_URL`, keep service ports
> private, and treat agent tools as trusted automation. This is actively developed
> self-hosted software, not a hardened multi-tenant service. See the
> [security and storage notes](docs/self-hosting.md#security-and-data).

## Use it from your devices

Every client connects to an **existing server** at its app URL using an individual
account and supported device sign-in. Upgrade old token-only clients; installing
a desktop or phone client does not install the backend.

| Client | Availability |
| --- | --- |
| **Web** | Open your instance in a browser. |
| **Desktop** | macOS Apple silicon/Intel, Windows x64 and Linux x64 installers in [Releases](https://github.com/StromFLIX/denkzeug/releases). Desktop installers are currently unsigned. |
| **Android** | Sideload the release APK from [Releases](https://github.com/StromFLIX/denkzeug/releases). |
| **iOS** | Source builds and unsigned CI archives; installation requires your own Apple signing/provisioning. Not a public installable IPA. |

## Learn more

- [Self-hosting](docs/self-hosting.md): HTTPS, updates, and backups.
- [Accounts](docs/authentication.md): setup, invitations, and recovery.
- [MCP servers](docs/mcp-servers.md): HTTP headers, GitHub toolsets, and stdio environment variables.
- [MCP Apps](docs/mcp-apps.md): interactive results and sandbox setup.
- [Deployment and recovery](docs/README.md): releases, staging, and Temporal maintenance.

## Contributing

Bug reports, reproducible examples and focused pull requests are welcome. Use
[Issues](https://github.com/StromFLIX/denkzeug/issues) for bugs and proposals.
For a change, explain what it does and how you tested it; preserve existing user
data, technical identities and compatibility paths.

[Brand assets](branding/README.md)

---

**Naming:** Public links, new downloads and new installation defaults use Denkzeug.
Existing installations should keep their namespaces, queues, buckets, and volumes.

**Licensing:** Denkzeug is licensed under the [MIT License](LICENSE).
Third-party code, fonts and other bundled assets retain their own licenses.
