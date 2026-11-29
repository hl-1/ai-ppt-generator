import { useRef, useState } from 'react'
import { ConversationLog } from '@/components/ConversationLog'
import { useMutation, useQueryClient } from '@tanstack/react-query'
import { FileText, X } from 'lucide-react'
import { ApiError, request } from '@/api/client'
import { AssistantMessage, ConversationHeader, WorkspaceLayout } from '@/components/WorkspaceLayout'
import { Button } from '@/components/ui/Button'
import { useGenerationMethods } from '@/features/image-decks/api'
import { projectTitle } from '@/features/projects/title'
import { sourceMessageText } from '@/features/projects/sourceMessages'
import type { ProjectDetail } from '@/features/projects/types'
import { errorMessage } from '@/lib/errors'
import { ConversationComposer } from '@/components/ConversationComposer'
import { ConversationConfirmation } from '@/components/ConversationConfirmation'
import { ConversationQuestion } from '@/components/ConversationQuestion'
import { skillSession } from './skillCommands'

export function SkillTranscript({ project, hideLastPrompt = false }: { project: ProjectDetail; hideLastPrompt?: boolean }) {
  const session = skillSession(project)
  if (!session) return null
  const messages = hideLastPrompt ? session.messages.slice(0, -1) : session.messages
  return <>{messages.map((message) => message.role === 'user'
    ? <div key={message.id} data-conversation-entry={`skill:${message.id}`} className="flex justify-end"><div className="max-w-[94%] whitespace-pre-wrap break-words rounded-xl rounded-br-sm bg-surface-soft px-3.5 py-2.5 text-[15px] leading-6">{message.content}</div></div>
    : <div key={message.id} data-conversation-entry={`skill:${message.id}`}><AssistantMessage><p className="whitespace-pre-wrap break-words">{message.content}</p></AssistantMessage></div>)}</>
}

export function SkillSessionConversation({ project }: { project: ProjectDetail }) {
  const session = skillSession(project)!
  const cache = useQueryClient()
  const options = useGenerationMethods()
  const styles = options.data?.find((item) => item.id === session.skill)?.styles ?? []
  const [draft, setDraft] = useState('')
  const [files, setFiles] = useState<File[]>([])
  const pending = useRef<{ key: string; value: string; revision: number } | null>(null)
  const uploadIds = useRef(new Set<File>())
  const textAdded = useRef('')
  const reply = useMutation({
    mutationFn: async (value: string) => {
      if (session.phase === 'material' || session.phase === 'receiving') {
        for (const file of files) {
          if (uploadIds.current.has(file)) continue
          const form = new FormData()
          form.append('file', file)
          await request(`/projects/${project.id}/sources/upload`, { method: 'POST', body: form })
          uploadIds.current.add(file)
        }
      }
      if (session.phase === 'receiving') {
        if (value.trim() && textAdded.current !== value.trim()) {
          await request(`/projects/${project.id}/sources`, { method: 'POST', body: JSON.stringify({ kind: 'text', content: value.trim() }) })
          textAdded.current = value.trim()
        }
        return request<ProjectDetail>(`/projects/${project.id}/skill-session/submit`, { method: 'POST' })
      }
      const actual = value || (files.length ? '__uploaded__' : '')
      if (pending.current?.value !== actual || pending.current.revision !== session.revision) {
        pending.current = { key: crypto.randomUUID(), value: actual, revision: session.revision }
      }
      const body = pending.current!
      return request<ProjectDetail>(`/projects/${project.id}/skill-session/${session.phase === 'ready' && value === 'confirm' ? 'continue' : 'reply'}`, {
        method: 'POST', body: JSON.stringify({ request_key: body.key, revision: body.revision, value: body.value || 'confirm' }),
      })
    },
    onError: (error) => { if (error instanceof ApiError && error.status === 409) void cache.invalidateQueries({ queryKey: ['projects', project.id] }) },
    onSuccess: (updated) => {
      cache.setQueryData(['projects', project.id], updated)
      setDraft(''); setFiles([]); pending.current = null
      void cache.invalidateQueries({ queryKey: ['projects', project.id] })
    },
  })
  const send = (value = draft.trim()) => { if (!reply.isPending) reply.mutate(value) }
  return <WorkspaceLayout previewAvailable={false} chat={<>
    <ConversationHeader title={projectTitle(project)} detail={session.phase === 'receiving' ? '补充材料并开始自动制作' : session.phase === 'ready' ? '确认制作方案' : '正在确认制作要求'} busy={reply.isPending} error={reply.isError} />
    <ConversationLog projectId={project.id} className="py-6">
      <div className="mx-auto w-full max-w-3xl space-y-5">
        <SkillTranscript project={project} hideLastPrompt={['ready', 'style', 'pages'].includes(session.phase)} />
        {session.phase === 'receiving' && <AssistantMessage><p>已保存 {project.sources.length} 份材料。可以继续上传，或直接开始制作 {project.page_count} 页。</p><Button className="mt-3" size="sm" disabled={reply.isPending || (!project.sources.length && !draft.trim() && !files.length)} onClick={() => send()}>开始自动制作</Button></AssistantMessage>}
        {session.phase === 'ready' && <AssistantMessage>
          <p className="font-medium text-ink">制作方案</p>
          <dl className="mt-3 grid grid-cols-[4rem_minmax(0,1fr)] gap-x-4 gap-y-2 text-sm">
            <dt className="text-ink-muted">内容</dt><dd className="whitespace-pre-wrap break-words">{project.sources.map((source) => source.filename || sourceMessageText(source)).join('\n').slice(0, 300)}</dd>
            <dt className="text-ink-muted">Skill</dt><dd className="break-words">{session.skill}</dd>
            <dt className="text-ink-muted">风格</dt><dd>{session.style_name}</dd>
            <dt className="text-ink-muted">页数</dt><dd>{session.page_label}</dd>
            <dt className="text-ink-muted">画幅</dt><dd>16:9</dd>
            <dt className="text-ink-muted">交付</dt><dd>PPTX、PDF</dd>
          </dl>
          <p className="mt-3 text-sm text-ink-muted">{project.presentation?.sample_required ? '确认大纲 → 生成代表样张 → 确认样张 → 生成其余页面' : '确认大纲 → 规划整套视觉 → 逐页生成与审核'}</p>
        </AssistantMessage>}
        {reply.isError && session.phase !== 'ready' && <p role="alert" className="text-sm text-negative">{errorMessage(reply.error)}</p>}
        {files.length > 0 && <div className="flex flex-wrap gap-2">{files.map((file, index) => <span key={index} className="flex items-center gap-2 rounded-lg bg-surface-soft px-3 py-2 text-xs"><FileText className="size-3.5" />{file.name}<button type="button" aria-label={`移除 ${file.name}`} disabled={reply.isPending} onClick={() => setFiles((items) => items.filter((item) => item !== file))}><X className="size-3" /></button></span>)}</div>}
      </div>
    </ConversationLog>
    {session.phase === 'style' && <ConversationQuestion key={session.revision} question={{
      question_id: `style:${session.revision}`, prompt: '选择视觉风格', options: [
        ...styles.map((style) => ({ id: style.id, label: style.name })),
        { id: '__custom__', label: '其他，输入风格', input: { type: 'text', label: '风格名称', max_length: 200 } },
      ],
    }} busy={reply.isPending || options.isPending} error={reply.error ? errorMessage(reply.error) : options.isError ? '风格加载失败，请重试。' : null}
      actions={options.isError ? <button type="button" onClick={() => void options.refetch()}>重新加载风格</button> : undefined}
      onSubmit={({ option_id, text }) => send(option_id === '__custom__' ? text : option_id)} />}
    {session.phase === 'pages' && <ConversationQuestion key={session.revision} question={{
      question_id: `pages:${session.revision}`, prompt: '需要制作多少页？', description: '页数包含封面与总结。', options: [
        { id: 'auto', label: '自动规划页数' },
        ...[5, 10, 15, 20, 30].filter((count) => count <= (project.presentation?.max_pages ?? 80)).map((count) => ({ id: String(count), label: `${count} 页` })),
        { id: '__custom__', label: '其他，输入页数', input: { type: 'number', label: '页数', min: 5, max: project.presentation?.max_pages ?? 80 } },
      ],
    }} busy={reply.isPending} error={reply.error ? errorMessage(reply.error) : null}
      onSubmit={({ option_id, text }) => send(option_id === '__custom__' ? text : option_id)} />}
    {session.phase === 'ready' && <ConversationConfirmation
      key={session.revision}
      title="确认制作要求"
      description={`${session.style_name} · ${session.page_label}。按此方案继续制作？`}
      busy={reply.isPending}
      error={reply.error ? errorMessage(reply.error) : null}
      choices={[
        { label: '确认方案，继续', onSelect: () => send('confirm') },
        { label: '调整风格', onSelect: () => send('edit_style') },
        { label: '调整页数', onSelect: () => send('edit_pages') },
      ]}
    />}
    {['material', 'receiving'].includes(session.phase) && <ConversationComposer value={draft} onChange={setDraft} onSend={() => send()} busy={reply.isPending}
      canSend={!!draft.trim() || files.length > 0} onFiles={['material', 'receiving'].includes(session.phase) ? (incoming) => setFiles((current) => [...current, ...incoming]) : undefined}
      placeholder={['material', 'receiving'].includes(session.phase) ? '描述主题、粘贴内容，或上传参考文档…' : session.phase === 'style' ? '选择上面的风格，或输入风格名称…' : '例如：12 页，或输入「自动规划」…'} />}
  </>}><></></WorkspaceLayout>
}
