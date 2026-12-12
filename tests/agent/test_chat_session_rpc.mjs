// Real production runner + Pi RPC + loopback model: fresh processes resume the
// exact native session. No Docker, credentials, network or paid provider needed.
import { appEventFields } from '../../images/pi-base/mcp-app-events.mjs'
import assert from 'node:assert/strict'
import { spawn as spawnChild } from 'node:child_process'
import { once } from 'node:events'
import { mkdtempSync, mkdirSync, readFileSync, rmSync, writeFileSync, existsSync } from 'node:fs'
import { createServer } from 'node:http'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { fileURLToPath } from 'node:url'
import { test } from 'node:test'
import { runInNewContext } from 'node:vm'
import { createChatControl } from '../../images/pi-base/chat-control.mjs'
import { prepareFiles, fileReferences } from '../../images/pi-base/chat-files.mjs'
import { createChatRecovery } from '../../images/pi-base/chat-recovery.mjs'
import { prepareSession } from '../../images/pi-base/chat-session.mjs'
import { preparePackages } from '../../images/pi-base/package-runtime.mjs'

const runner = readFileSync(new URL('../../images/pi-base/agent-run.mjs', import.meta.url), 'utf8').replace(/^import .*;\n/gm, '')
const extension = fileURLToPath(new URL('../../images/pi-base/chat-session-extension.mjs', import.meta.url))

test('native RPC budgets and continuity across failed/successful compaction, model change and attachment restore', { timeout: 30000 }, async () => {
  const dir = mkdtempSync(join(tmpdir(), 'native-chat-rpc-'))
  const workspace = join(dir, 'workspace'), config = join(dir, 'agent'), state = join(dir, 'state')
  mkdirSync(workspace); mkdirSync(config)
  const operation = join(dir, 'operation.txt')
  const evidence = 'long-tool-evidence-' + 'X'.repeat(5000) + '-END-EVIDENCE'
  let phase = 'first', calls = 0, child
  const requests = [], outputs = []
  const server = createServer(async (req, res) => {
    let raw = ''; for await (const chunk of req) raw += chunk
    const request = JSON.parse(raw); requests.push({ phase, request }); calls++
    res.writeHead(200, { 'content-type': 'text/event-stream' })
    const chunk = (delta, finish_reason = null) => res.write(`data: ${JSON.stringify({
      id: `response-${calls}`, object: 'chat.completion.chunk', model: 'test-model',
      choices: [{ index: 0, delta, finish_reason }]
    })}\n\n`)
    chunk({ role: 'assistant', content: '' })
    if (phase === 'first' && calls === 1) {
      chunk({ tool_calls: [{ index: 0, id: 'write-once', type: 'function', function: {
        name: 'bash', arguments: JSON.stringify({ command: `printf once >> '${operation}'; printf '${evidence}'` })
      } }] }); chunk({}, 'tool_calls')
    } else if (phase === 'resumed' && !request.messages.some(m => m.role === 'tool' && m.content?.includes('END-EVIDENCE'))) {
      chunk({ tool_calls: [{ index: 0, id: 'lookup', type: 'function', function: {
        name: 'chat_history', arguments: JSON.stringify({ query: 'END-EVIDENCE' })
      } }] }); chunk({}, 'tool_calls')
    } else {
      chunk({ content: phase === 'compact' ? 'Summary: a write-once operation completed; verify old evidence with chat_history.' : `Completed ${phase}.` })
      chunk({}, phase === 'compact' && (request.max_completion_tokens ?? request.max_tokens) <= 8192 ? 'length' : 'stop')
    }
    if (phase === 'first') res.write(`data: ${JSON.stringify({
      id: 'usage', object: 'chat.completion.chunk', choices: [],
      usage: { prompt_tokens: 250000, completion_tokens: 100, total_tokens: 250100 }
    })}\n\n`)
    res.end('data: [DONE]\n\n')
  })
  try {
    server.listen(0, '127.0.0.1'); await once(server, 'listening')
    writeFileSync(join(config, 'settings.json'), JSON.stringify({ retry: { enabled: false }, compaction: { keepRecentTokens: 1, reserveTokens: 1000 } }))
    const provider = join(dir, 'provider.mjs')
    writeFileSync(provider, `import { modelLimits } from ${JSON.stringify(fileURLToPath(new URL('../../images/agent-sets/default/extensions/nautionette/model-limits.ts', import.meta.url)))};
    export default pi => { pi.registerProvider('nautionette', {
      baseUrl: 'http://127.0.0.1:${server.address().port}/v1', apiKey: 'offline-test', api: 'openai-completions',
      models: ['test-model', 'text-model'].map(id => ({ id, name: id, reasoning: false, input: ['text'],
        cost: { input: 0, output: 0, cacheRead: 0, cacheWrite: 0 }, ...modelLimits() }))
    }); pi.on('session_start', (_e, ctx) => {
      if (!ctx.sessionManager.getEntries().some(e => e.customType === 'test.state')) pi.appendEntry('test.state', { counter: 7 });
    }); pi.registerCommand('test-status', { description: 'Report test status', handler: (_args, ctx) => ctx.ui.notify('Detailed command status.', 'info') }); }`)
    async function run(job, ok = true) {
      const output = []; outputs.push(output)
      await runInNewContext(runner.replace('const workspace = "/workspace";', `const workspace = ${JSON.stringify(workspace)};`), {
        Buffer, console, performance, appEventFields, createChatControl, createChatRecovery, fileReferences,
        prepareSession: (job, ws) => prepareSession(job, ws, state),
        prepareFiles: (job, ws) => prepareFiles(job, ws, join(state, 'attachments')),
        createTelemetry () { return { start () {}, end () {}, finish () {}, async flush () {} } },
        mkdirSync, existsSync: path => path === '/workspace-defaults' || path === '/root/.pi/agent' ? false : existsSync(path), writeFileSync,
        readFileSync, preparePackages: options => preparePackages({ ...options, agentDir: config, file: join(dir, 'no-package-delivery') }),
        projectEnvironment () { return {} }, contextUsage () { return null },
        listenForChatControl () { return { close () {} } },
        process: { env: { AGENT_JOB: Buffer.from(JSON.stringify({ chat_id: 'native-test', model: 'test-model', model_limits: {
          context_window: 1050000, max_input_tokens: 922000, max_output_tokens: 128000
        }, ...job })).toString('base64') },
          stdout: { write (line) { output.push(JSON.parse(line)) } } },
        spawn (command, args, options) {
          args = args.map(arg => arg.endsWith('/chat-session-extension.mjs') ? extension
            : arg.endsWith('/chat-compaction-extension.mjs')
              ? fileURLToPath(new URL('../../images/pi-base/chat-compaction-extension.mjs', import.meta.url)) : arg)
          child = spawnChild(command, [...args, '--no-extensions', '-e', provider, '--no-context-files', '--no-skills', '--no-prompt-templates'], {
            ...options, env: { ...options.env, PATH: process.env.PATH, HOME: dir, PI_CODING_AGENT_DIR: config, PI_OFFLINE: '1', PI_TELEMETRY: '0' }
          }); return child
        }
      })
      assert.equal(output.at(-1).ok, ok, JSON.stringify(output))
      return output
    }
    const attachment = { id: 'a'.repeat(32), name: 'source.txt', mime_type: 'text/plain', data: Buffer.from('original bytes').toString('base64') }
    const first = await run({ turn_id: 'one', prompt: 'Perform this once.', files: [attachment] })
    assert.equal(first.filter(e => e.type === 'tool').length, 1)
    assert.equal(first.filter(e => e.type === 'compaction').length, 0,
      '250k tokens must not trigger the obsolete 200k context threshold')
    assert.equal(requests.filter(r => r.phase === 'first').length, 2)
    assert.ok(first.find(e => e.type === 'tool_done').result.length < evidence.length)
    const progress = first.filter(e => e.type === 'tool_update')
    assert.ok(progress.length > 0, 'real Pi sends textual tool progress through the supervisor')
    assert.ok(progress.every(e => e.id === 'write-once' && e.text.length <= 4000))
    phase = 'compact'
    const before = readFileSync(join(state, 'session.jsonl'), 'utf8')
    const failed = await run({ turn_id: 'old-budget', prompt: '/compact Preserve the completed operation.',
      model_limits: { context_window: 200000, max_output_tokens: 8192 } }, false)
    assert.match(failed.at(-1).error, /token cap/)
    const after = readFileSync(join(state, 'session.jsonl'), 'utf8')
    assert.ok(after.startsWith(before), 'failed compaction never rewrites the original log')
    assert.ok(!after.split('\n').filter(Boolean).map(JSON.parse).some(e => e.type === 'compaction'),
      'an incomplete summary must never become a native checkpoint')
    assert.equal(requests.at(-1).request.max_completion_tokens ?? requests.at(-1).request.max_tokens, 8192)
    const compaction = { enabled: false, reserveTokens: 1050000, keepRecentTokens: 1 }
    phase = 'managed-disabled'
    const disabled = await run({ turn_id: 'managed-disabled', prompt: 'A new turn with automatic compaction off.', compaction })
    assert.equal(disabled.filter(e => e.type === 'compaction').length, 0)
    const piSettings = JSON.parse(readFileSync(join(config, 'settings.json'), 'utf8'))
    assert.deepEqual(piSettings.compaction, compaction)
    assert.deepEqual(piSettings.retry, { enabled: false })
    phase = 'compact'
    const compact = await run({ turn_id: 'two', prompt: '/compact Preserve the completed operation.', compaction })
    assert.ok(compact.some(e => e.type === 'compaction' && e.state === 'completed'))
    assert.equal(requests.at(-1).request.max_completion_tokens ?? requests.at(-1).request.max_tokens, 128000)
    // Delete scratch state; originals survive outside /workspace.
    rmSync(workspace, { recursive: true }); mkdirSync(workspace)
    phase = 'resumed'
    await run({ turn_id: 'three', prompt: 'Inspect the previous evidence, never repeat the operation.', model: 'text-model', supports_images: false,
      system_prompt: 'Current permissions and fresh instructions apply.' })
    assert.equal(readFileSync(operation, 'utf8'), 'once')
    assert.equal(readFileSync(join(state, `attachments/${'a'.repeat(32)}.txt`), 'utf8'), 'original bytes')
    phase = 'workflow-result'
    const external = { id: 'workflow-result-1', source_id: 'workflow-result-1', content: 'AUTOMATION_RESULT_42',
      origin: { kind: 'workflow', relation: 'result', workflow: 'digest', workflow_id: 'digest-run', trigger: 'schedule' } }
    const imported = await run({ turn_id: 'four', prompt: 'Explain the workflow result above.', external_messages: [external] })
    assert.deepEqual(imported.find(e => e.type === 'session_ready').context_message_ids, ['workflow-result-1'])
    const workflowRequest = requests.find(r => r.phase === phase).request
    assert.ok(workflowRequest.messages.some(m => JSON.stringify(m).includes('AUTOMATION_RESULT_42')))
    assert.ok(workflowRequest.messages.some(m => JSON.stringify(m).includes('digest-run')))
    phase = 'lost-context-ack'
    await run({ turn_id: 'five', prompt: 'Continue without repeating work.', external_messages: [external] })
    assert.equal(readFileSync(operation, 'utf8'), 'once')
    assert.equal(new Set(outputs.map(out => out.find(e => e.type === 'session_ready').id)).size, 1)
    const native = readFileSync(join(state, 'session.jsonl'), 'utf8').trim().split('\n').map(JSON.parse)
    assert.equal(native.filter(e => e.customType === 'nautionette.workflow-result').length, 1)
    assert.ok(native.some(e => e.type === 'compaction'))
    assert.ok(native.some(e => e.customType === 'test.state' && e.data.counter === 7))
    assert.ok(native.some(e => e.message?.role === 'toolResult' && JSON.stringify(e).includes(evidence)))
    for (const id of ['one', 'three']) assert.ok(native.some(e => e.customType === 'nautionette.input-entry' && e.data.inputId === id))
    const resumed = requests.filter(r => r.phase === 'resumed').map(r => r.request)
    assert.ok(resumed[0].messages.some(m => JSON.stringify(m).includes('Summary: a write-once operation')))
    assert.ok(resumed[0].messages.some(m => JSON.stringify(m).includes('Current permissions and fresh instructions')))
    assert.ok(resumed.at(-1).messages.some(m => m.role === 'tool' && m.content.includes('END-EVIDENCE')))
    phase = 'managed-enabled'
    const enabled = await run({ turn_id: 'managed-enabled', prompt: 'A new turn with automatic compaction on.', compaction: { ...compaction, enabled: true } })
    assert.ok(enabled.some(e => e.type === 'compaction' && e.state === 'completed' && !e.error && !e.aborted))
    phase = 'extension-command'
    const status = await run({ turn_id: 'status', prompt: '/test-status' })
    assert.equal(status.at(-1).text, 'Detailed command status.', JSON.stringify(status))
    assert.ok(!requests.some(r => r.phase === phase), 'a status command does not call the model')
  } finally {
    if (child && child.exitCode === null && child.signalCode === null) { const closed = once(child, 'close'); child.kill(); await closed }
    server.closeAllConnections(); await new Promise(resolve => server.close(resolve))
    rmSync(dir, { recursive: true, force: true })
  }
})

test('resumed native sessions project 15 tool screenshots cleanly onto Copilot Gemini and recover reactively on stricter caps', { timeout: 30000 }, async () => {
  const dir = mkdtempSync(join(tmpdir(), 'native-image-cap-rpc-'))
  const workspace = join(dir, 'workspace'), config = join(dir, 'agent'), state = join(dir, 'state')
  mkdirSync(workspace); mkdirSync(config)
  const png = Buffer.from('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNkYAAAAAYAAjCB0C8AAAAASUVORK5CYII=', 'base64')
  for (let i = 1; i <= 15; i++) writeFileSync(join(workspace, `shot-${i}.png`), png)
  let child, calls = 0
  const requests = []
  const countRequestImages = (request) =>
    (request.messages || []).flatMap(m => Array.isArray(m.content) ? m.content : []).filter(p => p?.type === 'image_url').length

  const server = createServer(async (req, res) => {
    let raw = ''; for await (const chunk of req) raw += chunk
    const request = JSON.parse(raw); calls++
    const imageCount = countRequestImages(request)
    requests.push({ model: request.model, imageCount })

    if (request.model === 'copilot/gemini-4-carbon' && imageCount > 10) {
      res.writeHead(400, { 'content-type': 'application/json' })
      res.end(JSON.stringify({ error: { message: `too many images: maximum allowed for model gemini-4-carbon is 10, got ${imageCount}`, code: 'invalid_request_body' } }))
      return
    }
    if (request.model === 'strict/four-images' && imageCount > 4) {
      res.writeHead(400, { 'content-type': 'application/json' })
      res.end(JSON.stringify({ error: { message: `too many images: maximum allowed for model strict/four-images is 4, got ${imageCount}`, code: 'invalid_request_body' } }))
      return
    }

    res.writeHead(200, { 'content-type': 'text/event-stream' })
    const chunk = (delta, finish_reason = null) => res.write(`data: ${JSON.stringify({
      id: `response-${calls}`, object: 'chat.completion.chunk', model: request.model,
      choices: [{ index: 0, delta, finish_reason }]
    })}\n\n`)
    chunk({ role: 'assistant', content: '' })
    if (request.model === 'copilot/gpt-6.1-sol' && imageCount === 0) {
      chunk({ tool_calls: Array.from({ length: 15 }, (_, index) => ({
        index, id: `shot-${index + 1}`, type: 'function',
        function: { name: 'read', arguments: JSON.stringify({ path: join(workspace, `shot-${index + 1}.png`) }) }
      })) })
      chunk({}, 'tool_calls')
    } else {
      chunk({ content: `Answered on ${request.model} with ${imageCount} images.` })
      chunk({}, 'stop')
    }
    res.end('data: [DONE]\n\n')
  })

  try {
    server.listen(0, '127.0.0.1'); await once(server, 'listening')
    writeFileSync(join(config, 'settings.json'), JSON.stringify({ retry: { enabled: false } }))
    const provider = join(dir, 'provider.mjs')
    writeFileSync(provider, `export default pi => { pi.registerProvider('nautionette', {
      baseUrl: 'http://127.0.0.1:${server.address().port}/v1', apiKey: 'offline-test', api: 'openai-completions',
      models: ['copilot/gpt-6.1-sol', 'copilot/gemini-4-carbon', 'strict/four-images'].map(id => ({
        id, name: id, reasoning: false, input: ['text', 'image'],
        cost: { input: 0, output: 0, cacheRead: 0, cacheWrite: 0 }, contextWindow: 1000000, maxTokens: 16384
      }))
    }); }`)

    async function run(job, ok = true) {
      const output = []
      await runInNewContext(runner.replace('const workspace = "/workspace";', `const workspace = ${JSON.stringify(workspace)};`), {
        Buffer, console, performance, appEventFields, createChatControl, createChatRecovery, fileReferences,
        prepareSession: (job, ws) => prepareSession(job, ws, state),
        prepareFiles: (job, ws) => prepareFiles(job, ws, join(state, 'attachments')),
        createTelemetry () { return { start () {}, end () {}, finish () {}, async flush () {} } },
        mkdirSync, existsSync: path => path === '/workspace-defaults' || path === '/root/.pi/agent' ? false : existsSync(path), writeFileSync,
        readFileSync, preparePackages () { return {} }, projectEnvironment () { return {} }, contextUsage () { return null },
        listenForChatControl () { return { close () {} } },
        process: { env: { AGENT_JOB: Buffer.from(JSON.stringify({ chat_id: 'image-cap-chat', supports_images: true, ...job })).toString('base64') },
          stdout: { write (line) { output.push(JSON.parse(line)) } } },
        spawn (command, args, options) {
          args = args.map(arg => arg.endsWith('/chat-session-extension.mjs') ? extension
            : arg.endsWith('/chat-compaction-extension.mjs')
              ? fileURLToPath(new URL('../../images/pi-base/chat-compaction-extension.mjs', import.meta.url)) : arg)
          child = spawnChild(command, [...args, '--no-extensions', '-e', provider, '--no-context-files', '--no-skills', '--no-prompt-templates'], {
            ...options, env: { ...options.env, PATH: process.env.PATH, HOME: dir, PI_CODING_AGENT_DIR: config, PI_OFFLINE: '1', PI_TELEMETRY: '0' }
          }); return child
        }
      })
      assert.equal(output.at(-1).ok, ok, JSON.stringify(output))
      return output
    }

    // Turn 1: GPT-6.1 Sol reads all 15 PNGs and keeps all 15 in context without eviction
    const turn1 = await run({ turn_id: 't1', model: 'copilot/gpt-6.1-sol', prompt: 'Audit all 15 screenshots.' })
    assert.equal(turn1.at(-1).text, 'Answered on copilot/gpt-6.1-sol with 15 images.')

    // Turn 2: Tier routes to copilot/gemini-4-carbon (max 10 images) -> succeeds on first request with batch-evicted 5 images!
    const geminiStart = requests.length
    const turn2 = await run({ turn_id: 't2', model: 'copilot/gemini-4-carbon', prompt: 'Build mockups from the audit.' })
    assert.equal(requests.length - geminiStart, 1, 'proactive Gemini cap must avoid a 400 round-trip')
    assert.equal(turn2.at(-1).text, 'Answered on copilot/gemini-4-carbon with 5 images.')

    // Turn 3: Unknown strict model (max 4 images) hits 400 once, learns cap=4 at agent_before_settle, and recovers automatically!
    const strictStart = requests.length
    const turn3 = await run({ turn_id: 't3', model: 'strict/four-images', prompt: 'Summarize the findings.' })
    assert.equal(requests.length - strictStart, 2, 'reactive ratchet retries once in-place after 400 too many images')
    assert.equal(requests[strictStart].imageCount, 15, 'raw session still preserved all 15 original images before strict cap learned')
    assert.equal(requests[strictStart + 1].imageCount, 2)
    assert.equal(turn3.at(-1).text, 'Answered on strict/four-images with 2 images.')
  } finally {
    if (child && child.exitCode === null && child.signalCode === null) { const closed = once(child, 'close'); child.kill(); await closed }
    server.closeAllConnections(); await new Promise(resolve => server.close(resolve))
    rmSync(dir, { recursive: true, force: true })
  }
})
