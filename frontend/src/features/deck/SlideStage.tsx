import { AlertTriangle, ChevronLeft, ChevronRight } from 'lucide-react'
import { useEffect, useRef, useState } from 'react'
import type { BlockSelection } from '@/features/deck/editorTypes'
import { SlidePage } from '@/features/deck/SlidePage'
import type { DeckSlide } from '@/features/deck/types'
import { ZoomControls } from '@/features/deck/ZoomControls'
import type { Theme } from '@/render/types'

export function SlideStage({
  projectId,
  slides,
  activeId,
  scrollRequest,
  theme,
  locked,
  zoom,
  canZoomIn,
  canZoomOut,
  selection,
  onSelectionChange,
  onActiveChange,
  onOpenRelayout,
  onZoom,
}: {
  projectId: string
  slides: DeckSlide[]
  activeId: string | null
  scrollRequest: { id: string; nonce: number } | null
  theme: Theme
  locked: boolean
  zoom: number
  canZoomIn: boolean
  canZoomOut: boolean
  selection: BlockSelection | null
  onSelectionChange: (selection: BlockSelection | null) => void
  onActiveChange: (slideId: string) => void
  onOpenRelayout: () => void
  onZoom: (delta: 1 | -1) => void
}) {
  const scroller = useRef<HTMLDivElement>(null)
  const [fitWidth, setFitWidth] = useState<number | undefined>()
  const activeIndex = Math.max(
    0,
    slides.findIndex((slide) => slide.id === activeId),
  )
  const active = slides[activeIndex]
  const warnings = active?.issues.filter((issue) => issue.severity === 'warning') ?? []
  useEffect(() => {
    scroller.current?.scrollTo({ top: 0, left: 0 })
  }, [activeId, scrollRequest?.nonce])
  useEffect(() => {
    const node = scroller.current
    if (!node) return
    const measure = () =>
      setFitWidth(
        Math.max(
          160,
          Math.floor(Math.min(node.clientWidth - 48, ((node.clientHeight - 72) * 16) / 9)),
        ),
      )
    const observer = new ResizeObserver(measure)
    observer.observe(node)
    measure()
    return () => observer.disconnect()
  }, [])

  return (
    <div className="bg-stage flex min-h-0 min-w-0 flex-1 flex-col">
      <div ref={scroller} className="scrollbar-slim min-h-0 flex-1 overflow-auto">
        <div className="mx-auto flex min-h-full w-full max-w-[96rem] items-center justify-center px-4 py-6 sm:px-6">
          {/* 保持页面挂载以保留每页的撤销记录和正在提交的保存队列。 */}
          {slides.map((slide, index) => (
            <div
              key={slide.id}
              style={{ width: fitWidth, maxWidth: '100%' }}
              className={index === activeIndex ? 'shrink-0' : 'hidden'}
            >
              <SlidePage
                projectId={projectId}
                slide={slide}
                theme={theme}
                locked={locked}
                zoom={zoom}
                index={index}
                total={slides.length}
                active={index === activeIndex}
                selectedBlockId={selection?.slideId === slide.id ? selection.blockId : null}
                onSelectBlock={(blockId) =>
                  onSelectionChange(blockId ? { slideId: slide.id, blockId } : null)
                }
                onOpenRelayout={onOpenRelayout}
                bindEl={() => {}}
              />
            </div>
          ))}
        </div>
      </div>
      <footer className="flex h-12 shrink-0 items-center gap-3 px-4">
        <ZoomControls zoom={zoom} canZoomIn={canZoomIn} canZoomOut={canZoomOut} onZoom={onZoom} />
        <div className="ml-auto flex items-center gap-3">
          <button
            type="button"
            aria-label="上一页"
            disabled={activeIndex === 0}
            onClick={() => onActiveChange(slides[activeIndex - 1].id)}
            className="workspace-icon-button disabled:opacity-25"
          >
            <ChevronLeft className="size-4" />
          </button>
          <span className="text-sm text-ink-soft tabular-nums">
            {activeIndex + 1} / {slides.length}
          </span>
          <button
            type="button"
            aria-label="下一页"
            disabled={activeIndex >= slides.length - 1}
            onClick={() => onActiveChange(slides[activeIndex + 1].id)}
            className="workspace-icon-button disabled:opacity-25"
          >
            <ChevronRight className="size-4" />
          </button>
        </div>
        {warnings.length > 0 && (
          <span
            title={`${warnings.length} 处内容偏长`}
            className="flex items-center gap-1 text-sm text-warning"
          >
            <AlertTriangle className="size-3.5" />
            <span className="hidden xl:inline">{warnings.length} 处内容偏长</span>
          </span>
        )}
      </footer>
    </div>
  )
}
