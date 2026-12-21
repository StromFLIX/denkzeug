import { randomUUID } from 'node:crypto'
import { hostname } from 'node:os'
import { mkdir, readFile, readdir } from 'node:fs/promises'
import { join } from 'node:path'
import { credentials, home, makeClient, savePrivate, serverOrigin } from './client.mjs'

const sessionsRoot = () => join(home(), 'sessions')
export const sessionDirectory = id => join(sessionsRoot(), id)
const sessionIdPattern = /^[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}$/
const chatIdPattern = /^(?:ch_)?[0-9a-f]{12}$/

async function localSession (id) {
  try {
    const metadata = JSON.parse(await readFile(join(sessionDirectory(id), 'connection.json'), 'utf8'))
    return { ...metadata, id }
  } catch (error) {
    if (error.code === 'ENOENT') return null
    throw error
  }
}

export async function resolveSession (reference) {
  const missing = () => new Error('No matching local session. Run this on the original device with its original CLI key.')
  if (sessionIdPattern.test(reference)) {
    const local = await localSession(reference)
    if (!local) throw missing()
    return local
  }
  if (!chatIdPattern.test(reference)) {
    throw new Error('Use denkzeug resume <chat-id> or denkzeug --resume <session-uuid>.')
  }
  const matches = []
  const legacy = new Map()
  const entries = await readdir(sessionsRoot(), { withFileTypes: true }).catch(error => {
    if (error.code === 'ENOENT') return []
    throw error
  })
  for (const entry of entries) {
    if (!entry.isDirectory() || !sessionIdPattern.test(entry.name)) continue
    // A broken record for another session must not block chat-ID lookup.
    const local = await localSession(entry.name).catch(() => null)
    if (local?.chat_id === reference) matches.push(local)
    if (local && !local.chat_id) {
      let origin
      try { origin = serverOrigin(local.origin) } catch { continue }
      if (!legacy.has(origin)) legacy.set(origin, new Map())
      legacy.get(origin).set(local.id, local)
    }
  }
  if (matches.length === 0) {
    // Pre-upgrade metadata has the UUID but no chat ID. Only consult the
    // saved origins of those directories, and never attach without a local match.
    const results = await Promise.allSettled([...legacy].map(async ([origin, sessions]) => {
      const connection = await credentials(origin)
      if (!connection) return null
      const { session_id: id } = await makeClient(connection)(`/sessions/${reference}`)
      return sessions.get(id)
    }))
    for (const result of results) {
      if (result.status === 'fulfilled' && result.value) matches.push(result.value)
    }
    if (!matches.length && results.some(result => result.status === 'rejected' && result.reason.status !== 404)) {
      throw new Error('Could not look up this older session. Check the original instance and CLI key, or use its session UUID.')
    }
  }
  if (matches.length > 1) throw new Error('Multiple local sessions match this chat ID. Use the original session UUID.')
  if (!matches.length) throw missing()
  return matches[0]
}

export function browserPrompts (options, defaultValue = true) {
  if (options['allow-browser'] && options['no-browser']) {
    throw new Error('Use either --allow-browser or --no-browser, not both.')
  }
  if (options['no-browser']) return false
  if (options['allow-browser']) return true
  return defaultValue
}

export const toolDetailOptions = {
  // The old positive flag still works in existing scripts. The opt-out wins.
  'share-tool-details': { type: 'boolean' },
  'no-share-tool-details': { type: 'boolean' }
}

export const toolDetailsEnabled = ({ shareToolDetails = true, bootstrap }) =>
  shareToolDetails && bootstrap.supports_tool_details === true

export const resumeCommand = ({ bootstrap, browser, shareToolDetails = true }) =>
  `denkzeug resume ${bootstrap.chat_id}${browser ? '' : ' --no-browser'}${shareToolDetails ? '' : ' --no-share-tool-details'}`

export async function connectSession ({ connection, id = randomUUID(), cwd, agentId, resume = false, browser = false, shareToolDetails, deviceName = hostname() }) {
  const runner = randomUUID()
  const directory = sessionDirectory(id)
  const agentDir = join(home(), 'pi')
  const request = makeClient(connection, runner)
  await mkdir(directory, { recursive: true, mode: 0o700 })
  await mkdir(agentDir, { recursive: true, mode: 0o700 })
  const bootstrap = await request('/sessions', {
    method: 'POST', timeout: 90_000,
    body: { session_id: id, runner_id: runner, agent_id: agentId ?? null, resume, browser, device_name: deviceName.slice(0, 100) || 'Denkzeug CLI' }
  })
  const sessionPath = `/sessions/${encodeURIComponent(bootstrap.chat_id)}`
  const session = { id, directory, agentDir, connection, runner, request, bootstrap, sessionPath, cwd, resume, browser, shareToolDetails: shareToolDetails ?? (bootstrap.share_tool_details !== false) }
  try {
    await savePrivate(join(directory, 'connection.json'), { origin: connection.origin, cwd, agent_id: bootstrap.agent_id, chat_id: bootstrap.chat_id })
    return session
  } catch (error) {
    await disconnectSession(session)
    throw error
  }
}

export async function disconnectSession ({ request, sessionPath }) {
  // Best effort: abrupt exits are handled by the server's lease timeout.
  await request(sessionPath, { method: 'DELETE', timeout: 2000 }).catch(() => {})
}
