import { useConversationMutation } from '@/components/conversationTaskContext'
import { ConversationTurn } from '@/components/ConversationTurn'
import { useQueryClient } from '@tanstack/react-query'
import { useEffect, useState } from 'react'
import { request, requestBinary } from '@/api/client'
import { Button } from '@/components/ui/Button'
import { errorMessage } from '@/lib/errors'
import type { Deck } from './types'
import { pptxPreviewKey, usePptxPreview, type PptxPreviewResult } from './api'

export function PptxPreviewActivity({ projectId, deck }: { projectId: string; deck?: Deck }) {
  const query = usePptxPreview(projectId, deck)
  const result = query.data
  if (!result || ['missing', 'unavailable'].includes(result.status)) return null
  const active = ['queued', 'rendering'].includes(result.status)
  return <ConversationTurn status={active ? 'running' : result.status === 'ready' ? 'completed' : 'failed'} progress="正在生成实际 PPTX 页面预览。">
    {!active && <p className="text-sm text-ink-soft">{result.status === 'ready' ? `PPTX 预览已完成，共 ${result.page_count} 页。` : result.message || 'PPTX 预览生成失败，可重新打开导出面板重试。'}</p>}
    {query.error && <p role="alert" className="text-sm text-negative">{errorMessage(query.error)}</p>}
  </ConversationTurn>
}

export function PptxPreview({ projectId, deck }: { projectId: string; deck: Deck }) {
  const client = useQueryClient()
  const key = pptxPreviewKey(projectId, deck)
  const [page, setPage] = useState(1)
  const query = usePptxPreview(projectId, deck)
  const generate = useConversationMutation({
    mutationFn: () => request<PptxPreviewResult>(`/projects/${projectId}/deck/preview`, { method: 'POST' }),
    onSuccess: (result) => { client.setQueryData(key, result); setPage(1) },
  }, '提交 PPTX 预览任务', '预览任务已提交，处理进度会在对话中更新。')
  const result = query.data
  const busy = generate.isPending || result?.status === 'queued' || result?.status === 'rendering'
  const count = result?.page_count ?? 0
  const selected = Math.max(1, Math.min(page, count))
  return (
    <section className="rounded-xl border border-line p-4">
      <div className="flex items-center justify-between gap-3">
        <h3 className="text-sm font-semibold">实际 PPTX 预览</h3>
        <Button size="sm" disabled={busy || result?.status === 'unavailable'} onClick={() => generate.mutate()}>
          {result?.status === 'ready' ? '检查当前版本' : '生成预览'}
        </Button>
      </div>
      <p className="mt-2 text-xs text-ink-muted">
        {result?.message ?? '预览由导出的 PPTX 转换生成。请检查文字遮挡、图表标签和信息密度。'}
      </p>
      {(query.error || generate.error) && <p role="alert" className="mt-2 text-xs text-negative">
        {errorMessage(query.error ?? generate.error)}
      </p>}
      {result?.status === 'ready' && count > 0 && <>
        <PreviewImage projectId={projectId} fingerprint={result.fingerprint} page={selected} />
        <div className="mt-3 flex items-center justify-between text-xs text-ink-muted">
          <button disabled={selected <= 1} onClick={() => setPage(selected - 1)}>上一页</button>
          <span>第 {selected} / {count} 页 · 当前版本</span>
          <button disabled={selected >= count} onClick={() => setPage(selected + 1)}>下一页</button>
        </div>
      </>}
    </section>
  )
}

function PreviewImage({ projectId, fingerprint, page }: { projectId: string; fingerprint: string; page: number }) {
  const [url, setUrl] = useState('')
  const [error, setError] = useState('')
  useEffect(() => {
    let disposed = false
    let objectUrl = ''
    setUrl(''); setError('')
    void requestBinary(`/projects/${projectId}/deck/preview/${fingerprint}/pages/${page}`)
      .then((r) => r.blob()).then((blob) => {
        if (disposed) return
        objectUrl = URL.createObjectURL(blob)
        setUrl(objectUrl)
      }).catch((e) => { if (!disposed) setError(errorMessage(e)) })
    return () => { disposed = true; if (objectUrl) URL.revokeObjectURL(objectUrl) }
  }, [projectId, fingerprint, page])
  if (error) return <p role="alert" className="mt-3 text-xs text-negative">{error}</p>
  return url ? <img src={url} alt={`导出文件第 ${page} 页`} className="mt-3 w-full border border-line" />
    : <p className="mt-3 text-xs">正在读取页面…</p>
}
