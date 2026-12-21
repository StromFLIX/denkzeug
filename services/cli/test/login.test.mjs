import assert from 'node:assert/strict'
import { spawn } from 'node:child_process'
import { cp, mkdir, mkdtemp, readFile, rm, writeFile } from 'node:fs/promises'
import { createServer } from 'node:http'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import test from 'node:test'
import { fileURLToPath } from 'node:url'

const launcher = fileURLToPath(new URL('../bin/denkzeug.mjs', import.meta.url))
const key = 'dz_key_loginfixture000000000000'

function run (home, args, { entry = launcher, input = '', interactive = false } = {}) {
  // Set the TTY flags for resume without a platform-specific pseudo-terminal.
  const tty = 'data:text/javascript,process.stdin.isTTY=true;process.stdout.isTTY=true'
  const child = spawn(process.execPath, [...(interactive ? ['--import', tty] : []), entry, ...args], {
    env: { ...process.env, HOME: home, USERPROFILE: home, FORCE_COLOR: '1' },
    stdio: 'pipe', timeout: 5000
  })
  let stdout = '', stderr = ''
  child.stdout.setEncoding('utf8').on('data', chunk => { stdout += chunk })
  child.stderr.setEncoding('utf8').on('data', chunk => { stderr += chunk })
  child.stdin.end(`${input}\n`)
  return new Promise((resolve, reject) => {
    child.once('error', reject)
    child.once('close', status => resolve({ status, stdout, stderr }))
  })
}

async function fixture (t) {
  const home = await mkdtemp(join(tmpdir(), 'denkzeug-login-'))
  t.after(() => rm(home, { force: true, recursive: true }))
  return home
}

async function instance (t, token, name, reference) {
  const requests = []
  const sessionRequests = []
  const server = createServer(async (request, response) => {
    const authorized = request.headers.authorization === `Bearer ${token}`
    requests.push({ path: request.url, authorized })
    if (authorized && request.url === '/api/cli/v1/sessions') {
      let body = ''
      for await (const chunk of request) body += chunk
      sessionRequests.push(JSON.parse(body))
    }
    const agents = request.url === '/api/cli/v1/agents'
    if (authorized && reference && request.url === `/api/cli/v1/sessions/${reference.chatId}`) {
      response.writeHead(200, { 'Content-Type': 'application/json' })
      response.end(JSON.stringify({ session_id: reference.id }))
      return
    }
    response.writeHead(!authorized ? 401 : agents ? 200 : 403, { 'Content-Type': 'application/json' })
    response.end(JSON.stringify(!authorized ? { detail: 'Key rejected.' }
      : agents ? { agents: [{ id: name, name }] } : { detail: 'Stopped before opening Pi.' }))
  })
  t.after(() => new Promise(resolve => server.close(resolve)))
  await new Promise((resolve, reject) => server.once('error', reject).listen(0, '127.0.0.1', resolve))
  return { origin: `http://127.0.0.1:${server.address().port}`, requests, sessionRequests }
}

test('piped API-key login stays plain and does not print the credential', async t => {
  const home = await fixture(t)
  const { origin } = await instance(t, key, 'First')
  const failure = await run(home, ['login', origin], { input: 'dz_key_wrongfixture000000000000' })
  assert.deepEqual(failure, { status: 1, stdout: '', stderr: 'Denkzeug: Key rejected.\n' })
  const success = await run(home, ['login', origin], { input: key })
  assert.deepEqual(success, { status: 0, stdout: `Connected to ${origin}. Run denkzeug to start.\n`, stderr: '' })
  assert.deepEqual(await run(home, ['agents']), { status: 0, stdout: 'First\tFirst\n', stderr: '' })
})

test('login --open requires a terminal and starts a session after sign-in', async t => {
  const home = await fixture(t)
  const { origin, requests } = await instance(t, key, 'First')
  const args = ['login', origin, '--open']
  const piped = await run(home, args, { input: key })
  assert.equal(piped.status, 1)
  assert.match(piped.stderr, /interactive terminal/)
  assert.deepEqual(requests, [])
  const refused = await run(home, args, { input: 'dz_key_wrongfixture000000000000', interactive: true })
  assert.equal(refused.status, 1)
  assert.match(refused.stderr, /Key rejected/)
  assert.deepEqual(requests.splice(0), [{ path: '/api/cli/v1/agents', authorized: false }])
  // The fixture rejects session creation, so no real Pi UI or model is needed.
  const opened = await run(home, args, { input: key, interactive: true })
  assert.equal(opened.status, 1)
  assert.match(opened.stdout, /Signed in/)
  assert.doesNotMatch(opened.stdout, /Next:/)
  assert.match(opened.stderr, /Stopped before opening Pi/)
  assert.deepEqual(requests, [
    { path: '/api/cli/v1/agents', authorized: true },
    { path: '/api/cli/v1/sessions', authorized: true }
  ])
  assert.equal((await run(home, ['agents'])).stdout, 'First\tFirst\n')
})

test('an installed CLI switches only after verification and resumes on the original instance', async t => {
  const home = await fixture(t)
  const id = '12345678-1234-1234-1234-123456789abc'
  const chatId = 'ch_123456789abc'
  const first = await instance(t, key, 'Installer default', { id, chatId })
  const otherKey = 'dz_key_otherfixture000000000000'
  const second = await instance(t, otherKey, 'Other instance')
  const install = join(home, 'install')
  for (const dir of ['bin', 'src']) {
    await cp(new URL(`../${dir}/`, import.meta.url), join(install, dir), { recursive: true })
  }
  const binding = join(install, 'instance.json')
  await writeFile(binding, JSON.stringify({ origin: first.origin }))
  const root = join(home, '.denkzeug-cli')
  const session = join(root, 'sessions', id)
  await mkdir(session, { recursive: true })
  const original = JSON.stringify({ origin: first.origin, key })
  await writeFile(join(root, 'connection.json'), original) // Legacy login.
  await writeFile(join(session, 'connection.json'), JSON.stringify({ origin: first.origin, cwd: home }))
  const cli = (args, options) => run(home, args, { entry: join(install, 'bin', 'denkzeug.mjs'), ...options })

  assert.equal((await cli(['agents'])).stdout, 'Installer default\tInstaller default\n')
  assert.equal((await cli(['login', second.origin], { input: key })).status, 1)
  assert.equal((await cli(['agents'])).stdout, 'Installer default\tInstaller default\n')
  assert.equal((await cli(['login', second.origin], { input: otherKey })).status, 0)
  assert.equal((await cli(['agents'])).stdout, 'Other instance\tOther instance\n')
  const secondRequests = second.requests.length
  const connectRequest = { path: '/api/cli/v1/sessions', authorized: true }
  const lookupRequest = { path: `/api/cli/v1/sessions/${chatId}`, authorized: true }
  let count = first.requests.length
  const verifyResume = async args => {
    const resumed = await cli([...args, '--no-browser'], { interactive: true })
    assert.equal(resumed.status, 1)
    assert.match(resumed.stderr, /Stopped before opening Pi/)
    const body = first.sessionRequests.at(-1)
    assert.equal(body.session_id, id)
    assert.equal(body.resume, true)
    assert.equal(body.browser, false)
  }
  await verifyResume(['--resume', id])
  assert.deepEqual(first.requests.slice(count), [connectRequest])

  count = first.requests.length
  await verifyResume(['resume', chatId])
  assert.deepEqual(first.requests.slice(count), [lookupRequest, connectRequest])

  const metadata = join(session, 'connection.json')
  await writeFile(metadata, JSON.stringify({ origin: first.origin, cwd: home, chat_id: chatId }))
  count = first.requests.length
  await verifyResume(['--resume', chatId])
  assert.deepEqual(first.requests.slice(count), [connectRequest])

  // An unrelated local UUID does not let us start the remote chat without its files.
  await rm(session, { recursive: true })
  const otherSession = join(root, 'sessions', '87654321-4321-4321-4321-123456789abc')
  await mkdir(otherSession)
  await writeFile(join(otherSession, 'connection.json'), JSON.stringify({ origin: first.origin, cwd: home }))
  count = first.requests.length
  const missing = await cli(['resume', chatId], { interactive: true })
  assert.equal(missing.status, 1)
  assert.match(missing.stderr, /No matching local session/)
  assert.deepEqual(first.requests.slice(count), [lookupRequest])
  assert.equal(second.requests.length, secondRequests)
  assert.equal((await cli(['agents'])).stdout, 'Other instance\tOther instance\n')

  assert.equal((await cli(['logout'])).status, 0)
  assert.equal((await cli(['agents'])).status, 1)
  assert.equal(await readFile(join(root, 'connection.json'), 'utf8'), original)
  assert.deepEqual(JSON.parse(await readFile(binding, 'utf8')), { origin: first.origin })
  assert.equal((await cli(['login', first.origin], { input: key })).status, 0)
  assert.equal((await cli(['logout'])).status, 0)
  await assert.rejects(readFile(join(root, 'connection.json')), { code: 'ENOENT' })
})
