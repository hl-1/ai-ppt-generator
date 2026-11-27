import { FileText, Plus, Upload, X } from 'lucide-react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useRef, useState } from 'react'
import { errorMessage } from '@/lib/errors'
import { documentApi, type DocumentTemplate } from './api'

export function TemplatePicker({ onClose, onPick }: {
  onClose: () => void
  onPick: (template: DocumentTemplate) => void
}) {
  const cache = useQueryClient()
  const catalog = useQuery({ queryKey: ['document-templates'], queryFn: documentApi.templates })
  const input = useRef<HTMLInputElement>(null)
  const revision = useRef<DocumentTemplate | undefined>(undefined)
  const uploaded = useRef(new WeakMap<File, string>())
  const [newFile, setNewFile] = useState<{ file: File; revision?: DocumentTemplate }>()
  const [name, setName] = useState('')
  const save = useMutation({
    mutationFn: async ({ file, name, revision }: { file: File; name: string; revision?: DocumentTemplate }) => {
      let fileId = uploaded.current.get(file)
      if (!fileId) {
        fileId = (await documentApi.upload(file)).id
        uploaded.current.set(file, fileId)
      }
      return documentApi.saveTemplate(name, fileId, revision)
    },
    onSuccess: (template) => {
      void cache.invalidateQueries({ queryKey: ['document-templates'] })
      onPick(template)
    },
  })
  const chooseFile = (template?: DocumentTemplate) => {
    revision.current = template
    input.current?.click()
  }
  return <section aria-label="Word 模板" className="mb-3 rounded-xl border border-line bg-surface p-2.5">
    <div className="mb-1 flex items-center justify-between gap-2">
      <h3 className="px-1 text-sm font-medium">Word 模板</h3>
      <button type="button" aria-label="关闭模板选择" disabled={save.isPending} onClick={onClose} className="rounded p-1 hover:bg-surface-soft"><X className="size-4" /></button>
    </div>
    <input type="file" ref={input} hidden accept=".docx" onChange={(event) => {
      const file = event.target.files?.[0]
      event.target.value = ''
      if (!file) return
      const current = revision.current
      save.reset()
      setName(current?.name ?? file.name.replace(/\.docx$/i, '').slice(0, 100))
      setNewFile({ file, revision: current })
    }} />
    {catalog.isPending && <p role="status" className="px-1 py-2 text-xs text-ink-muted">正在加载模板…</p>}
    {catalog.error && <p role="alert" className="px-1 py-2 text-xs text-negative">{errorMessage(catalog.error, '加载模板失败。')}</p>}
    <ul className="max-h-40 overflow-y-auto">
      {catalog.data?.map((item) => <li key={item.template_id} className="flex items-center rounded-lg hover:bg-surface-soft">
        <button type="button" disabled={save.isPending} onClick={() => onPick(item)} className="flex min-w-0 flex-1 items-center gap-2 px-2 py-2 text-left text-sm">
          <FileText className="size-4 shrink-0 text-ink-muted" />
          <span className="truncate">{item.name}</span>
          <span className="shrink-0 text-xs text-ink-muted">v{item.version}</span>
        </button>
        <button type="button" aria-label={`上传 ${item.name} 的新版本`} title="上传新版本" disabled={save.isPending} onClick={() => chooseFile(item)} className="m-1 rounded p-1.5 text-ink-muted hover:bg-line"><Upload className="size-4" /></button>
      </li>)}
    </ul>
    {!newFile && <button type="button" onClick={() => chooseFile()} className="flex items-center gap-2 rounded-lg px-2 py-2 text-sm hover:bg-surface-soft"><Plus className="size-4" />上传 DOCX 模板</button>}
    {newFile && <div className="flex flex-wrap items-center gap-2 p-1">
      <input value={name} maxLength={100} aria-label="模板名称" placeholder="模板名称" disabled={save.isPending}
        onChange={(event) => setName(event.target.value)} className="min-w-24 flex-1 rounded-lg border border-line bg-transparent px-2 py-1 text-sm" />
      <button type="button" disabled={!name.trim() || save.isPending} onClick={() => save.mutate({ ...newFile, name: name.trim() })}
        className="rounded-lg bg-ink px-2 py-1 text-sm text-white disabled:opacity-40">{save.isPending ? '保存中…' : '保存并选用'}</button>
      <button type="button" disabled={save.isPending} onClick={() => { setNewFile(undefined); save.reset() }} className="px-2 py-1 text-sm text-ink-muted">取消</button>
    </div>}
    {save.error && <p role="alert" className="px-1 py-2 text-xs text-negative">{errorMessage(save.error, '保存模板失败。')}</p>}
  </section>
}
