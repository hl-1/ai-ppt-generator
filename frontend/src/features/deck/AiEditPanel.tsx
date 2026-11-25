import { ArrowUp, Loader2, MessageSquare, Monitor } from 'lucide-react'
import { type ReactNode, useEffect, useId, useRef, useState } from 'react'
import { AssistantMessage } from '@/components/WorkspaceLayout'
import { useAuthStore } from '@/features/auth/store'
import { ApiError, request } from '@/api/client'
import { Button } from '@/components/ui/Button'
import { useApplyAiEdit, useProposeAiEdit } from '@/features/deck/api'
import type { AiEditOperation, AiEditProposal, DeckSlide } from '@/features/deck/types'
import { errorMessage } from '@/lib/errors'
import { cn } from '@/lib/utils'
import { cancelAgentRun, runIsActive, useAgentRuns } from '@/features/agents/api'
import { ForceStopButton } from '@/features/agents/ForceStopButton'
import { AgentTaskCenter } from '@/features/agents/AgentTaskCenter'

const TYPE_LABEL: Record<string, string> = {
  text: '文字',
  bullets: '列表',
  kpi: '指标',
  table: '表格',
  cards: '卡片',
  callout: '提示',
  image: '图片',
  chart: '图表',
  diagram: '流程图',
}

const OP_LABEL: Record<string, string> = {
  replace: '替换',
  add: '新增',
  delete: '删除',
  change_type: '改类型',
}

type ActiveSide = 'before' | 'after'

type ChatTurn = {
  id: string
  instruction: string
  slideId: string
  slideTitle: string
  note: string | null
  proposal: AiEditProposal | null
  error: string | null
}

function newTurnId() {
  return `${Date.now()}-${Math.random().toString(36).slice(2, 8)}`
}

function readHistory(key: string): ChatTurn[] {
  try {
    const stored: unknown = JSON.parse(localStorage.getItem(key) ?? '[]')
    if (!Array.isArray(stored)) return []
    return stored
      .filter(
        (turn) =>
          turn &&
          typeof turn.id === 'string' &&
          typeof turn.instruction === 'string' &&
          typeof turn.slideId === 'string',
      )
      .slice(-100)
      .map((turn) => ({
        id: turn.id,
        instruction: turn.instruction,
        slideId: turn.slideId,
        slideTitle: typeof turn.slideTitle === 'string' ? turn.slideTitle : '幻灯片',
        note: typeof turn.note === 'string' ? turn.note : null,
        error: typeof turn.error === 'string' ? turn.error : null,
        proposal: null,
      }))
  } catch {
    return []
  }
}

export function AiEditPanel({
  projectId,
  slide,
  intro,
  locked = false,
  onSelectSlide,
}: {
  projectId: string
  slide: DeckSlide
  intro?: ReactNode
  locked?: boolean
  onSelectSlide?: (id: string) => void
}) {
  const userId = useAuthStore((state) => state.user?.id ?? 'local')
  const historyKey = `aippt.chat.${userId}.${projectId}`
  const currentSlide = useRef(slide)
  currentSlide.current = slide
  const titleId = useId()
  const inputId = useId()
  const listRef = useRef<HTMLDivElement>(null)
  const [draft, setDraft] = useState('')
  const [turns, setTurns] = useState<ChatTurn[]>(() => readHistory(historyKey))
  const [storageError, setStorageError] = useState(false)
  const [activeSide, setActiveSide] = useState<Record<string, ActiveSide>>({})
  const [workingRevision, setWorkingRevision] = useState(slide.revision)
  const [applyingBlockId, setApplyingBlockId] = useState<string | null>(null)
  const [applyError, setApplyError] = useState<string | null>(null)
  const [applyConflict, setApplyConflict] = useState(false)

  const propose = useProposeAiEdit(projectId, slide.id)
  const runs = useAgentRuns(projectId)
  const runningEdit = runs.data?.find((run) => run.skill_name === 'slide-editing' && runIsActive(run))
  const apply = useApplyAiEdit(projectId, slide.id)

  const generating = locked || slide.status !== 'ready'
  const busy = propose.isPending || !!runningEdit || applyingBlockId != null
  const isFlex = slide.layout_mode === 'flex'
  const editableUnlocked = slide.blocks.some((block) => !block.locked && block.type in TYPE_LABEL)
  const canPropose = !generating && !busy && (editableUnlocked || isFlex)
  const trimmedDraft = draft.trim()
  const canSend = canPropose && trimmedDraft.length > 0

  const latestProposal =
    [...turns].reverse().find((turn) => turn.slideId === slide.id && turn.proposal != null)
      ?.proposal ?? null
  const lastInstruction =
    [...turns].reverse().find((turn) => turn.slideId === slide.id && turn.instruction)
      ?.instruction ?? null

  useEffect(() => {
    // 对话跨页保留；提案只属于当前页和当前版本，切页后必须重新生成。
    setDraft('')
    setActiveSide({})
    setWorkingRevision(currentSlide.current.revision)
    setApplyingBlockId(null)
    setApplyError(null)
    setApplyConflict(false)
  }, [slide.id])

  useEffect(() => {
    if (!runs.data) return
    const edits = runs.data.filter((run) => run.skill_name === 'slide-editing' && run.input.slide_id)
    setTurns((current) => {
      const local = current.filter((turn) => !edits.some((run) => run.request_key === turn.id || run.id === turn.id))
      const server = [...edits].reverse().map((run): ChatTurn => ({
        id: run.request_key,
        instruction: run.instruction,
        slideId: run.input.slide_id!,
        slideTitle: run.input.slide_title ?? '幻灯片',
        proposal: edits.find((candidate) => candidate.input.slide_id === run.input.slide_id)?.id === run.id
          && ['completed', 'budget_exhausted'].includes(run.status) && !run.result?.dismissed
          && (run.input.slide_id !== currentSlide.current.id || (run.result?.applied_revision ?? run.result?.revision) === currentSlide.current.revision) ? run.result : null,
        error: run.error,
        note: runIsActive(run) ? (run.cancel_requested ? '正在取消…' : run.status === 'queued' ? '已进入任务队列' : '正在检查并修改页面…')
          : run.status === 'cancelled' ? '本次修改已取消'
          : run.result ? `已生成 ${run.result.operations?.length ?? 0} 处修改建议` : null,
      }))
      return [...local, ...server].slice(-100)
    })
  }, [runs.data, slide.id, slide.revision])

  useEffect(() => {
    const latest = runs.data?.find((run) => run.input.slide_id === slide.id && run.result)
    if (latest?.result && (latest.result.applied_revision ?? latest.result.revision) === currentSlide.current.revision) {
      setWorkingRevision(latest.result.applied_revision ?? latest.result.revision)
      setActiveSide(latest.result.active_sides ?? {})
    }
  }, [runs.data, slide.id, slide.revision])

  useEffect(() => {
    try {
      localStorage.setItem(
        historyKey,
        JSON.stringify(turns.slice(-100).map(({ proposal: _proposal, ...turn }) => turn)),
      )
      setStorageError(false)
    } catch {
      setStorageError(true)
    }
  }, [turns, historyKey])

  useEffect(() => {
    const node = listRef.current
    if (!node) return
    node.scrollTop = node.scrollHeight
  }, [turns, propose.isPending])

  const clearProposalSegments = () => {
    if (latestProposal?.proposal_id) {
      void request(`/projects/${projectId}/proposals/${latestProposal.proposal_id}/dismiss`, {method: 'POST'})
        .then(() => runs.refetch()).catch((cause) => setApplyError(errorMessage(cause)))
    }
    setTurns((current) =>
      current.map((turn) => ({
        ...turn,
        note: turn.proposal ? '已放弃此轮修改建议' : turn.note,
        proposal: null,
        error: null,
      })),
    )
    setActiveSide({})
    setApplyError(null)
    setApplyConflict(false)
    apply.reset()
    propose.reset()
  }

  const sendInstruction = (instruction: string) => {
    if (!canPropose || !instruction) return
    const turnId = newTurnId()
    const requestSlideId = slide.id
    setApplyError(null)
    setApplyConflict(false)
    apply.reset()
    // 新一轮提案替换当前预览；用户气泡保留
    setTurns((current) => [
      ...current.map((turn) => ({ ...turn, proposal: null, error: null })),
      {
        id: turnId,
        instruction,
        slideId: slide.id,
        slideTitle: slide.title,
        note: null,
        proposal: null,
        error: null,
      },
    ])
    setActiveSide({})
    setDraft('')
    propose.mutate(
      {
        revision: slide.revision,
        request_key: turnId,
        instruction: instruction.slice(0, 500),
        history: turns
          .filter((turn) => turn.slideId === slide.id && turn.instruction.trim())
          .slice(-5)
          .map((turn) => ({
            instruction: turn.instruction.slice(0, 500),
            note: turn.proposal ? `改了 ${turn.proposal.operations.length} 处` : null,
          })),
      },
      {
        onSuccess: (data) => {
          if (currentSlide.current.id === requestSlideId) setWorkingRevision(data.revision)
          setTurns((current) =>
            current.map((turn) =>
              turn.id === turnId
                ? {
                    ...turn,
                    proposal: currentSlide.current.id === requestSlideId ? data : null,
                    note: `已生成 ${data.operations.length} 处修改建议${currentSlide.current.id !== requestSlideId ? '，切回本页可重新生成预览' : '，选择改动后即可应用'}`,
                    error: null,
                  }
                : turn,
            ),
          )
        },
        onError: (error) => {
          setTurns((current) =>
            current.map((turn) =>
              turn.id === turnId ? { ...turn, proposal: null, error: errorMessage(error) } : turn,
            ),
          )
        },
      },
    )
  }

  const handleSend = () => {
    if (!canSend) return
    sendInstruction(trimmedDraft)
  }

  const applySide = (operation: AiEditOperation, side: ActiveSide) => {
    if (applyingBlockId != null || generating) return
    if (activeSide[operation.block_id] === side) return

    const requestSlideId = slide.id
    const snapshot = asSnapshot(side === 'after' ? operation.after : operation.before)
    const op = operation.op ?? 'replace'
    setApplyingBlockId(operation.block_id)
    setApplyError(null)
    setApplyConflict(false)
    apply.mutate(
      {
        revision: workingRevision,
        proposal_id: latestProposal?.proposal_id,
        request_key: crypto.randomUUID(),
        op,
        block_id: operation.block_id,
        after_block_id: operation.after_block_id ?? null,
        side,
        replace: op === 'replace' ? snapshot : null,
        block: op === 'replace' ? null : snapshot,
      },
      {
        onSuccess: (updated) => {
          setTurns((current) =>
            current.map((turn) =>
              turn.slideId === requestSlideId && turn.proposal
                ? { ...turn, note: side === 'after' ? '已应用修改' : '已恢复修改前的内容' }
                : turn,
            ),
          )
          if (currentSlide.current.id !== requestSlideId) return
          setWorkingRevision(updated.revision)
          setActiveSide((current) => ({ ...current, [operation.block_id]: side }))
          setApplyingBlockId(null)
        },
        onError: (error) => {
          setApplyingBlockId(null)
          setApplyError(errorMessage(error))
          setApplyConflict(error instanceof ApiError && error.status === 409)
        },
      },
    )
  }

  return (
    <section aria-labelledby={titleId} className="flex min-h-0 flex-1 flex-col">
      <h3 id={titleId} className="sr-only">
        与 AI PPT 对话
      </h3>
      <div ref={listRef} className="conversation-scroll space-y-5">
        {intro}
        <AgentTaskCenter projectId={projectId} />
        {!intro && (
          <AssistantMessage>
            <p>告诉我当前这一页需要怎样调整，我会先给出修改建议。</p>
          </AssistantMessage>
        )}
        {!generating && !editableUnlocked && !isFlex && (
          <p className="rounded-lg bg-surface-soft p-3 text-sm leading-6 text-ink-muted">
            本页内容均已人工修改。请先手动调整或选择其他页面。
          </p>
        )}
        {turns.map((turn) => (
          <div key={turn.id} className="space-y-3">
            <div className="flex justify-end">
              <div className="max-w-[94%] rounded-xl rounded-br-sm bg-surface-soft px-3.5 py-2.5 text-[15px] leading-6">
                <button
                  type="button"
                  disabled={!onSelectSlide}
                  onClick={() => onSelectSlide?.(turn.slideId)}
                  className="mb-1 flex max-w-full items-center gap-1 text-[12px] text-ink-muted enabled:hover:text-accent"
                >
                  <Monitor className="size-3 shrink-0" />
                  <span className="truncate">{turn.slideTitle}</span>
                </button>
                <p className="whitespace-pre-wrap break-words">{turn.instruction}</p>
              </div>
            </div>
            {turn.error && (
              <p
                role="alert"
                className="rounded-lg bg-negative/8 p-3 text-sm leading-6 text-negative"
              >
                {turn.error}
              </p>
            )}
            {turn.proposal && turn.slideId === slide.id ? (
              <AssistantMessage>
                <ProposalPreview
                  proposal={turn.proposal}
                  activeSide={activeSide}
                  applyingBlockId={applyingBlockId}
                  applyError={applyError}
                  applyConflict={applyConflict}
                  onApplySide={applySide}
                  onDiscard={clearProposalSegments}
                  onRegenerate={() => lastInstruction && sendInstruction(lastInstruction)}
                  canRegenerate={canPropose && lastInstruction != null}
                />
              </AssistantMessage>
            ) : turn.note ? (
              <AssistantMessage>
                <p className="text-sm">
                  {turn.note.startsWith('已生成') ? '修改建议已记录，可重新生成预览。' : turn.note}
                </p>
                {turn.note.startsWith('已生成') && turn.slideId === slide.id && (
                  <button
                    type="button"
                    disabled={!canPropose}
                    onClick={() => sendInstruction(turn.instruction)}
                    className="text-[13px] text-accent hover:underline disabled:opacity-40"
                  >
                    重新生成建议
                  </button>
                )}
              </AssistantMessage>
            ) : null}
          </div>
        ))}
        {(propose.isPending || runningEdit) && (
          <p role="status" className="flex items-center gap-2 text-sm text-ink-muted">
            <Loader2 className="size-3.5 animate-spin" />
            {runningEdit?.progress || (runningEdit?.status === 'queued' ? '修改任务已进入队列' : '正在根据指令生成修改建议…')}
            <button type="button" className="text-accent hover:underline" onClick={() => {
              const id = runningEdit?.id ?? propose.activeRun?.id
              if (id) void cancelAgentRun(projectId, id).then(() => runs.refetch())
            }}>取消</button>
            {(runningEdit || propose.activeRun) && <ForceStopButton projectId={projectId} />}
          </p>
        )}
      </div>
      <div className="conversation-composer">
        <span className="mb-2 inline-flex max-w-full items-center gap-1.5 rounded-md border border-line px-2 py-1 text-[12px] text-ink-soft">
          <Monitor className="size-3 shrink-0" />
          <span className="truncate">{slide.title || '当前页面'}</span>
        </span>
        {generating && (
          <p className="mb-2 text-[12px] text-ink-muted">页面尚未就绪，生成完成后可发起修改</p>
        )}
        <div className="composer-box">
          <label htmlFor={inputId} className="sr-only">
            修改指令
          </label>
          <textarea
            id={inputId}
            value={draft}
            maxLength={500}
            rows={3}
            disabled={!canPropose}
            placeholder="描述你的想法，或告诉我如何修改…"
            onChange={(event) => setDraft(event.target.value)}
            onKeyDown={(event) => {
              if (event.key === 'Enter' && !event.shiftKey && !event.nativeEvent.isComposing) {
                event.preventDefault()
                handleSend()
              }
            }}
            className="block w-full resize-none bg-transparent text-base leading-7 placeholder:text-ink-muted focus:outline-none disabled:opacity-40"
          />
          <div className="mt-2 flex items-center justify-between">
            <span className="flex items-center gap-1.5 text-[12px] text-ink-muted">
              <MessageSquare className="size-3" />
              修改当前页面
            </span>
            <button
              type="button"
              aria-label="发送修改指令"
              disabled={!canSend}
              onClick={handleSend}
              className="grid size-8 place-items-center rounded-full bg-ink text-white disabled:opacity-30"
            >
              {propose.isPending ? (
                <Loader2 className="size-4 animate-spin" />
              ) : (
                <ArrowUp className="size-4" />
              )}
            </button>
          </div>
        </div>
        <p className="mt-2 text-right text-[12px] text-ink-muted">
          {storageError ? '对话暂时无法保存在浏览器中' : 'Enter 发送 · Shift + Enter 换行'}
        </p>
        {latestProposal == null && applyError && (
          <p role="alert" className="mt-2 text-sm text-negative">
            {applyError}
          </p>
        )}
      </div>
    </section>
  )
}

function ProposalPreview({
  proposal,
  activeSide,
  applyingBlockId,
  applyError,
  applyConflict,
  onApplySide,
  onDiscard,
  onRegenerate,
  canRegenerate,
}: {
  proposal: AiEditProposal
  activeSide: Record<string, ActiveSide>
  applyingBlockId: string | null
  applyError: string | null
  applyConflict: boolean
  onApplySide: (operation: AiEditOperation, side: ActiveSide) => void
  onDiscard: () => void
  onRegenerate: () => void
  canRegenerate: boolean
}) {
  const listId = useId()
  const empty = proposal.operations.length === 0

  return (
    <section
      aria-labelledby={listId}
      className="rounded-2xl rounded-tl-md border border-line bg-surface px-3 py-3"
    >
      <div className="mb-3 flex items-center justify-between gap-2">
        <h4 id={listId} className="text-sm font-semibold text-ink-soft">
          变更预览
        </h4>
        <Button variant="ghost" size="sm" disabled={applyingBlockId != null} onClick={onDiscard}>
          放弃
        </Button>
      </div>

      {empty ? (
        <p className="rounded-xl border border-dashed border-line px-3 py-4 text-sm leading-relaxed text-ink-muted">
          模型没有提出需要修改的内容
          {proposal.discarded.length > 0
            ? '（部分块因已人工修改等原因被跳过）'
            : '。可调整指令后重试。'}
        </p>
      ) : (
        <ul className="flex flex-col gap-3">
          {proposal.operations.map((op) => (
            <OperationCard
              key={op.block_id}
              operation={op}
              side={activeSide[op.block_id] ?? null}
              applying={applyingBlockId === op.block_id}
              disabled={applyingBlockId != null}
              onSelectSide={(side) => onApplySide(op, side)}
            />
          ))}
        </ul>
      )}

      {proposal.warnings.length > 0 && (
        <div className="mt-3 rounded-xl bg-warning/8 px-3 py-2.5">
          <p className="mb-1 text-sm font-medium text-warning">应用后可能出现</p>
          <ul className="flex flex-col gap-1">
            {proposal.warnings.map((issue, index) => (
              <li key={`${issue.slot_id ?? 'page'}-${index}`} className="text-sm text-warning">
                {issue.message}
              </li>
            ))}
          </ul>
        </div>
      )}

      {proposal.discarded.length > 0 && (
        <div className="mt-3 rounded-xl bg-surface-soft px-3 py-2.5">
          <p className="mb-1 text-sm font-medium text-ink-soft">未改动的内容</p>
          <ul className="flex flex-col gap-1.5">
            {proposal.discarded.map((item) => (
              <li key={item.block_id} className="text-sm leading-relaxed text-ink-muted">
                {item.reason}
              </li>
            ))}
          </ul>
        </div>
      )}

      {!empty && (
        <p className="mt-3 text-sm text-ink-muted">
          点击「改动前 / 改动后」即可应用到画布，可来回切换
        </p>
      )}

      {applyError && (
        <div role="alert" className="mt-3 rounded-xl bg-negative/8 px-3 py-2.5">
          <p className="text-sm text-negative">{applyError}</p>
          {applyConflict && (
            <button
              type="button"
              disabled={!canRegenerate}
              onClick={onRegenerate}
              className="mt-2 text-sm text-ink-muted underline-offset-2 hover:text-accent hover:underline disabled:opacity-40"
            >
              刷新提案
            </button>
          )}
        </div>
      )}
    </section>
  )
}

function OperationCard({
  operation,
  side,
  applying,
  disabled,
  onSelectSide,
}: {
  operation: AiEditOperation
  side: ActiveSide | null
  applying: boolean
  disabled?: boolean
  onSelectSide: (side: ActiveSide) => void
}) {
  const typeLabel = TYPE_LABEL[operation.type] ?? operation.type
  const opLabel = OP_LABEL[operation.op ?? 'replace'] ?? operation.op
  return (
    <li className="overflow-hidden rounded-xl border border-line">
      <div className="flex items-center gap-3 border-b border-line bg-surface-soft px-3 py-2">
        <div className="min-w-0 flex-1">
          <span className="text-[12px] tracking-[0.16em] text-accent uppercase">{typeLabel}</span>
          <span className="ml-2 text-[13px] text-ink-soft">{opLabel}</span>
          <span className="ml-2 text-[13px] text-ink-soft">{operation.slot_id}</span>
        </div>
        {applying && <span className="text-[13px] text-ink-muted">应用中…</span>}
      </div>
      <div className="grid gap-0 sm:grid-cols-2">
        <PatchSide
          label="改动前"
          tone="before"
          patch={asSnapshot(operation.before)}
          type={operation.type}
          emptyHint={operation.op === 'add' ? '（将新增）' : '（空）'}
          active={side === 'before'}
          disabled={disabled}
          onSelect={() => onSelectSide('before')}
        />
        <PatchSide
          label="改动后"
          tone="after"
          patch={asSnapshot(operation.after)}
          type={operation.type}
          emptyHint={operation.op === 'delete' ? '（将删除）' : '（空）'}
          active={side === 'after'}
          disabled={disabled}
          onSelect={() => onSelectSide('after')}
        />
      </div>
    </li>
  )
}

function PatchSide({
  label,
  tone,
  patch,
  type,
  emptyHint,
  active,
  disabled,
  onSelect,
}: {
  label: string
  tone: ActiveSide
  patch: Record<string, unknown> | null
  type: string
  emptyHint: string
  active: boolean
  disabled?: boolean
  onSelect: () => void
}) {
  return (
    <button
      type="button"
      disabled={disabled || active}
      onClick={onSelect}
      aria-pressed={active}
      className={cn(
        'px-3 py-3 text-left transition-colors',
        'focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-accent/40 focus-visible:ring-inset',
        'disabled:cursor-default',
        !active && !disabled && 'hover:bg-accent-soft/40 cursor-pointer',
        tone === 'before' && 'border-b border-line sm:border-r sm:border-b-0',
        active && tone === 'before' && 'bg-surface-soft',
        active && tone === 'after' && 'bg-accent-soft/50',
        !active && tone === 'after' && 'sm:border-l-2 sm:border-l-transparent',
        active && tone === 'after' && 'sm:border-l-2 sm:border-l-accent',
      )}
    >
      <p
        className={cn(
          'mb-2 text-[12px] tracking-[0.16em] uppercase',
          active
            ? tone === 'before'
              ? 'text-ink-soft'
              : 'text-accent'
            : tone === 'before'
              ? 'text-ink-muted'
              : 'text-accent/80',
        )}
      >
        {label}
        {active ? ' · 已应用' : ''}
      </p>
      <div
        className={cn(
          'text-sm leading-relaxed',
          tone === 'before' &&
            !active &&
            'text-ink-muted line-through decoration-ink-muted/50 opacity-70',
          tone === 'before' && active && 'text-ink',
          tone === 'after' && 'text-ink',
        )}
      >
        <PatchContent patch={patch} type={type} emptyHint={emptyHint} />
      </div>
    </button>
  )
}

function asText(value: unknown): string {
  return typeof value === 'string' ? value : ''
}

function asSnapshot(value: unknown): Record<string, unknown> | null {
  if (value && typeof value === 'object' && !Array.isArray(value)) {
    return value as Record<string, unknown>
  }
  return null
}

function asStringList(value: unknown): string[] {
  return Array.isArray(value)
    ? value.map((item) => (typeof item === 'string' ? item : String(item)))
    : []
}

function PatchContent({
  patch,
  type,
  emptyHint,
}: {
  patch: Record<string, unknown> | null
  type: string
  emptyHint: string
}) {
  if (patch == null) {
    return <p>{emptyHint}</p>
  }

  const kind = asText(patch.type) || type

  if (kind === 'diagram') {
    const nodes = Array.isArray(patch.nodes) ? patch.nodes as Array<{ id: string; title: string }> : []
    const titles = new Map(nodes.map((node) => [node.id, node.title]))
    const edges = Array.isArray(patch.edges) ? patch.edges as Array<{ source: string; target: string; label?: string }> : []
    return <div><p>{nodes.map((node) => node.title).join(' · ')}</p><ul className="mt-2 space-y-1">{edges.map((edge, i) => <li key={i}>{titles.get(edge.source)} → {titles.get(edge.target)}{edge.label ? `（${edge.label}）` : ''}</li>)}</ul></div>
  }

  if (kind === 'text') {
    return <p className="whitespace-pre-wrap">{asText(patch.text) || '（空）'}</p>
  }

  if (kind === 'bullets') {
    const items = asStringList(patch.items)
    if (items.length === 0) return <p>（空列表）</p>
    return (
      <ul className="flex flex-col gap-1">
        {items.map((item, index) => (
          <li key={`${index}-${item.slice(0, 12)}`} className="flex gap-2">
            <span className="text-ink-soft tabular-nums">{String(index + 1).padStart(2, '0')}</span>
            <span className="min-w-0 flex-1 whitespace-pre-wrap">{item}</span>
          </li>
        ))}
      </ul>
    )
  }

  if (kind === 'kpi') {
    return (
      <dl className="flex flex-col gap-1.5">
        <div>
          <dt className="text-[12px] text-ink-soft">数值</dt>
          <dd>{asText(patch.value) || '—'}</dd>
        </div>
        <div>
          <dt className="text-[12px] text-ink-soft">标签</dt>
          <dd>{asText(patch.label) || '—'}</dd>
        </div>
        <div>
          <dt className="text-[12px] text-ink-soft">备注</dt>
          <dd>{asText(patch.note).trim() ? asText(patch.note) : '—'}</dd>
        </div>
      </dl>
    )
  }

  if (kind === 'table') {
    const header = asStringList(patch.header)
    const rows = Array.isArray(patch.rows)
      ? patch.rows.map((row) => (Array.isArray(row) ? row.map((cell) => String(cell ?? '')) : []))
      : []
    return (
      <div className="overflow-x-auto">
        <table className="w-full border-collapse text-left">
          <thead>
            <tr>
              {header.map((cell, index) => (
                <th key={`h-${index}`} className="border-b border-line px-1.5 py-1 font-medium">
                  {cell || '—'}
                </th>
              ))}
            </tr>
          </thead>
          <tbody>
            {rows.map((row, rowIndex) => (
              <tr key={`r-${rowIndex}`}>
                {row.map((cell, cellIndex) => (
                  <td
                    key={`c-${rowIndex}-${cellIndex}`}
                    className="border-b border-line/60 px-1.5 py-1"
                  >
                    {cell || '—'}
                  </td>
                ))}
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    )
  }

  if (kind === 'cards') {
    const items = Array.isArray(patch.items) ? patch.items : []
    if (items.length === 0) return <p>（空卡片）</p>
    return (
      <ul className="flex flex-col gap-2">
        {items.map((raw, index) => {
          const item = raw && typeof raw === 'object' ? (raw as Record<string, unknown>) : {}
          const title = asText(item.title)
          return (
            <li key={`${index}-${title.slice(0, 12)}`} className="flex flex-col gap-0.5">
              <span className="font-medium">
                {asText(item.icon) ? `${asText(item.icon)} ` : ''}
                {title || '—'}
              </span>
              <span className="whitespace-pre-wrap text-ink-soft">{asText(item.desc) || '—'}</span>
            </li>
          )
        })}
      </ul>
    )
  }

  if (kind === 'callout') {
    return (
      <p className="whitespace-pre-wrap">
        {asText(patch.icon) ? `${asText(patch.icon)} ` : ''}
        {asText(patch.text) || '（空）'}
        <span className="ml-2 text-[12px] text-ink-soft">[{asText(patch.variant) || 'note'}]</span>
      </p>
    )
  }

  if (kind === 'image') {
    return <p>{asText(patch.alt) || '图片占位'}</p>
  }

  if (kind === 'chart') {
    return <p>图表</p>
  }

  return <p>（无法展示）</p>
}
