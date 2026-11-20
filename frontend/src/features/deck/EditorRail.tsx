import { X } from 'lucide-react'
import type { RailTab } from '@/features/deck/editorTypes'
import { ImagePanel } from '@/features/deck/ImagePanel'
import { LayoutPanel } from '@/features/deck/LayoutPanel'
import { ThemePanel } from '@/features/deck/ThemePanel'
import type { DeckSlide } from '@/features/deck/types'
import type { ProjectDetail } from '@/features/projects/types'
import type { Theme } from '@/render/types'

export function EditorRail({
  project,
  slide,
  theme,
  tab,
  locked,
  selectedBlockId,
  onTab,
  onOpenRelayout,
}: {
  project: ProjectDetail
  slide: DeckSlide
  theme: Theme
  tab: RailTab | null
  locked: boolean
  selectedBlockId: string | null
  onTab: (tab: RailTab) => void
  onOpenRelayout: () => void
}) {
  const panelOpen = Boolean(tab)

  return (
    <div className="relative z-20 flex shrink-0">
      {panelOpen && (
        <aside className="editor-tool-panel scrollbar-slim absolute inset-y-0 right-0 w-[min(20rem,100vw)] overflow-y-auto border-l border-line bg-surface px-4 py-4 shadow-xl">
          <div className="mb-4 flex items-center justify-between">
            <span className="text-sm font-medium">
              {tab === 'theme' ? '演示主题' : tab === 'layout' ? '页面版式' : '页面图片'}
            </span>
            <button
              type="button"
              aria-label="关闭工具面板"
              onClick={() => tab && onTab(tab)}
              className="workspace-icon-button"
            >
              <X className="size-3.5" />
            </button>
          </div>
          {tab === 'theme' && <ThemePanel project={project} disabled={locked} />}
          {tab === 'layout' && (
            <LayoutPanel
              projectId={project.id}
              slide={slide}
              theme={theme}
              selectedBlockId={selectedBlockId}
              disabled={locked}
              onOpenRelayout={onOpenRelayout}
            />
          )}
          {tab === 'image' && (
            <ImagePanel
              projectId={project.id}
              slide={slide}
              disabled={locked || slide.status !== 'ready'}
            />
          )}
        </aside>
      )}
    </div>
  )
}
