import type { DocumentRun } from './api'

type Output = NonNullable<DocumentRun['result']['files']>[number]
type VisualReport = NonNullable<DocumentRun['result']['previews']>[number]

export interface WorkspaceArtifact {
  key: string
  fileId: string
  runId: string
  filename: string
  output?: Output
  preview?: VisualReport
}

export function workspaceArtifacts(run: DocumentRun): WorkspaceArtifact[] {
  const outputs = run.result.files ?? []
  const previews = run.result.previews ?? []
  const fileIds = new Set([...outputs.map((file) => file.file_id), ...previews.map((file) => file.file_id)])
  return Array.from(fileIds, (fileId) => {
    const output = outputs.find((file) => file.file_id === fileId)
    const inputIndex = run.request.file_ids.indexOf(fileId)
    const filename = output?.filename ?? run.request.input_filenames?.[inputIndex] ?? '原文件'
    return {
      key: `${run.id}:${fileId}`,
      fileId,
      runId: run.id,
      filename,
      output,
      preview: previews.find((item) => item.file_id === fileId) ?? output?.visual,
    }
  })
}
