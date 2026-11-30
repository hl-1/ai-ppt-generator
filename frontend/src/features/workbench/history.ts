export interface HistoryItem {
  id: string
  href: string
  title: string
  updatedAt: string
  running: boolean
  conversationId?: string
  source?: { kind: 'project' | 'document'; id: string }
  pinnedAt?: string | null
  isUnread?: boolean
}

export function groupConversations(items: HistoryItem[], now = new Date()) {
  const today = new Date(now)
  today.setHours(0, 0, 0, 0)
  const yesterday = new Date(today)
  yesterday.setDate(yesterday.getDate() - 1)
  const week = new Date(today)
  week.setDate(week.getDate() - 7)
  const groups = ['置顶', '今天', '昨天', '最近 7 天', '更早'].map((label) => ({ label, items: [] as HistoryItem[] }))
  for (const item of [...items].sort((a, b) =>
    Date.parse(b.pinnedAt || b.updatedAt) - Date.parse(a.pinnedAt || a.updatedAt) || a.id.localeCompare(b.id))) {
    const date = Date.parse(item.updatedAt)
    groups[item.pinnedAt ? 0 : date >= +today ? 1 : date >= +yesterday ? 2 : date >= +week ? 3 : 4].items.push(item)
  }
  return groups.filter((group) => group.items.length)
}

export function menuPosition(x: number, y: number, width: number, height: number) {
  return { left: Math.max(8, Math.min(x, width - 232)), top: Math.max(8, Math.min(y, height - 144)) }
}
