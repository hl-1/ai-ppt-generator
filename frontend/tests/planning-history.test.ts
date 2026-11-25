import assert from 'node:assert/strict'
import test from 'node:test'
import type { AgentRun } from '../src/features/agents/api.ts'
import { planningHistory, planningSnapshot } from '../src/features/agents/planningHistory.ts'

const run = (id: string, phase = 'outline_proposal', created = id) => ({
  id, request_key: `job:${id}`, skill_name: 'codex-ppt', input: { workflow_phase: phase },
  created_at: created, result: { pages: [{ title: id }], reason: `reason:${id}` },
}) as unknown as AgentRun

test('stage changes retain every earlier proposal and outline, including failed attempts', () => {
  const first = { ...run('first', 'outline_proposal', '1'), status: 'cancelled' }
  const second = run('second', 'outline_proposal', '2')
  const outline = run('outline', 'outline_draft', '3')
  const image = { ...run('image'), input: { image_action: 'sample' } } as AgentRun
  const rows = [image, outline, second, first]
  assert.deepEqual(planningHistory(rows, 'job:outline').map((row) => row.id), ['first', 'second'])
  assert.deepEqual(planningHistory(rows).map((row) => row.id), ['first', 'second', 'outline'])
  assert.equal(planningSnapshot(second)?.pages[0].title, 'second')
  assert.equal(planningSnapshot(outline)?.pages[0].title, 'outline')
})

test('history preserves older tasks beyond the old 100-task window and ignores unrelated work', () => {
  const rows = Array.from({ length: 130 }, (_, i) => run(String(i).padStart(3, '0'))).reverse()
  const result = planningHistory(rows)
  assert.equal(result.length, 130)
  assert.equal(result[0].id, '000')
  assert.equal(result.at(-1)?.id, '129')
  assert.equal(planningHistory([{ ...run('edit'), input: {}, skill_name: 'slide-editing' }]).length, 0)
  assert.equal(planningSnapshot({ ...run('cancelled'), result: null }), null)
})
