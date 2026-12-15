import assert from 'node:assert/strict'
import test from 'node:test'
import {
  buildObservableSandboxDocument,
  clampPlotHeight,
  detectObservableMode,
  validateObservableCode
} from './observable-plot.js'

test('detects JS vs declarative JSON specs accurately', () => {
  assert.equal(detectObservableMode(''), 'empty')
  assert.equal(detectObservableMode('Plot.plot({ marks: [Plot.ruleY([0])] })'), 'js')
  assert.equal(detectObservableMode('const svg = d3.create("svg"); return svg.node();'), 'js')
  assert.equal(detectObservableMode('{ const x = 1; return Plot.plot({ marks: [] }); }'), 'js')
  assert.equal(
    detectObservableMode(JSON.stringify({ data: [{ x: 1 }], marks: [{ mark: 'barY', x: 'x' }] })),
    'json'
  )
})

test('validates code size and clamps iframe height bounds', () => {
  assert.throws(() => validateObservableCode(''), /empty/i)
  assert.throws(() => validateObservableCode('x'.repeat(250_001)), /limit/i)
  assert.doesNotThrow(() => validateObservableCode('Plot.plot({ marks: [Plot.ruleY([0])] })'))

  assert.equal(clampPlotHeight(NaN), 320)
  assert.equal(clampPlotHeight(20), 120)
  assert.equal(clampPlotHeight(420.2), 421)
  assert.equal(clampPlotHeight(9999), 1600)
  assert.equal(clampPlotHeight(2000, { fullscreen: true }), 2000)
  assert.equal(clampPlotHeight(9999, { fullscreen: true }), 8000)
})

test('builds an isolated CSP-locked sandbox document and escapes script tags and CSS', () => {
  const html = buildObservableSandboxDocument({
    d3Source: '/* d3 </script> safe */',
    plotSource: '/* plot */',
    instanceId: 'plot-1',
    theme: {
      text: '#112233',
      accent: 'red; } body { background: url(https://evil.example) }',
      scheme: 'dark'
    }
  })

  assert.ok(html.includes("default-src 'none'"))
  assert.ok(html.includes("connect-src 'none'"))
  assert.ok(html.includes("frame-src 'none'"))
  assert.ok(html.includes('<\\/script>'))
  assert.ok(!html.includes('/* d3 </script>'))
  assert.ok(html.includes('--plot-text: #112233'))
  assert.ok(!html.includes('https://evil.example'))
  assert.ok(html.includes('color-scheme:dark'))
})
