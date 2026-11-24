import { Image as ImageIcon, Loader2, Send, Scan, X } from 'lucide-react'
import { useEffect, useRef, useState } from 'react'
import { Button } from '@/components/ui/Button'
import { runIsActive, type AgentRun } from '@/features/agents/api'
import type { ProjectDetail } from '@/features/projects/types'
import { cn } from '@/lib/utils'
import { METHOD_NAMES, currentImageVersion, type ImagePage, type ImageEditSelection } from './api'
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
  canSelectVersion,
  canSaveNotes,
  instruction,
  notes,
  onSelectPage,
  onInstructionChange,
  onNotesChange,
  onSelectVersion,
  onRegenerate,
  onSaveNotes,
  selections,
  selecting,
  onToggleSelect,
  onRemoveSelection,
  onClearSelections,
  onApplyEdit,
  onFixPage,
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
  canSelectVersion: boolean
  canSaveNotes: boolean
  instruction: string
  notes: string
  onSelectPage: (id: string) => void
  onInstructionChange: (value: string) => void
  onNotesChange: (value: string) => void
  onSelectVersion: (id: string) => void
  onRegenerate: () => void
  onSaveNotes: () => void
  selections: ImageEditSelection[]
  selecting: boolean
  onToggleSelect: () => void
  onRemoveSelection: (id: string) => void
  onClearSelections: () => void
  onApplyEdit: (run: AgentRun) => void
  onFixPage: (id: string) => void
}) {
  const [tab, setTab] = useState<'revision' | 'notes'>('revision')
  const historyRef = useRef<HTMLDivElement>(null)
  const history = runs
    .filter((run) => run.skill_name === project.generation_method)
    .slice()
    .reverse()
  const latest = history.at(-1)
  useEffect(() => {
    const node = historyRef.current
    if (node) node.scrollTop = node.scrollHeight
  }, [latest?.id, latest?.status, latest?.progress, starting, error, tab])

  return (
    <div className="image-deck-editor flex min-h-0 flex-1 flex-col">
      <div className="shrink-0 border-b border-line px-5 pt-4">
        <p className="mb-2 text-xs text-ink-muted">
          {METHOD_NAMES[project.generation_method]}
          <span className="mx-2">·</span>
          {project.skill_style}
        </p>
        <div role="tablist" aria-label="页面编辑工具" className="flex gap-5">
          {(
            [
              ['revision', '修改页面'],
              ['notes', '演讲备注'],
            ] as const
          ).map(([value, label]) => (
            <button
              key={value}
              type="button"
              id={`image-deck-tab-${value}`}
              role="tab"
              aria-selected={tab === value}
              aria-controls={`image-deck-panel-${value}`}
              tabIndex={tab === value ? 0 : -1}
              onClick={() => setTab(value)}
              onKeyDown={(event) => {
                if (!['ArrowLeft', 'ArrowRight', 'Home', 'End'].includes(event.key)) return
                event.preventDefault()
                const next =
                  event.key === 'Home'
                    ? 'revision'
                    : event.key === 'End'
                      ? 'notes'
                      : value === 'revision'
                        ? 'notes'
                        : 'revision'
                setTab(next)
                document.getElementById(`image-deck-tab-${next}`)?.focus()
              }}
              className={cn(
                '-mb-px border-b-2 py-2.5 text-sm',
                tab === value
                  ? 'border-ink font-medium text-ink'
                  : 'border-transparent text-ink-muted hover:text-ink',
              )}
            >
              {label}
            </button>
          ))}
        </div>
      </div>
      <section
        role="tabpanel"
        id={`image-deck-panel-${tab}`}
        aria-labelledby={`image-deck-tab-${tab}`}
        className="flex min-h-0 flex-1 flex-col"
      >
        {tab === 'revision' ? (
          <>
            <div
              ref={historyRef}
              role="log"
              aria-label="页面修改记录"
              aria-live="polite"
              aria-relevant="additions text"
              className="conversation-scroll space-y-6"
            >
              <div className="text-sm leading-6 text-ink-soft">
                <p className="mb-2 flex items-center gap-2 font-medium text-ink">
                  <ImageIcon className="size-4 text-accent" />
                  AI PPT
                </p>
                <p>
                  {ready
                    ? '页面已生成。选择一页，在下方告诉我需要怎样调整。'
                    : '生成进度和修改记录会显示在这里，右侧可预览页面。'}
                </p>
              </div>
              {history.map((run) => {
                const target = pages.find((item) => item.id === run.input.slide_id)
                const sample = run.input.image_action === 'sample'
                const slide = run.input.image_action === 'slide'
                const repair = run.input.image_action === 'repair'
                const edit = run.input.image_action === 'edit'
                const review = run.input.image_action === 'review'
                const instruction =
                  run.instruction ||
                  (review ? '复核已有图片与来源' : repair ? '批量修复编号，保留现有画面' : sample ? '生成代表样张' : slide ? '重新生成这一页' : run.input.reuse_page_count ? '沿用已有结果继续' : '生成图片式 PPT')
                const response = runIsActive(run)
                  ? run.cancel_requested
                    ? '正在取消任务…'
                    : imageRunProgress(run, now)
                  : run.status === 'cancelled'
                    ? review ? '本次复核已取消，已有图片已保留。' : repair || edit ? '本次修改已取消，已有版本已保留。' : '本次生成已取消，已有版本已保留。'
                    : (run.error && (run.error.length > 100 ? review ? '上次复核未完成，请重新复核。' : '本次任务未通过，可展开查看原因。' : run.error)) ||
                      (run.status === 'completed'
                        ? review
                          ? '已有图片复核完成，审核意见可在下方任务详情中查看。'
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
                    <p
                      className={cn(
                        'flex items-start gap-2 text-sm leading-6',
                        run.error ? 'text-negative' : 'text-ink-soft',
                      )}
                    >
                      {runIsActive(run) && run.status !== 'waiting_user' && (
                        <Loader2 className="mt-1 size-3.5 shrink-0 animate-spin" />
                      )}
                      <span className="min-w-0 whitespace-pre-wrap break-words">{response}</span>
                    </p>
                    {run.error && run.error.length > 100 && <details className="text-xs leading-6 text-ink-muted">
                      <summary className="cursor-pointer">查看详细原因</summary>
                      <div className="max-h-48 overflow-auto break-words">{reviewReasons([run.error]).map((reason) => <p key={reason}>{reason}</p>)}</div>
                    </details>}
                    {repair && !!run.result?.manual?.length && <div className="flex flex-wrap gap-2">
                      {run.result.manual.map((item) => <button key={item.position} type="button" disabled={busy}
                        onClick={() => { const target = pages.find((p) => p.position === item.position); if (target) onFixPage(target.id) }}
                        title={item.message} className="rounded-md border border-line px-2 py-1 text-xs text-accent disabled:opacity-40">框选修复第 {item.position} 页</button>)}
                    </div>}
                    {edit && run.result?.preview_url && <div className="space-y-2 rounded-xl border border-line p-3">
                      <img src={run.result.preview_url} alt="局部修改预览" className="w-full rounded-lg" />
                      <p className="text-xs leading-5 text-ink-muted">请核对改动内容。替换文字使用本地字体，可能与原图字体不同。</p>
                      <Button size="sm" disabled={busy || !!run.result.applied_version_id || run.status !== 'completed'} onClick={() => onApplyEdit(run)}>
                        {run.result.applied_version_id ? '已保存' : '保存本次修改'}
                      </Button>
                    </div>}
                    {edit && !!run.result?.edits?.length && <div className="space-y-3 rounded-xl border border-line p-3">
                      <p className="text-xs text-ink-muted">请逐页检查预览，再一起保存。原图保留在历史版本中。</p>
                      {run.result.edits.map((preview) => <div key={preview.page_id} className="space-y-1.5">
                        <button type="button" className="text-xs text-accent" onClick={() => onSelectPage(preview.page_id)}>第 {preview.position} 页 · {preview.title}</button>
                        <img src={preview.preview_url} alt={`第 ${preview.position} 页批量修改预览`} className="w-full rounded-lg" />
                      </div>)}
                      <Button size="sm" disabled={busy || !!run.result.applied_versions || run.status !== 'completed'} onClick={() => onApplyEdit(run)}>
                        {run.result.applied_versions ? '已全部保存' : `一起保存 ${run.result.edits.length} 页修改`}
                      </Button>
                    </div>}
                    {edit && !!run.result?.manual?.length && <div className="space-y-2 text-xs text-negative">
                      {run.result.manual.map((item) => <div key={item.position}>
                        <p>第 {item.position} 页：{item.message}</p>
                        {item.page_id && <button type="button" disabled={busy} className="mt-1 text-accent" onClick={() => onFixPage(item.page_id!)}>重新框选第 {item.position} 页</button>}
                      </div>)}
                    </div>}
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
                <PageSelect pages={pages} page={page} onSelect={onSelectPage} />
                <div className="composer-box mt-3">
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
                    placeholder={selections.length ? '例如：删除全部选区；或第 4 页选区 1 改成“新的文字”…' : '告诉项目 Agent 怎么改，例如：把“工作区”改成“Workspace”…'}
                    onKeyDown={(event) => {
                      if ((event.metaKey || event.ctrlKey) && event.key === 'Enter' && canRegenerate) onRegenerate()
                    }}
                    className="block h-20 w-full resize-none bg-transparent text-sm leading-6 placeholder:text-ink-muted focus:outline-none disabled:opacity-50"
                  />
                  <div className="mt-2 flex flex-wrap items-center justify-between gap-2">
                    <label className="flex items-center gap-2 text-xs text-ink-muted">
                      版本
                      <select
                        aria-label="页面版本"
                        value={currentImageVersion(page)?.id ?? ''}
                        disabled={!canSelectVersion || !page.versions.length}
                        onChange={(event) => onSelectVersion(event.target.value)}
                        className="min-w-0 rounded-md border border-line bg-surface px-2 py-1.5 text-xs"
                      >
                        {!page.versions.length && <option value="">暂无</option>}
                        {page.versions.map((version, index) => (
                          <option key={version.id} value={version.id}>
                            {index + 1}
                          </option>
                        ))}
                      </select>
                    </label>
                    <button type="button" disabled={busy || !page.url} aria-pressed={selecting}
                      onClick={onToggleSelect} className="text-xs text-accent disabled:opacity-40"><Scan className="mr-1 inline size-3.5" />{selecting ? '完成框选' : '批量框选'}</button>
                    <Button size="sm" disabled={!canRegenerate} onClick={onRegenerate}>
                      <Send className="size-3.5" />
                      发送给 Agent
                    </Button>
                  </div>
                </div>
              </div>
            )}
          </>
        ) : page ? (
          <>
            <div className="conversation-scroll flex flex-col">
              <PageSelect pages={pages} page={page} onSelect={onSelectPage} />
              <p className="mb-3 mt-4 text-xs text-ink-muted">
                随 PowerPoint 导出，不显示在页面画面中。
              </p>
              <textarea
                aria-label="演讲备注"
                maxLength={20000}
                disabled={busy || !page.versions.length}
                value={notes}
                onChange={(event) => onNotesChange(event.target.value)}
                placeholder="为这一页添加演讲备注…"
                className="min-h-40 w-full flex-1 resize-none rounded-lg border border-line p-3 text-sm leading-6 focus:border-accent focus:outline-none"
              />
            </div>
            <div className="conversation-composer flex items-center justify-between gap-2">
              <span className="text-xs text-ink-muted">
                {notes === page.speaker_notes ? '已保存' : '有未保存的修改'}
              </span>
              <Button size="sm" disabled={!canSaveNotes} onClick={onSaveNotes}>
                保存备注
              </Button>
            </div>
          </>
        ) : (
          <div className="conversation-scroll text-sm text-ink-muted">
            页面生成后，可添加演讲备注。
          </div>
        )}
      </section>
    </div>
  )
}

function PageSelect({
  pages,
  page,
  onSelect,
}: {
  pages: ImagePage[]
  page: ImagePage
  onSelect: (id: string) => void
}) {
  return (
    <select
      aria-label="编辑页面"
      value={page.id}
      onChange={(event) => onSelect(event.target.value)}
      className="block w-full min-w-0 truncate rounded-lg border border-line bg-surface px-3 py-2 text-xs text-ink-soft"
    >
      {pages.map((item) => (
        <option key={item.id} value={item.id}>
          {item.position}. {item.title}
        </option>
      ))}
    </select>
  )
}
