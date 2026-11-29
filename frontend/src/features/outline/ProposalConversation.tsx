import { projectTitle } from '@/features/projects/title'
import { useEffect, useRef, useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { Loader2, Monitor, X } from 'lucide-react'
import type { components } from '@/api/schema'
import { request } from '@/api/client'
import { ProjectBrief } from '@/components/ProjectConversation'
import {
  AssistantMessage,
  ConversationHeader,
  PreviewToggle,
  WorkspaceHeaderActions,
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
import { ActiveTaskStopButton } from '@/features/agents/ForceStopButton'
import { ConversationLog } from '@/components/ConversationLog'
import { ConversationTurn } from '@/components/ConversationTurn'
import { ConversationComposer } from '@/components/ConversationComposer'
import { ConversationConfirmation } from '@/components/ConversationConfirmation'

type Proposal = components['schemas']['ProposalPublic']
type ProposalRequest = components['schemas']['ProposalRequest']

/** 先讨论轻量方案；只有当前对话中的明确确认才能启动详细大纲。 */
export function ProposalConversation({ project }: { project: ProjectDetail }) {
  const cache = useQueryClient()
  const key = ['projects', project.id, 'outline-proposal'] as const
  const path = `/projects/${project.id}/outline/proposal`
  const [draft, setDraft] = useState('')
  const composer = useRef<HTMLTextAreaElement>(null)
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
  const preparation = plan?.job_id ? runs.data?.find((run) => run.input.workflow_phase === 'outline_proposal' && run.request_key === plan.job_id) : undefined
  const generating = plan?.status === 'generating'
  const busy = proposal.isPending || propose.isPending || generating
  const launching = confirm.isPending
  const ready = plan?.status === 'draft' && !plan.stale
  const error = propose.error || cancel.error || proposal.error || (!ready && confirm.error)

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
      panelActions={
        <>
          {generating && <Button
            type="button"
            variant="ghost"
            size="sm"
            className="h-8 shrink-0 rounded-md px-2.5 text-xs"
            aria-label="取消拟定方案"
            disabled={cancel.isPending}
            onClick={() => cancel.mutate()}
          >
            {cancel.isPending ? <Loader2 aria-hidden="true" className="size-3.5 animate-spin" /> : <X aria-hidden="true" className="size-3.5" />}
            取消
          </Button>}
          <ActiveTaskStopButton projectId={project.id} active={generating} />
        </>
      }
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
          <ConversationLog projectId={project.id} className="py-5">
            <ProjectBrief project={project} showAssistant={false} currentJobId={plan?.job_id} />
            <div data-conversation-entry={preparation ? `run:${preparation.id}` : undefined}>
            <AssistantMessage>
              <ConversationTurn status={preparation?.status ?? (busy ? 'running' : 'completed')} progress={preparation?.progress}
                activity={preparation && <AgentActivity projectId={project.id} run={preparation} />}>
              {busy ? (
                <div role="status">
                  <p>收到，我先结合材料建议页数与结构。方案出来后，你可以在这里继续调整。</p>
                  <p className="mt-2 flex items-center gap-2 text-sm text-ink-muted">
                    <Loader2 className="size-3.5 animate-spin" />
                    正在拟定简短方案…
                  </p>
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
                  {plan.stale && (
                    <p className="mt-3 text-sm text-negative">材料或设置已变化，请重新拟定方案。</p>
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
              </ConversationTurn>
            </AssistantMessage>
            </div>
            {error && (
              <p role="alert" className="rounded-lg bg-negative/8 p-3 text-sm text-negative">
                {errorMessage(error, '暂未完成，请重试；材料已保留')}
              </p>
            )}
          </ConversationLog>
          {ready && <ConversationConfirmation
            key={plan.revision}
            title="确认制作方案"
            description={`按当前的 ${plan.pages.length} 页结构建议生成详细大纲？`}
            busy={launching}
            notice={draft.trim() ? '请先发送补充要求，或清空输入后确认当前方案。' : null}
            error={confirm.error ? errorMessage(confirm.error) : null}
            choices={[
              { label: '确认方案并生成大纲', disabled: !!draft.trim(), onSelect: () => confirm.mutate(plan.revision) },
              { label: '继续调整方案', dismiss: true, onSelect: () => window.requestAnimationFrame(() => composer.current?.focus()) },
            ]}
          />}
          <ConversationComposer
            textareaRef={composer}
            ariaLabel="调整制作方案"
            sendLabel="发送方案调整要求"
            placeholder="例如：改成 8 页，先讲架构，再讲实践…"
            value={draft}
            maxLength={2000}
            disabled={busy || launching}
            busy={propose.isPending}
            onChange={setDraft}
            onSend={() => submit()}
          />
        </>
      }
    >
      <header className="workspace-panel-header">
        <Monitor className="size-4.5 shrink-0 text-accent" />
        <h2 className="min-w-0 flex-1 truncate text-base font-semibold">演示文稿预览</h2>
        <WorkspaceHeaderActions placement="preview" />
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
