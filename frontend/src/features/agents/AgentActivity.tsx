import { ChevronDown, Loader2, Package } from 'lucide-react'
import { useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { request } from '@/api/client'
import { errorMessage } from '@/lib/errors'
import { AgentRunDetails } from './AgentRunDetails'
import { ActivityIdentity } from './ActivityIdentity'
import { ActivityDisclosure, ActivityRows } from './ExecutionActivity'
import { agentRunsKey, runIsActive, type AgentRun } from './api'
import { executionStarted, formatActivityDuration, roleLabels, runElapsedSeconds, skillLabels, stageLabels, statusLabel } from './activity'
import { useActivityClock } from './useActivityClock'
import { useAgentEvents } from './useAgentEvents'
import { useExecutionDisclosure } from './useExecutionDisclosure'

export function AgentEventRows({ projectId, run, enabled, showSkill = false, showAgent = false }: { projectId: string; run: AgentRun; enabled: boolean; showSkill?: boolean; showAgent?: boolean }) {
  const { events, error, loading } = useAgentEvents(projectId, run, enabled)
  return <ActivityRows events={events} status={run.status} active={runIsActive(run)} runId={run.id}
    role={showAgent ? run.agent_role : undefined} loadedSkills={run.loaded_skills}
    showSkill={showSkill} loading={loading} error={error} failure={run.failure} />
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
        status={statusLabel(status, child.failure)} working={active} failed={['failed', 'waiting_user', 'budget_exhausted'].includes(status)} />
      <ChevronDown aria-hidden="true" className="activity-row-chevron activity-entity-chevron transition-transform group-open/agent:rotate-180" />
    </summary>
    <div className="activity-detail">
      <p className="mb-1">{stageLabels[child.stage ?? ''] ?? child.stage}{child.input.page_title ? ` · ${child.input.page_title}` : ''}</p>
      {child.error && <p className="mb-2 whitespace-pre-wrap break-words text-negative">{child.error}</p>}
      {open && <AgentEventRows key={child.id} projectId={projectId} run={child} enabled={open} showSkill />}
    </div>
  </details>
    {!!child.loaded_skills?.length && <div className="activity-line pl-5 text-ink-muted">
      <Package aria-hidden="true" className="mt-0.5 size-3 shrink-0" />
      <span className="min-w-0 break-words">Skill · {child.loaded_skills.join('、')} · 已加载</span>
    </div>}
  </div>
}

export function AgentActivity({ projectId, run, defaultOpen = false }: { projectId: string; run: AgentRun; defaultOpen?: boolean }) {
  const active = runIsActive(run)
  const now = useActivityClock(active && run.status !== 'waiting_user')
  const { open, onOpenChange } = useExecutionDisclosure(`agent:${projectId}:${run.id}:${run.attempt ?? 1}`, defaultOpen)
  const children = useQuery({
    queryKey: [...agentRunsKey(projectId), run.id, 'activity-children', run.status],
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
  const executed = children.data?.filter(executionStarted)
  const total = executed?.length ?? 0
  const duration = formatActivityDuration(runElapsedSeconds(run, now))
  return <ActivityDisclosure status={run.status} active={active} open={open} onOpenChange={onOpenChange}
    duration={duration} count={total} failure={run.failure}>
      {(run.attempt ?? 1) > 1 && <p className="activity-line text-ink-muted">已接续原任务 · 第 {run.attempt} 次执行 · 已保留完成阶段与累计用量</p>}
      {run.execution_mode === 'multi' && <div className="activity-entity-row"><ActivityIdentity kind="skill"
        name={skillLabels[run.skill_name] ?? run.skill_name} identifier={run.skill_name} status="流程技能" /></div>}
      {run.execution_mode === 'multi' && <p className="activity-line text-ink-muted">总体进度 · {run.status === 'waiting_dependencies' ? '协作执行中' : statusLabel(run.status, run.failure)}</p>}
      <AgentEventRows key={run.id} projectId={projectId} run={run} enabled={open}
        showSkill={run.execution_mode !== 'multi'} showAgent={run.execution_mode !== 'multi'} />
      {children.isPending && run.execution_mode === 'multi' && <p className="activity-line text-ink-muted">正在读取协作记录…</p>}
      {children.error && <p role="alert" className="activity-line text-negative">{errorMessage(children.error)}</p>}
      {executed?.map((child) => <AgentRow key={child.id} child={child} root={run} projectId={projectId} />)}
      {active && <p role="status" className="activity-line text-ink-muted">
        {run.status !== 'waiting_user' && <Loader2 aria-hidden="true" className="mt-0.5 size-3.5 shrink-0 animate-spin" />}
        <span className="min-w-0 break-words">{run.cancel_requested ? '正在停止任务…' : run.status === 'waiting_user' ? '任务已暂停，请确认后继续。' : run.progress || '正在准备执行…'}</span>
      </p>}
      {run.execution_mode === 'multi' && <AgentRunDetails projectId={projectId} run={run} compact />}
  </ActivityDisclosure>
}
