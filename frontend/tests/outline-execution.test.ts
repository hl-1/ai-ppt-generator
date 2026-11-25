import assert from 'node:assert/strict'
import test from 'node:test'
import { latestOutlineExecution, outlineAgentRun } from '../src/features/outline/execution.ts'
import type { OutlineExecution } from '../src/features/outline/types.ts'
import type { AgentRun } from '../src/features/agents/api.ts'

const execution = (job: string, updated: string, finished?: string): OutlineExecution => ({
  job_id: job, status: finished ? 'failed' : 'generating', stage: 'validate', started_at: '2026-11-25T00:00:00Z', updated_at: updated,
  finished_at: finished, attempt: 1, max_attempts: 2, stages: [], history: [],
})

test('late streams from older jobs and earlier timestamps never replace the current snapshot', () => {
  const snapshot = execution('current', '2026-11-25T00:02:00Z')
  assert.equal(latestOutlineExecution('current', snapshot, execution('previous', '2026-11-25T00:03:00Z')), snapshot)
  assert.equal(latestOutlineExecution('current', snapshot, execution('current', '2026-11-25T00:01:00Z')), snapshot)
  const live = execution('current', '2026-11-25T00:03:00Z')
  assert.equal(latestOutlineExecution('current', snapshot, live), live)
  const settled = execution('current', '2026-11-25T00:02:00Z', '2026-11-25T00:02:00Z')
  assert.equal(latestOutlineExecution('current', settled, live), settled)
})

test('outline activity uses the matching run rather than the newest unrelated run', () => {
  const other = { id: 'other', skill_name: 'outline-planning', request_key: 'other-job' } as AgentRun
  const tracked = { id: 'tracked', skill_name: 'outline-planning', request_key: 'outline-job' } as AgentRun
  const direct = { id: 'direct', skill_name: 'outline-planning', request_key: 'manual' } as AgentRun
  assert.equal(outlineAgentRun('outline-job', [other, tracked]), tracked)
  assert.equal(outlineAgentRun('outline-agent-direct', [other, direct]), direct)
  assert.equal(outlineAgentRun('missing', [other, tracked]), undefined)
  const unified = { id: 'unified', skill_name: 'codex-ppt', request_key: 'unified-job', input: { workflow_phase: 'outline_draft' } } as AgentRun
  assert.equal(outlineAgentRun('unified-job', [other, unified]), unified)
})
