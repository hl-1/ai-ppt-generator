import { Check, Circle, CircleAlert, Loader2, Monitor, PanelLeftOpen, PanelRight, Sparkles } from 'lucide-react'
import {
  type CSSProperties,
  type KeyboardEvent,
  type PointerEvent,
  type ReactNode,
  useContext,
  useEffect,
  useRef,
  useState,
} from 'react'
import { SidebarToggle } from '@/components/AppShell'
import { cn } from '@/lib/utils'
import { WorkspaceContext, type WorkspacePane } from './workspaceContext'

const CHAT_WIDTH_KEY = 'aippt.workspace.chat-width'
const PREVIEW_OPEN_KEY = 'aippt.workspace.preview-open'
const MOBILE_WORKSPACE = '(max-width: 767px)'
export function WorkspaceHeaderActions({ placement }: { placement: WorkspacePane }) {
  const workspace = useContext(WorkspaceContext)
  return workspace?.visibleActionPane === placement ? workspace.panelActions : null
}

export function PreviewToggle({ placement = 'chat', showLabel = false, onToggle }: { placement?: 'chat' | 'preview'; showLabel?: boolean; onToggle?: () => void }) {
  const workspace = useContext(WorkspaceContext)
  if (!workspace || !workspace.previewAvailable || (placement === 'chat' && workspace.previewOpen)) return null
  const label = workspace.previewOpen ? '收起预览' : '展开预览'
  return (
    <button
      type="button"
      className={cn('workspace-preview-toggle', showLabel ? 'workspace-preview-menu-toggle' : 'workspace-icon-button')}
      aria-label={label}
      role={showLabel ? 'menuitem' : undefined}
      title={label}
      aria-expanded={workspace.previewOpen}
      aria-controls="workspace-preview"
      onClick={() => { workspace.togglePreview(); onToggle?.() }}
    >
      <PanelRight className="size-4.5" />
      {showLabel && label}
    </button>
  )
}

function widthBounds(total: number) {
  const min = Math.min(300, total * 0.45)
  return { min, max: Math.max(min, total - 420) }
}

function clampWidth(width: number, total: number) {
  const { min, max } = widthBounds(total)
  return Math.min(max, Math.max(min, width))
}

export function WorkspaceLayout({
  chat,
  children,
  header,
  panelActions,
  initialPane = 'chat',
  chatLabel = '对话',
  paneRequest,
  previewAvailable = true,
}: {
  chat: ReactNode
  children: ReactNode
  header?: ReactNode
  panelActions?: ReactNode
  initialPane?: WorkspacePane
  chatLabel?: string
  paneRequest?: { pane: WorkspacePane; key: number }
  previewAvailable?: boolean
}) {
  const [pane, setPane] = useState(initialPane)
  const [mobile, setMobile] = useState(() => window.matchMedia(MOBILE_WORKSPACE).matches)
  const hasPanelActions = !!panelActions
  useEffect(() => {
    if (!hasPanelActions) return
    const media = window.matchMedia(MOBILE_WORKSPACE)
    const update = () => setMobile(media.matches)
    update()
    media.addEventListener('change', update)
    return () => media.removeEventListener('change', update)
  }, [hasPanelActions])
  const [previewOpen, setPreviewOpen] = useState(() => {
    try {
      return localStorage.getItem(PREVIEW_OPEN_KEY) !== 'false'
    } catch {
      return true
    }
  })
  useEffect(() => {
    if (paneRequest) {
      setPane(paneRequest.pane)
      if (paneRequest.pane === 'preview') setPreviewOpen(true)
    }
  }, [paneRequest])
  const focusPreviewToggle = useRef(false)
  const layoutRef = useRef<HTMLDivElement>(null)
  const chatRef = useRef<HTMLElement>(null)
  const dragRef = useRef<{ pointerId: number; startX: number; startWidth: number } | null>(null)
  const [resizing, setResizing] = useState(false)
  const [layoutWidth, setLayoutWidth] = useState(0)
  const [chatWidth, setChatWidth] = useState(340)
  const [preferredWidth, setPreferredWidth] = useState<number | null>(() => {
    try {
      const saved = Number(localStorage.getItem(CHAT_WIDTH_KEY))
      return Number.isFinite(saved) && saved > 0 ? saved : null
    } catch {
      return null
    }
  })

  useEffect(() => {
    try {
      localStorage.setItem(PREVIEW_OPEN_KEY, String(previewOpen))
    } catch {
      // Panel controls remain available without browser storage.
    }
    if (focusPreviewToggle.current) {
      focusPreviewToggle.current = false
      layoutRef.current
        ?.querySelector<HTMLButtonElement>(
          `.workspace-topbar .workspace-preview-toggle, ${previewOpen ? '.workspace-preview' : '.workspace-chat'} .workspace-preview-toggle`,
        )
        ?.focus()
    }
  }, [previewOpen])

  useEffect(() => {
    const layout = layoutRef.current
    const chat = chatRef.current
    if (!layout || !chat) return
    const measure = () => {
      setLayoutWidth(layout.clientWidth)
      setChatWidth(chat.getBoundingClientRect().width)
    }
    const observer = new ResizeObserver(measure)
    observer.observe(layout)
    observer.observe(chat)
    measure()
    return () => observer.disconnect()
  }, [])

  useEffect(() => {
    if (resizing) return
    try {
      if (preferredWidth === null) localStorage.removeItem(CHAT_WIDTH_KEY)
      else localStorage.setItem(CHAT_WIDTH_KEY, String(preferredWidth))
    } catch {
      // Resizing remains available when browser storage is disabled.
    }
  }, [preferredWidth, resizing])

  useEffect(() => {
    if (!resizing) return
    const { cursor, userSelect } = document.body.style
    document.body.style.cursor = 'col-resize'
    document.body.style.userSelect = 'none'
    const stop = () => {
      dragRef.current = null
      setResizing(false)
    }
    window.addEventListener('blur', stop)
    return () => {
      document.body.style.cursor = cursor
      document.body.style.userSelect = userSelect
      window.removeEventListener('blur', stop)
    }
  }, [resizing])

  const resize = (width: number) => {
    if (layoutRef.current) setPreferredWidth(clampWidth(width, layoutRef.current.clientWidth))
  }

  const startResize = (event: PointerEvent<HTMLDivElement>) => {
    if (event.button !== 0 || !chatRef.current) return
    event.preventDefault()
    event.currentTarget.focus()
    event.currentTarget.setPointerCapture(event.pointerId)
    dragRef.current = {
      pointerId: event.pointerId,
      startX: event.clientX,
      startWidth: chatRef.current.getBoundingClientRect().width,
    }
    setResizing(true)
  }

  const stopResize = (event: PointerEvent<HTMLDivElement>) => {
    if (dragRef.current?.pointerId !== event.pointerId) return
    dragRef.current = null
    setResizing(false)
    if (event.currentTarget.hasPointerCapture(event.pointerId)) {
      event.currentTarget.releasePointerCapture(event.pointerId)
    }
  }

  const handleResizeKey = (event: KeyboardEvent<HTMLDivElement>) => {
    const { min, max } = widthBounds(layoutWidth)
    const step = event.shiftKey ? 48 : 16
    if (event.key === 'ArrowLeft') resize(chatWidth - step)
    else if (event.key === 'ArrowRight') resize(chatWidth + step)
    else if (event.key === 'Home') resize(min)
    else if (event.key === 'End') resize(max)
    else return
    event.preventDefault()
  }

  const bounds = widthBounds(layoutWidth)
  const style =
    preferredWidth !== null && layoutWidth > 0
      ? ({
          '--workspace-chat-width': `${clampWidth(preferredWidth, layoutWidth)}px`,
        } as CSSProperties)
      : undefined

  return (
    <WorkspaceContext
      value={{
        previewOpen: previewAvailable && previewOpen,
        previewAvailable,
        visibleActionPane: previewAvailable && (mobile ? pane === 'preview' : previewOpen) ? 'preview' : 'chat',
        panelActions,
        showChat: () => setPane('chat'),
        togglePreview: () => {
          focusPreviewToggle.current = true
          setPreviewOpen((value) => !value)
        },
      }}
    >
      <div
        ref={layoutRef}
        className={cn('workspace-layout', header && 'workspace-layout-with-header')}
        data-mobile-pane={previewAvailable ? pane : 'chat'}
        data-preview-open={previewAvailable && previewOpen}
        data-preview-available={previewAvailable}
        data-resizing={resizing || undefined}
        style={style}
      >
        {header && <div className="workspace-topbar">{header}</div>}
        <div className="workspace-mobile-tabs">
          {!header && <SidebarToggle />}
          <button type="button" aria-pressed={pane === 'chat'} onClick={() => setPane('chat')}>
            <PanelLeftOpen className="size-3.5" />
            {chatLabel}
          </button>
          {previewAvailable && <button
            type="button"
            aria-pressed={pane === 'preview'}
            onClick={() => setPane('preview')}
          >
            <Monitor className="size-3.5" />
            预览
          </button>}
        </div>
        <section ref={chatRef} className="workspace-chat" aria-label={`创作${chatLabel}`}>
          {chat}
        </section>
        <div
          className="workspace-resizer"
          role="separator"
          aria-label={`调整${chatLabel}与预览区域宽度`}
          aria-orientation="vertical"
          aria-valuemin={Math.round(bounds.min)}
          aria-valuemax={Math.round(bounds.max)}
          aria-valuenow={Math.round(chatWidth)}
          aria-valuetext={`${chatLabel}区域宽度 ${Math.round(chatWidth)} 像素`}
          tabIndex={0}
          title="拖动调整宽度，双击恢复默认"
          onPointerDown={startResize}
          onPointerMove={(event) => {
            const drag = dragRef.current
            if (drag?.pointerId === event.pointerId) {
              resize(drag.startWidth + event.clientX - drag.startX)
            }
          }}
          onPointerUp={stopResize}
          onPointerCancel={stopResize}
          onLostPointerCapture={stopResize}
          onDoubleClick={() => setPreferredWidth(null)}
          onKeyDown={handleResizeKey}
        />
        <section id="workspace-preview" className="workspace-preview" aria-label="演示文稿工作区">
          {children}
        </section>
      </div>
    </WorkspaceContext>
  )
}

const STAGES = ['需求', '大纲', '生成', '完成'] as const

export function ConversationHeader({
  title,
  stage = 0,
  detail,
  busy = false,
  error = false,
  showStatus = stage !== 0,
  badge = "PPT",
}: {
  title: string
  stage?: 0 | 1 | 2 | 3
  detail?: string
  busy?: boolean
  error?: boolean
  showStatus?: boolean
  badge?: string | null
}) {
  const current = STAGES[stage]
  return (
    <>
      <header className="workspace-panel-header">
        <SidebarToggle />
        <h1 className="min-w-0 flex-1 break-words text-base font-semibold leading-5" title={title}>
          {title}
        </h1>
        {badge && <span className="rounded-md bg-surface-soft px-1.5 py-1 text-[12px] text-ink-muted">
          {badge}
        </span>}
        <WorkspaceHeaderActions placement="chat" />
        <PreviewToggle />
      </header>
      {showStatus && <div
        role="status"
        aria-label="创作状态"
        aria-live="polite"
        aria-atomic="true"
        className="workspace-status flex min-h-11 shrink-0 items-center gap-2 border-b border-line px-5 py-2 text-[13px]"
      >
        {error ? (
          <CircleAlert aria-hidden="true" className="size-3.5 shrink-0 text-negative" />
        ) : busy ? (
          <Loader2 aria-hidden="true" className="size-3.5 shrink-0 animate-spin text-accent" />
        ) : stage === 3 ? (
          <Check aria-hidden="true" className="size-3.5 shrink-0 text-positive" />
        ) : (
          <Circle aria-hidden="true" className="size-1.5 shrink-0 fill-current text-accent" />
        )}
        <span className={cn('shrink-0 font-medium', error ? 'text-negative' : 'text-ink')}>
          {current}
        </span>
        {detail && (
          <>
            <span aria-hidden="true" className="text-line-strong">·</span>
            <span className="min-w-0 truncate text-ink-muted" title={detail}>{detail}</span>
          </>
        )}
      </div>}
    </>
  )
}

export function AssistantMessage({ children, author = 'AI PPT' }: { children: ReactNode; author?: string }) {
  return (
    <div className="text-[15px] leading-7 text-ink-soft">
      <div className="mb-2 flex items-center gap-2 text-sm font-semibold text-ink">
        <span className="grid size-6 place-items-center rounded-md bg-ink text-white">
          <Sparkles className="size-3.5" />
        </span>
        {author}
      </div>
      <div className="pl-0.5">{children}</div>
    </div>
  )
}
