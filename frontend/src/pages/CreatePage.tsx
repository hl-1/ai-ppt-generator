import {
  ArrowRight,
  ArrowUp,
  Check,
  ClipboardType,
  FileUp,
  Loader2,
  Monitor,
  Palette,
  SlidersHorizontal,
  Sparkles,
  Type,
  X,
} from 'lucide-react'
import { type ChangeEvent, type DragEvent, useRef, useState } from 'react'
import { useNavigate } from 'react-router'
import { Button } from '@/components/ui/Button'
import { Dialog } from '@/components/ui/Dialog'
import {
  AssistantMessage,
  ConversationHeader,
  PreviewToggle,
  WorkspaceLayout,
} from '@/components/WorkspaceLayout'
import { getTheme, themeList } from '@/render/design'
import { ThemeCover } from '@/render/ThemeCover'
import { PillSelect } from '@/components/ui/PillSelect'
import { type DraftMode, useCreateDraft } from '@/features/projects/api'
import { DEFAULT_THEME_ID, PAGE_COUNT_OPTIONS, TONE_OPTIONS } from '@/features/projects/options'
import { ACCEPTED_UPLOAD, type ReportScenario, type Tone } from '@/features/projects/types'
import { errorMessage } from '@/lib/errors'
import { cn } from '@/lib/utils'
import { EMPTY_TRAVEL, TravelForm, type TravelConditions } from '@/features/travel/TravelForm'
import { GenerationPicker } from '@/features/image-decks/GenerationPicker'
import {
  METHOD_NAMES,
  type GenerationMethod,
  useGenerationMethods,
} from '@/features/image-decks/api'

const MODES: Array<{
  mode: DraftMode
  label: string
  icon: typeof Type
  hint: string
}> = [
  {
    mode: 'topic',
    label: '从主题生成',
    icon: Sparkles,
    hint: '主题、重点与具体要求',
  },
  {
    mode: 'text',
    label: '粘贴文字',
    icon: ClipboardType,
    hint: '已有内容，自动提炼成要点',
  },
  {
    mode: 'document',
    label: '上传文档',
    icon: FileUp,
    hint: '基于真实材料生成汇报',
  },
]

const PLACEHOLDER: Record<DraftMode, string> = {
  topic: '例如：AI 时代计算机专业的发展趋势',
  text: '把已有的文字粘进来，会自动提炼成每页要点',
  document: '',
}

const TITLE_MAX = 60

/** 标题由输入内容推出来，用户不必先给文件起名；生成大纲期间可再改 */
function deriveTitle(mode: DraftMode, content: string, files: File[]): string {
  if (mode === 'document') {
    const first = files[0]?.name ?? ''
    return first.replace(/\.[^.]+$/, '').slice(0, TITLE_MAX) || '未命名 PPT'
  }
  const line = content
    .split('\n')
    .map((item) => item.trim())
    .find((item) => item.length > 0)
  return (line ?? '').slice(0, TITLE_MAX) || '未命名 PPT'
}

export default function CreatePage() {
  const navigate = useNavigate()
  const [mode, setMode] = useState<DraftMode>('topic')
  const [content, setContent] = useState('')
  const [files, setFiles] = useState<File[]>([])
  const [audience, setAudience] = useState('')
  const [scenario, setScenario] = useState<ReportScenario>('general')
  const [reportGoal, setReportGoal] = useState('')
  const [decisionRequest, setDecisionRequest] = useState('')
  const [travelConditions, setTravelConditions] = useState<TravelConditions>(EMPTY_TRAVEL)
  const [tone, setTone] = useState<NonNullable<Tone>>('professional')
  const [pageCount, setPageCount] = useState(10)
  const [pageCountMode, setPageCountMode] = useState<'fixed' | 'auto'>('fixed')
  const [layoutMode, setLayoutMode] = useState<'fixed' | 'flex'>('flex')
  const [contentDensity, setContentDensity] = useState<'concise' | 'medium' | 'detailed'>('medium')
  const [step, setStep] = useState<string | null>(null)
  const [settingsOpen, setSettingsOpen] = useState(false)
  const [themeId, setThemeId] = useState(DEFAULT_THEME_ID)
  const [generationMethod, setGenerationMethod] = useState<GenerationMethod>('native')
  const [skillStyles, setSkillStyles] = useState<Record<string, string>>({
    'baoyu-slide-deck': 'blueprint',
    'codex-ppt': '清爽专业风',
  })
  const skillStyle = generationMethod === 'native' ? null : skillStyles[generationMethod]
  const generationOptions = useGenerationMethods()
  const selectedMethod = generationOptions.data?.find((item) => item.id === generationMethod)
  const inputModes: DraftMode[] =
    generationMethod === 'native'
      ? ['topic', 'text', 'document']
      : (selectedMethod?.input_modes ?? ['text', 'document'])
  const availableModes = MODES.filter((item) => inputModes.includes(item.mode))
  const skillStyleName =
    generationOptions.data
      ?.find((item) => item.id === generationMethod)
      ?.styles.find((item) => item.id === skillStyle)?.name ?? skillStyle
  const create = useCreateDraft()

  const ready =
    inputModes.includes(mode) &&
    (generationMethod === 'native' ||
      !!generationOptions.data
        ?.find((item) => item.id === generationMethod)
        ?.styles.some((item) => item.id === skillStyle)) &&
    (mode === 'document' ? files.length > 0 : content.trim().length > 0) &&
    (scenario !== 'travel_plan' ||
      (travelConditions.confirmed && !!travelConditions.destination?.trim()))
  const busy = create.isPending
  const travelPlanning = scenario === 'travel_plan'
  const departure = Date.parse(travelConditions.departure_date ?? '')
  const returning = Date.parse(travelConditions.return_date ?? '')
  const travelDays =
    Number.isFinite(departure) && Number.isFinite(returning)
      ? Math.max(1, Math.floor((returning - departure) / 86400000) + 1)
      : (travelConditions.draft_days ?? 3)
  const datePages =
    Math.max(0, Math.ceil((travelDays - 3) / 3)) + Math.max(0, Math.ceil((travelDays - 3) / 4))
  const travelMinimum = Math.max(1, new Set(travelConditions.must_visit ?? []).size) + 5 + datePages
  const dailyCapacity =
    travelConditions.children || travelConditions.seniors
      ? 2
      : travelConditions.pace === 'relaxed'
        ? 2
        : travelConditions.pace === 'intensive'
          ? 4
          : 3
  const recommendedAttractions = Math.max(
    travelConditions.must_visit?.length ?? 0,
    Math.min(
      8,
      travelDays * dailyCapacity,
      pageCountMode === 'auto' ? 8 : Math.max(1, pageCount - 5 - datePages),
    ),
  )

  const submit = () => {
    if (!ready || busy) return
    create.mutate(
      {
        mode,
        content: content.trim(),
        files,
        title: deriveTitle(mode, content, files),
        audience: audience.trim() || null,
        tone,
        pageCount: travelPlanning ? Math.max(pageCount, travelMinimum) : pageCount,
        pageCountMode,
        themeId,
        generationMethod,
        skillStyle,
        layoutMode,
        contentDensity,
        reportBrief: {
          scenario,
          goal: reportGoal.trim(),
          decision_request: decisionRequest.trim(),
        },
        travelConditions: travelPlanning ? travelConditions : null,
        onStep: setStep,
      },
      {
        onSuccess: (project) => navigate(`/projects/${project.id}`),
        onSettled: () => setStep(null),
      },
    )
  }

  const settings = (
    <>
      <div className="flex flex-wrap gap-2 pb-5">
        <PillSelect
          label="页数"
          disabled={busy}
          value={pageCountMode === 'auto' ? 'auto' : pageCount}
          options={[
            {
              value: 'auto',
              label: 'AI 自动规划',
              description: '按内容推荐页数和大纲，由你确认后生成',
            },
            ...(generationMethod === 'baoyu-slide-deck'
              ? PAGE_COUNT_OPTIONS.filter((item) => Number(item.value) <= 30)
              : PAGE_COUNT_OPTIONS),
          ]}
          onChange={(next) => {
            setPageCountMode(next === 'auto' ? 'auto' : 'fixed')
            if (next !== 'auto') setPageCount(Number(next))
          }}
        />
        {generationMethod === 'native' && (
          <>
            <PillSelect
              label="排版"
              disabled={busy}
              value={layoutMode}
              options={[
                { value: 'flex', label: '灵活排版' },
                { value: 'fixed', label: '固定版式' },
              ]}
              onChange={(next) => setLayoutMode(next as 'fixed' | 'flex')}
            />
            <PillSelect
              label="文字量"
              disabled={busy}
              value={contentDensity}
              options={[
                { value: 'concise', label: '简洁' },
                { value: 'medium', label: '中等' },
                { value: 'detailed', label: '详细' },
              ]}
              onChange={(next) => setContentDensity(next as typeof contentDensity)}
            />
          </>
        )}
        <PillSelect
          label="语气"
          disabled={busy}
          value={tone}
          options={TONE_OPTIONS}
          onChange={(next) => setTone(next as NonNullable<Tone>)}
        />
      </div>
      {pageCountMode === 'auto' && (
        <p className="-mt-2 mb-5 text-sm leading-6 text-ink-muted">
          AI 会根据内容、受众和目标推荐页数与逐页大纲。你可以调整方案，确认后再生成 PPT。
        </p>
      )}
      <div className="grid gap-4 sm:grid-cols-2">
        <label className="text-sm text-ink-soft">
          内容分类
          <select
            aria-label="内容分类"
            value={scenario}
            disabled={busy}
            onChange={(event) => setScenario(event.target.value as ReportScenario)}
            className="mt-2 w-full rounded-lg border border-line bg-white px-3 py-2.5 text-[15px]"
          >
            <option value="general">通用演示</option>
            <option value="travel_plan">旅游规划</option>
            <option value="business_review">经营复盘</option>
            <option value="project_review">项目汇报</option>
            <option value="proposal">方案提案</option>
            <option value="strategy">战略汇报</option>
          </select>
        </label>
        <label className="text-sm text-ink-soft">
          受众
          <input
            aria-label="受众"
            value={audience}
            disabled={busy}
            maxLength={80}
            onChange={(event) => setAudience(event.target.value)}
            placeholder="例如：大学生、管理层"
            className="mt-2 w-full rounded-lg border border-line px-3 py-2.5 text-[15px]"
          />
        </label>
        <label className="text-sm text-ink-soft sm:col-span-2">
          {travelPlanning ? '规划目标（可选）' : '汇报目的（可选）'}
          <input
            aria-label={travelPlanning ? '规划目标' : '汇报目的'}
            value={reportGoal}
            disabled={busy}
            maxLength={500}
            onChange={(event) => setReportGoal(event.target.value)}
            placeholder="希望通过这份演示传达什么？"
            className="mt-2 w-full rounded-lg border border-line px-3 py-2.5 text-[15px]"
          />
        </label>
        <label className="text-sm text-ink-soft sm:col-span-2">
          {travelPlanning ? '待确认事项（可选）' : '希望获得的决策（可选）'}
          <input
            aria-label={travelPlanning ? '待确认事项' : '希望获得的决策'}
            value={decisionRequest}
            disabled={busy}
            maxLength={300}
            onChange={(event) => setDecisionRequest(event.target.value)}
            placeholder="例如：批准下一阶段试点资源"
            className="mt-2 w-full rounded-lg border border-line px-3 py-2.5 text-[15px]"
          />
        </label>
      </div>
    </>
  )

  return (
    <>
      <WorkspaceLayout
        chat={
          <>
            <ConversationHeader title="新建对话" />
            <div className="conversation-scroll">
              <div className="pt-5 pb-7">
                <span className="mb-5 grid size-11 place-items-center rounded-xl border border-line bg-surface-soft">
                  <Sparkles className="size-5 text-accent" />
                </span>
                <h2 className="text-[28px] leading-snug font-semibold tracking-tight">
                  从一个想法，
                  <br />
                  开始一份好演示。
                </h2>
                <p className="mt-3 text-[15px] leading-6 text-ink-muted">
                  {generationMethod === 'native'
                    ? '告诉我主题，或上传你的材料。'
                    : '粘贴内容，或上传你的材料。'}
                  <br />
                  我们一起整理大纲，再把它变成 PPT。
                </p>
              </div>
              <AssistantMessage>
                {generationMethod === 'native' ? (
                  <>
                    <p>想做一份什么样的 PPT？可以试试：</p>
                    <div className="mt-3 space-y-2">
                      {[
                        'AI 时代计算机专业的发展趋势',
                        '一份有说服力的产品发布方案',
                        '清晰呈现成果的季度工作总结',
                      ].map((example) => (
                        <button
                          key={example}
                          type="button"
                          disabled={busy}
                          onClick={() => {
                            setMode('topic')
                            setContent(example)
                          }}
                          className="flex w-full items-center gap-3 rounded-lg border border-line px-3 py-3 text-left text-sm leading-5 transition-colors hover:border-line-strong hover:bg-surface-soft"
                        >
                          <span className="min-w-0 flex-1">{example}</span>
                          <ArrowRight className="size-3.5 shrink-0 text-ink-muted" />
                        </button>
                      ))}
                    </div>
                  </>
                ) : (
                  <>
                    <p>把文章、报告、笔记或已有大纲交给我。</p>
                    <p className="mt-2 text-sm text-ink-muted">
                      我会先整理每页重点，再按所选风格生成图片页面。也可以上传 PDF、Word 或 Markdown
                      文档。
                    </p>
                  </>
                )}
              </AssistantMessage>
              {busy && (
                <p role="status" className="mt-6 flex items-center gap-2 text-sm text-ink-soft">
                  <Loader2 className="size-3.5 animate-spin" />
                  {step ?? '正在准备…'}
                </p>
              )}
              {create.isError && (
                <p
                  role="alert"
                  className="mt-5 rounded-lg bg-negative/8 p-3 text-sm leading-6 text-negative"
                >
                  {errorMessage(create.error, '创建失败，请检查输入后重试')}
                </p>
              )}
              {travelPlanning && (
                <div className="mt-5 rounded-lg border border-line bg-surface-soft p-3 text-sm leading-6 text-ink-soft">
                  已选择旅游规划。请在生成设置中确认旅行条件。
                  <button
                    type="button"
                    onClick={() => setSettingsOpen(true)}
                    className="ml-1 text-accent underline"
                  >
                    完善条件
                  </button>
                  {travelConditions.confirmed && (
                    <span className="mt-2 block text-positive">旅行条件已确认</span>
                  )}
                </div>
              )}
            </div>
            <div className="conversation-composer">
              <div className="composer-box">
                <div className="mb-3 border-b border-line pb-3">
                  <GenerationPicker
                    method={generationMethod}
                    style={skillStyle}
                    disabled={busy}
                    onChange={(method, style) => {
                      setGenerationMethod(method)
                      if (method === generationMethod && style) {
                        setSkillStyles((current) => ({ ...current, [method]: style }))
                      }
                      const allowed: DraftMode[] =
                        method === 'native'
                          ? ['topic', 'text', 'document']
                          : (generationOptions.data?.find((item) => item.id === method)
                              ?.input_modes ?? ['text', 'document'])
                      if (!allowed.includes(mode)) setMode(allowed[0])
                      if (method === 'baoyu-slide-deck' && pageCount > 30) setPageCount(30)
                    }}
                  />
                  {generationMethod === 'native' && (
                    <label className="mt-2.5 flex items-center gap-2.5">
                      <span className="shrink-0 text-[11px] font-medium text-ink-muted">
                        页面风格
                      </span>
                      <select
                        aria-label="页面风格"
                        value={themeId}
                        disabled={busy}
                        onChange={(event) => setThemeId(event.target.value)}
                        className="h-8 min-w-0 flex-1 rounded-lg border border-line bg-surface px-2 text-xs"
                      >
                        {themeList.map((theme) => (
                          <option key={theme.id} value={theme.id}>
                            {theme.name}
                          </option>
                        ))}
                      </select>
                    </label>
                  )}
                </div>
                <div role="group" aria-label="输入方式" className="mb-2 flex gap-1">
                  {availableModes.map(({ mode: value, label, icon: Icon }) => (
                    <button
                      key={value}
                      type="button"
                      aria-pressed={value === mode}
                      disabled={busy}
                      onClick={() => setMode(value)}
                      className={cn(
                        'flex min-w-0 flex-1 items-center justify-center gap-1 rounded-md px-1 py-1.5 text-[13px] transition-colors',
                        value === mode
                          ? 'bg-surface-soft font-medium text-ink'
                          : 'text-ink-muted hover:text-ink',
                      )}
                    >
                      <Icon className="size-3.5 shrink-0" />
                      {label === '从主题生成' ? '主题' : label === '粘贴文字' ? '文字' : '文档'}
                    </button>
                  ))}
                </div>
                {mode === 'document' ? (
                  <div className="max-h-52 overflow-y-auto">
                    <FileDrop files={files} disabled={busy} onChange={setFiles} />
                  </div>
                ) : (
                  <textarea
                    aria-label="创作要求"
                    value={content}
                    disabled={busy}
                    rows={mode === 'text' ? 5 : 3}
                    maxLength={mode === 'text' ? 20000 : 500}
                    placeholder={PLACEHOLDER[mode]}
                    onChange={(event) => setContent(event.target.value)}
                    onKeyDown={(event) => {
                      if (
                        event.key === 'Enter' &&
                        !event.shiftKey &&
                        !event.nativeEvent.isComposing
                      ) {
                        event.preventDefault()
                        submit()
                      }
                    }}
                    className="block max-h-52 min-h-20 w-full resize-none bg-transparent text-base leading-7 placeholder:text-ink-muted focus:outline-none"
                  />
                )}
                <div className="mt-3 flex items-center justify-between gap-2">
                  <div className="flex min-w-0 items-center gap-1 text-xs text-ink-muted">
                    <button
                      type="button"
                      disabled={busy}
                      onClick={() => setSettingsOpen(true)}
                      className="flex items-center gap-1.5 rounded-md px-2 py-1.5 text-[13px] text-ink-soft hover:bg-surface-soft"
                    >
                      <SlidersHorizontal className="size-3.5" />
                      设置
                    </button>
                    <span className="truncate">
                      {pageCountMode === 'auto' ? 'AI 自动规划页数' : `${pageCount} 页`}
                      <span className="mx-1 text-line-strong">·</span> 16:9
                    </span>
                  </div>
                  <button
                    type="button"
                    aria-label="生成大纲"
                    title="生成大纲"
                    disabled={!ready || busy}
                    onClick={submit}
                    className="grid size-8 shrink-0 place-items-center rounded-full bg-ink text-white transition-opacity disabled:opacity-30"
                  >
                    {busy ? (
                      <Loader2 className="size-4 animate-spin" />
                    ) : (
                      <ArrowUp className="size-4" />
                    )}
                  </button>
                </div>
              </div>
              <p className="mt-2 text-right text-[12px] text-ink-muted">
                Enter 发送 · Shift + Enter 换行
              </p>
            </div>
          </>
        }
      >
        <header className="workspace-panel-header">
          <Monitor className="size-4.5 text-accent" />
          <h2 className="flex-1 text-base font-semibold">演示文稿预览</h2>
          <span className="flex items-center gap-1.5 text-[13px] text-ink-muted">
            <span className="size-1.5 rounded-full bg-line-strong" />
            等待生成
          </span>
          <PreviewToggle placement="preview" />
        </header>
        <div className="flex h-11 shrink-0 items-center gap-6 border-b border-line bg-white px-5 text-sm">
          <span className="flex h-full items-center border-b-2 border-ink font-medium">预览</span>
          <span className="text-ink-muted">先确认大纲，再生成页面</span>
          <span className="workspace-header-meta ml-auto hidden items-center gap-1.5 text-ink-muted sm:flex">
            <Palette className="size-3.5" />
            {generationMethod === 'native'
              ? getTheme(themeId).name
              : METHOD_NAMES[generationMethod]}
          </span>
        </div>
        <div className="scrollbar-slim flex min-h-0 flex-1 flex-col justify-center overflow-y-auto px-5 py-8 sm:px-8">
          <div className="mx-auto w-full max-w-5xl">
            <div className="mb-3 flex items-center justify-between text-[13px] text-ink-muted">
              <span>
                {generationMethod === 'native'
                  ? '主题风格示意'
                  : `${METHOD_NAMES[generationMethod]} · ${skillStyleName}`}
              </span>
              <span>16:9</span>
            </div>
            <div className="overflow-hidden rounded-md border border-black/5 bg-white shadow-slide">
              {generationMethod === 'native' ? (
                <ThemeCover
                  theme={getTheme(themeId)}
                  title={content.trim().split('\n')[0]?.slice(0, 60) || '让想法，跃然纸上'}
                />
              ) : (
                <div className="grid aspect-video place-items-center bg-slate-50 p-8 text-center">
                  <div>
                    <Sparkles className="mx-auto mb-4 size-8 text-accent" />
                    <p className="text-2xl font-semibold">{skillStyleName}</p>
                    <p className="mt-3 text-sm text-ink-muted">
                      确认大纲后生成实际页面
                      {generationMethod === 'codex-ppt' ? '样张' : '图片'}
                    </p>
                  </div>
                </div>
              )}
            </div>
            <div className="mt-7 text-center">
              <p className="text-[15px] font-medium text-ink-soft">
                你的下一份精彩演示，从这里开始
              </p>
              <p className="mt-2 text-sm leading-6 text-ink-muted">
                在左侧描述需求。生成后，可以在这里逐页预览和编辑。
              </p>
            </div>
          </div>
        </div>
        {generationMethod === 'native' && (
          <div className="shrink-0 border-t border-line bg-surface-soft px-5 pt-4 pb-3">
            <div className="mb-3 flex items-center justify-between text-[13px]">
              <span className="font-medium text-ink-soft">选择一个起点</span>
              <span className="text-ink-muted">生成前还可以调整主题</span>
            </div>
            <div className="scrollbar-slim flex gap-3 overflow-x-auto pb-2">
              {themeList.map((theme) => (
                <button
                  key={theme.id}
                  type="button"
                  disabled={busy}
                  aria-pressed={themeId === theme.id}
                  onClick={() => setThemeId(theme.id)}
                  className="w-32 shrink-0 text-left"
                >
                  <div
                    className={cn(
                      'overflow-hidden rounded-md border transition-colors',
                      themeId === theme.id
                        ? 'border-accent ring-1 ring-accent'
                        : 'border-line hover:border-line-strong',
                    )}
                  >
                    <ThemeCover theme={theme} title="让想法，跃然纸上" />
                  </div>
                  <span className="mt-2 flex items-center gap-1.5 text-[12px] text-ink-soft">
                    {theme.name}
                    {themeId === theme.id && <Check className="size-3 text-accent" />}
                  </span>
                </button>
              ))}
            </div>
          </div>
        )}
        <footer className="flex h-9 shrink-0 items-center justify-between border-t border-line px-5 text-[12px] text-ink-muted">
          <span>{pageCount} 页 · 16:9</span>
          <span>
            {generationMethod === 'native' ? '支持导出可编辑的 PPTX' : '支持导出图片式 PPTX 和 PDF'}
          </span>
        </footer>
      </WorkspaceLayout>
      {settingsOpen && (
        <Dialog
          title="生成设置"
          description="补充演示要求，让内容更贴合你的目标。"
          onClose={() => setSettingsOpen(false)}
          footer={
            <Button size="sm" onClick={() => setSettingsOpen(false)}>
              完成
            </Button>
          }
        >
          {settings}
          {travelPlanning && (
            <>
              <TravelForm
                value={travelConditions}
                onChange={setTravelConditions}
                text={content.trim()}
                disabled={busy}
              />
              <p role="status" className="mt-3 text-sm leading-6 text-ink-muted">
                目标 {pageCount} 页，预计安排 {recommendedAttractions} 个景点，含{' '}
                {travelConditions.must_visit?.length ?? 0} 个必去地点。
                {pageCount < travelMinimum ? `必需内容至少 ${travelMinimum} 页，将自动调整。` : ''}
                {datePages > 0 ? `较长行程另预留 ${datePages} 页日程与天气。` : ''}
              </p>
            </>
          )}
        </Dialog>
      )}
    </>
  )
}

function FileDrop({
  files,
  disabled,
  onChange,
}: {
  files: File[]
  disabled?: boolean
  onChange: (files: File[]) => void
}) {
  const inputRef = useRef<HTMLInputElement>(null)
  const [dragging, setDragging] = useState(false)

  const append = (incoming: FileList | null) => {
    if (!incoming?.length) return
    const next = [...files]
    for (const file of Array.from(incoming)) {
      if (!next.some((item) => item.name === file.name && item.size === file.size)) {
        next.push(file)
      }
    }
    onChange(next)
  }

  const onDrop = (event: DragEvent<HTMLDivElement>) => {
    event.preventDefault()
    setDragging(false)
    if (!disabled) append(event.dataTransfer.files)
  }

  const onPick = (event: ChangeEvent<HTMLInputElement>) => {
    append(event.target.files)
    event.target.value = ''
  }

  return (
    <div className="flex flex-col gap-3">
      <div
        onDragOver={(event) => {
          event.preventDefault()
          setDragging(true)
        }}
        onDragLeave={() => setDragging(false)}
        onDrop={onDrop}
        className={cn(
          'rounded-2xl border border-dashed px-6 py-10 text-center transition-colors',
          dragging ? 'border-accent bg-accent-soft' : 'border-line-strong bg-surface-soft',
        )}
      >
        <FileUp className="mx-auto mb-3 size-5 text-ink-muted" />
        <p className="text-[15px] text-ink-soft">
          拖到这里，或
          <button
            type="button"
            disabled={disabled}
            onClick={() => inputRef.current?.click()}
            className="mx-1 font-medium text-accent underline-offset-2 hover:underline disabled:opacity-50"
          >
            选择文件
          </button>
          （可多选）
        </p>
        <p className="mt-1.5 text-sm text-ink-muted">支持 PDF、Word、Markdown、TXT</p>
        <input
          ref={inputRef}
          type="file"
          multiple
          hidden
          accept={ACCEPTED_UPLOAD}
          onChange={onPick}
        />
      </div>

      {files.length > 0 && (
        <ul className="flex flex-wrap gap-2">
          {files.map((file) => (
            <li
              key={`${file.name}-${file.size}`}
              className="flex items-center gap-2 rounded-full bg-surface-soft py-1.5 pr-2 pl-3.5 text-[15px] text-ink-soft"
            >
              <span className="max-w-56 truncate">{file.name}</span>
              <button
                type="button"
                disabled={disabled}
                aria-label={`移除 ${file.name}`}
                onClick={() => onChange(files.filter((item) => item !== file))}
                className="grid size-5 place-items-center rounded-full text-ink-muted transition-colors hover:bg-line hover:text-ink disabled:opacity-50"
              >
                <X className="size-3" />
              </button>
            </li>
          ))}
        </ul>
      )}
    </div>
  )
}
