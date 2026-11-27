import type { DocumentRun } from './api'

type Output = NonNullable<DocumentRun['result']['files']>[number]
type VisualReport = NonNullable<DocumentRun['result']['previews']>[number]

export interface WorkspaceArtifact {
  key: string
  fileId: string
  runId: string
  filename: string
  format: string
  localPath?: string
  output?: Output
  preview?: VisualReport
  previewRunId?: string
}

export function workspaceArtifactHref(artifact: WorkspaceArtifact, { batch, line }: { batch?: string | null; line?: number } = {}) {
  const query = new URLSearchParams(batch ? { batch } : { thread: artifact.runId })
  query.set('artifact', artifact.key)
  if (line) query.set('line', String(line))
  return `/create?${query}`
}

export function artifactLink(href: unknown, artifacts: WorkspaceArtifact[]): { artifact: WorkspaceArtifact; line?: number } | undefined {
  if (typeof href !== 'string') return
  const download = href.match(/^\/(?:api\/v1\/)?documents\/files\/([\da-f-]+)\/download$/i)
  if (download) {
    const artifact = artifacts.find(({ fileId }) => fileId === download[1])
    return artifact ? { artifact } : undefined
  }
  let path: string
  try { path = decodeURIComponent(href.replace(/^file:\/\/localhost\//i, '/').replace(/^file:\/\//i, '')) } catch { return }
  const suffix = path.match(/(?:#L|:)([1-9]\d*)$/i)
  const exact = artifacts.find(({ localPath }) => localPath === path)
  if (exact) return { artifact: exact }
  if (suffix) {
    const artifact = artifacts.find(({ localPath }) => localPath === path.slice(0, suffix.index))
    if (artifact) return { artifact, line: Number(suffix[1]) }
  }
}

export function workspaceArtifacts(run: DocumentRun): WorkspaceArtifact[] {
  const outputs = run.result.files ?? []
  const previews = run.result.previews ?? []
  const fileIds = new Set([...outputs.map((file) => file.file_id), ...previews.map((file) => file.file_id)])
  const action = run.result.local_action
  const local = run.status === 'completed' && action?.state === 'done' && !action.rollback
    && (action.operation === 'read' || action.operation === 'save') ? action : undefined
  if (local?.operation === 'save' && local.file_id) fileIds.add(local.file_id)
  return Array.from(fileIds, (fileId) => {
    const output = outputs.find((file) => file.file_id === fileId)
    const inputIndex = run.request.file_ids.indexOf(fileId)
    const localPath = local && (local.operation === 'read' || local.file_id === fileId) ? local.path : undefined
    const filename = localPath?.split('/').at(-1) || output?.filename || run.request.input_filenames?.[inputIndex] || '原文件'
    return {
      key: `${run.id}:${fileId}`,
      fileId,
      runId: run.id,
      filename,
      format: output?.format ?? filename.split('.').at(-1)?.toLowerCase() ?? '',
      localPath,
      output,
      preview: previews.find((item) => item.file_id === fileId) ?? output?.visual,
    }
  })
}
