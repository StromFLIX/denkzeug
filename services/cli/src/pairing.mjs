import { hostname } from 'node:os'
import { setTimeout as sleep } from 'node:timers/promises'
import { makeClient, serverOrigin, validKey } from './client.mjs'
import { terminal } from './terminal.mjs'

export async function pairDevice (value, { fetcher = fetch, wait = sleep, ui = terminal() } = {}) {
  const origin = serverOrigin(value)
  const request = makeClient({ origin }, null, fetcher)
  const start = await request('/device/start', { method: 'POST', body: { name: hostname().slice(0, 80) } })
  if (!/^[A-Z2-9]{4}-[A-Z2-9]{4}$/.test(start.user_code) || !/^[A-Za-z0-9_-]{43}$/.test(start.device_code) ||
    !Number.isInteger(start.expires_in) || start.expires_in < 1 || start.expires_in > 900 ||
    !Number.isInteger(start.interval) || start.interval < 2 || start.interval > 60) {
    throw new Error('Denkzeug sent an invalid device pairing response.')
  }
  const deadline = Date.now() + start.expires_in * 1000
  ui.heading('Connect this terminal')
  ui.write(`  ${ui.strong('1. Open in your browser')}`, `     ${origin}/cli/connect`, '',
    `  ${ui.strong('2. Sign in, then enter this code')}`, `     ${ui.badge(start.user_code)}`, '',
    '  Review the permissions in your browser.', '')
  ui.step('Waiting for approval (Ctrl+C to cancel)')
  let interval = start.interval
  while (Date.now() < deadline) {
    await wait(interval * 1000)
    if (Date.now() >= deadline) break
    let result
    try {
      result = await request('/device/token', { method: 'POST', body: { device_code: start.device_code } })
    } catch (error) {
      if (error.status === 429 || !error.status || error.status >= 500) {
        interval = Math.min(60, interval + 5)
        continue
      }
      throw error
    }
    if (result.status === 'approved') return { origin, key: validKey(result.key) }
    if (result.status === 'denied') throw new Error('Device pairing was not approved. Run denkzeug to try again.')
    if (result.status !== 'pending') throw new Error('Denkzeug sent an invalid device pairing status.')
  }
  throw new Error('Device code expired. Run denkzeug to get a new code.')
}
