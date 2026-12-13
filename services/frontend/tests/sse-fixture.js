import { createServer } from 'node:http'

/** Persistent native SSE for UI fixtures. route.fulfill's EOF is a disconnect,
 * not a healthy stream, and must not be used as a high-frequency polling clock. */
export async function createSSEFixture (context) {
  const readers = new Map()
  let nextId = 0
  const server = createServer((request, response) => {
    const reader = readers.get(request.url)
    if (!reader) { response.writeHead(404); response.end(); return }
    response.writeHead(200, { 'Content-Type': 'text/event-stream', 'Access-Control-Allow-Origin': '*', 'Cache-Control': 'no-cache' })
    response.flushHeaders()
    let previous = '', heartbeat = Date.now()
    function update () {
      const frame = reader.read()
      if (frame === null) { response.destroy(); return }
      if (frame !== previous || !reader.deduplicate) { response.write(frame); previous = frame }
      if (Date.now() - heartbeat >= 10_000) {
        response.write('event: heartbeat\ndata: {}\n\n')
        heartbeat = Date.now()
      }
    }
    update()
    const timer = setInterval(update, 100)
    response.on('close', () => { clearInterval(timer); readers.delete(request.url) })
  })
  await new Promise(resolve => server.listen(0, '127.0.0.1', resolve))
  server.unref()
  context.on('close', () => { server.closeAllConnections(); server.close() })
  return async (route, read, { deduplicate = true } = {}) => {
    if (route.request().method() === 'HEAD') return route.fulfill({ status: 204 })
    const path = `/sse/${++nextId}`
    readers.set(path, { read, deduplicate })
    // WebKit cannot fulfill an intercepted request with a redirect response.
    return route.continue({ url: `http://127.0.0.1:${server.address().port}${path}` })
  }
}

// Keep browser fixtures focused on the fields under test, but emit complete
// wire frames so the real client validator is exercised.
export function snapshotEvent ({ chat, messages = [], active_turn: turn = null, outputs = [] }) {
  return {
    type: 'snapshot',
    chat: chat && {
      agent_set: 'default', created_at: 0, updated_at: 0, queue_paused: 0, read_revision: 0,
      reasoning_effort: null, system_prompt: '', tools: null, packages: [], package_commands: [],
      parent_chat_id: null, parent_chat_title: null, promoted_to: null, ...chat
    },
    messages: messages.map(message => ({ chat_id: chat?.id, created_at: 0, meta: {}, ...message })),
    active_turn: turn && {
      chat_id: chat?.id, user_id: 'prompt', state: 'running', stop_requested: 0, status: '',
      chat_activity: false, context: null, timing: null, origin: null, sender_agent: null, model_tier: null,
      ...turn
    },
    outputs
  }
}
export const snapshotFrame = data => `data: ${JSON.stringify(snapshotEvent(data))}\n\n`
