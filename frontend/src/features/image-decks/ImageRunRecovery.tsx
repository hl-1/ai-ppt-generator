import { AlertCircle } from 'lucide-react'
import type { AgentRecovery, AgentRun } from '@/features/agents/api'
import { recoveryError, recoveryTitle } from './recovery'

export function ImageRunRecovery({ run, recovery, error, onShowDetails }: {
  run: AgentRun
  recovery?: AgentRecovery
  error?: string
  onShowDetails?: () => void
}) {
  return <section aria-label="生成任务恢复" className="space-y-3 rounded-xl border border-warning/25 bg-warning/5 p-3.5 text-sm leading-6">
    <p className="flex items-start gap-2 font-medium text-ink"><AlertCircle aria-hidden="true" className="mt-1 size-4 shrink-0 text-warning" />{recoveryTitle(run, recovery)}</p>
    <p className="break-words text-ink-soft">{recovery?.message ?? '正在检查原任务是否可以继续…'}</p>
    {recoveryError(run) && <p className="break-words text-xs text-ink-muted">{recoveryError(run)}</p>}
    {error && <p role="alert" className="text-negative">{error}</p>}
    {onShowDetails && <button type="button" className="font-medium text-accent hover:underline"
      onClick={onShowDetails}>{recovery?.failure?.repairable_page_ids?.length ? '查看审核意见并修复' : run.input.image_action === 'review' ? '查看审核意见' : recovery?.code === 'needs_changes' ? '查看原因并调整' : '查看中断原因'}</button>}
  </section>
}
