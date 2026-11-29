import { useExecutionDisclosure } from '@/features/agents/useExecutionDisclosure'
import { ActivityDisclosure, ActivityRows } from '@/features/agents/ExecutionActivity'
import { formatActivityDuration, statusLabel, type ActivityEvent } from '@/features/agents/activity'
import { activeDocumentRun, type DocumentRun } from './api'
import { useActivityClock } from '@/features/agents/useActivityClock'

export function DocumentRunActivity({ run }: { run: DocumentRun }) {
  const active = activeDocumentRun(run)
  const now = useActivityClock(active)
  const { open, onOpenChange } = useExecutionDisclosure(`document:${run.id}`)
  // Historical document events were saved in order without sequence numbers.
  const events: ActivityEvent[] = run.events.map((event, index) => ({ ...event, seq: event.seq ?? index + 1 }))
  const role = run.result.agent ?? run.events.find((event) => event.type === 'agent_selected')?.agent
  const finishedAt = run.result.execution_finished_at ?? run.updated_at
  const duration = finishedAt
    ? formatActivityDuration(Math.max(0, Math.floor(((active ? now : Date.parse(finishedAt)) - Date.parse(run.created_at)) / 1000)))
    : ''
  const failure = run.result.code ? { code: run.result.code } : undefined

  return <ActivityDisclosure status={run.status} active={active || run.status === 'waiting_user'} open={open} onOpenChange={onOpenChange}
    duration={duration} failure={failure}>
    <ActivityRows events={events} status={run.status} active={active} runId={run.id}
      role={role} loadedSkills={run.result.skill ? [run.result.skill] : []} showSkill failure={failure} />
    {events.every((event) => ['queued', 'started', 'running'].includes(event.type)) && <p role="status" className="activity-line text-ink-muted">
      {active ? statusLabel(run.status) : '暂无详细执行记录'}
    </p>}
  </ActivityDisclosure>
}
