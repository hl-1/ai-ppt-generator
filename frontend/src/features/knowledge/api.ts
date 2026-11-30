import { request } from '@/api/client'

export interface KnowledgeSpace {
  id: string
  name: string
  description: string
  system_key?: string
}
export interface KnowledgeItem {
  id: string
  title: string
  format: string
  tags: string[]
  space_ids: string[]
  latest_version_id: string
  published_version_id?: string
  latest_version: number
  published_version?: number
  status: string
  job_id?: string
  error: string
  warnings: string[]
  coverage: Record<string, unknown>
  available: boolean
  retention: string
  automatic: boolean
  source_kind: string
  business_source: string
  quality: string
  lineage: { kind: string; key: string; event_id?: string; version_id?: string }[]
  archive_warnings: string[]
}
export interface KnowledgeNode {
  id: string
  type: string
  locator: string
  heading: string
  text: string
  data: Record<string, unknown>
}
export interface KnowledgeContent {
  title: string
  format: string
  file_id?: string
  downloadable?: boolean
  version: number
  version_id: string
  parse_id: string
  nodes: KnowledgeNode[]
  next_offset?: number
  warnings: string[]
  coverage: Record<string, unknown>
}
export interface KnowledgeMatch {
  source_kind?: string
  ref: string
  chunk_id: string
  item_id: string
  version_id: string
  parse_id: string
  node_id: string
  title: string
  format: string
  version: number
  locator: string
  text: string
  warnings: string[]
  download?: string | null
}
export interface KnowledgeScope {
  all_owned?: boolean
  space_ids?: string[]
  item_ids?: string[]
  version_ids?: string[]
}
export interface KnowledgeOptions {
  mode: 'auto' | 'required' | 'off'
  scope?: KnowledgeScope
}
export interface TaskKnowledge {
  id: string
  policy: KnowledgeOptions['mode']
  status: string
  searches?: number
  reads?: number
  evidence: KnowledgeMatch[]
  cited_refs?: string[]
  inherited_tasks?: string[]
  warnings: string[]
  events: { type: string; message: string; query?: string; matches?: number; at: string; retrieval?: SearchResult['retrieval'] }[]
}
export interface SearchResult {
  matches: KnowledgeMatch[]
  warnings: string[]
  partial: boolean
  retrieval?: { backend: string; mode: string }
}
export interface RagResult {
  id: string
  status: string
  question: string
  mode: string
  workbench_conversation_id?: string
  created_at?: string
  updated_at?: string
  evidence: KnowledgeMatch[]
  result: {
    retrieval?: { backend: string; mode: string }
    claims?: { text: string; refs: string[] }[]
    gaps?: string[]
    conflicts?: string[]
    warnings?: string[]
    message?: string
  }
}
const base = '/knowledge'
export interface SearchStatus {
  enabled: boolean
  mode: string
  states: Record<string, number>
  lexical_chunks: number
  vector_chunks: number
  failures?: { id: string; error: string }[]
}
export interface ArchiveStatus {
  events: Record<string, number>
  processing: KnowledgeItem[]
  failures: { id: string; title: string; error: string }[]
  backfill?: { status: string; counts: Record<string, number>; error?: string }
}
const post = <T>(path: string, value: unknown) =>
  request<T>(base + path, { method: 'POST', body: JSON.stringify(value) })
export const knowledgeApi = {
  context: (kind: 'document' | 'project', id: string) => request<TaskKnowledge | null>(base + `/contexts/${kind}/${id}`),
  searchStatus: () => request<SearchStatus>(base + '/search/status'),
  reindex: () => post('/search/reindex', {}),
  archive: (space?: string) => request<ArchiveStatus>(base + '/archive' + (space ? '?space_id=' + space : '')),
  backfill: () => post('/archive/backfill', {}),
  retryArchive: (id: string) => post('/archive/events/' + id + '/retry', {}),
  renditions: (version: string) => request<{ id: string; filename: string; kind: string; download: string }[]>(base + `/versions/${version}/renditions`),
  lineage: (version: string) => request<{ kind: string; key: string; title: string; available: boolean; version_id?: string; version?: number }[]>(base + `/versions/${version}/lineage`),
  spaces: () => request<KnowledgeSpace[]>(base + '/spaces'),
  createSpace: (name: string) => post<KnowledgeSpace>('/spaces', { name }),
  items: (space?: string, q = '', format = '', tag = '', offset = 0, source_kind = '', status = '') =>
    request<{ items: KnowledgeItem[]; next_offset?: number }>(
      base +
        '/items?' +
        new URLSearchParams({
          ...(space ? { space_id: space } : {}),
          q,
          format,
          tag,
          source_kind,
          status,
          offset: String(offset),
        }),
    ),
  import: (body: {
    request_key: string
    space_id: string
    file_id?: string
    source_id?: string
    text?: string
    title?: string
    item_id?: string
    tags?: string[]
    retention?: string
  }) => post<{ id: string; item_id: string }>('/imports', body),
  upload: (file: File) => {
    const body = new FormData()
    body.append('file', file)
    return request<{ id: string; filename: string }>(base + '/files', {
      method: 'POST',
      body,
    })
  },
  retry: (id: string) => post('/jobs/' + id + '/retry', {}),
  versions: (id: string) =>
    request<
      { id: string; version: number; created_at: string; parse_id?: string }[]
    >(base + `/items/${id}/versions`),
  content: (version: string, parse?: string, node?: string, offset = 0) =>
    request<KnowledgeContent>(
      base +
        `/versions/${version}/content?` +
        new URLSearchParams({
          ...(parse ? { parse_id: parse } : {}),
          ...(node ? { node_id: node } : {}),
          offset: String(offset),
        }),
    ),
  search: (query: string, scope: KnowledgeScope) =>
    post<SearchResult>('/search', { query, scope, limit: 20 }),
  query: (query: string, scope: KnowledgeScope, mode: string, workbench_conversation_id?: string, request_key: string = crypto.randomUUID()) =>
    post<RagResult>('/queries', {
      query,
      scope,
      mode,
      limit: 12,
      request_key,
      workbench_conversation_id,
    }),
  history: () => request<RagResult[]>(base + '/queries'),
  run: (id: string) => request<RagResult>(base + '/queries/' + id),
  cancel: (id: string) => post<RagResult>('/queries/' + id + '/cancel', {}),
  remove: (id: string) => request(base + '/items/' + id, { method: 'DELETE' }),
  removeFromSpace: (space: string, item: string) =>
    request(base + `/spaces/${space}/items/${item}`, { method: 'DELETE' }),
  edit: (id: string, body: { title?: string; tags?: string[] }) =>
    request<KnowledgeItem>(base + '/items/' + id, {
      method: 'PATCH',
      body: JSON.stringify(body),
    }),
}
