#!/usr/bin/env node
import { createInterface } from 'node:readline'
import { Writable } from 'node:stream'
import { readFile } from 'node:fs/promises'
import { join } from 'node:path'
import { parseArgs } from 'node:util'
import { activeOrigin, credentials, makeClient, removeCredentials, saveCredentials, serverOrigin, validKey } from '../src/client.mjs'
import { pairDevice } from '../src/pairing.mjs'
import { browserPrompts, connectSession, disconnectSession, resumeCommand, sessionDirectory, toolDetailOptions, toolDetailsEnabled } from '../src/sessions.mjs'
import { terminal, terminalText } from '../src/terminal.mjs'

const previewOverride = values => values['no-share-tool-details'] ? false : values['share-tool-details'] ? true : undefined

const out = terminal()
const err = terminal(process.stderr)

function showHelp () {
  const width = process.stdout.columns || 80
  const group = (title, rows) => {
    const column = 32
    const inline = rows.every(([, description]) => column + description.length + 6 <= width)
    out.write(`  ${out.strong(title)}`)
    for (const [command, description] of rows) {
      if (inline) out.write(`    ${out.strong(command)}${' '.repeat(column - command.length + 2)}${description}`)
      else out.write(`    ${out.strong(command)}`, `      ${description}`)
    }
    out.write('')
  }
  out.heading('CLI')
  out.write('  Run Pi with your Denkzeug account.', '')
  group('Start a session', [
    ['denkzeug', 'Pair if needed, then open Pi'],
    ['denkzeug --agent <id|name>', 'Start with a saved agent'],
    ['denkzeug --resume <session-id>', 'Reopen a local session'],
    ['denkzeug listen', 'Accept new chats from your signed-in account']
  ])
  group('Account', [
    ['denkzeug login <instance-url>', 'Sign in or switch instances with an API key'],
    ['  with --open', 'Open Pi after signing in'],
    ['denkzeug logout', 'Remove the active instance’s local key'],
    ['denkzeug agents', 'List saved agents you can use']
  ])
  group('In Pi', [
    ['/agent', 'Pick an agent for a new chat'],
    ['/denkzeug', 'Show the chat link and resume command'],
    ['/denkzeug-tools', 'List available Denkzeug tools']
  ])
  out.write(`  ${out.strong('--no-browser')}`,
    '  Turn off browser prompts for this session. Use --allow-browser',
    '  to turn them on. Otherwise, your account default applies.',
    '  Browser prompts can use local tools. Only enable on trusted machines.', '',
    `  ${out.strong('--no-share-tool-details')}`,
    '  Keep local tool argument and output previews out of Denkzeug chat.',
    '  Use --share-tool-details to enable previews for this run. They may contain sensitive data.', '')
}

async function readKey () {
  const interactive = Boolean(process.stdin.isTTY)
  if (interactive) process.stderr.write(`  ${err.strong('API key')} (hidden): `)
  const input = createInterface({
    input: process.stdin,
    ...(interactive ? { terminal: true, output: new Writable({ write (_chunk, _encoding, done) { done() } }) } : {}),
    crlfDelay: Infinity
  })
  try {
    for await (const line of input) return validKey(line.trim())
    throw new Error('No key was entered.')
  } finally {
    input.close()
    if (interactive) process.stderr.write('\n')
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
  if (resume) throw new Error(`Resuming requires the original device credential for ${origin}. Run denkzeug to start a new chat.`)
  if (!origin) throw new Error('Install from your Denkzeug instance, or run denkzeug login <instance-url>.')
  if (!interactive) throw new Error('Run denkzeug in an interactive terminal to pair this device first.')
  const connection = await pairDevice(origin)
  await saveCredentials(connection)
  out.success('Terminal connected')
  return connection
}

async function main (args) {
  if (args[0] === '--help' || args[0] === '-h') return showHelp()
  const open = args.length === 3 && args[2] === '--open'
  if (args[0] === 'login' && (args.length === 2 || open)) {
    const origin = serverOrigin(args[1])
    const interactive = process.stdin.isTTY
    if (open && (!interactive || !process.stdout.isTTY)) throw new Error('Run login --open in an interactive terminal.')
    if (interactive) {
      err.heading('Sign in with an API key')
      err.write(`  Instance: ${origin}`, '  Use a key with CLI permissions from Settings > API keys.', '')
    }
    const key = await readKey()
    if (interactive) err.step('Verifying access')
    const connection = { origin, key }
    const info = await makeClient(connection)('/agents')
    await saveCredentials(connection, { activate: true })
    if (!interactive || !process.stdout.isTTY) return console.log(`Connected to ${origin}. Run denkzeug to start.`)
    out.write('')
    out.success('Signed in')
    if (open) return startSession([], { connection, info })
    return out.write(`  Next: ${out.strong('denkzeug')}`, '')
  }
  if (args[0] === 'logout' && args.length === 1) {
    await removeCredentials(await activeOrigin())
    return console.log('Local key removed. Revoke the device key in Denkzeug to disconnect other running processes.')
  }
  if (args[0] === 'agents' && args.length === 1) {
    const { agents } = await makeClient(await connectTo(await activeOrigin()))('/agents')
    for (const { id, name } of agents) console.log(`${id}\t${terminalText(name)}`)
    if (!agents.length) console.log('No saved agents are available.')
    return
  }
  if (args[0] === 'listen') {
    const { values } = parseArgs({ args: args.slice(1), options: { name: { type: 'string' }, ...toolDetailOptions } })
    const shareToolDetails = previewOverride(values)
    const connection = await connectTo(await activeOrigin(), { interactive: Boolean(process.stdin.isTTY && process.stdout.isTTY) })
    out.write('Your signed-in account can start chats that use local tools from this directory.')
    if (shareToolDetails !== false) out.write('Depending on your settings, tool previews may be saved in chat. Use --no-share-tool-details to turn off.')
    const { listen } = await import('../src/listener.mjs')
    return listen({ connection, name: values.name, shareToolDetails, onStatus: message => out.write(terminalText(message)) })
  }
  return startSession(args)
}

async function startSession (args, signedIn) {
  const { values } = parseArgs({ args, options: {
    agent: { type: 'string' }, resume: { type: 'string' },
    'no-browser': { type: 'boolean' }, 'allow-browser': { type: 'boolean' },
    ...toolDetailOptions
  } })
  browserPrompts(values) // Validate conflicting flags before connecting.
  if (!process.stdin.isTTY || !process.stdout.isTTY) throw new Error('Start Denkzeug in an interactive terminal.')
  if (values.agent && values.resume) throw new Error('A resumed session keeps its original agent.')
  if (values.resume && !/^[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}$/.test(values.resume)) {
    throw new Error('Use the session ID shown when the original CLI session started.')
  }
  let original
  if (values.resume) {
    const metadataPath = join(sessionDirectory(values.resume), 'connection.json')
    try { original = JSON.parse(await readFile(metadataPath, 'utf8')) } catch (error) {
      if (error.code === 'ENOENT') throw new Error('This machine does not have that session.')
      throw error
    }
  }
  const origin = signedIn?.connection.origin ?? (original ? serverOrigin(original.origin) : await activeOrigin())
  const connection = signedIn?.connection ?? await connectTo(origin, { resume: Boolean(original), interactive: true })
  if (original) process.chdir(original.cwd)
  let agentId = original?.agent_id
  const info = (values.agent || (!values['no-browser'] && !values['allow-browser']))
    ? signedIn?.info ?? await makeClient(connection)('/agents') : null
  const browser = browserPrompts(values, info?.browser_prompts !== false)
  if (values.agent) {
    const { agents } = info
    const matches = agents.filter(item => item.id === values.agent || item.name.toLowerCase() === values.agent.toLowerCase())
    if (matches.length !== 1) throw new Error('Use an unambiguous agent ID from denkzeug agents.')
    agentId = matches[0].id
  }
  const session = await connectSession({ connection, id: values.resume, cwd: process.cwd(), agentId,
    resume: Boolean(original), browser, shareToolDetails: previewOverride(values) })
  try {
    out.heading(original ? 'Resume session' : 'New session')
    out.write(`  ${out.strong('Session:')}  ${session.id}`,
      `  ${out.strong('Browser:')}  ${connection.origin}/chats/${encodeURIComponent(session.bootstrap.chat_id)}`,
      `  ${out.strong('Browser prompts:')} ${browser ? 'On for your account (use --no-browser to turn off)' : 'Off'}`,
      `  ${out.strong('Tool details:')} ${toolDetailsEnabled(session) ? 'Previews saved in chat; use --no-share-tool-details to turn off' : 'Only local tool names and status sync'}`,
      `  ${out.strong('Resume:')}   ${resumeCommand(session)}`, '')
    const { startPi } = await import('../src/pi.mjs')
    await startPi(session)
  } finally {
    await disconnectSession(session)
  }
}

main(process.argv.slice(2)).catch(error => {
  err.error(error.message)
  process.exitCode = 1
})
