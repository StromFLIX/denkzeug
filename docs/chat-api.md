# Chat API contract

The FastAPI response models in `services/backend/nautionette_backend/schemas.py` define the chat snapshot and submission contract. `GET /api/chats/{id}` and the stop/resume/discard endpoints return JSON snapshots. The chat stream sends snapshot frames; an empty snapshot with `chat: null` marks deletion. Message submission uses `202` JSON for queued sends and JSON clients, while the legacy `200` event stream remains supported.

From the repository root, regenerate the frontend declarations after changing this contract:

```sh
uv sync --locked --all-packages
npm --prefix services/frontend ci --ignore-scripts
uv run --locked python scripts/generate_chat_api.py
npm --prefix services/frontend run check:chat-types
```

Commit `services/frontend/src/generated/chat-api.d.ts` along with schema changes. CI regenerates it in a temporary directory and checks for drift. The TypeScript check is scoped to the chat contract and session; the frontend remains JavaScript.

Generated types only describe the wire. `services/frontend/src/chat-contract.js` validates decoded live frames before they reach the UI and checks message acknowledgements before the outbox removes a pending send. Preserve unknown extension fields when adding validators. `services/frontend/src/chat-session.js` reconciles cache, HTTP, live and control snapshots. A valid live snapshot, not an open socket or a successful HTTP fetch, confirms recovery. Transport retries stay in `live-connection.js`.
