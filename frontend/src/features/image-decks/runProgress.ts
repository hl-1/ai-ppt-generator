import { type AgentRun, runIsActive } from '@/features/agents/api'

export function imageRunProgress(run: AgentRun) {
  const end = runIsActive(run) ? Date.now() : Date.parse(run.updated_at)
  const seconds = Math.max(0, Math.floor((end - Date.parse(run.created_at)) / 1000))
  const elapsed = Number.isFinite(seconds)
    ? ` · 已用 ${seconds < 60 ? `${seconds} 秒` : `${Math.floor(seconds / 60)} 分 ${seconds % 60} 秒`}`
    : ''
  return `${run.progress || (run.status === 'queued' ? '任务已排队' : '正在生成页面')}${elapsed}`
}
