# Repository skills

[`ship-main`](ship-main/SKILL.md) is the only skill bundled with this repository.
It runs local pre-push checks and watches GitHub CI and the staging deployment
via `scripts/ship_and_watch.py`.

Compatible agents discover `.agents/skills/` automatically. In Pi, use
`/skill:ship-main` to load it explicitly.
