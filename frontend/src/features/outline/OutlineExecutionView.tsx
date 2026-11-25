import {
  Bot, ChevronDown, CircleAlert, CircleStop, Clock3, FileText, Info, Layers,
  Loader2, RefreshCw, Sparkles, TriangleAlert, WifiOff,
} from 'lucide-react'
import { useEffect, useState } from 'react'
import { Button } from '@/components/ui/Button'
import { AgentEventRows } from '@/features/agents/AgentActivity'
import type { AgentRun } from '@/features/agents/api'
import { outlineErrorMessage, outlineRequestErrorMessage } from '@/features/outline/errors'
import type { Outline, OutlineExecution, OutlineStage, OutlineStageExecution } from '@/features/outline/types'
import type { ProjectDetail } from '@/features/projects/types'
import { sourceMessageText, sourceWebPages } from '@/features/projects/sourceMessages'
import { TravelPanel } from '@/features/travel/TravelPanel'
import { cn } from '@/lib/utils'

const STAGE_LABELS: Record<OutlineStage, string> = {
  queue: '提交生成任务', load_input: '读取输入材料', travel_research: '查询与核实旅行资料',
  plan_structure: '规划大纲结构', validate: '校验大纲结构', save: '保存大纲',
}
const STATE_LABELS: Record<OutlineStageExecution['status'], string> = {
  pending: '待执行', started: '进行中', succeeded: '已完成', partial: '部分完成',
  retrying: '等待重试', failed: '执行失败', cancelled: '已取消',
}
const time = (value: string | null | undefined) => value
  ? new Date(value).toLocaleTimeString('zh-CN', { hour12: false }) : '待确认'
const seconds = (start: string, end: number) => Math.max(0, Math.floor((end - Date.parse(start)) / 1000))
const duration = (value: number) => value < 60 ? `${value} 秒` : `${Math.floor(value / 60)} 分 ${value % 60} 秒`

function useNow(active: boolean) {
  const [now, setNow] = useState(Date.now)
  useEffect(() => {
    if (!active) return
    const timer = window.setInterval(() => setNow(Date.now()), 1000)
    return () => window.clearInterval(timer)
  }, [active])
  return now
}

export function OutlineExecutionView({
  project, outline, execution, run, connectionError, queryError, refreshing, onRefresh,
  onRetry, retryPending, requestError, onCancel, cancelPending, onContinue,
}: {
  project: ProjectDetail
  outline: Outline | null
  execution: OutlineExecution | null
  run?: AgentRun
  connectionError: boolean
  queryError: Error | null
  refreshing: boolean
  onRefresh: () => void
  onRetry: () => void
  retryPending: boolean
  requestError: Error | null
  onCancel: () => void
  cancelPending: boolean
  onContinue: () => void
}) {
  const [expanded, setExpanded] = useState(true)
  const [confirmStop, setConfirmStop] = useState(false)
  const status = execution?.status ?? outline?.status
  const running = status === 'generating'
  const success = status === 'draft' || status === 'confirmed'
  const failed = status === 'failed'
  const cancelled = status === 'cancelled'
  const now = useNow(running)
  const stages = execution?.stages ?? []
  const complete = stages.filter((step) => ['succeeded', 'partial'].includes(step.status)).length
  const partial = stages.some((step) => step.status === 'partial')
  const retrying = running && !!execution?.retry_at
  const retryWait = execution?.retry_at ? Math.max(0, Math.ceil((Date.parse(execution.retry_at) - now) / 1000)) : 0
  const age = execution ? seconds(execution.updated_at, now) : null
  const stale = running && age !== null && age >= 45
  const failure = execution?.failure
  const current = execution?.stage
  const title = queryError && !outline ? '暂时无法读取任务状态'
    : success ? partial ? '大纲已保存，部分资料待核实' : '大纲已生成并保存'
      : failed ? `${current ? STAGE_LABELS[current] : '大纲生成'}失败`
        : cancelled ? '本次生成已取消'
          : retrying ? '等待自动重试'
            : running ? STAGE_LABELS[current ?? 'queue'] : '准备生成大纲'
  const elapsed = execution ? duration(seconds(execution.started_at, execution.finished_at ? Date.parse(execution.finished_at) : now)) : ''

  return <section id="outline-execution" aria-label="大纲执行过程" className="outline-conversation-execution">
    <details className="agent-activity group/activity" open={expanded} onToggle={(event) => setExpanded(event.currentTarget.open)}>
      <summary className="activity-heading cursor-pointer list-none">
        {running ? <Loader2 aria-hidden="true" className="size-3.5 shrink-0 animate-spin" /> : <Layers aria-hidden="true" className="size-3.5 shrink-0" />}
        <span className="min-w-0 truncate">{running ? '正在思考与执行' : '思考与执行'}{stages.length ? ` · ${stages.length} 个阶段` : ''}</span>
        {elapsed && <span className="activity-inline-status text-ink-muted/75">{elapsed}</span>}
        <ChevronDown aria-hidden="true" className="activity-row-chevron transition-transform group-open/activity:rotate-180" />
      </summary>
      {expanded && <div className="activity-body">
        {run && <div className="activity-line text-ink-muted">
          <Layers aria-hidden="true" className="size-3.5 shrink-0 text-violet-600/80" />
          <span className="activity-type activity-type-skill">Skill</span>
          <code className="min-w-0 truncate text-xs">{run.skill_name}</code>
        </div>}
        <div className="outline-execution-summary">
          <p role="status" aria-live="polite" className={cn('text-[13px] font-medium', failed ? 'text-negative' : 'text-ink-soft')}>{title}</p>
          <p className="mt-1 text-xs text-ink-muted">
            {stages.length > 0 && <span>已完成 {complete} / {stages.length} 个阶段</span>}
            {execution && <span>{stages.length > 0 ? ' · ' : ''}第 {execution.attempt} / {execution.max_attempts} 次尝试</span>}
          </p>
          {stages.length > 0 && <div role="progressbar" aria-label="已完成阶段" aria-valuemin={0} aria-valuemax={stages.length} aria-valuenow={complete} className="mt-2 h-1 overflow-hidden rounded-full bg-line">
            <div className={cn('h-full transition-[width] duration-300', failed ? 'bg-negative' : partial ? 'bg-warning' : success ? 'bg-positive' : 'bg-accent')} style={{ width: `${complete / stages.length * 100}%` }} />
          </div>}
        </div>
        {stages.length > 0 ? <ol aria-label="执行阶段">
          {stages.map((step) => <StageRow key={step.stage} step={step} execution={execution!} now={now} projectId={project.id} run={run} />)}
        </ol> : running && <p className="activity-line text-ink-muted">正在获取阶段记录…</p>}
        <details className="group/materials mt-2">
          <summary className="activity-line cursor-pointer list-none text-ink-muted hover:text-ink">
            <FileText aria-hidden="true" className="size-3.5 shrink-0" />
            <span>输入材料与参考资料</span>
            <ChevronDown aria-hidden="true" className="activity-row-chevron transition-transform group-open/materials:rotate-180" />
          </summary>
          <div className="activity-detail">
            {project.sources.map((source, index) => <div className="mb-3 last:mb-0" key={source.id}>
              <p className="break-words">{source.filename || (source.kind === 'topic' ? '主题输入' : `输入材料 ${index + 1}`)}</p>
              <p className="mt-1 text-xs text-ink-muted">已保存 · {source.kind === 'document' ? source.char_count : sourceMessageText(source).length} 字</p>
              {sourceWebPages(source).map((url) => <p key={url} className="mt-1 break-all text-xs text-ink-muted">已读取网页：{url}</p>)}
            </div>)}
            {project.sources.length === 0 && <p>暂无输入材料</p>}
            {project.report_brief?.scenario === 'travel_plan' && <TravelPanel project={project} locked={running} />}
          </div>
        </details>
        {execution && <details className="group/execution-info">
          <summary className="activity-line cursor-pointer list-none text-ink-muted hover:text-ink">
            <Info aria-hidden="true" className="size-3.5 shrink-0" /><span>执行信息</span>
            <ChevronDown aria-hidden="true" className="activity-row-chevron transition-transform group-open/execution-info:rotate-180" />
          </summary>
          <div className="activity-detail text-[11px] leading-5"><p>最后进展 {time(execution.updated_at)}</p><p className="break-all">任务编号：{execution.job_id}</p></div>
        </details>}
      </div>}
    </details>

    {(failure || failed) && <div role="alert" className="outline-execution-notice border-negative/25 bg-negative/5">
      <CircleAlert aria-hidden="true" className="mt-0.5 size-4 shrink-0 text-negative" />
      <div className="min-w-0">
        <p className="font-medium text-negative">{failure?.message ?? outlineErrorMessage(outline?.error_code, outline?.error ?? undefined)}</p>
        <p className="mt-1 text-ink-soft">{failure?.action ?? '请重新生成；持续失败时提供任务编号联系管理员。'}</p>
        <p className="mt-1 text-xs text-ink-muted">{retrying
          ? retryWait > 0 ? `${retryWait} 秒后进行第 ${Math.min((execution?.attempt ?? 1) + 1, execution?.max_attempts ?? 2)} 次尝试` : '等待后台开始下一次尝试'
          : failed ? failure?.retryable === false ? '请先处理上述问题，再重新生成。' : '本次任务已结束。' : ''}</p>
      </div>
    </div>}
    {running && (connectionError || queryError || stale) && <div role="status" className="outline-execution-notice border-warning/25">
      {connectionError || queryError ? <WifiOff aria-hidden="true" className="mt-0.5 size-4 shrink-0 text-warning" /> : <Clock3 aria-hidden="true" className="mt-0.5 size-4 shrink-0 text-warning" />}
      <div className="min-w-0 text-ink-muted"><p>{connectionError || queryError ? '进度连接中断，正在重新获取状态' : `${age} 秒未收到新的执行进展`}</p><p className="mt-1 text-xs">已保留最后收到的记录，当前无法确认后台进展。</p></div>
    </div>}
    {queryError && !running && <p role="alert" className="mt-3 text-sm text-negative">{outlineRequestErrorMessage(queryError)}</p>}

    <div className="mt-2 -ml-2 flex flex-wrap items-center gap-1">
      {success ? <button type="button" onClick={onContinue} className="outline-execution-action">查看大纲方案</button>
        : !running && !queryError && <button type="button" className="outline-execution-action" disabled={retryPending} onClick={onRetry}>
          <RefreshCw aria-hidden="true" className={cn('size-3.5', retryPending && 'animate-spin')} />{retryPending ? '正在提交…' : outline ? '重新生成大纲' : '生成大纲'}
        </button>}
      <button type="button" disabled={refreshing} onClick={onRefresh} className="outline-execution-action">
        <RefreshCw aria-hidden="true" className={cn('size-3', refreshing && 'animate-spin')} />刷新状态
      </button>
      {running && <button type="button" disabled={cancelPending || retryPending} onClick={() => setConfirmStop(true)} className="outline-execution-action">
        <CircleStop aria-hidden="true" className="size-3.5" />{cancelPending ? '正在停止…' : '停止生成'}
      </button>}
    </div>
    {confirmStop && running && <div role="alertdialog" aria-labelledby="stop-title" className="outline-execution-notice border-line">
      <div><h3 id="stop-title" className="font-medium">停止本次大纲生成？</h3><p className="mt-1 text-ink-muted">未保存结果将不再写入，已有材料和资料会保留。</p>
        <div className="mt-3 flex flex-wrap gap-2"><Button size="sm" variant="ghost" className="rounded-lg" disabled={cancelPending} onClick={onCancel}>确认停止</Button><Button size="sm" variant="ghost" className="rounded-lg" disabled={cancelPending} onClick={() => setConfirmStop(false)}>继续等待</Button></div>
      </div>
    </div>}
    {requestError && <p role="alert" className="mt-3 text-sm text-negative">{outlineRequestErrorMessage(requestError)}</p>}
  </section>
}

function StageRow({ step, execution, now, projectId, run }: { step: OutlineStageExecution; execution: OutlineExecution; now: number; projectId: string; run?: AgentRun }) {
  const running = execution.status === 'generating'
  const failed = step.status === 'failed' || (!running && execution.status === 'failed' && step.stage === execution.stage)
  const working = step.status === 'started' && running
  const warning = step.status === 'partial' || (step.status === 'retrying' && running)
  const agent = step.stage === 'plan_structure' && !!run
  const [open, setOpen] = useState(working || failed || warning)
  useEffect(() => {
    if (working || failed || warning) setOpen(true)
  }, [working, failed, warning])
  const Icon = working ? Loader2 : failed ? CircleAlert : warning ? TriangleAlert : agent ? Bot : Layers
  const label = failed ? '执行失败' : !running && step.status === 'pending' ? '未执行'
    : !running && step.status === 'started' ? '未完成' : STATE_LABELS[step.status]
  const entries = execution.history.filter((entry) => entry.stage === step.stage)
  return <li>
    <details className="group/stage" open={open} onToggle={(event) => setOpen(event.currentTarget.open)}>
      <summary className="activity-line cursor-pointer list-none text-ink-muted hover:text-ink">
        <Icon aria-hidden="true" className={cn('size-3.5 shrink-0', working ? 'animate-spin' : failed ? 'text-negative' : warning ? 'text-warning' : agent && 'text-teal-700/80')} />
        <span className={cn('activity-type', agent ? 'activity-type-agent' : 'activity-type-tool')}>{agent ? '智能体' : '阶段'}</span>
        <span className={cn('activity-action', failed && 'text-negative', warning && 'text-warning')}>{label}</span>
        <span className="activity-row-content">
          <span className="break-words">{STAGE_LABELS[step.stage]}</span>
          <code className="activity-executor-name">{agent ? run.agent_role ? `${run.agent_role} · ${run.skill_name}` : run.skill_name : step.stage}</code>
        </span>
        <ChevronDown aria-hidden="true" className="activity-row-chevron transition-transform group-open/stage:rotate-180" />
      </summary>
      {open && <div className="activity-detail">
        {entries.length ? entries.map((entry, index) => <div key={`${entry.timestamp}-${index}`} className="activity-line text-ink-muted">
          <Sparkles aria-hidden="true" className="mt-0.5 size-3.5 shrink-0" />
          <div className="min-w-0 break-words"><p>{entry.message}</p><p className="text-[11px] text-ink-muted/75">{time(entry.timestamp)} · 第 {entry.attempt} 次尝试{entry.error_code ? ` · ${entry.error_code}` : ''}</p></div>
        </div>) : <p>{step.message}</p>}
        {step.started_at && <p className="mt-1 text-[11px] text-ink-muted">{step.finished_at ? `耗时 ${duration(seconds(step.started_at, Date.parse(step.finished_at)))}` : working ? `已执行 ${duration(seconds(step.started_at, now))}` : ''}</p>}
        {!!step.issues?.length && <ul className="mt-2 space-y-2">{step.issues.map((issue, index) => <li key={`${issue.code}-${index}`}><p className="text-warning">{issue.message}</p><p className="text-ink-muted">{issue.action}</p></li>)}</ul>}
        {agent && <details className="group/trace mt-2">
          <summary className="activity-line cursor-pointer list-none text-ink-muted"><Bot aria-hidden="true" className="size-3.5 shrink-0 text-teal-700/80" /><code className="break-all">{run.agent_role ?? run.skill_name}</code><span>调用过程</span><ChevronDown aria-hidden="true" className="activity-row-chevron transition-transform group-open/trace:rotate-180" /></summary>
          <div className="activity-detail"><AgentEventRows key={run.id} projectId={projectId} run={run} enabled={open} /></div>
        </details>}
      </div>}
    </details>
  </li>
}
