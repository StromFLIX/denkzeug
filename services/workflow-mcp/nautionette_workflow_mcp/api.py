"""Validated deployment and optional draft storage for the backend."""

from __future__ import annotations

import hmac
from collections.abc import Callable
from typing import Any

from fastapi import APIRouter, Body, Depends, Header, HTTPException
from fastapi.responses import JSONResponse
from starlette.concurrency import run_in_threadpool

from . import backend, store
from .validate import run_checks


async def require_service(x_internal_token: str | None = Header(default=None)) -> None:
    if (
        not backend.INTERNAL_TOKEN
        or not x_internal_token
        or not hmac.compare_digest(x_internal_token, backend.INTERNAL_TOKEN)
    ):
        raise HTTPException(401, "Service authentication is required")


router = APIRouter(prefix="/api", dependencies=[Depends(require_service)])


def _checked_name(name: str, status: int = 400) -> str:
    try:
        return store.check_name(name)
    except store.StoreError as exc:
        raise HTTPException(status_code=status, detail=str(exc)) from exc


def _found[T](call: Callable[[str], T], name: str) -> T:
    try:
        return call(name)
    except store.StoreError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.get("/schema")
async def api_schema() -> dict[str, Any]:
    from nautionette.manifest import MANIFEST_SCHEMA, SCHEMA_VERSION

    return {"schema_version": SCHEMA_VERSION, "manifest_schema": MANIFEST_SCHEMA}


@router.get("/workflows")
async def list_workflows() -> dict[str, list[store.WorkflowEntry]]:
    return {"workflows": store.list_workflows()}


@router.get("/workflows/{name}")
async def read_workflow(name: str) -> store.WorkflowDetail:
    return _found(store.read_workflow, name)


@router.delete("/workflows/{name}")
async def delete_workflow(name: str) -> store.WorkflowDeleteResult:
    result = _found(store.delete_workflow, name)
    result["worker_restart"] = await backend.request_worker_restart(f"deleted {name}")
    return result


@router.post("/validate")
async def validate(payload: dict[str, Any] = Body(...)) -> dict[str, Any]:
    name = payload.get("name", "")
    try:
        store.check_name(name)
    except store.StoreError as exc:
        return {"valid": False, "errors": [str(exc)], "warnings": [], "manifest": None, "steps": []}
    code = payload.get("code", "")
    if not isinstance(code, str):
        raise HTTPException(status_code=400, detail="code must be a string")
    return await run_in_threadpool(run_checks, name, code, _files(name, payload))


def _files(name: str, payload: dict[str, Any]) -> object:
    if "files" in payload and payload["files"] is not None:
        return payload["files"]
    try:
        return store.read_workflow(name).get("files", {})
    except store.StoreError:
        return {}


@router.post("/workflows/{name}/deploy")
async def deploy(name: str, payload: dict[str, Any] = Body(...)) -> store.WorkflowPublishResult:
    name = _checked_name(name)
    code = payload.get("code", "")
    if not isinstance(code, str):
        raise HTTPException(status_code=400, detail="code must be a string")
    files = _files(name, payload)
    report = await run_in_threadpool(run_checks, name, code, files)
    if not report["valid"]:
        raise HTTPException(status_code=400, detail={"published": False, "validation": report})
    result = store.deploy_workflow(name, code, files if isinstance(files, dict) else None)
    result["validation"] = report
    return result


@router.get("/drafts")
async def list_drafts() -> dict[str, list[store.DraftSummary]]:
    return {"drafts": store.list_drafts()}


@router.get("/drafts/{name}")
async def read_draft(name: str) -> store.DraftDetail:
    return _found(store.read_draft, name)


@router.post("/drafts")
async def write_draft(payload: dict[str, Any] = Body(...)) -> JSONResponse:
    name = _checked_name(payload.get("name", ""))
    code = payload.get("code", "")
    draft = store.write_draft(name, code, payload.get("message", ""))
    draft["validation"] = run_checks(name, code, _files(name, {}))
    return JSONResponse(draft)


@router.post("/drafts/{name}/publish")
async def publish(name: str) -> store.WorkflowPublishResult:
    draft = _found(store.read_draft, name)
    report = run_checks(name, draft["code"], _files(name, {}))
    if not report["valid"]:
        raise HTTPException(status_code=400, detail=f"draft does not validate: {'; '.join(report['errors'])}")
    result = store.publish_draft(name)
    result["validation"] = report
    return result


@router.delete("/drafts/{name}")
async def discard(name: str) -> store.DraftDiscardResult:
    return store.discard_draft(name)
