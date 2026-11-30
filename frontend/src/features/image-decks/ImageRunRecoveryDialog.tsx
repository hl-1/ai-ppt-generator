import type { AgentRecovery, AgentRun } from '@/features/agents/api'
import { Button } from '@/components/ui/Button'
import { ConversationProcessPanel as Dialog } from '@/components/ConversationTasks'
import { ImageRunRecovery } from './ImageRunRecovery'
import { recoveryActionLabel, recoveryError, recoveryTitle } from './recovery'

export function ImageRunRecoveryDialog({ run, recovery, onClose, onContinue, onRepairPage, onExtendBudget, continuing, continueDisabled, onEditOutline, editing, editDisabled, error }: {
  run: AgentRun
  recovery?: AgentRecovery
  onClose: () => void
  onContinue: () => void
  onRepairPage: (pageId: string) => void
  onExtendBudget: (additionalImages: number) => void
  continuing: boolean
  continueDisabled: boolean
  onEditOutline: () => void
  editing: boolean
  editDisabled: boolean
  error?: string
}) {
  const needsChanges = recovery?.code === 'needs_changes'
  const canResume = recovery?.action === 'resume' && recovery.eligible
  const canRestart = recovery?.action === 'restart'
  const repairable = recovery?.failure?.repairable_page_ids ?? []
  const pageDetails = recovery?.failure?.page_details ?? []
  const budget = recovery?.image_budget
  const additionalImages = budget?.additional_images ?? 0
  return <Dialog title={run.input.image_action === 'review' || repairable.length || additionalImages ? '图片审核与修复' : needsChanges ? '调整后继续生成' : '任务中断原因'}
    description={recoveryTitle(run, recovery)} onClose={onClose}
    footer={<>
      <Button variant="ghost" onClick={onClose}>关闭</Button>
      {additionalImages > 0 && <Button disabled={continueDisabled || continuing}
        onClick={() => onExtendBudget(additionalImages)}>
        {continuing ? '正在启动修复…' : `追加 ${additionalImages} 次额度并修复`}
      </Button>}
      {!additionalImages && (canResume || recovery?.code === 'quota_exhausted' || !recovery) && <Button
        disabled={continueDisabled || !canResume} onClick={onContinue}>
        {continuing ? '正在继续…' : recovery ? recoveryActionLabel(run, recovery) : '继续生成'}
      </Button>}
      {needsChanges && <Button disabled={editDisabled} onClick={onEditOutline}>
        {editing ? '正在返回大纲…' : '修改大纲'}
      </Button>}
      {canRestart && <Button disabled={continueDisabled} onClick={() => { onClose(); onContinue() }}>
        {recovery ? recoveryActionLabel(run, recovery) : '重试生成'}
      </Button>}
    </>}>
    <div className="space-y-4 text-sm leading-6">
      <ImageRunRecovery run={run} recovery={recovery} />
      {budget && <section aria-label="图片修复额度" className="space-y-2 rounded-xl bg-surface-soft p-3">
        <p>已使用 {budget.used} / {budget.limit} 次生图额度，修复 {budget.page_ids.length} 页需要 {budget.required_images} 次。</p>
        {additionalImages > 0 && <p>确认后追加 {additionalImages} 次额度，仅修复下方未通过的页面，每页最多重绘一次。生图请求可能产生费用，已通过的页面和累计用量保留。</p>}
      </section>}
      {!pageDetails.length && recoveryError(run) && <section aria-label="具体阻塞原因" className="space-y-2">
        <h3 className="font-medium">具体原因</h3>
        <p className="max-h-64 overflow-auto whitespace-pre-wrap break-words rounded-xl bg-surface-soft p-3 text-ink-soft">{recoveryError(run)}</p>
      </section>}
      {pageDetails.length > 0 && <section aria-label="未通过审核的页面" className="space-y-3">
        {pageDetails.map(page => <div key={page.page_id} className="space-y-2 rounded-xl bg-surface-soft p-3">
          <h3 className="font-medium">第 {page.page_number} 页 · {page.title}</h3>
          <p className="text-ink-soft">{page.reason}</p>
          {page.issues.map(issue => <div key={issue.message} className="space-y-1 break-words">
            <p>{issue.message}</p>
            {issue.acceptance && <p className="text-xs text-ink-muted">处理要求：{issue.acceptance}</p>}
          </div>)}
          {page.repair_instruction && <p className="text-xs text-ink-muted">修改建议：{page.repair_instruction}</p>}
          {repairable.includes(page.page_id) && <Button variant="soft" size="sm" disabled={continueDisabled} onClick={() => onRepairPage(page.page_id)}>修复本页</Button>}
        </div>)}
      </section>}
      {needsChanges && <section className="space-y-2">
        <h3 className="font-medium">下一步</h3>
        <p>{canRestart ? '可以先重试生成，系统会使用更新后的资料补充和审核流程。' : '返回大纲，按审核原因核对相关页面的核心观点、要点和来源依据；如需补充资料或修改制作要求，也请先完成调整，再确认大纲并发起生成。'}</p>
        <p className="text-xs text-ink-muted">返回大纲会解除当前确认状态，已完成的任务记录和成果会保留。</p>
      </section>}
      {error && <p role="alert" className="text-negative">{error}</p>}
    </div>
  </Dialog>
}
