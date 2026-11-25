import { CircleStop, Loader2 } from 'lucide-react'
import { useMutation, useQueryClient } from '@tanstack/react-query'
import { errorMessage } from '@/lib/errors'
import { forceStopProjectTasks, runIsActive, useAgentRuns } from './api'

export function ActiveTaskStopButton({ projectId, active = false }: { projectId: string; active?: boolean }) {
  const runs = useAgentRuns(projectId)
  return active || runs.data?.some(runIsActive) ? <ForceStopButton projectId={projectId} /> : null
}

export function ForceStopButton({ projectId }: { projectId: string }) {
  const cache = useQueryClient()
  const stop = useMutation({
    mutationFn: () => forceStopProjectTasks(projectId),
    onSuccess: () => cache.invalidateQueries({ queryKey: ['projects', projectId] }),
  })
  return <span className="inline-flex flex-wrap items-center gap-2" onClick={(event) => event.stopPropagation()}>
    <button type="button" aria-label="强制终止当前任务" disabled={stop.isPending}
      title="立即终止本项目的生成进程与子任务，阻止继续请求模型。第三方已接收请求的计费以其规则为准。"
      className="inline-flex shrink-0 items-center gap-1.5 rounded-md border border-negative/30 px-2.5 py-1.5 text-xs font-medium text-negative hover:bg-negative/10 disabled:opacity-50"
      onClick={(event) => { event.preventDefault(); stop.mutate() }}>
      {stop.isPending ? <Loader2 aria-hidden="true" className="size-3.5 animate-spin" /> : <CircleStop aria-hidden="true" className="size-3.5" />}
      {stop.isPending ? '正在强制终止…' : '强制终止'}
    </button>
    {stop.error && <span role="alert" className="text-xs text-negative">{errorMessage(stop.error)}</span>}
    {stop.isSuccess && <span role="status" className="text-xs text-ink-muted">生成进程已终止</span>}
  </span>
}
