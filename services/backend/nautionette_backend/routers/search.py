"""User-facing conversation search and O(1) prefixed-ID resolution."""

from fastapi import APIRouter, Depends, Query
from starlette.concurrency import run_in_threadpool

from .. import id_resolver
from ..chat_search import search
from ..schemas import ChatSearchResponse, ResolveIdResponse, SemanticSearchStatus
from ..security import require_user

router = APIRouter(prefix="/api/search", dependencies=[Depends(require_user)])


@router.get("/chats")
async def search_chats(
    q: str = Query(min_length=1, max_length=200),
    limit: int = Query(30, ge=1, le=50),
) -> ChatSearchResponse:
    """Search titles and full saved conversation text using keyword and semantic ranks."""
    if not q.strip():
        return ChatSearchResponse(results=[], semantic=SemanticSearchStatus(state=search.state, pending=0))
    return ChatSearchResponse.model_validate(await search.search(q.strip(), limit))


@router.get("/resolve")
async def resolve_id(
    q: str = Query(
        min_length=1,
        max_length=200,
        description=(
            "Prefixed entity ID (e.g. ch_..., wfr_..., wf_..., usr_..., agt_..., "
            "prj_..., trn_..., msg_..., out_..., key_...) or legacy exact ID."
        ),
    ),
) -> ResolveIdResponse:
    """Resolve a prefixed Denkzeug ID (or legacy exact ID) directly to its entity and route."""
    return ResolveIdResponse.model_validate(await run_in_threadpool(id_resolver.resolve, q))
