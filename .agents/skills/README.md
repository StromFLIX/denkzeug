# Repository skills

These skills are available for coding agents working in this repository. Compatible
agents discover `.agents/skills/` automatically. In Pi, use `/skill:<name>` to
load one explicitly (for example, `/skill:ship-main` or `/skill:emil-design-eng`). They are not application runtime dependencies.

## First-party repository skills

- `ship-main`: Run local pre-push checks (`ruff`, `ty`, lock/sync checks, targeted `pytest`) and silently watch GitHub CI + Staging Deploy via `scripts/ship_and_watch.py` without LLM polling loops.

## Vendored sources

| Skills | Upstream | Pinned revision | License |
| --- | --- | --- | --- |
| `frontend-design` | [anthropics/skills](https://github.com/anthropics/skills) | `2c5958ecac7cee2b583967a2c4981d0f4a75c579` | Apache 2.0; see its `LICENSE.txt` |
| All 18 Emil Kowalski skills listed below | [emilkowalski/skills](https://github.com/emilkowalski/skills) (formerly `emilkowalski/skill`) | `5206a950b715e0cabe7043ea0b2304332b91494e` | MIT; `LICENSE` copied into each skill |

Emil Kowalski's collection includes:

- `animate`
- `animate-expo`
- `animation-performance`
- `animation-vocabulary`
- `apple-design`
- `ask-sonner`
- `break-ui`
- `choreograph`
- `emil-design-eng`
- `find-animation-opportunities`
- `gestures`
- `improve-animations`
- `mobile-native`
- `pick-ui-library`
- `prototype`
- `remove-animations`
- `review-animations`
- `write-swift`

## Supporting files and updates

Upstream skill files are unchanged. Each skill's complete directory is included,
not just `SKILL.md`, so relative references and scripts work.

## Optional Taste Skill library

Install [Taste Skill](https://github.com/Leonxlnx/taste-skill) only in the maintainer’s
local agent skill directory, not in the product checkout. To reproduce the previous
bundle, check out `f6b76575f949707b4e3c37cd86cb44b0b98643e8` and copy the complete
`skills/taste-skill` directory as `design-taste-frontend`, with the upstream MIT
license. In Pi, the user skill directory is `~/.pi/agent/skills/`. The tools need
Node 22+ and a Chromium-based browser; follow the upstream verification steps.

To update, copy the complete skill directories from a pinned upstream revision,
retain the corresponding licenses, update the revision above, and verify that
all skill names are unique and supporting files still match upstream. Keep
changes to vendored content separate from local integration documentation.
