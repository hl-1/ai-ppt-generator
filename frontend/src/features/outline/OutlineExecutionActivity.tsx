import { useAgentRuns } from '@/features/agents/api'
import type { ProjectDetail } from '@/features/projects/types'
import { useCancelOutline, useGenerateOutline, useOutline } from './api'
import { latestOutlineExecution, outlineAgentRun } from './execution'
import { OutlineExecutionView } from './OutlineExecutionView'
import { useOutlineProgress } from './useOutlineProgress'

export function OutlineExecutionActivity({ project, onContinue }: { project: ProjectDetail; onContinue: () => void }) {
  const query = useOutline(project.id)
  const outline = query.data ?? null
  const generate = useGenerateOutline(project.id)
  const cancel = useCancelOutline(project.id)
  const progress = useOutlineProgress(project.id, outline?.status === 'generating', outline?.job_id)
  const execution = latestOutlineExecution(outline?.job_id, outline?.execution ?? null, progress.event?.execution)
  const runs = useAgentRuns(project.id)
  const run = outlineAgentRun(outline?.job_id, runs.data ?? [])

  return <OutlineExecutionView key={outline?.job_id ?? outline?.id ?? 'new'}
    project={project} outline={outline} execution={execution} run={run}
    connectionError={progress.connectionError} queryError={query.error}
    refreshing={query.isFetching} onRefresh={() => void query.refetch()}
    onRetry={() => { cancel.reset(); generate.mutate() }} retryPending={generate.isPending}
    requestError={cancel.error ?? generate.error}
    onCancel={() => { generate.reset(); cancel.mutate() }} cancelPending={cancel.isPending}
    onContinue={onContinue} />
}
