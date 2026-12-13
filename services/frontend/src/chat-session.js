// @ts-check
import { ref } from 'vue'

/** @typedef {import('./chat-contract.js').ChatSnapshot} Snapshot */
/** @typedef {import('./chat-contract.js').ChatMessage} Message */
/** @typedef {'cache' | 'http' | 'live' | 'control'} Source */
/** @typedef {{ id: string, scope: string, epoch: number }} Identity */

/**
 * Reconcile one open conversation. The SSE transport owns retry/backoff; this
 * session owns which snapshots are allowed to update the pane.
 * @param {{
 *   identity: () => Identity,
 *   cache: {
 *     get: (id: string, scope: string) => Promise<Snapshot | null>,
 *     put: (snapshot: Snapshot, scope: string) => unknown,
 *     remove: (id: string, scope: string) => unknown,
 *   },
 *   fetchSnapshot: typeof import('./api.js').api.chat,
 *   subscribe: typeof import('./api.js').chatStream,
 *   reconcileDelivery: (messages: Message[]) => void,
 *   beforeSnapshot: (snapshot: Snapshot, change: { addedMessages: boolean, source: Source }) => (() => void) | void,
 *   onMissing: () => void,
 *   onUnauthorized: () => void,
 * }} options
 */
export function useChatSession ({ identity, cache, fetchSnapshot, subscribe, reconcileDelivery, beforeSnapshot, onMissing, onUnauthorized }) {
  /** @type {import('vue').Ref<Snapshot['chat'] | null>} */
  const chat = ref(null)
  /** @type {import('vue').Ref<Message[]>} */
  const savedMessages = ref([])
  /** @type {import('vue').Ref<Snapshot['outputs']>} */
  const outputs = ref([])
  /** @type {import('vue').Ref<Snapshot['active_turn']>} */
  const activeTurn = ref(null)
  const reconnecting = ref(false)
  const connectionError = ref('')

  let snapshotVersion = 0
  /** @type {{ identity: Identity, initial: AbortController, stream?: { close: () => void } } | null} */
  let connection = null

  function close () {
    const current = connection
    connection = null
    current?.initial.abort()
    current?.stream?.close()
  }

  /** @param {NonNullable<typeof connection>} current */
  function isCurrent (current) {
    const now = identity()
    return connection === current && current.identity.id === now.id &&
      current.identity.scope === now.scope && current.identity.epoch === now.epoch
  }

  /** @param {Snapshot['chat'] | null} [created] */
  function reset (created = null) {
    close()
    snapshotVersion++
    chat.value = created
    savedMessages.value = []
    outputs.value = []
    activeTurn.value = null
  }

  /** @param {Snapshot} data @param {Source} source @param {string} scope */
  function apply (data, source, scope) {
    const savedIds = new Set(savedMessages.value.map(message => message.id))
    const addedMessages = data.messages.some(message => !savedIds.has(message.id))
    const after = beforeSnapshot(data, { addedMessages, source })
    chat.value = data.chat
    savedMessages.value = data.messages
    outputs.value = data.outputs || []
    activeTurn.value = data.active_turn || null
    if (source !== 'cache') {
      snapshotVersion++
      cache.put(data, scope)
      reconcileDelivery(data.messages)
    }
    if (source === 'live') {
      reconnecting.value = false
      connectionError.value = ''
    }
    after?.()
  }

  /** @param {NonNullable<typeof connection>} current */
  function missing (current) {
    close()
    cache.remove(current.identity.id, current.identity.scope)
    onMissing()
  }

  function connect () {
    close()
    const key = identity()
    const { id, scope } = key
    connectionError.value = ''
    reconnecting.value = Boolean(id)
    if (!id) return
    /** @type {NonNullable<typeof connection>} */
    const current = { identity: key, initial: new AbortController() }
    connection = current
    const version = snapshotVersion
    const stillInitial = () => isCurrent(current) && snapshotVersion === version
    cache.get(id, scope).then(data => {
      if (data?.chat?.id === id && stillInitial() && !chat.value) apply(data, 'cache', scope)
    })
    fetchSnapshot(id, AbortSignal.any([current.initial.signal, AbortSignal.timeout(15000)])).then(data => {
      if (stillInitial() && data?.chat?.id === id) apply(data, 'http', scope)
    }).catch(error => {
      // A late HTTP error cannot evict a chat that the live stream already found.
      if (stillInitial() && error?.status === 404) missing(current)
    })
    const stream = subscribe(id, ({ chat, ...data }) => {
      if (!isCurrent(current)) return
      if (!chat) { missing(current); return }
      current.initial.abort()
      // Only project snapshot fields into the cache, not the SSE envelope.
      apply({ chat, messages: data.messages, active_turn: data.active_turn, outputs: data.outputs }, 'live', scope)
    }, error => {
      if (!isCurrent(current)) return
      reconnecting.value = true
      connectionError.value = error.permanent ? error.message : ''
      if (error.status === 404 || error.status === 410) missing(current)
      if (error.status === 401) { close(); onUnauthorized() }
    })
    current.stream = stream
    if (!isCurrent(current)) stream.close()
  }

  // A control call is allowed across a transport reconnect, but not across a
  // route/account change or when a newer snapshot already replaced its base.
  function controlSnapshot () {
    const key = identity()
    const version = snapshotVersion
    /** @param {Snapshot} data */
    return (data) => {
      if (connection && isCurrent(connection) && connection.identity.id === key.id &&
          connection.identity.scope === key.scope && connection.identity.epoch === key.epoch &&
          data?.chat?.id === key.id && snapshotVersion === version) apply(data, 'control', key.scope)
    }
  }

  /** @param {Message} message */
  function acceptDelivery (message) {
    if (!connection || !isCurrent(connection) || message.chat_id !== connection.identity.id ||
        savedMessages.value.some(saved => saved.id === message.id)) return false
    savedMessages.value.push(message)
    return true
  }

  return { chat, savedMessages, outputs, activeTurn, reconnecting, connectionError, reset, connect, close, controlSnapshot, acceptDelivery }
}
