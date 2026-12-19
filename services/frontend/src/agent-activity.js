/** Missing live data is unknown, never a cached or invented zero. */
export function agentActivity (activity, agentId) {
  if (!activity) return null
  return agentId ? (activity.agents?.[agentId] || { running: 0, queued: 0, unread: 0 }) : activity
}

export function activityLabel (counts) {
  if (!counts) return 'Activity unavailable'
  const { running, queued, unread } = counts
  const pending = `${running} ${running === 1 ? 'agent' : 'agents'} running · ${queued} ${queued === 1 ? 'message' : 'messages'} waiting`
  return unread ? `${unread} unread ${unread === 1 ? 'chat' : 'chats'} · ${pending}` : pending
}
