import type { ReactNode } from 'react'

/** Keep activity mounted as live commentary gives way to the final result. */
export function ConversationTurn({ status, progress, activity, children }: {
  status: string; progress?: string; activity?: ReactNode; children?: ReactNode;
}) {
  const running = ['pending', 'queued', 'running', 'waiting_dependencies'].includes(status)
  return <div className="conversation-turn">
    {running && <p className="conversation-progress" role="status">{progress || (status === 'queued' || status === 'pending' ? '任务已提交，正在等待执行。' : '正在处理你的要求，完成后会在这里展示结果。')}</p>}
    {activity}
    <div className="conversation-result">{children}</div>
  </div>
}
