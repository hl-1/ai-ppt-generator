import { useRef, useState } from 'react'
import { Loader2 } from 'lucide-react'
import { Link, useParams } from 'react-router'
import { ApiError } from '@/api/client'
import { WorkspaceLayout } from '@/components/WorkspaceLayout'
import { OutlineConversation } from '@/components/ProjectConversation'
import { EditorWorkspace } from '@/features/deck/EditorWorkspace'
import { useOutline } from '@/features/outline/api'
import { OutlineWorkspace } from '@/features/outline/OutlineWorkspace'
import { OutlineExecutionActivity } from '@/features/outline/OutlineExecutionActivity'
import { ProposalConversation } from '@/features/outline/ProposalConversation'
import { INITIAL_REVIEW_STATUS, type OutlineReviewHandle } from '@/features/outline/review'
import { useProject } from '@/features/projects/api'
import { ImageDeckWorkspace } from '@/features/image-decks/ImageDeckWorkspace'
import { SkillSessionConversation } from '@/features/agents/SkillSessionConversation'
import { skillSession } from '@/features/agents/skillCommands'
import { ActiveTaskStopButton } from '@/features/agents/ForceStopButton'
import { WorkbenchHeader } from '@/components/WorkbenchHeader'

/**
 * 先讨论制作方案，再确认详细大纲，最后进入编辑工作台。
 * 阶段以大纲状态为准而不是项目状态：页面开始生成后项目状态会变，
 * 但用户该待的地方始终是编辑工作台。
 */
export default function ProjectDetailPage() {
  const { projectId = '' } = useParams()
  const reviewRef = useRef<OutlineReviewHandle>(null)
  const proposalRef = useRef<HTMLDivElement>(null)
  const [reviewStatus, setReviewStatus] = useState(INITIAL_REVIEW_STATUS)
  const project = useProject(projectId)
  const automatic = !!project.data && skillSession(project.data)?.delivery?.status === 'generating'
  const outline = useOutline(projectId, automatic)

  if (project.isPending || outline.isPending) {
    return (
      <div className="grid h-full place-items-center">
        <Loader2 className="size-5 animate-spin text-ink-muted" />
      </div>
    )
  }

  if (project.isError || !project.data) {
    const unavailable = project.error instanceof ApiError && [403, 404].includes(project.error.status)
    return (
      <div className="grid h-full place-items-center px-6">
        <div className="rounded-3xl border border-line bg-surface px-8 py-10 text-center shadow-card">
          <p className="text-sm text-ink-soft">{unavailable
            ? '这个 PPT 不存在，或你没有访问权限。'
            : '暂时无法读取 PPT，请稍后重试。'}</p>
          {!unavailable && <button type="button" onClick={() => void project.refetch()}
            className="mt-4 block w-full text-sm text-accent">重新读取</button>}
          <Link
            to="/projects"
            className="mt-4 inline-block text-sm font-medium text-accent underline-offset-2 hover:underline"
          >
            返回我的 PPT
          </Link>
        </div>
      </div>
    )
  }

  if (outline.isError && outline.data === undefined) {
    return (
      <div className="grid h-full place-items-center">
        <button
          type="button"
          onClick={() => void outline.refetch()}
          className="text-sm text-accent"
        >
          大纲读取失败，点击重试
        </button>
      </div>
    )
  }

  const session = skillSession(project.data)
  if (session && session.phase !== 'started') {
    return <SkillSessionConversation key={projectId} project={project.data} />
  }
  if (!outline.data && project.data.page_count_mode === 'auto') {
    return <ProposalConversation key={projectId} project={project.data} />
  }

  return outline.data?.status === 'confirmed' ? (
    project.data.generation_method !== 'native' ? (
      <ImageDeckWorkspace key={projectId} project={project.data} />
    ) : (
      <EditorWorkspace key={projectId} project={project.data} />
    )
  ) : (
    <WorkspaceLayout
      key={projectId}
      panelActions={
        <>
          <OutlineExecutionActivity project={project.data} onContinue={() => proposalRef.current?.scrollIntoView({ behavior: 'smooth', block: 'start' })} />
          <ActiveTaskStopButton projectId={projectId} active={outline.data?.status === 'generating'} />
        </>
      }
      chat={
        <OutlineConversation
          project={project.data}
          outline={outline.data}
          reviewStatus={reviewStatus}
          proposalRef={proposalRef}
          onConfirm={async () => {
            if (!reviewRef.current) throw new Error('方案尚未就绪，请稍后再确认')
            await reviewRef.current.confirm()
          }}
          onRegenerate={async () => {
            if (!reviewRef.current) throw new Error('方案尚未就绪，请稍后重试')
            await reviewRef.current.regenerate()
          }}
        />
      }
    >
      {outline.data?.status === 'draft' && !automatic ? <OutlineWorkspace
        project={project.data}
        reviewRef={reviewRef}
        onReviewStatusChange={setReviewStatus}
      /> : <>
        <WorkbenchHeader title={project.data.title} />
        <div className="grid flex-1 place-items-center text-sm text-ink-muted">
          {outline.data?.status === 'generating' ? '正在整理大纲，完成后在这里预览' : '大纲预览会显示在这里'}
        </div>
      </>}
    </WorkspaceLayout>
  )
}
