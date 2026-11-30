import { ConversationTurn } from '@/components/ConversationTurn'
import { ActivityDisclosure } from '@/features/agents/ExecutionActivity'
import { useExecutionDisclosure } from '@/features/agents/useExecutionDisclosure'
import type { KnowledgeItem } from './api'

const labels: Record<string, string> = { queued: '等待处理', parsing: '正在解析资料', indexing: '正在建立索引', ready: '资料已可检索', partial: '部分内容可检索', archived: '原件已归档，格式暂不支持索引', failed: '资料处理失败', cancelled: '已取消' }
export function KnowledgeImportActivity({ item, onRetry, disabled }: { item: KnowledgeItem; onRetry: () => void; disabled: boolean }) {
  const active = ['queued', 'parsing', 'indexing'].includes(item.status)
  const status = item.status === 'ready' ? 'completed' : active ? item.status === 'queued' ? 'queued' : 'running' : item.status
  const { open, onOpenChange } = useExecutionDisclosure(`knowledge-import:${item.job_id}`)
  return <article data-conversation-entry={`knowledge-import:${item.job_id}`} className="space-y-2">
    <p className="text-sm font-medium">导入 {item.title} · v{item.latest_version}</p>
    <ConversationTurn status={status} progress={labels[item.status]} activity={
      <ActivityDisclosure status={status} active={active} open={open} onOpenChange={onOpenChange}>
        <p className="activity-line text-ink-muted">{labels[item.status] ?? item.status}</p>
        {item.warnings.map((warning, index) => <p key={index} className="activity-line text-ink-muted">{warning}</p>)}
      </ActivityDisclosure>
    }>
      {!active && <p className="text-sm text-ink-soft">{labels[item.status] ?? item.status}</p>}
      {item.error && <p role="alert" className="text-sm text-negative">{item.error}</p>}
      {item.status === 'failed' && <button type="button" disabled={disabled} onClick={onRetry} className="text-sm text-accent">重试资料处理</button>}
    </ConversationTurn>
  </article>
}
