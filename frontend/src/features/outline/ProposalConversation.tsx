import { projectTitle } from '@/features/projects/title'
import { useEffect, useRef, useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { ArrowUp, Loader2, Monitor } from 'lucide-react'
import type { components } from '@/api/schema'
import { request } from '@/api/client'
import { ProjectBrief } from '@/components/ProjectConversation'
import {
  AssistantMessage,
  ConversationHeader,
  PreviewToggle,
  WorkspaceLayout,
} from '@/components/WorkspaceLayout'
import { Button } from '@/components/ui/Button'
import { outlineKey } from '@/features/outline/api'
import type { ProjectDetail } from '@/features/projects/types'
import { errorMessage } from '@/lib/errors'
import { getTheme } from '@/render/design'
import { ThemeCover } from '@/render/ThemeCover'
import { useAgentRuns } from '@/features/agents/api'
import { AgentActivity } from '@/features/agents/AgentActivity'
import { ForceStopButton } from '@/features/agents/ForceStopButton'

type Proposal = components['schemas']['ProposalPublic']
type ProposalRequest = components['schemas']['ProposalRequest']

/** 先讨论轻量方案；只有当前对话中的明确确认才能启动详细大纲。 */
export function ProposalConversation({ project }: { project: ProjectDetail }) {
  const cache = useQueryClient()
  const key = ['projects', project.id, 'outline-proposal'] as const
  const path = `/projects/${project.id}/outline/proposal`
  const [draft, setDraft] = useState('')
  const composer = useRef<HTMLTextAreaElement>(null)
  const scroll = useRef<HTMLDivElement>(null)
  const started = useRef(false)
  const confirming = useRef(false)
  const pendingRequest = useRef<ProposalRequest | null>(null)
  const proposal = useQuery({
    queryKey: key,
    queryFn: () => request<Proposal | null>(path),
    retry: false,
    refetchInterval: (query) => (query.state.data?.status === 'generating' ? 1500 : false),
  })
  const propose = useMutation({
    mutationFn: (body: ProposalRequest) =>
      request<Proposal>(path, {
        method: 'POST',
        body: JSON.stringify(body),
      }),
    onSuccess: (result) => {
      cache.setQueryData(key, result)
      pendingRequest.current = null
      setDraft('')
    },
    onSettled: () => cache.invalidateQueries({ queryKey: ['projects', project.id] }),
  })
  const confirm = useMutation({
    mutationFn: async (revision: number) => {
      if (confirming.current) return
      confirming.current = true
      try {
        await request(`${path}/confirm`, { method: 'POST', body: JSON.stringify({ revision }) })
      } finally {
        confirming.current = false
      }
    },
    onSettled: () => cache.invalidateQueries({ queryKey: ['projects', project.id] }),
  })
  const cancel = useMutation({
    mutationFn: () => request<Proposal>(`${path}/cancel`, { method: 'POST' }),
    onSuccess: (result) => cache.setQueryData(key, result),
  })
  const initialMutate = propose.mutate
  useEffect(() => {
    if (proposal.isSuccess && proposal.data === null && !started.current) {
      started.current = true
      initialMutate({ request_key: crypto.randomUUID(), instruction: '' })
    }
  }, [proposal.isSuccess, proposal.data, initialMutate])
  const plan = proposal.data
  const runs = useAgentRuns(project.id)
  const preparation = runs.data?.find((run) => run.input.workflow_phase === 'outline_proposal' && run.request_key === plan?.job_id)
  const busy = proposal.isPending || propose.isPending || plan?.status === 'generating'
  const launching = confirm.isPending
  const ready = plan?.status === 'draft' && !plan.stale
  const error = propose.error || confirm.error || cancel.error || proposal.error
  useEffect(() => {
    scroll.current?.scrollTo({ top: scroll.current.scrollHeight, behavior: 'smooth' })
  }, [plan?.status, plan?.revision, error])

  const submit = (instruction = draft.trim()) => {
    if (busy || launching) return
    confirm.reset()
    cancel.reset()
    const previous = pendingRequest.current
    const body =
      previous?.instruction === instruction
        ? previous
        : {
            request_key: crypto.randomUUID(),
            instruction,
            revision: plan?.revision,
          }
    pendingRequest.current = body
    propose.mutate(body)
  }
  // A successful confirmation normally mounts the outline workspace immediately.
  // Recover if its first fetch failed without starting another outline job.
  const refreshOutline = () => cache.invalidateQueries({ queryKey: outlineKey(project.id) })

  return (
    <WorkspaceLayout
      chat={
        <>
          <ConversationHeader
            title={projectTitle(project)}
            stage={0}
            busy={busy || launching}
            error={!!error || plan?.status === 'failed'}
            detail={
              launching
                ? '方案已确认，正在启动大纲'
                : busy
                  ? '正在拟定页数与结构建议'
                  : '等待确认制作方案'
            }
          />
          <div ref={scroll} className="conversation-scroll space-y-5 py-5">
            <ProjectBrief project={project} showAssistant={false} />
            <AssistantMessage>
              {busy ? (
                <div role="status">
                  <p>收到，我先结合材料建议页数与结构。方案出来后，你可以在这里继续调整。</p>
                  <p className="mt-2 flex items-center gap-2 text-sm text-ink-muted">
                    <Loader2 className="size-3.5 animate-spin" />
                    正在拟定简短方案…
                  </p>
                  {plan?.status === 'generating' && (
                    <Button
                      variant="ghost"
                      size="sm"
                      className="mt-2"
                      disabled={cancel.isPending}
                      onClick={() => cancel.mutate()}
                    >
                      取消
                    </Button>
                  )}
                  {plan?.status === 'generating' && <ForceStopButton projectId={project.id} />}
                </div>
              ) : plan?.status === 'confirmed' && !plan.stale ? (
                <>
                  <p>制作方案已确认，正在进入详细大纲。</p>
                  <Button size="sm" className="mt-3" onClick={() => void refreshOutline()}>
                    查看大纲
                  </Button>
                </>
              ) : plan?.pages.length ? (
                <div>
                  <p className="font-semibold text-ink">
                    {project.page_count_mode === 'auto' ? '建议' : '计划制作'} {plan.pages.length}{' '}
                    页
                  </p>
                  <p className="mt-2">{plan.reason}</p>
                  <p className="mt-2">{plan.approach}</p>
                  <details className="mt-3 rounded-lg border border-line">
                    <summary className="cursor-pointer px-3 py-2 text-sm font-medium text-ink">
                      查看结构建议 · {plan.pages.length} 页
                    </summary>
                    <ol className="border-t border-line px-3">
                      {plan.pages.map((page, index) => (
                        <li key={index} className="border-b border-line py-2.5 last:border-0">
                          <p className="text-sm font-medium text-ink">
                            <span className="mr-2 text-ink-muted">
                              {String(index + 1).padStart(2, '0')}
                            </span>
                            {page.title}
                          </p>
                          <p className="mt-1 text-[13px] leading-6 text-ink-muted">
                            {page.purpose}
                          </p>
                        </li>
                      ))}
                    </ol>
                  </details>
                  {plan.stale ? (
                    <p className="mt-3 text-sm text-negative">材料或设置已变化，请重新拟定方案。</p>
                  ) : (
                    <p className="mt-3">是否按此方案生成大纲？</p>
                  )}
                  <div className="mt-3 flex flex-wrap gap-2">
                    <Button
                      size="sm"
                      disabled={!ready || launching || !!draft.trim()}
                      onClick={() => {
                        if (!confirming.current) confirm.mutate(plan.revision)
                      }}
                    >
                      确认方案并生成大纲
                    </Button>
                    <Button
                      variant="ghost"
                      size="sm"
                      disabled={launching}
                      onClick={() => composer.current?.focus()}
                    >
                      调整方案
                    </Button>
                  </div>
                  {!!draft.trim() && (
                    <p className="mt-2 text-xs text-ink-muted">
                      先发送补充要求，再确认调整后的方案。
                    </p>
                  )}
                </div>
              ) : (
                <p>
                  {plan?.status === 'cancelled'
                    ? '本次方案讨论已取消，材料已保留。'
                    : plan?.error || '材料已保存，先讨论页数与结构。'}
                </p>
              )}
              {!busy &&
                !launching &&
                (!plan || plan.stale || ['failed', 'cancelled'].includes(plan.status)) && (
                  <Button
                    variant="ghost"
                    size="sm"
                    className="mt-3"
                    onClick={() => {
                      if (proposal.isError) void proposal.refetch()
                      else submit()
                    }}
                  >
                    {proposal.isError ? '重新加载' : '重新拟定方案'}
                  </Button>
                )}
            </AssistantMessage>
            {preparation && <AgentActivity projectId={project.id} run={preparation} showStop={false} />}
            {error && (
              <p role="alert" className="rounded-lg bg-negative/8 p-3 text-sm text-negative">
                {errorMessage(error, '暂未完成，请重试；材料已保留')}
              </p>
            )}
          </div>
          <div className="conversation-composer">
            <div className="composer-box">
              <textarea
                ref={composer}
                aria-label="调整制作方案"
                placeholder="例如：改成 8 页，先讲架构，再讲实践…"
                value={draft}
                maxLength={2000}
                rows={3}
                disabled={busy || launching}
                onChange={(event) => setDraft(event.target.value)}
                onKeyDown={(event) => {
                  if (event.key === 'Enter' && !event.shiftKey && !event.nativeEvent.isComposing) {
                    event.preventDefault()
                    if (draft.trim()) submit()
                  }
                }}
                className="block w-full resize-none bg-transparent text-[15px] leading-7 placeholder:text-ink-muted focus:outline-none"
              />
              <div className="mt-2 flex justify-end">
                <button
                  type="button"
                  aria-label="发送方案调整要求"
                  disabled={busy || launching || !draft.trim()}
                  onClick={() => submit()}
                  className="grid size-8 place-items-center rounded-full bg-ink text-white disabled:opacity-30"
                >
                  <ArrowUp className="size-4" />
                </button>
              </div>
            </div>
          </div>
        </>
      }
    >
      <header className="workspace-panel-header">
        <Monitor className="size-4.5 text-accent" />
        <h2 className="flex-1 text-base font-semibold">演示文稿预览</h2>
        <PreviewToggle placement="preview" />
      </header>
      <div className="flex min-h-0 flex-1 items-center justify-center overflow-y-auto px-8 py-10">
        <div className="w-full max-w-5xl">
          {project.generation_method === 'native' ? (
            <div className="overflow-hidden rounded-md shadow-slide">
              <ThemeCover theme={getTheme(project.theme_id)} title={projectTitle(project)} />
            </div>
          ) : (
            <div className="grid aspect-video place-items-center rounded-md border border-line bg-surface-soft p-8 text-center">
              <div>
                <p className="text-2xl font-semibold">{projectTitle(project)}</p>
                <p className="mt-4 text-sm text-ink-muted">先在对话中确认制作方案</p>
              </div>
            </div>
          )}
        </div>
      </div>
    </WorkspaceLayout>
  )
}
