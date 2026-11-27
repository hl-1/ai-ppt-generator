import { request, requestBinary } from '@/api/client'
import type { WorkspacePlugin } from './plugins'
import { filenameFromDisposition, saveBlob } from '@/lib/download'
import type { ActivityEvent } from '@/features/agents/activity'

export type DocumentMode = 'auto' | 'read' | 'create' | 'edit' | 'convert' | 'pdf' | 'render'
export type DocumentStatus = 'queued' | 'running' | 'completed' | 'partial' | 'failed' | 'cancelled'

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

export interface DocumentRun {
  id: string
  created_at: string
  updated_at?: string
  status: DocumentStatus
  request: {
    mode: DocumentMode; instruction: string; file_ids: string[];
    plugin?: WorkspacePlugin | 'auto'; parent_run_id?: string;
    template_id?: string; template_version?: number;
    input_filenames?: string[];
  }
  events: (Omit<ActivityEvent, 'seq'> & { seq?: number; agent?: string })[]
  result: {
    message?: string
    agent?: string
    skill?: string
    code?: string
    retryable?: boolean
    files?: Output[]
    previews?: VisualReport[]
    issues?: string[]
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
  cancel: (id: string) => request<DocumentRun>(`${base}/runs/${id}/cancel`, { method: 'POST' }),
  batches: () => request<BatchSummary[]>(`${base}/batches`),
  batch: (id: string) => request<DocumentBatch>(`${base}/batches/${id}`),
  startBatch: (request_key: string, items: (DocumentRun['request'] & { request_key: string })[]) =>
    request<DocumentBatch>(`${base}/batches`, { method: 'POST', body: JSON.stringify({ request_key, items }) }),
  cancelBatch: (id: string) => request<DocumentBatch>(`${base}/batches/${id}/cancel`, { method: 'POST' }),
  preview: (runId: string, fileId: string, page: number, signal: AbortSignal) =>
    requestBinary(`${base}/runs/${runId}/previews/${fileId}/${page}`, { signal })
      .then((response) => response.blob()),
  async download(id: string, filename: string) {
    const response = await requestBinary(`${base}/files/${id}/download`)
    const name = filenameFromDisposition(response.headers.get('Content-Disposition'), filename)
    saveBlob(await response.blob(), name)
  },
}

export function activeDocumentRun(run?: DocumentRun) {
  return run?.status === 'queued' || run?.status === 'running'
}
