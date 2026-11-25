import type { AgentRun } from './api'

export interface PlanningPage {
  title: string
  purpose?: string
  objective?: string
  key_points?: string[]
}

export function planningHistory(runs: AgentRun[], currentJobId?: string | null) {
  return runs.filter((run) => (
    run.input.workflow_phase || run.skill_name === 'outline-planning'
  ) && run.request_key !== currentJobId && `outline-agent-${run.id}` !== currentJobId)
    .toSorted((a, b) => a.created_at.localeCompare(b.created_at) || a.id.localeCompare(b.id))
}

export function planningSnapshot(run: AgentRun) {
  const result = run.result as unknown as { pages?: PlanningPage[]; reason?: string; approach?: string } | null
  return result && Array.isArray(result.pages) ? { ...result, pages: result.pages } : null
}

export function planningRequest(run: AgentRun) {
  return run.instruction || (run.input.workflow_phase === 'outline_proposal' ? '建议页数与制作方案' : '生成详细大纲')
}
