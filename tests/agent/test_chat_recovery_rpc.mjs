// Real Pi RPC + the production runner, with a loopback-only model. No provider
// keys, paid calls or Docker: prove that the tool history and workspace survive.
import { appEventFields } from '../../images/pi-base/mcp-app-events.mjs'
import assert from 'node:assert/strict'
import { spawn as spawnChild, spawnSync } from 'node:child_process'
import { once } from 'node:events'
import { mkdtemp, mkdir, readFile, rm, writeFile } from 'node:fs/promises'
import { createServer } from 'node:http'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { fileURLToPath } from 'node:url'
import { test } from 'node:test'
import { runInNewContext } from 'node:vm'
import { createChatControl } from '../../images/pi-base/chat-control.mjs'
import { prepareFiles, fileReferences } from '../../images/pi-base/chat-files.mjs'
import { createChatRecovery } from '../../images/pi-base/chat-recovery.mjs'

const piAvailable = spawnSync('pi', ['--version']).status === 0
const source = (await readFile(new URL('../../images/pi-base/agent-run.mjs', import.meta.url), 'utf8'))
  .replace(/^import .*;\n/gm, '')

for (const outcome of ['recovered', 'exhausted', 'permanent', 'compaction', 'SIGTERM', 'SIGKILL']) {
  test(`real RPC ${outcome}: completed tool runs once and continuation retains its result`, { skip: !piAvailable, timeout: 30000 }, async () => {
    const dir = await mkdtemp(join(tmpdir(), 'pi-chat-recovery-'))
    const operation = join(dir, 'operation.txt')
    const requests = [], output = []
    let child, stderr = ''
    const server = createServer(async (req, res) => {
      let raw = ''
      for await (const chunk of req) raw += chunk
      const request = JSON.parse(raw)
      requests.push(request)
      if (requests.length === 2 && outcome.startsWith('SIG')) {
        // Isolate process termination: resetting the model connection here can
        // win the race and report a model error before Pi handles the signal.
        child.once('close', () => res.destroy())
        child.kill(outcome)
        return
      }
      if (requests.length > 1 && outcome !== 'compaction' && !(outcome === 'recovered' && requests.length === 3)) {
        res.writeHead(outcome === 'permanent' ? 403 : 503, { 'content-type': 'application/json' })
        res.end(JSON.stringify({ error: { message: outcome === 'permanent' ? 'Permission denied' : 'Service unavailable' } }))
        return
      }
      res.writeHead(200, { 'content-type': 'text/event-stream' })
      const chunk = (delta, finish_reason = null) => res.write(`data: ${JSON.stringify({
        id: `response-${requests.length}`, object: 'chat.completion.chunk', model: 'test-model',
        choices: [{ index: 0, delta, finish_reason }]
      })}\n\n`)
      chunk({ role: 'assistant', content: '' })
      if (requests.length === 1) {
        chunk({ tool_calls: [{ index: 0, id: 'write-once', type: 'function', function: {
          name: 'bash', arguments: JSON.stringify({ command: `printf 'once\\n' >> '${operation}'; printf 'operation-complete'` })
        } }] })
        chunk({}, 'tool_calls')
      } else {
        chunk({ content: outcome === 'compaction' ? 'Incomplete checkpoint' : 'Resumed from the completed tool without repeating it.' })
        chunk({}, outcome === 'compaction' ? 'length' : 'stop')
      }
      if (outcome === 'compaction' && requests.length === 1) {
        res.write(`data: ${JSON.stringify({ id: 'usage', object: 'chat.completion.chunk', choices: [],
          usage: { prompt_tokens: 20000, completion_tokens: 100, total_tokens: 20100 } })}\n\n`)
      }
      res.end('data: [DONE]\n\n')
    })
    try {
      server.listen(0, '127.0.0.1')
      await once(server, 'listening')
      const config = join(dir, 'agent')
      await mkdir(config)
      // Force the terminal-failure path rather than let native retries conceal it.
      await writeFile(join(config, 'settings.json'), JSON.stringify({
        retry: { enabled: false, provider: { maxRetries: 0 } }, compaction: { keepRecentTokens: 1 }
      }))
      const provider = join(dir, 'provider.ts')
      await writeFile(provider, `export default function (pi) {
        pi.registerProvider('nautionette', {
          baseUrl: 'http://127.0.0.1:${server.address().port}/v1', apiKey: 'test', api: 'openai-completions',
          models: [{ id: 'test-model', name: 'Test model', reasoning: false, input: ['text'],
            cost: { input: 0, output: 0, cacheRead: 0, cacheWrite: 0 }, contextWindow: 32000, maxTokens: 2048 }]
        })
      }`)
      // Only file/system setup is isolated. Real commands, events, recovery logic
      // and the actual Pi subprocess are unchanged; no /workspace files are touched.
      await runInNewContext(source, {
        Buffer, console, appEventFields, createChatControl, createChatRecovery, prepareFiles, fileReferences,
        createTelemetry () { return { start () {}, end () {}, finish () {}, async flush () {} } },
        mkdirSync () {}, existsSync () { return false }, writeFileSync () {},
        preparePackages () { return {} }, projectEnvironment () { return {} }, contextUsage () { return null },
        listenForChatControl () { return { close () {} } },
        process: { env: { AGENT_JOB: Buffer.from(JSON.stringify({ chat_id: 'recovery-test',
          prompt: 'Perform the operation once, then report it.', model: 'test-model' })).toString('base64') },
        stdout: { write (line) { output.push(JSON.parse(line)) } } },
        spawn (command, args, options) {
          args = args.map(arg => arg.endsWith('/chat-compaction-extension.mjs')
            ? fileURLToPath(new URL('../../images/pi-base/chat-compaction-extension.mjs', import.meta.url)) : arg)
          child = spawnChild(command, [...args, '--no-extensions', '-e', provider,
            '--no-context-files', '--no-skills', '--no-prompt-templates'], {
            ...options, cwd: dir,
            env: { ...options.env, PATH: process.env.PATH, HOME: dir, PI_CODING_AGENT_DIR: config,
              PI_OFFLINE: '1', PI_TELEMETRY: '0' }
          })
          child.stderr.on('data', chunk => { stderr += chunk })
          return child
        }
      })
      const result = output.at(-1)
      assert.equal(result.type, 'result', stderr)
      assert.equal(result.ok, outcome === 'recovered', JSON.stringify(result) + stderr)
      assert.equal(requests.length, { recovered: 3, exhausted: 4, permanent: 2, compaction: 2, SIGTERM: 2, SIGKILL: 2 }[outcome])
      assert.equal(await readFile(operation, 'utf8'), 'once\n')
      assert.equal(output.filter(event => event.type === 'tool').length, 1)
      assert.equal(output.filter(event => event.type === 'tool_done').length, 1)
      assert.equal(output.filter(event => event.type === 'input_consumed').length, 0)
      assert.equal(output.filter(event => event.type === 'result').length, 1)
      assert.equal(output.filter(event => event.type === 'recovery').length, { recovered: 1, exhausted: 2, permanent: 0, compaction: 0, SIGTERM: 0, SIGKILL: 0 }[outcome])
      for (const request of requests.slice(2)) {
        assert.ok(request.messages.some(message => message.role === 'tool' && message.tool_call_id === 'write-once' && message.content.includes('operation-complete')))
        assert.ok(request.messages.some(message => message.role === 'user' && JSON.stringify(message.content).includes('automatic continuation')))
      }
      if (outcome === 'recovered') {
        assert.equal(result.text, 'Resumed from the completed tool without repeating it.')
        assert.equal(output.some(event => event.type === 'error'), false)
      } else if (outcome === 'compaction') {
        assert.match(result.error, /token cap/)
        assert.ok(!requests[1].tools?.length, 'the second request is native summarization, not more task work')
        assert.equal(output.filter(event => event.type === 'compaction' && event.state === 'started').length, 1)
        assert.equal(output.filter(event => event.type === 'compaction' && event.error).length, 1)
      } else if (outcome === 'exhausted') assert.match(result.error, /stopped after 2 attempt/)
      else if (outcome.startsWith('SIG')) {
        // Pi can handle SIGTERM and exit numerically; Node only reports a
        // signal when the OS actually terminates it. Both remain failures.
        if (result.signal) {
          assert.equal(result.signal, outcome)
          assert.equal(result.reason, 'pi_signal')
          assert.match(result.error, new RegExp(outcome))
        } else {
          assert.equal(outcome, 'SIGTERM')
          assert.notEqual(result.exit_code, null)
          assert.equal(result.reason, 'pi_incomplete', JSON.stringify(result))
        }
        assert.doesNotMatch(result.error, /exit null/)
      }
    } finally {
      if (child && child.exitCode === null && child.signalCode === null) {
        const closed = once(child, 'close'); child.kill(); await closed
      }
      server.closeAllConnections()
      await new Promise(resolve => server.close(resolve))
      await rm(dir, { recursive: true, force: true })
    }
  })
}

const piVersion = spawnSync('pi', ['--version'], { encoding: 'utf8' }).stdout?.trim() || '0.0.0'
const piSupportsOpaqueAndStreamErrorRetry = piAvailable && piVersion.localeCompare('1.7.0', undefined, { numeric: true }) >= 0

test('real RPC Copilot stream error + tier fallback: replays reasoning_opaque, retries HTTP 200 finish_reason:error natively, and falls back across tier models', { skip: !piSupportsOpaqueAndStreamErrorRetry, timeout: 30000 }, async () => {
  const dir = await mkdtemp(join(tmpdir(), 'pi-copilot-stream-error-'))
  const operation = join(dir, 'operation.txt')
  const requests = [], output = []
  let child, stderr = ''
  const server = createServer(async (req, res) => {
    let raw = ''
    for await (const chunk of req) raw += chunk
    const request = JSON.parse(raw)
    requests.push(request)
    res.writeHead(200, { 'content-type': 'text/event-stream' })
    const chunk = (delta, finish_reason = null) => res.write(`data: ${JSON.stringify({
      id: `response-${requests.length}`, object: 'chat.completion.chunk', model: request.model,
      choices: [{ index: 0, delta, finish_reason }]
    })}\n\n`)
    if (requests.length === 1) {
      chunk({ role: 'assistant', reasoning_text: 'Checking state first.', reasoning_opaque: 'opaque-sig-1' })
      chunk({ tool_calls: [{ index: 0, id: 'write-once', type: 'function', function: {
        name: 'bash', arguments: JSON.stringify({ command: `printf 'once\\n' >> '${operation}'; printf 'operation-complete'` })
      } }] })
      chunk({}, 'tool_calls')
    } else if (request.model === 'copilot/gemini-4-carbon') {
      // Simulate Copilot dropping the SSE stream mid-turn with HTTP 200 + finish_reason:"error"
      // across both the initial attempt and Pi's native retry.
      chunk({ role: 'assistant', content: null })
      chunk({ role: 'assistant', content: null }, 'error')
    } else {
      chunk({ role: 'assistant', content: 'Completed on tier fallback model without repeating the tool.' })
      chunk({}, 'stop')
    }
    res.end('data: [DONE]\n\n')
  })
  try {
    server.listen(0, '127.0.0.1')
    await once(server, 'listening')
    const config = join(dir, 'agent')
    await mkdir(config)
    await writeFile(join(config, 'settings.json'), JSON.stringify({
      retry: { enabled: true, maxRetries: 1, baseDelayMs: 50, provider: { maxRetries: 0 } }
    }))
    const provider = join(dir, 'provider.ts')
    await writeFile(provider, `export default function (pi) {
      pi.registerProvider('nautionette', {
        baseUrl: 'http://127.0.0.1:${server.address().port}/v1', apiKey: 'test', api: 'openai-completions',
        models: [
          { id: 'copilot/gemini-4-carbon', name: 'Gemini 4 Carbon', reasoning: true, input: ['text'],
            cost: { input: 0, output: 0, cacheRead: 0, cacheWrite: 0 }, contextWindow: 128000, maxTokens: 4096 },
          { id: 'copilot/gpt-6.2-sol', name: 'GPT-6.2 Sol', reasoning: true, input: ['text'],
            cost: { input: 0, output: 0, cacheRead: 0, cacheWrite: 0 }, contextWindow: 128000, maxTokens: 4096 }
        ]
      })
    }`)
    await runInNewContext(source, {
      Buffer, console, appEventFields, createChatControl, createChatRecovery, prepareFiles, fileReferences,
      createTelemetry () { return { start () {}, end () {}, finish () {}, async flush () {} } },
      mkdirSync () {}, existsSync () { return false }, writeFileSync () {},
      preparePackages () { return {} }, projectEnvironment () { return {} }, contextUsage () { return null },
      listenForChatControl () { return { close () {} } },
      process: { env: { AGENT_JOB: Buffer.from(JSON.stringify({
        chat_id: 'copilot-recovery-test',
        prompt: 'Perform the operation once, then report it.',
        model: 'copilot/gemini-4-carbon',
        model_fallbacks: [{ id: 'copilot/gpt-6.2-sol', name: 'GPT-6.2 Sol', api: 'openai-completions' }]
      })).toString('base64') },
      stdout: { write (line) { output.push(JSON.parse(line)) } } },
      spawn (command, args, options) {
        args = args.map(arg => arg.endsWith('/chat-compaction-extension.mjs')
          ? fileURLToPath(new URL('../../images/pi-base/chat-compaction-extension.mjs', import.meta.url)) : arg)
        child = spawnChild(command, [...args, '--no-extensions', '-e', provider,
          '--no-context-files', '--no-skills', '--no-prompt-templates'], {
          ...options, cwd: dir,
          env: { ...options.env, PATH: process.env.PATH, HOME: dir, PI_CODING_AGENT_DIR: config, PI_OFFLINE: '1' }
        })
        child.stderr.on('data', chunk => { stderr += chunk })
        return child
      }
    })
    const result = output.at(-1)
    assert.equal(result.type, 'result', stderr)
    assert.equal(result.ok, true, JSON.stringify(result) + stderr)
    assert.equal(result.text, 'Completed on tier fallback model without repeating the tool.')
    assert.equal(await readFile(operation, 'utf8'), 'once\n')
    // Request 1: tool call on primary; Request 2: post-tool on primary (replays reasoning_opaque);
    // Request 3: Pi native auto-retry on primary; Request 4: Denkzeug tier fallback to copilot/gpt-6.2-sol.
    assert.deepEqual(requests.map(r => r.model), [
      'copilot/gemini-4-carbon',
      'copilot/gemini-4-carbon',
      'copilot/gemini-4-carbon',
      'copilot/gpt-6.2-sol'
    ])
    const replayedAssistant = requests[1].messages.find(m => m.role === 'assistant')
    assert.equal(replayedAssistant.reasoning_text, 'Checking state first.')
    assert.equal(replayedAssistant.reasoning_opaque, 'opaque-sig-1')
    // Cross-model fallback must not leak Gemini's opaque signature to GPT.
    const fallbackAssistant = requests[3].messages.find(m => m.role === 'assistant')
    assert.equal(fallbackAssistant.reasoning_opaque, undefined)
    assert.equal(output.filter(e => e.type === 'status' && e.state === 'retrying').length, 1)
    assert.equal(output.filter(e => e.type === 'recovery' && e.fallback_model === 'copilot/gpt-6.2-sol').length, 1)
  } finally {
    if (child && child.exitCode === null && child.signalCode === null) {
      const closed = once(child, 'close'); child.kill(); await closed
    }
    server.closeAllConnections()
    await new Promise(resolve => server.close(resolve))
    await rm(dir, { recursive: true, force: true })
  }
})

test('real RPC adaptive fallback: native and fallback retries share a budget, with fast-fail probes', { skip: !piAvailable, timeout: 45000 }, async () => {
  const dir = await mkdtemp(join(tmpdir(), 'nautionette-adaptive-fallback-'))
  const source = (await readFile(new URL('../../images/pi-base/agent-run.mjs', import.meta.url), 'utf8'))
    .replace(/^#!.*\n/, '')
    .replace(/^import\s+[\s\S]*?from\s+["'][^"']+["'](?:\s+with\s+\{[^}]+\})?;\s*$/gm, '')
  let primaryShouldFail = true
  let allRoutesTimeOut = false
  let requests = []
  const server = createServer(async (req, res) => {
    const body = await new Promise(resolve => {
      let data = ''; req.on('data', chunk => { data += chunk }); req.on('end', () => resolve(data))
    })
    const parsed = JSON.parse(body)
    requests.push(parsed.model)
    if (allRoutesTimeOut) {
      res.writeHead(408, { 'Content-Type': 'application/json' })
      res.end(JSON.stringify({ error: { code: 'user_request_timeout', message: 'Timed out reading request body' } }))
      return
    }
    if (parsed.model === 'copilot/primary-model' && primaryShouldFail) {
      res.writeHead(503, { 'Content-Type': 'application/json' })
      res.end(JSON.stringify({ error: { message: '503 Service Unavailable' } }))
      return
    }
    res.writeHead(200, { 'Content-Type': 'text/event-stream' })
    const chunk = (delta, finish = null) => res.write(`data: ${JSON.stringify({
      id: 'chatcmpl-adaptive', object: 'chat.completion.chunk', created: 1, model: parsed.model,
      choices: [{ index: 0, delta, finish_reason: finish }]
    })}\n\n`)
    chunk({ role: 'assistant', content: `Answered by ${parsed.model}` })
    chunk({}, 'stop')
    res.end('data: [DONE]\n\n')
  })

  async function runOne(job, maxRetries = 3) {
    requests = []
    const output = []
    let stderr = ''
    let child
    const config = join(dir, 'agent')
    await mkdir(config, { recursive: true })
    await writeFile(join(config, 'settings.json'), JSON.stringify({
      retry: { enabled: true, maxRetries, baseDelayMs: 50, provider: { maxRetries: 0 } }
    }))
    const provider = join(dir, 'provider.ts')
    await writeFile(provider, `export default function (pi) {
      pi.registerProvider('nautionette', {
        baseUrl: 'http://127.0.0.1:${server.address().port}/v1', apiKey: 'test', api: 'openai-completions',
        models: [
          { id: 'copilot/primary-model', name: 'Primary', reasoning: false, input: ['text'],
            cost: { input: 0, output: 0, cacheRead: 0, cacheWrite: 0 }, contextWindow: 128000, maxTokens: 4096 },
          ...['fallback-model', 'unused-fallback'].map(id => ({ id: 'copilot/' + id, name: id, reasoning: false, input: ['text'],
            cost: { input: 0, output: 0, cacheRead: 0, cacheWrite: 0 }, contextWindow: 128000, maxTokens: 4096 }))
        ]
      })
    }`)
    try {
      await runInNewContext(source, {
        Buffer, console, appEventFields, createChatControl, createChatRecovery, prepareFiles, fileReferences,
        createTelemetry () { return { start () {}, end () {}, finish () {}, async flush () {} } },
        mkdirSync () {}, existsSync () { return false }, writeFileSync () {},
        preparePackages () { return {} }, projectEnvironment () { return {} }, contextUsage () { return null },
        listenForChatControl () { return { close () {} } },
        process: {
          env: { AGENT_JOB: Buffer.from(JSON.stringify(job)).toString('base64') },
          stdout: { write (line) { output.push(JSON.parse(line)) } }
        },
        spawn (command, args, options) {
          args = args.map(arg => arg.endsWith('/chat-compaction-extension.mjs')
            ? fileURLToPath(new URL('../../images/pi-base/chat-compaction-extension.mjs', import.meta.url)) : arg)
          child = spawnChild(command, [...args, '--no-extensions', '-e', provider,
            '--no-context-files', '--no-skills', '--no-prompt-templates'], {
            ...options, cwd: dir,
            env: { ...options.env, PATH: process.env.PATH, HOME: dir, PI_CODING_AGENT_DIR: config, PI_OFFLINE: '1' }
          })
          child.stderr.on('data', chunk => { stderr += chunk })
          return child
        }
      })
      return { output, requests: [...requests], stderr }
    } finally {
      if (child && child.exitCode === null && child.signalCode === null) {
        const closed = once(child, 'close'); child.kill(); await closed
      }
    }
  }

  try {
    server.listen(0, '127.0.0.1')
    await once(server, 'listening')

    // 1. Healthy primary fails initial attempt + 3 Pi retries (4 requests), then falls back.
    const run1 = await runOne({
      chat_id: 'adaptive-chat-1',
      prompt: 'Say hi.',
      model: 'copilot/primary-model',
      model_fallbacks: [{ id: 'copilot/fallback-model', name: 'Fallback', api: 'openai-completions' }],
    })
    assert.equal(run1.output.at(-1).ok, true, run1.stderr)
    assert.equal(run1.output.at(-1).text, 'Answered by copilot/fallback-model')
    assert.deepEqual(run1.requests, [
      'copilot/primary-model',
      'copilot/primary-model',
      'copilot/primary-model',
      'copilot/primary-model',
      'copilot/fallback-model',
    ])
    assert.equal(run1.output.filter(e => e.type === 'status' && e.state === 'retrying').length, 3)
    assert.equal(run1.output.filter(e => e.type === 'model_outcome' && e.model === 'copilot/primary-model' && e.ok === false).length, 4)
    assert.equal(run1.output.filter(e => e.type === 'model_outcome' && e.model === 'copilot/fallback-model' && e.ok === true).length, 1)

    // 2. Another chat knows primary already failed: tries primary ONCE (0 retries), then falls back.
    const run2 = await runOne({
      chat_id: 'adaptive-chat-2',
      prompt: 'Say hi again.',
      model: 'copilot/primary-model',
      model_fallbacks: [{ id: 'copilot/fallback-model', name: 'Fallback', api: 'openai-completions' }],
      fast_fail_models: ['copilot/primary-model'],
    })
    assert.equal(run2.output.at(-1).ok, true, run2.stderr)
    assert.equal(run2.output.at(-1).text, 'Answered by copilot/fallback-model')
    assert.deepEqual(run2.requests, [
      'copilot/primary-model',
      'copilot/fallback-model',
    ])
    assert.equal(run2.output.filter(e => e.type === 'status' && e.state === 'retrying').length, 0)
    assert.equal(run2.output.filter(e => e.type === 'model_outcome' && e.model === 'copilot/primary-model' && e.ok === false).length, 1)
    assert.equal(run2.output.filter(e => e.type === 'model_outcome' && e.model === 'copilot/fallback-model' && e.ok === true).length, 1)

    // 3. Primary recovers: probe succeeds on the first try and emits ok outcome without falling back.
    primaryShouldFail = false
    const run3 = await runOne({
      chat_id: 'adaptive-chat-3',
      prompt: 'Say hi once more.',
      model: 'copilot/primary-model',
      model_fallbacks: [{ id: 'copilot/fallback-model', name: 'Fallback', api: 'openai-completions' }],
      fast_fail_models: ['copilot/primary-model'],
    })
    assert.equal(run3.output.at(-1).ok, true, run3.stderr)
    assert.equal(run3.output.at(-1).text, 'Answered by copilot/primary-model')
    assert.deepEqual(run3.requests, ['copilot/primary-model'])
    assert.equal(run3.output.filter(e => e.type === 'model_outcome' && e.model === 'copilot/primary-model' && e.ok === true).length, 1)

    // Both routes fail with the incident's response. 1 initial request + 3 Pi
    // retries + 1 fallback; no fresh retries or further fallback on exhaustion.
    allRoutesTimeOut = true
    const run4 = await runOne({
      chat_id: 'adaptive-chat-4',
      prompt: 'Say hi.',
      model: 'copilot/primary-model',
      model_fallbacks: ['fallback-model', 'unused-fallback'].map(id => ({ id: 'copilot/' + id })),
    })
    assert.deepEqual(run4.requests, [
      ...Array(4).fill('copilot/primary-model'), 'copilot/fallback-model',
    ])
    assert.equal(run4.output.at(-1).ok, false, run4.stderr)
    assert.match(run4.output.at(-1).error, /user_request_timeout/)
    assert.match(run4.output.at(-1).error, /stopped after 4 attempt/)
    assert.deepEqual(run4.output.filter(e => e.type === 'recovery').map(e => [e.attempt, e.max_attempts]), [[4, 4]])

    // A custom Pi budget cannot exceed the supervisor's budget either. The
    // toggle during retry backoff allows the reserved attempt but no sixth call.
    const run5 = await runOne({ chat_id: 'adaptive-chat-5', prompt: 'Say hi.', model: 'copilot/primary-model' }, 6)
    assert.deepEqual(run5.requests, Array(5).fill('copilot/primary-model'))
    assert.equal(run5.output.at(-1).ok, false, run5.stderr)
    assert.match(run5.output.at(-1).error, /stopped after 4 attempt/)
    assert.equal(run5.output.filter(e => e.type === 'recovery').length, 0)
  } finally {
    server.closeAllConnections()
    await new Promise(resolve => server.close(resolve))
    await rm(dir, { recursive: true, force: true })
  }
})
