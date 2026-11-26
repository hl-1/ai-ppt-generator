import { projectTitle } from '@/features/projects/title'
import { ArrowRight, ArrowUp, Check, ChevronDown, FileText, Loader2, Monitor } from 'lucide-react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { type ReactNode, useEffect, useRef, useState } from 'react'
import { request } from '@/api/client'
import { AssistantMessage, ConversationHeader } from '@/components/WorkspaceLayout'
import { Button } from '@/components/ui/Button'
import type { OutlineReviewStatus } from '@/features/outline/review'
import type { Outline } from '@/features/outline/types'
import type { ProjectDetail } from '@/features/projects/types'
import { errorMessage } from '@/lib/errors'
import { sourceMessageText } from '@/features/projects/sourceMessages'
import { OutlineExecutionActivity } from '@/features/outline/OutlineExecutionActivity'
import { SkillTranscript } from '@/features/agents/SkillSessionConversation'
import { skillSession } from '@/features/agents/skillCommands'
import { ProjectPlanningHistory } from '@/features/agents/ProjectPlanningHistory'
import { ConversationLog } from '@/components/ConversationLog'

export function ProjectBrief({
  project,
  outline,
  ready = false,
  showAssistant = true,
  planning = false,
  activity,
  currentJobId,
}: {
  project: ProjectDetail
  outline?: Outline | null
  ready?: boolean
  showAssistant?: boolean
  planning?: boolean
  activity?: ReactNode
  currentJobId?: string | null
}) {
  const instructions = useQuery({
    queryKey: ['projects', project.id, 'instructions'],
    queryFn: () => request<Array<{ id: string; content: string }>>(`/projects/${project.id}/instructions`),
  })
  const automatic = skillSession(project)?.delivery?.status === 'generating'
  const planningMessage = automatic ? '正在整理大纲，完成后自动制作全部页面。'
    : project.page_count_mode === 'auto'
    ? '收到，我正在展开逐页详细大纲。完成后会在这里请你确认，也可以提出调整要求。'
    : '收到，我正在梳理逐页方案。完成后会在这里请你确认。'
  const response = planning || outline?.status === 'generating'
    ? planningMessage
    : !outline
      ? '输入材料已保存，可以在这里开始生成大纲。'
      : ready
        ? '演示文稿已生成。你可以在右侧预览，或告诉我当前这一页需要怎样调整。'
        : outline.status === 'failed'
          ? '大纲生成遇到了问题，可以查看上方执行记录中的原因并重试。'
          : outline.status === 'cancelled'
            ? '本次生成已取消，输入材料仍然保留。你可以在这里重新生成。'
            : outline.status === 'confirmed'
              ? '大纲已确认。你可以在右侧查看生成进度和页面，完成后继续修改。'
              : '大纲已经整理好。可以调整标题、要点与顺序，确认后生成 PPT。'
  return (
    <div className="space-y-5">
      <p className="text-center text-[12px] text-ink-muted">
        {new Date(project.created_at).toLocaleString('zh-CN', {
          month: 'long',
          day: 'numeric',
          hour: '2-digit',
          minute: '2-digit',
        })}
      </p>
      {skillSession(project) && <SkillTranscript project={project} />}
      {project.sources.filter((source) => !skillSession(project) || source.kind === 'document').map((source) => {
        const message = sourceMessageText(source)
        return source.kind !== 'document' && !message ? null : (
        <div key={source.id} data-conversation-entry={`source:${source.id}`} className="flex justify-end">
          <div className="max-w-[94%] rounded-xl rounded-br-sm bg-surface-soft px-3.5 py-2.5 text-[15px] leading-6 text-ink">
            {source.kind === 'document' ? (
              <span className="flex items-center gap-2">
                <FileText className="size-4 shrink-0 text-accent" />
                {source.filename}
              </span>
            ) : (
              <div className="whitespace-pre-wrap break-words">
                {message.length <= 600 ? message : <details><summary className="cursor-pointer">{message.slice(0, 200)}… 查看完整材料</summary><span className="mt-2 block">{message}</span></details>}
              </div>
            )}
          </div>
        </div>
      )})}
      {instructions.data?.map((instruction) => (
        <div key={instruction.id} data-conversation-entry={`instruction:${instruction.id}`} className="flex justify-end">
          <div className="max-w-[94%] rounded-xl rounded-br-sm bg-surface-soft px-3.5 py-2.5 text-[15px] leading-6">
            <p className="mb-1 text-[12px] text-ink-muted">补充要求</p>
            <p className="whitespace-pre-wrap break-words">{instruction.content}</p>
          </div>
        </div>
      ))}
      <ProjectPlanningHistory projectId={project.id} currentJobId={currentJobId} />
      {activity}
      {showAssistant && (
        <AssistantMessage>
          <p>{response}</p>
          {!planning && outline && !['generating', 'failed', 'cancelled'].includes(outline.status) && outline.pages.length > 0 && (
            <div className="mt-3 overflow-hidden rounded-lg border border-line">
              {outline.pages.slice(0, 5).map((page, index) => (
                <button
                  type="button"
                  key={page.id ?? index}
                  onClick={() =>
                    document
                      .getElementById(`outline-page-${page.id}`)
                      ?.scrollIntoView({ behavior: 'smooth', block: 'center' })
                  }
                  disabled={ready}
                  className="flex w-full items-center gap-2 border-b border-line px-3 py-2 text-left text-sm last:border-b-0 enabled:hover:bg-surface-soft"
                >
                  <span className="text-[12px] text-ink-muted tabular-nums">
                    {String(index + 1).padStart(2, '0')}
                  </span>
                  <span className="min-w-0 flex-1 truncate">{page.title}</span>
                  {!ready && <ArrowRight className="size-3 text-ink-muted" />}
                </button>
              ))}
              {outline.pages.length > 5 && (
                <p className="px-3 py-1.5 text-[12px] text-ink-muted">
                  共 {outline.pages.length} 页，右侧查看完整大纲
                </p>
              )}
            </div>
          )}
          {ready && (
            <div className="mt-3 flex items-center gap-3 rounded-lg border border-line px-3 py-3">
              <span className="grid size-9 place-items-center rounded-lg bg-accent-soft text-accent">
                <Monitor className="size-4" />
              </span>
              <div className="min-w-0 flex-1">
                <p className="truncate text-sm font-medium text-ink">{projectTitle(project)}</p>
                <p className="mt-0.5 text-[12px] text-ink-muted">
                  {project.page_count} 页 · 16:9 · 可编辑 PPTX
                </p>
              </div>
              <Check className="size-3.5 text-positive" />
            </div>
          )}
        </AssistantMessage>
      )}
    </div>
  )
}

/** 补充要求独立存储；大纲仍由用户确认。 */
export function OutlineConversation({
  project,
  outline,
  reviewStatus,
  onConfirm,
}: {
  project: ProjectDetail
  outline: Outline | null | undefined
  reviewStatus: OutlineReviewStatus
  onConfirm: () => Promise<void>
}) {
  const [draft, setDraft] = useState('')
  const [confirming, setConfirming] = useState(false)
  const [confirmError, setConfirmError] = useState<string | null>(null)
  const confirmingRef = useRef(false)
  const composerRef = useRef<HTMLTextAreaElement>(null)
  const proposalRef = useRef<HTMLDivElement>(null)
  const [savedSource, setSavedSource] = useState<{
    instruction: string
    id: string
  } | null>(null)
  const queryClient = useQueryClient()
  const update = useMutation({
    mutationFn: async (instruction: string) => {
      if (savedSource?.instruction !== instruction) {
        const id = crypto.randomUUID()
        await request(`/projects/${project.id}/instructions`, {
          method: 'POST',
          body: JSON.stringify({ content: instruction, request_key: id }),
        })
        setSavedSource({ instruction, id })
      }
      await request(`/projects/${project.id}/outline/generate`, { method: 'POST' })
    },
    onSuccess: () => {
      setDraft('')
      setSavedSource(null)
    },
    onSettled: () => queryClient.invalidateQueries({ queryKey: ['projects'] }),
  })
  const automatic = skillSession(project)?.delivery?.status === 'generating'
  const busy = automatic || outline?.status === 'generating' || update.isPending
  const launching = confirming || reviewStatus.confirming
  const proposalReady = outline?.status === 'draft' && !busy
  const editorBusy = outline?.status === 'draft' && reviewStatus.busy
  const proposalKey = proposalReady ? outline.job_id ?? outline.id : null
  useEffect(() => {
    setConfirmError(null)
  }, [proposalKey])

  const send = () => {
    if (draft.trim() && !busy && !editorBusy && !launching) {
      setConfirmError(null)
      update.mutate(draft.trim())
    }
  }
  const confirmBlockedReason = draft.trim()
    ? '请先发送调整要求，或清空输入后确认当前方案'
    : savedSource
      ? '补充要求已保存，请先重试生成新方案'
      : reviewStatus.blockedReason
  const confirm = async () => {
    if (!proposalReady || confirmBlockedReason || confirmingRef.current) return
    confirmingRef.current = true
    setConfirming(true)
    setConfirmError(null)
    try {
      await onConfirm()
    } catch (error) {
      setConfirmError(errorMessage(error))
    } finally {
      confirmingRef.current = false
      setConfirming(false)
    }
  }
  return (
    <>
      <ConversationHeader
        title={projectTitle(project)}
        stage={1}
        busy={busy || launching}
        error={outline?.status === 'failed' || update.isError || !!confirmError}
        detail={
          launching
            ? '正在确认方案并启动生成…'
            : update.isPending
            ? '正在更新大纲要求…'
            : outline?.status === 'generating'
              ? project.page_count_mode === 'auto'
                ? '正在整理详细大纲…'
                : '正在整理逐页大纲…'
              : outline?.status === 'failed'
                ? '生成失败，可查看原因后重试'
                : outline?.status === 'cancelled'
                  ? '已取消，可重新生成'
                  : outline?.pages.length
                    ? `已整理 ${outline.pages.length} 页，等待确认`
                    : '等待生成大纲'
        }
      />
      <ConversationLog projectId={project.id}>
        <ProjectBrief project={project} outline={outline} showAssistant={!proposalReady && !outline?.execution} planning={busy}
          currentJobId={outline?.job_id}
          activity={<OutlineExecutionActivity project={project} onContinue={() => proposalRef.current?.scrollIntoView({ behavior: 'smooth', block: 'start' })} />} />
        {proposalReady && (
          <div ref={proposalRef} data-conversation-entry={outline?.job_id?.startsWith('outline-agent-') ? `run:${outline.job_id.slice('outline-agent-'.length)}` : undefined} className="mt-5">
            <AssistantMessage>
              <section aria-label="大纲方案确认" className="overflow-hidden rounded-xl border border-accent/25 bg-surface">
                <div className="p-4">
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <h2 className="text-base font-semibold text-ink">
                      {project.page_count_mode === 'auto' ? '建议制作' : '已规划'} {outline.pages.length} 页
                    </h2>
                    <span role="status" className="rounded-full bg-accent-soft px-2 py-0.5 text-xs font-medium text-accent">等待你确认</span>
                  </div>
                  {outline.blueprint?.page_count_reason && (
                    <p className="mt-2 text-sm leading-6">{outline.blueprint.page_count_reason}</p>
                  )}
                  <p className="mt-3 text-xs text-ink-muted">
                    {project.generation_method === 'native'
                      ? '16:9 · 可编辑 PPT'
                      : `${project.skill_style} · 图片式 PPT`}
                  </p>
                </div>
                <details className="group/plan border-y border-line">
                  <summary className="flex cursor-pointer list-none items-center justify-between gap-2 px-4 py-3 text-sm font-medium text-ink [&::-webkit-details-marker]:hidden">
                    查看逐页方案 · {outline.pages.length} 页
                    <ChevronDown className="size-3.5 shrink-0 text-ink-muted transition-transform group-open/plan:rotate-180" />
                  </summary>
                  {outline.blueprint?.core_message && (
                    <p className="mx-4 mb-3 border-l-2 border-accent/30 pl-3 text-sm leading-6 text-ink">{outline.blueprint.core_message}</p>
                  )}
                  <ol aria-label="逐页方案" className="max-h-80 overflow-y-auto overscroll-contain border-t border-line px-4">
                    {outline.pages.map((page, index) => (
                      <li key={page.id ?? index} className="border-b border-line last:border-b-0">
                        <details className="group">
                          <summary className="flex cursor-pointer list-none items-start gap-2 py-2.5 text-sm leading-6 [&::-webkit-details-marker]:hidden">
                            <span className="text-xs leading-6 text-ink-muted tabular-nums">{String(index + 1).padStart(2, '0')}</span>
                            <span className="min-w-0 flex-1 font-medium text-ink">{page.title}</span>
                            <ChevronDown className="mt-1 size-3.5 shrink-0 text-ink-muted transition-transform group-open:rotate-180" />
                          </summary>
                          <div className="pb-3 pl-6 text-sm leading-6">
                            <p>{page.objective}</p>
                            <ul className="mt-2 list-disc space-y-1 pl-4 text-ink-muted">
                              {page.key_points.map((point, pointIndex) => <li key={pointIndex}>{point}</li>)}
                            </ul>
                            {page.visual && <p className="mt-2 text-xs text-ink-muted">画面设计：{page.visual}</p>}
                          </div>
                        </details>
                      </li>
                    ))}
                  </ol>
                </details>
                <div className="space-y-2 p-4">
                  <Button className="w-full" disabled={!!confirmBlockedReason || launching} onClick={() => void confirm()}>
                    {launching ? <Loader2 className="size-4 animate-spin" /> : <Check className="size-4" />}
                    {launching ? '正在启动…' : project.generation_method === 'codex-ppt' ? '确认方案并生成样张' : '确认方案并生成 PPT'}
                  </Button>
                  <Button variant="ghost" className="w-full" disabled={reviewStatus.busy || launching} onClick={() => composerRef.current?.focus()}>
                    调整方案
                  </Button>
                  {confirmBlockedReason && !launching && <p role="status" className="text-xs leading-5 text-ink-muted">{confirmBlockedReason}</p>}
                  {confirmError && <p role="alert" className="text-sm leading-6 text-negative">{confirmError}</p>}
                </div>
              </section>
            </AssistantMessage>
          </div>
        )}
        {update.isError && (
          <p
            role="alert"
            className="mt-4 rounded-lg bg-negative/8 p-3 text-sm leading-6 text-negative"
          >
            {savedSource ? '补充要求已保存，启动生成失败。请重试。' : ''}
            {errorMessage(update.error)}
          </p>
        )}
      </ConversationLog>
      <div className="conversation-composer">
        <p className="mb-2 text-[12px] leading-5 text-ink-muted">
          {launching
            ? '正在启动生成，请稍候'
            : busy
            ? '大纲生成中，完成后可继续补充要求'
            : editorBusy
              ? reviewStatus.blockedReason
              : '补充要求后会重新生成大纲，并保留输入材料'}
        </p>
        <div className="composer-box">
          <textarea
            ref={composerRef}
            aria-label="补充大纲要求"
            rows={3}
            value={draft}
            maxLength={2000}
            disabled={busy || launching}
            onChange={(event) => setDraft(event.target.value)}
            onKeyDown={(event) => {
              if (event.key === 'Enter' && !event.shiftKey && !event.nativeEvent.isComposing) {
                event.preventDefault()
                send()
              }
            }}
            placeholder={proposalReady ? '告诉我如何调整，例如：改为 8 页，增加架构案例…' : '补充要求，例如：增加案例，精简行业背景…'}
            className="w-full resize-none bg-transparent text-base leading-7 placeholder:text-ink-muted focus:outline-none disabled:opacity-50"
          />
          <div className="mt-2 flex items-center justify-between">
            <span className="text-[12px] text-ink-muted">重新整理大纲</span>
            <button
              type="button"
              aria-label="发送补充要求"
              disabled={busy || editorBusy || launching || !draft.trim()}
              onClick={send}
              className="grid size-8 place-items-center rounded-full bg-ink text-white disabled:opacity-30"
            >
              {update.isPending ? (
                <Loader2 className="size-4 animate-spin" />
              ) : (
                <ArrowUp className="size-4" />
              )}
            </button>
          </div>
        </div>
      </div>
    </>
  )
}
