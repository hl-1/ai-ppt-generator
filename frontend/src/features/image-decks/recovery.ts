import type { AgentRecovery, AgentRun } from '../agents/api'

export function recoveryTitle(run: AgentRun, recovery?: AgentRecovery) {
  if (run.input.image_action === 'review') return '图片复核中断，已有图片已保留'
  const sample = run.input.image_action === 'sample'
  if (recovery?.no_images_generated ?? run.usage?.images === 0) {
    return sample ? '样张准备中断，尚未生成图片' : '生成准备中断，尚未生成图片'
  }
  return sample ? '样张任务中断，已有成果已保留' : '生成任务中断，已有成果已保留'
}

export function recoveryActionLabel(run: AgentRun, recovery: AgentRecovery) {
  const sample = run.input.image_action === 'sample'
  if (recovery.action === 'resume' && recovery.eligible) return sample ? '继续生成样张' : '继续生成'
  if (recovery.action === 'restart') return sample ? '重新发起样张任务' : '重新发起生成任务'
  return recovery.code === 'needs_changes' ? '查看原因并调整' : '查看中断原因'
}
