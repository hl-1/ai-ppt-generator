import { ChevronDown, Loader2 } from 'lucide-react'
import { Button } from '@/components/ui/Button'
import type { ImagePage } from './api'

export function ImageDeckNotes({ page, notes, disabled, canSave, saving, onChange, onSave, onClose, readOnly = false }: {
  page: ImagePage
  notes: string
  disabled: boolean
  canSave: boolean
  saving: boolean
  onChange: (value: string) => void
  onSave: () => void
  onClose: () => void
  readOnly?: boolean
}) {
  const changed = notes !== page.speaker_notes
  return (
    <section id="image-deck-notes" aria-label={`第 ${page.position} 页演讲备注`} className="image-deck-notes-panel">
      <div className="mb-3 flex items-center gap-3">
        <h2 className="text-sm font-medium">演讲备注 <span className="ml-1 text-xs font-normal text-ink-muted">· 第 {page.position} 页</span></h2>
        {!readOnly && <span role="status" className="ml-auto text-xs text-ink-muted">{saving ? '正在保存…' : changed ? '有未保存的修改' : '已保存'}</span>}
        <button type="button" onClick={onClose} aria-label="收起演讲备注" className="workspace-icon-button ml-auto"><ChevronDown className="size-4" /></button>
      </div>
      <textarea aria-label="演讲备注" aria-describedby="image-deck-notes-hint" maxLength={20000} disabled={disabled} readOnly={readOnly}
        value={notes} onChange={(event) => onChange(event.target.value)} placeholder="为这一页添加演讲备注…"
        onKeyDown={(event) => { if ((event.metaKey || event.ctrlKey) && event.key === 'Enter' && canSave) { event.preventDefault(); onSave() } }}
        className="block h-24 w-full resize-y bg-transparent text-sm leading-6 outline-none placeholder:text-ink-muted disabled:opacity-50" />
      <div className="mt-2 flex items-center justify-between gap-3">
        <p id="image-deck-notes-hint" className="text-xs text-ink-muted">随 PowerPoint 导出</p>
        {!readOnly && <Button size="sm" disabled={!canSave} onClick={onSave}>{saving && <Loader2 className="size-3.5 animate-spin" />}保存备注</Button>}
      </div>
    </section>
  )
}
