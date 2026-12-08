"""Run inside a throwaway subprocess: import a workflow file and see if it registers.

Prints one JSON object on stdout. Never trusted with anything: no network, its
own process, and it dies with the check.
"""

from __future__ import annotations

import json
import runpy
import sys
import uuid
from pathlib import Path


def main() -> int:
    if len(sys.argv) != 5:
        print(json.dumps({"ok": False, "errors": ["checker: expected entry, name, mode and loader path"]}))
        return 2
    path, name, mode, loader = sys.argv[1:]
    errors: list[str] = []
    info: dict[str, object] = {}

    try:
        from temporalio import workflow  # noqa: F401
    except Exception as exc:  # noqa: BLE001
        print(json.dumps({"ok": False, "errors": [f"temporalio unavailable: {exc}"]}))
        return 1

    module_name = f"workflow_check_{uuid.uuid4().hex[:8]}"
    bundled = mode == "bundle"
    entry = Path(path)
    try:
        files = (
            {
                p.relative_to(entry.parent).as_posix(): p.read_text(encoding="utf-8")
                for p in entry.parent.rglob("*.py")
                if p != entry
            }
            if bundled
            else {}
        )
        # uv resolves declared dependencies in another environment. Load the
        # bundled first-party import helper from its local installed path.
        helpers = runpy.run_path(loader)
        module = helpers["import_entry"](module_name, entry, entry.read_text(encoding="utf-8"), files=files)
        if bundled:
            helpers["registered_activities"](module, name)
    except Exception as exc:  # noqa: BLE001 - any import error is a validation error
        print(json.dumps({"ok": False, "errors": [f"import failed: {type(exc).__name__}: {exc}"]}))
        return 1

    defined: list[str] = []
    for attribute in vars(module).values():
        if not isinstance(attribute, type):
            continue
        definition = getattr(attribute, "__temporal_workflow_definition", None)
        if definition is not None:
            defined.append(getattr(definition, "name", None) or attribute.__name__)

    if not defined:
        errors.append("no class decorated with @workflow.defn found")
    elif name not in defined or (bundled and defined != [name]):
        errors.append(f"@workflow.defn name mismatch: file registers {defined}, expected '{name}'")
    info["registers"] = defined

    manifest = getattr(module, "MANIFEST", None)
    if not isinstance(manifest, dict):
        errors.append("MANIFEST is missing or not a dict at runtime")
    elif manifest.get("name") != name:
        errors.append(f"MANIFEST['name'] is {manifest.get('name')!r}, expected {name!r}")

    print(json.dumps({"ok": not errors, "errors": errors, "info": info}))
    return 0 if not errors else 1


if __name__ == "__main__":
    raise SystemExit(main())
