import { ArrowRight, ArrowUp, Check, FileText, Loader2, Monitor } from 'lucide-react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useState } from 'react'
import { request } from '@/api/client'
import { AssistantMessage, ConversationHeader } from '@/components/WorkspaceLayout'
import type { Outline } from '@/features/outline/types'
import type { ProjectDetail } from '@/features/projects/types'
import { errorMessage } from '@/lib/errors'
import { AgentTaskCenter } from '@/features/agents/AgentTaskCenter'

export function ProjectBrief({
  project,
  outline,
  ready = false,
}: {
  project: ProjectDetail
  outline?: Outline | null
  ready?: boolean
}) {
  const instructions = useQuery({
    queryKey: ['projects', project.id, 'instructions'],
    queryFn: () => request<Array<{ id: string; content: string }>>(`/projects/${project.id}/instructions`),
  })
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
      {project.sources.map((source) => (
        <div key={source.id} className="flex justify-end">
          <div className="max-w-[94%] rounded-xl rounded-br-sm bg-surface-soft px-3.5 py-2.5 text-[15px] leading-6 text-ink">
            {source.kind === 'document' ? (
              <span className="flex items-center gap-2">
                <FileText className="size-4 shrink-0 text-accent" />
                {source.filename}
              </span>
            ) : (
              <p className="whitespace-pre-wrap break-words">
                {source.sections
                  .map((section) => section.text)
                  .join('\n')
                  .slice(0, 600) || project.title}
                {source.char_count > 600 && <span className="text-ink-muted">…</span>}
              </p>
            )}
          </div>
        </div>
      ))}
      {instructions.data?.map((instruction) => (
        <div key={instruction.id} className="flex justify-end">
          <div className="max-w-[94%] rounded-xl rounded-br-sm bg-surface-soft px-3.5 py-2.5 text-[15px] leading-6">
            <p className="mb-1 text-[12px] text-ink-muted">补充要求</p>
            <p className="whitespace-pre-wrap break-words">{instruction.content}</p>
          </div>
        </div>
      ))}
      <AssistantMessage>
        <p>
          {!outline
            ? '输入材料已保存，可以在右侧开始生成大纲。'
            : ready
              ? '演示文稿已生成。你可以在右侧预览，或告诉我当前这一页需要怎样调整。'
              : outline?.status === 'generating'
                ? '收到，我正在梳理内容并生成大纲。你可以在右侧查看实际进度。'
                : outline?.status === 'failed'
                  ? '大纲生成遇到了问题，请查看右侧的原因并重试。'
                  : outline?.status === 'cancelled'
                    ? '本次生成已取消，输入材料仍然保留。你可以在右侧重新生成。'
                    : outline.status === 'confirmed'
                      ? '大纲已确认。你可以在右侧查看生成进度和页面，完成后继续修改。'
                      : project.page_count_mode === 'auto'
                        ? `建议制作 ${outline.pages.length} 页。右侧可查看推荐理由和逐页方案，也可以告诉我如何调整，确认后生成 PPT。`
                        : '大纲已经整理好。可以在右侧调整标题、要点与顺序，确认后生成 PPT。'}
        </p>
        {outline && outline.pages.length > 0 && (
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
              <p className="truncate text-sm font-medium text-ink">{project.title}</p>
              <p className="mt-0.5 text-[12px] text-ink-muted">
                {project.page_count} 页 · 16:9 · 可编辑 PPTX
              </p>
            </div>
            <Check className="size-3.5 text-positive" />
          </div>
        )}
      </AssistantMessage>
    </div>
  )
}

/** 补充要求独立存储；大纲仍由用户确认。 */
export function OutlineConversation({
  project,
  outline,
  editorBusy = false,
}: {
  project: ProjectDetail
  outline: Outline | null | undefined
  editorBusy?: boolean
}) {
  const [draft, setDraft] = useState('')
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
    onSettled: () => {
      void queryClient.invalidateQueries({ queryKey: ['projects'] })
    },
  })
  const busy = outline?.status === 'generating' || update.isPending
  const send = () => {
    if (draft.trim() && !busy && !editorBusy) update.mutate(draft.trim())
  }
  return (
    <>
      <ConversationHeader title={project.title} stage={1} />
      <div className="conversation-scroll">
        <ProjectBrief project={project} outline={outline} />
        <div className="mt-4"><AgentTaskCenter projectId={project.id} /></div>
        {update.isError && (
          <p
            role="alert"
            className="mt-4 rounded-lg bg-negative/8 p-3 text-sm leading-6 text-negative"
          >
            {savedSource ? '补充要求已保存，启动生成失败。请重试。' : ''}
            {errorMessage(update.error)}
          </p>
        )}
      </div>
      <div className="conversation-composer">
        <p className="mb-2 text-[12px] leading-5 text-ink-muted">
          {busy
            ? '大纲生成中，完成后可继续补充要求'
            : editorBusy
              ? '右侧大纲有未保存的改动，保存完成后可发送'
              : '补充要求后会重新生成大纲，并保留输入材料'}
        </p>
        <div className="composer-box">
          <textarea
            aria-label="补充大纲要求"
            rows={3}
            value={draft}
            maxLength={2000}
            disabled={busy}
            onChange={(event) => setDraft(event.target.value)}
            onKeyDown={(event) => {
              if (event.key === 'Enter' && !event.shiftKey && !event.nativeEvent.isComposing) {
                event.preventDefault()
                send()
              }
            }}
            placeholder="补充要求，例如：增加案例，精简行业背景…"
            className="w-full resize-none bg-transparent text-base leading-7 placeholder:text-ink-muted focus:outline-none disabled:opacity-50"
          />
          <div className="mt-2 flex items-center justify-between">
            <span className="text-[12px] text-ink-muted">重新整理大纲</span>
            <button
              type="button"
              aria-label="发送补充要求"
              disabled={busy || editorBusy || !draft.trim()}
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
        <p className="mt-2 text-right text-[12px] text-ink-muted">
          Enter 发送 · Shift + Enter 换行
        </p>
      </div>
    </>
  )
}
