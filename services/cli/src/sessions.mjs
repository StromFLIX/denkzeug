import { randomUUID } from 'node:crypto'
import { hostname } from 'node:os'
import { mkdir } from 'node:fs/promises'
import { join } from 'node:path'
import { home, makeClient, savePrivate } from './client.mjs'

export const sessionDirectory = id => join(home(), 'sessions', id)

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

export const resumeCommand = ({ id, browser, shareToolDetails = true }) =>
  `denkzeug --resume ${id}${browser ? '' : ' --no-browser'}${shareToolDetails ? '' : ' --no-share-tool-details'}`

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
    await savePrivate(join(directory, 'connection.json'), { origin: connection.origin, cwd, agent_id: bootstrap.agent_id })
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
