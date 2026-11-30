import { request } from '@/api/client'
import type { DocumentRun } from '@/features/documents/api'
import type { AgentRun } from '@/features/agents/api'
import type { RagResult } from '@/features/knowledge/api'

export interface PresentationHistoryItem {
  id: string; kind: 'project' | 'file'; name: string; href: string;
  method: string; status: string; versions: number; created_at: string;
  file_id?: string; run_id?: string;
  ready_pages?: number; total_pages?: number;
}
export interface PresentationHistory {
  items: PresentationHistoryItem[]; project_count: number; file_count: number; version_count: number;
  queried_at?: string;
}

export interface IntentInput {
  instruction: string; file_ids: string[]; plugin: string; selected_skill?: string;
  explicit_command?: boolean; workbench_conversation_id?: string; context_task_ids?: string[];
  clarification_context?: string;
}
export interface ResolvedIntent {
  action: 'message' | 'history' | 'create-presentation' | 'clarify';
  method?: string | null; route_token: string; clarification?: string; history_message?: string;
}

export interface ProjectTaskResult {
  id: string; title: string; status: string; skill: string; phase?: string;
  run?: AgentRun; message: string;
}
interface TaskBase { id: string; source_id: string; status: string; instruction: string; created_at: string; updated_at: string }
export type WorkbenchTask = TaskBase & (
  { kind: 'document'; data: DocumentRun | null } |
  { kind: 'project'; data: ProjectTaskResult | null } |
  { kind: 'knowledge'; data: RagResult | null }
)
export interface ConversationMetadata {
  id: string; title: string; display_title: string; title_status: string; needs_title_generation: boolean; title_generation_key: string;
  pinned_at: string | null; is_unread: boolean;
}
export interface WorkbenchConversation extends ConversationMetadata { tasks: WorkbenchTask[]; next_offset?: number }
export interface WorkbenchHistory extends ConversationMetadata {
  updated_at: string; running: boolean;
  sources: { kind: WorkbenchTask['kind']; id: string }[];
}
export const workbenchApi = {
  presentationHistory: (runId: string) => request<{ history: PresentationHistory; message: string }>(`/workbench/presentation-history?run_id=${encodeURIComponent(runId)}`),
  route: (body: IntentInput) => request<ResolvedIntent>('/workbench/route', { method: 'POST', body: JSON.stringify(body) }),
  update: (id: string, patch: { title?: string; pinned?: boolean; is_unread?: boolean }) => request<ConversationMetadata>(`/workbench/conversations/${id}`, {
    method: 'PATCH', body: JSON.stringify(patch),
  }),
  name: (id: string) => request<ConversationMetadata>(`/workbench/conversations/${id}/title`, { method: 'POST' }),
  history: async () => {
    const items: WorkbenchHistory[] = []
    let offset: number | undefined = 0
    while (offset !== undefined && offset !== null) {
      const page: { items: WorkbenchHistory[]; next_offset?: number } = await request(`/workbench/conversations?offset=${offset}`)
      items.push(...page.items)
      offset = page.next_offset
    }
    return items
  },
  conversation: async (id: string) => {
    const first = await request<WorkbenchConversation>(`/workbench/conversations/${id}`)
    let offset = first.next_offset
    while (offset !== undefined && offset !== null) {
      const page = await request<WorkbenchConversation>(`/workbench/conversations/${id}?offset=${offset}`)
      first.tasks.push(...page.tasks)
      offset = page.next_offset
    }
    return first
  },
  resolve: (kind: WorkbenchTask['kind'], source_id: string) => request<{ conversation_id: string }>('/workbench/resolve', {
    method: 'POST', body: JSON.stringify({ kind, source_id }),
  }),
}
