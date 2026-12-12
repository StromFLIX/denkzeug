import assert from 'node:assert/strict'
import { spawn } from 'node:child_process'
import { mkdtemp, readFile, rm } from 'node:fs/promises'
import { createServer } from 'node:http'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import test from 'node:test'
import { fileURLToPath } from 'node:url'

const launcher = fileURLToPath(new URL('../bin/denkzeug.mjs', import.meta.url))
const key = 'dz_key_loginfixture000000000000'

function login (origin, home, input) {
  const child = spawn(process.execPath, [launcher, 'login', origin], {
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

test('piped API-key login stays plain and does not print the credential', async t => {
  const home = await mkdtemp(join(tmpdir(), 'denkzeug-login-'))
  t.after(() => rm(home, { force: true, recursive: true }))
  const server = createServer((request, response) => {
    const allowed = request.url === '/api/cli/v1/agents' && request.headers.authorization === `Bearer ${key}`
    response.writeHead(allowed ? 200 : 401, { 'Content-Type': 'application/json' })
    response.end(JSON.stringify(allowed ? { agents: [] } : { detail: 'Key rejected.' }))
  })
  t.after(() => new Promise(resolve => server.close(resolve)))
  await new Promise((resolve, reject) => server.once('error', reject).listen(0, '127.0.0.1', resolve))
  const origin = `http://127.0.0.1:${server.address().port}`
  const failure = await login(origin, home, 'dz_key_wrongfixture000000000000')
  assert.deepEqual(failure, { status: 1, stdout: '', stderr: 'Denkzeug: Key rejected.\n' })
  const success = await login(origin, home, key)
  assert.deepEqual(success, { status: 0, stdout: `Connected to ${origin}. Run denkzeug to start.\n`, stderr: '' })
  const saved = JSON.parse(await readFile(join(home, '.denkzeug-cli', 'connection.json'), 'utf8'))
  assert.ok(saved.origin === origin && saved.key === key)
})
