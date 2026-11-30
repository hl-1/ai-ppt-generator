import { ConversationLog } from '@/components/ConversationLog'
import { KnowledgeImportActivity } from '@/features/knowledge/KnowledgeImportActivity'
import { useConversationMutation } from '@/components/conversationTaskContext'
import { useEffect, useRef, useState } from 'react'
import { useSearchParams } from 'react-router'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import {
  BookOpen,
  Check,
  ChevronRight,
  FilePlus2,
  FileText,
  FolderPlus,
  LoaderCircle,
  MessageSquare,
  Plus,
  Search,
  Upload,
  X,
} from 'lucide-react'
import { SidebarToggle } from '@/components/AppShell'
import { requestBinary } from '@/api/client'
import { useStartConversation } from '@/features/agents/newConversationSeed'
import { workbenchApi } from '@/features/workbench/api'
import { documentApi } from '@/features/documents/api'
import {
  knowledgeApi,
  type KnowledgeContent,
  type KnowledgeItem,
  type KnowledgeMatch,
  type KnowledgeScope,
} from '@/features/knowledge/api'
import { errorMessage } from '@/lib/errors'
import { filenameFromDisposition, saveBlob } from '@/lib/download'
import { cn } from '@/lib/utils'


const supported =
  '.txt,.md,.markdown,.docx,.pdf,.xlsx,.pptx,.html,.htm,.tex,.latex'
const field =
  'rounded-xl border border-line bg-white px-3 py-2.5 text-sm outline-none focus:border-accent'
const button =
  'inline-flex items-center justify-center gap-2 rounded-xl border border-line bg-white px-3 py-2 text-sm transition hover:bg-surface-soft disabled:opacity-40 disabled:cursor-not-allowed'

export default function KnowledgePage() {
  const [params] = useSearchParams()
  const cache = useQueryClient()
  const startConversation = useStartConversation()
  const spaces = useQuery({
    queryKey: ['knowledge-spaces'],
    queryFn: knowledgeApi.spaces,
    refetchInterval: 15000,
  })
  const [spaceId, setSpaceId] = useState('')
  const activeSpace = spaceId || spaces.data?.[0]?.id || ''
  const [tab, setTab] = useState<'files' | 'search' | 'ask'>('files')
  const [filter, setFilter] = useState('')
  const [format, setFormat] = useState('')
  const [tag, setTag] = useState('')
  const [sourceKind, setSourceKind] = useState('')
  const [statusFilter, setStatusFilter] = useState('')
  const [offset, setOffset] = useState(0)
  const items = useQuery({
    queryKey: ['knowledge-items', activeSpace, filter, format, tag, offset, sourceKind, statusFilter],
    queryFn: () => knowledgeApi.items(activeSpace, filter, format, tag, offset, sourceKind, statusFilter),
    enabled: !!activeSpace,
    refetchInterval: (q) =>
      q.state.data?.items.some((i) =>
        ['queued', 'parsing', 'indexing'].includes(i.status),
      )
        ? 2000
        : false,
  })
  const processing = useQuery({
    queryKey: ['knowledge-processing', activeSpace],
    queryFn: () => knowledgeApi.archive(activeSpace),
    refetchInterval: 5000,
  })
  const searchStatus = useQuery({
    queryKey: ['knowledge-search-status'],
    queryFn: knowledgeApi.searchStatus,
    refetchInterval: 10000,
  })
  const reindex = useMutation({
    mutationFn: knowledgeApi.reindex,
    onSuccess: () => cache.invalidateQueries({ queryKey: ['knowledge-search-status'] }),
  })
  useEffect(() => {
    void cache.invalidateQueries({ queryKey: ['knowledge-items'] })
    void cache.invalidateQueries({ queryKey: ['knowledge-spaces'] })
  }, [processing.dataUpdatedAt, cache])
  const backfill = useMutation({
    mutationFn: knowledgeApi.backfill,
    onSuccess: () => cache.invalidateQueries({ queryKey: ['knowledge-processing'] }),
  })
  const retryArchive = useMutation({
    mutationFn: knowledgeApi.retryArchive,
    onSuccess: () => cache.invalidateQueries({ queryKey: ['knowledge-processing'] }),
  })
  const [selected, setSelected] = useState<string[]>([])
  const [newSpace, setNewSpace] = useState('')
  const [showNew, setShowNew] = useState(false)
  const [importMode, setImportMode] = useState<'upload' | 'text' | 'existing'>()
  const [uploadVersion, setUploadVersion] = useState<KnowledgeItem>()
  const [text, setText] = useState('')
  const [title, setTitle] = useState('')
  const [tags, setTags] = useState('')
  const [importError, setImportError] = useState('')
  const [notice, setNotice] = useState('')
  const [question, setQuestion] = useState('')
  const [mode, setMode] = useState('answer')
  const [runId, setRunId] = useState('')
  const [previewError, setPreviewError] = useState('')
  const [editing, setEditing] = useState<KnowledgeItem>()
  const [editTitle, setEditTitle] = useState('')
  const [editTags, setEditTags] = useState('')
  const [preview, setPreview] = useState<{
    version: string
    parse?: string
    node?: string
  }>(() => params.get('version') ? { version: params.get('version')!, parse: params.get('parse') ?? undefined, node: params.get('node') ?? undefined } : undefined)
  const [previewOffset, setPreviewOffset] = useState(0)
  const [historyItem, setHistoryItem] = useState<KnowledgeItem>()
  const inputRef = useRef<HTMLInputElement>(null)
  const existing = useQuery({
    queryKey: ['knowledge-existing-files'],
    queryFn: documentApi.files,
    enabled: importMode === 'existing',
  })
  const versions = useQuery({
    queryKey: ['knowledge-versions', historyItem?.id],
    queryFn: () => knowledgeApi.versions(historyItem!.id),
    enabled: !!historyItem,
  })
  const history = useQuery({
    queryKey: ['knowledge-query-history'],
    queryFn: knowledgeApi.history,
    enabled: tab === 'ask',
  })
  const content = useQuery({
    queryKey: ['knowledge-content', preview, previewOffset],
    queryFn: () =>
      knowledgeApi.content(
        preview!.version,
        preview!.parse,
        preview!.node,
        previewOffset,
      ),
    enabled: !!preview,
  })
  const renditions = useQuery({
    queryKey: ['knowledge-renditions', preview?.version],
    queryFn: () => knowledgeApi.renditions(preview!.version),
    enabled: !!preview,
  })
  const lineage = useQuery({
    queryKey: ['knowledge-lineage', preview?.version],
    queryFn: () => knowledgeApi.lineage(preview!.version),
    enabled: !!preview,
  })
  const run = useQuery({
    queryKey: ['knowledge-run', runId],
    queryFn: () => knowledgeApi.run(runId),
    enabled: !!runId,
    refetchInterval: (q) =>
      ['queued', 'running'].includes(q.state.data?.status || '') ? 1200 : false,
  })
  const scope: KnowledgeScope = selected.length
    ? { item_ids: selected }
    : { space_ids: [activeSpace] }
  const refresh = () =>
    cache.invalidateQueries({ queryKey: ['knowledge-items'] })
  const createSpace = useMutation({
    mutationFn: () => knowledgeApi.createSpace(newSpace.trim()),
    onSuccess: (s) => {
      setSpaceId(s.id)
      setShowNew(false)
      setNewSpace('')
      void cache.invalidateQueries({ queryKey: ['knowledge-spaces'] })
    },
  })
  const ingest = useConversationMutation({
    mutationFn: async (files: File[] | string) => {
      setImportError('')
      setNotice('')
      let count = 0
      const failures: string[] = []
      const submit = async (fileId?: string, file?: File) => {
        const uploaded = file ? await knowledgeApi.upload(file) : undefined
        await knowledgeApi.import({
          request_key: crypto.randomUUID(),
          space_id: activeSpace,
          ...(fileId || uploaded
            ? { file_id: fileId || uploaded!.id }
            : { text }),
          title: title || uploadVersion?.title || file?.name || '',
          tags: tags
            .split(/[，,]/)
            .map((v) => v.trim())
            .filter(Boolean),
          ...(uploadVersion ? { item_id: uploadVersion.id } : {}),
        })
        count++
      }
      if (Array.isArray(files)) {
        for (const file of files) {
          try {
            await submit(undefined, file)
          } catch (e) {
            failures.push(file.name + '：' + errorMessage(e))
          }
        }
      } else await submit(files || undefined)
      if (failures.length) setImportError(failures.join('\n'))
      setNotice(count ? `已提交 ${count} 份资料，解析完成后即可搜索。` : '')
      return failures.length === 0
    },
    onSuccess: (success) => {
      void cache.invalidateQueries({ queryKey: ['knowledge-processing'] })
      void refresh()
      if (success) {
        setText('')
        setTitle('')
      }
    },
    onError: (e) => setImportError(errorMessage(e)),
  }, '提交知识资料', '资料提交已处理，解析与索引状态见资料处理记录。')
  const edit = useMutation({
    mutationFn: () =>
      knowledgeApi.edit(editing!.id, {
        title: editTitle.trim(),
        tags: editTags
          .split(/[，,]/)
          .map((v) => v.trim())
          .filter(Boolean),
      }),
    onSuccess: () => {
      setEditing(undefined)
      void refresh()
    },
  })
  const cancel = useMutation({
    mutationFn: () => knowledgeApi.cancel(runId),
    onSuccess: () =>
      cache.invalidateQueries({ queryKey: ['knowledge-run', runId] }),
  })
  const search = useMutation({
    mutationFn: () => knowledgeApi.search(question.trim(), scope),
  })
  const ask = useMutation({
    mutationFn: () => knowledgeApi.query(question.trim(), scope, mode),
    onSuccess: (r) => {
      setRunId(r.id)
      setTab('ask')
      void cache.invalidateQueries({ queryKey: ['knowledge-query-history'] })
      void cache.invalidateQueries({ queryKey: ['workbench-history'] })
      if (r.workbench_conversation_id) startConversation({ conversationId: r.workbench_conversation_id })
    },
  })
  const action = useMutation({
    mutationFn: async ({
      item,
      kind,
    }: {
      item: KnowledgeItem
      kind: string
    }) => {
      if (kind === 'retry') await knowledgeApi.retry(item.job_id!)
      void cache.invalidateQueries({ queryKey: ['knowledge-processing'] })
      if (kind === 'remove')
        await knowledgeApi.removeFromSpace(activeSpace, item.id)
      if (kind === 'delete') await knowledgeApi.remove(item.id)
    },
    onSuccess: () => {
      setSelected([])
      setRunId('')
      search.reset()
      setPreview(undefined)
      void cache.invalidateQueries({ queryKey: ['knowledge-query-history'] })
      void cache.invalidateQueries({ queryKey: ['knowledge-run'] })
      void refresh()
    },
  })
  const [confirm, setConfirm] = useState<{
    item: KnowledgeItem
    kind: string
  }>()
  const handoff = useMutation({
    mutationFn: async () => {
      const fresh = await knowledgeApi.run(runId)
      if (fresh.status !== 'completed' || !fresh.evidence.length)
        throw new Error('资料不可用，请重新检索')
      const material = fresh.evidence
        .map(
          (e) =>
            `[${e.ref}] ${e.title} · 版本 ${e.version} · ${e.locator}\n${e.text}`,
        )
        .join('\n\n')
      const originals = Array.from(
        new Map(
          fresh.evidence
            .filter((e) => e.download)
            .map((e) => [e.version_id, e]),
        ).values(),
      )
      if (originals.length > 11)
        throw new Error('引用涉及超过 11 份原文件，请缩小资料范围后继续创作')
      const files = await Promise.all(
        originals.map(async (e) => {
          const response = await requestBinary(
            `/knowledge/versions/${e.version_id}/download`,
          )
          return new File(
            [await response.blob()],
            `${e.title}.v${e.version}.${e.format}`,
            {
              type:
                response.headers.get('Content-Type') ||
                'application/octet-stream',
            },
          )
        }),
      )
      const conversationId = fresh.workbench_conversation_id ?? (await workbenchApi.resolve('knowledge', fresh.id)).conversation_id
      const conversation = await workbenchApi.conversation(conversationId)
      const task = conversation.tasks.find((item) => item.kind === 'knowledge' && item.source_id === fresh.id)
      startConversation({
        conversationId,
        contextTaskIds: task ? [task.id] : [],
        instruction: `请基于附件中的原文资料完成写作、分析或制作要求。资料主题：${fresh.question}\n引用清单注明固定版本与位置，原文件用于回读完整上下文和确定性计算。请保留来源，缺少信息时明确说明。`,
        files: [
          new File([material], '知识库引用材料.txt', { type: 'text/plain' }),
          ...files,
        ],
      })
    },
  })
  useEffect(() => {
    setSelected([])
    setOffset(0)
    setRunId('')
    search.reset()
  }, [activeSpace]) // eslint-disable-line react-hooks/exhaustive-deps
  const openMatch = (e: KnowledgeMatch) => {
    setHistoryItem(undefined)
    setPreviewError('')
    setPreview({ version: e.version_id, parse: e.parse_id, node: e.node_id })
    setPreviewOffset(0)
  }
  const busy = ['queued', 'running'].includes(run.data?.status || '')
  const error =
    spaces.error ||
    items.error ||
    search.error ||
    ask.error ||
    action.error ||
    handoff.error ||
    cancel.error

  return (
    <div className="flex h-full min-h-0 flex-col bg-canvas">
      <header className="flex shrink-0 flex-wrap items-center gap-3 border-b border-line bg-white/70 px-5 py-4 md:px-8">
        <SidebarToggle />
        <BookOpen className="size-5 text-accent" />
        <h1 className="text-lg font-semibold">我的知识库</h1>
        <span className="hidden text-sm text-ink-muted md:inline">
          让资料在每一次搜索和创作中继续发挥作用
        </span>
      </header>
      <main className="min-h-0 flex-1 overflow-auto">
        <div className="mx-auto max-w-6xl space-y-6 px-4 py-6 md:px-8">
          <section className="space-y-2 rounded-xl border border-line bg-white p-4 text-sm">
            <div className="flex flex-wrap items-center justify-between gap-3">
              <p>自动归档已启用：上传资料、正式文档与 PPT 定稿文字将分别进入「项目资料」和「生成成果」。</p>
              <button className={button} disabled={backfill.isPending || ['pending', 'running'].includes(processing.data?.backfill?.status || '')} onClick={() => backfill.mutate()}>
                {['pending', 'running'].includes(processing.data?.backfill?.status || '') ? '正在补录历史资料…' : '补录历史资料'}
              </button>
            </div>
            <p className="text-xs text-ink-muted">定稿文字独立于图片生成保存；仅调整样式不会重复创建文字版本。本地目录读取默认不入库，可在「已有文件」中主动收录。</p>
            {!!processing.data?.events.pending && <p>待归档 {processing.data.events.pending} 条，后台将分批处理。</p>}
            {processing.data?.backfill && <p className="text-xs text-ink-muted">历史扫描{processing.data.backfill.status === 'completed' ? '已完成，索引状态见资料列表' : processing.data.backfill.status === 'failed' ? '已中断，可点击补录继续' : '进行中'}：文件 {processing.data.backfill.counts.files || 0}，项目资料 {processing.data.backfill.counts.sources || 0}，PPT 项目 {processing.data.backfill.counts.projects || 0}</p>}
            {processing.data?.backfill?.error && <p className="text-negative">{processing.data.backfill.error}</p>}
            {processing.data?.failures.map((event) => <p key={event.id} className="text-negative">{event.title}：{event.error} <button className="text-accent" disabled={retryArchive.isPending} onClick={() => retryArchive.mutate(event.id)}>重试归档</button></p>)}
            {(backfill.error || retryArchive.error) && <p role="alert" className="text-negative">{errorMessage(backfill.error || retryArchive.error)}</p>}
            {searchStatus.data?.enabled && <div className="flex flex-wrap items-center justify-between gap-3 border-t border-line pt-3">
              <div>
                <p>{searchStatus.data.mode === 'hybrid' ? '支持语义与关键词检索' : '已启用中文关键词检索'}：关键词索引 {searchStatus.data.lexical_chunks} 个片段，语义索引 {searchStatus.data.vector_chunks} 个片段。</p>
                {!!(searchStatus.data.states.queued || searchStatus.data.states.indexing) && <p className="text-xs text-ink-muted">后台正在建立索引，已处理资料可继续搜索。</p>}
                {searchStatus.data.failures?.map((entry) => <p key={entry.id} className="text-xs text-warning">{entry.error}</p>)}
              </div>
              <button className={button} disabled={reindex.isPending || !!(searchStatus.data.states.queued || searchStatus.data.states.indexing)} onClick={() => reindex.mutate()}>重建检索索引</button>
            </div>}
            {(reindex.error || searchStatus.error) && <p role="alert" className="text-negative">{errorMessage(reindex.error || searchStatus.error)}</p>}
          </section>
          <div className="flex flex-wrap items-center gap-3">
            <select
              aria-label="选择知识库"
              className={cn(field, 'min-w-40 font-medium')}
              value={activeSpace}
              onChange={(e) => setSpaceId(e.target.value)}
            >
              {!spaces.data?.length && <option value="">尚未创建知识库</option>}
              {spaces.data?.map((s) => (
                <option key={s.id} value={s.id}>
                  {s.name}
                </option>
              ))}
            </select>
            <button className={button} onClick={() => setShowNew(!showNew)}>
              <FolderPlus className="size-4" />
              新建知识库
            </button>
            {showNew && (
              <form
                className="flex gap-2"
                onSubmit={(e) => {
                  e.preventDefault()
                  createSpace.mutate()
                }}
              >
                <input
                  autoFocus
                  aria-label="知识库名称"
                  className={field}
                  placeholder="例如：经营资料"
                  value={newSpace}
                  maxLength={120}
                  onChange={(e) => setNewSpace(e.target.value)}
                />
                <button
                  className={button}
                  disabled={!newSpace.trim() || createSpace.isPending}
                >
                  创建
                </button>
              </form>
            )}
            {createSpace.error && (
              <p role="alert" className="text-sm text-negative">
                {errorMessage(createSpace.error)}
              </p>
            )}
          </div>
          {!activeSpace && !spaces.isPending && (
            <div className="rounded-2xl border border-dashed border-line-strong bg-white p-10 text-center">
              <BookOpen className="mx-auto mb-4 size-10 text-accent" />
              <h2 className="font-semibold">给你的资料一个共同的家</h2>
              <p className="mx-auto mt-2 max-w-md text-sm leading-7 text-ink-soft">
                创建知识库，添加报告、制度、表格或演示文稿。你可以搜索原文、带着引用提问，再用于下一次写作。
              </p>
            </div>
          )}
          {!!activeSpace && <section aria-label="资料处理对话" className="flex max-h-96 flex-col rounded-xl border border-line bg-surface">
            <ConversationLog projectId={`knowledge-imports:${activeSpace}`}>
              <h2 className="text-sm font-medium">资料处理记录</h2>
              {processing.data?.processing.map((item) => <KnowledgeImportActivity key={item.job_id} item={item} disabled={action.isPending} onRetry={() => action.mutate({ item, kind: 'retry' })} />)}
              {processing.error && <p role="alert" className="text-sm text-negative">{errorMessage(processing.error)}</p>}
            </ConversationLog>
          </section>}
          {!!activeSpace && (
            <>
              <div className="flex flex-wrap items-center justify-between gap-3">
                <div
                  role="tablist"
                  aria-label="知识库功能"
                  className="flex rounded-xl bg-black/4 p-1"
                >
                  {(
                    [
                      ['files', '资料', FileText],
                      ['search', '搜索原文', Search],
                      ['ask', '资料问答', MessageSquare],
                    ] as const
                  ).map(([id, label, Icon]) => (
                    <button
                      key={id}
                      role="tab"
                      aria-selected={tab === id}
                      onClick={() => setTab(id)}
                      className={cn(
                        'flex items-center gap-2 rounded-lg px-4 py-2 text-sm',
                        tab === id && 'bg-white shadow-sm',
                      )}
                    >
                      <Icon className="size-4" />
                      {label}
                    </button>
                  ))}
                </div>
                <button
                  className={button}
                  onClick={() => {
                    setImportMode(importMode ? undefined : 'upload')
                    setUploadVersion(undefined)
                    setImportError('')
                    setTitle('')
                    setTags('')
                  }}
                >
                  <Plus className="size-4" />
                  添加资料
                </button>
              </div>
              {error && (
                <p
                  role="alert"
                  className="rounded-xl bg-red-50 p-3 text-sm text-negative"
                >
                  {errorMessage(error)}
                </p>
              )}
              {notice && (
                <p
                  role="status"
                  className="flex items-center gap-2 text-sm text-positive"
                >
                  <Check className="size-4" />
                  {notice}
                </p>
              )}
              {importMode && (
                <section className="space-y-4 rounded-2xl border border-line bg-white p-5">
                  <div className="flex items-center justify-between">
                    <h2 className="font-medium">
                      {uploadVersion
                        ? `更新「${uploadVersion.title}」的文件版本`
                        : '添加到当前知识库'}
                    </h2>
                    <button
                      className="workspace-icon-button"
                      aria-label="关闭添加资料"
                      onClick={() => {
                        setImportMode(undefined)
                        setUploadVersion(undefined)
                      }}
                    >
                      <X className="size-4" />
                    </button>
                  </div>
                  {!uploadVersion && (
                    <div className="flex gap-2">
                      {(
                        [
                          ['upload', '上传文件'],
                          ['text', '粘贴文本'],
                          ['existing', '已有工作台文件'],
                        ] as const
                      ).map(([id, label]) => (
                        <button
                          key={id}
                          className={cn(
                            button,
                            importMode === id && 'border-accent text-accent',
                          )}
                          onClick={() => setImportMode(id)}
                        >
                          {label}
                        </button>
                      ))}
                    </div>
                  )}
                  <div className="flex flex-wrap gap-3">
                    <input
                      aria-label="资料标题"
                      placeholder="资料标题（可选）"
                      className={field}
                      value={title}
                      onChange={(e) => setTitle(e.target.value)}
                      maxLength={240}
                    />
                    <input
                      aria-label="资料标签"
                      placeholder="标签，用逗号分隔"
                      className={field}
                      value={tags}
                      onChange={(e) => setTags(e.target.value)}
                    />
                  </div>
                  {importMode === 'upload' && (
                    <>
                      <input
                        ref={inputRef}
                        type="file"
                        aria-label="选择资料文件"
                        accept={supported}
                        multiple={!uploadVersion}
                        disabled={ingest.isPending}
                        onChange={(e) => {
                          const files = Array.from(e.target.files || [])
                          if (files.length) ingest.mutate(files)
                          e.target.value = ''
                        }}
                        className="hidden"
                      />
                      <button
                        onClick={() => inputRef.current?.click()}
                        disabled={ingest.isPending}
                        className="flex w-full flex-col items-center gap-2 rounded-xl border border-dashed border-line-strong bg-surface-soft px-4 py-8 text-sm"
                      >
                        <Upload className="size-6 text-accent" />
                        <span>
                          {ingest.isPending
                            ? '正在提交资料…'
                            : '选择文件，支持一次添加多份'}
                        </span>
                        <span className="text-xs text-ink-muted">
                          TXT、Markdown、Word、PDF、Excel、PPTX、HTML、LaTeX ·
                          每份最多 20 MB
                        </span>
                      </button>
                    </>
                  )}
                  {importMode === 'text' && (
                    <>
                      <textarea
                        aria-label="资料正文"
                        value={text}
                        onChange={(e) => setText(e.target.value)}
                        className={cn(field, 'min-h-36 w-full')}
                        placeholder="粘贴需要保存和检索的原文…"
                      />
                      <button
                        className={button}
                        disabled={!text.trim() || ingest.isPending}
                        onClick={() => ingest.mutate('')}
                      >
                        保存文本
                      </button>
                    </>
                  )}
                  {importMode === 'existing' && (
                    <div className="max-h-52 space-y-1 overflow-auto">
                      {existing.isPending && (
                        <p className="text-sm text-ink-muted">正在读取文件…</p>
                      )}
                      {existing.isError && (
                        <p className="text-sm text-negative">
                          {errorMessage(existing.error)}
                        </p>
                      )}
                      {existing.data
                        ?.filter((f) =>
                          [
                            'txt',
                            'md',
                            'docx',
                            'pdf',
                            'xlsx',
                            'pptx',
                            'html',
                            'tex',
                          ].includes(f.format),
                        )
                        .map((f) => (
                          <button
                            className="flex w-full items-center justify-between rounded-lg p-2 text-left text-sm hover:bg-surface-soft"
                            key={f.id}
                            onClick={() => {
                              ingest.mutate(f.id)
                            }}
                            disabled={ingest.isPending}
                          >
                            <span>
                              {f.filename}{' '}
                              <span className="text-ink-muted">
                                v{f.version}
                              </span>
                            </span>
                            <Plus className="size-4" />
                          </button>
                        ))}
                    </div>
                  )}
                  <p className="text-xs leading-6 text-ink-muted">
                    显式保存为独立知识资料，保留原文件。扫描页、图片和复杂图表的提取限制会在解析结果中说明。
                  </p>
                  {importError && (
                    <p
                      role="alert"
                      className="whitespace-pre-wrap text-sm text-negative"
                    >
                      {importError}
                    </p>
                  )}
                </section>
              )}
              {tab === 'files' && (
                <section className="space-y-3">
                  <div className="flex flex-wrap gap-3">
                    <input
                      aria-label="筛选资料名称"
                      className={cn(field, 'min-w-44 flex-1')}
                      placeholder="筛选资料名称"
                      value={filter}
                      onChange={(e) => {
                        setFilter(e.target.value)
                        setOffset(0)
                      }}
                    />
                    <select
                      aria-label="筛选格式"
                      className={field}
                      value={format}
                      onChange={(e) => {
                        setFormat(e.target.value)
                        setOffset(0)
                      }}
                    >
                      <option value="">全部格式</option>
                      {[
                        'txt',
                        'md',
                        'docx',
                        'pdf',
                        'xlsx',
                        'pptx',
                        'html',
                        'tex',
                      ].map((f) => (
                        <option key={f}>{f}</option>
                      ))}
                    </select>
                    <input
                      aria-label="筛选标签"
                      className={field}
                      placeholder="筛选标签"
                      value={tag}
                      onChange={(e) => {
                        setTag(e.target.value)
                        setOffset(0)
                      }}
                    />
                  </div>
                  <div className="flex flex-wrap gap-3">
                    <select aria-label="筛选资料来源" className={field} value={sourceKind} onChange={(e) => { setSourceKind(e.target.value); setOffset(0) }}>
                      <option value="">全部来源</option>
                      {Object.entries(sourceLabels).map(([value, label]) => <option key={value} value={value}>{label}</option>)}
                    </select>
                    <select aria-label="筛选处理状态" className={field} value={statusFilter} onChange={(e) => { setStatusFilter(e.target.value); setOffset(0) }}>
                      <option value="">全部状态</option>
                      {Object.entries({ ready: '可检索', partial: '部分可检索', queued: '等待解析', parsing: '正在解析', failed: '解析失败', archived: '仅归档原件' }).map(([value, label]) => <option key={value} value={value}>{label}</option>)}
                    </select>
                  </div>
                  <p className="text-xs text-ink-muted">
                    勾选资料可限定搜索与问答范围；未勾选时使用当前知识库。
                  </p>
                  {items.isPending && (
                    <p className="py-8 text-center text-sm text-ink-muted">
                      正在读取资料…
                    </p>
                  )}
                  {!items.isPending && !items.data?.items.length && (
                    <div className="rounded-2xl border border-line bg-white p-10 text-center text-sm text-ink-muted">
                      这里还没有匹配的资料，添加文件或文本后即可开始。
                    </div>
                  )}
                  {items.data?.items.map((item) => (
                    <article
                      key={item.id}
                      className="rounded-xl border border-line bg-white p-4"
                    >
                      <div className="flex items-start gap-3">
                        <input
                          type="checkbox"
                          aria-label={`选择 ${item.title}`}
                          checked={selected.includes(item.id)}
                          onChange={(e) =>
                            setSelected(
                              e.target.checked
                                ? [...selected, item.id]
                                : selected.filter((id) => id !== item.id),
                            )
                          }
                          className="mt-1.5 accent-orange-700"
                        />
                        <FileText className="mt-0.5 size-5 shrink-0 text-ink-muted" />
                        <div className="min-w-0 flex-1">
                          <h3 className="break-words text-sm font-medium">
                            {item.title}
                          </h3>
                          <div className="mt-1 flex flex-wrap gap-x-3 gap-y-1 text-xs text-ink-muted">
                            <span>{item.format.toUpperCase()}</span>
                            <span>{item.automatic ? '自动归档' : '手动收录'}</span>
                            <span>{sourceLabels[item.source_kind] || '原始资料'}</span>
                            {item.business_source === 'ppt' && <span>{item.quality === 'planned_text' ? '定稿文字 · 部分图片未核对' : item.quality === 'reviewed_image' ? '定稿文字 · 图片已核对' : '原生 PPT 文字'}</span>}
                            <span>版本 {item.latest_version}</span>
                            <span
                              className={
                                item.status === 'failed'
                                  ? 'text-negative'
                                  : item.status === 'partial'
                                    ? 'text-warning'
                                    : 'text-positive'
                              }
                            >
                              {!item.available ? '来源已失效' : item.status === 'archived' ? '仅归档 · 格式暂不支持索引' : item.status === 'partial' ? '部分内容可检索' : item.status === 'failed' ? '索引失败 · 原件已归档' : item.status === 'cancelled' ? '已取消' : item.published_version_id ? '可检索' : '处理中'}
                            </span>
                            {item.published_version &&
                              item.published_version !==
                                item.latest_version && (
                                <span>
                                  当前可检索 v{item.published_version}
                                </span>
                              )}
                            {item.tags.map((t) => (
                              <span key={t}>#{t}</span>
                            ))}
                          </div>
                          {!!item.lineage.length && <p className="mt-2 text-xs text-ink-muted">关联 {item.lineage.length} 份来源资料；来源版本随本次内容保存。</p>}
                          <Warnings warnings={item.archive_warnings || []} />
                          {item.warnings.length > 0 && (
                            <details className="mt-2 text-xs text-ink-muted">
                              <summary className="cursor-pointer">
                                查看解析范围与提示（{item.warnings.length}）
                              </summary>
                              <ul className="mt-2 space-y-1">
                                {item.warnings.map((w) => (
                                  <li key={w}>{w}</li>
                                ))}
                              </ul>
                            </details>
                          )}
                        </div>
                      </div>
                      <div className="mt-3 flex flex-wrap justify-end gap-2">
                        {item.status === 'archived' && <button className={button} onClick={() => void downloadKnowledge(`/knowledge/versions/${item.latest_version_id}/download`, item.title).catch((e) => setNotice(errorMessage(e)))}>下载归档原件</button>}
                        <button
                          className={button}
                          onClick={() => {
                            setEditing(item)
                            setEditTitle(item.title)
                            setEditTags(item.tags.join(','))
                          }}
                        >
                          标题与标签
                        </button>
                        <button
                          className={button}
                          disabled={!item.published_version_id}
                          onClick={() => {
                            setHistoryItem(item)
                            setPreviewError('')
                            setPreview({ version: item.published_version_id! })
                            setPreviewOffset(0)
                          }}
                        >
                          查看原文与版本
                        </button>
                        <button
                          className={button}
                          onClick={() => {
                            setUploadVersion(item)
                            setImportMode(
                              item.format === 'txt' ? 'text' : 'upload',
                            )
                            setTitle(item.title)
                            setTags(item.tags.join(','))
                          }}
                        >
                          <FilePlus2 className="size-3.5" />
                          更新版本
                        </button>
                        <button
                          className={button}
                          onClick={() => setConfirm({ item, kind: 'remove' })}
                        >
                          移出当前库
                        </button>
                        <button
                          className={cn(button, 'text-negative')}
                          onClick={() => setConfirm({ item, kind: 'delete' })}
                        >
                          删除条目
                        </button>
                      </div>
                    </article>
                  ))}
                  <div className="flex justify-end gap-2">
                    {offset > 0 && (
                      <button
                        className={button}
                        onClick={() => setOffset(Math.max(0, offset - 50))}
                      >
                        上一页
                      </button>
                    )}
                    {items.data?.next_offset && (
                      <button
                        className={button}
                        onClick={() => setOffset(items.data!.next_offset!)}
                      >
                        下一页
                      </button>
                    )}
                  </div>
                </section>
              )}
              {(tab === 'search' || tab === 'ask') && (
                <section className="space-y-5">
                  <div className="rounded-2xl border border-line bg-white p-5">
                    <p className="mb-3 text-xs text-ink-muted">
                      当前范围：
                      {selected.length
                        ? `已选择 ${selected.length} 份资料`
                        : spaces.data?.find((s) => s.id === activeSpace)?.name}
                      {selected.length > 0 && (
                        <button
                          className="ml-3 underline"
                          onClick={() => setSelected([])}
                        >
                          使用整个知识库
                        </button>
                      )}
                    </p>
                    <form
                      onSubmit={(e) => {
                        e.preventDefault()
                        if (tab === 'search') search.mutate()
                        else ask.mutate()
                      }}
                    >
                      <textarea
                        aria-label={
                          tab === 'search' ? '输入检索词' : '输入资料问题'
                        }
                        className="min-h-24 w-full resize-y text-sm leading-7 outline-none"
                        value={question}
                        onChange={(e) => setQuestion(e.target.value)}
                        placeholder={
                          tab === 'search'
                            ? '搜索条款、指标、案例或具体数字…'
                            : '例如：今年预算主要增加在哪些方面？请列出资料依据。'
                        }
                      />
                      <div className="mt-3 flex items-center justify-between gap-3">
                        {tab === 'ask' ? (
                          <select
                            aria-label="选择问答方式"
                            className={field}
                            value={mode}
                            onChange={(e) => setMode(e.target.value)}
                          >
                            <option value="answer">资料问答</option>
                            <option value="summary">资料总结</option>
                            <option value="compare">跨文件比较</option>
                          </select>
                        ) : (
                          <span className="text-xs text-ink-muted">
                            直接检索原文
                          </span>
                        )}
                        <button
                          className={cn(
                            button,
                            'border-accent bg-accent text-white hover:bg-accent/90',
                          )}
                          disabled={
                            !question.trim() ||
                            search.isPending ||
                            ask.isPending ||
                            busy
                          }
                        >
                          {search.isPending || ask.isPending || busy ? (
                            <LoaderCircle className="size-4 animate-spin" />
                          ) : (
                            <Search className="size-4" />
                          )}
                          {tab === 'search' ? '搜索' : '基于资料回答'}
                        </button>
                      </div>
                    </form>
                  </div>
                  {tab === 'search' && search.data && (
                    <>
                      {search.data.retrieval && <p className="text-xs text-ink-muted">检索方式：{search.data.retrieval.mode === 'hybrid' ? '语义＋关键词' : '关键词'}</p>}
                      <Warnings warnings={search.data.warnings} />
                      {!search.data.matches.length && (
                        <p className="py-5 text-sm text-ink-muted">
                          所选范围未找到相关原文。可调整关键词，或查看资料是否已处理完成。
                        </p>
                      )}
                      {search.data.matches.map((m) => (
                        <MatchCard
                          key={m.chunk_id}
                          match={m}
                          onOpen={() => openMatch(m)}
                        />
                      ))}
                    </>
                  )}
                  {tab === 'ask' && !!history.data?.length && (
                    <select
                      aria-label="查看最近问答"
                      className={cn(field, 'max-w-full')}
                      value={runId}
                      onChange={(e) => setRunId(e.target.value)}
                    >
                      <option value="">最近问答（使用提交时的资料范围）</option>
                      {history.data.map((r) => (
                        <option key={r.id} value={r.id}>
                          {r.question}
                        </option>
                      ))}
                    </select>
                  )}
                  {tab === 'ask' && runId && (
                    <div className="space-y-4 rounded-2xl border border-line bg-white p-5">
                      <div className="flex items-center justify-between">
                        <h2 className="text-sm font-medium">
                          {run.data?.question || question}
                        </h2>
                        {busy && (
                          <button
                            className={button}
                            disabled={cancel.isPending}
                            onClick={() => cancel.mutate()}
                          >
                            停止
                          </button>
                        )}
                      </div>
                      {busy && (
                        <p
                          role="status"
                          className="flex items-center gap-2 text-sm text-ink-muted"
                        >
                          <LoaderCircle className="size-4 animate-spin" />
                          正在检索资料并组织回答…
                        </p>
                      )}
                      {run.error && (
                        <p className="text-sm text-negative">
                          {errorMessage(run.error)}
                        </p>
                      )}
                      {run.data?.result.message && (
                        <p className="text-sm text-negative">
                          {run.data.result.message}
                        </p>
                      )}
                      {run.data?.status === 'cancelled' && (
                        <p className="text-sm text-ink-muted">
                          本次问答已停止。
                        </p>
                      )}
                      {run.data?.result.claims?.map((c, index) => (
                        <div key={index} className="text-sm leading-7">
                          <p className="whitespace-pre-wrap">{c.text}</p>
                          <div className="mt-1 flex flex-wrap gap-2">
                            {c.refs.map((ref) => {
                              const evidence = run.data?.evidence.find(
                                (e) => e.ref === ref,
                              )
                              return (
                                evidence && (
                                  <button
                                    key={ref}
                                    className="rounded-md bg-accent-soft px-2 py-0.5 text-xs text-accent"
                                    onClick={() => openMatch(evidence)}
                                  >
                                    [{ref}] {evidence.title} ·{' '}
                                    {evidence.locator}
                                  </button>
                                )
                              )
                            })}
                          </div>
                        </div>
                      ))}
                      <Warnings
                        warnings={[
                          ...(run.data?.result.gaps || []),
                          ...(run.data?.result.conflicts || []),
                          ...(run.data?.result.warnings || []),
                        ]}
                      />
                      {run.data?.result.retrieval && <p className="text-xs text-ink-muted">取材方式：{run.data.result.retrieval.mode === 'hybrid' ? '语义＋关键词' : run.data.result.retrieval.mode === 'overview' ? '全文片段取材' : '关键词'}</p>}
                      {!!run.data?.evidence.length && (
                        <details className="text-sm">
                          <summary className="cursor-pointer text-ink-soft">
                            查看本次使用的原文（{run.data.evidence.length}）
                          </summary>
                          <div className="mt-3 space-y-3">
                            {run.data.evidence.map((m) => (
                              <MatchCard
                                key={m.chunk_id}
                                match={m}
                                onOpen={() => openMatch(m)}
                              />
                            ))}
                          </div>
                        </details>
                      )}
                      {run.data?.status === 'completed' &&
                        !!run.data.evidence.length && (
                          <button
                            className={button}
                            disabled={handoff.isPending}
                            onClick={() => handoff.mutate()}
                          >
                            带原文与文件开始创作
                            <ChevronRight className="size-4" />
                          </button>
                        )}
                    </div>
                  )}
                </section>
              )}
            </>
          )}
        </div>
      </main>
      {editing && (
        <div
          role="dialog"
          aria-modal="true"
          aria-label="修改资料信息"
          className="fixed inset-0 z-50 flex items-center justify-center bg-black/25 p-5"
        >
          <form
            className="w-full max-w-md space-y-4 rounded-2xl bg-white p-6 shadow-pop"
            onSubmit={(e) => {
              e.preventDefault()
              edit.mutate()
            }}
          >
            <h2 className="font-semibold">修改标题与标签</h2>
            <input
              aria-label="修改资料标题"
              className={cn(field, 'w-full')}
              value={editTitle}
              maxLength={240}
              onChange={(e) => setEditTitle(e.target.value)}
            />
            <input
              aria-label="修改资料标签"
              className={cn(field, 'w-full')}
              value={editTags}
              onChange={(e) => setEditTags(e.target.value)}
              placeholder="标签，用逗号分隔"
            />
            {edit.error && (
              <p role="alert" className="text-sm text-negative">
                {errorMessage(edit.error)}
              </p>
            )}
            <div className="flex justify-end gap-2">
              <button
                type="button"
                className={button}
                onClick={() => setEditing(undefined)}
              >
                取消
              </button>
              <button
                className={button}
                disabled={!editTitle.trim() || edit.isPending}
              >
                保存
              </button>
            </div>
          </form>
        </div>
      )}
      {confirm && (
        <div
          role="dialog"
          aria-modal="true"
          aria-label="确认资料操作"
          className="fixed inset-0 z-50 flex items-center justify-center bg-black/25 p-5"
        >
          <div className="max-w-md space-y-4 rounded-2xl bg-white p-6 shadow-pop">
            <h2 className="font-semibold">
              {confirm.kind === 'delete' ? '删除知识条目' : '移出当前知识库'}
            </h2>
            <p className="text-sm leading-7">
              {confirm.item.title}
              {confirm.kind === 'delete'
                ? '将从所有知识库退出检索，原上传文件保留。'
                : '将从当前库移除，其他知识库中的资料及原文件保留。'}
            </p>
            <div className="flex justify-end gap-2">
              <button className={button} onClick={() => setConfirm(undefined)}>
                取消
              </button>
              <button
                className={cn(button, 'text-negative')}
                disabled={action.isPending}
                onClick={() =>
                  action.mutate(confirm, {
                    onSuccess: () => setConfirm(undefined),
                  })
                }
              >
                确认
              </button>
            </div>
          </div>
        </div>
      )}
      {preview && (
        <div
          role="dialog"
          aria-modal="true"
          aria-label="资料原文"
          className="fixed inset-0 z-40 flex justify-end bg-black/20"
          onClick={() => {
            setPreview(undefined)
            setHistoryItem(undefined)
          }}
        >
          <aside
            className="flex h-full w-full max-w-2xl flex-col bg-white shadow-pop"
            onClick={(e) => e.stopPropagation()}
          >
            <header className="flex items-center justify-between border-b border-line p-5">
              <h2 className="min-w-0 truncate font-medium">
                {content.data?.title || '查看原文'}
              </h2>
              <button
                aria-label="关闭原文"
                className="workspace-icon-button"
                onClick={() => {
                  setPreview(undefined)
                  setHistoryItem(undefined)
                }}
              >
                <X className="size-5" />
              </button>
            </header>
            <div className="space-y-4 overflow-auto p-5">
              {historyItem && (
                <div className="flex flex-wrap items-center gap-2 text-sm">
                  <span>文件版本</span>
                  {versions.data?.map((v) => (
                    <button
                      disabled={!v.parse_id}
                      key={v.id}
                      className={cn(
                        button,
                        preview.version === v.id && 'border-accent text-accent',
                      )}
                      onClick={() => {
                        setPreview({ version: v.id, parse: v.parse_id })
                        setPreviewOffset(0)
                      }}
                    >
                      v{v.version}
                    </button>
                  ))}
                </div>
              )}
              {content.isPending && (
                <p className="text-sm text-ink-muted">正在读取原文…</p>
              )}
              {content.error && (
                <p role="alert" className="text-sm text-negative">
                  {errorMessage(content.error)}
                </p>
              )}
              {previewError && (
                <p role="alert" className="text-sm text-negative">
                  {previewError}
                </p>
              )}
              {content.data && <ContentView content={content.data} />}
              {!!lineage.data?.length && <section className="space-y-2 rounded-xl border border-line p-3 text-sm">
                <p className="font-medium">本次内容关联的输入版本</p>
                {lineage.data.map((source) => <p key={source.kind + source.key}>{source.available && source.version_id ? <button className="text-accent" onClick={() => { setPreview({ version: source.version_id! }); setPreviewOffset(0); setHistoryItem(undefined) }}>{source.title} · v{source.version}</button> : <span className="text-ink-muted">{source.title}</span>}</p>)}
              </section>}
              {content.data && (
                <div className="flex flex-wrap gap-2">
                  {previewOffset > 0 && (
                    <button
                      className={button}
                      onClick={() =>
                        setPreviewOffset(Math.max(0, previewOffset - 30))
                      }
                    >
                      上一段
                    </button>
                  )}
                  {content.data.next_offset && (
                    <button
                      className={button}
                      onClick={() =>
                        setPreviewOffset(content.data!.next_offset!)
                      }
                    >
                      继续读取
                    </button>
                  )}
                  {content.data.downloadable && (
                    <button
                      className={button}
                      onClick={() => {
                        void downloadKnowledge(`/knowledge/versions/${preview.version}/download`, content.data!.title)
                          .catch((e) => setPreviewError(errorMessage(e)))
                      }}
                    >
                      {content.data.file_id ? '下载原文件' : '下载归档内容'}
                    </button>
                  )}
                  {renditions.data?.map((asset) => <button key={asset.id} className={button} onClick={() => void downloadKnowledge(asset.download, asset.filename).catch((e) => setPreviewError(errorMessage(e)))}>下载成品：{asset.filename}</button>)}
                </div>
              )}
            </div>
          </aside>
        </div>
      )}
    </div>
  )
}
const sourceLabels: Record<string, string> = { user_document: '用户文件', user_statement: '用户材料', external_document: '外部资料', derived_document: '生成／编辑成果', model_generated: '模型生成内容' }
async function downloadKnowledge(path: string, filename: string) {
  const response = await requestBinary(path)
  saveBlob(await response.blob(), filenameFromDisposition(response.headers.get('Content-Disposition'), filename))
}
function Warnings({ warnings }: { warnings: string[] }) {
  return warnings.length ? (
    <div className="space-y-1 rounded-xl bg-amber-50 p-3 text-xs leading-6 text-warning">
      {Array.from(new Set(warnings)).map((w) => (
        <p key={w}>{w}</p>
      ))}
    </div>
  ) : null
}
function MatchCard({
  match,
  onOpen,
}: {
  match: KnowledgeMatch
  onOpen: () => void
}) {
  return (
    <article className="rounded-xl border border-line bg-white p-4">
      <button
        onClick={onOpen}
        className="text-left text-sm font-medium text-accent hover:underline"
      >
        {match.title}
      </button>
      <p className="mt-1 text-xs text-ink-muted">
        v{match.version} · {match.locator}
      </p>
      <p className="mt-3 whitespace-pre-wrap break-words text-sm leading-7 text-ink-soft">
        {match.text}
      </p>
      <button className="mt-3 text-xs text-accent" onClick={onOpen}>
        查看原文与上下文 →
      </button>
    </article>
  )
}
function ContentView({ content }: { content: KnowledgeContent }) {
  return (
    <>
      <p className="text-xs text-ink-muted">
        版本 {content.version} · 本次显示 {content.nodes.length} 个内容节点
      </p>
      <Warnings warnings={content.warnings} />
      {content.nodes.map((node) => (
        <article key={node.id} className="border-b border-line pb-4">
          <h3 className="mb-2 text-xs font-medium text-ink-muted">
            {node.locator}
          </h3>
          {node.heading && (
            <p className="mb-1 text-sm font-medium">{node.heading}</p>
          )}
          <pre className="whitespace-pre-wrap break-words font-sans text-sm leading-7">
            {node.text}
          </pre>
        </article>
      ))}
    </>
  )
}
