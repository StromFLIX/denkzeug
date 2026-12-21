// Each browser chat runs its own Pi process and never replaces a terminal chat.
import { connectSession, disconnectSession, resumeCommand } from './sessions.mjs'
import { startPi } from './pi.mjs'

process.once('message', async ({ connection, id, agentId, deviceName, shareToolDetails }) => {
  let session
  // The supervisor can exit during bootstrap, before Pi owns stdin.
  process.once('disconnect', () => { if (!session) process.exit(0) })
  try {
    session = await connectSession({ connection, id, cwd: process.cwd(), agentId, deviceName, browser: true, shareToolDetails })
    await startPi(session, { headless: true, onReady: () => process.send?.({ ready: true, resume: resumeCommand(session) }) })
  } catch (error) {
    console.error(`Could not start CLI chat: ${error.message}`)
    process.exitCode = 1
  } finally {
    if (session) await disconnectSession(session)
    if (process.connected) process.disconnect()
  }
})
