import { readFile, mkdir, rename, writeFile } from 'node:fs/promises'
import { homedir } from 'node:os'
import { join } from 'node:path'
import { randomUUID } from 'node:crypto'

export const home = () => join(homedir(), '.denkzeug-cli')
export const credentialsPath = () => join(home(), 'connection.json')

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
  await writeFile(temporary, JSON.stringify(data), { mode: 0o600, flag: 'wx' })
  await rename(temporary, path)
}

export async function saveCredentials (credentials) {
  await mkdir(home(), { mode: 0o700, recursive: true })
  await savePrivate(credentialsPath(), credentials)
}

export async function credentials () {
  let value
  try { value = JSON.parse(await readFile(credentialsPath(), 'utf8')) } catch (error) {
    if (error.code === 'ENOENT') throw new Error('Run denkzeug login <instance-url> first.')
    throw error
  }
  return { origin: serverOrigin(value.origin), key: validKey(value.key) }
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
      headers: { ...headers, Authorization: `Bearer ${key}`, ...(runner ? { 'X-Denkzeug-Runner': runner } : {}), ...(body === undefined ? {} : { 'Content-Type': 'application/json' }) },
      body: body === undefined ? undefined : JSON.stringify(body),
      signal: signal ? AbortSignal.any([signal, AbortSignal.timeout(timeout)]) : AbortSignal.timeout(timeout)
    })
    if (response.status === 204) return null
    const result = await response.json().catch(() => null)
    if (!response.ok || !result) {
      throw new RequestError(response.status, typeof result?.detail === 'string'
        ? result.detail : `Denkzeug CLI request failed (HTTP ${response.status}).`)
    }
    return result
  }
}
