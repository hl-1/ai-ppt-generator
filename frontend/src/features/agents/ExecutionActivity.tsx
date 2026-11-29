import { ChevronDown, ChevronRight, Clock3, Loader2, Package, Sparkles } from 'lucide-react'
import type { ReactNode } from 'react'
import { ActivityIdentity } from './ActivityIdentity'
import type { AgentRun } from './api'
import { activityEntries, roleLabels, skillExecutionStatus, skillLabels, statusLabel, type ActivityEntry, type ActivityEvent } from './activity'

export function ActivityDisclosure({ status, active, open, onOpenChange, duration = '', count = 0, failure, children }: {
  status: string; active: boolean; open: boolean; onOpenChange: (open: boolean) => void;
  duration?: string; count?: number; failure?: AgentRun['failure']; children: ReactNode;
}) {
  return <details className="agent-activity group/activity" open={open}>
    <summary className="activity-heading cursor-pointer list-none" onClick={(event) => { event.preventDefault(); onOpenChange(!open) }}>
      {active && status !== 'waiting_user' ? <Loader2 aria-hidden="true" className="size-3.5 shrink-0 animate-spin" /> : <Clock3 aria-hidden="true" className="size-3.5 shrink-0" />}
      <span className="min-w-0 break-words">{active ? `${status === 'waiting_user' ? '等待确认' : status === 'queued' ? '排队中' : '正在处理'}${duration ? ` · ${duration}` : ''}` : status === 'completed' ? duration ? `用时 ${duration}` : '执行记录' : `${statusLabel(status, failure)}${duration ? ` · ${duration}` : ''}`}{count ? ` · ${count} 项任务` : ''}</span>
      <ChevronRight aria-hidden="true" className="activity-row-chevron transition-transform group-open/activity:rotate-90" />
    </summary>
    {open && <div className="activity-body">{children}</div>}
  </details>
}

export function ActivityRows({ events, status, active, runId, role, loadedSkills = [], showSkill = false, loading, error, failure }: {
  events: ActivityEvent[]; status: string; active: boolean; runId: string;
  role?: string | null; loadedSkills?: string[]; showSkill?: boolean;
  loading?: boolean; error?: string; failure?: AgentRun['failure'];
}) {
  const entries = activityEntries(events, active, status)
  const skillStatus = error ? '状态未确认' : loading ? '正在读取记录' : skillExecutionStatus(events, status, runId, failure)
  const skills = Array.from(new Set([
    ...loadedSkills,
    ...events.filter((event) => event.type === 'skill_loaded' && (!event.child_run_id || event.child_run_id === runId))
      .flatMap((event) => event.skill ? [event.skill] : []),
  ]))
  return <>
    {role && <div className="activity-entity-row"><ActivityIdentity kind="agent" name={roleLabels[role] ?? role}
      identifier={role} status={statusLabel(status, failure)} /></div>}
    {showSkill && skills.map((name) => <div key={name} className="activity-entity-row"><ActivityIdentity kind="skill" name={skillLabels[name] ?? name}
      identifier={name} status={skillStatus} working={skillStatus === '执行中'} failed={['failed', 'budget_exhausted'].includes(status)} /></div>)}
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

