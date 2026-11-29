import { useQuery } from '@tanstack/react-query'
import { ArrowLeft, ArrowRight, Check, ChevronDown, ChevronRight, Copy, Download, ExternalLink, FileText, FolderOpen, Loader2, Maximize2, Minimize2, MoreHorizontal, Paperclip } from 'lucide-react'
import { useContext, useEffect, useRef, useState } from 'react'
import Markdown from 'react-markdown'
import remarkGfm from 'remark-gfm'
import type { Element, Root } from 'hast'
import { PreviewToggle } from '@/components/WorkspaceLayout'
import { WorkspaceContext } from '@/components/workspaceContext'
import { MenuItem, MenuPopover } from '@/components/ui/MenuPopover'
import { errorMessage } from '@/lib/errors'
import { cn } from '@/lib/utils'
import { documentApi, type LocalOpenTarget } from './api'
import type { WorkspaceArtifact } from './workspaceArtifacts'

const textFormats = new Set(['md', 'markdown', 'txt', 'html', 'htm', 'tex', 'latex'])
const nativePreviewFormats = new Set(['pdf', 'png', 'jpg', 'jpeg'])

function markMarkdownLocation(line?: number) {
  if (!line) return
  return (tree: Root) => {
    let target: Element | undefined
    let distance = Infinity
    function visit(node: Root | Element) {
      for (const child of node.children) {
        if (child.type !== 'element') continue
        const { position, tagName } = child
        if (position && /^(?:h[1-6]|p|pre|li|tr|blockquote)$/.test(tagName)) {
          const offset = line < position.start.line ? position.start.line - line
            : Math.max(0, line - position.end.line)
          if (offset <= distance) {
            target = child
            distance = offset
          }
        }
        visit(child)
      }
    }
    visit(tree)
    if (target) target.properties.dataPreviewLine = line
  }
}

export function WorkspaceFilePreview({ artifacts, selected, removed, running, downloadError, onSelect, onDownload, onUseFile, artifactHref, localEnabled, line, onRender, onOpenChange }: {
  artifacts: WorkspaceArtifact[]
  selected?: WorkspaceArtifact
  removed: boolean
  running: boolean
  downloadError: string
  onSelect: (artifact: WorkspaceArtifact) => void
  onDownload: (id: string, name: string) => void
  onUseFile: (id: string, name: string) => void
  artifactHref: (artifact: WorkspaceArtifact) => string
  onOpenChange?: () => void
  localEnabled: boolean
  line?: number
  onRender?: (artifact: WorkspaceArtifact) => void
}) {
  const workspace = useContext(WorkspaceContext)
  const [selection, setSelection] = useState<{ key: string; page: number }>()
  const [fullscreen, setFullscreen] = useState(false)
  const [fullscreenError, setFullscreenError] = useState('')
  const [notice, setNotice] = useState<{ key: string; message?: string; copied?: boolean }>()
  const footer = useRef<HTMLElement>(null)
  const pages = selected?.preview?.pages ?? []
  const rememberedPage = selection?.key === selected?.key ? selection?.page : undefined
  const page = rememberedPage !== undefined && pages.includes(rememberedPage) ? rememberedPage : pages[0]
  const pageIndex = pages.indexOf(page)
  const visible = workspace?.visibleActionPane === 'preview'
  const canPreviewOriginal = selected && (textFormats.has(selected.format) || nativePreviewFormats.has(selected.format))
  const reportNotice = notice?.key === selected?.key ? notice : undefined
  const folders = selected?.localPath ? selected.localPath.split('/').slice(1, -1) : ['工作台']
  const path = selected?.localPath ?? (selected && `工作台 / ${selected.filename}`)
  const pathFolders = useRef<HTMLOListElement>(null)

  useEffect(() => {
    const list = pathFolders.current
    if (list) list.scrollLeft = list.scrollWidth
  }, [path, visible])

  useEffect(() => {
    const update = () => setFullscreen(document.fullscreenElement === footer.current?.closest('.workspace-preview'))
    document.addEventListener('fullscreenchange', update)
    return () => document.removeEventListener('fullscreenchange', update)
  }, [])

  const selectPage = (number: number) => {
    if (selected) setSelection({ key: selected.key, page: number })
  }
  const toggleFullscreen = async () => {
    setFullscreenError('')
    try {
      if (document.fullscreenElement) await document.exitFullscreen()
      else await footer.current?.closest('.workspace-preview')?.requestFullscreen()
    } catch {
      setFullscreenError('当前窗口无法进入全屏。')
    }
  }
  const continueWithFile = async (artifact: WorkspaceArtifact) => {
    if (document.fullscreenElement) {
      try { await document.exitFullscreen() } catch { return }
    }
    workspace?.showChat()
    onUseFile(artifact.fileId, artifact.filename)
  }
  const copyLocation = async (artifact: WorkspaceArtifact) => {
    try {
      await navigator.clipboard.writeText(artifact.localPath || new URL(artifactHref(artifact), window.location.origin).href)
      setNotice({ key: artifact.key, copied: true })
    } catch {
      setNotice({ key: artifact.key, message: '复制失败，请重试。' })
    }
  }
  const openLocal = async (artifact: WorkspaceArtifact, target: LocalOpenTarget) => {
    try {
      await documentApi.openLocal(artifact.localRunId ?? artifact.runId, target)
      setNotice(undefined)
    } catch (error) {
      setNotice({ key: artifact.key, message: errorMessage(error, '打开文件失败。') })
    }
  }

  return <>
    <header className="image-deck-preview-toolbar">
      <div className="flex shrink-0 items-center">
        <button type="button" aria-label="上一页" title="上一页" className="workspace-icon-button disabled:opacity-30"
          disabled={pageIndex <= 0} onClick={() => selectPage(pages[pageIndex - 1])}><ArrowLeft className="size-4" /></button>
        <button type="button" aria-label="下一页" title="下一页" className="workspace-icon-button disabled:opacity-30"
          disabled={pageIndex < 0 || pageIndex >= pages.length - 1} onClick={() => selectPage(pages[pageIndex + 1])}><ArrowRight className="size-4" /></button>
      </div>
      <h2 className={cn('min-w-0 flex-1 truncate text-sm font-semibold', selected && 'workspace-file-reference')} title={selected?.filename}>
        {selected?.filename ?? '文件预览'}
      </h2>
      <div className="ml-auto flex shrink-0 items-center gap-1">
        {selected && <>
          <button type="button" aria-label="下载文件" title="下载文件" className="workspace-icon-button"
            onClick={() => onDownload(selected.fileId, selected.filename)}><Download className="size-4" /></button>
          <MenuPopover label="预览更多操作" className="image-deck-preview-menu w-64"
            trigger={({ open, toggle }) => <button type="button" className="workspace-icon-button" aria-label="预览更多操作"
              aria-haspopup="menu" aria-expanded={open} onClick={toggle}><MoreHorizontal className="size-4.5" /></button>}>
            {({ close }) => <>
              <MenuItem icon={Paperclip} disabled={running} onSelect={() => { close(); void continueWithFile(selected) }}>继续处理</MenuItem>
              {artifacts.length > 1 && <>
                <div role="separator" className="my-1 border-t border-line" />
                {artifacts.map((artifact) => <MenuItem key={artifact.key} icon={FileText} disabled={artifact.key === selected.key}
                  onSelect={() => { close(); onSelect(artifact) }}>{artifact.filename}</MenuItem>)}
              </>}
            </>}
          </MenuPopover>
        </>}
        <PreviewToggle placement="preview" />
      </div>
    </header>
    {onOpenChange && <nav aria-label="文件查看模式" className="flex shrink-0 items-center gap-4 border-b border-line px-4 py-2 text-sm">
      <span aria-current="page" className="font-medium">文件预览</span>
      <button type="button" onClick={onOpenChange} className="text-ink-muted hover:text-ink">变更</button>
    </nav>}
    {selected && <div className="flex min-w-0 items-center gap-1.5 border-b border-line bg-surface px-3 py-1.5">
      <nav aria-label="文件路径" className="ml-auto flex min-w-0 items-center gap-1 text-xs" title={path}>
        <ol ref={pathFolders} className="workspace-file-folders flex min-w-0 items-center gap-1 overflow-x-auto text-ink-muted">
          {(folders.length ? folders : ['/']).map((folder, index) => <li key={index} className="flex shrink-0 items-center gap-1">
            <span>{folder}</span><ChevronRight aria-hidden="true" className="size-3" />
          </li>)}
        </ol>
        <span aria-current="true" className="workspace-file-current max-w-[52%] shrink-0 truncate rounded-md px-2 py-1">{selected.filename}</span>
      </nav>
      <button type="button" className="workspace-icon-button shrink-0"
        aria-label={selected.localPath ? '复制路径' : '复制文件链接'}
        title={reportNotice?.copied ? '已复制' : selected.localPath ? '复制路径' : '复制文件链接'}
        onClick={() => void copyLocation(selected)}>{reportNotice?.copied ? <Check className="size-4" /> : <Copy className="size-4" />}</button>
      {reportNotice?.copied && <span role="status" className="sr-only">已复制</span>}
      <MenuPopover label="打开方式" align="right" className="image-deck-preview-menu w-52"
        trigger={({ open, toggle }) => <button type="button" aria-label="打开方式" aria-haspopup="menu" aria-expanded={open}
          onClick={toggle} className="flex shrink-0 items-center gap-1 rounded-lg border border-line px-2 py-1.5 text-xs hover:bg-surface-soft">
          <ExternalLink className="size-3.5" />打开<ChevronDown className="size-3" />
        </button>}>
        {({ close }) => <>
          {selected.localPath && localEnabled && <>
            <MenuItem icon={ExternalLink} onSelect={() => { close(); void openLocal(selected, 'default') }}>默认应用</MenuItem>
            {textFormats.has(selected.format) && <MenuItem icon={FileText} onSelect={() => { close(); void openLocal(selected, 'vscode') }}>VS Code</MenuItem>}
            <MenuItem icon={FolderOpen} onSelect={() => { close(); void openLocal(selected, 'finder') }}>在访达中显示</MenuItem>
            <div role="separator" className="my-1 border-t border-line" />
          </>}
          <MenuItem icon={ExternalLink} onSelect={() => { close(); window.open(artifactHref(selected), '_blank', 'noopener,noreferrer') }}>在新标签页预览</MenuItem>
          <MenuItem icon={Download} onSelect={() => { close(); onDownload(selected.fileId, selected.filename) }}>下载原文件</MenuItem>
        </>}
      </MenuPopover>
    </div>}
    {(downloadError || fullscreenError || reportNotice?.message) && <p role="alert" className="border-b border-line bg-surface px-4 py-2 text-sm text-negative">
      {downloadError || fullscreenError || reportNotice?.message}
    </p>}
    <div className="image-deck-stage document-preview-stage">
      {selected && page !== undefined && visible ? (
        <DocumentPage key={`${selected.key}:${page}`} artifact={selected} page={page} />
      ) : selected && visible && canPreviewOriginal ? (
        <OriginalPreview key={selected.key} artifact={selected} line={line} />
      ) : (
        <div className="flex max-w-sm flex-col items-center gap-3 p-5 text-center text-ink-muted">
          {!selected && running && !removed ? <Loader2 aria-hidden="true" className="size-6 animate-spin" /> : <FileText aria-hidden="true" className="size-8 opacity-35" />}
          <p className="text-sm">
            {selected ? '此文件还没有页面预览。' : removed ? '文件已移入恢复区。' : running ? '正在处理文件，结果将在这里显示。' : '文件结果将在这里显示。'}
          </p>
          {selected && onRender && ['docx', 'pptx', 'xlsx'].includes(selected.format) &&
            <button type="button" disabled={running} className="rounded-lg border border-line px-3 py-1.5 text-sm hover:bg-surface-soft disabled:opacity-40"
              onClick={() => onRender(selected)}>生成页面预览</button>}
        </div>
      )}
    </div>
    {selected && visible && pages.length > 1 && (
      <PageFilmstrip key={selected.key} artifact={selected} pages={pages} current={page} onSelect={selectPage} />
    )}
    <footer ref={footer} className="image-deck-preview-footer">
      {selected?.output && <span className="text-xs text-ink-muted">v{selected.output.version}</span>}
      {page !== undefined && <span className="image-deck-page-count" aria-label="当前页码">{page} / {selected?.preview?.page_count}</span>}
      <button type="button" aria-label={fullscreen ? '退出全屏预览' : '全屏预览'} title={fullscreen ? '退出全屏预览' : '全屏预览'}
        className="workspace-icon-button ml-auto disabled:opacity-30" disabled={(page === undefined && !canPreviewOriginal) || !document.fullscreenEnabled}
        onClick={() => void toggleFullscreen()}>
        {fullscreen ? <Minimize2 className="size-4" /> : <Maximize2 className="size-4" />}
      </button>
    </footer>
  </>
}

function usePreviewImage(artifact: WorkspaceArtifact, page: number) {
  const query = useQuery({
    queryKey: ['document-preview', artifact.previewRunId ?? artifact.runId, artifact.fileId, page],
    queryFn: ({ signal }) => documentApi.preview(artifact.previewRunId ?? artifact.runId, artifact.fileId, page, signal),
    staleTime: Infinity,
  })
  const [url, setUrl] = useState('')
  useEffect(() => {
    if (!query.data) return
    const imageUrl = URL.createObjectURL(query.data)
    setUrl(imageUrl)
    return () => URL.revokeObjectURL(imageUrl)
  }, [query.data])
  return { query, url }
}

function OriginalPreview({ artifact, line }: { artifact: WorkspaceArtifact; line?: number }) {
  const isText = textFormats.has(artifact.format)
  const [showSource, setShowSource] = useState(false)
  const [url, setUrl] = useState('')
  const highlighted = useRef<HTMLSpanElement>(null)
  const markdownBody = useRef<HTMLDivElement>(null)
  const query = useQuery({
    queryKey: ['document-original', artifact.fileId, isText],
    queryFn: async ({ signal }) => {
      const file = await documentApi.content(artifact.fileId, signal)
      if (!isText) return { file }
      return { source: await file.slice(0, 256 * 1024).text(), truncated: file.size > 256 * 1024 }
    },
  })
  const file = query.data?.file
  const source = query.data?.source
  const markdown = ['md', 'markdown'].includes(artifact.format)
  const raw = !markdown || showSource
  useEffect(() => {
    if (!file) return
    const objectUrl = URL.createObjectURL(file)
    setUrl(objectUrl)
    return () => URL.revokeObjectURL(objectUrl)
  }, [file])
  useEffect(() => {
    const target = raw ? highlighted.current : markdownBody.current?.querySelector('[data-preview-line]')
    target?.scrollIntoView({ block: 'center' })
  }, [line, raw, source])
  if (query.error) return <div role="alert" className="text-center text-sm">
    <p className="text-negative">{errorMessage(query.error, '文件预览加载失败。')}</p>
    <button type="button" className="mt-3 text-accent hover:underline" onClick={() => void query.refetch()}>重试加载</button>
  </div>
  if (isText && source !== undefined) return <div className="h-full w-full min-w-0 overflow-auto rounded-lg bg-surface p-4">
    {markdown && <button type="button" className="mb-3 rounded-lg border border-line px-2 py-1 text-xs hover:bg-surface-soft"
      onClick={() => setShowSource(!showSource)}>{showSource ? '查看渲染' : '查看源文件'}</button>}
    {raw ? <pre className="whitespace-pre-wrap break-all font-mono text-xs leading-6">
      {line ? source.split('\n').map((value, index) => <span key={index} ref={index + 1 === line ? highlighted : undefined}
        className={cn('block', index + 1 === line && 'bg-accent/10')}><span className="mr-3 select-none text-ink-muted">{index + 1}</span>{value}</span>) : source}
    </pre> : <div ref={markdownBody} className="workspace-markdown"><Markdown skipHtml remarkPlugins={[remarkGfm]} rehypePlugins={[[markMarkdownLocation, line]]}
      components={{ img: ({ alt }) => <span>{alt}</span>, a: ({ href, children }) => href && /^https?:\/\//i.test(href)
        ? <a href={href} target="_blank" rel="noreferrer">{children}</a> : <span>{children}</span> }}>{source}</Markdown></div>}
    {query.data?.truncated && <p className="mt-3 text-xs text-ink-muted">预览显示文件开头。下载原文件可查看全文。</p>}
  </div>
  if (url && artifact.format === 'pdf') return <object data={url} type="application/pdf" aria-label={artifact.filename}
    className="size-full rounded-lg bg-surface"><p className="p-4 text-sm">当前浏览器无法预览 PDF。可从「打开」菜单下载原文件。</p></object>
  if (url) return <img src={url} alt={artifact.filename} className="document-preview-image rounded-sm bg-white shadow-slide" />
  return <Loader2 aria-label="正在加载文件" className="size-6 animate-spin text-ink-muted" />
}

function DocumentPage({ artifact, page }: { artifact: WorkspaceArtifact; page: number }) {
  const { query, url } = usePreviewImage(artifact, page)
  if (query.error) return <div role="alert" className="px-4 text-center text-sm">
    <p className="text-negative">{errorMessage(query.error, '页面加载失败。')}</p>
    <button type="button" className="mt-3 text-accent hover:underline" onClick={() => void query.refetch()}>重试加载</button>
  </div>
  if (!url) return <Loader2 aria-label="正在加载页面" className="size-6 animate-spin text-ink-muted" />
  return <img src={url} alt={`${artifact.filename} 第 ${page} 页`} className="document-preview-image rounded-sm bg-white shadow-slide" />
}

function PageFilmstrip({ artifact, pages, current, onSelect }: {
  artifact: WorkspaceArtifact
  pages: number[]
  current: number
  onSelect: (page: number) => void
}) {
  const selected = useRef<HTMLButtonElement>(null)
  useEffect(() => { selected.current?.scrollIntoView({ block: 'nearest', inline: 'nearest' }) }, [current])
  return <nav className="image-deck-page-filmstrip document-preview-filmstrip" aria-label="页面缩略图">
    {pages.map((page) => <button key={page} type="button" ref={page === current ? selected : undefined}
      aria-label={`第 ${page} 页`} aria-current={page === current ? 'page' : undefined} onClick={() => onSelect(page)}
      className="image-deck-page-thumbnail document-preview-thumbnail">
      <span className={cn('relative grid h-full place-items-center overflow-hidden rounded-md border bg-white',
        page === current ? 'border-accent ring-2 ring-accent/15' : 'border-line hover:border-ink-muted')}>
        <PageThumbnail artifact={artifact} page={page} />
        <span className="absolute bottom-1 left-1 rounded bg-ink/70 px-1 text-[10px] text-white">{page}</span>
      </span>
    </button>)}
  </nav>
}

function PageThumbnail({ artifact, page }: { artifact: WorkspaceArtifact; page: number }) {
  const { url } = usePreviewImage(artifact, page)
  return url ? <img src={url} alt="" className="h-full min-h-0 w-full object-contain" />
    : <FileText className="size-4 text-ink-muted" />
}
