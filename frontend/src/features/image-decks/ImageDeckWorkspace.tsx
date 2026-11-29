import { projectTitle } from '@/features/projects/title'
import { useMutation, useQueryClient } from '@tanstack/react-query'
import { ArrowLeft, ArrowRight, Check, Image as ImageIcon, Loader2, Maximize2, Minimize2, Scan, StickyNote } from 'lucide-react'
import { useEffect, useRef, useState } from 'react'
import { request, requestBinary } from '@/api/client'
import { WorkspaceLayout } from '@/components/WorkspaceLayout'
import { ConversationConfirmation } from '@/components/ConversationConfirmation'
import { Dialog } from '@/components/ui/Dialog'
import { ImageDeckNotes } from './ImageDeckNotes'
import { ImageDeckFilmstrip } from './ImageDeckFilmstrip'
import { ImageDeckProjectHeader } from './ImageDeckProjectHeader'
import { useAgentRecovery, useAgentRuns } from '@/features/agents/api'
import { ActiveTaskStopButton } from '@/features/agents/ForceStopButton'
import { AgentRunDetails } from '@/features/agents/AgentRunDetails'
import { skillSession } from '@/features/agents/skillCommands'
import { useOutline, useUnconfirmOutline } from '@/features/outline/api'
import type { ProjectDetail } from '@/features/projects/types'
import { errorMessage } from '@/lib/errors'
import { ImageDeckHeaderActions, type ImageDeckAction } from './ImageDeckHeaderActions'
import { ImageDeckConversation } from './ImageDeckConversation'
import { ImageDeckCanvas } from './ImageDeckCanvas'
import { imageRunProgress, useImageRunClock } from './runProgress'
import { reviewReasons } from './reviewReasons'
import { ImageRunRecovery } from './ImageRunRecovery'
import { ImageRunRecoveryDialog } from './ImageRunRecoveryDialog'
import { recoveryActionLabel, recoveryError, recoveryTitle } from './recovery'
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
  const [showNotes, setShowNotes] = useState(false)
  const [showVersions, setShowVersions] = useState(false)
  const [showPageInfo, setShowPageInfo] = useState(false)
  const [showRecoveryDetails, setShowRecoveryDetails] = useState(false)
  const [confirmationRunId, setConfirmationRunId] = useState<string | null>(null)
  const [fullscreen, setFullscreen] = useState(false)
  const [instruction, setInstruction] = useState('')
  const [notesDrafts, setNotesDrafts] = useState<Record<string, string>>({})
  const [selecting, setSelecting] = useState(false)
  const [paneRequest, setPaneRequest] = useState<{ pane: 'chat' | 'preview'; key: number }>()
  const showPane = (pane: 'chat' | 'preview') => setPaneRequest((previous) => ({ pane, key: (previous?.key ?? 0) + 1 }))
  const toggleSelecting = () => { setSelecting(!selecting); showPane(selecting ? 'chat' : 'preview') }
  const [selections, setSelections] = useState<ImageEditSelection[]>([])
  const [selectionError, setSelectionError] = useState<string>()
  const state = deck.data
  const delivery = skillSession(project)?.delivery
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
  const page = pages.find((p) => p.id === selected)
    ?? (state?.auto_complete && state?.active_run_id ? pages.find((p) => p.status === 'ready') : undefined)
    ?? pages.find((p) => p.id === state?.sample_id)
    ?? pages[0]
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
  const confirmationRun = runs.data?.find((r) => r.id === confirmationRunId)
  const active = !!state?.active_run_id
  const failedRun = !active ? runs.data?.find((item) =>
    item.id === state?.workflow_review?.run_id &&
    ['failed', 'budget_exhausted', 'cancelled'].includes(item.status) && !item.input.preparation_only,
  ) : undefined
  const recovery = useAgentRecovery(project.id, failedRun)
  const retryKeys = useRef<Record<string, string>>({})
  const now = useImageRunClock(active)
  const starting = generation?.status === 'pending'
  useEffect(() => {
    const update = () => setFullscreen(document.fullscreenElement?.id === 'workspace-preview')
    document.addEventListener('fullscreenchange', update)
    return () => document.removeEventListener('fullscreenchange', update)
  }, [])
  const refresh = () => refreshImageDeck(cache, project.id)
  const resume = useMutation({
    mutationFn: async ({ pageId, additionalImages = 0 }: { pageId?: string; additionalImages?: number } = {}) => {
      const extension = recovery.data?.image_budget
      const extending = additionalImages > 0 && additionalImages === extension?.additional_images
      if (!failedRun || (!extending && (pageId ? !recovery.data?.failure?.repairable_page_ids?.includes(pageId) : !recovery.data?.eligible))) throw new Error('请先检查任务恢复条件')
      const key = `${failedRun.id}:${pageId ?? 'all'}:${additionalImages}`
      const requestKey = retryKeys.current[key] ??= crypto.randomUUID()
      return request(`/projects/${project.id}/agent-runs/${failedRun.id}/retry`, {
        method: 'POST', body: JSON.stringify({ request_key: requestKey, ...(pageId ? { page_id: pageId } : {}), additional_images: additionalImages }),
      })
    },
    onSuccess: async (_, options) => {
      if (failedRun) delete retryKeys.current[`${failedRun.id}:${options?.pageId ?? 'all'}:${options?.additionalImages ?? 0}`]
      setShowRecoveryDetails(false)
      await refresh()
    },
    onError: () => void recovery.refetch(),
  })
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
  const launch = (mode: 'sample' | 'all' | 'slide' | 'repair' | 'edit' | 'review', regenerateAll = false, samplePlanning: 'standard' | 'combined' = mode === 'sample' && state?.fast_sample_available ? 'combined' : 'standard', reviewAll = false, targetPageId?: string) => {
    const slideId = targetPageId ?? page?.id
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
  const busy = active || starting || action.isPending || unconfirm.isPending || resume.isPending || generate.isPending
  const sampleNeeded =
    project.presentation?.sample_required && !state?.auto_complete && (!state?.sample_approved || state.stale)
  const reviewPassed = !state?.workflow_review || state.workflow_review.status === 'completed'
  const ready =
    !!state?.pages.length &&
    state.pages.every((p) => p.status === 'ready') &&
    !state.stale &&
    !sampleNeeded && reviewPassed && !active
  const error =
    resume.error ??
    action.error ??
    generation?.error ??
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
  const sampleDecision = !active && !starting && !failedRun && !repairCount && (canContinueSample || sampleReady)
  useEffect(() => {
    if (sampleDecision) setPaneRequest((previous) => ({ pane: 'chat', key: (previous?.key ?? 0) + 1 }))
  }, [sampleDecision])
  const resumeSaved = (state?.resume_page_count ?? 0) > 0
  const reviewAvailable = (state?.review_page_count ?? 0) > 0
  const continuationLabel = resumeSaved ? '沿用已有结果继续' : '生成剩余页面'
  const runError =
    failedRun ? recoveryError(failedRun) : null
  const recoveryDetailsOnly = recovery.data?.action === 'none' ||
    (recovery.data?.action === 'resume' && !recovery.data.eligible)
  const continueFailed = () => {
    if (!failedRun || !recovery.data) return
    if (recoveryDetailsOnly) { void showDialog(setShowRecoveryDetails); return }
    if (busy) return
    if (recovery.data.action === 'resume' && recovery.data.eligible) resume.mutate(undefined)
    else if (recovery.data.action === 'restart') {
      const mode = failedRun.input.image_action
      launch(mode === 'sample' || mode === 'slide' || mode === 'review' ? mode : 'all', false, mode === 'sample' && state?.fast_sample_available ? 'combined' : failedRun.input.sample_planning ?? 'standard', false, failedRun.input.slide_id)
    }
  }
  const editOutline = () => {
    if (!outline.data || busy) return
    unconfirm.mutate(outline.data.revision, { onSuccess: () => setShowRecoveryDetails(false) })
  }
  const recoveryCard = failedRun ? <ImageRunRecovery run={failedRun} recovery={recovery.data}
    error={resume.error || recovery.error ? errorMessage(resume.error ?? recovery.error) : undefined}
    onShowDetails={() => void showDialog(setShowRecoveryDetails)} /> : undefined
  const activeProgress = run ? imageRunProgress(run, now, delivery?.submitted_at) : '任务已排队，正在生成…'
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
        ? '请在预览中检查样张，再回到对话确认。'
        : sampleNeeded
          ? '先生成一页代表样张，确认风格后再生成整份 PPT。'
          : null
  const approveSample = () => {
    if (!state || !samplePage) return
    action.mutate({
      path: '/approve-sample',
      body: { revision: state.revision, version_id: samplePage.selected_version },
    })
  }
  const viewingSample = !!samplePage && page?.id === samplePage.id
  const viewSample = () => {
    if (!samplePage) return
    setSelected(samplePage.id)
    showPane('preview')
  }
  let primary: ImageDeckAction | undefined
  let secondary: ImageDeckAction | undefined
  if (active && run && (run.status === 'waiting_user' || run.pending_image_decisions)) {
    primary = {
      label: '查看待确认请求',
      onSelect: () => void showDialog(() => setConfirmationRunId(run.id)),
    }
  } else if (active) {
    primary = {
      label: repairing ? '正在本地修复' : editing ? 'Agent 正在修改' : run?.input.image_action === 'review' ? '正在复核' : run?.input.reuse_page_count ? '正在继续' : '正在生成',
      disabled: true,
      pending: run?.status !== 'waiting_user',
      onSelect: () => {},
    }
  } else if (starting) {
    primary = { label: '正在启动', disabled: true, pending: true, onSelect: () => {} }
  } else if (failedRun) {
    primary = {
      label: recovery.data ? recoveryActionLabel(failedRun, recovery.data) : '正在检查恢复条件',
      disabled: !recovery.data || (!recoveryDetailsOnly && (busy || !state?.configured)),
      pending: resume.isPending || recovery.isLoading,
      onSelect: continueFailed,
    }
  } else if (repairCount > 0) {
    primary = {
      label: `批量修复（${repairCount} 页）`,
      disabled: busy || state?.stale || !state?.local_repair_available,
      onSelect: () => launch('repair'),
    }
  } else if (!sampleDecision && !ready) {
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
      onSelect: editOutline,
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
  if (project.presentation?.sample_required && state?.sample_id) {
    moreActions.push({
      label: '重新发起样张任务',
      disabled: busy || !state.configured,
      hint: '生成新的代表样张，重新确认整份风格',
      onSelect: () => launch('sample'),
    })
  }
  if (!sampleNeeded && hasStarted) {
    moreActions.push({
      label: project.presentation?.sample_required && state?.sample_id ? '重新生成其余页面' : '整份重新生成',
      disabled: busy || !state?.configured,
      hint: '重新生成页面，已有图片保留为历史版本',
      onSelect: () => launch('all', true),
    })
  }
  if (page?.prompt) {
    moreActions.push({
      label: '生成信息',
      hint: '查看本页实际使用的模型和提示词',
      onSelect: () => void showDialog(setShowGenerationInfo),
    })
  }

  const canSaveNotes = !!page && !busy && hasStarted && notes !== page.speaker_notes && !state?.stale
  const saveNotes = () => {
    if (!page) return
    action.mutate({
      path: `/pages/${page.id}/notes`, method: 'PATCH',
      body: { revision: state?.revision, speaker_notes: notes },
    }, {
      onSuccess: () => setNotesDrafts((drafts) => {
        const next = { ...drafts }
        delete next[notesKey]
        return next
      }),
    })
  }
  const toggleFullscreen = async () => {
    try {
      if (document.fullscreenElement) await document.exitFullscreen()
      else await document.getElementById('workspace-preview')?.requestFullscreen()
    } catch (cause) { setSelectionError(errorMessage(cause)) }
  }
  const showDialog = async (setOpen: (value: boolean) => void) => {
    try {
      if (document.fullscreenElement) await document.exitFullscreen()
      setOpen(true)
    } catch (cause) { setSelectionError(errorMessage(cause)) }
  }
  const pageActionLabels = new Set(['重新生成本页', '生成信息'])
  const taskNeedsAttention = !!(run?.status === 'waiting_user' || run?.pending_image_decisions || error || runError || repairCount || awaitingReview || state?.stale ||
    state?.text_configured === false || state?.image_configured === false || !reviewPassed)
  const detail = ready ? `已生成 ${pages.length} 页，可以预览和导出`
    : failedRun ? recoveryTitle(failedRun, recovery.data)
    : statusText ?? (runError ? '生成失败，可查看原因后重试' : `已生成 ${completed} / ${pages.length} 页`)

  return (
    <>
      <WorkspaceLayout
        initialPane="preview"
        paneRequest={paneRequest}
        chatLabel="对话"
        header={
          <ImageDeckProjectHeader project={project} title={projectTitle(project)} ready={ready}
            busy={(active && run?.status !== 'waiting_user') || starting} needsAttention={taskNeedsAttention}
            detail={detail} primary={primary} secondary={secondary}
            moreActions={moreActions.filter((item) => !pageActionLabels.has(item.label))}
            runs={(runs.data ?? []).filter((item) => item.skill_name === project.generation_method)}
            taskDetails={<>
              <p className="text-xs leading-6 text-ink-muted">已保存 {saved} / {pages.length || project.page_count} 页 · 已通过 {completed} 页</p>
              {active && run?.status === 'waiting_user' && <p className="text-xs text-accent">有生图请求等待确认</p>}
              {(page?.error || awaitingReview || previousReviewIssues.length > 0) && <button type="button"
                className="text-xs text-accent hover:underline" onClick={() => void showDialog(setShowPageInfo)}>查看第 {page?.position} 页审核信息</button>}
              {(error ||
                runError ||
                (!active && !!state?.repair_page_ids?.length) ||
                state?.stale ||
                state?.text_configured === false ||
                state?.image_configured === false) && (
                <div className="space-y-2 text-xs leading-6">
                  {state?.text_configured === false && (
                    <p role="alert" className="text-negative">
                      当前文本模型缺少凭据。可切换到已配置的模型。
                    </p>
                  )}
                  {state?.image_configured === false && (
                    <p role="alert" className="text-negative">
                      生图服务缺少凭据，请联系管理员配置。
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
            </>}
          />
        }
        chat={
          <ImageDeckConversation
            project={project} pages={pages} page={page} runs={runs.data ?? []} now={now}
            recoveryRunId={failedRun?.id} recoveryCard={recoveryCard}
            confirmation={sampleDecision && <ConversationConfirmation
              key={state?.sample_candidate_version_id ?? samplePage?.selected_version}
              actions={samplePage ? <button type="button" className="text-ink-muted hover:underline" onClick={viewSample}>在预览中检查样张 ↗</button> : undefined}
              title="确认代表样张"
              description={canContinueSample ? '按样张的风格生成其余页面？' : '检查样张的文字、风格与构图后确认。'}
              busy={busy}
              error={error ? errorMessage(error) : null}
              choices={[
                ...(canContinueSample
                  ? [{ label: resumeSaved ? '确认样张并继续生成' : '确认样张并生成剩余页面', disabled: !state?.configured, onSelect: () => launch('all') }]
                  : viewingSample ? [{ label: '确认样张', onSelect: approveSample }] : []),
              ]}
            />}
            ready={ready} busy={busy} starting={starting}
            error={selectionError ?? (staleSelections ? '部分选区对应的页面版本已更新，请移除这些选区后重新框选。' : error ? errorMessage(error) : undefined)}
            canRegenerate={(!!selections.length || !!page?.url) && !staleSelections && !busy && !!instruction.trim() && !!state?.text_configured && !state.stale}
            selections={selections}
            onRemoveSelection={removeSelection} onClearSelections={() => { setSelections([]); setSelectionError(undefined) }}
            onApplyEdit={(item) => action.mutate({ path: item.input.edit_targets?.length ? '/apply-edits' : `/pages/${item.input.slide_id}/apply-edit`, body: { revision: state?.revision, run_id: item.id } })}
            onFixPage={(id) => { setSelected(id); setSelecting(true); showPane('preview') }}
            instruction={instruction} onSelectPage={setSelected} onInstructionChange={setInstruction}
            onRegenerate={() => launch('edit')}
          />
        }
      >
        <header className="image-deck-preview-toolbar">
          <h2 className="sr-only">页面预览</h2>
          <div className="flex shrink-0 items-center">
            <button type="button" aria-label="上一页" title="上一页" className="workspace-icon-button disabled:opacity-30"
              disabled={pageIndex <= 0} onClick={() => setSelected(pages[pageIndex - 1].id)}><ArrowLeft className="size-4" /></button>
            <button type="button" aria-label="下一页" title="下一页" className="workspace-icon-button disabled:opacity-30"
              disabled={pageIndex < 0 || pageIndex >= pages.length - 1} onClick={() => setSelected(pages[pageIndex + 1].id)}><ArrowRight className="size-4" /></button>
          </div>
          <div className="ml-auto flex shrink-0 items-center gap-1">
            <ActiveTaskStopButton projectId={project.id} active={active} />
            <button type="button" disabled={busy || !page?.url} aria-pressed={selecting}
              aria-label={selecting ? '完成框选' : '框选修改内容'} title={selecting ? '完成框选' : '框选修改内容'}
              className="workspace-icon-button disabled:opacity-35" onClick={toggleSelecting}><Scan className="size-4" /></button>
            <ImageDeckHeaderActions
              exportDisabled={!ready || busy || exporter.isPending} exporting={exporter.isPending}
              onExport={(format) => exporter.mutate(format)} moreActions={moreActions.filter((item) => pageActionLabels.has(item.label))}
              notesOpen={showNotes} notesDisabled={!page || !hasStarted} onToggleNotes={() => setShowNotes(!showNotes)}
              versionLabel={currentVersion ? `当前版本 ${page!.versions.findIndex((version) => version.id === currentVersion.id) + 1}` : undefined}
              versionsDisabled={!page?.versions.length} onShowVersions={() => void showDialog(setShowVersions)} onShowPageInfo={() => void showDialog(setShowPageInfo)}
            />
          </div>
        </header>
        {(selecting || !!selections.length) && <div className="flex flex-wrap items-center gap-2 border-b border-line bg-accent/5 px-5 py-2 text-xs text-accent">
          <span className="min-w-0 flex-1">{selections.length ? `已选 ${editTargets.length} 页 · ${selections.length} 处，可继续框选或切页添加，然后在聊天框输入修改要求。` : '拖动框选内容，可连续选择多处，也可切页继续添加。'}</span>
          {!!currentSelections.length && <button type="button" disabled={busy} onClick={() => { setSelections((items) => items.filter((item) => item.pageId !== page?.id)); setSelectionError(undefined) }}>清除本页</button>}
          {!!selections.length && <button type="button" disabled={busy} onClick={() => { setSelections([]); setSelectionError(undefined) }}>清空全部</button>}
          {selectionError && <p role="alert" className="w-full text-negative">{selectionError}</p>}
        </div>}
        <div className="image-deck-stage">
          {deck.isError && !state ? (
            <div role="alert" className="max-w-md p-6 text-center">
              <p className="text-sm text-negative">页面加载失败，请重试。</p>
              <button type="button" disabled={deck.isFetching} onClick={() => void deck.refetch()}
                className="mt-3 text-sm text-accent hover:underline disabled:opacity-50">
                {deck.isFetching ? '正在重试…' : '重试加载'}
              </button>
            </div>
          ) : deck.isPending ? (
            <Loader2 aria-label="正在加载页面" className="size-6 animate-spin text-ink-muted" />
          ) : page ? (
            <div className="image-deck-frame overflow-hidden rounded-sm bg-white shadow-slide">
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
                        : failedRun
                          ? recoveryTitle(failedRun, recovery.data)
                        : page.status === 'failed'
                          ? page.failure_phase === 'preparation' ? '生成准备中断，尚未生成图片' : '本页生成未完成，请查看任务记录。'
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
        {showNotes && page && <ImageDeckNotes page={page} notes={notes} disabled={busy || !page.versions.length}
          canSave={canSaveNotes} saving={action.isPending} onChange={(value) => setNotesDrafts((drafts) => ({ ...drafts, [notesKey]: value }))}
          onSave={saveNotes} onClose={() => setShowNotes(false)} />}
        {!!pages.length && <ImageDeckFilmstrip pages={pages} page={page} selections={selections} onSelect={setSelected} />}
        <footer className="image-deck-preview-footer">
          <button type="button" disabled={!page || !hasStarted} aria-label="演讲备注" aria-expanded={showNotes} aria-controls={showNotes ? 'image-deck-notes' : undefined}
            onClick={() => setShowNotes(!showNotes)} className="flex items-center gap-1.5 rounded-md px-2 py-1 text-xs text-ink-muted hover:bg-surface-soft disabled:opacity-35">
            <StickyNote className="size-3.5" />备注{page && notes !== page.speaker_notes && <span aria-label="有未保存的备注" className="size-1.5 rounded-full bg-accent" />}
          </button>
          <span aria-label="当前页码" className="image-deck-page-count">{pageIndex >= 0 ? pageIndex + 1 : 0} / {pages.length}</span>
          <button type="button" aria-label={fullscreen ? '退出全屏预览' : '全屏预览'} title={fullscreen ? '退出全屏预览' : '全屏预览'}
            className="workspace-icon-button ml-auto" onClick={() => void toggleFullscreen()}>
            {fullscreen ? <Minimize2 className="size-4" /> : <Maximize2 className="size-4" />}
          </button>
        </footer>
      </WorkspaceLayout>
      {confirmationRun && (confirmationRun.status === 'waiting_user' || !!confirmationRun.pending_image_decisions) && <Dialog title="确认生图重发" description="以下生图请求未能确认结果，请逐项决定是否重发。" onClose={() => setConfirmationRunId(null)}>
        <AgentRunDetails key={confirmationRun.id} projectId={project.id} run={confirmationRun} confirmationsOnly
          onDecided={async (updated) => {
            await refresh()
            if (updated.status !== 'waiting_user' && !updated.pending_image_decisions) setConfirmationRunId(null)
          }} />
      </Dialog>}
      {showRecoveryDetails && failedRun && <ImageRunRecoveryDialog run={failedRun} recovery={recovery.data}
        onClose={() => setShowRecoveryDetails(false)} onEditOutline={editOutline}
        onContinue={continueFailed} onRepairPage={(pageId) => resume.mutate({ pageId })} onExtendBudget={(additionalImages) => resume.mutate({ additionalImages })} continuing={resume.isPending} continueDisabled={busy || recovery.isLoading}
        editing={unconfirm.isPending} editDisabled={busy || !outline.data}
        error={resume.error || unconfirm.error || recovery.error ? errorMessage(resume.error ?? unconfirm.error ?? recovery.error) : undefined} />}
      {showVersions && page && <Dialog title="历史版本" description={`第 ${page.position} 页 · ${page.title}`} onClose={() => setShowVersions(false)}>
        {action.error && <p role="alert" className="mb-3 text-sm text-negative">{errorMessage(action.error)}</p>}
        <div className="space-y-3">
          {page.versions.map((version, index) => ({ version, number: index + 1 })).reverse().map(({ version, number }) => (
            <button type="button" key={version.id} disabled={busy || state?.stale || currentVersion?.id === version.id} aria-pressed={currentVersion?.id === version.id}
              onClick={() => action.mutate({ path: `/pages/${page.id}/version`, body: { revision: state?.revision, version_id: version.id } }, { onSuccess: () => setShowVersions(false) })}
              className="flex w-full items-center gap-4 rounded-xl border border-line p-3 text-left hover:bg-surface-soft disabled:opacity-40">
              <img src={version.url} alt={`版本 ${number} 预览`} className="aspect-video w-28 rounded border border-line object-contain" />
              <span className="flex-1 text-sm">版本 {number}</span>
              {currentVersion?.id === version.id && <span className="flex items-center gap-1 text-xs text-positive"><Check className="size-3.5" />当前版本</span>}
            </button>
          ))}
        </div>
      </Dialog>}
      {showPageInfo && <Dialog title="页面信息与审核" description={page ? `第 ${page.position} 页 · ${page.title}` : '页面尚未生成'} onClose={() => setShowPageInfo(false)}>
        <div className="mb-4 space-y-2 text-xs leading-6 text-ink-muted">
          {page?.id === state?.sample_id && <p>代表样张</p>}
          {sourceReview?.acceptable && <p className="text-positive">来源校验已通过</p>}
          {page && <p>{page.status === 'ready' ? '本页已就绪' : page.status === 'generating' ? '正在生成本页' : page.status === 'awaiting_review' ? '待复核' : page.status === 'failed' ? '本页需要处理' : '等待生成'}</p>}
        </div>
        {page?.error && (
          page.error.length > 100 ? <details className="mb-3 text-xs leading-6 text-ink-muted">
            <summary className="cursor-pointer">本页审核需处理，查看原因</summary>
            <div className="max-h-24 overflow-auto">{reviewReasons([page.error]).map((reason) => <p key={reason}>{reason}</p>)}</div>
          </details> : <p role="alert" className="mb-3 text-xs leading-6 text-negative">{page.error}</p>
        )}
        {(cleanupComplete || awaitingReview) && (
          <div role="status" className="mb-3 text-xs leading-6">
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
          <details className="mb-3 text-xs leading-6 text-ink-muted">
            <summary className="cursor-pointer">审核意见（{previousReviewIssues.length} 项）</summary>
            <div className="max-h-24 overflow-auto">{[...new Set(previousReviewIssues)].map((issue, index) => <p key={index}>{issue}</p>)}</div>
          </details>
        )}
        {sourceReview?.acceptable && sourceReview.issues.some((issue) => issue.severity === 'warning') && (
          <details className="mb-3 text-xs leading-6 text-ink-muted">
            <summary className="cursor-pointer">资料补充提示（不影响本页生成）</summary>
            <div className="max-h-24 overflow-auto">{sourceReview.issues.filter((issue) => issue.severity === 'warning').map((issue, index) => <p key={index}>{issue.message}</p>)}</div>
          </details>
        )}
      </Dialog>}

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
