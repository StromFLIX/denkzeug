import { test } from 'node:test'
import assert from 'node:assert/strict'
import { commandSearchGroups, looksLikeEntityId, searchChats } from './command-search.js'
import { SETTINGS_SECTIONS } from './settings-registry.js'

const chats = [
  { id: 'preview', title: 'Planning', last_message: { preview: 'The desktop design review' } },
  { id: 'title', title: 'Design review', updated_at: 1 },
  { id: 'other', title: 'Shopping' }
]

test('chat search matches title and latest preview, ranks titles first and leaves the source untouched', () => {
  assert.deepEqual(searchChats(chats, ' REVIEW design ').map(chat => chat.id), ['title', 'preview'])
  assert.deepEqual(chats.map(chat => chat.id), ['preview', 'title', 'other'])
  assert.equal(searchChats(chats, 'unmatched').length, 0)
  assert.equal(searchChats([{ id: 'empty' }], 'model').length, 0)
  assert.equal(searchChats(chats, '').length, 3)
})

test('empty palette offers recent chats and every settings category', () => {
  const groups = commandSearchGroups(chats, '')
  assert.deepEqual(groups.map(group => group.key), ['chats', 'settings'])
  assert.equal(groups[1].results.length, SETTINGS_SECTIONS.length)
  assert.ok(groups[1].results.every(result => result.to.path.startsWith('/settings/')))
  assert.ok(groups[0].results.some(result => result.to.path === '/chats/title'))
})

test('settings search uses registry keywords and links to the exact setting', () => {
  const [settings] = commandSearchGroups([], 'visibility grace')
  assert.equal(settings.key, 'settings')
  assert.ok(settings.results.some(result => result.to.path === '/settings/workspace' && result.to.hash === '#chatSelectionGraceSeconds'))
  assert.equal(commandSearchGroups([], 'settings')[0].results.length, SETTINGS_SECTIONS.length)
})

test('scopes, empty states and result limits remain independent of activity filters', () => {
  assert.ok(commandSearchGroups(chats, 'Design', 'settings').every(group => group.key === 'settings'))
  assert.equal(commandSearchGroups(chats, '', 'chats').length, 1)
  assert.deepEqual(commandSearchGroups(chats, 'nothing-matches'), [])
  const many = Array.from({ length: 60 }, (_, i) => ({ id: String(i), title: `Old chat ${i}`, updated_at: 1 }))
  assert.equal(commandSearchGroups(many, '')[0].results.length, 8)
  const [group] = commandSearchGroups(many, 'old', 'chats')
  assert.equal(group.results.length, 30)
  assert.equal(group.count, 60)
})

test('All shows chat matches first and makes room for secondary workspace results', () => {
  const many = Array.from({ length: 10 }, (_, i) => ({ id: String(i), title: `Zebra digest ${i}` }))
  assert.equal(commandSearchGroups(many, 'zebra')[0].results.length, 10)
  const data = { workflows: [{ name: 'zebra', title: 'Zebra digest' }] }
  const groups = commandSearchGroups(many, 'zebra', 'all', null, data)
  assert.deepEqual(groups.map(group => group.key), ['chats', 'workflows'])
  assert.equal(groups[0].results.length, 5)
  assert.equal(groups[0].count, 10)
  assert.equal(commandSearchGroups(many, 'zebra', 'chats', null, data)[0].results.length, 10)
})

test('remote full-history and semantic ranks replace local filtering and link to matching messages', () => {
  const remote = [
    { chat_id: 'not-in-sidebar', title: 'Archived discussion', message_id: 'old-message', excerpt: 'Cloud costs', match: 'semantic' },
    { chat_id: 'title', title: 'Design review', message_id: null, excerpt: 'Design review', match: 'keyword' }
  ]
  const [group] = commandSearchGroups(chats, 'infrastructure expenses', 'chats', remote)
  assert.deepEqual(group.results.map(result => result.label), ['Archived discussion', 'Design review'])
  assert.equal(group.results[0].description, 'Related · Cloud costs')
  assert.deepEqual(group.results[0].to, { path: '/chats/not-in-sidebar', hash: '#message-old-message' })
  assert.deepEqual(group.results[1].to, { path: '/chats/title' })
  assert.deepEqual(commandSearchGroups(chats, 'Design', 'chats', []), [])
  assert.equal(commandSearchGroups(chats, 'Design', 'chats', null)[0].results.length, 2)
})

test('detects prefixed and legacy entity IDs and pins direct matches at top of search', () => {
  assert.equal(looksLikeEntityId('ch_a1b2c3d4e5f6'), true)
  assert.equal(looksLikeEntityId('wfr_daily_brief-1700000000-abcdef'), true)
  assert.equal(looksLikeEntityId('usr_' + 'a'.repeat(32)), true)
  assert.equal(looksLikeEntityId('a1b2c3d4e5f6'), true)
  assert.equal(looksLikeEntityId('hello world'), false)
  assert.equal(looksLikeEntityId('unknown_123456'), false)

  const groups = commandSearchGroups([], 'msg_a1b2c3d4e5f6', 'all', [], {
    resolved: {
      query: 'msg_a1b2c3d4e5f6',
      recognized_prefix: 'msg',
      recognized_kind: 'message',
      match: {
        kind: 'message',
        prefix: 'msg',
        id: 'msg_a1b2c3d4e5f6',
        title: 'Incident Triage',
        subtitle: 'assistant message in Incident Triage',
        route: '/chats/ch_112233445566#message-msg_a1b2c3d4e5f6'
      }
    }
  })
  assert.equal(groups[0].key, 'exact')
  assert.equal(groups[0].label, 'Direct match')
  assert.equal(groups[0].results[0].label, 'Incident Triage')
  assert.deepEqual(groups[0].results[0].to, {
    path: '/chats/ch_112233445566',
    hash: '#message-msg_a1b2c3d4e5f6'
  })
})
