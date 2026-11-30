import assert from 'node:assert/strict'
import test from 'node:test'
import type { DocumentRun } from '../src/features/documents/api.ts'
import { documentElapsedSeconds } from '../src/features/documents/documentTiming.ts'

test('duration includes intent routing before a run was queued', () => {
  const run = {
    status: 'completed', created_at: '2026-11-30T09:00:09Z',
    request: { submitted_at: '2026-11-30T09:00:00Z' },
    result: { execution_finished_at: '2026-11-30T09:00:10Z' },
  } as DocumentRun
  assert.equal(documentElapsedSeconds(run, 0), 10)
  assert.equal(documentElapsedSeconds({ ...run, request: {} } as DocumentRun, 0), 1)
  assert.equal(documentElapsedSeconds({ ...run, status: 'running' }, Date.parse('2026-11-30T09:00:15Z')), 15)
  // The database clock may lag behind the application clock; the signed start
  // and execution finish both come from the application and remain comparable.
  assert.equal(documentElapsedSeconds({ ...run, created_at: '2026-11-30T08:59:59Z' }, 0), 10)
})
