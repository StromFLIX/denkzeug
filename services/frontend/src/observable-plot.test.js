import assert from 'node:assert/strict'
import test from 'node:test'
import { parseObservablePlotSpec, buildObservablePlot } from './observable-plot.js'

test('parses a declarative Observable Plot spec with top-level and per-mark data and ISO dates', () => {
  const spec = parseObservablePlotSpec(JSON.stringify({
    title: 'Daily signups',
    grid: true,
    x: { label: 'Date' },
    y: { label: 'Signups', domain: [0, 100] },
    data: [
      { date: '2026-01-01', count: 12 },
      { date: '2026-01-02', count: 19 }
    ],
    marks: [
      { mark: 'lineY', x: 'date', y: 'count', stroke: 'steelblue' },
      { mark: 'ruleY', data: [0] }
    ]
  }))

  assert.equal(spec.title, 'Daily signups')
  assert.equal(spec.grid, true)
  assert.deepEqual(spec.y, { label: 'Signups', domain: [0, 100] })
  assert.equal(spec.marks.length, 2)
  assert.equal(spec.marks[0].mark, 'lineY')
  assert.ok(spec.marks[0].data[0].date instanceof Date)
  assert.equal(spec.marks[0].data[0].date.toISOString().slice(0, 10), '2026-01-01')
  assert.deepEqual(spec.marks[1].data, [0])
})

test('supports Plot transforms including two-argument reducers and nested transforms', () => {
  const spec = parseObservablePlotSpec(JSON.stringify({
    data: [{ x: 1 }, { x: 2 }, { x: 2 }, { x: 5 }],
    marks: [
      {
        mark: 'rectY',
        x: 'x',
        transform: {
          type: 'binX',
          outputs: { y: 'count' },
          thresholds: 4
        }
      }
    ]
  }))

  assert.equal(spec.marks[0].transform.name, 'binX')
  assert.deepEqual(spec.marks[0].transform.outputs, { y: 'count' })
  assert.deepEqual(spec.marks[0].transform.options, { thresholds: 4 })

  const calls = []
  const fakePlot = {
    binX (outputs, options) {
      calls.push({ fn: 'binX', outputs, options })
      return { ...options, __binned: outputs }
    },
    rectY (data, options) {
      calls.push({ fn: 'rectY', data, options })
      return { mark: 'rectY', data, options }
    },
    plot (options) {
      calls.push({ fn: 'plot', options })
      return { tagName: 'SVG', options }
    }
  }

  const result = buildObservablePlot(fakePlot, spec, { width: 520 })
  assert.equal(result.tagName, 'SVG')
  assert.equal(calls[0].fn, 'binX')
  assert.deepEqual(calls[0].outputs, { y: 'count' })
  assert.equal(calls[1].fn, 'rectY')
  assert.equal(calls[2].options.width, 520)
})

test('rejects unsafe marks, dangerous URLs, and blocked option keys', () => {
  assert.throws(
    () => parseObservablePlotSpec(JSON.stringify({
      marks: [{ mark: 'image', data: [{ src: 'https://evil.example/pixel.png' }], src: 'src' }]
    })),
    /Unsupported Observable Plot mark: image/
  )

  const spec = parseObservablePlotSpec(JSON.stringify({
    width: 99999,
    style: 'background: url(https://evil.example/track)',
    marks: [
      {
        mark: 'dot',
        data: [{ x: 1, y: 2 }],
        x: 'x',
        y: 'y',
        href: 'javascript:alert(1)',
        style: 'color: red',
        render: 'evil'
      },
      {
        mark: 'dot',
        data: [{ x: 2, y: 3 }],
        x: 'x',
        y: 'y',
        href: 'https://example.com/details'
      }
    ]
  }))

  assert.equal(spec.width, 2400)
  assert.equal(spec.style, undefined)
  assert.equal(spec.marks[0].options.href, undefined)
  assert.equal(spec.marks[0].options.style, undefined)
  assert.equal(spec.marks[0].options.render, undefined)
  assert.equal(spec.marks[1].options.href, 'https://example.com/details')
})

test('rejects invalid JSON, empty marks, and unknown transforms', () => {
  assert.throws(() => parseObservablePlotSpec(''), /empty/i)
  assert.throws(() => parseObservablePlotSpec('{bad json'), /Invalid JSON/i)
  assert.throws(() => parseObservablePlotSpec('{"marks": []}'), /non-empty "marks"/)
  assert.throws(
    () => parseObservablePlotSpec(JSON.stringify({
      marks: [{ mark: 'dot', transform: { type: 'eval' } }]
    })),
    /Unsupported Observable Plot transform/
  )
})
