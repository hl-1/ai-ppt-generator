import { Bot, Check, ChevronDown, CircleAlert, Layers, Loader2, Sparkles, Wrench } from 'lucide-react'
import { useEffect, useRef, useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { request } from '@/api/client'
import { cn } from '@/lib/utils'
import { errorMessage } from '@/lib/errors'
import { AgentRunDetails } from './AgentRunDetails'
import { agentRunsKey, runIsActive, type AgentRun } from './api'
import { activityEntries, roleLabels, runDuration, stageLabels, statusLabels, type ActivityEntry } from './activity'
import { useAgentEvents } from './useAgentEvents'

function EventRows({ projectId, run, enabled }: { projectId: string; run: AgentRun; enabled: boolean }) {
  const { events, error } = useAgentEvents(projectId, run, enabled)
  const entries = activityEntries(events, runIsActive(run))
  return <>
    {entries.map((entry, index) => <EventRow key={`${entry.id}-${index}`} entry={entry} />)}
    {error && <p className="px-1 py-1 text-xs text-negative" role="alert">执行记录加载失败：{error}</p>}
  </>
}

function EventRow({ entry }: { entry: ActivityEntry }) {
  if (entry.kind === 'thought') return <div className="activity-line text-ink-muted">
    <Sparkles aria-hidden="true" className="mt-0.5 size-3.5 shrink-0" />
    <span className="min-w-0 break-words">{entry.label}</span>
  </div>
  return <details className="activity-tool group/tool">
    <summary className="activity-line cursor-pointer list-none text-ink-muted hover:text-ink">
      <Wrench aria-hidden="true" className="mt-0.5 size-3.5 shrink-0" />
      <span className="activity-type activity-type-tool">工具</span>
      <span className="min-w-0 flex-1 truncate" title={entry.label}>{entry.label}</span>
      {entry.status === 'running' ? <Loader2 aria-label="执行中" className="size-3 animate-spin" />
        : entry.status === 'failed' ? <CircleAlert aria-label="调用未通过" className="size-3 text-negative" />
          : entry.status === 'completed' ? <Check aria-label="已完成" className="size-3" /> : <span className="text-[10px]">已结束</span>}
      <ChevronDown aria-hidden="true" className="size-3 shrink-0 transition-transform group-open/tool:rotate-180" />
    </summary>
    <div className="activity-detail">
      <code className="break-all text-[11px]">{entry.name}</code>
      {entry.message && <p className="mt-1 whitespace-pre-wrap break-words">{entry.message}</p>}
      {entry.status === 'interrupted' && <p className="mt-1">未收到本次调用的完成记录。</p>}
    </div>
  </details>
}

function AgentRow({ child, root, projectId }: { child: AgentRun; root: AgentRun; projectId: string }) {
  const [open, setOpen] = useState(false)
  const blocked = child.status === 'pending' && !runIsActive(root) && root.status !== 'completed'
  const status = blocked ? 'blocked' : child.status
  const active = runIsActive(child) && child.status !== 'waiting_user' && !blocked
  return <details open={open} onToggle={(event) => setOpen(event.currentTarget.open)} className="group/agent">
    <summary className="activity-line cursor-pointer list-none text-ink-muted hover:text-ink">
      <Bot aria-hidden="true" className="mt-0.5 size-3.5 shrink-0 text-teal-700/80" />
      <span className="activity-type activity-type-agent">智能体</span>
      <span className="min-w-0 flex-1 truncate" title={`${roleLabels[child.agent_role ?? ''] ?? '项目智能体'} · ${stageLabels[child.stage ?? ''] ?? child.stage ?? '处理任务'}`}>
        {roleLabels[child.agent_role ?? ''] ?? '项目智能体'}
        {child.input.page_position ? <span className="ml-1.5 text-ink-muted/75">第 {child.input.page_position} 页</span> : null}
      </span>
      {active ? <Loader2 aria-label={statusLabels[status]} className="size-3 shrink-0 animate-spin" />
        : <span className={cn('shrink-0 text-[11px]', ['failed', 'waiting_user', 'budget_exhausted'].includes(status) && 'text-negative')}>{statusLabels[status] ?? status}</span>}
      <ChevronDown aria-hidden="true" className="size-3 shrink-0 transition-transform group-open/agent:rotate-180" />
    </summary>
    <div className="activity-detail">
      <p className="mb-1">{stageLabels[child.stage ?? ''] ?? child.stage}{child.input.page_title ? ` · ${child.input.page_title}` : ''}</p>
      {child.error && <p className="mb-2 whitespace-pre-wrap break-words text-negative">{child.error}</p>}
      {open && <EventRows key={child.id} projectId={projectId} run={child} enabled={open} />}
    </div>
  </details>
}

export function AgentActivity({ projectId, run, defaultOpen = false }: { projectId: string; run: AgentRun; defaultOpen?: boolean }) {
  const active = runIsActive(run)
  const [expanded, setExpanded] = useState(defaultOpen || active)
  const wasActive = useRef(active)
  useEffect(() => {
    if (wasActive.current && !active) setExpanded(false)
    wasActive.current = active
  }, [active])
  const open = expanded || run.status === 'waiting_user'
  const children = useQuery({
    queryKey: [...agentRunsKey(projectId), run.id, 'activity-children'],
    enabled: open && run.execution_mode === 'multi',
    queryFn: async () => {
      const rows: AgentRun[] = []
      for (;;) {
        const page = await request<AgentRun[]>(`/projects/${projectId}/agent-runs/${run.id}/children?offset=${rows.length}&limit=500`)
        rows.push(...page)
        if (page.length < 500) return rows
      }
    },
    refetchInterval: open && active ? 1500 : false,
  })
  const total = Object.values(run.role_progress ?? {}).reduce((sum, progress) => sum + progress.total, 0)
  const duration = active ? '' : runDuration(run)
  return <details className="agent-activity group/activity" open={open} onToggle={(event) => setExpanded(event.currentTarget.open)}>
    <summary className="activity-heading cursor-pointer list-none">
      {active && run.status !== 'waiting_user' ? <Loader2 aria-hidden="true" className="size-3.5 shrink-0 animate-spin" /> : <Layers aria-hidden="true" className="size-3.5 shrink-0" />}
      <span className="min-w-0 flex-1 truncate">{active ? run.status === 'waiting_user' ? '等待确认' : '正在思考与执行' : '思考与执行'}{total ? ` · ${total} 项任务` : ''}</span>
      <span className="shrink-0 text-xs text-ink-muted/75">{active ? '' : statusLabels[run.status] ?? '已结束'}{duration ? ` · ${duration}` : ''}</span>
      <ChevronDown aria-hidden="true" className="size-3.5 shrink-0 transition-transform group-open/activity:rotate-180" />
    </summary>
    {open && <div className="activity-body">
      <div className="activity-line text-ink-muted">
        <Layers aria-hidden="true" className="mt-0.5 size-3.5 shrink-0 text-violet-600/80" />
        <span className="activity-type activity-type-skill">Skill</span>
        <code className="min-w-0 truncate text-xs">{run.skill_name}</code>
        <span className="ml-auto shrink-0 text-[11px]">{run.status === 'queued' ? '等待执行' : '已调用'}</span>
      </div>
      <EventRows key={run.id} projectId={projectId} run={run} enabled={open} />
      {children.isPending && run.execution_mode === 'multi' && <p className="activity-line text-ink-muted">正在读取协作记录…</p>}
      {children.error && <p role="alert" className="activity-line text-negative">{errorMessage(children.error)}</p>}
      {children.data?.map((child) => <AgentRow key={child.id} child={child} root={run} projectId={projectId} />)}
      {active && <p role="status" className="activity-line text-ink-muted">
        {run.status !== 'waiting_user' && <Loader2 aria-hidden="true" className="mt-0.5 size-3.5 shrink-0 animate-spin" />}
        <span className="min-w-0 break-words">{run.cancel_requested ? '正在停止任务…' : run.status === 'waiting_user' ? '任务已暂停，请确认后继续。' : run.progress || '正在准备执行…'}</span>
      </p>}
      {run.execution_mode === 'multi' && <AgentRunDetails projectId={projectId} run={run} compact />}
    </div>}
  </details>
}
