import { ArrowLeft, ArrowRight, Image as ImageIcon, Maximize2, Minimize2, StickyNote } from 'lucide-react'
import { useEffect, useRef, useState, type ReactNode } from 'react'
import { errorMessage } from '@/lib/errors'
import { ImageDeckCanvas } from './ImageDeckCanvas'
import { ImageDeckFilmstrip } from './ImageDeckFilmstrip'
import type { ImageEditSelection, ImagePage, ImageSelection } from './api'
import { pageImageUrl } from './api'
import { prefetchImages } from './imageResources'

/** The same presentation surface is used during generation and in history previews. */
export function ImageDeckPreview({ pages, page, onSelectPage, toolbarActions, banner, stageFallback, emptyState,
  notesPanel, notesOpen, notesDisabled, notesChanged, onToggleNotes, selecting = false, selections = [],
  currentSelections = [], disabled = true, onSelectRect = () => {}, onRemoveSelection = () => {},
}: {
  pages: ImagePage[]; page?: ImagePage; onSelectPage: (id: string) => void;
  toolbarActions: ReactNode; banner?: ReactNode; stageFallback?: ReactNode; emptyState?: ReactNode;
  notesPanel?: ReactNode; notesOpen: boolean; notesDisabled: boolean; notesChanged?: boolean;
  onToggleNotes: () => void; selecting?: boolean; selections?: ImageEditSelection[];
  currentSelections?: ImageEditSelection[]; disabled?: boolean;
  onSelectRect?: (rect: ImageSelection) => void; onRemoveSelection?: (id: string) => void;
}) {
  const pageIndex = pages.findIndex((item) => item.id === page?.id)
  const footer = useRef<HTMLElement>(null)
  const [fullscreen, setFullscreen] = useState(false)
  const [fullscreenError, setFullscreenError] = useState('')
  const stage = useRef<HTMLDivElement>(null)
  const [requiredWidth, setRequiredWidth] = useState(0)
  useEffect(() => {
    if (!stage.current) return
    const observer = new ResizeObserver(([entry]) => setRequiredWidth(entry.contentRect.width * window.devicePixelRatio))
    observer.observe(stage.current)
    return () => observer.disconnect()
  }, [])
  const original = fullscreen || selecting || (!!page?.display_assets && requiredWidth > page.display_assets.preview.width)
  useEffect(() => {
    prefetchImages([pages[pageIndex - 1], pages[pageIndex + 1]].filter((item): item is ImagePage => !!item?.url)
      .map((item) => pageImageUrl(item, fullscreen || selecting)))
    return () => prefetchImages([])
  }, [pages, pageIndex, fullscreen, selecting])
  useEffect(() => {
    const update = () => setFullscreen(document.fullscreenElement === footer.current?.closest('.workspace-preview'))
    document.addEventListener('fullscreenchange', update)
    return () => document.removeEventListener('fullscreenchange', update)
  }, [])
  const toggleFullscreen = async () => {
    setFullscreenError('')
    try {
      if (document.fullscreenElement) await document.exitFullscreen()
      else await footer.current?.closest('.workspace-preview')?.requestFullscreen()
    } catch (error) { setFullscreenError(errorMessage(error)) }
  }
  return <>
    <header className="image-deck-preview-toolbar">
      <h2 className="sr-only">页面预览</h2>
      <div className="flex shrink-0 items-center">
        <button type="button" aria-label="上一页" title="上一页" className="workspace-icon-button disabled:opacity-30"
          disabled={pageIndex <= 0} onClick={() => onSelectPage(pages[pageIndex - 1].id)}><ArrowLeft className="size-4" /></button>
        <button type="button" aria-label="下一页" title="下一页" className="workspace-icon-button disabled:opacity-30"
          disabled={pageIndex < 0 || pageIndex >= pages.length - 1} onClick={() => onSelectPage(pages[pageIndex + 1].id)}><ArrowRight className="size-4" /></button>
      </div>
      <div className="ml-auto flex shrink-0 items-center gap-1">{toolbarActions}</div>
    </header>
    {banner}
    {fullscreenError && <p role="alert" className="px-4 py-2 text-sm text-negative">{fullscreenError}</p>}
    <div ref={stage} className="image-deck-stage">
      {stageFallback ?? (page ? <div className="image-deck-frame overflow-hidden rounded-sm bg-white shadow-slide">
        {page.url ? <ImageDeckCanvas url={pageImageUrl(page, original)} title={page.title} selecting={selecting}
          selections={currentSelections} disabled={disabled} onRemove={onRemoveSelection} onSelect={onSelectRect} />
          : <div className="grid size-full place-items-center p-5 text-center text-ink-muted">
            <div className="flex max-w-sm flex-col items-center gap-3"><ImageIcon className="size-8 opacity-40" /><p className="text-sm leading-6">页面尚未生成</p></div>
          </div>}
      </div> : emptyState)}
    </div>
    {notesPanel}
    {!!pages.length && <ImageDeckFilmstrip pages={pages} page={page} selections={selections} onSelect={onSelectPage} />}
    <footer ref={footer} className="image-deck-preview-footer">
      <button type="button" disabled={notesDisabled} aria-label="演讲备注" aria-expanded={notesOpen} aria-controls={notesOpen ? 'image-deck-notes' : undefined}
        onClick={onToggleNotes} className="flex items-center gap-1.5 rounded-md px-2 py-1 text-xs text-ink-muted hover:bg-surface-soft disabled:opacity-35">
        <StickyNote className="size-3.5" />备注{notesChanged && <span aria-label="有未保存的备注" className="size-1.5 rounded-full bg-accent" />}
      </button>
      <span aria-label="当前页码" className="image-deck-page-count">{pageIndex >= 0 ? pageIndex + 1 : 0} / {pages.length}</span>
      <button type="button" aria-label={fullscreen ? '退出全屏预览' : '全屏预览'} title={fullscreen ? '退出全屏预览' : '全屏预览'}
        className="workspace-icon-button ml-auto" onClick={() => void toggleFullscreen()}>
        {fullscreen ? <Minimize2 className="size-4" /> : <Maximize2 className="size-4" />}
      </button>
    </footer>
  </>
}
