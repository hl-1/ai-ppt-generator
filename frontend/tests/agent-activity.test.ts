import assert from 'node:assert/strict'
import test from 'node:test'
import { activityEntries, parseActivityFrames } from '../src/features/agents/activity.ts'

test('interleaved tool calls are paired by call id and retain their actual outcome', () => {
  const rows = activityEntries([
    { seq: 1, type: 'tool_started', tool: 'inspect_slide_text', call_id: 'read' },
    { seq: 2, type: 'model_started', message: '正在核对来源' },
    { seq: 3, type: 'tool_started', tool: 'review_saved_slide', call_id: 'review' },
    { seq: 4, type: 'tool_completed', tool: 'review_saved_slide', call_id: 'review', acceptable: false },
    { seq: 5, type: 'tool_completed', tool: 'inspect_slide_text', call_id: 'read', ok: true },
  ], false)
  assert.equal(rows.length, 3)
  assert.equal(rows[0].status, 'completed')
  assert.equal(rows[1].kind, 'thought')
  assert.equal(rows[2].status, 'failed')
})

test('a missing completion record is never shown as a successful call', () => {
  const events = [{ seq: 1, type: 'tool_started', tool: 'edit_slide_regions' }]
  assert.equal(activityEntries(events, true)[0].status, 'running')
  assert.equal(activityEntries(events, false)[0].status, 'interrupted')
})

test('repeated tools without call ids still pair independently', () => {
  const rows = activityEntries([
    { seq: 1, type: 'tool_started', tool: 'review_saved_slide' },
    { seq: 2, type: 'tool_completed', tool: 'review_saved_slide', acceptable: true },
    { seq: 3, type: 'tool_started', tool: 'review_saved_slide' },
    { seq: 4, type: 'tool_completed', tool: 'review_saved_slide', acceptable: false },
  ], false)
  assert.deepEqual(rows.map((row) => row.status), ['completed', 'failed'])
})

test('nested agent progress and repeated status summaries do not flood the parent record', () => {
  const rows = activityEntries([
    { seq: 1, type: 'model_started', message: '正在整理内容' },
    { seq: 2, type: 'model_started', message: '正在整理内容' },
    { seq: 3, type: 'child_progress', child_run_id: 'child', message: '正在整理内容' },
    { seq: 4, type: 'artifact_ready' },
  ], false)
  assert.equal(rows.length, 1)
})

test('SSE parsing retains split messages and ignores heartbeat frames', () => {
  const first = parseActivityFrames(': heartbeat\r\n\r\ndata: {"seq":1,"type":"model_started","message":"正在核对"}\r')
  assert.deepEqual(first.events, [])
  const second = parseActivityFrames(first.rest + '\n\r\ndata: {"seq":2,"type":"decision"}\n\ndata: {"seq":3')
  assert.deepEqual(second.events.map((event) => event.seq), [1, 2])
  assert.equal(second.events[0].message, '正在核对')
  const third = parseActivityFrames(second.rest + ',"type":"tool_started"}\n\n')
  assert.equal(third.events[0].seq, 3)
  assert.equal(third.rest, '')
})
