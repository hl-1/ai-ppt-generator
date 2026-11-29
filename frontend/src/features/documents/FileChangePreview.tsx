import { useQuery } from '@tanstack/react-query'
import { ArrowLeft, Loader2 } from 'lucide-react'
import { PreviewToggle } from '@/components/WorkspaceLayout'
import { errorMessage } from '@/lib/errors'
import { documentApi, type FileChange } from './api'

function display(value: unknown) {
  return value === null || value === undefined ? '（空）' : typeof value === 'string' ? value : JSON.stringify(value, null, 2)
}

export function FileChangePreview({ runId, change, onPreview, onVersion }: {
  runId: string; change: FileChange; onPreview: () => void;
  onVersion: (id: string) => void;
}) {
  const query = useQuery({ queryKey: ['file-change', runId, change.change_id],
    queryFn: () => documentApi.fileChange(runId, change.change_id), enabled: !change.local_action })
  const detail = query.data
  return <>
    <header className="image-deck-preview-toolbar">
      <button type="button" aria-label="返回文件预览" onClick={onPreview} className="workspace-icon-button"><ArrowLeft className="size-4" /></button>
      <h2 className="min-w-0 flex-1 truncate text-sm font-semibold" title={change.filename}>{change.filename}</h2>
      <PreviewToggle placement="preview" />
    </header>
    <nav aria-label="文件查看模式" className="flex shrink-0 items-center gap-4 border-b border-line px-4 py-2 text-sm">
      <button type="button" onClick={onPreview} className="text-ink-muted hover:text-ink">文件预览</button>
      <span aria-current="page" className="font-medium text-ink">变更</span>
      {change.before_file_id && <button type="button" className="ml-auto text-xs text-ink-muted hover:underline" onClick={() => onVersion(change.before_file_id!)}>修改前</button>}
      {change.after_file_id && <button type="button" className="text-xs text-ink-muted hover:underline" onClick={() => onVersion(change.after_file_id!)}>修改后</button>}
    </nav>
    <div className="min-h-0 flex-1 space-y-4 overflow-auto p-4">
      {change.local_action ? <dl className="space-y-3 break-all text-sm">
        <dt className="text-ink-muted">操作</dt><dd>{({ save: '保存文件', mkdir: '创建目录', delete: '移入恢复区', read: '读取文件', list: '读取目录' })[change.local_action.operation]}</dd>
        <dt className="text-ink-muted">完整路径</dt><dd>{change.path}</dd>
        <dt className="text-ink-muted">状态</dt><dd>{change.undo.status === 'done' ? '已撤销' : '已完成'}</dd>
        {change.local_action.backup_path && <><dt className="text-ink-muted">备份路径</dt><dd>{change.local_action.backup_path}</dd></>}
        {change.local_action.recovery_path && <><dt className="text-ink-muted">恢复记录</dt><dd>{change.local_action.recovery_path}</dd></>}
      </dl> : <>
        {query.isPending && <p role="status" className="flex items-center gap-2 text-sm text-ink-muted"><Loader2 className="size-4 animate-spin" />正在读取变更…</p>}
        {query.isError && <div role="alert" className="text-sm text-negative">{errorMessage(query.error)}<button type="button" onClick={() => void query.refetch()} className="ml-3 underline">重试</button></div>}
        {detail?.message && <p className="text-sm text-ink-muted">{detail.message}</p>}
        {detail?.mode === 'text' && <pre className="overflow-x-auto whitespace-pre-wrap break-all rounded-xl border border-line bg-surface p-3 text-xs">{detail.diff || '文件内容相同'}</pre>}
        {detail?.items.map((item) => <section key={item.locator} className="overflow-hidden rounded-xl border border-line">
          <h3 className="border-b border-line bg-surface-soft px-3 py-2 text-sm font-medium">{item.label}</h3>
          <div className="grid min-w-0 divide-y divide-line lg:grid-cols-2 lg:divide-x lg:divide-y-0">
            <div className="min-w-0 bg-red-50/40 p-3"><p className="mb-2 text-xs text-ink-muted">修改前</p><pre className="whitespace-pre-wrap break-all text-xs leading-6">{display(item.before)}</pre></div>
            <div className="min-w-0 bg-green-50/40 p-3"><p className="mb-2 text-xs text-ink-muted">修改后</p><pre className="whitespace-pre-wrap break-all text-xs leading-6">{display(item.after)}</pre></div>
          </div>
        </section>)}
        {detail?.truncated && <p className="text-xs text-ink-muted">变更较多，当前展示部分内容，可查看完整文件版本。</p>}
      </>}
    </div>
  </>
}
