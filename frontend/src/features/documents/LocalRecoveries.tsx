import { useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { History, ChevronLeft, ChevronRight } from 'lucide-react'
import { MenuPopover } from '@/components/ui/MenuPopover'
import { errorMessage } from '@/lib/errors'
import { documentApi } from './api'

export function LocalRecoveries({ onOpenRun }: { onOpenRun: (id: string) => void }) {
  const [offset, setOffset] = useState(0)
  const [open, setOpen] = useState(false)
  const records = useQuery({
    queryKey: ['local-recoveries', offset], queryFn: () => documentApi.localRecoveries(offset),
    enabled: open, staleTime: 0,
  })
  return <MenuPopover label="本地文件恢复记录" side="top" align="left"
    className="w-[min(25rem,calc(100vw-3rem))] p-2"
    trigger={({ open: visible, toggle }) => <button type="button" aria-label="本地文件恢复记录" title="本地文件恢复记录"
      aria-expanded={visible} aria-haspopup="menu" onClick={() => { setOpen(!visible); toggle() }}
      className="grid size-8 shrink-0 place-items-center rounded-lg text-ink-muted hover:bg-surface-soft">
      <History className="size-4" />
    </button>}>
    {({ close }) => <>
      <p className="px-2 py-1.5 text-sm font-medium">本地文件恢复记录</p>
      {records.isPending && <p className="p-2 text-xs text-ink-muted">正在读取…</p>}
      {records.error && <p role="alert" className="p-2 text-xs text-negative">{errorMessage(records.error)}</p>}
      {records.data?.length === 0 && <p className="p-2 text-xs text-ink-muted">暂无恢复记录</p>}
      <div className="max-h-[44vh] overflow-y-auto">
        {records.data?.map(({ id, action, created_at, status }) => <button key={id} type="button" role="menuitem"
          onClick={() => { close(); setOpen(false); onOpenRun(id) }}
          className="block w-full rounded-lg px-2 py-2 text-left hover:bg-surface-soft">
          <span className="block text-xs font-medium">{({ save: '保存文件', mkdir: '创建目录', delete: '移入恢复区', read: '读取文件', list: '列出目录' })[action.operation]} · {action.state === 'rolled_back' ? '已回滚' : status === 'running' ? '执行中' : '查看恢复记录'}</span>
          <span className="mt-0.5 block break-all text-xs text-ink-muted">{action.path}</span>
          <span className="mt-0.5 block text-[11px] text-ink-muted">{new Date(created_at).toLocaleString()}</span>
        </button>)}
      </div>
      {(offset > 0 || records.data?.length === 20) && <div className="flex justify-between border-t border-line px-2 pt-2">
        <button type="button" aria-label="上一页" disabled={!offset} onClick={() => setOffset(Math.max(0, offset - 20))} className="disabled:opacity-30"><ChevronLeft className="size-4" /></button>
        <span className="text-xs text-ink-muted">第 {offset / 20 + 1} 页</span>
        <button type="button" aria-label="下一页" disabled={records.data?.length !== 20} onClick={() => setOffset(offset + 20)} className="disabled:opacity-30"><ChevronRight className="size-4" /></button>
      </div>}
    </>}
  </MenuPopover>
}
