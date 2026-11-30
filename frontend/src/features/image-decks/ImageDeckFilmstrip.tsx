import { useEffect, useRef, useState } from 'react'
import { Loader2 } from 'lucide-react'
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
            <span className={cn('relative block aspect-video overflow-hidden rounded-md border bg-white', page?.id === item.id ? 'border-accent ring-2 ring-accent/15' : 'border-line hover:border-ink-muted')}>
              {item.url ? <Thumbnail key={item.display_assets?.thumbnail.url ?? item.url} url={item.display_assets?.thumbnail.url ?? item.url} /> : (
                <span className="grid aspect-video place-items-center text-[11px] text-ink-muted">
                  尚无页面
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

function Thumbnail({ url }: { url: string }) {
  const [status, setStatus] = useState<'loading' | 'ready' | 'failed'>('loading')
  const [attempt, setAttempt] = useState(0)
  return <>
    <img key={attempt} src={url} alt="" loading="lazy" decoding="async" className="size-full object-contain"
      onLoad={() => setStatus('ready')} onError={() => setStatus('failed')} />
    {status === 'loading' && <span className="absolute inset-0 grid place-items-center bg-surface-soft" aria-label="正在加载缩略图"><Loader2 className="size-4 animate-spin text-ink-muted" /></span>}
    {status === 'failed' && <span role="button" tabIndex={0} className="absolute inset-0 grid place-items-center bg-surface-soft text-[10px] text-negative"
      onClick={(event) => { event.stopPropagation(); setStatus('loading'); setAttempt((value) => value + 1) }}
      onKeyDown={(event) => { if (event.key === 'Enter' || event.key === ' ') { event.preventDefault(); event.stopPropagation(); setStatus('loading'); setAttempt((value) => value + 1) } }}>加载失败，重试</span>}
  </>
}
