import { Loader2 } from 'lucide-react'
import { useEffect, useRef } from 'react'
import { cn } from '@/lib/utils'
import type { ImageEditSelection, ImagePage } from './api'

export function ImageDeckFilmstrip({ pages, page, selections, onSelect }: {
  pages: ImagePage[]
  page?: ImagePage
  selections: ImageEditSelection[]
  onSelect: (id: string) => void
}) {
  const selected = useRef<HTMLButtonElement>(null)
  useEffect(() => { selected.current?.scrollIntoView({ block: 'nearest', inline: 'nearest' }) }, [page?.id])
  return (
    <nav aria-label="幻灯片缩略图" className="image-deck-page-filmstrip">
      {pages.map((item) => {
        const count = selections.filter((selection) => selection.pageId === item.id).length
        return (
          <button key={item.id} ref={page?.id === item.id ? selected : undefined} type="button"
            aria-label={`第 ${item.position} 页：${item.title}`} aria-current={page?.id === item.id ? 'page' : undefined}
            onClick={() => onSelect(item.id)} className="image-deck-page-thumbnail">
            <span className={cn('relative block overflow-hidden rounded-md border bg-white', page?.id === item.id ? 'border-accent ring-2 ring-accent/15' : 'border-line hover:border-ink-muted')}>
              {item.url ? <img src={item.url} alt="" loading="lazy" className="aspect-video w-full object-contain" /> : (
                <span className="grid aspect-video place-items-center text-[11px] text-ink-muted">
                  {item.status === 'generating' ? <Loader2 className="size-4 animate-spin" /> : item.status === 'failed' ? '需要重试' : '等待生成'}
                </span>
              )}
              <span className="absolute bottom-1 left-1 rounded bg-ink/70 px-1 text-[10px] text-white">{item.position}</span>
              {count > 0 && <span className="absolute right-1 top-1 rounded bg-accent px-1 text-[10px] text-white">{count} 处</span>}
              {item.status === 'failed' && <span aria-label="生成失败" className="absolute right-1 top-1 size-2 rounded-full bg-negative" />}
              {item.status === 'awaiting_review' && <span className="absolute right-1 top-1 rounded bg-warning px-1 text-[10px] text-white">待复核</span>}
            </span>
            <span className={cn('mt-1.5 block truncate text-[11px]', page?.id === item.id ? 'text-accent' : 'text-ink-muted')}>{item.title}</span>
          </button>
        )
      })}
    </nav>
  )
}
