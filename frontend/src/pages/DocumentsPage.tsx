import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { Download, FileText, Upload } from 'lucide-react'
import { useEffect, useRef, useState, type FormEvent } from 'react'
import { useSearchParams } from 'react-router'
import { SidebarToggle } from '@/components/AppShell'
import { Button } from '@/components/ui/Button'
import {
  activeDocumentRun, documentApi, type DocumentMode, type DocumentRun, type DocumentStatus,
} from '@/features/documents/api'
import { relativeTime } from '@/lib/datetime'
import { errorMessage } from '@/lib/errors'
import { cn } from '@/lib/utils'

const modes = {
  read: { label: '阅读问答', prompt: '例如，概括报告中的三个结论，并注明来源。' },
  create: { label: '创建 Word', prompt: '例如，按资料制作带目录和表格的月报，同时导出 PDF。' },
  edit: { label: '编辑 Word', prompt: '例如，将第二章标题改为「执行计划」。' },
  convert: { label: '转换格式', prompt: '例如，把选中的 Markdown 转为 Word。' },
  pdf: { label: '处理 PDF', prompt: '例如，按选取顺序合并两个 PDF，或提取第 2、5 页。' },
  render: { label: '生成预览', prompt: '留空预览前 12 页，也可以指定页码。' },
} satisfies Record<DocumentMode, { label: string; prompt: string }>

const statusLabels: Record<DocumentStatus, string> = {
  queued: '排队中', running: '处理中', completed: '已完成',
  partial: '部分完成', failed: '失败', cancelled: '已取消',
}

const toolLabels: Record<string, string> = {
  read_document: '读取文档', create_document: '创建 Word', edit_document: '编辑 Word',
  convert_document: '转换格式', process_pdf: '处理 PDF',
  render_document: '生成页面预览', check_document: '检查文件',
}

export default function DocumentsPage() {
  const queryClient = useQueryClient()
  const [searchParams, setSearchParams] = useSearchParams()
  const [mode, setMode] = useState<DocumentMode>('read')
  const [instruction, setInstruction] = useState('')
  const [selected, setSelected] = useState<string[]>([])
  const [actionError, setActionError] = useState('')
  const pendingRequest = useRef<{ signature: string; key: string } | null>(null)
  const input = useRef<HTMLInputElement>(null)
  const requestedId = searchParams.get('run')

  const files = useQuery({ queryKey: ['document-files'], queryFn: documentApi.files })
  const history = useQuery({
    queryKey: ['document-runs'], queryFn: documentApi.runs,
    refetchInterval: (query) => query.state.data?.some(activeDocumentRun) ? 2500 : false,
  })
  const runId = requestedId ?? history.data?.[0]?.id
  const run = useQuery({
    queryKey: ['document-run', runId], queryFn: () => documentApi.run(runId!), enabled: !!runId,
    refetchInterval: (query) => activeDocumentRun(query.state.data) ? 1200 : false,
  })

  useEffect(() => {
    if (run.data?.result.files?.length) void queryClient.invalidateQueries({ queryKey: ['document-files'] })
  }, [queryClient, run.data])

  const selectFile = (id: string) => {
    setSelected((previous) => {
      if (previous.includes(id)) return previous.filter((item) => item !== id)
      if (mode === 'render') return [id]
      return previous.length < 12 ? [...previous, id] : previous
    })
  }
  const start = useMutation({
    mutationFn: (body: Parameters<typeof documentApi.start>[0]) => documentApi.start(body),
    onSuccess: (value) => {
      pendingRequest.current = null
      queryClient.setQueryData(['document-run', value.id], value)
      void queryClient.invalidateQueries({ queryKey: ['document-runs'] })
      setSearchParams({ run: value.id })
    },
  })
  const upload = useMutation({
    mutationFn: async (items: File[]) => {
      for (const file of items) {
        const result = await documentApi.upload(file)
        setSelected((previous) => mode === 'render' ? [result.id] : [...previous, result.id].slice(0, 12))
      }
    },
    onSettled: () => void queryClient.invalidateQueries({ queryKey: ['document-files'] }),
  })
  const cancel = useMutation({
    mutationFn: documentApi.cancel,
    onSuccess: (value) => {
      queryClient.setQueryData(['document-run', value.id], value)
      void queryClient.invalidateQueries({ queryKey: ['document-runs'] })
    },
  })

  function submit(event: FormEvent) {
    event.preventDefault()
    setActionError('')
    const body = { mode, instruction: instruction.trim(), file_ids: selected }
    const signature = JSON.stringify(body)
    if (pendingRequest.current?.signature !== signature) {
      pendingRequest.current = { signature, key: crypto.randomUUID() }
    }
    start.mutate({ ...body, request_key: pendingRequest.current.key })
  }

  function download(id: string, filename: string) {
    setActionError('')
    void documentApi.download(id, filename).catch((error: Error) => {
      setActionError(errorMessage(error, '文件下载失败。'))
    })
  }

  function reuse(value: DocumentRun) {
    setMode(value.request.mode)
    setInstruction(value.request.instruction)
    setSelected(value.request.file_ids)
    input.current?.focus()
  }

  return (
    <div className="flex h-full flex-col">
      <header className="workspace-panel-header">
        <SidebarToggle />
        <FileText className="size-4 text-ink-muted" />
        <span className="text-sm font-semibold">文档工具</span>
      </header>
      <div className="scrollbar-slim min-h-0 flex-1 overflow-y-auto">
        <div className="mx-auto max-w-6xl px-4 py-7 sm:px-8">
          <h1 className="text-2xl font-semibold tracking-tight">文档工具</h1>
          <p className="mt-1.5 text-sm text-ink-muted">阅读、编辑、转换和预览 Word、PDF 与 Markdown。</p>
          <div className="mt-7 grid items-start gap-5 xl:grid-cols-[minmax(0,1fr)_minmax(0,1.12fr)]">
            <section className="min-w-0 rounded-2xl border border-line bg-surface p-4 sm:p-5">
              <form onSubmit={submit}>
                <fieldset>
                  <legend className="text-sm font-semibold">新建任务</legend>
                  <div className="mt-3 flex flex-wrap gap-2">
                    {(Object.keys(modes) as DocumentMode[]).map((value) => (
                      <Button key={value} type="button" size="sm" aria-pressed={mode === value}
                        variant={mode === value ? 'primary' : 'ghost'} onClick={() => {
                          setMode(value)
                          if (value === 'render') setSelected((previous) => previous.slice(0, 1))
                        }}>{modes[value].label}</Button>
                    ))}
                  </div>
                </fieldset>
                <label htmlFor="document-instruction" className="mt-5 block text-sm font-medium">任务要求</label>
                <textarea id="document-instruction" rows={4} maxLength={12000}
                  placeholder={modes[mode].prompt} value={instruction}
                  onChange={(event) => setInstruction(event.target.value)}
                  className="mt-2 box-border w-full resize-y rounded-xl border border-line bg-transparent p-3 text-sm outline-none focus:border-line-strong" />
                <div className="mt-4 flex flex-wrap items-center justify-between gap-2">
                  <h2 className="text-sm font-medium">输入文件 <span className="ml-1 text-ink-muted">{selected.length} 已选</span></h2>
                  <input ref={input} type="file" hidden multiple={mode !== 'render'}
                    accept=".docx,.pdf,.md,.markdown,.png,.jpg,.jpeg"
                    onChange={(event) => {
                      const items = Array.from(event.target.files ?? [])
                      event.target.value = ''
                      if (items.length) upload.mutate(items.slice(0, Math.max(1, 12 - selected.length)))
                    }} />
                  <Button type="button" size="sm" variant="ghost" disabled={upload.isPending}
                    onClick={() => input.current?.click()}>
                    <Upload className="size-4" />{upload.isPending ? '上传中…' : '上传文件'}
                  </Button>
                </div>
                {files.isPending && <p className="mt-2 text-sm text-ink-muted">正在加载文件…</p>}
                {files.data?.length === 0 && <p className="mt-2 text-sm text-ink-muted">还没有文件。单个文件最多 20 MB。</p>}
                {!!files.data?.length && (
                  <ul className="scrollbar-slim mt-2 max-h-52 divide-y divide-line overflow-y-auto rounded-lg border border-line">
                    {files.data.map((file) => {
                      const index = selected.indexOf(file.id)
                      return (
                        <li key={file.id} className="flex items-center gap-2 pl-3 pr-1">
                          <label className="flex min-w-0 flex-1 cursor-pointer items-center gap-2 py-2.5 text-sm">
                            <input type="checkbox" checked={index >= 0}
                              disabled={mode !== 'render' && index < 0 && selected.length >= 12}
                              onChange={() => selectFile(file.id)} className="accent-ink" />
                            <span className="min-w-0 flex-1 truncate" title={file.filename}>{file.filename}</span>
                            <span className="shrink-0 text-xs text-ink-muted">v{file.version}{index >= 0 && mode === 'pdf' ? ` · 第 ${index + 1} 个` : ''}</span>
                          </label>
                          <button className="workspace-icon-button" type="button" aria-label={`下载 ${file.filename}`}
                            onClick={() => download(file.id, file.filename)}><Download className="size-4" /></button>
                        </li>
                      )
                    })}
                  </ul>
                )}
                {(files.error || upload.error || start.error || actionError) && (
                  <p role="alert" className="mt-3 text-sm text-negative">
                    {actionError || errorMessage(upload.error || start.error || files.error)}
                  </p>
                )}
                <Button type="submit" className="mt-5" disabled={start.isPending || upload.isPending
                  || (mode !== 'render' && !instruction.trim()) || (mode !== 'create' && !selected.length)}>
                  {start.isPending ? '提交中…' : '开始任务'}
                </Button>
              </form>
            </section>
            <section className="min-w-0 rounded-2xl border border-line bg-surface p-4 sm:p-5">
              <h2 className="text-sm font-semibold">任务结果</h2>
              {run.isPending && runId && <p className="mt-3 text-sm text-ink-muted">正在加载任务…</p>}
              {run.error && <p role="alert" className="mt-3 text-sm text-negative">{errorMessage(run.error)}</p>}
              {!runId && <p className="mt-3 text-sm text-ink-muted">提交任务后可在这里查看进度和结果。</p>}
              {run.data && (
                <RunResult key={run.data.id} run={run.data} onCancel={() => cancel.mutate(run.data.id)}
                  cancelling={cancel.isPending} onDownload={download} onReuse={() => reuse(run.data)} />
              )}
              {cancel.error && <p role="alert" className="mt-3 text-sm text-negative">{errorMessage(cancel.error)}</p>}
              {history.error && <p role="alert" className="mt-3 text-sm text-negative">{errorMessage(history.error)}</p>}
              {!!history.data?.length && (
                <details className="mt-5 border-t border-line pt-4">
                  <summary className="cursor-pointer text-sm font-medium">任务历史</summary>
                  <ul className="mt-2 space-y-1">
                    {history.data.map((item) => (
                      <li key={item.id}>
                        <button type="button" aria-current={item.id === runId}
                          className={cn('flex w-full items-center gap-2 rounded-lg px-2 py-2 text-left text-sm hover:bg-surface-soft',
                            item.id === runId && 'bg-surface-soft')}
                          onClick={() => setSearchParams({ run: item.id })}>
                          <span className="min-w-0 flex-1 truncate">{item.request.instruction || modes[item.request.mode].label}</span>
                          <span className="shrink-0 text-xs text-ink-muted">{statusLabels[item.status]} · {relativeTime(item.created_at)}</span>
                        </button>
                      </li>
                    ))}
                  </ul>
                </details>
              )}
            </section>
          </div>
        </div>
      </div>
    </div>
  )
}

function RunResult({ run, cancelling, onCancel, onDownload, onReuse }: {
  run: DocumentRun; cancelling: boolean; onCancel: () => void;
  onDownload: (id: string, label: string) => void; onReuse: () => void;
}) {
  const latest = run.events.findLast((event) => event.tool)
  const previewPaths = run.result.previews ?? []
  return (
    <div className="mt-3 space-y-3">
      <div className="flex items-center justify-between gap-2">
        <p role="status" className="text-sm font-medium">
          {statusLabels[run.status]}{activeDocumentRun(run) && latest?.tool ? ` · ${toolLabels[latest.tool] ?? latest.tool}` : ''}
        </p>
        {activeDocumentRun(run) && <Button type="button" variant="ghost" size="sm" disabled={cancelling} onClick={onCancel}>取消任务</Button>}
        {run.result.retryable && !activeDocumentRun(run) && <Button type="button" variant="ghost" size="sm" onClick={onReuse}>载入要求</Button>}
      </div>
      {run.result.message && <p className="max-h-80 overflow-y-auto whitespace-pre-wrap break-words text-sm leading-relaxed">{run.result.message}</p>}
      {run.result.files?.map((file) => (
        <div key={file.file_id} className="flex items-center gap-2 rounded-xl border border-line px-3 py-2">
          <FileText className="size-4 shrink-0 text-ink-muted" />
          <div className="min-w-0 flex-1">
            <p className="truncate text-sm font-medium" title={file.filename}>{file.filename}</p>
            <p className="text-xs text-ink-muted">v{file.version} · {file.check?.passed ? '结构检查通过' : file.check ? '结构检查发现问题' : '结构检查未完成'}</p>
          </div>
          <Button type="button" size="sm" variant="ghost" onClick={() => onDownload(file.file_id, file.filename)}><Download className="size-3.5" />下载</Button>
        </div>
      ))}
      {!!run.result.issues?.length && (
        <ul className="list-disc space-y-1 rounded-lg bg-surface-soft py-2 pr-2 pl-7 text-sm text-ink-soft">
          {run.result.issues.map((issue) => <li key={issue}>{issue}</li>)}
        </ul>
      )}
      {previewPaths.map((preview, index) => (
        <details key={preview.file_id} open={index === 0}>
          <summary className="cursor-pointer text-sm font-medium">
            {run.result.files?.find((file) => file.file_id === preview.file_id)?.filename ?? '页面预览'}
            <span className="ml-2 text-xs text-ink-muted">{preview.pages.length}/{preview.page_count} 页</span>
          </summary>
          {preview.issues.map((issue, issueIndex) => (
            <p key={issueIndex} className="mt-1 text-sm text-ink-muted">第 {issue.page} 页 · {issue.message}</p>
          ))}
          <PreviewPages runId={run.id} fileId={preview.file_id} pages={preview.pages} />
        </details>
      ))}
      {!!run.events.length && (
        <details className="text-sm text-ink-muted">
          <summary className="cursor-pointer">执行记录</summary>
          <ol className="mt-2 space-y-1">
            {run.events.filter((event) => event.type === 'tool_completed').map((event, index) => (
              <li key={index}>{toolLabels[event.tool ?? ''] ?? event.tool} · {event.ok ? '已执行' : event.message || '失败'}</li>
            ))}
          </ol>
        </details>
      )}
    </div>
  )
}

function PreviewPages({ runId, fileId, pages }: { runId: string; fileId: string; pages: number[] }) {
  const [index, setIndex] = useState(0)
  const [url, setUrl] = useState('')
  const page = pages[index]
  const preview = useQuery({
    queryKey: ['document-preview', runId, fileId, page],
    queryFn: ({ signal }) => documentApi.preview(runId, fileId, page, signal),
  })
  useEffect(() => {
    if (!preview.data) return
    const href = URL.createObjectURL(preview.data)
    setUrl(href)
    return () => URL.revokeObjectURL(href)
  }, [preview.data])
  return (
    <div className="mt-2 rounded-lg bg-surface-soft p-2">
      <div className="mb-2 flex items-center justify-between gap-2">
        <Button type="button" variant="ghost" size="sm" disabled={!index} onClick={() => setIndex(index - 1)}>上一页</Button>
        <span className="text-xs text-ink-muted">第 {page} 页</span>
        <Button type="button" variant="ghost" size="sm" disabled={index === pages.length - 1} onClick={() => setIndex(index + 1)}>下一页</Button>
      </div>
      {preview.isPending && <p role="status" className="p-4 text-center text-sm">正在加载页面…</p>}
      {preview.error && <p role="alert" className="p-4 text-center text-sm text-negative">{errorMessage(preview.error)}</p>}
      {preview.isSuccess && url && <img src={url} alt={`文档第 ${page} 页`} className="mx-auto max-h-[38rem] max-w-full rounded bg-white object-contain" />}
    </div>
  )
}
