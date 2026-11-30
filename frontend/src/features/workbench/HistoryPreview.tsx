import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { Download, FileText, Monitor } from 'lucide-react'
import { useState } from 'react'
import { request, requestBinary } from '@/api/client'
import { PreviewToggle } from '@/components/WorkspaceLayout'
import { useDeck } from '@/features/deck/api'
import { documentApi } from '@/features/documents/api'
import { WorkspaceFilePreview } from '@/features/documents/WorkspaceFilePreview'
import { workspaceArtifactHref, workspaceArtifacts, type WorkspaceArtifact } from '@/features/documents/workspaceArtifacts'
import { useImageDeck } from '@/features/image-decks/api'
import type { ProjectDetail } from '@/features/projects/types'
import { errorMessage } from '@/lib/errors'
import { Filmstrip } from '@/features/deck/Filmstrip'
import { SlideStage } from '@/features/deck/SlideStage'
import { ZOOM_STEPS } from '@/features/deck/editorTypes'
import { ImageDeckPreview } from '@/features/image-decks/ImageDeckPreview'
import { ImageDeckHeaderActions } from '@/features/image-decks/ImageDeckHeaderActions'
import { ImageDeckNotes } from '@/features/image-decks/ImageDeckNotes'
import { Dialog } from '@/components/ui/Dialog'
import { saveBlob } from '@/lib/download'
import { resolveTheme, type ThemeOverrides } from '@/render/themeOverrides'
import type { PresentationHistoryItem } from './api'

export function HistoryPreview({ item, conversationId, onDownload, onUseFile, onRender }: {
  item: PresentationHistoryItem; conversationId?: string | null;
  onDownload: (id: string, name: string) => void; onUseFile: (id: string, name: string) => void;
  onRender: (artifact: WorkspaceArtifact) => void;
}) {
  return item.kind === 'project' ? <ProjectPreview key={item.id} item={item} />
    : <HistoricalFilePreview key={item.id} item={item} conversationId={conversationId}
      onDownload={onDownload} onUseFile={onUseFile} onRender={onRender} />
}

function PreviewState({ name, message, error = false }: { name: string; message: string; error?: boolean }) {
  return <>
    <header className="image-deck-preview-toolbar"><h2 className="min-w-0 flex-1 truncate text-sm font-semibold">{name}</h2><PreviewToggle placement="preview" /></header>
    <div className="image-deck-stage document-preview-stage"><div className="flex max-w-sm flex-col items-center gap-3 p-5 text-center text-ink-muted">
      <FileText className="size-8 opacity-35" /><p role={error ? 'alert' : 'status'} className="text-sm">{message}</p>
    </div></div>
  </>
}

function ProjectPreview({ item }: { item: PresentationHistoryItem }) {
  const project = useQuery({ queryKey: ['history-project', item.id], queryFn: () => request<ProjectDetail>(`/projects/${item.id}`) })
  if (project.error) return <PreviewState name={item.name} message={errorMessage(project.error, '预览加载失败。')} error />
  if (!project.data) return <PreviewState name={item.name} message="正在加载预览…" />
  return project.data.generation_method === 'native'
    ? <NativePreview project={project.data} /> : <ImagePreview project={project.data} />
}

function NativePreview({ project }: { project: ProjectDetail }) {
  const cache = useQueryClient()
  const deck = useDeck(project.id)
  const [selected, setSelected] = useState<string | null>(null)
  const [zoomIndex, setZoomIndex] = useState(ZOOM_STEPS.indexOf(1))
  const exporter = useMutation({ mutationFn: async () => {
    const response = await requestBinary(`/projects/${project.id}/deck/export`)
    saveBlob(await response.blob(), `${project.display_title}.pptx`)
  }, onSuccess: () => cache.invalidateQueries({ queryKey: ['presentation-history'] }) })
  if (deck.error) return <PreviewState name={project.display_title} message={errorMessage(deck.error, '预览加载失败。')} error />
  if (!deck.data) return <PreviewState name={project.display_title} message="正在加载页面…" />
  const slides = deck.data.slides
  if (!slides.length) return <PreviewState name={project.display_title} message="此项目尚未生成可预览的页面。" />
  const activeId = slides.find((slide) => slide.id === selected)?.id ?? slides[0].id
  const theme = resolveTheme(project.theme_id, project.theme_overrides as ThemeOverrides)
  return <>
    <header className="workspace-panel-header">
      <Monitor className="size-4 shrink-0 text-accent" /><h2 className="min-w-0 flex-1 truncate text-base font-semibold">演示文稿预览</h2>
      <button type="button" className="workspace-icon-button" aria-label="导出 PPTX" disabled={exporter.isPending}
        onClick={() => exporter.mutate()}><Download className="size-4" /></button><PreviewToggle placement="preview" />
    </header>
    {exporter.error && <p role="alert" className="px-4 py-2 text-sm text-negative">{errorMessage(exporter.error)}</p>}
    <SlideStage projectId={project.id} slides={slides} activeId={activeId} scrollRequest={null} theme={theme}
      locked zoom={ZOOM_STEPS[zoomIndex]} canZoomIn={zoomIndex < ZOOM_STEPS.length - 1} canZoomOut={zoomIndex > 0}
      selection={null} onSelectionChange={() => {}} onActiveChange={setSelected} onOpenRelayout={() => {}}
      onZoom={(delta) => setZoomIndex((index) => Math.max(0, Math.min(index + delta, ZOOM_STEPS.length - 1)))} />
    <Filmstrip projectId={project.id} slides={slides} theme={theme} activeId={activeId} locked busy={false}
      onSelect={setSelected} onReorder={() => {}} onInsert={() => {}} onDuplicate={() => {}} onDelete={() => {}} />
    <footer className="flex h-8 shrink-0 items-center border-t border-line px-4 text-xs text-ink-muted">{slides.length} 页 · 16:9</footer>
  </>
}

function ImagePreview({ project }: { project: ProjectDetail }) {
  const cache = useQueryClient()
  const deck = useImageDeck(project.id)
  const [selected, setSelected] = useState<string>()
  const [showNotes, setShowNotes] = useState(false)
  const [dialog, setDialog] = useState<'versions' | 'info'>()
  const exporter = useMutation({ mutationFn: async (format: 'pptx' | 'pdf') => {
    const response = await requestBinary(`/projects/${project.id}/image-deck/export?format=${format}`)
    saveBlob(await response.blob(), `${project.display_title}.${format}`)
  }, onSuccess: () => cache.invalidateQueries({ queryKey: ['presentation-history'] }) })
  if (deck.error) return <PreviewState name={project.display_title} message={errorMessage(deck.error, '预览加载失败。')} error />
  if (!deck.data) return <PreviewState name={project.display_title} message="正在加载页面…" />
  const pages = deck.data.pages
  if (!pages.some((page) => page.url)) return <PreviewState name={project.display_title} message="此项目尚未生成可预览的页面。" />
  const page = pages.find((page) => page.id === selected) ?? pages[0]
  const openDialog = async (value: 'versions' | 'info') => {
    if (document.fullscreenElement) await document.exitFullscreen()
    setDialog(value)
  }
  return <>
    <ImageDeckPreview pages={pages} page={page} onSelectPage={setSelected} notesOpen={showNotes}
      notesDisabled={!page} onToggleNotes={() => setShowNotes(!showNotes)}
      banner={exporter.error && <p role="alert" className="px-4 py-2 text-sm text-negative">{errorMessage(exporter.error)}</p>}
      toolbarActions={<ImageDeckHeaderActions exportDisabled={exporter.isPending || deck.data.stale || !pages.every((page) => page.status === 'ready')}
        exporting={exporter.isPending} onExport={(format) => exporter.mutate(format)} moreActions={[]}
        notesOpen={showNotes} notesDisabled={!page} onToggleNotes={() => setShowNotes(!showNotes)}
        versionsDisabled={!page?.versions.length} onShowVersions={() => void openDialog('versions')} onShowPageInfo={() => void openDialog('info')}
        versionLabel={page?.selected_version ? `当前版本 ${page.versions.findIndex((version) => version.id === page.selected_version) + 1}` : undefined} />}
      notesPanel={showNotes && page && <ImageDeckNotes page={page} notes={page.speaker_notes} readOnly disabled={false} canSave={false}
        saving={false} onChange={() => {}} onSave={() => {}} onClose={() => setShowNotes(false)} />} />
    {dialog && page && <Dialog title={dialog === 'versions' ? '历史版本' : '页面信息与审核'} description={`第 ${page.position} 页 · ${page.title}`} onClose={() => setDialog(undefined)}>
      {dialog === 'versions' ? <div className="space-y-3">{page.versions.map((version, index) => <figure key={version.id} className="rounded-xl border border-line p-3">
        <img src={version.url} alt={`版本 ${index + 1} 预览`} className="w-full object-contain" /><figcaption className="mt-2 text-sm">版本 {index + 1}{version.id === page.selected_version ? ' · 当前版本' : ''}</figcaption>
      </figure>)}</div> : <div className="space-y-3 text-sm"><p>{page.url ? '已有页面结果' : '本页尚无交付结果'}</p>
        {page.error && <p>{page.error}</p>}{page.source_review && <p>{page.source_review.acceptable ? '来源校验已通过' : '来源校验需复核'}</p>}
      </div>}
    </Dialog>}
  </>
}

function HistoricalFilePreview({ item, conversationId, onDownload, onUseFile, onRender }: {
  item: PresentationHistoryItem; conversationId?: string | null;
  onDownload: (id: string, name: string) => void; onUseFile: (id: string, name: string) => void;
  onRender: (artifact: WorkspaceArtifact) => void;
}) {
  // Older retained query results identify the originating run in their link.
  const runId = item.run_id ?? new URL(item.href, window.location.origin).searchParams.get('thread')
  const query = useQuery({ queryKey: ['history-file', runId], enabled: !!runId,
    queryFn: () => documentApi.conversation(runId!),
  })
  const files = useQuery({ queryKey: ['workspace-files'], queryFn: documentApi.files, enabled: !item.file_id })
  if (!runId) return <PreviewState name={item.name} message="此文件缺少可访问的预览记录。" />
  if (query.error || files.error) return <PreviewState name={item.name} message={errorMessage(query.error ?? files.error, '文件预览加载失败。')} error />
  if (query.isPending || (!item.file_id && files.isPending)) return <PreviewState name={item.name} message="正在加载文件…" />
  const legacyIds = new Set(files.data?.filter((file) => file.root_id === item.id).map((file) => file.id))
  const candidates = (query.data ?? []).flatMap(workspaceArtifacts)
    .filter((artifact) => item.file_id ? artifact.fileId === item.file_id : legacyIds.has(artifact.fileId))
  const selected = candidates.findLast((artifact) => artifact.preview?.pages.length) ?? candidates.at(-1)
  if (!selected) return <PreviewState name={item.name} message="此文件已不可用，或没有可访问的预览。" />
  return <WorkspaceFilePreview artifacts={[selected]} selected={selected} removed={false} running={false} downloadError=""
    onSelect={() => {}} onDownload={onDownload} onUseFile={onUseFile} localEnabled={false} onRender={onRender}
    artifactHref={(artifact) => workspaceArtifactHref(artifact, { conversation: conversationId })} />
}
