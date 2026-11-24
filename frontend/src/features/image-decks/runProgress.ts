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
  const paused = run.status === 'waiting_user'
  const end = paused ? Date.parse(run.paused_at ?? run.updated_at)
    : runIsActive(run) ? now : Date.parse(run.updated_at)
  const seconds = Math.max(0, Math.floor((end - Date.parse(run.created_at)) / 1000 - (run.paused_seconds ?? 0)))
  const elapsed = Number.isFinite(seconds)
    ? ` · 已用 ${seconds < 60 ? `${seconds} 秒` : `${Math.floor(seconds / 60)} 分 ${seconds % 60} 秒`}`
    : ''
  if (paused) {
    return `任务已暂停：有生图请求结果不确定，请展开协作记录处理${elapsed}（不含等待确认）`
  }
  return `${run.progress || (run.status === 'queued' ? '任务已排队' : run.input.image_action === 'repair' ? '正在本地清除编号' : run.input.image_action === 'edit' ? '设计 Agent 正在处理局部修改' : run.input.image_action === 'review' ? '正在复核已有图片' : '正在生成页面')}${elapsed}`
}
