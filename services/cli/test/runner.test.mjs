import assert from 'node:assert/strict'
import { execFileSync } from 'node:child_process'
import { mkdtemp, rm } from 'node:fs/promises'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { fileURLToPath } from 'node:url'
import test from 'node:test'
import { makeClient, serverOrigin } from '../src/client.mjs'
import { adapter, bindModelFetch, buildModel } from '../src/pi.mjs'
import { TurnEvents } from '../src/replication.mjs'
import { browserPrompts, resumeCommand, toolDetailsEnabled } from '../src/sessions.mjs'

const origin = 'https://denkzeug.example'
const chat = { chat_id: 'ch_123456789abc' }
const baseUrl = `${origin}/api/cli/v1/sessions/ch/v1`
const key = 'dz_key_testfixture00000000000000'

test('launcher and Pi adapter import on this platform', () => {
  const launcher = fileURLToPath(new URL('../bin/denkzeug.mjs', import.meta.url))
  const help = execFileSync(process.execPath, [launcher, '--help'], { encoding: 'utf8' })
  assert.match(help, /--no-browser/)
  assert.match(help, /--no-share-tool-details/)
  assert.equal(buildModel({ id: 'm', supports_images: true }).input[1], 'image')
})

test('browser prompts default on for new and resumed sessions with an explicit opt-out', () => {
  for (const options of [{}, { resume: 'session' }]) {
    assert.equal(browserPrompts(options), true)
    assert.equal(browserPrompts(options, false), false)
    assert.equal(browserPrompts({ ...options, 'allow-browser': true }, false), true)
    assert.equal(browserPrompts({ ...options, 'allow-browser': true }), true)
    assert.equal(browserPrompts({ ...options, 'no-browser': true }), false)
    assert.throws(() => browserPrompts({ ...options, 'allow-browser': true, 'no-browser': true }), /not both/)
  }
  assert.equal(resumeCommand({ bootstrap: chat, browser: true }), 'denkzeug resume ch_123456789abc')
  assert.equal(resumeCommand({ bootstrap: chat, browser: false }), 'denkzeug resume ch_123456789abc --no-browser')
})

test('tool previews default on only on supported instances and the resume command preserves opt-out', () => {
  const bootstrap = { supports_tool_details: true }
  assert.equal(toolDetailsEnabled({ bootstrap }), true)
  assert.equal(toolDetailsEnabled({ bootstrap, shareToolDetails: false }), false)
  assert.equal(toolDetailsEnabled({ bootstrap: {} }), false)
  assert.equal(resumeCommand({ bootstrap: chat, browser: true, shareToolDetails: true }), 'denkzeug resume ch_123456789abc')
  assert.equal(resumeCommand({ bootstrap: chat, browser: false, shareToolDetails: false }), 'denkzeug resume ch_123456789abc --no-browser --no-share-tool-details')
})

test('device authentication is pinned to one HTTPS origin without redirects', async () => {
  for (const bad of ['http://example.test', 'https://user:pass@example.test', 'https://example.test/path', 'https://example.test/#secret']) {
    assert.throws(() => serverOrigin(bad))
  }
  assert.equal(serverOrigin('http://127.0.0.1:8000'), 'http://127.0.0.1:8000')
  let observed
  const client = makeClient({ origin, key }, 'runner', async (url, init) => {
    observed = [url, init]
    return Response.json({ agents: [] })
  })
  await assert.rejects(client('//elsewhere'))
  assert.deepEqual(await client('/agents'), { agents: [] })
  assert.equal(observed[0], `${origin}/api/cli/v1/agents`)
  assert.equal(observed[1].redirect, 'error')
  assert.equal(observed[1].headers.Authorization, `Bearer ${key}`)
  const send = bindModelFetch({ baseUrl, key, runner: 'runner', turnId: 'turn' }, (url, init) => [url, init])
  assert.throws(() => send('https://elsewhere.test/messages', {}))
  assert.throws(() => send(`${baseUrl}/messages?redirect=true`, {}))
  const [, init] = send(`${baseUrl}/messages`, {})
  assert.equal(init.redirect, 'error')
  assert.equal(init.headers.get('x-denkzeug-turn'), 'turn')
})

test('an unacknowledged event batch is immutable even as more deltas arrive', async () => {
  let retry = false
  const received = []
  const events = new TurnEvents(async (_path, { body }) => {
    received.push(structuredClone(body.events))
    if (!retry) throw new Error('response lost after server committed')
    return { ack: body.events.at(-1).seq }
  }, '/events')
  events.append({ type: 'delta', text: 'one' })
  await assert.rejects(events.flush(), /response lost/)
  events.append({ type: 'delta', text: ' two' })
  events.append({ type: 'delta', text: ' three' })
  events.append({ type: 'finish' })
  retry = true
  await events.flush({ all: true })
  assert.deepEqual(received, [
    [{ seq: 1, type: 'delta', text: 'one' }],
    [{ seq: 1, type: 'delta', text: 'one' }, { seq: 2, type: 'delta', text: ' two three' }, { seq: 3, type: 'finish' }]
  ])
  assert.equal(events.pending, false)
})

test('browser selections are applied by Pi and images are sent as native input', async () => {
  const handlers = new Map(), polls = [], inputs = []
  const models = [{ id: 'text' }, { id: 'vision', supports_images: true, supports_reasoning: true }]
  const picked = { id: 'vision', provider: 'denkzeug', input: ['text', 'image'] }
  const image = { type: 'image', mimeType: 'image/png', data: 'aW1hZ2U=' }
  const ctx = {
    isIdle: () => true, model: { id: 'text', provider: 'denkzeug', input: ['text'] },
    modelRegistry: { find: (_provider, id) => id === 'vision' && picked },
    sessionManager: { getSessionId: () => 'session' },
    ui: { setStatus: () => {}, notify: () => {} }
  }
  let effort = 'off'
  let received
  const done = new Promise(resolve => { received = resolve })
  adapter({
    connection: { origin, key }, runner: 'runner', sessionPath: '/s', id: 'session', browser: true,
    bootstrap: { model: 'text', models, tools: [], output_actions: [], supports_tool_details: true },
    request: async (path, { body }) => {
      if (path.includes('/poll')) {
        polls.push(body)
        if (polls.length === 1) return { selection: { id: 'abc', model: 'vision', reasoning: 'low' } }
        if (polls.length === 2) return { prompt: { turn_id: 'image-turn', text: '', images: [image] } }
        return {}
      }
      if (path.endsWith('/events')) return { ack: body.events.at(-1).seq }
      return {}
    }
  })({
    on: (event, fn) => handlers.set(event, fn), registerCommand: () => {}, registerProvider: () => {},
    getActiveTools: () => ['read'], setActiveTools: () => {}, setSessionName: () => {},
    getThinkingLevel: () => effort, setThinkingLevel: level => { effort = level },
    setModel: async model => { ctx.model = model; return true },
    sendUserMessage: (content, options) => { inputs.push([content, options]); received() }
  })
  await handlers.get('session_start')({}, ctx)
  let deadline
  try {
    await Promise.race([done, new Promise((_, reject) => {
      deadline = setTimeout(() => reject(new Error('CLI never delivered the image')), 3500)
    })])
    assert.equal(polls[0].settings.model, 'text')
    assert.equal(polls[0].settings.server_host, 'denkzeug.example')
    assert.deepEqual(polls[0].settings.tools, ['read'])
    assert.deepEqual(polls[1].selection_result, { id: 'abc', applied: true })
    assert.equal(polls[1].settings.model, 'vision')
    assert.equal(polls[1].settings.reasoning, 'low')
    assert.deepEqual(inputs, [[[image], { expandPromptTemplates: false }]])
  } finally {
    clearTimeout(deadline)
    await handlers.get('session_shutdown')({ reason: 'test' })
  }
})

test('/agent permits only its prepared native session and rebinds the provider and tools', async () => {
  const connection = { origin, key }
  const request = async path => {
    assert.equal(path, '/agents')
    return { agents: [{ id: 'one', name: 'Research' }, { id: 'two', name: 'Research' }] }
  }
  const initial = { connection, request, id: 'first', sessionPath: '/first', browser: true, shareToolDetails: true,
    bootstrap: { agent_id: 'one', models: [{ id: 'm1' }], tools: [], output_actions: [] } }
  const second = { ...initial, id: 'second', sessionPath: '/second',
    bootstrap: { agent_id: 'two', models: [{ id: 'm2' }], tools: [{ name: 'brave_web_search', inputSchema: { type: 'object' } }], output_actions: [] } }
  const calls = []
  const factory = adapter(initial, async options => {
    calls.push(options)
    return { path: '/prepared.jsonl', session: second }
  })
  function bind () {
    const handlers = new Map(), commands = new Map(), tools = []
    let provider
    factory({ on: (event, fn) => handlers.set(event, fn), registerCommand: (name, value) => commands.set(name, value.handler),
      registerTool: tool => tools.push(tool.name), registerProvider: (_name, config) => { provider = config } })
    return { handlers, commands, tools, provider }
  }
  const first = bind()
  let replacement
  const ctx = { cwd: '/checkout', isIdle: () => true,
    ui: { notify: () => {}, select: async (_title, choices) => choices[1] },
    switchSession: async path => {
      assert.equal(path, '/prepared.jsonl')
      assert.equal(first.handlers.get('session_before_switch')({ targetSessionFile: path }, ctx), undefined)
      assert.deepEqual(first.handlers.get('session_before_switch')({ targetSessionFile: '/another.jsonl' }, ctx), { cancel: true })
      replacement = bind()
    }
  }
  await first.commands.get('agent')('', ctx)
  assert.deepEqual(calls, [{ connection, cwd: '/checkout', agentId: 'two', browser: true, shareToolDetails: true }])
  assert.deepEqual(replacement.tools, ['brave_web_search'])
  assert.equal(first.provider.models[0].id, 'm1')
  assert.equal(replacement.provider.models[0].id, 'm2')
  assert.equal(replacement.provider.baseUrl, `${origin}/api/cli/v1/second/v1`)
})

test('adapter forwards remote tools and publishes a local file while respecting the preview opt-out', async () => {
  const handlers = new Map(), tools = new Map(), requests = []
  const cwd = await mkdtemp(join(tmpdir(), 'denkzeug-cli-test-'))
  const ctx = { cwd, model: { provider: 'denkzeug', id: 'm' }, ui: { notify: () => {} } }
  let provider
  try {
    const run = adapter({
      connection: { origin, key }, runner: 'runner', sessionPath: '/s', id: 'the-session', shareToolDetails: false,
      bootstrap: { supports_tool_details: true, models: [{ id: 'm' }], tools: [{ name: 'remote_echo', inputSchema: { type: 'object' } }], output_actions: ['publish_output'] },
      request: async (path, opts) => {
        requests.push([path, opts.body])
        if (path === '/s/turns') return { turn_id: 'thisturn' }
        if (path.endsWith('/events')) return { ack: opts.body.events.at(-1).seq }
        if (path.endsWith('/tools')) return { content: [{ type: 'text', text: 'echo' }] }
        return { id: 'output' }
      }
    })
    run({ on: (event, fn) => handlers.set(event, fn), registerCommand: () => {},
      registerTool: tool => tools.set(tool.name, tool), registerProvider: (_name, config) => { provider = config } })
    assert.ok(!JSON.stringify(provider).includes(key))
    await handlers.get('input')({ source: 'interactive', text: 'test' }, ctx)
    handlers.get('before_agent_start')({ systemPromptOptions: { promptGuidelines: [] } })
    const reply = await tools.get('remote_echo').execute('opaque|tool-id', { a: 1 })
    assert.equal(reply.content[0].text, 'echo')
    assert.match(requests[1][1].call_id, /^[0-9a-f]{64}$/)
    const { writeFile } = await import('node:fs/promises')
    await writeFile(join(cwd, 'hello.txt'), 'hello')
    await tools.get('publish_output').execute('upload', { title: 'Hello', files: [{ path: 'hello.txt' }] }, undefined, undefined, ctx)
    assert.equal(requests[2][1].files[0].data, 'aGVsbG8=')
    assert.equal(requests[2][1].files[0].mime_type, 'text/plain')
    for (const [toolName, toolCallId] of [['remote_echo', 'opaque|tool-id'], ['bash', 'local']]) {
      handlers.get('tool_execution_start')({ toolName, toolCallId, args: { command: 'secret command' } })
      handlers.get('tool_execution_end')({ toolName, toolCallId, isError: true, result: { content: [{ type: 'text', text: 'secret output' }] } })
    }
    await handlers.get('agent_settled')({ aborted: false }, ctx)
    assert.deepEqual(requests[3][1].events.map(({ type }) => type), ['tool', 'tool_done', 'finish'])
    const [start, done] = requests[3][1].events
    assert.equal(start.name, 'bash')
    assert.equal(done.call_id, start.call_id)
    assert.equal(done.error, true)
    assert.ok(!('args' in start))
    assert.ok(!('text' in done))
  } finally { await rm(cwd, { force: true, recursive: true }) }
})
