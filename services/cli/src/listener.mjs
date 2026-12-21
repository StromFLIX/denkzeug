import { fork } from 'node:child_process'
import { randomUUID } from 'node:crypto'
import { hostname } from 'node:os'
import { setTimeout as delay } from 'node:timers/promises'
import { makeClient } from './client.mjs'

const MAX_SESSIONS = 4

export async function listen ({ connection, name = hostname(), cwd = process.cwd(), shareToolDetails, onStatus = () => {} }) {
  const deviceName = name.trim().slice(0, 100)
  if (!deviceName) throw new Error('Give this CLI a nonempty name.')
  const request = makeClient(connection, randomUUID())
  const children = new Set()
  let lastLaunch
  const stop = new AbortController()
  const shutdown = () => stop.abort()
  process.on('SIGINT', shutdown)
  process.on('SIGTERM', shutdown)
  let announced = false

  function start ({ id, agent_id: agentId }) {
    if (!/^[0-9a-f]{32}$/.test(id)) throw new Error('Invalid CLI launch ID.')
    const sessionId = [id.slice(0, 8), id.slice(8, 12), id.slice(12, 16), id.slice(16, 20), id.slice(20)].join('-')
    const child = fork(new URL('./listener-child.mjs', import.meta.url), { cwd, stdio: ['pipe', 'ignore', 'inherit', 'ipc'] })
    children.add(child)
    let reported = false
    function report (ready, resume) {
      if (reported) return
      reported = true
      const complete = () => request(`/listener/launches/${id}`, { method: 'POST', body: { ready }, timeout: 5000, signal: stop.signal })
      void complete().catch(error => {
        if (error.status && error.status < 500) throw error
        return complete()
      }).then(() => {
        if (ready) onStatus(`Session ready · ${resume}`)
      }).catch(error => {
        if (!stop.signal.aborted) onStatus(`Could not confirm the new session: ${error.message}`)
        child.stdin.end()
      })
    }
    child.on('message', message => { if (message?.ready === true) report(true, message.resume) })
    child.once('error', error => { onStatus(error.message); report(false) })
    child.once('close', () => { children.delete(child); report(false) })
    child.stdin.on('error', () => {})
    child.send({ connection, deviceName, id: sessionId, agentId, shareToolDetails }, error => {
      if (error) { onStatus(error.message); report(false); child.stdin.end() }
    })
  }

  try {
    while (!stop.signal.aborted) {
      try {
        const { work } = await request('/listener/poll', { method: 'POST', body: { name: deviceName, available: children.size < MAX_SESSIONS }, timeout: 5000, signal: stop.signal })
        if (!announced) { announced = true; onStatus(`Listening as ${deviceName} · ${cwd}`) }
        if (work && work.id !== lastLaunch && !stop.signal.aborted) {
          lastLaunch = work.id
          start(work)
        }
      } catch (error) {
        if (stop.signal.aborted) break
        if (error.status && error.status < 500) throw error
        if (announced) { announced = false; onStatus('Reconnecting to Denkzeug…') }
      }
      await delay(1500, undefined, { signal: stop.signal }).catch(() => {})
    }
  } finally {
    stop.abort()
    process.off('SIGINT', shutdown)
    process.off('SIGTERM', shutdown)
    for (const child of children) {
      child.stdin.end()
      const force = setTimeout(() => child.kill('SIGKILL'), 8000)
      force.unref()
      child.once('close', () => clearTimeout(force))
    }
    await request('/listener', { method: 'DELETE', timeout: 2000 }).catch(() => {})
  }
}
