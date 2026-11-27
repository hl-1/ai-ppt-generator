import { request, requestBinary } from '@/api/client'
import { filenameFromDisposition, saveBlob } from '@/lib/download'

export type DocumentMode = 'read' | 'create' | 'edit' | 'convert' | 'pdf' | 'render'
export type DocumentStatus = 'queued' | 'running' | 'completed' | 'partial' | 'failed' | 'cancelled'

export interface DocumentFile {
  id: string
  root_id: string
  filename: string
  format: string
  version: number
  size: number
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
  status: DocumentStatus
  request: { mode: DocumentMode; instruction: string; file_ids: string[] }
  events: { type: string; tool?: string; message?: string; ok?: boolean }[]
  result: {
    message?: string
    retryable?: boolean
    files?: Output[]
    previews?: VisualReport[]
    issues?: string[]
  }
}

const base = '/documents'

export const documentApi = {
  files: () => request<DocumentFile[]>(`${base}/files`),
  runs: () => request<DocumentRun[]>(`${base}/runs`),
  run: (id: string) => request<DocumentRun>(`${base}/runs/${id}`),
  upload: (file: File) => {
    const body = new FormData()
    body.append('file', file)
    return request<DocumentFile>(`${base}/files`, { method: 'POST', body })
  },
  start: (body: DocumentRun['request'] & { request_key: string }) =>
    request<DocumentRun>(`${base}/runs`, { method: 'POST', body: JSON.stringify(body) }),
  cancel: (id: string) => request<DocumentRun>(`${base}/runs/${id}/cancel`, { method: 'POST' }),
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
