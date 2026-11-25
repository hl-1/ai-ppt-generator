import type { AgentRun } from '../agents/api'
import type { OutlineExecution } from './types'

/** A late event from a previous job must never replace the current job's snapshot. */
export function latestOutlineExecution(jobId: string | null | undefined, snapshot: OutlineExecution | null, streamed?: OutlineExecution | null) {
  if (!streamed || streamed.job_id !== jobId) return snapshot
  if (!snapshot || (snapshot.job_id === jobId && !snapshot.finished_at && Date.parse(streamed.updated_at) > Date.parse(snapshot.updated_at))) return streamed
  return snapshot
}

export function outlineAgentRun(jobId: string | null | undefined, runs: AgentRun[]): AgentRun | undefined {
  if (!jobId) return undefined
  return runs.find((run) => (run.skill_name === 'outline-planning' || run.input?.workflow_phase === 'outline_draft') && (
    run.request_key === jobId || `outline-agent-${run.id}` === jobId
  ))
}
