import { ArrowUpRight, FilePlus2, FileText, Folder, Loader2, Undo2 } from 'lucide-react'
import type { ReactNode } from 'react'
import type { FileChange } from './api'

const labels: Record<FileChange['action'], string> = {
  edited: '已编辑', created: '已创建', converted: '已转换', restored: '已恢复',
  saved: '已保存', mkdir: '已创建目录', deleted: '已移入恢复区',
}

export function FileChangeCard({ change, onPreview, onCompare, onUndo, busy, error, status, details }: {
  change: FileChange
  onPreview?: () => void
  onCompare: () => void
  onUndo?: () => void
  busy?: boolean
  error?: string
  status?: string
  details?: ReactNode
}) {
  const Icon = change.action === 'mkdir' ? Folder : change.action === 'created' ? FilePlus2 : FileText
  const undone = change.undo.status === 'done'
  return <section className="rounded-2xl border border-line bg-surface p-4" aria-label={`${labels[change.action]} ${change.filename}`}>
    <div className="flex flex-wrap items-center gap-3">
      <span className="flex size-11 shrink-0 items-center justify-center rounded-xl bg-surface-soft text-ink-muted"><Icon aria-hidden="true" className="size-6" /></span>
      <div className="min-w-0 flex-1 basis-32">
        <p className="flex min-w-0 gap-1.5 text-[15px] font-semibold text-ink">
          <span className="shrink-0">{undone ? '已撤销' : labels[change.action]}</span>
          {onPreview ? <button type="button" className="min-w-0 truncate text-left hover:underline" title={change.path ?? change.filename} onClick={onPreview}>{change.filename}</button>
            : <span className="truncate" title={change.path ?? change.filename}>{change.filename}</span>}
        </p>
        <button type="button" onClick={onCompare} className="mt-1 inline-flex items-center gap-1 text-sm text-ink-muted hover:text-ink">查看变更<ArrowUpRight aria-hidden="true" className="size-3.5" /></button>
      </div>
      <div className="ml-auto flex shrink-0 items-center gap-4">
        {onUndo && change.undo.available && !undone && <button type="button" disabled={busy} onClick={onUndo}
          className="inline-flex items-center gap-1.5 rounded text-sm text-ink disabled:opacity-40">
          {busy ? <Loader2 aria-hidden="true" className="size-4 animate-spin" /> : <Undo2 aria-hidden="true" className="size-4" />}{busy ? '正在撤销' : '撤销'}
        </button>}
        <button type="button" onClick={onCompare} className="rounded-xl border border-line px-3 py-2 text-sm text-ink hover:bg-surface-soft">查看变更</button>
      </div>
    </div>
    {change.path && <p className="mt-2 break-all pl-14 text-xs text-ink-muted">{change.path}</p>}
    {status && <p role="status" className="mt-2 text-xs text-ink-muted">{status}</p>}
    {error && <p role="alert" className="mt-2 text-sm text-negative">{error}</p>}
    {details}
  </section>
}
