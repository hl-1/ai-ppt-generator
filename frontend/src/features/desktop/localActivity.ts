import type { ActivityEvent } from '../agents/activity'

const labels: Record<string, string> = { awaiting_approval: '等待确认', staging: '正在准备备份', committing: '正在提交', committed: '已完成', failed: '未完成', cancelled: '已取消', needs_review: '待检查' }

export function localActivityEvents(rows: { seq: number; type: string; payload: string }[], id: string, operation: string): ActivityEvent[] {
  return rows.map((row) => {
    let message = ''
    try { message = JSON.parse(row.payload).message ?? '' } catch { /* Keep the recorded state when payloads are incomplete. */ }
    const common = { seq: row.seq, message: [labels[row.type] ?? row.type, message].filter(Boolean).join(' · ') }
    const tool = operation === 'delete' ? 'delete_local_file' : 'save_local_file'
    if (row.type === 'staging') return { ...common, type: 'tool_started', tool, call_id: id }
    if (['committed', 'failed', 'needs_review'].includes(row.type)) return { ...common, type: 'tool_completed', tool, call_id: id, ok: row.type === 'committed' }
    return { ...common, type: row.type === 'cancelled' ? 'cancelled' : 'decision' }
  })
}
