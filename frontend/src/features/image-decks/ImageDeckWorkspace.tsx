import { projectTitle } from '@/features/projects/title'
import { useMutation, useQueryClient } from '@tanstack/react-query'
import { Check, ChevronLeft, ChevronRight, Image as ImageIcon, Loader2, Scan } from 'lucide-react'
import { useEffect, useRef, useState } from 'react'
import { request, requestBinary } from '@/api/client'
import { ConversationHeader, PreviewToggle, WorkspaceLayout } from '@/components/WorkspaceLayout'
import { Dialog } from '@/components/ui/Dialog'
import { cancelAgentRun, useAgentRuns } from '@/features/agents/api'
import { useOutline, useUnconfirmOutline } from '@/features/outline/api'
import type { ProjectDetail } from '@/features/projects/types'
import { errorMessage } from '@/lib/errors'
import { cn } from '@/lib/utils'
import { ImageDeckHeaderActions, type ImageDeckAction } from './ImageDeckHeaderActions'
import { ImageDeckConversation } from './ImageDeckConversation'
import { ImageDeckCanvas } from './ImageDeckCanvas'
import { imageRunProgress, useImageRunClock } from './runProgress'
import { reviewReasons } from './reviewReasons'
import {
  refreshImageDeck,
  currentImageVersion,
  type ImagePage,
  type ImageEditSelection,
  type ImageEditTarget,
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
  const [instruction, setInstruction] = useState('')
  const [notesDrafts, setNotesDrafts] = useState<Record<string, string>>({})
  const [selecting, setSelecting] = useState(false)
  const [paneRequest, setPaneRequest] = useState<{ pane: 'chat' | 'preview'; key: number }>()
  const showPane = (pane: 'chat' | 'preview') => setPaneRequest((previous) => ({ pane, key: (previous?.key ?? 0) + 1 }))
  const toggleSelecting = () => { setSelecting(!selecting); showPane(selecting ? 'chat' : 'preview') }
  const [selections, setSelections] = useState<ImageEditSelection[]>([])
  const [selectionError, setSelectionError] = useState<string>()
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
  const currentVersion = currentImageVersion(page)
  const currentSelections = selections.filter((item) => item.pageId === page?.id && item.versionId === currentVersion?.id)
  const staleSelections = selections.some((item) => currentImageVersion(pages.find((p) => p.id === item.pageId))?.id !== item.versionId)
  const editTargets = selections.reduce<ImageEditTarget[]>((targets, item) => {
    const target = targets.find((value) => value.page_id === item.pageId)
    if (target) target.selections.push(item.rect)
    else targets.push({ page_id: item.pageId, version_id: item.versionId, selections: [item.rect] })
    return targets
  }, [])
  const removeSelection = (id: string) => { setSelections((items) => items.filter((item) => item.id !== id)); setSelectionError(undefined) }
  const selectedVersion = page?.versions.find((version) => version.id === page.selected_version)
  const sourceReview = currentVersion?.source_review ?? page?.source_review
  const cleanupComplete = currentVersion?.repair?.method === 'local-citation-removal-v2'
  const awaitingReview = page?.status === 'awaiting_review'
  const reviewExecutionError = page?.review_attempt?.version_id === currentVersion?.id &&
    page?.review_attempt?.status === 'error' ? page.review_attempt.error : undefined
  const previousReviewIssues = reviewReasons([
    ...(currentVersion?.review?.acceptable === false ? currentVersion.review.issues ?? [] : []),
    ...(sourceReview?.acceptable === false ? sourceReview.issues.map((issue) => issue.message) : []),
  ])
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
  const launch = (mode: 'sample' | 'all' | 'slide' | 'repair' | 'edit' | 'review', regenerateAll = false, samplePlanning: 'standard' | 'combined' = 'standard', reviewAll = false) => {
    const slideId = page?.id
    generate.mutate(
      {
        request_key: crypto.randomUUID(),
        action: mode,
        revision: state?.revision ?? 0,
        slide_id: mode === 'slide' || (mode === 'edit' && !editTargets.length) ? slideId : undefined,
        instruction: mode === 'slide' || mode === 'edit' ? instruction : undefined,
        edit_targets: mode === 'edit' && editTargets.length ? editTargets : undefined,
        regenerate_all: regenerateAll,
        review_all: reviewAll,
        sample_planning: samplePlanning,
        sample_version_id: (mode === 'all' || mode === 'review') && !state?.sample_approved
          ? state?.sample_candidate_version_id ?? undefined : undefined,
      },
      {
        onSuccess: () => {
          if ((mode === 'slide' || mode === 'edit') && slideId) {
            setInstruction('')
            setSelections([])
            setSelectionError(undefined)
            setSelecting(false)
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
      anchor.download = `${projectTitle(project)}.${format}`
      anchor.click()
      setTimeout(() => URL.revokeObjectURL(url), 10000)
    },
  })
  const busy = active || starting || action.isPending || unconfirm.isPending
  const sampleNeeded =
    project.generation_method === 'codex-ppt' && (!state?.sample_approved || state.stale)
  const reviewPassed = !state?.workflow_review || state.workflow_review.status === 'completed'
  const ready =
    !!state?.pages.length &&
    state.pages.every((p) => p.status === 'ready') &&
    !state.stale &&
    !sampleNeeded && reviewPassed && !active
  const error =
    action.error ??
    generation?.error ??
    cancel.error ??
    exporter.error ??
    unconfirm.error ??
    deck.error
  const hasStarted = !!state?.pages.length
  const completed = state?.pages.filter((item) => item.status === 'ready').length ?? 0
  const saved = state?.pages.filter((item) => !!item.url).length ?? 0
  const samplePage = pages.find((item) => item.id === state?.sample_id)
  const repairCount = state?.repair_page_ids?.length ?? 0
  const repairing = active && run?.input.image_action === 'repair'
  const editing = active && run?.input.image_action === 'edit'
  const sampleReady = sampleNeeded && samplePage?.status === 'ready' && !state?.stale && reviewPassed
  const canContinueSample = sampleNeeded && !!state?.sample_candidate_version_id &&
    (pages.some((p) => p.id !== state.sample_id && p.status !== 'ready') || !reviewPassed)
  const resumeSaved = (state?.resume_page_count ?? 0) > 0
  const reviewAvailable = (state?.review_page_count ?? 0) > 0
  const continuationLabel = resumeSaved ? '沿用已有结果继续' : '生成剩余页面'
  const runError =
    !active && runs.data?.[0]?.skill_name === project.generation_method ? runs.data[0].error : null
  const activeProgress = run ? imageRunProgress(run, now) : '任务已排队，正在生成…'
  const statusText = starting
    ? '正在启动图片生成…'
    : active
      ? activeProgress
      : repairCount > 0
        ? `检测到 ${repairCount} 页含内部编号，可批量在原图上清除，无需调用大模型。`
      : resumeSaved && !sampleNeeded
        ? `已保存 ${saved} 页图片，${completed} 页已通过；继续时先补审核，仅补生成缺失或需修复的页面。`
      : canContinueSample
        ? '代表样张已保留，可直接生成剩余页面；未完成的样张审核会先补齐。'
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
  let secondary: ImageDeckAction | undefined
  if (active) {
    primary = {
      label: repairing ? '正在本地修复' : editing ? 'Agent 正在修改' : run?.input.image_action === 'review' ? '正在复核' : run?.status === 'waiting_user' ? '等待确认' : run?.input.reuse_page_count ? '正在继续' : '正在生成',
      disabled: true,
      pending: run?.status !== 'waiting_user',
      onSelect: () => {},
    }
    secondary = {
      label: '取消任务',
      kind: 'cancel',
      disabled: cancel.isPending,
      pending: cancel.isPending,
      onSelect: () => cancel.mutate(),
    }
  } else if (starting) {
    primary = { label: '正在启动', disabled: true, pending: true, onSelect: () => {} }
  } else if (repairCount > 0) {
    primary = {
      label: `批量修复（${repairCount} 页）`,
      disabled: busy || state?.stale || !state?.local_repair_available,
      onSelect: () => launch('repair'),
    }
  } else if (canContinueSample) {
    primary = {
      label: continuationLabel,
      disabled: busy || !state?.configured,
      onSelect: () => launch('all'),
    }
  } else if (sampleReady) {
    primary = {
      label: page?.id === samplePage?.id ? '确认样张' : '查看样张',
      disabled: busy,
      pending: action.isPending,
      onSelect: approveSample,
    }
  } else if (!ready) {
    primary = {
      label: sampleNeeded ? '生成代表样张' : hasStarted ? continuationLabel : '生成 PPT',
      disabled: busy || !state?.configured || deck.isPending,
      onSelect: () => launch(sampleNeeded ? 'sample' : 'all'),
    }
  }
  if (!active && !starting && reviewAvailable) {
    secondary = {
      label: '复核已有图片',
      disabled: busy || !state?.text_configured || state?.stale,
      onSelect: () => launch('review'),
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
  if ((state?.review_all_page_count ?? 0) > 0) {
    moreActions.push({
      label: `复核全部已保存图片（${state?.review_all_page_count} 页）`,
      disabled: busy || !state?.text_configured || state?.stale,
      hint: '包含已通过的页面，重新检查当前版本',
      onSelect: () => launch('review', false, 'standard', true),
    })
  }
  if (page?.url) {
    moreActions.unshift({ label: '重新生成本页', disabled: busy || !state?.configured || state?.stale,
      hint: '调用生图接口生成新图片', onSelect: () => launch('slide') })
  }
  if (project.generation_method === 'codex-ppt' && state?.fast_sample_available && sampleNeeded) {
    moreActions.unshift({
      label: '快速生成样张',
      disabled: busy || !state.configured,
      hint: '一次规划文案与设计，生成后仍需审核和确认',
      onSelect: () => launch('sample', false, 'combined'),
    })
  }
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
        paneRequest={paneRequest}
        chatLabel="编辑"
        chat={
          <>
            <ConversationHeader
              title={projectTitle(project)}
              stage={ready ? 3 : 2}
              busy={(active && run?.status !== 'waiting_user') || starting}
              error={!ready && !!runError}
              detail={
                ready
                  ? `已生成 ${pages.length} 页，可以预览和导出`
                  : statusText ?? (runError ? '生成失败，可查看原因后重试' : `已生成 ${completed} / ${pages.length} 页`)
              }
            />
            <ImageDeckConversation
              project={project}
              pages={pages}
              page={page}
              runs={runs.data ?? []}
              now={now}
              ready={ready}
              busy={busy}
              starting={starting}
              error={selectionError ?? (staleSelections ? '部分选区对应的页面版本已更新，请移除这些选区后重新框选。' : error ? errorMessage(error) : undefined)}
              canRegenerate={(!!selections.length || !!page?.url) && !staleSelections && !busy && !!instruction.trim() && !!state?.text_configured && !state.stale}
              selections={selections}
              selecting={selecting}
              onToggleSelect={toggleSelecting}
              onRemoveSelection={removeSelection}
              onClearSelections={() => { setSelections([]); setSelectionError(undefined) }}
              onApplyEdit={(item) => action.mutate({ path: item.input.edit_targets?.length ? '/apply-edits' : `/pages/${item.input.slide_id}/apply-edit`, body: { revision: state?.revision, run_id: item.id } })}
              onFixPage={(id) => { setSelected(id); setSelecting(true); showPane('preview') }}
              canSaveNotes={
                !!page && !busy && hasStarted && notes !== page.speaker_notes && !state?.stale
              }
              instruction={instruction}
              notes={notes}
              onSelectPage={setSelected}
              onInstructionChange={setInstruction}
              onNotesChange={(value) =>
                setNotesDrafts((drafts) => ({ ...drafts, [notesKey]: value }))
              }
              onRegenerate={() => launch('edit')}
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
          {page?.url && <button type="button" disabled={busy} aria-pressed={selecting}
            aria-label={selecting ? "完成框选" : "框选修改内容"} title={selecting ? "完成框选" : "框选修改内容"}
            className="workspace-icon-button disabled:opacity-40"
            onClick={toggleSelecting}><Scan className="size-4" /></button>}
          <ImageDeckHeaderActions
            primary={primary}
            secondary={secondary}
            exportDisabled={!ready || busy || exporter.isPending}
            exporting={exporter.isPending}
            onExport={(format) => exporter.mutate(format)}
            moreActions={moreActions}
          />
          <PreviewToggle placement="preview" />
        </header>
        <div className="image-deck-context flex min-h-11 shrink-0 items-center gap-x-3 gap-y-1 border-b border-line bg-surface/60 px-5 py-2 text-xs">
          {page ? <div className="flex min-w-0 flex-1 basis-full items-center gap-3">
            <select
              aria-label="编辑页面"
              title={`${page.position}. ${page.title}`}
              value={page.id}
              onChange={(event) => setSelected(event.target.value)}
              className="min-w-0 flex-1 truncate rounded-md border-0 bg-transparent py-1.5 pr-2 text-sm text-ink-soft focus-visible:outline-2 focus-visible:outline-accent"
            >
              {pages.map((item) => <option key={item.id} value={item.id}>{item.position}. {item.title}</option>)}
            </select>
            <label className="flex shrink-0 items-center gap-1.5 border-l border-line pl-3 text-xs text-ink-muted">
              版本
              <select aria-label="页面版本" value={currentVersion?.id ?? ''} disabled={busy || state?.stale || !page.versions.length}
                onChange={(event) => action.mutate({ path: `/pages/${page.id}/version`, body: { revision: state?.revision, version_id: event.target.value } })}
                className="max-w-16 rounded-md bg-transparent py-1.5 pr-1 text-xs disabled:opacity-40">
                {!page.versions.length && <option value="">暂无</option>}
                {page.versions.map((version, index) => <option key={version.id} value={version.id}>{index + 1}</option>)}
              </select>
            </label>
          </div> : <p className="min-w-0 flex-1 truncate text-sm text-ink-soft">{projectTitle(project)}</p>}
          {page?.id === state?.sample_id && (
            <span className="shrink-0 rounded-md bg-accent/8 px-2 py-1 text-accent">代表样张</span>
          )}
          {active && run?.status === 'waiting_user' && <span className="shrink-0 text-accent">任务已暂停，等待确认</span>}
          {sourceReview?.acceptable && <span className="image-deck-source-status shrink-0 text-positive">来源校验已通过</span>}
          {awaitingReview && <span className="shrink-0 text-warning">待复核</span>}
          {active && run?.status !== 'waiting_user' && page?.stage && page.stage !== 'ready' && page.stage !== 'failed' && (
            <span className="shrink-0 text-ink-muted">
              {page.stage === 'planning'
                ? '正在编排本页'
                : page.stage === 'repairing'
                  ? '正在本地清除编号'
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
            {ready ? `${completed} / ${pages.length} 页已就绪` : `已保存 ${saved} / ${pages.length || project.page_count} 页 · 已通过 ${completed} 页`}
          </span>
        </div>
        {(selecting || !!selections.length) && <div className="flex flex-wrap items-center gap-2 border-b border-line bg-accent/5 px-5 py-2 text-xs text-accent">
          <span className="min-w-0 flex-1">{selections.length ? `已选 ${editTargets.length} 页 · ${selections.length} 处，可继续框选或切页添加，然后在聊天框输入修改要求。` : '拖动框选内容，可连续选择多处，也可切页继续添加。'}</span>
          {!!currentSelections.length && <button type="button" disabled={busy} onClick={() => { setSelections((items) => items.filter((item) => item.pageId !== page?.id)); setSelectionError(undefined) }}>清除本页</button>}
          {!!selections.length && <button type="button" disabled={busy} onClick={() => { setSelections([]); setSelectionError(undefined) }}>清空全部</button>}
          {selectionError && <p role="alert" className="w-full text-negative">{selectionError}</p>}
        </div>}
        {(error ||
          runError ||
          (!active && !!state?.repair_page_ids?.length) ||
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
            {!active && !!state?.repair_page_ids?.length && (
              <p role="alert" className="text-warning">
                第 {pages.filter((item) => item.requires_regeneration).map((item) => item.position).join('、')} 页需要检查内部编号，可批量修复。也可框选内容，在聊天框告诉 Agent 删除或替换，检查预览后保存。
                {state?.local_repair_available === false && ' 本地文字识别尚未安装，暂无法自动修复。'}
              </p>
            )}
            {error && (
              <p role="alert" className="text-negative">
                {errorMessage(error)}
              </p>
            )}
            {runError && (
              <p role="alert" className="text-negative">
                {runError.length > 100 ? '上次任务未通过，详细原因见左侧任务记录。' : runError}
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
                <ImageDeckCanvas key={page.url} url={page.url} title={page.title} selecting={selecting && !busy} selections={currentSelections}
                  disabled={busy} onRemove={removeSelection}
                  onSelect={(rect) => {
                    if (!currentVersion) { setSelectionError('当前图片缺少可编辑版本，请刷新后重试。'); return }
                    if (rect.width * rect.height > .15 || currentSelections.reduce((sum, item) => sum + item.rect.width * item.rect.height, rect.width * rect.height) > .15) {
                      setSelectionError('本页选区总面积过大，请缩小选区或分批修改。'); return
                    }
                    if (currentSelections.length >= 20 || selections.length >= 60) { setSelectionError('每页最多 20 个选区，一次最多 60 个。'); return }
                    setSelections((items) => [...items, { id: crypto.randomUUID(), pageId: page.id, versionId: currentVersion.id, rect }])
                    setSelectionError(undefined)
                  }} />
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
          page.error.length > 100 ? <details className="shrink-0 px-5 pb-3 text-xs leading-6 text-ink-muted">
            <summary className="cursor-pointer">本页审核需处理，查看原因</summary>
            <div className="max-h-24 overflow-auto">{reviewReasons([page.error]).map((reason) => <p key={reason}>{reason}</p>)}</div>
          </details> : <p role="alert" className="shrink-0 px-5 pb-3 text-xs leading-6 text-negative">{page.error}</p>
        )}
        {(cleanupComplete || awaitingReview) && (
          <div role="status" className="shrink-0 px-5 pb-3 text-xs leading-6">
            <p className="text-positive">{cleanupComplete ? '编号清理完成' : currentVersion?.repair ? '局部修改已保存' : '图片已保存'}</p>
            {awaitingReview && (
              <>
                <div className="flex flex-wrap items-center gap-x-3">
                  <p className="text-warning">{reviewExecutionError ? '复核执行失败，尚未得到新结论。' : '尚未完成复核。'}</p>
                  <button type="button" disabled={busy || !state?.text_configured || state?.stale || !reviewAvailable}
                    className="font-medium text-accent underline underline-offset-2 disabled:opacity-40"
                    onClick={() => launch('review')}>{reviewExecutionError ? '重试待复核页面' : '一键复核'}（{state?.review_page_count} 页）</button>
                </div>
                {reviewExecutionError && <p role="alert" className="text-negative">{reviewExecutionError}</p>}
                {!!previousReviewIssues.length && (
                  <details className="text-ink-muted">
                    <summary className="cursor-pointer">历史审核意见（非本次结论）</summary>
                    <div className="max-h-24 overflow-auto">{previousReviewIssues.map((issue, index) => <p key={index}>{issue}</p>)}</div>
                  </details>
                )}
              </>
            )}
          </div>
        )}
        {!!previousReviewIssues.length && !awaitingReview && (
          <details className="shrink-0 px-5 pb-3 text-xs leading-6 text-ink-muted">
            <summary className="cursor-pointer">审核意见（{previousReviewIssues.length} 项）</summary>
            <div className="max-h-24 overflow-auto">{[...new Set(previousReviewIssues)].map((issue, index) => <p key={index}>{issue}</p>)}</div>
          </details>
        )}
        {sourceReview?.acceptable && sourceReview.issues.some((issue) => issue.severity === 'warning') && (
          <details className="shrink-0 px-5 pb-3 text-xs leading-6 text-ink-muted">
            <summary className="cursor-pointer">资料补充提示（不影响本页生成）</summary>
            <div className="max-h-24 overflow-auto">{sourceReview.issues.filter((issue) => issue.severity === 'warning').map((issue, index) => <p key={index}>{issue.message}</p>)}</div>
          </details>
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
                    {selections.some((rect) => rect.pageId === item.id) && <span className="absolute left-1 top-1 rounded bg-accent px-1.5 py-0.5 text-[10px] text-white">{selections.filter((rect) => rect.pageId === item.id).length} 处选区</span>}
                    {item.status === 'failed' && (
                      <span
                        className="absolute right-1 top-1 size-2 rounded-full bg-negative"
                        aria-label="生成失败"
                      />
                    )}
                    {item.status === 'awaiting_review' && (
                      <span className="absolute right-1 top-1 rounded bg-warning/90 px-1.5 py-0.5 text-[10px] text-white">待复核</span>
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
