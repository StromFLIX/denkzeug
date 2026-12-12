# Denkzeug brand assets

Edit `brand.json`, `logo.svg`, or the canonical exports in `native/`, not the
copies in services. After a logo change, re-export the padded opaque iOS icon,
the transparent desktop icon (~90% occupancy), and the Android adaptive and legacy
variants; update `native/source.sha256` to the canonical logo hash. Run
`python scripts/sync_brand.py` and commit the generated copies. Preserve installed
app IDs, existing storage identities, and URL compatibility when changing branding.
