// Real Pi RPC -> production extension -> fake gateway. No model key or internet.
import assert from 'node:assert/strict'
import { spawn, spawnSync } from 'node:child_process'
import { once } from 'node:events'
import { mkdtemp, rm } from 'node:fs/promises'
import { createServer } from 'node:http'
import { piMessages, writePiText } from './pi_messages_mock.mjs'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { test } from 'node:test'
import { fileURLToPath } from 'node:url'

const piAvailable = spawnSync('pi', ['--version']).status === 0
const extension = fileURLToPath(new URL('../../images/agent-sets/default/extensions/nautionette/index.ts', import.meta.url))
const traceparent = `00-${'a'.repeat(32)}-${'b'.repeat(16)}-01`
const images = [
  // Valid 1x1 red RGBA PNG. Pi 1.0 validates/normalizes prompt images;
  // the previous fixture had an invalid IDAT CRC and was correctly omitted.
  { type: 'image', mimeType: 'image/png', data: 'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR4nGP4z8DwHwAFAAH/iZk9HQAAAABJRU5ErkJggg==' },
  { type: 'image', mimeType: 'image/gif', data: 'R0lGODlhAQABAIAAAAAAAP///yH5BAEAAAAALAAAAAABAAEAAAIBRAA7' }
]

const reasoning = { supported: true, efforts: ['none', 'minimal', 'low', 'medium', 'high', 'xhigh', 'max'], format: 'openai' }

for (const [model, endpoint, pinnedApi, effort = null, metadata = {}] of [
  ['copilot/claude-sonnet-5', '/chat/completions'],
  ['copilot/gpt-6-astra', '/responses'],
  ['copilot/gpt-5', '/chat/completions', 'openai-completions'],
  ['copilot/claude-sonnet-5', '/responses', 'openai-responses'],
  ...['low', 'high', 'xhigh', 'max', null].map((effort) => [
    'copilot/gpt-6-astra', '/responses', 'openai-responses', effort,
    { ...reasoning, efforts: ['low', 'medium', 'high', 'xhigh', 'max'] }
  ]),
  ...['high', 'max', null].map((effort) => [
    'copilot/claude-sonnet-5', '/chat/completions', 'openai-completions', effort, reasoning
  ]),
  ...['minimal', 'none', 'max', null].map((effort) => [
    'openai/reasoner', '/chat/completions', 'openai-completions', effort, { ...reasoning, format: 'openrouter' }
  ]),
  ['openai/reasoner', '/responses', 'openai-responses', 'none', reasoning],
  ['custom/reasoner', '/chat/completions', 'openai-completions', 'none', reasoning]
]) {
  test(`real Pi preserves images and effort=${effort} on the ${pinnedApi ? 'pinned' : 'advertised'} ${model} endpoint`, { skip: !piAvailable, timeout: 30000 }, async () => {
    const requests = []
    const mcpTraceHeaders = []
    let catalogRequests = 0
    const server = createServer(async (req, res) => {
      let raw = ''
      for await (const chunk of req) raw += chunk
      const body = raw ? JSON.parse(raw) : {}
      if (req.url.endsWith('/models')) {
        catalogRequests++
        res.setHeader('content-type', 'application/json')
        res.end(JSON.stringify({ data: [{ id: model.slice(8), supported_endpoints: [endpoint] }] }))
        return
      }
      if (req.url === '/mcp') {
        mcpTraceHeaders.push(req.headers.traceparent)
        res.setHeader('content-type', 'application/json')
        res.end(JSON.stringify({ jsonrpc: '2.0', id: body.id, result: { tools: [] } }))
        return
      }
      requests.push({ path: req.url, body, traceparent: req.headers.traceparent })
      writePiText(res, 'Seen', { responseModel: model })
    })
    const dir = await mkdtemp(join(tmpdir(), 'pi-image-transport-'))
    let child
    try {
      server.listen(0, '127.0.0.1')
      await once(server, 'listening')
      const gateway = `http://127.0.0.1:${server.address().port}`
      child = spawn('pi', [
        '--mode', 'rpc', '--no-session', '--no-extensions', '-e', extension,
        '--no-context-files', '--no-skills', '--no-prompt-templates', '--no-tools',
        '--provider', 'nautionette', '--model', model
      ], {
        cwd: dir,
        env: { ...process.env, PI_CODING_AGENT_DIR: dir, PI_OFFLINE: '1', PI_TELEMETRY: '0',
          AGENTGATEWAY_URL: gateway, MCP_URL: `${gateway}/mcp`, AGENT_MODEL: model,
          TRACEPARENT: traceparent, NAUTIONETTE_TOOLS_JSON: 'null',
          NAUTIONETTE_MODEL_IMAGES: 'true', NAUTIONETTE_MODEL_API: pinnedApi || '',
          NAUTIONETTE_MODEL_REASONING: JSON.stringify(metadata), NAUTIONETTE_REASONING_EFFORT: effort || '' },
        stdio: ['pipe', 'pipe', 'pipe']
      })
      let stderr = '', buffer = '', answer = ''
      child.stderr.on('data', (chunk) => { stderr += chunk })
      const settled = new Promise((resolve, reject) => {
        const timer = setTimeout(() => { child.kill(); reject(new Error(`Pi timed out: ${stderr}`)) }, 20000)
        child.on('error', (error) => { clearTimeout(timer); reject(error) })
        child.on('close', (code) => { clearTimeout(timer); reject(new Error(`Pi exited ${code}: ${stderr}`)) })
        child.stdout.setEncoding('utf8')
        child.stdout.on('data', (chunk) => {
          buffer += chunk
          let index
          while ((index = buffer.indexOf('\n')) !== -1) {
            const line = buffer.slice(0, index); buffer = buffer.slice(index + 1)
            if (!line.trim()) continue
            const event = JSON.parse(line)
            if (event.type === 'message_end' && event.message.role === 'assistant') {
              answer = event.message.content.filter((part) => part.type === 'text').map((part) => part.text).join('')
            }
            if (event.type === 'agent_settled') { clearTimeout(timer); resolve() }
          }
        })
      })
      child.stdin.write(JSON.stringify({ type: 'prompt', message: 'Describe these images.', images }) + '\n')
      await settled
      assert.equal(answer, 'Seen')
      assert.equal(requests.length, 1)
      assert.equal(catalogRequests, 0)
      assert.equal(requests[0].path, '/v1/messages')
      assert.equal(requests[0].traceparent, traceparent, 'Trace context survives real Pi startup')
      assert.ok(mcpTraceHeaders.length > 0)
      assert.ok(mcpTraceHeaders.every((header) => header === undefined), 'MCP is not a model request')
      const body = requests[0].body
      assert.equal(body.model, model)
      if (effort === null) {
        assert.notEqual(body.options?.reasoning, 'none', 'Provider default must not mean none/disabled')
      } else if (effort === 'none') {
        assert.equal(body.options?.reasoning, undefined)
      } else {
        assert.equal(body.options?.reasoning, effort, 'Exact effort must reach pi-messages without clamping')
      }
      const user = piMessages(body).find((message) => message.role === 'user')
      const wireImages = user.content.filter((part) => part.type === 'image')
        .map((part) => `data:${part.mimeType};base64,${part.data}`)
      assert.deepEqual(wireImages, images.map((image) => `data:${image.mimeType};base64,${image.data}`))
    } finally {
      if (child && child.exitCode === null && child.signalCode === null) {
        const closed = once(child, 'close'); child.kill(); await closed
      }
      server.closeAllConnections()
      await new Promise((resolve) => server.close(resolve))
      await rm(dir, { recursive: true, force: true })
    }
  })
}
