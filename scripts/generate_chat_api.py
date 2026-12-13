"""Generate the frontend's chat declarations from the running API's OpenAPI schema."""

import argparse
import json
import os
import subprocess
import tempfile
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
FRONTEND = ROOT / "services/frontend"
OUTPUT = FRONTEND / "src/generated/chat-api.d.ts"
CHAT_PATH = "/api/chats/{chat_id}"
OPERATIONS = {
    CHAT_PATH: "get",
    f"{CHAT_PATH}/stream": "get",
    f"{CHAT_PATH}/messages": "post",
    f"{CHAT_PATH}/stop": "post",
    f"{CHAT_PATH}/queue/resume": "post",
    f"{CHAT_PATH}/queue/{{message_id}}": "delete",
}


def schema_refs(node: object) -> set[str]:
    prefix = "#/components/schemas/"
    match node:
        case {"$ref": str(ref)} if ref.startswith(prefix):
            return {ref.removeprefix(prefix)}
        case dict():
            return set().union(*(schema_refs(value) for value in node.values()))
        case list():
            return set().union(*(schema_refs(value) for value in node))
        case _:
            return set()


def chat_contract(spec: dict[str, Any]) -> dict[str, Any]:
    paths = {path: {method: spec["paths"][path][method]} for path, method in OPERATIONS.items()}
    schemas = {}
    pending = schema_refs(paths)
    while pending:
        name = pending.pop()
        schemas[name] = spec["components"]["schemas"][name]
        pending.update(schema_refs(schemas[name]) - schemas.keys())
    return {
        "openapi": spec["openapi"],
        "info": spec["info"],
        "paths": paths,
        "components": {"schemas": schemas},
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="fail if generated declarations are stale")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="denkzeug-chat-api-") as directory:
        os.environ["DATA_DIR"] = directory
        from nautionette_backend.main import app

        schema_path = Path(directory) / "openapi.json"
        types_path = Path(directory) / OUTPUT.name
        schema_path.write_text(json.dumps(chat_contract(app.openapi()), sort_keys=True), encoding="utf-8")
        subprocess.run(  # noqa: S603 — pinned local CLI, no shell or user-provided command
            [
                str(FRONTEND / "node_modules/.bin/openapi-typescript"),
                str(schema_path),
                "--default-non-nullable=false",
                "-o",
                str(types_path),
            ],
            cwd=FRONTEND,
            check=True,
        )
        types = types_path.read_text(encoding="utf-8")
    if args.check:
        if not OUTPUT.exists() or OUTPUT.read_text(encoding="utf-8") != types:
            parser.exit(
                1,
                "Chat API declarations are stale. "
                "Run `uv run --locked python scripts/generate_chat_api.py`.\n",
            )
    else:
        OUTPUT.parent.mkdir(parents=True, exist_ok=True)
        OUTPUT.write_text(types, encoding="utf-8")


if __name__ == "__main__":
    main()
