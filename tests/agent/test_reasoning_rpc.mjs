// Real Pi + production gateway extension. Summaries bypass before_provider_request,
// so payload-only unit tests cannot catch an invalid model-level off mapping.
import assert from 'node:assert/strict'
import { spawn } from 'node:child_process'
import { once } from 'node:events'
import { mkdtemp, mkdir, readFile, rm, writeFile } from 'node:fs/promises'
import { createServer } from 'node:http'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { createInterface } from 'node:readline'
import { fileURLToPath } from 'node:url'
import { test } from 'node:test'

const extension = fileURLToPath(new URL('../../images/agent-sets/default/extensions/nautionette/index.ts', import.meta.url))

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
        const wireEffort = request.reasoning_effort ?? request.reasoning?.effort
        if (wireEffort != null && !['low', 'medium', 'high'].includes(wireEffort)) {
          res.writeHead(400, { 'content-type': 'application/json' })
          res.end(JSON.stringify({ error: { message: `reasoning_effort "${wireEffort}" is not supported; supported values: [low medium high]`, code: 'invalid_reasoning_effort' } }))
          return
        }
        const summary = !request.tools?.length
        if (!summary) taskCalls++
        if (!summary && taskCalls === 2 && trigger === 'overflow') {
          res.writeHead(400, { 'content-type': 'application/json' })
          res.end(JSON.stringify({ error: { message: 'context length exceeded', code: 'context_length_exceeded' } }))
          return
        }
        res.writeHead(200, { 'content-type': 'text/event-stream' })
        const chunk = (delta, finish_reason = null) => res.write(`data: ${JSON.stringify({
          id: `response-${requests.length}`, object: 'chat.completion.chunk', model: request.model,
          choices: [{ index: 0, delta, finish_reason }]
        })}\n\n`)
        chunk({ role: 'assistant', content: '' })
        if (!summary && taskCalls === 1) {
          chunk({ tool_calls: [{ index: 0, id: 'write-once', type: 'function', function: {
            name: 'bash', arguments: JSON.stringify({ command: `printf once >> '${operation}'; printf operation-complete` })
          } }] })
          chunk({}, 'tool_calls')
        } else {
          chunk({ content: summary ? 'Checkpoint: the write-once operation completed; do not repeat it.' : 'Operation completed.' })
          chunk({}, 'stop')
        }
        const promptTokens = trigger === 'threshold' && taskCalls === 1 && !summary ? 20000 : 100
        res.write(`data: ${JSON.stringify({ id: 'usage', object: 'chat.completion.chunk', choices: [],
          usage: { prompt_tokens: promptTokens, completion_tokens: 30, total_tokens: promptTokens + 30 } })}\n\n`)
        res.end('data: [DONE]\n\n')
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
        const summaries = requests.filter(request => !request.tools?.length)
        assert.ok(summaries.length > 0, `native summarization must run: ${JSON.stringify(events)} ${stderr}`)
        assert.ok(events.some(e => e.type === 'compaction_end' && e.reason === trigger && !e.errorMessage && e.result))
        assert.ok(!events.some(e => e.type === 'message_end' && e.message?.stopReason === 'error' && trigger !== 'overflow'))
        for (const request of requests) {
          assert.notEqual(request.reasoning_effort, 'none')
          assert.notEqual(request.reasoning?.effort, 'none')
          assert.equal(request.max_completion_tokens ?? request.max_tokens, 2048)
        }
        for (const request of requests.filter(r => r.tools?.length)) {
          assert.equal(request.reasoning_effort, effort || undefined, 'normal requests preserve the user selection')
        }
        assert.equal(await readFile(operation, 'utf8'), 'once', 'compaction must not replay completed work')
        const entries = (await readFile(session, 'utf8')).trim().split('\n').map(JSON.parse)
        assert.ok(entries.some(e => e.type === 'compaction'))
        assert.ok(entries.some(e => e.message?.role === 'toolResult' && JSON.stringify(e).includes('operation-complete')))
        if (trigger !== 'manual') {
          assert.ok(taskCalls >= 2, 'the task continues after compaction')
          assert.ok(JSON.stringify(requests.at(-1).messages).includes('Checkpoint: the write-once operation completed'))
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
