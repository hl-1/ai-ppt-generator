import type { DocumentRun } from './api'

export function documentElapsedSeconds(run: DocumentRun, now: number): number {
  const submitted = Date.parse(run.request.submitted_at ?? '')
  const created = Date.parse(run.created_at)
  const start = Number.isFinite(submitted) && submitted <= created ? submitted : created
  const active = run.status === 'queued' || run.status === 'running'
  const finish = active ? now : Date.parse(run.result.execution_finished_at ?? run.updated_at ?? '')
  return Number.isFinite(finish - start) ? Math.max(0, Math.floor((finish - start) / 1000)) : 0
}
