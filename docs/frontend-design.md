# Frontend design system

## Direction

Denkzeug is a workspace first. Keep the conversation prominent and put
configuration one deliberate step away. Preserve capabilities; reduce their
competition for attention.

- **Denkzeug identity:** the canonical solid logo, Sora interface type,
  paper/ink surfaces and blue/lilac/amber activity roles connect the website and
  app. Rounded squares echo the tiled field without adding decorative motion to
  working screens. Brand sources and compatibility boundaries live in
  [`branding/README.md`](../branding/README.md).
- **Progressive disclosure:** agents, reasoning, tools and projects live behind
  the composer's configuration control. Session facts, tool catalogs and detailed
  diagnostics expand when needed. An expanded composer remains usable in a short,
  keyboard-sized viewport; its draft and advanced controls can scroll independently.
- **Consistent hierarchy:** shared surfaces, borders, typography and spacing replace
  isolated dark panels. Menus, dialogs, notifications, code and workflow graphs
  follow the selected theme too.
- **Small, meaningful labels:** give controls accessible names, visible keyboard
  focus and contextual help. Do not replace important errors or permissions with
  decorative status indicators.

## Settings contributions

`services/frontend/src/settings-registry.js` defines navigation, grouping, scope,
member visibility, lazy-loaded panes and the search index. Add a category there
rather than editing `SettingsPane.vue`:

```js
// Example contribution; supply a real pane and matching setting IDs.
{
  key: 'example',
  label: 'Example integration',
  icon: 'extension',
  group: 'Build & connect',
  scope: 'Instance',
  load: () => import('./components/settings/ExamplePane.vue'),
  entries: [
    entry('example-endpoint', 'Endpoint', 'Connection address.', 'URL server')
  ]
}
```

Use these patterns consistently:

| Intent | Pattern |
| --- | --- |
| Navigate to another page | A destination in the registry and `SettingsLinkRow` in the index. Use `useSettingsDestination()` in a pane with children. Do not add a parallel tab bar or dropdown. |
| Show the page and its effect | `SettingsPageHeader` for one title, a short description, scope and an optional primary action. Use visible section headings and labelled inputs for the actual settings. |
| Show supporting detail | `SettingsDisclosure` (a native `<details>` with a trailing chevron). Keep primary controls, warnings and errors visible; avoid nested disclosures. |
| Act on an item | `SettingsActionsMenu` with Quasar items for routine actions. Keep a required sign-in or retry visible. |
| Edit and save | `SettingsSaveBar` at the end of the form, using `save-label` and `discard` for explicit writes. Nothing floats over the page. Show the actions only when there is a draft or write in progress; keep failed drafts. Clearly label immediate device preferences and keep separate transactions separate. |

A child is used for work someone might navigate to independently. Group headings
and data controls are not pages. Scope is presented as **Shared workspace**,
**This device**, **Your account** or **Per workflow**. For mixed pages, put scope
next to the affected controls instead of labelling the whole page. Automation
links to each workflow’s real settings rather than duplicating them here.

`/settings` is the searchable index. On desktop the sidebar is that index; do
not repeat it in the content. Multi-page categories list their child pages in
one place: on the category landing page, or in the active sidebar branch while
reading a child, never both. At or below 900 px (1024 px at 150% scaling), show
one screen and a labelled parent control. Keep the mobile workspace dock on the
Settings index only. A focused editor can register its parent using
`useSettingsEditor()`; do not stack two Back controls. Browser history stays
chronological and returning restores the invoking row and scroll. Do not hardcode
theme colors.

Use a registry destination's `anchor` for a legacy view URL, `targets` or
`prefixes` for actual searchable fields, and `queryDestinations` for legacy
query-based routes. The router translates known legacy links, preserving query
state; page heading focus is distinct from an in-page search jump. To reveal a
filtered target, a pane can expose `revealSetting(id)` (see `AppearancePane.vue`).
The shell opens optional details as needed, but must never enable or write a
setting in order to focus it. Opening search keeps drafts in memory; guard a
route change that would actually lose a draft or abandon an in-flight write.

**Ctrl/Command + ,** opens the index. **/** or **Search settings** opens the
existing workspace search in Settings scope. The global search continues to open
at **All**.

**Run & manage → Usage** keeps token types next to the reported total. One
**Group by** control applies to both the range composition and the daily stacks;
keep series colors in sync between them. The detail table and CSV have their own
breakdown, with workflows drilling into runs. Members see only their own usage.
On mobile, collapse filters and offer a day picker so visitors can inspect a day
without hitting a narrow bar. See [Usage](usage.md) for accounting and the API contract.

## Workspace navigation

Desktop puts Chats, Workflows, and Settings in a top bar with centered workspace
search and a persistent New chat action. The resizable list sits below, with
agent selection inside its chat header. To hide the desktop list, use **Collapse
sidebar** under **Settings → Workspace**; click **Chats** or **Workflows** to
reopen it. On mobile, Settings, Chats, and Workflows live in an inset floating
dock on list screens; New chat floats above it on the Chats list. Keep the
controls neutral and use the shared mobile offsets for scroll clearance so the
last row can move above the controls. Full-screen details keep their Back button.

The chat header keeps the agent picker on one row until **+N** is opened. Extra
agents wrap below it, with vertical scrolling for long lists. The default order
uses the account's accepted messages over the last seven days, with alphabetical
ties. **Settings → Workspace → Chat list** can switch to alphabetical order.

## Device preferences

`preferences-schema.js` describes workspace controls, their defaults and allowed
values. The Workspace form and its search contributions are generated from this
schema. Consume the corresponding value from `preferences.js` in the relevant
component to implement its behavior.

Preferences are stored under `nautionette.preferences.v1` in local storage and
synchronized between tabs on the same origin. Legacy sidebar width, grouping and
activity-window preferences are carried forward. Invalid data falls back to
validated defaults. Storage failures keep the current session usable and display
an explicit warning instead of claiming the change was saved.

Device preferences never update instance settings. Resetting the workspace does
not reset the selected theme. There is no cross-device account synchronization.

### Chat rows, grouping and order

Chat rows are a single line: title, a compact filled-square status/tree control,
and last completed activity time. Standalone chats have a plain filled square;
chats with delegated descendants have contrasting lines inside the same square
and a muted upper-right count badge. Every square occupies the same fixed-width
slot, including standalone chats. The badge is positioned within that slot, not
inline, so a count never displaces the square or title. Counts above 99 display
**99+**; the accessible button name and tooltip retain the exact total. Only the
square pulses, not the badge. The lined square/badge is a separate expand/collapse
button, not a second row or a link to the conversation. Expanded families retain
their hierarchy rails. Activity and unread descendants roll up to their ancestors.

Active responses pulse the square's fill over 1.8 seconds, between a strong
agent color (mixed toward the theme's text for contrast) and a subdued fill.
Inactive, read squares stay filled in a muted neutral color, never an empty
checkbox outline. Unread adds a steady ring in the session color around the
filled square and uses 600-weight titles rather than relying on a subtle weight
change alone. Idle unread squares also use the session color. The fill pulses
without animating opacity, so the unread ring and count badge never fade. Activity
and unread remain independent and both are included in the link's accessible
description. Global/system reduced motion and **Chat list animation** off retain
the strong active color and the unread ring without animation.

Metadata uses a compact 1.75rem status slot, 4px gap and a 7.5ch time/options slot
on desktop, reclaiming title space while keeping squares aligned. Timestamps use
tabular numerals and end alignment. Long localized timestamps truncate within
that slot, with the full timestamp available in the tooltip. On mouse hover,
keyboard focus, or while the menu is open, options replace time without moving
the title or square.
Touch keeps options visible and provides 44px action targets; the full last-activity
time remains on the options tooltip. The conversation link covers the whole row
behind the separate controls, without nesting buttons inside a link. Avatars,
latest-message previews and the separate **In progress** badge are not shown in
the chat list. Workflow and run rows retain their existing layouts.

Change grouping in **Settings → Workspace → Chat list → Group chats by**.
The default is **Date**. Date groups use the last completed activity's
local calendar date, with absolute date labels that remain valid across midnight.
Activity groups have a fixed priority: **Active**, **Unread**,
then **Inactive**; a chat moves between these groups only when its state changes.
Multi-project chats appear once in each project, with **No project** last. Project
groups sort by their newest completed activity, independently of activity filtering.
Grouping persists on this device and synchronizes between tabs. Retired grouping
values fall back to **Date**, also the reset default.

Rows sort by `last_activity_at`, newest first, with an ID tie-breaker. This clock
advances when a human message is accepted (including queued messages), when the full
agent turn finishes (including stopped/failed outcomes), or when a saved workflow
reply arrives. Streaming prose, tool calls, intermediate saved steering segments,
metadata and read-state changes never advance it. The row's timestamp and date group
use the same clock, so a completed activity can move the chat to the top and into a
new date group together. Retries of an accepted message or finished turn do not bump it.

New empty chats initialize this clock to creation time; existing chats are backfilled
from saved user/assistant messages, not live progress clocks. Older cached records
fall back only to `created_at`; missing timestamps sort last. Revealing older chats
merges them into this same order rather than appending a second list. The obsolete
`chatOrderBy` preference remains ignored. Activity-window filtering still uses all
activity (`updated_at`) and retains running chats and unread replies.

### Chat list activity and selection

The activity window is set in **Settings → Workspace → Chat list** and defaults
to **All time**. It always includes unread replies and running chats.
By default, **Keep selected chat visible** also retains the
open chat, even after it is read and regardless of its activity timestamp.
**Chat visibility grace period** keeps each recently left chat in the list for
60 seconds by default; returning to it cancels that expiry, and leaving again
starts a fresh period. Set the duration to 0 for selected-only retention, or turn
off the switch to restore filtering solely by activity, running and unread state.
Both controls are in **Settings → Workspace → Chat list**, saved per device and
restored to their defaults by **Reset workspace**.

Retention only bypasses the activity window: grouping and completed-activity order
still apply. Workspace search is independent of the list and activity window.
The app shell owns transient, per-tab selection history so moving
to Settings (which unmounts the sidebar), another section or the mobile chat list
counts as leaving the chat without losing or restarting the timer. Reloading
clears that transient history, but an open chat is immediately retained again.
Viewing never changes a chat's activity timestamp or marks it unread to keep it
visible. Expiry updates the list automatically without a server event.

### Interface size

The default is **125%** on desktop, mobile web and native WebViews. Workspace's
**Interface size** control offers 100%, 110%, 125% and 150%, saved per device.
Missing values in existing preferences adopt 125%; explicit choices are retained.
Browser zoom remains independent and pinch zoom is not disabled.

Use `rem` for typography and shared control sizes (16px at 100% is `1rem`).
`startPreferences()` sets the root font percentage before mounting; `tokens.css`
has the same 125% first-paint fallback. Theme sizes remain numeric pixels at 100%
in storage and exports, but `cssTokens()` emits relative lengths, preserving old
themes while scaling text, spacing and controls together. Keep viewport sizes,
safe-area/keyboard insets, breakpoints, borders and pointer coordinates in CSS
pixels. Sidebar width remains the explicitly chosen pixel width. Graph layout
scales its node bounds and spacing alongside typography to avoid clipping labels.
Do not use CSS `zoom`, transforms or a changed viewport scale: those can break
menu positioning and keyboard geometry.

## Global defaults and agent configurations

Instance configuration follows **global defaults → agent overrides → chat changes**.
`agent-config.js` owns the browser-side resolution, copying, comparison and labels;
`AgentConfigFields.vue` shares controls between General settings and the agent editor.
Adding a configurable field requires matching backend validation/defaults and extending
`CONFIG_FIELDS`, the shared control, settings search and both API/browser tests.

Never infer inheritance from a falsy value: an omitted agent key inherits, while
`tools: null` explicitly allows all MCP tools, `tools: []` allows none, and
`reasoning_effort: null` requests automatic effort for a tier, or provider default
for a fixed model. An explicit tool list stays pinned, including unavailable
names and lists matching the whole current catalog. Changing models resets effort
unless another effort is chosen at the same time. Save a tier and its chosen effort
in one update, even if the effort matches the one on the previous model. Merely
loading defaults must not reset effort.

`AgentProfiles.vue` manages presets, not container images. Existing agent sets remain
under **Container environments**. `AgentPicker.vue` applies a whole preset explicitly;
individual composer controls customize the chat, not the saved agent. Existing chats
read their server snapshots and never automatically adopt profile edits. Send waits
for pending chat configuration PATCHes before accepting a message.

The device preference `newChatSettings` chooses **Always use last settings** (default)
or **Always use defaults** for both welcome drafts and sidebar **New chat**.
`new-chat-settings.js` persists a whitelisted configuration snapshot per backend,
including null/empty selections and pinned extension revision IDs, never chat content.
Explicit welcome choices, successful chat configuration saves,
chat creation and sends update this snapshot; simply viewing history does not.
A removed agent loses its reference but retains its explicit configuration restrictions.

With no snapshot or in defaults mode, welcome drafts follow asynchronously loaded
defaults until the user overrides a field or selects an agent. With last settings,
the draft starts from a fixed copy. Both preserve typed text and deliberate selections
during catalog refresh. The first send waits for successful discovery rather than
guessing defaults. Successful settings/profile writes update the local catalog
immediately, even if subsequent discovery fails; older responses cannot undo the save.
Sidebar **New chat** opens and focuses a local `/chats/new` composer immediately,
then posts remembered settings or an empty body for backend defaults in the background.
Typing and attachments stay available during discovery and creation; Send and
server-dependent configuration controls wait for a real chat ID. A failed creation
shows a retry without discarding the draft. Success replaces the temporary URL while
keeping the same editor, selection, focus and attachments. Late responses never navigate
away from another view. Both creation entry points populate the local list/cache from
the POST response instead of waiting for a list refresh.

Composer disclosure is component-local and starts closed. The thread composer is
keyed by the editing session so navigation cannot carry an expanded panel into another
chat, while the temporary-to-created transition preserves the current editor.
The obsolete `composerExpanded` workspace preference is ignored during migration.
See [Agent configuration](agent-configuration.md) for the API and deployment contract.

## Themes

`themes.js` is the browser-independent schema for six presets. New installations
start with Denkzeug; existing valid theme, skin and font choices are retained:

| Theme | Mode | Palette |
| --- | --- | --- |
| Denkzeug | Light | Paper, ink and soft activity colors (default) |
| Denkzeug night | Dark | The same hierarchy with readable dark surfaces |
| Orbit | Dark | Graphite and mint |
| Nebula | Dark | Midnight and iris |
| Daylight | Light | Porcelain and cobalt |
| Sand | Light | Limestone and copper |

`THEME_TOKENS` drives the advanced editor, settings search, validation and theme
transfer. It includes surfaces, text, semantic colors, syntax highlighting,
workflow nodes, fonts, corner radii, widths and spacing. Related colors derive from
the selected surfaces and accent unless explicitly overridden. Customizations are
kept separately for each preset.

To add a token:

1. Declare its key, label, group, type and bounds/default in `THEME_TOKENS`.
2. Supply a value for each preset or derive it in `resolveTheme`.
3. Add its Denkzeug first-paint fallback to `styles/tokens.css`.
4. Consume its CSS variable in the component; avoid literal theme colors.
5. Extend the theme tests for any new derivation or contrast pairing.

`startPreferences()` applies variables and Quasar's light/dark and semantic colors
before mounting the app. Use the shared surface overrides in `styles/base.css` for
portaled menus and dialogs. Keep syntax styling in `styles/code.css`.

Legacy version-1 theme exports contain only a version, preset ID and token
overrides. These imports remain limited to 64 KB: six/eight-digit hex colors,
bounded numbers and local font-family names. They cannot inject CSS declarations.
Low text or button contrast produces a warning without preventing intentional
customization. Theme reset has an Undo action.

Version-2 **skin packs** add named, portable designs with AST-validated CSS,
responsive layouts and bundled raster artwork/WOFF2 fonts. `skins.js` owns the
schema, CSS validation/scoping and library limits; `SkinLibrary.vue` provides
install/switch/download/remove, with sandboxed previews in `SkinPreview.vue`.
Preferences keep `skins`, the selected `skin` id, its base `theme`, and independent
`overrides["skin:<id>"]` tweaks. Switching off removes the whole stylesheet. Packs
never load remote assets or execute scripts, but CSS can obscure controls: startup
`?safe-appearance=1` and **Ctrl/Command + Alt + 0** restore Denkzeug without deleting
the library. See [Custom skin packs](skin-packs.md) for the authoring contract,
`data-skin-part` hooks, examples, limits and recovery details.

System reduced-motion preferences are always respected. **Workspace → Animations**
retains the overall **Motion** control and provides three independent, default-on
switches: **Chat list animation** (the active chat's pulsing tile), **Message window
animation** (the composer's running border light), and **Tool-call indicator
animation** (the tiny rounded square to the left of the tool-call summary and the
right-hand dots on individual running tool rows). Turning one
off keeps its static status cue without affecting the other animations. The
tile's light travels around its fixed outline on the latest group while the
response is live, including model work between tools. Earlier completed groups
retain a quiet static outline; an earlier group only stays animated if it still
has genuinely pending tools. The center dot only indicates tool execution.
Historical groups never animate.
Global or system reduced motion overrides all three switches without clearing
their saved choices. Like other workspace preferences, choices persist per device,
synchronize between tabs, and return to enabled on **Reset workspace**.

Expanded tool groups show a small response-wide (not per-group) timing line:
**Tools · Thinking · Reply · Model wait · Tool input · Other**, omitting
unmeasured/empty phases. The backend measures elapsed phases with a monotonic
clock; parallel tools count once, with tool execution prioritized over overlapping
model activity. Thinking only counts reported reasoning. Model wait starts at Pi's
`turn_start`, before the provider emits its first byte, and includes request
preparation, provider waiting and unreported model work (possibly hidden reasoning).
Tool input measures `toolcall_start` through `toolcall_end`: generating arguments,
including large file contents, is not tool execution. Between content blocks the
clock returns to Model wait; assistant message completion ends that request.
Other includes container/setup overhead, retries, compaction and unclassified time.
Older recordings/agents keep their original Other measurements; there is not
enough historical information to redistribute them safely. This requires both the
updated agent image (phase events) and backend/frontend (new buckets).
Each completed tool row also shows its own duration, including failed calls.
The dots disappear as soon as the corresponding tool completes or is interrupted,
even when the response is still live. Timings persist through reloads and steering
boundaries; restart recovery keeps only the last measured checkpoint, labeled
**Recorded**, without counting downtime. Historical messages without measurements
show no invented durations. Live totals tick only while the group is expanded.

## Verification

From `services/frontend`, after installing the frontend and workspace Python
dependencies and Playwright's Chromium browser:

```sh
npm test
npm run test:e2e -- --workers=1
npm run build
```

Run the browser suite and build sequentially in memory-constrained containers.
Browser coverage uses mocked APIs, including both mouse/keyboard and emulated
touch layouts. It checks all presets, persistence, invalid imports, scoped resets,
search/deep links, collapsed controls, narrow screens and keyboard-sized viewports.
`interface-size.spec.js` checks the 125% default, live sizing/persistence/reset,
menu/dialog bounds, and 150% touch controls with the on-screen keyboard.
`agent-profiles.spec.js` also covers inheritance, default-agent selection, explicit
empty/pinned tools, atomic switches, delayed/failed discovery and failed saves.
Existing chat, attachment, project, scheduling and graph regressions remain in the
suite. No live workflows are started by these tests.
