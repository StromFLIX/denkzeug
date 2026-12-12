#!/usr/bin/env node
import { createInterface } from 'node:readline'
import { Writable } from 'node:stream'
import { readFile, rm } from 'node:fs/promises'
import { join } from 'node:path'
import { parseArgs } from 'node:util'
import { credentials, credentialsPath, installedOrigin, makeClient, saveCredentials, serverOrigin, validKey } from '../src/client.mjs'
import { pairDevice } from '../src/pairing.mjs'
import { connectSession, disconnectSession, sessionDirectory } from '../src/sessions.mjs'

const help = `Denkzeug CLI — native Pi with your Denkzeug account

  denkzeug                       Pair if needed, then open native Pi
  denkzeug login <instance-url>    Manually connect with a scoped API key (optional)
  denkzeug logout                 Forget the local key (revoke it in Settings → API keys)
  denkzeug agents                 List saved agents you can use
  denkzeug [--agent <id|name>]    Start a new chat in this directory
  denkzeug --resume <session-id>  Reopen a local session in its original directory
  In Pi: /agent opens the agent picker; /denkzeug-tools lists available tools.
  Add --allow-browser to accept prompts from the browser.

A connected browser chat can send prompts to this Pi process, including prompts
that use local tools. Run it only on a trusted machine and in a trusted directory.
`

async function readKey () {
  const terminal = Boolean(process.stdin.isTTY)
  if (terminal) process.stderr.write('Denkzeug API key (hidden): ')
  const input = createInterface({
    input: process.stdin,
    ...(terminal ? { terminal, output: new Writable({ write (_chunk, _encoding, done) { done() } }) } : {}),
    crlfDelay: Infinity
  })
  try {
    for await (const line of input) return validKey(line.trim())
    throw new Error('No key was entered.')
  } finally {
    input.close()
    if (terminal) process.stderr.write('\n')
  }
}

async function connectTo (origin, { resume = false, interactive = false } = {}) {
  const saved = await credentials(origin)
  if (saved && (!origin || resume || !interactive)) return saved
  if (saved) {
    try {
      await makeClient(saved)('/agents')
      return saved
    } catch (error) {
      if (error.status !== 401) throw error
    }
  }
  if (!origin) throw new Error('Install from your Denkzeug instance, or run denkzeug login <instance-url>.')
  if (resume) throw new Error('Resuming requires the original device credential. Run denkzeug to start a new chat.')
  if (!interactive) throw new Error('Run denkzeug in an interactive terminal to pair this device first.')
  const connection = await pairDevice(origin)
  await saveCredentials(connection, true)
  return connection
}

async function main (args) {
  if (args[0] === '--help' || args[0] === '-h') return console.log(help)
  const pinned = await installedOrigin()
  if (args[0] === 'login' && args.length === 2) {
    const origin = serverOrigin(args[1])
    if (pinned && pinned !== origin) throw new Error('This installation is bound to another instance. Install from the instance you want to use.')
    const key = await readKey()
    await makeClient({ origin, key })('/agents')
    await saveCredentials({ origin, key }, Boolean(pinned))
    return console.log(`Connected to ${origin}. Run denkzeug to start.`)
  }
  if (args[0] === 'logout' && args.length === 1) {
    await rm(credentialsPath(pinned), { force: true })
    if (pinned) {
      // Remove a matching legacy login too, but never another instance's key.
      const previous = await credentials(pinned)
      if (previous) await rm(credentialsPath(), { force: true })
    }
    return console.log('Local key removed. Revoke the device key in Denkzeug to disconnect other running processes.')
  }
  if (args[0] === 'agents' && args.length === 1) {
    const { agents } = await makeClient(await connectTo(pinned))('/agents')
    for (const { id, name } of agents) console.log(`${id}\t${name.replace(/[\x00-\x1f\x7f-\x9f]/g, ' ')}`)
    if (!agents.length) console.log('No saved agents are available.')
    return
  }
  const { values } = parseArgs({ args, options: { agent: { type: 'string' }, resume: { type: 'string' }, 'allow-browser': { type: 'boolean' } } })
  if (!process.stdin.isTTY || !process.stdout.isTTY) throw new Error('Start Denkzeug in an interactive terminal.')
  if (values.agent && values.resume) throw new Error('A resumed session keeps its original agent.')
  if (values.resume && !/^[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}$/.test(values.resume)) {
    throw new Error('Use the session ID shown when the original CLI session started.')
  }
  const connection = await connectTo(pinned, { resume: Boolean(values.resume), interactive: true })
  let original
  if (values.resume) {
    const metadataPath = join(sessionDirectory(values.resume), 'connection.json')
    try { original = JSON.parse(await readFile(metadataPath, 'utf8')) } catch (error) {
      if (error.code === 'ENOENT') throw new Error('This machine does not have that session.')
      throw error
    }
    if (original.origin !== connection.origin) throw new Error('Sign in to the original instance before resuming.')
    process.chdir(original.cwd)
  }
  let agentId = original?.agent_id
  if (values.agent) {
    const { agents } = await makeClient(connection)('/agents')
    const matches = agents.filter(item => item.id === values.agent || item.name.toLowerCase() === values.agent.toLowerCase())
    if (matches.length !== 1) throw new Error('Use an unambiguous agent ID from denkzeug agents.')
    agentId = matches[0].id
  }
  const session = await connectSession({ connection, id: values.resume, cwd: process.cwd(), agentId,
    resume: Boolean(original), browser: Boolean(values['allow-browser']) })
  try {
    console.log(`Session: ${session.id}\nBrowser: ${connection.origin}/chats/${encodeURIComponent(session.bootstrap.chat_id)}\nResume: denkzeug --resume ${session.id}`)
    const { startPi } = await import('../src/pi.mjs')
    await startPi(session)
  } finally {
    await disconnectSession(session)
  }
}

main(process.argv.slice(2)).catch(error => {
  console.error(`Denkzeug: ${String(error.message).replace(/[\x00-\x1f\x7f-\x9f]/g, ' ')}`)
  process.exitCode = 1
})
