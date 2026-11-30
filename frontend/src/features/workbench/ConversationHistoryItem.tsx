import { Eye, Mail, MessageSquare, Pencil, Pin, PinOff } from 'lucide-react'
import { useCallback, useEffect, useRef, useState } from 'react'
import { createPortal } from 'react-dom'
import { Link } from 'react-router'
import { Dialog } from '@/components/ui/Dialog'
import { cn } from '@/lib/utils'
import { menuPosition, type HistoryItem } from './history'

type Patch = { title?: string; pinned?: boolean; is_unread?: boolean }

function ContextMenu({ x, y, item, close, rename, update }: {
  x: number; y: number; item: HistoryItem; close: () => void; rename: () => void;
  update: (patch: Patch) => void;
}) {
  const ref = useRef<HTMLDivElement>(null)
  useEffect(() => {
    ref.current?.querySelector<HTMLButtonElement>('button')?.focus()
    const dismiss = (event: PointerEvent) => { if (!ref.current?.contains(event.target as Node)) close() }
    const scroll = (event: Event) => { if (!ref.current?.contains(event.target as Node)) close() }
    document.addEventListener('pointerdown', dismiss)
    window.addEventListener('resize', close)
    document.addEventListener('scroll', scroll, true)
    return () => {
      document.removeEventListener('pointerdown', dismiss)
      window.removeEventListener('resize', close)
      document.removeEventListener('scroll', scroll, true)
    }
  }, [close])
  return createPortal(<div ref={ref} role="menu" aria-label="会话操作"
    style={menuPosition(x, y, window.innerWidth, window.innerHeight)}
    className="fixed z-[60] w-56 rounded-xl border border-line bg-surface p-1.5 shadow-pop"
    onContextMenu={(event) => event.preventDefault()}
    onKeyDown={(event) => {
      const buttons = Array.from(ref.current?.querySelectorAll<HTMLButtonElement>('button') ?? [])
      const index = buttons.indexOf(document.activeElement as HTMLButtonElement)
      if (['ArrowDown', 'ArrowUp', 'Home', 'End'].includes(event.key)) {
        event.preventDefault()
        buttons[event.key === 'Home' ? 0 : event.key === 'End' ? buttons.length - 1
          : (index + (event.key === 'ArrowDown' ? 1 : -1) + buttons.length) % buttons.length]?.focus()
      }
      if (event.key === 'Escape' || event.key === 'Tab') { event.preventDefault(); event.stopPropagation(); close() }
    }}>
    <button type="button" role="menuitem" onClick={rename} className="flex w-full items-center gap-3 rounded-lg px-3 py-2 text-sm hover:bg-surface-soft focus:bg-surface-soft focus:outline-none"><Pencil className="size-4" />重命名</button>
    <button type="button" role="menuitem" onClick={() => update({ pinned: !item.pinnedAt })} className="flex w-full items-center gap-3 rounded-lg px-3 py-2 text-sm hover:bg-surface-soft focus:bg-surface-soft focus:outline-none">{item.pinnedAt ? <PinOff className="size-4" /> : <Pin className="size-4" />}{item.pinnedAt ? '取消置顶' : '置顶'}</button>
    <button type="button" role="menuitem" onClick={() => update({ is_unread: !item.isUnread })} className="flex w-full items-center gap-3 rounded-lg px-3 py-2 text-sm hover:bg-surface-soft focus:bg-surface-soft focus:outline-none">{item.isUnread ? <Eye className="size-4" /> : <Mail className="size-4" />}{item.isUnread ? '标记为已读' : '标记为未读'}</button>
  </div>, document.body)
}

export function ConversationHistoryItem({ item, active, update, read }: {
  item: HistoryItem; active: boolean; update: (item: HistoryItem, patch: Patch) => Promise<void>;
  read: (item: HistoryItem) => void;
}) {
  const link = useRef<HTMLAnchorElement>(null)
  const input = useRef<HTMLInputElement>(null)
  const [menu, setMenu] = useState<{ x: number; y: number }>()
  const [renaming, setRenaming] = useState(false)
  const [name, setName] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const close = useCallback(() => { setMenu(undefined); link.current?.focus() }, [])
  const save = async (patch: Patch) => {
    if (busy) return
    setBusy(true); setError(''); setMenu(undefined)
    try { await update(item, patch); setRenaming(false); link.current?.focus() }
    catch (reason) { setError(reason instanceof Error ? reason.message : '操作失败，请重试。') }
    finally { setBusy(false) }
  }
  return <>
    <Link ref={link} to={item.href} title={item.title} aria-current={active ? 'page' : undefined}
      aria-haspopup="menu" aria-expanded={!!menu} onClick={() => read(item)}
      onContextMenu={(event) => { event.preventDefault(); setError(''); setMenu({ x: event.clientX, y: event.clientY }) }}
      onKeyDown={(event) => {
        if (event.key === 'ContextMenu' || (event.shiftKey && event.key === 'F10')) {
          event.preventDefault()
          const rect = event.currentTarget.getBoundingClientRect()
          setMenu({ x: rect.left + 20, y: rect.bottom })
        }
      }}
      className={cn('mb-0.5 flex min-h-11 items-center gap-2.5 rounded-lg px-3 py-2.5 text-[15px] transition-colors hover:bg-black/4', active && 'bg-black/6 font-medium', item.isUnread && 'font-semibold')}>
      <MessageSquare className="size-3.5 shrink-0 text-ink-soft" />
      <span className="min-w-0 flex-1 break-words leading-5">{item.title}</span>
      {item.pinnedAt && <Pin aria-label="已置顶" className="size-3 shrink-0 text-ink-muted" />}
      {item.isUnread && <span aria-label="未读" title="未读" className="size-2 shrink-0 rounded-full bg-blue-500" />}
      {item.running && <span title="正在处理" className="size-1.5 shrink-0 animate-pulse rounded-full bg-orange-500" />}
    </Link>
    {menu && <ContextMenu {...menu} item={item} close={close}
      rename={() => { setMenu(undefined); setName(item.title); setRenaming(true) }} update={(patch) => { void save(patch) }} />}
    {error && !renaming && <p role="alert" className="px-3 py-2 text-xs text-negative">{error}</p>}
    {renaming && createPortal(<Dialog title="重命名会话" initialFocusRef={input} onClose={() => { if (!busy) { setRenaming(false); link.current?.focus() } }}
      footer={<><button type="button" disabled={busy} onClick={() => { setRenaming(false); link.current?.focus() }} className="rounded-lg px-3 py-2 text-sm hover:bg-surface-soft">取消</button>
        <button type="submit" form={`rename-${item.id}`} disabled={busy || !name.trim()} className="rounded-lg bg-ink px-4 py-2 text-sm text-white disabled:opacity-40">{busy ? '保存中…' : '保存'}</button></>}>
      <form id={`rename-${item.id}`} onSubmit={(event) => { event.preventDefault(); if (name.trim()) void save({ title: name.trim() }) }}>
        <label className="block text-sm" htmlFor={`name-${item.id}`}>会话名称</label>
        <input ref={input} id={`name-${item.id}`} value={name} maxLength={100} disabled={busy}
          onChange={(event) => setName(event.target.value)} className="mt-2 w-full rounded-lg border border-line bg-surface px-3 py-2 text-sm outline-none focus:border-line-strong" />
        {error && <p role="alert" className="mt-2 text-sm text-negative">{error}</p>}
      </form>
    </Dialog>, document.body)}
  </>
}
