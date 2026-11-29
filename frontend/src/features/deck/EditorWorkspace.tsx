import { projectTitle } from '@/features/projects/title'
import { ActiveTaskStopButton } from '@/features/agents/ForceStopButton'
import {
  AlertTriangle,
  Image as ImageIcon,
  LayoutTemplate,
  Loader2,
  Monitor,
  Palette,
  X,
} from 'lucide-react'
import { useEffect, useMemo, useState } from 'react'
import { WorkspaceLayout, ConversationHeader, PreviewToggle } from '@/components/WorkspaceLayout'
import { ConversationLog } from '@/components/ConversationLog'
import { ConversationTurn } from '@/components/ConversationTurn'
import { ActivityDisclosure } from '@/features/agents/ExecutionActivity'
import { useExecutionDisclosure } from '@/features/agents/useExecutionDisclosure'
import { ProjectBrief } from '@/components/ProjectConversation'
import { AiEditPanel } from '@/features/deck/AiEditPanel'
import { useOutline } from '@/features/outline/api'
import { Button } from '@/components/ui/Button'
import {
  useCancelDeck,
  useDeck,
  useDeleteSlide,
  useDuplicateSlide,
  useGenerateDeck,
  useInsertSlide,
  useReorderSlides,
} from '@/features/deck/api'
import { DeleteSlideDialog } from '@/features/deck/DeleteSlideDialog'
import { imageCoverage } from '@/features/deck/cache'
import { EditorHeaderActions } from '@/features/deck/EditorHeaderActions'
import { EditorRail } from '@/features/deck/EditorRail'
import type { BlockSelection, RailTab } from '@/features/deck/editorTypes'
import { ZOOM_STEPS } from '@/features/deck/editorTypes'
import { EmptyStage } from '@/features/deck/EmptyStage'
import { ExportDialog } from '@/features/deck/ExportDialog'
import { PptxPreviewActivity } from '@/features/deck/PptxPreview'
import { Filmstrip } from '@/features/deck/Filmstrip'
import { PresentMode } from '@/features/deck/PresentMode'
import { RelayoutDock } from '@/features/deck/RelayoutPanel'
import { SlideStage } from '@/features/deck/SlideStage'
import { useDeckProgress } from '@/features/deck/useDeckProgress'
import type { ProjectDetail } from '@/features/projects/types'
import { TravelResultStatus } from '@/features/travel/TravelPanel'
import { errorMessage } from '@/lib/errors'
import { resolveTheme, type ThemeOverrides } from '@/render/themeOverrides'

/**
 * 编辑工作台：生成中就能进来，完成一页看一页。
 * 所有高频动作（改文字、切页、AI、演示、导出）都不离开这一屏。
 */
export function EditorWorkspace({ project }: { project: ProjectDetail }) {
  const deckQuery = useDeck(project.id)
  const deck = deckQuery.data
  const slides = deck?.slides ?? []
  // deck.status 是主信号；project.status 只覆盖「已入队但页仍 pending / 页间空隙」。
  // deck 已 ready 时不再信过期的 project.generating，避免顶栏卡在「取消生成」。
  const generating =
    deck?.status === 'generating' ||
    (project.status === 'generating' &&
      (deck == null ||
        (deck.status !== 'ready' &&
          deck.slides.some(
            (slide) => slide.status === 'pending' || slide.status === 'generating',
          ))))
  const progress = useDeckProgress(project.id, generating)
  const theme = resolveTheme(project.theme_id, (project.theme_overrides ?? {}) as ThemeOverrides)

  const generate = useGenerateDeck(project.id)
  const cancel = useCancelDeck(project.id)
  const reorder = useReorderSlides(project.id)
  const insertSlide = useInsertSlide(project.id)
  const duplicateSlide = useDuplicateSlide(project.id)
  const deleteSlide = useDeleteSlide(project.id)

  const [activeId, setActiveId] = useState<string | null>(null)
  const [scrollRequest, setScrollRequest] = useState<{ id: string; nonce: number } | null>(null)
  const [selection, setSelection] = useState<BlockSelection | null>(null)
  const [rail, setRail] = useState<RailTab | null>(null)
  const [relayoutOpen, setRelayoutOpen] = useState(false)
  const [zoomIndex, setZoomIndex] = useState(2)
  const [view, setView] = useState<'preview' | 'outline'>('preview')
  const outline = useOutline(project.id)
  const [presenting, setPresenting] = useState(false)
  const [exporting, setExporting] = useState(false)
  const [removingId, setRemovingId] = useState<string | null>(null)

  // 用 id 串做依赖：deck 每次轮询都会换掉数组身份，但选中页不该因此跳走
  const slideIdsKey = slides.map((slide) => slide.id).join('|')
  // 块增删 / AI 改结构时页 id 不变，需按页单独跟踪 block id 集合。
  // 依赖 deck?.slides（而非 slides）：避免 `?? []` 每轮新引用触发无意义重算
  const blockIdsBySlide = useMemo(() => {
    const index = new Map<string, Set<string>>()
    for (const slide of deck?.slides ?? []) {
      index.set(slide.id, new Set(slide.blocks.map((block) => block.id)))
    }
    return index
  }, [deck?.slides])
  useEffect(() => {
    const ids = slideIdsKey ? slideIdsKey.split('|') : []
    setActiveId((current) => (current && ids.includes(current) ? current : (ids[0] ?? null)))
  }, [slideIdsKey])

  useEffect(() => {
    setSelection((current) => {
      if (!current) return null
      // 选中的块可能已被删除或被 AI 改结构换掉，此时连页选中一并清空
      if (!blockIdsBySlide.get(current.slideId)?.has(current.blockId)) return null
      return current
    })
  }, [blockIdsBySlide])

  useEffect(() => {
    if (!activeId) return
    setSelection((current) => (current && current.slideId !== activeId ? null : current))
  }, [activeId])

  useEffect(() => {
    setRelayoutOpen(false)
  }, [activeId])

  const focusSlide = (id: string) => {
    setActiveId(id)
    setScrollRequest({ id, nonce: Date.now() })
  }

  // 整页操作会重排页序，成功后跳到后端指定的那一页（新页，或删除后的邻页）
  const focusResult = (result: { slide_id?: string | null }) => {
    if (result.slide_id) focusSlide(result.slide_id)
  }

  const active = slides.find((slide) => slide.id === activeId) ?? null
  const removing = slides.find((slide) => slide.id === removingId) ?? null
  const pageBusy = insertSlide.isPending || duplicateSlide.isPending || deleteSlide.isPending
  const ready = progress.event?.ready ?? deck?.ready ?? 0
  const failed = progress.event?.failed ?? deck?.failed ?? 0
  const total = progress.event?.total ?? deck?.total ?? 0
  const images = deck ? imageCoverage(deck) : null
  const incompleteImages =
    images &&
    (images.failed > 0 ||
      images.duplicates > 0 ||
      (!images.pending && (images.missing > 0 || images.ready < images.minimum)))
  const actionError =
    generate.error ??
    cancel.error ??
    reorder.error ??
    insertSlide.error ??
    duplicateSlide.error ??
    deleteSlide.error

  const activity = useExecutionDisclosure(`deck:${project.id}`)
  const state = generating || generate.isPending ? 'running' : deck?.status === 'ready' ? 'completed' : failed ? 'failed' : deck?.status ?? 'waiting_user'
  const execution = <ConversationTurn status={state} progress={`正在生成页面，已完成 ${ready} / ${total} 页。`}
    activity={<ActivityDisclosure status={state} active={generating} open={activity.open} onOpenChange={activity.onOpenChange}>
      <ol className="space-y-2 text-xs text-ink-muted">{slides.map((slide, index) => <li key={slide.id}>
        第 {index + 1} 页 · {slide.title} · {slide.status === 'ready' ? '已完成' : slide.status === 'failed' ? '未完成' : slide.status === 'generating' ? '生成中' : '等待生成'}
        {slide.blocks.flatMap((block) => block.type === 'image' && (block.image_error || block.image_status === 'queued')
          ? <p key={block.id} className={block.image_error ? 'mt-1 text-negative' : 'mt-1'}>配图：{block.image_error || '任务已提交，等待配图结果。'}</p> : [])}
      </li>)}</ol>
    </ActivityDisclosure>}>
    {generating && <div className="flex flex-wrap items-center gap-3">
      <Button variant="ghost" size="sm" disabled={cancel.isPending} onClick={() => cancel.mutate()}>{cancel.isPending ? '正在取消…' : '取消生成'}</Button>
      <ActiveTaskStopButton projectId={project.id} active />
    </div>}
    {!generating && (failed > 0 || deck?.status === 'partial') && <Button variant="ghost" size="sm" disabled={generate.isPending} onClick={() => generate.mutate({ regenerateAll: false })}>继续生成未完成页面</Button>}
    {!generating && images && total > 0 && project.report_brief?.scenario !== 'travel_plan' && (
        <div
          role="status"
          className="flex shrink-0 flex-wrap items-center gap-x-4 gap-y-1 border-b border-line bg-surface px-5 py-1.5 text-sm text-ink-muted"
        >
          <span className="inline-flex items-center gap-1.5 tabular-nums">
            <ImageIcon className="size-3.5" />
            配图 {images.ready} / {Math.max(images.planned, images.minimum)} 张
          </span>
          {images.pending > 0 && (
            <span className="inline-flex items-center gap-1.5">
              <Loader2 className="size-3 animate-spin" />
              {images.pending} 张处理中
            </span>
          )}
          {incompleteImages && (
            <button
              type="button"
              className="inline-flex items-center gap-1.5 text-negative hover:underline"
              onClick={() => {
                const target =
                  slides.find(
                    (slide) =>
                      slide.status === 'ready' &&
                      slide.blocks.some(
                        (block) =>
                          block.type === 'image' && (!block.url || block.image_status === 'failed'),
                      ),
                  ) ?? active
                if (target) focusSlide(target.id)
                setRail('image')
              }}
            >
              <AlertTriangle className="size-3.5" />
              {images.failed
                ? `${images.failed} 张失败`
                : images.duplicates
                  ? '存在重复配图'
                  : '配图未达标'}
            </button>
          )}
        </div>
      )}
      {project.report_brief?.scenario === 'travel_plan' && (
        <TravelResultStatus
          projectId={project.id}
          missingImages={
            slides
              .flatMap((slide) => slide.blocks)
              .filter(
                (block) =>
                  block.type === 'image' && (!block.url || block.image_status === 'failed'),
              ).length
          }
        />
      )}

      {actionError && (
        <p role="alert" className="bg-negative/8 px-5 py-2 text-[15px] text-negative">
          {errorMessage(actionError)}
        </p>
      )}
  </ConversationTurn>

  return (
    <WorkspaceLayout
      initialPane="chat"
      chat={
        <>
          <ConversationHeader
            title={projectTitle(project)}
            showStatus={false}
            stage={generating ? 2 : deck?.status === 'ready' ? 3 : 2}
            busy={generating || generate.isPending}
            error={!generating && failed > 0}
            detail={
              generating
                ? `已生成 ${ready} / ${total} 页`
                : failed > 0
                  ? `${failed} 页生成失败，可重试`
                  : deck?.status === 'ready'
                    ? `已生成 ${total} 页，可以编辑和导出`
                    : '等待生成页面'
            }
          />
          {active ? (
            <AiEditPanel
              projectId={project.id}
              slide={active}
              locked={generating}
              onSelectSlide={focusSlide}
              intro={
                <>
                  <ProjectBrief
                    project={project}
                    outline={outline.data}
                    ready={!generating && deck?.status === 'ready'}
                  />
                  {execution}
                  <PptxPreviewActivity projectId={project.id} deck={deck} />
                </>
              }
            />
          ) : (
            <ConversationLog projectId={project.id}>
              <ProjectBrief project={project} outline={outline.data} />
              {execution}
              <PptxPreviewActivity projectId={project.id} deck={deck} />
              <p className="mt-6 text-sm leading-6 text-ink-muted">
                页面生成后，可以在这里继续修改。
              </p>
            </ConversationLog>
          )}
        </>
      }
    >
      <header className="workspace-panel-header">
        <Monitor className="size-4 shrink-0 text-accent" />
        <h2 className="min-w-0 flex-1 truncate text-base font-semibold">演示文稿预览</h2>
        <EditorHeaderActions slides={slides} generatePending={generating || generate.isPending}
          onPresent={() => setPresenting(true)} onExport={() => setExporting(true)}
          onRegenerateAll={() => generate.mutate({ regenerateAll: true })} />
        <PreviewToggle placement="preview" />
      </header>
      <div className="flex h-11 shrink-0 items-center gap-4 border-b border-line bg-white px-4 text-sm">
        {(['preview', 'outline'] as const).map((value) => (
          <button
            key={value}
            type="button"
            aria-pressed={view === value}
            onClick={() => setView(value)}
            className={`h-full border-b-2 px-1 ${view === value ? 'border-ink font-medium' : 'border-transparent text-ink-muted'}`}
          >
            {value === 'preview' ? '预览' : '大纲'}
          </button>
        ))}
        <div className="ml-auto flex items-center gap-1">
          {(
            [
              { tab: 'theme', icon: Palette, label: '主题' },
              { tab: 'layout', icon: LayoutTemplate, label: '版式' },
              { tab: 'image', icon: ImageIcon, label: '图片' },
            ] as const
          ).map(({ tab, icon: Icon, label }) => (
            <button
              key={tab}
              type="button"
              aria-label={label}
              title={label}
              aria-pressed={rail === tab}
              disabled={!active}
              onClick={() => {
                setView('preview')
                setRelayoutOpen(false)
                setRail((current) => (current === tab ? null : tab))
              }}
              className={`flex items-center gap-1.5 rounded-md px-2 py-1.5 ${rail === tab ? 'bg-surface-soft text-ink' : 'text-ink-muted hover:text-ink'}`}
            >
              <Icon className="size-3.5" />
              <span className="workspace-tool-label">{label}</span>
            </button>
          ))}
          {rail && (
            <button
              type="button"
              className="workspace-icon-button"
              aria-label="关闭编辑面板"
              onClick={() => setRail(null)}
            >
              <X className="size-3.5" />
            </button>
          )}
        </div>
      </div>
      {view === 'outline' && (
        <div className="conversation-scroll space-y-3">
          <h3 className="mb-5 text-lg font-semibold">演示大纲</h3>
          {outline.data?.pages.map((page, index) => (
            <button
              key={page.id ?? index}
              type="button"
              onClick={() => {
                if (slides[index]) focusSlide(slides[index].id)
                setView('preview')
              }}
              className="block w-full rounded-xl border border-line bg-white p-4 text-left hover:border-line-strong"
            >
              <span className="mr-3 text-sm text-accent">{String(index + 1).padStart(2, '0')}</span>
              <span className="text-[15px] font-medium">{page.title}</span>
              <ul className="mt-2 pl-7 text-sm leading-6 text-ink-muted">
                {page.key_points.map((point, i) => (
                  <li key={i}>{point}</li>
                ))}
              </ul>
            </button>
          ))}
          {!outline.data?.pages.length && <p className="text-sm text-ink-muted">暂无大纲内容</p>}
        </div>
      )}
      <div className={`min-h-0 flex-1 flex-col ${view === 'preview' ? 'flex' : 'hidden'}`}>
        <div className="flex min-h-0 min-w-0 flex-1">
          {slides.length === 0 ? (
            <EmptyStage
              pending={generate.isPending || deckQuery.isPending}
              onGenerate={() => generate.mutate({ regenerateAll: false })}
            />
          ) : (
            <SlideStage
              projectId={project.id}
              slides={slides}
              activeId={activeId}
              scrollRequest={scrollRequest}
              theme={theme}
              locked={generating}
              zoom={ZOOM_STEPS[zoomIndex]}
              canZoomOut={zoomIndex > 0}
              canZoomIn={zoomIndex < ZOOM_STEPS.length - 1}
              selection={selection}
              onSelectionChange={setSelection}
              onActiveChange={setActiveId}
              onOpenRelayout={() => {
                setRelayoutOpen(true)
                setRail(null)
              }}
              onZoom={(delta) =>
                setZoomIndex((current) =>
                  Math.min(Math.max(current + delta, 0), ZOOM_STEPS.length - 1),
                )
              }
            />
          )}

          {active && relayoutOpen && active.layout_mode === 'flex' && (
            <RelayoutDock
              projectId={project.id}
              slide={active}
              theme={theme}
              open={relayoutOpen}
              disabled={generating || active.status !== 'ready'}
              onClose={() => setRelayoutOpen(false)}
            />
          )}

          {active && (
            <EditorRail
              project={project}
              slide={active}
              theme={theme}
              tab={rail}
              locked={generating}
              selectedBlockId={selection?.slideId === active.id ? selection.blockId : null}
              onTab={(next) => {
                setRelayoutOpen(false)
                setRail((current) => (current === next ? null : next))
              }}
              onOpenRelayout={() => {
                setRelayoutOpen(true)
                setRail(null)
              }}
            />
          )}
        </div>
        {slides.length > 0 && (
          <Filmstrip
            projectId={project.id}
            slides={slides}
            theme={theme}
            activeId={activeId}
            locked={generating}
            busy={pageBusy}
            onSelect={focusSlide}
            onReorder={reorder.mutate}
            onInsert={(afterSlideId) =>
              insertSlide.mutate(afterSlideId, { onSuccess: focusResult })
            }
            onDuplicate={(slideId) => duplicateSlide.mutate(slideId, { onSuccess: focusResult })}
            onDelete={setRemovingId}
          />
        )}
        <footer className="flex h-8 shrink-0 items-center justify-between border-t border-line px-4 text-[12px] text-ink-muted">
          <span>{slides.length} 页 · 16:9</span>
          <span>改动自动保存</span>
        </footer>
      </div>

      {presenting && (
        <PresentMode
          slides={slides.filter((slide) => slide.status === 'ready')}
          theme={theme}
          startIndex={Math.max(
            0,
            slides
              .filter((slide) => slide.status === 'ready')
              .findIndex((slide) => slide.id === activeId),
          )}
          onClose={() => setPresenting(false)}
        />
      )}

      {exporting && deck && (
        <ExportDialog
          projectId={project.id}
          deck={deck}
          onClose={() => setExporting(false)}
          onLocate={focusSlide}
        />
      )}

      {removing && (
        <DeleteSlideDialog
          slide={removing}
          slideCount={slides.length}
          pending={deleteSlide.isPending}
          onClose={() => setRemovingId(null)}
          onConfirm={() =>
            deleteSlide.mutate(removing.id, {
              onSuccess: (result) => {
                setRemovingId(null)
                focusResult(result)
              },
            })
          }
        />
      )}
    </WorkspaceLayout>
  )
}
