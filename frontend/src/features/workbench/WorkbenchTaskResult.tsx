import { useMutation } from '@tanstack/react-query'
import { Link } from 'react-router'
import { ConversationTurn } from '@/components/ConversationTurn'
import { ActivityDisclosure, ActivityRows } from '@/features/agents/ExecutionActivity'
import { AgentActivity } from '@/features/agents/AgentActivity'
import { useExecutionDisclosure } from '@/features/agents/useExecutionDisclosure'
import { useActivityClock } from '@/features/agents/useActivityClock'
import { formatActivityDuration } from '@/features/agents/activity'
import { knowledgeApi, type RagResult } from '@/features/knowledge/api'
import { errorMessage } from '@/lib/errors'
import type { WorkbenchTask } from './api'

export function KnowledgeAnswer({ answer }: { answer: RagResult }) {
  return <div className="space-y-3 text-[15px] leading-7">
    {answer.result.message && <p>{answer.result.message}</p>}
    {answer.result.claims?.map((claim, index) => <p key={index}>{claim.text}{claim.refs.map((ref) =>
      <a key={ref} href={`#evidence-${answer.id}-${ref}`} className="ml-1 text-xs text-accent">[{ref}]</a>)}</p>)}
    {(['gaps', 'conflicts', 'warnings'] as const).map((key) => answer.result[key]?.map((text, index) =>
      <p key={`${key}-${index}`} className="text-sm text-ink-muted">{({ gaps: '资料缺口', conflicts: '资料冲突', warnings: '提示' })[key]}：{text}</p>))}
    {!!answer.evidence.length && <details className="text-sm"><summary className="cursor-pointer text-ink-muted">引用资料 · {answer.evidence.length}</summary>
      <div className="mt-2 space-y-2">{answer.evidence.map((item) => <div key={item.ref} id={`evidence-${answer.id}-${item.ref}`} className="rounded-lg border border-line p-3">
        <p>[{item.ref}] {item.title} · v{item.version} · {item.locator}</p>
        <p className="mt-1 whitespace-pre-wrap text-xs text-ink-muted">{item.text}</p>
        <Link to={`/knowledge?version=${item.version_id}&parse=${item.parse_id}&node=${encodeURIComponent(item.node_id)}`} className="text-xs text-accent">查看原文</Link>
      </div>)}</div>
    </details>}
  </div>
}

export function WorkbenchTaskResult({ task, onUseResult, onRefresh }: { task: WorkbenchTask; onUseResult: () => void; onRefresh: () => void }) {
  const { open, onOpenChange } = useExecutionDisclosure(`workbench:${task.id}`)
  const active = ['queued', 'running', 'waiting_dependencies'].includes(task.status)
  const now = useActivityClock(active)
  const cancel = useMutation({ mutationFn: () => knowledgeApi.cancel(task.source_id), onSuccess: onRefresh })
  if (!task.data) return <p className="text-sm text-ink-muted">原任务已不可用。</p>
  if (task.kind === 'document') return null
  const run = task.kind === 'project' ? task.data.run : undefined
  const duration = formatActivityDuration(Math.max(0, Math.floor(((active ? now : Date.parse(task.updated_at)) - Date.parse(task.created_at)) / 1000)))
  const activity = run ? <AgentActivity projectId={task.source_id} run={run} /> : <ActivityDisclosure status={task.status}
    active={active || task.status === 'waiting_user'} open={open} onOpenChange={onOpenChange} duration={task.kind === 'project' ? '' : duration}>
      <ActivityRows events={[]} runId={task.source_id} active={active} status={task.status}
        role={task.kind === 'knowledge' ? '知识检索与引用回答' : task.data.skill} />
      <p className="activity-line text-ink-muted">{task.kind === 'knowledge' ? '按选定资料范围检索，引用保留固定版本与原文位置。' : task.data.message}</p>
    </ActivityDisclosure>
  return <ConversationTurn status={task.status} progress={run?.progress || (task.kind === 'knowledge' ? '正在检索所选资料并整理引用回答。' : undefined)} activity={activity}>
    {task.kind === 'knowledge' ? <>
      <KnowledgeAnswer answer={task.data} />
      {active && <button type="button" disabled={cancel.isPending} onClick={() => cancel.mutate()} className="text-sm text-negative">停止任务</button>}
      {cancel.error && <p role="alert" className="text-sm text-negative">{errorMessage(cancel.error)}</p>}
    </> : <div className="rounded-xl border border-line p-4">
      <p className="font-medium">{task.data.title}</p>
      <p className="mt-2 text-sm leading-6 text-ink-soft">{run?.error || (run?.result?.message as string | undefined) || task.data.message}</p>
      <Link to={`/projects/${task.source_id}`} className="mt-3 inline-block text-sm text-accent">{task.status === 'waiting_user' ? '继续确认制作要求' : '打开演示文稿'}</Link>
    </div>}
    {['completed', 'partial', 'ready'].includes(task.status) && <button type="button" onClick={onUseResult} className="w-fit text-xs text-ink-muted hover:text-accent">将此结果用于下一步</button>}
  </ConversationTurn>
}
