import { AppBridge } from '@modelcontextprotocol/ext-apps/app-bridge'

export const MAX_APP_HEIGHT = 1400
export function appHeight (height) {
  return Number.isFinite(height) ? Math.min(MAX_APP_HEIGHT, Math.max(100, Math.ceil(height))) : 320
}

export function appHostOrigin (value) {
  const url = new URL(value)
  if (url.username || url.password) throw new Error('App host origins cannot contain credentials.')
  // Some URL implementations serialize custom schemes as "null". Preserve
  // our explicit bundled origin without ever treating an opaque origin as trusted.
  if (url.protocol === 'capacitor:' && url.host === 'localhost') return 'capacitor://localhost'
  const loopback = ['localhost', '127.0.0.1', '[::1]'].includes(url.hostname)
  if (url.protocol !== 'https:' && !(url.protocol === 'http:' && loopback)) {
    throw new Error('Interactive apps require a web or bundled native app origin.')
  }
  return url.origin
}

export function sandboxAddress (configured, parent, csp = {}) {
  const url = new URL(configured)
  const hostOrigin = appHostOrigin(parent)
  const loopback = ['localhost', '127.0.0.1', '[::1]'].includes(url.hostname)
  if ((url.protocol !== 'https:' && !(url.protocol === 'http:' && loopback)) || url.username || url.password || url.origin === hostOrigin || url.search || url.hash) {
    throw new Error('Apps require a separate HTTPS sandbox origin (HTTP is allowed on localhost).')
  }
  url.pathname = '/sandbox.html'
  url.searchParams.set('parent', hostOrigin)
  url.searchParams.set('csp', JSON.stringify(csp))
  return url
}

export function externalAppLink (value) {
  const url = new URL(value)
  if (url.protocol !== 'https:' || url.username || url.password) throw new Error('Apps may only open HTTPS links.')
  return url.href
}

export function appMessageIntent (params) {
  if (!params || params.role !== 'user' || !Array.isArray(params.content) || !params.content.length || params.content.length > 16) {
    throw new Error('Apps may only send bounded user text messages.')
  }
  if (params.content.some(block => !block || block.type !== 'text' || typeof block.text !== 'string')) {
    throw new Error('Only text message blocks are supported.')
  }
  const text = params.content.map(block => block.text).join('\n\n').trim()
  if (!text || text.length > 32000) throw new Error('App message text must be between 1 and 32,000 characters.')
  const meta = params.content[0]?._meta?.denkzeug
  const rawAgent = meta && typeof meta === 'object' ? meta.agentId : undefined
  const agentId = typeof rawAgent === 'string' && /^[a-zA-Z0-9_-]{1,64}$/.test(rawAgent) ? rawAgent : null
  const rawTitle = meta && typeof meta === 'object' && typeof meta.title === 'string' ? meta.title.trim() : ''
  const title = rawTitle ? rawTitle.slice(0, 120) : ''
  return { text, agentId, title }
}

/** SDK transport with exact window AND origin binding; never send to "*". */
export class AppFrameTransport {
  constructor (frame, origin, escape) { this.frame = frame; this.origin = origin; this.escape = escape }
  async start () {
    let windowStart = Date.now(), count = 0
    this.listener = event => {
      if (event.source !== this.frame.contentWindow || event.origin !== this.origin) return
      if (!event.data || event.data.jsonrpc !== '2.0') return
      if (Date.now() - windowStart > 10000) { windowStart = Date.now(); count = 0 }
      if (++count > 400) return
      // Optional host-owned Escape relay from the opaque inner document. It can
      // only leave this app's fullscreen view; it grants no application APIs.
      if (event.data.method === 'ui/notifications/denkzeug-escape') { this.escape?.(); return }
      try { if (JSON.stringify(event.data).length > 2200000) return } catch { return }
      this.onmessage?.(event.data)
    }
    window.addEventListener('message', this.listener)
  }
  async send (message) { this.frame.contentWindow?.postMessage(message, this.origin) }
  async close () { window.removeEventListener('message', this.listener); this.onclose?.() }
}

export function appSurface (context = {}) {
  const theme = context.theme === 'dark' ? 'dark' : 'light'
  const variables = context.styles?.variables || {}
  const color = (value, fallback) => typeof value === 'string' && /^#[\da-f]{6}$/i.test(value) ? value : fallback
  return {
    theme,
    background: color(variables['--color-background-primary'], theme === 'dark' ? '#181818' : '#ffffff'),
    color: color(variables['--color-text-primary'], theme === 'dark' ? '#ffffff' : '#000000')
  }
}

export async function connectApp (frame, app, sandbox, { context, resize, ready, error, openLink, sendMessage, exitFullscreen }) {
  const address = sandboxAddress(sandbox, window.location.href, app.csp || {})
  // Set both the embedding element and proxy before navigation/first paint.
  // A transparent iframe can otherwise expose the browser's white backing tile.
  const paint = value => {
    const surface = appSurface(value)
    frame.style.colorScheme = surface.theme
    frame.style.backgroundColor = surface.background
    return surface
  }
  for (const [key, value] of Object.entries(paint(context))) address.searchParams.set(key, value)
  const capabilities = { openLinks: {}, ...(sendMessage ? { message: { text: {} } } : {}) }
  const bridge = new AppBridge(null, { name: 'Denkzeug', version: '1' }, capabilities, { hostContext: context })
  let closed = false, delivered = false, resourcesSent = false
  const fail = () => { if (!closed) error('The app could not initialize. Your original result is still available.') }
  const timer = setTimeout(fail, 15000)
  bridge.onsandboxready = async () => {
    if (resourcesSent || closed) return
    resourcesSent = true
    try { await bridge.sendSandboxResourceReady({ html: app.html, sandbox: 'allow-scripts', csp: app.csp || {} }) } catch { fail() }
  }
  bridge.oninitialized = async () => {
    if (delivered || closed) return
    delivered = true
    try {
      await bridge.sendToolInput({ arguments: app.input || {} })
      await bridge.sendToolResult(app.result || { content: [] })
      clearTimeout(timer)
      ready()
    } catch { fail() }
  }
  bridge.onsizechange = ({ height }) => resize(appHeight(height))
  bridge.onopenlink = async ({ url }) => {
    openLink(externalAppLink(url))
    return {}
  }
  if (sendMessage) {
    bridge.onmessage = async params => {
      try {
        const result = await sendMessage(appMessageIntent(params))
        return result && typeof result === 'object' ? result : {}
      } catch {
        return { isError: true }
      }
    }
  }
  // No automatic MCP client forwarding: remote MCP tool views get no tools,
  // chat messaging, model-context updates, storage or backend mutations.
  if (exitFullscreen) bridge.onrequestdisplaymode = async ({ mode }) => {
    if (mode === 'inline') exitFullscreen()
    // Entering fullscreen is always a trusted host button action, not an
    // unsolicited request from a view. Report the actual resulting mode.
    return { mode: frame.closest('dialog')?.open ? 'fullscreen' : 'inline' }
  }
  const transport = new AppFrameTransport(frame, address.origin, exitFullscreen)
  transport.onerror = fail
  await bridge.connect(transport)
  frame.src = address.href
  return {
    setContext: value => {
      if (closed) return
      paint(value)
      bridge.setHostContext(value)
    },
    async close () {
      if (closed) return
      closed = true
      clearTimeout(timer)
      try {
        if (delivered) await bridge.teardownResource({}, { timeout: 500 })
      } catch { /* Teardown is best effort, never rerun the original producer. */ }
      finally { await bridge.close() }
    }
  }
}
