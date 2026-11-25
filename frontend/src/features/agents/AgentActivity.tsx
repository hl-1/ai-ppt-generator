import { ChevronDown, Layers, Loader2, Package, Sparkles } from 'lucide-react'
import { useEffect, useRef, useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { request } from '@/api/client'
import { errorMessage } from '@/lib/errors'
import { AgentRunDetails } from './AgentRunDetails'
import { ForceStopButton } from './ForceStopButton'
import { ActivityIdentity } from './ActivityIdentity'
import { agentRunsKey, runIsActive, type AgentRun } from './api'
import { activityEntries, roleLabels, runDuration, skillExecutionStatus, skillLabels, stageLabels, statusLabels, type ActivityEntry } from './activity'
import { useAgentEvents } from './useAgentEvents'

export function AgentEventRows({ projectId, run, enabled, showSkill = false, showAgent = false }: { projectId: string; run: AgentRun; enabled: boolean; showSkill?: boolean; showAgent?: boolean }) {
  const { events, error, loading } = useAgentEvents(projectId, run, enabled)
  const entries = activityEntries(events, runIsActive(run), run.status)
  const skillStatus = error ? '状态未确认' : loading ? '正在读取记录' : skillExecutionStatus(events, run.status, run.id)
  return <>
    {showAgent && run.agent_role && <div className="activity-entity-row"><ActivityIdentity kind="agent" name={roleLabels[run.agent_role] ?? run.agent_role}
      identifier={run.agent_role} status={statusLabels[run.status] ?? run.status} /></div>}
    {showSkill && <div className="activity-entity-row"><ActivityIdentity kind="skill" name={skillLabels[run.skill_name] ?? run.skill_name}
      identifier={run.skill_name} status={skillStatus} working={skillStatus === '执行中'} failed={skillStatus === '执行失败'} /></div>}
    {entries.map((entry, index) => <EventRow key={`${entry.id}-${index}`} entry={entry} />)}
    {loading && !showSkill && <p className="activity-line text-ink-muted">正在读取执行记录…</p>}
    {error && <p className="px-1 py-1 text-xs text-negative" role="alert">执行记录加载失败：{error}</p>}
  </>
}

function EventRow({ entry }: { entry: ActivityEntry }) {
  if (entry.kind === 'skill') return <div className="activity-line text-ink-muted">
    <Package aria-hidden="true" className="mt-0.5 size-3.5 shrink-0" />
    <span className="min-w-0 break-words">{entry.label}</span>
  </div>
  if (entry.kind === 'model') {
    const status = { running: '正在请求模型', completed: '模型已返回', failed: '模型请求失败', cancelled: '取消时模型未返回', interrupted: '模型结果未确认' }[entry.status]
    return <div className="activity-line text-ink-muted">
      {entry.status === 'running' ? <Loader2 aria-hidden="true" className="mt-0.5 size-3.5 shrink-0 animate-spin" /> : <Sparkles aria-hidden="true" className="mt-0.5 size-3.5 shrink-0" />}
      <span className="min-w-0 break-words">{status} · {entry.label.replace(/^正在/, '')}</span>
    </div>
  }
  if (entry.kind === 'thought') return <div className="activity-line text-ink-muted">
    <Sparkles aria-hidden="true" className="mt-0.5 size-3.5 shrink-0" />
    <span className="min-w-0 break-words">{entry.label}</span>
  </div>
  const status = entry.status === 'running' ? '执行中' : entry.status === 'failed' ? '未通过' : entry.status === 'cancelled' ? '已取消' : entry.status === 'interrupted' ? '结果未确认' : '已完成'
  return <details className="activity-tool group/tool">
    <summary className="activity-entity-row cursor-pointer list-none">
      <ActivityIdentity kind="tool" name={entry.label} identifier={entry.name} status={status}
        working={entry.status === 'running'} failed={entry.status === 'failed'} />
      <ChevronDown aria-hidden="true" className="activity-row-chevron activity-entity-chevron transition-transform group-open/tool:rotate-180" />
    </summary>
    <div className="activity-detail">
      <code className="break-all text-[11px]">{entry.name}</code>
      {entry.message && <p className="mt-1 whitespace-pre-wrap break-words">{['cancelled', 'interrupted'].includes(entry.status) && '开始时记录：'}{entry.message}</p>}
      {entry.status === 'interrupted' && <p className="mt-1">未收到本次调用的完成记录。</p>}
      {entry.status === 'cancelled' && <p className="mt-1">任务取消前已开始调用，未收到完成结果。</p>}
    </div>
  </details>
}

function AgentRow({ child, root, projectId }: { child: AgentRun; root: AgentRun; projectId: string }) {
  const [open, setOpen] = useState(false)
  const blocked = child.status === 'pending' && !runIsActive(root) && root.status !== 'completed'
  const status = blocked ? 'blocked' : child.status
  const active = runIsActive(child) && child.status !== 'waiting_user' && !blocked
  return <div><details open={open} onToggle={(event) => setOpen(event.currentTarget.open)} className="group/agent">
    <summary className="activity-entity-row cursor-pointer list-none">
      <ActivityIdentity kind={child.agent_role ? 'agent' : 'skill'}
        name={child.agent_role ? roleLabels[child.agent_role] ?? child.agent_role : skillLabels[child.skill_name] ?? child.skill_name}
        identifier={`${child.agent_role ?? child.skill_name} · ${stageLabels[child.stage ?? ''] ?? child.stage ?? ''}`}
        description={[child.stage ? stageLabels[child.stage] ?? child.stage : '', child.input.page_position ? `第 ${child.input.page_position} 页` : ''].filter(Boolean).join(' · ')}
        status={statusLabels[status] ?? status} working={active} failed={['failed', 'waiting_user', 'budget_exhausted'].includes(status)} />
      <ChevronDown aria-hidden="true" className="activity-row-chevron activity-entity-chevron transition-transform group-open/agent:rotate-180" />
    </summary>
    <div className="activity-detail">
      <p className="mb-1">{stageLabels[child.stage ?? ''] ?? child.stage}{child.input.page_title ? ` · ${child.input.page_title}` : ''}</p>
      {child.error && <p className="mb-2 whitespace-pre-wrap break-words text-negative">{child.error}</p>}
      {open && <AgentEventRows key={child.id} projectId={projectId} run={child} enabled={open} showSkill />}
    </div>
  </details>
    <div className="activity-line pl-5 text-ink-muted">
      <Package aria-hidden="true" className="mt-0.5 size-3 shrink-0" />
      <span className="min-w-0 break-words">Skill · {child.loaded_skills?.join('、') || child.skill_name} · {child.loaded_skills?.length ? '已加载' : ['pending', 'queued'].includes(child.status) ? '等待加载' : '未记录加载'}</span>
    </div>
  </div>
}

export function AgentActivity({ projectId, run, defaultOpen = false, showStop = true }: { projectId: string; run: AgentRun; defaultOpen?: boolean; showStop?: boolean }) {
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
      {active && showStop && <ForceStopButton projectId={projectId} />}
      <ChevronDown aria-hidden="true" className="activity-row-chevron transition-transform group-open/activity:rotate-180" />
    </summary>
    {open && <div className="activity-body">
      {(run.attempt ?? 1) > 1 && <p className="activity-line text-ink-muted">已接续原任务 · 第 {run.attempt} 次执行 · 已保留完成阶段与累计用量</p>}
      {run.execution_mode === 'multi' && <div className="activity-entity-row"><ActivityIdentity kind="skill"
        name={skillLabels[run.skill_name] ?? run.skill_name} identifier={run.skill_name} status="流程技能" /></div>}
      {run.execution_mode === 'multi' && <p className="activity-line text-ink-muted">总体进度 · {statusLabels[run.status] ?? run.status}</p>}
      <AgentEventRows key={run.id} projectId={projectId} run={run} enabled={open}
        showSkill={run.execution_mode !== 'multi'} showAgent={run.execution_mode !== 'multi'} />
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
