import { ConversationTurn } from '@/components/ConversationTurn'
import { ActivityDisclosure } from '@/features/agents/ExecutionActivity'
import { ActiveTaskStopButton } from '@/features/agents/ForceStopButton'
import { useExecutionDisclosure } from '@/features/agents/useExecutionDisclosure'
import { useActivityClock } from '@/features/agents/useActivityClock'
import { formatActivityDuration } from '@/features/agents/activity'
import { outlineErrorMessage } from './errors'
import { useAgentRuns } from '@/features/agents/api'
import type { ProjectDetail } from '@/features/projects/types'
import { useCancelOutline, useGenerateOutline, useOutline } from './api'
import { latestOutlineExecution, outlineAgentRun } from './execution'
import { OutlineExecutionView } from './OutlineExecutionView'
import { useOutlineProgress } from './useOutlineProgress'
import { errorMessage } from '@/lib/errors'

export function OutlineExecutionActivity({ project, onContinue }: { project: ProjectDetail; onContinue: () => void }) {
  const query = useOutline(project.id)
  const outline = query.data ?? null
  const generate = useGenerateOutline(project.id)
  const cancel = useCancelOutline(project.id)
  const progress = useOutlineProgress(project.id, outline?.status === 'generating', outline?.job_id)
  const execution = latestOutlineExecution(outline?.job_id, outline?.execution ?? null, progress.event?.execution)
  const runs = useAgentRuns(project.id)
  const run = outlineAgentRun(outline?.job_id, runs.data ?? [])
  const status = execution?.status ?? outline?.status
  const active = status === 'generating'
  const { open, onOpenChange } = useExecutionDisclosure(`outline:${project.id}:${outline?.job_id ?? outline?.id ?? 'new'}:${execution?.attempt ?? 0}`)
  const now = useActivityClock(active)
  const duration = execution ? formatActivityDuration(Math.max(0, Math.floor(((execution.finished_at ? Date.parse(execution.finished_at) : active ? now : Date.parse(execution.updated_at)) - Date.parse(execution.started_at)) / 1000))) : ''
  const state = active ? 'running' : ['draft', 'confirmed'].includes(status ?? '') ? 'completed' : status ?? 'waiting_user'
  return <article data-conversation-entry={`outline:${outline?.job_id ?? project.id}`}>
    <ConversationTurn status={state} progress={run?.progress || (execution?.retry_at ? '正在等待自动重试大纲生成。' : '正在整理逐页详细大纲。')}
      activity={<ActivityDisclosure status={state} active={active} open={open} onOpenChange={onOpenChange} duration={duration}>
        <OutlineExecutionView key={outline?.job_id ?? outline?.id ?? 'new'}
          project={project} outline={outline} execution={execution} run={run}
          connectionError={progress.connectionError} queryError={query.error}
          refreshing={query.isFetching} onRefresh={() => void query.refetch()}
          onRetry={() => { cancel.reset(); generate.mutate() }} retryPending={generate.isPending}
          requestError={cancel.error ?? generate.error}
          onCancel={() => { generate.reset(); cancel.mutate() }} cancelPending={cancel.isPending}
          onContinue={onContinue} />
      </ActivityDisclosure>}>
      {status === 'failed' && <p role="alert" className="text-sm text-negative">{execution?.failure?.message ?? outlineErrorMessage(outline?.error_code, outline?.error ?? undefined)}</p>}
      {status === 'cancelled' && <p className="text-sm text-ink-muted">本次大纲生成已取消，材料和已有结果已保留。</p>}
      {(query.error || cancel.error || generate.error) && <p role="alert" className="text-sm text-negative">{errorMessage(query.error ?? cancel.error ?? generate.error)}</p>}
      {progress.connectionError && <p role="status" className="text-xs text-warning">进度连接中断，正在重新连接；可展开执行记录刷新状态。</p>}
      {['failed', 'cancelled'].includes(status ?? '') && <button type="button" disabled={generate.isPending} onClick={() => generate.mutate()} className="mt-2 text-sm text-accent">重新生成大纲</button>}
      {active && <ActiveTaskStopButton projectId={project.id} active />}
    </ConversationTurn>
  </article>
}
