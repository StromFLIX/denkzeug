# Focused settings and reliable editing

Settings keep their existing category URLs and permission boundaries. The clearer layouts use the current theme tokens, including custom skins, rather than a separate design system.

## Agents and models

`/settings/agents` lists Saved agents, Model providers and Runtime environments. Each is a destination with a direct URL; provider configuration is not mounted until needed. Editing an agent focuses the content area on:

- Identity and additional instructions
- Model and reasoning
- External tools and writable projects
- Delegation and private memory
- Container environment and extensions

The editor's section links jump to visible form groups without switching pages or losing the in-memory draft. Review changes distinguishes an inherited value from an explicit override, including null and empty tool selections. Actions sit at the end of the form, not over the content. They appear when there is a draft; the header’s Unsaved changes shortcut takes you to them. Leaving with a draft asks before discarding it. Drafts and secrets are never saved to browser storage by these forms.

Model, instructions and tool/project configuration apply to new chats. Allowed-subagent changes affect the next delegation, including existing chats. Dreaming has a separate save boundary and schedule. The agent editor protects unsaved memory as well as agent configuration.

## Chat defaults

`/settings/general` is labelled **Chat defaults**. Shared defaults and the device's **use last chat settings / use configured defaults** preference are visibly separate. Changing the device preference does not save workspace settings. The starting-configuration preview identifies remembered settings and unsaved shared previews rather than presenting draft values as already active.

Saving sends only changed shared fields, avoiding unrelated overwrites. Restore defaults changes the draft; Save changes applies it. Delegation limits remain available through `#subagent-limits`, with their immediate/new-tree effects explained.

## Accounts and devices

`/settings/account` shows the account summary and links to Profile, Password and Devices & sessions. Sign out and native workspace switching live with the account summary. Existing `#account-profile`, `#account-password` and `#account-sessions` links remain valid. Device labels are best-effort parsing of the already-stored user agent, not hardware identification, capability detection or a security signal. Original strings and exact dates remain under Details.

Sign out other devices uses the existing authorized logout endpoint with the additive body option `{"other_devices": true}`. It revokes only this account's other sessions; the current session, cookies and native refresh vault remain intact. Normal and all-device logout retain their existing behavior.

## Connections and management

Model and tool connections distinguish initial loading, verified empty results, failed checks and cached results. Failures remain inline with a retry; tool count or stored credentials alone are not proof of working access. Check timestamps describe checks on the current page, not a fabricated server audit history. Mutations are not automatically retried. Successful writes become visible before optional catalogue discovery finishes.

Projects lead with repositories. GitHub connections/mention access and worktree retention are separate views. Storage separates usage, limits/retention, stored revisions and maintenance. Permission and permanent-cleanup drafts remain mounted across subviews and are guarded on category exits. Existing destructive-operation previews and snapshot checks are unchanged.

Activity uses readable resource/outcome summaries and date/time context, preserving raw JSON and live arrivals during a late list refresh. Automation no longer calls a pending or failed workflow list an empty workspace.

## Navigation and loading

Search and legacy hashes resolve the correct destination before focusing a real field. Mobile shows a searchable Settings index, visible category destinations and a labelled parent button. The workspace dock stays on the index and gives the space back to the form inside Settings. On desktop the sidebar is the category index, and child links are shown in the rail only while reading a child page. Search and destination changes participate in normal Back history; in-page jumps and category returns restore meaningful focus. Read [Settings contributions](frontend-design.md#settings-contributions) for shared component and disclosure rules. Chunk loading has explicit loading/error fallback UI. Core read-only discovery requests have bounded deadlines. Startup refreshes are deduplicated, retain successfully loaded sections and isolate stale responses after account changes.

## Regression coverage

- `settings-edit.test.js`: stable comparisons, inheritance and editor anchor mapping
- `settings-clarity.spec.js`: focused editing, draft exit, persistent actions, default precedence and startup deduplication
- `account-devices.test.js`, `account-devices.spec.js`, `test_account_devices.py`: browser labels, subviews and account-scoped session revocation
- `connection-management.spec.js`: loading/failure/cached states, guarded secrets and authoritative writes
- `management-activity.spec.js`, Projects and Storage browser suites: local retries, late live events, draft protection and reviewed deletion
- Existing agent, dream, extension, OAuth, account privacy, settings search and theme suites remain in use.
