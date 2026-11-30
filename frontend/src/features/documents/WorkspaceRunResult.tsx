import { DesktopRunActions } from '@/features/desktop/DesktopRunActions'
import { ConversationTurn } from '@/components/ConversationTurn'
import { FileText, PanelRightOpen } from 'lucide-react'
import { type MouseEvent } from 'react'
import Markdown, { defaultUrlTransform } from 'react-markdown'
import remarkGfm from 'remark-gfm'
import { TaskStopControl } from '@/features/agents/ForceStopButton'
import { Button } from '@/components/ui/Button'
import { FileChangeCard } from './FileChangeCard'
import { activeDocumentRun, type DocumentRun, type FileChange } from './api'
import { DocumentRunActivity } from './DocumentRunActivity'
import { cn } from '@/lib/utils'
import { artifactLink, type WorkspaceArtifact } from './workspaceArtifacts'
import { artifactNames, remarkArtifactNames } from './remarkArtifactNames'
import { remarkPrivateKnowledgeRefs } from '@/features/knowledge/remarkPrivateKnowledgeRefs'
import { historyPreviewItem } from '@/features/workbench/historyLinks'
import type { PresentationHistoryItem } from '@/features/workbench/api'
import { workbenchApi } from '@/features/workbench/api'
import { useQuery } from '@tanstack/react-query'
import { errorMessage } from '@/lib/errors'

export function WorkspaceRunResult({ run, artifacts, selectedArtifact, cancelling, onCancel, onOpenArtifact, onOpenHistoryItem, linkableArtifacts, removedArtifacts, artifactHref, onRollback, actionBusy, rollbackRun, onCompare, onUndo, runs, undoPending, undoError }: {
  run: DocumentRun; cancelling: boolean; onCancel: () => void;
  onRollback: () => void; actionBusy: boolean; rollbackRun?: DocumentRun;
  onCompare: (change: FileChange) => void; onUndo: (change: FileChange) => void;
  runs: DocumentRun[]; undoPending?: string; undoError?: { id: string; message: string };
  artifacts: WorkspaceArtifact[]; selectedArtifact?: string; onOpenArtifact: (artifact: WorkspaceArtifact, line?: number) => void;
  linkableArtifacts: WorkspaceArtifact[]; removedArtifacts: WorkspaceArtifact[];
  artifactHref: (artifact: WorkspaceArtifact, line?: number) => string;
  onOpenHistoryItem?: (item: PresentationHistoryItem) => void;
}) {
  const inventory = useQuery({ queryKey: ['presentation-history', run.id],
    queryFn: () => workbenchApi.presentationHistory(run.id), enabled: !!run.result.history,
    staleTime: 30_000 })
  const history = inventory.data?.history ?? run.result.history
  const message = inventory.data?.message ?? run.result.message
  const candidates = [...artifacts, ...linkableArtifacts]
  const names = artifactNames(artifacts, linkableArtifacts, removedArtifacts)
  const linkedArtifact = (href: string | undefined) => {
    const link = artifactLink(href, candidates)
    if (link || !href) return link
    try {
      const value = decodeURIComponent(href).replace(/^\.\//, '')
      const suffix = value.match(/(?:#L|:)([1-9]\d{0,7})$/)
      const url = names.get(value)
      const file = suffix && names.get(value.slice(0, suffix.index))
      return artifactLink(url ?? (file ? file + '#L' + suffix[1] : undefined), candidates)
    } catch {
      return undefined
    }
  }
  const fileLink = (artifact: WorkspaceArtifact, line?: number) => ({
    href: artifactHref(artifact, line),
    'aria-controls': 'workspace-preview',
    onClick: (event: MouseEvent<HTMLAnchorElement>) => {
      if (event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return
      event.preventDefault()
      onOpenArtifact(artifact, line)
    },
  })
  const action = run.result.local_action
  const localArtifact = artifacts.find((artifact) => artifact.localPath === action?.path && artifact.localPath)
  const waiting = run.status === 'waiting_user'
  const canRollback = action && !action.rollback && ['save', 'mkdir', 'delete'].includes(action.operation)
    && ['done', 'executing'].includes(action.state) && !activeDocumentRun(run)
  const actionLabel = action && ({ list: '列出目录', read: '读取文件', save: '保存文件', mkdir: '创建目录', delete: '移入恢复区' }[action.operation])
  return (
    <ConversationTurn status={run.status} progress={run.events.findLast((event) => event.message && !['model_completed', 'tool_completed', 'completed'].includes(event.type))?.message}
      activity={<DocumentRunActivity run={run} />}>
    <div className="space-y-3">
      <DesktopRunActions run={run} />
      {(activeDocumentRun(run) || waiting) && <TaskStopControl pending={cancelling} onStop={onCancel} />}
      {history && <div className="flex flex-wrap items-center gap-2 text-xs text-ink-muted">
        <span>{inventory.data ? '查询时间' : '历史快照'}：{history.queried_at ? new Date(history.queried_at).toLocaleString() : '未记录时间'}</span>
        <button type="button" className="text-accent hover:underline disabled:opacity-50" disabled={inventory.isFetching}
          onClick={() => void inventory.refetch()}>{inventory.isFetching ? '正在刷新…' : '刷新统计'}</button>
        {inventory.error && <span role="alert">{errorMessage(inventory.error, '刷新失败，正在显示历史快照')}</span>}
      </div>}
      {message && message !== run.result.pending_input?.prompt && message !== run.result.answered_input?.question.prompt && <div className="workspace-markdown"><Markdown remarkPlugins={[remarkGfm, remarkPrivateKnowledgeRefs, [remarkArtifactNames, names]]} skipHtml
        urlTransform={(url) => linkedArtifact(url) || artifactLink(url, removedArtifacts) ? url : defaultUrlTransform(url)} components={{
        img: ({ alt }) => <span>{alt}</span>,
        a: ({ href, children }) => {
          const historical = historyPreviewItem(href, history?.items)
          if (historical && onOpenHistoryItem) return <a href={href} aria-controls="workspace-preview"
            className="workspace-file-reference" title={`预览 ${historical.name}`}
            onClick={(event) => { event.preventDefault(); onOpenHistoryItem(historical) }}>
            <FileText aria-hidden="true" className="workspace-file-reference-icon" />{children}
          </a>
          const link = linkedArtifact(href)
          if (link) return <a {...fileLink(link.artifact, link.line)} className="workspace-file-reference"
            title={link.artifact.localPath ?? link.artifact.filename}>
            <FileText aria-hidden="true" className="workspace-file-reference-icon" />{children}
          </a>
          if (artifactLink(href, removedArtifacts)) return <span title="文件已移入恢复区">{children}</span>
          return href && !/^\/(?:Users|home)\//.test(href) ? <a href={href}>{children}</a> : <span>{children}</span>
        },
      }}>{message}</Markdown></div>}
      {action && (!['done', 'rolled_back'].includes(action.state) || action.rollback) && <section className="space-y-2 rounded-xl border border-line px-3 py-3 text-sm" aria-label="本地文件操作">
        <p className="font-medium">{action.rollback ? '回滚 · ' : ''}{actionLabel}</p>
        {localArtifact ? <a {...fileLink(localArtifact)} className="workspace-file-reference flex max-w-full items-center gap-2 text-left"
          title={action.path}><FileText aria-hidden="true" className="size-4 shrink-0" />
          <span className="break-all">{localArtifact.filename}</span></a>
          : <p className="break-all rounded-lg bg-surface-soft p-2 font-mono text-xs">{action.path}</p>}
        {action.state === 'rolled_back' && <p className="text-xs text-ink-muted">已回滚</p>}
        {canRollback && <div className="space-y-1">
          <p className="text-xs text-ink-muted">{action.state === 'executing' ? '操作可能在中途停止，可检查并回滚。' : '如操作有误，可回滚。'}</p>
          {action.backup_digest && action.backup_path && <p className="break-all text-xs text-ink-muted">独立备份已校验 · {action.backup_path}</p>}
          {action.recovery_path && <p className="break-all text-xs text-ink-muted">恢复记录目录 · {action.recovery_path}</p>}
          <Button type="button" size="sm" variant="ghost" disabled={actionBusy || activeDocumentRun(rollbackRun)}
            onClick={onRollback}>{activeDocumentRun(rollbackRun) ? '回滚处理中…' : rollbackRun?.status === 'failed' || rollbackRun?.status === 'cancelled' ? '重试回滚' : '回滚操作'}</Button>
        </div>}
      </section>}
      {run.result.local_entries && <div className="max-h-72 overflow-auto rounded-lg border border-line p-2 text-sm">
        {!run.result.local_entries.length && <p className="text-ink-muted">目录为空</p>}
        {run.result.local_entries.map((entry) => <div className="flex items-center gap-3 border-b border-line px-2 py-1.5 last:border-0" key={entry.name}>
          <span className="min-w-0 flex-1 break-all">{entry.name}{entry.directory ? '/' : ''}</span>
          {!entry.directory && <span className="shrink-0 text-xs text-ink-muted">{entry.size.toLocaleString()} B</span>}
        </div>)}
        {run.result.local_truncated && <p className="p-1 text-xs text-ink-muted">仅显示前 200 项</p>}
      </div>}
      {run.result.local_preview && <pre className="max-h-80 overflow-auto whitespace-pre-wrap break-all rounded-lg bg-surface-soft p-3 text-xs">{run.result.local_preview}</pre>}
      {run.result.answered_input && <div className="border-l-4 border-line pl-4 text-sm">
        <p className="font-medium">{run.result.answered_input.question.prompt}</p>
        <p className="mt-1 whitespace-pre-wrap break-all text-ink-muted">已回答：{[run.result.answered_input.label, run.result.answered_input.text].filter(Boolean).join(' · ')}</p>
      </div>}
      {action && !action.rollback && ['save', 'mkdir', 'delete'].includes(action.operation) && ['done', 'rolled_back'].includes(action.state) && <FileChangeCard
        change={{ change_id: run.id, action: action.operation === 'save' ? 'saved' : action.operation === 'delete' ? 'deleted' : 'mkdir',
          filename: action.path.split('/').at(-1) || action.path, path: action.path, local_action: action,
          undo: { available: canRollback === true, status: action.state === 'rolled_back' ? 'done' : 'ready' } }}
        onPreview={localArtifact ? () => onOpenArtifact(localArtifact) : undefined}
        onCompare={() => onCompare({ change_id: run.id, action: action.operation === 'save' ? 'saved' : action.operation === 'delete' ? 'deleted' : 'mkdir',
          filename: action.path.split('/').at(-1) || action.path, path: action.path, local_action: action,
          undo: { available: !!canRollback, status: action.state === 'rolled_back' ? 'done' : 'ready' } })}
        onUndo={onRollback} busy={actionBusy || activeDocumentRun(rollbackRun)}
        error={rollbackRun?.status === 'failed' || rollbackRun?.status === 'cancelled' ? rollbackRun.result.message : undefined} />}
      {run.result.file_changes?.map((change) => {
        const artifact = artifacts.find((item) => item.fileId === change.after_file_id)
        const undoRun = runs.find((item) => item.id === change.undo.run_id)
        return <FileChangeCard key={change.change_id} change={change}
          onPreview={artifact ? () => onOpenArtifact(artifact) : undefined} onCompare={() => onCompare(change)}
          onUndo={() => onUndo(change)} busy={undoPending === change.change_id || activeDocumentRun(undoRun)}
          status={change.undo.status === 'done' ? '已恢复修改前的内容' : undefined}
          error={undoError?.id === change.change_id ? undoError.message : undoRun?.status === 'failed' || undoRun?.status === 'cancelled' ? undoRun.result.message : undefined} />
      })}
      {artifacts.filter((artifact) => !artifact.inputOnly && artifact.key !== localArtifact?.key && !run.result.file_changes?.some((change) => change.after_file_id === artifact.fileId)).map((artifact) => {
        const file = artifact.output
        const active = artifact.key === selectedArtifact
        return <a key={artifact.key} {...fileLink(artifact)} aria-label={`查看文件 ${artifact.filename}`} aria-controls="workspace-preview"
          className={cn('flex w-full items-center gap-2 rounded-xl border px-3 py-2 text-left hover:bg-surface-soft',
            active ? 'border-accent/40 bg-accent/5' : 'border-line')}>
          <FileText aria-hidden="true" className="workspace-file-reference size-4 shrink-0" />
          <span className="min-w-0 flex-1">
            <span className="workspace-file-reference block truncate text-sm" title={artifact.filename}>{artifact.filename}</span>
            {file && <span className="block text-xs text-ink-muted">
              v{file.version}{file.check && (file.check.passed ? ' · 结构检查通过' : ' · 结构检查发现问题')}
            </span>}
          </span>
          <PanelRightOpen aria-hidden="true" className="size-4 shrink-0 text-ink-muted" />
        </a>
      })}
      {!!run.result.issues?.length && (
        <ul className="list-disc space-y-1 rounded-lg bg-surface-soft py-2 pr-2 pl-7 text-sm text-ink-soft">
          {run.result.issues.map((issue) => <li key={issue}>{issue}</li>)}
        </ul>
      )}
    </div>
    </ConversationTurn>
  )
}
