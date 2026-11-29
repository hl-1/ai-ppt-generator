import { useQuery } from '@tanstack/react-query'
import { request } from '@/api/client'
import type { AiEditProposal } from '@/features/deck/types'
import type { ImageEditTarget } from '@/features/image-decks/api'

export interface ImageEditPreview {
  page_id: string
  position: number
  title: string
  preview_url: string
}

export interface AgentRun {
  id: string
  request_key: string
  execution_mode: 'single' | 'multi'
  executor_version?: string
  input_hash: string | null
  agent_role: string | null
  stage: string | null
  repair_round: number
  role_progress: Record<string, { total: number; completed: number; failed: number; blocked?: number }>
  skill_name: string
  loaded_skills?: string[]
  execution_started?: boolean
  status: string
  instruction: string
  input: {
    workflow_phase?: 'outline_proposal' | 'outline_draft'
    preparation_only?: boolean
    skill_session_id?: string
    job_id?: string
    page_id?: string
    page_title?: string
    page_position?: number
    slide_id?: string
    slide_title?: string
    revision?: number
    image_action?: 'sample' | 'all' | 'slide' | 'repair' | 'edit' | 'review' | 'prepare'
    selection?: { x: number; y: number; width: number; height: number } | null
    edit_targets?: ImageEditTarget[]
    sample_planning?: 'standard' | 'combined'
    sample_version_id?: string | null
    page_count?: number
    reuse_page_count?: number
  }
  result: (AiEditProposal & { tools?: Record<string, unknown>; repaired?: number; manual?: { position: number; message: string; page_id?: string }[]; local_edit?: boolean; preview_url?: string; applied_version_id?: string; applied_versions?: Record<string, string>; edits?: ImageEditPreview[]; page_id?: string; message?: string }) | null
  error: string | null
  finish_reason: string | null
  cancel_requested: boolean
  event_seq: number
  attempt?: number
  created_at: string
  updated_at: string
  finished_at?: string | null
  progress: string
  paused_at?: string | null
  paused_seconds?: number
  pending_image_decisions?: number
  usage: Record<string, number>
  limits: Record<string, number>
  failure?: {
    code: string; message?: string; used?: number; requested?: number; limit?: number; stage?: string
    page_ids?: string[]
    repairable_page_ids?: string[]
    page_details?: { page_id: string; page_number: number; title: string; reason: string; repair_instruction?: string; issues: { message: string; acceptance: string }[] }[]
  }
}

export interface AgentRecovery {
  run_id: string
  eligible: boolean
  code: string
  action: 'resume' | 'restart' | 'none'
  message: string
  failure: AgentRun['failure']
  no_images_generated: boolean
  image_budget?: {
    used: number
    limit: number
    required_images: number
    additional_images: number
    page_ids: string[]
  } | null
}

export function useAgentRecovery(projectId: string, run?: AgentRun) {
  return useQuery({
    queryKey: [...agentRunsKey(projectId), run?.id, 'recovery', run?.status, run?.event_seq],
    enabled: !!run && ['failed', 'budget_exhausted', 'cancelled'].includes(run.status),
    queryFn: () => request<AgentRecovery>(`/projects/${projectId}/agent-runs/${run!.id}/recovery`),
    refetchInterval: run && ['failed', 'budget_exhausted', 'cancelled'].includes(run.status) ? 15000 : false,
  })
}

export const AGENT_UI_ENABLED = import.meta.env.VITE_AGENT_RUNS_ENABLED !== 'false'

export const agentRunsKey = (projectId: string) => ['projects', projectId, 'agent-runs']
export const runIsActive = (run: AgentRun) => ['queued', 'running', 'waiting_dependencies', 'waiting_user'].includes(run.status)

export function useAgentRuns(projectId: string) {
  return useQuery({
    enabled: AGENT_UI_ENABLED,
    queryKey: agentRunsKey(projectId),
    queryFn: async () => {
      const rows = new Map<string, AgentRun>()
      for (let offset = 0; ; offset += 100) {
        const page = await request<AgentRun[]>(`/projects/${projectId}/agent-runs?offset=${offset}&limit=100`)
        const previousSize = rows.size
        for (const run of page) rows.set(run.id, run)
        if (page.length < 100 || rows.size === previousSize) return Array.from(rows.values())
      }
    },
    refetchInterval: (query) => (query.state.data?.some(runIsActive) ? 1500 : 5000),
  })
}

export const cancelAgentRun = (projectId: string, runId: string) =>
  request<AgentRun>(`/projects/${projectId}/agent-runs/${runId}/cancel`, { method: 'POST' })

export const forceStopProjectTasks = (projectId: string) =>
  request<{ status: 'terminated'; runs: number; jobs: number }>(`/projects/${projectId}/force-stop`, { method: 'POST' })

export function createAgentRun(projectId: string, body: Record<string, unknown>) {
  return request<AgentRun>(`/projects/${projectId}/agent-runs`, {
    method: 'POST',
    body: JSON.stringify(body),
  })
}
