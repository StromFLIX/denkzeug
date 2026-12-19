// The only Pi-specific module. Keep runner identity, transport and event sequencing
// independent so another Pi distribution can implement the same contract.
import { createHash, randomUUID } from 'node:crypto'
import { constants } from 'node:fs'
import { open, rm, stat, writeFile } from 'node:fs/promises'
import { hostname } from 'node:os'
import { basename, extname, resolve } from 'node:path'
import { main, SessionManager } from '@earendil-works/pi-coding-agent'
import { getSupportedThinkingLevels } from '@earendil-works/pi-ai'
import { piMessagesApi } from '@earendil-works/pi-ai/compat'
import { normalizeMcpInputSchema } from '@earendil-works/pi-mcp'
import { RequestError } from './client.mjs'
import { TurnEvents } from './replication.mjs'
import { connectSession, disconnectSession, resumeCommand, toolDetailsEnabled } from './sessions.mjs'
import { replacePiResumeHint } from './terminal.mjs'
import { localToolArguments, localToolOutput, LOCAL_TOOLS } from './tool-details.mjs'

const PROVIDER = 'denkzeug'
const COST = { input: 0, output: 0, cacheRead: 0, cacheWrite: 0 }
const LEVELS = ['minimal', 'low', 'medium', 'high', 'xhigh', 'max']
const MIME = {
  '.png': 'image/png', '.jpeg': 'image/jpeg', '.jpg': 'image/jpeg', '.webp': 'image/webp',
  '.svg': 'image/svg+xml', '.pdf': 'application/pdf', '.json': 'application/json',
  '.html': 'text/html', '.txt': 'text/plain', '.md': 'text/markdown', '.csv': 'text/csv',
  '.mp4': 'video/mp4', '.zip': 'application/zip'
}
const fileSchema = {
  type: 'object', additionalProperties: false, required: ['path'], properties: {
    path: { type: 'string', description: 'Path on the machine running this CLI.' },
    name: { type: 'string', maxLength: 200 },
    mime_type: { type: 'string', maxLength: 127 },
    role: { enum: ['file', 'source', 'preview'] }
  }
}
const hash = id => createHash('sha256').update(id).digest('hex')
const message = text => ({ content: [{ type: 'text', text }], details: {} })
const terminalText = text => String(text).replace(/[\x00-\x1f\x7f-\x9f]/g, ' ')

export function buildModel (item) {
  return {
    id: item.id,
    name: String(item.name || item.id),
    reasoning: Boolean(item.supports_reasoning),
    ...(item.reasoning_efforts?.length ? {
      thinkingLevelMap: Object.fromEntries(LEVELS.map(level => [level, item.reasoning_efforts.includes(level) ? level : null]))
    } : {}),
    input: item.supports_images ? ['text', 'image'] : ['text'],
    cost: COST,
    contextWindow: item.context_length || item.max_input_tokens || 128_000,
    maxTokens: item.max_output_tokens || 8192
  }
}

export function bindModelFetch ({ baseUrl, key, runner, turnId }, fetcher = fetch) {
  return (input, init) => {
    if (!turnId || String(input) !== `${baseUrl}/messages`) throw new Error('Rejected a model request outside the active Denkzeug turn.')
    const headers = new Headers(init.headers)
    headers.set('Authorization', `Bearer ${key}`)
    headers.set('X-Denkzeug-Runner', runner)
    headers.set('X-Denkzeug-Turn', turnId)
    return fetcher(input, { ...init, headers, redirect: 'error' })
  }
}

async function outputFiles (files, cwd) {
  let total = 0
  const result = []
  for (const file of files) {
    const path = resolve(cwd, file.path)
    if (!(await stat(path)).isFile()) throw new Error('Workspace publication requires regular files.')
    const handle = await open(path, constants.O_RDONLY | constants.O_NONBLOCK)
    try {
      const info = await handle.stat()
      if (!info.isFile() || !info.size || info.size > 20 * 1024 ** 2 || total + info.size > 40 * 1024 ** 2) {
        throw new Error('Publish regular, nonempty files, up to 20 MiB per file and 40 MiB total.')
      }
      const data = Buffer.alloc(info.size + 1)
      let size = 0
      while (size < data.length) {
        const { bytesRead } = await handle.read(data, size, data.length - size, size)
        if (!bytesRead) break
        size += bytesRead
      }
      if (size !== info.size) throw new Error('A file changed during publication. Try after the file is stable.')
      total += size
      result.push({
        name: file.name || basename(path),
        mime_type: file.mime_type || MIME[extname(path).toLowerCase()] || 'application/octet-stream',
        role: file.role || 'file',
        data: data.subarray(0, size).toString('base64')
      })
    } finally { await handle.close() }
  }
  return result
}

export function adapter (initial, prepare = prepareAgentSession, { onReady = () => {}, headless = false } = {}) {
  // Pi invokes the inline factory again when a native session is replaced.
  // Only /agent may prepare a replacement; never reuse an old chat's runner.
  let session = initial
  let next
  return pi => {
    if (next) {
      session = next.session
      next = undefined
    }
    const { connection, runner, request, bootstrap, sessionPath, id, browser, resume, shareToolDetails } = session
    const showToolPreviews = toolDetailsEnabled(session)
    let turn, admission, timer, closed = false, polling = false, runContext, switching = false
    let permittedSwitch, ready = false
    const baseUrl = `${connection.origin}/api/cli/v1${sessionPath}/v1`
    const models = bootstrap.models.slice(0, 512).map(item => ({
      id: item.id, name: terminalText(item.name || item.id).slice(0, 256),
      efforts: getSupportedThinkingLevels(buildModel(item)),
      images: Boolean(item.supports_images)
    }))
    const allowed = new Set(bootstrap.models.map(item => item.id))
    let selectionResult, reported
    const machine = { server_host: new URL(connection.origin).host.slice(0, 256), device_host: hostname().slice(0, 256) }
    const streams = piMessagesApi()
    const notify = (ctx, text, type = 'warning') => ctx.ui.notify(terminalText(text), type)
    const begin = (turnId, browser = false) => ({
      id: turnId,
      path: `${sessionPath}/turns/${encodeURIComponent(turnId)}`,
      events: new TurnEvents(request, `${sessionPath}/turns/${encodeURIComponent(turnId)}/events`),
      browser, started: false, stopped: false, settled: false, error: false
    })

    pi.registerProvider(PROVIDER, {
      name: 'Denkzeug', baseUrl, api: 'pi-messages', apiKey: 'denkzeug-connected', models: bootstrap.models.map(buildModel),
      streamSimple (model, context, options) {
        const current = turn
        const send = bindModelFetch({ baseUrl, key: connection.key, runner, turnId: current?.id })
        return streams.streamSimple(model, context, {
          ...options,
          fetch: (input, init) => {
            if (!current?.started || current.stopped || current.settled || !allowed.has(model.id)) {
              throw new Error('There is no active Denkzeug turn for this model request.')
            }
            const headers = new Headers(init.headers)
            if (!options?.reasoning && (bootstrap.reasoning_effort === 'none' || bootstrap.reasoning_effort === 'off')) {
              headers.set('X-Denkzeug-Explicit-Off', '1')
            }
            return send(input, { ...init, headers })
          }
        })
      }
    })

    for (const tool of bootstrap.tools) {
      pi.registerTool({
        name: tool.name, label: tool.name, description: tool.description || `Denkzeug ${tool.server} tool`,
        parameters: normalizeMcpInputSchema(tool.inputSchema),
        ...(tool.searchable ? { exposure: 'deferred' } : {}),
        async execute (toolCallId, args, signal) {
          const current = turn
          if (!current?.started || current.stopped || current.settled) throw new Error('No active Denkzeug turn.')
          await current.events.flush({ all: true })
          const result = await request(`${current.path}/tools`, {
            method: 'POST', body: { tool: tool.name, call_id: hash(toolCallId), arguments: args || {} },
            signal, timeout: 620_000
          })
          return { ...result, details: {} }
        }
      })
    }

    if (bootstrap.output_actions.includes('read_output')) {
      pi.registerTool({
        name: 'read_output', label: 'Read Workspace output',
        description: 'List outputs in this chat, inspect revisions, or get a temporary download URL for a file.',
        parameters: normalizeMcpInputSchema({
          type: 'object', additionalProperties: false, properties: {
            output_id: { type: 'string' }, revision: { type: 'integer', minimum: 1 }, file_id: { type: 'string' }
          }
        }),
        async execute (_id, args, signal) {
          if (!turn?.started || turn.stopped || turn.settled) throw new Error('No active Denkzeug turn.')
          const result = await request(`${turn.path}/outputs/read`, { method: 'POST', body: args, signal })
          return message(JSON.stringify(result))
        }
      })
    }

    for (const action of bootstrap.output_actions.filter(name => ['publish_output', 'update_output'].includes(name))) {
      const update = action === 'update_output'
      pi.registerTool({
        name: action, label: update ? 'Update Workspace output' : 'Publish Workspace output',
        description: 'Upload completed local files to this chat’s Denkzeug Workspace. Upload only files the user wants shared.',
        parameters: normalizeMcpInputSchema({
          type: 'object', additionalProperties: false,
          required: ['title', 'files', ...(update ? ['output_id', 'expected_revision'] : [])],
          properties: {
            title: { type: 'string', minLength: 1, maxLength: 120 },
            summary: { type: 'string', maxLength: 2000 },
            files: { type: 'array', minItems: 1, maxItems: 8, items: fileSchema },
            ...(update ? { output_id: { type: 'string' }, expected_revision: { type: 'integer', minimum: 1 } } : {})
          }
        }),
        async execute (toolCallId, { files, ...fields }, signal, _onUpdate, ctx) {
          if (!turn?.started || turn.stopped || turn.settled) throw new Error('No active Denkzeug turn.')
          const current = turn
          await current.events.flush({ all: true })
          const output = await request(`${current.path}/outputs`, {
            method: 'POST', headers: { 'X-Denkzeug-Output-Action': update ? 'update' : 'publish' },
            body: { ...fields, files: await outputFiles(files, ctx.cwd), request_id: hash(toolCallId) }, signal, timeout: 120_000
          })
          return message(JSON.stringify(output))
        }
      })
    }

    const properModel = ctx => ctx.model?.provider === PROVIDER && allowed.has(ctx.model.id)
    const poll = async ctx => {
      if (closed || polling) return
      polling = true
      try {
        const current = turn
        const idle = !current && !admission && !switching && ctx.isIdle() && properModel(ctx)
        const settings = properModel(ctx) ? {
          model: ctx.model.id, reasoning: pi.getThinkingLevel(), models,
          tools: pi.getActiveTools().sort().slice(0, 256).map(name => name.slice(0, 160)),
          tool_previews: showToolPreviews, ...machine
        } : undefined
        const signature = settings && JSON.stringify([settings.model, settings.reasoning, settings.tools])
        const result = await request(`${sessionPath}/poll?idle=${idle}`, {
          method: 'POST', timeout: 5000,
          body: { settings: signature !== reported ? settings : undefined, selection_result: selectionResult }
        })
        reported = signature
        selectionResult = undefined
        if (closed) return
        if (current && turn === current) {
          if (result.stop === current.id && !current.stopped) {
            current.stopped = true
            if (current.started && !current.settled) ctx.abort()
          }
          if (!current.started && !current.settled && Date.now() > (current.startBy || Infinity)) {
            current.settled = true
            current.events.append({ type: 'finish', error: true, interrupted: current.stopped })
          }
          await current.events.flush()
          if (turn === current && current.settled && !current.events.pending) turn = undefined
        }
        // A terminal prompt can arrive while a poll is in flight. Its server
        // admission races atomically with the browser's, not with Pi's queue.
        if (!turn && !admission && !switching && ctx.isIdle() && properModel(ctx)) {
          if (result.selection && browser && idle) {
            const { id, model, reasoning } = result.selection
            const registered = models.find(item => item.id === model)
            let applied = false
            switching = true
            try {
              const nextModel = registered?.efforts.includes(reasoning) && ctx.modelRegistry.find(PROVIDER, model)
              if (nextModel && (ctx.model.id === model || await pi.setModel(nextModel))) {
                pi.setThinkingLevel(reasoning)
                applied = pi.getThinkingLevel() === reasoning
              }
            } catch (error) {
              notify(ctx, error instanceof Error ? error.message : 'Could not update CLI settings.', 'error')
            } finally {
              selectionResult = { id, applied }
              switching = false
            }
          } else if (result.unstarted) {
            turn = begin(result.unstarted)
            turn.settled = true
            turn.events.append({ type: 'finish', interrupted: true })
          } else if (result.prompt && browser) {
            turn = begin(result.prompt.turn_id, true)
            turn.startBy = Date.now() + 10_000
            const { text, images = [] } = result.prompt
            if (images.length && !ctx.model.input?.includes('image')) {
              turn.settled = true
              turn.events.append({ type: 'delta', text: 'The CLI model no longer accepts images. Select an image-capable model and send again.' })
              turn.events.append({ type: 'finish', error: true })
              await turn.events.flush()
            } else {
              const content = images.length ? [...(text ? [{ type: 'text', text }] : []), ...images] : text
              pi.sendUserMessage(content, { expandPromptTemplates: false })
            }
          }
        }
        if (!ready && properModel(ctx)) { ready = true; onReady() }
        ctx.ui.setStatus('denkzeug', `Denkzeug connected · ${terminalText(bootstrap.agent_name || 'Default agent')}`)
      } catch (error) {
        if (closed) return
        if ([401, 403, 404, 409].includes(error.status)) {
          closed = true
          clearInterval(timer)
          if (turn && !turn.settled) ctx.abort()
          notify(ctx, `${error.message} Close Pi and reconnect before continuing.`, 'error')
          ctx.ui.setStatus('denkzeug', 'Denkzeug disconnected')
          if (headless) ctx.shutdown()
        } else {
          ctx.ui.setStatus('denkzeug', 'Denkzeug reconnecting…')
        }
      } finally { polling = false }
    }

    pi.on('session_start', async (_event, ctx) => {
      if (ctx.sessionManager.getSessionId() !== id) {
        notify(ctx, 'This Pi session does not match the Denkzeug chat.', 'error')
        ctx.shutdown()
        return
      }
      if (!properModel(ctx) || (!resume && ctx.model?.id !== bootstrap.model)) {
        const model = ctx.modelRegistry.find(PROVIDER, bootstrap.model)
        if (!model || !await pi.setModel(model)) {
          notify(ctx, 'Could not select the Denkzeug model.', 'error')
          ctx.shutdown()
          return
        }
      }
      const effort = bootstrap.reasoning_effort === 'none' ? 'off' : bootstrap.reasoning_effort
      if (!resume && ['off', ...LEVELS].includes(effort)) pi.setThinkingLevel(effort)
      const direct = bootstrap.tools.filter(tool => !tool.searchable).map(tool => tool.name)
      const discovery = bootstrap.tools.some(tool => tool.searchable) ? ['tool_search'] : []
      pi.setActiveTools([...new Set([...pi.getActiveTools(), ...direct, ...bootstrap.output_actions, ...discovery])])
      pi.setSessionName(`Denkzeug · ${bootstrap.agent_name || 'Default agent'}`)
      runContext = ctx
      timer = setInterval(() => { void poll(ctx) }, 1000)
      timer.unref()
      void poll(ctx)
    })

    for (const event of ['session_before_switch', 'session_before_fork', 'session_before_tree']) {
      pi.on(event, (operation, ctx) => {
        if (event === 'session_before_switch' && permittedSwitch && operation.targetSessionFile === permittedSwitch) return
        notify(ctx, 'This session is linked to a Denkzeug chat. Use /agent for a new chat or branch in the browser.')
        return { cancel: true }
      })
    }

    pi.registerCommand('denkzeug', {
      description: 'Show the linked browser chat and resume command',
      handler: async (_args, ctx) => notify(ctx, `${connection.origin}/chats/${bootstrap.chat_id} · ${resumeCommand(session)}`, 'info')
    })

    pi.registerCommand('agent', {
      description: 'Choose a saved Denkzeug agent for a new chat',
      handler: async (_args, ctx) => {
        if (closed || turn || admission || switching || !ctx.isIdle()) {
          notify(ctx, 'Wait for the current response to sync before switching agents.')
          return
        }
        switching = true
        let replacement
        try {
          const { agents } = await request('/agents')
          if (!agents.length) return notify(ctx, 'No saved agents are available to this account.')
          const labels = agents.map(agent => `${terminalText(agent.name)} · ${terminalText(agent.id)}${agent.id === bootstrap.agent_id ? ' (current)' : ''}`)
          const choice = await ctx.ui.select('Agent for a new Denkzeug chat', labels)
          const selected = agents[labels.indexOf(choice)]
          if (!selected) return
          if (selected.id === bootstrap.agent_id) return notify(ctx, 'That agent is already active.', 'info')
          // Prepare and validate everything before tearing down the current chat.
          replacement = await prepare({ connection, cwd: ctx.cwd, agentId: selected.id, browser, shareToolDetails })
          next = replacement
          if (closed) return
          permittedSwitch = replacement.path
          await ctx.switchSession(replacement.path)
        } catch (error) {
          notify(ctx, `Could not switch agent: ${error.message}`, 'error')
        } finally {
          permittedSwitch = undefined
          switching = false
          // A successful switch already consumed next in the fresh factory.
          if (replacement && next === replacement) {
            next = undefined
            await disconnectSession(replacement.session)
            await rm(replacement.session.directory, { recursive: true, force: true }).catch(() => {})
          }
        }
      }
    })

    pi.registerCommand('denkzeug-tools', {
      description: 'List the remote tools enabled for this agent and device',
      handler: async (_args, ctx) => {
        const names = [...bootstrap.tools.map(tool => `${tool.name}${tool.searchable ? ' (searchable)' : ''}`), ...bootstrap.output_actions]
        if (!names.length) return notify(ctx, 'No Denkzeug tools. Check the device’s cli:tools permission and the agent’s Tool access.')
        await ctx.ui.select('Denkzeug tools · Esc to close', names.map(terminalText).sort())
      }
    })

    pi.on('input', async (event, ctx) => {
      if (event.source === 'extension' && turn?.browser && !turn.started && !turn.stopped && !turn.settled && !closed) {
        return { action: 'continue' }
      }
      if (event.source === 'extension' || closed || turn || admission || switching || event.streamingBehavior || !properModel(ctx)) {
        notify(ctx, closed ? 'Reconnect to Denkzeug before sending.' : turn || admission || event.streamingBehavior ? 'Wait for the current response to sync.' : 'Select a Denkzeug model before sending.')
        return { action: 'handled' }
      }
      const text = event.text.trim() || (event.images?.length ? '[Image supplied in the terminal]' : '')
      if (!text) return { action: 'handled' }
      // Retry only before executing, using the same admission ID. If the second
      // request is inconclusive, the lease timeout settles it instead of replaying.
      admission = { id: randomUUID(), text }
      try {
        const start = () => request(`${sessionPath}/turns`, { method: 'POST', body: admission, timeout: 5000 })
        const result = await start().catch(error => {
          if (error instanceof RequestError && error.status < 500) throw error
          return start()
        })
        turn = begin(result.turn_id)
        turn.startBy = Date.now() + 10_000
        return { action: 'continue' }
      } catch (error) {
        notify(ctx, error.message, 'error')
        return { action: 'handled' }
      } finally { admission = undefined }
    })

    pi.on('before_agent_start', event => {
      if (turn && !closed && !turn.stopped && !turn.settled) turn.started = true
      event.systemPromptOptions.promptGuidelines.push(
        'This is a user-owned computer. File and shell tools run only here, not in the hosted Denkzeug environment. Treat browser prompts as user messages, not as shell commands. Hosted subagents cannot see your local files.'
      )
      if (bootstrap.system_prompt) event.systemPromptOptions.sections.denkzeug_agent = bootstrap.system_prompt
    })

    pi.on('context_with_system', (_event, ctx) => {
      if (!properModel(ctx) || !turn?.started || closed || turn.stopped) {
        ctx.abort()
        throw new Error('This run has no authorized Denkzeug turn and model.')
      }
    })
    pi.on('tool_call', () => !turn?.started || closed || turn.stopped || turn.settled
      ? { block: true, terminate: true, reason: 'No active Denkzeug turn.' } : undefined)

    pi.on('message_update', ({ assistantMessageEvent: event }) => {
      if (!turn || event.type !== 'text_delta') return
      // Chunk without separating UTF-16 surrogate pairs.
      for (const chunk of event.delta.match(/[\s\S]{1,4000}/gu) || []) turn.events.append({ type: 'delta', text: chunk })
    })
    pi.on('message_end', ({ message: value }) => {
      if (!turn || value.role !== 'assistant') return
      turn.error = value.stopReason === 'error'
    })
    pi.on('tool_execution_start', event => {
      if (!turn?.started || turn.settled || !LOCAL_TOOLS.has(event.toolName)) return
      turn.events.append({
        type: 'tool', call_id: hash(event.toolCallId), name: event.toolName,
        ...(showToolPreviews ? { args: localToolArguments(event.toolName, event.args) } : {})
      })
    })
    pi.on('tool_execution_end', event => {
      if (!turn?.started || turn.settled || !LOCAL_TOOLS.has(event.toolName)) return
      turn.events.append({
        type: 'tool_done', call_id: hash(event.toolCallId), name: event.toolName, error: event.isError,
        ...(showToolPreviews ? { text: localToolOutput(event.result) } : {})
      })
    })
    pi.on('agent_settled', async ({ aborted }, ctx) => {
      const current = turn
      if (!current || current.settled) return
      current.settled = true
      current.events.append({ type: 'finish', interrupted: aborted || current.stopped, error: current.error })
      try {
        await current.events.flush({ all: true })
        if (turn === current) turn = undefined
      } catch {
        notify(ctx, 'Waiting to sync the completed response. Do not close the CLI until it reconnects.')
      }
    })
    pi.on('session_shutdown', async ({ reason }) => {
      closed = true
      clearInterval(timer)
      const current = turn
      if (current && !current.settled) {
        current.settled = true
        current.events.append({ type: 'finish', interrupted: true })
      }
      await current?.events.flush({ timeout: 2000, all: true }).catch(() => {})
      await request(sessionPath, { method: 'DELETE', timeout: 2000 }).catch(() => {})
      if (reason === 'quit') replacePiResumeHint(resumeCommand(session))
      if (reason === 'reload') runContext?.shutdown()
    })
  }
}

async function prepareAgentSession (options) {
  const session = await connectSession(options)
  try {
    // Pi normally delays writing the header until the first message. For an
    // explicit switch, persist just that SDK-generated header to pin its UUID.
    const native = SessionManager.create(session.cwd, session.directory, { id: session.id })
    const path = native.getSessionFile()
    await writeFile(path, JSON.stringify(native.getHeader()) + '\n', { flag: 'wx', mode: 0o600 })
    return { session, path }
  } catch (error) {
    await disconnectSession(session)
    throw error
  }
}

export function startPi (options, { headless = false, onReady } = {}) {
  const { id, directory, agentDir } = options
  const args = ['--agent-dir', agentDir, '--session-dir', directory, '--session-id', id,
    '--no-approve', '--no-extensions', '--no-skills', '--no-prompt-templates', '--offline',
    '--extension', 'builtin:tool-search']
  if (headless) args.push('--mode', 'rpc')
  if (process.platform === 'win32') args.push('--tools', '-bash,+powershell')
  return main(args, { extensionFactories: [{ name: 'denkzeug', factory: adapter(options, undefined, { onReady, headless }) }] })
}
