import { useQuery } from '@tanstack/react-query'
import { Download, FileText } from 'lucide-react'
import { useEffect, useState } from 'react'
import Markdown from 'react-markdown'
import remarkGfm from 'remark-gfm'
import { Button } from '@/components/ui/Button'
import { activeDocumentRun, documentApi, type DocumentRun } from './api'
import { DocumentRunActivity } from './DocumentRunActivity'
import { errorMessage } from '@/lib/errors'

export function WorkspaceRunResult({ run, cancelling, onCancel, onDownload, onUseFile }: {
  run: DocumentRun; cancelling: boolean; onCancel: () => void;
  onDownload: (id: string, label: string) => void; onUseFile: (id: string, label: string) => void;
}) {
  const previewPaths = run.result.previews ?? []
  return (
    <div className="mt-3 space-y-3">
      <DocumentRunActivity run={run} />
      {activeDocumentRun(run) && <Button type="button" variant="ghost" size="sm" disabled={cancelling} onClick={onCancel}>取消任务</Button>}
      {run.result.message && <div className="workspace-markdown"><Markdown remarkPlugins={[remarkGfm]} skipHtml components={{ img: ({ alt }) => <span>{alt}</span> }}>{run.result.message}</Markdown></div>}
      {run.result.files?.map((file) => (
        <div key={file.file_id} className="flex items-center gap-2 rounded-xl border border-line px-3 py-2">
          <FileText className="size-4 shrink-0 text-ink-muted" />
          <div className="min-w-0 flex-1">
            <p className="truncate text-sm font-medium" title={file.filename}>{file.filename}</p>
            <p className="text-xs text-ink-muted">v{file.version} · {file.check?.passed ? '结构检查通过' : file.check ? '结构检查发现问题' : '结构检查未完成'}</p>
          </div>
          <Button type="button" size="sm" variant="ghost" onClick={() => onUseFile(file.file_id, file.filename)}>继续处理</Button>
          <Button type="button" size="sm" variant="ghost" onClick={() => onDownload(file.file_id, file.filename)}><Download className="size-3.5" />下载</Button>
        </div>
      ))}
      {!!run.result.issues?.length && (
        <ul className="list-disc space-y-1 rounded-lg bg-surface-soft py-2 pr-2 pl-7 text-sm text-ink-soft">
          {run.result.issues.map((issue) => <li key={issue}>{issue}</li>)}
        </ul>
      )}
      {previewPaths.map((preview, index) => (
        <details key={preview.file_id} open={index === 0}>
          <summary className="cursor-pointer text-sm font-medium">
            {run.result.files?.find((file) => file.file_id === preview.file_id)?.filename ?? '页面预览'}
            <span className="ml-2 text-xs text-ink-muted">{preview.pages.length}/{preview.page_count} 页</span>
          </summary>
          {preview.issues.map((issue, issueIndex) => (
            <p key={issueIndex} className="mt-1 text-sm text-ink-muted">第 {issue.page} 页 · {issue.message}</p>
          ))}
          <PreviewPages runId={run.id} fileId={preview.file_id} pages={preview.pages} />
        </details>
      ))}
    </div>
  )
}

function PreviewPages({ runId, fileId, pages }: { runId: string; fileId: string; pages: number[] }) {
  const [index, setIndex] = useState(0)
  const [url, setUrl] = useState('')
  const page = pages[index]
  const preview = useQuery({
    queryKey: ['document-preview', runId, fileId, page],
    queryFn: ({ signal }) => documentApi.preview(runId, fileId, page, signal),
  })
  useEffect(() => {
    if (!preview.data) return
    const href = URL.createObjectURL(preview.data)
    setUrl(href)
    return () => URL.revokeObjectURL(href)
  }, [preview.data])
  return (
    <div className="mt-2 rounded-lg bg-surface-soft p-2">
      <div className="mb-2 flex items-center justify-between gap-2">
        <Button type="button" variant="ghost" size="sm" disabled={!index} onClick={() => setIndex(index - 1)}>上一页</Button>
        <span className="text-xs text-ink-muted">第 {page} 页</span>
        <Button type="button" variant="ghost" size="sm" disabled={index === pages.length - 1} onClick={() => setIndex(index + 1)}>下一页</Button>
      </div>
      {preview.isPending && <p role="status" className="p-4 text-center text-sm">正在加载页面…</p>}
      {preview.error && <p role="alert" className="p-4 text-center text-sm text-negative">{errorMessage(preview.error)}</p>}
      {preview.isSuccess && url && <img src={url} alt={`文档第 ${page} 页`} className="mx-auto max-h-[38rem] max-w-full rounded bg-white object-contain" />}
    </div>
  )
}
