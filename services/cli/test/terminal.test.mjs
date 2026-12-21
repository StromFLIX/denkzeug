import assert from 'node:assert/strict'
import { stripVTControlCharacters } from 'node:util'
import test from 'node:test'
import { replacePiResumeHint, terminal } from '../src/terminal.mjs'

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

test('replace only the embedded Pi exit hint, with or without styling', () => {
  for (const [open, close] of [['', ''], ['\x1b[2m', '\x1b[22m']]) {
    const writes = []
    const write = (chunk, ...args) => { writes.push([chunk, ...args]); return false }
    const stream = { write }
    const callback = () => {}
    replacePiResumeHint('denkzeug resume ch_123456789abc --no-browser', stream)
    assert.equal(stream.write('ordinary output\n'), false)
    stream.write(`${open}To resume this session:${close}\npi --agent-dir /tmp/pi --session-dir '/tmp/with space' --session session\n`, 'utf8', callback)
    assert.deepEqual(writes, [
      ['ordinary output\n'],
      [`${open}To resume this session:${close}\ndenkzeug resume ch_123456789abc --no-browser\n`, 'utf8', callback]
    ])
    assert.equal(stream.write, write)
  }
})
