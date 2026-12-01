"""User-facing conversation search, separate from diagnostic chat inspection."""

from fastapi import APIRouter, Depends, Query

from ..chat_search import search
from ..schemas import ChatSearchResponse, SemanticSearchStatus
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
