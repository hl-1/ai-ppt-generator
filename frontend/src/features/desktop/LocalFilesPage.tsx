import { ConversationLog } from '@/components/ConversationLog'
import { ConversationTurn } from '@/components/ConversationTurn'
import { useCallback, useEffect, useState } from 'react'
import { Link } from 'react-router'
import { ArrowLeft, FolderOpen, RefreshCw, ShieldCheck, Trash2, Undo2 } from 'lucide-react'
import { desktopBridge, type DesktopProposal } from './bridge'
import { ActivityDisclosure, ActivityRows } from '@/features/agents/ExecutionActivity'
import { useExecutionDisclosure } from '@/features/agents/useExecutionDisclosure'
import type { ActivityEvent } from '@/features/agents/activity'
import { localActivityEvents } from './localActivity'

interface Grant { id: string; path: string; permissions: string[] }
interface Entry { name: string; directory: boolean; size: number }
interface Operation {
  id: string; state: string; message: string; created: number
  action: { operation: string; path: string; root: string; restore_of?: string; restores?: string }
}
const states: Record<string, string> = { awaiting_approval: '等待确认', staging: '正在准备备份', committing: '正在提交', committed: '已完成', failed: '未完成', cancelled: '已取消', needs_review: '待检查' }
const active = (op: Operation) => ['staging', 'committing', 'awaiting_approval'].includes(op.state)
const call = <T,>(method: string, args: Record<string, unknown> = {}) => {
  if (!desktopBridge) return Promise.reject(new Error('请在桌面应用中打开本地文件'))
  return desktopBridge.local<T>(method, args)
}

export default function LocalFilesPage() {
  const [proposals, setProposals] = useState<DesktopProposal[]>([])
  const [target, setTarget] = useState('')
  const [grants, setGrants] = useState<Grant[]>([])
  const [grantId, setGrantId] = useState('')
  const [folder, setFolder] = useState('')
  const [entries, setEntries] = useState<Entry[]>([])
  const [truncated, setTruncated] = useState(false)
  const [operations, setOperations] = useState<Operation[]>([])
  const [preview, setPreview] = useState<{ url: string; mime: string; name: string; text?: string }>()
  const [write, setWrite] = useState(false)
  const [remove, setRemove] = useState(false)
  const [error, setError] = useState('')
  const [notice, setNotice] = useState('')
  const [busy, setBusy] = useState(false)
  const [online, setOnline] = useState<boolean>()
  const grant = grants.find(g => g.id === grantId)
  const refresh = async () => {
    const [next, history] = await Promise.all([call<Grant[]>('grants'), call<Operation[]>('operations')])
    setGrants(next); setOperations(history)
    void desktopBridge?.proposals().then(setProposals).catch(() => {})
    setGrantId(current => next.some(g => g.id === current) ? current : next[0]?.id ?? '')
  }
  const act = async (action: () => Promise<unknown>) => {
    setBusy(true); setError(''); setNotice('')
    try {
      const result = await action() as Operation | null
      if (result?.state) {
        if (result.state === 'committed') setNotice(result.message || '操作已完成')
        else if (!['cancelled', 'awaiting_approval'].includes(result.state)) setError(result.message || '请查看执行记录')
      }
      await refresh()
      await load()
    } catch (cause) { setError(cause instanceof Error ? cause.message.replace(/^Error invoking remote method '[^']+': Error: /, '') : '本地操作未完成') }
    finally { setBusy(false) }
  }
  const load = useCallback(async () => {
    if (!grantId) { setEntries([]); return }
    const result = await call<{ entries: Entry[]; truncated: boolean }>('list', { grant_id: grantId, relative: folder || '.' })
    setEntries(result.entries); setTruncated(result.truncated)
  }, [grantId, folder])
  useEffect(() => {
    if (!desktopBridge) return
    void refresh().catch(cause => setError(String(cause)))
    void desktopBridge.status().then(status => setOnline(status.online)).catch(() => setOnline(false))
    const timer = setInterval(() => { void refresh().catch(() => {}) }, 2000)
    return () => clearInterval(timer)
  }, [])
  useEffect(() => { setPreview(undefined); void load().catch(cause => { setEntries([]); setError(String(cause)) }) }, [load])

  if (!desktopBridge) return <main className="grid min-h-screen place-items-center bg-canvas"><div className="max-w-md space-y-4 p-8"><h1 className="text-2xl font-semibold">本地文件</h1><p>请使用桌面应用选择目录、查看本地文件及恢复记录。</p><Link to="/create" className="text-accent">返回工作台</Link></div></main>
  return <main className="flex h-screen flex-col bg-canvas text-ink">
    <header className="flex shrink-0 flex-wrap items-center gap-4 border-b border-line bg-surface px-6 py-4">
      <Link to="/create" className="flex items-center gap-2 text-sm text-ink-soft"><ArrowLeft className="size-4" />返回工作台</Link>
      <h1 className="text-lg font-semibold">本地文件与恢复</h1>
      <span className="ml-auto text-xs text-ink-muted">{online === undefined ? '正在检查连接' : online ? '生成服务已连接' : '离线 · 本地文件可用'}</span>
      <button type="button" className="flex items-center gap-1 text-sm" onClick={() => void act(async () => { await call('reconcile'); return null })}><RefreshCw className="size-4" />核对记录</button>
    </header>
    {error && <p role="alert" className="border-b border-line bg-negative/8 px-6 py-3 text-sm text-negative">{error}</p>}
    {notice && <p role="status" className="border-b border-line px-6 py-3 text-sm text-accent">{notice}</p>}
    <div className="grid min-h-0 flex-1 grid-cols-[260px_minmax(0,1fr)] max-[1100px]:grid-cols-[220px_minmax(0,1fr)]">
      <aside className="overflow-y-auto border-r border-line bg-surface p-4">
        <h2 className="mb-3 font-medium">授权目录</h2>
        <div className="mb-4 space-y-2 text-sm">
          <label className="flex gap-2"><input type="checkbox" checked={write} onChange={e => setWrite(e.target.checked)} />允许保存新文件</label>
          <label className="flex gap-2"><input type="checkbox" checked={remove} onChange={e => setRemove(e.target.checked)} />允许移入恢复区</label>
          <button type="button" disabled={busy} onClick={() => void act(async () => { const chosen = await call<Grant | null>('choose', { write, delete: remove }); if (chosen) { setGrantId(chosen.id); setFolder('') } })} className="flex w-full items-center justify-center gap-2 rounded-lg border border-line px-3 py-2 hover:bg-surface-soft disabled:opacity-50"><FolderOpen className="size-4" />选择目录</button>
          <p className="text-xs leading-5 text-ink-muted">默认只读。目录权限与在线材料提交分别管理。</p>
        </div>
        {grants.map(item => <div key={item.id} className={`mb-2 rounded-lg border p-3 ${item.id === grantId ? 'border-accent' : 'border-line'}`}>
          <button type="button" className="w-full break-all text-left text-sm" onClick={() => { setGrantId(item.id); setFolder(''); setError('') }}>{item.path}</button>
          <p className="my-2 flex items-center gap-1 text-xs text-ink-muted"><ShieldCheck className="size-3" />{item.permissions.map(p => ({ read: '读取', create: '保存', delete: '删除' })[p]).join(' · ')}</p>
          <button type="button" disabled={busy} className="text-xs text-negative" onClick={() => void act(() => call('revoke', { grant_id: item.id }))}>撤销授权</button>
        </div>)}
      </aside>
      <section className="min-w-0 overflow-y-auto p-6">
        <div className="mb-5 flex items-center gap-3"><h2 className="min-w-0 flex-1 break-all text-sm font-medium">{grant ? `${grant.path}${folder ? '/' + folder : ''}` : '选择一个工作目录'}</h2>{folder && <button type="button" onClick={() => setFolder(folder.split('/').slice(0, -1).join('/'))} className="shrink-0 text-sm text-accent">上一级</button>}</div>
        {!grant && <p className="rounded-xl border border-dashed border-line p-8 text-sm text-ink-muted">从左侧添加目录。授权记录与文件恢复保存在当前电脑，断网也可以使用。</p>}
        {proposals.length > 0 && <section className="mb-6 space-y-3 rounded-xl border border-line bg-surface p-4"><h2 className="font-medium">在线任务等待本机确认</h2>
          {proposals.map(proposal => <div key={proposal.proposal_id} className="space-y-2 border-t border-line pt-3 text-sm"><p>{proposal.operation === 'delete' ? '移入恢复区' : '保存文件'} · {proposal.filename || proposal.suggested_path}</p>
            {proposal.state === 'claimed' ? <p className="text-xs text-ink-muted">已认领，正在执行或等待核对。不会自动重新执行。</p> : <>
              {proposal.operation === 'delete' && <label className="block text-xs text-ink-muted">在当前授权目录中选定实际目标<input value={target} onChange={event => setTarget(event.target.value)} placeholder="可先点击下方文件，再填写相对路径" className="mt-2 block w-full rounded border border-line px-3 py-2 text-sm text-ink" /></label>}
              <button type="button" disabled={busy || proposal.operation === 'delete' && (!grantId || !target)} onClick={() => void act(() => desktopBridge!.perform(proposal.proposal_id, proposal.operation === 'delete' ? { grant_id: grantId, relative: target } : undefined))} className="rounded-lg border border-line px-3 py-2 text-accent disabled:opacity-40">{proposal.operation === 'delete' ? '核对目标并确认' : '选择位置并保存'}</button>
            </>}
          </div>)}
        </section>}
        {entries.map(entry => {
          const relative = [folder, entry.name].filter(Boolean).join('/')
          return <div key={entry.name} className="flex items-center gap-3 border-b border-line py-3 text-sm">
            <button type="button" className="min-w-0 flex-1 break-all text-left hover:text-accent" onClick={() => {
              if (entry.directory) { setFolder(relative); return }
              setTarget(relative)
              void act(async () => {
                const value = await call<{ url: string; mime: string; name: string }>('read', { grant_id: grantId, relative })
                const text = value.mime.startsWith('text/') ? await fetch(value.url).then(r => r.text()) : undefined
                setPreview({ ...value, text })
              })
            }}>{entry.directory ? '📁 ' : ''}{entry.name}</button>
            <span className="shrink-0 text-xs text-ink-muted">{entry.directory ? '目录' : `${Math.ceil(entry.size / 1024)} KB`}</span>
            {!entry.directory && grant?.permissions.includes('delete') && <button type="button" title="移入恢复区" disabled={busy} onClick={() => void act(() => call('delete', { grant_id: grantId, relative }))} className="p-1 text-ink-muted hover:text-negative disabled:opacity-30"><Trash2 className="size-4" /></button>}
          </div>
        })}
        {grant && entries.length === 0 && <p className="text-sm text-ink-muted">目录为空或没有可显示的普通文件。</p>}
        {truncated && <p className="mt-3 text-xs text-ink-muted">本次仅显示前 200 项，请进入子目录查看。</p>}
        {preview && <div className="mt-6 rounded-xl border border-line bg-surface p-4"><div className="mb-4 flex justify-between gap-4"><h3 className="font-medium">{preview.name}</h3><button type="button" onClick={() => setPreview(undefined)} className="text-sm text-ink-muted">关闭</button></div>
          {preview.text !== undefined ? <pre className="max-h-[50vh] overflow-auto whitespace-pre-wrap break-words text-sm">{preview.text}</pre> : preview.mime === 'application/pdf' ? <iframe sandbox="" title={preview.name} src={preview.url} className="h-[60vh] w-full" /> : <img src={preview.url} alt={preview.name} className="max-h-[60vh] max-w-full object-contain" />}
        </div>}
        <div className="mt-8"><ConversationLog projectId="local-file-operations"><History operations={operations} busy={busy} run={act} /></ConversationLog></div>
      </section>
    </div>
  </main>
}

function History({ operations, busy, run }: { operations: Operation[]; busy: boolean; run: (action: () => Promise<unknown>) => Promise<void> }) {
  return <><h2 className="mb-2 font-medium">本地恢复与执行记录</h2><p className="mb-5 text-xs leading-5 text-ink-muted">当前设备的记录可在离线时核对和恢复。恢复前需重新确认目录，已有文件会保留。</p>
    {operations.length === 0 && <p className="text-sm text-ink-muted">暂无文件操作</p>}
    {operations.map(op => <article key={op.id} data-conversation-entry={`local:${op.id}`} className="mb-4 rounded-lg border border-line p-3"><ConversationTurn status={op.state === 'awaiting_approval' ? 'waiting_user' : active(op) ? 'running' : op.state === 'committed' ? 'completed' : op.state} progress={states[op.state]}>
      <p className="text-sm font-medium">{op.action.restore_of || op.action.restores ? '恢复文件' : op.action.operation === 'delete' ? '移入恢复区' : '保存文件'} · {states[op.state] ?? op.state}</p>
      <p className="my-2 break-all text-xs text-ink-soft">{op.action.path}</p>
      <p className="text-xs text-ink-muted">{new Date(op.created * 1000).toLocaleString()}</p>
      {op.message && <p className="mt-2 text-xs leading-5">{op.message}</p>}
      <div className="mt-3 flex flex-wrap gap-3 text-xs">
        {active(op) && <button type="button" className="text-negative" onClick={() => void run(() => call('cancel', { operation_id: op.id }))}>强制终止</button>}
        {op.state === 'committed' && op.action.operation === 'delete' && !op.action.restore_of && <>
          <button type="button" disabled={busy} className="flex items-center gap-1 text-accent disabled:opacity-40" onClick={() => void run(() => call('restore', { operation_id: op.id }))}><Undo2 className="size-3" />恢复</button>
          <button type="button" disabled={busy} className="text-accent disabled:opacity-40" onClick={() => void run(() => call('restoreElsewhere', { operation_id: op.id }))}>恢复到其他位置</button>
        </>}
      </div>
      <LocalActivity operation={op} />
    </ConversationTurn></article>)}
  </>
}
function LocalActivity({ operation }: { operation: Operation }) {
  const { open, onOpenChange } = useExecutionDisclosure(`local:${operation.id}`)
  const [events, setEvents] = useState<ActivityEvent[]>([])
  useEffect(() => {
    if (!open) return
    void call<{ seq: number; type: string; payload: string }[]>('events', { operation_id: operation.id, after_seq: 0 })
      .then(rows => setEvents(localActivityEvents(rows, operation.id, operation.action.operation))).catch(() => {})
  }, [open, operation.id, operation.state, operation.action.operation])
  const status = operation.state === 'awaiting_approval' ? 'waiting_user' : active(operation) ? 'running' : operation.state === 'committed' ? 'completed' : operation.state === 'cancelled' ? 'cancelled' : 'failed'
  return <ActivityDisclosure status={status} active={active(operation)} open={open} onOpenChange={onOpenChange}><ActivityRows events={events} status={status} active={active(operation)} runId={operation.id} /></ActivityDisclosure>
}
