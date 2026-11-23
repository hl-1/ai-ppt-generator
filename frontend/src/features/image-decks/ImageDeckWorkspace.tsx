import { useMutation, useQueryClient } from '@tanstack/react-query'
import { Check, Download, Loader2, RefreshCw } from 'lucide-react'
import { useEffect, useState } from 'react'
import { Link } from 'react-router'
import { request, requestBinary } from '@/api/client'
import { SidebarToggle } from '@/components/AppShell'
import { Button } from '@/components/ui/Button'
import { cancelAgentRun, useAgentRuns } from '@/features/agents/api'
import { useOutline, useUnconfirmOutline } from '@/features/outline/api'
import type { ProjectDetail } from '@/features/projects/types'
import { errorMessage } from '@/lib/errors'
import { cn } from '@/lib/utils'
import { imageDeckKey, METHOD_NAMES, type ImagePage, useImageDeck } from './api'

export function ImageDeckWorkspace({ project }: { project: ProjectDetail }) {
  const deck = useImageDeck(project.id)
  const outline = useOutline(project.id)
  const unconfirm = useUnconfirmOutline(project.id)
  const runs = useAgentRuns(project.id)
  const cache = useQueryClient()
  const [selected, setSelected] = useState<string | null>(null)
  const [instruction, setInstruction] = useState('')
  const [notes, setNotes] = useState('')
  const state = deck.data
  const page =
    state?.pages.find((p) => p.id === selected) ??
    state?.pages.find((p) => p.id === state.sample_id) ??
    state?.pages[0]
  const run = runs.data?.find((r) => r.id === state?.active_run_id)
  const active = !!state?.active_run_id
  useEffect(() => {
    setNotes(page?.speaker_notes ?? '')
  }, [page?.id, page?.speaker_notes])
  const refresh = async () => {
    await Promise.all([
      cache.invalidateQueries({ queryKey: imageDeckKey(project.id) }),
      cache.invalidateQueries({
        queryKey: ['projects', project.id, 'agent-runs'],
      }),
      cache.invalidateQueries({ queryKey: ['projects'] }),
    ])
  }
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
    onSuccess: async () => {
      setInstruction('')
      await refresh()
    },
  })
  const launch = (mode: 'sample' | 'all' | 'slide', regenerateAll = false) => {
    action.mutate({
      path: '/generate',
      body: {
        request_key: crypto.randomUUID(),
        action: mode,
        revision: state?.revision ?? 0,
        slide_id: mode === 'slide' ? page?.id : undefined,
        instruction,
        regenerate_all: regenerateAll,
      },
    })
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
  const busy = active || action.isPending || unconfirm.isPending
  const sampleNeeded =
    project.generation_method === 'codex-ppt' && (!state?.sample_approved || state.stale)
  const ready =
    !!state?.pages.length &&
    state.pages.every((p) => p.status === 'ready') &&
    !state.stale &&
    !sampleNeeded
  const error = action.error ?? cancel.error ?? exporter.error ?? unconfirm.error ?? deck.error

  return (
    <div className="flex h-full min-h-0 flex-col bg-surface-soft">
      <header className="workspace-panel-header flex-wrap gap-2">
        <SidebarToggle />
        <h1 className="min-w-0 flex-1 truncate text-sm font-semibold">{project.title}</h1>
        <span className="text-xs text-ink-muted">
          {METHOD_NAMES[project.generation_method]} · {project.skill_style}
        </span>
        <Button
          size="sm"
          variant="ghost"
          disabled={busy || unconfirm.isPending || !outline.data}
          onClick={() => unconfirm.mutate(outline.data!.revision)}
        >
          修改大纲
        </Button>
        <Button
          size="sm"
          variant="ghost"
          disabled={!ready || busy || exporter.isPending}
          onClick={() => exporter.mutate('pdf')}
        >
          PDF
        </Button>
        <Button
          size="sm"
          disabled={!ready || busy || exporter.isPending}
          onClick={() => exporter.mutate('pptx')}
        >
          <Download className="size-4" />
          导出 PPTX
        </Button>
      </header>
      <div className="border-b border-line bg-surface px-5 py-3 text-sm">
        <div className="flex flex-wrap items-center gap-3">
          <span className="flex-1 text-ink-soft">
            {active
              ? run?.progress || '任务已排队，正在生成…'
              : sampleNeeded
                ? '先生成并确认一页样张，再开始整份生成。'
                : `${state?.pages.filter((p) => p.status === 'ready').length ?? 0} / ${project.page_count} 页已完成`}
          </span>
          {active ? (
            <Button
              variant="ghost"
              size="sm"
              disabled={cancel.isPending}
              onClick={() => cancel.mutate()}
            >
              取消任务
            </Button>
          ) : (
            <>
              {project.generation_method === 'codex-ppt' && (
                <Button
                  size="sm"
                  variant="ghost"
                  disabled={busy || !state?.configured}
                  onClick={() => launch('sample')}
                >
                  重新生成样张
                </Button>
              )}
              {!sampleNeeded && (
                <Button
                  variant="ghost"
                  size="sm"
                  disabled={busy || !state?.pages.length}
                  onClick={() => launch('all', true)}
                >
                  {project.generation_method === 'codex-ppt' ? '重新生成其余页面' : '整份重新生成'}
                </Button>
              )}
              <Button
                size="sm"
                disabled={
                  busy ||
                  ready ||
                  !state?.configured ||
                  (sampleNeeded && state?.phase === 'sample_ready' && !state.stale)
                }
                onClick={() => launch(sampleNeeded ? 'sample' : 'all')}
              >
                {busy && <Loader2 className="size-4 animate-spin" />}
                {sampleNeeded ? '生成代表样张' : ready ? '已生成全部页面' : '生成剩余页面'}
              </Button>
            </>
          )}
        </div>
        {state && !state.configured && (
          <p role="alert" className="mt-2 text-negative">
            整页生图尚未配置，请配置 SKILL_IMAGE_API_KEY 后重启 API 和 Worker。
          </p>
        )}
        {state?.stale && <p className="mt-2 text-warning">大纲或风格已更新，需重新生成页面。</p>}
        {error && (
          <p role="alert" className="mt-2 text-negative">
            {errorMessage(error)}
          </p>
        )}
        {!active &&
          runs.data?.[0]?.skill_name === project.generation_method &&
          runs.data[0].error && <p className="mt-2 text-negative">{runs.data[0].error}</p>}
      </div>
      {deck.isPending ? (
        <div className="grid flex-1 place-items-center">
          <Loader2 className="size-6 animate-spin" />
        </div>
      ) : (
        <div className="flex min-h-0 flex-1 flex-col lg:flex-row">
          <aside className="flex max-h-44 shrink-0 gap-3 overflow-auto border-b border-line p-3 lg:max-h-none lg:w-52 lg:flex-col lg:border-r lg:border-b-0">
            {state?.pages.map((item) => (
              <button
                key={item.id}
                className={cn(
                  'w-40 shrink-0 overflow-hidden rounded-lg border bg-surface text-left lg:w-full',
                  page?.id === item.id ? 'border-accent ring-1 ring-accent' : 'border-line',
                )}
                onClick={() => setSelected(item.id)}
              >
                {item.url ? (
                  <img
                    src={item.url}
                    alt={item.title}
                    className="aspect-video w-full object-contain"
                  />
                ) : (
                  <div className="grid aspect-video place-items-center text-xs text-ink-muted">
                    {item.status === 'generating'
                      ? '生成中…'
                      : item.status === 'failed'
                        ? '需要重试'
                        : '等待生成'}
                  </div>
                )}
                <p className="truncate px-2 py-2 text-xs">
                  {item.position}. {item.title}
                </p>
              </button>
            ))}
          </aside>
          <main className="min-h-0 min-w-0 flex-1 overflow-auto p-5 lg:p-8">
            {page ? (
              <>
                <div className="mb-3 flex justify-between text-sm text-ink-muted">
                  <span>
                    {page.position}. {page.title}
                  </span>
                  <span>16:9 · 图片页面</span>
                </div>
                <div className="overflow-hidden rounded-xl border border-line bg-white shadow-slide">
                  {page.url ? (
                    <img
                      src={page.url}
                      alt={page.title}
                      className="aspect-video w-full object-contain"
                    />
                  ) : (
                    <div className="grid aspect-video place-items-center text-ink-muted">
                      {page.status === 'generating' ? (
                        <Loader2 className="size-6 animate-spin" />
                      ) : (
                        '页面尚未生成'
                      )}
                    </div>
                  )}
                </div>
                {page.error && (
                  <p role="alert" className="mt-3 text-sm text-negative">
                    {page.error}
                  </p>
                )}
                {sampleNeeded &&
                  state?.sample_id === page.id &&
                  page.status === 'ready' &&
                  !state.stale && (
                    <div className="mt-4 flex flex-wrap items-center justify-between gap-3 rounded-xl border border-line bg-surface p-4">
                      <p className="text-sm text-ink-soft">
                        请检查文字、风格和构图；确认后可开始整份生成。
                      </p>
                      <Button
                        size="sm"
                        disabled={busy}
                        onClick={() =>
                          action.mutate({
                            path: '/approve-sample',
                            body: {
                              revision: state.revision,
                              version_id: page.selected_version,
                            },
                          })
                        }
                      >
                        <Check className="size-4" />
                        确认样张
                      </Button>
                    </div>
                  )}
                <div className="mt-5 grid gap-5 xl:grid-cols-2">
                  <section className="rounded-xl border border-line bg-surface p-4">
                    <h2 className="text-sm font-semibold">修改这一页</h2>
                    <p className="mt-1 text-xs leading-5 text-ink-muted">
                      描述需要调整的文字或画面，重新生成后可保留或切换版本。
                    </p>
                    <textarea
                      aria-label="页面修改要求"
                      className="mt-3 min-h-24 w-full rounded-lg border border-line p-3 text-sm"
                      maxLength={2000}
                      disabled={busy}
                      value={instruction}
                      onChange={(e) => setInstruction(e.target.value)}
                      placeholder="例如：将标题改为……，正文缩短，保留当前配色"
                    />
                    <div className="mt-2 flex items-center justify-between gap-2">
                      <VersionSelect
                        page={page}
                        disabled={busy || !!state?.stale}
                        onSelect={(version) =>
                          action.mutate({
                            path: `/pages/${page.id}/version`,
                            body: {
                              revision: state?.revision,
                              version_id: version,
                            },
                          })
                        }
                      />
                      <Button
                        size="sm"
                        disabled={busy || sampleNeeded || !state?.configured || state.stale}
                        onClick={() => launch('slide')}
                      >
                        <RefreshCw className="size-3.5" />
                        重新生成
                      </Button>
                    </div>
                  </section>
                  <section className="rounded-xl border border-line bg-surface p-4">
                    <h2 className="text-sm font-semibold">演讲备注</h2>
                    <textarea
                      aria-label="演讲备注"
                      className="mt-3 min-h-36 w-full rounded-lg border border-line p-3 text-sm"
                      maxLength={20000}
                      disabled={busy}
                      value={notes}
                      onChange={(e) => setNotes(e.target.value)}
                    />
                    <Button
                      size="sm"
                      variant="ghost"
                      disabled={busy || notes === page.speaker_notes || !!state?.stale}
                      onClick={() =>
                        action.mutate({
                          path: `/pages/${page.id}/notes`,
                          method: 'PATCH',
                          body: {
                            revision: state?.revision,
                            speaker_notes: notes,
                          },
                        })
                      }
                    >
                      保存备注
                    </Button>
                  </section>
                </div>
                {page.prompt && (
                  <details className="mt-5 text-sm">
                    <summary className="cursor-pointer text-ink-muted">查看本页生成提示词</summary>
                    <pre className="mt-2 max-h-72 overflow-auto whitespace-pre-wrap rounded-lg bg-surface p-4 text-xs">
                      {page.prompt}
                    </pre>
                  </details>
                )}
              </>
            ) : (
              <div className="mx-auto mt-16 max-w-lg rounded-2xl border border-line bg-surface p-8">
                <h2 className="text-xl font-semibold">大纲已确认</h2>
                <p className="mt-3 text-sm leading-7 text-ink-soft">
                  {sampleNeeded
                    ? '点击「生成代表样张」，先查看一页内容页的风格与文字效果。'
                    : '点击「生成剩余页面」，按已选风格生成整份图片式幻灯片。'}
                </p>
              </div>
            )}
            <p className="mt-6 text-xs leading-6 text-ink-muted">
              图片式 PPT 支持逐页重新生成和讲稿编辑。导出后，每页是一张完整图片。
              <Link className="ml-2 text-accent" to="/create">
                新建其他生成方式
              </Link>
            </p>
          </main>
        </div>
      )}
    </div>
  )
}

function VersionSelect({
  page,
  disabled,
  onSelect,
}: {
  page: ImagePage
  disabled: boolean
  onSelect: (id: string) => void
}) {
  return (
    <select
      aria-label="页面版本"
      className="min-w-0 rounded border border-line p-2 text-xs"
      value={page.selected_version ?? ''}
      disabled={disabled || !page.versions.length}
      onChange={(e) => onSelect(e.target.value)}
    >
      {!page.versions.length && <option value="">暂无版本</option>}
      {page.versions.map((version, index) => (
        <option key={version.id} value={version.id}>
          版本 {index + 1}
        </option>
      ))}
    </select>
  )
}
