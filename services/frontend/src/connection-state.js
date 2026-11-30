// Connection status is evidence-based: configured credentials and tool counts
// alone are not proof of access. Timestamps below describe this page's checks.
export function mcpConnectionState (server, test, catalogServer) {
  if (test?.ok === false) return { label: 'Check failed', tone: 'warning' }
  if (server.oauth && !['connected'].includes(server.oauth.status)) {
    return { label: server.oauth.status === 'storage_unavailable' ? 'Check failed' : 'Sign-in required', tone: 'warning' }
  }
  if ((test?.ok === true && ![401, 403].includes(test.status)) || catalogServer?.count > 0) {
    return { label: 'Ready', tone: 'success' }
  }
  return { label: 'Unknown — test connection', tone: '' }
}

export function modelConnectionState (item, test) {
  if (test?.ok === false) return { label: 'Test failed', tone: 'warning' }
  if (test?.ok === true) return { label: 'Test passed', tone: 'success' }
  if (item.discovery?.ok === true) return { label: 'Models discovered', tone: 'success' }
  if (item.discovery?.ok === false) return { label: 'Discovery failed', tone: 'warning' }
  return { label: 'Not checked', tone: '' }
}

export function checkedAt (timestamp) {
  return timestamp ? new Date(timestamp).toLocaleString() : 'Not checked on this page'
}
