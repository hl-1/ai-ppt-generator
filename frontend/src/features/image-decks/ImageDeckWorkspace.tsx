import { useMutation, useQueryClient } from '@tanstack/react-query'
import { Check, ChevronLeft, ChevronRight, Image as ImageIcon, Loader2 } from 'lucide-react'
import { useEffect, useRef, useState } from 'react'
import { request, requestBinary } from '@/api/client'
import { ConversationHeader, PreviewToggle, WorkspaceLayout } from '@/components/WorkspaceLayout'
import { Dialog } from '@/components/ui/Dialog'
import { AgentRunDetails } from '@/features/agents/AgentRunDetails'
import { cancelAgentRun, useAgentRuns } from '@/features/agents/api'
import { useOutline, useUnconfirmOutline } from '@/features/outline/api'
import type { ProjectDetail } from '@/features/projects/types'
import { errorMessage } from '@/lib/errors'
import { cn } from '@/lib/utils'
import { ImageDeckHeaderActions, type ImageDeckAction } from './ImageDeckHeaderActions'
import { ImageDeckConversation } from './ImageDeckConversation'
import { imageRunProgress, useImageRunClock } from './runProgress'
import {
  refreshImageDeck,
  type ImagePage,
  useGenerateImageDeck,
  useImageDeck,
  useImageGenerationStatus,
} from './api'

export function ImageDeckWorkspace({ project }: { project: ProjectDetail }) {
  const deck = useImageDeck(project.id)
  const outline = useOutline(project.id)
  const unconfirm = useUnconfirmOutline(project.id)
  const runs = useAgentRuns(project.id)
  const generate = useGenerateImageDeck(project.id)
  const generation = useImageGenerationStatus(project.id)
  const cache = useQueryClient()
  const [selected, setSelected] = useState<string | null>(null)
  const [showGenerationInfo, setShowGenerationInfo] = useState(false)
  const [instructions, setInstructions] = useState<Record<string, string>>({})
  const [notesDrafts, setNotesDrafts] = useState<Record<string, string>>({})
  const selectedThumbnail = useRef<HTMLButtonElement>(null)
  const state = deck.data
  const pages: ImagePage[] = state?.pages.length
    ? state.pages
    : (outline.data?.pages ?? []).map((item, index) => ({
        id: item.id,
        position: index + 1,
        title: item.title,
        status: 'pending',
        speaker_notes: '',
        versions: [],
      }))
  const page =
    pages.find((p) => p.id === selected) ?? pages.find((p) => p.id === state?.sample_id) ?? pages[0]
  const pageIndex = pages.findIndex((item) => item.id === page?.id)
  const selectedVersion = page?.versions.find((version) => version.id === page.selected_version)
  const instruction = page ? (instructions[page.id] ?? '') : ''
  const notesKey = `${page?.id ?? ''}:${page?.selected_version ?? ''}`
  const notes = notesDrafts[notesKey] ?? page?.speaker_notes ?? ''
  const run = runs.data?.find((r) => r.id === state?.active_run_id)
  const active = !!state?.active_run_id
  const now = useImageRunClock(active)
  const starting = generation?.status === 'pending'
  useEffect(() => {
    selectedThumbnail.current?.scrollIntoView({ block: 'nearest', inline: 'nearest' })
  }, [page?.id])
  const refresh = () => refreshImageDeck(cache, project.id)
  const action = useMutation({
    mutationFn: ({
      path,
      body,
      method = 'POST',
    }: {
      path: string
      body: unknown
      method?: string
    }) =>
      request(`/projects/${project.id}/image-deck${path}`, {
        method,
        body: JSON.stringify(body),
      }),
    onSuccess: refresh,
  })
  const launch = (mode: 'sample' | 'all' | 'slide', regenerateAll = false) => {
    const slideId = page?.id
    generate.mutate(
      {
        request_key: crypto.randomUUID(),
        action: mode,
        revision: state?.revision ?? 0,
        slide_id: mode === 'slide' ? slideId : undefined,
        instruction: mode === 'slide' ? instruction : undefined,
        regenerate_all: regenerateAll,
      },
      {
        onSuccess: () => {
          if (mode === 'slide' && slideId) {
            setInstructions((drafts) => ({ ...drafts, [slideId]: '' }))
          }
        },
      },
    )
  }
  const cancel = useMutation({
    mutationFn: () => cancelAgentRun(project.id, state!.active_run_id!),
    onSuccess: refresh,
  })
  const exporter = useMutation({
    mutationFn: async (format: 'pptx' | 'pdf') => {
      const response = await requestBinary(
        `/projects/${project.id}/image-deck/export?format=${format}`,
      )
      const url = URL.createObjectURL(await response.blob())
      const anchor = document.createElement('a')
      anchor.href = url
      anchor.download = `${project.title}.${format}`
      anchor.click()
      setTimeout(() => URL.revokeObjectURL(url), 10000)
    },
  })
  const busy = active || starting || action.isPending || unconfirm.isPending
  const sampleNeeded =
    project.generation_method === 'codex-ppt' && (!state?.sample_approved || state.stale)
  const ready =
    !!state?.pages.length &&
    state.pages.every((p) => p.status === 'ready') &&
    !state.stale &&
    !sampleNeeded
  const error =
    action.error ??
    generation?.error ??
    cancel.error ??
    exporter.error ??
    unconfirm.error ??
    deck.error
  const hasStarted = !!state?.pages.length
  const completed = state?.pages.filter((item) => item.status === 'ready').length ?? 0
  const samplePage = pages.find((item) => item.id === state?.sample_id)
  const sampleReady = sampleNeeded && samplePage?.status === 'ready' && !state?.stale
  const runError =
    !active && runs.data?.[0]?.skill_name === project.generation_method ? runs.data[0].error : null
  const activeProgress = run ? imageRunProgress(run, now) : '任务已排队，正在生成…'
  const statusText = starting
    ? '正在启动图片生成…'
    : active
      ? activeProgress
      : sampleReady
        ? '请检查样张的文字、风格与构图，确认后即可生成其余页面。'
        : sampleNeeded
          ? '先生成一页代表样张，确认风格后再生成整份 PPT。'
          : null
  const approveSample = () => {
    if (!state || !samplePage) return
    if (page?.id !== samplePage.id) {
      setSelected(samplePage.id)
      return
    }
    action.mutate({
      path: '/approve-sample',
      body: { revision: state.revision, version_id: samplePage.selected_version },
    })
  }
  let primary: ImageDeckAction | undefined
  if (active) {
    primary = {
      label: '取消任务',
      disabled: cancel.isPending,
      pending: cancel.isPending,
      onSelect: () => cancel.mutate(),
    }
  } else if (starting) {
    primary = { label: '正在启动', disabled: true, pending: true, onSelect: () => {} }
  } else if (sampleReady) {
    primary = {
      label: page?.id === samplePage?.id ? '确认样张' : '查看样张',
      disabled: busy,
      pending: action.isPending,
      onSelect: approveSample,
    }
  } else if (!ready) {
    primary = {
      label: sampleNeeded ? '生成代表样张' : hasStarted ? '生成剩余页面' : '生成 PPT',
      disabled: busy || !state?.configured || deck.isPending,
      onSelect: () => launch(sampleNeeded ? 'sample' : 'all'),
    }
  }
  const moreActions: ImageDeckAction[] = [
    {
      label: '修改大纲',
      disabled: busy || !outline.data,
      hint: '返回大纲，调整页面内容与结构',
      onSelect: () => unconfirm.mutate(outline.data!.revision),
    },
  ]
  if (project.generation_method === 'codex-ppt' && state?.sample_id) {
    moreActions.push({
      label: '重新生成样张',
      disabled: busy || !state.configured,
      hint: '生成新的代表样张，重新确认整份风格',
      onSelect: () => launch('sample'),
    })
  }
  if (!sampleNeeded && hasStarted) {
    moreActions.push({
      label: project.generation_method === 'codex-ppt' ? '重新生成其余页面' : '整份重新生成',
      disabled: busy || !state?.configured,
      hint: '重新生成页面，已有图片保留为历史版本',
      onSelect: () => launch('all', true),
    })
  }
  if (page?.prompt) {
    moreActions.push({
      label: '生成信息',
      hint: '查看本页实际使用的模型和提示词',
      onSelect: () => setShowGenerationInfo(true),
    })
  }

  return (
    <>
      <WorkspaceLayout
        initialPane="preview"
        chatLabel="编辑"
        chat={
          <>
            <ConversationHeader
              title={project.title}
              stage={ready ? 3 : 2}
              busy={active || starting}
              error={!ready && !!runError}
              detail={
                ready
                  ? `已生成 ${pages.length} 页，可以预览和导出`
                  : statusText ?? (runError ? '生成失败，可查看原因后重试' : `已生成 ${completed} / ${pages.length} 页`)
              }
            />
            {runs.data?.filter((item) => item.execution_mode === 'multi').slice(0, 1).map((item) => <div key={item.id} className="px-4 pb-3"><AgentRunDetails projectId={project.id} run={item} /></div>)}
            <ImageDeckConversation
              project={project}
              pages={pages}
              page={page}
              runs={runs.data ?? []}
              now={now}
              ready={ready}
              busy={busy}
              starting={starting}
              error={error ? errorMessage(error) : undefined}
              canRegenerate={
                !!page &&
                !busy &&
                hasStarted &&
                (!sampleNeeded || page.id === state?.sample_id) &&
                !!state?.configured &&
                !state.stale
              }
              canSelectVersion={!busy && !state?.stale}
              canSaveNotes={
                !!page && !busy && hasStarted && notes !== page.speaker_notes && !state?.stale
              }
              instruction={instruction}
              notes={notes}
              onSelectPage={setSelected}
              onInstructionChange={(value) => {
                if (page) setInstructions((drafts) => ({ ...drafts, [page.id]: value }))
              }}
              onNotesChange={(value) =>
                setNotesDrafts((drafts) => ({ ...drafts, [notesKey]: value }))
              }
              onSelectVersion={(version) => {
                if (page)
                  action.mutate({
                    path: `/pages/${page.id}/version`,
                    body: { revision: state?.revision, version_id: version },
                  })
              }}
              onRegenerate={() => launch('slide')}
              onSaveNotes={() => {
                if (!page) return
                action.mutate(
                  {
                    path: `/pages/${page.id}/notes`,
                    method: 'PATCH',
                    body: { revision: state?.revision, speaker_notes: notes },
                  },
                  {
                    onSuccess: () =>
                      setNotesDrafts((drafts) => {
                        const next = { ...drafts }
                        delete next[notesKey]
                        return next
                      }),
                  },
                )
              }}
            />
          </>
        }
      >
        <header className="workspace-panel-header image-deck-header">
          <ImageIcon className="size-4 shrink-0 text-accent" />
          <h2 className="min-w-0 flex-1 truncate text-base font-semibold">页面预览</h2>
          <ImageDeckHeaderActions
            primary={primary}
            exportDisabled={!ready || busy || exporter.isPending}
            exporting={exporter.isPending}
            onExport={(format) => exporter.mutate(format)}
            moreActions={moreActions}
          />
          <PreviewToggle placement="preview" />
        </header>
        <div className="flex min-h-12 shrink-0 items-center gap-3 border-b border-line bg-surface/60 px-5 py-2.5 text-xs">
          <p className="min-w-0 flex-1 truncate text-sm text-ink-soft" title={page?.title}>
            {page ? `${page.position}. ${page.title}` : project.title}
          </p>
          {page?.id === state?.sample_id && (
            <span className="shrink-0 rounded-md bg-accent/8 px-2 py-1 text-accent">代表样张</span>
          )}
          {active && page?.stage && page.stage !== 'ready' && page.stage !== 'failed' && (
            <span className="shrink-0 text-ink-muted">
              {page.stage === 'planning'
                ? '正在编排本页'
                : page.stage === 'image'
                  ? '正在生成本页'
                  : '图片已生成，正在检查'}
            </span>
          )}
          <span
            className={cn(
              'flex shrink-0 items-center gap-1 text-ink-muted',
              ready && 'text-positive',
            )}
          >
            {ready && <Check className="size-3.5" />}
            {completed} / {pages.length || project.page_count} 页
          </span>
        </div>
        {(error ||
          runError ||
          state?.stale ||
          state?.text_configured === false ||
          state?.image_configured === false) && (
          <div className="image-deck-notices shrink-0 border-b border-line bg-surface px-5 py-3 text-xs leading-6">
            {state?.text_configured === false && (
              <p role="alert" className="text-negative">
                Skill 文本模型尚未配置，请配置 SKILL_LLM_API_KEY 后重启 API 和 Worker。
              </p>
            )}
            {state?.image_configured === false && (
              <p role="alert" className="text-negative">
                整页生图尚未配置，请配置 SKILL_IMAGE_API_KEY 后重启 API 和 Worker。
              </p>
            )}
            {state?.stale && <p className="text-warning">大纲或风格已更新，需重新生成页面。</p>}
            {error && (
              <p role="alert" className="text-negative">
                {errorMessage(error)}
              </p>
            )}
            {runError && (
              <p role="alert" className="text-negative">
                {runError}
              </p>
            )}
          </div>
        )}
        <div className="image-deck-stage">
          {deck.isPending ? (
            <Loader2 aria-label="正在加载页面" className="size-6 animate-spin text-ink-muted" />
          ) : page ? (
            <div className="image-deck-frame overflow-hidden rounded-lg border border-line bg-white shadow-slide">
              {page.url ? (
                <img src={page.url} alt={page.title} className="size-full object-contain" />
              ) : (
                <div className="grid size-full place-items-center p-5 text-center text-ink-muted">
                  <div className="flex max-w-sm flex-col items-center gap-3">
                    {page.status === 'generating' || active || starting ? (
                      <Loader2 className="size-6 animate-spin" />
                    ) : (
                      <ImageIcon className="size-8 opacity-40" />
                    )}
                    <p className="text-sm leading-6">
                      {page.status === 'generating' || active || starting
                        ? starting
                          ? '正在启动生成…'
                          : activeProgress
                        : page.status === 'failed'
                          ? '本页生成失败，可在左侧重新生成。'
                          : '页面尚未生成'}
                    </p>
                  </div>
                </div>
              )}
            </div>
          ) : (
            <div className="max-w-md p-6 text-center">
              <ImageIcon className="mx-auto mb-4 size-9 text-ink-muted" />
              <h2 className="text-lg font-semibold">大纲已确认</h2>
              <p className="mt-3 text-sm leading-7 text-ink-muted">
                {sampleNeeded
                  ? '点击「生成代表样张」，先查看一页内容页的风格与文字效果。'
                  : '点击「生成 PPT」，按已选风格生成整份图片式幻灯片。'}
              </p>
            </div>
          )}
        </div>
        {page?.error && (
          <p
            role="alert"
            className="max-h-24 shrink-0 overflow-auto px-5 pb-3 text-xs leading-6 text-negative"
          >
            {page.error}
          </p>
        )}
        {!!pages.length && (
          <>
            <div className="flex h-9 shrink-0 items-center justify-center gap-3 text-xs text-ink-muted">
              <button
                type="button"
                aria-label="上一页"
                className="workspace-icon-button disabled:opacity-30"
                disabled={pageIndex <= 0}
                onClick={() => setSelected(pages[pageIndex - 1].id)}
              >
                <ChevronLeft className="size-4" />
              </button>
              <span>
                {pageIndex + 1} / {pages.length}
                <span className="ml-3 text-ink-muted/70">16:9 · 图片页面</span>
              </span>
              <button
                type="button"
                aria-label="下一页"
                className="workspace-icon-button disabled:opacity-30"
                disabled={pageIndex >= pages.length - 1}
                onClick={() => setSelected(pages[pageIndex + 1].id)}
              >
                <ChevronRight className="size-4" />
              </button>
            </div>
            <nav aria-label="幻灯片缩略图" className="preview-filmstrip image-deck-filmstrip">
              {pages.map((item) => (
                <button
                  key={item.id}
                  ref={page?.id === item.id ? selectedThumbnail : undefined}
                  type="button"
                  aria-label={`第 ${item.position} 页：${item.title}`}
                  aria-current={page?.id === item.id ? 'page' : undefined}
                  className="image-deck-thumbnail shrink-0 text-left"
                  onClick={() => setSelected(item.id)}
                >
                  <div
                    className={cn(
                      'relative overflow-hidden rounded-md border bg-white transition-colors',
                      page?.id === item.id
                        ? 'border-accent ring-2 ring-accent/20'
                        : 'border-line hover:border-ink-muted',
                    )}
                  >
                    {item.url ? (
                      <img src={item.url} alt="" className="aspect-video w-full object-contain" />
                    ) : (
                      <div className="grid aspect-video place-items-center text-xs text-ink-muted">
                        {item.status === 'generating' ? (
                          <Loader2 className="size-4 animate-spin" />
                        ) : item.status === 'failed' ? (
                          '需要重试'
                        ) : (
                          '等待生成'
                        )}
                      </div>
                    )}
                    <span className="absolute bottom-1 left-1 rounded bg-ink/70 px-1.5 py-0.5 text-[10px] text-white">
                      {item.position}
                    </span>
                    {item.status === 'failed' && (
                      <span
                        className="absolute right-1 top-1 size-2 rounded-full bg-negative"
                        aria-label="生成失败"
                      />
                    )}
                  </div>
                  <p
                    className={cn(
                      'mt-1.5 truncate text-[11px]',
                      page?.id === item.id ? 'font-medium text-accent' : 'text-ink-muted',
                    )}
                  >
                    {item.title}
                  </p>
                </button>
              ))}
            </nav>
          </>
        )}
      </WorkspaceLayout>
      {showGenerationInfo && page && (
        <Dialog
          title="生成信息"
          description={`第 ${page.position} 页 · ${page.title}`}
          onClose={() => setShowGenerationInfo(false)}
          className="max-w-2xl"
        >
          {selectedVersion && (
            <dl className="grid grid-cols-[auto_1fr] gap-x-5 gap-y-2 text-sm">
              {selectedVersion.text_model && (
                <>
                  <dt className="text-ink-muted">文本规划</dt>
                  <dd className="break-all">{selectedVersion.text_model}</dd>
                </>
              )}
              <dt className="text-ink-muted">整页生图</dt>
              <dd className="break-all">{selectedVersion.model}</dd>
            </dl>
          )}
          <h3 className="mb-2 mt-5 text-xs font-medium text-ink-muted">本页生成提示词</h3>
          <pre className="whitespace-pre-wrap break-words rounded-lg bg-surface-soft p-4 text-xs leading-6">
            {page.prompt}
          </pre>
        </Dialog>
      )}
    </>
  )
}
