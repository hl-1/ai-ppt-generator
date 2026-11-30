import assert from 'node:assert/strict'
import test from 'node:test'
import { groupConversations, menuPosition, type HistoryItem } from '../src/features/workbench/history.ts'

test('pinned conversations precede date groups without changing source recency', () => {
  const old: HistoryItem = { id: 'old', title: '历史', href: '/', updatedAt: '2026-10-01T08:00:00Z', running: false }
  const recent = { ...old, id: 'recent', updatedAt: '2026-11-30T08:00:00Z' }
  const pinned = { ...old, pinnedAt: '2026-11-30T09:00:00Z', isUnread: true }
  const groups = groupConversations([recent, pinned], new Date('2026-11-30T10:00:00Z'))
  assert.deepEqual(groups.map((group) => group.label), ['置顶', '今天'])
  assert.equal(groups[0].items[0].updatedAt, old.updatedAt)
  assert.equal(groups[0].items[0].isUnread, true)
  assert.deepEqual(groupConversations([recent, old], new Date('2026-11-30T10:00:00Z')).map((group) => group.label), ['今天', '更早'])
})

test('context menu stays inside the viewport near bottom and right edges', () => {
  assert.deepEqual(menuPosition(990, 790, 1000, 800), { left: 768, top: 656 })
  assert.deepEqual(menuPosition(30, 40, 1000, 800), { left: 30, top: 40 })
})
