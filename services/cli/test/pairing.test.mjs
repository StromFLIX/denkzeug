import assert from 'node:assert/strict'
import test from 'node:test'
import { pairDevice } from '../src/pairing.mjs'

const origin = 'https://self-hosted.example:8443'
const device = 'p'.repeat(43)
const userCode = 'ABCD-EFGH'
const key = 'dz_key_approvedfixture0000000000'
const start = { device_code: device, user_code: userCode, expires_in: 600, interval: 5 }

test('pairing displays only the short code and pinned URL and backs off before claiming the key', async () => {
  const waits = [], messages = [], polls = [Response.json({}, { status: 429 }), Response.json({ status: 'pending' }), Response.json({ status: 'approved', key })]
  const connection = await pairDevice(origin, {
    wait: async delay => { waits.push(delay) },
    print: value => { messages.push(value) },
    fetcher: async (url, options) => {
      assert.equal(new URL(url).origin, origin)
      assert.equal(options.redirect, 'error')
      assert.equal(options.headers.Authorization, undefined)
      if (url.endsWith('/start')) {
        assert.deepEqual(Object.keys(JSON.parse(options.body)), ['name'])
        return Response.json({ ...start, verification_uri: 'https://elsewhere.test' })
      }
      assert.ok(url.endsWith('/device/token'))
      assert.deepEqual(JSON.parse(options.body), { device_code: device })
      return polls.shift()
    }
  })
  assert.deepEqual(connection, { origin, key })
  assert.deepEqual(waits, [5000, 10000, 10000])
  const printed = messages.join('\n')
  assert.ok(printed.includes(`${origin}/cli/connect`))
  assert.ok(printed.includes(userCode))
  for (const hidden of [device, key, 'elsewhere.test']) assert.ok(!printed.includes(hidden))
})

test('denied or expired pairing does not return a credential', async () => {
  for (const [result, error] of [
    [Response.json({ status: 'denied' }), /not approved/],
    [Response.json({ detail: { message: 'Pairing expired.' } }, { status: 404 }), /Pairing expired/]
  ]) {
    await assert.rejects(pairDevice(origin, {
      wait: async () => {}, print: () => {}, fetcher: async url => url.endsWith('/start') ? Response.json(start) : result
    }), error)
  }
})
