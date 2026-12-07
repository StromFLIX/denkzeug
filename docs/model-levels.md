# Intelligence levels

Settings → Model tiers provides four editable intelligence minimums and names.
The initial labels are **Basic**, **General**, **Smart** and **Genius**, with
minimum Artificial Analysis Intelligence Index scores of **0, 20, 40 and 55**.
These are editable starting points, not benchmark-certified quality classes.

## Selection

A level means **score ≥ minimum**, not a closed score band. A score of 60
qualifies for all four initial levels. Dot color shows the highest minimum a
model meets; provider summaries count qualifying models, so counts overlap.
Models below the lowest configured minimum remain visible as unclassified
reference points but are not eligible for automatic level selection.

Without a connected benchmark key, tiers use the OpenRouter estimates described
below to rank qualifying models by cost per 100 requests. With benchmark routing
on, tiers rank supported model–effort pairs by cost per 100 benchmark tasks.
Both break cost ties by higher intelligence, then stable IDs. On fallback,
Denkzeug tries the next qualifying model on the same provider, not a second
reasoning effort on a route that just failed.

Providers with no model reaching a minimum show a disabled level, which is
omitted from model pickers. There is no provider-specific clustering or scaling
of intelligence scores. Model identity mapping follows the existing reference
mapping; ambiguous or unmapped models are excluded from automatic levels.

## Reasoning effort

Choose just a tier. With benchmark routing on, the primary and each fallback
run at their own benchmarked effort. Previously saved effort overrides do not
apply to these runs. With benchmark routing off, the existing OpenRouter
selection and saved settings still apply. Pick a specific model to set its
reasoning effort yourself.

## Connect Artificial Analysis

In **Settings → Model tiers → Overview**, paste an [Artificial Analysis Data API
key](https://artificialanalysis.ai/data-api#access) and choose **Enable routing**.
The Free API is for internal use with attribution; use a license that covers
any external use. The key stays encrypted in the backend data volume. Back up
that volume, including `tier-benchmarks.key`, to retain the connection.

Denkzeug enables routing only after fetching every page of the official Free API
and finding a qualifying model and effort that a connected provider advertises.
The chart uses the returned Intelligence Index version and **USD per 100
benchmark tasks**, not the price of Denkzeug requests or provider bills. Points
without a confirmed effort or route are reference only. The matcher uses
OpenRouter's published ranking and catalog for exact model identity, not for
Artificial Analysis costs. A provider with no compatible pair at a given score
floor doesn't offer that tier in benchmark mode.

Use **Replace key** to switch credentials after validation or **Disconnect** to
remove the key and restore OpenRouter routing. Refreshes run daily and keep the
last complete snapshot if the source is unavailable. The admin-session-only
`PUT /api/model-tiers/benchmark` takes `{api_key: ...}`; `DELETE` disconnects.
Neither the response nor subsequent reads return the key.

## Configuration and compatibility

`GET /api/model-tiers` includes `levels` (key, name, min_score) and current
provider eligibility. `PUT /api/model-tiers/settings` accepts `{levels: [...]}`.
There must be exactly four distinct names (1–32 characters), stable keys in
order, and strictly increasing finite minimums between 0 and 100. Settings are
instance-wide and require integration-management authorization to change.
Invalid edits are rejected before any setting is saved.

The first stable key remains `cheap` for existing agent compatibility, but its
default visible name is Basic. Selections such as `tier:copilot:smart` survive
renames. Existing snapshots are interpreted with the current minimums on read,
without another catalog download; daily updates do not overwrite user names or
minimums. New turns resolve the latest settings; active turns retain their
pinned model and fallback chain.

## Daily prices and safety

OpenRouter scores, list rates and request-level token telemetry refresh every
24 hours. Estimated cost per 100 requests combines reported workspace prompt and
cache-token volumes over the last 30 days with each model's observed OpenRouter
output and reasoning tokens per 100 requests directly, with no scaling or
clamping. Verbose reasoning models therefore pay for their full output volume
instead of appearing artificially cheap on per-token rates alone. When workspace
usage is empty, OpenRouter's median prompt/cache profile is paired with each
model's observed output tokens per 100 requests; if per-model token telemetry is
unavailable, OpenRouter's published cost per 100 requests (or the 90% input /
10% output list-rate mix) is used. Missing cache prices use the input rate.
These are OpenRouter reference costs, not bills from another provider or
subscription.

Fallback is bounded, remains on the same provider, and does not replay tools or
restart the task. Authentication, billing, safety and invalid-request failures
stop rather than bypassing restrictions. Queued or active turns preserve their
saved execution state. Daily updates and saved breakpoint changes invalidate
model pickers; an open page updates without discarding an unsaved settings draft.

## Interface

The scatter plot has horizontal minimum lines and theme-derived colors, not
k-means envelopes or centroids. Provider rows show four compact level tiles;
model lists and exact fallback prices appear only when a tile is expanded.
Methodology and edits are separate collapsible sections. Model pickers group
level buttons by serving provider. Fixed model selection remains available.
