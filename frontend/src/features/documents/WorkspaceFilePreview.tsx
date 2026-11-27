import { useQuery } from '@tanstack/react-query'
import { ArrowLeft, ArrowRight, Download, FileText, Loader2, Maximize2, Minimize2, MoreHorizontal, Paperclip } from 'lucide-react'
import { useContext, useEffect, useRef, useState } from 'react'
import { PreviewToggle } from '@/components/WorkspaceLayout'
import { WorkspaceContext } from '@/components/workspaceContext'
import { MenuItem, MenuPopover } from '@/components/ui/MenuPopover'
import { errorMessage } from '@/lib/errors'
import { cn } from '@/lib/utils'
import { documentApi } from './api'
import type { WorkspaceArtifact } from './workspaceArtifacts'

export function WorkspaceFilePreview({ artifacts, selected, running, downloadError, onSelect, onDownload, onUseFile }: {
  artifacts: WorkspaceArtifact[]
  selected?: WorkspaceArtifact
  running: boolean
  downloadError: string
  onSelect: (artifact: WorkspaceArtifact) => void
  onDownload: (id: string, name: string) => void
  onUseFile: (id: string, name: string) => void
}) {
  const workspace = useContext(WorkspaceContext)
  const [selection, setSelection] = useState<{ key: string; page: number }>()
  const [fullscreen, setFullscreen] = useState(false)
  const [fullscreenError, setFullscreenError] = useState('')
  const footer = useRef<HTMLElement>(null)
  const pages = selected?.preview?.pages ?? []
  const rememberedPage = selection?.key === selected?.key ? selection?.page : undefined
  const page = rememberedPage !== undefined && pages.includes(rememberedPage) ? rememberedPage : pages[0]
  const pageIndex = pages.indexOf(page)
  const visible = workspace?.visibleActionPane === 'preview'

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

  return <>
    <header className="image-deck-preview-toolbar">
      <div className="flex shrink-0 items-center">
        <button type="button" aria-label="上一页" title="上一页" className="workspace-icon-button disabled:opacity-30"
          disabled={pageIndex <= 0} onClick={() => selectPage(pages[pageIndex - 1])}><ArrowLeft className="size-4" /></button>
        <button type="button" aria-label="下一页" title="下一页" className="workspace-icon-button disabled:opacity-30"
          disabled={pageIndex < 0 || pageIndex >= pages.length - 1} onClick={() => selectPage(pages[pageIndex + 1])}><ArrowRight className="size-4" /></button>
      </div>
      <h2 className="min-w-0 flex-1 truncate text-sm font-semibold" title={selected?.filename}>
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
    {(downloadError || fullscreenError) && <p role="alert" className="border-b border-line bg-surface px-4 py-2 text-sm text-negative">
      {downloadError || fullscreenError}
    </p>}
    <div className="image-deck-stage document-preview-stage">
      {selected && page !== undefined && visible ? (
        <DocumentPage key={`${selected.key}:${page}`} artifact={selected} page={page} />
      ) : (
        <div className="flex max-w-sm flex-col items-center gap-3 p-5 text-center text-ink-muted">
          {!selected && running ? <Loader2 aria-hidden="true" className="size-6 animate-spin" /> : <FileText aria-hidden="true" className="size-8 opacity-35" />}
          <p className="text-sm">
            {selected ? '此文件没有可用的页面预览，可以直接下载。' : running ? '正在处理文件，结果将在这里显示。' : '文件结果将在这里显示。'}
          </p>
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
        className="workspace-icon-button ml-auto disabled:opacity-30" disabled={page === undefined || !document.fullscreenEnabled}
        onClick={() => void toggleFullscreen()}>
        {fullscreen ? <Minimize2 className="size-4" /> : <Maximize2 className="size-4" />}
      </button>
    </footer>
  </>
}

function usePreviewImage(artifact: WorkspaceArtifact, page: number) {
  const query = useQuery({
    queryKey: ['document-preview', artifact.runId, artifact.fileId, page],
    queryFn: ({ signal }) => documentApi.preview(artifact.runId, artifact.fileId, page, signal),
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
