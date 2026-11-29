import { AssistantMessage } from '@/components/WorkspaceLayout'
import { ConversationTurn } from '@/components/ConversationTurn'
import { errorMessage } from '@/lib/errors'
import { AgentActivity } from './AgentActivity'
import { useAgentRuns } from './api'
import { planningHistory, planningRequest, planningSnapshot } from './planningHistory'

export function ProjectPlanningHistory({ projectId, currentJobId }: { projectId: string; currentJobId?: string | null }) {
  const runs = useAgentRuns(projectId)
  return <>
    {planningHistory(runs.data ?? [], currentJobId).map((run) => {
      const snapshot = planningSnapshot(run)
      return <article key={run.id} data-conversation-entry={`run:${run.id}`} className="space-y-3">
        <div className="flex justify-end"><p className="max-w-[94%] whitespace-pre-wrap break-words rounded-xl rounded-br-sm bg-surface-soft px-3.5 py-2.5 text-sm leading-6">{planningRequest(run)}</p></div>
        <ConversationTurn status={run.status} progress={run.progress} activity={<AgentActivity projectId={projectId} run={run} />}>
        {snapshot ? <AssistantMessage>
          <p className="font-medium">{run.input.workflow_phase === 'outline_proposal' ? '制作方案' : '详细大纲'} · {snapshot.pages.length} 页</p>
          {snapshot.reason && <p className="mt-2 whitespace-pre-wrap break-words">{snapshot.reason}</p>}
          {snapshot.approach && <p className="mt-2 whitespace-pre-wrap break-words">{snapshot.approach}</p>}
          <details className="mt-3 rounded-lg border border-line">
            <summary className="cursor-pointer px-3 py-2 text-sm">查看本次完整方案</summary>
            <ol className="space-y-3 border-t border-line p-3">
              {snapshot.pages.map((page, index) => <li key={index} className="text-sm leading-6">
                <p className="font-medium">{index + 1}. {page.title}</p>
                {(page.purpose || page.objective) && <p>{page.purpose || page.objective}</p>}
                {!!page.key_points?.length && <ul className="list-disc pl-5">{page.key_points.map((point, i) => <li key={i}>{point}</li>)}</ul>}
              </li>)}
            </ol>
          </details>
        </AssistantMessage> : run.error ? <p className="whitespace-pre-wrap break-words text-sm text-negative">{run.error}</p>
          : run.status === 'cancelled' ? <p className="text-sm text-ink-muted">本次任务已取消，材料和已有结果保留。</p> : null}
        </ConversationTurn>
      </article>
    })}
    {runs.error && <p role="alert" className="text-sm text-negative">历史记录读取失败：{errorMessage(runs.error)}</p>}
  </>
}
