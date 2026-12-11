// Real Pi + production gateway extension. Summaries bypass before_provider_request,
// so payload-only unit tests cannot catch an invalid model-level off mapping.
import assert from 'node:assert/strict'
import { spawn } from 'node:child_process'
import { once } from 'node:events'
import { mkdtemp, mkdir, readFile, rm, writeFile } from 'node:fs/promises'
import { piMessages, piTools, writePiText, writePiToolCall } from './pi_messages_mock.mjs'
import { createServer } from 'node:http'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { createInterface } from 'node:readline'
import { fileURLToPath } from 'node:url'
import { test } from 'node:test'

const extension = fileURLToPath(new URL('../../images/agent-sets/default/extensions/nautionette/index.ts', import.meta.url))

for (const [configuredFallback, benchmarkEffort] of [[undefined, undefined], ['medium', undefined], ['max', 'medium'], ['max', 'none']]) {
  test(`real Pi tier switch uses ${benchmarkEffort || configuredFallback || 'inherited'} fallback reasoning${benchmarkEffort ? ' from the benchmark' : ''}`, { timeout: 20000 }, async () => {
    const dir = await mkdtemp(join(tmpdir(), 'reasoning-tier-'))
    const requests = []
    const server = createServer(async (req, res) => {
      let raw = ''; for await (const chunk of req) raw += chunk
      requests.push({ ...JSON.parse(raw), explicitOff: req.headers['x-denkzeug-explicit-off'] })
      writePiText(res, 'OK')
    })
    try {
      await writeFile(join(dir, 'settings.json'), JSON.stringify({
        modelThinkingLevels: configuredFallback ? { 'nautionette/test/fallback': configuredFallback } : undefined,
      }))
      server.listen(0, '127.0.0.1'); await once(server, 'listening')
      for (const tierAuto of [false, true]) {
        const child = spawn('pi', ['--mode', 'rpc', '--no-session', '--provider', 'nautionette', '--model', 'test/primary',
          '--no-extensions', '-e', extension, '--no-context-files', '--no-skills', '--no-prompt-templates'], {
          cwd: dir, timeout: 10000, env: { ...process.env, HOME: dir, PI_CODING_AGENT_DIR: dir, PI_OFFLINE: '1', PI_TELEMETRY: '0',
            AGENTGATEWAY_URL: `http://127.0.0.1:${server.address().port}`, AGENT_MODEL: 'test/primary',
            NAUTIONETTE_TOOLS_JSON: '[]',
            NAUTIONETTE_REASONING_EFFORT: tierAuto ? 'max' : '',
            NAUTIONETTE_MODEL_REASONING: JSON.stringify({ supported: true, efforts: ['low', 'max'], tier_auto: tierAuto }),
            NAUTIONETTE_MODEL_FALLBACKS: JSON.stringify([{ id: 'test/fallback', reasoning_effort: tierAuto ? benchmarkEffort : undefined,
              reasoning: { supported: true, efforts: ['none', 'low', 'medium', 'max'] } }]),
          }
        })
        let stderr = ''
        child.stderr.on('data', chunk => { stderr += chunk })
        try {
          await new Promise((resolve, reject) => {
            let phase = 'primary'
            const send = command => child.stdin.write(JSON.stringify(command) + '\n')
            child.once('error', reject)
            child.once('exit', code => reject(new Error(`Pi exited ${code}: ${stderr}`)))
            createInterface({ input: child.stdout }).on('line', line => {
              try {
                const event = JSON.parse(line)
                if (event.type === 'response') assert.equal(event.success, true, line)
                if (event.type === 'agent_settled' && phase === 'primary') {
                  phase = 'switching'
                  send({ id: 'switch', type: 'set_model', provider: 'nautionette', modelId: 'test/fallback' })
                } else if (event.type === 'response' && event.id === 'switch') {
                  phase = 'fallback'
                  send({ id: 'next', type: 'prompt', message: 'Continue on the fallback.' })
                } else if (event.type === 'agent_settled' && phase === 'fallback') resolve()
              } catch (error) { reject(error) }
            })
            send({ id: 'first', type: 'prompt', message: 'Start on the primary.' })
          })
        } finally {
          if (child.exitCode === null && child.signalCode === null) {
            const closed = once(child, 'close'); child.kill(); await closed
          }
        }
      }
      assert.deepEqual(requests.map(r => r.model), ['test/primary', 'test/fallback', 'test/primary', 'test/fallback'])
      assert.equal(requests[2].options?.reasoning, 'max')
      if (benchmarkEffort === 'none') {
        assert.equal(requests[3].options?.reasoning, undefined)
        assert.equal(requests[3].explicitOff, '1')
      } else {
        assert.equal(requests[3].options?.reasoning, benchmarkEffort || requests[1].options?.reasoning)
        assert.equal(requests[3].explicitOff, undefined)
      }
      if (configuredFallback) assert.equal(requests[1].options?.reasoning, configuredFallback)
    } finally {
      server.closeAllConnections(); await new Promise(resolve => server.close(resolve))
      await rm(dir, { recursive: true, force: true })
    }
  })
}

test('real Pi RPC carries display notes without adding metadata to native history', { timeout: 20000 }, async () => {
  const dir = await mkdtemp(join(tmpdir(), 'reasoning-notes-'))
  const session = join(dir, 'session.jsonl')
  const server = createServer(async (req, res) => {
    for await (const _chunk of req) { /* consume request */ }
    res.writeHead(200, { 'content-type': 'text/event-stream' })
    const emit = event => res.write(`data: ${JSON.stringify(event)}\n\n`)
    emit({ type: 'start' })
    emit({ type: 'thinking_start', contentIndex: 0 })
    emit({ type: 'thinking_delta', contentIndex: 0, delta: 'Native reasoning', modelNotes: [{ id: '0', text: 'Read' }] })
    emit({ type: 'thinking_end', contentIndex: 0, content: 'Native reasoning', modelNotes: [{ id: '0', text: 'Read report.', replace: true }] })
    emit({ type: 'text_start', contentIndex: 1 })
    emit({ type: 'text_delta', contentIndex: 1, delta: 'Tests passed.' })
    emit({ type: 'text_end', contentIndex: 1, content: 'Tests passed.' })
    emit({ type: 'done', reason: 'stop', usage: { input: 5, output: 3, cacheRead: 0, cacheWrite: 0, totalTokens: 8,
      cost: { input: 0, output: 0, cacheRead: 0, cacheWrite: 0, total: 0 } } })
    res.end()
  })
  let child
  try {
    server.listen(0, '127.0.0.1'); await once(server, 'listening')
    child = spawn('pi', ['--mode', 'rpc', '--session', session, '--provider', 'nautionette', '--model', 'test/notes',
      '--no-extensions', '-e', extension, '--no-context-files', '--no-skills', '--no-prompt-templates'], {
      cwd: dir, timeout: 10000, env: { ...process.env, HOME: dir, PI_CODING_AGENT_DIR: dir, PI_OFFLINE: '1', PI_TELEMETRY: '0',
        AGENTGATEWAY_URL: `http://127.0.0.1:${server.address().port}`, AGENT_MODEL: 'test/notes',
        NAUTIONETTE_TOOLS_JSON: '[]', NAUTIONETTE_MODEL_FALLBACKS: '[]' },
    })
    let stderr = ''
    child.stderr.on('data', chunk => { stderr += chunk })
    const updates = []
    await new Promise((resolve, reject) => {
      child.once('error', reject)
      child.once('exit', code => reject(new Error(`Pi exited ${code}: ${stderr}`)))
      createInterface({ input: child.stdout }).on('line', line => {
        try {
          const event = JSON.parse(line)
          const notes = event.assistantMessageEvent?.modelNotes
          if (notes) updates.push(...notes)
          if (event.type === 'response') assert.equal(event.success, true, line)
          if (event.type === 'agent_settled') resolve()
        } catch (error) { reject(error) }
      })
      child.stdin.write(JSON.stringify({ id: 'prompt', type: 'prompt', message: 'Check the report.' }) + '\n')
    })
    assert.deepEqual(updates, [{ id: '0', text: 'Read' }, { id: '0', text: 'Read report.', replace: true }])
    const entries = await readFile(session, 'utf8')
    assert.match(entries, /Tests passed/)
    assert.doesNotMatch(entries, /modelNotes|Read report/)
  } finally {
    if (child && child.exitCode === null && child.signalCode === null) {
      const closed = once(child, 'close'); child.kill(); await closed
    }
    server.closeAllConnections(); await new Promise(resolve => server.close(resolve))
    await rm(dir, { recursive: true, force: true })
  }
})

for (const trigger of ['manual', 'threshold', 'overflow']) {
  for (const effort of ['', 'high']) {
    test(`real Pi ${trigger} compaction: always-thinking model, ${effort || 'provider default'} reasoning`, { timeout: 30000 }, async () => {
      const dir = await mkdtemp(join(tmpdir(), 'reasoning-compaction-'))
      const config = join(dir, 'agent'), session = join(dir, 'session.jsonl'), operation = join(dir, 'operation.txt')
      const requests = [], events = []
      let child, stderr = '', taskCalls = 0
      const server = createServer(async (req, res) => {
        let raw = ''; for await (const chunk of req) raw += chunk
        const request = JSON.parse(raw)
        requests.push(request)
        // Match the provider contract from the incident, including its 400.
        const wireEffort = request.options?.reasoning
        if (wireEffort != null && !['low', 'medium', 'high'].includes(wireEffort)) {
          res.writeHead(400, { 'content-type': 'application/json' })
          res.end(JSON.stringify({ error: { message: `reasoning_effort "${wireEffort}" is not supported; supported values: [low medium high]`, code: 'invalid_reasoning_effort' } }))
          return
        }
        const summary = !piTools(request).length
        if (!summary) taskCalls++
        if (!summary && taskCalls === 2 && trigger === 'overflow') {
          res.writeHead(400, { 'content-type': 'application/json' })
          res.end(JSON.stringify({ error: { message: 'context length exceeded', code: 'context_length_exceeded' } }))
          return
        }
        const promptTokens = trigger === 'threshold' && taskCalls === 1 && !summary ? 20000 : 100
        const usage = {
          input: promptTokens,
          output: 30,
          cacheRead: 0,
          cacheWrite: 0,
          totalTokens: promptTokens + 30,
          cost: { input: 0, output: 0, cacheRead: 0, cacheWrite: 0, total: 0 },
        }
        if (!summary && taskCalls === 1) {
          writePiToolCall(res, 'write-once', 'bash', { command: `printf once >> '${operation}'; printf operation-complete` }, { usage })
        } else {
          writePiText(res, summary ? 'Checkpoint: the write-once operation completed; do not repeat it.' : 'Operation completed.', { usage })
        }
      })
      try {
        await mkdir(config)
        await writeFile(join(config, 'settings.json'), JSON.stringify({
          retry: { enabled: false, provider: { maxRetries: 0 } }, compaction: { keepRecentTokens: 1 }
        }))
        server.listen(0, '127.0.0.1'); await once(server, 'listening')
        child = spawn('pi', ['--mode', 'rpc', '--session', session, '--provider', 'nautionette', '--model', 'test/always-thinking',
          '--no-extensions', '-e', extension, '--no-context-files', '--no-skills', '--no-prompt-templates'], {
          cwd: dir, timeout: 20000, env: { ...process.env, HOME: dir, PI_CODING_AGENT_DIR: config, PI_OFFLINE: '1', PI_TELEMETRY: '0',
            AGENTGATEWAY_URL: `http://127.0.0.1:${server.address().port}`, AGENT_MODEL: 'test/always-thinking',
            NAUTIONETTE_MODEL_API: 'openai-completions', NAUTIONETTE_TOOLS_JSON: '[]',
            NAUTIONETTE_MODEL_REASONING: JSON.stringify({ supported: true, efforts: ['low', 'medium', 'high'] }),
            NAUTIONETTE_REASONING_EFFORT: effort, NAUTIONETTE_MODEL_FALLBACKS: '[]',
            NAUTIONETTE_MODEL_LIMITS: JSON.stringify({ context_window: 32000, max_output_tokens: 2048 }) }
        })
        child.stderr.on('data', chunk => { stderr += chunk })
        await new Promise((resolve, reject) => {
          const lines = createInterface({ input: child.stdout })
          child.once('error', reject)
          child.once('exit', code => reject(new Error(`Pi exited ${code}: ${stderr}`)))
          lines.on('line', line => {
            try {
              const event = JSON.parse(line); events.push(event)
              if (event.type === 'agent_settled') {
                if (trigger === 'manual') child.stdin.write(JSON.stringify({ id: 'compact', type: 'compact' }) + '\n')
                else resolve()
              }
              if (event.type === 'response' && event.id === 'compact') {
                assert.equal(event.success, true, JSON.stringify(event))
                resolve()
              }
            } catch (error) { reject(error) }
          })
          child.stdin.write(JSON.stringify({ id: 'prompt', type: 'prompt', message: 'Perform the operation once, then report it.' }) + '\n')
        })
        const summaries = requests.filter(request => !piTools(request).length)
        assert.ok(summaries.length > 0, `native summarization must run: ${JSON.stringify(events)} ${stderr}`)
        assert.ok(events.some(e => e.type === 'compaction_end' && e.reason === trigger && !e.errorMessage && e.result))
        assert.ok(!events.some(e => e.type === 'message_end' && e.message?.stopReason === 'error' && trigger !== 'overflow'))
        for (const request of requests) {
          assert.notEqual(request.options?.reasoning, 'none')
        }
        for (const request of requests.filter(r => piTools(r).length)) {
          if (effort) {
            assert.equal(request.options?.reasoning, effort, 'normal requests preserve the user selection')
          }
        }
        assert.equal(await readFile(operation, 'utf8'), 'once', 'compaction must not replay completed work')
        const entries = (await readFile(session, 'utf8')).trim().split('\n').map(JSON.parse)
        assert.ok(entries.some(e => e.type === 'compaction'))
        assert.ok(entries.some(e => e.message?.role === 'toolResult' && JSON.stringify(e).includes('operation-complete')))
        if (trigger !== 'manual') {
          assert.ok(taskCalls >= 2, 'the task continues after compaction')
          assert.ok(JSON.stringify(piMessages(requests.at(-1))).includes('Checkpoint: the write-once operation completed'))
        }
      } finally {
        if (child && child.exitCode === null && child.signalCode === null) {
          const closed = once(child, 'close'); child.kill(); await closed
        }
        server.closeAllConnections(); await new Promise(resolve => server.close(resolve))
        await rm(dir, { recursive: true, force: true })
      }
    })
  }
}
