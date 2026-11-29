import { FileText, PanelRightOpen } from 'lucide-react'
import { useState, type MouseEvent } from 'react'
import Markdown, { defaultUrlTransform } from 'react-markdown'
import remarkGfm from 'remark-gfm'
import { TaskStopControl } from '@/features/agents/ForceStopButton'
import { Button } from '@/components/ui/Button'
import { activeDocumentRun, type DocumentRun } from './api'
import { DocumentRunActivity } from './DocumentRunActivity'
import { cn } from '@/lib/utils'
import { artifactLink, type WorkspaceArtifact } from './workspaceArtifacts'
import { artifactNames, remarkArtifactNames } from './remarkArtifactNames'

export function WorkspaceRunResult({ run, artifacts, selectedArtifact, cancelling, onCancel, onOpenArtifact, linkableArtifacts, removedArtifacts, artifactHref, onDecision, onReply, onRollback, actionBusy, rollbackRun }: {
  run: DocumentRun; cancelling: boolean; onCancel: () => void;
  onDecision: (approve: boolean) => void; onRollback: () => void; actionBusy: boolean; rollbackRun?: DocumentRun;
  onReply?: (value: string) => void;
  artifacts: WorkspaceArtifact[]; selectedArtifact?: string; onOpenArtifact: (artifact: WorkspaceArtifact, line?: number) => void;
  linkableArtifacts: WorkspaceArtifact[]; removedArtifacts: WorkspaceArtifact[];
  artifactHref: (artifact: WorkspaceArtifact, line?: number) => string;
}) {
  const [reply, setReply] = useState('')
  const needsPath = run.result.pending_input?.kind === 'local_delete_path' || run.result.local_clarification === 'delete_path'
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
    <div className="mt-3 space-y-3">
      <DocumentRunActivity run={run} />
      {(activeDocumentRun(run) || waiting) && <TaskStopControl pending={cancelling} onStop={onCancel} />}
      {run.result.message && <div className="workspace-markdown"><Markdown remarkPlugins={[remarkGfm, [remarkArtifactNames, names]]} skipHtml
        urlTransform={(url) => linkedArtifact(url) || artifactLink(url, removedArtifacts) ? url : defaultUrlTransform(url)} components={{
        img: ({ alt }) => <span>{alt}</span>,
        a: ({ href, children }) => {
          const link = linkedArtifact(href)
          if (link) return <a {...fileLink(link.artifact, link.line)} className="workspace-file-reference"
            title={link.artifact.localPath ?? link.artifact.filename}>
            <FileText aria-hidden="true" className="workspace-file-reference-icon" />{children}
          </a>
          if (artifactLink(href, removedArtifacts)) return <span title="文件已移入恢复区">{children}</span>
          return href && !/^\/(?:Users|home)\//.test(href) ? <a href={href}>{children}</a> : <span>{children}</span>
        },
      }}>{run.result.message}</Markdown></div>}
      {needsPath && onReply && <form className="space-y-2 rounded-xl border border-line px-3 py-3 text-sm" onSubmit={(event) => {
        event.preventDefault()
        if (!actionBusy && reply.trim()) onReply(reply.trim())
      }}>
        <label className="block space-y-2">
          <span className="font-medium">本地文件路径</span>
          <input type="text" maxLength={4000} value={reply} onChange={(event) => setReply(event.currentTarget.value)}
            disabled={actionBusy} className="w-full rounded-lg border border-line bg-surface px-2.5 py-1.5" />
        </label>
        <Button type="submit" size="sm" disabled={actionBusy || !reply.trim()}>提交路径</Button>
      </form>}
      {action && <section className="space-y-2 rounded-xl border border-line px-3 py-3 text-sm" aria-label="本地文件操作">
        <p className="font-medium">{action.rollback ? '回滚 · ' : ''}{actionLabel}</p>
        {localArtifact ? <a {...fileLink(localArtifact)} className="workspace-file-reference flex max-w-full items-center gap-2 text-left"
          title={action.path}><FileText aria-hidden="true" className="size-4 shrink-0" />
          <span className="break-all">{localArtifact.filename}</span></a>
          : <p className="break-all rounded-lg bg-surface-soft p-2 font-mono text-xs">{action.path}</p>}
        {waiting && <>
          {action.operation === 'delete' && <p className="text-xs text-ink-muted">{action.directory ? '确认后先独立备份整个目录，再移入恢复区，可从本对话回滚。' : '确认后先独立备份，再移入恢复区，可从本对话回滚。'}</p>}
          {action.operation === 'save' && <p className="text-xs text-ink-muted">创建新文件，保留已有同名文件。</p>}
          <div className="flex gap-2">
            <Button type="button" size="sm" disabled={actionBusy || cancelling} onClick={() => onDecision(true)}>允许执行</Button>
            <Button type="button" size="sm" variant="ghost" disabled={actionBusy || cancelling} onClick={() => onDecision(false)}>拒绝</Button>
          </div>
        </>}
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
      {artifacts.filter((artifact) => !artifact.inputOnly && artifact.key !== localArtifact?.key).map((artifact) => {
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
  )
}
