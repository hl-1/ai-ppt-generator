import { useEffect, useState } from 'react'
import { type AgentRun } from '@/features/agents/api'
import { runElapsedSeconds } from '@/features/agents/activity'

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
  const seconds = runElapsedSeconds(run, now)
  const elapsed = Number.isFinite(seconds)
    ? ` · 已用 ${seconds < 60 ? `${seconds} 秒` : `${Math.floor(seconds / 60)} 分 ${seconds % 60} 秒`}`
    : ''
  if (paused) {
    return `任务已暂停：有生图请求结果不确定，请点击右上角「查看待确认请求」处理${elapsed}（不含等待确认）`
  }
  return `${run.progress || (run.status === 'queued' ? '任务已排队' : run.input.image_action === 'repair' ? '正在本地清除编号' : run.input.image_action === 'edit' ? '设计 Agent 正在处理局部修改' : run.input.image_action === 'review' ? '正在复核已有图片' : '正在生成页面')}${elapsed}`
}
