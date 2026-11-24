import { Check, ChevronDown, Loader2 } from 'lucide-react'
import { useEffect, useRef } from 'react'
import { MenuPopover } from '@/components/ui/MenuPopover'
import { cn } from '@/lib/utils'
import type { ImageEditSelection, ImagePage } from './api'

export function ImageDeckPagePicker({ pages, page, selections, onSelect }: {
  pages: ImagePage[]
  page?: ImagePage
  selections: ImageEditSelection[]
  onSelect: (id: string) => void
}) {
  return (
    <div className="image-deck-page-picker">
      <MenuPopover label="选择幻灯片页面" align="left" className="image-deck-page-menu"
        trigger={({ open, toggle }) => <button type="button" aria-label="选择页面" title={page ? `第 ${page.position} 页 · ${page.title}` : '页面预览'}
          aria-haspopup="menu" aria-expanded={open} disabled={!pages.length} onClick={toggle} className="image-deck-page-trigger">
          <span className="truncate">{page ? `${page.position}. ${page.title}` : '页面预览'}</span><ChevronDown className="size-3.5 shrink-0 text-ink-muted" />
        </button>}>
        {({ close }) => <PageList pages={pages} page={page} selections={selections} onSelect={(id) => { onSelect(id); close() }} />}
      </MenuPopover>
    </div>
  )
}

function PageList({ pages, page, selections, onSelect }: {
  pages: ImagePage[]
  page?: ImagePage
  selections: ImageEditSelection[]
  onSelect: (id: string) => void
}) {
  const current = useRef<HTMLButtonElement>(null)
  useEffect(() => { current.current?.scrollIntoView({ block: 'nearest' }) }, [])
  return (
    <div className="max-h-[min(60vh,520px)] overflow-y-auto p-2">
      <p className="px-2 py-2 text-xs text-ink-muted">页面 · 共 {pages.length} 页</p>
      {pages.map((item) => {
        const count = selections.filter((selection) => selection.pageId === item.id).length
        return <button key={item.id} ref={page?.id === item.id ? current : undefined} type="button" role="menuitem"
          aria-label={`第 ${item.position} 页：${item.title}`} aria-current={page?.id === item.id ? 'page' : undefined}
          onClick={() => onSelect(item.id)} className={cn('flex w-full items-center gap-3 rounded-lg p-2 text-left hover:bg-surface-soft', page?.id === item.id && 'bg-surface-soft')}>
          <span className="relative grid aspect-video w-20 shrink-0 place-items-center overflow-hidden rounded border border-line bg-surface-soft text-xs text-ink-muted">
            {item.url ? <img src={item.url} loading="lazy" alt="" className="size-full object-contain" /> : item.status === 'generating' ? <Loader2 className="size-4 animate-spin" /> : item.position}
          </span>
          <span className="min-w-0 flex-1"><span className="block truncate text-xs">{item.position}. {item.title}</span>
            {(count > 0 || item.status === 'failed' || item.status === 'awaiting_review') && <span className={cn('mt-1 block text-[11px] text-ink-muted', item.status === 'failed' && 'text-negative', item.status === 'awaiting_review' && 'text-warning')}>
              {[count ? `${count} 处选区` : '', item.status === 'failed' ? '需要重试' : item.status === 'awaiting_review' ? '待复核' : ''].filter(Boolean).join(' · ')}
            </span>}
          </span>
          {page?.id === item.id && <Check className="size-3.5 shrink-0 text-ink-muted" />}
        </button>
      })}
    </div>
  )
}
