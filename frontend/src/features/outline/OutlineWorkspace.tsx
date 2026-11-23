import { Check, GripVertical, Loader2, Plus, RefreshCw, Sparkles, Trash2, X } from 'lucide-react'
import {
  type ReactNode,
  type Ref,
  useEffect,
  useImperativeHandle,
  useMemo,
  useRef,
  useState,
} from 'react'
import { WorkbenchHeader } from '@/components/WorkbenchHeader'
import { Button } from '@/components/ui/Button'
import {
  useGenerateOutline,
  useCancelOutline,
  useOutline,
  useRefitOutlinePage,
  useUpdateOutline,
} from '@/features/outline/api'
import { outlineRequestErrorMessage } from '@/features/outline/errors'
import { OutlineExecutionView } from '@/features/outline/OutlineExecutionView'
import {
  INITIAL_REVIEW_STATUS,
  type OutlineReviewHandle,
  type OutlineReviewStatus,
} from '@/features/outline/review'
import type { Outline, OutlinePage } from '@/features/outline/types'
import { useConfirmAndGenerate } from '@/features/outline/useConfirmAndGenerate'
import { useOutlineProgress } from '@/features/outline/useOutlineProgress'
import { useUpdateProject } from '@/features/projects/api'
import { PAGE_COUNT_RANGE, type ProjectDetail } from '@/features/projects/types'
import { moveItem, useDragSort } from '@/hooks/useDragSort'
import { errorMessage } from '@/lib/errors'
import { cn } from '@/lib/utils'
import { themeList } from '@/render/design'
import { ThemeCover } from '@/render/ThemeCover'
import { TravelPanel } from '@/features/travel/TravelPanel'

const MAX_KEY_POINTS = 5
const MIN_KEY_POINTS = 2
const NARRATIVE_LABELS = {
  cover: '封面',
  executive_summary: '执行摘要',
  performance: '表现与现状',
  driver: '原因分析',
  risk: '风险与挑战',
  action: '行动计划',
  decision: '决策建议',
  supporting: '支撑说明',
  summary: '总结',
}
const NON_VISUAL_LABELS = {
  narrative: '定性分析',
  kpi: '关键指标',
  table: '表格',
  actions: '行动计划表',
}
const VISUAL_LABELS = {
  auto: '默认图表',
  photo: '真实照片',
  illustration: 'AI 插图',
  line: '折线图',
  pie: '饼图',
  bar: '条形图',
  column: '柱状图',
  timeline: '时间线',
  flow: '流程图',
  financial_table: '财务表',
  waterfall: '瀑布图',
  combo_chart: '组合图',
}
type VisualType = keyof typeof VISUAL_LABELS
type NonVisualKind = keyof typeof NON_VISUAL_LABELS
type OutlineModeValue = `visual:${VisualType}` | `evidence:${NonVisualKind}`

const VISUAL_TO_EVIDENCE: Record<VisualType, OutlinePage['evidence_kind']> = {
  auto: 'chart',
  photo: 'narrative',
  illustration: 'narrative',
  line: 'trend',
  pie: 'composition',
  bar: 'comparison',
  column: 'comparison',
  timeline: 'timeline',
  flow: 'flow',
  financial_table: 'chart',
  waterfall: 'chart',
  combo_chart: 'chart',
}
const REFIT_VISUAL_TYPES = new Set<VisualType>(['auto', 'line', 'pie', 'bar', 'column'])

export function OutlineWorkspace({
  project,
  reviewRef,
  onReviewStatusChange,
}: {
  project: ProjectDetail
  reviewRef?: Ref<OutlineReviewHandle>
  onReviewStatusChange?: (status: OutlineReviewStatus) => void
}) {
  const outlineQuery = useOutline(project.id)
  const generate = useGenerateOutline(project.id)
  const cancel = useCancelOutline(project.id)
  const outline = outlineQuery.data ?? null
  const progress = useOutlineProgress(project.id, outline?.status === 'generating', outline?.job_id)
  const [executionJobId, setExecutionJobId] = useState<string | null>(null)
  const snapshot = outline?.execution ?? null
  const streamed = progress.event?.execution
  const execution =
    streamed && (!snapshot || Date.parse(streamed.updated_at) > Date.parse(snapshot.updated_at))
      ? streamed
      : snapshot

  if (outlineQuery.isPending) {
    return (
      <Shell title={project.title}>
        <CenterCard>
          <Loader2 className="mx-auto size-5 animate-spin text-ink-muted" />
          <p className="mt-4 text-[15px] text-ink-muted">正在读取大纲…</p>
        </CenterCard>
      </Shell>
    )
  }

  const reviewing = outline?.status === 'draft'
  const showExecution = !reviewing || executionJobId === (outline.job_id ?? outline.id)
  return (
    <>
      {reviewing && (
        <div className={showExecution ? 'hidden' : 'contents'}>
          <OutlineEditor
            key={outline.job_id ?? outline.id}
            project={project}
            outline={outline}
            reviewRef={reviewRef}
            onReviewStatusChange={onReviewStatusChange}
            onReviewExecution={() => setExecutionJobId(outline.job_id ?? outline.id)}
          />
        </div>
      )}
      {showExecution && (
        <Shell title={project.title} plain>
          <OutlineExecutionView
            project={project}
            outline={outline}
            execution={execution}
            connectionError={progress.connectionError}
            queryError={outlineQuery.error}
            refreshing={outlineQuery.isFetching}
            onRefresh={() => void outlineQuery.refetch()}
            onRetry={() => {
              cancel.reset()
              generate.mutate()
            }}
            retryPending={generate.isPending}
            requestError={cancel.error ?? generate.error}
            onCancel={() => {
              generate.reset()
              cancel.mutate()
            }}
            cancelPending={cancel.isPending}
            onContinue={() => setExecutionJobId(null)}
          />
        </Shell>
      )}
    </>
  )
}

function OutlineEditor({
  project,
  outline,
  onReviewExecution,
  reviewRef,
  onReviewStatusChange,
}: {
  project: ProjectDetail
  outline: Outline
  onReviewExecution: () => void
  reviewRef?: Ref<OutlineReviewHandle>
  onReviewStatusChange?: (status: OutlineReviewStatus) => void
}) {
  const [pages, setPages] = useState<OutlinePage[]>(outline.pages)
  const [blueprint, setBlueprint] = useState(outline.blueprint)
  const [themeId, setThemeId] = useState(project.theme_id)
  const target = project.page_count
  const skillMode = project.generation_method !== 'native'
  const pageLimit = project.generation_method === 'baoyu-slide-deck' ? 30 : PAGE_COUNT_RANGE.max
  const isTopicProject = project.sources.some((source) => source.kind === 'topic')

  const save = useUpdateOutline(project.id)
  const refit = useRefitOutlinePage(project.id)
  const updateProject = useUpdateProject(project.id)
  const regenerate = useGenerateOutline(project.id)
  const launch = useConfirmAndGenerate(project.id, project.generation_method)
  const [starting, setStarting] = useState(false)
  const startingRef = useRef(false)
  const [refitPageId, setRefitPageId] = useState<string | null>(null)
  const [refitError, setRefitError] = useState<Record<string, string>>({})

  useEffect(() => setPages(outline.pages), [outline.pages, outline.revision])
  useEffect(() => setBlueprint(outline.blueprint), [outline.blueprint, outline.revision])

  const dirty = useMemo(
    () =>
      JSON.stringify(pages) !== JSON.stringify(outline.pages) ||
      JSON.stringify(blueprint) !== JSON.stringify(outline.blueprint),
    [outline.pages, pages, blueprint, outline.blueprint],
  )
  const countValid = pages.length === target
  const incomplete = pages.some((page) => pageIncomplete(page, skillMode))
  // 刚点「+ 要点」的空行：暂停 autosave，避免 normalize 后空行被立刻清掉
  const draftingPoint = pages.some((page) =>
    page.key_points.some((point) => point.trim().length === 0),
  )
  const persisting = save.isPending || updateProject.isPending || refit.isPending
  const autosave = useAutosave({
    skillMode,
    blueprint,
    revision: outline.revision,
    pages,
    pageCount: target,
    dirty,
    draftingPoint,
    // 页数不一致时仍保存：先对齐 page_count，避免增删页后改动卡在「待保存」
    enabled: dirty && !incomplete && !draftingPoint && !starting && !refit.isPending,
    saving: persisting,
    save: async ({ revision, pages: nextPages }) => {
      try {
        if (nextPages.length !== target) {
          await updateProject.mutateAsync({ page_count: nextPages.length })
        }
        await save.mutateAsync({ revision, pages: nextPages, blueprint })
        save.reset()
        updateProject.reset()
        launch.reset()
      } catch {
        // 失败信息由 actionError 统一展示
      }
    },
  })

  const blockedReason = starting
    ? '正在确认方案并启动生成…'
    : regenerate.isPending
      ? '正在重新规划方案…'
      : persisting
        ? '正在保存大纲改动…'
        : incomplete || draftingPoint
          ? '请先在右侧补全每页标题、目标和至少两条要点'
          : dirty
            ? '右侧大纲有改动，保存后可确认方案'
            : null

  useEffect(() => {
    onReviewStatusChange?.({ busy: blockedReason !== null, confirming: starting, blockedReason })
  }, [blockedReason, starting, onReviewStatusChange])

  useEffect(
    () => () => {
      onReviewStatusChange?.(INITIAL_REVIEW_STATUS)
    },
    [onReviewStatusChange],
  )

  const drag = useDragSort((from, to) => setPages((current) => moveItem(current, from, to)))

  const changePage = (index: number, next: OutlinePage) =>
    setPages((current) => current.map((page, i) => (i === index ? next : page)))

  const refitPage = (
    index: number,
    evidenceKind: 'trend' | 'chart',
    visualType: VisualType,
    optimisticPage: OutlinePage,
  ) => {
    if (skillMode) return
    const current = pages[index]
    if (visualType === 'photo' || visualType === 'illustration') return
    if (!current?.id) return
    const previous = current
    setRefitError((errors) => {
      const next = { ...errors }
      delete next[current.id as string]
      return next
    })
    setPages((currentPages) =>
      currentPages.map((page, i) =>
        i === index
          ? {
              ...optimisticPage,
              planning_notes: ['正在根据来源材料重构图表页面…'],
            }
          : page,
      ),
    )
    setRefitPageId(current.id)
    refit.mutate(
      {
        pageId: current.id,
        revision: outline.revision,
        evidenceKind,
        visualType,
      },
      {
        onSuccess: () => setRefitPageId(null),
        onError: (error) => {
          setRefitPageId(null)
          setPages((currentPages) =>
            currentPages.map((page) => (page.id === previous.id ? previous : page)),
          )
          setRefitError((errors) => ({
            ...errors,
            [previous.id as string]: errorMessage(error),
          }))
        },
      },
    )
  }

  const changePageMode = (index: number, value: OutlineModeValue) => {
    if (skillMode) return
    const page = pages[index]
    if (!page) return
    const next = applyModeChoice(page, value)
    const visualType = value.startsWith('visual:')
      ? (value.slice('visual:'.length) as VisualType)
      : null
    if (
      visualType != null &&
      !isTopicProject &&
      REFIT_VISUAL_TYPES.has(visualType) &&
      (page.evidence?.length ?? 0) === 0
    ) {
      refitPage(index, visualType === 'line' ? 'trend' : 'chart', visualType, next)
      return
    }
    changePage(index, next)
  }

  const startGeneration = async () => {
    if (startingRef.current) return
    if (incomplete || draftingPoint || persisting || regenerate.isPending) {
      throw new Error(blockedReason ?? '请等待方案准备完成后再确认')
    }
    startingRef.current = true
    setStarting(true)
    try {
      // 页数被用户改过时先对齐目标，再走确认+生成
      if (!countValid) {
        await updateProject.mutateAsync({ page_count: pages.length })
      }
      // 对话和右侧按钮共用此入口，保留本地选择的主题与最新大纲。
      await launch.mutateAsync({
        revision: outline.revision,
        ...(dirty ? { pages: normalizePages(pages, skillMode), blueprint } : {}),
        ...(themeId === project.theme_id ? {} : { themeId }),
      })
    } finally {
      startingRef.current = false
      setStarting(false)
    }
  }

  useImperativeHandle(reviewRef, () => ({ confirm: startGeneration }))

  const actionError = launch.error ?? save.error ?? updateProject.error ?? regenerate.error
  const actionErrorMessage = regenerate.error
    ? outlineRequestErrorMessage(regenerate.error)
    : errorMessage(actionError)

  return (
    <Shell
      title={project.title}
      meta={
        <span
          className={cn(
            'shrink-0 rounded-full px-2 py-0.5 text-[13px] font-medium tabular-nums',
            countValid ? 'bg-surface-soft text-ink-muted' : 'bg-warning/12 text-warning',
          )}
        >
          {project.page_count_mode === 'auto'
            ? `${pages.length} 页 · AI 规划`
            : `${pages.length} / ${target} 页`}
        </span>
      }
      actions={
        <>
          <span className="workspace-header-meta mr-1 hidden whitespace-nowrap text-sm text-ink-muted sm:inline">
            {autosave}
          </span>
          <Button
            variant="ghost"
            size="sm"
            aria-label="重新生成"
            title="重新生成大纲"
            disabled={regenerate.isPending || starting || persisting}
            onClick={() => {
              launch.reset()
              save.reset()
              updateProject.reset()
              regenerate.mutate()
            }}
          >
            <RefreshCw className={cn('size-3.5', regenerate.isPending && 'animate-spin')} />
            <span className="workspace-action-label hidden sm:inline">重新生成</span>
          </Button>
          <Button
            size="sm"
            disabled={incomplete || draftingPoint || starting || persisting || regenerate.isPending}
            onClick={() =>
              void startGeneration().catch(() => {
                /* actionError 显示具体原因 */
              })
            }
          >
            {starting ? (
              <Loader2 className="size-4 animate-spin" />
            ) : (
              <Sparkles className="size-4" />
            )}
            {starting
              ? '启动中…'
              : project.generation_method === 'codex-ppt'
                ? project.page_count_mode === 'auto'
                  ? '确认方案并生成样张'
                  : '生成代表样张'
                : project.page_count_mode === 'auto'
                  ? '确认方案并生成 PPT'
                  : '生成 PPT'}
          </Button>
        </>
      }
    >
      <div className="outline-editor-grid">
        <div className="min-w-0">
          {outline.execution && (
            <div className="mb-5 flex flex-wrap items-center gap-x-4 gap-y-2 border-b border-line pb-4 text-sm text-ink-muted">
              <span className="inline-flex items-center gap-1.5 text-positive">
                <Check className="size-4" />
                已生成并保存 {outline.pages.length} 页大纲
              </span>
              {outline.execution.stages.some((stage) => stage.status === 'partial') && (
                <span className="text-warning">旅行资料仍有待核实项</span>
              )}
              <button className="text-accent hover:underline" onClick={onReviewExecution}>
                查看生成记录
              </button>
            </div>
          )}
          {project.report_brief?.scenario === 'travel_plan' && <TravelPanel project={project} />}
          <div className="mb-5">
            <h2 className="text-xl font-semibold tracking-tight">确认大纲</h2>
            <p className="mt-1.5 text-[15px] text-ink-muted">
              改标题、改要点、增删页、拖拽排序，改完自动保存。确认后开始生成 16:9 页面。
            </p>
          </div>

          {project.page_count_mode === 'auto' && (
            <section className="mb-5 rounded-2xl border border-accent/20 bg-accent-soft/40 p-5">
              <h3 className="flex items-center gap-2 text-[15px] font-semibold">
                <Sparkles className="size-4 text-accent" />
                AI 页数方案 · {pages.length} 页
              </h3>
              {blueprint?.page_count_reason && (
                <p className="mt-2 text-sm leading-6 text-ink-soft">
                  {blueprint.page_count_reason}
                </p>
              )}
              <p className="mt-2 text-sm leading-6 text-ink-muted">
                下方是逐页设计。可以直接增删页、调整要点，或在左侧补充要求重新规划；确认后再生成
                PPT。
              </p>
            </section>
          )}

          {actionError && (
            <p
              role="alert"
              className="mb-4 rounded-xl bg-negative/8 px-4 py-3 text-[15px] text-negative"
            >
              {actionErrorMessage}
            </p>
          )}

          {blueprint && (
            <section className="mb-5 rounded-2xl border border-line bg-surface p-5">
              <h3 className="text-[15px] font-semibold">
                {skillMode ? '整套叙事主线' : '整套汇报主线'}
              </h3>
              <label className="mt-3 block text-sm text-ink-muted">
                核心判断
                <textarea
                  value={blueprint.core_message ?? ''}
                  maxLength={300}
                  rows={2}
                  aria-label="整套核心判断"
                  onChange={(event) =>
                    setBlueprint({
                      ...blueprint,
                      core_message: event.target.value,
                    })
                  }
                  className="mt-1 w-full rounded-lg border border-line bg-surface p-2 text-[15px] text-ink"
                />
              </label>
              <p className="mt-2 text-[15px] text-ink-soft">{blueprint.narrative?.join(' → ')}</p>
              <label className="mt-3 block text-sm text-ink-muted">
                {skillMode ? '总结或行动' : '决策诉求'}
                <input
                  value={blueprint.decision_request ?? ''}
                  maxLength={300}
                  aria-label={skillMode ? '整套总结或行动' : '整套决策诉求'}
                  onChange={(event) =>
                    setBlueprint({
                      ...blueprint,
                      decision_request: event.target.value,
                    })
                  }
                  className="mt-1 w-full rounded-lg border border-line bg-surface p-2 text-[15px] text-ink"
                />
              </label>
            </section>
          )}

          <ol className="flex flex-col gap-3">
            {pages.map((page, index) => (
              <PageCard
                key={page.id}
                page={page}
                skillMode={skillMode}
                index={index}
                dragProps={drag.itemProps(index)}
                dragOver={drag.overIndex === index}
                dragging={drag.draggingIndex === index}
                canRemove={pages.length > PAGE_COUNT_RANGE.min}
                onChange={(next) => changePage(index, next)}
                onModeChange={(value) => changePageMode(index, value)}
                refitting={refitPageId === page.id}
                refitError={page.id ? refitError[page.id] : undefined}
                onRemove={() => setPages((current) => current.filter((_, i) => i !== index))}
              />
            ))}
          </ol>

          {pages.length < pageLimit && (
            <button
              type="button"
              onClick={() =>
                setPages((current) => [...current, blankPage(current.length + 1, skillMode)])
              }
              className="mt-3 flex w-full items-center justify-center gap-1.5 rounded-2xl border border-dashed border-line-strong py-3.5 text-[15px] text-ink-muted transition-colors hover:border-accent hover:text-accent"
            >
              <Plus className="size-4" />
              添加一页
            </button>
          )}

          {!countValid && (
            <p className="mt-3 text-center text-sm text-ink-muted">
              页数已改为 {pages.length}，保存时会同步目标页数。
            </p>
          )}
          {pages.length === PAGE_COUNT_RANGE.min && (
            <p className="mt-3 text-center text-sm text-ink-muted">
              最少 {PAGE_COUNT_RANGE.min} 页。
            </p>
          )}
          {incomplete && (
            <p className="mt-3 text-center text-sm text-warning">
              每页都需要标题、目标和至少两条要点。
            </p>
          )}
          {draftingPoint && (
            <p className="mt-3 text-center text-sm text-ink-muted">填写或删除空要点后自动保存。</p>
          )}
        </div>

        <aside className="outline-theme-list">
          {project.generation_method !== 'native' ? (
            <div className="space-y-3 rounded-2xl border border-line bg-surface p-4 text-sm">
              <h3 className="font-semibold">图片式页面风格</h3>
              <p>{project.skill_style}</p>
              <p className="leading-6 text-ink-muted">
                {project.generation_method === 'codex-ppt'
                  ? '确认大纲后，先生成并确认一页代表样张，再生成整份。'
                  : '确认大纲后，按所选风格生成完整页面图片。'}
              </p>
            </div>
          ) : (
            <>
              <div>
                <h3 className="text-[15px] font-semibold tracking-tight">外观</h3>
                <p className="mt-1 text-sm text-ink-muted">
                  决定成品的字体、配色与气质；切换后点「生成 PPT」时生效
                </p>
              </div>
              {themeList.map((theme) => (
                <button
                  key={theme.id}
                  type="button"
                  aria-pressed={theme.id === themeId}
                  onClick={() => setThemeId(theme.id)}
                  className={cn(
                    'group overflow-hidden rounded-2xl border bg-surface text-left transition-all',
                    theme.id === themeId
                      ? 'border-accent shadow-card ring-1 ring-accent'
                      : 'border-line hover:border-line-strong hover:shadow-card',
                  )}
                >
                  <ThemeCover theme={theme} title={project.title} />
                  <div className="flex items-center gap-2 px-3 py-2.5">
                    <span className="flex-1 truncate text-[15px] font-medium">{theme.name}</span>
                    {theme.id === themeId && <Check className="size-3.5 shrink-0 text-accent" />}
                  </div>
                </button>
              ))}
              {project.report_brief?.scenario !== 'travel_plan' && (
                <p className="mt-1 text-sm leading-relaxed text-ink-muted">
                  配图会自动匹配；素材不可用时会退化为纯文字版式，不会留下空位。
                </p>
              )}
            </>
          )}
        </aside>
      </div>
    </Shell>
  )
}

function PageCard({
  page,
  skillMode,
  index,
  dragProps,
  dragOver,
  dragging,
  canRemove,
  onChange,
  onModeChange,
  refitting,
  refitError,
  onRemove,
}: {
  page: OutlinePage
  skillMode: boolean
  index: number
  dragProps: Record<string, unknown>
  dragOver: boolean
  dragging: boolean
  canRemove: boolean
  onChange: (page: OutlinePage) => void
  onModeChange: (value: OutlineModeValue) => void
  refitting: boolean
  refitError?: string
  onRemove: () => void
}) {
  const keyPoints = page.key_points

  const changePoint = (pointIndex: number, value: string) => {
    const next = [...keyPoints]
    next[pointIndex] = value
    onChange({ ...page, key_points: next })
  }

  return (
    <li
      {...dragProps}
      id={`outline-page-${page.id}`}
      className={cn(
        'group relative rounded-2xl border bg-surface px-4 py-4 transition-all',
        dragOver ? 'border-accent' : 'border-line hover:shadow-card',
        dragging && 'opacity-50',
      )}
    >
      <div className="flex items-start gap-3">
        <span className="mt-0.5 flex items-center gap-1 text-ink-muted">
          <GripVertical className="size-4 cursor-grab opacity-0 transition-opacity group-hover:opacity-100" />
          <span className="w-5 text-[15px] font-semibold tabular-nums">{index + 1}</span>
        </span>

        <div className="min-w-0 flex-1">
          <input
            aria-label={`第 ${index + 1} 页标题`}
            value={page.title}
            maxLength={100}
            onChange={(event) => onChange({ ...page, title: event.target.value })}
            className="w-full rounded-lg bg-transparent px-1.5 py-1 text-[15px] font-semibold tracking-tight transition-colors hover:bg-surface-soft focus:bg-surface-soft focus:outline-none"
          />
          <textarea
            aria-label={`第 ${index + 1} 页目标`}
            value={page.objective}
            rows={2}
            maxLength={300}
            placeholder="这一页要让人明白什么"
            onChange={(event) => onChange({ ...page, objective: event.target.value })}
            className="mt-1 w-full resize-none rounded-lg bg-transparent px-1.5 py-1 text-[15px] leading-relaxed text-ink-muted transition-colors hover:bg-surface-soft focus:bg-surface-soft focus:text-ink-soft focus:outline-none"
          />

          {!skillMode && (
            <div className="my-2 flex flex-wrap gap-2 text-sm">
              <select
                aria-label={`第 ${index + 1} 页叙事职责`}
                value={page.narrative_role ?? 'supporting'}
                onChange={(event) =>
                  onChange({
                    ...page,
                    narrative_role: event.target.value as OutlinePage['narrative_role'],
                  })
                }
                className="rounded-lg border border-line bg-surface p-2"
              >
                {Object.entries(NARRATIVE_LABELS).map(([value, label]) => (
                  <option key={value} value={value}>
                    {label}
                  </option>
                ))}
              </select>
              <select
                aria-label={`第 ${index + 1} 页表达方式或图表类型`}
                value={modeValue(page)}
                disabled={refitting}
                onChange={(event) => onModeChange(event.target.value as OutlineModeValue)}
                className="rounded-lg border border-line bg-surface p-2"
              >
                <optgroup label="视觉表达">
                  {Object.entries(VISUAL_LABELS).map(([value, label]) => (
                    <option key={value} value={`visual:${value}`}>
                      {label}
                    </option>
                  ))}
                </optgroup>
                <optgroup label="其他表达">
                  {Object.entries(NON_VISUAL_LABELS).map(([value, label]) => (
                    <option key={value} value={`evidence:${value}`}>
                      {label}
                    </option>
                  ))}
                </optgroup>
              </select>
            </div>
          )}
          {!skillMode &&
            (page.visual_type === 'photo' ||
              page.visual_type === 'illustration' ||
              page.image_plan) && (
              <div className="mb-3 grid gap-2 sm:grid-cols-2">
                <label className="text-sm text-ink-muted">
                  配图对象
                  <input
                    value={page.image_plan?.subject ?? page.visual ?? page.title}
                    maxLength={120}
                    aria-label={`第 ${index + 1} 页配图对象`}
                    onChange={(event) =>
                      onChange({
                        ...page,
                        visual: event.target.value,
                        image_plan: {
                          ...page.image_plan,
                          subject: event.target.value,
                          queries: [],
                          source: page.visual_type === 'illustration' ? 'generated' : 'stock',
                          require_real: page.visual_type !== 'illustration',
                          purpose: 'subject',
                        },
                      })
                    }
                    className="mt-1 w-full rounded-md border border-line bg-surface px-2 py-1.5 text-[15px]"
                  />
                </label>
                <label className="text-sm text-ink-muted">
                  检索关键词
                  <input
                    value={(page.image_plan?.queries ?? []).join(', ')}
                    maxLength={480}
                    aria-label={`第 ${index + 1} 页配图检索关键词`}
                    onChange={(event) =>
                      onChange({
                        ...page,
                        image_plan: {
                          ...page.image_plan,
                          subject: page.image_plan?.subject ?? page.visual ?? page.title,
                          queries: event.target.value.split(/[,，]/).slice(0, 4),
                          source: page.visual_type === 'illustration' ? 'generated' : 'stock',
                          require_real: page.visual_type !== 'illustration',
                          purpose: 'subject',
                        },
                      })
                    }
                    className="mt-1 w-full rounded-md border border-line bg-surface px-2 py-1.5 text-[15px]"
                  />
                </label>
              </div>
            )}
          {!skillMode && refitting && (
            <p className="mb-2 rounded-lg bg-accent/8 px-3 py-2 text-sm text-accent">
              AI 正在根据来源数据重构当前页面…
            </p>
          )}
          {!skillMode && refitError && (
            <p className="mb-2 rounded-lg bg-warning/8 px-3 py-2 text-sm text-warning">
              {refitError}
            </p>
          )}
          <input
            aria-label={`第 ${index + 1} 页核心观点`}
            value={page.key_message ?? ''}
            maxLength={200}
            placeholder="本页唯一需要观众记住的观点"
            onChange={(event) => onChange({ ...page, key_message: event.target.value })}
            className="mb-2 w-full rounded-lg border border-line px-2 py-1.5 text-[15px]"
          />
          {skillMode && (
            <label className="mb-3 block text-sm text-ink-muted">
              视觉构想
              <textarea
                aria-label={`第 ${index + 1} 页视觉构想`}
                value={page.visual ?? ''}
                rows={2}
                maxLength={120}
                placeholder="用什么画面或构图表达这一页"
                onChange={(event) => onChange({ ...page, visual: event.target.value || null })}
                className="mt-1 w-full rounded-lg border border-line bg-surface p-2 text-[15px] text-ink"
              />
            </label>
          )}
          {!skillMode && (page.planning_notes?.length ?? 0) > 0 && (
            <ul className="mb-2 rounded-lg bg-warning/8 p-3 text-sm text-warning">
              {page.planning_notes?.map((note, i) => (
                <li key={i}>{note}</li>
              ))}
            </ul>
          )}
          {!skillMode && (page.evidence?.length ?? 0) > 0 && (
            <details className="mb-3 text-sm text-ink-muted">
              <summary className="cursor-pointer">查看支撑证据（{page.evidence?.length}）</summary>
              {page.evidence?.map((item, i) => (
                <blockquote key={i} className="mt-2 border-l-2 border-line pl-3">
                  <span className="font-medium">
                    {item.source_ref} {item.period} {item.scope}
                  </span>
                  <p className="mt-1">{item.quote}</p>
                </blockquote>
              ))}
            </details>
          )}
          <ul className="mt-1.5 flex flex-col gap-0.5">
            {keyPoints.map((point, pointIndex) => (
              <li key={pointIndex} className="flex items-center gap-2">
                <span className="size-1.5 shrink-0 rounded-full bg-accent/70" />
                <input
                  aria-label={`第 ${index + 1} 页要点 ${pointIndex + 1}`}
                  value={point}
                  maxLength={200}
                  onChange={(event) => changePoint(pointIndex, event.target.value)}
                  className="min-w-0 flex-1 rounded-lg bg-transparent px-1.5 py-1 text-[15px] text-ink-soft transition-colors hover:bg-surface-soft focus:bg-surface-soft focus:outline-none"
                />
                {keyPoints.length > MIN_KEY_POINTS && (
                  <button
                    type="button"
                    aria-label={`删除第 ${index + 1} 页要点 ${pointIndex + 1}`}
                    onClick={() =>
                      onChange({
                        ...page,
                        key_points: keyPoints.filter((_, i) => i !== pointIndex),
                      })
                    }
                    className="grid size-5 shrink-0 place-items-center rounded-md text-ink-muted/70 transition-all hover:bg-surface-soft hover:text-negative"
                  >
                    <X className="size-3" />
                  </button>
                )}
              </li>
            ))}
          </ul>

          {keyPoints.length < MAX_KEY_POINTS && (
            <button
              type="button"
              onClick={() => onChange({ ...page, key_points: [...keyPoints, ''] })}
              className="mt-1 ml-3.5 text-sm text-ink-muted transition-colors hover:text-accent"
            >
              + 要点
            </button>
          )}
        </div>

        {canRemove && (
          <button
            type="button"
            aria-label={`删除第 ${index + 1} 页`}
            onClick={onRemove}
            className="grid size-7 shrink-0 place-items-center rounded-lg text-ink-muted/70 transition-all hover:bg-negative/8 hover:text-negative"
          >
            <Trash2 className="size-3.5" />
          </button>
        )}
      </div>
    </li>
  )
}

/** 大纲改动自动落库；同一时刻只允许一个保存在飞，避免 revision 撞车 */
function useAutosave({
  skillMode,
  blueprint,
  revision,
  pages,
  pageCount,
  dirty,
  draftingPoint,
  enabled,
  save,
  saving,
}: {
  skillMode: boolean
  blueprint: Outline['blueprint']
  revision: number
  pages: OutlinePage[]
  pageCount: number
  dirty: boolean
  draftingPoint: boolean
  enabled: boolean
  save: (input: { revision: number; pages: OutlinePage[] }) => void | Promise<void>
  saving: boolean
}): string {
  const savedOnceRef = useRef(false)
  const saveRef = useRef(save)
  saveRef.current = save

  useEffect(() => {
    if (!dirty || !enabled || saving) return
    const timer = window.setTimeout(() => {
      savedOnceRef.current = true
      void saveRef.current({ revision, pages: normalizePages(pages, skillMode) })
    }, 900)
    return () => window.clearTimeout(timer)
  }, [dirty, enabled, saving, pages, revision, pageCount, blueprint, skillMode])

  if (saving) return '保存中…'
  if (dirty && draftingPoint) return '编辑中…'
  if (dirty) return '待保存'
  return savedOnceRef.current ? '已保存' : ''
}

function Shell({
  title,
  meta,
  actions,
  children,
  plain = false,
}: {
  title: string
  meta?: ReactNode
  actions?: ReactNode
  children: ReactNode
  plain?: boolean
}) {
  return (
    <div className="preview-outline-editor">
      <WorkbenchHeader title={title} meta={meta}>
        {actions}
      </WorkbenchHeader>
      <div className={cn('flex-1', plain ? 'bg-surface' : 'bg-canvas')}>{children}</div>
    </div>
  )
}

function CenterCard({ children }: { children: ReactNode }) {
  return (
    <div className="mx-auto max-w-lg px-6 py-24">
      <div className="rounded-3xl border border-line bg-surface px-8 py-10 text-center shadow-card">
        {children}
      </div>
    </div>
  )
}

function modeValue(page: OutlinePage): OutlineModeValue {
  const visualType = page.visual_type ?? 'auto'
  if (visualType !== 'auto') return `visual:${visualType}`

  switch (page.evidence_kind) {
    case 'trend':
      return 'visual:line'
    case 'composition':
      return 'visual:pie'
    case 'timeline':
      return 'visual:timeline'
    case 'flow':
      return 'visual:flow'
    case 'comparison':
      return `visual:${inferAutoChartType(page) ?? 'auto'}`
    case 'chart':
      return `visual:${inferAutoChartType(page) ?? 'auto'}`
    case 'kpi':
    case 'table':
    case 'actions':
      return `evidence:${page.evidence_kind}`
    default:
      return 'evidence:narrative'
  }
}

function inferAutoChartType(page: OutlinePage): VisualType | null {
  const evidence = page.evidence ?? []
  const categories = uniqueFilled(evidence.map((item) => evidenceCategory(item)))
  if (categories.length >= 2) {
    return categories.some((category) => category.length > 8) ? 'bar' : 'column'
  }
  const periods = uniqueFilled(evidence.map((item) => item.period))
  if (periods.length >= 2) return 'line'
  return null
}

function evidenceCategory(item: NonNullable<OutlinePage['evidence']>[number]): string {
  return String((item as { category?: string }).category ?? '')
}

function uniqueFilled(values: string[]): string[] {
  return Array.from(new Set(values.map((value) => value.trim()).filter(Boolean)))
}

function applyModeChoice(page: OutlinePage, value: OutlineModeValue): OutlinePage {
  if (value.startsWith('visual:')) {
    const visualType = value.slice('visual:'.length) as VisualType
    return {
      ...page,
      visual_type: visualType,
      evidence_kind: VISUAL_TO_EVIDENCE[visualType],
      visual: ['photo', 'illustration'].includes(visualType) ? page.visual || page.title : null,
      image_plan: ['photo', 'illustration'].includes(visualType)
        ? {
            subject: page.image_plan?.subject ?? page.visual ?? page.title,
            queries: page.image_plan?.queries ?? [],
            source: visualType === 'photo' ? 'stock' : 'generated',
            require_real: visualType === 'photo',
            purpose: page.page_role === 'cover' ? 'cover' : 'subject',
          }
        : null,
      layout_id: ['photo', 'illustration'].includes(visualType) ? 'image-right' : page.layout_id,
      planning_notes: [],
    }
  }

  const evidenceKind = value.slice('evidence:'.length) as NonVisualKind
  return {
    ...page,
    visual_type: 'auto',
    evidence_kind: evidenceKind,
    visual: null,
    image_plan: null,
    planning_notes: [],
  }
}

/** 新页给可用的占位内容而不是空白：空标题、空目标在服务端是非法的 */
function blankPage(index: number, skillMode: boolean): OutlinePage {
  const page: OutlinePage = {
    id: crypto.randomUUID(),
    title: `第 ${index} 页`,
    objective: '这一页要说明的结论',
    key_points: ['要点一', '要点二'],
    source_refs: [],
    layout_id: 'bullets',
    page_role: 'content',
    key_message: '',
    narrative_role: 'supporting',
    evidence_kind: 'narrative',
    visual_type: 'auto',
  }
  if (skillMode) return page
  return {
    ...page,
    evidence: [],
    planning_notes: [],
  }
}

/** 去掉空白要点再落库，避免生成时出现空条目 */
function normalizePages(pages: OutlinePage[], skillMode: boolean): OutlinePage[] {
  return pages.map((page) => ({
    ...(skillMode ? skillContentPage(page) : page),
    title: page.title.trim(),
    objective: page.objective.trim(),
    key_points: page.key_points.map((point) => point.trim()).filter((point) => point.length > 0),
    ...(!skillMode
      ? {
          image_plan: page.image_plan
            ? {
                ...page.image_plan,
                subject: page.image_plan.subject.trim(),
                queries: page.image_plan.queries.map((query) => query.trim()).filter(Boolean),
              }
            : page.image_plan,
        }
      : {}),
  }))
}

function skillContentPage(page: OutlinePage): OutlinePage {
  return {
    id: page.id,
    title: page.title,
    objective: page.objective,
    key_message: page.key_message,
    key_points: page.key_points,
    source_refs: page.source_refs,
    page_role: page.page_role,
    visual: page.visual,
    layout_id: 'bullets',
    // Shared API compatibility only; the backend excludes these from Skill planning.
    narrative_role: 'supporting',
    evidence_kind: 'narrative',
    visual_type: 'auto',
  }
}

function pageIncomplete(page: OutlinePage, skillMode: boolean): boolean {
  const points = page.key_points.filter((point) => point.trim().length > 0)
  return (
    page.title.trim().length === 0 ||
    page.objective.trim().length === 0 ||
    points.length < MIN_KEY_POINTS ||
    (!skillMode && page.image_plan != null && !page.image_plan.subject.trim())
  )
}
