import { test, expect, fulfillAccount } from './account-fixture.js'
import { createSSEFixture } from './sse-fixture.js'

async function mockPlotChat (context, content) {
  const sse = await createSSEFixture(context)
  const chat = {
    id: 'plot-chat',
    title: 'Quarterly Revenue',
    model: 'test/model',
    agent_set: 'default',
    created_at: 1700000000,
    updated_at: 1700000010,
    unread: false,
    answering: false
  }
  const messages = [
    { id: 'm1', role: 'user', content: 'Plot our revenue', created_at: 1700000001, meta: {} },
    { id: 'm2', role: 'assistant', content, created_at: 1700000005, meta: {} }
  ]

  await context.route('**/api/**', async (route) => {
    const path = new URL(route.request().url()).pathname
    if (path.startsWith('/api/auth/')) return fulfillAccount(route)
    if (path === '/api/events') return sse(route, () => ': connected\n\n')
    if (path === '/api/system') return route.fulfill({ json: { components: [], agent_sets: [] } })
    if (path === '/api/catalog') return route.fulfill({ json: { models: [], tools: [], agent_sets: [], default_model: 'test/model' } })
    if (path === '/api/chats') return route.fulfill({ json: { chats: [{ ...chat, message_count: messages.length }] } })
    if (path === '/api/chats/plot-chat') return route.fulfill({ json: { chat, messages, active_turn: null } })
    if (path === '/api/chats/plot-chat/stream') return sse(route, () => ': connected\n\n')
    if (path === '/api/workflows') return route.fulfill({ json: { workflows: [] } })
    if (path === '/api/drafts') return route.fulfill({ json: { drafts: [] } })
    if (path === '/api/runs') return route.fulfill({ json: { runs: [] } })
    return route.fulfill({ json: {} })
  })
}

test('renders inline fenced observable plot blocks in chat and toggles spec source', async ({ page, context }) => {
  const markdown = [
    'Here is the quarterly breakdown:',
    '',
    '```observable',
    JSON.stringify({
      title: 'Quarterly Revenue',
      subtitle: 'USD thousands',
      grid: true,
      y: { label: 'Revenue' },
      data: [
        { quarter: 'Q1', revenue: 120 },
        { quarter: 'Q2', revenue: 165 },
        { quarter: 'Q3', revenue: 190 },
        { quarter: 'Q4', revenue: 240 }
      ],
      marks: [
        { mark: 'barY', x: 'quarter', y: 'revenue', fill: 'steelblue', tip: true },
        { mark: 'ruleY', data: [0] }
      ]
    }, null, 2),
    '```',
    '',
    'Growth accelerated in Q4.'
  ].join('\n')

  await mockPlotChat(context, markdown)
  await page.goto('/chats/plot-chat')

  const plot = page.locator('.observable-plot')
  await expect(plot).toBeVisible()
  await expect(plot.locator('figure h2')).toHaveText('Quarterly Revenue')
  await expect(plot.locator('svg')).toBeVisible()
  await expect(plot.locator('svg rect')).toHaveCount(4)

  // Surrounding prose stays intact.
  await expect(page.getByText('Here is the quarterly breakdown:')).toBeVisible()
  await expect(page.getByText('Growth accelerated in Q4.')).toBeVisible()

  // Toggle raw spec view on and off.
  await expect(plot.locator('.observable-plot__source')).toHaveCount(0)
  await plot.getByRole('button', { name: 'View spec' }).click()
  await expect(plot.locator('.observable-plot__source')).toBeVisible()
  await expect(plot.locator('.observable-plot__source')).toContainText('"barY"')
  await plot.getByRole('button', { name: 'Hide spec' }).click()
  await expect(plot.locator('.observable-plot__source')).toHaveCount(0)
})

test('shows a clean error and raw spec fallback for malformed observable blocks', async ({ page, context }) => {
  const markdown = '```observable\n{ "marks": [ { "mark": "image" } ] }\n```'

  await mockPlotChat(context, markdown)
  await page.goto('/chats/plot-chat')

  const plot = page.locator('.observable-plot')
  await expect(plot).toBeVisible()
  await expect(plot.getByRole('alert')).toContainText('Unsupported Observable Plot mark: image')
  await expect(plot.locator('.observable-plot__source')).toBeVisible()
})
