import assert from 'node:assert/strict'
import { spawn } from 'node:child_process'
import { once } from 'node:events'
import { mkdir, mkdtemp, rm, writeFile } from 'node:fs/promises'
import { createServer } from 'node:http'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { setTimeout as delay } from 'node:timers/promises'
import { fileURLToPath } from 'node:url'
import { test } from 'node:test'

import { savePrivate } from '../src/client.mjs'

const id = '22650ed07f4c43149d5f5c8b90dffceb'
const turnId = 'trn_test'
const key = 'dz_key_test_device_for_local_fixture'
const model = 'test-model'
const prompt = 'Hello from the browser'
const answer = 'Hello from the named CLI'
const usage = { input: 1, output: 1, cacheRead: 0, cacheWrite: 0, totalTokens: 2, cost: { input: 0, output: 0, cacheRead: 0, cacheWrite: 0, total: 0 } }

async function until (condition, ms = 15_000) {
  const deadline = Date.now() + ms
  while (!condition() && Date.now() < deadline) await delay(25)
  assert.ok(condition(), 'condition did not become true')
}

test('the listener starts a separate native Pi session and syncs tool previews by default', { timeout: 35_000 }, async t => {
  const root = await mkdtemp(join(tmpdir(), 'denkzeug listener '))
  let requested = false, connected = false, ready = false, finished = false, sessionClosed = false
  let modelRequests = 0, chatBoots = 0
  const toolCall = { type: 'toolCall', id: 'tool-fixture', name: 'read', arguments: { path: 'fixture.txt' } }
  const fileText = 'Text from the CLI working directory'
  await writeFile(join(root, 'fixture.txt'), fileText)
  const deltas = [], toolEvents = []
  const errors = []
  const server = createServer(async (req, res) => {
    const reply = (value = {}, status = 200) => res.writeHead(status, { 'Content-Type': 'application/json' }).end(JSON.stringify(value))
    try {
      const url = new URL(req.url, 'http://localhost')
      const route = url.pathname.replace('/api/cli/v1', '')
      let raw = ''
      for await (const chunk of req) raw += chunk
      const body = raw ? JSON.parse(raw) : {}
      assert.equal(req.headers.authorization, `Bearer ${key}`)
      if (route === '/listener/poll') {
        assert.equal(body.name, 'home-server-1')
        connected = true
        return reply({ work: requested && !ready ? { id, agent_id: 'test-agent' } : null })
      }
      if (route === '/sessions') {
        chatBoots++
        assert.equal(body.session_id.replaceAll('-', ''), id)
        assert.equal(body.agent_id, 'test-agent')
        assert.equal(body.device_name, 'home-server-1')
        assert.equal(body.browser, true)
        return reply({ chat_id: 'ch_test', agent_id: 'test-agent', agent_name: 'Test agent', model,
          tools: [], output_actions: [], supports_tool_details: true, models: [{ id: model, name: 'Fixture model', supports_reasoning: false }] })
      }
      if (route === `/listener/launches/${id}`) {
        assert.equal(body.ready, true)
        ready = true
        return reply({}, 204)
      }
      if (route === '/sessions/ch_test/poll') return reply(ready && !modelRequests && url.searchParams.get('idle') === 'true'
        ? { prompt: { turn_id: turnId, text: prompt } } : {})
      if (route === '/sessions/ch_test/v1/messages') {
        assert.equal(req.headers['x-denkzeug-turn'], turnId)
        assert.ok(JSON.stringify(body.context.messages).includes(prompt))
        modelRequests++
        if (modelRequests === 2) assert.ok(JSON.stringify(body.context.messages).includes(fileText))
        const events = modelRequests === 1
          ? [{ type: 'start' }, { type: 'toolcall_start', contentIndex: 0, id: toolCall.id, toolName: toolCall.name },
              { type: 'toolcall_end', contentIndex: 0, toolCall }, { type: 'done', reason: 'toolUse', usage }]
          : [{ type: 'start' }, { type: 'text_start', contentIndex: 0 },
              { type: 'text_delta', contentIndex: 0, delta: answer }, { type: 'text_end', contentIndex: 0, content: answer },
              { type: 'done', reason: 'stop', usage }]
        res.writeHead(200, { 'Content-Type': 'text/event-stream' })
        return res.end(events.map(event => `data: ${JSON.stringify(event)}\n\n`).join(''))
      }
      if (route === `/sessions/ch_test/turns/${turnId}/events`) {
        for (const event of body.events) {
          if (event.type === 'tool' || event.type === 'tool_done') toolEvents.push(event)
          if (event.type === 'delta') deltas.push(event.text)
          if (event.type === 'finish') { assert.equal(event.error, false); finished = true }
        }
        return reply({ ack: body.events.at(-1).seq })
      }
      if (req.method === 'DELETE' && ['/sessions/ch_test', '/listener'].includes(route)) {
        if (route.endsWith('ch_test')) sessionClosed = true
        return reply({}, 204)
      }
      assert.fail(`Unexpected request: ${req.method} ${route}`)
    } catch (error) {
      errors.push(error)
      reply({}, 500)
    }
  })
  await new Promise(resolve => server.listen(0, '127.0.0.1', resolve))
  t.after(async () => {
    server.closeAllConnections()
    await new Promise(resolve => server.close(resolve))
    await rm(root, { recursive: true, force: true })
  })
  // The launcher reads credentials from its real managed home; isolate it from the test user's home.
  const home = join(root, 'home')
  await mkdir(join(home, '.denkzeug-cli'), { recursive: true })
  await savePrivate(join(home, '.denkzeug-cli', 'connection.json'), { origin: `http://127.0.0.1:${server.address().port}`, key })
  const proc = spawn(process.execPath, [fileURLToPath(new URL('../bin/denkzeug.mjs', import.meta.url)), 'listen', '--name', 'home-server-1'], {
    cwd: root, env: { ...process.env, HOME: home, USERPROFILE: home }, stdio: ['pipe', 'pipe', 'pipe']
  })
  const closed = once(proc, 'close')
  let logs = ''
  proc.stdout.on('data', data => { logs += data })
  proc.stderr.on('data', data => { logs += data })
  try {
    await until(() => connected || errors.length)
    requested = true
    await until(() => finished || errors.length)
    assert.deepEqual(errors, [])
    assert.equal(chatBoots, 1)
    assert.equal(modelRequests, 2)
    assert.equal(deltas.join(''), answer)
    assert.deepEqual(toolEvents.map(event => event.type), ['tool', 'tool_done'])
    const [start, done] = toolEvents
    assert.equal(start.name, 'read')
    assert.deepEqual(start.args, toolCall.arguments)
    assert.equal(done.call_id, start.call_id)
    assert.equal(done.error, false)
    assert.equal(done.text, fileText)
    assert.match(logs, /Session ready · denkzeug resume ch_test/)
    assert.doesNotMatch(logs, /dz_key_/)
  } catch (error) {
    throw new Error(`${error.message}\nCLI output:\n${logs}`, { cause: error })
  } finally {
    proc.stdin.end()
    proc.kill('SIGTERM')
    await closed
  }
  if (process.platform !== 'win32') assert.equal(sessionClosed, true)
})
