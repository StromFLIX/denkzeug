"""The check chain every write goes through, in order.

1. tool arguments against the tool schema  (done by the caller / MCP layer)
2. manifest against the workflow schema
3. the file parses, imports in a throwaway subprocess and registers with Temporal
4. a diff for a human

Extensible by design: a new rule is a new step in `run_checks`.
"""

from __future__ import annotations

import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

from nautionette import workflow_bundle
from nautionette.manifest import normalise_manifest, validate_manifest
from nautionette.source import (
    SourceError,
    find_workflow_classes,
    parse_dependencies,
    parse_manifest,
)
from nautionette.workflow_bundle import materialize_helpers, validate_files
from nautionette.workspace_definition import read_workspace

CHECKER = str(Path(__file__).with_name("checker.py"))
IMPORT_TIMEOUT_SECONDS = 120


def run_checks(name: str, code: str, files: object = None) -> dict[str, Any]:
    errors: list[str] = []
    warnings: list[str] = []
    manifest: dict[str, Any] | None = None
    steps: list[dict[str, Any]] = []

    def step(label: str, ok: bool, detail: str = "") -> None:
        steps.append({"step": label, "ok": ok, "detail": detail})

    if not code.strip():
        return {
            "valid": False,
            "errors": ["file is empty"],
            "warnings": [],
            "manifest": None,
            "steps": [{"step": "source", "ok": False, "detail": "file is empty"}],
        }
    try:
        helpers = validate_files(code, files)
        for path, source in helpers.items():
            compile(source, path, "exec", dont_inherit=True)
    except (ValueError, SyntaxError) as exc:
        return {
            "valid": False,
            "errors": [str(exc)],
            "warnings": [],
            "manifest": None,
            "steps": [{"step": "source", "ok": False, "detail": str(exc)}],
        }

    # 2. manifest
    try:
        manifest = parse_manifest(code)
        problems = validate_manifest(manifest)
        if not problems:
            try:
                read_workspace(code, manifest["inputs"].get("properties", {}))
            except (ValueError, TypeError) as exc:
                problems.append(f"Workspace definition: {exc}")
        if manifest.get("name") != name:
            problems.append(f"MANIFEST['name'] is {manifest.get('name')!r}, expected {name!r}")
        errors.extend(problems)
        step("manifest", not problems, "; ".join(problems))
        manifest = normalise_manifest(manifest)
    except SourceError as exc:
        errors.append(str(exc))
        step("manifest", False, str(exc))
        return {
            "valid": False,
            "errors": errors,
            "warnings": warnings,
            "manifest": None,
            "steps": steps,
        }

    # 3a. a workflow class exists (cheap check before spending a subprocess)
    classes = find_workflow_classes(code)
    if not classes:
        errors.append("no class decorated with @workflow.defn found")
    step("workflow_class", bool(classes), ", ".join(classes))

    # 3b. anything the file declares in its PEP 723 header must resolve
    dependencies: list[str] = []
    try:
        dependencies = parse_dependencies(code)
        step("dependencies", True, ", ".join(dependencies) or "none declared")
    except SourceError as exc:
        errors.append(str(exc))
        step("dependencies", False, str(exc))

    # 3c. it actually imports and registers, with those dependencies present
    import_result = _import_check(name, code, dependencies, helpers)
    errors.extend(import_result["errors"])
    step("import", import_result["ok"], "; ".join(import_result["errors"]) or "imports cleanly")

    if "agent_call" not in code and "execute_activity" not in code:
        warnings.append("workflow calls no activities; it will do nothing on its own")
    warnings.extend(_determinism_notes(code))

    return {
        "valid": not errors,
        "errors": list(dict.fromkeys(errors)),
        "warnings": warnings,
        "manifest": manifest,
        "classes": classes,
        "dependencies": dependencies,
        "steps": steps,
    }


def _determinism_notes(code: str) -> list[str]:
    """A workflow is worth more the less of it depends on a model."""
    notes: list[str] = []
    agent_calls = code.count('"agent_call"') + code.count("'agent_call'")
    if not agent_calls:
        return notes
    deterministic = any(
        name in code
        for name in ('"http_fetch"', "'http_fetch'", '"mcp_call"', "'mcp_call'", '"read_artifact"')
    )
    if not deterministic:
        notes.append(
            "every step is an agent_call: check whether http_fetch, mcp_call or plain "
            "Python could do the same thing the same way every time"
        )
    if agent_calls > 2:
        notes.append(f"{agent_calls} agent calls in one workflow; each one is a chance to drift")
    if '"output_schema"' not in code and "'output_schema'" not in code:
        notes.append("agent_call without output_schema returns prose you then have to parse")
    return notes


def _import_check(name: str, code: str, dependencies: list[str], files: dict[str, str]) -> dict[str, Any]:
    with tempfile.TemporaryDirectory(prefix="wfcheck-") as tmp:
        path = Path(tmp) / ("workflow.py" if files else f"{name}.py")
        path.write_text(code, encoding="utf-8")
        materialize_helpers(Path(tmp), files)
        mode = "bundle" if files else "single"
        # Declared packages are resolved by uv into a throwaway environment; without
        # any, the checker runs in this interpreter and never touches the network.
        if dependencies:
            uv = shutil.which("uv")
            if not uv:
                return {"ok": False, "errors": ["uv is not available to resolve dependencies"]}
            argv = [uv, "run", "--quiet", "--with", "temporalio"]
            for spec in dependencies:
                argv += ["--with", spec]
            argv += ["python"]
        else:
            argv = [sys.executable]
        argv += [CHECKER, str(path), name, mode, str(workflow_bundle.__file__)]
        try:
            completed = subprocess.run(  # noqa: S603 - resolved binary, fixed argv, no shell
                argv,
                capture_output=True,
                text=True,
                timeout=IMPORT_TIMEOUT_SECONDS,
                cwd=tmp,
            )
        except subprocess.TimeoutExpired:
            return {"ok": False, "errors": [f"import did not finish in {IMPORT_TIMEOUT_SECONDS}s"]}

        stdout = (completed.stdout or "").strip().splitlines()
        if stdout:
            import json

            try:
                payload = json.loads(stdout[-1])
                return {"ok": bool(payload.get("ok")), "errors": list(payload.get("errors", []))}
            except ValueError:
                pass
        detail = (completed.stderr or completed.stdout or "no output").strip()[-500:]
        return {"ok": False, "errors": [f"import check failed: {detail}"]}
