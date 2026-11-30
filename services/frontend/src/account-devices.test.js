import { test } from 'node:test'
import assert from 'node:assert/strict'
import { accountSubview, describeDevice, relativeActivity, sessionDate } from './account-devices.js'

const windows = 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko)'
const mac = 'Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 (KHTML, like Gecko)'
const iphone = 'Mozilla/5.0 (iPhone; CPU iPhone OS 18_3 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko)'
const android = 'Mozilla/5.0 (Linux; Android 10; K) AppleWebKit/537.36 (KHTML, like Gecko)'
for (const [label, ua, browser, platform] of [
  ['Chrome desktop', `${windows} Chrome/133.0.0.0 Safari/537.36`, 'Chrome', 'Windows'],
  ['Edge desktop', `${windows} Chrome/133.0.0.0 Safari/537.36 Edg/133.0.0.0`, 'Edge', 'Windows'],
  ['Firefox desktop', 'Mozilla/5.0 (X11; Linux x86_64; rv:135.0) Gecko/20100101 Firefox/135.0', 'Firefox', 'Linux'],
  ['Safari reduced Mac UA', `${mac} Version/18.3 Safari/605.1.15`, 'Safari', 'Mac'],
  ['Safari iPhone', `${iphone} Version/18.3 Mobile/15E148 Safari/604.1`, 'Safari', 'iPhone'],
  ['Chrome iPhone', `${iphone} CriOS/133.0 Mobile/15E148 Safari/604.1`, 'Chrome', 'iPhone'],
  ['Edge iPhone', `${iphone} EdgiOS/133.0 Mobile/15E148 Safari/604.1`, 'Edge', 'iPhone'],
  ['Firefox iPhone', `${iphone} FxiOS/135.0 Mobile/15E148 Safari/604.1`, 'Firefox', 'iPhone'],
  ['Chrome Android', `${android} Chrome/133.0.0.0 Mobile Safari/537.36`, 'Chrome', 'Android'],
  ['Edge Android', `${android} Chrome/133.0.0.0 Mobile Safari/537.36 EdgA/133.0`, 'Edge', 'Android'],
  ['Android tablet', `${android} Chrome/133.0.0.0 Safari/537.36`, 'Chrome', 'Android'],
  ['iPad', 'Mozilla/5.0 (iPad; CPU OS 18_3 like Mac OS X) Version/18.3 Safari/605.1.15', 'Safari', 'iPad'],
  ['ChromeOS', 'Mozilla/5.0 (X11; CrOS x86_64 16093) Chrome/133.0 Safari/537.36', 'Chrome', 'ChromeOS'],
  ['unknown', '<script>alert(1)</script>', 'Unknown browser', 'Unknown device'],
  ['missing', undefined, 'Unknown browser', 'Unknown device']
]) test(label, () => {
  const result = describeDevice({ device: ua })
  assert.equal(result.browser, browser); assert.equal(result.platform, platform)
  assert.equal(result.name, browser)
  assert.doesNotMatch(result.name + result.platform, /10_15_7|Intel|133|18_3|script/)
})

test('native sessions identify the app without mistaking its webview for a browser', () => {
  const label = describeDevice({ native: true, device: `${android} Chrome/133 Mobile Safari/537.36` })
  assert.equal(label.name, 'Denkzeug app'); assert.equal(label.platform, 'Android')
  assert.equal(describeDevice({ native: true, device: 'Denkzeug Desktop' }).name, 'Denkzeug app')
  assert.equal(describeDevice({ device: { toString: () => 'Chrome/133' } }).browser, 'Unknown browser')
})

test('relative activity handles seconds, milliseconds, ISO dates, invalid values and clock skew', () => {
  const now = Date.parse('2026-02-01T12:00:00Z')
  assert.equal(relativeActivity(now / 1000, now), 'Active just now')
  assert.equal(relativeActivity(now + 300000, now), 'Active just now')
  assert.equal(relativeActivity(now - 60000, now), 'Active 1 minute ago')
  assert.equal(relativeActivity(now - 120000, now), 'Active 2 minutes ago')
  assert.equal(relativeActivity(now - 3600000, now), 'Active 1 hour ago')
  assert.equal(relativeActivity('2026-01-30T12:00:00Z', now), 'Active 2 days ago')
  for (const value of [undefined, null, '', 'invalid', NaN]) {
    assert.equal(relativeActivity(value, now), 'Activity unknown')
    assert.equal(sessionDate(value), null)
  }
  assert.equal(sessionDate(now / 1000).toISOString(), '2026-02-01T12:00:00.000Z')
})

test('existing deep-link hashes reveal only the correct account subview', () => {
  assert.equal(accountSubview('#account-profile'), 'profile')
  assert.equal(accountSubview('#account-password'), 'password')
  assert.equal(accountSubview('#account-sessions'), 'sessions')
  assert.equal(accountSubview('#unknown'), 'profile')
  assert.equal(accountSubview(''), 'profile')
})
