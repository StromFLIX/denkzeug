import { stripVTControlCharacters } from 'node:util'

// Share only the inputs needed to identify the action. In particular, never
// include the body of a write or the before/after text of an edit.
const FIELDS = {
  bash: ['command', 'timeout'],
  powershell: ['command', 'timeout'],
  read: ['path', 'line_start', 'line_end', 'offset', 'limit'],
  write: ['path'],
  edit: ['path'],
  find: ['path', 'pattern', 'limit'],
  grep: ['path', 'pattern', 'include', 'limit', 'context'],
  ls: ['path', 'limit']
}

export const LOCAL_TOOLS = new Set(Object.keys(FIELDS))
const ARG_LIMIT = 2000
// The chat timeline stores at most 4000 characters per result.
const RESULT_LIMIT = 4000
const TRUNCATED = '\n… [preview truncated]'

function clean (text) {
  return stripVTControlCharacters(text).toWellFormed().replace(/dz_key_[a-zA-Z0-9_-]{20,128}/g, '[redacted Denkzeug key]')
}

function truncate (text, limit) {
  return text.length > limit ? text.slice(0, limit - TRUNCATED.length).toWellFormed() + TRUNCATED : text
}

export function localToolArguments (name, args) {
  const preview = {}
  for (const field of FIELDS[name]) {
    const value = args?.[field]
    if (typeof value === 'string') preview[field] = truncate(clean(value), ARG_LIMIT)
    else if (Number.isSafeInteger(value)) preview[field] = value
  }
  return preview
}

export function localToolOutput (result) {
  if (!Array.isArray(result?.content)) return ''
  let text = ''
  for (const part of result.content) {
    if (part?.type !== 'text' || typeof part.text !== 'string' || !part.text) continue
    text += (text ? '\n' : '') + clean(part.text)
    if (text.length > RESULT_LIMIT) break
  }
  return truncate(text, RESULT_LIMIT)
}
