import { readFile, mkdir, rename, rm, writeFile } from 'node:fs/promises'
import { homedir } from 'node:os'
import { join } from 'node:path'
import { createHash, randomUUID } from 'node:crypto'

export const home = () => join(homedir(), '.denkzeug-cli')
export const credentialsPath = origin => origin
  ? join(home(), `device-${createHash('sha256').update(origin).digest('hex')}.json`)
  : join(home(), 'connection.json')

const activeInstancePath = () => join(home(), 'active-instance.json')

async function readOrigin (path) {
  try {
    const file = await readFile(path, 'utf8')
    return serverOrigin(JSON.parse(file).origin)
  } catch (error) {
    if (error.code === 'ENOENT') return null
    throw error
  }
}

export async function activeOrigin () {
  // An explicit login overrides the installer's initial pairing destination.
  return (await readOrigin(activeInstancePath())) ?? readOrigin(new URL('../instance.json', import.meta.url))
}

export function serverOrigin (value) {
  const url = new URL(value)
  const loopback = ['localhost', '127.0.0.1', '[::1]'].includes(url.hostname)
  if ((url.protocol !== 'https:' && !(loopback && url.protocol === 'http:')) ||
      url.username || url.password || url.search || url.hash || url.pathname !== '/') {
    throw new Error('Use the HTTPS origin of your Denkzeug instance (HTTP is allowed only on localhost).')
  }
  return url.origin
}

export async function savePrivate (path, data) {
  const temporary = `${path}.${randomUUID()}.tmp`
  try {
    await writeFile(temporary, JSON.stringify(data), { mode: 0o600, flag: 'wx' })
    await rename(temporary, path)
  } finally { await rm(temporary, { force: true }) }
}

export async function saveCredentials (connection, { activate = false } = {}) {
  await mkdir(home(), { mode: 0o700, recursive: true })
  await savePrivate(credentialsPath(connection.origin), connection)
  if (activate) await savePrivate(activeInstancePath(), { origin: connection.origin })
}

export async function removeCredentials (origin) {
  await rm(credentialsPath(origin), { force: true })
  if (!origin) return
  // Also remove a matching legacy credential, but never another origin's key.
  const legacy = await credentials()
  if (legacy?.origin === origin) await rm(credentialsPath(), { force: true })
}

export async function credentials (origin = null) {
  for (const path of new Set([credentialsPath(origin), credentialsPath()])) {
    let value
    try { value = JSON.parse(await readFile(path, 'utf8')) } catch (error) {
      if (error.code === 'ENOENT') continue
      throw error
    }
    const savedOrigin = serverOrigin(value.origin)
    if (!origin || savedOrigin === origin) return { origin: savedOrigin, key: validKey(value.key) }
  }
  return null
}

export function validKey (key) {
  if (!/^dz_key_[a-zA-Z0-9_-]{20,128}$/.test(key)) throw new Error('Use a Denkzeug API key with CLI permissions.')
  return key
}

export class RequestError extends Error {
  constructor (status, message) { super(message); this.status = status }
}

export function makeClient ({ origin, key }, runner = null, fetcher = fetch) {
  const base = `${serverOrigin(origin)}/api/cli/v1`
  return async function request (path, { method = 'GET', body, headers = {}, signal, timeout = 15_000 } = {}) {
    if (!path.startsWith('/') || path.startsWith('//')) throw new Error('Invalid CLI API path')
    const response = await fetcher(`${base}${path}`, {
      method,
      redirect: 'error',
      headers: { ...headers, ...(key ? { Authorization: `Bearer ${key}` } : {}), ...(runner ? { 'X-Denkzeug-Runner': runner } : {}), ...(body === undefined ? {} : { 'Content-Type': 'application/json' }) },
      body: body === undefined ? undefined : JSON.stringify(body),
      signal: signal ? AbortSignal.any([signal, AbortSignal.timeout(timeout)]) : AbortSignal.timeout(timeout)
    })
    if (response.status === 204) return null
    const result = await response.json().catch(() => null)
    if (!response.ok || !result) {
      throw new RequestError(response.status, typeof result?.detail === 'string'
        ? result.detail : result?.detail?.message || `Denkzeug CLI request failed (HTTP ${response.status}).`)
    }
    return result
  }
}
