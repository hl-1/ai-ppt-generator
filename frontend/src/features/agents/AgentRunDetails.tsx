import { useState } from 'react'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { request } from '@/api/client'
import { errorMessage } from '@/lib/errors'
import { agentRunsKey, runIsActive, type AgentRun } from './api'

const roles: Record<string, string> = { coordinator: '总控', researcher: '资料', content: '内容', design: '设计', reviewer: '审核' }
const stages: Record<string, string> = { plan: '确认计划', evidence: '核对资料', content: '撰写内容', design: '页面布局', assets: '候选配图', visual_system: '统一视觉方案', visual_plan: '图片设计', image: '生成图片', review_image: '检查图片', review: '审核整稿' }
const statuses: Record<string, string> = { pending: '等待前序结果', queued: '排队中', running: '处理中', completed: '已完成', failed: '失败', blocked: '前序失败，未执行', cancelled: '已取消', budget_exhausted: '预算已用尽', superseded: '输入已失效', waiting_user: '等待确认' }

interface Artifact { id: string; kind: string; data: { payload?: { issues?: { message: string; severity: string; page_id?: string; acceptance?: string }[]; entries?: { ref: string; heading?: string; locator?: string; url?: string }[]; gaps?: string[] } } }

async function readAll<T>(path: string): Promise<T[]> {
  const rows: T[] = []
  for (;;) {
    const page = await request<T[]>(`${path}?offset=${rows.length}&limit=500`)
    rows.push(...page)
    if (page.length < 500) return rows
  }
}

export function AgentRunDetails({ projectId, run }: { projectId: string; run: AgentRun }) {
  const [open, setOpen] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [pending, setPending] = useState(false)
  const cache = useQueryClient()
  const children = useQuery({ queryKey: [...agentRunsKey(projectId), run.id, 'children', run.status], enabled: open,
    queryFn: () => readAll<AgentRun>(`/projects/${projectId}/agent-runs/${run.id}/children`),
    refetchInterval: open && runIsActive(run) ? 1500 : false })
  const artifacts = useQuery({ queryKey: [...agentRunsKey(projectId), run.id, 'artifacts', run.event_seq], enabled: open,
    queryFn: () => readAll<Artifact>(`/projects/${projectId}/agent-runs/${run.id}/artifacts`), gcTime: 0 })
  const resend = async (child: AgentRun) => {
    setPending(true)
    setError(null)
    try {
      await request(`/projects/${projectId}/agent-runs/${run.id}/decisions`, { method: 'POST', body: JSON.stringify({ child_run_id: child.id, expected_hash: run.input_hash, decision: 'resend', request_key: crypto.randomUUID() }) })
      await cache.invalidateQueries({ queryKey: agentRunsKey(projectId) })
    } catch (cause) { setError(errorMessage(cause)) }
    finally { setPending(false) }
  }
  return <div className="mt-2 space-y-2 text-sm">
    <p className="text-ink-muted">多智能体协作{run.repair_round > 0 ? ` · 第 ${run.repair_round} 轮修复` : ''}</p>
    <div className="flex flex-wrap gap-x-3 gap-y-1">{Object.entries(run.role_progress ?? {}).filter(([, progress]) => progress.total > 0).map(([role, progress]) => <span key={role}>{roles[role] ?? role} {progress.completed}/{progress.total}{progress.failed ? `（${progress.failed} 失败）` : ''}{progress.blocked ? `（${progress.blocked} 未执行）` : ''}</span>)}</div>
    <details onToggle={(event) => setOpen(event.currentTarget.open)}>
      <summary className="cursor-pointer text-accent">查看协作进度与审核记录</summary>
      <div className="mt-2 max-h-96 space-y-2 overflow-auto">
        {(error || children.error || artifacts.error) && <p role="alert" className="text-negative">{error ?? errorMessage(children.error ?? artifacts.error)}</p>}
        {children.data?.map((child) => {
          // Old failed runs may still have pending descendants in storage.
          const blocked = child.status === 'pending' && ['failed', 'budget_exhausted', 'superseded'].includes(run.status)
          const status = blocked ? 'blocked' : child.status
          return <div key={child.id} className="border-l border-line pl-2">
          <p>{roles[child.agent_role ?? ''] ?? '任务'} · {stages[child.stage ?? ''] ?? child.stage} · {statuses[status] ?? status}</p>
          {child.input.page_id && <p className="text-xs text-ink-muted">{child.input.page_position ? `第 ${child.input.page_position} 页` : '目标页面'}{child.input.page_title ? ` · ${child.input.page_title}` : ''}</p>}
          {(child.error || blocked) && <p className={status === 'blocked' ? 'text-ink-muted' : 'text-negative'}>{child.error ?? '协作已因前序失败停止，本任务未执行'}</p>}
          {child.status === 'waiting_user' && <div><p>请求可能已计费，确认重发可能再次计费。</p><button type="button" disabled={pending} onClick={() => void resend(child)} className="text-accent disabled:opacity-40">确认重发这次请求</button></div>}
        </div>})}
        {artifacts.data?.filter((a) => a.kind === 'review' || a.kind === 'evidence').map((a) => <div key={a.id}>
          {a.kind === 'review' && <p className="font-medium">审核记录</p>}
          {a.data.payload?.issues?.map((issue, index) => <p key={index} className={issue.severity === 'error' ? 'text-negative' : 'text-ink-muted'}>{issue.message}{issue.acceptance ? `；验收：${issue.acceptance}` : ''}</p>)}
          {a.data.payload?.gaps?.map((gap, index) => <p key={index}>资料缺口：{gap}</p>)}
          {a.data.payload?.entries?.map((source, index) => <p key={index} className="text-xs text-ink-muted">{source.ref} · {source.heading ?? source.locator ?? source.url ?? '项目材料'}</p>)}
        </div>)}
        {run.usage && <p className="text-xs text-ink-muted">模型调用 {run.usage.model_calls ?? 0} 次 · 图片 {run.usage.images ?? 0} 张 · Token {run.usage.tokens ?? 0}（含未结算预留）</p>}
      </div>
    </details>
  </div>
}
