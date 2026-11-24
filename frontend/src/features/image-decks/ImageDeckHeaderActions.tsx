import { Download, FileText, History, Info, Loader2, MoreHorizontal, Presentation, StickyNote } from 'lucide-react'
import { PreviewToggle } from '@/components/WorkspaceLayout'
import { MenuItem, MenuPopover } from '@/components/ui/MenuPopover'

export interface ImageDeckAction {
  label: string
  onSelect: () => void
  disabled?: boolean
  pending?: boolean
  hint?: string
  kind?: 'cancel'
}

export function ImageDeckHeaderActions({
  exportDisabled, exporting, onExport, moreActions, notesOpen, notesDisabled, onToggleNotes, versionLabel, versionsDisabled, onShowVersions, onShowPageInfo,
}: {
  exportDisabled: boolean
  exporting: boolean
  onExport: (format: 'pptx' | 'pdf') => void
  moreActions: ImageDeckAction[]
  notesOpen: boolean
  notesDisabled: boolean
  onToggleNotes: () => void
  versionLabel?: string
  versionsDisabled: boolean
  onShowVersions: () => void
  onShowPageInfo: () => void
}) {
  return (
    <div className="flex shrink-0 items-center gap-1">
      <MenuPopover label="导出演示文稿" className="image-deck-export-menu w-64"
        trigger={({ open, toggle }) => <button type="button" aria-label="导出演示文稿" title="导出演示文稿" aria-haspopup="menu" aria-expanded={open}
          disabled={exportDisabled} onClick={toggle} className="workspace-icon-button disabled:opacity-35">
          {exporting ? <Loader2 className="size-4 animate-spin" /> : <Download className="size-4" />}
        </button>}>
        {({ close }) => <>
          <MenuItem icon={Presentation} disabled={exportDisabled} hint="包含页面图片与演讲备注" onSelect={() => { close(); onExport('pptx') }}>PowerPoint（.pptx）</MenuItem>
          <MenuItem icon={FileText} disabled={exportDisabled} hint="适合阅读与分享" onSelect={() => { close(); onExport('pdf') }}>PDF 文档（.pdf）</MenuItem>
        </>}
      </MenuPopover>
      <MenuPopover label="预览更多操作" className="image-deck-preview-menu w-64"
        trigger={({ open, toggle }) => <button type="button" aria-label="预览更多操作" title="更多操作" aria-haspopup="menu" aria-expanded={open}
          onClick={toggle} className="workspace-icon-button"><MoreHorizontal className="size-4.5" /></button>}>
        {({ close }) => <>
          <MenuItem icon={StickyNote} disabled={notesDisabled} onSelect={() => { close(); onToggleNotes() }}>{notesOpen ? '收起演讲备注' : '演讲备注'}</MenuItem>
          <MenuItem icon={History} disabled={versionsDisabled} hint={versionLabel} onSelect={() => { close(); onShowVersions() }}>历史版本</MenuItem>
          <MenuItem icon={Info} onSelect={() => { close(); onShowPageInfo() }}>页面信息与审核</MenuItem>
          <div role="separator" className="my-1 border-t border-line" />
          {moreActions.map((item) => <MenuItem key={item.label} disabled={item.disabled} hint={item.hint}
            onSelect={() => { close(); item.onSelect() }}>{item.label}</MenuItem>)}
          <PreviewToggle placement="preview" showLabel onToggle={close} />
        </>}
      </MenuPopover>
    </div>
  )
}
