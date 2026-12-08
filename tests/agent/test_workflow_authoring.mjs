import assert from 'node:assert/strict'
import { spawn } from 'node:child_process'
import { once } from 'node:events'
import { mkdir, mkdtemp, readFile, rm, symlink, writeFile } from 'node:fs/promises'
import { createServer } from 'node:http'
import { join } from 'node:path'
import { test } from 'node:test'
import { workflowAuthoringInput, workflowAuthoringSchema } from '../../images/agent-sets/default/extensions/nautionette/workflow-authoring.ts'
import { piTools, writePiText, writePiToolCall } from './pi_messages_mock.mjs'

const sourceSchema = {
  type: 'object', additionalProperties: false,
  properties: { code: { type: 'string' }, files: { type: 'object', additionalProperties: { type: 'string' } } },
  required: ['code'],
}
const flat = name => ({ name, inputSchema: {
  ...sourceSchema,
  properties: { ...sourceSchema.properties, name: { type: 'string' }, message: { type: 'string' } },
  required: ['name', 'code'],
} })
const backend = (name, validating = false) => ({ name, inputSchema: {
  type: 'object', additionalProperties: false,
  properties: { ...(validating ? {} : { name: { type: 'string' } }), body: { $ref: '#/$defs/Source' } },
  required: validating ? [] : ['name', 'body'],
  $defs: { Source: validating ? {
    type: 'object', additionalProperties: true,
    properties: { ...sourceSchema.properties, name: { type: 'string', default: '' }, code: { type: 'string', default: '' } },
  } : { ...sourceSchema, properties: { ...sourceSchema.properties, message: { type: 'string' } } } },
} })
const write = flat('workflows_write_workflow')
const validate = flat('workflows_validate_workflow')
const deploy = backend('backend_deploy_workflow')
const backendValidate = backend('backend_validate_workflow', true)

async function fixture(t) {
  const dir = await mkdtemp('/workspace/workflow-authoring-')
  t.after(() => rm(dir, { recursive: true, force: true }))
  return dir
}

test('adds mutually exclusive source options to flat and referenced or inline body schemas', () => {
  const original = JSON.stringify([write, validate, deploy, backendValidate])
  for (const tool of [write, validate, deploy, backendValidate]) {
    const augmented = workflowAuthoringSchema(tool)
    const target = augmented.$defs?.Source ?? augmented
    assert.ok(target.properties.code_path)
    assert.ok(target.properties.folder_path)
    assert.equal(target.properties.files.type, 'object')
    assert.ok(!target.required.includes('code'))
    assert.deepEqual(target.oneOf.map(branch => branch.required[0]), ['code', 'code_path', 'folder_path'])
    assert.equal(workflowAuthoringSchema(tool, true), tool.inputSchema)
  }
  assert.equal(JSON.stringify([write, validate, deploy, backendValidate]), original)
  const optional = { name: 'backend_validate_workflow', inputSchema: { type: 'object', properties: {
    body: { type: 'object', properties: { code: { type: 'string', default: '' } } },
  } } }
  const schema = workflowAuthoringSchema(optional)
  assert.deepEqual(schema.required, ['body'])
  assert.ok(schema.properties.body.properties.code_path)
  assert.ok(!schema.properties.body.properties.folder_path)
  const other = { ...write, name: 'not_a_workflow_tool' }
  assert.equal(workflowAuthoringSchema(other), other.inputSchema)
})

test('converts only the dispatch payload and preserves inline code and extra fields', async t => {
  const dir = await fixture(t)
  const file = join(dir, 'one.py')
  await writeFile(file, '# source café\n')
  for (const tool of [write, validate, deploy, backendValidate]) {
    const shape = source => tool === deploy ? { name: 'sample', body: { message: 'note', ...source } }
      : tool === backendValidate ? { body: { name: 'sample', ...source } }
        : { name: 'sample', ...(tool === write ? { message: 'note' } : {}), ...source }
    const inline = shape({ code: '# inline', files: { 'lib.py': '' } })
    assert.equal(await workflowAuthoringInput(tool, inline), inline)
    const local = shape({ code_path: file })
    assert.deepEqual(await workflowAuthoringInput(tool, local), shape({ code: '# source café\n' }))
    assert.deepEqual(local, shape({ code_path: file }))
    for (const source of [ { code_path: '' }, { folder_path: null } ]) {
      await assert.rejects(workflowAuthoringInput(tool, shape(source)), /non-empty/)
      await assert.rejects(workflowAuthoringInput(tool, shape(source), true), /member mode/)
    }
    for (const source of [{ code: '', code_path: file }, { files: {}, folder_path: dir }, { folder_path: dir, code_path: file }]) {
      await assert.rejects(workflowAuthoringInput(tool, shape(source)), /exactly one/)
    }
  }
  const legacy = { name: validate.name, inputSchema: { properties: { code: { type: 'string' } }, required: ['code'] } }
  assert.ok(!workflowAuthoringSchema(legacy).properties.folder_path)
  await assert.rejects(workflowAuthoringInput(legacy, { folder_path: dir }), /does not yet support/)
  assert.deepEqual(await workflowAuthoringInput(legacy, { code_path: file }), { code: '# source café\n' })
  const cancelled = new Error('call cancelled')
  await assert.rejects(workflowAuthoringInput(write, { folder_path: dir }, false, AbortSignal.abort(cancelled)), cancelled)
})

test('collects recursive Python sources, ignores hidden paths, caches and data, and requires the root entry', async t => {
  const dir = await fixture(t)
  const folder = { folder_path: dir }
  await mkdir(join(dir, 'pkg'))
  await writeFile(join(dir, 'pkg', 'workflow.py'), '# nested entry is a helper')
  await assert.rejects(workflowAuthoringInput(write, folder), /requires workflow.py at its root/)
  await writeFile(join(dir, 'workflow.py'), '# entry')
  await writeFile(join(dir, 'pkg', '__init__.py'), '')
  await writeFile(join(dir, 'README.md'), 'not source')
  for (const ignored of ['.git', '__pycache__']) {
    await mkdir(join(dir, ignored))
    await writeFile(join(dir, ignored, 'ignore.py'), 'ignore')
  }
  assert.deepEqual(await workflowAuthoringInput(write, folder), {
    code: '# entry', files: { 'pkg/__init__.py': '', 'pkg/workflow.py': '# nested entry is a helper' },
  })
  assert.deepEqual(await workflowAuthoringInput(deploy, { body: folder }), {
    body: { code: '# entry', files: { 'pkg/__init__.py': '', 'pkg/workflow.py': '# nested entry is a helper' } },
  })
})

test('rejects symlink files or ancestors, paths outside the roots, and traversal', async t => {
  const dir = await fixture(t)
  await mkdir(join(dir, 'real'))
  await writeFile(join(dir, 'real', 'workflow.py'), 'CONTENT_NOT_IN_ERRORS')
  await symlink(join(dir, 'real'), join(dir, 'link'))
  await symlink(join(dir, 'real', 'workflow.py'), join(dir, 'file.py'))
  const rejects = (args, reason) => assert.rejects(workflowAuthoringInput(write, args), reason)
  await rejects({ code_path: '/etc/not-source.py' }, /must be in \/workspace or \/projects/)
  await rejects({ code_path: `${dir}/link/../file.py` }, /cannot contain/)
  await rejects({ code_path: join(dir, 'file.py') }, /not symlinks/)
  await rejects({ code_path: join(dir, 'link', 'workflow.py') }, /not symlinks/)
  await rejects({ folder_path: join(dir, 'link') }, /not symlinks/)
  await writeFile(join(dir, 'workflow.py'), '# root entry')
  await rejects({ folder_path: dir }, /cannot contain symlinks/)
})

test('enforces total byte and file counts including the entry and validates UTF-8', async t => {
  const dir = await fixture(t)
  const code_path = join(dir, 'workflow.py')
  const folder_path = dir
  await writeFile(code_path, 'é'.repeat(128_000))
  assert.equal((await workflowAuthoringInput(write, { code_path })).code.length, 128_000)
  await writeFile(join(dir, 'other.py'), '#')
  await assert.rejects(workflowAuthoringInput(write, { folder_path }), /256000 bytes/)
  await writeFile(code_path, Buffer.alloc(256_001))
  await assert.rejects(workflowAuthoringInput(write, { code_path }), /256000 bytes/)
  await writeFile(code_path, Buffer.from([255]))
  await assert.rejects(workflowAuthoringInput(write, { code_path }), /valid UTF-8/)
  await writeFile(code_path, '# code')
  for (let i = 0; i < 62; i++) await writeFile(join(dir, `extra${i}.py`), '')
  assert.equal(Object.keys((await workflowAuthoringInput(write, { folder_path })).files).length, 63)
  await writeFile(join(dir, 'too_many.py'), '')
  await assert.rejects(workflowAuthoringInput(write, { folder_path }), /64 Python files/)
})

const extension = new URL('../../images/agent-sets/default/extensions/nautionette/index.ts', import.meta.url)

for (const member of [false, true]) test(`real Pi ${member ? 'denies local sources in member mode' : 'keeps expanded source and the actor out of model context'}`, { timeout: 15000 }, async t => {
  const tool = member ? backendValidate : deploy
  const dir = await fixture(t)
  const config = join(dir, 'agent')
  await mkdir(config)
  const entry = '# LOCAL_ENTRY_SENTINEL'
  const helper = '# LOCAL_HELPER_SENTINEL'
  const actor = 'mock_workflow_authoring_actor_for_test_1234'
  const grantFile = join(dir, 'grant.json')
  const session = join(dir, 'session.jsonl')
  await writeFile(join(dir, 'workflow.py'), entry)
  await writeFile(join(dir, 'helper.py'), helper)
  await writeFile(grantFile, JSON.stringify({ grant: actor }))
  const requests = [], dispatched = []
  const server = createServer(async (req, res) => {
    let raw = ''; for await (const chunk of req) raw += chunk
    const payload = raw ? JSON.parse(raw) : {}
    if (req.url === '/v1/messages') {
      requests.push(payload)
      if (requests.length === 1) writePiToolCall(res, 'authoring-1', tool.name, member
        ? { body: { name: 'example', folder_path: '.' } }
        : { name: 'example', body: { folder_path: '.' } })
      else writePiText(res, 'Done')
      return
    }
    if (req.method === 'DELETE') { res.writeHead(204); return res.end() }
    if (payload.method === 'notifications/initialized') { res.writeHead(202); return res.end() }
    let result
    if (payload.method === 'initialize') {
      result = { protocolVersion: '2025-06-18', capabilities: { tools: {} }, serverInfo: { name: 'fixture', version: '1' } }
      res.setHeader('mcp-session-id', 'workflow-authoring-fixture')
    } else if (payload.method === 'tools/list') result = { tools: [{ ...tool, description: 'Process workflow source' }] }
    else {
      dispatched.push(payload.params)
      result = { content: [{ type: 'text', text: '{"ready":true}' }] }
    }
    res.writeHead(200, { 'content-type': 'application/json' })
    res.end(JSON.stringify({ jsonrpc: '2.0', id: payload.id, result }))
  })
  server.listen(0, '127.0.0.1'); await once(server, 'listening')
  t.after(async () => { server.closeAllConnections(); await new Promise(resolve => server.close(resolve)) })
  const origin = `http://127.0.0.1:${server.address().port}`
  const child = spawn('pi', ['--mode', 'json', '--session', session, '--no-extensions', '--no-context-files', '--no-skills',
    '--no-prompt-templates', '-e', extension.pathname, '--provider', 'nautionette', '--model', 'test-model', '--approve', '--', 'Validate source handling'], {
    cwd: dir, timeout: 12000, stdio: ['ignore', 'pipe', 'pipe'], env: { ...process.env,
      HOME: dir, PI_CODING_AGENT_DIR: config, PI_OFFLINE: '1', PI_TELEMETRY: '0', AGENT_MODEL: 'test-model', AGENTGATEWAY_URL: origin,
      MCP_URL: origin + '/mcp', NAUTIONETTE_TOOLS_JSON: JSON.stringify([tool.name]), NAUTIONETTE_MCP_TARGETS_JSON: '["backend"]',
      NAUTIONETTE_ARTCRAFT_JSON: '[]', NAUTIONETTE_TURN_ID: '', NAUTIONETTE_OUTPUT_GRANT_FILE: grantFile,
      NAUTIONETTE_MEMBER_MODE: String(member), NAUTIONETTE_MODEL_REASONING: '{"supported":false}',
      NAUTIONETTE_REASONING_EFFORT: '', NAUTIONETTE_MODEL_FALLBACKS: '[]', NODE_OPTIONS: '',
    },
  })
  let diagnostics = ''
  child.stderr.on('data', chunk => { diagnostics += chunk })
  child.stdout.on('data', chunk => { diagnostics += chunk })
  const [code] = await once(child, 'close')
  assert.equal(code, 0, diagnostics)
  const tools = JSON.stringify(piTools(requests[0]))
  const transcript = await readFile(session, 'utf8')
  assert.match(transcript, /folder_path/)
  if (member) {
    assert.doesNotMatch(tools, /folder_path|code_path/)
    assert.deepEqual(dispatched, [])
    // The validate body's upstream schema permits extra fields. Even a
    // model-supplied path that passes it cannot trigger a local filesystem read.
    assert.match(transcript, /Local workflow source paths are not available in member mode/)
  } else {
    assert.match(tools, /folder_path/)
    assert.deepEqual(dispatched, [{ name: tool.name, arguments: {
      name: 'example', body: { code: entry, files: { 'helper.py': helper } }, __denkzeug_actor: actor,
    } }], diagnostics)
  }
  for (const recorded of [transcript, JSON.stringify(requests), diagnostics]) {
    assert.doesNotMatch(recorded, /LOCAL_ENTRY_SENTINEL|LOCAL_HELPER_SENTINEL|mock_workflow_authoring_actor_for_test/)
  }
})
