import { Image as ImageIcon, Loader2, RefreshCw } from 'lucide-react'
import { useEffect, useRef, useState } from 'react'
import { Button } from '@/components/ui/Button'
import { runIsActive, type AgentRun } from '@/features/agents/api'
import type { ProjectDetail } from '@/features/projects/types'
import { cn } from '@/lib/utils'
import { METHOD_NAMES, type ImagePage } from './api'
import { imageRunProgress } from './runProgress'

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
                const instruction =
                  run.instruction ||
                  (sample ? '生成代表样张' : slide ? '重新生成这一页' : '生成图片式 PPT')
                const response = runIsActive(run)
                  ? run.cancel_requested
                    ? '正在取消任务…'
                    : imageRunProgress(run, now)
                  : run.status === 'cancelled'
                    ? '本次生成已取消，已有版本已保留。'
                    : run.error ||
                      (run.status === 'completed'
                        ? sample
                          ? '代表样张已生成，请在右侧检查并确认。'
                          : slide
                            ? '本页新版本已生成，可在右侧预览。'
                            : '本次页面生成已完成。'
                        : '本次生成未完成，请重试。')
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
                      </div>
                    </div>
                    <p
                      className={cn(
                        'flex items-start gap-2 text-sm leading-6',
                        run.error ? 'text-negative' : 'text-ink-soft',
                      )}
                    >
                      {runIsActive(run) && (
                        <Loader2 className="mt-1 size-3.5 shrink-0 animate-spin" />
                      )}
                      <span className="min-w-0 whitespace-pre-wrap break-words">{response}</span>
                    </p>
                  </article>
                )
              })}
              {starting && (
                <p role="status" className="flex items-center gap-2 text-sm text-ink-muted">
                  <Loader2 className="size-3.5 animate-spin" />
                  正在提交生成任务…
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
                  <textarea
                    aria-label="页面修改要求"
                    rows={3}
                    maxLength={2000}
                    disabled={busy}
                    value={instruction}
                    onChange={(event) => onInstructionChange(event.target.value)}
                    placeholder="描述这一页的修改要求…"
                    className="block h-20 w-full resize-none bg-transparent text-sm leading-6 placeholder:text-ink-muted focus:outline-none disabled:opacity-50"
                  />
                  <div className="mt-2 flex flex-wrap items-center justify-between gap-2">
                    <label className="flex items-center gap-2 text-xs text-ink-muted">
                      版本
                      <select
                        aria-label="页面版本"
                        value={page.selected_version ?? ''}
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
                    <Button size="sm" disabled={!canRegenerate} onClick={onRegenerate}>
                      <RefreshCw className="size-3.5" />
                      生成新版本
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
