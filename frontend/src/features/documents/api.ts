import { request, requestBinary } from '@/api/client'
import type { KnowledgeOptions } from '@/features/knowledge/api'
import type { WorkspacePlugin } from './plugins'
import { filenameFromDisposition, saveBlob } from '@/lib/download'
import type { ActivityEvent } from '@/features/agents/activity'
import type { ConversationQuestionSpec, QuestionAnswer } from '@/components/ConversationQuestion'
import type { PresentationHistory } from '@/features/workbench/api'

export type DocumentMode = 'auto' | 'read' | 'create' | 'edit' | 'convert' | 'pdf' | 'render'
export type PandocTarget = 'docx' | 'pdf'
export type DocumentStatus = 'queued' | 'running' | 'completed' | 'partial' | 'failed' | 'cancelled' | 'waiting_user'

export interface DocumentFile {
  id: string
  root_id: string
  filename: string
  format: string
  version: number
  size: number
}

export interface DocumentTemplate {
  template_id: string
  file_id: string
  name: string
  version: number
}

interface VisualReport {
  file_id: string
  page_count: number
  pages: number[]
  reviewed_pages: number[]
  visual_status: 'passed' | 'partial' | 'unavailable' | 'issues'
  issues: { page: number; message: string }[]
}
interface Output {
  file_id: string
  filename: string
  format: string
  version: number
  check?: { passed: boolean; issues: string[] }
  visual?: VisualReport
}

export interface FileChange {
  change_id: string
  action: 'edited' | 'created' | 'converted' | 'restored' | 'saved' | 'mkdir' | 'deleted'
  filename: string
  format?: string
  root_id?: string
  before_file_id?: string | null
  after_file_id?: string
  version?: number
  path?: string
  summary?: { modified?: number }
  undo: { available: boolean; status: 'ready' | 'pending' | 'done'; run_id?: string; restored_file_id?: string }
  local_action?: LocalAction
}

export interface FileChangeDetail extends FileChange {
  mode: 'text' | 'structured' | 'operation'
  items: { locator: string; label: string; page?: number; before: unknown; after: unknown }[]
  diff?: string
  message?: string
  truncated?: boolean
}

export type LocalPermission = 'ask' | 'auto' | 'full'
export interface LocalAction {
  operation: 'list' | 'read' | 'save' | 'mkdir' | 'delete'
  path: string
  state: 'pending' | 'ready' | 'submitted' | 'rejected' | 'executing' | 'done' | 'rolled_back'
  file_id?: string | null
  directory?: boolean
  rollback?: boolean
  rollback_id?: string
  execution_id?: string
  recovery_path?: string
  backup_path?: string
  backup_digest?: string
}

export type LocalOpenTarget = 'default' | 'finder' | 'vscode'

export interface LocalRecovery {
  id: string
  status: DocumentStatus
  created_at: string
  action: LocalAction
}

export interface DocumentRun {
  id: string
  created_at: string
  updated_at?: string
  removed_artifact_file_ids?: string[]
  status: DocumentStatus
  request: {
    knowledge?: KnowledgeOptions
    route_token?: string
    submitted_at?: string
    mode: DocumentMode; instruction: string; file_ids: string[];
    plugin?: Exclude<WorkspacePlugin, 'knowledge'> | 'auto'; parent_run_id?: string; reply_to?: string; conversation_id?: string;
    workbench_conversation_id?: string; context_task_ids?: string[]; batch_id?: string; operation?: string;
    template_id?: string; template_version?: number;
    input_filenames?: string[]; local_permission?: LocalPermission;
    conversion_target?: PandocTarget;
    save_destination?: 'workspace' | 'mac' | 'custom_path'; destination_path?: string;
  }
  events: (Omit<ActivityEvent, 'seq'> & { seq?: number; agent?: string })[]
  result: {
    history?: PresentationHistory
    execution_finished_at?: string
    message?: string
    agent?: string
    skill?: string
    code?: string
    retryable?: boolean
    files?: Output[]
    previews?: VisualReport[]
    issues?: string[]
    pending_input?: ConversationQuestionSpec & { kind: string }
    answered_input?: { question: ConversationQuestionSpec; label?: string; text?: string; continuation_run_id: string }
    file_changes?: FileChange[]
    local_clarification?: 'delete_path'
    local_action?: LocalAction
    local_entries?: { name: string; directory: boolean; size: number }[]
    local_preview?: string
    local_truncated?: boolean
  }
}

export interface WorkspaceConversation {
  id: string
  run_id: string
  title: string
  status: DocumentStatus
  updated_at: string
}

export interface DocumentBatch {
  id: string
  status: DocumentStatus
  runs: DocumentRun[]
  created_at: string
}

type BatchSummary = Pick<DocumentBatch, 'id' | 'created_at'> & { title: string }

const base = '/documents'

export const documentApi = {
  files: () => request<DocumentFile[]>(`${base}/files`),
  conversations: () => request<WorkspaceConversation[]>(`${base}/conversations`),
  templates: () => request<DocumentTemplate[]>(`${base}/templates`),
  saveTemplate: (name: string, file_id: string, revision?: DocumentTemplate) =>
    request<DocumentTemplate>(revision ? `${base}/templates/${revision.template_id}/versions` : `${base}/templates`, {
      method: 'POST', body: JSON.stringify({ name, file_id, ...(revision ? { expected_version: revision.version } : {}) }),
    }),
  conversation: (id: string) => request<DocumentRun[]>(`${base}/runs/${id}/conversation`),
  upload: (file: File) => {
    const body = new FormData()
    body.append('file', file)
    return request<DocumentFile>(`${base}/files`, { method: 'POST', body })
  },
  start: (body: DocumentRun['request'] & { request_key: string }) =>
    request<DocumentRun>(`${base}/runs`, { method: 'POST', body: JSON.stringify(body) }),
  cancel: (id: string) => request<DocumentRun>(`${base}/runs/${id}/force-stop`, { method: 'POST' }),
  answer: (id: string, question: ConversationQuestionSpec, answer: QuestionAnswer, key: string) =>
    request<DocumentRun>(`${base}/runs/${id}/answer`, { method: 'POST', body: JSON.stringify({
      request_key: key, question_id: question.question_id, revision: question.revision ?? 1, ...answer,
    }) }),
  fileChange: (id: string, change: string) => request<FileChangeDetail>(`${base}/runs/${id}/file-changes/${change}`),
  undo: (id: string, change: FileChange, key: string) => request<DocumentRun>(`${base}/runs/${id}/file-changes/${change.change_id}/undo`, {
    method: 'POST', body: JSON.stringify({ request_key: key, expected_file_id: change.after_file_id }),
  }),
  localRecoveries: (offset: number) => request<LocalRecovery[]>(`${base}/local-files/recoveries?offset=${offset}`),
  localCapability: () => request<{ enabled: boolean; root: string | null }>(`${base}/local-files/capability`),
  localDecision: (id: string, approve: boolean) => request<DocumentRun>(`${base}/local-files/runs/${id}/decision`, { method: 'POST', body: JSON.stringify({ approve }) }),
  localRollback: (id: string) => request<DocumentRun>(`${base}/local-files/runs/${id}/rollback`, { method: 'POST' }),
  openLocal: (id: string, target: LocalOpenTarget) =>
    request<void>(`${base}/local-files/runs/${id}/open`, { method: 'POST', body: JSON.stringify({ target }) }),
  batches: () => request<BatchSummary[]>(`${base}/batches`),
  batch: (id: string) => request<DocumentBatch>(`${base}/batches/${id}`),
  startBatch: (request_key: string, items: (DocumentRun['request'] & { request_key: string })[], workbench_conversation_id?: string) =>
    request<DocumentBatch>(`${base}/batches`, { method: 'POST', body: JSON.stringify({ request_key, items, workbench_conversation_id }) }),
  cancelBatch: (id: string) => request<DocumentBatch>(`${base}/batches/${id}/cancel`, { method: 'POST' }),
  preview: (runId: string, fileId: string, page: number, signal: AbortSignal) =>
    requestBinary(`${base}/runs/${runId}/previews/${fileId}/${page}`, { signal })
      .then((response) => response.blob()),
  async download(id: string, filename: string) {
    const response = await requestBinary(`${base}/files/${id}/download`)
    const name = filenameFromDisposition(response.headers.get('Content-Disposition'), filename)
    saveBlob(await response.blob(), name)
  },
  content: (id: string, signal: AbortSignal) =>
    requestBinary(`${base}/files/${id}/download`, { signal }).then((response) => response.blob()),
}

export function activeDocumentRun(run?: DocumentRun) {
  return run?.status === 'queued' || run?.status === 'running'
}
