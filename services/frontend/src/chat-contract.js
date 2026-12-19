// @ts-check
import { z } from 'zod'

/** @typedef {import('./generated/chat-api').paths} Paths */
/** @typedef {Paths['/api/chats/{chat_id}']['get']['responses'][200]['content']['application/json']} ChatSnapshot */
/** @typedef {Paths['/api/chats/{chat_id}/stream']['get']['responses'][200]['content']['text/event-stream']} ChatSnapshotEvent */
/** @typedef {Paths['/api/chats/{chat_id}/messages']['post']['requestBody']['content']['application/json']} ChatMessageRequest */
/** @typedef {Paths['/api/chats/{chat_id}/messages']['post']['responses'][202]['content']['application/json']} ChatMessageAccepted */
/** @typedef {ChatMessageAccepted['message']} ChatMessage */

const id = z.string().min(1)
const strings = z.array(z.string())
const object = z.record(z.string(), z.unknown())
// Unknown fields and step kinds survive; check the fields the client needs to
// safely reconcile or iterate, not every renderer-specific extension.
const step = z.looseObject({ kind: id }).refine(
  part => !['text', 'model-note'].includes(part.kind) || typeof part.text === 'string',
  'Text and model-note steps require text'
)
const file = z.looseObject({ id, name: z.string(), size: z.int().nonnegative(), mime_type: z.string(),
  role: z.enum(['file', 'source', 'preview']), previewable: z.boolean() })
const output = z.looseObject({ id, revision: z.int().positive(), title: z.string(), summary: z.string(),
  source_app: z.string(), turn_id: id, created_at: z.number(), files: z.array(file) })
const attachment = z.looseObject({ id })
const meta = z.looseObject({ queued: z.boolean().optional(), project_ids: strings.optional(),
  outputs: z.array(output).optional(), attachments: z.array(attachment).optional(),
  steps: z.array(step).optional(), tools: strings.optional(), apps: z.array(z.looseObject({ id })).optional() })
const message = z.looseObject({ id, chat_id: id, role: id, content: z.string(), created_at: z.number(), meta })
const turn = z.looseObject({ id, chat_id: id, user_id: id, state: z.literal('running'),
  stop_requested: z.literal([0, 1]), steps: z.array(step), status: z.string(), chat_activity: z.boolean(),
  context: object.nullable(), timing: object.nullable(), origin: object.nullable(), sender_agent: object.nullable(),
  model_tier: object.nullable() })
const cliEffort = z.enum(['off', 'minimal', 'low', 'medium', 'high', 'xhigh', 'max'])
const chat = z.looseObject({ id, title: z.string(), agent_set: z.string(), created_at: z.number(), updated_at: z.number(),
  agent_id: id.nullish(), agent_name: z.string().nullish(), model: z.string().nullish(), project_ids: strings.optional(),
  agent_customized: z.boolean().optional(), timeout_exempt: z.boolean().optional(),
  queue_paused: z.literal([0, 1]), read_revision: z.int(),
  reasoning_effort: z.string().nullable(), system_prompt: z.string(),
  tools: strings.nullable(), packages: strings, package_commands: z.array(object),
  parent_chat_id: id.nullable(), parent_chat_title: z.string().nullable(), promoted_to: z.string().nullable(),
  cli: z.object({ connected: z.boolean(), browser_enabled: z.boolean(), device_name: z.string().nullish(),
    session_id: z.string().nullish(), runtime_current: z.boolean().optional(),
    selection_pending: z.boolean().optional(), selection_error: z.boolean().optional(),
    runtime: z.object({ model: id, reasoning: cliEffort, tool_previews: z.boolean(), tools: strings,
      device_host: z.string().nullish(), server_host: z.string().nullish(),
      models: z.array(z.object({ id, name: z.string(), efforts: z.array(cliEffort), images: z.boolean() }))
    }).nullish()
  }).nullish(),
  workflow_run: z.object({ workflow: id, workflow_id: id, status: id, attempt: z.int() }).nullish(),
  tool_exposure: z.object({ default: z.enum(['direct', 'searchable']).optional(),
    groups: z.record(z.string(), z.enum(['direct', 'searchable'])).optional(),
    tools: z.record(z.string(), z.enum(['direct', 'searchable'])).optional() }).nullish() })
const snapshot = z.object({ type: z.literal('snapshot'), chat: chat.nullable(), messages: z.array(message),
  active_turn: turn.nullable(), outputs: z.array(output) })
const acceptance = z.object({ message, turn_id: id, created: z.boolean().nullish() })
const liveEvent = z.looseObject({ kind: id, at: z.number().optional(), account_id: id.optional(),
  chat_id: id.nullish(), workflow_id: id.nullish(), workflow: z.string().nullish(), resync: z.boolean().optional() })

/** @param {unknown} payload @param {string} chatId @returns {ChatSnapshotEvent | null} */
export function parseChatSnapshotEvent (payload, chatId) {
  const result = snapshot.safeParse(payload)
  if (!result.success) return null
  const data = result.data
  if (!data.chat) return data.messages.length || data.outputs.length || data.active_turn ? null : data
  if (data.chat.id !== chatId || (data.active_turn && data.active_turn.chat_id !== chatId) ||
      data.messages.some(message => message.chat_id !== chatId)) return null
  return data
}

/** @param {unknown} payload @param {string} chatId @param {string | undefined} messageId @returns {ChatMessageAccepted | null} */
export function parseChatMessageAccepted (payload, chatId, messageId) {
  const result = acceptance.safeParse(payload)
  if (!result.success) return null
  const data = result.data
  if (data.message.chat_id !== chatId || data.message.role !== 'user' || data.message.id !== data.turn_id ||
      (messageId && data.message.id !== messageId)) return null
  return data
}

/** @param {unknown} payload */
export function parseLiveEvent (payload) {
  const result = liveEvent.safeParse(payload)
  return result.success ? result.data : null
}
