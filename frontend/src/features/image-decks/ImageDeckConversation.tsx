import { Check, ChevronDown, Image as ImageIcon, Loader2, Send, Scan, X } from 'lucide-react'
import { useEffect, useRef, useState, type ReactNode } from 'react'
import { Button } from '@/components/ui/Button'
import { MenuItem, MenuPopover } from '@/components/ui/MenuPopover'
import { AgentActivity } from '@/features/agents/AgentActivity'
import { runIsActive, type AgentRun } from '@/features/agents/api'
import type { ProjectDetail } from '@/features/projects/types'
import { cn } from '@/lib/utils'
import { currentImageVersion, type ImagePage, type ImageEditSelection } from './api'
import { imageRunProgress } from './runProgress'
import { reviewReasons } from './reviewReasons'

export function ImageDeckConversation({
  project,
  pages,
  page,
  runs,
  now,
  ready,
  busy,
  starting,
  error,
  canRegenerate,
  instruction,
  onSelectPage,
  onInstructionChange,
  onRegenerate,
  selections,
  selecting,
  onToggleSelect,
  onRemoveSelection,
  onClearSelections,
  onApplyEdit,
  onFixPage,
  recoveryRunId,
  recoveryCard,
}: {
  project: ProjectDetail
  pages: ImagePage[]
  page?: ImagePage
  runs: AgentRun[]
  now: number
  ready: boolean
  busy: boolean
  starting: boolean
  error?: string
  canRegenerate: boolean
  instruction: string
  onSelectPage: (id: string) => void
  onInstructionChange: (value: string) => void
  onRegenerate: () => void
  selections: ImageEditSelection[]
  selecting: boolean
  onToggleSelect: () => void
  onRemoveSelection: (id: string) => void
  onClearSelections: () => void
  onApplyEdit: (run: AgentRun) => void
  onFixPage: (id: string) => void
  recoveryRunId?: string
  recoveryCard?: ReactNode
}) {
  const [historyLimit, setHistoryLimit] = useState(6)
  const historyRef = useRef<HTMLDivElement>(null)
  const history = runs
    .filter((run) => run.skill_name === project.generation_method && !run.input.workflow_phase)
    .slice()
    .reverse()
  const visibleHistory = history.slice(-historyLimit)
  const latest = history.at(-1)
  useEffect(() => {
    const node = historyRef.current
    if (node) node.scrollTop = node.scrollHeight
  }, [latest?.id, latest?.status, starting, error])

  return (
    <div className="image-deck-editor flex min-h-0 flex-1 flex-col">
      <div
        ref={historyRef}
        role="log"
        aria-label="页面修改记录"
        aria-live="polite"
        aria-relevant="additions text"
        className="conversation-scroll space-y-7"
      >
        {recoveryRunId && !visibleHistory.some((run) => run.id === recoveryRunId) && recoveryCard}
        {!history.length && <div className="text-sm leading-6 text-ink-soft">
          <p className="mb-2 flex items-center gap-2 font-medium text-ink">
            <ImageIcon className="size-4 text-accent" />
            AI PPT
          </p>
          <p>
            {ready
              ? '页面已生成。选择一页，在下方告诉我需要怎样调整。'
              : '生成进度和修改记录会显示在这里，右侧可预览页面。'}
          </p>
        </div>}
        {history.length > historyLimit && <button type="button" onClick={() => setHistoryLimit((value) => value + 10)}
          className="mx-auto flex items-center gap-1.5 py-1 text-xs text-ink-muted hover:text-ink">
          查看更早的 {history.length - historyLimit} 条记录
        </button>}
        {visibleHistory.map((run) => {
          const target = pages.find((item) => item.id === run.input.slide_id)
          const sample = run.input.image_action === 'sample'
          const slide = run.input.image_action === 'slide'
          const repair = run.input.image_action === 'repair'
          const edit = run.input.image_action === 'edit'
          const review = run.input.image_action === 'review'
          const prepare = run.input.preparation_only
          const instruction =
            run.instruction ||
            (prepare ? '准备文案与讲稿' : review ? '复核已有图片与来源' : repair ? '批量修复编号，保留现有画面' : sample ? '生成代表样张' : slide ? '重新生成这一页' : run.input.reuse_page_count ? '沿用已有结果继续' : '生成图片式 PPT')
          const response = runIsActive(run)
            ? run.cancel_requested
              ? '正在取消任务…'
              : imageRunProgress(run, now)
            : run.status === 'cancelled'
              ? prepare ? '本次内容准备已停止，已完成内容已保留。' : review ? '本次复核已取消，已有图片已保留。' : repair || edit ? '本次修改已取消，已有版本已保留。' : '本次生成已取消，已有版本已保留。'
              : (run.error && (run.error.length > 100 ? review ? '上次复核未完成，请重新复核。' : '本次任务未通过，可展开查看原因。' : run.error)) ||
                (run.status === 'completed'
                  ? prepare
                    ? '文案、讲稿与必要的跨页审核已完成，可以开始生成图片。'
                    : review
                    ? run.result?.message ?? '已有图片复核完成，可在右侧查看页面。'
                    : edit
                    ? run.result?.applied_version_id || run.result?.applied_versions ? '局部修改已保存为新版本。' : run.result?.message ?? '设计 Agent 已准备好局部修改预览，请检查后保存。'
                    : repair
                    ? `已本地修复 ${run.result?.repaired ?? 0} 页。${run.result?.manual?.length ? `第 ${run.result.manual.map((item) => item.position).join('、')} 页未能自动修复，可点击下方按钮框选，再告诉 Agent 如何修改。` : ''}`
                    : sample
                    ? '代表样张已生成，请在右侧检查并确认。'
                    : slide
                      ? '本页新版本已生成，可在右侧预览。'
                      : '本次页面生成已完成。'
                  : repair || edit ? '本次修改未完成，原图已保留。' : '本次生成未完成，请重试。')
          return (
            <article key={run.id} className="space-y-3">
              <div className="flex justify-end">
                <div className="max-w-[94%] rounded-xl rounded-br-sm bg-surface-soft px-3.5 py-2.5 text-sm leading-6">
                  {target && (
                    <button
                      type="button"
                      onClick={() => onSelectPage(target.id)}
                      className="mb-1 block max-w-full truncate text-xs text-ink-muted hover:text-accent"
                    >
                      第 {target.position} 页 · {target.title}
                    </button>
                  )}
                  <p className="whitespace-pre-wrap break-words">{instruction}</p>
                  {run.input.selection && <p className="mt-1 text-xs text-ink-muted">附带本页框选区域</p>}
                  {!!run.input.edit_targets?.length && <p className="mt-1 text-xs text-ink-muted">附带 {run.input.edit_targets.length} 页 · {run.input.edit_targets.reduce((sum, target) => sum + target.selections.length, 0)} 个选区</p>}
                </div>
              </div>
              {!runIsActive(run) && <p
                className={cn(
                  'flex items-start gap-2 text-sm leading-6',
                  run.error ? 'text-negative' : 'text-ink-soft',
                )}
              >
                <span className="min-w-0 whitespace-pre-wrap break-words">{response}</span>
              </p>}
              {run.error && run.error.length > 100 && <details className="text-xs leading-6 text-ink-muted">
                <summary className="cursor-pointer">查看详细原因</summary>
                <div className="max-h-48 overflow-auto break-words">{reviewReasons([run.error]).map((reason) => <p key={reason}>{reason}</p>)}</div>
              </details>}
              {(repair || edit) && !!run.result?.manual?.length && <MenuPopover label="选择需要处理的页面" align="left" className="w-64"
                trigger={({ open, toggle }) => <button type="button" disabled={busy} aria-haspopup="menu" aria-expanded={open} onClick={toggle}
                  className="inline-flex items-center gap-1.5 py-1 text-xs text-accent disabled:opacity-40"><Scan className="size-3.5" />处理未完成页面（{run.result?.manual?.length}）<ChevronDown className="size-3" /></button>}>
                {({ close }) => run.result?.manual?.map((item) => <MenuItem key={item.position} icon={Scan} hint={item.message} disabled={busy}
                  onSelect={() => { close(); const target = pages.find((p) => p.position === item.position); if (target) onFixPage(target.id) }}>框选修复第 {item.position} 页</MenuItem>)}
              </MenuPopover>}
              {edit && <RunEditPreviews run={run} busy={busy} onApply={() => onApplyEdit(run)} onSelectPage={onSelectPage} />}
              {run.id === recoveryRunId && recoveryCard}
              <AgentActivity key={run.id} projectId={project.id} run={run} showStop={false} />
            </article>
          )
        })}
        {starting && (
          <p role="status" className="flex items-center gap-2 text-sm text-ink-muted">
            <Loader2 className="size-3.5 animate-spin" />
            正在提交任务…
          </p>
        )}
        {error && (
          <p role="alert" className="text-sm leading-6 text-negative">
            {error}
          </p>
        )}
      </div>
      {page && (
        <div className="conversation-composer image-deck-composer">
          <div className="composer-box">
            <p className="mb-3 truncate text-xs text-ink-muted" title={page.title}>第 {page.position} 页 · {page.title}</p>
            {!!selections.length && <div className="mb-2 rounded-lg bg-accent/8 px-2.5 py-2 text-xs text-accent">
              <div className="flex items-center gap-2"><Scan className="size-3.5" />已附上 {new Set(selections.map((item) => item.pageId)).size} 页 · {selections.length} 个选区
                <button type="button" disabled={busy} className="ml-auto disabled:opacity-40" onClick={onClearSelections}>清空</button>
              </div>
              <div aria-label="已附加的全部选区" className="mt-2 flex max-h-40 flex-wrap gap-2 overflow-auto">
                {selections.map((item) => {
                  const target = pages.find((p) => p.id === item.pageId)
                  const number = selections.filter((rect) => rect.pageId === item.pageId).findIndex((rect) => rect.id === item.id) + 1
                  const stale = currentImageVersion(target)?.id !== item.versionId
                  const version = target?.versions.find((value) => value.id === item.versionId)
                  const cropRatio = item.rect.width * (version?.width ?? 16) / (item.rect.height * (version?.height ?? 9))
                  return <div key={item.id} className={cn('relative w-32 overflow-hidden rounded-lg border border-accent/20 bg-surface', stale && 'border-negative text-negative')}>
                    <button type="button" disabled={busy} aria-label={`移除第 ${target?.position} 页选区 ${number}`} onClick={() => onRemoveSelection(item.id)}
                      className="absolute right-0.5 top-0.5 z-10 grid size-5 place-items-center rounded-full border border-line bg-surface shadow-sm disabled:opacity-40"><X className="size-3" /></button>
                    <button type="button" className="block w-full text-left" onClick={() => onSelectPage(item.pageId)}>
                      <div className="flex h-14 items-center justify-center overflow-hidden bg-surface-soft p-1">
                        <div className="relative overflow-hidden" style={{ aspectRatio: cropRatio, width: cropRatio >= 2.3 ? '100%' : undefined, height: cropRatio < 2.3 ? '100%' : undefined }}>
                          {version?.url && <img src={version.url} alt={`第 ${target?.position} 页选区 ${number} 内容`}
                            className="absolute max-w-none" style={{ width: `${100 / item.rect.width}%`, height: `${100 / item.rect.height}%`, left: `${-100 * item.rect.x / item.rect.width}%`, top: `${-100 * item.rect.y / item.rect.height}%` }} />}
                        </div>
                      </div>
                      <span className="block truncate px-2 py-1.5 text-[10px]">第 {target?.position ?? '?'} 页·选区 {number}{stale ? '（已过期）' : ''}</span>
                    </button>
                  </div>
                })}
              </div>
            </div>}
            <textarea
              aria-label="页面修改要求"
              rows={3}
              maxLength={2000}
              disabled={busy}
              value={instruction}
              onChange={(event) => onInstructionChange(event.target.value)}
              placeholder={selections.length ? '例如：删除全部选区；或第 4 页选区 1 改成“新的文字”…' : '告诉我这一页需要怎样调整…'}
              onKeyDown={(event) => {
                if ((event.metaKey || event.ctrlKey) && event.key === 'Enter' && canRegenerate) onRegenerate()
              }}
              className="block h-18 w-full resize-none bg-transparent text-sm leading-6 placeholder:text-ink-muted focus:outline-none disabled:opacity-50"
            />
            <div className="mt-2 flex items-center justify-between gap-2">
              <button type="button" disabled={busy || !page.url} aria-pressed={selecting}
                onClick={onToggleSelect} className="inline-flex items-center gap-1.5 rounded-lg px-1.5 py-1 text-xs text-ink-muted hover:bg-surface-soft hover:text-ink disabled:opacity-40">
                <Scan className="size-3.5" />{selecting ? '完成框选' : '框选内容'}
              </button>
              <div className="flex items-center gap-2">
                <span className="text-[10px] text-ink-muted/65" aria-hidden="true">⌘ / Ctrl ↵</span>
                <Button size="sm" className="size-8 p-0" disabled={!canRegenerate} onClick={onRegenerate} aria-label="发送给 Agent" title="发送修改要求（⌘ / Ctrl + Enter）">
                  <Send className="size-3.5" />
                </Button>
              </div>
            </div>
          </div>
        </div>
      )}
    </div>
  )
}

function RunEditPreviews({ run, busy, onApply, onSelectPage }: { run: AgentRun; busy: boolean; onApply: () => void; onSelectPage: (id: string) => void }) {
  const saved = !!(run.result?.applied_version_id || run.result?.applied_versions)
  const [open, setOpen] = useState(!saved)
  useEffect(() => { if (saved) setOpen(false) }, [saved])
  const previews = run.result?.edits ?? (run.result?.preview_url ? [{ page_id: run.input.slide_id ?? '', position: 0, title: '', preview_url: run.result.preview_url }] : [])
  if (!previews.length) return null
  return <details className="edit-preview-disclosure group/preview" open={open} onToggle={(event) => setOpen(event.currentTarget.open)}>
    <summary className="flex cursor-pointer list-none items-center gap-2 text-xs text-ink-muted hover:text-ink">
      {saved ? <Check className="size-3.5 text-positive" /> : <ImageIcon className="size-3.5" />}
      <span className="flex-1">{saved ? `已保存 ${previews.length} 页修改` : `${previews.length} 页修改预览`}</span>
      <span className="text-ink-muted/65">{open ? '收起' : '查看预览'}</span>
      <ChevronDown className="size-3 transition-transform group-open/preview:rotate-180" />
    </summary>
    <div className="mt-3 space-y-3">
      {previews.map((preview) => <div key={preview.page_id} className="space-y-1.5">
        {!!preview.position && <button type="button" className="max-w-full truncate text-xs text-ink-muted hover:text-ink" onClick={() => onSelectPage(preview.page_id)}>第 {preview.position} 页 · {preview.title}</button>}
        <img loading="lazy" src={preview.preview_url} alt={preview.position ? `第 ${preview.position} 页修改预览` : '局部修改预览'} className="w-full rounded-lg border border-line" />
      </div>)}
      {!saved && <div className="flex flex-wrap items-center justify-between gap-2">
        <p className="text-xs text-ink-muted">核对预览后保存，原图保留在历史版本中。</p>
        <Button size="sm" disabled={busy || run.status !== 'completed'} onClick={onApply}>{previews.length > 1 ? `保存 ${previews.length} 页修改` : '保存本次修改'}</Button>
      </div>}
    </div>
  </details>
}
