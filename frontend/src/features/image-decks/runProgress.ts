import { useEffect, useState } from 'react'
import { type AgentRun, runIsActive } from '@/features/agents/api'

export function useImageRunClock(active: boolean) {
  const [now, setNow] = useState(Date.now)
  useEffect(() => {
    if (!active) return
    const tick = () => setNow(Date.now())
    tick()
    const timer = window.setInterval(tick, 1000)
    return () => window.clearInterval(timer)
  }, [active])
  return now
}

export function imageRunProgress(run: AgentRun, now: number) {
  const end = runIsActive(run) ? now : Date.parse(run.updated_at)
  const seconds = Math.max(0, Math.floor((end - Date.parse(run.created_at)) / 1000))
  const elapsed = Number.isFinite(seconds)
    ? ` · 已用 ${seconds < 60 ? `${seconds} 秒` : `${Math.floor(seconds / 60)} 分 ${seconds % 60} 秒`}`
    : ''
  return `${run.progress || (run.status === 'queued' ? '任务已排队' : '正在生成页面')}${elapsed}`
}
