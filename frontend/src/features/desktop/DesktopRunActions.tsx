import { useState } from 'react'
import { Link } from 'react-router'
import type { DocumentRun } from '@/features/documents/api'
import { desktopBridge } from './bridge'

export function DesktopRunActions({ run }: { run: DocumentRun }) {
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  if (!desktopBridge) return null
  const extra = run.result as DocumentRun['result'] & { desktop_actions?: unknown; desktop_local_entry?: boolean }
  const local = extra.desktop_actions || extra.desktop_local_entry
  return <div className="space-y-2 text-sm">
    {!!local && <Link to="/local-files" className="inline-flex rounded-lg border border-line px-3 py-2 text-accent">在本机确认文件操作</Link>}
    {['completed', 'partial'].includes(run.status) && run.result.files?.map(file => <button type="button" disabled={busy} key={file.file_id} className="mr-3 rounded-lg border border-line px-3 py-2 text-accent disabled:opacity-50" onClick={() => {
      setBusy(true); setError('')
      void desktopBridge.propose(run.id, file.file_id).then(proposal => desktopBridge.perform(proposal.proposal_id)).catch(cause => setError(cause instanceof Error ? cause.message : '本地保存未完成')).finally(() => setBusy(false))
    }}>{busy ? '正在处理…' : `另存 ${file.filename} 到本机`}</button>)}
    {error && <p role="alert" className="text-xs text-negative">{error}</p>}
  </div>
}
