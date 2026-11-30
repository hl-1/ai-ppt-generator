import { projectTitle } from '@/features/projects/title'
import { ArrowRight, Check, FileText, Monitor } from 'lucide-react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { type Ref, useEffect, useRef, useState } from 'react'
import { request } from '@/api/client'
import { AssistantMessage, ConversationHeader } from '@/components/WorkspaceLayout'
import { ConversationConfirmation } from '@/components/ConversationConfirmation'
import type { OutlineReviewStatus } from '@/features/outline/review'
import type { Outline } from '@/features/outline/types'
import type { ProjectDetail } from '@/features/projects/types'
import { errorMessage } from '@/lib/errors'
import { sourceMessageText } from '@/features/projects/sourceMessages'
import { SkillTranscript } from '@/features/agents/SkillSessionConversation'
import { ConversationComposer } from '@/components/ConversationComposer'
import { skillSession } from '@/features/agents/skillCommands'
import { ProjectPlanningHistory } from '@/features/agents/ProjectPlanningHistory'
import { ConversationLog } from '@/components/ConversationLog'
import { OutlineExecutionActivity } from '@/features/outline/OutlineExecutionActivity'

export function ProjectBrief({
  project,
  outline,
  ready = false,
  showAssistant = true,
  planning = false,
  currentJobId,
}: {
  project: ProjectDetail
  outline?: Outline | null
  ready?: boolean
  showAssistant?: boolean
  planning?: boolean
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
          ? '大纲生成遇到了问题，可以在对话中的执行记录查看原因并重试。'
          : outline.status === 'cancelled'
            ? '本次生成已取消，输入材料仍然保留。可以在对话中重新生成。'
            : outline.status === 'confirmed'
              ? '大纲已确认。生成进度会在对话中更新，右侧展示页面。'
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
      {project.sources.filter((source) => source.kind !== 'knowledge' && (!skillSession(project) || source.kind === 'document')).map((source) => {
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
  proposalRef,
  onConfirm,
  onRegenerate,
}: {
  project: ProjectDetail
  outline: Outline | null | undefined
  reviewStatus: OutlineReviewStatus
  proposalRef: Ref<HTMLDivElement>
  onConfirm: () => Promise<void>
  onRegenerate: () => Promise<void>
}) {
  const [draft, setDraft] = useState('')
  const [confirming, setConfirming] = useState(false)
  const [confirmError, setConfirmError] = useState<string | null>(null)
  const confirmingRef = useRef(false)
  const composerRef = useRef<HTMLTextAreaElement>(null)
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
  const runDecision = async (action: () => Promise<void>) => {
    if (!proposalReady || confirmBlockedReason || confirmingRef.current) return
    confirmingRef.current = true
    setConfirming(true)
    setConfirmError(null)
    try {
      await action()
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
        showStatus={false}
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
        <ProjectBrief project={project} outline={outline} showAssistant={false} planning={busy}
          currentJobId={outline?.job_id} />
        <OutlineExecutionActivity project={project} onContinue={() => document.getElementById('current-outline-proposal')?.scrollIntoView({ behavior: 'smooth', block: 'start' })} />
        {proposalReady && (
          <div id="current-outline-proposal" ref={proposalRef} data-conversation-entry={outline.job_id?.startsWith('outline-agent-') ? `run:${outline.job_id.slice('outline-agent-'.length)}` : undefined}>
            <AssistantMessage>
              <p>已整理 {outline.pages.length} 页大纲。可以在预览里查看和修改，也可以在这里告诉我需要怎样调整。</p>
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
      {proposalReady && <ConversationConfirmation
        key={proposalKey}
        title="确认大纲"
        description={project.presentation?.sample_required ? '按当前大纲先生成一页代表样张？' : '按当前大纲开始生成演示文稿？'}
        busy={launching}
        notice={confirmBlockedReason}
        error={confirmError}
        choices={[
          {
            label: project.presentation?.sample_required ? '确认大纲并生成样张' : '确认大纲并生成 PPT',
            disabled: !!confirmBlockedReason,
            onSelect: () => void runDecision(onConfirm),
          },
          {
            label: '继续调整大纲',
            dismiss: true,
            onSelect: () => window.requestAnimationFrame(() => composerRef.current?.focus()),
          },
          {
            label: '按现有要求重新生成大纲',
            disabled: !!confirmBlockedReason,
            onSelect: () => void runDecision(onRegenerate),
          },
        ]}
      />}
      <ConversationComposer
        textareaRef={composerRef}
        ariaLabel="补充大纲要求"
        sendLabel="发送补充要求"
        maxLength={2000}
        value={draft}
        disabled={busy || launching}
        busy={update.isPending}
        canSend={!editorBusy && !!draft.trim()}
        onChange={setDraft}
        onSend={send}
        placeholder={proposalReady ? '告诉我如何调整，例如：改为 8 页，增加架构案例…' : '补充要求，例如：增加案例，精简行业背景…'}
        hint={launching
            ? '正在启动生成，请稍候'
            : busy
            ? '大纲生成中，完成后可继续补充要求'
            : editorBusy
              ? reviewStatus.blockedReason
              : '补充要求后会重新生成大纲，并保留输入材料'}
      />
    </>
  )
}
