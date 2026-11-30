import type { AgentRecovery, AgentRun } from '../agents/api'

export function recoveryTitle(run: AgentRun, recovery?: AgentRecovery) {
  if (run.input.image_action === 'review') return (recovery?.failure?.code ?? run.failure?.code) === 'review_rejected'
    ? '部分图片复核未通过，审核意见已保留' : '图片复核中断，已有图片已保留'
  const sample = run.input.image_action === 'sample'
  if (recovery?.no_images_generated ?? (run.usage?.image_completed ?? run.usage?.images) === 0) {
    return sample ? '样张准备中断，尚未生成图片' : '生成准备中断，尚未生成图片'
  }
  return sample ? '样张任务中断，已有成果已保留' : '生成任务中断，已有成果已保留'
}

export function recoveryActionLabel(run: AgentRun, recovery: AgentRecovery) {
  const sample = run.input.image_action === 'sample'
  if (recovery.code === 'automatic_text_repair' && recovery.action === 'resume' && recovery.eligible) return '继续自动修复与复核'
  if (run.input.image_action === 'review') return recovery.action === 'restart' ? '重新复核图片'
    : recovery.action === 'resume' && recovery.eligible ? '继续复核' : '查看审核意见'
  if (recovery.image_budget?.additional_images) return '追加额度并修复'
  if (recovery.code === 'visual_repair' && recovery.eligible) return '继续修复图片'
  if (recovery.action === 'resume' && recovery.eligible) return sample ? '继续生成样张' : '继续生成'
  if (recovery.action === 'restart') return sample ? '重试生成样张' : '重试生成'
  return recovery.code === 'needs_changes' ? '查看原因并调整' : '查看中断原因'
}

export function recoveryError(run: AgentRun) {
  if (['page_review_failed', 'review_rejected'].includes(run.failure?.code ?? '') && run.failure.page_ids?.length) {
    return `${run.failure.page_ids.length} 页审核未通过，请查看具体审核意见。`
  }
  const completed = run.usage?.image_completed
  const limit = run.limits?.images
  if (run.failure?.code === 'images' && completed !== undefined && limit && completed < limit) {
    const unknown = run.usage.image_uncertain ?? 0
    return `图片额度已重新核算，已生成 ${completed} / ${limit} 张${unknown ? `，${unknown} 次请求结果待确认` : ''}。`
  }
  if (run.failure?.code === 'invalid_output' && run.failure.message === '模型输出无法解析' && run.error) {
    return run.error
  }
  return run.failure?.message ?? run.error
}
