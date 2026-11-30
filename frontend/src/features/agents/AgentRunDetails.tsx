import { useRef, useState } from 'react'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { request } from '@/api/client'
import { errorMessage } from '@/lib/errors'
import { agentRunsKey, runIsActive, type AgentRun } from './api'
import { reviewReasons } from '@/features/image-decks/reviewReasons'
import { executedRoleProgress, executionStarted, statusLabel } from './activity'

const roles: Record<string, string> = { coordinator: '总控', researcher: '资料', content: '内容', design: '设计', reviewer: '审核' }
const stages: Record<string, string> = { react_coordinate: '规划与委派任务', content_plan_review: '审核整稿计划', dependency_review: '核对跨页关系', flowchart: '构建流程图', visual_assets: '检索视觉素材', content_research: '补充当前分片证据', content_baseline: '共享内容与整稿审核', content_batch: '分片文案与构图', content_batch_review: '分片内容审核', approved_content: '读取审核定稿', saved_review: '复核已有图片', auto_text_repair: '自动修复图片文字', plan: '确认计划', sample_bundle: '规划代表样张', sample_review: '检查已有样张', evidence: '核对资料', content: '撰写内容', content_review: '生图前校验来源', design: '页面布局', assets: '候选配图', visual_system: '统一视觉方案', visual_plan: '图片设计', image: '生成图片', review_image: '检查图片', review: '汇总检查结果' }

interface Artifact { id: string; kind: string; data: { payload?: { page_position?: number; issues?: { message: string; severity: string; page_id?: string; acceptance?: string }[]; entries?: { ref: string; heading?: string; locator?: string; url?: string }[]; gaps?: string[] } } }

async function readAll<T>(path: string): Promise<T[]> {
  const rows: T[] = []
  for (;;) {
    const page = await request<T[]>(`${path}?offset=${rows.length}&limit=500`)
    rows.push(...page)
    if (page.length < 500) return rows
  }
}

export function AgentRunDetails({ projectId, run, compact = false, confirmationsOnly = false, onDecided }: {
  projectId: string
  run: AgentRun
  compact?: boolean
  confirmationsOnly?: boolean
  onDecided?: (run: AgentRun) => Promise<void>
}) {
  const [open, setOpen] = useState(false)
  const canConfirm = run.status === 'waiting_user' || !!run.pending_image_decisions
  const expanded = open || confirmationsOnly || canConfirm
  const [error, setError] = useState<string | null>(null)
  const [pending, setPending] = useState(false)
  const requestKeys = useRef<Record<string, string>>({})
  const cache = useQueryClient()
  const children = useQuery({ queryKey: [...agentRunsKey(projectId), run.id, 'children', run.status], enabled: expanded,
    queryFn: () => readAll<AgentRun>(`/projects/${projectId}/agent-runs/${run.id}/children`),
    refetchInterval: expanded && runIsActive(run) ? 1500 : false })
  const artifacts = useQuery({ queryKey: [...agentRunsKey(projectId), run.id, 'artifacts', run.event_seq], enabled: expanded && !confirmationsOnly,
    queryFn: () => readAll<Artifact>(`/projects/${projectId}/agent-runs/${run.id}/artifacts`), gcTime: 0 })
  const resend = async (child: AgentRun) => {
    if (pending || !canConfirm || run.cancel_requested) return
    setPending(true)
    setError(null)
    try {
      const decisionKey = `${child.id}:${child.attempt ?? 1}`
      const requestKey = requestKeys.current[decisionKey] ??= crypto.randomUUID()
      const updated = await request<AgentRun>(`/projects/${projectId}/agent-runs/${run.id}/decisions`, { method: 'POST', body: JSON.stringify({ child_run_id: child.id, expected_hash: run.input_hash, decision: 'resend', request_key: requestKey }) })
      delete requestKeys.current[decisionKey]
      await cache.invalidateQueries({ queryKey: agentRunsKey(projectId) })
      await onDecided?.(updated)
    } catch (cause) { setError(errorMessage(cause)) }
    finally { setPending(false) }
  }
  const content = <div className="mt-2 max-h-96 space-y-2 overflow-auto">
        {(error || children.error || (!confirmationsOnly && artifacts.error)) && <p role="alert" className="text-negative">{error ?? errorMessage(children.error ?? artifacts.error)}</p>}
        {confirmationsOnly && children.isPending && <p role="status" className="text-ink-muted">正在读取待确认请求…</p>}
        {confirmationsOnly && children.isError && <button type="button" className="text-accent" onClick={() => void children.refetch()}>重新加载</button>}
        {confirmationsOnly && children.isSuccess && !children.data.some((child) => child.status === 'waiting_user') && <p className="text-ink-muted">当前没有待确认请求。</p>}
        {children.data?.filter((child) => confirmationsOnly ? child.status === 'waiting_user' : executionStarted(child) && (!compact || child.status === 'waiting_user')).map((child) => {
          // Old failed runs may still have pending descendants in storage.
          const blocked = child.status === 'pending' && ['failed', 'budget_exhausted', 'superseded'].includes(run.status)
          const status = blocked ? 'blocked' : child.status
          return <div key={child.id} className="border-l border-line pl-2">
          <p>{roles[child.agent_role ?? ''] ?? '任务'} · {stages[child.stage ?? ''] ?? child.stage} · {statusLabel(status, child.failure)}</p>
          {child.input.page_id && <p className="text-xs text-ink-muted">{child.input.page_position ? `第 ${child.input.page_position} 页` : '目标页面'}{child.input.page_title ? ` · ${child.input.page_title}` : ''}</p>}
          {(child.error || blocked) && <div className={status === 'blocked' ? 'text-ink-muted' : 'text-negative'}>{reviewReasons([child.error ?? '前序检查失败，本页未执行']).map((reason) => <p key={reason}>{reason}</p>)}</div>}
          {child.status === 'waiting_user' && <div><p>请求可能已计费，确认重发可能再次计费。</p><button type="button" disabled={pending || !canConfirm || run.cancel_requested} onClick={() => void resend(child)} className="mt-2 rounded-lg bg-accent px-3 py-2 text-white disabled:opacity-40">{pending ? '正在提交确认…' : '确认重发这次请求'}</button></div>}
        </div>})}
        {!confirmationsOnly && artifacts.data?.filter((a) => ['review', 'content_review', 'content_batch_review', 'content_plan_review', 'dependency_review', 'sample_review', 'saved_review', 'evidence'].includes(a.kind)).map((a) => <div key={a.id}>
          {a.kind === 'content_batch_review' && <p className="font-medium">分片内容审核</p>}
          {a.kind === 'content_review' && <p className="font-medium">生图前来源校验</p>}
          {a.kind === 'saved_review' && <p className="font-medium">第 {a.data.payload?.page_position ?? '?'} 页复核记录</p>}
          {a.kind === 'review' && <p className="font-medium">审核记录</p>}
          {a.kind === 'sample_review' && <p className="font-medium">已有样张审核记录</p>}
          {a.data.payload?.issues?.map((issue, index) => <div key={index} className={issue.severity === 'error' ? 'text-negative' : 'text-ink-muted'}>{reviewReasons([issue.message]).map((reason) => <p key={reason}>{reason}</p>)}</div>)}
          {a.data.payload?.gaps?.map((gap, index) => <p key={index}>资料缺口：{gap}</p>)}
          {a.data.payload?.entries?.map((source, index) => <p key={index} className="text-xs text-ink-muted">{source.ref} · {source.heading ?? source.locator ?? source.url ?? '项目材料'}</p>)}
        </div>)}
        {!confirmationsOnly && run.usage && <div className="space-y-1 text-xs text-ink-muted">
          <p>模型调用 {run.usage.model_calls ?? 0}{run.limits?.model_calls ? ` / ${run.limits.model_calls}` : ''} 次</p>
          {run.usage.image_completed !== undefined ? <>
            <p>图片已生成 {run.usage.image_completed}{run.limits?.images ? ` / ${run.limits.images}` : ''} 张 · 在途预留 {run.usage.image_reserved ?? 0} 张</p>
            <p>累计请求 {run.usage.image_attempts ?? 0} 次 · 失败 {run.usage.image_failed ?? 0} · 结果未知 {run.usage.image_uncertain ?? 0} · 已确认重发 {run.usage.image_resends ?? 0}</p>
            {!!((run.usage.image_uncertain ?? 0) + (run.usage.image_resends ?? 0)) && <p>结果未知的请求可能已计费，确认重发可能再次计费。</p>}
          </> : <p>图片 {run.usage.images ?? 0}{run.limits?.images ? ` / ${run.limits.images}` : ''} 张</p>}
          <p>任务 Token 预算使用 {(run.usage.tokens ?? 0).toLocaleString()}{run.limits?.tokens ? ` / ${run.limits.tokens.toLocaleString()}` : ''}{run.usage.reserved_tokens ? `（其中 ${run.usage.reserved_tokens.toLocaleString()} 为待结算预留）` : ''}，不代表服务商账户余额</p>
          {run.usage.actual_tokens !== undefined && <p>已结算 {run.usage.actual_tokens.toLocaleString()} · 在途预留 {(run.usage.reserved_tokens ?? 0).toLocaleString()} · 用量未知估算 {(run.usage.uncertain_tokens ?? 0).toLocaleString()}（仍计入任务预算）</p>}
        </div>}
      </div>
  if (confirmationsOnly) return content
  return <div className="mt-2 space-y-2 text-sm">
    {!compact && <><p className="text-ink-muted">{run.executor_version === 'multi-react-v1' ? 'ReAct 多智能体协作' : '多智能体协作'}{run.repair_round > 0 ? ` · 第 ${run.repair_round} 轮修复` : ''}</p>
    <div className="flex flex-wrap gap-x-3 gap-y-1">{Object.entries(executedRoleProgress(children.data ?? [])).map(([role, progress]) => <span key={role}>{roles[role] ?? role} {progress.completed}/{progress.total}{progress.failed ? `（${progress.failed} 失败）` : ''}</span>)}</div></>}
    <details open={expanded} onToggle={(event) => setOpen(event.currentTarget.open)}>
      <summary className="cursor-pointer text-accent">{compact ? '审核记录与用量' : '查看协作进度与审核记录'}</summary>
      {content}
    </details>
  </div>
}
