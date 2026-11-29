import assert from 'node:assert/strict'
import test from 'node:test'
import { localActivityEvents } from '../src/features/desktop/localActivity.ts'
import { activityEntries } from '../src/features/agents/activity.ts'

test('local approval and preparation never imply a completed file operation', () => {
  const rows = ['awaiting_approval', 'staging', 'committing'].map((type, seq) => ({ type, seq, payload: '{}' }))
  const entries = activityEntries(localActivityEvents(rows, 'native-task', 'delete'), true, 'running')
  assert.equal(entries.filter((item) => item.kind === 'tool' && item.status === 'completed').length, 0)
  assert.equal(entries.find((item) => item.kind === 'tool')?.status, 'running')
  const cancelled = activityEntries(localActivityEvents([...rows, { type: 'cancelled', seq: 3, payload: '{}' }], 'native-task', 'delete'), false, 'cancelled')
  assert.equal(cancelled.find((item) => item.kind === 'tool')?.status, 'cancelled')
  const completed = activityEntries(localActivityEvents([...rows, { type: 'committed', seq: 3, payload: '{}' }], 'native-task', 'delete'), false, 'completed')
  assert.equal(completed.filter((item) => item.kind === 'tool').length, 1)
  assert.equal(completed.find((item) => item.kind === 'tool')?.status, 'completed')
})
