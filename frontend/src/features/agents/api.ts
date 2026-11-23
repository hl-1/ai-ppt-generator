import { useQuery } from '@tanstack/react-query'
import { request } from '@/api/client'
import type { AiEditProposal } from '@/features/deck/types'

export interface AgentRun {
  id: string
  request_key: string
  skill_name: string
  status: string
  instruction: string
  input: {
    slide_id?: string
    slide_title?: string
    revision?: number
    image_action?: 'sample' | 'all' | 'slide'
    page_count?: number
  }
  result: (AiEditProposal & { tools?: Record<string, unknown> }) | null
  error: string | null
  finish_reason: string | null
  cancel_requested: boolean
  event_seq: number
  created_at: string
  updated_at: string
  progress: string
  usage: Record<string, number>
}

export const AGENT_UI_ENABLED = import.meta.env.VITE_AGENT_RUNS_ENABLED !== 'false'

export const agentRunsKey = (projectId: string) => ['projects', projectId, 'agent-runs']
export const runIsActive = (run: AgentRun) => ['queued', 'running'].includes(run.status)

export function useAgentRuns(projectId: string) {
  return useQuery({
    enabled: AGENT_UI_ENABLED,
    queryKey: agentRunsKey(projectId),
    queryFn: () => request<AgentRun[]>(`/projects/${projectId}/agent-runs`),
    refetchInterval: (query) => (query.state.data?.some(runIsActive) ? 1500 : 5000),
  })
}

export const cancelAgentRun = (projectId: string, runId: string) =>
  request<AgentRun>(`/projects/${projectId}/agent-runs/${runId}/cancel`, { method: 'POST' })

export function createAgentRun(projectId: string, body: Record<string, unknown>) {
  return request<AgentRun>(`/projects/${projectId}/agent-runs`, {
    method: 'POST',
    body: JSON.stringify(body),
  })
}
