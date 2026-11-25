import { BookOpen, Bot, ChevronDown, CircleAlert, ClipboardCheck, Image, Layers, Loader2, PencilLine, ScanText, Search, Sparkles, Wrench, type LucideIcon } from 'lucide-react'
import { useEffect, useRef, useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { request } from '@/api/client'
import { cn } from '@/lib/utils'
import { errorMessage } from '@/lib/errors'
import { AgentRunDetails } from './AgentRunDetails'
import { agentRunsKey, runIsActive, type AgentRun } from './api'
import { activityEntries, roleLabels, runDuration, stageLabels, statusLabels, type ActivityEntry } from './activity'
import { useAgentEvents } from './useAgentEvents'

const toolActions: Record<string, readonly [LucideIcon, string]> = {
  inspect_slide_text: [ScanText, '识别'], read_source: [BookOpen, '读取'],
  edit_slide_regions: [PencilLine, '修改'], erase_slide_regions: [PencilLine, '清除'],
  replace_slide_text: [PencilLine, '替换'], repair_slide_citations: [PencilLine, '清理'],
  review_saved_slide: [ClipboardCheck, '复核'], review_image: [ClipboardCheck, '检查'],
  validate_slide: [ClipboardCheck, '检查'], review_deck: [ClipboardCheck, '检查'],
  search_project_sources: [Search, '检索'], search_web: [Search, '搜索'],
  generate_image: [Image, '生成'], generate_slide_image: [Image, '生成'],
  generate_outline: [Layers, '生成'], validate_outline: [ClipboardCheck, '检查'],
}

export function AgentEventRows({ projectId, run, enabled }: { projectId: string; run: AgentRun; enabled: boolean }) {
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
  const [ToolIcon, action] = toolActions[entry.name ?? ''] ?? [Wrench, '执行']
  const status = entry.status === 'running' ? `正在${action}` : entry.status === 'failed' ? '未通过' : entry.status === 'interrupted' ? '已中断' : `已${action}`
  const target = entry.label.startsWith(action) ? entry.label.slice(action.length) : entry.label
  return <details className="activity-tool group/tool">
    <summary className="activity-line cursor-pointer list-none text-ink-muted hover:text-ink">
      {entry.status === 'running' ? <Loader2 aria-label="执行中" className="size-3.5 shrink-0 animate-spin" />
        : entry.status === 'failed' ? <CircleAlert aria-label="调用未通过" className="size-3.5 shrink-0 text-negative" />
          : <ToolIcon aria-hidden="true" className="size-3.5 shrink-0" />}
      <span className="activity-type activity-type-tool">工具</span>
      <span className={cn('activity-action', entry.status === 'failed' && 'text-negative')}>{status}</span>
      <span className="activity-row-content">
        {target !== entry.name && <span className="break-words text-ink-muted/80">{target}</span>}
        <code className="activity-executor-name">{entry.name}</code>
      </span>
      <ChevronDown aria-hidden="true" className="activity-row-chevron transition-transform group-open/tool:rotate-180" />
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
      {active ? <Loader2 aria-label={statusLabels[status] ?? status} className="size-3.5 shrink-0 animate-spin" />
        : <Bot aria-hidden="true" className="size-3.5 shrink-0 text-teal-700/80" />}
      <span className="activity-type activity-type-agent">智能体</span>
      <span className={cn('activity-action', ['failed', 'waiting_user', 'budget_exhausted'].includes(status) && 'text-negative')}>{statusLabels[status] ?? status}</span>
      <span className="activity-row-content">
        <span className="break-words">{roleLabels[child.agent_role ?? ''] ?? child.agent_role ?? child.skill_name}
          {child.input.page_position ? <span className="ml-1.5 text-ink-muted/75">第 {child.input.page_position} 页</span> : null}
        </span>
        <code className="activity-executor-name">{child.agent_role ?? child.skill_name}{child.stage ? ` · ${child.stage}` : ''}</code>
      </span>
      <ChevronDown aria-hidden="true" className="activity-row-chevron transition-transform group-open/agent:rotate-180" />
    </summary>
    <div className="activity-detail">
      <p className="mb-1">{stageLabels[child.stage ?? ''] ?? child.stage}{child.input.page_title ? ` · ${child.input.page_title}` : ''}</p>
      {child.error && <p className="mb-2 whitespace-pre-wrap break-words text-negative">{child.error}</p>}
      {open && <AgentEventRows key={child.id} projectId={projectId} run={child} enabled={open} />}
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
      <span className="min-w-0 truncate">{active ? run.status === 'waiting_user' ? '等待确认' : '正在思考与执行' : '思考与执行'}{total ? ` · ${total} 项任务` : ''}</span>
      {!active && <span className="activity-inline-status text-ink-muted/75">{run.status === 'completed' ? duration : `${statusLabels[run.status] ?? '已结束'}${duration ? ` · ${duration}` : ''}`}</span>}
      <ChevronDown aria-hidden="true" className="activity-row-chevron transition-transform group-open/activity:rotate-180" />
    </summary>
    {open && <div className="activity-body">
      <div className="activity-line text-ink-muted">
        <Layers aria-hidden="true" className="size-3.5 shrink-0 text-violet-600/80" />
        <span className="activity-type activity-type-skill">Skill</span>
        <span className="activity-action">{run.status === 'queued' ? '等待调用' : '已调用'}</span>
        <code className="min-w-0 truncate text-xs">{run.skill_name}</code>
      </div>
      <AgentEventRows key={run.id} projectId={projectId} run={run} enabled={open} />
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
