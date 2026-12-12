import assert from 'node:assert/strict'
import { stripVTControlCharacters } from 'node:util'
import test from 'node:test'
import { terminal } from '../src/terminal.mjs'

function render (isTTY, env = {}) {
  let output = ''
  const ui = terminal({ isTTY, write: chunk => { output += chunk } }, env)
  ui.heading('CLI setup')
  ui.step('Checking the Pi runtime')
  ui.success('Installed Denkzeug CLI')
  ui.write(ui.badge('ABCD-EFGH'))
  ui.error('Untrusted\x1b[2J message\nextra line')
  return output
}

test('terminal decoration keeps the same labels and status when color is unavailable', () => {
  const styled = render(true)
  assert.match(styled, /\x1b\[94m/)
  assert.match(styled, /\x1b\[1;7m ABCD-EFGH /)
  const plain = render(false)
  const normalized = stripVTControlCharacters(styled).replaceAll('─', '-').replaceAll('›', '>')
    .replace(' ABCD-EFGH ', 'ABCD-EFGH')
  assert.equal(normalized, plain)
  assert.match(plain, /OK  Installed Denkzeug CLI/)
  assert.match(plain, /Denkzeug: Untrusted \[2J message extra line/)
  for (const [tty, env] of [[true, { NO_COLOR: '1' }], [true, { TERM: 'dumb' }],
    [true, { FORCE_COLOR: '0' }], [false, { FORCE_COLOR: '1' }]]) {
    assert.equal(render(tty, env), plain)
  }
  assert.doesNotMatch(plain, /\x1b/)
})
