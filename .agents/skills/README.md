# Repository skills

Compatible agents discover `.agents/skills/` automatically. In Pi, use
`/skill:<name>` to load a skill explicitly.

- [`ship-main`](ship-main/SKILL.md) runs local pre-push checks and watches GitHub
  CI and the staging deployment via `scripts/ship_and_watch.py`.
- [`impeccable`](impeccable/SKILL.md) is the only frontend skill. The shared skill
  is vendored from [pbakaus/impeccable `skill-v4.13.11`](https://github.com/pbakaus/impeccable/tree/d1820ca390ed5b71e9368bedfff946e2848848dd/.agents/skills/impeccable)
  under [Apache 2.0](impeccable/LICENSE). No hooks or plugins are installed. Its
  launcher downloads and verifies the pinned engine on first use.
