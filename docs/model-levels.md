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

Within the selected integration, eligible models are ordered by estimated cost
per 100 requests ascending, then intelligence descending, then stable model ID.
The cheapest remaining eligible model is on that remaining set's Pareto
frontier. If it fails, the next price is tried in the same live session. Prices
never determine level membership. Expensive weak models cannot qualify for a
higher minimum.

Providers with no model reaching a minimum show a disabled level, which is
omitted from model pickers. There is no provider-specific clustering or scaling
of intelligence scores. Model identity mapping follows the existing reference
mapping; ambiguous or unmapped models are excluded from automatic levels.

## Reasoning effort

Choose a tier, then choose Automatic or a reasoning effort advertised by its
primary model’s route, such as Medium, High, or Max. Both choices are saved
together. You can also change the effort later from the separate Reasoning
picker. Fixed models still use provider defaults unless explicitly overridden.

Automatic uses the OpenRouter benchmark effort when it’s known for the exact
reference model, version and score, and the serving route advertises it.
Otherwise the picker offers Provider default instead. A manual effort does not
change which models qualify for a tier, and the published score may not match
the performance of that model at a different effort.

This does not change model eligibility, cost order, or how same-provider
fallback and sticky retries work. The automatic benchmark effort belongs to
the primary and is not carried over to a fallback. Prices are model-level
estimates, not measurements at the selected reasoning effort.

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
