import { Link, useNavigate } from 'react-router'
import { ConversationTurn } from '@/components/ConversationTurn'
import { ProjectPlanningHistory } from '@/features/agents/ProjectPlanningHistory'
import { AgentActivity } from '@/features/agents/AgentActivity'
import { ActiveTaskStopButton } from '@/features/agents/ForceStopButton'
import { useAgentRuns } from '@/features/agents/api'
import { useProject } from '@/features/projects/api'
import { useOutline } from '@/features/outline/api'
import { OutlineExecutionActivity } from '@/features/outline/OutlineExecutionActivity'
import { useDeck } from '@/features/deck/api'
import { useDeckProgress } from '@/features/deck/useDeckProgress'
import { PptxPreviewActivity } from '@/features/deck/PptxPreview'
import { errorMessage } from '@/lib/errors'

/** Read the existing execution history, rather than presenting only the latest run. */
export function ProjectExecutionHistory({ projectId }: { projectId: string }) {
  const navigate = useNavigate()
  const project = useProject(projectId)
  const outline = useOutline(projectId)
  const runs = useAgentRuns(projectId)
  const currentOutline = !!outline.data && outline.data.status !== 'confirmed'
  return <div className="space-y-5">
    <ProjectPlanningHistory projectId={projectId} currentJobId={currentOutline ? outline.data?.job_id : undefined} />
    {currentOutline && project.data && <OutlineExecutionActivity project={project.data} onContinue={() => navigate(`/projects/${projectId}`)} />}
    {runs.data?.filter((run) => !run.input.workflow_phase && run.skill_name !== 'outline-planning')
      .toSorted((a, b) => a.created_at.localeCompare(b.created_at)).map((run) => <article key={run.id} data-conversation-entry={`run:${run.id}`} className="space-y-2">
        {run.instruction && <p className="text-sm font-medium">{run.instruction}</p>}
        <ConversationTurn status={run.status} progress={run.progress} activity={<AgentActivity projectId={projectId} run={run} />}>
          {(run.error || run.result?.message) && <p className={run.error ? 'text-sm text-negative' : 'text-sm text-ink-soft'}>{run.error || String(run.result?.message)}</p>}
        </ConversationTurn>
      </article>)}
    {project.data?.generation_method === 'native' && outline.data?.status === 'confirmed' && <NativeDeckRecord projectId={projectId} />}
    {runs.error && <p role="alert" className="text-sm text-negative">{errorMessage(runs.error)}</p>}
    <ActiveTaskStopButton projectId={projectId} />
    <Link to={`/projects/${projectId}`} className="inline-block text-sm text-accent">打开演示文稿继续编辑</Link>
  </div>
}

function NativeDeckRecord({ projectId }: { projectId: string }) {
  const query = useDeck(projectId)
  const deck = query.data
  const running = deck?.status === 'generating'
  const progress = useDeckProgress(projectId, running)
  const ready = progress.event?.ready ?? deck?.ready ?? 0
  const total = progress.event?.total ?? deck?.total ?? 0
  return <><ConversationTurn status={running ? 'running' : deck?.status === 'ready' ? 'completed' : deck?.status ?? 'waiting_user'} progress={`正在生成演示页面，已完成 ${ready} / ${total} 页。`}>
    {!running && deck && <p className="text-sm text-ink-soft">演示页面已完成 {ready} / {total} 页。</p>}
    {running && <ActiveTaskStopButton projectId={projectId} active />}
    {query.error && <p role="alert" className="text-sm text-negative">{errorMessage(query.error)}</p>}
  </ConversationTurn><PptxPreviewActivity projectId={projectId} deck={deck} /></>
}
